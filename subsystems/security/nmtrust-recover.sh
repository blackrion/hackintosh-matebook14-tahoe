#!/usr/bin/env bash
# nmtrust-recover.sh -- One-shot loop-proof boot auto-rollback watchdog for NMTrust.
#
# Triggered at boot by com.flmh.nmtrust-recover.plist (RunAtLoad, LaunchOnlyOnce).
# Always exits 0 so launchd never treats normal operation or recovery as a crash.
# Reboots at most ONCE, and ONLY after OC_ESP config.plist rollback succeeds AND
# the armed marker file is confirmed deleted.
set -u
export LC_ALL=C

PATH="/usr/bin:/bin:/usr/sbin:/sbin:${PATH:-}"

DRY_RUN=0
STATE_DIR="${FLMH_NMTRUST_STATE_DIR:-/Library/XeGfx}"
CTL_SCRIPT="${FLMH_NMTRUST_CTL:-/usr/local/xegfx/nmtrust-ctl.sh}"
EXPLICIT_CFG="${FLMH_NMTRUST_CONFIG:-}"
LOG_FILE="${FLMH_NMTRUST_LOG:-/var/log/flmh-nmtrust-recover.log}"
DIAG_DIR="${FLMH_NMTRUST_DIAG_DIR:-/Library/Logs/DiagnosticReports}"

HASH_WAIT_ITERS="${FLMH_NMTRUST_HASH_WAIT_ITERS:-30}"
HASH_POLL_SECS="${FLMH_NMTRUST_HASH_POLL_SECS:-2}"
WS_WAIT_ITERS="${FLMH_NMTRUST_WS_WAIT_ITERS:-30}"
WS_POLL_SECS="${FLMH_NMTRUST_WS_POLL_SECS:-3}"
ALLOWED_GRACE_ITERS="${FLMH_NMTRUST_ALLOWED_GRACE_ITERS:-20}"
WS_CRASH_LIMIT="${FLMH_NMTRUST_WS_CRASH_LIMIT:-3}"
CTL_RETRIES="${FLMH_NMTRUST_CTL_RETRIES:-5}"
CTL_RETRY_SECS="${FLMH_NMTRUST_CTL_RETRY_SECS:-3}"

usage() {
  cat <<'EOF' >&2
Usage: nmtrust-recover.sh [--dry-run] [--state-dir <dir>] [--ctl <script>] [--config <plist>] [--log <file>]
EOF
}

while [ $# -gt 0 ]; do
  case "$1" in
    --dry-run)   DRY_RUN=1; shift ;;
    --state-dir) STATE_DIR="$2"; shift 2 ;;
    --ctl)       CTL_SCRIPT="$2"; shift 2 ;;
    --config)    EXPLICIT_CFG="$2"; shift 2 ;;
    --log)       LOG_FILE="$2"; shift 2 ;;
    -h|--help)   usage; exit 0 ;;
    *)           echo "nmtrust-recover: unknown option: $1" >&2; exit 2 ;;
  esac
done

log_msg() {
  local line
  line="$(date -u '+%Y-%m-%dT%H:%M:%SZ') nmtrust-recover: $*"
  echo "$line"
  if [ -n "$LOG_FILE" ] && [ -w "$(dirname "$LOG_FILE")" ]; then
    echo "$line" >> "$LOG_FILE" 2>/dev/null || true
  fi
}

_SELF_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
_FLMH_LIB=""
for _cand in "$_SELF_DIR/_lib.sh" "$_SELF_DIR/../../platform/tools/_lib.sh"; do
  if [ -f "$_cand" ]; then _FLMH_LIB="$_cand"; break; fi
done
if [ -n "$_FLMH_LIB" ]; then
  # shellcheck source=../../platform/tools/_lib.sh
  source "$_FLMH_LIB"
else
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
fi

console_user() {
  if [ -n "${FLMH_NMTRUST_TEST_CONSOLE_USER:-}" ]; then
    echo "$FLMH_NMTRUST_TEST_CONSOLE_USER"
    return 0
  fi
  /usr/bin/stat -f %Su /dev/console 2>/dev/null || echo "root"
}

ws_crash_count() {
  if [ -n "${FLMH_NMTRUST_TEST_WS_CRASHES:-}" ]; then
    echo "$FLMH_NMTRUST_TEST_WS_CRASHES"
    return 0
  fi
  local boot_raw boot_sec c=0 f m
  boot_raw="$(read_sysctl kern.boottime)"
  boot_sec="$(printf '%s' "$boot_raw" | /usr/bin/sed -n 's/^{ sec = \([0-9][0-9]*\),.*/\1/p')"
  [ -n "$boot_sec" ] || { echo 0; return 0; }
  for f in "$DIAG_DIR"/WindowServer*.ips; do
    [ -f "$f" ] || continue
    m="$(/usr/bin/stat -f %m "$f" 2>/dev/null || echo 0)"
    [ "$m" -ge "$boot_sec" ] && c=$((c + 1))
  done
  echo "$c"
}

ARMED_FILE="$STATE_DIR/nmtrust-armed"
FUSE_FILE="$STATE_DIR/nmtrust-recover-boot-uuid"

# 1. Exit immediately if not armed or if booting Safe Mode
if [ ! -f "$ARMED_FILE" ]; then
  log_msg "noop: armed marker absent ($ARMED_FILE)"
  exit 0
fi

if [ "$(read_sysctl_int kern.safeboot)" = "1" ]; then
  log_msg "noop: Safe Mode boot detected (kern.safeboot=1)"
  exit 0
