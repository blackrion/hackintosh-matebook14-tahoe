"""Compile native test harnesses once per input. Always execute the assertions."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import tempfile


WARN = ["-Wall", "-Wextra", "-Werror"]
SANITIZE = ["-fsanitize=address,undefined", "-fno-sanitize-recover=all"]
ARC = ["-fobjc-arc", "-framework", "Foundation"]


def headers(names):
    return "".join(f"#include <{name}>\n" for name in names.split())


def cache_dir() -> Path:
    default = Path(tempfile.gettempdir()) / f"flmh-native-{os.getuid()}"
    cache = Path(os.getenv("FLMH_TEST_CACHE") or default).absolute()
    cache.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = cache.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise PermissionError(f"Native test cache must be a private directory owned by you: {cache}")
    return cache


def run_native(tag: str, src_text: str, ext: str, flags: list[str],
               extra_files: dict[str, str] | None = None) -> str:
    compiler = "clang++" if ext == "cpp" else "clang"
    cc = shutil.which(compiler) or shutil.which("c++" if ext == "cpp" else "cc") or compiler
    compiler_stat = os.stat(cc)
    inputs = [cc, compiler_stat.st_mtime_ns, compiler_stat.st_size, os.getenv("DEVELOPER_DIR"),
              os.getenv("SDKROOT"), ext, flags, src_text, extra_files]
    key = hashlib.sha256(json.dumps(inputs, sort_keys=True).encode()).hexdigest()[:24]
    cache = cache_dir()
    exe = cache / f"{tag}_{key}"
    try:
        info = exe.lstat()
    except FileNotFoundError:
        # Build on the cache volume so publication is atomic even for a custom cache.
        with tempfile.TemporaryDirectory(dir=cache) as td:
            tmp = Path(td)
            for name, contents in (extra_files or {}).items():
                path = tmp / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(contents, encoding="utf-8")
            src = tmp / f"test_{tag}.{ext}"
            src.write_text(src_text, encoding="utf-8")
            binary = tmp / "test"
            subprocess.run([cc, *flags, f"-I{tmp}", str(src), "-o", str(binary)], check=True)
            binary.chmod(0o700)
            binary.replace(exe)
    else:
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
            raise PermissionError(f"Unsafe cached test binary: {exe}")
    p = subprocess.run([str(exe)], capture_output=True, text=True)
    if p.returncode:
        raise RuntimeError(f"{tag} failed (rc={p.returncode}):\n{p.stdout}\n{p.stderr}")
    return p.stdout.strip()
