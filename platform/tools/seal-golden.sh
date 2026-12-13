#!/usr/bin/env bash
# Capture live OC_ESP (/dev/disk0s4), AuxKC XeGfx kexts, live Metal driver bundles
# (XeMTLDriver.bundle + /Library/GPUBundles/xemtl/ + legacy NVMTLDriver.bundle when present),
# KMS bootguard scripts (/usr/local/xegfx/), and custom LaunchDaemons into a read-only sealed
# golden baseline under firmware/golden/baseline-YYYYMMDD[...], then prune older baselines
# keeping the newest KEEP (default 2). NEVER touches /dev/disk0s1 (Windows ESP).
set -euo pipefail
export LC_ALL=C

# Lives in <repo>/platform/tools (workspace/scripts links here); resolve symlinks to find the repo.
_SELF="$(/usr/bin/python3 -c 'import os,sys; print(os.path.realpath(sys.argv[1]))' "${BASH_SOURCE[0]}")"
REPO="$(cd "$(dirname "$_SELF")/../.." && pwd)"
ROOT="${HACKINTOSH_ROOT:-$(cd "$REPO/.." && pwd)}"
GOLDEN_ROOT="$ROOT/firmware/golden"
OCVAL="$ROOT/tools/bin/ocvalidate"
KEEP="${KEEP:-2}"
STAMP="${1:-$(date +%Y%m%d-%H%M%S)}"
case "$STAMP" in ''|*[!A-Za-z0-9._-]*|*..*) echo "ERROR: invalid stamp '$STAMP'" >&2; exit 2 ;; esac
NAME="baseline-${STAMP}"
DEST="$GOLDEN_ROOT/$NAME"

if [ -e "$DEST" ]; then
  NAME="baseline-${STAMP}-$$"
  DEST="$GOLDEN_ROOT/$NAME"
fi

[ -x "$OCVAL" ] || { echo "ERROR: missing $OCVAL" >&2; exit 2; }
mkdir -p "$GOLDEN_ROOT"

WAS_MOUNTED=0
MNT="/Volumes/OC_ESP"
STAGE=""
if [ -d "$MNT" ] && mount | grep -q " on $MNT "; then
  WAS_MOUNTED=1
fi

cleanup() {
  if [ -n "$STAGE" ] && [ -e "$STAGE" ]; then
    chmod -R u+w "$STAGE" 2>/dev/null || true
    rm -rf "$STAGE" 2>/dev/null || true
  fi
  if [ "$WAS_MOUNTED" -eq 0 ] && [ -d "$MNT" ]; then
    sudo diskutil unmount "$MNT" >/dev/null 2>&1 || true
  fi
}
trap cleanup EXIT

sudo bash "$REPO/platform/tools/macos-dev.sh" mount-esp >/dev/null
[ -d "$MNT" ] && [ -f "$MNT/EFI/OC/config.plist" ] || { echo "ERROR: OC_ESP not mounted ($MNT)" >&2; exit 1; }

STAGE="$(mktemp -d "$GOLDEN_ROOT/.stage-${NAME}.XXXXXX")"

# 1. Copy EFI (excluding stray macOS AppleDouble or ad-hoc .bak/.nsh files)
mkdir -p "$STAGE/EFI" "$STAGE/AuxKC-Kexts" "$STAGE/GPUBundles"
ditto --norsrc --noextattr "$MNT/EFI" "$STAGE/EFI"
find "$STAGE/EFI" \( -name '._*' -o -name '.DS_Store' -o -name 'config.bak' -o -name 'config.plist.bak-*' -o -name '*.nsh' \) -delete
"$OCVAL" "$STAGE/EFI/OC/config.plist" >/dev/null
python3 "$REPO/platform/tools/check_invariants.py" plist "$STAGE/EFI/OC/config.plist" --acpi-dir "$STAGE/EFI/OC/ACPI" --kext-dir "$STAGE/EFI/OC/Kexts" >/dev/null

# 2. Copy live AuxKC XeGfx kexts (full 4-kext KMS + rollback set) + optional NMTrustList.kext
for k in XeGfxAccel.kext XeGfxAGDC.kext XeGfxDisplay.kext XeGfxIntelFB.kext; do
  [ -d "/Library/Extensions/$k" ] || { echo "ERROR: missing /Library/Extensions/$k" >&2; exit 1; }
  ditto --norsrc --noextattr "/Library/Extensions/$k" "$STAGE/AuxKC-Kexts/$k"
done
if [ -d "/Library/Extensions/NMTrustList.kext" ]; then
  ditto --norsrc --noextattr "/Library/Extensions/NMTrustList.kext" "$STAGE/AuxKC-Kexts/NMTrustList.kext"
