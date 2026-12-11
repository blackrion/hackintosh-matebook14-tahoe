#!/bin/bash
# xemtl-swap.sh -- swap the XeMTLDriver Metal plugin binary in place, with a backup and NMTrust CDHash sync.
#
# The new CDHash is only trusted after NMTrustList.kext is rebuilt into the AuxKC AND the Mac restarts: until then any
# process that newly loads Metal would be refused the plugin.  So swap right before you restart, then restart at once.
#
#   sudo bash subsystems/graphics-metal/xemtl-swap.sh install <XeMTLDriver Mach-O>   back up the live binary, install the new one, sync NMTrust
#   sudo bash subsystems/graphics-metal/xemtl-swap.sh rollback                       put the newest backup back, sync NMTrust
#   bash subsystems/graphics-metal/xemtl-swap.sh status                              live binary SHA-256 and the backups kept
#
# Env (tests): XEMTL_GPUBUNDLES (default /Library/GPUBundles), XEMTL_SWAP_NO_SYNC=1 skips nmtrust-sync.
set -euo pipefail
export LC_ALL=C

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
GB="${XEMTL_GPUBUNDLES:-/Library/GPUBundles}"
LIVE="$GB/XeMTLDriver.bundle/Contents/MacOS/XeMTLDriver"
BK="$GB/.xemtl-backup"
KEEP=3

die() { echo "xemtl-swap: $*" >&2; exit 1; }
sha() { shasum -a 256 "$1" | awk '{print $1}'; }
need_root() { [ "${XEMTL_GPUBUNDLES:-}" ] || [ "$(id -u)" -eq 0 ] || die "needs root (sudo)"; }

check_binary() {
  local f="$1"
  [ -f "$f" ] || die "not a file: $f"
  # no 'grep -q' on a pipe: under pipefail its early exit SIGPIPEs the producer and the check fails on a large binary
  case "$(file -b "$f")" in *'Mach-O 64-bit bundle x86_64'*) ;; *) die "not an x86_64 Mach-O bundle: $f" ;; esac
  [ "$(strings -a "$f" | grep -c 'XeMTLDevice')" -gt 0 ] || die "no XeMTLDevice class in $f (wrong plugin?)"
}

sync_trust() {
  if [ "${XEMTL_SWAP_NO_SYNC:-0}" = 1 ]; then echo "  (NMTrust sync skipped: XEMTL_SWAP_NO_SYNC=1)"; return 0; fi
  bash "$SCRIPT_DIR/../security/nmtrust-sync.sh" || die "nmtrust-sync failed -- run 'sudo bash subsystems/graphics-metal/xemtl-swap.sh rollback' before restarting"
}

install_atomic() {  # src -> live, same directory rename so a reader never sees half a file
  local src="$1" tmp
  tmp="$(mktemp "$LIVE.XXXXXX")"
  cp -f "$src" "$tmp" && chmod 755 "$tmp"
  codesign -f -s - -i org.watchthelight.XeMTLDriver "$tmp" >/dev/null 2>&1 || { rm -f "$tmp"; die "ad-hoc signing failed"; }
  mv -f "$tmp" "$LIVE"
}

cmd_install() {
  need_root; check_binary "$1"; [ -f "$LIVE" ] || die "no live plugin at $LIVE"
  local new old; new="$(sha "$1")"; old="$(sha "$LIVE")"
  mkdir -p "$BK"
  cp -p "$LIVE" "$BK/$(date +%Y%m%d-%H%M%S)-${old:0:12}.XeMTLDriver"
  ls -1t "$BK"/*.XeMTLDriver 2>/dev/null | tail -n +$((KEEP + 1)) | while read -r f; do rm -f "$f"; done
  install_atomic "$1"
  echo "installed ${new:0:12} (was ${old:0:12}); backup in $BK"
  sync_trust
  echo "DONE. Restart now so the new CDHash is trusted. Undo: sudo bash subsystems/graphics-metal/xemtl-swap.sh rollback (then restart)."
}

cmd_rollback() {
  need_root
  local last; last="$(ls -1t "$BK"/*.XeMTLDriver 2>/dev/null | head -1 || true)"
  [ -n "$last" ] || die "no backup in $BK"
  check_binary "$last"; install_atomic "$last"
  echo "restored $(basename "$last")"
  sync_trust
  echo "DONE. Restart now."
}

cmd_status() {
  [ -f "$LIVE" ] && echo "live   $(sha "$LIVE" | cut -c1-12)  $LIVE" || echo "live   (missing) $LIVE"
  ls -1t "$BK"/*.XeMTLDriver 2>/dev/null | sed 's/^/backup /' || true
}

case "${1:-}" in
  install)  [ $# -eq 2 ] || die "usage: install <XeMTLDriver Mach-O>"; cmd_install "$2" ;;
  rollback) cmd_rollback ;;
  status)   cmd_status ;;
  *)        sed -n '/^#   sudo/,/^#   bash/p' "$0" | sed 's/^#   //'; exit 2 ;;
esac
