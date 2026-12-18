#!/bin/bash

# Usage:
#   bash platform/tools/smooth.sh [report]            live desktop snapshot (mixed/idle): enqueue gap, pop->mark, latch est., GPU clock, display mode
#   bash platform/tools/smooth.sh bench [seconds]     continuous animation (steady + Genie; builds genie-fps once, opens a window)
#   bash platform/tools/smooth.sh display             list HiDPI modes and the current one
#   bash platform/tools/smooth.sh display <points-w> [--session]
#                                            switch to the HiDPI mode that is <points-w> points wide (1440 = native 2x);
#                                            persists like System Settings unless --session (reverts at logout)
set -euo pipefail
export LC_ALL=C

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CACHE_DIR="${FLMH_SMOOTH_CACHE:-$HOME/Library/Caches/flmh-smooth}"
GENIE_SRC="${FLMH_GENIE_SRC:-$SCRIPT_DIR/genie_fps.m}"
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
import math, sys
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

# Partial rows contribute individual timings but never bridge adjacent frame pairs.
cols = {"gap": [], "composite": [], "latch": []}
frame_count = 0
in_rows = False
for line in raw_lines:
    if "frames" in line and "(us)" in line:
        in_rows = True
        continue
    toks = line.split()
    if not in_rows or len(toks) < 10 or line.strip().startswith("gap"):
        continue
    try:
        ok = int(toks[9])
    except ValueError:
        continue
    frame_count += 1
    if ok == 1:
        for name, idx in zip(cols, (0, 2, 4)):
            try:
                value = int(toks[idx])
            except ValueError:
                continue
            if value >= (1 if idx == 0 else 0):
                cols[name].append(value)

print("frames=%d" % frame_count)
for k, values in cols.items():
    values.sort()
    print("%s_valid=%d" % (k, len(values)))
    for p in (50, 90, 95, 99):
        value = _nearest_rank(values, p)
        print("%s_p%d_us=%d" % (k, p, -1 if value is None else value))
for key, col, limit in (("over_budget_pct", "gap", budget * 1.5), ("composite_over_budget_pct", "composite", budget)):
    values = cols[col]
    print("%s=%.1f" % (key, 100 * sum(v > limit for v in values) / len(values) if values else -1))
for key in ("latch_interval_p95_us", "latch_pairs", "turn_pairs", "turn_p50_us", "latch_over_50ms",
            "failed_rows", "failed_unpaired", "failure_gaps", "failure_gap_max_us"):
    val = ft[key.replace("interval_", "")]
    print("%s=%s" % (key, "n/a" if val is None else val))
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
  timing_row() {
    local label="$1" note="$2" n="$3"
    if is_nonneg_int "$n" && [ $((10#$n)) -gt 0 ]; then
      printf '  %-30s %s us p50, %s us p90, %s us p95 (%sn=%s/%s; %s)\n' "$label" "$4" "$5" "$6" "$7" "$n" "$frames" "$note"
    else
      printf '  %-30s n/a (n=0/%s; %s)\n' "$label" "${frames:-0}" "$note"
    fi
  }
  timing_row "enqueue interval (gap)" "enqueue flip gap, not panel drops" "$gap_valid" "$gap_p50" "$gap_p90" "$gap_p95" "$over_pct% >1.5 budget, "
  timing_row "composite span (pop->mark)" "host/queue span, not GPU time" "$comp_valid" "$comp_p50" "$comp_p90" "$comp_p95" "$comp_over_pct% over budget, "
  timing_row "vblank wait (arm->latch)" "arm->latch wait, not latch interval" "$latch_valid" "$latch_p50" "$latch_p90" "$latch_p95" ""
  if is_nonneg_int "$latch_pairs" && [ $(( 10#$latch_pairs )) -gt 0 ] && is_signed_int "$latch_iv_p95"; then
    printf '  %-30s %s us p95 (%s pairs, >50ms=%s; driver latch est., not panel frame)\n' \
      "latch interval (est.)" "$latch_iv_p95" "$latch_pairs" "${latch_over_50ms:-0}"
  else
    printf '  %-30s n/a (pairs=%s, >50ms=%s; driver latch est., not panel frame)\n' \
      "latch interval (est.)" "${latch_pairs:-0}" "${latch_over_50ms:-0}"
  fi
  local failed failure_max
  failed="$(kv failed_rows)"
  if is_nonneg_int "$failed" && [ $(( 10#$failed )) -gt 0 ]; then
    failure_max="$(kv failure_gap_max_us)"
    if is_nonneg_int "$failure_max"; then failure_max="$failure_max us"; fi
    printf '  %-30s %s failed, %s unpaired, %s gaps, max %s\n' \
      "driver latch across failures" "$failed" "$(kv failed_unpaired)" "$(kv failure_gaps)" "$failure_max"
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

bench_summary() {
  local output
  output="$(cat)"
  if [[ "$output" == "{"* ]]; then
    python3 -B "$SCRIPT_DIR/frame_timeline.py" --bench "$PANEL_HZ" 3 <<< "$output"
  else
    # Upstream text-only overrides cannot expose individual poll or timeline boundaries.
    echo "# legacy override: merged gaps only, segmented timing and driver deltas unavailable"
    printf '%s\n' "$output" | grep -E '^(steady|gpu clock|genie )'
    grep -Eq '^steady:?[[:space:]]+[0-9]' <<< "$output" &&
      grep -Eq '^genie +[0-9]' <<< "$output"
  fi
}

build_genie() (
  local src="$1" dest="$2"
  case "$dest" in /*) ;; *) dest="$PWD/$dest" ;; esac
  cd -- "$(dirname -- "$src")" || return 1
  # The optional override may live outside the repository. Keep linker and
  # include diagnostics private as well. pipefail propagates clang failures.
  clang -O2 -fobjc-arc -Wno-deprecated-declarations -framework Cocoa -framework QuartzCore \
    -framework CoreVideo "./${src##*/}" -o "$dest" 2>&1 |
    sed -E 's@/Users/[^/[:space:]]+@~@g' >&2
)

cmd_bench() {
  local secs="${1:-6}" bin="$CACHE_DIR/genie-fps"
  if ! is_nonneg_int "$secs" || [ $(( 10#$secs )) -le 0 ]; then
    echo "ERROR: bench seconds must be a positive integer: $secs" >&2; exit 2
  fi
  secs=$(( 10#$secs ))
  [ -f "$GENIE_SRC" ] || { echo "ERROR: genie-fps source not found: $GENIE_SRC (set FLMH_GENIE_SRC)" >&2; exit 1; }
  # Switching FLMH_GENIE_SRC must never reuse a newer binary from another source.
  local digest
  digest="$(shasum -a 256 < "$GENIE_SRC")"
  bin="$bin-${digest%% *}"
  if [ ! -x "$bin" ]; then
    mkdir -p "$CACHE_DIR"
    build_genie "$GENIE_SRC" "$bin" || return $?
  fi
  echo "=== Continuous animation benchmark (${secs}s steady + Genie, panel ${PANEL_HZ} Hz) ==="
  echo "# Desktop flip polls, not scanout. Motion excludes pairs touching multi-flip polls."
  echo "# Driver budget: enqueue_gap and latch_proxy >1.5 frames, composite >1 frame (host span, not GPU time)."
  "$bin" "$secs" 3 | bench_summary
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
