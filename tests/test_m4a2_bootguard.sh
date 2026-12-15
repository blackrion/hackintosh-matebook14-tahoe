#!/usr/bin/env bash
# Offline scenario tests for subsystems/display-kms/patches/slices/03-boot-display-handoff.patch (#31 / #33):
# Static checks run everywhere. With a compatible installed base, run the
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
   && grep -q 'debug.xegfxaccel_iop_xe_flips' "$PATCH" \
   && grep -q 'debug.xegfxaccel_iop_ok_h4' "$PATCH" \
   && grep -q 'finish ws-unverified' "$PATCH" \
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
    local expected=1c43ff168b6580522592b3e3f74696186ea10d0d8cdc2005e502bd78f6c2e030
    # The hosted runner reconstructs the unpatched script from ArrowWhatever 0016 + 0027.
    if [ -n "${M4A2_BASE:-}" ]; then
        cp "$M4A2_BASE" "$out" || return 1
    elif [ "${GITHUB_ACTIONS:-}" = true ]; then
        echo "Missing pinned bootguard base in CI" >&2
        return 1
    elif [ "${M4A2_FORCE_HARNESS:-0}" = 1 ] || [ ! -f "$installed" ]; then
        echo skip
        return
    else
        # Reverse either the working patch or the committed one on a private copy.
        cp "$installed" "$out" || return 1
        local applied="$PATCH"
        if ! patch -R -F 0 -p1 --batch --dry-run "$out" < "$applied" >/dev/null 2>&1; then
            applied="$TMP/prev.patch"
            git -C "$REPO_ROOT" show "HEAD:${RAW_PATCH#"$REPO_ROOT"/}" |
                sed -n '/^--- a\/tools\/m4a2-bootguard.sh/,$p' > "$applied" || return 1
            [ -s "$applied" ] || return 1
        fi
        patch -R -F 0 -p1 --batch "$out" < "$applied" >&2 || return 1
    fi
    echo "$expected  $out" | shasum -a 256 --check >&2 || return 1
    patch -F 0 -p1 --batch --forward "$out" < "$PATCH" >&2 || return 1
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

# Exercise the real non-SIM functions without running any daemon setup or gate writes.
sed -n '/^flush_file() {/,/^}/p; /^ioreg_bounded() {/,/^}/p; /^read_gates() {/,/^}/p; /^claim_snapshot() {/,/^}/p' \
    "$TEST_SCRIPT" > "$TMP/helpers.sh"
source "$TMP/helpers.sh"

test_flush_file() {
    local ticket="$LOG/boot ticket"
    printf 'boot_uuid=test\n' > "$ticket"
    flush_file "$ticket"
    [ ! -e "$LOG/file-flush-timeout" ]
    [ "$(cat "$ticket")" = boot_uuid=test ]
    if flush_file "$LOG/absent" 2>/dev/null; then return 1; fi
    [ ! -e "$LOG/absent" ]
}

test_flush_deadline() {
    # Replace only sync in this Perl invocation. A finite delay keeps a broken
    # alarm from hanging the suite, and the real five-second alarm must fire.
    cat > "$LOG/SlowSync.pm" <<'EOF'
package SlowSync;
use IO::Handle;
*IO::Handle::sync = sub { sleep 10; return 1 };
1;
EOF
    local rc=0 start=$SECONDS
    : > "$LOG/ticket"
    PERL5LIB="$LOG" PERL5OPT=-MSlowSync flush_file "$LOG/ticket" || rc=$?
    [ "$rc" = 124 ]
    [ "$((SECONDS - start))" -ge 5 ] && [ "$((SECONDS - start))" -le 7 ] || return 1
    printf 'fsync timeout\n' | cmp - "$LOG/file-flush-timeout"
}

