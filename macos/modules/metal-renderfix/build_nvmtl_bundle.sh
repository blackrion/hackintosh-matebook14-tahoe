#!/bin/bash
# Reproducible full-stack userspace builder for NVMTLDriver.bundle on WTLIntelGfx 137618a.
# Applies samwu07/metal-stack/xeflip patches + metal-renderfix 0002..0004,0006..0021, compiles at -O2
# (NVMTL_RELEASE=0), ad-hoc signs, and verifies all expected symbols and feature strings.
# NEVER writes to /Library/GPUBundles or modifies kernel extensions / OC_ESP.
#
# Usage:
#   bash macos/modules/metal-renderfix/build_nvmtl_bundle.sh [OUT_DIR]
#   bash macos/modules/metal-renderfix/build_nvmtl_bundle.sh --prep-only <WORK_DIR>
set -euo pipefail
export LC_ALL=C

HERE="$(cd "$(dirname "$0")" && pwd)"
REPO_ROOT="$(cd "$HERE/../../.." && pwd)"
WORKSPACE_ROOT="${HACKINTOSH_ROOT:-$(cd "$REPO_ROOT/.." && pwd)}"
if [ -d "$WORKSPACE_ROOT/upstream" ]; then
  UPSTREAM_DIR="$WORKSPACE_ROOT/upstream"
else
  UPSTREAM_DIR="$WORKSPACE_ROOT/src"
fi
WTL_DIR="${WTL_DIR:-$UPSTREAM_DIR/WTLIntelGfx}"
SAMWU_DIR="${SAMWU_DIR:-$UPSTREAM_DIR/samwu07/metal-stack/xeflip}"
DEPS_DIR="${XEGFX_DEPS:-$UPSTREAM_DIR/deps}"
LIVE_PLIST="/Library/GPUBundles/NVMTLDriver.bundle/Contents/Info.plist"

PREP_ONLY=0
if [ "${1:-}" = "--prep-only" ]; then
  PREP_ONLY=1
  shift
  [ -n "${1:-}" ] || { echo "Usage: $0 --prep-only <WORK_DIR>" >&2; exit 2; }
  WORK="$1"
  OUT_DIR=""
