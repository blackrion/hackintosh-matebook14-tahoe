#!/usr/bin/env python3
"""Unit and CLI tests for platform/tools/check_docs.py and ./flmh docs|evidence."""
from __future__ import annotations

import hashlib, json, pathlib, plistlib, re, subprocess, sys, tempfile

import _paths  # noqa: F401
import check_docs

REPO = _paths.REPO
FLMH = REPO / "flmh"
ARCH_KEYS = "`L1_sealed_os_base` `L2_thin_kernel_userspace` `L3_protocol_alignment` `L4_source_of_truth_gates`"


def _write(path: pathlib.Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _flmh(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(FLMH), *args], capture_output=True, text=True, check=False)


def _git(root: pathlib.Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(root), *args], capture_output=True, check=True)


def _has_err(errs: list[str], prefix: str, token: str = "") -> bool:
    return any(e.startswith(prefix) and token in e for e in errs)


def _make_repo(root: pathlib.Path) -> None:
    manifest = {
        "schema_version": 2,
        "platform": {"board": "FLMH-XX-PCB", "os_baseline": "macOS 26.7.3 Tahoe (25G342)"},
        "layers": {k: {"status": "active"} for k in (
            "L1_sealed_os_base", "L2_thin_kernel_userspace", "L3_protocol_alignment", "L4_source_of_truth_gates"
        )},
    }
    files = {
        "AGENTS.md": "\n".join([
            "# Charter",
            "Read [platform/architecture.md](platform/architecture.md) and [docs/index.md](docs/index.md).",
            check_docs.SUPREME_PRINCIPLE,
            " ".join(check_docs.SAFETY_TOKENS),
            "Valid [range](workspace/README.md#L1-L2), [angle](<workspace/README.md>), [web](https://example.com), [top](#charter).",
            "Inline `[skip1](nope1.md)` and ``[skip2](nope2.md)``.",
            "```md\n[skip3](nope3.md)\n```\n~~~\n[skip4](nope4.md)\n~~~",
            "[ref-arch]: platform/architecture.md",
            "",
        ]),
        "CLAUDE.md": "Read [AGENTS.md](AGENTS.md).\n",
        "GEMINI.md": "@AGENTS.md\n",
        "README.md": "# Demo\nSee [AGENTS.md](AGENTS.md).\n",
        "workspace/README.md": "# Workspace\nLine two.\n",
        "platform/manifest.json": json.dumps(manifest, indent=2) + "\n",
        "platform/architecture.md": (
            "# Architecture\n\n## System Stack\n- Stack\n\n## Engineering Invariants\n"
            "- `L1_sealed_os_base`\n- `L2_thin_kernel_userspace`\n"
            "- `L3_protocol_alignment`\n- `L4_source_of_truth_gates`\n"
        ),
        "docs/index.md": (
            "# Docs\n- [Q](quality.md)\n- [H](plans/handoff.md)\n- [D](decisions/README.md)\n"
            "- [R](runbooks/recovery.md)\n- [S](../.agents/skills/flmh-safe-deployment/SKILL.md)\n"
            "- [V](../.agents/skills/flmh-hardware-validation/SKILL.md)\n"
        ),
        "platform/reports/2026-12-01-old.md": "Legacy [gone](deleted/file.md)\n",
    }
    for rel in (*check_docs.SHARED_DOCS[1:], *check_docs.SHARED_SKILLS, "efi/README.md", "subsystems/display-kms/README.md"):
        files[rel] = f"# {rel}\n"
    for rel, content in files.items():
        _write(root / rel, content)
    plist = root / "efi/reference/OC/config.plist"
    plist.parent.mkdir(parents=True, exist_ok=True)
    plist.write_bytes(plistlib.dumps({"NVRAM": {"WriteFlash": False}}))


def _check_case(overrides: dict[str, str | None] | None = None, edit=None) -> list[str]:
    with tempfile.TemporaryDirectory() as td:
        root = pathlib.Path(td)
        _make_repo(root)
        for rel, val in (overrides or {}).items():
            target = root / rel
            if val is None:
                target.unlink()
            else:
                _write(target, val)
        if edit is not None:
            edit(root)
        return check_docs.check_docs(root)[0]