test_probe_output() {
    local rc=0
    ioreg_bounded -e '
        die unless getpgrp(0) == $$ && -f STDOUT && (stat STDOUT)[3] == 0;
        die unless -c STDIN && -c STDERR;
        print STDERR "discard\n";
        print "A\0B\r\n" x 20000;
        exit 37;
    ' > "$LOG/out" || rc=$?
    [ "$rc" = 37 ]
    /usr/bin/perl -e 'print "A\0B\r\n" x 20000' | cmp - "$LOG/out"
    rc=0
    ioreg_bounded -e 'kill "TERM", $$' || rc=$?
    [ "$rc" = 143 ]
    [ ! -e "$LOG/probe-timeout" ]
    if M4A2_PROBE_TIMEOUT=31 ioreg_bounded -e 'exit 0' 2>/dev/null; then return 1; fi
}

test_probe_deadline() {
    local rc=0 start=$SECONDS out
    # A detached grandchild outlives the killed group and holds stdout (and
    # fd 9 if leaked). A pipe would block command substitution for five seconds.
    out=$(M4A2_PROBE_TIMEOUT=0.5 ioreg_bounded -MPOSIX -e '
        $SIG{TERM} = "IGNORE";
        $| = 1;
        print "partial";
        my $pid = fork();
        die unless defined $pid;
        if (!$pid) {
            POSIX::setsid() == $$ or die;
            open my $ready, ">", $ARGV[0] or die;
            close $ready;
            for (1..100) { last unless -e $ARGV[0]; select undef, undef, undef, 0.05 }
            exit 0;
        }
        # Both members of the original group hold the lock until killed.
        open my $lock, ">", "$ARGV[0].lock" or die;
        flock $lock, 2 or die;
        defined(fork()) or die;
        sleep 5;
    ' "$LOG/holding" 9>&1) || rc=$?
    [ "$rc" = 124 ]
    [ -e "$LOG/holding" ]
    rm "$LOG/holding"
    [ "$((SECONDS - start))" -lt 4 ]
    [ -z "$out" ]
    printf 'probe deadline exceeded: %s\n' "$IOREG" | cmp - "$LOG/probe-timeout"
    /usr/bin/perl -e '
        open my $lock, "+<", $ARGV[0] or die;
        alarm 2;
        flock $lock, 2 or die;
    ' "$LOG/holding.lock"
}

test_probe_override() {
    cat > "$LOG/helper.py" <<'EOF'
import sys
print("\n".join(sys.argv[1:]))
EOF
    M4A2_PROBE_HELPER="$LOG/helper.py" ioreg_bounded -c 'two words' > "$LOG/out"
    printf '%s\n' 20 "$LOG/probe-timeout" -- "$IOREG" -c 'two words' | cmp - "$LOG/out"
}

test_claim_snapshot() {
    ioreg_bounded() {
        [ "$*" = '-l -w0 -r -c XeGfxFBClaim' ] || return 1
        cat "$LOG/ioreg"
    }
    awk() { echo awk >> "$LOG/calls"; command awk "$@"; }
    cat > "$LOG/ioreg" <<'EOF'
+-o XeGfxFBClaim  <class XeGfxFBClaim, id 0x100000100, registered, matched, active>
  | {
  |   "xegfx-fb-claim-core" = Yes
  |   "xegfx-fb-claim-nub" = "No"
  |   "xegfx-fb-claim-state" = "waiting for fb"
  |   "xegfx-fb-claim-state" = "ignored"
  |   "xegfx-fb-claim-reason" = "  $(exit 99) a\b | x = y  "
  |   "xegfx-fb-claim-poll" = "armed"
  |   "xegfx-fb-claim-t" = "t=1.2s"
  |   "xegfx-fb-claim-opened" = No
  |   "xegfx-fb-claim-registered" = Yes
EOF
    printf '  |   "xegfx-fb-claim-fb" = "Yes"\r\n  | }\r\n' >> "$LOG/ioreg"
    claim_snapshot
    [ "$(cat "$LOG/calls")" = awk ]
    [ "$CLAIM_PRESENT:$CLAIM_STATE:$CLAIM_T:$CLAIM_POLL" = '1:waiting for fb:12:armed' ]
    [ "$CLAIM_REASON" = '  $(exit 99) a\b | x = y  ' ]
    [ "$CLAIM_REG:$CLAIM_OPENED:$CLAIM_CORE:$CLAIM_NUB:$CLAIM_FB" = Yes:No:Yes:No:Yes ]
    printf '  "xegfx-fb-claim-t" = "none"\n  "xegfx-fb-claim-nub" = Yes\n' > "$LOG/ioreg"
    claim_snapshot
    [ "$CLAIM_PRESENT:$CLAIM_NUB" = 1:Yes ]
    [ -z "$CLAIM_STATE$CLAIM_T$CLAIM_POLL$CLAIM_REASON$CLAIM_REG$CLAIM_OPENED$CLAIM_CORE$CLAIM_FB" ]
    : > "$LOG/ioreg"
    claim_snapshot
    [ "$CLAIM_PRESENT:$CLAIM_NUB" = 0: ]
}

test_read_gates() {
    local NVRAM=mock_nvram
    mock_nvram() {
        printf '%s\n' "$*" >> "$LOG/calls"
        cat "$LOG/vars"
    }
    printf '%s\t%s\n' unrelated '%01%00%00%00' xegfx-disp-bootarm '%ff%FF%ff%FF' \
        xegfx-disp-trial '%01%00%00%00' xegfx-disp-fail '%0a%00%00%00' \
        xegfx-disp-starts '%01%02%03%04' xegfx-disp-phase '%02%00%00%00' \
        xegfx-disp-phase-extra '%09%00%00%00' > "$LOG/vars"
    read_gates
    [ "$(cat "$LOG/calls")" = -p ]
    [ "$GATE_PHASE:$GATE_TRIAL:$GATE_FAIL:$GATE_STARTS:$GATE_BOOTARM" = 2:1:10:67305985:4294967295 ]
    printf '%s\t%s\n' xegfx-disp-phase '%02' xegfx-disp-fail '%GG%00%00%00' \
        xegfx-disp-bootarm '%01%00%00%00%00' xegfx-disp-starts '%00%01%00%00' > "$LOG/vars"
    read_gates
    [ "$GATE_PHASE:$GATE_TRIAL:$GATE_FAIL:$GATE_STARTS:$GATE_BOOTARM" = 0:0:0:256:0 ]
    [ "$(cat "$LOG/calls")" = $'-p\n-p' ]
}

# As for scenario(), run outside an if condition so all assertions use errexit.
for check in test_flush_file test_flush_deadline test_probe_output test_probe_deadline \
             test_probe_override test_claim_snapshot test_read_gates; do
    (
        LOG="$TMP/$check"
        mkdir "$LOG"
        SIM=0 DRY_RUN=0 IOREG=/usr/bin/perl
        unset M4A2_PROBE_HELPER M4A2_PROBE_TIMEOUT
        "$check"
    ) &
    if wait "$!"; then pass "$check"; else fail "$check"; fi
done

# Advance the guard's own elapsed() clock only on a poll. Keep real stage
# transitions, deadlines and signal handling independent of host scheduling.
grep -qx 'DATE=/bin/date' "$TEST_SCRIPT" || { echo "Missing bootguard clock hook" >&2; exit 1; }
cat > "$TMP/sim.sh" <<'EOF'
export ticks=0
sim_date() {
    if [ "$1" = +%s ]; then echo "$((ticks / 10))"; else /bin/date "$@"; fi
}
sleep() {
    if [[ $SCENARIO = 7 || $SCENARIO = 10 ]] && [ -n "${SETTLE_POLL:-}" ]; then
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
sed 's|^DATE=/bin/date$|DATE=sim_date|
/^claim_snapshot() {$/a\
    if [ "$SCENARIO" = 19 ]; then\
        case "$ticks" in 0) ticks=20 ;; 30) ticks=40 ;; esac\
    fi
' "$TEST_SCRIPT" >> "$TMP/sim.sh"

# All simulated boots use the same mock commands. Only the per-boot state varies.
cat > "$TMP/sysctl" <<'EOF'
#!/bin/bash
cd "$M4A2_MOCK_STATE" || exit 1
case "${@: -1}" in
    debug.xegfxaccel_boot) if [ "$SCENARIO" = 18 ]; then echo 0; else echo 2; fi ;;
    debug.xegfxaccel_iop|debug.xegfxaccelfb) echo 1 ;;
    debug.xegfxaccel_heads_piped) echo 16 ;;
    debug.xegfxaccel_surface_gpu_on)
        case "$SCENARIO" in
            2) [ -f restarted ] && echo 1 || echo 0 ;;
            3) echo 0 ;;
            *) echo 1 ;;
        esac ;;
    # Stage 5 starts at tick 50. Grace polls advance one tick, settle polls ten.
    debug.xegfxaccel_iop_xe_flips)
        case "$SCENARIO" in
            1) echo $((ticks >= 52)) ;;
            2) [ -f restarted ] && echo "$ticks" || echo 0 ;;
            3|9|10|15|16) echo 0 ;;
            8) if [ -n "$FIXED_PIPE" ]; then echo 0; else echo 165; fi ;;
            11) echo invalid ;;
            12) echo $((ticks == 50 ? 9 : 1)) ;;
            13) echo $((ticks == 50 ? 1 : 9)) ;;
            14) echo $((5 + (ticks >= 60))) ;;
            17) exit 1 ;;
            *) echo "$ticks" ;;
        esac ;;
    debug.xegfxaccel_iop_ok_h4)
        case "$SCENARIO" in
            9) echo "$ticks" ;;
            12) echo $((ticks == 50 ? 0 : 100)) ;;
            *) echo 0 ;;
        esac ;;
    debug.xegfxaccel_pipe_perform)
        case "$SCENARIO" in
            1) echo $((ticks >= 52 ? 15 : 0)) ;;
            2) [ -f restarted ] && echo 42 || echo 0 ;;
            8|10) echo "${FIXED_PIPE:-$ticks}" ;;
            3|9|11|13|15|16|17) echo 0 ;;
            *) echo 15 ;;
        esac ;;
    *) echo 0 ;;
