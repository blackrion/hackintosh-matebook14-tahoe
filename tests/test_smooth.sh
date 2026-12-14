#!/bin/bash
# Offline regression tests for platform/tools/smooth.sh (no real display, window, or sysctl needed).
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
expect_has() { grep -Fq -- "$1" <<< "$out" || fail "expected substring '$1' in:
$out"; }
expect_not() { if grep -Eiq -- "$1" <<< "$out"; then fail "unexpected match '$1' in:
$out"; fi; }

expect 'frames=4'
expect 'gap_valid=3'
expect 'gap_p50_us=8350'
expect 'gap_p95_us=16600'
expect 'composite_valid=4'
expect 'composite_p50_us=4000'
expect 'composite_p90_us=9000'
expect 'composite_p95_us=9000'
expect 'latch_valid=4'
expect 'latch_p50_us=4200'
expect 'latch_p95_us=4300'
expect 'over_budget_pct=33.3'
expect 'composite_over_budget_pct=25.0'

# 60 Hz budget: the 16600 us gap is no longer a miss
out="$(printf '%s\n' "$tl" | FLMH_PANEL_HZ=60 bash ../platform/tools/smooth.sh tl-summary)"
expect 'over_budget_pct=0.0'

# empty timeline must not crash and reports zero valid samples
out="$(printf '' | bash ../platform/tools/smooth.sh tl-summary)"
expect 'frames=0'
expect 'gap_valid=0'
expect 'composite_valid=0'
expect 'latch_valid=0'
expect 'gap_p50_us=-1'
expect 'composite_p95_us=-1'
expect 'over_budget_pct=-1.0'
expect 'composite_over_budget_pct=-1.0'
expect 'latch_interval_p95_us=n/a'
expect 'latch_pairs=0'
expect 'turn_p50_us=n/a'
expect 'latch_over_50ms=0'

# Per-column invalid filtering (-1, negative, n/a), consistent numerator/denominator, real long frame kept, junk skipped
tl_mixed='frames 4 (us)   gap  queued->pop  pop->mark  mark->arm  arm->latch  latch->sig  sig->next  sid e ok
    -1        6         -1          3       4000          3         20    38 0 1
  8300        5       9000          2         -5          3         20    44 0 1
2000000       5        n/a          2       4200          3         20    38 0 1
  8350        5       3000          2       4300          3         20    44 0 1
too short line
--1 foo bar baz a b c d e f'
out="$(printf '%s\n' "$tl_mixed" | FLMH_PANEL_HZ=120 bash ../platform/tools/smooth.sh tl-summary)"
expect 'frames=4'
expect 'gap_valid=3'
expect 'gap_p50_us=8350'
expect 'gap_p95_us=2000000'
expect 'over_budget_pct=33.3'
expect 'composite_valid=2'
expect 'composite_p50_us=9000'
expect 'composite_p95_us=9000'
expect 'composite_over_budget_pct=50.0'
expect 'latch_valid=3'
expect 'latch_p50_us=4200'

# Column with all -1 values must report -1.0% instead of 0.0%
tl_no_comp='frames 2 (us)   gap  queued->pop  pop->mark  mark->arm  arm->latch  latch->sig  sig->next  sid e ok
  8300        5         -1          2       4100          3         20    38 0 1
  8350        5         -1          2       4200          3         20    44 0 1'
out="$(printf '%s\n' "$tl_no_comp" | FLMH_PANEL_HZ=120 bash ../platform/tools/smooth.sh tl-summary)"
expect 'frames=2'
expect 'gap_valid=2'
expect 'composite_valid=0'
expect 'composite_p50_us=-1'
expect 'composite_p95_us=-1'
expect 'composite_over_budget_pct=-1.0'

# 20 frames distinguish p90 from p95 under existing index convention
tl_20="$(python3 -I -c '
for i in range(1, 21):
    print("%d 5 %d 2 %d 3 20 38 0 1" % (i * 1000, i * 500, i * 100))
')"
out="$(printf '%s\n' "$tl_20" | FLMH_PANEL_HZ=120 bash ../platform/tools/smooth.sh tl-summary)"
expect 'frames=20'
expect 'gap_valid=20'
expect 'gap_p50_us=11000'
expect 'gap_p90_us=19000'
expect 'gap_p95_us=20000'
expect 'composite_p90_us=9500'
expect 'composite_p95_us=10000'

# Bad rows must insert an invalid placeholder so adjacent valid rows are never cross-paired
tl_bad_short='frames 2 (us)   gap  queued->pop  pop->mark  mark->arm  arm->latch  latch->sig  sig->next  sid e ok
  8333        5       3000          2       4000          3         20    38 0 1
too short line
  8333        5       3000          2       4000          3         20    44 0 1'
out="$(printf '%s\n' "$tl_bad_short" | FLMH_PANEL_HZ=120 bash ../platform/tools/smooth.sh tl-summary)"
expect 'frames=2'
expect 'gap_valid=2'
expect 'latch_pairs=0'
expect 'latch_interval_p95_us=n/a'
expect 'turn_p50_us=n/a'
expect 'latch_over_50ms=0'

tl_bad_na='frames 3 (us)   gap  queued->pop  pop->mark  mark->arm  arm->latch  latch->sig  sig->next  sid e ok
  8333        5       3000          2       4000          3         20    38 0 1
  8333        5        n/a          2       4000          3         20    44 0 1
  8333        5       3000          2       4000          3         20    38 0 1'
out="$(printf '%s\n' "$tl_bad_na" | FLMH_PANEL_HZ=120 bash ../platform/tools/smooth.sh tl-summary)"
expect 'frames=3'
expect 'gap_valid=3'
expect 'composite_valid=2'
expect 'latch_valid=3'
expect 'latch_pairs=0'
expect 'latch_interval_p95_us=n/a'
expect 'turn_p50_us=n/a'
expect 'latch_over_50ms=0'

# Adjacent valid pair: negative turn indicates overlap; latch_interval_p95_us stays distinct from arm->latch latch_p95_us
tl_overlap='frames 2 (us)   gap  queued->pop  pop->mark  mark->arm  arm->latch  latch->sig  sig->next  sid e ok
  8333        5       3000          2       6000          3         20    38 0 1
  8010        5       3000          2       6000          3         20    44 0 1'
out="$(printf '%s\n' "$tl_overlap" | FLMH_PANEL_HZ=120 bash ../platform/tools/smooth.sh tl-summary)"
expect 'latch_p95_us=6000'
expect 'latch_interval_p95_us=8010'
expect 'latch_pairs=1'
expect 'turn_p50_us=-1000'
expect 'latch_over_50ms=0'

# Adjacent valid pair exceeding 50 ms latch interval
tl_over50='frames 2 (us)   gap  queued->pop  pop->mark  mark->arm  arm->latch  latch->sig  sig->next  sid e ok
  8333        5       3000          2       4000          3         20    38 0 1
 60000        5       3000          2       4000          3         20    44 0 1'
out="$(printf '%s\n' "$tl_over50" | FLMH_PANEL_HZ=120 bash ../platform/tools/smooth.sh tl-summary)"
expect 'latch_interval_p95_us=60000'
expect 'latch_pairs=1'
expect 'turn_p50_us=52990'
expect 'latch_over_50ms=1'

# Invalid FLMH_PANEL_HZ must fail cleanly
for bad_hz in 0 -120 abc; do
  if printf '%s\n' "$tl" | FLMH_PANEL_HZ="$bad_hz" bash ../platform/tools/smooth.sh tl-summary >/dev/null 2>&1; then
    fail "invalid FLMH_PANEL_HZ='$bad_hz' must exit non-zero"
  fi
done

bash ../platform/tools/smooth.sh --help | grep -q 'smooth.sh display <points-w>' || fail "usage text missing display"
bash ../platform/tools/smooth.sh bogus >/dev/null 2>&1 && fail "unknown command must exit non-zero"

# Offline stubs for rate_per_s, report, and bench (never opens windows, never compiles, never switches display mode)
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
STUB_BIN="$TMP/bin"
STUB_DIR="$TMP/state"
STUB_CACHE="$TMP/cache"
mkdir -p "$STUB_BIN" "$STUB_DIR" "$STUB_CACHE"

cat > "$STUB_BIN/sleep" <<'EOF'
#!/bin/bash
exit 0
EOF
cat > "$STUB_BIN/defaults" <<'EOF'
#!/bin/bash
printf '%s\n' "${STUB_REDUCE_TRANSPARENCY:-0}"
EOF
cat > "$STUB_BIN/swiftc" <<'EOF'
#!/bin/bash
echo "ERROR: stub swiftc must not be invoked" >&2
exit 1
EOF
cat > "$STUB_BIN/clang" <<'EOF'
#!/bin/bash
echo "ERROR: stub clang must not be invoked" >&2
exit 1
EOF
cat > "$STUB_BIN/sysctl" <<'EOF'
#!/bin/bash
set -euo pipefail
if [ "${1:-}" = "-n" ]; then shift; fi
key="${1:-}"
case "$key" in
  debug.nvaccel_iop_xe_tl)
    if [ -f "${STUB_DIR}/tl" ]; then cat "${STUB_DIR}/tl"; fi
    ;;
  *)
    seq="${STUB_DIR}/seq.${key}"
    if [ -f "$seq" ]; then
      line="$(sed -n '1p' "$seq")"
      sed '1d' "$seq" > "${seq}.tmp"
      mv "${seq}.tmp" "$seq"
      printf '%s\n' "$line"
    elif [ -f "${STUB_DIR}/val.${key}" ]; then
      cat "${STUB_DIR}/val.${key}"
    fi
    ;;
