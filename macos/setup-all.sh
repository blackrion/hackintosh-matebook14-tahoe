#!/bin/bash
# setup-all.sh [all|rescue|install] -- HUAWEI MateBook 14 2024 (FLMH-XX-PCB) Tahoe XeGfx Rescue & Installer
set -euo pipefail
export LC_ALL=C

MODE="${1:-all}"
case "$MODE" in all|rescue|install) ;; *) echo "Usage: sudo bash $0 [all|rescue|install]" >&2; exit 2 ;; esac
[ "$(id -u)" -eq 0 ] || { echo "Please run with sudo: sudo bash $0 $MODE" >&2; exit 1; }

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
ESP_MNT="$(cd "$SCRIPT_DIR/.." && pwd)"
DRIVERS_ZIP="${DRIVERS_ZIP:-$SCRIPT_DIR/xegfx-drivers-20261123-0001.zip}"
FB0109_ZIP="${FB0109_ZIP:-$SCRIPT_DIR/XeGfxIntelFB-0.10.9-flmh.zip}"
TS="$(date +%Y%m%d-%H%M%S)"
REPORT="$SCRIPT_DIR/reports/setup-$TS"
mkdir -p "$REPORT"
exec > >(tee "$REPORT/setup.log") 2>&1

EXT="/Library/Extensions"
KC="/Library/KernelCollections/AuxiliaryKernelExtensions.kc"
KB="/System/Library/KernelCollections/BootKernelExtensions.kc"
KS="/System/Library/KernelCollections/SystemKernelExtensions.kc"
K="/System/Library/Kernels/kernel"
GPU="/Library/GPUBundles"
NVMTL="$GPU/nvmtl"
QUAR="/Library/XeGfx/quarantine-$TS"
STAGE="/tmp/flmh-xegfx-stage-$TS"

trap 'rm -rf "$STAGE" 2>/dev/null || true' EXIT
echo "=== MateBook 14 2024 (FLMH-XX-PCB) Tahoe XeGfx Setup ($MODE) @ $TS ==="
echo "macOS: $(sw_vers -productVersion) ($(sw_vers -buildVersion)), safeboot=$(sysctl -n kern.safeboot 2>/dev/null || echo ?), ESP=$ESP_MNT"

reset_fb_guard() { nvram -d xeintelfb-starts 2>/dev/null || true; nvram xeintelfb-starts=%00 2>/dev/null || true; }

run_kmutil_aux() {
  local karg=(--allow-missing-kdk) repos=(--repository "$EXT")
  if [ -f "$K" ]; then karg+=(--kernel "$K"); fi
  if [ -d /Library/Apple/System/Library/Extensions ]; then repos+=(--repository /Library/Apple/System/Library/Extensions); fi
  kmutil create -n aux --volume-root / "${karg[@]}" -B "$KB" -S "$KS" "${repos[@]}" -A "$1" -z > "$2" 2>&1
}

