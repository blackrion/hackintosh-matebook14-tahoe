#!/bin/bash
# Parallel non-destructive tests for macos/activate-gpu-desktop.sh core fuse, FB guard & P3 logic (26 scenarios).
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
source ./activate-gpu-desktop.sh

scratch="$(mktemp -d ./.gpu-boot-fuse-test.XXXXXX)"
trap 'rm -rf "$scratch"' EXIT
export GUARD_TICKS=15 PREFLIGHT_TICKS=5

fail() { echo "FAIL: $*" >&2; exit 1; }
contains() { grep -Fq -- "$2" "$1" || fail "$1 lacks '$2'"; }

date() { echo "00:00:00"; }
sleep() { tick=$((tick + 1)); }
sync() { :; }
killall() { printf '%s\n' "$*" >> "$DESK/respawns"; }
launchctl() { printf '%s\n' "$*" >> "$DESK/launchctl"; }
chown() { :; }
kmutil() { return 0; }
stat() { echo "$console_owner"; }
ps() { echo "${lw_user:-root}"; }
ioreg() {
  if [ "$*" = '-r -c IONDRVFramebuffer -d 2' ]; then
    [ "$fb_mode" = "legacy" ] && printf '+-o .Display_boot  <class IONDRVFramebuffer,>\n  +-o display0  <class IODisplayConnect,>\n'
    return 0
  fi
  [ "$fb_mode" = "intel-nodisplay" ] && printf '+-o .Display_boot  <class XeGfxIntelFramebuffer,>\n' && return 0
  [ "$fb_mode" = "intel" ] && printf '+-o .Display_boot  <class XeGfxIntelFramebuffer,>\n  +-o display0  <class IODisplayConnect,>\n'
  return 0
}
nvram() {
  [ "$*" = 'xeintelfb-starts=%00' ] && { printf 'fb-reset\n' >> "$DESK/fb-resets"; return 0; }
  [ "$*" = 'xegfx-auto-pending=0' ] && return 0
  return 0
}
pgrep() { [ "$pid_mode" = "crash" ] && echo $((100 + tick / 2)) || echo 100; }
sysctl() {
  if [ "$1" = '-w' ]; then
    printf '%s\n' "$2" >> "$DESK/sysctl-writes"
    [ "$2" = "debug.nvaccel_xeflip=1" ] && xeflip=1
    [ "$2" = "debug.nvaccel_xeflip=0" ] && xeflip=0
    return 0
  fi
  case "$2" in
    kern.safeboot) echo 0 ;;
    kern.bootargs) echo "${boot_args:-}" ;;
    debug.nvaccel_xeflip) echo "$xeflip" ;;
    debug.nvaccel_xeflip_ggtt) [ -n "${ggtt_val:-}" ] && echo "$ggtt_val" || return 1 ;;
    debug.nvaccelfb|debug.xegfx_agdc|debug.nvaccel_iop) echo "$sw_ok" ;;
    debug.nvaccel_surface_gpu_on) echo 0 ;;
    debug.xegfx_gt_min) echo "${gt_min_val:-1200}" ;;
    debug.nvaccel_iop_ok_h4) [ "$tick" -ge "${h4_delay:-0}" ] && echo "$h4_val" || echo 0 ;;
    *) return 1 ;;
  esac
}
do_activate() { printf 'run\n' >> "$DESK/runs"; [ "$act_ok" -eq 1 ] || return 1; cmd_guard "$DESK/guard.log" 1; }

init_case() {
  DESK="$scratch/$1"; ALLOW="$DESK/allow"; PLIST="$DESK/daemon.plist"
  mkdir -p "$DESK"; printf '!WindowServer\n' > "$ALLOW"
  tick=0 fb_mode=intel console_owner=root lw_user=root pid_mode=steady
  boot_args='' ggtt_val='' xeflip=0 sw_ok=1 h4_val=6 h4_delay=1 gt_min_val=1200 act_ok=1
}

PIDS=()

# 1-12, 15-20 run in parallel subshells

