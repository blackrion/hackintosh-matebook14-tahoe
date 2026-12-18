#!/usr/bin/env python3
"""Build x86_64 Mesa ANV with a two-pass link to eliminate flat weak imports."""
from pathlib import Path
import hashlib
import os
import re
import shutil
import subprocess
import sys
_TOOLS_DIR = str(Path(__file__).resolve().parents[2] / "platform" / "tools")
if _TOOLS_DIR not in sys.path:
    sys.path.insert(0, _TOOLS_DIR)
from _ci_lib import (
    apply_patch_series, build_libdrm_meson, codesign_bundle, find_sdk, git_shallow_clone,
    manifest_patches, manifest_upstream, run, toolchain_info, verify_macho_dylib, write_report,
    write_x86_64_cross_ini, zip_and_sha256,
)
ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
import build_libdrm_flmh as libdrm
CACHE = Path(os.environ.get("FLMH_GRAPHICS_CACHE", ROOT)).resolve()
WORK = CACHE / "build_mesa_anv"
WTL_DIR, DRM_DIR, MESA_DIR, SPIRV_DIR = WORK / "WTLIntelGfx", WORK / "drm", WORK / "mesa", WORK / "SPIRV-LLVM-Translator"
HOST_PREFIX, SPIRV_PREFIX, TARGET_PREFIX, SDK_PC = WORK / "host", WORK / "spirv-llvm", WORK / "prefix", WORK / "sdk-pc"
DIST = CACHE / "dist"

WTL_REPO, WTL_XENEXT_REV = manifest_upstream("wtl_intel_gfx_xenext")
DRM_REPO, DRM_REV = manifest_upstream("libdrm")
MESA_REPO, MESA_REV = manifest_upstream("mesa")
SPIRV_LLVM_REPO, SPIRV_LLVM_TAG = manifest_upstream("spirv_llvm_translator")
MESA_PATCHES = manifest_patches("mesa_anv")
VIDEO_PATCH = next(p for p in MESA_PATCHES if p.name == "mesa-anv-video-decode.patch")
VIDEO_CODECS = ("h264dec", "h265dec", "av1dec", "vp9dec", "h264enc", "h265enc", "av1enc")
INSTALL_ID = "@loader_path/libvulkan_intel.dylib"
LIBDRM_INSTALL_ID = "@loader_path/libdrm.2.dylib"
REQUIRED_EXPORTS = {
    "_vk_icdGetInstanceProcAddr", "_vk_icdGetPhysicalDeviceProcAddr",
    "_vk_icdNegotiateLoaderICDInterfaceVersion", "_anv_xemtl_cmd_exclusive", "_anv_xemtl_cmd_use_memory",
    "_anv_xemtl_memory_explicit", "_anv_xemtl_stats", "_anv_xemtl_trim_bo_cache",
}
REQUIRED_STRINGS = [
    b"Mesa 26.3.0-devel", b"a blank object takes its place", b"cannot be wired, import refused",
    b"ANV_NO_VIDEO", b"VK_KHR_video_encode_h265", b"VK_KHR_video_encode_h264",
    b"a DPB slot index at or above", b"ANV_BO_POOL_BUCKET_MAX", b"ANV_DARWIN_SMALL_INIT",
]
MESA_COMMON_OFF = [
    "-Dgallium-drivers=", "-Dplatforms=", "-Dtools=", "-Dvulkan-layers=",
    "-Dopengl=false", "-Dbuild-tests=false", "-Dgallium-rusticl=false",
    *(f"-D{d}=disabled" for d in (
        "gles1", "gles2", "egl", "glx", "glvnd", "zstd",
        "libunwind", "lmsensors", "valgrind", "xlib-lease",
    )),
]

def parse_flat_weak_imports(dyld_fixups_text: str) -> set[str]:
    """Extract C symbol names (leading '_' stripped) of <flat-namespace> [weak-import] binds."""
    pat = re.compile(r"bind\s+<flat-namespace>/_([A-Za-z0-9_$.]+)\s+\[weak-import\]")
    return {m.group(1) for line in dyld_fixups_text.splitlines() if (m := pat.search(line))}

