#!/usr/bin/env python3
"""
Patch VedCloud's Tahoe AirportItlwm (__MAC_26_0) source tree for HUAWEI MateBook 14 2024
(Meteor Lake-H ma-b0 + Intel AX201 hr-b0, PCI 8086:7E40 SUBSYS 00748086 REV 20),
run ASan/UBSan C++ unit tests + firmware round-trip check, compile & sign
AirportItlwm-Tahoe.kext (x86_64), and enforce the static Mach-O undefined-symbol ABI gate.
"""
from pathlib import Path
import concurrent.futures
import hashlib
import json
import os
import plistlib
import re
import shutil
import subprocess
import sys
import zlib

_TOOLS_DIR = str(Path(__file__).resolve().parents[2] / "platform" / "tools")
if _TOOLS_DIR not in sys.path:
    sys.path.insert(0, _TOOLS_DIR)

from _ci_lib import (
    apply_patch_series,
    codesign_bundle,
    git_shallow_clone,
    load_manifest,
    macho_uuid,
    manifest_patches,
    manifest_upstream,
    nm_undef_symbols,
    run,
    toolchain_info,
    write_report,
    zip_and_sha256,
)

ROOT = Path(__file__).resolve().parent
UPSTREAM = ROOT / "upstream"
NET_DIR = UPSTREAM / "tahoe-port" / "Sources" / "Network"
SDK_DIR = UPSTREAM / "MacKernelSDK"
WIFI_PATCHES = manifest_patches("wifi_ax201")
PATCH_FILE, HE_SAFETY_PATCH, QUIET_LQM_PATCH, BT_COEX_PATCH = WIFI_PATCHES
FW_SRC = ROOT / "firmware" / "iwlwifi-ma-b0-hr-b0-83.ucode"
BASELINE_SYMS_JSON = ROOT / "baseline_undef_symbols.json"
OUT_OBJ = ROOT / "build_obj"
DIST = ROOT / "dist"

EXPECTED_FW_SIZE = 1572104
EXPECTED_FW_SHA = "03b67d28b4916634c544e057abdc46b15b636a85064df993ca431fd92fe4a835"
VEDCLOUD_REPO, VEDCLOUD_COMMIT = manifest_upstream("vedcloud_tahoe_wifi")
UPSTREAM_SHA = ""
UPSTREAM_SOURCE = ""

REQUIRED_MARKERS = (
    b"iwlwifi-ma-b0-hr-b0-83.ucode",
    b"ma-b0-hr-b0-api83",
    b"LatitudeWiFiFirmwareSelection",
    b"hr-b0-no-external-pnvm-doorbell",
    b"LatitudeWiFiPNVMMode",
    b"deactivate-keep-configured",
    b"LatitudeWCLLinkUp",
    b"LatitudeWiFiDataQueue0Result",
    b"pbkdf2-failed",
    b"itlwm_scanlog_full",
    b"itlwm_scanlog_period",
    b"itlwm_lqm_period",
    b"FLMHBTCoexMode",
    b"FLMHBTCoexModules",
    b"FLMHBTCoexCaps67",
    b"FLMHBTCoexSendResult",
    b"FLMHBTCoexGeneration",
)


def sparse_clone_upstream():
    global UPSTREAM_SHA, UPSTREAM_SOURCE
    if UPSTREAM.exists():
        shutil.rmtree(UPSTREAM)
    cache = os.environ.get("FLMH_UPSTREAM_CACHE", "").strip()
    if cache and (Path(cache) / "tahoe-port" / "Sources" / "Network" / "itlwm" / "hal_iwx" / "ItlIwx.cpp").is_file():
        cache_p = Path(cache)
        head = subprocess.check_output(["git", "-C", str(cache_p), "rev-parse", "HEAD"], text=True).strip()
        assert head == VEDCLOUD_COMMIT, (
            f"FLMH_UPSTREAM_CACHE HEAD {head} != pinned VEDCLOUD_COMMIT {VEDCLOUD_COMMIT}"
        )
        dirty = subprocess.check_output(["git", "-C", str(cache_p), "status", "--porcelain"], text=True).strip()
        assert not dirty, f"FLMH_UPSTREAM_CACHE has uncommitted changes:\n{dirty}"
        origin = subprocess.check_output(["git", "-C", str(cache_p), "remote", "get-url", "origin"], text=True).strip()
        assert "VedCloud/Meteor-Lake-Xe-LPG-Metal-Graphics" in origin, (
            f"FLMH_UPSTREAM_CACHE origin mismatch: {origin}"
        )
        print(f"Copying verified upstream cache from FLMH_UPSTREAM_CACHE={cache} @ {head}", flush=True)
        shutil.copytree(cache_p, UPSTREAM, symlinks=True)
        UPSTREAM_SHA = head
        UPSTREAM_SOURCE = f"cache:{cache_p}"
    else:
        UPSTREAM_SHA = git_shallow_clone(
            UPSTREAM,
            VEDCLOUD_REPO,
            rev=VEDCLOUD_COMMIT,
            sparse_paths=[
                "tahoe-port/Sources/Network",
                "tahoe-port/Sources/Builders",
                "wireless-sources",
                "MacKernelSDK",
            ],
        )
        UPSTREAM_SOURCE = f"git:{VEDCLOUD_REPO}"
    assert (NET_DIR / "itlwm" / "hal_iwx" / "ItlIwx.cpp").is_file()
    assert (SDK_DIR / "Library" / "x86_64" / "libkmod.a").is_file()


