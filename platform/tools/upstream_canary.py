#!/usr/bin/env python3
"""upstream_canary: apply our patch stack to the *current upstream HEAD* and report conflicts.

The weekly `Upstream Watch` job in .github/workflows/upstream-watch.yml already reports how far the
pins in platform/manifest.json have drifted.  This canary goes one step further: it shallow-clones the
head of each target (WTLNvidiaGfx core and plugin, drm-kmod, S0ixStandby) and runs
`git apply --check` with every patch the manifest routes at them, so drift shows up as "patch N now
conflicts" instead of a surprise at the next manual rebase.

It is read-only towards the repo and the upstreams, never touches the manifest, and never fails the
weekly run by default: conflicts are reported in the Job Summary (use --strict to exit non-zero).

For a strict offline replay set FLMH_CANARY_PINS to a directory of local git
repositories named after manifest upstream keys. Export their pinned revisions
(including ArrowWhatever), never their working trees. No network fallback.

  python3 platform/tools/upstream_canary.py                       # report to stdout
  python3 platform/tools/upstream_canary.py --summary "$GITHUB_STEP_SUMMARY"
  python3 platform/tools/upstream_canary.py --json                # machine-readable
  python3 platform/tools/upstream_canary.py --strict              # exit 1 when any patch conflicts
  python3 platform/tools/upstream_canary.py --workdir /tmp/canary # keep clones here (default: temp dir)
"""
from __future__ import annotations

import argparse
from collections.abc import Callable
from functools import partial
import json
import os
import pathlib
import subprocess
import sys
import tempfile

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
MANIFEST = REPO_ROOT / "platform" / "manifest.json"

# Which manifest patch groups belong to which upstream tree.  Keep this explicit: guessing by
# filename hides a mis-routed patch instead of reporting it.
TARGETS = [
    # kms_drm patches touch drivers/gpu/drm/i915/** and only apply to the drm-kmod subtree.
    {
        "name": "WTLNvidiaGfx",
        "upstream": "wtl_nvidia_gfx_core",
        "groups": ["kms_core"],
        "includes": ["gpu/**", "kexts/**", "tools/**", "flmh_board_mtl.h"],
    },
    {
        "name": "drm-kmod",
        "upstream": "drm_kmod",
        "groups": ["kms_drm"],
        "includes": ["drivers/**"],
    },
    # The plugin and translator groups share one checkout, i.e. the WTLNvidiaGfx plugin tree (after the
    # ArrowWhatever port), not the ArrowWhatever repository itself.
    {
        "name": "WTLNvidiaGfx-plugin",
        "upstream": "wtl_nvidia_gfx_plugin",
        "groups": ["kms_plugin", "kms_translator"],
        "includes": ["plugin/**", "translator/**"],
    },
    {
        "name": "S0ixStandby",
        "upstream": "s0ixstandby",
        "groups": ["s0ix"],
    },
]


def load_targets(manifest: dict, targets: list[dict] = TARGETS) -> list[dict]:
    """Resolve each target to its url/rev and the ordered list of patch files (pure)."""
    out = []
    patches = manifest.get("patches", {})
    upstreams = manifest.get("upstreams", {})
    for t in targets:
        up = upstreams.get(t["upstream"]) or {}
        files = []
        for group in t["groups"]:
            for rel in patches.get(group, []):
                if rel not in files:   # one slice file can be routed to several trees
                    files.append(rel)
        out.append({"name": t["name"], "upstream": t["upstream"], "url": up.get("url"), "rev": up.get("rev"),
                    "arrow_rev": upstreams.get("arrow_whatever", {}).get("rev"),
                    "patches": files, "includes": list(t.get("includes", []))})
    return out


