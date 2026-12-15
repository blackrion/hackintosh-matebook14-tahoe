#!/usr/bin/env bash
# desktop-ready-probe.sh -- Reproducible post-login desktop readiness & native pane probe (#33).
# Measures separately:
#   - Boot timeline relative to kern.boottime (WindowServer / Dock / Finder start times + latest bootguard summary)
#   - Runtime XeMTL build ID, display mode, and /private/tmp/xemtl-ws-nowait state
#   - Native System Settings pane readiness via standalone desktop_ready.m (ARC / AppKit / ApplicationServices)
#     using pre-open baseline, monotonic clock, and pane-specific AX content controls (not visual scanout)
#   - Warm in-session pane switches + driver frame timeline delta (debug.nvaccel_iop_xe_tl)
set -euo pipefail

LABEL="check"
PANE="com.apple.Displays-Settings.extension"
WARM_SWITCHES=2
NO_QUIT=0
DRY_RUN=0
BOOT_TIMELINE=0
TIMEOUT_MS=15000

usage() {
    cat <<'EOF'
Usage: desktop-ready-probe.sh [--label NAME] [--pane EXT] [--warm-switches N] [--no-quit] [--dry-run] [--boot-timeline] [--timeout-ms MS]

  --label NAME        Tag for saved report under ~/Library/Logs/flmh-kpi/ (default: check)
  --pane EXT          Target System Settings extension (default: com.apple.Displays-Settings.extension)
  --warm-switches N   Number of warm in-session pane switches to measure (0..20, default: 2)
  --no-quit           Do not quit System Settings before or after probing
  --dry-run           Print collected boot/component info without compiling, launching, quitting, or requesting permissions
  --boot-timeline     Include the kernel boot waterfall from the unified log (best effort)
  --timeout-ms MS     Per-pane observation timeout in milliseconds (50..120000, default: 15000)
EOF
}

die_usage() {
    echo "$1" >&2
    usage >&2
    exit 2
}

invalid_arg() {
    echo "Invalid $1: $2" >&2
    return 2
}

validate_label() {
    case "$1" in
        ''|*[!A-Za-z0-9._-]*|*..*)
            invalid_arg "--label" "must match [A-Za-z0-9._-]+ without '..'"
            return 2
            ;;
    esac
}

validate_pane() {
    local val="$1"
    if [ "${#val}" -eq 0 ] || [ "${#val}" -gt 128 ]; then
        invalid_arg "--pane" "length must be 1..128"
        return 2
    fi
    case "$val" in
        *[!A-Za-z0-9._-]*|*..*)
            invalid_arg "--pane" "must match [A-Za-z0-9._-]+ without '..'"
            return 2
            ;;
        [!A-Za-z0-9]*|*[!A-Za-z0-9])
            invalid_arg "--pane" "must start and end with an alphanumeric character"
            return 2
            ;;
    esac
}

parse_uint_range() {
    local flag="$1" val="$2" lo="$3" hi="$4" zeros="" norm=""
    case "$val" in
        ''|*[!0-9]*)
            invalid_arg "$flag" "expected integer in ${lo}..${hi}"
            return 2
            ;;
    esac
    zeros="${val%%[!0]*}"
    norm="${val#"$zeros"}"
    norm="${norm:-0}"
    if [ "${#norm}" -gt "${#hi}" ] || [ "$norm" -lt "$lo" ] || [ "$norm" -gt "$hi" ]; then
        invalid_arg "$flag" "expected integer in ${lo}..${hi}"
        return 2
    fi
    printf '%s' "$norm"
}

while [ $# -gt 0 ]; do
    case "$1" in
        --label|--pane|--warm-switches|--timeout-ms)
            [ $# -ge 2 ] || die_usage "Missing value for $1"
            case "$1" in
                --label) LABEL="$2" ;;
                --pane) PANE="$2" ;;
                --warm-switches) WARM_SWITCHES="$2" ;;
                --timeout-ms) TIMEOUT_MS="$2" ;;
            esac
            shift 2
            ;;
        --no-quit) NO_QUIT=1; shift ;;
        --dry-run) DRY_RUN=1; shift ;;
        --boot-timeline) BOOT_TIMELINE=1; shift ;;
        -h|--help) usage; exit 0 ;;
        *) die_usage "Unknown option: $1" ;;
    esac
done

validate_label "$LABEL" || exit 2
validate_pane "$PANE" || exit 2
WARM_SWITCHES="$(parse_uint_range "--warm-switches" "$WARM_SWITCHES" 0 20)" || exit 2
TIMEOUT_MS="$(parse_uint_range "--timeout-ms" "$TIMEOUT_MS" 50 120000)" || exit 2

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
HELPER_SRC="${SCRIPT_DIR}/desktop_ready.m"
OUT_DIR="${HOME}/Library/Logs/flmh-kpi"
STAMP="$(date +"%Y%m%d-%H%M%S")"
OUT_FILE="${OUT_DIR}/${STAMP}-desktop-ready-${LABEL}.txt"

