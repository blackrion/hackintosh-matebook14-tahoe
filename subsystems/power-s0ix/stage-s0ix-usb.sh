#!/usr/bin/env bash
# stage-s0ix-usb.sh -- Safe single-variable USB EFI generator for FLMH-XX-PCB S0ix testing.
#
# Strictly stages into an isolated output directory or removable USB EFI volume.
# Hard-refuses /Volumes/OC_ESP, internal small Windows EFI partitions (<450 MB),
# and system directories. Never runs pmset or triggers a reboot.
#
# Stages:
#   1 (ec-nolock) : Base EFI + 8-bit NoLock SSDT-BAT0.aml + ECEnabler disabled + Ice Lake CPUID
#   2 (deepidle)  : Stage 1 + flmh-exact/SSDT-DEEPIDLE.aml + S0ixStandby + -s0ixpwrbtnwake + S0ixTools/
#   3 (wake-prw0) : Stage 2 + flmh-exact/SSDT-LIDWAKE.aml + SSDT-LID-PRW0.aml + SSDT-PWRB-PRW0.aml
set -euo pipefail
export LC_ALL=C

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
WORKSPACE_ROOT="${HACKINTOSH_ROOT:-$(cd "$REPO_ROOT/.." && pwd)}"

for _cand in "$REPO_ROOT/platform/tools/_lib.sh" "$SCRIPT_DIR/_lib.sh"; do
  if [ -f "$_cand" ]; then
    # shellcheck source=../../platform/tools/_lib.sh
    source "$_cand"
    break
  fi
done

STAGE="2"
OUT_DIR=""
BASE_EFI=""
S0IX_SRC="${FLMH_S0IX_SRC:-$WORKSPACE_ROOT/firmware/staged-kexts/s0ix-experimental}"
OCVAL_BIN="${FLMH_OCVAL_BIN:-$WORKSPACE_ROOT/tools/bin/ocvalidate}"
KEEP_SMBIOS=0
XEGFX_KEXT=""
S0IX_KEXT_OVERRIDE=""
XEGFX_S0IX_PM=0
S0IX_DEEP_PM=0
S0IX_FLMH_PC10=0
S0IX_LTR_ARG=""
S0IX_LPSSD3=0
S0IX_ECFILTER=0
S0IX_TPMIDLE=0

usage() {
  cat <<'EOF'
Usage:
  bash subsystems/power-s0ix/stage-s0ix-usb.sh --stage <1|2|3> --out <usb_or_dir> [options]

Options:
  --stage <1|2|3>     1=ec-nolock, 2=deepidle (S0ixStandby), 3=wake-prw0 (LIDWAKE _PRW + LID/PWRB PRW0)
  --out <dir>         Target removable USB mount or local staging directory (never OC_ESP or system ESP)
  --base-efi <dir>    Source EFI directory (default: newest firmware/golden/baseline-*/EFI, else efi/reference)
  --s0ix-src <dir>    Override s0ix-experimental directory
  --xegfx-kext <dir>  Overlay an experimental XeGfx.kext bundle onto the staged USB EFI
  --s0ix-kext <dir>   Override S0ixStandby.kext (PC10 default: dist/0.10.0-flmh-d0/S0ixStandby.kext)
  --xegfx-s0ix-pm     Add boot-arg xegfx.s0ix_pm=1 & disable UEFIGraphicsFB.kext on USB EFI (arms XeGfx i915 S0ix PM + clears fWsWait)
  --s0ix-deep-pm      Add sleep-time S0ixStandby PM & PCI dump flags (-s0ixhdapm -s0ixwifipm -s0ixl12 -s0ixclkpm -s0ixpcidump; never -s0ixd3)
  --s0ix-flmh-pc10    Require FLMH 0.10.0 SN740 D0 timing and add -s0ixd3 -s0ixl12 -s0ixl12noclkpm
                      plus the lab-s0ix LTR mask for Deep Idle. Other stages omit LTR override.
  --s0ix-lpssd3       Add -s0ixlpssd3 (0.9.1+: LPSS D3hot during Deep Idle for VoodooI2C/INTC1083)
  --s0ix-ecfilter     Add -s0ixecfilter (0.9.1+: consume EC dark-wake events during Deep Idle)
  --s0ix-tpmidle      Add -s0ixtpmidle (0.10.0+: put Intel PTT firmware TPM CRB into idle to unblock CSME/PC10)
  --keep-smbios       Accepted for compatibility; SMBIOS is always copied verbatim from --base-efi (golden carries the
                      real serials -- the staged USB EFI is private, never commit or share it)
  -h, --help          Show this help
EOF
}

