#!/bin/bash
# activate-gpu-desktop.sh [--daemon on|off | --autostart | --guard <log> <autostart>]
# Hand macOS 26 Tahoe WindowServer to Intel Arc Xe-LPG (8086:7D55) + zero-copy xeflip.
set -uo pipefail
export LC_ALL=C

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SELF="$SCRIPT_DIR/$(basename "${BASH_SOURCE[0]}")"
DESK="/Library/XeGfx/desktop"
PLIST="/Library/LaunchDaemons/org.flmh.xegfx-desktop.plist"
ALLOW="/Library/GPUBundles/nvmtl-allow.txt"
LLVM_DYLIB="${LLVM_DYLIB:-/Library/GPUBundles/NVMTLDriver.bundle/Contents/MacOS/air-runtime/libLLVM.dylib}"
EXT_XEGFX="${EXT_XEGFX:-/Library/Extensions/XeGfx.kext}"

usage() { echo "Usage: sudo bash $0 [--daemon on|off] [--force-legacy-prekms]" >&2; }
alog() { mkdir -p "$DESK"; echo "$(date '+%F %T') $*" >> "$DESK/autostart.log"; }
die() { echo "activate-gpu: $*" >&2; echo "Logs: ${R:-$DESK}"; sync; exit 1; }
loaded() { kmutil showloaded --list-only 2>/dev/null | grep -E "$1 \(" > /dev/null; }
results() { sysctl -b debug.xegfx_results 2>/dev/null | od -An -v -t d4 | tr -s ' \n' ' ' | sed 's/^ //'; }
sw() { sysctl -w "$1" || die "sysctl $1 failed"; }
ws_pid() { local p; p="$(pgrep -x WindowServer 2>/dev/null || true)"; printf '%s\n' "${p%%$'\n'*}"; }

FORCE_LEGACY_PREKMS="${FORCE_LEGACY_PREKMS:-0}"
kms_stack_active() {
  has_boot_arg -xedisp=1 && return 0
  loaded 'org\.watchthelight\.XeGfxDisplay' && return 0
  return 1
}
require_legacy_prekms_guard() {
  local action="$1"
  [ "${FORCE_LEGACY_PREKMS:-0}" = "1" ] && return 0
  if kms_stack_active; then
    echo "REFUSED ($action): Active KMS display stack detected (-xedisp=1 in kern.bootargs or XeGfxDisplay loaded)." >&2
    echo "  activate-gpu-desktop.sh is a legacy pre-KMS (NVMTLDriver / debug.nvaccel*) script and conflicts with m4a2-bootguard / XeMTLDriver." >&2
    echo "  Re-run with --force-legacy-prekms only if you intentionally reverted to the pre-KMS stack." >&2
    return 1
  fi
  return 0
}

logged_in_user() {
  local cu lw_pid lw_u
  cu="$(stat -f %Su /dev/console 2>/dev/null || true)"
  case "$cu" in ""|root|_windowserver|_*) ;; *) printf '%s\n' "$cu"; return 0 ;; esac
  lw_pid="$(pgrep -x loginwindow 2>/dev/null || true)"; lw_pid="${lw_pid%%$'\n'*}"
  if [ -n "$lw_pid" ]; then
    lw_u="$(ps -o user= -p "$lw_pid" 2>/dev/null | tr -d '[:space:]' || true)"
    case "$lw_u" in ""|root|_windowserver|_*) ;; *) printf '%s\n' "$lw_u"; return 0 ;; esac
  fi
  return 1
}

has_boot_arg() {
  local want="$1" args tok noglob=0
  args="$(sysctl -n kern.bootargs 2>/dev/null || true)"; [ -n "$args" ] || return 1
  case "$-" in *f*) noglob=1 ;; *) set -f ;; esac
  for tok in $args; do
    if [ "$tok" = "$want" ]; then [ "$noglob" -eq 1 ] || set +f; return 0; fi
  done
  [ "$noglob" -eq 1 ] || set +f
  return 1
}