def stage_firmware():
    fw_bytes = FW_SRC.read_bytes()
    fw_sha = hashlib.sha256(fw_bytes).hexdigest()
    assert len(fw_bytes) == EXPECTED_FW_SIZE, f"Unexpected firmware size: {len(fw_bytes)}"
    assert fw_sha == EXPECTED_FW_SHA, f"Unexpected firmware SHA-256: {fw_sha}"

    fw_dir = NET_DIR / "itlwm" / "firmware"
    assert (fw_dir / "iwlwifi-ma-b0-gf-a0-83.ucode").is_file(), "Missing gf-a0-83.ucode in upstream"
    assert (fw_dir / "iwlwifi-ma-b0-gf-a0.pnvm").is_file(), "Missing gf-a0.pnvm in upstream"
    shutil.copy2(FW_SRC, fw_dir / "iwlwifi-ma-b0-hr-b0-83.ucode")
    print(f"Staged verified iwlwifi-ma-b0-hr-b0-83.ucode ({len(fw_bytes)} B, {fw_sha})", flush=True)


def verify_wifi_patches():
    expected = load_manifest()["patch_sha256"]["wifi_ax201"]
    actual = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in WIFI_PATCHES}
    if actual != expected:
        changed = sorted(k for k in actual.keys() | expected.keys() if actual.get(k) != expected.get(k))
        raise ValueError(f"AX201 patch SHA-256 mismatch: {changed}")


def apply_patch():
    verify_wifi_patches()
    apply_patch_series(UPSTREAM, (PATCH_FILE, HE_SAFETY_PATCH), use_git=True)
    wcl_pre = (NET_DIR / "AirportItlwm" / "WCL" / "WCL.cpp").read_text(encoding="utf-8")
    assert "if (portAuthorized && (wclLqmBeacons % 8 == 0))" in wcl_pre, "P1.5 base patch guard: LqmUpdate % 8 must stay untouched in tahoe-ax201.patch"
    apply_patch_series(UPSTREAM, (QUIET_LQM_PATCH, BT_COEX_PATCH), use_git=True)
    iwx = (NET_DIR / "itlwm" / "hal_iwx" / "ItlIwx.cpp").read_text(encoding="utf-8")
    assert "if (my_resp != NULL && sc->sc_cmd_resp_pkt[idx] == my_resp)" in iwx, "Missing my_resp ownership guard in iwx_send_cmd()"
    assert "(!latitude_mld(sc) && version != 1 && version != 2)" in iwx, "Missing latitude_mld(sc) HE setup unlock in iwx_setup_he_rates()"
    sky = (NET_DIR / "AirportItlwm" / "AirportItlwmSkywalkInterface.cpp").read_text(encoding="utf-8")
    assert "ic->ic_curmode < IEEE80211_MODE_11AC" in sky, "Missing 11ax MCS/VHT support in Skywalk interface"
    assert "ni_he_txrate_kbps > 0" in sky, "Missing non-zero HE rate guard in Skywalk interface"
    rem = [i + 1 for i, line in enumerate(iwx.splitlines()) if "iwlwifi-ma-b0-gf-a0-83.ucode" in line]
    assert len(rem) == 3, f"Expected exactly 3 gf-a0-83 lines (helper, pnvm, attach), got lines {rem}"
    # Regression guard (2026-12-03 LMAC 0x1094 / 0x02FD001C): Gen3 AX201/AX210 WRPTR uses 16-bit 0x10000 ring wrap.
    assert "IWX_TFD_QUEUE_SIZE_MAX_GEN3" in iwx, "Gen3 getTxQueueSize() must keep IWX_TFD_QUEUE_SIZE_MAX_GEN3 (0x10000)"
    assert "(ring->cur + 1) % ring->ring_count" not in iwx, "Do not wrap Gen3 ring->cur by 256 (triggers LMAC 0x1094)"
    assert "case IWX_WIDE_ID(IWX_DATA_PATH_GROUP, 0xf8):" in iwx, "Missing 0x5f8 silent-ignore branch in iwx_rx_pkt()"
    wcl_cpp = (NET_DIR / "AirportItlwm" / "WCL" / "WCL.cpp").read_text(encoding="utf-8")
    assert "itlwm_scanlog_full" in wcl_cpp and "itlwm_scanlog_period" in wcl_cpp, "Missing P1.5 boot-arg escape hatches"
    assert "itlwm_lqm_period" in wcl_cpp and "AirportWCL::shouldSendLqmUpdate" in wcl_cpp, "Missing quiet-LQM RSSI/cadence gate"
    assert "getWCL_LOW_LATENCY_INFO_STATS(" in wcl_cpp and "AirportWCL::kLowLatencyStatsSize" in wcl_cpp, "Missing zeroed getWCL_LOW_LATENCY_INFO_STATS handler"
    print(f"Applied {' + '.join(p.name for p in WIFI_PATCHES)} cleanly (remaining gf-a0-83 lines: {rem})", flush=True)


