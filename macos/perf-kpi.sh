#!/bin/bash
# perf-kpi.sh [seconds] [label] -- Read-only "real Mac experience" KPI snapshot for HUAWEI MateBook 14 2024 (FLMH-XX-PCB).
# Measures what actually decides smoothness / battery / heat on this machine, so every tuning step can be A/B'd
# with numbers instead of guesses. Changes NOTHING on the system.
#
#   sudo bash macos/perf-kpi.sh            # 10 s sample, prints a KPI table
#   sudo bash macos/perf-kpi.sh 20 gtmin0  # 20 s sample, label stored in the report
#
# Reports land in ~/Library/Logs/flmh-kpi/<timestamp>-<label>.txt (raw powermetrics kept next to it).
set -uo pipefail
export LC_ALL=C
[ "$(id -u)" -eq 0 ] || { echo "Run with sudo: sudo bash $0 [seconds] [label]" >&2; exit 2; }

SECS="${1:-10}"
LABEL="${2:-snapshot}"
case "$SECS" in ''|*[!0-9]*) echo "seconds must be an integer" >&2; exit 2 ;; esac
[ "$SECS" -ge 3 ] || SECS=3
case "$LABEL" in ''|*[!A-Za-z0-9._-]*|*..*) echo "label must match [A-Za-z0-9._-]+ without '..'" >&2; exit 2 ;; esac

U="${SUDO_USER:-$(stat -f %Su /dev/console)}"
H="$(dscl . -read "/Users/$U" NFSHomeDirectory 2>/dev/null | sed 's/^NFSHomeDirectory:[[:space:]]*//')"
OUT="${H:-/tmp}/Library/Logs/flmh-kpi"
mkdir -p "$OUT"
if [ -n "${SUDO_USER:-}" ]; then chown "$SUDO_USER" "$OUT" 2>/dev/null || true; fi
TS="$(date +%Y%m%d-%H%M%S)"
RAW="$OUT/$TS-$LABEL.powermetrics.txt"
REP="$OUT/$TS-$LABEL.txt"

sc() { sysctl -n "$1" 2>/dev/null || echo "n/a"; }

miss0="$(sc debug.xegfx_mem | sed -nE 's/.*misses ([0-9]+).*/\1/p')"
flips0="$(sc debug.nvaccel_xeflip_flips)"
klog_start="$(date '+%Y-%m-%d %H:%M:%S')"

# One powermetrics run of SECS seconds (single sample = the average over the window).
powermetrics -n 1 -i "$((SECS * 1000))" --samplers cpu_power,gpu_power,interrupts,thermal > "$RAW" 2>&1 || { echo "ERROR: powermetrics failed" >&2; exit 1; }

miss1="$(sc debug.xegfx_mem | sed -nE 's/.*misses ([0-9]+).*/\1/p')"
flips1="$(sc debug.nvaccel_xeflip_flips)"
klines="$(/usr/bin/log show --start "$klog_start" --predicate 'process == "kernel"' 2>/dev/null | grep -c 'kernel:' || true)"
kwifi="$(/usr/bin/log show --start "$klog_start" --predicate 'process == "kernel"' 2>/dev/null | grep -c 'corecapture' || true)"
ws_cpu="$(ps -Ao pcpu,comm | awk '/WindowServer$/{print $1; exit}')"
kt_cpu="$(top -l 2 -s 1 -pid 0 -stats pid,cpu 2>/dev/null | tail -1 | awk '{print $2}')"   # ps cannot see pid 0

python3 - "$RAW" "$SECS" "$LABEL" "${miss0:-n/a}" "${miss1:-n/a}" "$flips0" "$flips1" "$klines" "$kwifi" \
  "${ws_cpu:-n/a}" "${kt_cpu:-n/a}" "$(sc debug.xegfx_gt_min)" "$(sc debug.nvaccel_xeflip)" \
  "$(sc debug.nvaccel_xeflip_flip_us)" "$(pmset -g batt | grep -o "'.*'" | head -1)" > "$REP" <<'PY'
import re, sys
(raw, secs, label, m0, m1, f0, f1, kl, kw, ws, kt, gtmin, xeflip, flipus, src) = sys.argv[1:16]
secs = float(secs)
t = open(raw, errors="replace").read()

def num(pat, default="n/a"):
    m = re.search(pat, t)
    return m.group(1) if m else default