boot_arg_val() {
  local key="$1" args tok val="" found=0 noglob=0
  args="$(sysctl -n kern.bootargs 2>/dev/null || true)"; [ -n "$args" ] || return 1
  case "$-" in *f*) noglob=1 ;; *) set -f ;; esac
  for tok in $args; do case "$tok" in "${key}="*) val="${tok#*=}"; found=1 ;; esac; done
  [ "$noglob" -eq 1 ] || set +f
  [ "$found" -eq 1 ] || return 1
  printf '%s\n' "$val"
}

desired_gt_min() {
  local v
  if v="$(boot_arg_val xegfx_gt_min)"; then
    case "$v" in ''|'-'|'-'*[!0-9]*) echo 1200 ;; -*) return 0 ;; *[!0-9]*) echo 1200 ;; *) v=$((10#$v)); [ "$v" -le 0 ] || echo "$v" ;; esac
  else
    echo 1200
  fi
}

desired_fbcapex() {
  local v; if v="$(boot_arg_val xegfxagdc_fbcapex)" && [ "$v" = "0" ]; then echo 0; else echo 1; fi
}

ensure_sysctl() {
  local cur; cur="$(sysctl -n "$1" 2>/dev/null || echo '')"
  if [ "$cur" = "$2" ]; then echo "$1: $cur (preset)"; return 0; fi
  sw "$1=$2"
}

atomic_install_file() {
  local tmp; tmp="$(mktemp "${2}.XXXXXX")" || return 1
  cp -f "$1" "$tmp" && chmod "$3" "$tmp" && mv -f "$tmp" "$2" && return 0
  rm -f "$tmp"; return 1
}

atomic_write_file() {
  local tmp; tmp="$(mktemp "${1}.XXXXXX")" || return 1
  printf '%s' "$3" > "$tmp" && chmod "$2" "$tmp" && mv -f "$tmp" "$1" && return 0
  rm -f "$tmp"; return 1
}

write_pending() { mkdir -p "$DESK" && atomic_write_file "$DESK/boot-pending" 600 "$1"$'\n' && sync; }

read_pending() {
  local line
  if [ -f "$DESK/boot-pending" ]; then
    IFS= read -r line < "$DESK/boot-pending" 2>/dev/null || true; printf '%s\n' "${line//[[:space:]]/}"
  elif [ "$(nvram xegfx-auto-pending 2>/dev/null | cut -f2)" = "1" ]; then echo 1
  else echo 0; fi
}

intel_fb_present() {
  local out; out="$(ioreg -r -c XeGfxIntelFramebuffer -d 1 2>/dev/null || true)"
  case "$out" in *"<class XeGfxIntelFramebuffer,"*) return 0 ;; *) return 1 ;; esac
}

_ioreg_has_display0() {
  local cls="$1" out line in_cls=0
  out="$(ioreg -r -c "$cls" -d 2 2>/dev/null || true)"
  [ -n "$out" ] || return 1
  out="${out}"$'\n'
  while [ -n "$out" ]; do
    line="${out%%$'\n'*}"
    out="${out#*$'\n'}"
    case "$line" in
      "+-o "*) case "$line" in *"<class $cls,"*) in_cls=1 ;; *) in_cls=0 ;; esac ;;
      "  +-o display0"*) [ "$in_cls" -eq 1 ] && case "$line" in *"<class IODisplayConnect,"*) return 0 ;; esac ;;
    esac
  done
  return 1
}

intel_display_ready() { _ioreg_has_display0 XeGfxIntelFramebuffer; }
legacy_display_only() { ! intel_fb_present && _ioreg_has_display0 IONDRVFramebuffer; }
clear_fb_guard_if_ready() { intel_display_ready && nvram xeintelfb-starts=%00 2>/dev/null || true; }

disarm_desktop() {
  if [ "$1" -eq 1 ]; then
    write_pending 1 || touch "$DESK/autostart-off"
    alog "$2 -> disarmed (-WindowServer, boot-pending=1)"
  fi
  atomic_write_file "$ALLOW" 644 "# disarmed by guard $(date)"$'\n'"-WindowServer"$'\n' || true
  sync
}