( init_case static-ok; cmd_autostart; contains "$DESK/autostart.log" 'Confirmed OK'; [ "$(read_pending)" = "0" ] && contains "$ALLOW" '!WindowServer' || fail static-ok ) & PIDS+=($!)
( init_case bad-switch; GUARD_TICKS=20; GUARD_TIMEOUT_IDLE=12; GUARD_TIMEOUT_MAX=22; sw_ok=0; ! cmd_autostart || fail bad-switch; [ "$(read_pending)" = "1" ] && contains "$ALLOW" '-WindowServer' || fail bad-switch ) & PIDS+=($!)
( init_case act-fail; act_ok=0; ! cmd_autostart || fail act-fail; [ "$(read_pending)" = "1" ] && contains "$ALLOW" '-WindowServer' || fail act-fail ) & PIDS+=($!)
( init_case crash-loop; pid_mode=crash; cmd_autostart; contains "$DESK/autostart.log" 'WindowServer crash loop'; [ "$(read_pending)" = "1" ] && contains "$ALLOW" '-WindowServer' || fail crash-loop ) & PIDS+=($!)
( init_case fb-guard; touch "$DESK/autostart-off"; cmd_autostart; [ "$(cat "$DESK/fb-resets")" = "fb-reset" ] || fail fb-guard; rm -f "$DESK/fb-resets"; fb_mode=none; cmd_autostart; [ ! -e "$DESK/fb-resets" ] || fail fb-guard-none ) & PIDS+=($!)
( init_case daemon-on; write_pending 1; touch "$DESK/autostart-off"; cmd_daemon on >/dev/null; [ "$(read_pending)" = "0" ] && [ ! -e "$DESK/autostart-off" ] && [ "$(cat "$DESK/fb-resets")" = "fb-reset" ] || fail daemon-on ) & PIDS+=($!)
( init_case legacy-fb; fb_mode=legacy; cmd_autostart; contains "$DESK/autostart.log" 'IONDRVFramebuffer owns display0'; [ "$tick" -eq 0 ] && [ "$(read_pending)" = "0" ] || fail legacy-fb ) & PIDS+=($!)
( init_case user-logged-in; console_owner=testuser; cmd_autostart; contains "$DESK/autostart.log" 'User testuser already logged in'; [ "$(read_pending)" = "0" ] && contains "$ALLOW" '!WindowServer' || fail user-logged-in ) & PIDS+=($!)
( init_case pre-armed; xeflip=1; cmd_autostart; contains "$DESK/autostart.log" 'Confirmed OK'; [ "$(read_pending)" = "0" ] && [ ! -e "$DESK/respawns" ] && [ ! -e "$DESK/sysctl-writes" ] || fail pre-armed ) & PIDS+=($!)
( init_case noauto-arg; boot_args="xegfx.nvram_trace=0 -xegfxnoauto"; cmd_autostart; contains "$DESK/autostart.log" 'boot-arg -xegfxnoauto'; [ ! -e "$DESK/runs" ] && [ "$(read_pending)" = "0" ] || fail noauto; init_case nofb-arg; boot_args="xegfx.nvram_trace=0 -xeintelfboff"; cmd_autostart; contains "$DESK/autostart.log" 'boot-arg -xeintelfboff'; [ ! -e "$DESK/runs" ] && [ "$(read_pending)" = "0" ] || fail nofb ) & PIDS+=($!)
( init_case noflip-ok; boot_args="-xegfxnoflip"; cmd_autostart; contains "$DESK/autostart.log" 'Confirmed OK'; [ "$(read_pending)" = "0" ] && [ "$xeflip" = "0" ] && [ ! -e "$DESK/respawns" ] || fail noflip-ok ) & PIDS+=($!)
( init_case gpufb-wait; boot_args="xegfxaccel_gpufb=1"; fb_mode=intel-nodisplay; xeflip=1; cmd_autostart; contains "$DESK/autostart.log" 'Preflight timed out waiting for XeGfxIntelFramebuffer display0'; [ ! -e "$DESK/runs" ] && [ "$(read_pending)" = "0" ] || fail gpufb-wait ) & PIDS+=($!)
( init_case xeflip-noslots; ggtt_val='0 slot(s) 00000000 00000000 00000000 00000000; no free range'; ! arm_xeflip "$DESK/xf.log" || fail noslots; [ "$xeflip" = "0" ] && contains "$DESK/xf.log" 'reverted to 0' || fail noslots-rev ) & PIDS+=($!)
( init_case copy-mode-ok; ggtt_val='0 slot(s) 00000000 00000000 00000000 00000000; no free range'; cmd_autostart; contains "$DESK/autostart.log" 'Confirmed OK'; [ "$(read_pending)" = "0" ] && contains "$ALLOW" '!WindowServer' && [ "$xeflip" = "0" ] || fail copy-mode ) & PIDS+=($!)
( init_case no-gtmin; sysctl() { if [ "$1" = '-w' ]; then [ "$2" = "debug.nvaccel_xeflip=1" ] && xeflip=1; return 0; fi; case "$2" in kern.safeboot|debug.nvaccel_surface_gpu_on) echo 0 ;; kern.bootargs) echo '' ;; debug.nvaccel_xeflip) echo "$xeflip" ;; debug.nvaccelfb|debug.xegfx_agdc|debug.nvaccel_iop) echo 1 ;; debug.nvaccel_iop_ok_h4) [ "$tick" -ge 1 ] && echo 10 || echo 0 ;; *) return 1 ;; esac; }; xeflip=1; cmd_autostart; contains "$DESK/autostart.log" 'Confirmed OK'; [ "$(read_pending)" = "0" ] && contains "$ALLOW" '!WindowServer' || fail no-gtmin ) & PIDS+=($!)
( init_case atomic-daemon; printf 'old\n' > "$DESK/activate-gpu-desktop.sh"; printf 'stale\n' > "$DESK/autostart-stderr.log"; old_ino="$(command stat -f %i "$DESK/activate-gpu-desktop.sh")"; cmd_daemon on >/dev/null; new_ino="$(command stat -f %i "$DESK/activate-gpu-desktop.sh")"; [ "$old_ino" != "$new_ino" ] && [ ! -s "$DESK/autostart-stderr.log" ] || fail atomic-daemon ) & PIDS+=($!)
# 19. Leading-zero xegfx_gt_min=0800 parses as decimal 800 (no false 90s disarm)
( init_case leading-zero-gtmin; boot_args="xegfx_gt_min=0800"; gt_min_val=800; xeflip=1; cmd_autostart; contains "$DESK/autostart.log" 'Confirmed OK'; [ "$(read_pending)" = "0" ] || fail leading-zero ) & PIDS+=($!)
# 20. Late-stabilizing desktop (h4 arrives before idle timeout) finishes 10s confirmation within grace window
( init_case late-stabilize; GUARD_TICKS=30; GUARD_TIMEOUT_IDLE=16; GUARD_TIMEOUT_MAX=26; h4_delay=12; xeflip=1; cmd_autostart; contains "$DESK/autostart.log" 'Confirmed OK'; [ "$(read_pending)" = "0" ] || fail late-stabilize ) & PIDS+=($!)

