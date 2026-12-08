#!/usr/bin/env bash
# rollback-auxkc.sh -- Safe rollback of AuxiliaryKernelExtensions.kc to the golden baseline
# (XeGfxAccel 0.9.7 + XeGfxIntelFB 0.10.9 + XeGfxAGDC 0.1.1). Keeps XeGfx.kext ESP-only.
set -euo pipefail
export LC_ALL=C

usage() { echo "Usage: sudo bash $0 [--backup <dir>] [--keep-bootarg] [--force-legacy-prekms]" >&2; }
inspect_kc() { kmutil inspect -a x86_64 -A "$1" 2>/dev/null || true; }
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
verify_kc_contents() {
  local ins="$1" label="$2"
  ! printf '%s\n' "$ins" | grep -q '^org\.watchthelight\.XeGfx[[:space:]]' || { echo "ABORT: $label contains org.watchthelight.XeGfx." >&2; return 1; }
  printf '%s\n' "$ins" | grep -qE '^org\.watchthelight\.XeGfxAccel[[:space:]]+0\.9\.7([[:space:]]|$)' || { echo "ABORT: $label missing XeGfxAccel 0.9.7." >&2; return 1; }
  printf '%s\n' "$ins" | grep -qE '^org\.watchthelight\.XeGfxIntelFB[[:space:]]+0\.10\.9([^0-9[:space:]][^[:space:]]*)?([[:space:]]|$)' || { echo "ABORT: $label missing XeGfxIntelFB 0.10.9." >&2; return 1; }
  printf '%s\n' "$ins" | grep -qE '^org\.watchthelight\.XeGfxAGDC[[:space:]]+0\.1\.1([[:space:]]|$)' || { echo "ABORT: $label missing XeGfxAGDC 0.1.1." >&2; return 1; }
}

KEEP_BOOTARG=0 EXPLICIT_BK="" FORCE_LEGACY_PREKMS=0
while [ $# -gt 0 ]; do
  case "$1" in
    --keep-bootarg)        KEEP_BOOTARG=1; shift ;;
    --backup)              [ $# -ge 2 ] || { echo "ERROR: --backup requires a directory" >&2; exit 2; }; EXPLICIT_BK="$2"; shift 2 ;;
    --force-legacy-prekms) FORCE_LEGACY_PREKMS=1; shift ;;
    -h|--help)             usage; exit 0 ;;
    *)                     echo "ERROR: Unknown option: $1" >&2; usage; exit 2 ;;
  esac
done
if [ "$FORCE_LEGACY_PREKMS" -ne 1 ] && kms_stack_active; then
  echo "REFUSED (rollback-auxkc.sh): Active KMS display stack detected (-xedisp=1 in kern.bootargs or XeGfxDisplay loaded)." >&2
  echo "  rollback-auxkc.sh targets the legacy pre-KMS baseline (XeGfxAccel 0.9.7 + XeGfxIntelFB 0.10.9 + XeGfxAGDC 0.1.1) and would leave XeGfxDisplay.kext / -xedisp=1 in a broken hybrid state." >&2
  echo "  Re-run with --force-legacy-prekms only if you intentionally reverted to the pre-KMS stack." >&2
  exit 1
fi
[ "$(id -u)" -eq 0 ] || { usage; exit 2; }

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
EXT="/Library/Extensions"
KC="/Library/KernelCollections/AuxiliaryKernelExtensions.kc"
BK="$EXPLICIT_BK"

if [ -z "$BK" ]; then
  while IFS= read -r cand; do
    [ -n "$cand" ] && [ -f "$cand/AuxiliaryKernelExtensions.kc" ] || continue
    if verify_kc_contents "$(inspect_kc "$cand/AuxiliaryKernelExtensions.kc")" "$cand" >/dev/null 2>&1; then BK="$cand"; break; fi
  done < <(ls -1dt /Library/XeGfx/backup-native-hidpi-* 2>/dev/null || true)
fi

if [ -z "$BK" ] || [ ! -f "$BK/AuxiliaryKernelExtensions.kc" ]; then
  echo "ERROR: No verified golden baseline (XeGfxAccel 0.9.7 + XeGfxIntelFB 0.10.9 + XeGfxAGDC 0.1.1) backup found." >&2
  while IFS= read -r cand; do
    [ -n "$cand" ] || continue; echo "  $cand:" >&2
    inspect_kc "$cand/AuxiliaryKernelExtensions.kc" | grep -E 'watchthelight|XeGfx' | sed 's/^/    /' >&2 || true
  done < <(ls -1dt /Library/XeGfx/backup-native-hidpi-* 2>/dev/null || true)
  echo "Use --backup <dir> to explicitly force a specific backup directory." >&2
  exit 1
fi

