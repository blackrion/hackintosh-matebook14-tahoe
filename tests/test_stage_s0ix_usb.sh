#!/usr/bin/env bash
# Non-destructive unit tests for subsystems/power-s0ix/stage-s0ix-usb.sh (safety guards + Stage 1/2/3 staging).
set -euo pipefail
export LC_ALL=C

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
WORKSPACE_ROOT="${HACKINTOSH_ROOT:-$(cd "$REPO_ROOT/.." && pwd)}"
STAGE_SH="$REPO_ROOT/subsystems/power-s0ix/stage-s0ix-usb.sh"

TMP="$(mktemp -d "${TMPDIR:-/tmp}/flmh-stage-s0ix-test.XXXXXX")"
S0IX_SRC="$TMP/s0ix-fixture"
trap 'rm -rf "$TMP"' EXIT

fail() { echo "FAIL: $*" >&2; exit 1; }
expect_fail() { if "$@" >/dev/null 2>&1; then fail "unexpectedly succeeded: $*"; fi; }

# 1. Safety guards: must refuse OC_ESP, /System, /Library, and invalid stages
expect_fail bash "$STAGE_SH" --stage 2 --out /Volumes/OC_ESP
expect_fail bash "$STAGE_SH" --stage 2 --out /Volumes/OC_ESP/sub
expect_fail bash "$STAGE_SH" --stage 2 --out /System/Library
expect_fail bash "$STAGE_SH" --stage 2 --out /Library/Extensions
expect_fail bash "$STAGE_SH" --stage 9 --out "$TMP/bad"

# Build a synthetic s0ix-experimental fixture if running in standalone CI without outer workspace
if [ ! -d "$S0IX_SRC/unpacked-0.8.2/S0ixStandby.kext" ]; then
  mkdir -p "$S0IX_SRC/flmh-exact" "$S0IX_SRC/unpacked-0.8.2/S0ixStandby.kext/Contents/MacOS" "$S0IX_SRC/tools"
  # Copy valid ACPI AML header (checksum=0) from SSDT-BAT0.aml as fixture stand-ins
  cp "$REPO_ROOT/efi/reference/OC/ACPI/SSDT-BAT0.aml" "$S0IX_SRC/flmh-exact/SSDT-DEEPIDLE.aml"
  cp "$REPO_ROOT/efi/reference/OC/ACPI/SSDT-BAT0.aml" "$S0IX_SRC/flmh-exact/SSDT-LIDWAKE.aml"
  cp "$REPO_ROOT/efi/reference/OC/ACPI/SSDT-BAT0.aml" "$S0IX_SRC/flmh-exact/SSDT-LID-PRW0.aml"
  cp "$REPO_ROOT/efi/reference/OC/ACPI/SSDT-BAT0.aml" "$S0IX_SRC/flmh-exact/SSDT-PWRB-PRW0.aml"
  cat > "$S0IX_SRC/unpacked-0.8.2/S0ixStandby.kext/Contents/Info.plist" <<'EOF'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleIdentifier</key><string>com.labrouss.S0ixStandby</string>
  <key>CFBundleExecutable</key><string>S0ixStandby</string>
  <key>CFBundleShortVersionString</key><string>0.8.2</string>
</dict></plist>
EOF
  printf 'int s0ix_stub(void) { return 0; }\n' > "$TMP/stub.c"
  xcrun clang -arch x86_64 -dynamiclib "$TMP/stub.c" -o "$S0IX_SRC/unpacked-0.8.2/S0ixStandby.kext/Contents/MacOS/S0ixStandby"
  printf '#!/bin/bash\necho ok\n' > "$S0IX_SRC/tools/s0ix-status.sh"
  # 0.9.1 fixture is the default for new -s0ixlpssd3/-s0ixecfilter runs; keep the 0.8.2 tree as the "old kext" case.
  cp -R "$S0IX_SRC/unpacked-0.8.2/S0ixStandby.kext" "$S0IX_SRC/unpacked-0.9.1-flmh/S0ixStandby.kext" 2>/dev/null || {
    mkdir -p "$S0IX_SRC/unpacked-0.9.1-flmh/S0ixStandby.kext/Contents/MacOS"
    cp -R "$S0IX_SRC/unpacked-0.8.2/S0ixStandby.kext/Contents" "$S0IX_SRC/unpacked-0.9.1-flmh/S0ixStandby.kext/"
  }
  /usr/bin/python3 - "$S0IX_SRC/unpacked-0.9.1-flmh/S0ixStandby.kext/Contents/Info.plist" <<'PYVER'
import plistlib, pathlib, sys
p = pathlib.Path(sys.argv[1]); d = plistlib.loads(p.read_bytes())
d["CFBundleShortVersionString"] = "0.9.1"; d["CFBundleVersion"] = "0.9.1"
p.write_bytes(plistlib.dumps(d))
PYVER
fi

