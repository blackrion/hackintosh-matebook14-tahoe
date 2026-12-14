"""Compile native test harnesses once per input. Always execute the assertions."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile


def run_native(tag: str, src_text: str, ext: str, flags: list[str],
               extra_files: dict[str, str] | None = None) -> str:
    compiler = "clang++" if ext == "cpp" else "clang"
    cc = shutil.which(compiler) or shutil.which("c++" if ext == "cpp" else "cc") or compiler
    stat = os.stat(cc)
    inputs = [cc, stat.st_mtime_ns, stat.st_size, os.getenv("DEVELOPER_DIR"),
              os.getenv("SDKROOT"), ext, flags, src_text, extra_files]
    key = hashlib.sha256(json.dumps(inputs, sort_keys=True).encode()).hexdigest()[:24]
    cache = Path(os.getenv("FLMH_TEST_CACHE", f"/tmp/flmh-test-cache-{os.getuid()}")).resolve()
    cache.mkdir(parents=True, exist_ok=True)
    exe = cache / f"{tag}_{key}"
    if not exe.is_file():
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
            binary.replace(exe)
    p = subprocess.run([str(exe)], capture_output=True, text=True)
    if p.returncode:
        raise RuntimeError(f"{tag} failed (rc={p.returncode}):\n{p.stdout}\n{p.stderr}")
    return p.stdout.strip()