def test_valid_repo_and_cli() -> str:
    with tempfile.TemporaryDirectory() as td:
        root = pathlib.Path(td)
        _make_repo(root)
        errs, summary = check_docs.check_docs(root)
        assert not errs and "markdown files" in summary, (errs, summary)
        cp = _flmh("docs", str(root))
        assert cp.returncode == 0 and cp.stdout.startswith("PASS: docs"), (cp.stdout, cp.stderr)

    hp = _flmh("--help")
    assert hp.returncode == 0 and "./flmh docs" in hp.stdout and "./flmh evidence" in hp.stdout
    flmh_src = FLMH.read_text(encoding="utf-8")
    assert "platform/tools/check_docs.py" in flmh_src and "platform/tools/check_invariants.py" in flmh_src
    return "PASS: valid repo, ./flmh docs, and CLI wiring"


def test_links_lines_fences_and_symlinks() -> str:
    with tempfile.TemporaryDirectory() as td:
        base = pathlib.Path(td)
        root = base / "repo"
        _make_repo(root)
        outside = base / "outside.md"
        _write(outside, "# Outside\n")
        (root / "docs/ext-target.txt").symlink_to(outside)
        (root / "docs/ext-doc.md").symlink_to(outside)

        rel = "subsystems/display-kms/README.md"
        bad_lines = [
            ("[missing](no_such_file.md)", "no_such_file.md"),
            ("[oor](../../workspace/README.md#L1-L99)", "#L1-L99"),
            ("[rev](../../workspace/README.md#L2-L1)", "#L2-L1"),
            ("[zero](../../workspace/README.md#L0)", "#L0"),
            ("[dirline](../../workspace#L1)", "workspace#L1"),
            ("[esc](../../../outside.md)", "outside.md"),
            ("[sym](../../docs/ext-target.txt)", "ext-target.txt"),
            ("[abs](/etc/hosts)", "/etc/hosts"),
            ("[uri](file:///etc/hosts)", "file:///etc/hosts"),
            ("[ref-bad]: ref_missing.md", "ref_missing.md"),
            ("[angle-bad](<angle_missing.md>)", "angle_missing.md"),
        ]
        ignored_lines = [
            "~~~\n[ignored-tilde](no_tilde.md)\n~~~",
            "```md\n[ignored-bt](no_bt.md)\n```",
            "Inline `[ignored-code](no_inline.md)` and [ok](../../workspace/README.md#L1-L2).",
        ]
        _write(root / rel, "\n".join(["# Display KMS", *(ln for ln, _ in bad_lines), *ignored_lines, ""]))
        errs, _ = check_docs.check_docs(root)
        assert _has_err(errs, "docs/ext-doc.md:1:"), errs
        for lineno, (_, tok) in enumerate(bad_lines, 2):
            assert _has_err(errs, f"{rel}:{lineno}:", tok), f"missing {rel}:{lineno}: ({tok}) in {errs}"
        assert len(errs) == len(bad_lines) + 1, errs

        cp = _flmh("docs", str(root))
        assert cp.returncode == 1 and rel in cp.stderr
    return "PASS: broken links, escapes, symlinks, #L ranges, and fences"