esac
EOF
cat > "$STUB_CACHE/flmh-display" <<'EOF'
#!/bin/bash
set -euo pipefail
if [ "$#" -gt 0 ]; then
  echo "ERROR: display mode switch forbidden in offline test" >&2
  exit 99
fi
printf 'current 1536x1024 pixels 3072x2048 @120\nhidpi 1440x960 pixels 2880x1920\n'
EOF
: > "$TMP/genie-fps.m"
cat > "$STUB_CACHE/genie-fps" <<'EOF'
#!/bin/bash
set -euo pipefail
if [ "${2:-0}" = "0" ]; then
  case "${STUB_STEADY_MODE:-ok}" in
    ok)       printf 'steady 120.0 fps\ngpu clock 2200 MHz\n' ;;
    gpu_only) printf 'gpu clock 2200 MHz\n' ;;
    invalid)  printf 'steady n/a\ngpu clock 2200 MHz\n' ;;
    empty)    ;;
  esac
  exit "${STUB_STEADY_RC:-0}"
else
  case "${STUB_GENIE_MODE:-ok}" in
    ok)       printf 'genie  98.0 fps\n' ;;
    gpu_only) printf 'gpu clock 2200 MHz\n' ;;
    invalid)  printf 'genie n/a\n' ;;
    empty)    ;;
  esac
  exit "${STUB_GENIE_RC:-0}"
