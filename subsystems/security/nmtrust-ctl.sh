#!/usr/bin/env bash
# nmtrust-ctl.sh -- Safe Step-1 / Step-2 / Rollback controller for NMTrust.kext
# and native macOS 26 Tahoe AMFI code signing on FLMH-XX-PCB.
#
# Reuses the triple OC_ESP mount guard (VolumeName == "OC_ESP", FAT32, >= 450 MB)
# so the Windows EFI partition is never touched. Never auto-reboots.
set -euo pipefail
export LC_ALL=C

ESP_MNT="/Volumes/OC_ESP"
STATE_DIR="/Library/XeGfx"
AMFI_ARGS="amfi_get_out_of_my_way=0x1 amfi=0x80 ipc_control_port_options=0"
NVRAM_BOOT_GUID="7C436110-AB2A-4BBB-A880-FE41995C9F82"

usage() {
  cat <<'EOF' >&2
Usage:
  bash subsystems/security/nmtrust-ctl.sh status [--config <path>] [--state-dir <dir>]
  sudo bash subsystems/security/nmtrust-ctl.sh arm-step1 [--kext-src <NMTrust.kext>] [--config <path>] [--dry-run]
  sudo bash subsystems/security/nmtrust-ctl.sh on [--config <path>] [--state-dir <dir>] [--dry-run]
  sudo bash subsystems/security/nmtrust-ctl.sh off [--config <path>] [--state-dir <dir>] [--dry-run]

Commands:
  status     Show live AMFI/NMTrust sysctls, armed state, and OpenCore config status
  arm-step1  Add/enable NMTrust.kext right after Lilu.kext; keep AMFIPass + AMFI args on
  on         Verify Step-1 live proof, then remove 3 AMFI boot-args, disable AMFIPass, arm recover
  off        Restore 3 AMFI boot-args, re-enable AMFIPass.kext, clear armed marker
EOF
}

CMD="${1:-}"
[ -n "$CMD" ] || { usage; exit 2; }
shift || true

DRY_RUN=0
EXPLICIT_CFG=""
KEXT_SRC=""

while [ $# -gt 0 ]; do
  case "$1" in
    --dry-run)   DRY_RUN=1; shift ;;
    --config)    [ $# -ge 2 ] || { echo "ERROR: --config requires a path" >&2; exit 2; }; EXPLICIT_CFG="$2"; shift 2 ;;
    --state-dir) [ $# -ge 2 ] || { echo "ERROR: --state-dir requires a dir" >&2; exit 2; }; STATE_DIR="$2"; shift 2 ;;
    --kext-src)  [ $# -ge 2 ] || { echo "ERROR: --kext-src requires a path" >&2; exit 2; }; KEXT_SRC="$2"; shift 2 ;;
    -h|--help)   usage; exit 0 ;;
    *)           echo "ERROR: Unknown option: $1" >&2; usage; exit 2 ;;
  esac
done

_SELF_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
_FLMH_LIB=""
for _cand in "$_SELF_DIR/_lib.sh" "$_SELF_DIR/../../platform/tools/_lib.sh"; do
  if [ -f "$_cand" ]; then _FLMH_LIB="$_cand"; break; fi
done
if [ -n "$_FLMH_LIB" ]; then
  # shellcheck source=../../platform/tools/_lib.sh
  source "$_FLMH_LIB"
else
  # Standalone fallback when deployed alone under /usr/local/xegfx/
  read_sysctl() {
    local key="$1"
    if [ -n "${FLMH_NMTRUST_TEST_SYSCTL:-}" ]; then
      /usr/bin/python3 - "$FLMH_NMTRUST_TEST_SYSCTL" "$key" <<'PYEOF'
import json, sys
data = json.loads(sys.argv[1])
val = data.get(sys.argv[2], "")
print("" if val is None else val)
PYEOF
      return 0
    fi
    /usr/sbin/sysctl -n "$key" 2>/dev/null || true
  }
  read_sysctl_int() {
    local v; v="$(read_sysctl "$1")"
    case "$v" in ''|*[!0-9]*) echo 0 ;; *) echo "$v" ;; esac
  }
  mount_verified_oc_esp() {
    local mnt="${1:-$ESP_MNT}"
    [ -d "$mnt" ] || /usr/sbin/diskutil mount OC_ESP >/dev/null
    [ -d "$mnt" ] || { echo "ERROR: Failed to mount $mnt" >&2; return 1; }
    /usr/bin/python3 - "$mnt" <<'PYEOF'
import plistlib, subprocess, sys
info = plistlib.loads(subprocess.check_output(["diskutil", "info", "-plist", sys.argv[1]]))
vol, fs, fs_name = info.get("VolumeName", ""), str(info.get("FilesystemType", "")).lower(), str(info.get("FilesystemName", ""))
size, dev = int(info.get("TotalSize", 0)), info.get("DeviceIdentifier", "")
if vol != "OC_ESP": raise SystemExit(f"ABORT: Refusing non-OC_ESP volume {vol!r} (device {dev})")
if "msdos" not in fs and "fat32" not in fs_name.lower(): raise SystemExit(f"ABORT: Refusing non-FAT32 filesystem {fs!r} / {fs_name!r}")
if size < 450_000_000: raise SystemExit(f"ABORT: Refusing small EFI volume ({size} B < 450 MB) on {dev}")
PYEOF
  }