umask 077
mkdir -p -m 0700 "$OUT_DIR"

WORK_DIR=""
PROBE_BIN=""
OVERALL_RC=0
LAST_HELPER_OUT=""
LAST_HELPER_RC=0
LAST_HELPER_STATUS=""

cleanup() {
    if [ -n "$WORK_DIR" ] && [ -d "$WORK_DIR" ]; then
        if ! rm -rf "$WORK_DIR"; then
            echo "WARNING: failed to remove temporary workdir: ${WORK_DIR}" >&2
        fi
    fi
}

on_signal() {
    local code="$1"
    trap - EXIT HUP INT TERM
    cleanup
    exit "$code"
}
trap cleanup EXIT
trap 'on_signal 129' HUP
trap 'on_signal 130' INT
trap 'on_signal 143' TERM

if [ "$DRY_RUN" = "0" ]; then
    WORK_DIR="$(mktemp -d "${TMPDIR:-/tmp}/flmh-desktop-ready.XXXXXX")"
    chmod 0700 "$WORK_DIR"
    PROBE_BIN="${WORK_DIR}/desktop_ready"
fi

record_rc() {
    [ "$1" -eq 0 ] || [ "$OVERALL_RC" -ne 0 ] || OVERALL_RC="$1"
}

print_overall_status() {
    if [ "$1" -eq 0 ]; then
        echo "overall_status: ok"
    else
        echo "overall_status: failed (rc=$1)"
    fi
}

compile_probe_bin() {
    if [ ! -f "$HELPER_SRC" ]; then
        echo "ERROR: missing helper source: ${HELPER_SRC}" >&2
        return 1
    fi
    local build_err=""
    if ! build_err="$(clang -O2 -Wall -Wextra -fobjc-arc -framework Foundation -framework AppKit -framework ApplicationServices "$HELPER_SRC" -o "$PROBE_BIN" 2>&1)"; then
        echo "ERROR: failed to compile desktop_ready helper" >&2
        [ -z "$build_err" ] || printf '%s\n' "$build_err" >&2
        return 1
    fi
    chmod 0700 "$PROBE_BIN"
}

maybe_quit_system_settings() {
    local phase="$1" osa_err="" tries=0
    if [ "$NO_QUIT" = "1" ]; then
        echo "${phase}: skipped (--no-quit)"
        return 0
    fi
    if ! pgrep -x "System Settings" >/dev/null 2>&1; then
        echo "${phase}: not_running"
        return 0
    fi
    if ! osa_err="$(osascript -e 'tell application "System Settings" to quit' 2>&1)"; then
        echo "${phase}: quit_failed (${osa_err:-osascript_error})"
        return 1
    fi
    while [ "$tries" -lt 50 ]; do
        if ! pgrep -x "System Settings" >/dev/null 2>&1; then
            echo "${phase}: quit_ok"
            return 0
        fi
        sleep 0.1
        tries=$((tries + 1))
    done
    echo "${phase}: quit_timeout (System Settings still running)"
    return 1
}

collect_repo_sha() {
    local sha=""
    sha="$(git -C "$REPO_ROOT" rev-parse --short HEAD 2>/dev/null)" || sha=""
    printf '%s' "${sha:-unknown}"
}

collect_xemtl_sha() {
    local bin="/Library/GPUBundles/XeMTLDriver.bundle/Contents/MacOS/XeMTLDriver" line=""
    if [ -r "$bin" ] && line="$(shasum -a 256 "$bin" 2>/dev/null)" && [ -n "$line" ]; then
        printf '%s' "$line" | awk '{print substr($1, 1, 12)}'
        return 0
    fi
    printf 'missing'
}

collect_display_mode() {
    local sp_out="" mode=""
    if sp_out="$(system_profiler SPDisplaysDataType 2>/dev/null)"; then
        mode="$(printf '%s\n' "$sp_out" | awk -F': ' '/UI Looks like/{print $2; exit}')"
    fi
    printf '%s' "${mode:-unknown}"
}

latest_bootguard_dir() {
    local d latest=""
    for d in /Library/XeGfxTrial/m4a2-run-*; do
        [ -d "$d" ] || continue
        [ -n "$latest" ] && [ ! "$d" -nt "$latest" ] || latest="$d"
    done
    printf '%s' "$latest"
}