gpu_switches_ok() {
  local want_flip="${1:-}" kv want_gt cur_gt
  if [ -z "$want_flip" ]; then has_boot_arg -xegfxnoflip && want_flip=0 || want_flip=1; fi
  for kv in debug.nvaccelfb=1 debug.nvaccel_iop=1 debug.xegfx_agdc=1 \
            "debug.nvaccel_xeflip=$want_flip" debug.nvaccel_surface_gpu_on=0; do
    [ "$(sysctl -n "${kv%=*}" 2>/dev/null || echo '')" = "${kv#*=}" ] || return 1
  done
  if [ "$#" -ge 2 ]; then want_gt="$2"; else want_gt="$(desired_gt_min)"; fi
  if [ -n "$want_gt" ] && cur_gt="$(sysctl -n debug.xegfx_gt_min 2>/dev/null)"; then
    [ "$cur_gt" = "$want_gt" ] || return 1
  fi
  return 0
}

emit_log() { local lf="$1"; shift; if [ -n "$lf" ]; then echo "$*" >> "$lf"; else echo "$*"; fi; }

arm_xeflip() {
  local lf="${1:-}" ggtt
  if has_boot_arg -xegfxnoflip; then emit_log "$lf" "$(date +%T) xeflip skipped (-xegfxnoflip)"; return 0; fi
  if [ "$(sysctl -n debug.nvaccel_xeflip 2>/dev/null || echo 0)" = "1" ]; then emit_log "$lf" "debug.nvaccel_xeflip: 1 (preset)"; return 0; fi
  if [ -n "$lf" ]; then sysctl -w debug.nvaccel_xeflip=1 >> "$lf" 2>&1; else sysctl -w debug.nvaccel_xeflip=1; fi \
    || { emit_log "$lf" "$(date +%T) WARNING: sysctl -w debug.nvaccel_xeflip=1 failed"; return 1; }
  ggtt="$(sysctl -n debug.nvaccel_xeflip_ggtt 2>/dev/null || true)"
  if [ -n "$ggtt" ]; then
    case "$ggtt" in
      [1-4]" slot(s)"*) ;;
      *) sysctl -w debug.nvaccel_xeflip=0 > /dev/null 2>&1 || true
         emit_log "$lf" "$(date +%T) WARNING: xeflip placed no GGTT slots ($ggtt); reverted to 0"; return 1 ;;
    esac
  fi
  return 0
}

cmd_daemon() {
  case "${1:-on}" in
    off)
      launchctl bootout system "$PLIST" 2>/dev/null || true
      rm -f "$PLIST"
      mkdir -p "$DESK" && touch "$DESK/autostart-off"
      echo "Autostart disabled." ;;
    on)
      require_legacy_prekms_guard "--daemon on" || return 1
      launchctl bootout system "$PLIST" 2>/dev/null || true
      mkdir -p "$DESK"; rm -f "$DESK/autostart-off"
      if [ "$SELF" != "$DESK/activate-gpu-desktop.sh" ]; then
        atomic_install_file "$SELF" "$DESK/activate-gpu-desktop.sh" 755 || die "Failed to install $DESK/activate-gpu-desktop.sh"
      else chmod 755 "$DESK/activate-gpu-desktop.sh"; fi
      if [ -f "$SCRIPT_DIR/nvmtl-allow.txt" ] && [ "$SCRIPT_DIR/nvmtl-allow.txt" != "$DESK/nvmtl-allow.txt" ]; then
        atomic_install_file "$SCRIPT_DIR/nvmtl-allow.txt" "$DESK/nvmtl-allow.txt" 644 || die "Failed to install $DESK/nvmtl-allow.txt"
      fi
      : > "$DESK/autostart-stdout.log"; : > "$DESK/autostart-stderr.log"
      cat > "$PLIST" <<'PEOF'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>org.flmh.xegfx-desktop</string>
  <key>AbandonProcessGroup</key><true/>
  <key>ProgramArguments</key><array>
    <string>/bin/bash</string><string>/Library/XeGfx/desktop/activate-gpu-desktop.sh</string><string>--autostart</string>
  </array>
  <key>RunAtLoad</key><true/>
  <key>StandardOutPath</key><string>/Library/XeGfx/desktop/autostart-stdout.log</string>
  <key>StandardErrorPath</key><string>/Library/XeGfx/desktop/autostart-stderr.log</string>