fi

read_os_major() {
  local v=""
  if [ -n "${FLMH_NMTRUST_TEST_OSVER:-}" ]; then
    v="$FLMH_NMTRUST_TEST_OSVER"
  else
    v="$(/usr/bin/sw_vers -productVersion 2>/dev/null || true)"
  fi
  echo "${v%%.*}"
}

resolve_config() {
  if [ -n "$EXPLICIT_CFG" ]; then
    [ -f "$EXPLICIT_CFG" ] || { echo "ERROR: Missing config.plist: $EXPLICIT_CFG" >&2; return 1; }
    printf '%s\n' "$EXPLICIT_CFG"
    return 0
  fi
  mount_verified_oc_esp "$ESP_MNT" 1 || return 1
  local cfg="$ESP_MNT/EFI/OC/config.plist"
  [ -f "$cfg" ] || { echo "ERROR: Missing $cfg" >&2; return 1; }
  printf '%s\n' "$cfg"
}

case "$CMD" in
  status)
    echo "=== Live AMFI & NMTrust Status ==="
    echo "  os_major                 : $(read_os_major)"
    echo "  vm.cs_process_enforcement: $(read_sysctl_int vm.cs_process_enforcement)"
    echo "  vm.cs_library_validation : $(read_sysctl_int vm.cs_library_validation)"
    echo "  vm.cs_force_kill         : $(read_sysctl_int vm.cs_force_kill)"
    echo "  debug.nmtrust_routed     : $(read_sysctl_int debug.nmtrust_routed)"
    echo "  debug.nmtrust_hashes     : $(read_sysctl_int debug.nmtrust_hashes)"
    echo "  debug.nmtrust_allowed    : $(read_sysctl_int debug.nmtrust_allowed)"
    echo "  debug.nmtrust_elsewhere  : $(read_sysctl_int debug.nmtrust_elsewhere)"
    echo "  debug.nmtrust_passed     : $(read_sysctl_int debug.nmtrust_passed)"
    if [ -f "$STATE_DIR/nmtrust-armed" ]; then
      echo "  armed_marker             : present ($STATE_DIR/nmtrust-armed)"
    else
      echo "  armed_marker             : absent"
    fi
    if [ -n "$EXPLICIT_CFG" ] && [ -f "$EXPLICIT_CFG" ]; then
      CFG="$EXPLICIT_CFG"
    elif [ -f "$ESP_MNT/EFI/OC/config.plist" ]; then
      CFG="$ESP_MNT/EFI/OC/config.plist"
    else
      CFG=""
    fi
    if [ -n "$CFG" ]; then
      /usr/bin/python3 - "$CFG" "$NVRAM_BOOT_GUID" <<'PYEOF'
import plistlib, sys
cfg = plistlib.loads(open(sys.argv[1], "rb").read())
guid = sys.argv[2]
ba = str(cfg.get("NVRAM", {}).get("Add", {}).get(guid, {}).get("boot-args", ""))
kadd = cfg.get("Kernel", {}).get("Add", [])
by_bp = {e.get("BundlePath"): e.get("Enabled") for e in kadd}
print(f"  config_path              : {sys.argv[1]}")
print(f"  config.NMTrust.kext      : {by_bp.get('NMTrust.kext', 'missing')}")
print(f"  config.AMFIPass.kext     : {by_bp.get('AMFIPass.kext', 'missing')}")
print(f"  config.boot-args         : {ba}")
PYEOF
    fi
    exit 0
    ;;

  arm-step1|on|off)
    if [ "$DRY_RUN" -eq 0 ] && [ -z "$EXPLICIT_CFG" ] && [ "$(id -u)" -ne 0 ]; then
      echo "ERROR: Modifying live OC_ESP requires root (use sudo, or pass --dry-run / --config)." >&2
      exit 2
    fi
    CFG="$(resolve_config)"
    KEXTS_DIR="$(dirname "$CFG")/Kexts"
    ;;

  *)
    echo "ERROR: Unknown command: $CMD" >&2
    usage
    exit 2
    ;;
esac

