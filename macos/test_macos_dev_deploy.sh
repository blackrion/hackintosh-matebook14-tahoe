#!/bin/bash
# Fast parallel non-destructive unit tests for macos/macos-dev.sh identity gate, verify-esp, and transactional deploy (12 scenarios).
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
source ./macos-dev.sh

scratch="$(mktemp -d ./.macos-dev-deploy-test.XXXXXX)"
trap 'rm -rf "$scratch"' EXIT

fail() { echo "FAIL: $*" >&2; exit 1; }
reject() { if ( "$@" >/dev/null 2>&1 ); then fail "$* unexpectedly succeeded"; fi; }

# Cache the 4 tiny signed mock Mach-O bundles by content hash so repeated runs skip clang+codesign
CACHE_DIR="${FLMH_TEST_CACHE:-/tmp/flmh-test-cache-$(id -u)}/deploy-mocks-v1"
mkdir -p "$CACHE_DIR"

build_mock_kext() {
  local dir="$1" bid="$2" exe="$3" ver="$4" rev="$5" tag="$6" extra_c="$7" res="$8"
  [ -f "$dir/Contents/MacOS/$exe" ] && [ -f "${dir}.ready" ] && return 0
  local parent; parent="$(dirname "$dir")"
  mkdir -p "$parent"
  local tmpd; tmpd="$(mktemp -d "${parent}/.tmp-${tag}.XXXXXX")"
  mkdir -p "$tmpd/Contents/MacOS"
  cat > "$scratch/$tag.c" <<< "$extra_c"
  xcrun clang -arch x86_64 -dynamiclib "$scratch/$tag.c" -o "$tmpd/Contents/MacOS/$exe"
  if [ -n "$res" ]; then mkdir -p "$tmpd/Contents/Resources"; printf '%s' "$res" > "$tmpd/Contents/Resources/mtl_guc_70.bin"; fi
  cat > "$tmpd/Contents/Info.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleIdentifier</key><string>${bid}</string>
  <key>CFBundleExecutable</key><string>${exe}</string>
  <key>CFBundleShortVersionString</key><string>${ver}</string>
  ${rev:+<key>LatitudeAWDLPrivateRevision</key><string>${rev}</string>}
</dict></plist>
EOF
  codesign --force --sign - "$tmpd" >/dev/null 2>&1
  if mv -n "$tmpd" "$dir" 2>/dev/null && [ -f "$dir/Contents/MacOS/$exe" ]; then
    touch "${dir}.ready"
  else
    rm -rf "$tmpd"
    # Wait briefly if a concurrent test run is finishing the same cache entry
    local tries=0
    while [ ! -f "${dir}.ready" ] && [ "$tries" -lt 50 ]; do sleep 0.05; tries=$((tries + 1)); done
  fi
}

GOLDEN_KEXT="$CACHE_DIR/golden/AirportItlwm-Tahoe.kext"
CAND_KEXT="$CACHE_DIR/cand/AirportItlwm-Tahoe.kext"
XG_OLD="$CACHE_DIR/xg-old/XeGfx.kext"
XG_NEW="$CACHE_DIR/xg-new/XeGfx.kext"

build_mock_kext "$GOLDEN_KEXT" "com.zxystd.AirportItlwm" "AirportItlwm" "2.4.0" "0.1.5-flmh-ax201-tahoe" "golden" 'int flmh_dummy_golden(void) { return 22; }' "" & p1=$!
build_mock_kext "$CAND_KEXT"   "com.zxystd.AirportItlwm" "AirportItlwm" "2.4.0" "0.1.5-flmh-ax201-tahoe" "rebuilt" 'int flmh_dummy_rebuilt(void) { return 23; }' "" & p2=$!
build_mock_kext "$XG_OLD"      "org.watchthelight.XeGfx" "XeGfx" "0.0.48" "" "xg_old" 'const char *xg_marker_old(void) { return "xegfx_gt_min xegfx_gt_act mtl_guc_70.bin WindowServer old"; }' "mock-guc-firmware" & p3=$!
build_mock_kext "$XG_NEW"      "org.watchthelight.XeGfx" "XeGfx" "0.0.48" "" "xg_new" 'const char *xg_marker_new(void) { return "xegfx_gt_min xegfx_gt_act mtl_guc_70.bin WindowServer new"; }' "mock-guc-firmware" & p4=$!
wait "$p1" "$p2" "$p3" "$p4"