</dict></plist>
PEOF
      chown root:wheel "$PLIST" && chmod 644 "$PLIST"
      write_pending 0
      nvram xegfx-auto-pending=0 2>/dev/null || true
      nvram xeintelfb-starts=%00 2>/dev/null || true
      launchctl bootstrap system "$PLIST"
      echo "Autostart enabled ($PLIST). Undo: sudo bash $DESK/activate-gpu-desktop.sh --daemon off" ;;
    *) usage; exit 2 ;;
  esac
}

cmd_guard() {
  local g="$1" autostart="${2:-0}" base_h4="${3:-}" require_fresh="${4:-1}"
  local last starts=0 armed=0 confirmed=0 stable=0 static_stable=0 post_ticks=0 i now h4 delta kv want_flip=1 want_gt
  case "$autostart" in 0|1) ;; *) echo "ERROR: guard autostart must be 0 or 1 (got $autostart)" >&2; return 2 ;; esac
  export PATH=/usr/bin:/bin:/usr/sbin:/sbin
  has_boot_arg -xegfxnoflip && want_flip=0
  want_gt="$(desired_gt_min)"
  last="$(ws_pid)"
  if [ -z "$base_h4" ]; then
    base_h4="$(sysctl -n debug.nvaccel_iop_ok_h4 2>/dev/null || echo 0)"
  fi
  base_h4="${base_h4:-0}"
  echo "$(date +%T) guard started (WindowServer pid ${last:-none}, autostart=$autostart, base_h4=$base_h4, require_fresh=$require_fresh)" >> "$g"
  trap 'echo "$(date +%T) guard exiting on signal (restarts=$starts, armed=$armed, confirmed=$confirmed)" >> "$g"; exit 0' TERM INT
  for ((i = 1; i <= ${GUARD_TICKS:-600}; i++)); do
    if [ "$confirmed" -eq 1 ] && [ "$autostart" -eq 1 ]; then
      sleep 2
    else
      sleep 1
    fi
    now="$(ws_pid)"
    h4="$(sysctl -n debug.nvaccel_iop_ok_h4 2>/dev/null || echo 0)"
    h4="${h4:-0}"
    if [ -n "$now" ] && [ "$now" != "$last" ]; then
      if [ -n "$last" ]; then
        starts=$((starts + 1))
        echo "$(date +%T) WindowServer restart #$starts (pid $now, resetting base_h4=$h4)" >> "$g"
      fi
      last="$now"; base_h4="$h4"; require_fresh=1; armed=0; stable=0; static_stable=0
    fi
    if [ "$starts" -gt 2 ]; then
      echo "$(date +%T) CRASH LOOP detected" >> "$g"
      trap - TERM INT
      disarm_desktop "$autostart" "WindowServer crash loop"; return 0
    fi
    if [ "$confirmed" -eq 1 ]; then
      if [ "$autostart" -eq 1 ]; then
        post_ticks=$((post_ticks + 1))
        [ "$post_ticks" -ge "${GUARD_POST_CONFIRM_TICKS:-10}" ] && break
      fi
      continue
    fi

    delta=$((h4 - base_h4))
    if [ "$armed" -eq 0 ] && [ "$h4" -gt 0 ] && { [ "$delta" -gt 0 ] || [ "$require_fresh" -eq 0 ]; }; then
      if [ "$want_flip" -eq 0 ] || [ "$(sysctl -n debug.nvaccel_xeflip 2>/dev/null || echo 0)" = "1" ]; then
        echo "$(date +%T) verified pre-armed xeflip=$(sysctl -n debug.nvaccel_xeflip 2>/dev/null || echo 0) gt_min=$(sysctl -n debug.xegfx_gt_min 2>/dev/null || echo '?') (iop_ok_h4=$h4, delta=$delta)" >> "$g"
      else
        if ! arm_xeflip "$g"; then
          want_flip=0; echo "$(date +%T) xeflip unavailable; confirming in copy mode (iop_ok_h4=$h4, delta=$delta)" >> "$g"
        fi
        for kv in debug.nvaccel_surface_gpu_on=0 ${want_gt:+"debug.xegfx_gt_min=$want_gt"}; do
          sysctl -n "${kv%=*}" >/dev/null 2>&1 || continue
          [ "$(sysctl -n "${kv%=*}" 2>/dev/null || echo '')" = "${kv#*=}" ] || \
            sysctl -w "$kv" >> "$g" 2>&1 || echo "$(date +%T) WARNING: sysctl -w $kv failed" >> "$g"
        done
        [ "$want_flip" -eq 1 ] && echo "$(date +%T) armed fallback xeflip + switches (iop_ok_h4=$h4, delta=$delta)" >> "$g"
      fi
      armed=1; stable=0; static_stable=0
      [ "$autostart" -eq 0 ] && { confirmed=1; continue; }
    fi

    if [ "$autostart" -eq 1 ]; then
      if [ "$armed" -eq 1 ] && [ -n "$now" ] && [ "$h4" -gt 0 ] && [ "$delta" -gt 0 ] && gpu_switches_ok "$want_flip" "$want_gt"; then
        stable=$((stable + 1))
        if [ "$stable" -ge 10 ]; then
          if [ ! -e "$DESK/autostart-off" ]; then
            write_pending 0; nvram xegfx-auto-pending=0 2>/dev/null || true
            alog "Confirmed OK (pid=$now, stable=${stable}s, iop_ok_h4=$h4, delta=$delta, xeflip=$(sysctl -n debug.nvaccel_xeflip 2>/dev/null || echo '?'), surface_gpu_on=0, gt_min=$(sysctl -n debug.xegfx_gt_min 2>/dev/null || echo '?'))"
          fi
          confirmed=1
        fi
      elif [ "$require_fresh" -eq 0 ] && [ "$armed" -eq 1 ] && [ -n "$now" ] && [ "$h4" -gt 0 ] && gpu_switches_ok "$want_flip" "$want_gt"; then
        stable=0
        static_stable=$((static_stable + 1))
        if [ "$static_stable" -ge 10 ]; then
          if [ ! -e "$DESK/autostart-off" ]; then
            write_pending 0; nvram xegfx-auto-pending=0 2>/dev/null || true
            alog "Static desktop unchanged (no fresh redraw observed; pid=$now, stable=${static_stable}s, iop_ok_h4=$h4, base_h4=$base_h4, xeflip=$(sysctl -n debug.nvaccel_xeflip 2>/dev/null || echo '?'))"
          fi
          confirmed=1
        fi
      else
        stable=0; static_stable=0
      fi
      if [ "$confirmed" -eq 0 ] && { { [ "$i" -eq "${GUARD_TIMEOUT_IDLE:-90}" ] && [ "$stable" -eq 0 ] && [ "$static_stable" -eq 0 ]; } || [ "$i" -eq "${GUARD_TIMEOUT_MAX:-100}" ]; }; then
        trap - TERM INT
        if [ "$h4" -gt 0 ] && [ "$delta" -le 0 ]; then
          disarm_desktop 1 "GPU desktop did not confirm fresh presentment within ${i}s (stale iop_ok_h4=$h4, base_h4=$base_h4, delta=$delta)"
        else
          disarm_desktop 1 "GPU desktop did not confirm within ${i}s (armed=$armed, iop_ok_h4=$h4, delta=$delta)"
        fi
        return 1
      fi
    fi
  done
  trap - TERM INT
  echo "$(date +%T) guard finished cleanly (restarts=$starts, armed=$armed, confirmed=$confirmed)" >> "$g"
}

