#!/usr/bin/env python3
"""Read-only docs checker and redacted reference evidence CLI for FLMH-XX-PCB.

Markdown subset (repo docs only): skips ```/~~~ fences, inline code, #anchors,
and http/https/mailto URLs; checks [text](target), [text](<target>), [id]: target;
rejects file: URIs, / paths, repo escapes, external/loop symlinks, and bad #L ranges.
"""
from __future__ import annotations

import argparse
import errno
import hashlib
import json
import os
import pathlib
import posixpath
import re
import stat
import subprocess
import sys
import urllib.parse

DEFAULT_ROOT = pathlib.Path(__file__).resolve().parents[2]
SUPREME_PRINCIPLE = "我们应该坚持的是苹果原生系统的接口、语义、行为和体验，而不是坚持某个社区组件的实现。"
SAFETY_TOKENS: tuple[str, ...] = (
    "tmutil localsnapshot",
    "WriteFlash=False",
    "EFI/Microsoft",
    "SSV",
    "stackshot",
    "OC_ESP",
    "OC-GOLDEN",
    "AuxKC",
    "XeMTLDriver",
)
SHARED_DOCS: tuple[str, ...] = (
    "docs/index.md",
    "docs/quality.md",
    "docs/plans/handoff.md",
    "docs/decisions/README.md",
    "docs/runbooks/recovery.md",
)
SHARED_SKILLS: tuple[str, ...] = (
    ".agents/skills/flmh-safe-deployment/SKILL.md",
    ".agents/skills/flmh-hardware-validation/SKILL.md",
)
ADAPTERS = ("CLAUDE.md", "GEMINI.md")
DOC_DIRS = (".agents", "docs", "efi", "platform", "subsystems", "workspace")

INLINE_CODE_RE = re.compile(r"(`+)(?!`)(.+?)(?<!`)\1(?!`)")
INLINE_LINK_RE = re.compile(r"\[[^\]\n]+\]\(\s*(?:<([^>\n]+)>|([^\s)\n]+))(?:\s+[^)\n]*)?\)")
REF_LINK_RE = re.compile(r"^\s*\[[^\]\n]+\]:\s*(?:<([^>\n]+)>|(\S+))")
SCHEME_RE = re.compile(r"^([A-Za-z][A-Za-z0-9+.-]*):")
LINE_FRAG_RE = re.compile(r"^L(\d+)(?:-L?(\d+))?$")
AT_AGENTS_RE = re.compile(r"(?<![\w./-])@(?:\./)?AGENTS\.md(?![\w.-])")
HEADING_RE = re.compile(r"^\s*#{1,6}\s+")
STACK_HEADING_RE = re.compile(r"(?<![A-Za-z])System\s+Stack(?![A-Za-z])", re.I)
INV_HEADING_RE = re.compile(r"(?<![A-Za-z])Engineering\s+Invariants(?![A-Za-z])", re.I)
LAYER_KEY_RE = re.compile(r"(?<![A-Za-z0-9_])L\d+_[a-z][a-z0-9_]+(?![A-Za-z0-9_])")
SHA40_RE = re.compile(r"[0-9a-f]{40}")
BOARD_RE = re.compile(r"[A-Z0-9][A-Z0-9_-]{1,31}")
OS_BASELINE_RE = re.compile(
    r"macOS\s+(\d+(?:\.\d+){1,2})\s+([A-Za-z][A-Za-z0-9]{0,15})\s+\(([0-9A-Za-z]{4,12})\)"
)


def _inside(child: pathlib.Path, parent: pathlib.Path) -> bool:
    try:
        child.relative_to(parent)
        return True
    except ValueError:
        return False


def _os_err(exc: OSError) -> str:
    if isinstance(exc, FileNotFoundError) or exc.errno == errno.ENOENT:
        return "not_found"
    if isinstance(exc, PermissionError) or exc.errno in (errno.EACCES, errno.EPERM):
        return "permission_denied"
    if exc.errno == errno.ELOOP:
        return "symlink_loop"
    if isinstance(exc, (IsADirectoryError, NotADirectoryError)) or exc.errno in (errno.EISDIR, errno.ENOTDIR):
        return "not_regular_file"
    if exc.errno in (errno.EINVAL, errno.ENAMETOOLONG):
        return "invalid_path"
    return "unreadable"