def generate_fw_binary_and_test():
    shutil.copy2(
        UPSTREAM / "wireless-sources" / "LatitudeAWDLFrame.h",
        NET_DIR / "include" / "LatitudeAWDLFrame.h",
    )
    fw_cpp = NET_DIR / "include" / "FwBinary.cpp"
    run(["python3", str(NET_DIR / "scripts" / "zlib_compress_fw.py"), str(fw_cpp), str(NET_DIR / "itlwm" / "firmware")])
    assert fw_cpp.is_file()

    # Verify iwlwifi-ma-b0-hr-b0-83.ucode is embedded and decompresses to exact SHA-256
    text = fw_cpp.read_text(encoding="utf-8", errors="ignore")
    assert '"iwlwifi-ma-b0-hr-b0-83.ucode"' in text, "hr-b0-83.ucode missing from FwBinary.cpp"
    m = re.search(r'"iwlwifi-ma-b0-hr-b0-83\.ucode"\s*,\s*([A-Za-z0-9_]+)\s*,', text)
    assert m, "Could not locate C symbol name for iwlwifi-ma-b0-hr-b0-83.ucode in FwBinary.cpp"
    sym = m.group(1)
    m_arr = re.search(rf'\b{re.escape(sym)}\s*\[\s*\]\s*=\s*\{{([^}}]+)\}}', text, re.S)
    assert m_arr, f"Could not locate byte array definition for {sym}"
    raw_compressed = bytes(int(tok, 0) for tok in re.findall(r'0x[0-9a-fA-F]+|\d+', m_arr.group(1)))
    decompressed = zlib.decompress(raw_compressed)
    dec_sha = hashlib.sha256(decompressed).hexdigest()
    assert len(decompressed) == EXPECTED_FW_SIZE, f"Decompressed size mismatch: {len(decompressed)}"
    assert dec_sha == EXPECTED_FW_SHA, f"Decompressed SHA mismatch: {dec_sha}"
    print(f"PASS: FwBinary.cpp zlib round-trip for {sym} ({len(raw_compressed)} -> {len(decompressed)} B, sha256={dec_sha})", flush=True)

    # Extract REAL patched ItlIwx.cpp getTxQueueSize(), idx, ring->cur, and WRPTR expressions
    # plus header macro definitions to compile & execute the actual driver TX ring logic under ASan/UBSan.
    iwx_cpp = (NET_DIR / "itlwm" / "hal_iwx" / "ItlIwx.cpp").read_text(encoding="utf-8")
    iwx_reg = (NET_DIR / "itlwm" / "hal_iwx" / "if_iwxreg.h").read_text(encoding="utf-8")
    iwx_var = (NET_DIR / "itlwm" / "hal_iwx" / "if_iwxvar.h").read_text(encoding="utf-8")

    def extract_define(src_text: str, name: str) -> str:
        m_def = re.search(rf"^\s*#define\s+{re.escape(name)}\s+(.+?)\s*$", src_text, re.M)
        assert m_def, f"Missing macro #define {name}"
        return f"#define {name} {m_def.group(1)}"

    macro_defs = "\n".join([
        extract_define(iwx_reg, "IWX_TFD_QUEUE_SIZE_MAX"),
        extract_define(iwx_reg, "IWX_TFD_QUEUE_SIZE_MAX_GEN3"),
        extract_define(iwx_reg, "IWX_DEFAULT_QUEUE_SIZE"),
        extract_define(iwx_var, "IWX_DEVICE_FAMILY_AX210"),
    ])

    m_qsz = re.search(r"uint32_t\s+ItlIwx::\s*getTxQueueSize\(\)\s*\{([^}]+)\}", iwx_cpp, re.S)
    assert m_qsz, "Could not locate ItlIwx::getTxQueueSize() in patched ItlIwx.cpp"
    qsz_body = m_qsz.group(1).strip()

    def extract_ring_site(func_name: str):
        m_fn = re.search(rf"int\s+ItlIwx::\s*{re.escape(func_name)}\s*\(", iwx_cpp)
        assert m_fn, f"Could not locate ItlIwx::{func_name}() in patched ItlIwx.cpp"
        end_pos = iwx_cpp.find("\nint ItlIwx::", m_fn.end())
        fn_slice = iwx_cpp[m_fn.start():end_pos if end_pos != -1 else len(iwx_cpp)]
        m_idx = re.search(r"^\s*(idx\s*=\s*[^;]+;)", fn_slice, re.M)
        assert m_idx, f"Could not locate idx assignment in {func_name}"
        m_kick = re.search(
            r"^\s*(ring->cur\s*=\s*[^;]+;)\s*\n\s*IWX_WRITE\(sc,\s*IWX_HBUS_TARG_WRPTR,\s*([^;]+)\);",
            fn_slice,
            re.M,
        )
        assert m_kick, f"Could not locate ring->cur + IWX_HBUS_TARG_WRPTR kick in {func_name}"
        return m_idx.group(1), m_kick.group(1), m_kick.group(2)

    all_wrptr_kicks = re.findall(r"IWX_HBUS_TARG_WRPTR", iwx_cpp)
    assert len(all_wrptr_kicks) == 2, f"Expected exactly 2 IWX_HBUS_TARG_WRPTR kick sites, found {len(all_wrptr_kicks)}"
    cmd_idx_stmt, cmd_cur_stmt, cmd_wrptr_expr = extract_ring_site("iwx_send_cmd")
    tx_idx_stmt, tx_cur_stmt, tx_wrptr_expr = extract_ring_site("iwx_tx")

    # Host C++17 ASan+UBSan unit test for flmh_ma_b0_api83_fw, sc_tid_data[9], WCL decodeJoin, and REAL ItlIwx Gen3 ring wrap
    OUT_OBJ.mkdir(parents=True, exist_ok=True)
    test_cpp = OUT_OBJ / "flmh_ax201_unit_test.cpp"
    test_src = r'''#include <cassert>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include "WCL.hpp"

__MACRO_DEFS__

struct RingHarness {
    struct { int sc_device_family; } com;
    uint32_t getTxQueueSize() {
        __QSZ_BODY__
    }
    struct TxRing {
        uint32_t cur;
        uint32_t ring_count;
        uint32_t qid;
    };
    void step_send_cmd(TxRing *ring, uint32_t &out_idx, uint32_t &out_wrptr) {
        uint32_t idx = 0;
        __CMD_IDX_STMT__
        out_idx = idx;
        __CMD_CUR_STMT__
        out_wrptr = static_cast<uint32_t>(__CMD_WRPTR_EXPR__);
    }
    void step_tx(TxRing *ring, uint32_t &out_idx, uint32_t &out_wrptr) {
        uint32_t idx = 0;
        __TX_IDX_STMT__
        out_idx = idx;
        __TX_CUR_STMT__
        out_wrptr = static_cast<uint32_t>(__TX_WRPTR_EXPR__);
    }
};

static inline bool flmh_ma_b0_api83_fw(const char *fwname) {
    return fwname != nullptr && (
        strcmp(fwname, "iwlwifi-ma-b0-gf-a0-83.ucode") == 0 ||
        strcmp(fwname, "iwlwifi-ma-b0-hr-b0-83.ucode") == 0);
}

struct MockTidData {
    uint16_t qid;
};

struct MockSoftc {
    MockTidData sc_tid_data[9];
    uint64_t mac_ctxt_task_canary[2];
    int first_data_qid;
};

static void write32(uint8_t *p, uint32_t v) {
    p[0] = v & 0xff; p[1] = (v >> 8) & 0xff; p[2] = (v >> 16) & 0xff; p[3] = (v >> 24) & 0xff;
}

int main() {
    assert(flmh_ma_b0_api83_fw("iwlwifi-ma-b0-hr-b0-83.ucode"));
    assert(flmh_ma_b0_api83_fw("iwlwifi-ma-b0-gf-a0-83.ucode"));
    assert(!flmh_ma_b0_api83_fw("iwlwifi-ma-a0-hr-b0-63.ucode"));
    assert(!flmh_ma_b0_api83_fw(nullptr));

    // Real patched ItlIwx.cpp Gen3 TX/CMD ring pointer & descriptor index regression test (2026-12-03 LMAC 0x1094)
    {
        RingHarness gen3{{IWX_DEVICE_FAMILY_AX210}};
        assert(gen3.getTxQueueSize() == 65536u);
        RingHarness legacy{{IWX_DEVICE_FAMILY_AX210 - 1}};
        assert(legacy.getTxQueueSize() == 256u);

        RingHarness::TxRing cmd_ring{0, 256, 0};
        RingHarness::TxRing tx_ring{0, 256, 2};
        for (uint32_t step = 0; step < 65540u; ++step) {
            uint32_t c_idx = 0, c_wr = 0, t_idx = 0, t_wr = 0;
            gen3.step_send_cmd(&cmd_ring, c_idx, c_wr);
            gen3.step_tx(&tx_ring, t_idx, t_wr);
            assert(c_idx == (step & 255u) && c_idx < 256u);
            assert(t_idx == (step & 255u) && t_idx < 256u);
            uint32_t exp_cur = (step + 1u) & 0xffffu;
            assert(cmd_ring.cur == exp_cur && c_wr == exp_cur);
            assert(tx_ring.cur == exp_cur && t_wr == ((2u << 16) | exp_cur));
            // Explicit boundary verification across slot 253..256 (0x02FD001C crash site)
            if (step == 255u) {
                assert(t_idx == 255u && tx_ring.cur == 256u && t_wr == ((2u << 16) | 256u));
            }
            if (step == 65535u) {
                assert(t_idx == 255u && tx_ring.cur == 0u && t_wr == (2u << 16));
            }
        }
    }

    MockSoftc sc{};
    for (int i = 0; i < 9; ++i) sc.sc_tid_data[i].qid = (uint16_t)(i + 1);
    sc.mac_ctxt_task_canary[0] = 0x1122334455667788ULL;
    sc.mac_ctxt_task_canary[1] = 0x99aabbccddeeff00ULL;
    sc.first_data_qid = 10;

    static constexpr int kTidTableCount = (int)(sizeof(sc.sc_tid_data) / sizeof(sc.sc_tid_data[0]));
    static_assert(kTidTableCount == 9, "sc_tid_data must be 9 entries");
    int mgmt_removed = 0;
    for (int tid = 0; tid <= kTidTableCount; ++tid) {
        bool management = (tid == kTidTableCount);
        int queue = management ? sc.first_data_qid : sc.sc_tid_data[tid].qid;
        if (queue == 0 || queue == 0xffff || (!management && queue == sc.first_data_qid)) continue;
        if (management) mgmt_removed++;
        else sc.sc_tid_data[tid].qid = 0xffff;
    }
    assert(mgmt_removed == 1);
    for (int i = 0; i < 9; ++i) assert(sc.sc_tid_data[i].qid == 0xffff);
    assert(sc.mac_ctxt_task_canary[0] == 0x1122334455667788ULL);
    assert(sc.mac_ctxt_task_canary[1] == 0x99aabbccddeeff00ULL);

    // WCL.hpp tests: UTF-8 Chinese SSID with cipher 10 passphrase (8..63 B) & cipher 6 PMK (32 B)
    const uint8_t ssid_zh[9] = {0xe4, 0xbf, 0xa1, 0xe6, 0x81, 0xaf, 0xe7, 0xa7, 0x91};
    uint8_t req[0x2cc] = {};
    write32(req + 0x10, 1);        // lowerAuth = OPEN
    write32(req + 0x14, 1u << 3);  // upperAuth = WPA2_PSK
    write32(req + 0x1c, 9);        // ssidLength
    memcpy(req + 0x20, ssid_zh, 9);
    const char *pass12 = "xinxike12345";
    write32(req + 0x44, 12);       // keyLength
    write32(req + 0x48, 10);       // keyCipher = raw passphrase
    memcpy(req + 0x50, pass12, 12);
    write32(req + 0x214, 1);       // candidate count
    req[0x21c] = 0x02; req[0x21d] = 0x11; req[0x221] = 0x55;

    AirportWCL::JoinRequest j{};
    assert(AirportWCL::decodeJoin(req, sizeof(req), j));
    assert(j.ssidLength == 9 && memcmp(j.ssid, ssid_zh, 9) == 0);
    assert(j.keyLength == 12 && j.keyCipher == 10);
    assert(AirportWCL::classifyLegacyAuth(j) == AirportWCL::LegacyAuth::Personal);

    // 63-byte max raw passphrase
    char pass63[64];
    memset(pass63, 'A', 63); pass63[63] = 0;
    write32(req + 0x44, 63);
    memcpy(req + 0x50, pass63, 63);
    assert(AirportWCL::decodeJoin(req, sizeof(req), j));
    assert(j.keyLength == 63 && AirportWCL::classifyLegacyAuth(j) == AirportWCL::LegacyAuth::Personal);

    // 32-byte pre-derived PMK (keyCipher == 6)
    write32(req + 0x44, 32);
    write32(req + 0x48, 6);
    memset(req + 0x50, 0x5a, 32);
    assert(AirportWCL::decodeJoin(req, sizeof(req), j));
    assert(AirportWCL::classifyLegacyAuth(j) == AirportWCL::LegacyAuth::Personal);

    // Mixed WPA2/WPA3 AKM transition tests: [PSK(2), PSK-SHA256(6), SAE(8)] with cap=0x00, cap=0x80, cap=0xc0
    auto make_rsn = [](uint8_t *buf, uint16_t cap) -> size_t {
        uint8_t payload[] = {
            48, 28,
            1, 0,
            0x00, 0x0f, 0xac, 4,
            1, 0,
            0x00, 0x0f, 0xac, 4,
            3, 0,
            0x00, 0x0f, 0xac, 2,
            0x00, 0x0f, 0xac, 6,
            0x00, 0x0f, 0xac, 8,
            uint8_t(cap & 0xff), uint8_t(cap >> 8)
        };
        memcpy(buf, payload, sizeof(payload));
        return sizeof(payload);
    };
    uint8_t rsn[64];
    size_t len0 = make_rsn(rsn, 0x0000);
    size_t out0 = AirportWCL::selectWPA2TransitionMode(rsn, len0);
    assert(out0 == len0 - 8 && rsn[1] == 20 && rsn[14] == 1 && rsn[19] == 2);

    size_t len80 = make_rsn(rsn, 0x0080);
    size_t out80 = AirportWCL::selectWPA2TransitionMode(rsn, len80);
    assert(out80 == len80 - 8 && rsn[1] == 20 && rsn[14] == 1 && rsn[19] == 2);

    size_t lenc0 = make_rsn(rsn, 0x00c0);
    size_t outc0 = AirportWCL::selectWPA2TransitionMode(rsn, lenc0);
    assert(outc0 == lenc0 && rsn[14] == 3);

    // P1.5 single-variable associated ScanResult throttle + boot-arg kill-switch tests
    assert(AirportWCL::kAssociatedBeaconPublishPeriod == 64u);
    assert(AirportWCL::shouldPublishAssociatedBeacon(false, false, 0));
    assert(AirportWCL::shouldPublishAssociatedBeacon(false, true, 1));
    assert(!AirportWCL::shouldPublishAssociatedBeacon(true, false, 64));
    assert(!AirportWCL::shouldPublishAssociatedBeacon(true, true, 0));
    assert(!AirportWCL::shouldPublishAssociatedBeacon(true, true, 1));
    assert(!AirportWCL::shouldPublishAssociatedBeacon(true, true, 63));
    assert(AirportWCL::shouldPublishAssociatedBeacon(true, true, 64));
    assert(!AirportWCL::shouldPublishAssociatedBeacon(true, true, 65));
    assert(AirportWCL::shouldPublishAssociatedBeacon(true, true, 128));
    assert(AirportWCL::shouldPublishAssociatedBeacon(true, true, 1, 1));
    assert(AirportWCL::shouldPublishAssociatedBeacon(true, false, 1, 1));
    assert(AirportWCL::shouldPublishAssociatedBeacon(true, true, 1, 0));
    assert(!AirportWCL::shouldPublishAssociatedBeacon(true, true, 15, 16));
    assert(AirportWCL::shouldPublishAssociatedBeacon(true, true, 16, 16));

    // Quiet LQM/RSSI + WCL_LOW_LATENCY_INFO_STATS tests
    assert(AirportWCL::kLqmBeaconUpdatePeriod == 48u);
    assert(AirportWCL::kLowLatencyStatsSize == 0x7cu);
    assert(!AirportWCL::shouldSendLqmUpdate(false, 48, -58, -92));
    assert(!AirportWCL::shouldSendLqmUpdate(true, 0, -58, -92));
    assert(!AirportWCL::shouldSendLqmUpdate(true, 48, 0, 0));
    assert(!AirportWCL::shouldSendLqmUpdate(true, 8, -58, -92));
    assert(AirportWCL::shouldSendLqmUpdate(true, 48, -58, -92));
    assert(AirportWCL::shouldSendLqmUpdate(true, 8, -58, -92, 8));
    AirportWCL::LqmBeaconUpdate lqm{};
    assert(!AirportWCL::makeBeaconUpdate(0, lqm, -58, -92));
    assert(AirportWCL::makeBeaconUpdate(48, lqm, -58, -92));
    assert(lqm.rssiValid == 1 && lqm.rssi == -58 && lqm.core0Rssi == -58 && lqm.core1Rssi == -58);
    assert(lqm.noiseValid == 1 && lqm.noise == -92 && lqm.snrValid == 1 && lqm.snr == 34);
    assert(lqm.receivedDelta == 48u && lqm.beaconValid == 1 && lqm.snapshotValid == 1 && lqm.countersValid == 1);

    std::puts("PASS: flmh_ax201_unit_test (fw selector + real ItlIwx Gen3 ring/WRPTR wrap + 9-entry sc_tid_data canary + WCL UTF-8/cipher10/mixed AKM + P1.5 ScanResult throttle + quiet LQM)");
    return 0;
}
'''
    for k, v in (
        ("__MACRO_DEFS__", macro_defs),
        ("__QSZ_BODY__", qsz_body),
        ("__CMD_IDX_STMT__", cmd_idx_stmt),
        ("__CMD_CUR_STMT__", cmd_cur_stmt),
        ("__CMD_WRPTR_EXPR__", cmd_wrptr_expr),
        ("__TX_IDX_STMT__", tx_idx_stmt),
        ("__TX_CUR_STMT__", tx_cur_stmt),
        ("__TX_WRPTR_EXPR__", tx_wrptr_expr),
    ):
        test_src = test_src.replace(k, v)
    test_cpp.write_text(test_src, encoding="utf-8")
    test_exe = OUT_OBJ / "flmh_ax201_unit_test"
    run([
        "xcrun", "clang++", "-std=c++17", "-Wall", "-Wextra", "-Werror",
        "-fsanitize=address,undefined", "-fno-sanitize-recover=all",
        "-I", str(NET_DIR / "AirportItlwm" / "WCL"),
        str(test_cpp), "-o", str(test_exe),
    ])
    run([str(test_exe)])