esac
EOF
cat > "$TMP/pid" <<'EOF'
#!/bin/bash
if [[ $SCENARIO = 13 && $ticks -gt 50 ]]; then echo 757; exit 0; fi
cat "$M4A2_MOCK_STATE/pid"
EOF
cat > "$TMP/sim-kill" <<'EOF'
#!/bin/bash
cd "$M4A2_MOCK_STATE" || exit 1
echo "KILLED:$*" >> killed
if [[ $SCENARIO = 2 || $SCENARIO = 15 ]]; then
    touch restarted
    echo 757 > pid
fi
EOF
chmod +x "$TMP/sysctl" "$TMP/pid" "$TMP/sim-kill"

run_boot() {
    export SCENARIO="$1" FIXED_PIPE="${2:-}"
    local dir="$TMP/s$1${2:+/pipe-$2}"
    local logs="$dir/logs" ticket="$dir/logs/.m4a2-boot-ticket"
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
        10) export M4A2_CONSOLE_USER=testuser ;;
        16) export M4A2_CONSOLE_USER=unknown ;;
        18) export M4A2_READY_MAX_TICKS=2 ;;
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
           grep -q 'flips=0->1' "$log"
           grep -q 'grace_ticks=2 presented_pid=210' "$log"
           grep -qx ws_initial_alive=1 "$ok"
           grep -qx ws_handoff_restarts=0 "$ok"
           grep -qx ws_crash_restarts=0 "$ok" ;;
        2) # One handoff restart, no crash restart, nowait cleaned during settle.
           [ "$(cat "$dir/killed")" = KILLED:210 ]
           [ ! -e "$dir/nowait" ]
           grep -qx ws_initial_pid=210 "$ok"
           grep -q 'present pid=757 flips=55->65' "$log"
           grep -qx ws_pid=757 "$ok"
           grep -qx ws_initial_alive=0 "$ok"
           grep -qx ws_handoff_restarts=1 "$ok"
           grep -qx ws_crash_restarts=0 "$ok"
           grep -q 'settle: cleaned ' "$log" ;;
        4) grep -q 'ws-crash-loop' "$log"
           local result
           result=$(cat "$logs"/m4a2-run-*/RESULT)
           [ -n "$result" ]
           [ "$result" != ok ] ;;
        5) grep -q 'shut down cleanly during settle' "$logs/boot-stage.log"
           grep -qx boot_uuid=OLD-BOOT "$logs"/m4a2-run-*/stale-ticket-clean.txt
           [ -f "$ok" ]
           if grep -q 'previous-claim-boot-unfinished' "$logs/boot-stage.log"; then return 1; fi ;;
        6) grep -q 'previous-claim-boot-unfinished' "$logs/boot-stage.log" ;;
        7) grep -q 'present pid=210' "$log"
           grep -qx ws_ok=1 "$ticket"
           grep -qx shutdown=clean "$ticket" ;;
        3|8|11|12|13|15|16|17|18)
           grep -qx RESULT=ws-unverified "$logs"/m4a2-run-*/RESULT
           [ ! -e "$ticket" ]
           [ ! -e "$ok" ]
           [ ! -e "$dir/nowait" ]
           if grep -q 'present pid=' "$log"; then return 1; fi
           if [ "$1" = 15 ]; then
               [ "$(cat "$dir/killed")" = KILLED:210 ]
               grep -q 'restarted WindowServer 210 -> 757' "$log"
           else
               [ ! -e "$dir/killed" ]
           fi
           case "$1" in
               3) grep -q 'skipped SIGKILL because user session (testuser) is active' "$log" ;;
               8) grep -q "pipe_perform=${FIXED_PIPE:-53} " "$log" ;;
               13) grep -q 'WindowServer restarted (pid 210 -> 757' "$log" ;;
               18) grep -q 'ws-handoff check (2 ticks).*ready=0' "$log" ;;
           esac ;;
        9|14)
           grep -qx result=ok "$ok"
           [ ! -e "$dir/killed" ]
           if [ "$1" = 9 ]; then
               grep -q 'h4=50->51' "$log"
           else
               grep -q 'grace_ticks=3 presented_pid=none' "$log"
               grep -q 'flips=5->6' "$log"
           fi ;;
        10) grep -q 'SIGTERM before' "$log"
            [ -s "$ticket" ]
            [ ! -e "$dir/killed" ]
            if grep -Eq '^(ws_ok=1|shutdown=clean)$' "$ticket"; then return 1; fi ;;
        19) # First probe costs 2s, second costs 1s. Both must refresh stage times.
            grep -Fq 'slow claim_snapshot: start=0s end=2s duration=2s' "$log"
            [ "$(grep -c 'slow claim_snapshot:' "$log")" = 1 ]
            grep -Fq 'stage core-loaded at 2s' "$logs/boot-stage.log"
            grep -Fq 'stage fb-registered at 4s' "$logs/boot-stage.log"
            grep -qx stage_core_s=2 "$ok"
            grep -qx stage_fb_s=4 "$ok" ;;
    esac
}

scenario() {
    run_boot "$1"
    if [ "$1" = 8 ]; then
        # Also replay observed nonzero transaction counts with both frame counters zero.
        local pipe
        for pipe in 1 7 165; do run_boot 8 "$pipe"; done
    fi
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
        local log
        for log in "$TMP/s$n"/{,pipe-*/}logs/m4a2-run-*/bootguard.log; do
            [ ! -f "$log" ] || tail -n 20 "$log" >&2
        done
    fi
}
for n in {1..19}; do
    if (( n > 2 )); then collect "$((n - 2))"; fi
    scenario "$n" > "$TMP/$n.out" 2>&1 &
    jobs[$n]=$!
done
collect 18
collect 19
echo "Summary: $PASS passed, $FAIL failed (mode=$MODE)"
[ "$FAIL" -eq 0 ]
