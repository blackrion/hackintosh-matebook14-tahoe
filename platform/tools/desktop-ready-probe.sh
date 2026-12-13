#!/usr/bin/env bash
# desktop-ready-probe.sh -- Reproducible post-login desktop readiness & native pane probe (#33).
# Measures separately:
#   - Boot timeline relative to kern.boottime (WindowServer / Dock / Finder start times + latest bootguard summary)
#   - Runtime XeMTL build ID, display mode, and /private/tmp/xemtl-ws-nowait state
#   - Native System Settings pane open: process spawn time vs first on-screen window visible time (CGWindowList)
#   - Warm in-session pane switches + driver latch proxy delta (debug.nvaccel_iop_xe_tl)
set -euo pipefail

LABEL="check"
PANE="com.apple.Displays-Settings.extension"
WARM_SWITCHES=2
NO_QUIT=0
DRY_RUN=0

usage() {
    cat <<'EOF'
Usage: desktop-ready-probe.sh [--label NAME] [--pane EXT] [--warm-switches N] [--no-quit] [--dry-run]

  --label NAME        Tag for saved report under ~/Library/Logs/flmh-kpi/ (default: check)
  --pane EXT          Target System Settings extension (default: com.apple.Displays-Settings.extension)
  --warm-switches N   Number of warm in-session pane switches to measure (default: 2)
  --no-quit           Do not quit System Settings before opening (for immediate post-login first-open)
  --dry-run           Print collected boot/component info without launching System Settings
EOF
}

while [ $# -gt 0 ]; do
    case "$1" in
        --label)         shift; LABEL="${1:?missing label}" ;;
        --pane)          shift; PANE="${1:?missing pane}" ;;
        --warm-switches) shift; WARM_SWITCHES="${1:?missing count}" ;;
        --no-quit)       NO_QUIT=1 ;;
        --dry-run)       DRY_RUN=1 ;;
        -h|--help)       usage; exit 0 ;;
        *)               echo "Unknown option: $1" >&2; usage >&2; exit 2 ;;
    esac
    shift
done

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
OUT_DIR="${HOME}/Library/Logs/flmh-kpi"
mkdir -p "$OUT_DIR"
STAMP=$(date +"%Y%m%d-%H%M%S")
OUT_FILE="${OUT_DIR}/${STAMP}-desktop-ready-${LABEL}.txt"

PROBE_BIN="/tmp/flmh-win-open-probe"
ensure_probe_bin() {
    if [ -x "$PROBE_BIN" ]; then
        return 0
    fi
    local src="/tmp/flmh-win-open-probe.$$.m"
    cat > "$src" <<'OBJC'
#import <CoreGraphics/CoreGraphics.h>
#import <Foundation/Foundation.h>
#include <stdio.h>
#include <time.h>
#include <unistd.h>

static uint64_t now_ns(void) { return clock_gettime_nsec_np(CLOCK_MONOTONIC_RAW); }

static int find_pid(const char *proc_name) {
    char cmd[256];
    snprintf(cmd, sizeof(cmd), "/usr/bin/pgrep -x '%s'", proc_name);
    FILE *fp = popen(cmd, "r");
    if (!fp) return -1;
    int pid = -1;
    if (fscanf(fp, "%d", &pid) != 1) pid = -1;
    pclose(fp);
    return pid;
}

int main(int argc, const char **argv) {
    @autoreleasepool {
        if (argc < 3) { fprintf(stderr, "Usage: %s <proc_name> <url>\n", argv[0]); return 2; }
        const char *proc = argv[1];
        NSString *url = @(argv[2]);
        uint64_t t0 = now_ns();
        NSTask *task = [[NSTask alloc] init];
        task.executableURL = [NSURL fileURLWithPath:@"/usr/bin/open"];
        task.arguments = @[url];
        [task launchAndReturnError:nil];
        double proc_ms = -1.0;
        int pid = -1;
        while ((now_ns() - t0) < 15000000000ULL) {
            if (pid < 0) {
                pid = find_pid(proc);
                if (pid > 0) proc_ms = (now_ns() - t0) / 1e6;
            }
            if (pid > 0) {
                CFArrayRef arr = CGWindowListCopyWindowInfo(kCGWindowListOptionOnScreenOnly, kCGNullWindowID);
                if (arr) {
                    NSArray *wins = (__bridge_transfer NSArray *)arr;
                    for (NSDictionary *w in wins) {
                        if ([w[(__bridge NSString *)kCGWindowOwnerPID] intValue] == pid &&
                            [w[(__bridge NSString *)kCGWindowLayer] intValue] == 0) {
                            NSDictionary *b = w[(__bridge NSString *)kCGWindowBounds];
                            if ([b[@"Width"] doubleValue] >= 300 && [b[@"Height"] doubleValue] >= 200) {
                                double ms = (now_ns() - t0) / 1e6;
                                printf("proc_ms=%.1f first_visible_ms=%.1f size=%.0fx%.0f\n",
                                       proc_ms, ms, [b[@"Width"] doubleValue], [b[@"Height"] doubleValue]);
                                return 0;
                            }
                        }
                    }
                }
            }
            usleep(10000);
        }
        printf("proc_ms=%.1f first_visible_ms=-1 (timeout pid=%d)\n", proc_ms, pid);
        return 1;
    }
}
OBJC
    clang -fobjc-arc -framework Foundation -framework CoreGraphics "$src" -o "${PROBE_BIN}.tmp.$$"
    mv -f "${PROBE_BIN}.tmp.$$" "$PROBE_BIN"
    rm -f "$src"
}

