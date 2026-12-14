#!/usr/bin/env python3
"""Offline unit tests for platform/tools/gva_services.py (no real-device probe in CI)."""
from __future__ import annotations

import contextlib
import io
import json
from pathlib import Path
import plistlib
import subprocess
import sys
import tempfile
import unittest

import _paths  # noqa: F401
import gva_services as gs

SECRET = "/var/private-fixture/user-token"
KEYS = [
    "IOGVAScaler", "IOGVACodec", "IOVARendererID", "IODVDBundleName", "MetalPluginName",
    "IOAccelDisplayPipeCapabilities.DisplayPipeSupported", "IOAccelDisplayPipeCapabilities.TransactionsSupported",
]
KBL = {
    "IOClass": "IntelAccelerator", "IOGVAScaler": "Gen95", "IOGVACodec": "Gen95", "IOVARendererID": 0x1080020,
    "IODVDBundleName": "AppleIntelKBLGraphicsVADriver", "MetalPluginName": "AppleIntelKBLGraphicsMTLDriver",
    "IOAccelDisplayPipeCapabilities": {"DisplayPipeSupported": True, "TransactionsSupported": True},
}
ICL = {
    **KBL, "IOGVAScaler": "Gen11", "IOGVACodec": "Gen11", "IOVARendererID": 0x1080080,
    "IODVDBundleName": "AppleIntelICLGraphicsVADriver", "MetalPluginName": "AppleIntelICLGraphicsMTLDriver",
}


