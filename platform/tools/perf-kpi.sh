#!/bin/bash
# perf-kpi.sh [seconds] [label] -- Read-only "real Mac experience" KPI snapshot for HUAWEI MateBook 14 2024 (FLMH-XX-PCB).
# Measures what actually decides smoothness / battery / heat on this machine, so every tuning step can be A/B'd
# with numbers instead of guesses. Changes NOTHING on the system.
#
#   sudo bash platform/tools/perf-kpi.sh            # 10 s sample, prints a KPI table
#   sudo bash platform/tools/perf-kpi.sh 20 gtmin0  # 20 s sample, label stored in the report
#
# Reports land in ~/Library/Logs/flmh-kpi/<timestamp>-<label>.txt (raw powermetrics kept next to it).
set -uo pipefail
export LC_ALL=C
# Support offline parse-only testing:
#   bash platform/tools/perf-kpi.sh --parse <raw> <secs> <label> <m0> <m1> <f0> <f1> <kl> <kw> <ws> <kt> <gtmin> <xeflip> <flipus> <src> [meta] [kms] [tl0] [tl1]
#   bash platform/tools/perf-kpi.sh --parse-tl <tl0_file> <tl1_file>
if [ "${1:-}" = "--parse-tl" ]; then
  shift
  exec python3 - "$@" <<'PY'
import math, re, sys

def parse_tl(path):
    if not path or path == "-":
        return None, []
    try:
        txt = open(path, errors="replace").read()
    except OSError:
        return None, []
    m = re.search(r"frames\s+(\d+)\s+\(us\)", txt)
    if not m:
        return None, []
    total = int(m.group(1))
    rows = []
    for ln in txt.splitlines():
        toks = ln.split()
        if len(toks) >= 10:
            try:
                gap = int(toks[0])
                ok = int(toks[9])
            except ValueError:
                continue
            rows.append((gap, ok))
    return total, rows

def summarize_tl(p0, p1):
    t0, _ = parse_tl(p0)
    t1, rows1 = parse_tl(p1)
    if t1 is None:
        return "n/a (missing timeline)"
    if t0 is not None and t1 < t0:
        return "n/a (reset)"
    if t0 is not None and t1 == t0:
        return "n/a (no timeline advance)"
    delta = (t1 - t0) if t0 is not None else len(rows1)
    if delta <= 0 or not rows1:
        return "n/a (empty timeline)"
    truncated = delta > len(rows1)
    used = rows1[-delta:] if delta < len(rows1) else rows1
    gaps = [g for g, ok in used if g > 0 and ok == 1]
    if not gaps:
        note = f"truncated {len(used)}/{delta}, " if truncated else ""
        return f"n/a ({note}no valid timestamps)"
    gaps.sort()
    p95_idx = min(len(gaps) - 1, max(0, math.ceil(0.95 * len(gaps)) - 1))
    p95_us = gaps[p95_idx]
    max_us = gaps[-1]
    trunc_tag = f", truncated kept {len(used)}/{delta}" if truncated else f", samples={len(gaps)}/{delta}"
    return f"p95={p95_us} us, max={max_us} us ({trunc_tag.lstrip(', ')}; driver latch proxy, not scanout)"

print(summarize_tl(sys.argv[1] if len(sys.argv) > 1 else "", sys.argv[2] if len(sys.argv) > 2 else ""))
PY
fi
if [ "${1:-}" = "--parse" ]; then
  shift
  exec python3 - "$@" <<'PY'
import math, re, sys
(raw, secs, label, m0, m1, f0, f1, kl, kw, ws, kt, gtmin, xeflip, flipus, src) = sys.argv[1:16]
meta = sys.argv[16] if len(sys.argv) > 16 else "n/a"
kms_arg = sys.argv[17] if len(sys.argv) > 17 else ""
tl0_path = sys.argv[18] if len(sys.argv) > 18 else ""
tl1_path = sys.argv[19] if len(sys.argv) > 19 else ""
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

