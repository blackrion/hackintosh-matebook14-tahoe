#!/bin/bash
# smooth.sh -- desktop smoothness KPI and the two user-side levers that move it on FLMH (MTL 7D55, 120 Hz OLED).
#
# Where a frame's time goes is read from the accel's per-frame flip timeline (debug.nvaccel_iop_xe_tl, last 200 flips)
# and its counters; nothing here needs root or touches the driver.  Findings behind the advice (2026-12-10, 25G342):
#   * a scaled HiDPI desktop (e.g. 1536x1024 -> 3072x2048 backing) makes every composite and every full-screen blur
#     buffer 14% larger (the downscale to the panel itself is done by the display plane scaler, not by a GPU pass);
#     native 2x (1440x960 -> 2880x1920) cut WindowServer composite time p50 3.7 -> 2.2 ms and raised Genie from 88 to
#     98 fps at the same 2200 MHz;
#   * a maximized translucent window that redraws continuously makes WindowServer re-blur the whole screen every frame
#     (4-5 full-screen passes, ~5 of ~7.7 ms per composite); "Reduce transparency" removes them.
#
# Usage:
#   bash platform/tools/smooth.sh [report]            live KPI: refresh, composite cost, late frames, GPU clock, display mode
#   bash platform/tools/smooth.sh bench [seconds]     steady + Genie frame rate (builds upstream genie-fps once, opens a window)
#   bash platform/tools/smooth.sh display             list HiDPI modes and the current one
#   bash platform/tools/smooth.sh display <points-w> [--session]
#                                            switch to the HiDPI mode that is <points-w> points wide (1440 = native 2x);
#                                            persists like System Settings unless --session (reverts at logout)
set -euo pipefail
export LC_ALL=C

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CACHE_DIR="${FLMH_SMOOTH_CACHE:-$HOME/Library/Caches/flmh-smooth}"
GENIE_SRC="${FLMH_GENIE_SRC:-$SCRIPT_DIR/../../../build/xegfx/src-xemtl/ArrowWhatever/scripts/tools/genie-fps.m}"
PANEL_HZ="${FLMH_PANEL_HZ:-120}"

usage() { sed -n '/^# Usage:/,/^set -euo/p' "$0" | sed '$d; s/^# \{0,1\}//'; }

sysctl_n() { sysctl -n "$1" 2>/dev/null || true; }

# Percentile summary of a flip timeline dump on stdin; one "key=value" per line so callers and tests can grep it.
# Columns (accel §37.9): gap queued->pop pop->mark mark->arm arm->latch latch->sig sig->next sid e ok (us, -1 = n/a).
tl_summary() {
  python3 -I -c '
import sys
hz = float(sys.argv[1]); budget = 1e6 / hz
rows = [[int(x) for x in l.split()[:7]] for l in sys.stdin
        if len(l.split()) >= 10 and l.split()[0].lstrip("-").isdigit()]
def pct(col, p):
    v = sorted(r[col] for r in rows if r[col] >= 0)
    return v[min(len(v) - 1, int(p * len(v)))] if v else -1
gaps = [r[0] for r in rows if r[0] >= 0]
print("frames=%d" % len(rows))
for k, c in (("gap", 0), ("composite", 2), ("latch", 4)):
    print("%s_p50_us=%d" % (k, pct(c, .5))); print("%s_p90_us=%d" % (k, pct(c, .9)))
print("over_budget_pct=%.1f" % (100.0 * sum(g > budget * 1.5 for g in gaps) / len(gaps) if gaps else -1))
print("composite_over_budget_pct=%.1f" % (100.0 * sum(r[2] > budget for r in rows if r[2] >= 0) / len(rows) if rows else -1))
' "$PANEL_HZ"
}

# Compile a small Swift helper once into the cache (CoreGraphics display modes); prints its path.
display_helper() {
  local bin="$CACHE_DIR/flmh-display" src="$CACHE_DIR/flmh-display.swift"
  if [ ! -x "$bin" ] || [ "$0" -nt "$bin" ]; then
    mkdir -p "$CACHE_DIR"
    cat > "$src" <<'SWIFT'
import CoreGraphics
import Foundation
let d = CGMainDisplayID()
let opts = [kCGDisplayShowDuplicateLowResolutionModes: kCFBooleanTrue] as CFDictionary
let all = (CGDisplayCopyAllDisplayModes(d, opts) as! [CGDisplayMode]).filter { $0.isUsableForDesktopGUI() }
let hidpi = all.filter { $0.pixelWidth == 2 * $0.width }
let cur = CGDisplayCopyDisplayMode(d)!
let a = CommandLine.arguments
if a.count < 2 {
  print("current \(cur.width)x\(cur.height) pixels \(cur.pixelWidth)x\(cur.pixelHeight) @\(Int(cur.refreshRate))")
  var seen = Set<String>()
  for m in hidpi.sorted(by: { $0.width < $1.width }) {
    let k = "\(m.width)x\(m.height)"; if seen.insert(k).inserted { print("hidpi \(k) pixels \(m.pixelWidth)x\(m.pixelHeight)") }
  }
  exit(0)
}
guard let w = Int(a[1]), let m = hidpi.first(where: { $0.width == w && $0.refreshRate == cur.refreshRate }) ?? hidpi.first(where: { $0.width == w }) else {
  FileHandle.standardError.write("no HiDPI mode \(a[1]) points wide\n".data(using: .utf8)!); exit(2)
}
var cfg: CGDisplayConfigRef?
guard CGBeginDisplayConfiguration(&cfg) == .success, CGConfigureDisplayWithDisplayMode(cfg, d, m, nil) == .success else { exit(1) }
let r = CGCompleteDisplayConfiguration(cfg, a.count > 2 && a[2] == "--session" ? .forSession : .permanently)
print(r == .success ? "set \(m.width)x\(m.height) (pixels \(m.pixelWidth)x\(m.pixelHeight))" : "failed: \(r.rawValue)")
exit(r == .success ? 0 : 1)
SWIFT
    swiftc -O "$src" -o "$bin" >/dev/null 2>&1 || { echo "ERROR: swiftc could not build $src" >&2; return 1; }
  fi
  printf '%s\n' "$bin"
}

