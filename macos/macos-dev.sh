#!/bin/bash
# macos-dev.sh -- Native macOS Tahoe 26 dev/telemetry/deploy CLI for HUAWEI MateBook 14 2024 (FLMH-XX-PCB)
set -euo pipefail
export LC_ALL=C

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
CI_DIR="$REPO_ROOT/ci_wifi_repo"
DIST_DIR="$CI_DIR/dist"
BASELINE_JSON="$CI_DIR/baseline_undef_symbols.json"
GH_REPO="blackrion/hackintosh-matebook14-tahoe"
ARTIFACT_NAME="AirportItlwm-Tahoe-FLMH-AX201"
ESP_MNT="/Volumes/OC_ESP"

if [ -f "$SCRIPT_DIR/_lib.sh" ]; then
  # shellcheck source=_lib.sh
  source "$SCRIPT_DIR/_lib.sh"
fi

usage() {
  cat <<'EOF'
Usage:
  bash macos/macos-dev.sh status | doctor | manifest | logs [minutes] | stream | build-wifi
  bash macos/macos-dev.sh smooth [report|bench [s]|display [points-w] [--session]]   desktop frame-pacing KPI
  bash macos/macos-dev.sh nmtrust <status|sync|arm-step1|on|off> [args...]
  bash macos/macos-dev.sh stage-s0ix-usb --stage <1|2|3> --out <usb_or_dir> [options]
  bash macos/macos-dev.sh fetch-ci <run_id> [--commit <sha>] [--artifact <name>]
  sudo bash macos/macos-dev.sh mount-esp | verify-esp [--allow-dirty]
  sudo bash macos/macos-dev.sh deploy-wifi [options]
  sudo bash macos/macos-dev.sh legacy-deploy-xegfx [--force-legacy-prekms] [options]
    (Track-1 pre-KMS XeGfx 0.0.48 rescue only; refuses active KMS unless forced)
    --expected-run <id> | --expected-commit <sha> | --expected-revision <rev>
    --expected-uuid <uuid> | --expected-sha256 <hex> | --expected-running-uuid <id>
    --expected-disk-sha256 <hex> | --allow-drift | --force-legacy-prekms
EOF
}

need_val() { [ "$2" -ge 2 ] || { echo "ERROR: $1 requires a value" >&2; exit 2; }; }

require_legacy_prekms_guard() {
  flmh_guard_legacy_prekms "${1:-legacy-deploy-xegfx}" \
    "deploys legacy Track-1 pre-KMS XeGfx 0.0.48 and would overwrite active KMS XeGfx 0.0.44 on OC_ESP" \
    "${2:-${FORCE_LEGACY_PREKMS:-0}}"
}

format_kms_late_cumulative() {
  local late="$1" pipe="$2"
  case "$late" in
    ''|*[!0-9]*) printf '%s' "n/a"; return 0 ;;
  esac
  case "$pipe" in
    ''|*[!0-9]*) printf '%s/n/a n/a' "$late"; return 0 ;;
  esac
  if [ "$pipe" -eq 0 ]; then
    if [ "$late" -eq 0 ]; then
      printf '0/0 n/a (no presents)'
    else
      printf '%s/0 n/a (counter mismatch)' "$late"
    fi
  else
    awk -v l="$late" -v p="$pipe" 'BEGIN{printf "%s/%s (%.1f%%)", l, p, (l*100.0)/p}'
  fi
}