if [ "$CMD" = "on" ]; then
  OS_MAJ="$(read_os_major)"
  ROUTED="$(read_sysctl_int debug.nmtrust_routed)"
  HASHES="$(read_sysctl_int debug.nmtrust_hashes)"
  ALLOWED="$(read_sysctl_int debug.nmtrust_allowed)"
  if [ "$OS_MAJ" != "26" ]; then
    echo "REFUSED: NMTrust AMFI activation is supported on macOS 26 Tahoe only (detected major=$OS_MAJ)." >&2
    exit 3
  fi
  if [ "$ROUTED" != "2" ] || [ "$HASHES" -lt 17 ] || [ "$ALLOWED" -lt 1 ]; then
    echo "REFUSED: Step-1 live proof not met (routed=$ROUTED want 2, hashes=$HASHES want >=17, allowed=$ALLOWED want >=1)." >&2
    echo "  Complete Step 1 (arm-step1 + nmtrust-sync.sh + manual reboot) first. Nothing was changed." >&2
    exit 3
  fi
fi

if [ "$CMD" = "arm-step1" ] && [ -n "$KEXT_SRC" ]; then
  [ -f "$KEXT_SRC/Contents/MacOS/NMTrust" ] && [ -f "$KEXT_SRC/Contents/Info.plist" ] || {
    echo "ERROR: Invalid --kext-src (missing Contents/MacOS/NMTrust or Info.plist): $KEXT_SRC" >&2
    exit 1
  }
  if [ "$DRY_RUN" -eq 1 ]; then
    echo "DRY-RUN: would stage $KEXT_SRC -> $KEXTS_DIR/NMTrust.kext"
  else
    mkdir -p "$KEXTS_DIR"
    rm -rf "$KEXTS_DIR/NMTrust.kext.new"
    /usr/bin/ditto --norsrc --noextattr "$KEXT_SRC" "$KEXTS_DIR/NMTrust.kext.new"
    rm -rf "$KEXTS_DIR/NMTrust.kext"
    mv -f "$KEXTS_DIR/NMTrust.kext.new" "$KEXTS_DIR/NMTrust.kext"
    echo "Staged NMTrust.kext -> $KEXTS_DIR/NMTrust.kext"
  fi
fi

/usr/bin/python3 - "$CMD" "$CFG" "$NVRAM_BOOT_GUID" "$AMFI_ARGS" "$DRY_RUN" <<'PYEOF'
from __future__ import annotations
import copy
import os
import pathlib
import plistlib
import shutil
import subprocess
import sys
import tempfile

cmd, cfg_s, guid, amfi_args_s, dry_s = sys.argv[1:6]
dry_run = dry_s == "1"
cfg_path = pathlib.Path(cfg_s)
amfi_tokens = amfi_args_s.split()
amfi_set = set(amfi_tokens)

raw_bytes = cfg_path.read_bytes()
cfg = plistlib.loads(raw_bytes)
new_cfg = copy.deepcopy(cfg)

kadd = new_cfg.setdefault("Kernel", {}).setdefault("Add", [])
nv_add = new_cfg.setdefault("NVRAM", {}).setdefault("Add", {}).setdefault(guid, {})
boot_args = str(nv_add.get("boot-args", ""))
toks = boot_args.split()

lilu_idx = next((i for i, e in enumerate(kadd) if e.get("BundlePath") == "Lilu.kext" and e.get("Enabled") is True), None)
if lilu_idx is None:
    raise SystemExit("ABORT: Enabled Lilu.kext not found in Kernel->Add.")

nm_idx = next((i for i, e in enumerate(kadd) if e.get("BundlePath") == "NMTrust.kext"), None)
amfi_idx = next((i for i, e in enumerate(kadd) if e.get("BundlePath") == "AMFIPass.kext"), None)

NMTRUST_ENTRY = {
    "Arch": "x86_64",
    "BundlePath": "NMTrust.kext",
    "Comment": "NullMoth NMTrust 1.0.0 (macOS 26 Tahoe GPUBundles CDHash allowlist)",
    "Enabled": True,
    "ExecutablePath": "Contents/MacOS/NMTrust",
    "MaxKernel": "25.99.99",
    "MinKernel": "25.0.0",
    "PlistPath": "Contents/Info.plist",
}

changes: list[str] = []

if cmd == "arm-step1":
    if nm_idx is None:
        kadd.insert(lilu_idx + 1, NMTRUST_ENTRY)
        changes.append("Kernel->Add: insert NMTrust.kext immediately after Lilu.kext (Enabled=true)")
    else:
        entry = kadd.pop(nm_idx)
        entry.update(NMTRUST_ENTRY)
        lilu_idx = next(i for i, e in enumerate(kadd) if e.get("BundlePath") == "Lilu.kext" and e.get("Enabled") is True)
        kadd.insert(lilu_idx + 1, entry)
        changes.append("Kernel->Add: normalize/enable NMTrust.kext immediately after Lilu.kext")
    if amfi_idx is not None:
        amfi_now = next((e for e in kadd if e.get("BundlePath") == "AMFIPass.kext"), None)
        if amfi_now is not None and amfi_now.get("Enabled") is not True:
            amfi_now["Enabled"] = True
            changes.append("Kernel->Add: ensure AMFIPass.kext Enabled=true for Step-1 proof boot")