# 13, 14, 15b, 15c: End-to-end real do_activate scenarios (parallelized!)
run_real_activate() {
  local tag="$1" init_h4="$2" init_fb="$3" ba="$4" init_gt="$5" init_cap="$6"
  unset -f do_activate; source ./activate-gpu-desktop.sh
  date() { echo "00:00:00"; }; sleep() { tick=$((tick + 1)); }; sync() { :; }; chown() { :; }; dmesg() { :; }
  init_case "$tag"
  GUARD_TICKS=15
  LLVM_DYLIB="$DESK/libLLVM.dylib"; touch "$LLVM_DYLIB"; EXT_XEGFX="$DESK/no-such-xegfx.kext"
  LOGIN_BOOT_FLAG="$DESK/didRunThisBoot"; touch "$LOGIN_BOOT_FLAG"
  boot_args="$ba"; sd="$DESK/state"; mkdir -p "$sd"
  for kv in stage=0 agdc=0 k5=0 fbcapex="$init_cap" gt_min="$init_gt" surf_gpu=1 xeflip=0 nvaccelfb="$init_fb" iop=0 h4="$init_h4" wspid=100; do echo "${kv#*=}" > "$sd/${kv%=*}"; done
  kill() { [ "$1" = "-0" ] && return 1; printf 'kill %s\n' "$*" >> "$DESK/events"; }
  killall() { printf 'killall %s\n' "$*" >> "$DESK/respawns"; }
  kmutil() { printf 'org.watchthelight.XeGfx (0.0.48)\norg.watchthelight.XeGfxAGDC (0.1.1)\n'; }
  ioreg() { case "$*" in '-r -c NMXAccel -d 1') printf '+-o NMXAccel\n' ;; '-r -c XeGfxIntelFramebuffer -d 1'|'-r -c XeGfxIntelFramebuffer -d 2') printf '+-o .Display_boot  <class XeGfxIntelFramebuffer,>\n  +-o display0  <class IODisplayConnect,>\n' ;; esac; }
  pgrep() { printf '%s\n' "$(< "$sd/wspid")"; }
  launchctl() { printf 'launchctl %s\n' "$*" >> "$DESK/events"; echo 200 > "$sd/wspid"; echo 12 > "$sd/h4"; }
  sysctl() {
    [ "$1" = '-b' ] && return 0
    if [ "$1" = '-w' ]; then
      printf 'sysctl %s\n' "$2" >> "$DESK/events"
      case "$2" in
        debug.xegfx_stage=*) echo "${2#*=}" > "$sd/stage" ;; debug.xegfx_agdc=1) echo 1 > "$sd/agdc" ;;
        debug.xegfx_agdc_k5=1) echo 1 > "$sd/k5" ;; debug.xegfx_agdc_fbcapex=*) echo "${2#*=}" > "$sd/fbcapex" ;;
        debug.xegfx_gt_min=*) echo "${2#*=}" > "$sd/gt_min" ;; debug.nvaccel_surface_gpu_on=*) echo "${2#*=}" > "$sd/surf_gpu" ;;
        debug.nvaccel_xeflip=*) echo "${2#*=}" > "$sd/xeflip" ;; debug.nvaccelfb=3|debug.nvaccelfb=1) echo 1 > "$sd/nvaccelfb" ;;
        debug.nvaccel_iop=*) echo "${2#*=}" > "$sd/iop" ;;
      esac; return 0
    fi
    case "$2" in
      kern.safeboot) echo 0 ;; kern.bootargs) echo "$boot_args" ;;
      debug.xegfx_stage) printf '%s\n' "$(< "$sd/stage")" ;; debug.xegfx_agdc) printf '%s\n' "$(< "$sd/agdc")" ;;
      debug.xegfx_agdc_k5) printf '%s\n' "$(< "$sd/k5")" ;; debug.xegfx_agdc_fbcapex) printf '%s\n' "$(< "$sd/fbcapex")" ;;
      debug.xegfx_gt_min) printf '%s\n' "$(< "$sd/gt_min")" ;; debug.nvaccel_surface_gpu_on) printf '%s\n' "$(< "$sd/surf_gpu")" ;;
      debug.nvaccel_xeflip) printf '%s\n' "$(< "$sd/xeflip")" ;; debug.nvaccel_xeflip_ggtt) echo '4 slot(s) ad800000 c1000000 ac000000 c2800000; scratch 0' ;;
      debug.nvaccelfb) printf '%s\n' "$(< "$sd/nvaccelfb")" ;; debug.nvaccel_iop) printf '%s\n' "$(< "$sd/iop")" ;;
      debug.nvaccel_iop_ok_h4) printf '%s\n' "$(< "$sd/h4")" ;; *) return 1 ;;
    esac
  }
  do_activate 1 >/dev/null
}