cmd_status() {
  echo "=== System ==="; sw_vers
  echo "boot-args: $(nvram boot-args 2>/dev/null || echo '(unreadable)')"
  local loaded_kexts l1_amfi l1_audio l2_kms l2_media l3_awdl l3_sleep l3_ec l4_man nmt_r nmt_h
  loaded_kexts="$(kmutil showloaded --list-only 2>/dev/null || true)"
  if printf '%s\n' "$loaded_kexts" | grep -q 'NMTrust'; then
    nmt_r="$(sysctl -n debug.nmtrust_routed 2>/dev/null || echo '?')"
    nmt_h="$(sysctl -n debug.nmtrust_hashes 2>/dev/null || echo '?')"
    l1_amfi="native AMFI (NMTrust routed=${nmt_r} hashes=${nmt_h})"
  elif printf '%s\n' "$loaded_kexts" | grep -q 'AMFIPass'; then
    l1_amfi="AMFIPass rollback"
  else
    l1_amfi="unknown"
  fi
  if printf '%s\n' "$loaded_kexts" | grep -q 'SimpleHDA'; then
    l1_audio="SimpleHDA (SSV intact)"
  elif printf '%s\n' "$loaded_kexts" | grep -q 'VoodooHDA'; then
    l1_audio="VoodooHDA rollback"
  else
    l1_audio="unknown"
  fi
  l2_kms="$(kms_stack_active && echo "active i915 KMS (XeGfxDisplay)" || echo "pre-KMS / fallback")"
  l2_media="$(ioreg -r -c XeGfxResident -d 1 2>/dev/null | sed -n 's/.*"media-gt-on"=\([0-9]*\).*/\1/p' | head -n 1)"
  if [ "$l2_media" = "1" ]; then
    l2_media="Media GT1 ON (4-codec VT HW decode)"
  elif [ "$l2_media" = "0" ]; then
    l2_media="Media GT1 fused/off"
  else
    l2_media="Media GT1 n/a"
  fi
  l3_awdl="$(ifconfig awdl0 >/dev/null 2>&1 && echo "awdl0 present" || echo "no awdl0 (AirportItlwm baseline)")"
  l3_ec="$(printf '%s\n' "$loaded_kexts" | grep -q 'ECEnabler' && echo "ECEnabler loaded (legacy)" || echo "EC 8-bit NoLock (no ECEnabler)")"
  l3_sleep="$(pmset -g 2>/dev/null | awk '/SleepDisabled/{print ($2=="1"?"disablesleep=1 (daily safe)":"sleep enabled"); exit}')"
  echo ""; echo "=== 4-Layer White-Mac Alignment ==="
  printf "  %-34s = %s | %s\n" "L1 Sealed Base (SSV/AMFI/Audio)" "$l1_amfi" "$l1_audio"
  printf "  %-34s = %s | %s\n" "L2 Thin Kernel + Userspace" "$l2_kms" "${l2_media:-Media GT1 n/a}"
  printf "  %-34s = %s | %s | %s\n" "L3 Protocol (Net/EC/S0ix)" "$l3_awdl" "$l3_ec" "${l3_sleep:-unknown}"
  if [ -f "$REPO_ROOT/docs/manifest.json" ]; then
    l4_man="$(/usr/bin/python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); sv=d.get("schema_version"); up=len(d.get("upstreams",{})); pa=sum(len(v) for v in d.get("patches",{}).values()); print("schema v%s (%d upstreams, %d patches)" % (sv, up, pa))' "$REPO_ROOT/docs/manifest.json" 2>/dev/null || echo "present")"
    printf "  %-34s = docs/manifest.json %s\n" "L4 Source-of-Truth Manifest" "$l4_man"
  fi
  local kms_pipe k val first_line rest line
  local -a sysctl_keys
  kms_pipe="$(sysctl -n debug.xegfxaccel_pipe_perform 2>/dev/null || true)"
  echo ""; echo "=== XeGfx / Metal / Display Sysctls ==="
  if [ -n "$kms_pipe" ]; then
    sysctl_keys=(debug.xegfx_stage debug.xegfx_gt_act debug.xegfx_gt_min \
                 debug.xegfx_surf_sync debug.xegfxaccel_surface_gpu_on \
                 debug.xegfxaccel_pipe_perform debug.xegfx_shmem)
  else
    sysctl_keys=(debug.xegfx_stage debug.xegfx_gt_act debug.xegfx_gt_min debug.nvaccelfb \
                 debug.nvaccel_xeflip debug.nvaccel_xeflip_flips debug.nvaccel_xeflip_copied \
                 debug.nvaccel_surface_gpu_on debug.xeintelfb_brightness)
  fi
  for k in "${sysctl_keys[@]}"; do
    val="$(sysctl -n "$k" 2>/dev/null || echo '<unset>')"
    if [[ "$val" == *$'\n'* ]]; then
      first_line="${val%%$'\n'*}"
      rest="${val#*$'\n'}"
      printf "  %-34s = %s\n" "$k" "$first_line"
      while IFS= read -r line; do
        printf "  %-34s   %s\n" "" "$line"
      done <<< "$rest"
    else
      printf "  %-34s = %s\n" "$k" "$val"
    fi
  done
  local xegfx_gt xegfx_mem kms_late kms_boosts kms_mark kms_ccs kms_to kms_t4 late_pct wired_gib ws_stat
  xegfx_gt="$(sysctl -n debug.xegfx_gt 2>/dev/null || echo '<unset>')"
  xegfx_mem="$(sysctl -n debug.xegfx_mem 2>/dev/null || echo '<unset>')"
  wired_gib="$(vm_stat 2>/dev/null | awk '/page size of/{ps=$8} /Pages wired down/{gsub(/\./,"",$4); if(ps>0) printf "%.2f GiB", ($4*ps)/1073741824; else print "n/a"}' || echo 'n/a')"
  ws_stat="$(ps -Ao pcpu,rss,comm 2>/dev/null | awk '!s && /WindowServer$/{printf "%.1f%% CPU, %.2f GiB RSS", $1, $2/1048576; s=1}' || true)"
  echo ""; echo "=== KMS Runtime Health & Memory ==="
  printf "  %-34s = %s\n" "debug.xegfx_gt" "$xegfx_gt"
  printf "  %-34s = %s\n" "debug.xegfx_mem" "$xegfx_mem"
  printf "  %-34s = %s\n" "Kernel Wired RAM (vm_stat)" "${wired_gib:-n/a}"
  [ -n "$ws_stat" ] && printf "  %-34s = %s\n" "WindowServer" "$ws_stat"
  if [ -n "$kms_pipe" ]; then
    kms_late="$(sysctl -n debug.xegfxaccel_iop_xe_late 2>/dev/null || echo 'n/a')"
    kms_boosts="$(sysctl -n debug.xegfxaccel_iop_xe_boosts 2>/dev/null || echo 'n/a')"
    kms_mark="$(sysctl -n debug.xegfxaccel_iop_xe_mark_last_us 2>/dev/null || echo 'n/a')"
    kms_ccs="$(sysctl -n debug.xegfxaccel_iop_xe_ccs_frames 2>/dev/null || echo 'n/a')"
    kms_t4="$(sysctl -n debug.xegfxaccel_iop_xe_tile4_frames 2>/dev/null || echo 'n/a')"
    kms_to="$(sysctl -n debug.xegfxaccel_surface_gpu_timeouts 2>/dev/null || echo 'n/a')"
    late_pct="$(format_kms_late_cumulative "$kms_late" "$kms_pipe")"
    printf "  %-34s = %s (cumulative presents)\n" "debug.xegfxaccel_pipe_perform" "$kms_pipe"
    printf "  %-34s = %s [cumulative driver mark-wait > thresh, not scanout]\n" "debug.xegfxaccel_iop_xe_late" "$late_pct"
    printf "  %-34s = %s (cumulative GT boosts)\n" "debug.xegfxaccel_iop_xe_boosts" "$kms_boosts"
    if [ "$kms_mark" = "n/a" ]; then
      printf "  %-34s = n/a (last driver composite-mark wait, not scanout)\n" "debug.xegfxaccel_iop_xe_mark_last_us"
    else
      printf "  %-34s = %s us (last driver composite-mark wait, not scanout)\n" "debug.xegfxaccel_iop_xe_mark_last_us" "$kms_mark"
    fi
    printf "  %-34s = %s (tile4=%s, cumulative)\n" "debug.xegfxaccel_iop_xe_ccs_frames" "$kms_ccs" "$kms_t4"
    printf "  %-34s = %s (cumulative)\n" "debug.xegfxaccel_surface_gpu_timeouts" "$kms_to"
  fi
  echo ""; echo "=== AuxKC XeGfx Kexts & Metal Allowlist ==="
  kmutil inspect -a x86_64 -A /Library/KernelCollections/AuxiliaryKernelExtensions.kc 2>/dev/null \
    | grep -E 'XeGfx|watchthelight' || echo "  (kmutil inspect unavailable or no XeGfx entries)"
  if [ -f /Library/GPUBundles/xemtl-allow.txt ]; then
    /usr/bin/python3 "$SCRIPT_DIR/check_invariants.py" nvmtl-allow /Library/GPUBundles/xemtl-allow.txt || true
    if ! diff -q <(grep -Ev '^[[:space:]]*(#|$)' "$SCRIPT_DIR/nvmtl-allow.txt") <(grep -Ev '^[[:space:]]*(#|$)' /Library/GPUBundles/xemtl-allow.txt) >/dev/null 2>&1; then
      echo "  [WARN] Active rules in /Library/GPUBundles/xemtl-allow.txt differ from repo macos/nvmtl-allow.txt"
    fi
  else
    /usr/bin/python3 "$SCRIPT_DIR/check_invariants.py" nvmtl-allow "$SCRIPT_DIR/nvmtl-allow.txt" --live /Library/GPUBundles/nvmtl-allow.txt || true
  fi
  echo ""; echo "=== Shader Cache Health ==="
  local me_user cache_bad=0 cache_p cache_owner cache_mode
  me_user="$(id -un)"
  for cache_p in "$HOME/.cache/mesa_shader_cache" "$HOME/.cache/mesa_shader_cache_db" "$HOME/.cache/mesa_shader_cache_sf" \
                 "$HOME/Library/Caches/xemtl/aircache" "$HOME/Library/Caches/xemtl/spvcache" \
                 "$HOME/Library/Caches/nvmtl/aircache" "$HOME/Library/Caches/nvmtl/spvcache"; do
    [ -e "$cache_p" ] || [ -L "$cache_p" ] || continue
    cache_owner="$(stat -f '%Su:%Sg' "$cache_p" 2>/dev/null || echo '?')"
    cache_mode="$(stat -f '%Lp' "$cache_p" 2>/dev/null || echo '?')"
    if [ ! -d "$cache_p" ] || [ ! -w "$cache_p" ] || { [ "$(id -u)" -ne 0 ] && [ "${cache_owner%%:*}" != "$me_user" ]; } || \
       { [ -e "$cache_p/index" ] && [ ! -w "$cache_p/index" ]; }; then
      echo "  WARN: $cache_p unwritable or wrong owner ($cache_owner mode $cache_mode) -- fix: sudo chown -R $me_user:$(id -gn) \"$cache_p\""
      cache_bad=1
    fi
  done
  [ "$cache_bad" -eq 0 ] && echo "  OK: Mesa, XeMTL & NVMTL user shader caches writable ($me_user)"
  echo ""; echo "=== Network Interfaces (en0..en4) ==="
  for iface in en0 en1 en2 en3 en4; do
    ifconfig "$iface" >/dev/null 2>&1 || continue
    echo "--- $iface ---"
    ifconfig "$iface" 2>/dev/null | grep -E 'flags=|ether |inet |status:|media:' || true
  done
  echo ""; echo "=== Battery, Power Policy, Trackpad & Bluetooth ==="
  pmset -g batt 2>/dev/null || true
  local pm_dis pm_slp
  pm_dis="$(pmset -g 2>/dev/null | awk '/SleepDisabled/{print $2; exit}')"
  pm_slp="$(pmset -g 2>/dev/null | awk '$1=="sleep"{print $2; exit}')"
  echo "  OS Sleep Policy       : SleepDisabled=${pm_dis:-unknown}, sleep=${pm_slp:-unknown} (daily policy keeps disablesleep=1)"
  if [ "${pm_dis:-}" != "1" ]; then
    echo "  [WARN] SleepDisabled=${pm_dis:-unknown} != 1 -- violates AGENTS.md S0ix safety guardrail! Fix: sudo pmset -a sleep 0 disablesleep 1"
  fi
  echo "  Idle Residency (PC6)  : unknown here (run 'sudo bash macos/perf-kpi.sh' to measure; idle != sleep support)"
  echo "  Standby / Wake Resume : S0ix stack on the formal EFI (S0ixStandby 0.8.2-flmh, SSDT-LIDWAKE, xegfx.s0ix_pm=1); daily disablesleep=1 until PC10/SLP_S0 > 0% (issue #27)"
  ioreg -r -c VoodooI2CHIDDevice -d 1 2>/dev/null | grep -E 'VoodooI2CHIDDevice|name|Product|VendorID' | head -12 || echo "  (VoodooI2CHIDDevice not loaded)"
  ioreg -r -c IOUSBHostDevice -l 2>/dev/null | grep -E '"idVendor" = 32903|"idProduct" = 38|IntelBluetoothFirmware' | head -8 || true
  system_profiler SPBluetoothDataType 2>/dev/null | grep -E 'State:|Chipset:|Address:|Firmware Version:' | head -8 || true
  echo ""; echo "=== AirportItlwm X-Ray IORegistry Telemetry ==="
  ioreg -l -w0 2>/dev/null | grep -E 'Latitude(Airport|WiFi|Join|WCL|Eapol|Tx|AWDLPrivateRevision)' | head -80 \
    || echo "  (no Latitude* Wi-Fi telemetry found in IORegistry)"
}

