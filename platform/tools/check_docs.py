#!/usr/bin/env python3
"""Validate repository Markdown links without following paths outside the tree."""
from __future__ import annotations

import argparse
import os
import pathlib
import posixpath
import re
import subprocess
import sys
import urllib.parse

DEFAULT_ROOT = pathlib.Path(__file__).resolve().parents[2]
DOC_DIRS = ("docs", "efi", "platform", "subsystems", "workspace",
            ".agents/skills", ".claude/skills")
RULES = ".cursor/rules"

INLINE_CODE_RE = re.compile(r"(`+)(?!`)(.+?)(?<!`)\1(?!`)")
INLINE_LINK_RE = re.compile(r"\[[^\]\n]+\]\(\s*(?:<([^>\n]+)>|([^\s)\n]+))(?:\s+[^)\n]*)?\)")
REF_LINK_RE = re.compile(r"^\s*\[[^\]\n]+\]:\s*(?:<([^>\n]+)>|(\S+))")
SCHEME_RE = re.compile(r"^([A-Za-z][A-Za-z0-9+.-]*):")
LINE_FRAG_RE = re.compile(r"^L(\d+)(?:-L?(\d+))?$")


def markdown(root):
    if (root / ".git").exists():
        files = subprocess.check_output(
            ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard",
             "--", "*.md", f":(glob){RULES}/**/*.mdc"], cwd=root)
        for rel in sorted(set(os.fsdecode(files).split("\0"))):
            if rel and not rel.startswith("platform/reports/") and os.path.lexists(root / rel):
                yield root / rel
    else:
        yield from root.glob("*.md")
        for folder in (*DOC_DIRS, RULES):
            base = root / folder
            if base.parent.is_symlink() or base.is_symlink():
                continue
            for path in base.rglob("*.mdc" if folder == RULES else "*.md"):
                if not path.relative_to(root).as_posix().startswith("platform/reports/"):
                    yield path


def _non_fenced(text):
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
            yield lineno, line


def validate(raw, md, root, cache):
    if not raw or raw.startswith("#"):
        return
    if SCHEME_RE.match(raw):
        if raw.lower().startswith("file:"):
            return "禁止使用 file: 本机链接"
        return
    path, _, frag = raw.partition("#")
    path = urllib.parse.unquote(path.split("?", 1)[0]).strip()
    if not path:
        return
    if path.startswith("/") or "\0" in path or path.lower().startswith("file:"):
        return "禁止使用绝对路径或非法链接"
    norm = posixpath.normpath(posixpath.join(md.parent.relative_to(root).as_posix(), path))
    if norm == ".." or norm.startswith("../"):
        return "链接越出仓库范围"
    try:
        target = (md.parent / path).resolve(strict=True)
        if not target.is_relative_to(root):
            return "链接指向仓库外符号链接"
        match = LINE_FRAG_RE.fullmatch(frag)
        if match:
            if not target.is_file():
                return "不能对非文件目标使用行号锚点"
            start, end = int(match[1]), int(match[2] or match[1])
            if not 1 <= start <= end:
                return "无效行号范围"
            if target not in cache:
                cache[target] = len(target.read_bytes().splitlines())
            if end > cache[target]:
                return "行号超出目标范围"
    except (OSError, RuntimeError, ValueError):
        return "失效链接"


def check_docs(repo_root):
    errors, cache = [], {}
    try:
        root = pathlib.Path(repo_root).resolve(strict=True)
        if not root.is_dir():
            raise NotADirectoryError
        files = list(markdown(root))
    except (TypeError, ValueError, RuntimeError, OSError, subprocess.CalledProcessError):
        return ["repo_root: 无效的仓库根目录或文件列表"], "0 markdown files"

    for md in files:
        rel = md.relative_to(root)
        try:
            src = md.resolve(strict=True)
            if not src.is_relative_to(root) or not src.is_file():
                raise ValueError
            content = src.read_text(encoding="utf-8", errors="replace")
        except (ValueError, OSError, RuntimeError):
            errors.append(f"{rel}:1: 无法读取仓库内文档")
            continue
        for number, line in _non_fenced(content):
            line = INLINE_CODE_RE.sub(" ", line)
            for pattern in (INLINE_LINK_RE, REF_LINK_RE):
                for match in pattern.finditer(line):
                    raw = (match[1] or match[2]).strip()
                    error = validate(raw, md, root, cache)
                    if error:
                        errors.append(f"{rel}:{number}: {error} '{raw}'")
    return errors, f"{len(files)} markdown files"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cmd", choices=["docs"])
    parser.add_argument("repo_root", nargs="?", default=DEFAULT_ROOT)
    errors, summary = check_docs(parser.parse_args(argv).repo_root)
    for error in errors:
        print(error, file=sys.stderr)
    print(f"{'FAIL' if errors else 'PASS'}: docs: {summary}")
    return int(bool(errors))


if __name__ == "__main__":
    raise SystemExit(main())