def classify(patch: str, returncode: int, stderr: str) -> dict:
    if returncode == 0:
        return {"patch": patch, "status": "ok", "detail": ""}
    if "No such file" in stderr or "does not exist" in stderr:
        return {"patch": patch, "status": "missing", "detail": stderr.strip().splitlines()[0][:200]}
    return {"patch": patch, "status": "conflict", "detail": (stderr.strip().splitlines() or [""])[0][:200]}


def render(results: list[dict], pinned: bool = False) -> str:
    baseline = "offline manifest pins + ArrowWhatever" if pinned else "upstream HEAD"
    lines = [f"## Upstream canary (patch stack vs {baseline})", ""]
    for r in results:
        if r["error"]:
            stage = "preparation" if pinned else "clone"
            lines.append(f"### {r['name']}: {stage} failed")
            lines.append(f"`{r['error']}`")
            lines.append("")
            continue
        ok = sum(1 for p in r["patches"] if p["status"] == "ok")
        bad = [p for p in r["patches"] if p["status"] != "ok"]
        mark = "✅" if not bad else "⚠️"
        lines.append(f"### {mark} {r['name']} @ {r['head'][:12]}")
        lines.append(f"pinned `{r['rev']}`, applied {ok}/{len(r['patches'])} patch(es)")
        if bad:
            lines.append("")
            lines.append("| patch | status | detail |")
            lines.append("|---|---|---|")
            for p in bad:
                detail = p["detail"].replace("|", "\\|")
                lines.append(f"| `{p['patch']}` | {p['status']} | {detail} |")
        lines.append("")
    return "\n".join(lines)


def _run(cmd: list[str], cwd: pathlib.Path | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, cwd=str(cwd) if cwd else None, capture_output=True, text=True, check=False)


def _offline_env() -> dict[str, str]:
    return {**os.environ, "GIT_ALLOW_PROTOCOL": "file", "GIT_NO_LAZY_FETCH": "1"}


def export_pin(pins: pathlib.Path, key: str, rev: str, dest: pathlib.Path) -> Callable[[], pathlib.Path]:
    """Verify the commit now, defer extraction until every required pin has passed."""
    if not isinstance(rev, str) or len(rev) != 40 or any(c not in "0123456789abcdef" for c in rev):
        raise ValueError(f"expected a pinned commit for {key}")
    repo = pins / key
    commit = f"{rev}^{{commit}}"
    check = subprocess.run(["git", "-C", str(repo), "cat-file", "-e", commit],
                           env=_offline_env(), capture_output=True)
    if check.returncode:
        raise ValueError(f"cannot verify local commit {rev} for {key}")
    return partial(_extract_pin, repo, commit, dest)


def _extract_pin(repo: pathlib.Path, commit: str, dest: pathlib.Path) -> pathlib.Path:
    with tempfile.TemporaryFile() as archive:
        subprocess.run(["git", "-C", str(repo), "archive", "--format=tar", commit],
                       stdout=archive, check=True, env=_offline_env())
        archive.seek(0)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest = pathlib.Path(tempfile.mkdtemp(prefix=f".canary-{dest.name}-", dir=dest.parent))
        subprocess.run(["tar", "-xf", "-", "-C", str(dest)], stdin=archive, check=True)
    return dest


def prepare_pinned(t: dict, pins: pathlib.Path, dest: pathlib.Path) -> pathlib.Path:
    key = t["upstream"]
    extract = export_pin(pins, key, t["rev"], dest)
    if key not in ("wtl_nvidia_gfx_core", "wtl_nvidia_gfx_plugin"):
        return extract()
    # ArrowWhatever's numbered chains target different WTL revisions. 32/33 are libdrm/Mesa.
    with tempfile.TemporaryDirectory() as tmp:
        extract_arrow = export_pin(pins, "arrow_whatever", t.get("arrow_rev"), pathlib.Path(tmp) / "arrow")
        dest = extract()
        arrow = extract_arrow()
        plugin = {5, 6, 7, 26, 31, 37}
        chain = plugin if key.endswith("_plugin") else set(range(1, 38)) - plugin - {32, 33}
        for number in sorted(chain):
            patches = list((arrow / "patches").glob(f"{number:04d}-*.patch"))
            if len(patches) != 1:
                raise ValueError(f"expected one ArrowWhatever patch {number:04d}")
            subprocess.run(["git", "apply", "--whitespace=nowarn", str(patches[0])], cwd=dest, check=True)
    return dest