fi

verify_metal_bundle() {
  local bundle="$1" bin="$2"
  if codesign --verify --strict --deep "$bundle" >/dev/null 2>&1; then
    return 0
  fi
  # xemtl-swap.sh replaces Contents/MacOS/XeMTLDriver with an ad-hoc signed single Mach-O binary
  # whose CDHash is trusted by NMTrust; stale bundle CodeResources can fail --deep even when the
  # binary's own embedded CodeDirectory is valid. Accept a valid 40-hex CDHash on the binary itself.
  local info
  info="$(codesign -dvvv "$bin" 2>&1 || true)"
  if printf '%s\n' "$info" | grep -Eq '^CDHash=[0-9a-f]{40}([[:space:]]|$)'; then
    echo "note: $(basename "$bundle") verified via Mach-O CDHash (single-binary xemtl-swap mode)" >&2
    return 0
  fi
  echo "ERROR: $(basename "$bundle") failed both bundle codesign and Mach-O CDHash verification" >&2
  return 1
}

# 3. Copy live Metal driver binaries + plists + signatures (skip 180 MiB static air-runtime dylibs)
PRIMARY_BIN=""
if [ -f "/Library/GPUBundles/XeMTLDriver.bundle/Contents/MacOS/XeMTLDriver" ]; then
  verify_metal_bundle "/Library/GPUBundles/XeMTLDriver.bundle" "/Library/GPUBundles/XeMTLDriver.bundle/Contents/MacOS/XeMTLDriver"
  mkdir -p "$STAGE/GPUBundles/XeMTLDriver"
  cp "/Library/GPUBundles/XeMTLDriver.bundle/Contents/MacOS/XeMTLDriver" "$STAGE/GPUBundles/XeMTLDriver/XeMTLDriver"
  cp "/Library/GPUBundles/XeMTLDriver.bundle/Contents/Info.plist" "$STAGE/GPUBundles/XeMTLDriver/Info.plist"
  if [ -f "/Library/GPUBundles/XeMTLDriver.bundle/Contents/_CodeSignature/CodeResources" ]; then
    cp "/Library/GPUBundles/XeMTLDriver.bundle/Contents/_CodeSignature/CodeResources" "$STAGE/GPUBundles/XeMTLDriver/CodeResources"
  fi
  PRIMARY_BIN="$STAGE/GPUBundles/XeMTLDriver/XeMTLDriver"
fi
if [ -f "/Library/GPUBundles/NVMTLDriver.bundle/Contents/MacOS/NVMTLDriver" ]; then
  verify_metal_bundle "/Library/GPUBundles/NVMTLDriver.bundle" "/Library/GPUBundles/NVMTLDriver.bundle/Contents/MacOS/NVMTLDriver"
  cp "/Library/GPUBundles/NVMTLDriver.bundle/Contents/MacOS/NVMTLDriver" "$STAGE/GPUBundles/NVMTLDriver"
  cp "/Library/GPUBundles/NVMTLDriver.bundle/Contents/Info.plist" "$STAGE/GPUBundles/Info.plist"
  if [ -f "/Library/GPUBundles/NVMTLDriver.bundle/Contents/_CodeSignature/CodeResources" ]; then
    cp "/Library/GPUBundles/NVMTLDriver.bundle/Contents/_CodeSignature/CodeResources" "$STAGE/GPUBundles/CodeResources"
  fi
  [ -n "$PRIMARY_BIN" ] || PRIMARY_BIN="$STAGE/GPUBundles/NVMTLDriver"
fi
[ -n "$PRIMARY_BIN" ] || { echo "ERROR: missing both XeMTLDriver.bundle and NVMTLDriver.bundle" >&2; exit 1; }
for allow_f in xemtl-allow.txt nvmtl-allow.txt; do
  if [ -f "/Library/GPUBundles/$allow_f" ]; then
    cp "/Library/GPUBundles/$allow_f" "$STAGE/GPUBundles/$allow_f"
  fi