def _to_path(raw: object) -> pathlib.Path | None:
    if not isinstance(raw, (str, os.PathLike)):
        return None
    fspath = os.fspath(raw)
    if not isinstance(fspath, str) or not fspath.strip() or "\x00" in fspath:
        return None
    return pathlib.Path(fspath)


def _resolve_root(repo_root: object) -> tuple[pathlib.Path | None, str | None]:
    path = _to_path(repo_root)
    if path is None:
        return None, "invalid_path"
    try:
        resolved = path.resolve(strict=True)
        return (resolved, None) if resolved.is_dir() else (None, "not_a_directory")
    except RuntimeError:
        return None, "symlink_loop"
    except OSError as exc:
        return None, _os_err(exc)


def _read_regular_file(
    raw_path: object,
    *,
    root: pathlib.Path | None = None,
    want_bytes: bool = False,
) -> tuple[str | None, bytes | None, str | None]:
    path = _to_path(raw_path)
    if path is None:
        return None, None, "invalid_path"
    try:
        st = os.lstat(path)
        if stat.S_ISLNK(st.st_mode):
            return None, None, "symlink_rejected"
        if not stat.S_ISREG(st.st_mode):
            return None, None, "not_regular_file"
        if root is not None and not _inside(path.resolve(strict=True), root):
            return None, None, "symlink_outside_repo"
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        with os.fdopen(os.open(path, flags), "rb") as fh:
            if not stat.S_ISREG(os.fstat(fh.fileno()).st_mode):
                return None, None, "not_regular_file"
            digest = hashlib.sha256()
            buf = bytearray() if want_bytes else None
            for chunk in iter(lambda: fh.read(65536), b""):
                digest.update(chunk)
                if buf is not None:
                    buf.extend(chunk)
            return digest.hexdigest(), (bytes(buf) if buf is not None else None), None
    except RuntimeError:
        return None, None, "symlink_loop"
    except OSError as exc:
        return None, None, _os_err(exc)


def _git(root: pathlib.Path, *args: str, binary: bool = False) -> subprocess.CompletedProcess | None:
    try:
        return subprocess.run(
            ["git", "--no-optional-locks", "-C", str(root), *args],
            capture_output=True,
            text=not binary,
            check=False,
            timeout=15,
        )
    except (OSError, subprocess.SubprocessError):
        return None


def _has_git(root: pathlib.Path) -> bool:
    return os.path.lexists(root / ".git")


def _list_markdown(root: pathlib.Path) -> tuple[list[tuple[str, pathlib.Path]], list[str]]:
    errors: list[str] = []
    rels: list[str] = []
    cp = _git(root, "ls-files", "-z", "--cached", "--others", "--exclude-standard", binary=True) if _has_git(root) else None
    if cp is not None and cp.returncode == 0:
        rels = [p.decode("utf-8", errors="surrogateescape") for p in cp.stdout.split(b"\x00") if p]
    else:
        for entry in sorted(root.iterdir(), key=lambda p: p.name):
            if entry.name.endswith(".md") and (entry.is_file() or entry.is_symlink()):
                rels.append(entry.name)
        for base_name in DOC_DIRS:
            base = root / base_name
            if not base.is_dir() or base.is_symlink():
                continue
            for dp, dns, fns in os.walk(base, followlinks=False):
                dp_path = pathlib.Path(dp)
                dns[:] = sorted(
                    d for d in dns
                    if not (dp_path / d).is_symlink()
                    and (dp_path / d).relative_to(root).as_posix() != "platform/reports"
                )
                for fn in fns:
                    if fn.endswith(".md"):
                        rels.append((dp_path / fn).relative_to(root).as_posix())

    files: list[tuple[str, pathlib.Path]] = []
    for rel in sorted(set(rels)):
        if not rel.endswith(".md") or rel.startswith("platform/reports/"):
            continue
        md_path = root / rel
        if not os.path.lexists(md_path):
            continue
        try:
            resolved = md_path.resolve(strict=False)
            if not _inside(resolved, root):
                errors.append(f"{rel}:1: 拒绝指向仓库外的符号链接")
                continue
            resolved = md_path.resolve(strict=True)
            if not _inside(resolved, root):
                errors.append(f"{rel}:1: 拒绝指向仓库外的符号链接")
                continue
            if resolved.is_file():
                files.append((rel, md_path))
        except RuntimeError:
            errors.append(f"{rel}:1: 拒绝循环符号链接")
        except OSError as exc:
            errors.append(f"{rel}:1: 文档不可读取（{_os_err(exc)}）")
    return files, errors