while [ $# -gt 0 ]; do
  case "$1" in
    --stage)         [ $# -ge 2 ] || { echo "ERROR: --stage requires 1|2|3" >&2; exit 2; }; STAGE="$2"; shift 2 ;;
    --out)           [ $# -ge 2 ] || { echo "ERROR: --out requires a directory" >&2; exit 2; }; OUT_DIR="$2"; shift 2 ;;
    --base-efi)      [ $# -ge 2 ] || { echo "ERROR: --base-efi requires a directory" >&2; exit 2; }; BASE_EFI="$2"; shift 2 ;;
    --s0ix-src)      [ $# -ge 2 ] || { echo "ERROR: --s0ix-src requires a directory" >&2; exit 2; }; S0IX_SRC="$2"; shift 2 ;;
    --xegfx-kext)    [ $# -ge 2 ] || { echo "ERROR: --xegfx-kext requires a XeGfx.kext directory" >&2; exit 2; }; XEGFX_KEXT="$2"; shift 2 ;;
    --s0ix-kext)     [ $# -ge 2 ] || { echo "ERROR: --s0ix-kext requires a S0ixStandby.kext directory" >&2; exit 2; }; S0IX_KEXT_OVERRIDE="$2"; shift 2 ;;
    --xegfx-s0ix-pm) XEGFX_S0IX_PM=1; shift ;;
    --s0ix-deep-pm)  S0IX_DEEP_PM=1; shift ;;
    --s0ix-flmh-pc10) S0IX_FLMH_PC10=1; shift ;;
    --s0ix-lpssd3)   S0IX_LPSSD3=1; shift ;;
    --s0ix-ecfilter) S0IX_ECFILTER=1; shift ;;
    --s0ix-tpmidle)  S0IX_TPMIDLE=1; shift ;;
    --keep-smbios)   KEEP_SMBIOS=1; shift ;;
    -h|--help)       usage; exit 0 ;;
    *)               echo "ERROR: Unknown option: $1" >&2; usage >&2; exit 2 ;;
  esac
done

case "$STAGE" in
  1|2|3) ;;
  *) echo "ERROR: --stage must be 1, 2, or 3 (got '$STAGE')" >&2; exit 2 ;;
esac
[ -n "$OUT_DIR" ] || { echo "ERROR: --out <dir> is required" >&2; usage >&2; exit 2; }
# -s0ixd3 is only safe with the FLMH-patched S0ixStandby, and the binary is verified only from stage 2 on
if [ "$S0IX_FLMH_PC10" -eq 1 ] && [ "$STAGE" -lt 2 ]; then
  echo "ERROR: --s0ix-flmh-pc10 needs --stage 2 or 3 (stage 1 ships no S0ixStandby to verify)" >&2; exit 2
fi

# Hard safety guard: never write to OC_ESP, system directories, or internal EFI partitions
/usr/bin/python3 - "$OUT_DIR" <<'PYEOF'
import os, pathlib, plistlib, subprocess, sys

raw = sys.argv[1]
p = pathlib.Path(raw).expanduser()
resolved = p.resolve(strict=False)
s = str(resolved)
for bad in ("/", "/System", "/Library", "/Volumes/OC_ESP", "/usr", "/bin", "/sbin", "/etc", "/private/etc"):
    if s == bad or (bad != "/" and s.startswith(bad + "/")):
        raise SystemExit(f"ABORT: Refusing unsafe/protected target path: {s}")

# If target lives under /Volumes/<vol>, inspect diskutil to refuse OC_ESP or internal Windows EFI
if s.startswith("/Volumes/") and resolved.exists():
    parts = resolved.parts
    if len(parts) >= 3:
        vol_root = pathlib.Path(parts[0]) / parts[1] / parts[2]
        if vol_root.name == "OC_ESP":
            raise SystemExit(f"ABORT: Refusing internal OC_ESP volume: {vol_root}")
        try:
            info = plistlib.loads(subprocess.check_output(["/usr/sbin/diskutil", "info", "-plist", str(vol_root)], stderr=subprocess.DEVNULL))
            vname = str(info.get("VolumeName", ""))
            internal = bool(info.get("Internal", False))
            size = int(info.get("TotalSize", 0))
            if vname == "OC_ESP":
                raise SystemExit(f"ABORT: Refusing OC_ESP volume {vol_root}")
            if internal and size > 0 and size < 450_000_000:
                raise SystemExit(f"ABORT: Refusing small internal EFI volume ({size} B < 450 MB): {vol_root}")
        except subprocess.CalledProcessError:
            pass
PYEOF