cmd_logs() {
  /usr/bin/log show --info --debug --last "${1:-3}m" --style compact \
    --predicate 'processID == 0 AND (eventMessage CONTAINS[c] "itlwm" OR eventMessage CONTAINS[c] "iwx" OR eventMessage CONTAINS[c] "eapol" OR eventMessage CONTAINS[c] "80211" OR eventMessage CONTAINS[c] "xegfx" OR eventMessage CONTAINS[c] "xeintelfb")'
}

cmd_stream() {
  echo "Streaming live kernel Wi-Fi logs (Ctrl+C to stop)..."
  /usr/bin/log stream --info --debug --style compact \
    --predicate 'processID == 0 AND (eventMessage CONTAINS[c] "itlwm" OR eventMessage CONTAINS[c] "iwx" OR eventMessage CONTAINS[c] "eapol" OR eventMessage CONTAINS[c] "80211")'
}

cmd_manifest() {
  /usr/bin/python3 "$SCRIPT_DIR/check_invariants.py" manifest "$REPO_ROOT"
}

cmd_nmtrust() {
  local sub="${1:-status}"
  shift || true
  case "$sub" in
    sync) exec bash "$SCRIPT_DIR/nmtrust-sync.sh" "$@" ;;
    status|arm-step1|on|off) exec bash "$SCRIPT_DIR/nmtrust-ctl.sh" "$sub" "$@" ;;
    -h|--help) echo "Usage: bash $0 nmtrust <status|sync|arm-step1|on|off> [args...]" >&2; return 0 ;;
    *) echo "ERROR: Unknown nmtrust subcommand: $sub" >&2; return 2 ;;
  esac
}

cmd_stage_s0ix_usb() {
  exec bash "$SCRIPT_DIR/stage-s0ix-usb.sh" "$@"
}

