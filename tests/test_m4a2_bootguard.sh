#!/usr/bin/env bash
# Offline scenario tests for subsystems/display-kms/patches/slices/03-boot-display-handoff.patch (#31 / #33):
# Static checks run everywhere. With a compatible installed base, run seven
# isolated dry-run scenarios with a virtual clock, each with its own log and ticket.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
RAW_PATCH="$REPO_ROOT/subsystems/display-kms/patches/slices/03-boot-display-handoff.patch"

PASS=0
FAIL=0
pass() { PASS=$((PASS + 1)); echo "  PASS: $1"; }
fail() { FAIL=$((FAIL + 1)); echo "  FAIL: $1" >&2; }

TMP=$(mktemp -d)
[ "${M4A2_KEEP_TMP:-0}" = "1" ] || trap 'rm -rf "$TMP"' EXIT
# Slice 03 also carries core/drm hunks; the bootguard harness only needs its tools/ section.
PATCH="$TMP/m4a2-bootguard.patch"
python3 - "$RAW_PATCH" "$PATCH" <<'PY_PRE'
import sys
text = open(sys.argv[1], encoding="utf-8").read()
marker = "--- a/tools/m4a2-bootguard.sh"
idx = text.find(marker)
if idx < 0:
    raise SystemExit("slice 03 has no tools/m4a2-bootguard.sh section")
open(sys.argv[2], "w", encoding="utf-8").write(text[idx:])
PY_PRE

echo "=== m4a2-bootguard-fast.patch offline tests ==="

# 1. Static patch assertions (always run, incl. CI)
if [ -f "$PATCH" ] && grep -q 'HANDOFF_GRACE_TICKS' "$PATCH" \
   && grep -q 'WS_HANDOFF_RESTARTS' "$PATCH" \
   && grep -q 'maybe_clean_ws_nowait settle 0' "$PATCH" \
   && grep -q 'SETTLE_POLL=5' "$PATCH" \
   && grep -q 'WS_OK_RECORDED=1' "$PATCH" \
   && grep -q 'skipped SIGKILL because user session' "$PATCH" \
   && grep -q -- '-    flush_file "\$BOOTLOG"' "$PATCH"; then
    pass "patch contains grace window, settle 5s relax, zero-python boot_stage_log, separated counters, and user-session guard"
else
    fail "patch missing expected #31/#33/Phase-1 markers"
fi

# 2. Extract and run full patched script (if host base script exists) or use static checks (CI)
build_test_script() {
    local out="$1"
    local installed=/usr/local/xegfx/m4a2-bootguard.sh
    # The hosted runner reconstructs the unpatched script from ArrowWhatever 0016 + 0027.
    if [ -n "${M4A2_BASE:-}" ]; then
        local expected=1c43ff168b6580522592b3e3f74696186ea10d0d8cdc2005e502bd78f6c2e030
        cp "$M4A2_BASE" "$out" || return 1
        echo "$expected  $out" | shasum -a 256 --check >&2 || return 1
        patch -p1 --batch --forward "$out" < "$PATCH" >&2 || return 1
        echo full
        return
    fi
    if [ "${GITHUB_ACTIONS:-}" = true ]; then
        echo "Missing pinned bootguard base in CI" >&2
        return 1
    fi
    if [ "${M4A2_FORCE_HARNESS:-0}" = 1 ] || [ ! -f "$installed" ]; then
        echo skip
        return
    fi
    # Reverse either the working patch or the committed one on a private copy.
    cp "$installed" "$out" || return 1
    local applied="$PATCH"
    if ! patch -R -p1 --batch --dry-run "$out" < "$applied" >/dev/null 2>&1; then
        applied="$TMP/prev.patch"
        git -C "$REPO_ROOT" show "HEAD:${RAW_PATCH#"$REPO_ROOT"/}" |
            sed -n '/^--- a\/tools\/m4a2-bootguard.sh/,$p' > "$applied" || return 1
        [ -s "$applied" ] || return 1
    fi
    patch -R -p1 --batch "$out" < "$applied" >&2 || return 1
    patch -p1 --batch --forward "$out" < "$PATCH" >&2 || return 1
    echo full
}