fi
EOF
chmod +x "$STUB_BIN/sleep" "$STUB_BIN/defaults" "$STUB_BIN/swiftc" "$STUB_BIN/clang" "$STUB_BIN/sysctl" \
  "$STUB_CACHE/flmh-display" "$STUB_CACHE/genie-fps"

# rate_per_s boundary & invalid input coverage
check_rate() {
  local want="$1" secs="$2" seq_data="$3"
  rm -f "$STUB_DIR/seq.debug.test_counter"
  if [ -n "$seq_data" ]; then
    printf '%b' "$seq_data" > "$STUB_DIR/seq.debug.test_counter"
  fi
  local got
  got="$(
    PATH="$STUB_BIN:$PATH" STUB_DIR="$STUB_DIR" bash -c '
      source ../platform/tools/smooth.sh
      rate_per_s debug.test_counter "$1"
    ' _ "$secs"
  )"
  [ "$got" = "$want" ] || fail "rate_per_s(secs='$secs') expected '$want', got '$got'"
}

check_rate '5'   '02'  '08\n018\n'
check_rate '0'   '2'   '100\n100\n'
check_rate 'n/a' '2'   '\n100\n'
check_rate 'n/a' '2'   '100\n\n'
check_rate 'n/a' '2'   ''
check_rate 'n/a' '2'   'abc\n100\n'
check_rate 'n/a' '2'   '100\n-5\n'
check_rate 'n/a' '2'   '200\n150\n'
check_rate 'n/a' '0'   '100\n200\n'
check_rate 'n/a' '00'  '100\n200\n'
check_rate 'n/a' '-2'  '100\n200\n'
check_rate 'n/a' 'abc' '100\n200\n'
check_rate 'n/a' ''    '100\n200\n'
got="$(PATH="$STUB_BIN:$PATH" bash -c 'source ../platform/tools/smooth.sh; rate_per_s')"
[ "$got" = "n/a" ] || fail "rate_per_s() with no args expected 'n/a', got '$got'"

# report: all-invalid samples must never claim timing is within/inside budget
cat > "$STUB_DIR/tl" <<'EOF'
frames 2 (us)   gap  queued->pop  pop->mark  mark->arm  arm->latch  latch->sig  sig->next  sid e ok
    -1        6         -1          3         -1          3         20    38 0 1
    -1        5         -1          2         -1          3         20    44 0 1
