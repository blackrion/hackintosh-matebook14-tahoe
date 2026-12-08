#!/bin/bash
# Non-destructive regression tests for macos/perf-kpi.sh telemetry parsing (Issue #8).
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"

scratch="$(mktemp -d ./.perf-kpi-test.XXXXXX)"
trap 'rm -rf "$scratch"' EXIT

fail() { echo "FAIL: $*" >&2; exit 1; }

# Seed inputs and run all 4 independent --parse cases in parallel
cat > "$scratch/no-irq.txt" <<'EOF'
package power (CPUs+GT+SA): 4.20W
Package 0 C-state residency: 62.5%
GPU Active: 3.1%
Avg Num of Cores Active: 1.2
EOF

cat > "$scratch/only-i2c1.txt" <<'EOF'
CPU 0:
Vector 0x55(I2C1): 12.00 interrupts/sec
Vector 0xdd(IPI): 150.00 interrupts/sec
Vector 0xde(TMR): 90.00 interrupts/sec
CPU 1:
Vector 0xdd(IPI): 40.00 interrupts/sec
EOF

cat > "$scratch/explicit-zero.txt" <<'EOF'
CPU 0:
Vector 0x49(I2C0): 0.00 interrupts/sec
Vector 0xdd(IPI): 100.00 interrupts/sec
Vector 0xde(TMR): 50.00 interrupts/sec
EOF

PIDS=()

# 1. Absent interrupt section -> I2C0 / IPI / TMR must report n/a, NOT 0
(
  out1="$(bash ./perf-kpi.sh --parse "$scratch/no-irq.txt" 10 no-irq 10 10 100 100 5 0 2.0 1.0 1200 1 1200 "'AC Power'" "repo=abc1234 nvmtl=deadbeef")"
  printf '%s\n' "$out1" | grep -Eq 'I2C0 trackpad IRQ/s[[:space:]]+n/a[[:space:]]' || fail "case1 I2C0 not n/a:\n$out1"
  printf '%s\n' "$out1" | grep -Eq 'IPI/s total \(E-cores\)[[:space:]]+n/a \(n/a\)[[:space:]]' || fail "case1 IPI not n/a:\n$out1"
  printf '%s\n' "$out1" | grep -Eq 'Timer IRQ/s total[[:space:]]+n/a[[:space:]]' || fail "case1 TMR not n/a:\n$out1"
  printf '%s\n' "$out1" | grep -Fq 'repo=abc1234 nvmtl=deadbeef' || fail "case1 missing component meta"
) & PIDS+=($!)

# 2. Interrupt section with ONLY I2C1 (I2C0 absent) -> I2C0 must be n/a, IPI/TMR parsed
(
  out2="$(bash ./perf-kpi.sh --parse "$scratch/only-i2c1.txt" 10 only-i2c1 0 0 10 10 0 0 1.0 1.0 1200 1 800 "'Battery Power'" "repo=abc1234")"
  printf '%s\n' "$out2" | grep -Eq 'I2C0 trackpad IRQ/s[[:space:]]+n/a[[:space:]]' || fail "case2 I2C0 should be n/a when only I2C1 present:\n$out2"
  printf '%s\n' "$out2" | grep -Eq 'IPI/s total \(E-cores\)[[:space:]]+190 \(40\)[[:space:]]' || fail "case2 IPI mismatch:\n$out2"
  printf '%s\n' "$out2" | grep -Eq 'Timer IRQ/s total[[:space:]]+90[[:space:]]' || fail "case2 TMR mismatch:\n$out2"
) & PIDS+=($!)

# 3. Explicit zero I2C0 reading -> must report 0 (distinguished from absent n/a)
(
  out3="$(bash ./perf-kpi.sh --parse "$scratch/explicit-zero.txt" 10 zero 5 5 100 160 10 2 3.0 1.5 1200 1 1500 "'AC Power'" "repo=abc1234")"
  printf '%s\n' "$out3" | grep -Eq 'I2C0 trackpad IRQ/s[[:space:]]+0[[:space:]]' || fail "case3 explicit 0 I2C0 not reported as 0:\n$out3"
  printf '%s\n' "$out3" | grep -Eq 'xeflip flips/s \(polled avg\)[[:space:]]+6\.0[[:space:]]' || fail "case3 fps mismatch:\n$out3"
) & PIDS+=($!)