do_activate() {
  local autostart="${1:-0}" ts done_s rc nmx_ok=0 i old now h4_now want_gt want_fbcapex
  require_legacy_prekms_guard "activate" || return 1
  [ "$(sysctl -n kern.safeboot 2>/dev/null || echo 0)" = "0" ] || { echo "In Safe Mode (-x). Reboot to Normal Mode first." >&2; exit 1; }
  [ ! -e "$EXT_XEGFX" ] || { echo "ERROR: XeGfx.kext is in /Library/Extensions! Run setup-all.sh first." >&2; exit 2; }

  ts="$(date +%Y%m%d-%H%M%S)"; R="$DESK/reports/activate-$ts"; mkdir -p "$R"
  if [ "$autostart" -eq 1 ] && command -v dmesg >/dev/null 2>&1; then dmesg > "$R/early-dmesg.txt" 2>/dev/null || true; fi
  exec > >(tee "$R/activate.log") 2>&1
  echo "=== Activating XeGfx Metal Desktop @ $ts ==="
  [ -f "$LLVM_DYLIB" ] || die "Missing libLLVM.dylib in NVMTLDriver.bundle"
  sysctl -n debug.xegfx_stage >/dev/null 2>&1 || loaded 'org\.watchthelight\.XeGfx' || kmutil load -b org.watchthelight.XeGfx > "$R/kmutil-load.log" 2>&1 || die "Failed to load org.watchthelight.XeGfx"
  sysctl -w debug.xegfx_wdog=60 > /dev/null 2>&1 || true

  done_s="$(sysctl -n debug.xegfx_stage 2>/dev/null || echo 0)"
  echo "Current debug.xegfx_stage = $done_s"
  if [ "$done_s" -lt 7 ]; then
    echo "  running stages $((done_s + 1))..7 ..."
    sysctl -w debug.xegfx_stage=7 > "$R/stage7.out" 2>&1; rc=$?
    sysctl -b debug.xegfx_log > "$R/stage7-xegfx.log" 2>&1 || true
    done_s="$(sysctl -n debug.xegfx_stage 2>/dev/null || echo 0)"
    if [ "$rc" -ne 0 ] || [ "$done_s" -lt 7 ]; then
      tail -30 "$R/stage7-xegfx.log"; die "stage bring-up FAILED at stage $done_s (results: $(results))"
    fi
    echo "  stages 1..7: OK"
  fi

  for ((i = 1; i <= 100; i++)); do
    case "$(ioreg -r -c NMXAccel -d 1 2>/dev/null || true)" in *NMXAccel*) nmx_ok=1; break ;; esac
    sleep 0.05
  done
  [ "$nmx_ok" -eq 1 ] || die "NMXAccel did not attach after stage 7"
  sysctl -n debug.xegfx_agdc >/dev/null 2>&1 || loaded 'org\.watchthelight\.XeGfxAGDC' || die "XeGfxAGDC is not loaded"

  echo "== Arming AGDC & GT floor =="
  ensure_sysctl debug.xegfx_agdc 1
  for ((i = 1; i <= 60; i++)); do [ "$(sysctl -n debug.xegfx_agdc 2>/dev/null)" = "1" ] && break; sleep 0.05; done
  [ "$(sysctl -n debug.xegfx_agdc 2>/dev/null)" = "1" ] || die "debug.xegfx_agdc did not reach 1"
  ensure_sysctl debug.xegfx_agdc_k5 1
  want_fbcapex="$(desired_fbcapex)"
  sysctl -n debug.xegfx_agdc_fbcapex >/dev/null 2>&1 && ensure_sysctl debug.xegfx_agdc_fbcapex "$want_fbcapex"
  ensure_sysctl debug.nvaccel_surface_gpu_on 0
  want_gt="$(desired_gt_min)"
  [ -n "$want_gt" ] && sysctl -n debug.xegfx_gt_min >/dev/null 2>&1 && ensure_sysctl debug.xegfx_gt_min "$want_gt"

  for ((i = 1; i <= 150; i++)); do intel_display_ready && break; sleep 0.1; done
  intel_display_ready || echo "WARNING: XeGfxIntelFramebuffer does not own display0 (xeintelfb-starts=$(nvram xeintelfb-starts 2>/dev/null | cut -f2))."
  clear_fb_guard_if_ready

  echo "== Arming scanout pipe & IOP =="
  h4_now="$(sysctl -n debug.nvaccel_iop_ok_h4 2>/dev/null || echo 0)"
  if [ "${h4_now:-0}" -eq 0 ] || [ "$(sysctl -n debug.nvaccelfb 2>/dev/null || echo 0)" != "1" ]; then sw debug.nvaccelfb=3; fi
  [ "$(sysctl -n debug.nvaccelfb 2>/dev/null)" = "1" ] || die "Accelerator not armed (debug.nvaccelfb=$(sysctl -n debug.nvaccelfb 2>/dev/null))"
  ensure_sysctl debug.nvaccel_iop 1

  if [ -f "$SCRIPT_DIR/nvmtl-allow.txt" ]; then
    if [ ! -f "$ALLOW" ] || ! cmp -s "$SCRIPT_DIR/nvmtl-allow.txt" "$ALLOW"; then
      atomic_install_file "$SCRIPT_DIR/nvmtl-allow.txt" "$ALLOW" 644 && chown root:wheel "$ALLOW" || die "Could not install $ALLOW"
    fi
  elif [ ! -f "$ALLOW" ]; then die "Missing $SCRIPT_DIR/nvmtl-allow.txt and $ALLOW"; fi

  h4_now="$(sysctl -n debug.nvaccel_iop_ok_h4 2>/dev/null || echo 0)"
  local ws_restarted=1 h4_base="$h4_now"
  if [ "$autostart" -eq 1 ] && [ "${h4_now:-0}" -gt 0 ]; then
    ws_restarted=0
    echo "WindowServer already presenting on Intel Metal (iop_ok_h4=$h4_now); skipping WindowServer restart."
    arm_xeflip || echo "WARNING: xeflip unavailable; continuing in copy mode"
  else
    if [ "$autostart" -eq 0 ]; then
      arm_xeflip || echo "WARNING: pre-arming xeflip deferred; continuing in copy mode"
      echo "All GPU switches armed. Restarting WindowServer in 5 seconds..."; sleep 5; sync
      old="$(ws_pid)"
      launchctl kickstart -k system/com.apple.WindowServer 2>/dev/null || killall WindowServer 2>/dev/null || true
    else
      local cu boot_flag="${LOGIN_BOOT_FLAG:-/var/run/com.apple.loginwindow.didRunThisBoot}"
      if cu="$(logged_in_user)"; then
        write_pending 0; nvram xegfx-auto-pending=0 2>/dev/null || true
        alog "User $cu logged in during GPU bring-up; skipping WindowServer kickstart to avoid loginwindow wedge"
        return 0
      fi
      # Allow the respawned loginwindow to run macOS autoLoginUser into the new Metal WindowServer.
      [ -e "$boot_flag" ] && rm -f "$boot_flag" 2>/dev/null || true
      echo "All GPU switches armed. Handing off WindowServer..."
      # Kill pre-Metal WindowServer immediately (SIGKILL) instead of waiting 5s on launchd's
      # SIGTERM timeout, which previously let autoLoginUser drop root mid-wait and wedge loginwindow.
      old="$(ws_pid)"
      if [ -n "$old" ]; then
        kill -9 "$old" 2>/dev/null || true
        for ((i = 1; i <= 20; i++)); do
          kill -0 "$old" 2>/dev/null || break
          sleep 0.05
        done
      fi
      # Avoid `launchctl kickstart -k` right after SIGKILL: if launchd already queued or
      # respawned WindowServer during its throttle window, `-k` kills the 0ms replacement
      # and triggers a second full 10s ThrottleInterval penalty.
      now="$(ws_pid)"
      if [ -z "$now" ] || [ "$now" = "$old" ]; then
        launchctl kickstart system/com.apple.WindowServer 2>/dev/null || true
      fi
    fi
    for ((i = 1; i <= 100; i++)); do
      now="$(ws_pid)"; [ -n "$now" ] && [ "$now" != "$old" ] && break; sleep 0.05
    done
    if [ "$autostart" -eq 1 ]; then
      arm_xeflip || echo "WARNING: pre-arming xeflip deferred; continuing in copy mode"
    else
      nohup bash "$SELF" --guard "$R/guard.log" 0 "$h4_base" "$ws_restarted" > /dev/null 2>&1 < /dev/null & disown
    fi
  fi
  if [ "$autostart" -eq 1 ]; then
    cmd_guard "$R/guard.log" 1 "$h4_base" "$ws_restarted"
  fi
}