cmd_doctor() {
  local fails=0 warns=0 loaded_kexts shmem_line want_contig live_contig live_slow kms_to pm_dis nmt_r nmt_h
  ok()   { printf "  [OK]   %s\n" "$*"; }
  warn() { printf "  [WARN] %s\n" "$*"; warns=$((warns + 1)); }
  fail() { printf "  [FAIL] %s\n" "$*"; fails=$((fails + 1)); }

  echo "=== FLMH 4-Layer Architecture Doctor ==="
  if [ -f "$REPO_ROOT/docs/manifest.json" ] && /usr/bin/python3 "$SCRIPT_DIR/check_invariants.py" manifest "$REPO_ROOT" >/dev/null 2>&1; then
    ok "L4 Manifest & patch/SHA/OpenCore parity (docs/manifest.json)"
  else
    fail "L4 Manifest check failed (run: python3 macos/check_invariants.py manifest .)"
  fi

  loaded_kexts="$(kmutil showloaded --list-only 2>/dev/null || true)"
  if printf '%s\n' "$loaded_kexts" | grep -q 'NMTrust'; then
    nmt_r="$(sysctl -n debug.nmtrust_routed 2>/dev/null || echo 0)"
    nmt_h="$(sysctl -n debug.nmtrust_hashes 2>/dev/null || echo 0)"
    if [ "$nmt_r" = "2" ] && [ "${nmt_h:-0}" -ge 1 ]; then
      ok "L1 Native AMFI active via NMTrust (routed=$nmt_r hashes=$nmt_h)"
    else
      warn "L1 NMTrust loaded but routed=$nmt_r hashes=$nmt_h (expected routed=2, hashes>=1)"
    fi
  else
    warn "L1 NMTrust not loaded (running rollback AMFIPass or non-Tahoe host)"
  fi
  if printf '%s\n' "$loaded_kexts" | grep -q 'SimpleHDA'; then
    ok "L1 SimpleHDA active (SSV intact)"
  else
    warn "L1 SimpleHDA not loaded"
  fi

  if kms_stack_active; then
    local stage; stage="$(sysctl -n debug.xegfx_stage 2>/dev/null || echo 0)"
    kms_to="$(sysctl -n debug.xegfxaccel_surface_gpu_timeouts 2>/dev/null || echo n/a)"
    if [ "$stage" = "7" ] && [ "$kms_to" = "0" ]; then
      ok "L2 Active i915 KMS healthy (stage=7, surface_gpu_timeouts=0)"
    else
      warn "L2 Active i915 KMS state unexpected (stage=$stage, surface_gpu_timeouts=$kms_to)"
    fi
  else
    warn "L2 Active i915 KMS not detected (-xedisp=1 / XeGfxDisplay absent)"
  fi

  want_contig="$(/usr/bin/python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get("layers",{}).get("L2_thin_kernel_userspace",{}).get("shmem_contig_default_pages",""))' "$REPO_ROOT/docs/manifest.json" 2>/dev/null || true)"
  shmem_line="$(sysctl -n debug.xegfx_shmem 2>/dev/null || true)"
  if [ -n "$shmem_line" ] && [ -n "$want_contig" ]; then
    live_contig="$(printf '%s\n' "$shmem_line" | awk '/contig_max/{for(i=1;i<=NF;i++) if($i=="contig_max") print $(i+1); exit}')"
    live_slow="$(printf '%s\n' "$shmem_line" | awk '/slow/{for(i=1;i<=NF;i++) if($i=="slow") print $(i+1); exit}')"
    if [ "$live_contig" = "$want_contig" ]; then
      ok "L2 Shmem contig_max=$live_contig matches manifest (slow=${live_slow:-0})"
    else
      warn "L2 Shmem contig_max=${live_contig:-?} != manifest ${want_contig} (fix live: sudo sysctl debug.xegfx_shmem_contig=${want_contig})"
    fi
  fi

  if [ -f /Library/GPUBundles/xemtl-allow.txt ]; then
    if /usr/bin/python3 "$SCRIPT_DIR/check_invariants.py" nvmtl-allow "$SCRIPT_DIR/nvmtl-allow.txt" --live /Library/GPUBundles/xemtl-allow.txt >/dev/null 2>&1; then
      ok "L2 Live /Library/GPUBundles/xemtl-allow.txt synced with repo"
    else
      warn "L2 Live /Library/GPUBundles/xemtl-allow.txt differs from repo macos/nvmtl-allow.txt"
    fi
  fi

  pm_dis="$(pmset -g 2>/dev/null | awk '/SleepDisabled/{print $2; exit}')"
  if [ "$pm_dis" = "1" ]; then
    ok "L3 Daily S0ix guardrail active (SleepDisabled=1)"
  else
    warn "L3 SleepDisabled=${pm_dis:-unknown} != 1 (daily guardrail expects disablesleep=1 until long sleeps and PC10 are verified, issue #27)"
  fi

  if printf '%s\n' "$loaded_kexts" | grep -q 'ECEnabler'; then
    warn "L3 Live kernel still runs legacy ECEnabler.kext (repo migrated to 8-bit NoLock SSDT-BAT0)"
  else
    ok "L3 No ECEnabler.kext loaded (8-bit NoLock EC target)"
  fi

  echo "=== Doctor Summary: fails=$fails warns=$warns ==="
  [ "$fails" -eq 0 ]
}

cmd_mount_esp() {
  mount_verified_oc_esp "$ESP_MNT"
}

cmd_verify_esp() {
  local allow_dirty=0
  while [ $# -gt 0 ]; do
    case "$1" in
      --allow-dirty) allow_dirty=1; shift ;;
      -h|--help)     usage; return 0 ;;
      *)             echo "ERROR: Unknown verify-esp option: $1" >&2; return 2 ;;
    esac
  done
  cmd_mount_esp || return 1
  local cfg="$ESP_MNT/EFI/OC/config.plist"
  [ -f "$cfg" ] || { echo "ERROR: Missing $cfg" >&2; return 1; }
  if command -v plutil >/dev/null 2>&1; then plutil -lint "$cfg" || return 1; fi
  /usr/bin/python3 - "$SCRIPT_DIR" "$cfg" "$ESP_MNT/EFI/OC/ACPI" "$ESP_MNT/EFI/OC/Kexts" "${FLMH_TEST_NO_ROOT:-0}" "${FLMH_GPU_BUNDLES_DIR:-/Library/GPUBundles}" <<'PYEOF' || return 1
import pathlib, sys
script_dir, cfg, acpi_dir, kext_dir, no_root, gpu_dir_s = sys.argv[1:7]
sys.path.insert(0, script_dir)
import check_invariants as ci
rc = ci._emit(*ci.check_plist(pathlib.Path(cfg), pathlib.Path(acpi_dir), pathlib.Path(kext_dir)), "plist")
if rc != 0:
    raise SystemExit(rc)
if no_root != "1":
    rc = ci._emit(*ci.check_auxkc(), "auxkc")
    if rc != 0:
        raise SystemExit(rc)
    import plistlib
    cfg_obj = plistlib.loads(pathlib.Path(cfg).read_bytes())
    nmtrust_on = any(
        e.get("BundlePath") == "NMTrust.kext" and e.get("Enabled") is True
        for e in cfg_obj.get("Kernel", {}).get("Add", [])
    )
    if nmtrust_on:
        rc = ci._emit(*ci.check_nmtrust_drift(bundles_dir=pathlib.Path(gpu_dir_s)), "nmtrust-drift")
        if rc != 0:
            raise SystemExit(rc)
    repo_allow = pathlib.Path(script_dir) / "nvmtl-allow.txt"
    gpu_dir = pathlib.Path(gpu_dir_s)
    xemtl_allow = gpu_dir / "xemtl-allow.txt"
    nvmtl_allow = gpu_dir / "nvmtl-allow.txt"
    if xemtl_allow.is_file():
        rc = ci._emit(*ci.check_nvmtl_allow(repo_allow, xemtl_allow), "xemtl-allow")
        if rc != 0:
            raise SystemExit(rc)
    if nvmtl_allow.is_file() or not xemtl_allow.is_file():
        rc = ci._emit(*ci.check_nvmtl_allow(repo_allow, nvmtl_allow), "nvmtl-allow")
        if rc != 0:
            raise SystemExit(rc)
PYEOF
  if [ "$allow_dirty" -eq 0 ] && command -v git >/dev/null 2>&1 && git -C "$REPO_ROOT" rev-parse --is-inside-work-tree >/dev/null 2>&1; then
    local dirty ahead
    dirty="$(git -C "$REPO_ROOT" status --porcelain 2>/dev/null || true)"
    if ! git -C "$REPO_ROOT" rev-parse --abbrev-ref '@{u}' >/dev/null 2>&1; then
      echo "FAIL: branch has no upstream, so unpushed commits cannot be checked. Run 'git push -u origin <branch>' (or pass --allow-dirty)." >&2
      return 1
    fi
    ahead="$(git -C "$REPO_ROOT" log '@{u}..HEAD' --oneline)"
    if [ -n "$dirty" ] || [ -n "$ahead" ]; then
      echo "FAIL: Repo has uncommitted or unpushed changes. Run 'git commit && git push origin main' BEFORE reboot (or pass --allow-dirty)." >&2
      if [ -n "$dirty" ]; then echo "$dirty" | head -10 >&2; fi
      if [ -n "$ahead" ]; then echo "Unpushed commits:" >&2; echo "$ahead" | head -5 >&2; fi
      return 1
    fi
  fi
  echo "PASS: verify-esp OK."
}

