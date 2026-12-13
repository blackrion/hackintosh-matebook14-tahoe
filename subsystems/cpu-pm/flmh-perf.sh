#!/bin/bash
# flmh-perf.sh -- Live performance, thermal, dual-fan & battery-limit controller for FLMH-XX-PCB (MateBook 14 2024).
# Uses FLMHHybridPM (>=0.4.0) + IntelHybridCores (>=0.5.0) sysctls; no reboot required.
#
# Usage:
#   bash subsystems/cpu-pm/flmh-perf.sh status        # live temp, dual fans, PL1/PL2, scheduler & battery limit
#   sudo bash subsystems/cpu-pm/flmh-perf.sh balanced # Apple-like daily: EPP=48, C8/C10, Mode 4+hcboost=8, BIOS 45W, EC auto fans
#   sudo bash subsystems/cpu-pm/flmh-perf.sh turbo    # Burst/compile: balanced + dual-RAPL 50W (MMIO + MSR 0x610), EC auto fans
#   sudo bash subsystems/cpu-pm/flmh-perf.sh max      # Sustained max (~46W flat): dual-RAPL 55W + 5000 RPM dual shark-fin fans
#   sudo bash subsystems/cpu-pm/flmh-perf.sh fan <0|2000..5500>  # 0 = restore EC auto curve
#   sudo bash subsystems/cpu-pm/flmh-perf.sh bat <80|100|50..100> # hardware Huawei EC battery charge end limit
set -euo pipefail

need_root() { [ "$(id -u)" -eq 0 ] || { echo "flmh-perf: requires sudo" >&2; exit 1; }; }
has_oid()   { sysctl -n "$1" >/dev/null 2>&1; }

cmd_status() {
  echo "=== FLMH-XX-PCB Live Hardware Performance Telemetry ==="
  printf "  CPU PM  : on=%s epp=%s cst=%s highest=%s\n" \
    "$(sysctl -n debug.flmhpm.on 2>/dev/null || echo ?)" \
    "$(sysctl -n debug.flmhpm.epp 2>/dev/null || echo ?)" \
    "$(sysctl -n debug.flmhpm.cst 2>/dev/null || echo ?)" \
    "$(sysctl -n debug.flmhpm.highest 2>/dev/null || echo ?)"
  printf "  Thermal : %s\n" "$(sysctl -n debug.flmhpm.msr_pl_info 2>/dev/null || echo 'requires FLMHHybridPM >=0.2.0')"
  printf "  Fans    : %s (manual=%s)\n" \
    "$(sysctl -n debug.flmhpm.fans 2>/dev/null || echo 'requires FLMHHybridPM >=0.4.0')" \
    "$(sysctl -n debug.flmhpm.fan_rpm 2>/dev/null || echo ?)"
  printf "  Sched   : mode=%s power=%s boost=%s tput=%s\n" \
    "$(sysctl -n debug.hc_mode 2>/dev/null || echo ?)" \
    "$(sysctl -n debug.hc_power 2>/dev/null || echo ?)" \
    "$(sysctl -n debug.hc_boost 2>/dev/null || echo ?)" \
    "$(sysctl -n debug.hc_tput 2>/dev/null || echo ?)"
  printf "  RAPL    : %s\n" "$(sysctl -n debug.hc_pl1_info 2>/dev/null || echo ?)"
  printf "  Battery : charge_end=%s%%\n" "$(sysctl -n debug.flmhpm.bat_limit 2>/dev/null || echo ?)"
}

apply_apple_sched() {
  sysctl -w debug.flmhpm.on=1 debug.flmhpm.epp=48 debug.flmhpm.cst=1 \
            debug.hc_mode=4 debug.hc_boost=8 debug.hc_tput=1 >/dev/null
}

case "${1:-status}" in
  status)
    cmd_status
    ;;
  balanced)
    need_root
    apply_apple_sched
    sysctl -w debug.hc_pl1=off debug.flmhpm.msr_pl1=0 >/dev/null
    has_oid debug.flmhpm.fan_rpm && sysctl -w debug.flmhpm.fan_rpm=0 >/dev/null || true
    echo "Profile -> BALANCED (EPP=48, C8/C10, Mode 4+hcboost=8, BIOS 45W, EC auto fans)"
    cmd_status
    ;;
  turbo)
    need_root
    apply_apple_sched
    sysctl -w debug.hc_pl1=0,50 debug.flmhpm.msr_pl1=50 >/dev/null
    has_oid debug.flmhpm.fan_rpm && sysctl -w debug.flmhpm.fan_rpm=0 >/dev/null || true
    echo "Profile -> TURBO (EPP=48, C8/C10, Mode 4+hcboost=8, dual-RAPL 50W, EC auto fans)"
    cmd_status
    ;;
  max)
    need_root
    apply_apple_sched
    sysctl -w debug.hc_pl1=0,55 debug.flmhpm.msr_pl1=55 >/dev/null
    has_oid debug.flmhpm.fan_rpm && sysctl -w debug.flmhpm.fan_rpm=5000 >/dev/null
    echo "Profile -> MAX (EPP=48, C8/C10, Mode 4+hcboost=8, dual-RAPL 55W, 5000+ RPM dual fans)"
    echo "Note: run 'sudo bash subsystems/cpu-pm/flmh-perf.sh balanced' when finished to restore EC auto fans."
    cmd_status
    ;;
  fan)
    need_root
    [ $# -eq 2 ] || { echo "usage: flmh-perf.sh fan <0|2000..5500>" >&2; exit 2; }
    sysctl -w debug.flmhpm.fan_rpm="$2"
    sysctl debug.flmhpm.fans
    ;;
  bat)
    need_root
    [ $# -eq 2 ] || { echo "usage: flmh-perf.sh bat <0|50..100>" >&2; exit 2; }
    sysctl -w debug.flmhpm.bat_limit="$2"
    sysctl debug.flmhpm.bat_limit
    ;;
  *)
    sed -n '/^# Usage:/,/^set -euo/p' "$0" | sed '/^set -euo/d; s/^# \{0,1\}//'
    exit 2
    ;;
esac
