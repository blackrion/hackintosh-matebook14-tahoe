#!/bin/bash
# Offline regression tests for platform/tools/smooth.sh flip-timeline parsing (no display, no sysctl needed).
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
fail() { printf 'FAIL: %s\n' "$*" >&2; exit 1; }

# 4 frames at 120 Hz (budget 8333 us): one missed vblank (gap 16600 > 1.5 budget), one composite over budget (9000),
# header line and the -1 "n/a" first gap ignored.
tl='frames 4 (us)   gap  queued->pop  pop->mark  mark->arm  arm->latch  latch->sig  sig->next  sid e ok
    -1        6       3000          3       4000          3         20    38 0 1
  8300        5       3500          2       4200          3         20    44 0 1
 16600        5       9000          2       4100          3         20    38 0 1
  8350        5       4000          2       4300          3         20    44 0 1'

out="$(printf '%s\n' "$tl" | FLMH_PANEL_HZ=120 bash ../platform/tools/smooth.sh tl-summary)"
expect() { printf '%s\n' "$out" | grep -qx "$1" || fail "expected '$1' in:
$out"; }
expect 'frames=4'
expect 'gap_p50_us=8350'
expect 'composite_p50_us=4000'
expect 'composite_p90_us=9000'
expect 'latch_p50_us=4200'
expect 'over_budget_pct=33.3'
expect 'composite_over_budget_pct=25.0'

# 60 Hz budget: the 16600 us gap is no longer a miss
out="$(printf '%s\n' "$tl" | FLMH_PANEL_HZ=60 bash ../platform/tools/smooth.sh tl-summary)"
expect 'over_budget_pct=0.0'

# empty timeline must not crash
out="$(printf '' | bash ../platform/tools/smooth.sh tl-summary)"
expect 'frames=0'

bash ../platform/tools/smooth.sh --help | grep -q 'smooth.sh display <points-w>' || fail "usage text missing display"
bash ../platform/tools/smooth.sh bogus >/dev/null 2>&1 && fail "unknown command must exit non-zero"
echo "PASS: smooth.sh timeline parsing"