cmd_build_wifi() {
  echo "=== Building AirportItlwm-Tahoe.kext locally on macOS ==="
  /usr/bin/python3 "$CI_DIR/patch_and_build_tahoe_ax201.py"
}

cmd_fetch_ci() {
  local run_id="" expected_commit="" artifact="$ARTIFACT_NAME"
  while [ $# -gt 0 ]; do
    case "$1" in
      --run)      need_val "$1" $#; run_id="$2"; shift 2 ;;
      --commit)   need_val "$1" $#; expected_commit="$2"; shift 2 ;;
      --artifact) need_val "$1" $#; artifact="$2"; shift 2 ;;
      -h|--help)  usage; exit 0 ;;
      -*)         echo "ERROR: Unknown fetch-ci option: $1" >&2; usage; exit 2 ;;
      *)          [ -z "$run_id" ] || { echo "ERROR: Unexpected argument: $1" >&2; exit 2; }; run_id="$1"; shift ;;
    esac
  done
  if [ -z "$run_id" ] || ! [[ "$run_id" =~ ^[0-9]+$ ]]; then
    echo "ERROR: fetch-ci requires an explicit numeric <run_id> (refusing to guess latest CI run)." >&2
    echo "Inspect runs first: gh run list -R $GH_REPO -L 10" >&2
    exit 2
  fi
  command -v gh >/dev/null 2>&1 || { echo "ERROR: gh CLI not installed (brew install gh)" >&2; exit 1; }

  local meta_json head_sha conclusion status wf_name
  meta_json="$(gh run view "$run_id" -R "$GH_REPO" --json databaseId,headSha,conclusion,status,workflowName,url)" || exit 1
  IFS=$'\t' read -r head_sha conclusion status wf_name < <(/usr/bin/python3 -c '
import json, sys
d = json.loads(sys.stdin.read())
print("\t".join([d.get("headSha") or "", d.get("conclusion") or "", d.get("status") or "", (d.get("workflowName") or "").replace(" ","_")]))
' <<< "$meta_json")
  [ "$status" = "completed" ] && [ "$conclusion" = "success" ] || { echo "ABORT: CI run #$run_id not completed success (status=$status, conclusion=$conclusion)." >&2; exit 1; }
  if [ -n "$expected_commit" ]; then
    case "$head_sha" in "$expected_commit"*) ;; *) echo "ABORT: CI run #$run_id headSha=$head_sha does not match --commit $expected_commit" >&2; exit 1 ;; esac
  fi

  echo "=== Downloading CI artifact '$artifact' from $GH_REPO run #$run_id (commit ${head_sha:0:12}) ==="
  mkdir -p "$DIST_DIR"
  local tmp_dir; tmp_dir="$(mktemp -d "$DIST_DIR/.fetch-$run_id.XXXXXX")"
  (
    trap 'rm -rf "$tmp_dir"' EXIT
    gh run download "$run_id" -R "$GH_REPO" -n "$artifact" -D "$tmp_dir" || exit 1
    if [ "$artifact" = "$ARTIFACT_NAME" ]; then
      [ -f "$tmp_dir/AirportItlwm-Tahoe-FLMH-AX201.zip" ] && [ -f "$tmp_dir/BUILD-REPORT.json" ] || { echo "ERROR: Missing zip or BUILD-REPORT.json in artifact" >&2; exit 1; }
      ditto -x -k "$tmp_dir/AirportItlwm-Tahoe-FLMH-AX201.zip" "$tmp_dir" || exit 1
      [ -d "$tmp_dir/AirportItlwm-Tahoe.kext" ] || { echo "ERROR: Extracted AirportItlwm-Tahoe.kext missing" >&2; exit 1; }
      /usr/bin/python3 - "$tmp_dir/AirportItlwm-Tahoe.kext" "$tmp_dir/BUILD-REPORT.json" "$tmp_dir/AirportItlwm-Tahoe-FLMH-AX201.zip" "$run_id" "$head_sha" "$wf_name" "$artifact" "$tmp_dir/FETCH-PROVENANCE.json" <<'PYEOF' || exit 1
import datetime, hashlib, json, plistlib, re, subprocess, sys
from pathlib import Path
kext, rep_p, zip_p = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
run_id, head_sha, wf_name, artifact, prov_p = sys.argv[4:9]
rep = json.loads(rep_p.read_text(encoding="utf-8"))
bin_sha = hashlib.sha256((kext / "Contents/MacOS/AirportItlwm").read_bytes()).hexdigest()
zip_sha = hashlib.sha256(zip_p.read_bytes()).hexdigest()
rev = plistlib.loads((kext / "Contents/Info.plist").read_bytes()).get("LatitudeAWDLPrivateRevision", "")
m = re.search(r"uuid ([0-9A-Fa-f-]+)", subprocess.check_output(["otool", "-l", str(kext / "Contents/MacOS/AirportItlwm")], text=True))
uuid = m.group(1).upper() if m else ""
for label, exp, got in (("binarySHA256", rep.get("binarySHA256"), bin_sha), ("zipSHA256", rep.get("zipSHA256"), zip_sha),
                        ("revision", rep.get("revision"), rev), ("binaryUUID", (rep.get("binaryUUID") or "").upper(), uuid)):
    if exp and exp != got: raise SystemExit(f"ABORT: BUILD-REPORT {label} {exp!r} != {got!r}")
prov = {"runId": int(run_id), "headSha": head_sha, "workflowName": wf_name, "artifactName": artifact,
        "revision": rev, "binaryUUID": uuid, "binarySHA256": bin_sha, "zipSHA256": zip_sha,
        "verificationStatus": "experimental-unverified",
        "fetchedAt": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
Path(prov_p).write_text(json.dumps(prov, indent=2) + "\n", encoding="utf-8")
print(f"Verified CI artifact: run={run_id} commit={head_sha[:12]} rev={rev} uuid={uuid} sha256={bin_sha[:16]}...")
PYEOF
      for f in AirportItlwm-Tahoe.kext AirportItlwm-Tahoe-FLMH-AX201.zip BUILD-REPORT.json FETCH-PROVENANCE.json; do
        rm -rf "$DIST_DIR/$f" && mv "$tmp_dir/$f" "$DIST_DIR/"
      done
      cat "$DIST_DIR/BUILD-REPORT.json"
    else
      cp -R "$tmp_dir"/. "$DIST_DIR"/
    fi
  )
}

