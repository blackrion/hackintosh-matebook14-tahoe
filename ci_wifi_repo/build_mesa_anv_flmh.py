#!/usr/bin/env python3
"""
Build libvulkan_intel.dylib (flmh-zero-weak) for HUAWEI MateBook 14 2024
(FLMH-XX-PCB, 8086:7D55, macOS 26 Tahoe).

Applies WTLIntelGfx Darwin+XeGfx patches, ArrowWhatever 0033 (explicit residency + SSBO/pointer push),
Fromnowon 0025 (dynamic SSBO push + bulk desc copy + slab parent mmap + 64K batch),
Fromnowon 0027 (mesa-anv-perf-fastpath.patch: lock-free residency + offscreen CCS_E fast clear),
hostptr-mesa.patch, Fromnowon 0031 (mesa-anv-video-decode.patch), and mesa-anv-bo-pool-cap.patch
(bounded per-bucket anv_bo_pool_free cache),
then performs a 2-pass zero-weak-import entrypoint relink (native LC_DYLD_CHAINED_FIXUPS).
"""
from pathlib import Path
import hashlib
import os
import re
import shutil
import subprocess

from _ci_lib import (
    build_libdrm_meson,
    codesign_bundle,
    find_sdk,
    git_shallow_clone,
    run,
    toolchain_info,
    verify_macho_dylib,
    write_report,
    write_x86_64_cross_ini,
    zip_and_sha256,
)

ROOT = Path(__file__).resolve().parent
WORK = ROOT / "build_mesa_anv"
WTL_DIR, DRM_DIR, MESA_DIR, SPIRV_DIR = WORK / "WTLIntelGfx", WORK / "drm", WORK / "mesa", WORK / "SPIRV-LLVM-Translator"
HOST_PREFIX, SPIRV_PREFIX, TARGET_PREFIX, SDK_PC = WORK / "host", WORK / "spirv-llvm", WORK / "prefix", WORK / "sdk-pc"
DIST = ROOT / "dist"

WTL_XENEXT_REV = "380043070b2a34c25f336b416832d3f0f89ac61d"
DRM_REV = "b97cbde15c5c3abfe44d78e8f57139e50f612fec"
MESA_REV = "bffd91947efc1932da99aca69fc540d6d4201b0c"
SPIRV_LLVM_TAG = "v20.1.19"
AW0033_PATCH = ROOT / "patches" / "aw-0033-mesa-anv-xemtl-residency-pointer-push.patch"
FN0025_PATCH = ROOT / "patches" / "fn-0025-mesa-anv-dyn-ssbo-push-and-bulk-desc-copy.patch"
HOSTPTR_PATCH = ROOT / "patches" / "hostptr-mesa.patch"
PERF_PATCH = ROOT / "patches" / "mesa-anv-perf-fastpath.patch"
VIDEO_PATCH = ROOT / "patches" / "mesa-anv-video-decode.patch"
BO_POOL_CAP_PATCH = ROOT / "patches" / "mesa-anv-bo-pool-cap.patch"
VIDEO_CODECS = ("h264dec", "h265dec", "av1dec", "vp9dec")

INSTALL_ID = "@loader_path/libvulkan_intel.dylib"
LIBDRM_INSTALL_ID = "@loader_path/libdrm.2.dylib"

REQUIRED_EXPORTS = {
    "_vk_icdGetInstanceProcAddr",
    "_vk_icdGetPhysicalDeviceProcAddr",
    "_vk_icdNegotiateLoaderICDInterfaceVersion",
    "_anv_xemtl_cmd_exclusive",
    "_anv_xemtl_cmd_use_memory",
    "_anv_xemtl_memory_explicit",
    "_anv_xemtl_stats",
}
REQUIRED_STRINGS = [
    b"Mesa 26.3.0-devel",
    b"a blank object takes its place",
    b"cannot be wired, import refused",
    b"ANV_NO_VIDEO",
    b"a DPB slot index at or above",
    b"ANV_BO_POOL_BUCKET_MAX",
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
        r"\s*override_options\s*:\s*\['b_lundef=@0@'\.format\([^\n]*\)\],\n",
        re.M,
    )
    new_txt, n = pat.subn("", txt)
    assert n == 1, f"Expected 1 darwin b_lundef override in {meson_file}, removed {n}"
    meson_file.write_text(new_txt, encoding="utf-8")