cmd_autostart() {
  local i cu
  export PATH=/usr/bin:/bin:/usr/sbin:/sbin
  if [ -e "$DESK/autostart-off" ]; then clear_fb_guard_if_ready; alog "autostart-off present; skipping"; return 0; fi
  [ "$(sysctl -n kern.safeboot 2>/dev/null || echo 0)" = "0" ] || { alog "Safe Mode; skipping"; return 0; }
  has_boot_arg -xegfxnoauto && { alog "boot-arg -xegfxnoauto; skipping"; return 0; }
  has_boot_arg -xeintelfboff && { alog "boot-arg -xeintelfboff; skipping"; return 0; }
  if [ "${FORCE_LEGACY_PREKMS:-0}" != "1" ] && kms_stack_active; then
    alog "KMS display stack active (-xedisp=1 or XeGfxDisplay loaded); skipping legacy pre-KMS autostart"
    return 0
  fi
  if [ "$(read_pending)" = "1" ]; then
    clear_fb_guard_if_ready; disarm_desktop 1 "Previous boot left boot-pending=1"; return 0
  fi
  # Wait for WindowServer to open XeGfxIntelFramebuffer (display0) BEFORE stage 7 attaches NMXAccel.
  for ((i = 1; i <= ${PREFLIGHT_TICKS:-300}; i++)); do
    if legacy_display_only; then
      alog "IONDRVFramebuffer owns display0 (XeGfxIntelFB backed off; reboot after --daemon on); skipping"; return 0
    fi
    pgrep -x WindowServer > /dev/null && intel_display_ready && break
    sleep 0.1
  done
  intel_display_ready || { alog "Preflight timed out waiting for XeGfxIntelFramebuffer display0; skipping"; return 0; }
  if cu="$(logged_in_user)"; then alog "User $cu already logged in; skipping auto restart"; return 0; fi
  write_pending 1
  alog "Launching GPU desktop activation"
  if ! ( do_activate 1 ) >> "$DESK/autostart.log" 2>&1; then
    disarm_desktop 1 "activate-gpu-desktop.sh failed"; return 1
  fi
}

if [ "${BASH_SOURCE[0]}" = "$0" ]; then
  _args=()
  for _a in "$@"; do
    case "$_a" in
      -h|--help) usage; exit 0 ;;
      --force-legacy-prekms) FORCE_LEGACY_PREKMS=1 ;;
      *) _args+=("$_a") ;;
    esac
  done
  set -- "${_args[@]+"${_args[@]}"}"
  [ "$(id -u)" -eq 0 ] || { echo "Run with sudo: sudo bash $0 $*" >&2; exit 2; }
  case "${1:-}" in
    "")          do_activate 0 ;;
    --daemon)    cmd_daemon "${2:-on}" ;;
    --autostart) cmd_autostart ;;
    --guard)     cmd_guard "${2:?guard log required}" "${3:-0}" "${4:-}" "${5:-1}" ;;
    *)           usage; exit 2 ;;
  esac
fi
