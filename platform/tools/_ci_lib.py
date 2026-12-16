#!/usr/bin/env python3
"""Shared build, codesign, symbol-inspection, and packaging helpers for FLMH subsystem builders."""
from __future__ import annotations
import os
from pathlib import Path
from functools import lru_cache
import hashlib
import json
import re
import shutil
import subprocess

TOOLS_DIR = Path(__file__).resolve().parent
REPO_ROOT = TOOLS_DIR.parents[1]
MANIFEST_PATH = REPO_ROOT / "platform" / "manifest.json"


@lru_cache(maxsize=1)
def load_manifest() -> dict:
    if not MANIFEST_PATH.is_file():
        raise FileNotFoundError(f"Missing architecture manifest: {MANIFEST_PATH}")
    return json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))

def manifest_upstream(name: str) -> tuple[str, str]:
    up = load_manifest().get("upstreams", {}).get(name)
    if not isinstance(up, dict) or not up.get("rev"):
        raise KeyError(f"Upstream {name!r} missing from {MANIFEST_PATH}")
    url = str(up.get("url") or f"https://github.com/{up['repo']}.git")
    return url, str(up["rev"])

def manifest_rev(name: str) -> str:
    return manifest_upstream(name)[1]

def manifest_url(name: str) -> str:
    return manifest_upstream(name)[0]

def manifest_patches(group: str) -> tuple[Path, ...]:
    items = load_manifest().get("patches", {}).get(group)
    if not isinstance(items, list) or not items:
        raise KeyError(f"Patch group {group!r} missing or empty in {MANIFEST_PATH}")
    paths = tuple(REPO_ROOT / rel for rel in items)
    missing = [str(p) for p in paths if not p.is_file()]
    if missing:
        raise FileNotFoundError(f"Missing patch(es) for group {group!r}: {missing}")
    return paths

def apply_patch_series(target_dir: Path, patches: tuple[Path, ...] | list[Path], *, use_git: bool = False) -> None:
    for patch_path in patches:
        if not patch_path.is_file():
            raise RuntimeError(f"Missing patch: {patch_path}")
        if use_git:
            run(["git", "-C", str(target_dir), "apply", "--check", str(patch_path)])
            run(["git", "-C", str(target_dir), "apply", str(patch_path)])
        else:
            run(["patch", "--batch", "-N", "-p1", "-d", str(target_dir), "-i", str(patch_path)])
        print(f"Applied {patch_path.name}", flush=True)

def run(cmd, **kwargs):
    cwd = kwargs.get("cwd")
    suffix = f" (cwd={cwd})" if cwd else ""
    print("+", " ".join(str(c) for c in cmd) + suffix, flush=True)
    return subprocess.run(cmd, check=True, **kwargs)

def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()

def find_sdk() -> Path:
    candidates = []
    clt = Path("/Library/Developer/CommandLineTools/SDKs")
    for d in (clt, Path("/Applications/Xcode.app/Contents/Developer/Platforms/MacOSX.platform/Developer/SDKs")):
        if d.is_dir():
            candidates.extend(d / f"MacOSX{v}.sdk" for v in ("15.5", "15.4", "15.2", "15"))
            candidates.extend(sorted(d.glob("MacOSX15.*.sdk"), reverse=True))
    try:
        p = subprocess.check_output(["xcrun", "--sdk", "macosx", "--show-sdk-path"], text=True).strip()
        if p:
            candidates.append(Path(p))
    except Exception:
        pass
    candidates.append(clt / "MacOSX.sdk")
    for c in candidates:
        if (c / "System" / "Library" / "Frameworks" / "Kernel.framework" / "Headers").is_dir():
            print(f"Using SDKROOT={c}", flush=True)
            return c
    raise RuntimeError(f"Could not locate macOS SDK with Kernel.framework headers among {candidates}")

def codesign_bundle(path: Path, *, deep: bool = False):
    flags = ["--deep"] if deep else []
    run(["codesign", "--force", *flags, "--sign", "-", str(path)])
    run(["codesign", "--verify", "--strict", *flags, str(path)])

