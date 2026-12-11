#!/usr/bin/env bash
# nmtrust-sync.sh -- Generate codeless NMTrustList.kext from /Library/GPUBundles
# Mach-O x86_64 CDHashes and (in live mode) rebuild AuxiliaryKernelExtensions.kc.
#
# Scans:
#   - XeMTLDriver.bundle + xemtl/ (active KMS Metal stack)
#   - NVMTLDriver.bundle + nvmtl/ (pre-KMS rollback Metal stack)
# Excludes shader caches (aircache, spvcache, mesa-ro) and non-Mach-O files.
# Never modifies OC_ESP or triggers a reboot.
set -euo pipefail
export LC_ALL=C

usage() {
  cat <<'EOF' >&2
Usage:
  bash subsystems/security/nmtrust-sync.sh --dry-run [--out <dir>] [--bundles-dir <dir>]
  sudo bash subsystems/security/nmtrust-sync.sh [--bundles-dir <dir>] [--ext-dir <dir>] [--auxkc <path>]

Options:
  --dry-run            Scan GPUBundles and generate NMTrustList.kext only (no root, no kmutil)
  --out <dir>          Output directory for NMTrustList.kext (dry-run or staging)
  --bundles-dir <dir>  Override /Library/GPUBundles
  --ext-dir <dir>      Override /Library/Extensions (live mode)
  --auxkc <path>       Override /Library/KernelCollections/AuxiliaryKernelExtensions.kc
  -h, --help           Show this help
EOF
}

DRY_RUN=0
OUT_DIR=""
BUNDLES_DIR="/Library/GPUBundles"
EXT_DIR="/Library/Extensions"
AUXKC="/Library/KernelCollections/AuxiliaryKernelExtensions.kc"
BOOT_KC="/System/Library/KernelCollections/BootKernelExtensions.kc"
SYS_KC="/System/Library/KernelCollections/SystemKernelExtensions.kc"
KERNEL="/System/Library/Kernels/kernel"
APPLE_EXT_DIR="/Library/Apple/System/Library/Extensions"

while [ $# -gt 0 ]; do
  case "$1" in
    --dry-run)     DRY_RUN=1; shift ;;
    --out)         [ $# -ge 2 ] || { echo "ERROR: --out requires a directory" >&2; exit 2; }; OUT_DIR="$2"; shift 2 ;;
    --bundles-dir) [ $# -ge 2 ] || { echo "ERROR: --bundles-dir requires a directory" >&2; exit 2; }; BUNDLES_DIR="$2"; shift 2 ;;
    --ext-dir)     [ $# -ge 2 ] || { echo "ERROR: --ext-dir requires a directory" >&2; exit 2; }; EXT_DIR="$2"; shift 2 ;;
    --auxkc)       [ $# -ge 2 ] || { echo "ERROR: --auxkc requires a path" >&2; exit 2; }; AUXKC="$2"; shift 2 ;;
    -h|--help)     usage; exit 0 ;;
    *)             echo "ERROR: Unknown option: $1" >&2; usage; exit 2 ;;
  esac
done

[ -d "$BUNDLES_DIR" ] || { echo "ERROR: Missing bundles directory: $BUNDLES_DIR" >&2; exit 1; }

if [ "$DRY_RUN" -eq 0 ] && [ "$(id -u)" -ne 0 ]; then
  echo "ERROR: Live mode requires root (use sudo, or pass --dry-run)." >&2
  exit 2
fi

TMP_STAGE="$(mktemp -d "${TMPDIR:-/tmp}/flmh-nmtrust-sync.XXXXXX")"
LIVE_TX=0
HAD_PREV=0
NEWKC=""
cleanup() {
  if [ "$LIVE_TX" -eq 1 ]; then
    echo "ROLLBACK: restoring previous NMTrustList.kext state after failed AuxKC sync" >&2
    rm -f "$NEWKC"
    rm -rf "$EXT_DIR/NMTrustList.kext.sync-new" "$EXT_DIR/NMTrustList.kext"
    if [ "$HAD_PREV" -eq 1 ] && [ -d "$TMP_STAGE/prev-NMTrustList.kext" ]; then
      /usr/bin/ditto --norsrc --noextattr "$TMP_STAGE/prev-NMTrustList.kext" "$EXT_DIR/NMTrustList.kext" 2>/dev/null || true
      chown -R root:wheel "$EXT_DIR/NMTrustList.kext" 2>/dev/null || true
      chmod -R 755 "$EXT_DIR/NMTrustList.kext" 2>/dev/null || true
    fi
  fi
  rm -rf "$TMP_STAGE"
}
trap cleanup EXIT

STAGED_KEXT="$TMP_STAGE/NMTrustList.kext"

/usr/bin/python3 - "$BUNDLES_DIR" "$STAGED_KEXT" <<'PYEOF'
from __future__ import annotations
import os
import pathlib
import plistlib
import re
import subprocess
import sys

