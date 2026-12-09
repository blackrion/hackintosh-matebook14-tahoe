#!/usr/bin/env bash
# Non-destructive build & unit tests for macos/clamshell-sleepd.c and macos/clamshell-ctl.sh.
set -euo pipefail
export LC_ALL=C

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TMP="$(mktemp -d "${TMPDIR:-/tmp}/flmh-clamshell-test.XXXXXX")"
trap 'rm -rf "$TMP"' EXIT

BIN="$TMP/flmh-clamshell-sleepd"
bash "$SCRIPT_DIR/clamshell-ctl.sh" build "$BIN" >/dev/null
[ -x "$BIN" ] || { echo "FAIL: compiled binary missing" >&2; exit 1; }

# 1. --help exits 0
"$BIN" --help >/dev/null 2>&1

# 2. Invalid debounce rejected
if "$BIN" --debounce-ms 99999 >/dev/null 2>&1; then
  echo "FAIL: invalid --debounce-ms unexpectedly accepted" >&2
  exit 1
fi

# 3. --oneshot reports structured telemetry without triggering sleep
out="$("$BIN" --oneshot)"
for key in "clamshell=" "sleep_disabled=" "xegfx_pm=" "displays=" "ac=" "would_sleep=" "reason="; do
  [[ "$out" == *"$key"* ]] || { echo "FAIL: missing '$key' in --oneshot output: $out" >&2; exit 1; }
done

# 4. clamshell-ctl.sh status works non-root against isolated paths
status_out="$(FLMH_CLAMSHELL_BIN="$BIN" FLMH_CLAMSHELL_PLIST="$TMP/nonexistent.plist" \
  bash "$SCRIPT_DIR/clamshell-ctl.sh" status)"
[[ "$status_out" == *"installed"* ]] || { echo "FAIL: missing 'installed' in status output: $status_out" >&2; exit 1; }

echo "PASS: clamshell-sleepd compile (-Werror), arg guards, --oneshot telemetry & ctl CLI (4 scenarios)"