elif cmd == "on":
    if nm_idx is None or kadd[nm_idx].get("Enabled") is not True:
        raise SystemExit("REFUSED: NMTrust.kext is missing or disabled in config.plist (run arm-step1 first).")
    if nm_idx != lilu_idx + 1:
        raise SystemExit(f"REFUSED: NMTrust.kext must be immediately after Lilu.kext (Lilu={lilu_idx}, NMTrust={nm_idx}).")
    # Reject unknown third-party AMFI disable flags so code signing is never enabled in name only
    for t in toks:
        if t in amfi_set:
            continue
        k = t.split("=", 1)[0]
        if k in ("amfi", "amfi_get_out_of_my_way", "amfi_allow_any_signature", "cs_enforcement_disable", "amfi_disable_library_validation"):
            raise SystemExit(f"REFUSED: Unrecognized AMFI boot-arg present ({t}); remove manually first.")
    new_toks = [t for t in toks if t not in amfi_set]
    removed = [t for t in toks if t in amfi_set]
    if removed:
        nv_add["boot-args"] = " ".join(new_toks)
        changes.append("boot-args: remove " + " ".join(removed))
    if amfi_idx is not None and kadd[amfi_idx].get("Enabled") is True:
        kadd[amfi_idx]["Enabled"] = False
        changes.append("Kernel->Add: disable AMFIPass.kext (kept on disk for rollback)")

elif cmd == "off":
    new_toks = list(toks)
    added = []
    for t in amfi_tokens:
        if t not in new_toks:
            new_toks.append(t)
            added.append(t)
    if added:
        nv_add["boot-args"] = " ".join(new_toks)
        changes.append("boot-args: restore " + " ".join(added))
    if amfi_idx is not None and kadd[amfi_idx].get("Enabled") is not True:
        kadd[amfi_idx]["Enabled"] = True
        changes.append("Kernel->Add: re-enable AMFIPass.kext")

if dry_run:
    print(f"DRY-RUN ({cmd}) target={cfg_path}:")
    for ch in changes or ["(no config.plist changes needed)"]:
        print(f"  - {ch}")
    raise SystemExit(0)

backup_path = cfg_path.parent / "config.plist.nmtrust-backup"
if not backup_path.exists():
    shutil.copy2(cfg_path, backup_path)

fd, tmp_name = tempfile.mkstemp(prefix=".cfg.nmtrust.", dir=str(cfg_path.parent))
try:
    with os.fdopen(fd, "wb") as fh:
        plistlib.dump(new_cfg, fh, fmt=plistlib.FMT_XML, sort_keys=False)
    subprocess.run(["/usr/bin/plutil", "-lint", tmp_name], check=True, stdout=subprocess.DEVNULL)
    os.replace(tmp_name, cfg_path)
except BaseException:
    if os.path.exists(tmp_name):
        os.unlink(tmp_name)
    raise

print(f"APPLIED ({cmd}) target={cfg_path} (backup={backup_path}):")
for ch in changes or ["(config.plist already in desired state)"]:
    print(f"  - {ch}")
PYEOF

ARMED_FILE="$STATE_DIR/nmtrust-armed"
if [ "$CMD" = "on" ]; then
  if [ "$DRY_RUN" -eq 1 ]; then
    echo "DRY-RUN: would write armed marker $ARMED_FILE"
  else
    mkdir -p "$STATE_DIR"
    cat > "$ARMED_FILE.tmp" <<EOF
ARMED_AT=$(date -u +%Y-%m-%dT%H:%M:%SZ)
REMOVED_ARGS=$AMFI_ARGS
AMFIPASS=off
EOF
    chmod 600 "$ARMED_FILE.tmp"
    mv -f "$ARMED_FILE.tmp" "$ARMED_FILE"
    echo "Armed auto-rollback marker: $ARMED_FILE"
    echo "Next: verify with 'sudo bash platform/tools/macos-dev.sh verify-esp' and reboot manually."
  fi
elif [ "$CMD" = "off" ]; then
  if [ "$DRY_RUN" -eq 1 ]; then
    echo "DRY-RUN: would remove armed marker $ARMED_FILE"
  else
    rm -f "$ARMED_FILE"
    echo "Cleared armed marker: $ARMED_FILE (reboot manually to boot with AMFI off)."
  fi
elif [ "$CMD" = "arm-step1" ] && [ "$DRY_RUN" -eq 0 ]; then
  echo "Next: run 'sudo bash subsystems/security/nmtrust-sync.sh', verify with 'sudo bash platform/tools/macos-dev.sh verify-esp', then reboot manually."
fi