bundles_dir = pathlib.Path(sys.argv[1])
out_kext = pathlib.Path(sys.argv[2])

SCAN_SUBDIRS = (
    "XeMTLDriver.bundle",
    "xemtl",
    "NVMTLDriver.bundle",
    "nvmtl",
)
SKIP_DIRS = {"aircache", "spvcache", "mesa-ro"}
REQUIRED_REL = "XeMTLDriver.bundle/Contents/MacOS/XeMTLDriver"
MAX_HASHES = 256


def is_macho_lib_or_bundle(path: pathlib.Path) -> bool:
    out = subprocess.check_output(["/usr/bin/file", "-b", str(path)], text=True, stderr=subprocess.DEVNULL)
    return "Mach-O" in out and ("shared library" in out or "bundle" in out)


def extract_cdhash(path: pathlib.Path) -> str | None:
    for cmd in (
        ["/usr/bin/codesign", "-dvvv", "--arch", "x86_64", str(path)],
        ["/usr/bin/codesign", "-dvvv", str(path)],
    ):
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if proc.returncode != 0:
            continue
        m = re.search(r"^CDHash=([0-9a-f]{40})\b", proc.stderr + "\n" + proc.stdout, re.M)
        if m:
            return m.group(1).lower()
    return None


found_xemtl_driver = False
unsigned: list[str] = []
hash_to_paths: dict[str, list[str]] = {}
scanned_count = 0

for sub in SCAN_SUBDIRS:
    root = bundles_dir / sub
    if not root.exists():
        continue
    for dp, dns, fns in os.walk(root):
        dns[:] = sorted(d for d in dns if d not in SKIP_DIRS)
        for fn in sorted(fns):
            p = pathlib.Path(dp) / fn
            if p.is_symlink() or not p.is_file():
                continue
            if not is_macho_lib_or_bundle(p):
                continue
            scanned_count += 1
            rel = p.relative_to(bundles_dir).as_posix()
            cdh = extract_cdhash(p)
            if not cdh:
                unsigned.append(rel)
                continue
            hash_to_paths.setdefault(cdh, []).append(rel)
            if rel == REQUIRED_REL:
                found_xemtl_driver = True

if not found_xemtl_driver:
    raise SystemExit(f"ABORT: Required active driver binary missing or unsigned: {bundles_dir / REQUIRED_REL}")
if unsigned:
    raise SystemExit("ABORT: Unsigned Mach-O binaries found in GPUBundles (cannot whitelist):\n  - " + "\n  - ".join(unsigned))

unique_hashes = sorted(hash_to_paths.keys())
if not unique_hashes:
    raise SystemExit("ABORT: No Mach-O CDHashes discovered in GPUBundles.")
if len(unique_hashes) > MAX_HASHES:
    raise SystemExit(f"ABORT: Discovered {len(unique_hashes)} unique CDHashes, exceeding NMTrust max ({MAX_HASHES}).")

plist_obj = {
    "CFBundleDevelopmentRegion": "en",
    "CFBundleIdentifier": "com.nullmoth.NMTrustList",
    "CFBundleInfoDictionaryVersion": "6.0",
    "CFBundleName": "NMTrustList",
    "CFBundlePackageType": "KEXT",
    "CFBundleShortVersionString": "1.0.0",
    "CFBundleSignature": "????",
    "CFBundleVersion": "1.0.0",
    "IOKitPersonalities": {
        "NMTrustList": {
            "CFBundleIdentifier": "com.apple.kpi.iokit",
            "IOClass": "IOService",
            "IOMatchCategory": "NMTrustList",
            "IOProviderClass": "IOResources",
            "IOResourceMatch": "IOKit",
            "NMTrustList": True,
            "NMTrustCDHashes": [bytes.fromhex(h) for h in unique_hashes],
        }
    },
    "NSHumanReadableCopyright": "Copyright NullMoth Systems",
    "OSBundleRequired": "Root",
}

contents_dir = out_kext / "Contents"
contents_dir.mkdir(parents=True, exist_ok=True)
plist_path = contents_dir / "Info.plist"
plist_path.write_bytes(plistlib.dumps(plist_obj, fmt=plistlib.FMT_XML, sort_keys=False))

xe_unique = sorted({h for h, ps in hash_to_paths.items() if any(p.startswith(("XeMTLDriver.bundle/", "xemtl/")) for p in ps)})
nv_only = sorted(set(unique_hashes) - set(xe_unique))
print(
    f"Generated NMTrustList.kext: scanned_macho={scanned_count}, "
    f"unique_cdhashes={len(unique_hashes)} (xemtl={len(xe_unique)}, nvmtl_extra={len(nv_only)})"
)
PYEOF

/usr/bin/plutil -lint "$STAGED_KEXT/Contents/Info.plist" >/dev/null