def run_target(t: dict, workdir: pathlib.Path, patch_root: pathlib.Path, *,
               pins: pathlib.Path | None = None) -> dict:
    res = {"name": t["name"], "rev": t["rev"], "head": "", "patches": [], "error": None}
    inc = [f"--include={i}" for i in t.get("includes", [])]
    if pins is None and not t["url"]:
        res["error"] = "no upstream URL in manifest"
        return res
    name = pathlib.Path(t["name"]).name or "target"
    if pins is not None:
        try:
            dest = prepare_pinned(t, pins, workdir / name)
        except (OSError, ValueError, subprocess.CalledProcessError) as exc:
            res["error"] = str(exc)
            return res
        res["head"] = t["rev"]
    else:
        workdir.mkdir(parents=True, exist_ok=True)
        dest = pathlib.Path(tempfile.mkdtemp(prefix=f".canary-{name}-", dir=workdir))
        clone = _run(["git", "clone", "--depth", "1", "--quiet", t["url"], str(dest)])
        if clone.returncode != 0:
            res["error"] = (clone.stderr.strip().splitlines() or ["git clone failed"])[-1][:300]
            return res
        res["head"] = _run(["git", "-C", str(dest), "rev-parse", "HEAD"]).stdout.strip()
    for rel in t["patches"]:
        patch = (patch_root / rel).resolve()
        if not patch.is_file():
            res["patches"].append({"patch": rel, "status": "missing", "detail": "patch file not in repo"})
            continue
        check = _run(["git", "-C", str(dest), "apply", "--check", "--numstat", "--whitespace=nowarn", *inc, str(patch)])
        if check.returncode == 0 and not check.stdout.strip():
            res["patches"].append(classify(rel, 1, "no paths matched patch routing"))
            continue
        if check.returncode == 0:
            # apply it for real: the next patch in an ordered stack may depend on this hunk's context
            applied = _run(["git", "-C", str(dest), "apply", "--whitespace=nowarn", *inc, str(patch)])
            res["patches"].append(classify(rel, applied.returncode, applied.stderr))
        else:
            res["patches"].append(classify(rel, check.returncode, check.stderr))
    return res


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--manifest", type=pathlib.Path, default=MANIFEST)
    ap.add_argument("--summary", type=pathlib.Path, help="append the Markdown report to this file (GitHub Job Summary)")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--strict", action="store_true", help="exit 1 when any patch is missing or conflicts")
    ap.add_argument("--workdir", type=pathlib.Path, help="clone into this directory (kept if given)")
    args = ap.parse_args(argv)

    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    targets = load_targets(manifest)
    pins = pathlib.Path(os.environ["FLMH_CANARY_PINS"]) if os.environ.get("FLMH_CANARY_PINS") else None
    tmp = None
    if args.workdir:
        workdir = args.workdir
    else:
        tmp = tempfile.TemporaryDirectory(prefix="upstream-canary-")
        workdir = pathlib.Path(tmp.name)

    try:
        results = [run_target(t, workdir, args.manifest.parent.parent, pins=pins) for t in targets]
    finally:
        if tmp is not None:
            tmp.cleanup()

    report = render(results, pinned=pins is not None)
    if args.summary:
        with args.summary.open("a", encoding="utf-8") as fh:
            fh.write(report + "\n")
    if args.json:
        print(json.dumps(results, indent=2, sort_keys=True))
    else:
        print(report)

    if (args.strict or pins is not None) and any(r["error"] or any(p["status"] != "ok" for p in r["patches"]) for r in results):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