# Cache hashes, UUIDs, and baseline JSONs alongside the cached mock kexts
if [ ! -f "$CACHE_DIR/meta.env" ] || [ ! -f "$CACHE_DIR/baseline.json" ] || [ ! -f "$CACHE_DIR/baseline_xegfx_symbols.json" ]; then
  /usr/bin/python3 - "$GOLDEN_KEXT/Contents/MacOS/AirportItlwm" "$CAND_KEXT/Contents/MacOS/AirportItlwm" "$XG_OLD/Contents/MacOS/XeGfx" "$XG_NEW/Contents/MacOS/XeGfx" "$XG_NEW/Contents/Resources/mtl_guc_70.bin" "$CACHE_DIR" <<'PY'
import hashlib, json, os, pathlib, re, subprocess, sys
g, c, xo, xn, guc, td = [pathlib.Path(x) for x in sys.argv[1:7]]
def atomic_write(path: pathlib.Path, content: str) -> None:
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(content, encoding="utf-8")
    os.replace(tmp, path)
def info(p):
    sha = hashlib.sha256(p.read_bytes()).hexdigest()
    ot = subprocess.check_output(["otool", "-l", str(p)], text=True)
    uuid = re.search(r"uuid ([0-9A-Fa-f-]+)", ot).group(1).upper()
    return sha, uuid
gs, gu = info(g); cs, cu = info(c); xos, xou = info(xo); xns, xnu = info(xn)
guc_sha = hashlib.sha256(guc.read_bytes()).hexdigest()
def undefs(p):
    out = subprocess.check_output(["xcrun", "nm", "-u", str(p)], text=True)
    return sorted({l.strip() for l in out.splitlines() if l.strip() and not l.strip().endswith(":")})
atomic_write(td / "baseline.json", json.dumps({"symbols": undefs(c)}))
nm_gu = subprocess.check_output(["xcrun", "nm", "-gUm", str(xn)], text=True)
def_non_xg = sorted({m.group(1) for m in re.finditer(r"\) external (\S+)", nm_gu) if not m.group(1).startswith("_xg_")})
atomic_write(td / "baseline_xegfx_symbols.json", json.dumps({"guc_firmware_sha256": guc_sha, "undefined_symbols": undefs(xn), "defined_external_non_xg": def_non_xg}))
atomic_write(td / "meta.env", "\n".join(f"{k}={v}" for k, v in [("GOLDEN_SHA", gs), ("CAND_SHA", cs), ("GOLDEN_UUID", gu), ("CAND_UUID", cu), ("XG_OLD_UUID", xou), ("XG_NEW_UUID", xnu), ("XG_NEW_SHA", xns)]) + "\n")
PY
fi
source "$CACHE_DIR/meta.env"
cp "$CACHE_DIR/baseline.json" "$scratch/baseline.json"
cp "$CACHE_DIR/baseline_xegfx_symbols.json" "$scratch/baseline_xegfx_symbols.json"
[ "$GOLDEN_SHA" != "$CAND_SHA" ] && [ "$GOLDEN_UUID" != "$CAND_UUID" ] || fail "distinct binaries"

REPO_ROOT="$scratch/repo"; mkdir -p "$REPO_ROOT/efi_reference"
printf '{"revision":"0.1.5-flmh-ax201-tahoe","binaryUUID":"%s","binarySHA256":"%s"}\n' "$GOLDEN_UUID" "$GOLDEN_SHA" > "$REPO_ROOT/efi_reference/BUILD-REPORT-v0.1.5.json"
BASELINE_JSON="$scratch/baseline.json"; FLMH_TEST_NO_ROOT=1
cmd_mount_esp() { :; }; sync() { :; }
MOCK_RUNNING_UUID="$GOLDEN_UUID"; MOCK_VERIFY_RC=0; MOCK_AVAIL_KB=400000
kextstat() { printf '   88 0 0xffffff8004f63000 0x1000 0x1000 com.zxystd.AirportItlwm (2.4.0) %s <1>\n' "$MOCK_RUNNING_UUID"; }
cmd_verify_esp() { return "$MOCK_VERIFY_RC"; }
df() { case "${1:-}" in -k|-Pk) printf 'Filesystem 1024-blocks Used Available Capacity Mounted on\n/dev/mock 520000 100000 %s 20%% %s\n' "$MOCK_AVAIL_KB" "$ESP_MNT" ;; *) command df "$@" ;; esac; }