TEST_SCRIPT="$TMP/m4a2-bootguard-test.sh"
MODE=$(build_test_script "$TEST_SCRIPT")
if [ "$MODE" = "skip" ]; then
    echo "Static checks only (no local bootguard base or forced static mode)"
    echo "Summary: $PASS passed, $FAIL failed (mode=static)"
    [ "$FAIL" -eq 0 ]
    exit $?
fi
if bash -n "$TEST_SCRIPT"; then
    pass "patched bootguard bash syntax valid (mode=$MODE)"
else
    fail "patched bootguard bash syntax error (mode=$MODE)"
    exit 1
fi

# Advance the guard's own elapsed() clock only on a poll. Keep real stage
# transitions, deadlines and signal handling independent of host scheduling.
grep -qx 'DATE=/bin/date' "$TEST_SCRIPT" || { echo "Missing bootguard clock hook" >&2; exit 1; }
cat > "$TMP/sim.sh" <<'EOF'
ticks=0
sim_date() {
    if [ "$1" = +%s ]; then echo "$((ticks / 10))"; else /bin/date "$@"; fi
}
sleep() {
    if [ "$SCENARIO" = 7 ] && [ -n "${SETTLE_POLL:-}" ]; then
        # Deliver a real TERM to this guard at its first settle poll.
        kill -TERM "$$"
        exit 1  # on_term must exit 0
    fi
    case "$1" in
        1)   ticks=$((ticks + 10)) ;;
        0.1) ticks=$((ticks + 1)) ;;
        *) echo "Unexpected poll interval: $1" >&2; exit 1 ;;
    esac
}
EOF
sed 's|^DATE=/bin/date$|DATE=sim_date|' "$TEST_SCRIPT" >> "$TMP/sim.sh"

# All simulated boots use the same mock commands. Only the per-boot state varies.
cat > "$TMP/sysctl" <<'EOF'
#!/bin/bash
cd "$M4A2_MOCK_STATE" || exit 1
case "${@: -1}" in
    debug.xegfxaccel_boot) echo 2 ;;
    debug.xegfxaccel_iop|debug.xegfxaccelfb) echo 1 ;;
    debug.xegfxaccel_heads_piped) echo 16 ;;
    debug.xegfxaccel_surface_gpu_on)
        case "$SCENARIO" in
            2) [ -f restarted ] && echo 1 || echo 0 ;;
            3) echo 0 ;;
            *) echo 1 ;;
        esac ;;
    debug.xegfxaccel_pipe_perform)
        case "$SCENARIO" in
            1) threshold=3; value=15 ;;
            2) [ -f restarted ] || { echo 0; exit 0; }
               threshold=2; value=42 ;;
            3) echo 0; exit 0 ;;
            *) echo 15; exit 0 ;;
        esac
        calls=$(cat calls 2>/dev/null || echo 0)
        calls=$((calls + 1))
        echo "$calls" > calls
        if [ "$calls" -ge "$threshold" ]; then echo "$value"; else echo 0; fi ;;
    *) echo 0 ;;
esac
EOF
cat > "$TMP/pid" <<'EOF'
#!/bin/bash
cat "$M4A2_MOCK_STATE/pid"
EOF
cat > "$TMP/sim-kill" <<'EOF'
#!/bin/bash
cd "$M4A2_MOCK_STATE" || exit 1
echo "KILLED:$*" >> killed
if [ "$SCENARIO" = 2 ]; then
    touch restarted
    echo 757 > pid
fi
EOF
chmod +x "$TMP/sysctl" "$TMP/pid" "$TMP/sim-kill"