def _cp(cmd: list[str], rc: int = 0, out: str = "", err: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(cmd, rc, out, err)


def _pjson(
    props: object, *, service: str = "NMXAccel", count: object = 1, match: object = True, main_match: object = None
) -> str:
    return json.dumps({
        "service": service, "accelerator_count": count, "accelerator_match": match,
        "main_display_match": main_match, "properties": props,
    }) + "\n"


def _plist(path: Path, body: dict[str, object]) -> Path:
    path.write_bytes(plistlib.dumps(body))
    return path


class GvaServicesTests(unittest.TestCase):
    def _runner(self, *, compile_rc: int = 0, os_build: str = "25G342\n", probe_fn=None):
        calls: list[tuple[list[str], object]] = []

        def run(cmd: list[str], **kw):
            calls.append((list(cmd), kw.get("timeout")))
            if cmd[0] == "xcrun":
                return _cp(cmd, compile_rc, "", f"clang-err {SECRET}")
            if cmd[0] == "sw_vers":
                return _cp(cmd, 0, os_build, f"sw-err {SECRET}")
            return probe_fn(cmd) if probe_fn else _cp(cmd, 0, _pjson({}), f"probe-err {SECRET}")

        return run, calls

    def test_plan_and_reject_abbrev(self) -> None:
        r, calls = self._runner()
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = gs.main([], run_cmd=r)
        d = json.loads(buf.getvalue())
        self.assertEqual((rc, d["mode"], d["ok"], d["executed"], d["host_provenance"], calls), (0, "plan", True, False, "unverified", []))
        self.assertNotIn("real_mac_measurement", d)
        self.assertEqual((d["keys"], d["static_templates"]), (KEYS, ["AppleIntelICLGraphics", "AppleIntelKBLGraphics"]))
        for bad in (["--r"], ["--ru"], ["--bogus"]):
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as cm:
                gs.main(bad, run_cmd=r)
            self.assertEqual((cm.exception.code, calls), (2, []))

    def test_nmx_compare_kbl_icl_and_template_errors(self) -> None:
        nmx = {"MetalPluginName": "XeMTLDriver", "IOAccelDisplayPipeCapabilities": {"DisplayPipeSupported": True}}
        r, calls = self._runner(probe_fn=lambda c: _cp(c, 0, _pjson(nmx), f"stderr {SECRET}"))
        with tempfile.TemporaryDirectory() as td:
            p = Path(td)
            (p / "bad.plist").write_bytes(b"not-a-plist")
            tpls = {
                "AppleIntelKBLGraphics": _plist(p / "kbl.plist", {"IOKitPersonalities": {"IntelAccelerator": KBL}}),
                "AppleIntelICLGraphics": _plist(p / "icl.plist", {"IOKitPersonalities": {"ICLAccel": ICL}}),
                "Missing": p / "missing.plist", "Malformed": p / "bad.plist",
                "NoPers": _plist(p / "no.plist", {"IOKitPersonalities": {"Other": {"IOClass": "Other"}}}),
            }
            rc, d = gs.execute(True, run_cmd=r, templates=tpls)
        raw = json.dumps(d)
        self.assertEqual((rc, d["ok"], d["executed"], d["reason"], d["runtime"]["service"], d["runtime"]["os_build"]), (0, True, True, "ok", "NMXAccel", "25G342"))
        self.assertEqual((d["templates"]["AppleIntelKBLGraphics"]["projection"]["IOGVAScaler"], d["templates"]["AppleIntelKBLGraphics"]["projection"]["IOVARendererID"]), ("Gen95", 0x1080020))
        self.assertEqual((d["templates"]["AppleIntelICLGraphics"]["projection"]["IOGVAScaler"], d["templates"]["AppleIntelICLGraphics"]["projection"]["IOVARendererID"]), ("Gen11", 0x1080080))
        self.assertTrue(all(t["real_mac_measurement"] is False for t in d["templates"].values()))
        miss = [k for k in KEYS if k not in ("MetalPluginName", "IOAccelDisplayPipeCapabilities.DisplayPipeSupported")]
        for k in ("AppleIntelKBLGraphics", "AppleIntelICLGraphics"):
            self.assertEqual(d["comparison"][k], {"status": "compared", "same": ["IOAccelDisplayPipeCapabilities.DisplayPipeSupported"], "different": ["MetalPluginName"], "missing": miss})
        self.assertEqual([d["templates"][k]["reason"] for k in ("Missing", "Malformed", "NoPers")], ["template_not_found", "template_unreadable", "personality_not_found"])
        self.assertEqual([d["comparison"][k] for k in ("Missing", "Malformed", "NoPers")], [{"status": "unavailable"}] * 3)
        self.assertTrue(any(c[0] == "xcrun" and "-framework" in c and "CoreGraphics" in c for c, _ in calls))
        self.assertTrue(any(c[1:] == ["--collect"] and t == d["timeout_sec"] for c, t in calls))
        self.assertTrue(all(s not in raw for s in (SECRET, "flmh-gva-", "stderr")))

    def test_project_bool_and_unknown_invalid_never_same(self) -> None:
        weird = {
            "IOClass": "IntelAccelerator", "IOGVAScaler": "unknown", "IOGVACodec": "invalid",
            "IOVARendererID": True, "IODVDBundleName": f"unknown-{SECRET}", "MetalPluginName": False,
            "IOAccelDisplayPipeCapabilities": {"DisplayPipeSupported": 1, "TransactionsSupported": True},
        }
        proj = gs.project(weird)
        self.assertEqual(proj, dict(zip(KEYS, ["invalid", "invalid", "invalid", "other", "invalid", "invalid", True])))
        self.assertNotIn(SECRET, json.dumps(proj))
        r, _ = self._runner(probe_fn=lambda c: _cp(c, 0, _pjson(weird)))
        with tempfile.TemporaryDirectory() as td:
            rc, d = gs.execute(True, run_cmd=r, templates={"W": _plist(Path(td) / "w.plist", {"IOKitPersonalities": {"IntelAccelerator": weird}})})
        self.assertEqual((rc, d["comparison"]["W"]["same"], d["comparison"]["W"]["different"]), (0, [KEYS[-1]], KEYS[:-1]))
        self.assertNotIn(SECRET, json.dumps(d))

    def test_failures_bad_json_timeout_signal_and_privacy(self) -> None:
        cases = [
            (_pjson({}, count=0, match=False), 0, "no_accelerator_found"),
            (_pjson({}, count=1, match=False), 0, "accelerator_not_matched"),
            ("not-json\n", 0, "invalid_probe_output"), (_pjson({}) + _pjson({}), 0, "invalid_probe_output"),
            ("[]\n", 0, "invalid_probe_output"), (_pjson({}, service=SECRET), 0, "invalid_probe_output"),
            (_pjson({}, count=True), 0, "invalid_probe_output"), (_pjson({}, match=1), 0, "invalid_probe_output"),
            (_pjson([]), 0, "invalid_probe_output"), (_pjson({}), 1, "probe_nonzero_exit"), (_pjson({}), -11, "probe_signal"),
        ]
        for out, prc, exp in cases:
            r, _ = self._runner(os_build=f"{SECRET}\n", probe_fn=lambda c, _rc=prc, _o=out: _cp(c, _rc, _o, f"err {SECRET}"))
            rc, d = gs.execute(True, run_cmd=r, templates={})
            raw = json.dumps(d)
            self.assertEqual((rc, d["ok"], d["executed"], d["reason"], d["runtime"]["os_build"]), (1, False, True, exp, "unavailable"))
            if prc < 0:
                self.assertEqual((d["runtime"]["returncode"], d["runtime"]["signal"]), (-11, 11))
            self.assertTrue(all(s not in raw for s in (SECRET, "flmh-gva-")))

        def on_timeout(c):
            raise subprocess.TimeoutExpired(c, 15)

        rc_to, d_to = gs.execute(True, run_cmd=self._runner(probe_fn=on_timeout)[0], templates={})
        self.assertEqual((rc_to, d_to["ok"], d_to["executed"], d_to["reason"]), (1, False, True, "probe_timeout"))
        rc_cf, d_cf = gs.execute(True, run_cmd=self._runner(compile_rc=1)[0], templates={})
        self.assertEqual((rc_cf, d_cf["ok"], d_cf["executed"], d_cf["reason"]), (1, False, False, "compile_failed"))
        self.assertTrue(all(s not in json.dumps(d_to) + json.dumps(d_cf) for s in (SECRET, "flmh-gva-", "clang-err")))

    def test_main_display_match_regression(self) -> None:
        for val in (True, False, None):
            r, _ = self._runner(probe_fn=lambda c, _v=val: _cp(c, 0, _pjson({}, main_match=_v)))
            rc, d = gs.execute(True, run_cmd=r, templates={})
            self.assertEqual((rc, d["ok"], d["reason"]), (0, True, "ok"))
            self.assertIn("main_display_match", d["runtime"])
            self.assertIs(d["runtime"]["main_display_match"], val)
        r_bad, _ = self._runner(probe_fn=lambda c: _cp(c, 0, _pjson({}, main_match=1)))
        rc_bad, d_bad = gs.execute(True, run_cmd=r_bad, templates={})
        self.assertEqual((rc_bad, d_bad["ok"], d_bad["executed"], d_bad["reason"]), (1, False, True, "invalid_probe_output"))

    def test_static_template_ambiguous_and_malformed_xml(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td)
            amb = _plist(p / "amb.plist", {"IOKitPersonalities": {"AccelA": KBL, "AccelB": ICL}})
            bad_xml = p / "bad_xml.plist"
            bad_xml.write_bytes(b'<?xml version="1.0" encoding="UTF-8"?><plist version="1.0"><dict><key>broken')
            res_amb = gs.load_static_template(amb)
            res_xml = gs.load_static_template(bad_xml)
        self.assertEqual(
            (res_amb["status"], res_amb["reason"], res_amb["real_mac_measurement"], res_amb["projection"]),
            ("unavailable", "ambiguous_personality", False, None),
        )
        self.assertEqual(
            (res_xml["status"], res_xml["reason"], res_xml["real_mac_measurement"], res_xml["projection"]),
            ("unavailable", "template_unreadable", False, None),
        )

    @unittest.skipUnless(sys.platform == "darwin", "macOS only")
    def test_macos_compile_and_cli_guards(self) -> None:
        self.assertIn("CoreGraphics", gs.FRAMEWORKS)
        self.assertTrue(gs.PROBE_SRC.is_file(), "missing subsystems/media/gva_service_probe.m")
        with tempfile.TemporaryDirectory(prefix="flmh-gva-test-") as td:
            exe, err, rc = gs.compile_probe(Path(td))
            self.assertEqual((err, rc), (None, 0))
            self.assertIsNotNone(exe)
            for extra in ([], ["--bogus"], ["--help"]):
                p = subprocess.run([str(exe), *extra], capture_output=True, text=True, timeout=5, check=False)
                self.assertEqual((p.returncode, p.stdout), (2, ""))


if __name__ == "__main__":
    unittest.main()
