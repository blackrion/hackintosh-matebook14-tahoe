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
#   bash platform/tools/smooth.sh [report]            live desktop snapshot (mixed/idle): enqueue gap, pop->mark, latch est., GPU clock, display mode
#   bash platform/tools/smooth.sh bench [seconds]     continuous animation (steady + Genie; builds upstream genie-fps once, opens a window)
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

is_nonneg_int() {
  case "${1:-}" in ''|*[!0-9]*) return 1 ;; *) return 0 ;; esac
}

is_signed_int() {
  case "${1:-}" in
    ''|'-'|*[!0-9-]*) return 1 ;;
    -*) is_nonneg_int "${1#-}" ;;
    *)  is_nonneg_int "$1" ;;
  esac
}

# Percentile summary of a flip timeline dump on stdin; one "key=value" per line so callers and tests can grep it.
# Columns (accel §37.9): gap queued->pop pop->mark mark->arm arm->latch latch->sig sig->next sid e ok (us, -1 = n/a).
tl_summary() {
  # parse_tl expects a snapshot header. Also accept raw rows on stdin.
  awk '
    /frames.*\(us\)/ { started = 1 }
    !started && ($1 == "gap" || $1 ~ /^[+-]?[0-9]+$/) {
      print "frames 0 (us)"
      started = 1
    }
    { print }
  ' |
  python3 -I -c '
import io, math, sys
try:
    hz = float(sys.argv[1])
except ValueError:
    hz = float("nan")
if not (math.isfinite(hz) and hz > 0.0):
    sys.stderr.write("ERROR: invalid FLMH_PANEL_HZ: %s\n" % sys.argv[1])
    sys.exit(2)
sys.dont_write_bytecode = True
sys.path.insert(0, sys.argv[2])
from frame_timeline import _nearest_rank, parse_tl_lines, summarize_rows

raw_lines = sys.stdin.read().splitlines()
budget = 1e6 / hz
_, rows = parse_tl_lines(raw_lines)
ft = summarize_rows(rows)

def _int_or_none(tok):
    try:
        return int(tok)
    except ValueError:
        return None

# Parse per-column valid values independently so a single n/a column (e.g. missing
# composite timestamp) never drops a real long gap from the percentile summary,
# while summarize_rows(rows) still treats malformed rows as pairing barriers.
frame_count = 0
gaps, comps, latches = [], [], []
in_rows = False
for ln in raw_lines:
    s = ln.strip()
    if not s:
        continue
    if "frames" in s and "(us)" in s:
        in_rows = True
        continue
    if not in_rows or s.startswith("gap"):
        continue
    toks = s.split()
    if len(toks) < 10:
        continue
    ok = _int_or_none(toks[9])
    if ok is None:
        continue
    frame_count += 1
    if ok != 1:
        continue
    g = _int_or_none(toks[0])
    c = _int_or_none(toks[2])
    l = _int_or_none(toks[4])
    if g is not None and g > 0:
        gaps.append(g)
    if c is not None and c >= 0:
        comps.append(c)
    if l is not None and l >= 0:
        latches.append(l)

cols = {
    "gap": sorted(gaps),
    "composite": sorted(comps),
    "latch": sorted(latches),
}

def fmt_opt(val):
    return "n/a" if val is None else "%d" % val

print("frames=%d" % frame_count)
for k, values in cols.items():
    print("%s_valid=%d" % (k, len(values)))
    for p in (50, 90, 95, 99):
        value = _nearest_rank(values, p)
        print("%s_p%d_us=%d" % (k, p, -1 if value is None else value))
print("over_budget_pct=%.1f" % (100.0 * sum(g > budget * 1.5 for g in cols["gap"]) / len(cols["gap"]) if cols["gap"] else -1.0))
print("composite_over_budget_pct=%.1f" % (100.0 * sum(c > budget for c in cols["composite"]) / len(cols["composite"]) if cols["composite"] else -1.0))
print("latch_interval_p95_us=%s" % fmt_opt(ft.get("latch_p95_us")))
print("latch_pairs=%s" % fmt_opt(ft.get("latch_pairs")))
print("turn_pairs=%s" % fmt_opt(ft.get("turn_pairs")))
print("turn_p50_us=%s" % fmt_opt(ft.get("turn_p50_us")))
print("latch_over_50ms=%s" % fmt_opt(ft.get("latch_over_50ms")))
' "$PANEL_HZ" "$SCRIPT_DIR"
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

rate_per_s() {  # counter, seconds -> integer rate (or n/a on missing/invalid/wrap/div-by-zero)
  local key="${1:-}" secs="${2:-}" a b
  if [ -z "$key" ] || ! is_nonneg_int "$secs"; then echo "n/a"; return; fi
  secs=$(( 10#$secs ))
  if [ "$secs" -le 0 ]; then echo "n/a"; return; fi
  a="$(sysctl_n "$key")"
  if ! is_nonneg_int "$a"; then echo "n/a"; return; fi
  sleep "$secs"
  b="$(sysctl_n "$key")"
  if ! is_nonneg_int "$b"; then echo "n/a"; return; fi
  if [ $(( 10#$b )) -lt $(( 10#$a )) ]; then echo "n/a"; return; fi
  echo $(( (10#$b - 10#$a) / secs ))
}

cmd_report() {
  local tl; tl="$(sysctl_n debug.nvaccel_iop_xe_tl)"
  if [ -z "$tl" ]; then echo "accel flip timeline not available (debug.nvaccel_iop_xe_tl) -- is the KMS stack active?" >&2; exit 1; fi
  local s; s="$(printf '%s\n' "$tl" | tl_summary)"
  kv() { printf '%s\n' "$s" | sed -n "s/^$1=//p"; }
  local flips late total_flips gpu_gt
  flips="$(rate_per_s debug.xegfxaccel_iop_xe_flips 2)"
  late="$(sysctl_n debug.xegfxaccel_iop_xe_late)"
  total_flips="$(sysctl_n debug.xegfxaccel_iop_xe_flips)"
  gpu_gt="$(sysctl_n debug.xegfx_gt)"
  local budget_us
  if is_nonneg_int "$PANEL_HZ"; then
    budget_us=$(( 1000000 / 10#$PANEL_HZ ))
  else
    budget_us="$(python3 -I -c 'import sys; print(int(1e6 / float(sys.argv[1])))' "$PANEL_HZ")"
  fi
  local mode="" bin="" rt; rt="$(defaults read com.apple.universalaccess reduceTransparency 2>/dev/null || echo 0)"
  if bin="$(display_helper 2>/dev/null)"; then mode="$("$bin" 2>/dev/null | sed -n '1p' || true)"; fi

  local frames gap_valid gap_p50 gap_p90 gap_p95 over_pct
  local comp_valid comp_p50 comp_p90 comp_p95 comp_over_pct
  local latch_valid latch_p50 latch_p90 latch_p95
  local latch_iv_p95 latch_pairs turn_pairs turn_p50 latch_over_50ms
  frames="$(kv frames)"
  gap_valid="$(kv gap_valid)"; gap_p50="$(kv gap_p50_us)"; gap_p90="$(kv gap_p90_us)"; gap_p95="$(kv gap_p95_us)"
  over_pct="$(kv over_budget_pct)"
  comp_valid="$(kv composite_valid)"; comp_p50="$(kv composite_p50_us)"; comp_p90="$(kv composite_p90_us)"; comp_p95="$(kv composite_p95_us)"
  comp_over_pct="$(kv composite_over_budget_pct)"
  latch_valid="$(kv latch_valid)"; latch_p50="$(kv latch_p50_us)"; latch_p90="$(kv latch_p90_us)"; latch_p95="$(kv latch_p95_us)"
  latch_iv_p95="$(kv latch_interval_p95_us)"; latch_pairs="$(kv latch_pairs)"
  turn_pairs="$(kv turn_pairs)"; turn_p50="$(kv turn_p50_us)"; latch_over_50ms="$(kv latch_over_50ms)"

  local scene="mixed/idle desktop (gaps include idle waits; run 'bench' for continuous animation)"
  if is_nonneg_int "$flips" && [ $(( 10#$flips * budget_us )) -ge 700000 ] \
     && is_nonneg_int "$gap_valid" && [ $(( 10#$gap_valid )) -gt 0 ] \
     && is_nonneg_int "$gap_p50" && [ $(( 10#$gap_p50 )) -le $(( budget_us * 3 / 2 )) ]; then
    scene="active live desktop (uncontrolled; run 'bench' for continuous animation)"
  fi

  echo "=== Desktop smoothness (live desktop snapshot, panel ${PANEL_HZ} Hz, frame budget ${budget_us} us) ==="
  printf '  %-30s %s\n' "workload context" "$scene"
  printf '  %-30s %s\n' "flips/s right now" "$flips"
  if is_nonneg_int "$gap_valid" && [ $(( 10#$gap_valid )) -gt 0 ]; then
    printf '  %-30s %s us p50, %s us p90, %s us p95 (%s%% >1.5 budget, n=%s/%s; enqueue flip gap, not panel drops)\n' \
      "enqueue interval (gap)" "$gap_p50" "$gap_p90" "$gap_p95" "$over_pct" "$gap_valid" "$frames"
  else
    printf '  %-30s n/a (n=0/%s; enqueue flip gap, not panel drops)\n' "enqueue interval (gap)" "${frames:-0}"
  fi
  if is_nonneg_int "$comp_valid" && [ $(( 10#$comp_valid )) -gt 0 ]; then
    printf '  %-30s %s us p50, %s us p90, %s us p95 (%s%% over budget, n=%s/%s; host/queue span, not GPU time)\n' \
      "composite span (pop->mark)" "$comp_p50" "$comp_p90" "$comp_p95" "$comp_over_pct" "$comp_valid" "$frames"
  else
    printf '  %-30s n/a (n=0/%s; host/queue span, not GPU time)\n' "composite span (pop->mark)" "${frames:-0}"
  fi
  if is_nonneg_int "$latch_valid" && [ $(( 10#$latch_valid )) -gt 0 ]; then
    printf '  %-30s %s us p50, %s us p90, %s us p95 (n=%s/%s; arm->latch wait, not latch interval)\n' \
      "vblank wait (arm->latch)" "$latch_p50" "$latch_p90" "$latch_p95" "$latch_valid" "$frames"
  else
    printf '  %-30s n/a (n=0/%s; arm->latch wait, not latch interval)\n' "vblank wait (arm->latch)" "${frames:-0}"
  fi
  if is_nonneg_int "$latch_pairs" && [ $(( 10#$latch_pairs )) -gt 0 ] && is_signed_int "$latch_iv_p95"; then
    printf '  %-30s %s us p95 (%s pairs, >50ms=%s; driver latch est., not panel frame)\n' \
      "latch interval (est.)" "$latch_iv_p95" "$latch_pairs" "${latch_over_50ms:-0}"
  else
    printf '  %-30s n/a (pairs=%s, >50ms=%s; driver latch est., not panel frame)\n' \
      "latch interval (est.)" "${latch_pairs:-0}" "${latch_over_50ms:-0}"
  fi
  if is_nonneg_int "$turn_pairs" && [ $(( 10#$turn_pairs )) -gt 0 ] && is_signed_int "$turn_p50"; then
    case "$turn_p50" in
      -*[1-9]*)
        printf '  %-30s %s us p50 (overlap: next enqueue before prev sig; pairs=%s)\n' \
          "sig->next enqueue (turn)" "$turn_p50" "$turn_pairs" ;;
      *)
        printf '  %-30s %s us p50 (negative = overlap; pairs=%s)\n' \
          "sig->next enqueue (turn)" "$turn_p50" "$turn_pairs" ;;
    esac
  else
    printf '  %-30s n/a (negative = overlap; pairs=%s)\n' \
      "sig->next enqueue (turn)" "${turn_pairs:-0}"
  fi
  printf '  %-30s %s / %s\n' "late frames (cumulative)" "${late:-n/a}" "${total_flips:-n/a}"
  printf '  %-30s %s\n' "GPU clock" "${gpu_gt:-n/a}"
  printf '  %-30s %s\n' "display mode" "${mode:-n/a}"
  printf '  %-30s %s\n' "reduce transparency" "$([ "$rt" = 1 ] && echo on || echo off)"

  echo "=== Advice ==="
  case "$mode" in
    *pixels\ 2880x1920*) ;;
    current*) echo "  * scaled HiDPI: every frame is composited above panel size. Native 2x measured ~40% cheaper per composite:"
              echo "      bash platform/tools/smooth.sh display 1440        (back: bash platform/tools/smooth.sh display <old width>)" ;;
  esac
  if ! is_nonneg_int "$comp_valid" || [ $(( 10#$comp_valid )) -le 0 ] || ! is_nonneg_int "$comp_p50"; then
    echo "  * no valid composite (pop->mark) samples: timing budget status unavailable"
  elif [ $(( 10#$comp_p50 )) -gt $(( budget_us / 2 )) ]; then
    if [ "$rt" != 1 ]; then
      echo "  * composite span (pop->mark) p50 exceeds half the frame budget: a translucent full-screen window may be re-blurred every frame."
      echo "      System Settings > Accessibility > Display > Reduce transparency (toggle there; 'defaults write' is not picked up live)"
    else
      echo "  * composite span (pop->mark) p50 exceeds half the frame budget (${comp_p50} us > $(( budget_us / 2 )) us)"
    fi
  elif is_nonneg_int "$comp_p95" && [ $(( 10#$comp_p95 )) -gt "$budget_us" ]; then
    echo "  * composite span (pop->mark) p50 is low, but p95 (${comp_p95} us) exceeds frame budget (${budget_us} us)"
  else
    echo "  * composite span (pop->mark) p50/p95 is within budget across ${comp_valid} valid samples (not GPU time or panel drop proof)"
  fi
  if ! is_nonneg_int "$gap_valid" || [ $(( 10#$gap_valid )) -le 0 ]; then
    echo "  * no valid flip-interval samples: frame pacing status unavailable"
  else
    case "$scene" in
      mixed/idle*) echo "  * mixed/idle desktop snapshot: >1.5x flip intervals include idle gaps, not panel drops; run 'smooth.sh bench' for continuous animation" ;;
    esac
  fi
}

cmd_bench() {
  local secs="${1:-6}" bin="$CACHE_DIR/genie-fps"
  if ! is_nonneg_int "$secs" || [ $(( 10#$secs )) -le 0 ]; then
    echo "ERROR: bench seconds must be a positive integer: $secs" >&2; exit 2
  fi
  secs=$(( 10#$secs ))
  [ -f "$GENIE_SRC" ] || { echo "ERROR: genie-fps source not found: $GENIE_SRC (set FLMH_GENIE_SRC)" >&2; exit 1; }
  if [ ! -x "$bin" ] || [ "$GENIE_SRC" -nt "$bin" ]; then
    mkdir -p "$CACHE_DIR"
    clang -O2 -fobjc-arc -framework Cocoa -framework QuartzCore -framework CoreVideo "$GENIE_SRC" -o "$bin" 2>/dev/null \
      || { echo "ERROR: could not build genie-fps" >&2; exit 1; }
  fi
  echo "=== Continuous animation benchmark (${secs}s steady + Genie, panel ${PANEL_HZ} Hz) ==="
  local steady_out
  steady_out="$("$bin" "$secs" 0 2>/dev/null | grep -E '^(steady|gpu clock)')"
  if ! grep -Eq '^steady([[:space:]]+|:)[[:space:]]*[0-9]' <<< "$steady_out"; then
    echo "ERROR: genie-fps steady produced no valid steady output" >&2
    exit 1
  fi
  printf '%s\n' "$steady_out"
  local tl; tl="$(sysctl_n debug.nvaccel_iop_xe_tl)"
  if [ -n "$tl" ]; then
    local summary; summary="$(printf '%s\n' "$tl" | tl_summary)"
    printf '%s\n' "$summary" | grep -E '^(frames|gap_(valid|p50_us|p90_us|p95_us)|over_budget_pct|composite_(valid|p50_us|p90_us|p95_us|over_budget_pct)|latch_interval_p95_us|latch_pairs|turn_pairs|turn_p50_us|latch_over_50ms)='
    echo "# note: gap is enqueue interval, latch_interval_p95_us is driver latch est. (not panel frame/drops), turn_p50_us < 0 means overlap; composite pop->mark is host/queue span, not GPU time"
  else
    echo "# note: accel flip timeline unavailable (debug.nvaccel_iop_xe_tl)"
  fi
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