( run_real_activate real-13 0 0 "xegfxagdc_fbcapex=1 xegfxaccel_gpufb=1 xegfx_gt_min=1200" 1200 1
  DESK="$scratch/real-13"
  contains "$DESK/autostart.log" 'Confirmed OK'
  [ "$(read_pending)" = "0" ] && [ ! -e "$DESK/respawns" ] || fail real-13
  grep -Fq 'sysctl debug.xegfx_stage=7' "$DESK/events" && ! grep -Fq 'sysctl debug.xegfx_stage=1' "$DESK/events" || fail stage7
  ! grep -Fq 'sysctl debug.xegfx_agdc_fbcapex=' "$DESK/events" && ! grep -Fq 'sysctl debug.xegfx_gt_min=' "$DESK/events" || fail preset
  ! grep -Fq 'sysctl debug.nvaccelfb=1' "$DESK/events" && grep -Fq 'sysctl debug.nvaccelfb=3' "$DESK/events" || fail nvaccelfb3
  ln_k9="$(grep -n '^kill -9 100$' "$DESK/events" | head -1 | cut -d: -f1)"
  ln_ws="$(grep -n '^launchctl kickstart system/com.apple.WindowServer$' "$DESK/events" | head -1 | cut -d: -f1)"
  ln_xf="$(grep -n '^sysctl debug.nvaccel_xeflip=1$' "$DESK/events" | head -1 | cut -d: -f1)"
  ! grep -Fq 'kickstart -k' "$DESK/events" || fail kickstart-double-kill
  [ -n "$ln_k9" ] && [ -n "$ln_ws" ] && [ -n "$ln_xf" ] && [ "$ln_k9" -lt "$ln_ws" ] && [ "$ln_ws" -lt "$ln_xf" ] || fail kickstart-order
  [ ! -e "$DESK/didRunThisBoot" ] || fail autologin-flag-not-cleared
  grep -Fq 'verified pre-armed xeflip=1' "$DESK"/reports/activate-*/guard.log || fail pre-armed-log
) & PIDS+=($!)
( run_real_activate real-14 12 1 "xegfxagdc_fbcapex=1 xegfxaccel_gpufb=1 xegfx_gt_min=1200" 1200 1
  DESK="$scratch/real-14"
  ! grep -Fq 'launchctl kickstart' "$DESK/events" 2>/dev/null && ! grep -Fq 'sysctl debug.nvaccelfb=3' "$DESK/events" 2>/dev/null || fail already-presenting
  contains "$DESK/autostart.log" 'Static desktop unchanged (no fresh redraw observed'
  ! grep -Fq 'Confirmed OK' "$DESK/autostart.log" || fail real-14-false-confirm
  [ "$(read_pending)" = "0" ] && contains "$DESK/allow" '!WindowServer' || fail real-14-static-healthy
) & PIDS+=($!)
( run_real_activate real-15b 0 1 "xegfxagdc_fbcapex=1 xegfxaccel_gpufb=1 xegfx_gt_min=1200" 1200 1
  grep -Fq 'sysctl debug.nvaccelfb=3' "$scratch/real-15b/events" || fail scanout-reopen
) & PIDS+=($!)
( run_real_activate real-15c 0 0 "xegfxagdc_fbcapex=1 xegfxagdc_fbcapex=0 xegfx_gt_min=1200 xegfx_gt_min=0" 800 0
  DESK="$scratch/real-15c"
  contains "$DESK/autostart.log" 'Confirmed OK'
  [ "$(< "$DESK/state/gt_min")" = "800" ] && [ "$(< "$DESK/state/fbcapex")" = "0" ] || fail rollback-args
  ! grep -Fq 'sysctl debug.xegfx_gt_min=' "$DESK/events" && ! grep -Fq 'sysctl debug.xegfx_agdc_fbcapex=' "$DESK/events" || fail rollback-writes
) & PIDS+=($!)

