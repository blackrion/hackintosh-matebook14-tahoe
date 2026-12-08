#!/bin/bash
# setup-all.sh [all|rescue|install] [--force-legacy-prekms] -- HUAWEI MateBook 14 2024 (FLMH-XX-PCB) Tahoe XeGfx Rescue & Installer
set -euo pipefail
export LC_ALL=C

usage() { echo "Usage: sudo bash $0 [all|rescue|install] [--force-legacy-prekms]" >&2; }

FORCE_LEGACY_PREKMS="${FORCE_LEGACY_PREKMS:-0}"
MODE=""
for _arg in "$@"; do
  case "$_arg" in
    all|rescue|install)
      [ -z "$MODE" ] || { usage; exit 2; }
      MODE="$_arg" ;;
    --force-legacy-prekms) FORCE_LEGACY_PREKMS=1 ;;
    -h|--help) usage; exit 0 ;;
    *) usage; exit 2 ;;
  esac
done
MODE="${MODE:-all}"

SCRIPT_DIR="${SETUP_SCRIPT_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)}"
ESP_MNT="${SETUP_ESP_MNT:-$(cd "$SCRIPT_DIR/.." && pwd)}"
DRIVERS_ZIP="${DRIVERS_ZIP:-$SCRIPT_DIR/xegfx-drivers-20261123-0001.zip}"
FB0109_ZIP="${FB0109_ZIP:-$SCRIPT_DIR/XeGfxIntelFB-0.10.9-flmh.zip}"
TS="${SETUP_TS:-$(date +%Y%m%d-%H%M%S)}"
REPORT="${SETUP_REPORT:-$SCRIPT_DIR/reports/setup-$TS}"

EXT="${SETUP_EXT:-/Library/Extensions}"
KC="${SETUP_KC:-/Library/KernelCollections/AuxiliaryKernelExtensions.kc}"
KB="${SETUP_KB:-/System/Library/KernelCollections/BootKernelExtensions.kc}"
KS="${SETUP_KS:-/System/Library/KernelCollections/SystemKernelExtensions.kc}"
K="${SETUP_K:-/Library/Kernels/kernel}"
GPU="${SETUP_GPU:-/Library/GPUBundles}"
NVMTL="$GPU/nvmtl"
XEGFX_DIR="${SETUP_XEGFX_DIR:-/Library/XeGfx}"
LAUNCHD_DIR="${SETUP_LAUNCHD_DIR:-/Library/LaunchDaemons}"
QUAR="${SETUP_QUAR:-$XEGFX_DIR/quarantine-$TS}"
STAGE="${SETUP_STAGE:-}"
PREFLIGHT_DONE=0
ROLLBACK_ACTIVE=0

reset_fb_guard() { nvram -d xeintelfb-starts 2>/dev/null || true; nvram xeintelfb-starts=%00 2>/dev/null || true; }

has_boot_arg() {
  local want="$1" args tok noglob=0
  args="$(sysctl -n kern.bootargs 2>/dev/null || true)"; [ -n "$args" ] || return 1
  case "$-" in *f*) noglob=1 ;; *) set -f ;; esac
  for tok in $args; do
    if [ "$tok" = "$want" ]; then [ "$noglob" -eq 1 ] || set +f; return 0; fi
  done
  [ "$noglob" -eq 1 ] || set +f
  return 1
}

kms_stack_active() {
  has_boot_arg -xedisp=1 && return 0
  kmutil showloaded --list-only 2>/dev/null | grep -Eq 'org\.watchthelight\.XeGfxDisplay \(' && return 0
  return 1
}

require_legacy_prekms_guard() {
  [ "${FORCE_LEGACY_PREKMS:-0}" = "1" ] && return 0
  if kms_stack_active; then
    echo "REFUSED (setup-all.sh $MODE): Active KMS display stack detected (-xedisp=1 in kern.bootargs or XeGfxDisplay loaded)." >&2
    echo "  setup-all.sh is a legacy pre-KMS installer (NVMTLDriver + XeGfxAccel 0.9.7) and would leave XeGfxDisplay/XeMTLDriver in a broken hybrid AuxKC state." >&2
    echo "  Re-run with --force-legacy-prekms only if you intentionally reverted to the pre-KMS stack." >&2
    return 1
  fi
  return 0
}

