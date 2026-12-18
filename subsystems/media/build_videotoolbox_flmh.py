#!/usr/bin/env python3
"""Build Intel Xe VideoToolbox codecs and their pinned FFmpeg dependencies."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import zipfile
_TOOLS_DIR = str(Path(__file__).resolve().parents[2] / "platform" / "tools")
if _TOOLS_DIR not in sys.path:
    sys.path.insert(0, _TOOLS_DIR)
from _ci_lib import (
    apply_patch_series, codesign_bundle, find_sdk, git_shallow_clone, manifest_patches, manifest_upstream,
    run, sha256_file, toolchain_info, verify_macho_dylib, write_report, zip_and_sha256,
)
ROOT = Path(__file__).resolve().parent
WORK = ROOT / "build_videotoolbox"
IGPU_DIR = WORK / "intel-gpu-macos-driver"
MESA_DIR = WORK / "mesa"
FFMPEG_TARBALL = WORK / "ffmpeg-9.0.2.tar.xz"
FFMPEG_SRC = WORK / "ffmpeg-9.0.2"
FFMPEG_BUILD = WORK / "ffmpeg-build"
DIST = ROOT / "dist"

IGPU_REPO, IGPU_REV = manifest_upstream("intel_gpu_macos_driver")
MESA_REPO, MESA_REV = manifest_upstream("mesa")
FFMPEG_VER = "9.0.2"
FFMPEG_URL = f"https://ffmpeg.org/releases/ffmpeg-{FFMPEG_VER}.tar.xz"
FFMPEG_SHA256 = "8c3850283eb25fa026482078a04051e0be17347b09ef81a0849bec15a96e002e"
VT_PATCHES = manifest_patches("videotoolbox")
VT_PATCHES = (*VT_PATCHES, ROOT / "patches/videotoolbox-encoder-caps.patch",
              ROOT / "patches/videotoolbox-hevc-rate.patch")
FFMPEG_PATCHES = (ROOT / "patches/ffmpeg-vulkan-hevc-poc.patch",
                  ROOT / "patches/ffmpeg-vulkan-hevc-qp.patch")
VT_PATCH = VT_PATCHES[0]
VT_ENC_PATCH = VT_PATCHES[1]
INSTALL_DIR = "@loader_path"
LIBDEC_ID = f"{INSTALL_DIR}/libintelxeav1dec.dylib"
LIBENC_ID = f"{INSTALL_DIR}/libintelxevenc.dylib"
LIBAVCODEC_ID = f"{INSTALL_DIR}/libavcodec.63.dylib"
LIBAVUTIL_ID = f"{INSTALL_DIR}/libavutil.61.dylib"
ANV_PATH = f"{INSTALL_DIR}/libvulkan_intel.dylib"
REQUIRED_DEC_EXPORTS = {
    "_IntelXeAV1_CreateInstance", "_IntelXeH264Dec_CreateInstance", "_IntelXeHEVCDec_CreateInstance",
    "_IntelXeVP9Dec_CreateInstance",
}
REQUIRED_DEC_STRINGS = [
    ANV_PATH.encode("utf-8"), b"vkGetPhysicalDeviceVideoCapabilitiesKHR", b"DPB_AND_OUTPUT_COINCIDE",
]
REQUIRED_ENC_EXPORTS = {
    "_IntelXeHEVC_CreateInstance", "_IntelXeH264_CreateInstance", "_IntelXeAV1_CreateInstance",
    "_IntelXeVEnc_Register", "_IntelXeVEnc_LastStats",
}
REQUIRED_ENC_STRINGS = [
    ANV_PATH.encode("utf-8"), b"io.github.yusufklncc.intelxe.videoencoder.hevc",
    b"io.github.yusufklncc.intelxe.videoencoder.h264", b"io.github.yusufklncc.intelxe.videoencoder.av1",
]

NOTICE_NAME = "THIRD-PARTY-NOTICES.txt"
DAV1D_NOTICE = """dav1d 1.5.1 (BSD-2-Clause)
AV1 film grain synthesis and Gaussian sequence

