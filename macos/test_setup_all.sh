#!/bin/bash
# Non-destructive regression tests for macos/setup-all.sh preflight & transactional rollback (Issue #7).
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"

scratch="$(mktemp -d ./.setup-all-test.XXXXXX)"
trap 'rm -rf "$scratch"' EXIT

fail() { echo "FAIL: $*" >&2; exit 1; }

make_valid_zips() {
  local dir="$1"
  mkdir -p "$dir/src/xegfx-drivers/Library-Extensions/XeGfxAccel.kext/Contents" \
           "$dir/src/xegfx-drivers/Library-Extensions/XeGfxAGDC.kext/Contents" \
           "$dir/src/xegfx-drivers/Library-GPUBundles/NVMTLDriver.bundle/Contents" \
           "$dir/src/xegfx-drivers/Library-GPUBundles/nvmtl" \
           "$dir/fbsrc/XeGfxIntelFB.kext/Contents"
  printf 'new-accel\n' > "$dir/src/xegfx-drivers/Library-Extensions/XeGfxAccel.kext/Contents/marker"
  printf 'new-agdc\n' > "$dir/src/xegfx-drivers/Library-Extensions/XeGfxAGDC.kext/Contents/marker"
  printf 'new-bundle\n' > "$dir/src/xegfx-drivers/Library-GPUBundles/NVMTLDriver.bundle/Contents/marker"
  for f in libdrm.2.dylib libvulkan_intel.dylib libnvmtl_translate.dylib; do
    printf 'new-%s\n' "$f" > "$dir/src/xegfx-drivers/Library-GPUBundles/nvmtl/$f"
  done
  cat > "$dir/fbsrc/XeGfxIntelFB.kext/Contents/Info.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>IOKitPersonalities</key><dict>
    <key>XeGfxIntelFramebuffer</key><dict><key>IOPCIMatch</key><string>0x00008086</string></dict>
  </dict>
</dict></plist>
PLIST
  ditto -c -k "$dir/src" "$dir/drivers.zip" & local p1=$!
  ditto -c -k "$dir/fbsrc" "$dir/fb.zip" & local p2=$!
  wait "$p1" && wait "$p2"
}

seed_live_env() {
  local root="$1"
  mkdir -p "$root/ext/XeGfxAccel.kext" "$root/ext/XeGfxAGDC.kext" "$root/ext/XeGfxIntelFB.kext" \
           "$root/gpu/NVMTLDriver.bundle" "$root/gpu/nvmtl" "$root/kc" "$root/xegfx" "$root/launchd" "$root/scripts"
  printf 'old-accel\n' > "$root/ext/XeGfxAccel.kext/marker"
  printf 'old-agdc\n' > "$root/ext/XeGfxAGDC.kext/marker"
  printf 'old-fb\n' > "$root/ext/XeGfxIntelFB.kext/marker"
  printf 'old-bundle\n' > "$root/gpu/NVMTLDriver.bundle/marker"
  printf 'old-libdrm\n' > "$root/gpu/nvmtl/libdrm.2.dylib"
  printf 'old-allow\n' > "$root/gpu/nvmtl-allow.txt"
  printf 'old-kc\n' > "$root/kc/AuxiliaryKernelExtensions.kc"
  printf 'old-daemon\n' > "$root/launchd/org.flmh.xegfx-desktop.plist"
  cp -f ./nvmtl-allow.txt "$root/scripts/nvmtl-allow.txt"
  cp -f ./check_invariants.py "$root/scripts/check_invariants.py"
}

run_sandbox() {
  local root="$1" mode="$2" kmutil_mode="$3" drivers_zip="$4" fb_zip="$5"
  (
    export SETUP_ALL_SOURCE_ONLY=1
    export SETUP_SCRIPT_DIR="$root/scripts"
    export SETUP_ESP_MNT="$root/esp"
    export DRIVERS_ZIP="$drivers_zip"
    export FB0109_ZIP="$fb_zip"
    export SETUP_TS="20261207-000000"
    export SETUP_REPORT="$root/report"
    export SETUP_EXT="$root/ext"
    export SETUP_KC="$root/kc/AuxiliaryKernelExtensions.kc"
    export SETUP_GPU="$root/gpu"
    export SETUP_XEGFX_DIR="$root/xegfx"
    export SETUP_LAUNCHD_DIR="$root/launchd"
    export SETUP_QUAR="$root/xegfx/quarantine"
    export SETUP_STAGE="$root/stage"
    source ./setup-all.sh "$mode"
    id() { echo 0; }
    sw_vers() { echo "26.7.3"; }
    sysctl() { echo 0; }
    nvram() { :; }
    pmset() { printf '%s\n' "$*" >> "$root/pmset.log"; }
    chown() { :; }
    xattr() { :; }
    install_name_tool() { :; }
    otool() { echo ""; }
    codesign() { [ "$kmutil_mode" = "codesign-fail" ] && return 1 || return 0; }
    launchctl() { :; }
    kcditto() { :; }
    sync() { :; }
    kmutil() {
      if [ "$1" = "create" ]; then
        [ "$kmutil_mode" = "create-fail" ] && return 1
        local out="" prev="" a
        for a in "$@"; do
          [ "$prev" = "-A" ] && out="$a"
          prev="$a"
        done
        printf 'new-kc\n' > "$out"
        return 0
      fi
      if [ "$1" = "inspect" ]; then
        if [ "$kmutil_mode" = "missing-bundle" ]; then
          printf 'org.watchthelight.XeGfxAccel (0.9.7)\n'
          return 0
        fi
        printf 'org.watchthelight.XeGfxAccel (0.9.7)\norg.watchthelight.XeGfxAGDC (0.1.1)\norg.watchthelight.XeGfxIntelFB (0.10.9)\n'
        return 0
      fi
      return 0
    }
    run_main >/dev/null 2>&1
  )
}