# 22. Auto-login TOCTOU race: loginwindow transforms to user mid-stage7 -> must NOT kickstart WindowServer
( unset -f do_activate; source ./activate-gpu-desktop.sh
  date() { echo "00:00:00"; }; sleep() { tick=$((tick + 1)); }; sync() { :; }; chown() { :; }; dmesg() { :; }
  init_case toctou-autologin; LLVM_DYLIB="$DESK/libLLVM.dylib"; touch "$LLVM_DYLIB"; EXT_XEGFX="$DESK/no-such-xegfx.kext"
  LOGIN_BOOT_FLAG="$DESK/didRunThisBoot"; touch "$LOGIN_BOOT_FLAG"
  sd="$DESK/state"; mkdir -p "$sd"
  for kv in stage=0 agdc=0 k5=0 fbcapex=1 gt_min=1200 surf_gpu=1 xeflip=0 nvaccelfb=0 iop=0 h4=0 wspid=100; do echo "${kv#*=}" > "$sd/${kv%=*}"; done
  kmutil() { printf 'org.watchthelight.XeGfx (0.0.48)\norg.watchthelight.XeGfxAGDC (0.1.1)\n'; }
  ioreg() { case "$*" in '-r -c NMXAccel -d 1') printf '+-o NMXAccel\n' ;; '-r -c XeGfxIntelFramebuffer -d 1'|'-r -c XeGfxIntelFramebuffer -d 2') printf '+-o .Display_boot  <class XeGfxIntelFramebuffer,>\n  +-o display0  <class IODisplayConnect,>\n' ;; esac; }
  pgrep() { printf '%s\n' "$(< "$sd/wspid")"; }
  ps() { echo "${lw_user:-root}"; }
  kill() { [ "$1" = "-0" ] && return 1; printf 'kill %s\n' "$*" >> "$DESK/events"; }
  launchctl() { printf 'launchctl %s\n' "$*" >> "$DESK/events"; }
  sysctl() {
    [ "$1" = '-b' ] && return 0
    if [ "$1" = '-w' ]; then
      printf 'sysctl %s\n' "$2" >> "$DESK/events"
      case "$2" in
        debug.xegfx_stage=*) echo "${2#*=}" > "$sd/stage"; lw_user=testuser ;;
        debug.xegfx_agdc=1) echo 1 > "$sd/agdc" ;; debug.xegfx_agdc_k5=1) echo 1 > "$sd/k5" ;;
        debug.nvaccel_surface_gpu_on=*) echo "${2#*=}" > "$sd/surf_gpu" ;;
        debug.nvaccelfb=3|debug.nvaccelfb=1) echo 1 > "$sd/nvaccelfb" ;;
        debug.nvaccel_iop=*) echo "${2#*=}" > "$sd/iop" ;;
      esac; return 0
    fi
    case "$2" in
      kern.safeboot) echo 0 ;; kern.bootargs) echo "xegfx_gt_min=1200" ;;
      debug.xegfx_stage) printf '%s\n' "$(< "$sd/stage")" ;; debug.xegfx_agdc) printf '%s\n' "$(< "$sd/agdc")" ;;
      debug.xegfx_agdc_k5) printf '%s\n' "$(< "$sd/k5")" ;; debug.xegfx_agdc_fbcapex) echo 1 ;;
      debug.xegfx_gt_min) echo 1200 ;; debug.nvaccel_surface_gpu_on) printf '%s\n' "$(< "$sd/surf_gpu")" ;;
      debug.nvaccel_xeflip) echo 0 ;; debug.nvaccelfb) printf '%s\n' "$(< "$sd/nvaccelfb")" ;;
      debug.nvaccel_iop) printf '%s\n' "$(< "$sd/iop")" ;; debug.nvaccel_iop_ok_h4) echo 0 ;; *) return 1 ;;
    esac
  }
  write_pending 1
  do_activate 1 >/dev/null
  ! grep -Fq 'launchctl kickstart' "$DESK/events" 2>/dev/null && ! grep -Fq 'kill -9' "$DESK/events" 2>/dev/null || fail toctou-kicked-ws
  [ -e "$DESK/didRunThisBoot" ] || fail toctou-cleared-boot-flag
  contains "$DESK/autostart.log" 'skipping WindowServer kickstart'
  [ "$(read_pending)" = "0" ] || fail toctou-pending
) & PIDS+=($!)