else
  OUT_DIR="${1:-${XEGFX_OUT:-$WORKSPACE_ROOT/build/xegfx/stage-nvmtl-0021}}"
  case "${OUT_DIR%/}" in
    /Library/GPUBundles*|/System/*)
      echo "Refusing to write directly into system GPUBundles path: $OUT_DIR" >&2
      exit 2
      ;;
  esac
fi

[ -f "$WTL_DIR/plugin/NVMTLDevice.m" ] || { echo "Missing WTLIntelGfx plugin at $WTL_DIR" >&2; exit 2; }
[ -d "$SAMWU_DIR" ] || { echo "Missing samwu07 patches at $SAMWU_DIR" >&2; exit 2; }
if [ "$PREP_ONLY" -eq 0 ]; then
  [ -d "$DEPS_DIR/Vulkan-Headers/include" ] || { echo "Missing Vulkan-Headers at $DEPS_DIR/Vulkan-Headers/include" >&2; exit 2; }
  WORK="$(mktemp -d "${TMPDIR:-/tmp}/nvmtl-build-work.XXXXXX")"
  if [ -n "${NVMTL_KEEP_WORK:-}" ]; then
    echo "Keeping adapted source workdir at: $WORK"
  else
    trap 'rm -rf "$WORK"' EXIT
  fi
fi

mkdir -p "$WORK"
rm -rf "$WORK/plugin"
ditto --norsrc --noextattr "$WTL_DIR/plugin" "$WORK/plugin"

# 1. Core samwu07 prerequisite patches before snapshot-barrier overlap
patch --batch -N -p1 -d "$WORK" -i "$SAMWU_DIR/wsmark-plugin.patch" >/dev/null
patch --batch -N -p1 -d "$WORK" -i "$SAMWU_DIR/hostsync-plugin.patch" >/dev/null

# 2. WTLIntelGfx 137618a already merged f05a26d (nvmtlBarrierRefreshSnap).
# Temporarily restore the pre-f05a26d textureBarrier stub so samwu07 renderfix/framelog/
# barrier-region apply cleanly with zero rejects, then preserve the 137618a 8192 live toggle.
python3 -B - "$WORK/plugin/NVMTLObjects.m" <<'PY'
import pathlib, re, sys
p = pathlib.Path(sys.argv[1])
txt = p.read_text(encoding="utf-8")
pat = re.compile(
    r"// A pass that samples its own target reads the copy taken before the pass \(_snap\).*?"
    r"- \(void\)memoryBarrierWithScope:\(MTLBarrierScope\)scope afterStages:\(MTLRenderStages\)a beforeStages:\(MTLRenderStages\)b \{\s*"
    r"if \(scope & MTLBarrierScopeRenderTargets\) \[self nvmtlBarrierRefreshSnap\]; else nvmtl_vk_cmd_barrier\(&_cb->_c\); \}",
    re.S,
)
new = """- (void)textureBarrier { nvmtl_vk_cmd_barrier(&_cb->_c); }
- (void)updateFence:(id<MTLFence>)f afterStages:(MTLRenderStages)st {}
- (void)waitForFence:(id<MTLFence>)f beforeStages:(MTLRenderStages)st { nvmtl_vk_cmd_barrier(&_cb->_c); }
- (void)memoryBarrierWithScope:(MTLBarrierScope)scope afterStages:(MTLRenderStages)a beforeStages:(MTLRenderStages)b { nvmtl_vk_cmd_barrier(&_cb->_c); }"""
assert pat.search(txt), "Expected WTLIntelGfx 137618a nvmtlBarrierRefreshSnap block not found"
p.write_text(pat.sub(new, txt, count=1), encoding="utf-8")
PY

for P in \
  "$SAMWU_DIR/renderfix-plugin.patch" \
  "$SAMWU_DIR/framelog-plugin.patch" \
  "$SAMWU_DIR/barrier-region-plugin.patch" \
  "$SAMWU_DIR/surfpin-plugin.patch" \
  "$SAMWU_DIR/hostalias-plugin.patch"
do
  patch --batch -N -p1 -d "$WORK" -i "$P" >/dev/null
done

# Restore 137618a xe-live bit 8192 escape hatch inside nvmtlRefreshSnapshotAtTextureBarrier
python3 -B - "$WORK/plugin/NVMTLObjects.m" <<'PY'
import pathlib, sys
p = pathlib.Path(sys.argv[1])
txt = p.read_text(encoding="utf-8")
old = "        || _pass.col_level[0] || _pass.col_layer[0] || _cb->_c.self_tex) {"
new = "        || _pass.col_level[0] || _pass.col_layer[0] || _cb->_c.self_tex || (nvmtl_xe_live_mask_r(1) & 8192)) {"
assert txt.count(old) == 1, "Expected nvmtlRefreshSnapshotAtTextureBarrier guard not found"
p.write_text(txt.replace(old, new, 1), encoding="utf-8")
PY

# 3. Apply metal-renderfix local patches 0002..0004,0006..0021 (f05a26d is already in 137618a)
for P in \
  "$HERE/0002-ws-high-global-priority.patch" \
  "$HERE/0003-ro-hostptr-and-desc-recycle.patch" \
  "$HERE/0004-quiet-nvlog-and-mesa-conf.patch" \
  "$HERE/0006-iosurface-host-cache-and-exec-qos.patch" \
  "$HERE/0007-sandbox-xdg-and-shader-cache.patch" \
  "$HERE/0008-compositor-fastpath-and-witness-guard.patch" \
  "$HERE/0009-mipmap-standin-and-seq-marks.patch" \
  "$HERE/0010-app-iosurface-leak-guard.patch" \
  "$HERE/0011-inpass-self-sampling.patch" \
  "$HERE/0012-compositor-fb-and-resset-fastpath.patch" \
  "$HERE/0013-compositor-ccse-standin-static-and-arc-fastpath.patch" \
  "$HERE/0014-intelxe-videotoolbox-registration.patch" \
  "$HERE/0015-retire-keep-order-and-tiered-mem-pools.patch" \
  "$HERE/0016-descriptor-update-template.patch" \
  "$HERE/0017-async-cache-io-and-fcwarm.patch" \
  "$HERE/0018-per-cb-descriptor-set-cache.patch" \
  "$HERE/0019-commit-wait-execution-not-callbacks.patch" \
  "$HERE/0020-was-fastpath-preserve-dirty-without-table.patch" \
  "$HERE/0021-track-buffer-memory-types.patch"
do
  patch --batch -N -p1 -d "$WORK" -i "$P" >/dev/null
done

# Verify zero rejects left behind
if find "$WORK/plugin" -name '*.rej' | grep -q .; then
  echo "Unexpected .rej files in $WORK/plugin" >&2
  exit 1
fi

# Verify 0020/0021 source needles (neither patch adds new runtime string literals)
python3 -B - "$WORK/plugin/nvmtl_vk.c" <<'PY'
import pathlib, sys
vk = pathlib.Path(sys.argv[1]).read_text(encoding="utf-8")
for needle in (
    "/* <was0020> Do not clear dirty/chg if lastw still covers direct buffers or an unrefreshed address table. */",
    "out->sparse = 1; out->sysmem = sys; out->mtype1 = (int)mai.memoryTypeIndex + 1; /* <mtype0021> */",
    "out->imported = 1; out->mtype1 = mt + 1; /* <mtype0021> */",
):
    if needle not in vk:
        print(f"Missing required 0020/0021 source needle: {needle}", file=sys.stderr)
        sys.exit(3)