# Auto-select base EFI: prefer newest sealed golden baseline EFI (full kexts/drivers), fallback to efi_reference
HAS_FULL_KEXTS=0
if [ -z "$BASE_EFI" ]; then
  shopt -s nullglob
  gdirs=("$WORKSPACE_ROOT"/firmware/golden/baseline-*/)
  shopt -u nullglob
  if [ "${#gdirs[@]}" -gt 0 ]; then
    newest="$(printf '%s\n' "${gdirs[@]}" | LC_ALL=C sort | tail -n 1)"
    if [ -d "${newest%/}/EFI/OC" ]; then
      BASE_EFI="${newest%/}/EFI"
      HAS_FULL_KEXTS=1
    fi
  fi
fi
if [ -z "$BASE_EFI" ]; then
  BASE_EFI="$REPO_ROOT/efi/reference"
fi
[ -f "$BASE_EFI/OC/config.plist" ] || { echo "ERROR: Missing $BASE_EFI/OC/config.plist" >&2; exit 1; }
if [ -d "$BASE_EFI/OC/Kexts/Lilu.kext" ]; then HAS_FULL_KEXTS=1; fi

FLMH_EXACT="$S0IX_SRC/flmh-exact"
if [ -n "$S0IX_KEXT_OVERRIDE" ]; then
  S0IX_KEXT="$S0IX_KEXT_OVERRIDE"
elif [ "$S0IX_FLMH_PC10" -eq 1 ]; then
  S0IX_KEXT="$SCRIPT_DIR/dist/0.10.0-flmh-d0/S0ixStandby.kext"
else
  versions=(0.10.0-flmh 0.9.1-flmh)
  S0IX_KEXT="$S0IX_SRC/unpacked-0.8.2/S0ixStandby.kext"
  for version in "${versions[@]}"; do
    candidate="$S0IX_SRC/unpacked-$version/S0ixStandby.kext"
    if [ -d "$candidate" ]; then S0IX_KEXT="$candidate"; break; fi
  done
fi
NMTRUST_SRC="${FLMH_NMTRUST_SRC:-$WORKSPACE_ROOT/firmware/staged-kexts/nmtrust/NMTrust.kext}"
USBMAP_SRC="$REPO_ROOT/efi/reference/OC/Kexts/USBMap.kext"
[ -f "$REPO_ROOT/efi/reference/OC/ACPI/SSDT-BAT0.aml" ] || { echo "ERROR: Missing repo SSDT-BAT0.aml" >&2; exit 1; }
if [ "$STAGE" -ge 2 ]; then
  [ -f "$FLMH_EXACT/SSDT-DEEPIDLE.aml" ] || { echo "ERROR: Missing $FLMH_EXACT/SSDT-DEEPIDLE.aml" >&2; exit 1; }
  [ -d "$S0IX_KEXT" ] || { echo "ERROR: Missing $S0IX_KEXT (stage S0ixStandby first or specify --s0ix-kext)" >&2; exit 1; }
  if [ "$S0IX_FLMH_PC10" -eq 1 ]; then
    # Keep the experimental mask in the lab slot only. Resolve it before writing the target.
    S0IX_LTR_ARG=$(/usr/bin/python3 - "$REPO_ROOT/efi/slots/lab-s0ix.json" <<'PYLTR'
import json, pathlib, re, sys
args = json.loads(pathlib.Path(sys.argv[1]).read_text())["boot_args_add"]
masks = [arg for arg in args if arg.startswith("s0ixltrignore=")]
if len(masks) != 1 or not re.fullmatch(r"s0ixltrignore=0x[0-9a-fA-F]{8}", masks[0]):
    raise SystemExit("ERROR: expected a single lab-s0ix LTR mask")
print(masks[0])
PYLTR
)
    s0ix_bin="$S0IX_KEXT/Contents/MacOS/S0ixStandby"
    if ! grep -aq 's0ixl12noclkpm' "$s0ix_bin" || ! grep -aq 'SN740 D0 pre-notify' "$s0ix_bin"; then
      echo "ERROR: --s0ix-flmh-pc10 requires FLMH S0ixStandby with the SimpleHDA D3 guard and SN740 D0 timing: $S0IX_KEXT" >&2
      exit 1
    fi
  fi
  if [ "$S0IX_LPSSD3" -eq 1 ] || [ "$S0IX_ECFILTER" -eq 1 ]; then
    _s0ix_ver=$(/usr/bin/python3 - "$S0IX_KEXT" <<'PYVER'
import plistlib, pathlib, sys
try:
    info = plistlib.loads((pathlib.Path(sys.argv[1]) / "Contents/Info.plist").read_bytes())
    print(info.get("CFBundleShortVersionString") or info.get("CFBundleVersion") or "0")
except Exception:
    print("0")
PYVER
)
    _s0ix_ok=$(/usr/bin/python3 - "$_s0ix_ver" <<'PYCMP'
import sys
try:
    parts = tuple(int(x) for x in sys.argv[1].split(".")[:3])
except ValueError:
    parts = (0,)
print(1 if parts >= (0, 9, 1) else 0)
PYCMP
)
    if [ "$_s0ix_ok" != 1 ]; then
      echo "ERROR: -s0ixlpssd3/-s0ixecfilter need S0ixStandby >= 0.9.1 (selected $_s0ix_ver at $S0IX_KEXT)" >&2
      exit 1
    fi
  fi
  if [ "$S0IX_TPMIDLE" -eq 1 ]; then
    if ! grep -aq 's0ixtpmidle' "$S0IX_KEXT/Contents/MacOS/S0ixStandby"; then
      echo "ERROR: --s0ix-tpmidle requires S0ixStandby >= 0.10.0 with -s0ixtpmidle support: $S0IX_KEXT" >&2
      exit 1
    fi
  fi