make_valid_zips "$scratch/zips"

PIDS=()

# 1. Missing zip in 'all' mode must fail BEFORE do_rescue touches live kexts, bundles, daemons, or pmset
(
  r1="$scratch/case1"; seed_live_env "$r1"
  if run_sandbox "$r1" all ok "$scratch/no-such.zip" "$scratch/zips/fb.zip"; then fail "case1 should fail"; fi
  [ "$(cat "$r1/ext/XeGfxAccel.kext/marker")" = "old-accel" ] || fail "case1 touched old kext"
  [ "$(cat "$r1/gpu/NVMTLDriver.bundle/marker")" = "old-bundle" ] || fail "case1 touched old bundle"
  [ -f "$r1/launchd/org.flmh.xegfx-desktop.plist" ] || fail "case1 removed launchd plist"
  [ ! -e "$r1/pmset.log" ] || fail "case1 modified pmset before preflight"
) & PIDS+=($!)

# 2. Bad zip layout in 'all' mode must also leave live state untouched
(
  r2="$scratch/case2"; seed_live_env "$r2"
  mkdir -p "$scratch/badsrc/wrong-dir"; printf 'x\n' > "$scratch/badsrc/wrong-dir/foo"
  ditto -c -k "$scratch/badsrc" "$scratch/bad.zip"
  if run_sandbox "$r2" all ok "$scratch/bad.zip" "$scratch/zips/fb.zip"; then fail "case2 should fail"; fi
  [ "$(cat "$r2/ext/XeGfxIntelFB.kext/marker")" = "old-fb" ] || fail "case2 touched old fb kext"
  [ ! -e "$r2/pmset.log" ] || fail "case2 modified pmset on bad layout"
) & PIDS+=($!)

# 3. kmutil create failure must roll back and restore previous kexts, bundle, nvmtl, allowlist, daemon, and AuxKC
(
  r3="$scratch/case3"; seed_live_env "$r3"
  if run_sandbox "$r3" all create-fail "$scratch/zips/drivers.zip" "$scratch/zips/fb.zip"; then fail "case3 should fail"; fi
  [ "$(cat "$r3/ext/XeGfxAccel.kext/marker")" = "old-accel" ] || fail "case3 failed to restore XeGfxAccel"
  [ "$(cat "$r3/ext/XeGfxAGDC.kext/marker")" = "old-agdc" ] || fail "case3 failed to restore XeGfxAGDC"
  [ "$(cat "$r3/ext/XeGfxIntelFB.kext/marker")" = "old-fb" ] || fail "case3 failed to restore XeGfxIntelFB"
  [ "$(cat "$r3/gpu/NVMTLDriver.bundle/marker")" = "old-bundle" ] || fail "case3 failed to restore NVMTLDriver.bundle"
  [ "$(cat "$r3/gpu/nvmtl/libdrm.2.dylib")" = "old-libdrm" ] || fail "case3 failed to restore nvmtl dylibs"
  [ "$(cat "$r3/gpu/nvmtl-allow.txt")" = "old-allow" ] || fail "case3 failed to restore nvmtl-allow.txt"
  [ "$(cat "$r3/kc/AuxiliaryKernelExtensions.kc")" = "old-kc" ] || fail "case3 failed to restore AuxKC"
  [ -f "$r3/launchd/org.flmh.xegfx-desktop.plist" ] || fail "case3 failed to restore LaunchDaemon"
) & PIDS+=($!)

# 4. codesign failure mid-install must trigger ERR trap rollback and restore previous stack
(
  r4="$scratch/case4"; seed_live_env "$r4"
  if run_sandbox "$r4" all codesign-fail "$scratch/zips/drivers.zip" "$scratch/zips/fb.zip"; then fail "case4 should fail"; fi
  [ "$(cat "$r4/gpu/NVMTLDriver.bundle/marker")" = "old-bundle" ] || fail "case4 failed to restore bundle after codesign fail"
  [ "$(cat "$r4/ext/XeGfxAccel.kext/marker")" = "old-accel" ] || fail "case4 failed to restore kext after codesign fail"
) & PIDS+=($!)