collect_boot_proc_offsets() {
    python3 - "$@" <<'PY'
import datetime, re, subprocess, sys

def fmt_proc(proc, boot_sec):
    if boot_sec is None:
        return "boottime_unavailable"
    try:
        r = subprocess.run(["pgrep", "-x", proc], capture_output=True, text=True)
    except Exception:
        return "unavailable"
    pids = [p for p in r.stdout.strip().splitlines() if p.isdigit()]
    if not pids:
        return "missing"
    pid = pids[0]
    try:
        ls = subprocess.check_output(["ps", "-p", pid, "-o", "lstart="], text=True, stderr=subprocess.DEVNULL).strip()
        delta = int(datetime.datetime.strptime(ls, "%a %b %d %H:%M:%S %Y").timestamp()) - boot_sec
        return f"pid={pid} +{delta}s"
    except Exception:
        return f"pid={pid}"

try:
    bt = subprocess.check_output(["sysctl", "-n", "kern.boottime"], text=True, stderr=subprocess.DEVNULL)
    m = re.search(r"sec\s*=\s*(\d+)", bt)
    boot_sec = int(m.group(1)) if m else 0
except Exception:
    boot_sec = None

print(" ".join(f"{p}=({fmt_proc(p, boot_sec)})" for p in sys.argv[1:]))
PY
}

extract_status() {
    printf '%s\n' "$1" | awk '{
        for (i = 1; i <= NF; i++) {
            if (substr($i, 1, 7) == "status=") { print substr($i, 8); exit }
        }
    }'
}

run_helper_exec() {
    local out="" rc=0
    if out="$("$PROBE_BIN" "$@" 2>&1)"; then rc=0; else rc=$?; fi
    case "$out" in
        *[![:space:]]*) ;;
        *) out="" ;;
    esac
    LAST_HELPER_OUT="$out"
    LAST_HELPER_RC="$rc"
    LAST_HELPER_STATUS=""
    [ -z "$out" ] || LAST_HELPER_STATUS="$(extract_status "$out")"
}

run_access_check() {
    local target_pane="$1"
    run_helper_exec --check-access --pane "$target_pane"
    case "$LAST_HELPER_STATUS" in
        permission_denied|unobservable|open_failed|wrong_page|timeout|no_op|failed|error)
            [ "$LAST_HELPER_RC" -ne 0 ] || LAST_HELPER_RC=1
            ;;
    esac
    if [ "$LAST_HELPER_RC" -ne 0 ]; then
        [ -n "$LAST_HELPER_OUT" ] || LAST_HELPER_OUT="status=unobservable reason=helper_empty_output helper_rc=${LAST_HELPER_RC}"
        printf 'access_check (%s): %s\n' "$target_pane" "$LAST_HELPER_OUT"
        return "$LAST_HELPER_RC"
    fi
    printf 'access_check (%s): %s\n' "$target_pane" "${LAST_HELPER_OUT:-ok}"
    return 0
}

run_helper_pane() {
    local target_pane="$1"
    run_helper_exec --pane "$target_pane" --timeout-ms "$TIMEOUT_MS"
    if [ -z "$LAST_HELPER_OUT" ]; then
        LAST_HELPER_OUT="status=unobservable reason=helper_empty_output helper_rc=${LAST_HELPER_RC}"
        LAST_HELPER_STATUS="unobservable"
    elif [ -z "$LAST_HELPER_STATUS" ] || { [ "$LAST_HELPER_STATUS" = "ready" ] && [ "$LAST_HELPER_RC" -ne 0 ]; }; then
        LAST_HELPER_STATUS="unobservable"
    fi
    if [ "$LAST_HELPER_STATUS" != "ready" ] && [ "$LAST_HELPER_RC" -eq 0 ]; then
        LAST_HELPER_RC=1
    fi
}

capture_tl() {
    if sysctl -n debug.nvaccel_iop_xe_tl > "$1" 2>/dev/null && [ -s "$1" ]; then
        return 0
    fi
    rm -f "$1"
    return 1
}

report_frame_timeline() {
    local has_tl0="$1" tl0_file="$2" tl1_file="$3" tl_summary="" tl_rc=0
    if [ "$has_tl0" = "1" ] && capture_tl "$tl1_file" && [ -f "$SCRIPT_DIR/perf-kpi.sh" ]; then
        if tl_summary="$(bash "$SCRIPT_DIR/perf-kpi.sh" --parse-tl "$tl0_file" "$tl1_file" 2>&1)"; then
            echo "frame_timeline_during_probe: ${tl_summary}"
        else
            tl_rc=$?
            echo "frame_timeline_during_probe: parse_failed (rc=${tl_rc}; ${tl_summary})"
            record_rc "$tl_rc"
        fi
    else
        echo "frame_timeline_during_probe: unavailable"
    fi
}