# 23. Already-respawned WindowServer after kill -9 -> skip launchctl kickstart to avoid throttle
( unset -f do_activate; source ./activate-gpu-desktop.sh
  date() { echo "00:00:00"; }; sleep() { tick=$((tick + 1)); }; sync() { :; }; chown() { :; }; dmesg() { :; }
  init_case ws-already-respawned; GUARD_TICKS=15
  LLVM_DYLIB="$DESK/libLLVM.dylib"; touch "$LLVM_DYLIB"; EXT_XEGFX="$DESK/no-such-xegfx.kext"
  LOGIN_BOOT_FLAG="$DESK/didRunThisBoot"; touch "$LOGIN_BOOT_FLAG"
  sd="$DESK/state"; mkdir -p "$sd"
  for kv in stage=0 agdc=0 k5=0 fbcapex=1 gt_min=1200 surf_gpu=1 xeflip=0 nvaccelfb=0 iop=0 h4=0 wspid=100; do echo "${kv#*=}" > "$sd/${kv%=*}"; done
  kmutil() { printf 'org.watchthelight.XeGfx (0.0.48)\norg.watchthelight.XeGfxAGDC (0.1.1)\n'; }
  ioreg() { case "$*" in '-r -c NMXAccel -d 1') printf '+-o NMXAccel\n' ;; '-r -c XeGfxIntelFramebuffer -d 1'|'-r -c XeGfxIntelFramebuffer -d 2') printf '+-o .Display_boot  <class XeGfxIntelFramebuffer,>\n  +-o display0  <class IODisplayConnect,>\n' ;; esac; }
  pgrep() { printf '%s\n' "$(< "$sd/wspid")"; }
  kill() { [ "$1" = "-0" ] && return 1; printf 'kill %s\n' "$*" >> "$DESK/events"; echo 200 > "$sd/wspid"; echo 12 > "$sd/h4"; }
  launchctl() { printf 'launchctl %s\n' "$*" >> "$DESK/events"; }
  sysctl() {
    [ "$1" = '-b' ] && return 0
    if [ "$1" = '-w' ]; then
      printf 'sysctl %s\n' "$2" >> "$DESK/events"
      case "$2" in
        debug.xegfx_stage=*) echo "${2#*=}" > "$sd/stage" ;; debug.xegfx_agdc=1) echo 1 > "$sd/agdc" ;;
        debug.xegfx_agdc_k5=1) echo 1 > "$sd/k5" ;; debug.nvaccel_surface_gpu_on=*) echo "${2#*=}" > "$sd/surf_gpu" ;;
        debug.nvaccel_xeflip=*) echo "${2#*=}" > "$sd/xeflip" ;; debug.nvaccelfb=3|debug.nvaccelfb=1) echo 1 > "$sd/nvaccelfb" ;;
        debug.nvaccel_iop=*) echo "${2#*=}" > "$sd/iop" ;;
      esac; return 0
    fi
    case "$2" in
      kern.safeboot) echo 0 ;; kern.bootargs) echo "xegfx_gt_min=1200" ;;
      debug.xegfx_stage) printf '%s\n' "$(< "$sd/stage")" ;; debug.xegfx_agdc) printf '%s\n' "$(< "$sd/agdc")" ;;
      debug.xegfx_agdc_k5) printf '%s\n' "$(< "$sd/k5")" ;; debug.xegfx_agdc_fbcapex) echo 1 ;;
      debug.xegfx_gt_min) echo 1200 ;; debug.nvaccel_surface_gpu_on) printf '%s\n' "$(< "$sd/surf_gpu")" ;;
      debug.nvaccel_xeflip) printf '%s\n' "$(< "$sd/xeflip")" ;; debug.nvaccel_xeflip_ggtt) echo '4 slot(s) ad800000 c1000000 ac000000 c2800000; scratch 0' ;;
      debug.nvaccelfb) printf '%s\n' "$(< "$sd/nvaccelfb")" ;; debug.nvaccel_iop) printf '%s\n' "$(< "$sd/iop")" ;;
      debug.nvaccel_iop_ok_h4) printf '%s\n' "$(< "$sd/h4")" ;; *) return 1 ;;
    esac
  }
  do_activate 1 >/dev/null
  grep -Fxq 'kill -9 100' "$DESK/events" || fail respawned-no-k9
  ! grep -Fq 'launchctl kickstart' "$DESK/events" 2>/dev/null || fail respawned-unneeded-kickstart
  grep -Fq 'sysctl debug.nvaccel_xeflip=1' "$DESK/events" || fail respawned-no-xeflip
  contains "$DESK/autostart.log" 'Confirmed OK'
) & PIDS+=($!)