def nm_undef_symbols(binary: Path) -> list[str]:
    out = subprocess.check_output(["xcrun", "nm", "-u", str(binary)], text=True)
    return sorted({ln.strip() for ln in out.splitlines() if ln.strip() and not ln.strip().endswith(":")})

def macho_uuid(binary: Path) -> str:
    out = subprocess.check_output(["otool", "-l", str(binary)], text=True)
    m = re.search(r"\buuid\s+([0-9A-Fa-f-]+)", out)
    return m.group(1).upper() if m else ""

def toolchain_info(sdk: Path | None = None) -> dict[str, str]:
    info: dict[str, str] = {}
    for key, cmd in (
        ("clangVersion", ["xcrun", "clang++", "--version"]),
        ("macosProductVersion", ["sw_vers", "-productVersion"]),
        ("macosBuildVersion", ["sw_vers", "-buildVersion"]),
    ):
        try:
            info[key] = subprocess.check_output(cmd, text=True).splitlines()[0].strip()
        except Exception:
            info[key] = "unknown"
    if sdk is not None:
        info["sdkPath"] = str(sdk)
    return info

def zip_and_sha256(src: Path, zip_path: Path, *, cwd: Path | None = None, sequester: bool = False) -> str:
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    zip_path.unlink(missing_ok=True)
    flags = ["--sequesterRsrc"] if sequester else []
    run(["ditto", "-c", "-k", *flags, "--keepParent", str(src), str(zip_path)], cwd=cwd)
    return sha256_file(zip_path)

def write_report(path: Path, report: dict, banner: str | None = None):
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(report, indent=2) + "\n"
    path.write_text(text, encoding="utf-8")
    if banner:
        print(banner, flush=True)
    print(text, end="", flush=True)