run_warm_switches() {
    local current_pane="$1" idx=0 cursor=0 wp=""
    local warm_panes=(
        "com.apple.Displays-Settings.extension"
        "com.apple.Appearance-Settings.extension"
        "com.apple.Network-Settings.extension"
        "com.apple.Desktop-Settings.extension"
    )
    while [ "$idx" -lt "$WARM_SWITCHES" ]; do
        wp="${warm_panes[$cursor]}"
        cursor=$(( (cursor + 1) % ${#warm_panes[@]} ))
        [ "$wp" != "$current_pane" ] || continue
        idx=$((idx + 1))
        run_helper_pane "$wp"
        printf 'warm_switch_%d (%s): %s\n' "$idx" "$wp" "$LAST_HELPER_OUT"
        record_rc "$LAST_HELPER_RC"
        case "$LAST_HELPER_STATUS" in
            ready|no_op) current_pane="$wp" ;;
            *)
                [ "$idx" -ge "$WARM_SWITCHES" ] || echo "warm_switches: stopped_early (status=${LAST_HELPER_STATUS})"
                break
                ;;
        esac
    done
}

run_probe_report() {
    OVERALL_RC=0
    local nowait="absent" latest_bg="" bg_lines="" compile_out="" access_rc=0
    local tl0_file="" tl1_file="" has_tl0=0 first_status=""

    echo "# FLMH Desktop Readiness Probe (#33): label=${LABEL} stamp=${STAMP}"
    echo "build_ids: repo=$(collect_repo_sha) xemtl=$(collect_xemtl_sha)"
    echo "display_mode: $(collect_display_mode)"
    [ ! -e /private/tmp/xemtl-ws-nowait ] || nowait="PRESENT"
    echo "ws_nowait_sentinel: ${nowait}"
    echo "boot_proc_offsets: $(collect_boot_proc_offsets WindowServer Dock Finder)"
    if [ "$BOOT_TIMELINE" = "1" ]; then
        python3 "$SCRIPT_DIR/boot_timeline.py" --live 2>/dev/null || echo "boot_timeline: unavailable"
    fi

    latest_bg="$(latest_bootguard_dir)"
    if [ -n "$latest_bg" ] && [ -f "$latest_bg/bootguard.log" ]; then
        echo "latest_bootguard: $(basename "$latest_bg")"
        if bg_lines="$(grep -E 'ws-handoff|cleaned .*xemtl-ws-nowait|SUCCESS:' "$latest_bg/bootguard.log" 2>/dev/null)"; then
            printf '%s\n' "$bg_lines" | sed 's/^/  /'
        fi
    fi

    echo "probe_note: ready_ms measures AX content-control observation from pre-open monotonic clock (not visual display scanout)"
    echo "probe_config: pane=${PANE} warm_switches=${WARM_SWITCHES} no_quit=${NO_QUIT} timeout_ms=${TIMEOUT_MS}"

    if [ "$DRY_RUN" = "1" ]; then
        echo "dry_run: skipped helper build, permission check, UI launch, and quit"
        echo "overall_status: ok (dry_run)"
        return 0
    fi

    if ! compile_out="$(compile_probe_bin 2>&1)"; then
        echo "helper_build: failed"
        [ -z "$compile_out" ] || printf '%s\n' "$compile_out" | sed 's/^/  /'
        print_overall_status 1
        return 1
    fi

    if run_access_check "$PANE"; then access_rc=0; else access_rc=$?; fi
    if [ "$access_rc" -ne 0 ]; then
        print_overall_status "$access_rc"
        return "$access_rc"
    fi

    if ! maybe_quit_system_settings "pre_quit"; then
        print_overall_status 1
        return 1
    fi

    tl0_file="${WORK_DIR}/tl0.txt"
    tl1_file="${WORK_DIR}/tl1.txt"
    if capture_tl "$tl0_file"; then has_tl0=1; fi

    run_helper_pane "$PANE"
    printf 'first_open (%s): %s\n' "$PANE" "$LAST_HELPER_OUT"
    first_status="$LAST_HELPER_STATUS"
    record_rc "$LAST_HELPER_RC"

    if [ "$WARM_SWITCHES" -gt 0 ]; then
        case "$first_status" in
            ready|no_op) run_warm_switches "$PANE" ;;
            *) echo "warm_switches: skipped (first_open_status=${first_status})" ;;
        esac
    fi

    report_frame_timeline "$has_tl0" "$tl0_file" "$tl1_file"
    maybe_quit_system_settings "post_quit" || record_rc 1

    print_overall_status "$OVERALL_RC"
    return "$OVERALL_RC"
}

if ! (set -o noclobber && : > "$OUT_FILE"); then
    echo "ERROR: failed to create report file exclusively: ${OUT_FILE}" >&2
    exit 1
fi
chmod 0600 "$OUT_FILE"

set +e
run_probe_report | tee "$OUT_FILE"
PIPE_RCS=("${PIPESTATUS[@]}")
set -e
PROBE_RC="${PIPE_RCS[0]}"
[ "$PROBE_RC" -ne 0 ] || PROBE_RC="${PIPE_RCS[1]}"

echo "Saved: ${OUT_FILE}"
exit "$PROBE_RC"