echo "=== Rolling back AuxKC from: $BK ==="
INS="$(inspect_kc "$BK/AuxiliaryKernelExtensions.kc")"
printf '%s\n' "$INS" | grep -E 'watchthelight|XeGfx' || true
verify_kc_contents "$INS" "Backup AuxKC ($BK)"

for k in XeGfxAccel.kext XeGfxIntelFB.kext; do
  [ -d "$BK/$k" ] || { echo "ABORT: Backup $BK missing $k." >&2; exit 1; }
  codesign --verify --strict "$BK/$k"
done
for k in XeGfxAccel.kext XeGfxIntelFB.kext; do
  rm -rf "$EXT/$k.rollback-new"
  ditto --norsrc --noextattr "$BK/$k" "$EXT/$k.rollback-new"
  chown -R root:wheel "$EXT/$k.rollback-new" && chmod -R 755 "$EXT/$k.rollback-new"
  codesign --verify --strict "$EXT/$k.rollback-new"
  rm -rf "$EXT/$k" && mv -f "$EXT/$k.rollback-new" "$EXT/$k"
done
if [ -e "$EXT/XeGfx.kext" ]; then echo "WARNING: Removing stray $EXT/XeGfx.kext (ESP-only)" >&2; rm -rf "$EXT/XeGfx.kext"; fi

cp -p "$BK/AuxiliaryKernelExtensions.kc" "$KC.rollback-tmp" && mv -f "$KC.rollback-tmp" "$KC"
kcditto && sync
nvram -d xeintelfb-starts 2>/dev/null || true; nvram xeintelfb-starts=%00 2>/dev/null || true
GPU_DESKTOP="/Library/XeGfx/desktop"
if [ -e "$GPU_DESKTOP/boot-pending" ] || [ -L "$GPU_DESKTOP/boot-pending" ] || [ -e "$GPU_DESKTOP/autostart-off" ] || [ -L "$GPU_DESKTOP/autostart-off" ]; then
  echo "Preserved GPU autostart/fuse state ($GPU_DESKTOP). Re-enable via: sudo bash $GPU_DESKTOP/activate-gpu-desktop.sh --daemon on"
fi

echo ""; echo "=== Verified Live AuxKC After Rollback ==="
LIVE_INS="$(inspect_kc "$KC")"
printf '%s\n' "$LIVE_INS" | grep -E 'watchthelight|XeGfx' || true
verify_kc_contents "$LIVE_INS" "Live AuxKC ($KC)"

if [ "$KEEP_BOOTARG" -eq 0 ]; then
  MNT="/Volumes/OC_ESP"; WAS_MOUNTED=0
  if [ -d "$MNT" ] && mount | grep -q " on $MNT "; then WAS_MOUNTED=1; fi
  if [ -f "$SCRIPT_DIR/macos-dev.sh" ] && bash "$SCRIPT_DIR/macos-dev.sh" mount-esp >/dev/null 2>&1; then
    CFG="$MNT/EFI/OC/config.plist"
    if [ -f "$CFG" ]; then
      /usr/bin/python3 - "$CFG" <<'PY'
import os, plistlib, subprocess, sys, tempfile
p = sys.argv[1]; g = "7C436110-AB2A-4BBB-A880-FE41995C9F82"
with open(p, "rb") as f: d = plistlib.load(f)
ba = d["NVRAM"]["Add"][g].get("boot-args", "")
new_ba = " ".join(t for t in ba.split() if t != "-xeintelfboff")
if new_ba != ba:
    d["NVRAM"]["Add"][g]["boot-args"] = new_ba
    fd, tmp = tempfile.mkstemp(prefix=".cfg.", dir=os.path.dirname(p))
    try:
        with os.fdopen(fd, "wb") as f: plistlib.dump(d, f, fmt=plistlib.FMT_XML, sort_keys=False)
        subprocess.run(["plutil", "-lint", tmp], check=True, stdout=subprocess.DEVNULL)
        os.replace(tmp, p)
    except BaseException:
        os.unlink(tmp); raise
    print("Removed temporary -xeintelfboff from OC_ESP config.plist")
else:
    print("OC_ESP config.plist already clean (no -xeintelfboff)")
PY
    fi
    if [ -d "$MNT/TahoeXeGfx" ] && [ -f "$0" ] && [ "$SCRIPT_DIR/$(basename "$0")" != "$MNT/TahoeXeGfx/rollback-auxkc.sh" ]; then cp -f "$0" "$MNT/TahoeXeGfx/rollback-auxkc.sh" 2>/dev/null || true; fi
    sync
    if [ "$WAS_MOUNTED" -eq 0 ]; then diskutil unmount "$MNT" >/dev/null 2>&1 || true; fi
  fi
fi
echo ""; echo "AuxKC rollback complete (XeGfxAccel 0.9.7 + XeGfxIntelFB 0.10.9 verified). Reboot to return to clean baseline."