EOF
printf '100\n100\n100\n' > "$STUB_DIR/seq.debug.xegfxaccel_iop_xe_flips"
printf '0\n' > "$STUB_DIR/val.debug.xegfxaccel_iop_xe_late"
printf '400 MHz\n' > "$STUB_DIR/val.debug.xegfx_gt"
out="$(PATH="$STUB_BIN:$PATH" STUB_DIR="$STUB_DIR" FLMH_SMOOTH_CACHE="$STUB_CACHE" FLMH_PANEL_HZ=120 \
  bash ../platform/tools/smooth.sh report)"
expect_has 'n/a (n=0/2; host/queue span, not GPU time)'
expect_has 'enqueue flip gap, not panel drops'
expect_has 'arm->latch wait, not latch interval'
expect_has 'n/a (pairs=0, >50ms=0; driver latch est., not panel frame)'
expect_has 'n/a (negative = overlap; pairs=0)'
expect_has 'timing budget status unavailable'
expect_has 'frame pacing status unavailable'
expect_not '(inside|within) budget'

# report: mixed/idle snapshot distinguishes idle gaps from panel drops and pop->mark from GPU time
cat > "$STUB_DIR/tl" <<'EOF'
frames 3 (us)   gap  queued->pop  pop->mark  mark->arm  arm->latch  latch->sig  sig->next  sid e ok
    -1        6       2000          3       4000          3         20    38 0 1
  8300        5       2100          2       4100          3         20    44 0 1
200000        5       2200          2       4200          3         20    38 0 1
EOF
printf '1000\n1020\n1020\n' > "$STUB_DIR/seq.debug.xegfxaccel_iop_xe_flips"
out="$(PATH="$STUB_BIN:$PATH" STUB_DIR="$STUB_DIR" FLMH_SMOOTH_CACHE="$STUB_CACHE" FLMH_PANEL_HZ=120 \
  bash ../platform/tools/smooth.sh report)"
expect_has 'mixed/idle desktop'
expect_has 'flip gap, not panel drops'
expect_has 'host/queue span, not GPU time'
expect_has '200000 us p95'
expect_has 'n=2/3'
expect_has 'enqueue interval (gap)'
expect_has 'vblank wait (arm->latch)'
expect_has 'latch interval (est.)'
expect_has '>50ms=1; driver latch est., not panel frame'
expect_has 'current 1536x1024 pixels 3072x2048 @120'

# report: negative turn is labeled as overlap and driver latch estimate stays distinct from panel frames
printf '%s\n' "$tl_overlap" > "$STUB_DIR/tl"
printf '1000\n1240\n1240\n' > "$STUB_DIR/seq.debug.xegfxaccel_iop_xe_flips"
out="$(PATH="$STUB_BIN:$PATH" STUB_DIR="$STUB_DIR" FLMH_SMOOTH_CACHE="$STUB_CACHE" FLMH_PANEL_HZ=120 \
  bash ../platform/tools/smooth.sh report)"
expect_has '8010 us p95 (1 pairs, >50ms=0; driver latch est., not panel frame)'
expect_has '-1000 us p50 (overlap: next enqueue before prev sig; pairs=1)'

# report: low p50 but over-budget p95 must not claim within budget
python3 -I -c '
print("frames 20 (us) gap queued->pop pop->mark mark->arm arm->latch latch->sig sig->next sid e ok")
for i in range(1, 20):
    print("8333 5 2000 2 4000 3 20 38 0 1")
print("8333 5 12000 2 4000 3 20 38 0 1")
' > "$STUB_DIR/tl"
printf '1000\n1240\n1240\n' > "$STUB_DIR/seq.debug.xegfxaccel_iop_xe_flips"
out="$(PATH="$STUB_BIN:$PATH" STUB_DIR="$STUB_DIR" FLMH_SMOOTH_CACHE="$STUB_CACHE" FLMH_PANEL_HZ=120 \
  bash ../platform/tools/smooth.sh report)"
expect_has 'active live desktop'
expect_has 'p50 is low, but p95 (12000 us) exceeds frame budget'
expect_not '(inside|within) budget'

# bench: continuous animation mode with stub genie-fps + invalid seconds rejection
out="$(PATH="$STUB_BIN:$PATH" STUB_DIR="$STUB_DIR" FLMH_SMOOTH_CACHE="$STUB_CACHE" \
  FLMH_GENIE_SRC="$TMP/genie-fps.m" FLMH_PANEL_HZ=120 bash ../platform/tools/smooth.sh bench 2)"
