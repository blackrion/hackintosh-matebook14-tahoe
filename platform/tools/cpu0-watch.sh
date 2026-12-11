#!/bin/bash
# cpu0-watch.sh -- sample FLMHHybridPM's per-CPU recorders (SMI count, longest gap between XCPM calls) and the
# worst 1 ms-sleep overshoot, to see whether CPU 0 keeps disappearing (platform/reports/2026-12-10-cpu0-rendezvous-panics.md).
# Read-only, no IPIs, no stackshots.  Usage: bash platform/tools/cpu0-watch.sh [minutes=10] [interval_s=10]
set -euo pipefail
MIN=${1:-10}; IV=${2:-10}
OUT="$HOME/Library/Logs/flmh-kpi/cpu0-watch-$(date +%Y%m%d-%H%M%S).log"; mkdir -p "$(dirname "$OUT")"
sysctl -n debug.flmhpm.percpu >/dev/null 2>&1 || { echo "debug.flmhpm.percpu missing: FLMHHybridPM >= 0.1.0 with -flmhpm not loaded" >&2; exit 1; }
end=$(( $(date +%s) + MIN * 60 ))
{ echo "# $(date) $(sw_vers -buildVersion) uptime $(uptime | sed 's/.*up //; s/,.*//')"; } | tee "$OUT"
while [ "$(date +%s)" -lt "$end" ]; do
  { echo "== $(date +%T)"; sysctl -n debug.flmhpm.percpu; } >> "$OUT"
  sleep "$IV"
done
echo "== final $(date +%T)" >> "$OUT"; sysctl -n debug.flmhpm.percpu >> "$OUT"
# per-CPU SMI growth over the run and the largest gaps
python3 - "$OUT" <<'PY'
import re,sys
snaps=[]; cur={}
for l in open(sys.argv[1]):
    if l.startswith("=="):
        if cur: snaps.append(cur)
        cur={}
    m=re.match(r"cpu(\d+) smi=(\d+) calls=(\d+) maxgap_ms=(\d+)",l)
    if m: cur[int(m[1])]=tuple(map(int,m.groups()[1:]))
if cur: snaps.append(cur)
if len(snaps)<2: sys.exit("not enough samples")
a,b=snaps[0],snaps[-1]
print("cpu  smi_delta  calls_delta  maxgap_ms")
for c in sorted(b):
    s0,k0,_=a.get(c,(0,0,0)); s1,k1,g=b[c]
    print(f"{c:>3}  {s1-s0:>9}  {k1-k0:>11}  {g:>9}")
PY
echo "log: $OUT"