def rewrite_entrypoints_zero_weak(build_dir: Path, undef_syms: set[str]) -> tuple[int, int]:
    """Replace undefined weak entrypoint references in generated *_entrypoints.c with NULL."""
    files_touched = replacements = 0
    assign_pat = re.compile(r"(\.[A-Za-z0-9_]+\s*=\s*(?:\([^)]+\)\s*)?)([A-Za-z_][A-Za-z0-9_]*)(\s*,)")
    for cfile in sorted(build_dir.rglob("*_entrypoints.c")):
        txt = cfile.read_text(encoding="utf-8")
        file_hits = 0

        def _sub(m: re.Match) -> str:
            nonlocal file_hits
            if m.group(2) in undef_syms:
                file_hits += 1
                return f"{m.group(1)}NULL{m.group(3)}"
            return m.group(0)

        new_txt = assign_pat.sub(_sub, txt)
        if file_hits:
            cfile.write_text(new_txt, encoding="utf-8")
            files_touched += 1
            replacements += file_hits
            print(f"  zeroed {file_hits} undefined weak entries in {cfile.relative_to(build_dir)}")
    return files_touched, replacements

def strip_darwin_b_lundef_override(meson_file: Path) -> None:
    """Remove mesa-macos.patch's darwin b_lundef=false override so ld64 enforces strict two-level link."""
    txt = meson_file.read_text(encoding="utf-8")
    pat = re.compile(
        r"^\s*# macOS: the generated entrypoint tables reference every Vulkan entrypoint weakly;[^\n]*\n"
        r"\s*# wants a definition at link time[^\n]*\n"
        r"\s*override_options\s*:\s*\['b_lundef=@0@'\.format\([^\n]*\)\],\n", re.M,
    )
    new_txt, n = pat.subn("", txt)
    assert n == 1, f"Expected 1 darwin b_lundef override in {meson_file}, removed {n}"
    meson_file.write_text(new_txt, encoding="utf-8")

def find_brew_llvm20() -> Path:
    if os.environ.get("LLVM_CONFIG"):
        return Path(os.environ["LLVM_CONFIG"]).resolve(strict=True)
    for cand in (Path("/opt/homebrew/opt/llvm@20/bin/llvm-config"), Path("/usr/local/opt/llvm@20/bin/llvm-config")):
        if cand.is_file():
            return cand
    p = Path(subprocess.check_output(["brew", "--prefix", "llvm@20"], text=True).strip()) / "bin" / "llvm-config"
    assert p.is_file(), f"llvm@20 llvm-config not found at {p}"
    return p

def build_spirv_llvm_translator(llvm_config: Path, sdk: Path, jobs: int) -> None:
    if (SPIRV_PREFIX / "lib" / "pkgconfig" / "LLVMSPIRVLib.pc").is_file():
        print("Reusing built SPIRV-LLVM-Translator")
        return
    if SPIRV_DIR.exists():
        shutil.rmtree(SPIRV_DIR)
    run(["git", "clone", "--depth", "1", "--branch", SPIRV_LLVM_TAG, SPIRV_LLVM_REPO, str(SPIRV_DIR)])
    llvm_cmakedir = subprocess.check_output([str(llvm_config), "--cmakedir"], text=True).strip()
    bdir = SPIRV_DIR / "build"
    shutil.rmtree(bdir, ignore_errors=True)
    run(["cmake", "-S", str(SPIRV_DIR), "-B", str(bdir), "-G", "Ninja", "-DCMAKE_BUILD_TYPE=Release",
         f"-DCMAKE_INSTALL_PREFIX={SPIRV_PREFIX}", f"-DLLVM_DIR={llvm_cmakedir}",
         "-DLLVM_INCLUDE_TESTS=OFF", f"-DCMAKE_OSX_SYSROOT={sdk}"])
    run(["ninja", "-C", str(bdir), f"-j{jobs}"])
    run(["cmake", "--install", str(bdir)])
    assert (SPIRV_PREFIX / "lib" / "pkgconfig" / "LLVMSPIRVLib.pc").is_file()