fi
if [ "$STAGE" -ge 3 ]; then
  [ -f "$FLMH_EXACT/SSDT-LIDWAKE.aml" ] || { echo "ERROR: Missing $FLMH_EXACT/SSDT-LIDWAKE.aml" >&2; exit 1; }
  [ -f "$FLMH_EXACT/SSDT-LID-PRW0.aml" ] || { echo "ERROR: Missing $FLMH_EXACT/SSDT-LID-PRW0.aml" >&2; exit 1; }
  [ -f "$FLMH_EXACT/SSDT-PWRB-PRW0.aml" ] || { echo "ERROR: Missing $FLMH_EXACT/SSDT-PWRB-PRW0.aml" >&2; exit 1; }
fi
if [ -n "$XEGFX_KEXT" ]; then
  [ -f "$XEGFX_KEXT/Contents/MacOS/XeGfx" ] || { echo "ERROR: Invalid --xegfx-kext (missing Contents/MacOS/XeGfx): $XEGFX_KEXT" >&2; exit 1; }
  if ! grep -aq 'mtl_guc_70.bin' "$XEGFX_KEXT/Contents/MacOS/XeGfx"; then
    echo "ERROR: --xegfx-kext is missing embedded mtl_guc_70.bin firmware blob (would wedge GPU at boot): $XEGFX_KEXT" >&2
    exit 1
  fi
fi

mkdir -p "$OUT_DIR"
rm -rf "$OUT_DIR/EFI" "$OUT_DIR/S0ixTools"
mkdir -p "$OUT_DIR/EFI"
ditto --norsrc --noextattr "$BASE_EFI" "$OUT_DIR/EFI"
chmod -R u+w "$OUT_DIR/EFI"
find "$OUT_DIR/EFI" \( -name '._*' -o -name '.DS_Store' \) -delete 2>/dev/null || true

# Stage 1+: overlay verified 8-bit NoLock SSDT-BAT0.aml from repo, plus NMTrust.kext & USBMap.kext when base is older
cp -f "$REPO_ROOT/efi/reference/OC/ACPI/SSDT-BAT0.aml" "$OUT_DIR/EFI/OC/ACPI/SSDT-BAT0.aml"
SYNC_NMTRUST=0
if [ "$HAS_FULL_KEXTS" -eq 1 ] && [ -d "$NMTRUST_SRC" ] && [ ! -d "$OUT_DIR/EFI/OC/Kexts/NMTrust.kext" ]; then
  ditto --norsrc --noextattr "$NMTRUST_SRC" "$OUT_DIR/EFI/OC/Kexts/NMTrust.kext"
  chmod -R u+w "$OUT_DIR/EFI/OC/Kexts/NMTrust.kext"
  SYNC_NMTRUST=1
fi
SYNC_USBMAP=0
if [ "$HAS_FULL_KEXTS" -eq 1 ] && [ -d "$USBMAP_SRC" ] && [ ! -d "$OUT_DIR/EFI/OC/Kexts/USBMap.kext" ]; then
  ditto --norsrc --noextattr "$USBMAP_SRC" "$OUT_DIR/EFI/OC/Kexts/USBMap.kext"
  chmod -R u+w "$OUT_DIR/EFI/OC/Kexts/USBMap.kext"
  SYNC_USBMAP=1
fi