def test_charter_adapters_navigation_and_architecture() -> str:
    def drop_principle(r: pathlib.Path) -> None:
        p = r / "AGENTS.md"
        p.write_text(p.read_text(encoding="utf-8").replace("接口、语义、行为和体验", "近似体验"), encoding="utf-8")

    def drop_safety_and_link(r: pathlib.Path) -> None:
        p = r / "AGENTS.md"
        txt = p.read_text(encoding="utf-8")
        for old, new in (
            ("tmutil localsnapshot", "snap"),
            ("WriteFlash=False", "WriteFlash=True"),
            ("[platform/architecture.md](platform/architecture.md)", "arch"),
            ("[ref-arch]: platform/architecture.md", ""),
        ):
            txt = txt.replace(old, new)
        p.write_text(txt, encoding="utf-8")

    def drift_layers(r: pathlib.Path) -> None:
        man = r / "platform/manifest.json"
        data = json.loads(man.read_text(encoding="utf-8"))
        data["layers"]["L5_new_gate"] = {"status": "planned"}
        man.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        arch = r / "platform/architecture.md"
        arch.write_text(arch.read_text(encoding="utf-8") + "- `L9_obsolete_layer`\n", encoding="utf-8")

    idx_missing = "# Docs\n- [Q](quality.md)\n- [H](plans/handoff.md)\n- [D](decisions/README.md)\n- [S](../.agents/skills/flmh-safe-deployment/SKILL.md)\n"
    cases = [
        (None, drop_principle, [("AGENTS.md:1:", "")]),
        (None, drop_safety_and_link, [
            ("AGENTS.md:1:", "tmutil localsnapshot"), ("AGENTS.md:1:", "WriteFlash=False"), ("AGENTS.md:1:", "platform/architecture.md"),
        ]),
        ({"GEMINI.md": "Inline `@AGENTS.md` only.\n", "CLAUDE.md": None, "docs/quality.md": " \n"}, None, [
            ("GEMINI.md:1:", "AGENTS.md"), ("CLAUDE.md:1:", ""), ("docs/quality.md:1:", ""),
        ]),
        ({"docs/index.md": idx_missing, ".agents/skills/flmh-hardware-validation/SKILL.md": None}, None, [
            ("docs/index.md:1:", "docs/runbooks/recovery.md"),
            ("docs/index.md:1:", ".agents/skills/flmh-hardware-validation/SKILL.md"),
            (".agents/skills/flmh-hardware-validation/SKILL.md:1:", ""),
        ]),
        ({"platform/architecture.md": f"# Arch\n\n## System Stack and Engineering Invariants\n{ARCH_KEYS}\n"}, None, [("platform/architecture.md:3:", "")]),
        ({"platform/architecture.md": f"# Arch\n\n## System Stack\n{ARCH_KEYS}\n"}, None, [("platform/architecture.md:3:", "")]),
        (None, drift_layers, [("platform/architecture.md:6:", "L5_new_gate"), ("platform/architecture.md:11:", "L9_obsolete_layer")]),
        ({"platform/manifest.json": json.dumps({"layers": []})}, None, [("platform/manifest.json:1:", "")]),
    ]
    for overrides, edit, expected in cases:
        errs = _check_case(overrides, edit)
        for prefix, token in expected:
            assert _has_err(errs, prefix, token), f"missing {prefix} ({token}) in {errs}"

    idx_no_safe = "# Docs\n- [Q](quality.md)\n- [H](plans/handoff.md)\n- [D](decisions/README.md)\n- [R](runbooks/recovery.md)\n- [V](../.agents/skills/flmh-hardware-validation/SKILL.md)\n"
    ok = _check_case(
        {"docs/index.md": idx_no_safe},
        lambda r: _write(r / "AGENTS.md", (r / "AGENTS.md").read_text(encoding="utf-8") + "[S](.agents/skills/flmh-safe-deployment/SKILL.md)\n"),
    )
    assert ok == [], ok
    return "PASS: charter redlines, adapters, navigation, dual headings, and layer parity"