def build_target_libdrm(wtl_patches: Path, sdk: Path, jobs: int) -> None:
    git_shallow_clone(DRM_DIR, DRM_REPO, rev=DRM_REV)
    libdrm.apply_libdrm_patches(DRM_DIR, wtl_patches)
    cross_ini = write_x86_64_cross_ini(WORK / "x86_64-darwin-drm.ini", min_ver="13.0")
    build_libdrm_meson(DRM_DIR, TARGET_PREFIX, cross_ini, sdk, jobs=jobs)
    assert (TARGET_PREFIX / "lib" / "pkgconfig" / "libdrm.pc").is_file()

def build_host_mesa_clc(llvm_config: Path, sdk: Path, jobs: int) -> None:
    if (HOST_PREFIX / "bin" / "mesa_clc").is_file() and (HOST_PREFIX / "bin" / "vtn_bindgen2").is_file():
        print("Reusing built host mesa_clc + vtn_bindgen2")
        return
    llvm_lib = subprocess.check_output([str(llvm_config), "--libdir"], text=True).strip()
    native_ini = WORK / "native-llvm.ini"
    native_ini.write_text(f"[binaries]\nllvm-config = '{llvm_config}'\ncmake = 'false'\n", encoding="utf-8")
    brew_prefix = subprocess.check_output(["brew", "--prefix"], text=True).strip()
    env = {**os.environ, "SDKROOT": str(sdk), "PKG_CONFIG_PATH": ":".join([
        str(SPIRV_PREFIX / "lib" / "pkgconfig"), os.environ.get("SPIRV_TOOLS_PC", f"{brew_prefix}/opt/spirv-tools/lib/pkgconfig"),
        f"{brew_prefix}/lib/pkgconfig",
    ])}
    env.pop("MACOSX_DEPLOYMENT_TARGET", None)
    env.pop("PKG_CONFIG_LIBDIR", None)
    bdir = MESA_DIR / "build-host"
    shutil.rmtree(bdir, ignore_errors=True)
    run(["meson", "setup", str(bdir), str(MESA_DIR), "--native-file", str(native_ini), f"--prefix={HOST_PREFIX}",
         "-Dbuildtype=release", "-Dmesa-clc=enabled", "-Dinstall-mesa-clc=true",
         "-Dllvm=enabled", "-Dshared-llvm=enabled", "-Dvulkan-drivers=", "-Dexpat=disabled",
         f"-Dc_link_args=-Wl,-rpath,{llvm_lib}", f"-Dcpp_link_args=-Wl,-rpath,{llvm_lib}", *MESA_COMMON_OFF], env=env)
    run(["ninja", "-C", str(bdir), f"-j{jobs}"], env=env)
    run(["meson", "install", "-C", str(bdir)], env=env)
    run([str(HOST_PREFIX / "bin" / "mesa_clc"), "--help"], env=env)