def probe_version_min() -> str:
    probe_o = OUT_OBJ / "probe_ver.o"
    r = subprocess.run(
        ["xcrun", "clang++", "-arch", "x86_64", "-mmacosx-version-min=26.0", "-x", "c++", "-c", "/dev/null", "-o", str(probe_o)],
        capture_output=True,
        text=True,
    )
    if r.returncode == 0:
        print("Runner clang accepts -mmacosx-version-min=26.0", flush=True)
        return "-mmacosx-version-min=26.0"
    print(f"Runner clang rejected -mmacosx-version-min=26.0 ({r.stderr.strip()}); using -mmacosx-version-min=15.0 with -D__IO80211_TARGET=__MAC_26_0", flush=True)
    return "-mmacosx-version-min=15.0"


def build_kext():
    OUT_OBJ.mkdir(parents=True, exist_ok=True)
    DIST.mkdir(parents=True, exist_ok=True)

    ver_min_flag = probe_version_min()
    include_dirs = [
        NET_DIR / "itl80211" / "openbsd",
        NET_DIR / "itl80211",
        NET_DIR / "include",
        SDK_DIR / "Headers",
    ]
    include_dirs += sorted({p.parent for p in NET_DIR.rglob("*.hpp")} | {p.parent for p in NET_DIR.rglob("*.h")})

    flags = [
        "-arch", "x86_64",
        ver_min_flag,
        "-mkernel", "-fapple-kext", "-nostdinc",
        "-fno-exceptions", "-fno-rtti", "-fno-builtin", "-fno-common",
        "-std=gnu++14", "-O1",
        "-DKERNEL", "-DKERNEL_PRIVATE", "-DDRIVER_PRIVATE", "-DDEBUG=1",
        "-DAIRPORT_WCL", "-DAIRPORT_VTD", "-DAIRPORT",
        "-D__IO80211_TARGET=__MAC_26_0", "-D__PRIVATE_SPI__",
        "-DIO80211FAMILY_V2", "-DIEEE80211_STA_ONLY",
        '-DITLWM_VERSION="2.4.0-0.1.5-p15-flmh-ax201-tahoe"',
        '-DGIT_COMMIT="flmh-ax201"',
        "-Wno-deprecated-declarations", "-Wno-nullability-completeness", "-Wno-register",
        "-include", str(NET_DIR / "itlwm" / "PrivateSPI.pch"),
    ]
    for inc in include_dirs:
        flags += ["-I", str(inc)]

    project = json.loads(
        subprocess.check_output(
            ["plutil", "-convert", "json", "-o", "-", str(NET_DIR / "itlwm.xcodeproj" / "project.pbxproj")]
        )
    )
    objects_map = project["objects"]
    paths = {}

    def walk(node_id, parent):
        d = objects_map[node_id]
        path = (NET_DIR if d.get("sourceTree") == "SOURCE_ROOT" else parent) / d.get("path", "")
        paths[node_id] = path
        for child in d.get("children", []):
            walk(child, path)

    walk(objects_map[project["rootObject"]]["mainGroup"], NET_DIR)
    target = next(
        d for d in objects_map.values()
        if d.get("isa") == "PBXNativeTarget" and d.get("name") == "AirportItlwm-Tahoe"
    )

    sources = []
    for phase in target["buildPhases"]:
        if objects_map[phase]["isa"] == "PBXSourcesBuildPhase":
            for fid in objects_map[phase]["files"]:
                if "fileRef" not in objects_map[fid]:
                    continue
                ref = objects_map[fid]["fileRef"]
                path = paths.get(ref)
                if path is None:
                    candidates = list(NET_DIR.rglob(objects_map[ref]["path"]))
                    assert len(candidates) == 1, f"Ambiguous source {objects_map[ref]['path']}"
                    path = candidates[0]
                assert path.is_file(), f"Missing source: {path}"
                sources.append(path)

    assert len(sources) == 74, f"Expected 74 Tahoe sources, got {len(sources)}"
    print(f"Compiling {len(sources)} translation units for AirportItlwm-Tahoe (x86_64)...", flush=True)

    objs, failures = [], []

    def compile_one(src: Path):
        key = hashlib.sha256(str(src.relative_to(NET_DIR)).encode()).hexdigest()[:12] + "-" + src.stem
        obj, log = OUT_OBJ / (key + ".o"), OUT_OBJ / (key + ".log")
        with log.open("w", encoding="utf-8") as f:
            r = subprocess.run(
                ["xcrun", "clang++", *flags, "-x", "c++", "-c", str(src), "-o", str(obj)],
                stdout=f,
                stderr=subprocess.STDOUT,
            )
        return (src, log, obj) if r.returncode == 0 else (src, log, None)

    with concurrent.futures.ThreadPoolExecutor(max_workers=os.cpu_count() or 4) as pool:
        for i, (src, log, obj) in enumerate(pool.map(compile_one, sources), 1):
            if obj is not None:
                objs.append(obj)
            else:
                failures.append((src, log))
                print(f"FAILED: {src.relative_to(NET_DIR)}", flush=True)
            if i % 15 == 0 or i == len(sources):
                print(f"Compiled {i}/{len(sources)} units", flush=True)

    if failures:
        for src, log in failures:
            print(f"=== ERROR LOG {src} ===\n{log.read_text(encoding='utf-8', errors='replace')[-6000:]}", flush=True)
        sys.exit(1)

    kmod_cpp = OUT_OBJ / "kmod.cpp"
    kmod_cpp.write_text(
        '#include <mach/kmod.h>\n'
        'extern "C" {\n'
        'extern kmod_start_func_t _start;\n'
        'extern kmod_stop_func_t _stop;\n'
        'KMOD_EXPLICIT_DECL(com.zxystd.AirportItlwm, "2.4.0", _start, _stop)\n'
        'kmod_start_func_t *_realmain = 0;\n'
        'kmod_stop_func_t *_antimain = 0;\n'
        'int _kext_apple_cc = __APPLE_CC__;\n'
        '}\n',
        encoding="utf-8",
    )
    kmod_o = OUT_OBJ / "kmod.o"
    run(["xcrun", "clang++", *flags, "-c", str(kmod_cpp), "-o", str(kmod_o)])

    kext_dir = DIST / "AirportItlwm-Tahoe.kext"
    if kext_dir.exists():
        shutil.rmtree(kext_dir)
    (kext_dir / "Contents" / "MacOS").mkdir(parents=True, exist_ok=True)
    binary = kext_dir / "Contents" / "MacOS" / "AirportItlwm"
    run([
        "xcrun", "clang++", "-arch", "x86_64", "-fapple-kext", "-nostdlib",
        "-Xlinker", "-kext",
        *[str(o) for o in objs],
        str(kmod_o),
        str(SDK_DIR / "Library" / "x86_64" / "libkmod.a"),
        "-o", str(binary),
    ])

    info = plistlib.loads((NET_DIR / "AirportItlwm" / "WCL" / "Info.plist").read_bytes())
    subs = {
        "DEVELOPMENT_LANGUAGE": "en",
        "EXECUTABLE_NAME": "AirportItlwm",
        "PRODUCT_BUNDLE_IDENTIFIER": "com.zxystd.AirportItlwm",
        "PRODUCT_NAME": "AirportItlwm",
        "PRODUCT_BUNDLE_PACKAGE_TYPE": "KEXT",
        "MODULE_VERSION": "2.4.0",
    }

    def expand(val):
        if isinstance(val, str):
            for k, v in subs.items():
                val = val.replace(f"$({k})", v)
            assert "$(" not in val, f"Unexpanded macro in Info.plist: {val}"
            return val
        if isinstance(val, dict):
            return {k: expand(v) for k, v in val.items()}
        if isinstance(val, list):
            return [expand(v) for v in val]
        return val

    info = expand(info)
    info["LatitudeAWDLPrivateRevision"] = "0.1.5-p15-flmh-ax201-tahoe"
    info["LatitudeAWDLAirDropQualified"] = False
    info["LatitudeTargetDarwin"] = "25.x"
    info["LatitudeTahoeHardwareQualified"] = False
    match_str = info["IOKitPersonalities"]["itlwm"]["IOPCIMatch"]
    assert "0x7E408086" in match_str or "0x7e408086" in match_str.lower(), f"7E40 missing from IOPCIMatch: {match_str}"
    (kext_dir / "Contents" / "Info.plist").write_bytes(plistlib.dumps(info))

    codesign_bundle(kext_dir)

    # Static KC Undefined-Symbol ABI Gate
    baseline_set = set(json.loads(BASELINE_SYMS_JSON.read_text(encoding="utf-8"))["symbols"])
    new_undef = nm_undef_symbols(binary)
    extra = sorted(set(new_undef) - baseline_set)
    print(f"Undefined symbols: {len(new_undef)} (baseline: {len(baseline_set)}), extra: {len(extra)}", flush=True)
    if extra:
        print("FATAL: Extra undefined symbols not in Tahoe baseline:", extra, flush=True)
        sys.exit(2)

    bin_bytes = binary.read_bytes()
    missing = [s.decode("utf-8") for s in REQUIRED_MARKERS if s not in bin_bytes]
    assert not missing, f"Linked AirportItlwm missing required markers: {missing}"
    bin_sha = hashlib.sha256(bin_bytes).hexdigest()
    bin_uuid = macho_uuid(binary)

    zip_path = DIST / "AirportItlwm-Tahoe-FLMH-AX201.zip"
    zip_sha = zip_and_sha256(kext_dir, zip_path, sequester=True)

    write_report(
        DIST / "BUILD-REPORT.json",
        {
            "target": "macOS Tahoe 26 / Darwin25 x86_64",
            "abi": "__MAC_26_0",
            "versionMinFlag": ver_min_flag,
            "revision": "0.1.5-p15-flmh-ax201-tahoe",
            "upstreamCommit": UPSTREAM_SHA,
            "upstreamSource": UPSTREAM_SOURCE,
            "toolchain": toolchain_info(),
            "reproducibilityNote": "Upstream SHA is pinned; byte-for-byte identity across distinct Xcode/SDK runners is not guaranteed.",
            "firmwareEmbedded": "iwlwifi-ma-b0-hr-b0-83.ucode",
            "firmwareSHA256": EXPECTED_FW_SHA,
            "unitsCompiled": len(sources),
            "binarySize": len(bin_bytes),
            "binaryUUID": bin_uuid,
            "binarySHA256": bin_sha,
            "zipSHA256": zip_sha,
            "undefinedSymbolCount": len(new_undef),
            "baselineUndefinedSymbolCount": len(baseline_set),
            "extraUndefinedSymbols": extra,
            "codesignStrictVerified": True,
        },
        banner="=== BUILD-REPORT.json ===",
    )


def main():
    sparse_clone_upstream()
    stage_firmware()
    apply_patch()
    generate_fw_binary_and_test()
    build_kext()


if __name__ == "__main__":
    main()