fi

# 2. Boot-session one-shot fuse (prevents duplicate trigger in the same boot)
BOOT_UUID="$(read_sysctl kern.bootsessionuuid)"
[ -n "$BOOT_UUID" ] || BOOT_UUID="unknown"
if [ -f "$FUSE_FILE" ] && [ "$(cat "$FUSE_FILE" 2>/dev/null || true)" = "$BOOT_UUID" ]; then
  log_msg "noop: recovery already ran in boot session $BOOT_UUID"
  exit 0
fi

# 3. Trigger A: NMTrust kernel hooks or AuxKC allow-list missing
TRIGGER=""
ROUTED="$(read_sysctl_int debug.nmtrust_routed)"
if [ "$ROUTED" != "2" ]; then
  TRIGGER="nmtrust_routed=$ROUTED (expected 2)"
else
  i=0
  HASHES=0
  while [ "$i" -lt "$HASH_WAIT_ITERS" ]; do
    HASHES="$(read_sysctl_int debug.nmtrust_hashes)"
    if [ "$HASHES" -ge 1 ]; then
      break
    fi
    i=$((i + 1))
    [ "$HASH_POLL_SECS" = "0" ] || sleep "$HASH_POLL_SECS"
  done
  if [ "$HASHES" -lt 1 ]; then
    TRIGGER="nmtrust_hashes=0 after ${HASH_WAIT_ITERS} polls"
  fi
fi

# 4. Trigger B: CDHash drift / WindowServer AMFI rejection
if [ -z "$TRIGGER" ]; then
  i=0
  while [ "$i" -lt "$WS_WAIT_ITERS" ]; do
    ALLOWED="$(read_sysctl_int debug.nmtrust_allowed)"
    CRASHES="$(ws_crash_count)"
    CUSER="$(console_user)"
    if [ "$CRASHES" -ge "$WS_CRASH_LIMIT" ] && { [ "$CUSER" = "root" ] || [ "$ALLOWED" -eq 0 ]; }; then
      TRIGGER="windowserver_crash_loop (crashes=$CRASHES, console=$CUSER, allowed=$ALLOWED)"
      break
    fi
    if [ "$ALLOWED" -ge 1 ] && [ "$CRASHES" -lt "$WS_CRASH_LIMIT" ] && [ "$i" -ge 1 ]; then
      log_msg "healthy: routed=$ROUTED hashes=$HASHES allowed=$ALLOWED crashes=$CRASHES"
      exit 0
    fi
    if [ "$i" -ge "$ALLOWED_GRACE_ITERS" ] && [ "$ALLOWED" -eq 0 ]; then
      TRIGGER="nmtrust_allowed=0 after grace (${i} polls; possible CDHash drift)"
      break
    fi
    i=$((i + 1))
    [ "$WS_POLL_SECS" = "0" ] || sleep "$WS_POLL_SECS"
  done
fi

if [ -z "$TRIGGER" ]; then
  ALLOWED="$(read_sysctl_int debug.nmtrust_allowed)"
  log_msg "healthy: completed settle window (routed=$ROUTED hashes=$HASHES allowed=$ALLOWED)"
  exit 0
fi

# 5. Execute loop-proof one-shot rollback
log_msg "TRIGGER: $TRIGGER -- initiating AMFI rollback"
if [ "$DRY_RUN" -eq 0 ]; then
  mkdir -p "$STATE_DIR"
  printf '%s\n' "$BOOT_UUID" > "$FUSE_FILE"
fi

CTL_ARGS=(off --state-dir "$STATE_DIR")
[ -n "$EXPLICIT_CFG" ] && CTL_ARGS+=(--config "$EXPLICIT_CFG")
[ "$DRY_RUN" -eq 1 ] && CTL_ARGS+=(--dry-run)

if [ ! -f "$CTL_SCRIPT" ]; then
  log_msg "ERROR: rollback script missing ($CTL_SCRIPT); refusing to reboot"
  exit 0
fi

ctl_ok=0
attempt=1
while [ "$attempt" -le "$CTL_RETRIES" ]; do
  if /bin/bash "$CTL_SCRIPT" "${CTL_ARGS[@]}"; then
    ctl_ok=1
    break
  fi
  log_msg "WARN: nmtrust-ctl.sh off attempt $attempt/$CTL_RETRIES failed (waiting for OC_ESP / diskarbitrationd)"
  attempt=$((attempt + 1))
  if [ "$attempt" -le "$CTL_RETRIES" ] && [ "$CTL_RETRY_SECS" != "0" ]; then
    sleep "$CTL_RETRY_SECS"
  fi
done
if [ "$ctl_ok" -ne 1 ]; then
  log_msg "ERROR: nmtrust-ctl.sh off failed after $CTL_RETRIES attempts; refusing to reboot to avoid loop"
  exit 0
fi

if [ "$DRY_RUN" -eq 1 ]; then
  log_msg "DRY-RUN: rollback succeeded; would execute /sbin/shutdown -r now once"
  exit 0
fi

# Reboot ONLY if armed marker is confirmed deleted (guarantees at-most-once reboot)
if [ ! -f "$ARMED_FILE" ]; then
  log_msg "ROLLBACK_OK: armed marker cleared; executing single reboot"
  sleep 2
  /sbin/shutdown -r now
else
  log_msg "ERROR: armed marker still present after rollback; refusing to reboot"
fi
exit 0