deploy_kext() {
  local kind="$1"; shift
  local expected_run="" expected_commit="" expected_rev="" expected_uuid="" expected_sha=""
  local expected_running_uuid="" expected_disk_sha="" allow_drift=0 force_legacy_prekms="${FORCE_LEGACY_PREKMS:-0}"
  while [ $# -gt 0 ]; do
    case "$1" in
      --expected-run)          need_val "$1" $#; expected_run="$2"; shift 2 ;;
      --expected-commit)       need_val "$1" $#; expected_commit="$2"; shift 2 ;;
      --expected-revision)     need_val "$1" $#; expected_rev="$2"; shift 2 ;;
      --expected-uuid)         need_val "$1" $#; expected_uuid="$2"; shift 2 ;;
      --expected-sha256)       need_val "$1" $#; expected_sha="$2"; shift 2 ;;
      --expected-running-uuid) need_val "$1" $#; expected_running_uuid="$2"; shift 2 ;;
      --expected-disk-sha256)  need_val "$1" $#; expected_disk_sha="$2"; shift 2 ;;
      --allow-drift)           allow_drift=1; shift ;;
      --force-legacy-prekms)   force_legacy_prekms=1; shift ;;
      -h|--help)               usage; exit 0 ;;
      *)                       echo "ERROR: Unknown deploy-$kind option: $1" >&2; usage; exit 2 ;;
    esac
  done

  if [ "${FLMH_TEST_NO_ROOT:-0}" != "1" ]; then
    [ "$(id -u)" -eq 0 ] || { echo "ERROR: deploy-$kind requires sudo: sudo bash $0 deploy-$kind" >&2; exit 1; }
  fi
  local kext_name zip_name baseline bin_rel bundle_id golden_report report_json prov_json
  case "$kind" in
    wifi)
      kext_name="AirportItlwm-Tahoe.kext"; zip_name="AirportItlwm-Tahoe-FLMH-AX201.zip"
      baseline="$BASELINE_JSON"; bin_rel="Contents/MacOS/AirportItlwm"
      bundle_id="com.zxystd.AirportItlwm"; golden_report="$REPO_ROOT/efi_reference/BUILD-REPORT-v0.1.5.json"
      report_json="$DIST_DIR/BUILD-REPORT.json"; prov_json="$DIST_DIR/FETCH-PROVENANCE.json" ;;
    xegfx)
      require_legacy_prekms_guard "legacy-deploy-xegfx" "$force_legacy_prekms" || exit 1
      [ "${FLMH_TEST_NO_ROOT:-0}" = "1" ] || [ ! -e /Library/Extensions/XeGfx.kext ] || { echo "ABORT: /Library/Extensions/XeGfx.kext exists!" >&2; exit 1; }
      kext_name="XeGfx.kext"; zip_name="XeGfx-0.0.48-xenext.zip"
      baseline="$CI_DIR/baseline_xegfx_symbols.json"; bin_rel="Contents/MacOS/XeGfx"
      bundle_id="org.watchthelight.XeGfx"; golden_report=""
      report_json="$DIST_DIR/XEGFX-XENEXT-REPORT.json"; prov_json="$DIST_DIR/XEGFX-PROVENANCE.json" ;;
    *) echo "ERROR: Unknown kext kind: $kind" >&2; exit 2 ;;
  esac

  local src_kext="$DIST_DIR/$kext_name" zip_path="$DIST_DIR/$zip_name"
  if [ -f "$zip_path" ] && { [ ! -d "$src_kext" ] || [ "$zip_path" -nt "$src_kext" ]; }; then
    echo "Extracting $zip_path..."; rm -rf "$src_kext"; ditto -x -k "$zip_path" "$DIST_DIR"
  fi
  [ -d "$src_kext" ] && [ -f "$baseline" ] || { echo "ERROR: Missing $src_kext or $baseline" >&2; exit 1; }

  cmd_mount_esp || exit 1
  if [ "$kind" = "xegfx" ] && [ "$force_legacy_prekms" != "1" ] && esp_plist_has_kms "$ESP_MNT/EFI/OC/config.plist"; then
    echo "REFUSED (legacy-deploy-xegfx): Target ESP config.plist ($ESP_MNT/EFI/OC/config.plist) enables KMS (-xedisp=1)." >&2
    echo "  Refusing to overwrite KMS XeGfx.kext with legacy Track-1 0.0.48. Pass --force-legacy-prekms only for intentional Track-1 rescue." >&2
    exit 1
  fi
  local dst_kext="$ESP_MNT/EFI/OC/Kexts/$kext_name"
  echo "=== Verifying codesign, ABI gate, and 4-way identity matrix for $kext_name ==="
  codesign --verify --strict "$src_kext" || exit 1
  local running_uuid=""
  running_uuid="$(kextstat 2>/dev/null | awk -v bid="$bundle_id" '$6 == bid { print toupper($8); exit }' || true)"

  /usr/bin/python3 - "$kind" "$src_kext" "$dst_kext" "$bin_rel" "$baseline" "$golden_report" \
    "$report_json" "$prov_json" "$running_uuid" "$expected_run" "$expected_commit" "$expected_rev" \
    "$expected_uuid" "$expected_sha" "$expected_running_uuid" "$expected_disk_sha" "$allow_drift" <<'PYEOF' || exit 1
from concurrent.futures import ThreadPoolExecutor
import hashlib, json, plistlib, re, shutil, struct, subprocess, sys, uuid as _uuid
from pathlib import Path
(kind, src_s, dst_s, bin_rel, base_s, golden_s, rep_s, prov_s, running_uuid,
 exp_run, exp_commit, exp_rev, exp_uuid, exp_sha, exp_run_uuid, exp_disk_sha, allow_drift_s) = sys.argv[1:18]
src, dst, base_path = Path(src_s), Path(dst_s), Path(base_s)
golden_path, rep_path, prov_path, allow_drift = (Path(golden_s) if golden_s else None), Path(rep_s), Path(prov_s), allow_drift_s == "1"
NM_CMD = [shutil.which("nm")] if shutil.which("nm") else ["xcrun", "nm"]

def macho_uuid(raw: bytes, b: Path) -> str:
    # Fast-path thin 64-bit little-endian Mach-O LC_UUID (0x1B); fall back to otool -l for fat/other binaries.
    if len(raw) >= 32 and struct.unpack_from("<I", raw, 0)[0] == 0xFEEDFACF:
        ncmds = struct.unpack_from("<I", raw, 16)[0]
        off = 32
        for _ in range(ncmds):
            if off + 8 > len(raw):
                break
            cmd, cmdsize = struct.unpack_from("<II", raw, off)
            if cmdsize < 8 or off + cmdsize > len(raw):
                break
            if cmd == 0x1B and cmdsize >= 24:
                return str(_uuid.UUID(bytes=raw[off + 8 : off + 24])).upper()
            off += cmdsize
    m = re.search(r"uuid ([0-9A-Fa-f-]+)", subprocess.check_output(["otool", "-l", str(b)], text=True))
    return m.group(1).upper() if m else ""

def inspect_kext(kdir: Path):
    b, pl = kdir / bin_rel, kdir / "Contents/Info.plist"
    if not (kdir.is_dir() and b.is_file() and pl.is_file()): return None
    raw, info = b.read_bytes(), plistlib.loads(pl.read_bytes())
    return {"rev": str(info.get("LatitudeAWDLPrivateRevision") or info.get("CFBundleShortVersionString") or "<unknown>"),
            "uuid": macho_uuid(raw, b), "sha256": hashlib.sha256(raw).hexdigest(), "bytes": raw, "binary": b}