def git_shallow_clone(dest: Path, url: str, rev: str | None = None, sparse_paths: list[str] | None = None,
                      *, recursive: bool = False) -> str:
    git = ["git", "-C", str(dest)]
    def resolve(ref):
        return subprocess.check_output([*git, "rev-parse", ref], text=True).strip()
    url = os.fspath(url)
    local = url.removeprefix("file://")
    if rev and (url.startswith("file://") or Path(local).is_dir()):
        subprocess.run(["git", "-C", local, "cat-file", "-e", f"{rev}^{{commit}}"], check=True)
    if dest.exists():
        shutil.rmtree(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    if rev and len(rev) == 40:
        dest.mkdir(parents=True, exist_ok=True)
        run(["git", "init", "-q", str(dest)])
        run([*git, "remote", "add", "origin", url])
        fetch_cmd = [*git, "fetch", "-q", "--depth", "1"]
        if sparse_paths:
            run([*git, "sparse-checkout", "init", "--cone"])
            run([*git, "sparse-checkout", "set", *sparse_paths])
            fetch_cmd.append("--filter=blob:none")
        run([*fetch_cmd, "origin", rev])
        run([*git, "checkout", "-q", "--force", "FETCH_HEAD"])
    elif rev:
        run(["git", "clone", url, str(dest)])
        run([*git, "checkout", rev])
    else:
        sparse = ["--filter=blob:none", "--sparse"] if sparse_paths else []
        run(["git", "clone", "--depth", "1", *sparse, url, str(dest)])
        if sparse_paths:
            run([*git, "sparse-checkout", "set", *sparse_paths])
    if recursive:
        run([*git, "submodule", "update", "--init", "--recursive"])
    sha = resolve("HEAD")
    if rev:
        if re.fullmatch(r"[0-9a-fA-F]{7,40}", rev):
            if not sha.lower().startswith(rev.lower()):
                raise RuntimeError(f"Pinned SHA mismatch for {dest.name}: checked out {sha} != expected {rev}")
        elif sha != resolve(f"{rev}^{{commit}}"):
            raise RuntimeError(f"Pinned ref mismatch for {dest.name}: checked out {sha} != {rev}")

    print(f"Checked out {dest.name} @ {sha}", flush=True)
    return sha

def write_x86_64_cross_ini(path: Path, *, min_ver="13.0", binaries=None, properties=None, cpp_flags=False) -> Path:
    bins = {"c": "'clang'", "cpp": "'clang++'", "objc": "'clang'", "ar": "'ar'", "strip": "'strip'"}
    bins.update(binaries or {})
    flags = f"['-arch', 'x86_64', '-mmacosx-version-min={min_ver}']"
    lines = ["[binaries]", *(f"{k} = {v}" for k, v in bins.items()), ""]
    if properties:
        lines += ["[properties]", *(f"{k} = {v}" for k, v in properties.items()), ""]
    opts = ["c_args", "cpp_args", "objc_args", "c_link_args", "cpp_link_args"] if cpp_flags else ["c_args", "c_link_args"]
    lines.extend(["[built-in options]", *(f"{k} = {flags}" for k in opts), "", "[host_machine]",
                  "system = 'darwin'", "cpu_family = 'x86_64'", "cpu = 'x86_64'", "endian = 'little'", ""])
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


LIBDRM_MESON_DISABLE_OPTS = [
    "-Dbuildtype=release",
    *(f"-D{d}=disabled" for d in (
        "intel", "amdgpu", "radeon", "nouveau", "vmwgfx", "omap", "exynos",
        "tegra", "vc4", "etnaviv", "cairo-tests", "man-pages", "valgrind",
    )),
    "-Dtests=false",
    "-Dinstall-test-programs=false",
]

def build_libdrm_meson(drm_dir: Path, prefix: Path, cross_ini: Path, sdk: Path, jobs: int | None = None) -> None:
    env = os.environ.copy()
    env.update(SDKROOT=str(sdk), MACOSX_DEPLOYMENT_TARGET="13.0", PKG_CONFIG_LIBDIR=str(prefix / "lib" / "pkgconfig"))
    env.pop("PKG_CONFIG_PATH", None)
    bdir = drm_dir / "build"
    if bdir.exists():
        shutil.rmtree(bdir)
    run(["meson", "setup", str(bdir), str(drm_dir), "--cross-file", str(cross_ini),
         f"--prefix={prefix}", "--libdir=lib", *LIBDRM_MESON_DISABLE_OPTS], env=env)
    run(["ninja", "-C", str(bdir), *([f"-j{jobs}"] if jobs else [])], env=env)
    run(["meson", "install", "-C", str(bdir)], env=env)

def verify_macho_dylib(dylib: Path, install_id: str, req_exports: set[str], req_strings: list[bytes],
                       *, required_deps=(), forbidden_substrings=("/opt/homebrew", "/usr/local")) -> tuple[bytes, set[str]]:
    archs = subprocess.check_output(["lipo", "-archs", str(dylib)], text=True).strip()
    if archs != "x86_64":
        raise RuntimeError(f"Expected x86_64 {dylib.name}, got {archs!r}")
    otool_l = subprocess.check_output(["otool", "-L", str(dylib)], text=True).strip()
    otool_deps = "\n".join(otool_l.splitlines()[1:])
    for dep in (install_id, *required_deps):
        if dep not in otool_deps:
            raise RuntimeError(f"Missing {dep} in otool -L:\n{otool_l}")
    for bad in forbidden_substrings:
        if bad in otool_deps:
            raise RuntimeError(f"Unexpected non-system dependency {bad!r} in otool -L:\n{otool_l}")
    nm_out = subprocess.check_output(["xcrun", "nm", "-gU", str(dylib)], text=True)
    exports = {ln.split()[2] for ln in nm_out.splitlines() if len(ln.split()) >= 3}
    missing_exp = sorted(req_exports - exports)
    if missing_exp:
        raise RuntimeError(f"Missing required exports in {dylib.name}: {missing_exp}")
    raw = dylib.read_bytes()
    missing_str = [s.decode("utf-8") for s in req_strings if s not in raw]
    if missing_str:
        raise RuntimeError(f"Missing required strings in {dylib.name}: {missing_str}")
    return raw, exports