run_kmutil_aux() {
  local karg=(--allow-missing-kdk) repos=(--repository "$EXT")
  if [ -f "$K" ]; then karg+=(--kernel "$K"); fi
  if [ -d /Library/Apple/System/Library/Extensions ]; then repos+=(--repository /Library/Apple/System/Library/Extensions); fi
  kmutil create -n aux --volume-root / "${karg[@]}" -B "$KB" -S "$KS" "${repos[@]}" -A "$1" -z > "$2" 2>&1
}

preflight_install() {
  echo ""; echo "== [Preflight] Validating Archives, Layout & Allowlist (Read-Only) =="
  local missing=0 req d f
  for req in "$DRIVERS_ZIP" "$FB0109_ZIP" "$SCRIPT_DIR/nvmtl-allow.txt"; do
    if [ ! -s "$req" ]; then
      echo "ERROR: Missing or empty required input: $req" >&2
      missing=1
    fi
  done
  [ "$missing" -eq 0 ] || return 1

  if [ -f "$SCRIPT_DIR/check_invariants.py" ] && command -v /usr/bin/python3 >/dev/null 2>&1; then
    /usr/bin/python3 "$SCRIPT_DIR/check_invariants.py" nvmtl-allow "$SCRIPT_DIR/nvmtl-allow.txt" >/dev/null || {
      echo "ERROR: nvmtl-allow.txt failed invariant validation" >&2
      return 1
    }
  fi

  if [ -z "$STAGE" ]; then
    STAGE="$(mktemp -d "${TMPDIR:-/tmp}/flmh-xegfx-stage-${TS}.XXXXXX")"
  else
    rm -rf "$STAGE" && mkdir -p "$STAGE"
  fi
  mkdir -p "$STAGE/fb0109"
  local p_drv p_fb rc_drv=0 rc_fb=0
  ditto -x -k "$DRIVERS_ZIP" "$STAGE" & p_drv=$!
  ditto -x -k "$FB0109_ZIP" "$STAGE/fb0109" & p_fb=$!
  wait "$p_drv" || rc_drv=$?
  wait "$p_fb" || rc_fb=$?
  [ "$rc_drv" -eq 0 ] || { echo "ERROR: Failed to extract $DRIVERS_ZIP" >&2; return 1; }
  [ "$rc_fb" -eq 0 ] || { echo "ERROR: Failed to extract $FB0109_ZIP" >&2; return 1; }

  local src="$STAGE/xegfx-drivers"
  for d in "$src/Library-Extensions/XeGfxAccel.kext" "$src/Library-Extensions/XeGfxAGDC.kext" \
           "$STAGE/fb0109/XeGfxIntelFB.kext" "$src/Library-GPUBundles/NVMTLDriver.bundle"; do
    [ -d "$d" ] || { echo "ERROR: Unexpected zip layout (missing directory $d)" >&2; return 1; }
  done
  for f in libdrm.2.dylib libvulkan_intel.dylib libnvmtl_translate.dylib; do
    [ -s "$src/Library-GPUBundles/nvmtl/$f" ] || { echo "ERROR: Unexpected zip layout (missing $f)" >&2; return 1; }
  done
  PREFLIGHT_DONE=1
  echo "Preflight OK: archives staged and verified in $STAGE (live state untouched)."
}

backup_live_state() {
  mkdir -p "$QUAR" "$REPORT/diag"
  if [ -f "$KC" ] && [ ! -e "$QUAR/AuxiliaryKernelExtensions.kc.before" ]; then
    cp -p "$KC" "$QUAR/AuxiliaryKernelExtensions.kc.before"
  fi
  if [ -d "$NVMTL" ] && [ ! -e "$QUAR/nvmtl.before" ]; then
    cp -Rp "$NVMTL" "$QUAR/nvmtl.before"
  fi
  if [ -f "$GPU/nvmtl-allow.txt" ] && [ ! -e "$QUAR/nvmtl-allow.txt.before" ]; then
    cp -p "$GPU/nvmtl-allow.txt" "$QUAR/nvmtl-allow.txt.before"
  fi
  if [ ! -e "$REPORT/pmset-before.txt" ]; then
    pmset -g custom > "$REPORT/pmset-before.txt" 2>&1 || true
  fi
}