setup_case() {
  DIST_DIR="$scratch/$1/dist"; ESP_MNT="$scratch/$1/esp"
  mkdir -p "$DIST_DIR" "$ESP_MNT/EFI/OC/Kexts" "$ESP_MNT/TahoeXeGfx"
  ditto "$GOLDEN_KEXT" "$ESP_MNT/EFI/OC/Kexts/AirportItlwm-Tahoe.kext"
  ditto "$CAND_KEXT"   "$DIST_DIR/AirportItlwm-Tahoe.kext"
  printf '{"revision":"0.1.5-flmh-ax201-tahoe","binaryUUID":"%s","binarySHA256":"%s"}\n' "$CAND_UUID" "$CAND_SHA" > "$DIST_DIR/BUILD-REPORT.json"
  printf '{"runId":47138698665,"headSha":"afb9f461d7f381f99ae90315f6314811c65b6d8b","binaryUUID":"%s","binarySHA256":"%s"}\n' "$CAND_UUID" "$CAND_SHA" > "$DIST_DIR/FETCH-PROVENANCE.json"
  MOCK_RUNNING_UUID="$GOLDEN_UUID"; MOCK_VERIFY_RC=0; MOCK_AVAIL_KB=400000
}

PIDS=()
# 1. fetch-ci
(
  reject bash -c 'source ./macos-dev.sh; cmd_fetch_ci' 2>/dev/null
  mkdir -p "$scratch/mock-ci"
  ditto -c -k --sequesterRsrc --keepParent "$CAND_KEXT" "$scratch/mock-ci/AirportItlwm-Tahoe-FLMH-AX201.zip"
  CAND_ZIP_SHA="$(sha256_of "$scratch/mock-ci/AirportItlwm-Tahoe-FLMH-AX201.zip")"
  printf '{"revision":"0.1.5-flmh-ax201-tahoe","binaryUUID":"%s","binarySHA256":"%s","zipSHA256":"%s"}\n' "$CAND_UUID" "$CAND_SHA" "$CAND_ZIP_SHA" > "$scratch/mock-ci/BUILD-REPORT.json"
  gh() {
    if [ "$1" = "run" ] && [ "$2" = "view" ]; then printf '{"databaseId":47138698665,"headSha":"afb9f461d7f381f99ae90315f6314811c65b6d8b","conclusion":"success","status":"completed","workflowName":"Build","url":"https://example.invalid"}\n'
    elif [ "$1" = "run" ] && [ "$2" = "download" ]; then local d=""; while [ $# -gt 0 ]; do [ "$1" = "-D" ] && d="$2"; shift; done; cp "$scratch/mock-ci/AirportItlwm-Tahoe-FLMH-AX201.zip" "$scratch/mock-ci/BUILD-REPORT.json" "$d/"
    else return 1; fi
  }
  DIST_DIR="$scratch/fetch-test/dist"
  reject cmd_fetch_ci 47138698665 --commit deadbeef >/dev/null 2>&1
  cmd_fetch_ci 47138698665 --commit afb9f46 >/dev/null
  grep -Fq '"verificationStatus": "experimental-unverified"' "$DIST_DIR/FETCH-PROVENANCE.json" || fail fetch-prov
) & PIDS+=($!)

# 2-7. Deploy & rollback scenarios
( setup_case exp-label; out="$(deploy_kext wifi --expected-run 47138698665 --expected-commit afb9f46)"; printf '%s\n' "$out" | grep -Fq 'experimental-unverified' && [ "$(sha256_of "$ESP_MNT/EFI/OC/Kexts/AirportItlwm-Tahoe.kext/Contents/MacOS/AirportItlwm")" = "$CAND_SHA" ] && [ -f "$ESP_MNT/TahoeXeGfx/check_invariants.py" ] && [ ! -f "$ESP_MNT/TahoeXeGfx/test_gpu_boot_fuse.sh" ] || fail exp-label ) & PIDS+=($!)
( setup_case bad-id; reject deploy_kext wifi --expected-commit deadbeef; reject deploy_kext wifi --expected-uuid 00000000; reject deploy_kext wifi --expected-running-uuid 00000000 ) & PIDS+=($!)
( setup_case drift; MOCK_RUNNING_UUID="11111111-1111-1111-1111-111111111111"; reject deploy_kext wifi ) & PIDS+=($!)
( setup_case low-space; MOCK_AVAIL_KB=1024; reject deploy_kext wifi; [ "$(sha256_of "$ESP_MNT/EFI/OC/Kexts/AirportItlwm-Tahoe.kext/Contents/MacOS/AirportItlwm")" = "$GOLDEN_SHA" ] || fail low-space ) & PIDS+=($!)
( setup_case rollback; MOCK_VERIFY_RC=1; reject deploy_kext wifi --expected-run 47138698665 --expected-commit afb9f46; [ "$(sha256_of "$ESP_MNT/EFI/OC/Kexts/AirportItlwm-Tahoe.kext/Contents/MacOS/AirportItlwm")" = "$GOLDEN_SHA" ] && [ -d "$ESP_MNT/TahoeXeGfx/backups" ] || fail rollback ) & PIDS+=($!)
( setup_case ok; deploy_kext wifi --expected-run 47138698665 --expected-commit afb9f46 --expected-uuid "${CAND_UUID:0:8}" --expected-disk-sha256 "${GOLDEN_SHA:0:12}" >/dev/null; [ "$(sha256_of "$ESP_MNT/EFI/OC/Kexts/AirportItlwm-Tahoe.kext/Contents/MacOS/AirportItlwm")" = "$CAND_SHA" ] && [ ! -e "$ESP_MNT/EFI/OC/Kexts/.prev.AirportItlwm-Tahoe.kext."* ] || fail ok ) & PIDS+=($!)

# 8 + 12. Real cmd_verify_esp git gate AND real `if ! cmd_verify_esp` failure propagation (set -e neutralization fix!)
(
  unset -f cmd_verify_esp; source ./macos-dev.sh
  cmd_mount_esp() { :; }; FLMH_TEST_NO_ROOT=1
  REAL_REPO="$(cd .. && pwd)"; ESP_MNT="$scratch/esp-git-gate"
  mkdir -p "$ESP_MNT/EFI/OC/ACPI" "$ESP_MNT/EFI/OC/Kexts"
  cp "$REAL_REPO/efi_reference/OC/config.plist" "$ESP_MNT/EFI/OC/config.plist"
  cp "$REAL_REPO/efi_reference/OC/ACPI/"*.aml "$ESP_MNT/EFI/OC/ACPI/"
  /usr/bin/python3 - "$ESP_MNT/EFI/OC/config.plist" "$ESP_MNT/EFI/OC/Kexts" <<'PY'
import pathlib, plistlib, sys
cfg = plistlib.loads(pathlib.Path(sys.argv[1]).read_bytes()); kdir = pathlib.Path(sys.argv[2])
for e in cfg["Kernel"]["Add"]:
    if not e.get("Enabled"): continue
    bp, ep = e["BundlePath"], e.get("ExecutablePath", ""); b = kdir / bp
    (b / "Contents").mkdir(parents=True, exist_ok=True)
    ver = "2.9.2" if bp == "VoodooI2C.kext" else ("2.5.3" if bp == "IntelBTPatcher.kext" else "1.0.0")
    info = {"CFBundleShortVersionString": ver}
    if bp == "VoodooI2C.kext/Contents/PlugIns/VoodooGPIO.kext":
        info["IOKitPersonalities"] = {"VoodooGPIOMeteorLakeP": {"IONameMatch": ["INTC105E", "INTC1083"]}}
    (b / "Contents/Info.plist").write_bytes(plistlib.dumps(info))
    if ep: (b / ep).parent.mkdir(parents=True, exist_ok=True); (b / ep).write_bytes(b"\x00s0ixl12noclkpm\x00" if bp == "S0ixStandby.kext" else b"\x00")
PY
  REPO_ROOT="$scratch/dirty-repo"; mkdir -p "$REPO_ROOT"
  git -C "$REPO_ROOT" init -q; git -C "$REPO_ROOT" config user.email test@example.invalid; git -C "$REPO_ROOT" config user.name Test
  echo hi > "$REPO_ROOT/a.txt"; git -C "$REPO_ROOT" add a.txt && git -C "$REPO_ROOT" commit -qm init; echo dirty >> "$REPO_ROOT/a.txt"
  reject cmd_verify_esp
  cmd_verify_esp --allow-dirty >/dev/null
  # Counterexample regression: inside `if ! cmd_verify_esp`, broken plist MUST return non-zero (not fall through to PASS!)
  printf 'not-a-plist' > "$ESP_MNT/EFI/OC/config.plist"
  if cmd_verify_esp --allow-dirty >/dev/null 2>&1; then fail "real cmd_verify_esp swallowed plist failure under if-context!"; fi
) & PIDS+=($!)

# 9. legacy-deploy-xegfx isolates XEGFX-XENEXT-REPORT.json, re-extracts newer zip, and refuses active KMS targets (#25)
(
  CI_DIR="$scratch/xg-ci"; DIST_DIR="$scratch/xg-dist"; ESP_MNT="$scratch/xg-esp"
  mkdir -p "$CI_DIR" "$DIST_DIR" "$ESP_MNT/EFI/OC/Kexts" "$ESP_MNT/TahoeXeGfx"
  cp "$scratch/baseline_xegfx_symbols.json" "$CI_DIR/baseline_xegfx_symbols.json"
  ditto "$XG_OLD" "$ESP_MNT/EFI/OC/Kexts/XeGfx.kext"
  ditto "$XG_OLD" "$DIST_DIR/XeGfx.kext"; touch -t 202601010000 "$DIST_DIR/XeGfx.kext"
  ditto -c -k --keepParent "$XG_NEW" "$DIST_DIR/XeGfx-0.0.48-xenext.zip"
  printf '{"binaryUUID":"00000000-0000-0000-0000-000000000000","binarySHA256":"deadbeef"}\n' > "$DIST_DIR/BUILD-REPORT.json"
  cp "$DIST_DIR/BUILD-REPORT.json" "$DIST_DIR/FETCH-PROVENANCE.json"
  printf '{"binary_uuid":"%s","binary_sha256":"%s"}\n' "$XG_NEW_UUID" "$XG_NEW_SHA" > "$DIST_DIR/XEGFX-XENEXT-REPORT.json"
  kextstat() { printf '   99 0 0xffffff8004f63000 0x1000 0x1000 org.watchthelight.XeGfx (0.0.48) %s <1>\n' "$XG_OLD_UUID"; }
  # Mock non-KMS Track-1 host for legacy rescue path verification
  sysctl() { if [ "${1:-}" = "-n" ] && [ "${2:-}" = "kern.bootargs" ]; then printf '%s\n' "xegfx.nvram_trace=0"; else command sysctl "$@"; fi; }
  kmutil() { printf '%s\n' "org.watchthelight.XeGfxIntelFB (0.10.9)"; }
  deploy_kext xegfx >/dev/null
  [ "$(sha256_of "$ESP_MNT/EFI/OC/Kexts/XeGfx.kext/Contents/MacOS/XeGfx")" = "$XG_NEW_SHA" ] || fail xegfx-reextract
  printf '{"binary_uuid":"11111111-1111-1111-1111-111111111111","binary_sha256":"%s"}\n' "$XG_NEW_SHA" > "$DIST_DIR/XEGFX-XENEXT-REPORT.json"
  reject deploy_kext xegfx --allow-drift
) & PIDS+=($!)

# 13. Issue #25: retired deploy-xegfx refused; legacy-deploy-xegfx refuses KMS host & KMS ESP target without touching target kext
(
  # 13a. Default deploy-xegfx CLI entry point is retired (exit 2)
  set +e
  out_ret="$(bash ./macos-dev.sh deploy-xegfx 2>&1)"
  rc_ret=$?
  set -e
  [ "$rc_ret" -eq 2 ] || fail "retired deploy-xegfx rc=$rc_ret != 2"
  printf '%s\n' "$out_ret" | grep -Fq 'legacy-deploy-xegfx' || fail "retired deploy-xegfx missing rescue hint"

  # 13b. Active KMS host (-xedisp=1 or XeGfxDisplay loaded) refuses legacy-deploy-xegfx and leaves target untouched
  CI_DIR="$scratch/kms-ci"; DIST_DIR="$scratch/kms-dist"; ESP_MNT="$scratch/kms-esp"
  mkdir -p "$CI_DIR" "$DIST_DIR" "$ESP_MNT/EFI/OC/Kexts" "$ESP_MNT/TahoeXeGfx"
  cp "$scratch/baseline_xegfx_symbols.json" "$CI_DIR/baseline_xegfx_symbols.json"
  ditto "$XG_OLD" "$ESP_MNT/EFI/OC/Kexts/XeGfx.kext"
  ditto "$XG_NEW" "$DIST_DIR/XeGfx.kext"
  printf '{"binary_uuid":"%s","binary_sha256":"%s"}\n' "$XG_NEW_UUID" "$XG_NEW_SHA" > "$DIST_DIR/XEGFX-XENEXT-REPORT.json"
  ORIG_KMS_SHA="$(sha256_of "$ESP_MNT/EFI/OC/Kexts/XeGfx.kext/Contents/MacOS/XeGfx")"
  kextstat() { printf '   99 0 0xffffff8004f63000 0x1000 0x1000 org.watchthelight.XeGfx (0.0.44) %s <1>\n' "$XG_OLD_UUID"; }

  sysctl() { if [ "${1:-}" = "-n" ] && [ "${2:-}" = "kern.bootargs" ]; then printf '%s\n' "xegfx.nvram_trace=0 -xedisp=1"; else command sysctl "$@"; fi; }
  kmutil() { printf '%s\n' "org.watchthelight.XeGfxIntelFB (0.10.9)"; }
  reject deploy_kext xegfx
  [ "$(sha256_of "$ESP_MNT/EFI/OC/Kexts/XeGfx.kext/Contents/MacOS/XeGfx")" = "$ORIG_KMS_SHA" ] || fail "kms-bootarg-touched"
  [ ! -e "$ESP_MNT/TahoeXeGfx/XeGfx.kext.golden-0.0.48" ] || fail "kms-bootarg-backup-created"

  # 13c. XeGfxDisplay loaded in kmutil also refuses without touching target
  sysctl() { if [ "${1:-}" = "-n" ] && [ "${2:-}" = "kern.bootargs" ]; then printf '%s\n' "xegfx.nvram_trace=0"; else command sysctl "$@"; fi; }
  kmutil() { printf '%s\n' "org.watchthelight.XeGfxDisplay (0.5)"; }
  reject deploy_kext xegfx
  [ "$(sha256_of "$ESP_MNT/EFI/OC/Kexts/XeGfx.kext/Contents/MacOS/XeGfx")" = "$ORIG_KMS_SHA" ] || fail "kms-display-touched"

  # 13d. Non-KMS host targeting a KMS ESP (config.plist has -xedisp=1) also refuses without touching target
  kmutil() { printf '%s\n' "org.watchthelight.XeGfxIntelFB (0.10.9)"; }
  cp "$(cd .. && pwd)/efi_reference/OC/config.plist" "$ESP_MNT/EFI/OC/config.plist"
  reject deploy_kext xegfx
  [ "$(sha256_of "$ESP_MNT/EFI/OC/Kexts/XeGfx.kext/Contents/MacOS/XeGfx")" = "$ORIG_KMS_SHA" ] || fail "kms-esp-plist-touched"

  # 13e. Explicit --force-legacy-prekms allows intentional Track-1 rollback rescue
  deploy_kext xegfx --force-legacy-prekms >/dev/null
  [ "$(sha256_of "$ESP_MNT/EFI/OC/Kexts/XeGfx.kext/Contents/MacOS/XeGfx")" = "$XG_NEW_SHA" ] || fail "force-legacy-rescue"
) & PIDS+=($!)

rc=0
for pid in "${PIDS[@]}"; do wait "$pid" || rc=1; done
[ "$rc" -eq 0 ] || exit 1
echo "PASS: macos-dev.sh identity gate, verify-esp git/error gate, KMS deploy guard & transactional deploy tests (13 scenarios)"
