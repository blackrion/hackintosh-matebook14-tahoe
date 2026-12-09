#!/usr/bin/env bash
# _lib.sh -- Shared runtime primitives for FLMH-XX-PCB macOS 26 Tahoe ops scripts.
# Sourced by macos-dev.sh, nmtrust-ctl.sh, nmtrust-recover.sh, setup-all.sh,
# activate-gpu-desktop.sh, and rollback-auxkc.sh. Pure helper functions; zero
# side effects when sourced.

sha256_of() {
  openssl dgst -sha256 -r "$1" | awk '{print $1}'
}

has_boot_arg() {
  local want="$1" args tok noglob=0
  args="$(sysctl -n kern.bootargs 2>/dev/null || true)"
  [ -n "$args" ] || return 1
  case "$-" in *f*) noglob=1 ;; *) set -f ;; esac
  for tok in $args; do
    if [ "$tok" = "$want" ]; then
      [ "$noglob" -eq 1 ] || set +f
      return 0
    fi
  done
  [ "$noglob" -eq 1 ] || set +f
  return 1
}

boot_arg_val() {
  local key="$1" args tok val="" found=0 noglob=0
  args="$(sysctl -n kern.bootargs 2>/dev/null || true)"
  [ -n "$args" ] || return 1
  case "$-" in *f*) noglob=1 ;; *) set -f ;; esac
  for tok in $args; do
    case "$tok" in "${key}="*) val="${tok#*=}"; found=1 ;; esac
  done
  [ "$noglob" -eq 1 ] || set +f
  [ "$found" -eq 1 ] || return 1
  printf '%s\n' "$val"
}

kms_stack_active() {
  has_boot_arg -xedisp=1 && return 0
  kmutil showloaded --list-only 2>/dev/null | grep -Eq 'org\.watchthelight\.XeGfxDisplay \(' && return 0
  return 1
}

esp_plist_has_kms() {
  local cfg="$1"
  [ -f "$cfg" ] || return 1
  /usr/bin/python3 - "$cfg" <<'PY' 2>/dev/null
import pathlib, plistlib, sys
cfg = plistlib.loads(pathlib.Path(sys.argv[1]).read_bytes())
ba = str(cfg.get("NVRAM", {}).get("Add", {}).get("7C436110-AB2A-4BBB-A880-FE41995C9F82", {}).get("boot-args", ""))
raise SystemExit(0 if "-xedisp=1" in ba.split() else 1)
PY
}

# Refuse legacy Track-1 pre-KMS mutation while active i915 KMS is running.
# Usage: flmh_guard_legacy_prekms <caller> <detail> [force_flag]
flmh_guard_legacy_prekms() {
  local caller="${1:-legacy-op}" detail="${2:-targets legacy Track-1 pre-KMS stack}" force="${3:-${FORCE_LEGACY_PREKMS:-0}}"
  [ "$force" = "1" ] && return 0
  if kms_stack_active; then
    echo "REFUSED ($caller): Active KMS display stack detected (-xedisp=1 in kern.bootargs or XeGfxDisplay loaded)." >&2
    echo "  $caller $detail." >&2
    echo "  Re-run with --force-legacy-prekms only if you intentionally reverted to the pre-KMS stack." >&2
    return 1
  fi
  return 0
}

# Triple safety guard for OpenCore ESP mount (VolumeName == OC_ESP, FAT32, >= 450 MB).
# Never touches the 200 MiB Windows EFI partition.
mount_verified_oc_esp() {
  local mnt="${1:-${ESP_MNT:-/Volumes/OC_ESP}}" quiet="${2:-0}"
  [ -d "$mnt" ] || /usr/sbin/diskutil mount OC_ESP >/dev/null
  [ -d "$mnt" ] || { echo "ERROR: Failed to mount $mnt" >&2; return 1; }
  /usr/bin/python3 - "$mnt" "$quiet" <<'PYEOF'
import plistlib, subprocess, sys
mnt, quiet = sys.argv[1], sys.argv[2] == "1"
info = plistlib.loads(subprocess.check_output(["diskutil", "info", "-plist", mnt]))
vol = info.get("VolumeName", "")
fs = str(info.get("FilesystemType", "")).lower()
fs_name = str(info.get("FilesystemName", ""))
size = int(info.get("TotalSize", 0))
dev = info.get("DeviceIdentifier", "")
if not quiet:
    print(f"Verified ESP: dev={dev}, VolumeName={vol!r}, FS={fs} ({fs_name}), TotalSize={size} B ({size/1048576:.1f} MiB)")
if vol != "OC_ESP":
    raise SystemExit(f"ABORT: Refusing non-OC_ESP volume {vol!r} (device {dev})")
if "msdos" not in fs and "fat32" not in fs_name.lower():
    raise SystemExit(f"ABORT: Refusing non-FAT32 filesystem {fs!r} / {fs_name!r}")
if size < 450_000_000:
    raise SystemExit(f"ABORT: Refusing small ESP ({size} B < 450 MB) -- possible Windows ESP {dev}!")
PYEOF
}

atomic_install_file() {
  local tmp
  tmp="$(mktemp "${2}.XXXXXX")" || return 1
  cp -f "$1" "$tmp" && chmod "$3" "$tmp" && mv -f "$tmp" "$2" && return 0
  rm -f "$tmp"
  return 1
}

atomic_write_file() {
  local tmp
  tmp="$(mktemp "${1}.XXXXXX")" || return 1
  printf '%s' "$3" > "$tmp" && chmod "$2" "$tmp" && mv -f "$tmp" "$1" && return 0
  rm -f "$tmp"
  return 1
}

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
  local v
  v="$(read_sysctl "$1")"
  case "$v" in ''|*[!0-9]*) echo 0 ;; *) echo "$v" ;; esac
}