pkg_w = num(r"package power \(CPUs\+GT\+SA\):\s*([\d.]+)W")
pc = num(r"Package 0 C-state residency:\s*([\d.]+)%")
gpu_act = num(r"GPU Active:\s*([\d.]+)%")
cores_avg = num(r"Avg Num of Cores Active:\s*([\d.]+)")
limits = re.findall(r"^(CPU LIMIT [A-Z_/0-9]+|GPU LIMIT [A-Z_/0-9]+)", t, re.M)

# Per-core C6 (12 physical cores: Core 0 = P0 BSP, Core 1..8 = E-cores, Core 9..11 = P1..P3)
# Per-thread freq (16 logical CPUs: CPU0 = P0 BSP, CPU1..8 = E-cores, CPU9..15 = P threads)
cres = {int(k): float(v) for k, v in re.findall(r"Core (\d+) C-state residency:\s*([\d.]+)%", t)}
freq = [float(x) for x in re.findall(r"CPU Average frequency as fraction of nominal: [\d.]+% \(([\d.]+) Mhz\)", t)]
def avg(xs): return sum(xs) / len(xs) if xs else float("nan")
e_cores = list(range(1, 9)); p_cores = [0] + list(range(9, max(cres) + 1 if cres else 12))
e_idx = list(range(1, 9)); p_idx = [0] + list(range(9, 16))
e_c6 = avg([cres[i] for i in e_cores if i in cres]); p_c6 = avg([cres[i] for i in p_cores if i in cres])
e_mhz = avg([freq[i] for i in e_idx if i < len(freq)]); p_mhz = avg([freq[i] for i in p_idx if i < len(freq)])

# Interrupts (per second, already normalised by powermetrics)
def vec(name, cpu=None):
    tot = 0.0
    blocks = re.split(r"^CPU (\d+):", t, flags=re.M)
    for i in range(1, len(blocks) - 1, 2):
        if cpu is not None and int(blocks[i]) != cpu:
            continue
        for v in re.findall(r"Vector 0x[0-9a-f]+\(" + name + r"\):\s*([\d.]+)", blocks[i + 1]):
            tot += float(v)
    return tot
i2c = vec("I2C0"); ipi = vec("IPI"); tmr = vec("TMR"); ipi_e = sum(vec("IPI", c) for c in e_idx)

try: miss_rate = (int(m1) - int(m0)) / secs
except ValueError: miss_rate = float("nan")
try: fps = (int(f1) - int(f0)) / secs
except ValueError: fps = float("nan")
klm = int(kl) * 60.0 / secs if kl.isdigit() else float("nan")
kwm = int(kw) * 60.0 / secs if kw.isdigit() else float("nan")

rows = [
    ("Package power (CPU+GT+SA)", f"{pkg_w} W", "idle desktop < 6 W"),
    ("Package C-state residency", f"{pc} %", "idle > 50 % (PC6+)"),
    ("Perf limit reasons", ", ".join(limits) or "none", "none at idle"),
    ("GPU active", f"{gpu_act} %", "static desktop < 15 %"),
    ("Avg cores active", cores_avg, "idle < 2"),
    ("E-core C6 / avg MHz", f"{e_c6:.1f} % / {e_mhz:.0f}", "C6 high, MHz low at idle"),
    ("P-core C6 / avg MHz", f"{p_c6:.1f} % / {p_mhz:.0f}", "-"),
    ("I2C0 trackpad IRQ/s", f"{i2c:.0f}", "~0 with hands off"),
    ("IPI/s total (E-cores)", f"{ipi:.0f} ({ipi_e:.0f})", "< 2000"),
    ("Timer IRQ/s total", f"{tmr:.0f}", "< 1500"),
    ("WindowServer %CPU", ws, "idle < 10"),
    ("kernel_task %CPU", kt, "idle < 5"),
    ("xeflip flips/s", f"{fps:.1f}", "<= 120, ~0 when static"),
    ("xeflip last flip latency", f"{flipus} us", "< 8333 (120 Hz)"),
    ("xegfx_mem misses/s", f"{miss_rate:.1f}", "0"),
    ("Kernel log lines/min (WiFi)", f"{klm:.0f} ({kwm:.0f})", "< 100"),
    ("gt_min / xeflip", f"{gtmin} / {xeflip}", "-"),
]
print(f"# FLMH KPI snapshot: label={label} window={secs:.0f}s power={src}")
w = max(len(r[0]) for r in rows)
for k, v, tgt in rows:
    print(f"{k:<{w}}  {v:<28}  target: {tgt}")
PY

cat "$REP"
echo
echo "Saved: $REP"