def main() -> None:
    WORK.mkdir(parents=True, exist_ok=True)
    DIST.mkdir(parents=True, exist_ok=True)
    assert all(p.is_file() for p in MESA_PATCHES), f"Missing patches under {ROOT / 'patches'}"
    sdk = find_sdk()
    jobs = max(2, os.cpu_count() or 4)
    llvm_config = find_brew_llvm20()
    print(f"SDK={sdk} jobs={jobs} llvm-config={llvm_config}")
    wtl_sha = git_shallow_clone(WTL_DIR, WTL_REPO, rev=WTL_XENEXT_REV, sparse_paths=["userland/patches"])
    wtl_patches = WTL_DIR / "userland" / "patches"
    build_spirv_llvm_translator(llvm_config, sdk, jobs)
    build_target_libdrm(wtl_patches, sdk, jobs)
    mesa_sha = git_shallow_clone(MESA_DIR, MESA_REPO, rev=MESA_REV)
    apply_patch_series(MESA_DIR, [wtl_patches / "mesa-macos.patch", wtl_patches / "mesa-xegfx.patch"], use_git=True)
    apply_patch_series(MESA_DIR, MESA_PATCHES, use_git=False)
    build_host_mesa_clc(llvm_config, sdk, jobs)
    SDK_PC.mkdir(parents=True, exist_ok=True)
    (SDK_PC / "expat.pc").write_text(
        "Name: expat\nDescription: expat from macOS SDK\nVersion: 2.7.1\nLibs: -lexpat\nCflags:\n", encoding="utf-8"
    )
    pkg_cfg = shutil.which("pkg-config") or "pkg-config"
    pc_libdir = f"{TARGET_PREFIX / 'lib' / 'pkgconfig'}:{SDK_PC}"
    cross_ini = write_x86_64_cross_ini(
        WORK / "x86_64-darwin-mesa.ini", min_ver="14.4", cpp_flags=True,
        binaries={
            "pkg-config": f"'{pkg_cfg}'", "cmake": "'false'", "llvm-config": "'false'",
            "mesa_clc": f"'{HOST_PREFIX / 'bin' / 'mesa_clc'}'",
            "vtn_bindgen2": f"'{HOST_PREFIX / 'bin' / 'vtn_bindgen2'}'",
        },
        properties={"pkg_config_libdir": f"'{pc_libdir}'"},
    )
    env = {**os.environ, "SDKROOT": str(sdk), "MACOSX_DEPLOYMENT_TARGET": "14.4",
           "PATH": f"{HOST_PREFIX / 'bin'}:{os.environ.get('PATH', '')}", "PKG_CONFIG_LIBDIR": pc_libdir}
    env.pop("PKG_CONFIG_PATH", None)
    bdir = MESA_DIR / "build-x86_64"
    shutil.rmtree(bdir, ignore_errors=True)
    # XML config embeds the installation prefix. This target is linked only,
    # never installed by Meson. Keep the private build directory out of drirc.
    run(["meson", "setup", str(bdir), str(MESA_DIR), "--cross-file", str(cross_ini),
         "--prefix=/usr", "--libdir=lib", "-Dbuildtype=release", "-Db_ndebug=true",
         "-Dvulkan-drivers=intel", "-Dllvm=disabled", "-Dmesa-clc=system", "-Dprecomp-compiler=auto",
         "-Dgbm=disabled", "-Dexpat=enabled", f"-Dvideo-codecs={','.join(VIDEO_CODECS)}", *MESA_COMMON_OFF], env=env)
    # Pass 1: discover every undefined weak entrypoint
    target_rel = "src/intel/vulkan/libvulkan_intel.dylib"
    run(["ninja", "-C", str(bdir), f"-j{jobs}", target_rel], env=env)
    pass1_dylib = bdir / target_rel
    undef_syms = parse_flat_weak_imports(subprocess.check_output(["dyld_info", "-fixups", str(pass1_dylib)], text=True))
    print(f"Pass 1 discovered {len(undef_syms)} undefined <flat-namespace> [weak-import] symbols")
    assert len(undef_syms) >= 5000, f"Unexpectedly few weak imports in Pass 1: {len(undef_syms)}"
    # Pass 2: strict two-level namespace + zero undefined weak entries
    strip_darwin_b_lundef_override(MESA_DIR / "src" / "intel" / "vulkan" / "meson.build")
    run(["meson", "setup", "--reconfigure", str(bdir), str(MESA_DIR)], env=env)
    files_touched, replacements = rewrite_entrypoints_zero_weak(bdir, undef_syms)
    print(f"Pass 2 rewrote {replacements} entrypoint slots across {files_touched} generated files")
    assert files_touched >= 1 and replacements >= len(undef_syms) - 32
    for ofile in bdir.rglob("*_entrypoints.c.o"):
        ofile.unlink()
    run(["ninja", "-C", str(bdir), f"-j{jobs}", target_rel], env=env)
    stage_dir = WORK / "mesa-anv-flmh-zero-weak"
    stage_dir.mkdir(parents=True, exist_ok=True)
    dylib = stage_dir / "libvulkan_intel.dylib"
    shutil.copy2(pass1_dylib, dylib)
    run(["install_name_tool", "-id", INSTALL_ID, str(dylib)])
    for line in subprocess.check_output(["otool", "-L", str(dylib)], text=True).splitlines()[1:]:
        dep = line.strip().split(" ", 1)[0]
        if dep.endswith("libdrm.2.dylib") and dep != LIBDRM_INSTALL_ID:
            run(["install_name_tool", "-change", dep, LIBDRM_INSTALL_ID, str(dylib)])
    # Meson also emits an absolute LC_RPATH for the target prefix. All
    # non-system dependencies above now resolve directly via @loader_path.
    commands = subprocess.check_output(["otool", "-l", str(dylib)], text=True)
    for path in re.findall(r"cmd LC_RPATH\s+cmdsize \d+\s+path (.+?) \(offset \d+\)", commands):
        if Path(path) == TARGET_PREFIX / "lib":
            run(["install_name_tool", "-delete_rpath", path, str(dylib)])
    codesign_bundle(dylib)
    raw, exports = verify_macho_dylib(
        dylib, INSTALL_ID, REQUIRED_EXPORTS, REQUIRED_STRINGS, required_deps=(LIBDRM_INSTALL_ID,),
        forbidden_substrings=("/opt/homebrew", "/usr/local", str(WORK)),
    )
    assert str(WORK).encode() not in raw, "Private build path in ANV image"
    assert "LC_DYLD_CHAINED_FIXUPS" in subprocess.check_output(["otool", "-l", str(dylib)], text=True)
    pass2_fixups = subprocess.check_output(["dyld_info", "-fixups", str(dylib)], text=True)
    rem_flat = parse_flat_weak_imports(pass2_fixups)
    weak_lines = [ln for ln in pass2_fixups.splitlines() if "[weak-import]" in ln]
    flat_lines = [ln for ln in pass2_fixups.splitlines() if "<flat-namespace>" in ln]
    non_weak_binds = [ln for ln in pass2_fixups.splitlines() if " bind " in ln and "[weak-import]" not in ln]
    assert len(rem_flat) == 0 and len(flat_lines) == 0 and len(weak_lines) <= 16, (
        f"Remaining flat/excess weak binds: rem={len(rem_flat)} weak={len(weak_lines)} flat={len(flat_lines)}"
    )
    zip_sha = zip_and_sha256(stage_dir, DIST / "libvulkan_intel-flmh-zero-weak.zip")
    write_report(
        DIST / "MESA-ANV-REPORT.json",
        {
            "mesa_sha": mesa_sha, "wtl_sha": wtl_sha, "drm_rev": DRM_REV,
            "install_id": INSTALL_ID, "libdrm_install_id": LIBDRM_INSTALL_ID,
            "sdk_used": str(sdk), "toolchain": toolchain_info(sdk),
            "binary_size": len(raw), "binary_sha256": hashlib.sha256(raw).hexdigest(), "zip_sha256": zip_sha,
            "pass1_flat_weak_imports": len(undef_syms), "pass2_entrypoint_slots_zeroed": replacements,
            "pass2_files_rewritten": files_touched, "pass2_flat_weak_imports": len(rem_flat), "weak_lines": len(weak_lines),
            "pass2_non_weak_binds": len(non_weak_binds), "has_chained_fixups": True,
            "exported_symbol_count": len(exports), "video_codecs": list(VIDEO_CODECS),
            "required_strings_verified": [s.decode("utf-8") for s in REQUIRED_STRINGS],
        },
        banner="=== MESA-ANV-REPORT.json ===",
    )

if __name__ == "__main__":
    main()