cres = {int(k): float(v) for k, v in re.findall(r"Core (\d+) C-state residency:\s*([\d.]+)%", t)}
freq = [float(x) for x in re.findall(r"CPU Average frequency as fraction of nominal: [\d.]+% \(([\d.]+) Mhz\)", t)]
def avg(xs): return sum(xs) / len(xs) if xs else None
def fmt_pair(a, b, a_fmt, b_fmt):
    sa = a_fmt.format(a) if a is not None else "n/a"
    sb = b_fmt.format(b) if b is not None else "n/a"
    return f"{sa} / {sb}"

e_cores = list(range(1, 9)); p_cores = [0] + list(range(9, max(cres) + 1 if cres else 12))
e_idx = list(range(1, 9)); p_idx = [0] + list(range(9, 16))
e_c6 = avg([cres[i] for i in e_cores if i in cres]); p_c6 = avg([cres[i] for i in p_cores if i in cres])
e_mhz = avg([freq[i] for i in e_idx if i < len(freq)]); p_mhz = avg([freq[i] for i in p_idx if i < len(freq)])

# Interrupts: distinguish absent/unparseable section or missing vector from an explicit 0.00 reading (Issue #8)
def vec(name, cpu=None):
    blocks = re.split(r"^CPU (\d+):", t, flags=re.M)
    if len(blocks) < 3:
        return None
    found = False
    tot = 0.0
    pat = r"Vector 0x[0-9a-f]+\(" + re.escape(name) + r"\):\s*([\d.]+)"
    for i in range(1, len(blocks) - 1, 2):
        if cpu is not None and int(blocks[i]) != cpu:
            continue
        vals = re.findall(pat, blocks[i + 1])
        if vals:
            found = True
            for v in vals:
                tot += float(v)
    return tot if found else None

def vec_sum(name, cpus):
    found = False
    tot = 0.0
    for c in cpus:
        v = vec(name, c)
        if v is not None:
            found = True
            tot += v
    return tot if found else None

def fmt_opt(v, spec="{:.0f}"):
    return spec.format(v) if (v is not None and not math.isnan(v)) else "n/a"

def delta_rate(a, b, spec="{:.1f}"):
    try:
        ia, ib = int(a), int(b)
    except ValueError:
        return "n/a"
    if ib < ia:
        return "n/a (reset)"
    return spec.format((ib - ia) / secs)

i2c = vec("I2C0"); ipi = vec("IPI"); tmr = vec("TMR"); ipi_e = vec_sum("IPI", e_idx)
miss_str = delta_rate(m0, m1, "{:.1f}")
fps_str = delta_rate(f0, f1, "{:.1f}")
klm = int(kl) * 60.0 / secs if kl.isdigit() else None
kwm = int(kw) * 60.0 / secs if kw.isdigit() else None

kv = {}
if kms_arg.strip():
    for tok in kms_arg.split():
        if "=" in tok:
            k, v = tok.split("=", 1)
            kv[k] = v
gt_act = kv.get("gt_act", "n/a")