do_rescue() {
  echo ""; echo "== [Phase 1] Forensics & Cleaning Previous Changes =="
  backup_live_state
  {
    echo "--- $EXT ---"; ls -la "$EXT" 2>&1 || true
    echo "--- $GPU ---"; ls -la "$GPU" 2>&1 || true
    echo "--- $LAUNCHD_DIR ---"; ls -la "$LAUNCHD_DIR" 2>&1 || true
    echo "--- AuxKC (before) ---"; kmutil inspect -a x86_64 -A "$KC" 2>&1 || true
  } > "$REPORT/before-state.txt"

  if [ "$XEGFX_DIR" = "/Library/XeGfx" ]; then
    for f in /Library/Logs/DiagnosticReports/*.panic /Library/Logs/DiagnosticReports/Retired/*.panic /Library/Logs/DiagnosticReports/*WindowServer*.ips; do
      if [ -e "$f" ]; then cp -p "$f" "$REPORT/diag/" 2>/dev/null || true; fi
    done
  fi

  # Quarantine previous GPU/XeGfx kexts (XeGfx.kext MUST NOT be in /Library/Extensions or AuxKC!)
  for k in XeGfx.kext XeGfxAccel.kext XeGfxAGDC.kext XeGfxIntelFB.kext XgFbMove.kext NMIntelFB.kext NMXGPU.kext NMXAccel.kext; do
    if [ -e "$EXT/$k" ]; then echo "Quarantining $EXT/$k -> $QUAR/"; mv -f "$EXT/$k" "$QUAR/$k"; fi
  done
  if [ -e "$GPU/NVMTLDriver.bundle" ]; then echo "Quarantining $GPU/NVMTLDriver.bundle -> $QUAR/"; mv -f "$GPU/NVMTLDriver.bundle" "$QUAR/NVMTLDriver.bundle"; fi
  for p in "$LAUNCHD_DIR"/*xegfx*.plist "$LAUNCHD_DIR"/*nvmtl*.plist; do
    if [ -e "$p" ]; then echo "Unloading & quarantining LaunchDaemon $p"; launchctl bootout system "$p" 2>/dev/null || true; mv -f "$p" "$QUAR/"; fi
  done

  reset_fb_guard; nvram -d xegfx-auto-pending 2>/dev/null || true
  if [ "$MODE" = "rescue" ]; then
    echo "Rebuilding clean AuxKC without GPU kexts..."
    if run_kmutil_aux "$KC.clean-new" "$REPORT/kmutil-clean.log"; then
      mv -f "$KC.clean-new" "$KC"; kcditto > "$REPORT/kcditto-clean.log" 2>&1 || true; echo "Clean AuxKC rebuilt."
    else
      echo "Note: clean AuxKC empty/skipped; moving old AuxKC aside."
      if [ -f "$KC" ]; then mv -f "$KC" "$QUAR/AuxiliaryKernelExtensions.kc.removed"; fi
    fi
  fi
}

strip_safe_mode_flag() {
  local cfg="$ESP_MNT/EFI/OC/config.plist"
  [ -f "$cfg" ] || { echo "WARNING: $cfg not found; cannot auto-strip -x."; return 0; }
  echo ""; echo "== [Phase 4] Removing -x (Safe Mode) from $cfg for Normal Boot =="
  cp -p "$cfg" "$cfg.before-strip-x-$TS"
  /usr/bin/python3 - "$cfg" <<'PYEOF'
import os, plistlib, subprocess, sys, tempfile
p = sys.argv[1]; g = "7C436110-AB2A-4BBB-A880-FE41995C9F82"
with open(p, "rb") as f: c = plistlib.load(f)
new_ba = " ".join(t for t in c["NVRAM"]["Add"][g].get("boot-args", "").split() if t != "-x")
c["NVRAM"]["Add"][g]["boot-args"] = new_ba
fd, tmp = tempfile.mkstemp(prefix=".cfg.", dir=os.path.dirname(p))
try:
    with os.fdopen(fd, "wb") as f: plistlib.dump(c, f, fmt=plistlib.FMT_XML, sort_keys=False)
    subprocess.run(["plutil", "-lint", tmp], check=True, stdout=subprocess.DEVNULL)
    os.replace(tmp, p)
except BaseException:
    os.unlink(tmp); raise
print("Updated boot-args:", new_ba)
PYEOF
}

install_ext_kext() {
  local src_k="$1" name="$2"
  rm -rf "$EXT/$name.new"
  ditto --norsrc --noextattr "$src_k" "$EXT/$name.new"
  find "$EXT/$name.new" -name '._*' -delete
  if [ "$name" = "XeGfxIntelFB.kext" ]; then plutil -replace IOKitPersonalities.XeGfxIntelFramebuffer.IOPCIMatch -string "0x7d558086 0x7d678086" "$EXT/$name.new/Contents/Info.plist"; fi
  xattr -cr "$EXT/$name.new" 2>/dev/null || true
  chown -R root:wheel "$EXT/$name.new" && chmod -R 755 "$EXT/$name.new"
  codesign -s - -f "$EXT/$name.new" > "$REPORT/codesign-$name.log" 2>&1
  codesign --verify --strict "$EXT/$name.new" >> "$REPORT/codesign-$name.log" 2>&1
  rm -rf "$EXT/$name" && mv -f "$EXT/$name.new" "$EXT/$name"
}

restore_from_quarantine() {
  [ -d "$QUAR" ] || return 0
  echo "Restoring previous GPU stack from $QUAR ..." >&2
  mkdir -p "$EXT" "$GPU" "$(dirname "$KC")" "$LAUNCHD_DIR"
  local k p
  # Never restore banned XeGfx.kext into /Library/Extensions
  for k in XeGfxAccel.kext XeGfxAGDC.kext XeGfxIntelFB.kext XgFbMove.kext NMIntelFB.kext NMXGPU.kext NMXAccel.kext; do
    if [ -e "$QUAR/$k" ]; then
      rm -rf "$EXT/$k"
      cp -Rp "$QUAR/$k" "$EXT/$k"
    fi
  done
  if [ -e "$QUAR/NVMTLDriver.bundle" ]; then
    rm -rf "$GPU/NVMTLDriver.bundle"
    cp -Rp "$QUAR/NVMTLDriver.bundle" "$GPU/NVMTLDriver.bundle"
  else
    rm -rf "$GPU/NVMTLDriver.bundle"
  fi
  if [ -d "$QUAR/nvmtl.before" ]; then
    rm -rf "$NVMTL"
    cp -Rp "$QUAR/nvmtl.before" "$NVMTL"
  fi
  if [ -f "$QUAR/nvmtl-allow.txt.before" ]; then
    cp -p "$QUAR/nvmtl-allow.txt.before" "$GPU/nvmtl-allow.txt"
  fi
  for p in "$QUAR"/*xegfx*.plist "$QUAR"/*nvmtl*.plist; do
    if [ -e "$p" ]; then
      cp -p "$p" "$LAUNCHD_DIR/$(basename "$p")"
    fi
  done
  if [ -f "$QUAR/AuxiliaryKernelExtensions.kc.before" ]; then
    cp -p "$QUAR/AuxiliaryKernelExtensions.kc.before" "$KC"
    kcditto > "$REPORT/kcditto-rollback.log" 2>&1 || true
  fi
  echo "Rollback restore complete (backup kept at $QUAR)." >&2
}

rollback_ext() {
  trap - ERR
  [ "$ROLLBACK_ACTIVE" -eq 0 ] || exit 1
  ROLLBACK_ACTIVE=1
  rm -rf "$EXT/XeGfxAccel.kext" "$EXT/XeGfxAGDC.kext" "$EXT/XeGfxIntelFB.kext" \
         "$EXT/XeGfxAccel.kext.new" "$EXT/XeGfxAGDC.kext.new" "$EXT/XeGfxIntelFB.kext.new" \
         "$GPU/NVMTLDriver.bundle.new" "$KC.flmh-new"
  restore_from_quarantine
  exit 1
}

do_install() {
  [ "$PREFLIGHT_DONE" -eq 1 ] || preflight_install || return 1
  backup_live_state
  # In install-only mode (without prior do_rescue), snapshot live kexts & bundle before overwriting
  local k
  for k in XeGfxAccel.kext XeGfxAGDC.kext XeGfxIntelFB.kext; do
    if [ -e "$EXT/$k" ] && [ ! -e "$QUAR/$k" ]; then cp -Rp "$EXT/$k" "$QUAR/$k"; fi
  done
  if [ -e "$GPU/NVMTLDriver.bundle" ] && [ ! -e "$QUAR/NVMTLDriver.bundle" ]; then
    cp -Rp "$GPU/NVMTLDriver.bundle" "$QUAR/NVMTLDriver.bundle"
  fi

  trap 'rollback_ext' ERR
  echo ""; echo "== [Phase 2] Power Settings & Userland Metal/ANV Stack =="
  pmset -a sleep 0 disablesleep 1 hibernatemode 0 standby 0 autopoweroff 0 powernap 0
  pmset -a displaysleep 5

  mkdir -p "$NVMTL" "$XEGFX_DIR/desktop"
  local src="$STAGE/xegfx-drivers" olddrm f

  for f in libdrm.2.dylib libvulkan_intel.dylib libnvmtl_translate.dylib; do
    ditto --norsrc --noextattr "$src/Library-GPUBundles/nvmtl/$f" "$NVMTL/$f.new"
    install_name_tool -id "$NVMTL/$f" "$NVMTL/$f.new"
    if [ "$f" = "libvulkan_intel.dylib" ]; then
      olddrm="$(otool -L "$NVMTL/$f.new" | awk '/libdrm\.2\.dylib/ {print $1; exit}')"
      if [ -n "$olddrm" ] && [ "$olddrm" != "$NVMTL/libdrm.2.dylib" ]; then install_name_tool -change "$olddrm" "$NVMTL/libdrm.2.dylib" "$NVMTL/$f.new"; fi
    fi
    xattr -cr "$NVMTL/$f.new" 2>/dev/null || true
    codesign -s - -f "$NVMTL/$f.new" > /dev/null 2>&1 && codesign --verify --strict "$NVMTL/$f.new" > /dev/null 2>&1 || rollback_ext
    chown root:wheel "$NVMTL/$f.new" && chmod 755 "$NVMTL/$f.new" && mv -f "$NVMTL/$f.new" "$NVMTL/$f"
  done

  printf '{"file_format_version":"1.0.0","ICD":{"library_path":"/Library/GPUBundles/nvmtl/libvulkan_intel.dylib","api_version":"1.4.363"}}\n' > "$NVMTL/intel_icd.json"
  cat > "$NVMTL/nvrm610.conf" <<'EOF'
# HUAWEI MateBook 14 2024 (FLMH-XX-PCB, 8086:7D55, 2880x1920@120 OLED)
INTEL_DEBUG=nofc
NVMTL_DONTCARE_CLEARS=0
NVMTL_FBFETCH_WS=1
NVMTL_XE_UNIFIED=1
NVMTL_ASYNC_TEX_UPLOAD=0
NVMTL_VERBOSE=0
NVMTL_NO_FPS=1
MESA_SHADER_CACHE_DISABLE=false
MESA_SHADER_CACHE_MAX_SIZE=2G
EOF
  chown root:wheel "$NVMTL/intel_icd.json" "$NVMTL/nvrm610.conf" && chmod 644 "$NVMTL/intel_icd.json" "$NVMTL/nvrm610.conf"

  rm -rf "$GPU/NVMTLDriver.bundle.new"
  ditto --norsrc --noextattr "$src/Library-GPUBundles/NVMTLDriver.bundle" "$GPU/NVMTLDriver.bundle.new"
  find "$GPU/NVMTLDriver.bundle.new" -name '._*' -delete
  xattr -cr "$GPU/NVMTLDriver.bundle.new" 2>/dev/null || true
  chown -R root:wheel "$GPU/NVMTLDriver.bundle.new" && chmod -R u=rwX,go=rX "$GPU/NVMTLDriver.bundle.new"
  codesign -s - -f "$GPU/NVMTLDriver.bundle.new" > "$REPORT/codesign-plugin.log" 2>&1 || rollback_ext
  codesign --verify --strict "$GPU/NVMTLDriver.bundle.new" >> "$REPORT/codesign-plugin.log" 2>&1 || rollback_ext
  rm -rf "$GPU/NVMTLDriver.bundle" && mv -f "$GPU/NVMTLDriver.bundle.new" "$GPU/NVMTLDriver.bundle"

  cp -f "$SCRIPT_DIR/nvmtl-allow.txt" "$GPU/nvmtl-allow.txt"
  chown root:wheel "$GPU/nvmtl-allow.txt" && chmod 644 "$GPU/nvmtl-allow.txt"
  if [ "$XEGFX_DIR" = "/Library/XeGfx" ]; then
    rm -rf /Library/Caches/com.apple.iconservices.store /private/var/folders/*/*/*/com.apple.dock.iconcache /private/var/folders/*/*/*/com.apple.iconservices* 2>/dev/null || true
    killall -9 iconservicesagent iconservicesd Dock 2>/dev/null || true
  fi

  echo "$QUAR" > "$XEGFX_DIR/desktop/backup.txt"

  echo ""; echo "== [Phase 3] Installing AuxKC Kexts (XeGfxAccel 0.9.7, XeGfxAGDC 0.1.1, XeGfxIntelFB 0.10.9) =="
  # CRITICAL: NEVER copy XeGfx.kext into /Library/Extensions; it lives ONLY in OpenCore EFI/OC/Kexts!
  install_ext_kext "$src/Library-Extensions/XeGfxAccel.kext" "XeGfxAccel.kext" || rollback_ext
  install_ext_kext "$src/Library-Extensions/XeGfxAGDC.kext" "XeGfxAGDC.kext" || rollback_ext
  install_ext_kext "$STAGE/fb0109/XeGfxIntelFB.kext" "XeGfxIntelFB.kext" || rollback_ext

  rm -f "$KC.flmh-new"
  if ! run_kmutil_aux "$KC.flmh-new" "$REPORT/kmutil-install.log"; then
    echo "ERROR: kmutil create FAILED! Rolling back GPU stack." >&2
    tail -40 "$REPORT/kmutil-install.log" >&2; rollback_ext
  fi
  local ins; ins="$(kmutil inspect -a x86_64 -A "$KC.flmh-new" 2>/dev/null)"
  printf '%s\n' "$ins" > "$REPORT/auxkc-inspect.txt"
  local b
  for b in org.watchthelight.XeGfxAccel org.watchthelight.XeGfxAGDC org.watchthelight.XeGfxIntelFB; do
    printf '%s\n' "$ins" | grep -q "^$b[[:space:]]" || { echo "ERROR: $b missing from AuxKC! Rolling back." >&2; rollback_ext; }
  done
  if printf '%s\n' "$ins" | grep -q "^org\.watchthelight\.XeGfx[[:space:]]"; then
    echo "ERROR: org.watchthelight.XeGfx accidentally entered AuxKC! Rolling back." >&2; rollback_ext
  fi

  mv -f "$KC.flmh-new" "$KC"
  trap - ERR
  kcditto > "$REPORT/kcditto-install.log" 2>&1 || true
  reset_fb_guard
  local s
  for s in activate-gpu-desktop.sh rollback-auxkc.sh macos-dev.sh check_invariants.py nvmtl-allow.txt; do
    [ -f "$SCRIPT_DIR/$s" ] && cp -f "$SCRIPT_DIR/$s" "$XEGFX_DIR/desktop/$s"
  done
  chmod 755 "$XEGFX_DIR"/desktop/*.sh 2>/dev/null || true
  chmod 644 "$XEGFX_DIR/desktop/nvmtl-allow.txt" "$XEGFX_DIR/desktop/check_invariants.py" 2>/dev/null || true
  echo "AuxKC linked & verified (XeGfxAccel 0.9.7 + XeGfxAGDC 0.1.1 + XeGfxIntelFB 0.10.9)."
}

run_main() {
  [ "$(id -u)" -eq 0 ] || { echo "Please run with sudo: sudo bash $0 $MODE" >&2; exit 1; }
  require_legacy_prekms_guard || return 1
  mkdir -p "$REPORT"
  exec > >(tee "$REPORT/setup.log") 2>&1
  trap '[ -n "${STAGE:-}" ] && rm -rf "$STAGE" 2>/dev/null || true' EXIT
  echo "=== MateBook 14 2024 (FLMH-XX-PCB) Tahoe XeGfx Setup ($MODE) @ $TS ==="
  echo "macOS: $(sw_vers -productVersion) ($(sw_vers -buildVersion)), safeboot=$(sysctl -n kern.safeboot 2>/dev/null || echo ?), ESP=$ESP_MNT"
  # Always validate archives and layout before touching live kexts, bundles, daemons, or pmset.
  case "$MODE" in all|install) preflight_install || return 1 ;; esac
  case "$MODE" in all|rescue) do_rescue || return 1 ;; esac
  case "$MODE" in all|install) do_install || return 1 ;; esac
  strip_safe_mode_flag || return 1; sync
  echo ""; echo "SUCCESS! Next: sudo reboot -> log in -> sudo bash /Library/XeGfx/desktop/activate-gpu-desktop.sh (log: $REPORT/setup.log)"
}

if [ "${SETUP_ALL_SOURCE_ONLY:-0}" != "1" ]; then
  run_main
fi