PY

if [ "$PREP_ONLY" -eq 1 ]; then
  exit 0
fi

# 4. Stage bundle structure and compile at -O2 (NVMTL_RELEASE=0)
BUNDLE="$OUT_DIR/NVMTLDriver.bundle"
rm -rf "$BUNDLE"
mkdir -p "$BUNDLE/Contents/MacOS" "$OUT_DIR/logs"
if [ -f "$LIVE_PLIST" ]; then
  cp "$LIVE_PLIST" "$BUNDLE/Contents/Info.plist"
fi

(
  cd "$WORK/plugin"
  xcrun clang -arch x86_64 -bundle -fobjc-arc -O2 -DNVMTL_RELEASE=0 \
    -Wno-protocol -Wno-incomplete-implementation -mmacosx-version-min=15.0 \
    -I"$DEPS_DIR/Vulkan-Headers/include" \
    -o "$BUNDLE/Contents/MacOS/NVMTLDriver" \
    NVMTLDevice.m \
    -framework Foundation -framework Metal -framework IOSurface -framework IOKit -framework CoreFoundation \
    2>"$OUT_DIR/logs/compile.err"
)

codesign -f -s - "$BUNDLE" >/dev/null 2>&1 || codesign -f -s - "$BUNDLE/Contents/MacOS/NVMTLDriver" >/dev/null
codesign --verify --strict --deep "$BUNDLE" 2>/dev/null || codesign --verify --strict "$BUNDLE/Contents/MacOS/NVMTLDriver"

BIN="$BUNDLE/Contents/MacOS/NVMTLDriver"
SHA="$(python3 -B - "$BIN" <<'PY'
import hashlib, subprocess, sys

