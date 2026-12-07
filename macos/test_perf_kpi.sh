#!/bin/bash
# Non-destructive regression tests for macos/perf-kpi.sh telemetry parsing (Issue #8).
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"

scratch="$(mktemp -d ./.perf-kpi-test.XXXXXX)"
trap 'rm -rf "$scratch"' EXIT

fail() { echo "FAIL: $*" >&2; exit 1; }

# 1. Absent interrupt section -> I2C0 / IPI / TMR must report n/a, NOT 0
cat > "$scratch/no-irq.txt" <<'EOF'
package power (CPUs+GT+SA): 4.20W
Package 0 C-state residency: 62.5%
GPU Active: 3.1%
Avg Num of Cores Active: 1.2
EOF
out1="$(bash ./perf-kpi.sh --parse "$scratch/no-irq.txt" 10 no-irq 10 10 100 100 5 0 2.0 1.0 1200 1 1200 "'AC Power'" "repo=abc1234 nvmtl=deadbeef")"
printf '%s\n' "$out1" | grep -Eq 'I2C0 trackpad IRQ/s[[:space:]]+n/a[[:space:]]' || fail "case1 I2C0 not n/a:\n$out1"
printf '%s\n' "$out1" | grep -Eq 'IPI/s total \(E-cores\)[[:space:]]+n/a \(n/a\)[[:space:]]' || fail "case1 IPI not n/a:\n$out1"
printf '%s\n' "$out1" | grep -Eq 'Timer IRQ/s total[[:space:]]+n/a[[:space:]]' || fail "case1 TMR not n/a:\n$out1"
printf '%s\n' "$out1" | grep -Fq 'repo=abc1234 nvmtl=deadbeef' || fail "case1 missing component meta"

# 2. Interrupt section with ONLY I2C1 (I2C0 absent) -> I2C0 must be n/a, IPI/TMR parsed
cat > "$scratch/only-i2c1.txt" <<'EOF'
CPU 0:
Vector 0x55(I2C1): 12.00 interrupts/sec
Vector 0xdd(IPI): 150.00 interrupts/sec
Vector 0xde(TMR): 90.00 interrupts/sec
CPU 1:
Vector 0xdd(IPI): 40.00 interrupts/sec
EOF
out2="$(bash ./perf-kpi.sh --parse "$scratch/only-i2c1.txt" 10 only-i2c1 0 0 10 10 0 0 1.0 1.0 1200 1 800 "'Battery Power'" "repo=abc1234")"
printf '%s\n' "$out2" | grep -Eq 'I2C0 trackpad IRQ/s[[:space:]]+n/a[[:space:]]' || fail "case2 I2C0 should be n/a when only I2C1 present:\n$out2"
printf '%s\n' "$out2" | grep -Eq 'IPI/s total \(E-cores\)[[:space:]]+190 \(40\)[[:space:]]' || fail "case2 IPI mismatch:\n$out2"
printf '%s\n' "$out2" | grep -Eq 'Timer IRQ/s total[[:space:]]+90[[:space:]]' || fail "case2 TMR mismatch:\n$out2"

# 3. Explicit zero I2C0 reading -> must report 0 (distinguished from absent n/a)
cat > "$scratch/explicit-zero.txt" <<'EOF'
CPU 0:
Vector 0x49(I2C0): 0.00 interrupts/sec
Vector 0xdd(IPI): 100.00 interrupts/sec
Vector 0xde(TMR): 50.00 interrupts/sec
EOF
out3="$(bash ./perf-kpi.sh --parse "$scratch/explicit-zero.txt" 10 zero 5 5 100 160 10 2 3.0 1.5 1200 1 1500 "'AC Power'" "repo=abc1234")"
printf '%s\n' "$out3" | grep -Eq 'I2C0 trackpad IRQ/s[[:space:]]+0[[:space:]]' || fail "case3 explicit 0 I2C0 not reported as 0:\n$out3"
printf '%s\n' "$out3" | grep -Eq 'xeflip flips/s \(polled avg\)[[:space:]]+6\.0[[:space:]]' || fail "case3 fps mismatch:\n$out3"

# 4. Counter reset (f1 < f0, m1 < m0) -> must report n/a (reset), NOT negative rate
out4="$(bash ./perf-kpi.sh --parse "$scratch/explicit-zero.txt" 10 reset 50 10 200 50 0 0 1.0 1.0 1200 1 n/a "'AC Power'" "repo=abc1234")"
printf '%s\n' "$out4" | grep -Fq 'n/a (reset)' || fail "case4 reset counter not flagged:\n$out4"
! printf '%s\n' "$out4" | grep -Eq 'xeflip flips/s.*\-[0-9]' || fail "case4 emitted negative fps:\n$out4"

echo "PASS: perf-kpi.sh missing-vs-zero & counter-reset telemetry tests (4 scenarios)"