# Stage 2+: overlay flmh-exact/SSDT-DEEPIDLE.aml, S0ixStandby.kext, and S0ixTools/
if [ "$STAGE" -ge 2 ]; then
  cp -f "$FLMH_EXACT/SSDT-DEEPIDLE.aml" "$OUT_DIR/EFI/OC/ACPI/SSDT-DEEPIDLE.aml"
  mkdir -p "$OUT_DIR/EFI/OC/Kexts"
  rm -rf "$OUT_DIR/EFI/OC/Kexts/S0ixStandby.kext"
  ditto --norsrc --noextattr "$S0IX_KEXT" "$OUT_DIR/EFI/OC/Kexts/S0ixStandby.kext"
  chmod -R u+w "$OUT_DIR/EFI/OC/Kexts/S0ixStandby.kext"
  # Inject Meteor Lake SoC-M (CPU model 0xAA = 170) PMC gating map from Linux drivers/platform/x86/intel/pmc/mtl.c
  # (CNP_PMC_HOST_PPFEAR0A 0x1D90 - CNP_PMC_SLP_S0_RES_COUNTER_OFFSET 0x193C = 1108, 8 bytes = 64 IPs).
  /usr/bin/python3 - "$OUT_DIR/EFI/OC/Kexts/S0ixStandby.kext/Contents/Info.plist" <<'PYEOF'
import pathlib, plistlib, sys
p = pathlib.Path(sys.argv[1])
info = plistlib.loads(p.read_bytes())
plats = info.setdefault("IOKitPersonalities", {}).setdefault("S0ixStandby", {}).setdefault("S0ixPlatforms", {})
if "cpu-aa" not in plats:
    plats["cpu-aa"] = {
        "Name": "Meteor Lake SoC-M (Linux mtl_socm_pfear_map)",
        "Gating offset from SLP_S0 counter": 1108,
        "Gating bytes": 8,
        "Non-blocking IPs": ["ISH"],
        "IP names": [
            "PMC", "OPI", "SPI", "XHCI", "SPA", "SPB", "SPC", "GBE",
            "SATA", "DSP0", "DSP1", "DSP2", "DSP3", "SPD", "LPSS", "LPC",
            "SMB", "ISH", "P2SB", "NPK_VNN", "SDX", "SPE", "FUSE", "SBR8",
            "RSVD24", "OTG", "EXI", "CSE", "CSME_KVM", "CSME_PMT", "CSME_CLINK", "CSME_PTIO",
            "CSME_USBR", "CSME_SUSRAM", "CSME_SMT1", "RSVD35", "CSME_SMS2", "CSME_SMS", "CSME_RTC", "CSME_PSF",
            "SBR0", "SBR1", "SBR2", "SBR3", "SBR4", "SBR5", "RSVD46", "PSF1",
            "PSF2", "PSF3", "PSF4", "CNVI", "UFSX2", "EMMC", "SPF", "SBR6",
            "SBR7", "NPK_AON", "HDA4", "HDA5", "HDA6", "PSF6", "RSVD62", "RSVD63",
        ],
    }
    p.write_bytes(plistlib.dumps(info, fmt=plistlib.FMT_XML, sort_keys=False))