rows = [
    ("Package power (CPU+GT+SA)", f"{pkg_w} W" if pkg_w != "n/a" else "n/a", "idle desktop < 6 W"),
    ("Package C-state residency", f"{pc} %" if pc != "n/a" else "n/a", "idle > 50 % (PC6+)"),
    ("Perf limit reasons", ", ".join(limits) or "none", "none at idle"),
    ("GPU active", f"{gpu_act} %" if gpu_act != "n/a" else "n/a", "static desktop < 15 %"),
    ("Avg cores active", cores_avg, "idle < 2"),
    ("E-core C6 / avg MHz", fmt_pair(e_c6, e_mhz, "{:.1f} %", "{:.0f}"), "C6 high, MHz low at idle"),
    ("P-core C6 / avg MHz", fmt_pair(p_c6, p_mhz, "{:.1f} %", "{:.0f}"), "-"),
    ("I2C0 trackpad IRQ/s", fmt_opt(i2c), "~0 with hands off"),
    ("IPI/s total (E-cores)", f"{fmt_opt(ipi)} ({fmt_opt(ipi_e)})", "< 2000"),
    ("Timer IRQ/s total", fmt_opt(tmr), "< 1500"),
    ("WindowServer %CPU", ws, "idle < 10"),
    ("kernel_task %CPU", kt, "idle < 5"),
    ("xeflip flips/s (polled avg)", fps_str, "<= 120, ~0 when static"),
    ("Last mark wait (driver)" if kms_arg.strip() else "xeflip last flip latency", f"{flipus} us" if flipus != "n/a" else "n/a", "driver wait telemetry (not scanout)" if kms_arg.strip() else "< 8333 (120 Hz)"),
    ("xegfx_mem misses/s", miss_str, "0"),
    ("Kernel log lines/min (WiFi)", f"{fmt_opt(klm)} ({fmt_opt(kwm)})", "< 100"),
    ("gt_min / gt_act / xeflip", f"{gtmin} / {gt_act} / {xeflip}", "-"),
    ("Build / component IDs", meta, "record for A/B"),
]
if kms_arg.strip():

    def delta_int(a, b):
        try:
            ia, ib = int(a), int(b)
        except (TypeError, ValueError):
            return None
        if ib < ia:
            return "reset"
        return ib - ia

    def parse_tl_file(path):
        if not path or path == "-":
            return None, []
        try:
            txt = open(path, errors="replace").read()
        except OSError:
            return None, []
        m = re.search(r"frames\s+(\d+)\s+\(us\)", txt)
        if not m:
            return None, []
        total = int(m.group(1))
        rows_tl = []
        for ln in txt.splitlines():
            toks = ln.split()
            if len(toks) >= 10:
                try:
                    rows_tl.append((int(toks[0]), int(toks[9])))
                except ValueError:
                    continue
        return total, rows_tl

    d_pipe = delta_int(kv.get("pipe0"), kv.get("pipe1"))
    d_late = delta_int(kv.get("late0"), kv.get("late1"))
    if d_pipe == "reset" or d_late == "reset":
        late_str = "n/a (reset)"
    elif d_pipe is not None and d_late is not None:
        if d_pipe == 0:
            if d_late == 0:
                late_str = "0/0 n/a (no presents)"
            else:
                late_str = f"{d_late}/0 n/a (counter mismatch)"
        else:
            pct = 100.0 * d_late / d_pipe
            late_str = f"{d_late}/{d_pipe} ({pct:.1f} %)"
    else:
        late_str = "n/a"

    boost_rate = delta_rate(kv.get("boosts0", "n/a"), kv.get("boosts1", "n/a"), "{:.1f}")
    mark_us = kv.get("mark_us", "n/a")
    mark_str = f"{mark_us} us" if mark_us not in ("", "n/a") else "n/a"
    ccs_val = kv.get("ccs", "n/a")
    to_val = kv.get("to", "n/a")
    wired_val = kv.get("wired_gib", "n/a")
    wired_str = f"{wired_val} GiB" if wired_val not in ("", "n/a") else "n/a"
    sleep_dis = kv.get("sleep_dis", "n/a")
    if sleep_dis == "1":
        sleep_str = "1 (OK)"
    elif sleep_dis in ("", "n/a"):
        sleep_str = "n/a"
    else:
        sleep_str = f"[WARN] {sleep_dis} != 1"

    rows.extend([
        ("KMS mark-wait >thresh (sampled window)", late_str, "< 5 % (driver wait/threshold telemetry)"),
        ("KMS GT boosts/s / mark_last_us (driver)", f"{boost_rate}/s / {mark_str}", "low / driver wait telemetry (not scanout)"),
        ("KMS CCS frames / GPU to", f"{ccs_val} / {to_val}", "> 0 (CCS) / 0 timeouts"),
        ("Kernel Wired RAM", wired_str, "< 6.0 GiB idle"),
        ("SleepDisabled policy", sleep_str, "1 (disablesleep=1)"),
    ])
    if tl0_path or tl1_path:
        t0, _ = parse_tl_file(tl0_path)
        t1, tl_rows = parse_tl_file(tl1_path)
        if t1 is None:
            tl_str = "n/a (missing timeline)"
        elif t0 is not None and t1 < t0:
            tl_str = "n/a (reset)"
        elif t0 is not None and t1 == t0:
            tl_str = "n/a (no timeline advance)"
        else:
            delta = (t1 - t0) if t0 is not None else len(tl_rows)
            if delta <= 0 or not tl_rows:
                tl_str = "n/a (empty timeline)"
            else:
                trunc = delta > len(tl_rows)
                used = tl_rows[-delta:] if delta < len(tl_rows) else tl_rows
                gaps = sorted(g for g, ok in used if g > 0 and ok == 1)
                if not gaps:
                    tl_str = f"n/a ({'truncated ' if trunc else ''}no valid timestamps)"
                else:
                    p95 = gaps[min(len(gaps) - 1, max(0, math.ceil(0.95 * len(gaps)) - 1))]
                    tag = f"truncated {len(used)}/{delta}" if trunc else f"n={len(gaps)}/{delta}"
                    tl_str = f"p95={p95} us max={gaps[-1]} us ({tag})"
        rows.append(("KMS latch gap proxy (nvaccel_iop_xe_tl)", tl_str, "driver latch proxy (not visible scanout)"))