scenario() {
    export SCENARIO="$1"
    local dir="$TMP/s$1" logs="$TMP/s$1/logs" ticket="$TMP/s$1/logs/.m4a2-boot-ticket"
    mkdir -p "$logs"
    export M4A2_SIM=1 M4A2_SIM_HANDOFF=1 M4A2_SIM_DIAG=0
    export M4A2_LOGBASE="$logs" M4A2_MOCK_STATE="$dir" M4A2_WS_NOWAIT_FILE="$dir/nowait"
    export M4A2_SYSCTL="$TMP/sysctl" M4A2_WS_PID_CMD="$TMP/pid" M4A2_SIM_KILL_HOOK="$TMP/sim-kill"
    export M4A2_POLL=1 M4A2_STAGE_POLL=1 M4A2_HANDOFF_POLL=0.1
    export M4A2_CONSOLE_USER="_windowserver" M4A2_HANDOFF_GRACE_TICKS=3 M4A2_WS_SETTLE=1
    echo 210 > "$dir/pid"
    case "$1" in
        1) export M4A2_HANDOFF_GRACE_TICKS=5 ;;
        2) export M4A2_WS_SETTLE=4 ;;
        3) echo 333 > "$dir/pid"
           export M4A2_CONSOLE_USER=testuser M4A2_HANDOFF_GRACE_TICKS=2 ;;
        4) export M4A2_SIM_HANDOFF=0 M4A2_SIM_SCENARIO=fail-ws-crash
           export M4A2_WS_MAX_CRASH=2 M4A2_WS_SETTLE=2 ;;
        5|6) printf 'boot_uuid=OLD-BOOT\nstamp=x\nws_ok=1\n' > "$ticket"
             if [ "$1" = 5 ]; then echo shutdown=clean >> "$ticket"; fi ;;
        7) export M4A2_WS_SETTLE=30 ;;
    esac

    bash "$TMP/sim.sh" --dry-run --logdir "$logs" || {
        echo "Scenario $1: unexpected bootguard exit $?" >&2; return 1;
    }

    local ok_files=("$logs"/m4a2-ok-*.log) log_files=("$logs"/m4a2-run-*/bootguard.log)
    local ok="${ok_files[0]}" log="${log_files[0]}"
    case "$1" in
        1) # A delayed first present within grace requires no rescue.
           [ ! -e "$dir/killed" ]
           [ ! -e "$dir/nowait" ]
           grep -qx ws_initial_alive=1 "$ok"
           grep -qx ws_handoff_restarts=0 "$ok"
           grep -qx ws_crash_restarts=0 "$ok" ;;
        2) # One handoff restart, no crash restart, nowait cleaned during settle.
           [ -f "$dir/killed" ]
           [ ! -e "$dir/nowait" ]
           grep -qx ws_initial_pid=210 "$ok"
           grep -qx ws_pid=757 "$ok"
           grep -qx ws_initial_alive=0 "$ok"
           grep -qx ws_handoff_restarts=1 "$ok"
           grep -qx ws_crash_restarts=0 "$ok"
           grep -q 'settle: cleaned ' "$log" ;;
        3) # No rescue in an active user session.
           [ ! -e "$dir/killed" ]
           [ ! -e "$dir/nowait" ]
           grep -q 'skipped SIGKILL because user session (testuser) is active' "$log" ;;
        4) grep -q 'ws-crash-loop' "$log"
           local result
           result=$(cat "$logs"/m4a2-run-*/RESULT)
           [ -n "$result" ]
           [ "$result" != ok ] ;;
        5) grep -q 'shut down cleanly during settle' "$logs/boot-stage.log"
           [ -f "$ok" ]
           if grep -q 'previous-claim-boot-unfinished' "$logs/boot-stage.log"; then return 1; fi ;;
        6) grep -q 'previous-claim-boot-unfinished' "$logs/boot-stage.log" ;;
        7) grep -qx ws_ok=1 "$ticket"
           grep -qx shutdown=clean "$ticket" ;;
    esac
}

# Limit nested parallelism to two guards. Keep each scenario in its own
# subshell so an if condition cannot suppress errexit on its assertions.
collect() {
    local n="$1"
    if wait "${jobs[$n]}"; then
        pass "Scenario $n"
    else
        fail "Scenario $n"
        cat "$TMP/$n.out" >&2
        tail -n 20 "$TMP/s$n/logs"/m4a2-run-*/bootguard.log >&2 || true
    fi
}
for n in {1..7}; do
    if (( n > 2 )); then collect "$((n - 2))"; fi
    scenario "$n" > "$TMP/$n.out" 2>&1 &
    jobs[$n]=$!
done
collect 6
collect 7
echo "Summary: $PASS passed, $FAIL failed (mode=$MODE)"
[ "$FAIL" -eq 0 ]