if [ "$DRY_RUN" -eq 1 ]; then
  if [ -n "$OUT_DIR" ]; then
    mkdir -p "$OUT_DIR"
    rm -rf "$OUT_DIR/NMTrustList.kext"
    /usr/bin/ditto "$STAGED_KEXT" "$OUT_DIR/NMTrustList.kext"
    echo "DRY-RUN: wrote $OUT_DIR/NMTrustList.kext"
  else
    echo "DRY-RUN: validated staged NMTrustList.kext (pass --out <dir> to keep output)"
  fi
  exit 0
fi

# Live mode: enforce ESP-only XeGfx invariant before touching /Library/Extensions or AuxKC
if [ -e "$EXT_DIR/XeGfx.kext" ] || [ -L "$EXT_DIR/XeGfx.kext" ]; then
  echo "ABORT: Stray $EXT_DIR/XeGfx.kext detected (XeGfx.kext must remain ESP-only)." >&2
  exit 1
fi

OLD_INS="$(/usr/bin/kmutil inspect -a x86_64 -A "$AUXKC" 2>/dev/null || true)"

# Transactional staging: back up any prior NMTrustList.kext so cleanup() restores it on failure
if [ -d "$EXT_DIR/NMTrustList.kext" ]; then
  /usr/bin/ditto --norsrc --noextattr "$EXT_DIR/NMTrustList.kext" "$TMP_STAGE/prev-NMTrustList.kext"
  HAD_PREV=1
fi
NEWKC="$AUXKC.nmtrust-sync-new"
LIVE_TX=1

rm -rf "$EXT_DIR/NMTrustList.kext.sync-new"
/usr/bin/ditto --norsrc --noextattr "$STAGED_KEXT" "$EXT_DIR/NMTrustList.kext.sync-new"
chown -R root:wheel "$EXT_DIR/NMTrustList.kext.sync-new"
chmod -R 755 "$EXT_DIR/NMTrustList.kext.sync-new"
rm -rf "$EXT_DIR/NMTrustList.kext"
mv -f "$EXT_DIR/NMTrustList.kext.sync-new" "$EXT_DIR/NMTrustList.kext"

# Match setup-all.sh / upstream NullMoth kmutil flags (--allow-missing-kdk, --kernel, Apple Extensions repo)
KARG=(--allow-missing-kdk)
[ -f "$KERNEL" ] && KARG+=(--kernel "$KERNEL")
REPOS=(--repository "$EXT_DIR")
[ -d "$APPLE_EXT_DIR" ] && REPOS+=(--repository "$APPLE_EXT_DIR")

rm -f "$NEWKC"
/usr/bin/kmutil create -n aux \
  --volume-root / \
  "${KARG[@]}" \
  -B "$BOOT_KC" \
  -S "$SYS_KC" \
  "${REPOS[@]}" \
  -A "$NEWKC" \
  -z

[ -s "$NEWKC" ] || { echo "ABORT: kmutil create produced empty AuxKC." >&2; exit 1; }

NEW_INS="$(/usr/bin/kmutil inspect -a x86_64 -A "$NEWKC")"
/usr/bin/python3 - "$OLD_INS" "$NEW_INS" <<'PYEOF'
from __future__ import annotations
import sys

old_ins, new_ins = sys.argv[1], sys.argv[2]


def parse_ids(text: str) -> set[str]:
    out = set()
    for ln in text.splitlines():
        tok = ln.strip().split()
        if tok and "." in tok[0] and not tok[0].startswith(("No ", "auxiliary ", "Extension ")):
            out.add(tok[0])
    return out


old_ids = parse_ids(old_ins)
new_ids = parse_ids(new_ins)

required = {
    "com.nullmoth.NMTrustList",
    "org.watchthelight.XeGfxAGDC",
    "org.watchthelight.XeGfxAccel",
    "org.watchthelight.XeGfxDisplay",
    "org.watchthelight.XeGfxIntelFB",
}
missing = sorted(required - new_ids)
if missing:
    raise SystemExit(f"ABORT: New AuxKC missing required bundle IDs: {missing}")
if "org.watchthelight.XeGfx" in new_ids:
    raise SystemExit("ABORT: org.watchthelight.XeGfx must NEVER be linked into AuxKC")

lost_preserved = sorted(
    k for k in (old_ids - new_ids)
    if k.startswith("com.highpoint-tech.")
    or k.startswith("org.watchthelight.")
    or k == "com.apple.driver.AppleMobileDevice"
)
if lost_preserved:
    raise SystemExit(f"ABORT: New AuxKC dropped previously present kexts: {lost_preserved}")

print(f"Verified new AuxKC: {len(new_ids)} bundles (NMTrustList + 4 XeGfx kexts intact)")
PYEOF

mv -f "$NEWKC" "$AUXKC"
LIVE_TX=0
/usr/sbin/kcditto && sync
echo "PASS: NMTrustList.kext installed and AuxKC rebuilt (reboot manually when ready)."
