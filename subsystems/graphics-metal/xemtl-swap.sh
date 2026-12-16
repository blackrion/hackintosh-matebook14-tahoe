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
# Env (tests): XEMTL_GPUBUNDLES (default /Library/GPUBundles), XEMTL_SWAP_NO_SYNC=1 skips nmtrust-sync,
#              XEMTL_SWAP_NO_SNAPSHOT=1 skips the pre-write APFS local snapshot guard (tests only).
set -euo pipefail
export LC_ALL=C

GB="${XEMTL_GPUBUNDLES:-/Library/GPUBundles}"
LIVE="$GB/XeMTLDriver.bundle/Contents/MacOS/XeMTLDriver"
BK="$GB/.xemtl-backup"
KEEP=3

die() { echo "xemtl-swap: $*" >&2; exit 1; }
sha() {
  local digest
  digest="$(/usr/bin/openssl dgst -sha256 < "$1")" || return 1
  echo "${digest##* }"
}
need_root() { [ "${XEMTL_GPUBUNDLES:-}" ] || [ "$(id -u)" -eq 0 ] || die "needs root (sudo)"; }

check_binary() {
  local f="$1"
  [ -f "$f" ] || die "not a file: $f"
  # no 'grep -q' on a pipe: under pipefail its early exit SIGPIPEs the producer and the check fails on a large binary
  case "$(file -b "$f")" in *'Mach-O 64-bit bundle x86_64'*) ;; *) die "not an x86_64 Mach-O bundle: $f" ;; esac
  [ "$(strings -a "$f" | grep -c 'XeMTLDevice')" -gt 0 ] || die "no XeMTLDevice class in $f (wrong plugin?)"
}

list_snapshots() {
  local out
  out="$(tmutil listlocalsnapshots /)" || die "tmutil listlocalsnapshots failed; aborted before any write"
  printf '%s\n' "$out" | grep -E '^com\.apple\.TimeMachine\.[0-9]{4}-[0-9]{2}-[0-9]{2}-[0-9]{6}\.local$' | sort -u || true
}

ensure_snapshot() {
  if [ "${XEMTL_SWAP_NO_SNAPSHOT:-0}" = 1 ]; then
    echo "  (APFS local snapshot skipped: XEMTL_SWAP_NO_SNAPSHOT=1)"
    return 0
  fi
  local before after created
  before="$(list_snapshots)"
  tmutil localsnapshot >/dev/null || die "tmutil localsnapshot failed; aborted before any write"
  after="$(list_snapshots)"
  created="$(comm -13 <(printf '%s\n' "$before" | sed '/^$/d') <(printf '%s\n' "$after" | sed '/^$/d') | tail -n 1)"
  [ -n "$created" ] || die "snapshot verification failed (no new APFS snapshot observed); aborted before any write"
  echo "verified new APFS snapshot: $created"
}

sync_trust() {
  if [ "${XEMTL_SWAP_NO_SYNC:-0}" = 1 ]; then echo "  (NMTrust sync skipped: XEMTL_SWAP_NO_SYNC=1)"; return 0; fi
  local dir
  dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
  bash "$dir/../security/nmtrust-sync.sh" || die "nmtrust-sync failed -- run 'sudo bash subsystems/graphics-metal/xemtl-swap.sh rollback' before restarting"
}

install_atomic() {  # src -> live, same directory rename so a reader never sees half a file
  local src="$1" tmp
  tmp="$(mktemp "$LIVE.XXXXXX")"
  cp -f "$src" "$tmp" && chmod 755 "$tmp"
  codesign -f -s - -i org.watchthelight.XeMTLDriver "$tmp" >/dev/null 2>&1 || { rm -f "$tmp"; die "ad-hoc signing failed"; }
  mv -f "$tmp" "$LIVE"
}

# cp -p retains the source mtime. Order by timestamp and sequence instead.
# "v" sorts after the hex digest in legacy names from the same second.
shopt -s nullglob
load_backups() {
  backups=("$BK"/*.XeMTLDriver)
  count=${#backups[@]}
  last=""
  if (( count )); then last=${backups[count-1]}; fi
}

backup_live() {
  local stamp seq=0 name dest
  stamp="$(date +%Y%m%d-%H%M%S)"
  load_backups
  name=${last##*/}
  # Continue from the newest remaining file even after a clock adjustment.
  if [[ "$name" =~ ^([0-9]{8}-[0-9]{6})- ]] && [[ "${BASH_REMATCH[1]}" > "$stamp" ]]; then
    stamp=${BASH_REMATCH[1]}
  fi
  if [[ "$name" =~ ^${stamp}-v([0-9]{6})- ]]; then
    seq=$((10#${BASH_REMATCH[1]} + 1))
  fi
  (( seq < 1000000 )) || die "backup sequence exhausted for $stamp"
  printf -v dest '%s/%s-v%06d-%s.XeMTLDriver' "$BK" "$stamp" "$seq" "$1"
  (set -C; : > "$dest") || die "backup path already in use: $dest"
  cp -p "$LIVE" "$dest" || { rm -f "$dest"; die "could not back up $LIVE"; }
  if (( count >= KEEP )); then
    rm -f "${backups[@]:0:count-KEEP+1}"
  fi
}

cmd_install() {
  need_root; check_binary "$1"; [ -f "$LIVE" ] || die "no live plugin at $LIVE"
  local new old; new="$(sha "$1")"; old="$(sha "$LIVE")"
  ensure_snapshot
  mkdir -p "$BK"
  backup_live "${old:0:12}"
  install_atomic "$1"
  echo "installed ${new:0:12} (was ${old:0:12}); backup in $BK"
  sync_trust
  echo "DONE. Restart now so the new CDHash is trusted. Undo: sudo bash subsystems/graphics-metal/xemtl-swap.sh rollback (then restart)."
}

cmd_rollback() {
  need_root
  load_backups
  [ -n "$last" ] || die "no backup in $BK"
  check_binary "$last"
  ensure_snapshot
  install_atomic "$last"
  echo "restored $(basename "$last")"
  sync_trust
  echo "DONE. Restart now."
}

cmd_status() {
  [ -f "$LIVE" ] && echo "live   $(sha "$LIVE" | cut -c1-12)  $LIVE" || echo "live   (missing) $LIVE"
  local i
  load_backups
  for ((i=count-1; i>=0; i--)); do echo "backup ${backups[i]}"; done
}

case "${1:-}" in
  install)  [ $# -eq 2 ] || die "usage: install <XeMTLDriver Mach-O>"; cmd_install "$2" ;;
  rollback) cmd_rollback ;;
  status)   cmd_status ;;
  *)        sed -n '/^#   sudo/,/^#   bash/p' "$0" | sed 's/^#   //'; exit 2 ;;
esac