cand, disk = inspect_kext(src), inspect_kext(dst)
assert cand is not None, f"Invalid candidate kext bundle: {src}"
golden = json.loads(golden_path.read_text(encoding="utf-8")) if (golden_path and golden_path.is_file()) else None
rep = json.loads(rep_path.read_text(encoding="utf-8")) if rep_path.is_file() else None
prov = json.loads(prov_path.read_text(encoding="utf-8")) if prov_path.is_file() else None
base = json.loads(base_path.read_text(encoding="utf-8"))

if kind == "wifi":
    nm_u = subprocess.check_output([*NM_CMD, "-u", str(cand["binary"])], text=True)
    undef = sorted({ln.strip() for ln in nm_u.splitlines() if ln.strip() and not ln.strip().endswith(":")})
    extra = sorted(set(undef) - set(base["symbols"]))
    print(f"Undefined syms: {len(undef)} (baseline {len(base['symbols'])}, extra {len(extra)})")
    if extra: raise SystemExit(f"ABORT: Extra undefined symbols not in Tahoe baseline: {extra}")
else:
    with ThreadPoolExecutor(max_workers=2) as nm_pool:
        f_u = nm_pool.submit(subprocess.check_output, [*NM_CMD, "-u", str(cand["binary"])], text=True)
        f_gu = nm_pool.submit(subprocess.check_output, [*NM_CMD, "-gUm", str(cand["binary"])], text=True)
        fw = src / "Contents/Resources/mtl_guc_70.bin"
        assert fw.is_file() and hashlib.sha256(fw.read_bytes()).hexdigest() == base["guc_firmware_sha256"], f"GuC mismatch: {fw}"
        for req in (b"xegfx_gt_min", b"xegfx_gt_act", b"mtl_guc_70.bin", b"WindowServer"):
            assert req in cand["bytes"], f"Missing required marker {req!r}"
        nm_u, nm_gu = f_u.result(), f_gu.result()
    undef = sorted({ln.strip() for ln in nm_u.splitlines() if ln.strip() and not ln.strip().endswith(":")})
    extra_u = sorted(set(undef) - set(base["undefined_symbols"]) - {"_proc_selfname"})
    def_non_xg = sorted({m.group(1) for m in re.finditer(r"\) external (\S+)", nm_gu) if not m.group(1).startswith("_xg_")})
    extra_d = sorted(set(def_non_xg) - set(base["defined_external_non_xg"]) - {"_sysctl__debug_xegfx_gt_min", "_sysctl__debug_xegfx_gt_act"})
    print(f"Undefined syms: {len(undef)} (extra {len(extra_u)}); Defined non-xg: {len(def_non_xg)} (extra {len(extra_d)})")
    if extra_u or extra_d: raise SystemExit(f"ABORT: Extra XeGfx symbols undef={extra_u} def={extra_d}")

if rep is not None:
    for label, exp, got in (("binarySHA256", rep.get("binarySHA256") or rep.get("binary_sha256"), cand["sha256"]),
                            ("revision", rep.get("revision"), cand["rev"]),
                            ("binaryUUID", (rep.get("binaryUUID") or rep.get("binary_uuid") or "").upper(), cand["uuid"])):
        if exp and exp != got: raise SystemExit(f"ABORT: BUILD-REPORT {label} {exp!r} != candidate {got!r}")
if prov is not None and (prov.get("binarySHA256") != cand["sha256"] or prov.get("binaryUUID", "").upper() != cand["uuid"]):
    raise SystemExit("ABORT: FETCH-PROVENANCE.json does not match staged candidate binary (stale dist/)")

is_golden = bool(golden and golden.get("binarySHA256") == cand["sha256"] and (not golden.get("binaryUUID") or golden["binaryUUID"].upper() == cand["uuid"]))
print("=== Identity Matrix (running / disk / built / golden) ===")
print(f"  running : uuid={running_uuid or '<not-loaded>'}")
print(f"  disk    : rev={disk['rev']} uuid={disk['uuid']} sha256={disk['sha256']}" if disk else "  disk    : <absent>")
prov_note = f" run={prov['runId']} commit={prov['headSha'][:12]}" if prov else " provenance=<local-or-missing>"
print(f"  built   : rev={cand['rev']} uuid={cand['uuid']} sha256={cand['sha256']} [{'golden-verified' if is_golden else 'experimental-unverified'}]{prov_note}")
if golden: print(f"  golden  : rev={golden.get('revision')} uuid={golden.get('binaryUUID')} sha256={golden.get('binarySHA256')}")

errors = []
if exp_run and (not prov or str(prov.get("runId")) != exp_run): errors.append(f"--expected-run {exp_run} mismatch")
if exp_commit and not (prov or {}).get("headSha", "").startswith(exp_commit): errors.append(f"--expected-commit {exp_commit} mismatch")
if exp_rev and cand["rev"] != exp_rev: errors.append(f"--expected-revision {exp_rev!r} != {cand['rev']!r}")
if exp_uuid and not cand["uuid"].startswith(exp_uuid.upper()): errors.append(f"--expected-uuid {exp_uuid} != {cand['uuid']}")
if exp_sha and not cand["sha256"].startswith(exp_sha.lower()): errors.append(f"--expected-sha256 {exp_sha} != {cand['sha256']}")
if exp_run_uuid and not running_uuid.startswith(exp_run_uuid.upper()): errors.append(f"--expected-running-uuid {exp_run_uuid} != {running_uuid or '<not-loaded>'}")
if exp_disk_sha and (not disk or not disk["sha256"].startswith(exp_disk_sha.lower())): errors.append(f"--expected-disk-sha256 {exp_disk_sha} mismatch")
if running_uuid and disk and running_uuid != disk["uuid"] and not allow_drift:
    errors.append(f"running/disk drift detected (running={running_uuid} != OC_ESP disk={disk['uuid']}); reboot first or pass --allow-drift")
if golden and not is_golden: print("NOTE: candidate differs from golden verified binary (rebuilt != golden); deploying as experimental-unverified build.")
if errors:
    for e in errors: print(f"ABORT: {e}", file=sys.stderr)
    raise SystemExit(1)