def _non_fenced(text: str) -> list[tuple[int, str]]:
    out: list[tuple[int, str]] = []
    fence_char, fence_len = "", 0
    for lineno, line in enumerate(text.splitlines(), 1):
        if fence_char:
            if re.match(rf"^\s*{re.escape(fence_char)}{{{fence_len},}}\s*$", line):
                fence_char, fence_len = "", 0
            continue
        m = re.match(r"^\s*(`{3,}|~{3,})(.*)$", line)
        if m and not (m.group(1)[0] == "`" and "`" in m.group(2)):
            fence_char, fence_len = m.group(1)[0], len(m.group(1))
        else:
            out.append((lineno, line))
    return out


def _validate_link(
    raw: str,
    md_path: pathlib.Path,
    root: pathlib.Path,
    cache: dict[pathlib.Path, int],
) -> tuple[str | None, str | None]:
    if not raw or raw.startswith("#"):
        return None, None
    if "\x00" in raw:
        return None, f"链接包含非法空字符 '{raw}'"
    m_scheme = SCHEME_RE.match(raw)
    if m_scheme:
        return (None, f"禁止使用 file: 本机链接 '{raw}'") if m_scheme.group(1).lower() == "file" else (None, None)

    path_raw, _, frag = raw.partition("#")
    path_part = urllib.parse.unquote(path_raw.split("?", 1)[0]).strip()
    if not path_part:
        return None, None
    if "\x00" in path_part or path_part.startswith("/"):
        return None, f"禁止使用绝对路径或非法链接 '{raw}'"

    rel_dir = md_path.parent.relative_to(root).as_posix()
    norm = posixpath.normpath(posixpath.join(rel_dir, path_part))
    if norm == ".." or norm.startswith("../"):
        return None, f"链接越出仓库范围 '{raw}'"

    cand = md_path.parent / path_part
    try:
        if not _inside(cand.resolve(strict=False), root):
            return None, f"链接指向仓库外符号链接 '{raw}'"
        res = cand.resolve(strict=True)
        if not _inside(res, root):
            return None, f"链接指向仓库外符号链接 '{raw}'"
    except RuntimeError:
        return None, f"链接遇到循环符号链接 '{raw}'"
    except OSError as exc:
        code = _os_err(exc)
        return None, f"失效链接 '{raw}'" if code == "not_found" else f"无法访问链接目标 '{raw}'（{code}）"

    m_line = LINE_FRAG_RE.match(frag) if frag else None
    if m_line:
        if not res.is_file():
            return None, f"不能对非文件目标使用行号锚点 '{raw}'"
        start, end = int(m_line.group(1)), int(m_line.group(2) or m_line.group(1))
        if start < 1 or end < start:
            return None, f"无效行号范围 '{raw}'"
        total = cache.get(res)
        if total is None:
            try:
                total = len(res.read_text(encoding="utf-8", errors="replace").splitlines())
            except OSError as exc:
                return None, f"无法读取目标行号 '{raw}'（{_os_err(exc)}）"
            cache[res] = total
        if end > total:
            return None, f"行号超出目标范围 '{raw}'（共 {total} 行）"
    return res.relative_to(root).as_posix(), None