# 2. Stage 1: ec-nolock (no ECEnabler, Ice Lake CPUID, no S0ixStandby)
bash "$STAGE_SH" --stage 1 --base-efi "$REPO_ROOT/efi/reference" --s0ix-src "$S0IX_SRC" --out "$TMP/stage1" >/dev/null
# 3. Stage 2: deepidle (SSDT-DEEPIDLE + S0ixStandby after NMTrust/Lilu + -s0ixpwrbtnwake + S0ixTools)
bash "$STAGE_SH" --stage 2 --base-efi "$REPO_ROOT/efi/reference" --s0ix-src "$S0IX_SRC" --out "$TMP/stage2" >/dev/null
# 4. Stage 3: wake-prw0 (Stage 2 + SSDT-LID-PRW0 + SSDT-PWRB-PRW0 + opt-in --xegfx-s0ix-pm --s0ix-deep-pm)
bash "$STAGE_SH" --stage 3 --xegfx-s0ix-pm --s0ix-deep-pm --s0ix-lpssd3 --s0ix-ecfilter --base-efi "$REPO_ROOT/efi/reference" --s0ix-src "$S0IX_SRC" --out "$TMP/stage3" >/dev/null
# New 0.9.1-only flags must refuse an old 0.8.2 kext rather than silently staging them.
expect_fail bash "$STAGE_SH" --stage 3 --s0ix-lpssd3 --s0ix-kext "$S0IX_SRC/unpacked-0.8.2/S0ixStandby.kext" --base-efi "$REPO_ROOT/efi/reference" --s0ix-src "$S0IX_SRC" --out "$TMP/stage3-old-kext"

/usr/bin/python3 - "$TMP" <<'PYEOF'
import base64, json, pathlib, plistlib, sys

tmp = pathlib.Path(sys.argv[1])
GUID = "7C436110-AB2A-4BBB-A880-FE41995C9F82"

def load_cfg(stage_dir: pathlib.Path):
    return plistlib.loads((stage_dir / "EFI/OC/config.plist").read_bytes())

# Stage 1 checks
c1 = load_cfg(tmp / "stage1")
assert base64.b64encode(c1["Kernel"]["Emulate"]["Cpuid1Data"]).decode() == "5QYHAAAAAAAAAAAAAAAAAA=="
k1_on = [k["BundlePath"] for k in c1["Kernel"]["Add"] if k.get("Enabled")]
assert "ECEnabler.kext" not in k1_on and "S0ixStandby.kext" not in k1_on
a1_on = [a["Path"] for a in c1["ACPI"]["Add"] if a.get("Enabled")]
assert "SSDT-BAT0.aml" in a1_on and "SSDT-DEEPIDLE.aml" not in a1_on

# Stage 2 checks
c2 = load_cfg(tmp / "stage2")
k2_on = [k["BundlePath"] for k in c2["Kernel"]["Add"] if k.get("Enabled")]
assert "S0ixStandby.kext" in k2_on
assert k2_on.index("S0ixStandby.kext") > k2_on.index("Lilu.kext")
assert k2_on.index("S0ixStandby.kext") > k2_on.index("NMTrust.kext")
a2_on = [a["Path"] for a in c2["ACPI"]["Add"] if a.get("Enabled")]
assert "SSDT-DEEPIDLE.aml" in a2_on and "SSDT-LID-PRW0.aml" not in a2_on
ba2 = c2["NVRAM"]["Add"][GUID]["boot-args"].split()
assert "-s0ixpwrbtnwake" in ba2 and "xegfx.s0ix_pm=1" not in ba2 and "-s0ixd3" not in ba2
assert (tmp / "stage2/S0ixTools/s0ix-status.sh").is_file()
assert (tmp / "stage2/EFI/OC/Kexts/S0ixStandby.kext/Contents/MacOS/S0ixStandby").is_file()
s0ix_pl = plistlib.loads((tmp / "stage2/EFI/OC/Kexts/S0ixStandby.kext/Contents/Info.plist").read_bytes())
mtl_pf = s0ix_pl["IOKitPersonalities"]["S0ixStandby"]["S0ixPlatforms"]["cpu-aa"]
assert mtl_pf["Gating offset from SLP_S0 counter"] == 1108 and mtl_pf["Gating bytes"] == 8
assert len(mtl_pf["IP names"]) == 64 and mtl_pf["IP names"][3] == "XHCI" and mtl_pf["IP names"][51] == "CNVI"

# Stage 3 checks
c3 = load_cfg(tmp / "stage3")
for cfg in (c1, c2, c3):
    args = cfg["NVRAM"]["Add"][GUID]["boot-args"].split()
    assert not any(t.startswith("s0ixltrignore=") or t == "-s0ixpmcdump" for t in args)