PYEOF

  local kext_parent="$ESP_MNT/EFI/OC/Kexts" bak_dir="$ESP_MNT/TahoeXeGfx/backups"
  local stage_kext="$kext_parent/.staging.$kext_name.$$" prev_kext="$kext_parent/.prev.$kext_name.$$"
  local cand_sha orig_sha="" bak_path="" swapped=0 src_kb avail_kb need_kb
  cand_sha="$(sha256_of "$src_kext/$bin_rel")"
  if [ -f "$dst_kext/$bin_rel" ]; then orig_sha="$(sha256_of "$dst_kext/$bin_rel")"; fi

  src_kb="$(du -sk "$src_kext" | awk '{print $1}')"
  avail_kb="$(df -Pk "$ESP_MNT" | awk 'NR==2 {print $4}')"
  need_kb=$((src_kb * 3 + 4096))
  [ "$avail_kb" -ge "$need_kb" ] || { echo "ABORT: Insufficient free space on $ESP_MNT (${avail_kb} KiB < ${need_kb} KiB)." >&2; exit 1; }

  mkdir -p "$bak_dir"
  if [ -d "$dst_kext" ]; then
    if [ "$kind" = "wifi" ]; then
      local count=0 old_bak
      bak_path="$bak_dir/$kext_name.$(date +%Y%m%d-%H%M%S)-$$"
      echo "Backing up existing kext -> $bak_path"
      ditto --norsrc --noextattr "$dst_kext" "$bak_path"
      dot_clean -m "$bak_path" 2>/dev/null || true; find "$bak_path" -name '._*' -delete 2>/dev/null || true
      if [ -n "$orig_sha" ] && [ "$(sha256_of "$bak_path/$bin_rel")" != "$orig_sha" ]; then
        rm -rf "$bak_path"; echo "ABORT: Backup SHA-256 verification failed!" >&2; exit 1
      fi
      while IFS= read -r old_bak; do
        [ -n "$old_bak" ] || continue; count=$((count + 1)); if [ "$count" -gt 2 ]; then rm -rf "$old_bak"; fi
      done < <(ls -1dt "$bak_dir"/"$kext_name".20* 2>/dev/null || true)
    else
      local bak; mkdir -p /Library/XeGfx/desktop 2>/dev/null || true
      for bak in /Library/XeGfx/desktop/XeGfx.kext.golden-0.0.48 "$ESP_MNT/TahoeXeGfx/XeGfx.kext.golden-0.0.48"; do
        if [ -d "$bak" ]; then continue; fi
        if [ "${FLMH_TEST_NO_ROOT:-0}" = "1" ] && [[ "$bak" == /Library/* ]]; then continue; fi
        echo "Backing up golden XeGfx.kext -> $bak"
        ditto --norsrc --noextattr "$dst_kext" "$bak"; dot_clean -m "$bak" 2>/dev/null || true; bak_path="$bak"
      done
    fi
  fi

  rollback_swap() {
    local rc=$?; trap - ERR INT TERM
    rm -rf "$stage_kext" 2>/dev/null || true
    if [ "$swapped" -eq 1 ] && [ -d "$prev_kext" ]; then
      echo "ROLLBACK: Restoring previous $kext_name from $prev_kext ..." >&2
      rm -rf "$dst_kext" 2>/dev/null || true
      if mv "$prev_kext" "$dst_kext"; then
        sync
        if [ -n "$orig_sha" ] && [ "$(sha256_of "$dst_kext/$bin_rel" 2>/dev/null)" = "$orig_sha" ]; then
          echo "ROLLBACK OK: Restored original $kext_name (sha256=$orig_sha)." >&2
        else
          echo "ROLLBACK WARNING: Restored directory but SHA mismatch; offline backup: ${bak_path:-firmware/golden/baseline-20261203}" >&2
        fi
      else
        echo "ROLLBACK ERROR: Could not rename $prev_kext back; manual offline recovery from ${bak_path:-firmware/golden/baseline-20261203}" >&2
      fi
    fi
    return "$rc"
  }

  rm -rf "$stage_kext" "$prev_kext"
  echo "Staging $kext_name -> $stage_kext"
  ditto --norsrc --noextattr "$src_kext" "$stage_kext" || { rm -rf "$stage_kext"; echo "ABORT: Staging copy failed." >&2; exit 1; }
  dot_clean -m "$stage_kext" 2>/dev/null || true; find "$stage_kext" -name '._*' -delete 2>/dev/null || true
  if ! codesign --verify --strict "$stage_kext" || [ "$(sha256_of "$stage_kext/$bin_rel")" != "$cand_sha" ]; then
    rm -rf "$stage_kext"; echo "ABORT: Staged copy verification failed on $ESP_MNT." >&2; exit 1
  fi

  trap rollback_swap ERR INT TERM
  if [ -d "$dst_kext" ]; then swapped=1; mv "$dst_kext" "$prev_kext"; fi
  mv "$stage_kext" "$dst_kext"; sync

  echo "Running pre-boot ESP invariant gate (verify-esp)..."
  if ! cmd_verify_esp || [ "$(sha256_of "$dst_kext/$bin_rel")" != "$cand_sha" ]; then
    echo "ABORT: Post-swap verification failed; triggering rollback." >&2
    rollback_swap; exit 1
  fi
  trap - ERR INT TERM; swapped=0; rm -rf "$prev_kext"

  if [ "$kind" = "wifi" ]; then
    echo "Syncing macos ops scripts -> $ESP_MNT/TahoeXeGfx/"
    local s base
    for s in "$SCRIPT_DIR"/*.sh "$SCRIPT_DIR/check_invariants.py" "$SCRIPT_DIR/nvmtl-allow.txt"; do
      [ -f "$s" ] || continue; base="$(basename "$s")"
      case "$base" in test_*) continue ;; esac
      cp -f "$s" "$ESP_MNT/TahoeXeGfx/$base"
    done
  fi
  sync
  echo "=== Live Deployed $kext_name Verification ==="
  shasum -a 256 "$dst_kext/$bin_rel"
  if [ "$kind" = "wifi" ]; then /usr/libexec/PlistBuddy -c "Print :LatitudeAWDLPrivateRevision" "$dst_kext/Contents/Info.plist" 2>/dev/null || true; fi
  df -h "$ESP_MNT"
  echo "DEPLOY COMPLETE. Ensure 'git push origin main' is done BEFORE 'sudo reboot'!"
}

if [ "${BASH_SOURCE[0]}" = "$0" ]; then
  case "${1:-}" in
    status)       cmd_status ;;
    doctor)       cmd_doctor ;;
    manifest)     cmd_manifest ;;
    nmtrust)      shift; cmd_nmtrust "$@" ;;
    stage-s0ix-usb) shift; cmd_stage_s0ix_usb "$@" ;;
    smooth)       shift; exec bash "$SCRIPT_DIR/smooth.sh" "$@" ;;
    logs)         cmd_logs "${2:-3}" ;;
    stream)       cmd_stream ;;
    mount-esp)    cmd_mount_esp ;;
    verify-esp)   shift; cmd_verify_esp "$@" ;;
    build-wifi)   cmd_build_wifi ;;
    fetch-ci)     shift; cmd_fetch_ci "$@" ;;
    deploy-wifi)          shift; deploy_kext wifi "$@" ;;
    legacy-deploy-xegfx)  shift; deploy_kext xegfx "$@" ;;
    deploy-xegfx)
      echo "ERROR: 'deploy-xegfx' targeted legacy Track-1 pre-KMS XeGfx 0.0.48 and is retired from default commands." >&2
      echo "  Active KMS uses XeGfx 0.0.44; use 'legacy-deploy-xegfx --force-legacy-prekms' only for Track-1 pre-KMS rescue." >&2
      exit 2 ;;
    -h|--help)    usage; exit 0 ;;
    *)            usage; exit 2 ;;
  esac
fi