# 5. Missing bundle in AuxKC inspection must roll back cleanly
(
  r5="$scratch/case5"; seed_live_env "$r5"
  if run_sandbox "$r5" install missing-bundle "$scratch/zips/drivers.zip" "$scratch/zips/fb.zip"; then fail "case5 should fail"; fi
  [ "$(cat "$r5/ext/XeGfxAccel.kext/marker")" = "old-accel" ] || fail "case5 failed to restore in install-only mode"
  [ "$(cat "$r5/kc/AuxiliaryKernelExtensions.kc")" = "old-kc" ] || fail "case5 failed to restore AuxKC in install-only mode"
) & PIDS+=($!)

# 6. Happy path installs new stack & AuxKC
(
  r6="$scratch/case6"; seed_live_env "$r6"
  run_sandbox "$r6" all ok "$scratch/zips/drivers.zip" "$scratch/zips/fb.zip" || fail "case6 happy path failed"
  [ "$(cat "$r6/ext/XeGfxAccel.kext/Contents/marker")" = "new-accel" ] || fail "case6 did not install new XeGfxAccel"
  [ "$(cat "$r6/gpu/NVMTLDriver.bundle/Contents/marker")" = "new-bundle" ] || fail "case6 did not install new bundle"
  [ "$(cat "$r6/kc/AuxiliaryKernelExtensions.kc")" = "new-kc" ] || fail "case6 did not commit new AuxKC"
) & PIDS+=($!)

# 7. KMS safety guard refuses -xedisp=1 or loaded XeGfxDisplay without touching state, unless FORCE_LEGACY_PREKMS=1
(
  r7="$scratch/case7"; seed_live_env "$r7"
  if (
    export SETUP_ALL_SOURCE_ONLY=1 SETUP_SCRIPT_DIR="$r7/scripts" SETUP_ESP_MNT="$r7/esp"
    export DRIVERS_ZIP="$scratch/zips/drivers.zip" FB0109_ZIP="$scratch/zips/fb.zip"
    export SETUP_TS="20261207-000000" SETUP_REPORT="$r7/report" SETUP_EXT="$r7/ext"
    export SETUP_KC="$r7/kc/AuxiliaryKernelExtensions.kc" SETUP_GPU="$r7/gpu"
    export SETUP_XEGFX_DIR="$r7/xegfx" SETUP_LAUNCHD_DIR="$r7/launchd" SETUP_QUAR="$r7/xegfx/quarantine" SETUP_STAGE="$r7/stage"
    source ./setup-all.sh all
    id() { echo 0; }
    sysctl() { [ "$2" = "kern.bootargs" ] && echo "-v -xedisp=1" || echo 0; }
    kmutil() { return 0; }
    run_main >/dev/null 2>&1
  ); then fail "case7 should refuse on -xedisp=1"; fi
  [ "$(cat "$r7/ext/XeGfxAccel.kext/marker")" = "old-accel" ] || fail "case7 mutated kext under -xedisp=1"
  [ ! -d "$r7/report" ] || fail "case7 created report dir before KMS guard"
  if (
    export SETUP_ALL_SOURCE_ONLY=1 SETUP_SCRIPT_DIR="$r7/scripts" SETUP_ESP_MNT="$r7/esp"
    export DRIVERS_ZIP="$scratch/zips/drivers.zip" FB0109_ZIP="$scratch/zips/fb.zip"
    export SETUP_TS="20261207-000000" SETUP_REPORT="$r7/report" SETUP_EXT="$r7/ext"
    export SETUP_KC="$r7/kc/AuxiliaryKernelExtensions.kc" SETUP_GPU="$r7/gpu"
    export SETUP_XEGFX_DIR="$r7/xegfx" SETUP_LAUNCHD_DIR="$r7/launchd" SETUP_QUAR="$r7/xegfx/quarantine" SETUP_STAGE="$r7/stage"
    source ./setup-all.sh all
    id() { echo 0; }
    sysctl() { echo 0; }
    kmutil() { [ "$1" = "showloaded" ] && printf '  144 0 0x0 0x0 0x0 org.watchthelight.XeGfxDisplay (0.5) <1>\n'; return 0; }
    run_main >/dev/null 2>&1
  ); then fail "case7 should refuse on loaded XeGfxDisplay"; fi
  bash ./setup-all.sh --help >/dev/null 2>&1 || fail "case7 --help failed"
) & PIDS+=($!)

rc=0
for pid in "${PIDS[@]}"; do wait "$pid" || rc=1; done
[ "$rc" -eq 0 ] || exit 1
echo "PASS: setup-all.sh preflight, KMS guard & transactional rollback tests (7 scenarios)"