def test_evidence_live_git_artifact_and_redaction() -> str:
    cp = _flmh("evidence")
    assert cp.returncode == 0 and cp.stderr == "", cp.stderr
    live = json.loads(cp.stdout)
    assert live["schema_version"] == 1 and live["scope"] == "reference" and live["hardware_verified"] is False
    assert live["verification_status"] == "unverified_reference_only" and "artifact" not in live
    assert live["target"]["board"] == "FLMH-XX-PCB" and live["target"]["os_build"] == "25G342"
    assert set(live["git"].keys()) == {"commit_sha", "dirty", "status"}
    assert live["digests"] == {
        "manifest_sha256": hashlib.sha256((REPO / "platform/manifest.json").read_bytes()).hexdigest(),
        "reference_config_plist_sha256": hashlib.sha256((REPO / "efi/reference/OC/config.plist").read_bytes()).hexdigest(),
    }
    for secret in (str(REPO), str(pathlib.Path.home()), "SystemSerialNumber", "SystemUUID", "MLB", "/Volumes/"):
        assert secret not in cp.stdout, f"leaked {secret!r}"

    with tempfile.TemporaryDirectory() as td:
        base = pathlib.Path(td)
        repo = base / "repo"
        _make_repo(repo)
        before = sorted((p.relative_to(repo).as_posix(), p.stat().st_mtime_ns) for p in repo.rglob("*") if p.is_file())
        cp0 = _flmh("evidence", "--repo", str(repo))
        assert cp0.returncode == 0 and cp0.stderr == "", cp0.stderr
        assert json.loads(cp0.stdout)["git"] == {"commit_sha": "unknown", "dirty": None, "status": "unknown"}
        assert before == sorted((p.relative_to(repo).as_posix(), p.stat().st_mtime_ns) for p in repo.rglob("*") if p.is_file())

        _git(repo, "init", "-q")
        unborn, err = check_docs.collect_evidence(repo)
        assert err is None and unborn is not None and unborn["git"] == {"commit_sha": "unknown", "dirty": True, "status": "unknown"}

        _git(repo, "add", "-A")
        _git(repo, "-c", "user.name=flmh", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false", "commit", "-q", "-m", "init")
        assert check_docs.check_docs(repo)[0] == []
        clean, err = check_docs.collect_evidence(repo)
        assert err is None and clean is not None
        sha = clean["git"]["commit_sha"]
        assert isinstance(sha, str) and re.fullmatch(r"[0-9a-f]{40}", sha) and clean["git"] == {"commit_sha": sha, "dirty": False, "status": "ok"}

        untracked = repo / "untracked.txt"
        _write(untracked, "new\n")
        ut, err = check_docs.collect_evidence(repo)
        assert err is None and ut is not None and ut["git"] == {"commit_sha": sha, "dirty": True, "status": "ok"}
        untracked.unlink()

        _write(repo / "README.md", "# Modified\n")
        dirty, err = check_docs.collect_evidence(repo)
        assert err is None and dirty is not None and dirty["git"] == {"commit_sha": sha, "dirty": True, "status": "ok"}

        secret_dir = base / "owner_private_9f3a"
        secret_dir.mkdir()
        art, art_link, payload = secret_dir / "secret_build.bin", secret_dir / "secret_link.bin", b"PRIVATE_PAYLOAD_XYZ\n"
        art.write_bytes(payload)
        art_link.symlink_to(art)

        cp_art = _flmh("evidence", "--repo", str(repo), "--artifact", str(art))
        assert cp_art.returncode == 0 and cp_art.stderr == "", cp_art.stderr
        assert json.loads(cp_art.stdout)["artifact"] == {"sha256": hashlib.sha256(payload).hexdigest()}
        for leak in ("owner_private_9f3a", "secret_build.bin", "PRIVATE_PAYLOAD_XYZ"):
            assert leak not in cp_art.stdout

        for extra, code in (
            (["--artifact", str(secret_dir / "missing_secret.bin")], "artifact_not_found"),
            (["--artifact", str(secret_dir)], "artifact_not_regular_file"),
            (["--artifact", str(art_link)], "artifact_symlink_rejected"),
        ):
            bad = _flmh("evidence", "--repo", str(repo), *extra)
            assert bad.returncode != 0 and bad.stdout == "" and code in bad.stderr
            for leak in ("owner_private_9f3a", "missing_secret.bin", "secret_link.bin", str(repo)):
                assert leak not in bad.stderr

        _write(repo / "platform/manifest.json", "{bad json")
        assert check_docs.collect_evidence(repo) == (None, "invalid_manifest_json")
        (repo / "platform/manifest.json").unlink()
        assert check_docs.collect_evidence(repo) == (None, "missing_manifest")
        bad_man = _flmh("evidence", "--repo", str(repo))
        assert bad_man.returncode != 0 and bad_man.stdout == "" and "missing_manifest" in bad_man.stderr
        assert str(repo) not in bad_man.stderr
    return "PASS: live/git evidence states, artifact hash, and redacted errors"


def main() -> int:
    tests = (
        test_valid_repo_and_cli,
        test_links_lines_fences_and_symlinks,
        test_charter_adapters_navigation_and_architecture,
        test_evidence_live_git_artifact_and_redaction,
    )
    for fn in tests:
        print(fn())
    print(f"PASS: test_docs ({len(tests)} checks)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