def check_docs(repo_root: pathlib.Path | str) -> tuple[list[str], str]:
    root, root_err = _resolve_root(repo_root)
    if root_err or root is None:
        return [f"repo_root: 无效的仓库根目录（{root_err}）"], "0 markdown files"

    md_files, errors = _list_markdown(root)
    texts: dict[str, str] = {}
    links: dict[str, set[str]] = {}
    line_cache: dict[pathlib.Path, int] = {}

    for rel, md_path in md_files:
        try:
            res = md_path.resolve(strict=True)
            content = res.read_text(encoding="utf-8", errors="replace")
        except (RuntimeError, OSError) as exc:
            code = "symlink_loop" if isinstance(exc, RuntimeError) else _os_err(exc)
            errors.append(f"{rel}:1: 无法读取文档内容（{code}）")
            continue
        texts[rel] = content
        line_cache[res] = len(content.splitlines())
        targets = links.setdefault(rel, set())
        for lineno, line in _non_fenced(content):
            cleaned = INLINE_CODE_RE.sub(" ", line)
            raws = [(m.group(1) or m.group(2)).strip() for m in INLINE_LINK_RE.finditer(cleaned)]
            raws.extend((m.group(1) or m.group(2)).strip() for m in REF_LINK_RE.finditer(cleaned))
            for raw in raws:
                target, lerr = _validate_link(raw, md_path, root, line_cache)
                if lerr:
                    errors.append(f"{rel}:{lineno}: {lerr}")
                elif target:
                    targets.add(target)

    for rel in ("AGENTS.md", *SHARED_DOCS, *SHARED_SKILLS, *ADAPTERS, "platform/architecture.md"):
        if rel not in texts:
            errors.append(f"{rel}:1: 文件缺失")
        elif not texts[rel].strip():
            errors.append(f"{rel}:1: 文档为空")

    if "AGENTS.md" in texts:
        nf = _non_fenced(texts["AGENTS.md"])
        body = "\n".join(ln for _, ln in nf)
        visible = "\n".join(INLINE_CODE_RE.sub(" ", ln) for _, ln in nf)
        if SUPREME_PRINCIPLE not in visible:
            errors.append("AGENTS.md:1: 缺少最高技术原则原文（不可藏于代码块）")
        for tok in SAFETY_TOKENS:
            if tok not in body:
                errors.append(f"AGENTS.md:1: 缺少安全红线关键词 '{tok}'")
        for doc in ("platform/architecture.md", "docs/index.md"):
            if doc not in links["AGENTS.md"]:
                errors.append(f"AGENTS.md:1: 缺少指向 '{doc}' 的相对链接")

    for rel in ADAPTERS:
        if rel in texts and "AGENTS.md" not in links[rel]:
            if not any(AT_AGENTS_RE.search(INLINE_CODE_RE.sub(" ", ln)) for _, ln in _non_fenced(texts[rel])):
                errors.append(f"{rel}:1: 适配入口未指向 AGENTS.md")

    if "docs/index.md" in links:
        idx_links = links["docs/index.md"]
        for rel in SHARED_DOCS[1:]:
            if rel not in idx_links:
                errors.append(f"docs/index.md:1: 缺少指向 '{rel}' 的导航链接")
        top_nav = idx_links | links.get("AGENTS.md", set())
        for rel in SHARED_SKILLS:
            if rel not in top_nav:
                errors.append(f"docs/index.md:1: 顶层导航缺少指向 '{rel}' 的链接")

    layers: object = None
    _, raw_man, man_err = _read_regular_file(root / "platform/manifest.json", root=root, want_bytes=True)
    if man_err is None and raw_man is not None:
        try:
            parsed = json.loads(raw_man.decode("utf-8"))
            if isinstance(parsed, dict):
                layers = parsed.get("layers")
        except (UnicodeDecodeError, ValueError):
            layers = None

    if not isinstance(layers, dict) or not layers:
        errors.append("platform/manifest.json:1: 缺少有效 layers 对象")
    elif "platform/architecture.md" in texts:
        arch_lines = _non_fenced(texts["platform/architecture.md"])
        stack_ln = [n for n, ln in arch_lines if HEADING_RE.match(ln) and STACK_HEADING_RE.search(ln)]
        inv_ln = [n for n, ln in arch_lines if HEADING_RE.match(ln) and INV_HEADING_RE.search(ln)]
        stack_only = [n for n in stack_ln if n not in set(inv_ln)]
        inv_only = [n for n in inv_ln if n not in set(stack_ln)]
        if not stack_ln and not inv_ln:
            errors.append("platform/architecture.md:1: 缺少独立的 System Stack 与 Engineering Invariants 标题")
        elif not stack_ln:
            errors.append(f"platform/architecture.md:{inv_ln[0]}: 缺少独立的 System Stack 标题")
        elif not inv_ln:
            errors.append(f"platform/architecture.md:{stack_ln[0]}: 缺少独立的 Engineering Invariants 标题")
        elif not stack_only or not inv_only:
            errors.append(f"platform/architecture.md:{stack_ln[0]}: System Stack 与 Engineering Invariants 须拆分为独立标题")

        doc_layers: dict[str, int] = {}
        for n, ln in arch_lines:
            for m in LAYER_KEY_RE.finditer(ln):
                doc_layers.setdefault(m.group(0), n)
        inv_anchor = inv_ln[0] if inv_ln else 1
        for key in sorted(set(layers) ^ set(doc_layers)):
            if key in layers:
                errors.append(f"platform/architecture.md:{inv_anchor}: 缺少清单 layer 键 '{key}'")
            else:
                errors.append(f"platform/architecture.md:{doc_layers[key]}: 引用了清单不存在的 layer 键 '{key}'")

    return errors, f"{len(md_files)} markdown files, navigation/adapters/layers OK"