bin_path = sys.argv[1]
needles = (
    "WindowServer marks: on the accelerator",
    "behind a live no-copy buffer",
    "CDX texture barrier refreshed current snapshot and resumed LOAD",
    "WSFRAME t=",
    "/Library/GPUBundles/nobarrierregion",
    "/Library/GPUBundles/nosurfpin",
    "mapped again at",
    "VK_QUEUE_GLOBAL_PRIORITY_HIGH_KHR",
    "SubmitAhead enabled",
    "NVMTL_NO_DESC_RECYCLE",
    "NVMTL_VERBOSE",
    "NullMoth: %s",
    "XEMTL_NO_SURFACE_CACHE",
    "/Library/GPUBundles/.xemtl-no-surface-cache",
    "sandbox XDG_RUNTIME_DIR ->",
    "spvcache: sandbox fallback ->",
    "vkResetCommandBuffer",
    "overtaken by %u",
    "NVMTL_NO_MIPMAP_STANDIN",
    "buffer mipmap stand-in:",
    "NVMTL_NO_SEQ_MARKS",
    "per-CB numbered marks active (selector 13)",
    "NVMTL_APP_SURFACE_HOST",
    "NVMTL_APP_SURFPIN",
    "NVMTL_NO_SURFIMPORT",
    "imported by kernel ticket",
    "sandbox-pipe",
    "ws_only=",
    "/Library/GPUBundles/noinpassself",
    "NVMTL_NO_INPASS_SELF",
    "in-pass GENERAL self-sampling ON",
    "/Library/GPUBundles/nofbcache",
    "NVMTL_NO_FBCACHE",
    "per-image VkFramebuffer cache ON",
    "/Library/GPUBundles/nofmtlist",
    "NVMTL_NO_FMTLIST",
    "WindowServer CCS_E format-list ON",
    "/Library/GPUBundles/nofastfullclear",
    "NVMTL_NO_FASTFULLCLEAR",
    "full-target LOAD_OP_CLEAR fastpath ON",
    "/Library/GPUBundles/nostandinpool",
    "NVMTL_NO_STANDIN_POOL",
    "pooled shared buffer fastpath ON",
    "/Library/GPUBundles/legacyfetch",
    "NVMTL_LEGACY_FETCH_MASK",
    "/Library/GPUBundles/novideodec",
    "NVMTL_NO_VIDEODEC",
    "/Library/GPUBundles/nvmtl/libintelxeav1dec.dylib",
    "IntelXeAV1_CreateInstance",
    "IntelXeH264Dec_CreateInstance",
    "IntelXeHEVCDec_CreateInstance",
    "IntelXeVP9Dec_CreateInstance",
    "/Library/GPUBundles/notieredmem",
    "NVMTL_MEM_TIER",
    "XEMTL_MEM_TIER",
    "compact (4M pool, 32M bpark)",
    "delegating to VTDecoderXPCService",
    "/Library/GPUBundles/nodesctemplate",
    "NVMTL_NO_DESC_TEMPLATE",
    "XEMTL_NO_DESC_TEMPLATE",
    "vk: descriptor update templates",
    "vkCreateDescriptorUpdateTemplate",
    "vkUpdateDescriptorSetWithTemplate",
    "/Library/GPUBundles/nofcwarm",
    "/private/tmp/xemtl-no-fcwarm",
    "NVMTL_FCWARM_OFF",
    "XEMTL_FCWARM_OFF",
    "XEMTL_CACHE_SYNC_IO",
    ".fcwarm.v1",
    "fc warm-up:",
    "/Library/GPUBundles/nosetcache",
    "NVMTL_NO_SET_CACHE",
    "vk: per-CB 32-entry descriptor set cache ON",
    "/Library/GPUBundles/nocommitexecwait",
    "NVMTL_COMMIT_WAIT_CALLBACKS",
    "commit: execution-only wait ON (skips callback group wait to avoid re-entrant deadlock)",
)
strings_out = subprocess.check_output(["strings", bin_path], text=True, errors="replace")
for needle in needles:
    if needle not in strings_out:
        print(f"Missing required string needle: {needle}", file=sys.stderr)
        sys.exit(3)

nm_out = subprocess.check_output(["nm", "-gU", bin_path], text=True, errors="replace")
for sym in ("_nvmtl_vk_surface_host_get", "_nvmtl_vk_surface_host_put"):
    if sym not in nm_out:
        print(f"Missing exported symbol: {sym}", file=sys.stderr)
        sys.exit(4)

h = hashlib.sha256()
with open(bin_path, "rb") as f:
    while chunk := f.read(1 << 20):
        h.update(chunk)
print(h.hexdigest())
PY
)"
WARN_CNT="$(grep -c ': warning:' "$OUT_DIR/logs/compile.err" || true)"
echo "STAGED_OK bundle=$BUNDLE sha256=${SHA} warnings=${WARN_CNT}"