print(f"# FLMH KPI snapshot: label={label} window={secs:.0f}s power={src or 'n/a'}")
w = max(len(r[0]) for r in rows)
for k, v, tgt in rows:
    print(f"{k:<{w}}  {v:<28}  target: {tgt}")
PY
fi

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
first_val() {
  local v
  for k in "$@"; do
    v="$(sysctl -n "$k" 2>/dev/null || true)"
    if [ -n "$v" ]; then echo "$v"; return; fi
  done
  echo "n/a"
}

miss0="$(sc debug.xegfx_mem | sed -nE 's/.*misses ([0-9]+).*/\1/p')"
flips0="$(first_val debug.xegfxaccel_pipe_perform debug.nvaccel_xeflip_flips)"
pipe0="$(sc debug.xegfxaccel_pipe_perform)"
late0="$(sc debug.xegfxaccel_iop_xe_late)"
boosts0="$(sc debug.xegfxaccel_iop_xe_boosts)"
TL0="$OUT/$TS-$LABEL.tl0.txt"
TL1="$OUT/$TS-$LABEL.tl1.txt"
HAS_TL=0
if sysctl -n debug.nvaccel_iop_xe_tl > "$TL0" 2>/dev/null && [ -s "$TL0" ]; then
  HAS_TL=1
else
  rm -f "$TL0"
fi
klog_start="$(date '+%Y-%m-%d %H:%M:%S')"

# One powermetrics run of SECS seconds (single sample = the average over the window).
powermetrics -n 1 -i "$((SECS * 1000))" --samplers cpu_power,gpu_power,interrupts,thermal > "$RAW" 2>&1 || { echo "ERROR: powermetrics failed" >&2; exit 1; }
klog_end="$(date '+%Y-%m-%d %H:%M:%S')"
if [ "$HAS_TL" -eq 1 ]; then
  sysctl -n debug.nvaccel_iop_xe_tl > "$TL1" 2>/dev/null || rm -f "$TL1"
fi