# 24. cmd_guard exits cleanly after post-confirm backoff instead of idling for 600 ticks
( init_case guard-early-exit; GUARD_TICKS=600; GUARD_POST_CONFIRM_TICKS=10; xeflip=1
  cmd_autostart
  contains "$DESK/autostart.log" 'Confirmed OK'
  contains "$DESK/guard.log" 'guard finished cleanly (restarts=0, armed=1, confirmed=1)'
  [ "$tick" -lt 40 ] || fail "guard-early-exit ran $tick ticks (expected <40)"
) & PIDS+=($!)

# 25. Stale positive iop_ok_h4 (fixed at 6, zero delta) must NOT confirm OK and must disarm (Issue #9)
( init_case stale-h4; GUARD_TICKS=20; GUARD_TIMEOUT_IDLE=12; GUARD_TIMEOUT_MAX=22; h4_delay=0; h4_val=6; xeflip=1
  ! cmd_autostart || fail stale-h4-should-disarm
  ! grep -Fq 'Confirmed OK' "$DESK/autostart.log" || fail stale-h4-false-confirm
  contains "$DESK/autostart.log" 'stale iop_ok_h4=6'
  [ "$(read_pending)" = "1" ] && contains "$ALLOW" '-WindowServer' || fail stale-h4-not-disarmed
) & PIDS+=($!)