PYEOF
  codesign --force --sign - "$OUT_DIR/EFI/OC/Kexts/S0ixStandby.kext" >/dev/null
  if [ -d "$S0IX_SRC/tools" ]; then
    mkdir -p "$OUT_DIR/S0ixTools"
    ditto --norsrc --noextattr "$S0IX_SRC/tools" "$OUT_DIR/S0ixTools"
    chmod +x "$OUT_DIR/S0ixTools"/*.sh 2>/dev/null || true
  fi
fi

# Stage 3: overlay flmh-exact/SSDT-LIDWAKE.aml, SSDT-LID-PRW0.aml & SSDT-PWRB-PRW0.aml
if [ "$STAGE" -ge 3 ]; then
  cp -f "$FLMH_EXACT/SSDT-LIDWAKE.aml" "$OUT_DIR/EFI/OC/ACPI/SSDT-LIDWAKE.aml"
  cp -f "$FLMH_EXACT/SSDT-LID-PRW0.aml" "$OUT_DIR/EFI/OC/ACPI/SSDT-LID-PRW0.aml"
  cp -f "$FLMH_EXACT/SSDT-PWRB-PRW0.aml" "$OUT_DIR/EFI/OC/ACPI/SSDT-PWRB-PRW0.aml"
fi

# Optional experimental XeGfx.kext overlay (USB-only; never touches internal OC_ESP or /Library/Extensions)
if [ -n "$XEGFX_KEXT" ]; then
  mkdir -p "$OUT_DIR/EFI/OC/Kexts"
  rm -rf "$OUT_DIR/EFI/OC/Kexts/XeGfx.kext"
  ditto --norsrc --noextattr "$XEGFX_KEXT" "$OUT_DIR/EFI/OC/Kexts/XeGfx.kext"
  chmod -R u+w "$OUT_DIR/EFI/OC/Kexts/XeGfx.kext"
fi

# Mutate staged config.plist atomically and emit S0IX-STAGE-MANIFEST.json
/usr/bin/python3 - "$OUT_DIR" "$STAGE" "$KEEP_SMBIOS" "$BASE_EFI" "$SYNC_NMTRUST" "$SYNC_USBMAP" "$XEGFX_S0IX_PM" "$S0IX_DEEP_PM" "$S0IX_LTR_ARG" "$S0IX_LPSSD3" "$S0IX_ECFILTER" "$S0IX_TPMIDLE" <<'PYEOF'
import base64, hashlib, json, os, pathlib, plistlib, tempfile, sys

out_dir = pathlib.Path(sys.argv[1])
stage = int(sys.argv[2])
base_efi = sys.argv[4]
sync_nmtrust = sys.argv[5] == "1"
sync_usbmap = sys.argv[6] == "1"
xegfx_s0ix_pm = sys.argv[7] == "1"
s0ix_deep_pm = sys.argv[8] == "1"
s0ix_ltr_arg = sys.argv[9]
s0ix_lpssd3 = sys.argv[10] == "1"
s0ix_ecfilter = sys.argv[11] == "1"
s0ix_tpmidle = sys.argv[12] == "1"
cfg_path = out_dir / "EFI/OC/config.plist"
cfg = plistlib.loads(cfg_path.read_bytes())

NVRAM_GUID = "7C436110-AB2A-4BBB-A880-FE41995C9F82"
ICE_LAKE_CPUID = base64.b64decode("5QYHAAAAAAAAAAAAAAAAAA==")
ICE_LAKE_MASK = base64.b64decode("/////wAAAAAAAAAAAAAAAA==")

# 1. Enforce Ice Lake CPUID 0x000706E5 and disable legacy ECEnabler.kext
emu = cfg.setdefault("Kernel", {}).setdefault("Emulate", {})
emu["Cpuid1Data"] = ICE_LAKE_CPUID
emu["Cpuid1Mask"] = ICE_LAKE_MASK

kadd = cfg.setdefault("Kernel", {}).setdefault("Add", [])
for entry in kadd:
    if entry.get("BundlePath") == "ECEnabler.kext":
        entry["Enabled"] = False

if sync_nmtrust:
    for entry in kadd:
        if entry.get("BundlePath") == "AMFIPass.kext":
            entry["Enabled"] = False
    if not any(e.get("BundlePath") == "NMTrust.kext" for e in kadd):
        nm_entry = {
            "Arch": "x86_64",
            "BundlePath": "NMTrust.kext",
            "Comment": "NMTrust 1.0.0 native AMFI allowlist (synced from staged-kexts)",
            "Enabled": True,
            "ExecutablePath": "Contents/MacOS/NMTrust",
            "MaxKernel": "",
            "MinKernel": "25.0.0",
            "PlistPath": "Contents/Info.plist",
        }
        lilu_idx = next((i for i, e in enumerate(kadd) if e.get("BundlePath") == "Lilu.kext"), -1)
        kadd.insert(lilu_idx + 1, nm_entry)

if sync_usbmap and not any(e.get("BundlePath") == "USBMap.kext" for e in kadd):
    um_entry = {
        "Arch": "x86_64",
        "BundlePath": "USBMap.kext",
        "Comment": "FLMH USBMap HS09/HS10 internal (255)",
        "Enabled": True,
        "ExecutablePath": "",
        "MaxKernel": "",
        "MinKernel": "",
        "PlistPath": "Contents/Info.plist",
    }
    bt_idx = next((i for i, e in enumerate(kadd) if e.get("BundlePath") == "IntelBluetoothFirmware.kext"), len(kadd))
    kadd.insert(bt_idx, um_entry)

def ensure_acpi(path_name: str, comment: str) -> None:
    aadd = cfg.setdefault("ACPI", {}).setdefault("Add", [])
    for e in aadd:
        if e.get("Path") == path_name:
            e["Enabled"] = True
            e["Comment"] = comment
            return
    aadd.append({"Comment": comment, "Enabled": True, "Path": path_name})

def ensure_s0ix_kext() -> None:
    for e in kadd:
        if e.get("BundlePath") == "S0ixStandby.kext":
            e["Enabled"] = True
            return
    entry = {
        "Arch": "x86_64",
        "BundlePath": "S0ixStandby.kext",
        "Comment": "S0ixStandby (USB)",
        "Enabled": True,
        "ExecutablePath": "Contents/MacOS/S0ixStandby",
        "MaxKernel": "",
        "MinKernel": "25.0.0",
        "PlistPath": "Contents/Info.plist",
    }
    insert_at = len(kadd)
    for idx, e in enumerate(kadd):
        if e.get("BundlePath") in ("NMTrust.kext", "Lilu.kext"):
            insert_at = idx + 1
    kadd.insert(insert_at, entry)

# 2. Stage-specific ACPI, kext, and boot-args declarations (idempotent even when --base-efi already has Stage 3 promoted)
DEAD_BOOT_ARG_KEYS = {"xegfxagdc_fbcapex", "xegfxaccel_gpufb", "xegfx_gt_min", "vi2c-idle-ms"}
# Never inherit a diagnostic dump or a different LTR mask from the base.
DEAD_BOOT_ARG_KEYS |= {"-s0ixpmcdump", "s0ixltrignore"}
if sync_nmtrust:
    DEAD_BOOT_ARG_KEYS |= {"amfi_get_out_of_my_way", "amfi", "ipc_control_port_options"}
ba_dict = cfg.setdefault("NVRAM", {}).setdefault("Add", {}).setdefault(NVRAM_GUID, {})
toks = [t for t in str(ba_dict.get("boot-args", "")).split() if t and t.split("=", 1)[0] not in DEAD_BOOT_ARG_KEYS]
if sync_usbmap and "ibtidle=0" not in toks:
    toks.append("ibtidle=0")

def disable_acpi(path_name: str) -> None:
    for e in cfg.setdefault("ACPI", {}).setdefault("Add", []):
        if e.get("Path") == path_name:
            e["Enabled"] = False

if stage >= 2:
    ensure_acpi("SSDT-DEEPIDLE.aml", "FLMH S0ix Deep Idle PEPD (USB stage 2)")
    ensure_s0ix_kext()
    if "-s0ixpwrbtnwake" not in toks:
        toks.append("-s0ixpwrbtnwake")
else:
    disable_acpi("SSDT-DEEPIDLE.aml")
    for entry in kadd:
        if entry.get("BundlePath") == "S0ixStandby.kext":
            entry["Enabled"] = False
    toks = [t for t in toks if t != "-s0ixpwrbtnwake"]

if stage >= 3:
    ensure_acpi("SSDT-LIDWAKE.aml", "FLMH HWEC.LID _PRW GPE 0x6E Darwin-only (USB stage 3)")
    ensure_acpi("SSDT-LID-PRW0.aml", "FLMH HWEC.LID PRW0 GPE 0x6E (USB stage 3)")
    ensure_acpi("SSDT-PWRB-PRW0.aml", "FLMH HWEC.PWRB PRW0 GPE 0x6E (USB stage 3)")
else:
    for p in ("SSDT-LIDWAKE.aml", "SSDT-LID-PRW0.aml", "SSDT-PWRB-PRW0.aml"):
        disable_acpi(p)

if xegfx_s0ix_pm:
    # Disable orphaned UEFIGraphicsFB.kext (IONDRVFramebuffer holds fWsWait=1 forever, blocking
    # native Clamshell Sleep and causing 30s CoreRCPlugin + 90s IOGraphicsFamily sleep timeouts).
    for entry in kadd:
        if entry.get("BundlePath") == "UEFIGraphicsFB.kext":
            entry["Enabled"] = False
    toks = [t for t in toks if t.split("=", 1)[0] != "xegfx.s0ix_pm"]
    toks.append("xegfx.s0ix_pm=1")
else:
    for entry in kadd:
        if entry.get("BundlePath") == "UEFIGraphicsFB.kext":
            entry["Enabled"] = True
    toks = [t for t in toks if t.split("=", 1)[0] != "xegfx.s0ix_pm"]

if s0ix_deep_pm:
    # Stock S0ixStandby -s0ixd3 skips display (class 0x03) but puts SimpleHDA (00:1f.3, class 0x040100) into D3hot
    # because SimpleHDA has no direct IOPCIDevice client. Only enable -s0ixd3 when --s0ix-flmh-pc10 verified our patched kext.
    if not s0ix_ltr_arg:
        toks = [t for t in toks if t not in ("-s0ixd3", "-s0ixl12noclkpm")]
    for flg in ("-s0ixhdapm", "-s0ixwifipm", "-s0ixl12", "-s0ixclkpm", "-s0ixpcidump"):
        if flg not in toks:
            toks.append(flg)
else:
    toks = [t for t in toks if t not in ("-s0ixhdapm", "-s0ixwifipm", "-s0ixl12", "-s0ixclkpm", "-s0ixpcidump", "-s0ixd3", "-s0ixl12noclkpm")]

if s0ix_ltr_arg:
    toks.append(s0ix_ltr_arg)
    for flg in ("-s0ixd3", "-s0ixl12", "-s0ixl12noclkpm"):
        if flg not in toks:
            toks.append(flg)
if s0ix_lpssd3 and stage >= 2:
    if "-s0ixlpssd3" not in toks: toks.append("-s0ixlpssd3")
else:
    toks = [t for t in toks if t != "-s0ixlpssd3"]
if s0ix_ecfilter and stage >= 2:
    if "-s0ixecfilter" not in toks: toks.append("-s0ixecfilter")
else:
    toks = [t for t in toks if t != "-s0ixecfilter"]
if s0ix_tpmidle and stage >= 2:
    if "-s0ixtpmidle" not in toks: toks.append("-s0ixtpmidle")
else:
    toks = [t for t in toks if t != "-s0ixtpmidle"]
ba_dict["boot-args"] = " ".join(toks)

fd, tmp = tempfile.mkstemp(prefix=".cfg.", dir=str(cfg_path.parent))
try:
    with os.fdopen(fd, "wb") as f:
        plistlib.dump(cfg, f, fmt=plistlib.FMT_XML, sort_keys=False)
    os.replace(tmp, cfg_path)
except BaseException:
    os.unlink(tmp)
    raise

def sha(p: pathlib.Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else ""

stage_names = {1: "ec-nolock", 2: "deepidle", 3: "wake-prw0"}
manifest = {
    "stage": stage,
    "stage_name": stage_names[stage],
    "base_efi": base_efi,
    "cpuid1_data_b64": base64.b64encode(ICE_LAKE_CPUID).decode("ascii"),
    "boot_args": ba_dict["boot-args"],
    "acpi_enabled": [a["Path"] for a in cfg["ACPI"]["Add"] if a.get("Enabled")],
    "kexts_enabled": [k["BundlePath"] for k in cfg["Kernel"]["Add"] if k.get("Enabled")],
    "sha256": {
        "SSDT-BAT0.aml": sha(out_dir / "EFI/OC/ACPI/SSDT-BAT0.aml"),
        "SSDT-DEEPIDLE.aml": sha(out_dir / "EFI/OC/ACPI/SSDT-DEEPIDLE.aml"),
        "SSDT-LIDWAKE.aml": sha(out_dir / "EFI/OC/ACPI/SSDT-LIDWAKE.aml"),
        "SSDT-LID-PRW0.aml": sha(out_dir / "EFI/OC/ACPI/SSDT-LID-PRW0.aml"),
        "SSDT-PWRB-PRW0.aml": sha(out_dir / "EFI/OC/ACPI/SSDT-PWRB-PRW0.aml"),
        "S0ixStandby": sha(out_dir / "EFI/OC/Kexts/S0ixStandby.kext/Contents/MacOS/S0ixStandby"),
        "XeGfx": sha(out_dir / "EFI/OC/Kexts/XeGfx.kext/Contents/MacOS/XeGfx"),
    },
}
(out_dir / "S0IX-STAGE-MANIFEST.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
print(f"Staged S0ix USB EFI stage={stage} ({stage_names[stage]}) -> {out_dir}")
PYEOF

# Clean AppleDouble / .DS_Store files on FAT32 USB volumes before validation
find "$OUT_DIR/EFI" \( -name '._*' -o -name '.DS_Store' \) -delete 2>/dev/null || true
if [ -d "$OUT_DIR/S0ixTools" ]; then
  find "$OUT_DIR/S0ixTools" \( -name '._*' -o -name '.DS_Store' \) -delete 2>/dev/null || true
fi

# Post-stage validation: plutil + ocvalidate + check_invariants plist
plutil -lint "$OUT_DIR/EFI/OC/config.plist" >/dev/null
if [ -x "$OCVAL_BIN" ]; then
  "$OCVAL_BIN" "$OUT_DIR/EFI/OC/config.plist" >/dev/null
  echo "PASS: ocvalidate ($OUT_DIR/EFI/OC/config.plist)"
fi
if [ "$HAS_FULL_KEXTS" -eq 1 ]; then
  /usr/bin/python3 "$REPO_ROOT/platform/tools/check_invariants.py" plist "$OUT_DIR/EFI/OC/config.plist" \
    --acpi-dir "$OUT_DIR/EFI/OC/ACPI" --kext-dir "$OUT_DIR/EFI/OC/Kexts"
else
  /usr/bin/python3 "$REPO_ROOT/platform/tools/check_invariants.py" plist "$OUT_DIR/EFI/OC/config.plist" \
    --acpi-dir "$OUT_DIR/EFI/OC/ACPI" --allow-missing-kext-dir
fi
echo "READY: Boot from external USB only. Unplug USB and reboot to return 100% to internal OC_ESP."