expect_has 'Continuous animation benchmark'
expect_has 'steady 120.0 fps'
expect_has 'genie  98.0 fps'
expect_has 'composite_p95_us=12000'
expect_has 'gap_valid=20'
expect_has 'latch_pairs=19'
expect_has 'turn_p50_us=2323'
expect_has 'latch_over_50ms=0'
grep -Eq '^latch_interval_p95_us=[0-9]+$' <<< "$out" || fail "expected numeric latch_interval_p95_us in:
$out"
expect_has 'driver latch est.'
expect_has 'not GPU time'

for bad_secs in 0 abc -1; do
  if PATH="$STUB_BIN:$PATH" STUB_DIR="$STUB_DIR" FLMH_SMOOTH_CACHE="$STUB_CACHE" \
     FLMH_GENIE_SRC="$TMP/genie-fps.m" bash ../platform/tools/smooth.sh bench "$bad_secs" >/dev/null 2>&1; then
    fail "bench '$bad_secs' must exit non-zero"
  fi
done

# bench: non-zero stub exit even with valid text, gpu-clock-only, invalid, or empty output must fail
expect_bench_fail() {
  local label="$1" steady_mode="$2" steady_rc="$3" genie_mode="$4" genie_rc="$5"
  if PATH="$STUB_BIN:$PATH" STUB_DIR="$STUB_DIR" FLMH_SMOOTH_CACHE="$STUB_CACHE" \
     FLMH_GENIE_SRC="$TMP/genie-fps.m" FLMH_PANEL_HZ=120 \
     STUB_STEADY_MODE="$steady_mode" STUB_STEADY_RC="$steady_rc" \
     STUB_GENIE_MODE="$genie_mode" STUB_GENIE_RC="$genie_rc" \
     bash ../platform/tools/smooth.sh bench 2 >/dev/null 2>&1; then
    fail "bench ($label) must exit non-zero"
  fi
}

expect_bench_fail 'steady non-zero with valid text' ok       1 ok       0
expect_bench_fail 'genie non-zero with valid text'  ok       0 ok       1
expect_bench_fail 'steady gpu clock only'           gpu_only 0 ok       0
expect_bench_fail 'steady invalid line'             invalid  0 ok       0
expect_bench_fail 'steady empty output'             empty    0 ok       0
expect_bench_fail 'genie gpu clock only'            ok       0 gpu_only 0
expect_bench_fail 'genie invalid line'              ok       0 invalid  0
expect_bench_fail 'genie empty output'              ok       0 empty    0

# Regression: non-positive latch interval yields latch_pairs=0 while preserving negative turn and turn_pairs=1
tl_nonpos_latch='frames 2 (us)   gap  queued->pop  pop->mark  mark->arm  arm->latch  latch->sig  sig->next  sid e ok
  8333        5       3000          2       6000          3         20    38 0 1
  2000        5       1000          2       1000          3         20    44 0 1'
out="$(printf '%s\n' "$tl_nonpos_latch" | FLMH_PANEL_HZ=120 bash ../platform/tools/smooth.sh tl-summary)"
expect 'latch_interval_p95_us=n/a'
expect 'latch_pairs=0'
expect 'turn_pairs=1'
expect 'turn_p50_us=-7010'
expect 'latch_over_50ms=0'

printf '%s\n' "$tl_nonpos_latch" > "$STUB_DIR/tl"
printf '1000\n1240\n1240\n' > "$STUB_DIR/seq.debug.xegfxaccel_iop_xe_flips"
out="$(PATH="$STUB_BIN:$PATH" STUB_DIR="$STUB_DIR" FLMH_SMOOTH_CACHE="$STUB_CACHE" FLMH_PANEL_HZ=120 \
  bash ../platform/tools/smooth.sh report)"
expect_has 'n/a (pairs=0, >50ms=0; driver latch est., not panel frame)'
expect_has '-7010 us p50 (overlap: next enqueue before prev sig; pairs=1)'

out="$(PATH="$STUB_BIN:$PATH" STUB_DIR="$STUB_DIR" FLMH_SMOOTH_CACHE="$STUB_CACHE" \
  FLMH_GENIE_SRC="$TMP/genie-fps.m" FLMH_PANEL_HZ=120 bash ../platform/tools/smooth.sh bench 2)"
expect 'latch_interval_p95_us=n/a'
expect 'latch_pairs=0'
expect 'turn_pairs=1'
expect 'turn_p50_us=-7010'

echo "PASS: smooth.sh timeline parsing, rate_per_s, and offline report/bench"