def _git_summary(root: pathlib.Path) -> dict[str, object]:
    unknown: dict[str, object] = {"commit_sha": "unknown", "dirty": None, "status": "unknown"}
    if not _has_git(root):
        return unknown
    st = _git(root, "status", "--porcelain", "--untracked-files=normal")
    if st is None or st.returncode != 0:
        return unknown
    dirty = bool(st.stdout.strip())
    head = _git(root, "rev-parse", "--verify", "HEAD")
    if head is None or head.returncode != 0:
        return {"commit_sha": "unknown", "dirty": dirty, "status": "unknown"}
    sha = head.stdout.strip().lower()
    if not SHA40_RE.fullmatch(sha):
        return {"commit_sha": "unknown", "dirty": dirty, "status": "unknown"}
    return {"commit_sha": sha, "dirty": dirty, "status": "ok"}


def collect_evidence(
    repo_root: pathlib.Path | str,
    artifact: pathlib.Path | str | None = None,
) -> tuple[dict[str, object] | None, str | None]:
    root, root_err = _resolve_root(repo_root)
    if root_err or root is None:
        return None, f"repo_root_{root_err}"

    man_sha, man_bytes, man_err = _read_regular_file(root / "platform/manifest.json", root=root, want_bytes=True)
    if man_err or man_sha is None or man_bytes is None:
        return None, "missing_manifest" if man_err == "not_found" else f"manifest_{man_err or 'unreadable'}"

    plist_sha, _, plist_err = _read_regular_file(root / "efi/reference/OC/config.plist", root=root)
    if plist_err or plist_sha is None:
        return None, "missing_reference_config_plist" if plist_err == "not_found" else f"reference_config_plist_{plist_err or 'unreadable'}"

    try:
        manifest = json.loads(man_bytes.decode("utf-8"))
        if not isinstance(manifest, dict):
            return None, "invalid_manifest_json"
    except (UnicodeDecodeError, ValueError):
        return None, "invalid_manifest_json"

    art_sha: str | None = None
    if artifact is not None:
        art_sha, _, art_err = _read_regular_file(artifact)
        if art_err or art_sha is None:
            return None, f"artifact_{art_err or 'unreadable'}"

    meta = manifest.get("platform") if isinstance(manifest.get("platform"), dict) else {}
    raw_board = meta.get("board")
    board = raw_board if isinstance(raw_board, str) and BOARD_RE.fullmatch(raw_board) else "unknown"
    raw_os = meta.get("os_baseline")
    m_os = OS_BASELINE_RE.fullmatch(raw_os) if isinstance(raw_os, str) else None
    os_baseline = f"macOS {m_os.group(1)} {m_os.group(2)} ({m_os.group(3)})" if m_os else "unknown"
    os_build = m_os.group(3) if m_os else "unknown"

    payload: dict[str, object] = {
        "schema_version": 1,
        "scope": "reference",
        "hardware_verified": False,
        "verification_status": "unverified_reference_only",
        "git": _git_summary(root),
        "digests": {
            "manifest_sha256": man_sha,
            "reference_config_plist_sha256": plist_sha,
        },
        "target": {
            "board": board,
            "os_baseline": os_baseline,
            "os_build": os_build,
        },
    }
    if art_sha is not None:
        payload["artifact"] = {"sha256": art_sha}
    return payload, None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="FLMH read-only docs checker and redacted evidence baseline")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_docs = sub.add_parser("docs")
    p_docs.add_argument("repo_root", type=str, nargs="?", default=None)
    p_ev = sub.add_parser("evidence")
    p_ev.add_argument("--repo", type=str, default=None, help=argparse.SUPPRESS)
    p_ev.add_argument("--artifact", type=str, default=None)

    args = parser.parse_args(argv)
    if args.cmd == "docs":
        errors, summary = check_docs(DEFAULT_ROOT if args.repo_root is None else args.repo_root)
        if errors:
            print("FAIL: docs:\n" + "\n".join(f"  - {e}" for e in errors), file=sys.stderr)
            return 1
        print(f"PASS: docs ({summary})")
        return 0

    payload, err = collect_evidence(DEFAULT_ROOT if args.repo is None else args.repo, artifact=args.artifact)
    if err or payload is None:
        print(f"ERROR: evidence failed ({err})", file=sys.stderr)
        return 1
    print(json.dumps(payload, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