done
if [ -d "/Library/GPUBundles/xemtl" ]; then
  mkdir -p "$STAGE/GPUBundles/xemtl"
  shopt -s nullglob
  for xf in /Library/GPUBundles/xemtl/*; do
    [ -f "$xf" ] || continue
    bn="$(basename "$xf")"
    case "$bn" in
      *.bak|*.pre-*|.DS_Store|._*) continue ;;
    esac
    cp "$xf" "$STAGE/GPUBundles/xemtl/$bn"
  done
  shopt -u nullglob
  [ -f "/Library/GPUBundles/.xemtl-ccs" ] && cp "/Library/GPUBundles/.xemtl-ccs" "$STAGE/GPUBundles/xemtl/xemtl-ccs.flag"
fi

# 3b. Copy KMS bootguard scripts (/usr/local/xegfx/) and custom LaunchDaemons
if [ -d "/usr/local/xegfx" ]; then
  mkdir -p "$STAGE/Bootguard"
  shopt -s nullglob
  for bf in /usr/local/xegfx/*; do
    [ -f "$bf" ] || continue
    bn="$(basename "$bf")"
    case "$bn" in
      *.bak|*.pre-*|.DS_Store|._*) continue ;;
    esac
    cp "$bf" "$STAGE/Bootguard/$bn"
  done
  shopt -u nullglob
fi
for ld in /Library/LaunchDaemons/com.xegfx.m4a2bootguard.plist /Library/LaunchDaemons/com.flmh.disablesleep.plist /Library/LaunchDaemons/com.flmh.nmtrust-recover.plist; do
  if [ -f "$ld" ]; then
    mkdir -p "$STAGE/LaunchDaemons"
    cp "$ld" "$STAGE/LaunchDaemons/$(basename "$ld")"
  fi
done

# 4. Generate minimal README.md (non-derivable metadata only) + SHA256SUMS
GIT_HEAD="$(git -C "$REPO" rev-parse --short HEAD 2>/dev/null || echo unknown)"
MTL_SHA="$(openssl dgst -sha256 -r "$PRIMARY_BIN" | awk '{print $1}')"
KEXT_CNT="$(python3 -c 'import plistlib,sys; c=plistlib.loads(open(sys.argv[1],"rb").read()); print(sum(1 for k in c["Kernel"]["Add"] if k.get("Enabled")))' "$STAGE/EFI/OC/config.plist")"

cat > "$STAGE/README.md" <<EOF
# $NAME

- Captured: \`$(date '+%Y-%m-%d %H:%M %z')\`
- Repo HEAD: \`$GIT_HEAD\`
EOF

python3 - "$STAGE" <<'PY'
from concurrent.futures import ThreadPoolExecutor
import hashlib, os, pathlib, sys

stage = pathlib.Path(sys.argv[1])
rels: list[str] = []
for sub in ("AuxKC-Kexts", "Bootguard", "EFI", "GPUBundles", "LaunchDaemons"):
    sdir = stage / sub
    if not sdir.is_dir():
        continue
    for dp, _, fns in os.walk(sdir):
        for fn in fns:
            if fn == ".DS_Store" or fn.startswith("._"):
                continue
            rels.append((pathlib.Path(dp) / fn).relative_to(stage).as_posix())
rels.sort()

def digest(rel: str) -> tuple[str, str]:
    h = hashlib.sha256()
    with open(stage / rel, "rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest(), rel

with ThreadPoolExecutor(max_workers=min(8, max(1, len(rels)))) as pool:
    rows = list(pool.map(digest, rels))
(stage / "SHA256SUMS").write_text("".join(f"{h}  {r}\n" for h, r in rows), encoding="utf-8")
PY

# 5. Seal read-only & move atomically into firmware/golden/
for sub in EFI AuxKC-Kexts GPUBundles Bootguard LaunchDaemons SHA256SUMS; do
  [ -e "$STAGE/$sub" ] && chmod -R a-w "$STAGE/$sub"
done
mv "$STAGE" "$DEST"
STAGE=""
trap - EXIT
if [ "$WAS_MOUNTED" -eq 0 ]; then
  sudo diskutil unmount "$MNT" >/dev/null 2>&1 || true
fi

# 6. Rolling retention: keep newest KEEP baselines (never delete the just-sealed $DEST)
if [ "$KEEP" -gt 0 ]; then
  shopt -s nullglob
  ALL=("$GOLDEN_ROOT"/baseline-*)
  shopt -u nullglob
  if [ "${#ALL[@]}" -gt "$KEEP" ]; then
    SORTED=()
    while IFS= read -r line; do
      [ "$line" = "$DEST" ] && continue
      SORTED+=("$line")
    done < <(printf '%s\n' "${ALL[@]}" | LC_ALL=C sort)
    DROP_N=$(( ${#ALL[@]} - KEEP ))
    for ((i=0; i<DROP_N && i<${#SORTED[@]}; i++)); do
      old="${SORTED[$i]}"
      chmod -R u+w "$old" 2>/dev/null || true
      rm -rf "$old"
      echo "PRUNED_OLD_BASELINE=$(basename "$old")"
    done
  fi
fi

echo "SEALED_OK name=$NAME kexts=$KEXT_CNT mtl_sha=${MTL_SHA:0:12} keep=$KEEP"
