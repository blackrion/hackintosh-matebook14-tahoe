#!/usr/bin/env bash
# clamshell-ctl.sh -- Build, install, enable, disable, and inspect flmh-clamshell-sleepd.
#
# Event-driven IOKit userspace daemon that triggers IOPMSleepSystem() on lid close when
# XeGfx S0ix PM is armed (`xegfx.s0ix_pm=1`) and `disablesleep` is 0, without touching /System
# or modifying any kext.
set -euo pipefail
export LC_ALL=C

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [ -f "$SCRIPT_DIR/_lib.sh" ]; then
  # shellcheck source=_lib.sh
  source "$SCRIPT_DIR/_lib.sh"
fi

SRC="$SCRIPT_DIR/clamshell-sleepd.c"
BIN="${FLMH_CLAMSHELL_BIN:-/usr/local/libexec/flmh-clamshell-sleepd}"
PLIST="${FLMH_CLAMSHELL_PLIST:-/Library/LaunchDaemons/com.flmh.clamshell-sleepd.plist}"
LABEL="com.flmh.clamshell-sleepd"
LOG_FILE="/var/log/flmh-clamshell-sleepd.log"

usage() {
  cat <<'EOF'
Usage: bash macos/clamshell-ctl.sh <command>

Commands:
  status      Show daemon install/load state, live lid/sleep guards, and recent log
  build       Compile clamshell-sleepd to a temporary path or FLMH_CLAMSHELL_BIN
  install     Compile + install LaunchDaemon (root) and start it
  uninstall   Stop and remove LaunchDaemon + binary (root)
  dry-run     Run compiled binary in foreground with --dry-run (Ctrl-C to stop)
EOF
}

build_bin() {
  local out="$1"
  mkdir -p "$(dirname "$out")"
  xcrun clang -O2 -Wall -Wextra -Werror -framework IOKit -framework CoreFoundation "$SRC" -o "$out"
  codesign --force --sign - "$out" >/dev/null 2>&1 || true
}

cmd="${1:-status}"
case "$cmd" in
  status)
    echo "=== flmh-clamshell-sleepd Status ==="
    if [ -x "$BIN" ]; then
      echo "  binary : $BIN (installed)"
      echo "  probe  : $("$BIN" --oneshot 2>/dev/null || echo unavailable)"
    else
      echo "  binary : $BIN (not installed)"
    fi
    if [ -f "$PLIST" ]; then
      echo "  plist  : $PLIST (present)"
    else
      echo "  plist  : $PLIST (absent)"
    fi
    if launchctl print "system/$LABEL" >/dev/null 2>&1; then
      echo "  daemon : loaded"
    else
      echo "  daemon : not loaded"
    fi
    if [ -f "$LOG_FILE" ]; then
      echo "  log    : $LOG_FILE (last 5 lines)"
      tail -n 5 "$LOG_FILE" | sed 's/^/    /'
    fi
    ;;
  build)
    out="${2:-$BIN}"
    build_bin "$out"
    echo "Built $out"
    ;;
  install)
    [ "$(id -u)" -eq 0 ] || { echo "ERROR: Run with sudo: sudo bash macos/clamshell-ctl.sh install" >&2; exit 1; }
    build_bin "$BIN"
    chmod 755 "$BIN"
    chown root:wheel "$BIN"
    cat > "$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
	<key>Label</key>
	<string>${LABEL}</string>
	<key>ProgramArguments</key>
	<array>
		<string>${BIN}</string>
		<string>--debounce-ms</string>
		<string>1500</string>
	</array>
	<key>RunAtLoad</key>
	<true/>
	<key>KeepAlive</key>
	<true/>
	<key>StandardOutPath</key>
	<string>${LOG_FILE}</string>
	<key>StandardErrorPath</key>
	<string>${LOG_FILE}</string>
</dict>
</plist>
EOF
    chmod 644 "$PLIST"
    chown root:wheel "$PLIST"
    plutil -lint "$PLIST" >/dev/null
    launchctl bootout "system/$LABEL" >/dev/null 2>&1 || true
    launchctl bootstrap system "$PLIST"
    echo "Installed and started $LABEL ($BIN)"
    ;;
  uninstall)
    [ "$(id -u)" -eq 0 ] || { echo "ERROR: Run with sudo: sudo bash macos/clamshell-ctl.sh uninstall" >&2; exit 1; }
    launchctl bootout "system/$LABEL" >/dev/null 2>&1 || true
    rm -f "$PLIST" "$BIN"
    echo "Uninstalled $LABEL"
    ;;
  dry-run)
    tmp_bin="$(mktemp "${TMPDIR:-/tmp}/flmh-clamshell-dryrun.XXXXXX")"
    trap 'rm -f "$tmp_bin"' EXIT
    build_bin "$tmp_bin"
    exec "$tmp_bin" --dry-run
    ;;
  -h|--help)
    usage
    ;;
  *)
    echo "ERROR: Unknown command: $cmd" >&2
    usage >&2
    exit 2
    ;;
esac