Copyright © 2018-2021, VideoLAN and dav1d authors
Copyright © 2018, Niklas Haas
Copyright © 2018, Two Orioles, LLC
All rights reserved.

Redistribution and use in source and binary forms, with or without
modification, are permitted provided that the following conditions are met:

1. Redistributions of source code must retain the above copyright notice, this
   list of conditions and the following disclaimer.

2. Redistributions in binary form must reproduce the above copyright notice,
   this list of conditions and the following disclaimer in the documentation
   and/or other materials provided with the distribution.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS" AND
ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE IMPLIED
WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE
DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT OWNER OR CONTRIBUTORS BE LIABLE FOR
ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES
(INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES;
LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND
ON ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT
(INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE OF THIS
SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.
"""


def package_videotoolbox(stage_dir: Path, destination: Path) -> str:
    """Publish only an archive containing the complete binary redistribution notice."""
    notice = stage_dir / NOTICE_NAME
    expected = DAV1D_NOTICE.encode("utf-8")
    notice.write_bytes(expected)
    if notice.read_bytes() != expected:
        raise ValueError("Incomplete staged dav1d notice")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=destination.parent) as tmp:
        candidate = Path(tmp) / destination.name
        digest = zip_and_sha256(stage_dir, candidate)
        with zipfile.ZipFile(candidate) as archive:
            forbidden = (b"/" + b"Users/", os.fsencode(Path.home()))
            for entry in archive.infolist():
                name = entry.filename.encode()
                if b".dSYM" in name or any(path in name for path in forbidden):
                    raise ValueError("Private VideoToolbox ZIP member name")
                data = archive.read(entry)
                if any(path in data for path in forbidden):
                    raise ValueError(f"Private path in VideoToolbox ZIP member {entry.filename}")
            member = f"{stage_dir.name}/{NOTICE_NAME}"
            if archive.namelist().count(member) != 1 or archive.read(member) != expected:
                raise ValueError("Missing or invalid dav1d notice in VideoToolbox ZIP")
        candidate.replace(destination)
    return digest


def download_verified_ffmpeg(dest: Path) -> str:
    """Download FFmpeg 9.0.2 tarball if missing and verify its pinned SHA-256."""
    if dest.is_file() and sha256_file(dest) == FFMPEG_SHA256:
        print(f"Reusing verified {dest.name} ({FFMPEG_SHA256[:12]})", flush=True)
        return FFMPEG_SHA256
    tmp = dest.with_suffix(".tmp")
    print(f"Downloading {FFMPEG_URL} -> {dest}", flush=True)
    req = urllib.request.Request(FFMPEG_URL, headers={"User-Agent": "hackintosh-matebook14-tahoe-ci/1.0"})
    with urllib.request.urlopen(req, timeout=120) as resp, tmp.open("wb") as out:
        shutil.copyfileobj(resp, out)
    got = sha256_file(tmp)
    if got != FFMPEG_SHA256:
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"FFmpeg tarball SHA-256 mismatch: got {got}, expected {FFMPEG_SHA256}")
    tmp.replace(dest)
    print(f"Verified {dest.name} SHA-256={got}", flush=True)
    return got

def retarget_dylib_install_names(stage_dir: Path) -> None:
    """Rewrite upstream /Library/GPUBundles/nvmtl install names/deps to relocatable @loader_path/."""
    targets = {
        "libavutil.61.dylib": LIBAVUTIL_ID, "libavcodec.63.dylib": LIBAVCODEC_ID,
        "libintelxeav1dec.dylib": LIBDEC_ID, "libintelxevenc.dylib": LIBENC_ID,
    }
    for name, target_id in targets.items():
        dylib = stage_dir / name
        run(["install_name_tool", "-id", target_id, str(dylib)])
        otool_lines = subprocess.check_output(["otool", "-L", str(dylib)], text=True).splitlines()
        for line in otool_lines[2:]:
            dep = line.strip().split(" ", 1)[0]
            leaf = Path(dep).name
            if leaf in targets and dep != targets[leaf]:
                run(["install_name_tool", "-change", dep, targets[leaf], str(dylib)])

def main() -> None:
    WORK.mkdir(parents=True, exist_ok=True)
    DIST.mkdir(parents=True, exist_ok=True)
    assert all(p.is_file() for p in VT_PATCHES), f"Missing patch in {VT_PATCHES}"
    sdk = find_sdk()
    jobs = max(2, os.cpu_count() or 4)
    print(f"SDK={sdk} jobs={jobs}", flush=True)
    igpu_sha = git_shallow_clone(IGPU_DIR, IGPU_REPO, rev=IGPU_REV, sparse_paths=["videotoolbox"])
    apply_patch_series(IGPU_DIR, VT_PATCHES, use_git=False)
    mesa_sha = git_shallow_clone(MESA_DIR, MESA_REPO, rev=MESA_REV, sparse_paths=["include"])
    assert (MESA_DIR / "include" / "vulkan" / "vulkan.h").is_file()
    assert (MESA_DIR / "include" / "vk_video" / "vulkan_video_codec_av1std_decode.h").is_file()
    ff_sha = download_verified_ffmpeg(FFMPEG_TARBALL)
    if FFMPEG_SRC.exists():
        shutil.rmtree(FFMPEG_SRC)
    run(["tar", "-xJf", str(FFMPEG_TARBALL), "-C", str(WORK)])
    assert (FFMPEG_SRC / "configure").is_file()
    vt_dir = IGPU_DIR / "videotoolbox"
    run(["sh", str(vt_dir / "ffmpeg" / "apply-patches.sh"), str(FFMPEG_SRC)])
    apply_patch_series(FFMPEG_SRC, FFMPEG_PATCHES)
    # Build FFmpeg from a clean dir using relative PREFIX=install and MESA_INCLUDE=vk-include
    # so avcodec_configuration() never records runner-local paths.
    if FFMPEG_BUILD.exists():
        shutil.rmtree(FFMPEG_BUILD)
    FFMPEG_BUILD.mkdir(parents=True)
    vk_inc = FFMPEG_BUILD / "vk-include"
    shutil.copytree(MESA_DIR / "include", vk_inc)
    maps = " ".join(f"-f{kind}-prefix-map={directory}={target}"
                    for directory, target in ((ROOT.parents[1], "."), (WORK, "build"))
                    for kind in ("file", "debug"))
    ff_env = {
        **os.environ, "CFLAGS": maps, "SDKROOT": str(sdk), "MACOSX_DEPLOYMENT_TARGET": "15.0",
        "FFMPEG_SRC": str(FFMPEG_SRC), "MESA_INCLUDE": "vk-include", "PREFIX": "install",
    }
    run(["sh", str(vt_dir / "ffmpeg" / "configure-shared.sh")], cwd=FFMPEG_BUILD, env=ff_env)
    run(["make", f"-j{jobs}"], cwd=FFMPEG_BUILD, env=ff_env)
    run(["make", "install"], cwd=FFMPEG_BUILD, env=ff_env)
    ff_install = FFMPEG_BUILD / "install"
    assert (ff_install / "lib" / "libavcodec.63.dylib").is_file()
    assert (ff_install / "lib" / "libavutil.61.dylib").is_file()
    stage_dir = WORK / "intelxe-videotoolbox-flmh"
    if stage_dir.exists():
        shutil.rmtree(stage_dir)
    stage_dir.mkdir(parents=True)
    vt_env = {
        **os.environ, "SDK": str(sdk), "FFMPEG_INSTALL": str(ff_install), "MESA_INCLUDE": str(vk_inc),
        "VT_MAP_FLAGS": maps, "ANV": ANV_PATH, "OUT": str(stage_dir),
    }
    # The pinned scripts hard-code -g and ignore CFLAGS, including for the encoder tools.
    for script in (vt_dir / "build.sh", vt_dir / "encoder/build.sh"):
        source = script.read_text()
        if source.count(" -g ") != 1:
            raise ValueError(f"Unexpected debug flags in {script.name}")
        script.write_text(source.replace(" -g ", " ").replace("clang -isysroot", "clang $VT_MAP_FLAGS -isysroot"))
        run(["sh", str(script)], env=vt_env)
    # Retarget staged dylibs from upstream /Library/GPUBundles/nvmtl to @loader_path/ and re-sign
    # so the same bundle works in /Library/GPUBundles/xemtl (KMS) and /Library/GPUBundles/nvmtl.
    retarget_dylib_install_names(stage_dir)
    # Verify all 7 staged artifacts: regular files, x86_64 Mach-O, clean @loader_path install names, valid ad-hoc signature.
    libdec = stage_dir / "libintelxeav1dec.dylib"
    libenc = stage_dir / "libintelxevenc.dylib"
    libavcodec = stage_dir / "libavcodec.63.dylib"
    libavutil = stage_dir / "libavutil.61.dylib"
    tools = [stage_dir / name for name in ("vtdec", "vtenctest", "vtencq")]
    for p in (libdec, libenc, libavcodec, libavutil, *tools):
        assert p.is_file() and not p.is_symlink(), f"Missing or symlinked staged binary: {p}"
        run(["strip", "-S", str(p)])
        codesign_bundle(p)
    forbidden = ("/opt/homebrew", "/usr/local", "/Library/GPUBundles/nvmtl", str(WORK))
    raw_dec, exp_dec = verify_macho_dylib(
        libdec, LIBDEC_ID, REQUIRED_DEC_EXPORTS, REQUIRED_DEC_STRINGS,
        required_deps=(LIBAVCODEC_ID, LIBAVUTIL_ID), forbidden_substrings=forbidden,
    )
    raw_enc, exp_enc = verify_macho_dylib(
        libenc, LIBENC_ID, REQUIRED_ENC_EXPORTS, REQUIRED_ENC_STRINGS,
        required_deps=(LIBAVCODEC_ID, LIBAVUTIL_ID), forbidden_substrings=forbidden,
    )
    raw_avc, _ = verify_macho_dylib(
        libavcodec, LIBAVCODEC_ID, {"_avcodec_open2", "_avcodec_send_packet", "_avcodec_receive_frame"}, [],
        required_deps=(LIBAVUTIL_ID,), forbidden_substrings=forbidden,
    )
    raw_avu, _ = verify_macho_dylib(
        libavutil, LIBAVUTIL_ID, {"_av_frame_alloc", "_av_hwdevice_ctx_create"}, [],
        forbidden_substrings=forbidden,
    )
    for tool_bin in tools:
        arch = subprocess.check_output(["lipo", "-archs", str(tool_bin)], text=True).strip()
        assert arch == "x86_64", f"Expected x86_64 {tool_bin.name}, got {arch!r}"
    def library(raw, exports=None):
        result = {"size": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
        if exports is not None:
            result["exported_symbol_count"] = len(exports)
        return result

    zip_sha = package_videotoolbox(stage_dir, DIST / "IntelXe-VideoToolbox-FLMH.zip")
    write_report(
        DIST / "VIDEOTOOLBOX-REPORT.json",
        {
            "intel_gpu_macos_driver_sha": igpu_sha, "mesa_headers_sha": mesa_sha,
            "ffmpeg_version": FFMPEG_VER, "ffmpeg_tarball_sha256": ff_sha,
            "patches": [p.name for p in (*VT_PATCHES, *FFMPEG_PATCHES)], "sdk_used": str(sdk),
            "toolchain": toolchain_info(sdk), "anv_path": ANV_PATH, "install_dir": INSTALL_DIR,
            "binaries": {
                libdec.name: library(raw_dec, exp_dec), libenc.name: library(raw_enc, exp_enc),
                libavcodec.name: library(raw_avc), libavutil.name: library(raw_avu),
                **{p.name: {"size": p.stat().st_size, "sha256": sha256_file(p)} for p in tools},
            },
            "zip_sha256": zip_sha,
            "required_exports_verified": sorted(REQUIRED_DEC_EXPORTS | REQUIRED_ENC_EXPORTS),
            "required_strings_verified": [s.decode("utf-8") for s in (REQUIRED_DEC_STRINGS + REQUIRED_ENC_STRINGS)],
        },
        banner="=== VIDEOTOOLBOX-REPORT.json ===",
    )

if __name__ == "__main__":
    main()