# 4. Counter reset (f1 < f0, m1 < m0) -> must report n/a (reset), NOT negative rate
(
  out4="$(bash ./perf-kpi.sh --parse "$scratch/explicit-zero.txt" 10 reset 50 10 200 50 0 0 1.0 1.0 1200 1 n/a "'AC Power'" "repo=abc1234")"
  printf '%s\n' "$out4" | grep -Fq 'n/a (reset)' || fail "case4 reset counter not flagged:\n$out4"
  ! printf '%s\n' "$out4" | grep -Eq 'xeflip flips/s.*\-[0-9]' || fail "case4 emitted negative fps:\n$out4"
) & PIDS+=($!)

# 5. KMS stack telemetry + Wired RAM + SleepDisabled=0 warning + gt_act display
(
  out5="$(bash ./perf-kpi.sh --parse "$scratch/explicit-zero.txt" 10 kms-ok 0 2 1000 1600 12 0 18.5 4.2 800 1 6420 "'AC Power'" "repo=abc1234 xemtl=112233445566" "pipe0=1000 pipe1=1600 late0=100 late1=220 boosts0=50 boosts1=65 mark_us=6420 ccs=580 to=1 wired_gib=5.42 sleep_dis=0 gt_act=1850")"
  printf '%s\n' "$out5" | grep -Eq 'gt_min / gt_act / xeflip[[:space:]]+800 / 1850 / 1' || fail "case5 gt_min/gt_act/xeflip mismatch:\n$out5"
  printf '%s\n' "$out5" | grep -Eq 'KMS late frames \(window\)[[:space:]]+120/600 \(20\.0 %\)' || fail "case5 KMS late mismatch:\n$out5"
  printf '%s\n' "$out5" | grep -Eq 'KMS GT boosts/s / mark_us[[:space:]]+1\.5/s / 6420 us' || fail "case5 KMS boosts/mark mismatch:\n$out5"
  printf '%s\n' "$out5" | grep -Eq 'KMS CCS frames / GPU to[[:space:]]+580 / 1' || fail "case5 KMS CCS/timeout mismatch:\n$out5"
  printf '%s\n' "$out5" | grep -Eq 'Kernel Wired RAM[[:space:]]+5\.42 GiB' || fail "case5 Wired RAM mismatch:\n$out5"
  printf '%s\n' "$out5" | grep -Eq 'SleepDisabled policy[[:space:]]+\[WARN\] 0 != 1' || fail "case5 SleepDisabled warning missing:\n$out5"
) & PIDS+=($!)

# 6. KMS graceful degradation when counters are n/a or reset, and SleepDisabled=1 OK
(
  out6="$(bash ./perf-kpi.sh --parse "$scratch/explicit-zero.txt" 10 kms-na 0 0 100 100 0 0 2.0 1.0 800 1 n/a "'AC Power'" "repo=abc1234" "pipe0=200 pipe1=100 late0=n/a late1=n/a boosts0=10 boosts1=5 mark_us=n/a ccs=n/a to=n/a wired_gib=n/a sleep_dis=1")"
  printf '%s\n' "$out6" | grep -Eq 'gt_min / gt_act / xeflip[[:space:]]+800 / n/a / 1' || fail "case6 gt_act n/a fallback mismatch:\n$out6"
  printf '%s\n' "$out6" | grep -Eq 'KMS late frames \(window\)[[:space:]]+n/a' || fail "case6 KMS late n/a mismatch:\n$out6"
  printf '%s\n' "$out6" | grep -Eq 'KMS GT boosts/s / mark_us[[:space:]]+n/a \(reset\)/s / n/a' || fail "case6 KMS boost reset mismatch:\n$out6"
  printf '%s\n' "$out6" | grep -Eq 'SleepDisabled policy[[:space:]]+1 \(OK\)' || fail "case6 SleepDisabled=1 OK missing:\n$out6"
) & PIDS+=($!)

rc=0
for pid in "${PIDS[@]}"; do wait "$pid" || rc=1; done
[ "$rc" -eq 0 ] || exit 1
echo "PASS: perf-kpi.sh missing-vs-zero, counter-reset & KMS telemetry tests (6 scenarios)"