# 26. WindowServer PID change resets baseline so stale post-restart counter cannot confirm OK (Issue #9)
( init_case pid-change-stale; GUARD_TICKS=20; GUARD_TIMEOUT_IDLE=12; GUARD_TIMEOUT_MAX=22; xeflip=1
  pgrep() { [ "$tick" -ge 3 ] && echo 201 || echo 100; }
  sysctl() {
    if [ "$1" = '-w' ]; then return 0; fi
    case "$2" in
      kern.safeboot|debug.nvaccel_surface_gpu_on) echo 0 ;;
      kern.bootargs) echo '' ;;
      debug.nvaccel_xeflip) echo 1 ;;
      debug.nvaccelfb|debug.xegfx_agdc|debug.nvaccel_iop) echo 1 ;;
      debug.xegfx_gt_min) echo 1200 ;;
      debug.nvaccel_iop_ok_h4) [ "$tick" -ge 1 ] && echo 8 || echo 0 ;;
      *) return 1 ;;
    esac
  }
  ! cmd_autostart || fail pid-change-should-disarm
  ! grep -Fq 'Confirmed OK' "$DESK/autostart.log" || fail pid-change-false-confirm
  [ "$(read_pending)" = "1" ] && contains "$ALLOW" '-WindowServer' || fail pid-change-not-disarmed
) & PIDS+=($!)

# 27. KMS safety guard refuses -xedisp=1 / XeGfxDisplay unless FORCE_LEGACY_PREKMS=1
(
  init_case kms-guard
  boot_args="-v -xedisp=1"
  cmd_autostart
  contains "$DESK/autostart.log" 'KMS display stack active'
  [ ! -e "$DESK/runs" ] && [ "$(read_pending)" = "0" ] || fail kms-guard-autostart
  ! cmd_daemon on >/dev/null 2>&1 || fail kms-guard-daemon-on
  [ ! -e "$PLIST" ] || fail kms-guard-wrote-plist
  cmd_daemon off >/dev/null 2>&1 || fail kms-guard-daemon-off
  boot_args=""
  kmutil() { printf '  144 0 0x0 0x0 0x0 org.watchthelight.XeGfxDisplay (0.5) <1>\n'; }
  ! cmd_daemon on >/dev/null 2>&1 || fail kms-guard-kext-refuse
  FORCE_LEGACY_PREKMS=1 cmd_daemon on >/dev/null 2>&1 || fail kms-guard-force-allow
) & PIDS+=($!)

rc=0
for pid in "${PIDS[@]}"; do wait "$pid" || rc=1; done
[ "$rc" -eq 0 ] || exit 1
echo "PASS: activate-gpu-desktop.sh core fuse, FB guard, KMS guard & P3 zero-flicker tests (27 scenarios)"