def find_brew_llvm20() -> Path:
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
    run(["git", "clone", "--depth", "1", "--branch", SPIRV_LLVM_TAG,
         "https://github.com/KhronosGroup/SPIRV-LLVM-Translator.git", str(SPIRV_DIR)])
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
    git_shallow_clone(DRM_DIR, "https://gitlab.freedesktop.org/mesa/libdrm.git", rev=DRM_REV)
    for p in ("libdrm-macos.patch", "libdrm-xegfx.patch"):
        run(["git", "-C", str(DRM_DIR), "apply", str(wtl_patches / p)])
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
        str(SPIRV_PREFIX / "lib" / "pkgconfig"),
        f"{brew_prefix}/opt/spirv-tools/lib/pkgconfig",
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
    assert (
        AW0033_PATCH.is_file()
        and FN0025_PATCH.is_file()
        and HOSTPTR_PATCH.is_file()
        and PERF_PATCH.is_file()
        and VIDEO_PATCH.is_file()
        and BO_POOL_CAP_PATCH.is_file()
    ), f"Missing patches under {ROOT / 'patches'}"

    sdk = find_sdk()
    jobs = max(2, os.cpu_count() or 4)
    llvm_config = find_brew_llvm20()
    print(f"SDK={sdk} jobs={jobs} llvm-config={llvm_config}")

    wtl_sha = git_shallow_clone(WTL_DIR, "https://github.com/watchthelight-labs/WTLIntelGfx.git",
                                rev=WTL_XENEXT_REV, sparse_paths=["userland/patches"])
    wtl_patches = WTL_DIR / "userland" / "patches"

    build_spirv_llvm_translator(llvm_config, sdk, jobs)
    build_target_libdrm(wtl_patches, sdk, jobs)

    mesa_sha = git_shallow_clone(MESA_DIR, "https://gitlab.freedesktop.org/mesa/mesa.git", rev=MESA_REV)
    for patch_path in (wtl_patches / "mesa-macos.patch", wtl_patches / "mesa-xegfx.patch"):
        run(["git", "-C", str(MESA_DIR), "apply", str(patch_path)])
        print(f"Applied {patch_path.name}")
    for patch_path in (AW0033_PATCH, FN0025_PATCH, PERF_PATCH, HOSTPTR_PATCH, VIDEO_PATCH, BO_POOL_CAP_PATCH):
        run(["patch", "--batch", "-N", "-p1", "-d", str(MESA_DIR), "-i", str(patch_path)])
        print(f"Applied {patch_path.name}")

    build_host_mesa_clc(llvm_config, sdk, jobs)

    SDK_PC.mkdir(parents=True, exist_ok=True)
    (SDK_PC / "expat.pc").write_text(
        "Name: expat\nDescription: expat from macOS SDK\nVersion: 2.7.1\nLibs: -lexpat\nCflags:\n", encoding="utf-8"
    )
    pkg_cfg = shutil.which("pkg-config") or "pkg-config"
    pc_libdir = f"{TARGET_PREFIX / 'lib' / 'pkgconfig'}:{SDK_PC}"
    cross_ini = write_x86_64_cross_ini(
        WORK / "x86_64-darwin-mesa.ini",
        min_ver="14.4",
        cpp_flags=True,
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
    run(["meson", "setup", str(bdir), str(MESA_DIR), "--cross-file", str(cross_ini),
         f"--prefix={TARGET_PREFIX}", "--libdir=lib", "-Dbuildtype=release", "-Db_ndebug=true",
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
    codesign_bundle(dylib)

    raw, exports = verify_macho_dylib(
        dylib, INSTALL_ID, REQUIRED_EXPORTS, REQUIRED_STRINGS,
        required_deps=(LIBDRM_INSTALL_ID,),
        forbidden_substrings=("/opt/homebrew", "/usr/local", str(WORK)),
    )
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
            "pass2_files_rewritten": files_touched, "pass2_flat_weak_imports": 0,
            "pass2_non_weak_binds": len(non_weak_binds), "has_chained_fixups": True,
            "exported_symbol_count": len(exports),
            "video_codecs": list(VIDEO_CODECS),
            "required_strings_verified": [s.decode("utf-8") for s in REQUIRED_STRINGS],
        },
        banner="=== MESA-ANV-REPORT.json ===",
    )


if __name__ == "__main__":
    main()