rate_per_s() {  # counter, seconds -> integer rate
  local a b; a="$(sysctl_n "$1")"; sleep "$2"; b="$(sysctl_n "$1")"
  case "$a$b" in ''|*[!0-9]*) echo "n/a"; return ;; esac
  echo $(( (b - a) / $2 ))
}

cmd_report() {
  local tl; tl="$(sysctl_n debug.nvaccel_iop_xe_tl)"
  if [ -z "$tl" ]; then echo "accel flip timeline not available (debug.nvaccel_iop_xe_tl) -- is the KMS stack active?" >&2; exit 1; fi
  local s; s="$(printf '%s\n' "$tl" | tl_summary)"
  kv() { printf '%s\n' "$s" | sed -n "s/^$1=//p"; }
  local flips late; flips="$(rate_per_s debug.xegfxaccel_iop_xe_flips 2)"; late="$(sysctl_n debug.xegfxaccel_iop_xe_late)"
  local budget_us=$(( 1000000 / PANEL_HZ ))
  local mode="" rt; rt="$(defaults read com.apple.universalaccess reduceTransparency 2>/dev/null || echo 0)"
  if bin="$(display_helper 2>/dev/null)"; then mode="$("$bin" | head -1)"; fi

  echo "=== Desktop smoothness (panel ${PANEL_HZ} Hz, frame budget ${budget_us} us) ==="
  printf '  %-30s %s\n' "flips/s right now" "$flips"
  printf '  %-30s %s us p50, %s us p90 (%s%% of the last %s frames >1.5 budget)\n' "frame interval" \
    "$(kv gap_p50_us)" "$(kv gap_p90_us)" "$(kv over_budget_pct)" "$(kv frames)"
  printf '  %-30s %s us p50, %s us p90 (%s%% over budget)\n' "composite (pop->mark, GPU)" \
    "$(kv composite_p50_us)" "$(kv composite_p90_us)" "$(kv composite_over_budget_pct)"
  printf '  %-30s %s us p50\n' "wait for vblank latch" "$(kv latch_p50_us)"
  printf '  %-30s %s\n' "late frames (cumulative)" "$late / $(sysctl_n debug.xegfxaccel_iop_xe_flips)"
  printf '  %-30s %s\n' "GPU clock" "$(sysctl_n debug.xegfx_gt)"
  printf '  %-30s %s\n' "display mode" "${mode:-n/a}"
  printf '  %-30s %s\n' "reduce transparency" "$([ "$rt" = 1 ] && echo on || echo off)"

  echo "=== Advice ==="
  local cp50; cp50="$(kv composite_p50_us)"
  case "$mode" in
    *pixels\ 2880x1920*) ;;
    current*) echo "  * scaled HiDPI: every frame is composited above panel size. Native 2x measured ~40% cheaper per composite:"
              echo "      bash platform/tools/smooth.sh display 1440        (back: bash platform/tools/smooth.sh display <old width>)" ;;
  esac
  if [ "$rt" != 1 ] && [ "${cp50:-0}" -gt $(( budget_us / 2 )) ] 2>/dev/null; then
    echo "  * composites take more than half the frame: a translucent full-screen window is re-blurred every frame."
    echo "      System Settings > Accessibility > Display > Reduce transparency (toggle there; 'defaults write' is not picked up live)"
  fi
  if [ "${cp50:-0}" -le $(( budget_us / 2 )) ] 2>/dev/null; then echo "  * composite cost is inside budget"; fi
}

cmd_bench() {
  local secs="${1:-6}" bin="$CACHE_DIR/genie-fps"
  [ -f "$GENIE_SRC" ] || { echo "ERROR: genie-fps source not found: $GENIE_SRC (set FLMH_GENIE_SRC)" >&2; exit 1; }
  if [ ! -x "$bin" ] || [ "$GENIE_SRC" -nt "$bin" ]; then
    mkdir -p "$CACHE_DIR"
    clang -O2 -fobjc-arc -framework Cocoa -framework QuartzCore -framework CoreVideo "$GENIE_SRC" -o "$bin" 2>/dev/null \
      || { echo "ERROR: could not build genie-fps" >&2; exit 1; }
  fi
  "$bin" "$secs" 0 2>/dev/null | grep -E '^(steady|gpu clock)'
  sysctl_n debug.nvaccel_iop_xe_tl | tl_summary | grep -E '^composite_p(50|90)'
  "$bin" 1 3 2>/dev/null | grep -E '^genie +[0-9]'
}

cmd_display() {
  local bin; bin="$(display_helper)"
  "$bin" "$@"
}

if [ "${BASH_SOURCE[0]}" = "$0" ]; then
  case "${1:-report}" in
    report)     cmd_report ;;
    bench)      shift; cmd_bench "$@" ;;
    display)    shift; cmd_display "$@" ;;
    tl-summary) tl_summary ;;
    -h|--help)  usage ;;
    *)          usage >&2; exit 2 ;;
  esac
fi