miss1="$(sc debug.xegfx_mem | sed -nE 's/.*misses ([0-9]+).*/\1/p')"
flips1="$(first_val debug.xegfxaccel_pipe_perform debug.nvaccel_xeflip_flips)"
pipe1="$(sc debug.xegfxaccel_pipe_perform)"
late1="$(sc debug.xegfxaccel_iop_xe_late)"
boosts1="$(sc debug.xegfxaccel_iop_xe_boosts)"
mark_us="$(sc debug.xegfxaccel_iop_xe_mark_last_us)"
flip_us="$mark_us"
[ "$flip_us" = "n/a" ] && flip_us="$(sc debug.nvaccel_xeflip_flip_us)"
gt_min="$(sc debug.xegfx_gt_min)"
gt_act="$(sc debug.xegfx_gt_act)"
xeflip_en="$(first_val debug.xegfxaccel_iop_xe_flip debug.nvaccel_xeflip)"
ccs_frames="$(sc debug.xegfxaccel_iop_xe_ccs_frames)"
gpu_to="$(sc debug.xegfxaccel_surface_gpu_timeouts)"
wired_gib="$(vm_stat 2>/dev/null | awk '/page size of/{ps=$8} /Pages wired down/{gsub(/\./,"",$4); if(ps>0) printf "%.2f", ($4*ps)/1073741824; else print "n/a"}' || echo 'n/a')"
sleep_dis="$(pmset -g 2>/dev/null | awk '!s && /SleepDisabled/{print $2; s=1}')"
klines=0
kwifi=0
read -r klines kwifi < <(/usr/bin/log show --start "$klog_start" --end "$klog_end" --predicate 'process == "kernel"' 2>/dev/null \
  | awk '/kernel:/ { kl++ } /IO80211|AirportItlwm|LQM-WIFI|corecapture/ { kw++ } END { printf "%d %d\n", kl+0, kw+0 }') || true
klines="${klines:-0}"
kwifi="${kwifi:-0}"
ws_cpu="$(ps -Ao pcpu,comm | awk '!s && /WindowServer$/{print $1; s=1}')"
kt_cpu="$(top -l 2 -s 1 -pid 0 -stats pid,cpu 2>/dev/null | tail -1 | awk '{print $2}')"   # ps cannot see pid 0

# Collect read-only build/component identifiers so A/B snapshots remain comparable
repo_sha="$(git -C "$(dirname "$0")/../.." rev-parse --short HEAD 2>/dev/null || echo 'n/a')"
xemtl_bin="/Library/GPUBundles/XeMTLDriver.bundle/Contents/MacOS/XeMTLDriver"
nvmtl_bin="/Library/GPUBundles/NVMTLDriver.bundle/Contents/MacOS/NVMTLDriver"
xemtl_sha="$([ -f "$xemtl_bin" ] && shasum -a 256 "$xemtl_bin" 2>/dev/null | cut -c1-12 || echo 'n/a')"
nvmtl_sha="$([ -f "$nvmtl_bin" ] && shasum -a 256 "$nvmtl_bin" 2>/dev/null | cut -c1-12 || echo 'n/a')"
comp_meta="repo=${repo_sha} xemtl=${xemtl_sha} nvmtl=${nvmtl_sha}"
kms_meta="pipe0=${pipe0} pipe1=${pipe1} late0=${late0} late1=${late1} boosts0=${boosts0} boosts1=${boosts1} mark_us=${mark_us} ccs=${ccs_frames} to=${gpu_to} wired_gib=${wired_gib:-n/a} sleep_dis=${sleep_dis:-n/a} gt_act=${gt_act}"

if [ "$HAS_TL" -eq 1 ]; then
  bash "$0" --parse "$RAW" "$SECS" "$LABEL" "${miss0:-n/a}" "${miss1:-n/a}" "$flips0" "$flips1" "$klines" "$kwifi" \
    "${ws_cpu:-n/a}" "${kt_cpu:-n/a}" "$gt_min" "$xeflip_en" \
    "$flip_us" "$(pmset -g batt | grep -o "'.*'" | head -1)" "$comp_meta" "$kms_meta" "$TL0" "$TL1" > "$REP"
else
  bash "$0" --parse "$RAW" "$SECS" "$LABEL" "${miss0:-n/a}" "${miss1:-n/a}" "$flips0" "$flips1" "$klines" "$kwifi" \
    "${ws_cpu:-n/a}" "${kt_cpu:-n/a}" "$gt_min" "$xeflip_en" \
    "$flip_us" "$(pmset -g batt | grep -o "'.*'" | head -1)" "$comp_meta" "$kms_meta" > "$REP"
fi

cat "$REP"
echo
echo "Saved: $REP"