do_rescue() {
  echo ""; echo "== [Phase 1] Forensics & Cleaning Previous Changes =="
  mkdir -p "$QUAR" "$REPORT/diag"
  {
    echo "--- $EXT ---"; ls -la "$EXT" 2>&1 || true
    echo "--- $GPU ---"; ls -la "$GPU" 2>&1 || true
    echo "--- /Library/LaunchDaemons ---"; ls -la /Library/LaunchDaemons 2>&1 || true
    echo "--- AuxKC (before) ---"; kmutil inspect -a x86_64 -A "$KC" 2>&1 || true
  } > "$REPORT/before-state.txt"

  for f in /Library/Logs/DiagnosticReports/*.panic /Library/Logs/DiagnosticReports/Retired/*.panic /Library/Logs/DiagnosticReports/*WindowServer*.ips; do
    if [ -e "$f" ]; then cp -p "$f" "$REPORT/diag/" 2>/dev/null || true; fi
  done
  if [ -f "$KC" ]; then cp -p "$KC" "$QUAR/AuxiliaryKernelExtensions.kc.before"; fi

  # Quarantine previous GPU/XeGfx kexts (XeGfx.kext MUST NOT be in /Library/Extensions or AuxKC!)
  for k in XeGfx.kext XeGfxAccel.kext XeGfxAGDC.kext XeGfxIntelFB.kext XgFbMove.kext NMIntelFB.kext NMXGPU.kext NMXAccel.kext; do
    if [ -e "$EXT/$k" ]; then echo "Quarantining $EXT/$k -> $QUAR/"; mv -f "$EXT/$k" "$QUAR/$k"; fi
  done
  if [ -e "$GPU/NVMTLDriver.bundle" ]; then echo "Quarantining $GPU/NVMTLDriver.bundle -> $QUAR/"; mv -f "$GPU/NVMTLDriver.bundle" "$QUAR/NVMTLDriver.bundle"; fi
  for p in /Library/LaunchDaemons/*xegfx*.plist /Library/LaunchDaemons/*nvmtl*.plist; do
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

rollback_ext() { rm -rf "$EXT/XeGfxAccel.kext" "$EXT/XeGfxAGDC.kext" "$EXT/XeGfxIntelFB.kext" "$KC.flmh-new"; exit 1; }

do_install() {
  echo ""; echo "== [Phase 2] Power Settings & Userland Metal/ANV Stack =="
  [ -f "$DRIVERS_ZIP" ] && [ -f "$FB0109_ZIP" ] && [ -f "$SCRIPT_DIR/nvmtl-allow.txt" ] || { echo "ERROR: Missing driver zips or nvmtl-allow.txt" >&2; exit 1; }
  pmset -a sleep 0 disablesleep 1 hibernatemode 0 standby 0 autopoweroff 0 powernap 0
  pmset -a displaysleep 5

  rm -rf "$STAGE" && mkdir -p "$STAGE/fb0109" "$NVMTL" /Library/XeGfx/desktop
  ditto -x -k "$DRIVERS_ZIP" "$STAGE"; ditto -x -k "$FB0109_ZIP" "$STAGE/fb0109"
  local src="$STAGE/xegfx-drivers" olddrm
  [ -d "$src/Library-Extensions" ] && [ -d "$STAGE/fb0109/XeGfxIntelFB.kext" ] || { echo "ERROR: Unexpected zip layout" >&2; exit 1; }

  for f in libdrm.2.dylib libvulkan_intel.dylib libnvmtl_translate.dylib; do
    ditto --norsrc --noextattr "$src/Library-GPUBundles/nvmtl/$f" "$NVMTL/$f.new"
    install_name_tool -id "$NVMTL/$f" "$NVMTL/$f.new"
    if [ "$f" = "libvulkan_intel.dylib" ]; then
      olddrm="$(otool -L "$NVMTL/$f.new" | awk '/libdrm\.2\.dylib/ {print $1; exit}')"
      if [ -n "$olddrm" ] && [ "$olddrm" != "$NVMTL/libdrm.2.dylib" ]; then install_name_tool -change "$olddrm" "$NVMTL/libdrm.2.dylib" "$NVMTL/$f.new"; fi
    fi
    xattr -cr "$NVMTL/$f.new" 2>/dev/null || true
    codesign -s - -f "$NVMTL/$f.new" > /dev/null 2>&1 && codesign --verify --strict "$NVMTL/$f.new" > /dev/null 2>&1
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
  codesign -s - -f "$GPU/NVMTLDriver.bundle.new" > "$REPORT/codesign-plugin.log" 2>&1
  codesign --verify --strict "$GPU/NVMTLDriver.bundle.new" >> "$REPORT/codesign-plugin.log" 2>&1
  rm -rf "$GPU/NVMTLDriver.bundle" && mv -f "$GPU/NVMTLDriver.bundle.new" "$GPU/NVMTLDriver.bundle"

  cp -f "$SCRIPT_DIR/nvmtl-allow.txt" "$GPU/nvmtl-allow.txt"
  chown root:wheel "$GPU/nvmtl-allow.txt" && chmod 644 "$GPU/nvmtl-allow.txt"
  rm -rf /Library/Caches/com.apple.iconservices.store /private/var/folders/*/*/*/com.apple.dock.iconcache /private/var/folders/*/*/*/com.apple.iconservices* 2>/dev/null || true
  killall -9 iconservicesagent iconservicesd Dock 2>/dev/null || true

  touch /Library/XeGfx/stage4-move-in-kext
  echo "reader=in-process" > /Library/XeGfx/desktop/gpupass-ok
  echo "$QUAR" > /Library/XeGfx/desktop/backup.txt

  echo ""; echo "== [Phase 3] Installing AuxKC Kexts (XeGfxAccel 0.9.7, XeGfxAGDC 0.1.1, XeGfxIntelFB 0.10.9) =="
  # CRITICAL: NEVER copy XeGfx.kext into /Library/Extensions; it lives ONLY in OpenCore EFI/OC/Kexts!
  install_ext_kext "$src/Library-Extensions/XeGfxAccel.kext" "XeGfxAccel.kext"
  install_ext_kext "$src/Library-Extensions/XeGfxAGDC.kext" "XeGfxAGDC.kext"
  install_ext_kext "$STAGE/fb0109/XeGfxIntelFB.kext" "XeGfxIntelFB.kext"

  rm -f "$KC.flmh-new"
  if ! run_kmutil_aux "$KC.flmh-new" "$REPORT/kmutil-install.log"; then
    echo "ERROR: kmutil create FAILED! Rolling back /Library/Extensions." >&2
    tail -40 "$REPORT/kmutil-install.log" >&2; rollback_ext
  fi
  local ins; ins="$(kmutil inspect -a x86_64 -A "$KC.flmh-new" 2>/dev/null)"
  printf '%s\n' "$ins" > "$REPORT/auxkc-inspect.txt"
  for b in org.watchthelight.XeGfxAccel org.watchthelight.XeGfxAGDC org.watchthelight.XeGfxIntelFB; do
    printf '%s\n' "$ins" | grep -q "^$b[[:space:]]" || { echo "ERROR: $b missing from AuxKC! Rolling back." >&2; rollback_ext; }
  done
  if printf '%s\n' "$ins" | grep -q "^org\.watchthelight\.XeGfx[[:space:]]"; then
    echo "ERROR: org.watchthelight.XeGfx accidentally entered AuxKC! Rolling back." >&2; rollback_ext
  fi

  mv -f "$KC.flmh-new" "$KC"
  kcditto > "$REPORT/kcditto-install.log" 2>&1 || true
  reset_fb_guard
  cp -f "$SCRIPT_DIR/activate-gpu-desktop.sh" "$SCRIPT_DIR/rollback-auxkc.sh" "$SCRIPT_DIR/macos-dev.sh" "$SCRIPT_DIR/check_invariants.py" "$SCRIPT_DIR/nvmtl-allow.txt" /Library/XeGfx/desktop/
  chmod 755 /Library/XeGfx/desktop/*.sh && chmod 644 /Library/XeGfx/desktop/nvmtl-allow.txt /Library/XeGfx/desktop/check_invariants.py
  echo "AuxKC linked & verified (XeGfxAccel 0.9.7 + XeGfxAGDC 0.1.1 + XeGfxIntelFB 0.10.9)."
}

case "$MODE" in all|rescue) do_rescue ;; esac
case "$MODE" in all|install) do_install ;; esac
strip_safe_mode_flag; sync
echo ""; echo "SUCCESS! Next: sudo reboot -> log in -> sudo bash /Library/XeGfx/desktop/activate-gpu-desktop.sh (log: $REPORT/setup.log)"