a3_on = [a["Path"] for a in c3["ACPI"]["Add"] if a.get("Enabled")]
assert "SSDT-DEEPIDLE.aml" in a3_on and "SSDT-LIDWAKE.aml" in a3_on and "SSDT-LID-PRW0.aml" in a3_on and "SSDT-PWRB-PRW0.aml" in a3_on
k3_on = [k["BundlePath"] for k in c3["Kernel"]["Add"] if k.get("Enabled")]
assert "UEFIGraphicsFB.kext" not in k3_on, "Stage 3 with --xegfx-s0ix-pm must disable UEFIGraphicsFB.kext"
ba3 = c3["NVRAM"]["Add"][GUID]["boot-args"].split()
assert "xegfx.s0ix_pm=1" in ba3 and "-s0ixd3" not in ba3 and "-s0ixhdapm" in ba3 and "-s0ixwifipm" in ba3 and "-s0ixpcidump" in ba3
assert "-s0ixlpssd3" in ba3 and "-s0ixecfilter" in ba3
m3 = json.loads((tmp / "stage3/S0IX-STAGE-MANIFEST.json").read_text(encoding="utf-8"))
assert m3["stage"] == 3 and m3["stage_name"] == "wake-prw0"
assert all(len(m3["sha256"][k]) == 64 for k in ("SSDT-BAT0.aml", "SSDT-DEEPIDLE.aml", "SSDT-LIDWAKE.aml", "SSDT-LID-PRW0.aml", "SSDT-PWRB-PRW0.aml", "S0ixStandby"))
PYEOF

# 5. FLMH PC10 binary guard: reject stock kext lacking -s0ixl12noclkpm; accept patched kext and add -s0ixd3 -s0ixl12noclkpm
expect_fail bash "$STAGE_SH" --stage 3 --xegfx-s0ix-pm --s0ix-deep-pm --s0ix-flmh-pc10 \
  --s0ix-kext "$S0IX_SRC/unpacked-0.8.2/S0ixStandby.kext" \
  --base-efi "$REPO_ROOT/efi/reference" --s0ix-src "$S0IX_SRC" --out "$TMP/stage3-stock-reject"

# Exercise the default PC10 path in a temporary repo, even if a local dist already exists.
lab="$TMP/repo/subsystems/power-s0ix"
bundle="$lab/dist/0.10.0-flmh-d0/S0ixStandby.kext"
mkdir -p "$bundle/Contents/MacOS"
ln -s "$REPO_ROOT/efi" "$TMP/repo/efi"
ln -s "$REPO_ROOT/platform" "$TMP/repo/platform"
cp "$STAGE_SH" "$lab/"
sed 's/0\.8\.2/0.10.0/g' "$S0IX_SRC/unpacked-0.8.2/S0ixStandby.kext/Contents/Info.plist" > "$bundle/Contents/Info.plist"
printf 'const char *s0ix_flmh_marker(void) { return "-s0ixl12noclkpm -s0ixtpmidle"; }\n' > "$TMP/stub_flmh.c"
xcrun clang -arch x86_64 -dynamiclib "$TMP/stub_flmh.c" -o "$bundle/Contents/MacOS/S0ixStandby"
# Older FLMH builds share the version and both boot-arg markers but program in D3hot.
expect_fail bash "$STAGE_SH" --stage 3 --s0ix-flmh-pc10 \
  --s0ix-kext "$bundle" \
  --base-efi "$REPO_ROOT/efi/reference" --s0ix-src "$S0IX_SRC" --out "$TMP/stage3-pre-d0"
[ ! -e "$TMP/stage3-pre-d0" ] || fail "D0 check must run before staging"
printf 'const char *s0ix_d0_marker(void) { return "SN740 D0 pre-notify"; }\n' >> "$TMP/stub_flmh.c"
xcrun clang -arch x86_64 -dynamiclib "$TMP/stub_flmh.c" -o "$bundle/Contents/MacOS/S0ixStandby"
# --s0ix-tpmidle must reject a kext without the 0.10.0 s0ixtpmidle marker
expect_fail bash "$STAGE_SH" --stage 3 --s0ix-tpmidle \
  --s0ix-kext "$S0IX_SRC/unpacked-0.8.2/S0ixStandby.kext" \
  --base-efi "$REPO_ROOT/efi/reference" --s0ix-src "$S0IX_SRC" --out "$TMP/stage3-tpm-reject"
bash "$lab/stage-s0ix-usb.sh" --stage 3 --xegfx-s0ix-pm --s0ix-deep-pm --s0ix-flmh-pc10 --s0ix-tpmidle \
  --base-efi "$REPO_ROOT/efi/reference" --s0ix-src "$S0IX_SRC" --out "$TMP/stage3-flmh" >/dev/null

/usr/bin/python3 - "$TMP" <<'PYEOF'
import pathlib, plistlib, sys
tmp = pathlib.Path(sys.argv[1])
GUID = "7C436110-AB2A-4BBB-A880-FE41995C9F82"
c = plistlib.loads((tmp / "stage3-flmh/EFI/OC/config.plist").read_bytes())
ba = c["NVRAM"]["Add"][GUID]["boot-args"].split()
assert "-s0ixd3" in ba and "-s0ixl12noclkpm" in ba and "-s0ixl12" in ba and "-s0ixhdapm" in ba and "-s0ixtpmidle" in ba
assert [t for t in ba if t.startswith("s0ixltrignore=")] == ["s0ixltrignore=0x02000000"]
assert "-s0ixpmcdump" not in ba
PYEOF

echo "PASS: stage-s0ix-usb.sh safety guards + Stage 1/2/3 + cpu-aa + xegfx.s0ix_pm + FLMH D0/LTR + tpmidle"