proc_rel_boot_s() {
    local proc="$1"
    python3 - "$proc" <<'PY'
import datetime, re, subprocess, sys
proc = sys.argv[1]
bt = subprocess.check_output(["sysctl", "-n", "kern.boottime"], text=True)
m = re.search(r"sec\s*=\s*(\d+)", bt)
boot_sec = int(m.group(1)) if m else 0
r = subprocess.run(["pgrep", "-x", proc], capture_output=True, text=True)
pids = [p for p in r.stdout.strip().splitlines() if p.isdigit()]
if not pids:
    print("missing")
    raise SystemExit(0)
pid = pids[0]
ls = subprocess.check_output(["ps", "-p", pid, "-o", "lstart="], text=True).strip()
try:
    dt = datetime.datetime.strptime(ls, "%a %b %d %H:%M:%S %Y")
    delta = int(dt.timestamp()) - boot_sec
    print(f"pid={pid} +{delta}s")
except Exception:
    print(f"pid={pid}")
PY
}

{
    echo "# FLMH Desktop Readiness Probe (#33): label=${LABEL} stamp=${STAMP}"
    REPO_SHA=$(git -C "$REPO_ROOT" rev-parse --short HEAD 2>/dev/null || echo "unknown")
    XEMTL_SHA=$(shasum -a 256 /Library/GPUBundles/XeMTLDriver.bundle/Contents/MacOS/XeMTLDriver 2>/dev/null | awk '{print substr($1,1,12)}' || echo "missing")
    echo "build_ids: repo=${REPO_SHA} xemtl=${XEMTL_SHA}"
    MODE=$(system_profiler SPDisplaysDataType 2>/dev/null | awk -F': ' '/UI Looks like/{print $2; exit}' || echo "unknown")
    echo "display_mode: ${MODE}"
    NOWAIT="absent"
    [ -e /private/tmp/xemtl-ws-nowait ] && NOWAIT="PRESENT"
    echo "ws_nowait_sentinel: ${NOWAIT}"
    echo "boot_proc_offsets: WindowServer=($(proc_rel_boot_s WindowServer)) Dock=($(proc_rel_boot_s Dock)) Finder=($(proc_rel_boot_s Finder))"

    LATEST_BG=$(ls -dt /Library/XeGfxTrial/m4a2-run-* 2>/dev/null | head -1 || true)
    if [ -n "$LATEST_BG" ] && [ -f "$LATEST_BG/bootguard.log" ]; then
        echo "latest_bootguard: $(basename "$LATEST_BG")"
        grep -E 'ws-handoff|cleaned .*xemtl-ws-nowait|SUCCESS:' "$LATEST_BG/bootguard.log" | sed 's/^/  /' || true
    fi

    if [ "$DRY_RUN" = "1" ]; then
        echo "dry_run: skipped UI launch"
    else
        ensure_probe_bin
        if [ "$NO_QUIT" = "0" ]; then
            osascript -e 'tell application "System Settings" to quit' 2>/dev/null || true
            sleep 1
        fi
        TL0=$(sysctl -n debug.nvaccel_iop_xe_tl 2>/dev/null || true)
        RES=$("$PROBE_BIN" "System Settings" "x-apple.systempreferences:${PANE}" || true)
        echo "first_open (${PANE}): ${RES}"
        if [ "$WARM_SWITCHES" -gt 0 ]; then
            WARM_LIST="com.apple.Appearance-Settings.extension com.apple.Network-Settings.extension com.apple.Desktop-Settings.extension"
            idx=0
            for wp in $WARM_LIST; do
                idx=$((idx + 1))
                [ "$idx" -gt "$WARM_SWITCHES" ] && break
                t0=$(python3 -c 'import time; print(time.monotonic())')
                open "x-apple.systempreferences:${wp}"
                sleep 0.8
                t1=$(python3 -c 'import time; print(time.monotonic())')
                dt=$(python3 -c "print(f'{($t1-$t0)*1000:.1f}')")
                echo "warm_switch_${idx} (${wp}): settled_window=${dt}ms"
            done
        fi
        TL1=$(sysctl -n debug.nvaccel_iop_xe_tl 2>/dev/null || true)
        if [ -n "$TL1" ] && [ -x "$SCRIPT_DIR/perf-kpi.sh" ]; then
            TL_SUMMARY=$(bash "$SCRIPT_DIR/perf-kpi.sh" --parse-tl <(printf '%s\n' "$TL0") <(printf '%s\n' "$TL1") 2>/dev/null || true)
            echo "latch_proxy_during_probe: ${TL_SUMMARY:-n/a}"
        fi
        osascript -e 'tell application "System Settings" to quit' 2>/dev/null || true
    fi
} | tee "$OUT_FILE"

echo "Saved: $OUT_FILE"
