#!/usr/bin/env python3
"""Offline unit tests for platform/tools/pixel_transfer.py (no real transfers in CI)."""
from __future__ import annotations

import contextlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import _paths  # noqa: F401
import pixel_transfer as pt


def _cp(cmd: list[str], rc: int = 0, out: str = "", err: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(cmd, rc, out, err)


def _ok(case: str, **ov: object) -> str:
    d: dict[str, object] = {"case": case, "ok": True, "stage": "done", "status": 0, "apple_gva_loaded": False, "xemtl_loaded": True}
    d.update(ov)
    return json.dumps(d) + "\n"


EXPECTED_CASES = ["bgra-copy", "bgra-scale", "nv12-scale", "p010-scale", "nv12-upscale"]


class PixelTransferTests(unittest.TestCase):
    def _invoke(self, argv: list[str], runner) -> tuple[int, dict, str]:
        buf = io.StringIO()
        with mock.patch.object(pt, "PROBE_SRC", Path(__file__)), contextlib.redirect_stdout(buf):
            rc = pt.main(argv, run_cmd=runner)
        text = buf.getvalue()
        return rc, json.loads(text), text

    def _runner(self, *, pids=None, sysctls=None, compile_rc=0, probe_fn=None):
        calls, ran = [], []
        idx = {"pid": 0, "sys": {k: 0 for k in pt.SYSCTL_KEYS}}
        pids = ["200"] if pids is None else pids
        sysctls = {k: ["0"] for k in pt.SYSCTL_KEYS} if sysctls is None else sysctls

        def run(cmd: list[str], **kw):
            calls.append((list(cmd), kw.get("timeout")))
            if cmd[0] == "xcrun":
                return _cp(cmd, compile_rc, "", "clang-stderr /var/secret/compile.c")
            if cmd[0] == "/usr/bin/pgrep":
                v = pids[min(idx["pid"], len(pids) - 1)]
                idx["pid"] += 1
                return _cp(cmd, 1, "", "no proc") if v is None else _cp(cmd, 0, f"{v}\n")
            if cmd[0] == "/usr/sbin/sysctl":
                seq = sysctls.get(cmd[2], [None])
                v = seq[min(idx["sys"][cmd[2]], len(seq) - 1)]
                idx["sys"][cmd[2]] += 1
                return _cp(cmd, 1, "", "unknown oid") if v is None else _cp(cmd, 0, f"{v}\n")
            ran.append(cmd[1])
            return probe_fn(cmd, cmd[1]) if probe_fn else _cp(cmd, 0, _ok(cmd[1]), "probe-stderr /var/secret/run")

        return run, calls, ran

    def test_plan_and_single_case(self) -> None:
        r, calls, ran = self._runner()
        rc, data, _ = self._invoke([], r)
        self.assertEqual((rc, data["mode"], data["executed"], data["private_gva_covered"]), (0, "plan", False, False))
        self.assertEqual((list(pt.CASES), data["cases"], calls, ran), (EXPECTED_CASES, EXPECTED_CASES, [], []))
        rc2, data2, _ = self._invoke(["--case", "nv12-upscale"], r)
        self.assertEqual((rc2, data2["cases"], data2["executed"], calls), (0, ["nv12-upscale"], False, []))
        rc3, data3, _ = self._invoke(["--run", "--case", "nv12-scale"], r)
        self.assertEqual((rc3, data3["ok"], data3["executed"], ran), (0, True, True, ["nv12-scale"]))
        for bad_argv in (["--source", "/tmp/x.c"], ["--r"], ["--ru"], ["--c", "bgra-copy"]):
            r_bad, bad_calls, bad_ran = self._runner()
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as cm:
                pt.main(bad_argv, run_cmd=r_bad)
            self.assertEqual((cm.exception.code, bad_calls, bad_ran), (2, [], []))

    def test_run_success_flags_and_sanitization(self) -> None:
        r, calls, ran = self._runner(probe_fn=lambda cmd, c: _cp(cmd, 0, _ok(c), "raw-stderr /var/secret/p"))
        rc, data, raw = self._invoke(["--run"], r)
        self.assertEqual(
            (rc, data["ok"], data["executed"], data["private_gva_covered"], data["stopped_early"], ran),
            (0, True, True, False, False, EXPECTED_CASES),
        )
        self.assertEqual([item["stage"] for item in data["results"]], ["done"] * 5)
        cc = calls[0][0]
        self.assertEqual(cc[:7], ["xcrun", "clang", "-std=c11", "-Wall", "-Wextra", "-Werror", "-O2"])
        self.assertEqual(Path(cc[cc.index("-o") + 1]).name, "pixel_transfer_probe")
        for fw in pt.FRAMEWORKS:
            self.assertIn(fw, cc)
        self.assertEqual([t for c, t in calls if Path(c[0]).name == "pixel_transfer_probe"], [12, 12, 12, 12, 12])
        for s in ("/var/secret", "flmh-pt-", "raw-stderr"):
            self.assertNotIn(s, raw)

    def test_stage_must_be_done_and_privacy_redacted(self) -> None:
        r_path, _, ran_path = self._runner(
            probe_fn=lambda cmd, c: _cp(cmd, 0, _ok(c, stage="/var/secret/s"), "raw-stderr /var/secret/p")
        )
        rc, data, raw = self._invoke(["--run"], r_path)
        self.assertEqual(
            (rc, data["ok"], data["executed"], data["reason"], data["stopped_early"], ran_path),
            (1, False, True, "fake_success", True, ["bgra-copy"]),
        )
        self.assertEqual(data["results"][0]["stage"], "<redacted>")
        for s in ("/var/secret", "flmh-pt-", "raw-stderr"):
            self.assertNotIn(s, raw)

        r_stage, _, ran_stage = self._runner(probe_fn=lambda cmd, c: _cp(cmd, 0, _ok(c, stage="xfer")))
        rc2, data2, _ = self._invoke(["--run"], r_stage)
        self.assertEqual(
            (rc2, data2["ok"], data2["executed"], data2["reason"], data2["results"][0]["stage"], ran_stage),
            (1, False, True, "fake_success", "xfer", ["bgra-copy"]),
        )

        r_nl, _, ran_nl = self._runner(probe_fn=lambda cmd, c: _cp(cmd, 0, _ok(c, stage="done\n")))
        rc3, data3, _ = self._invoke(["--run"], r_nl)
        self.assertEqual(
            (rc3, data3["ok"], data3["executed"], data3["reason"], data3["results"][0]["stage"], ran_nl),
            (1, False, True, "fake_success", "<redacted>", ["bgra-copy"]),
        )

        r_err, _, ran_err = self._runner(
            probe_fn=lambda cmd, c: _cp(cmd, 1, _ok(c, ok=False, stage="/var/secret/fail", status=-12909), "err /var/secret/e")
        )
        rc4, data4, raw4 = self._invoke(["--run"], r_err)
        self.assertEqual(
            (rc4, data4["ok"], data4["executed"], data4["reason"], data4["results"][0]["stage"], ran_err),
            (1, False, True, "nonzero_exit", "<redacted>", ["bgra-copy"]),
        )
        self.assertNotIn("/var/secret", raw4)

    def test_timeout_signal_and_stop_early(self) -> None:
        def on_timeout(cmd, c):
            if c == "bgra-scale":
                raise subprocess.TimeoutExpired(cmd, 12)
            return _cp(cmd, 0, _ok(c))

        r, _, ran = self._runner(probe_fn=on_timeout)
        rc, data, _ = self._invoke(["--run"], r)
        self.assertEqual((rc, data["ok"], data["executed"], data["reason"], ran), (1, False, True, "timeout", ["bgra-copy", "bgra-scale"]))

        r2, _, ran2 = self._runner(probe_fn=lambda cmd, c: _cp(cmd, -11, _ok(c), "segv-stderr /var/secret/err"))
        rc2, data2, raw2 = self._invoke(["--run"], r2)
        self.assertEqual((rc2, data2["executed"], data2["reason"], data2["results"][0]["returncode"], data2["results"][0]["signal"], ran2), (1, True, "signal", -11, 11, ["bgra-copy"]))
        for s in ("/var/secret", "segv-stderr"):
            self.assertNotIn(s, raw2)

    def test_health_changes_and_missing_rejected(self) -> None:
        r_pid, _, ran_pid = self._runner(pids=["200", "201"])
        rc, d, _ = self._invoke(["--run"], r_pid)
        self.assertEqual((rc, d["executed"], d["reason"], ran_pid, d["results"][0]["changed"]), (1, True, "health_changed", ["bgra-copy"], ["WindowServer_pid"]))

        k0 = pt.SYSCTL_KEYS[0]
        r_cnt, _, ran_cnt = self._runner(sysctls={k0: ["0", "1"], pt.SYSCTL_KEYS[1]: ["0"], pt.SYSCTL_KEYS[2]: ["0"]})
        rc2, d2, _ = self._invoke(["--run"], r_cnt)
        self.assertEqual((rc2, d2["executed"], d2["reason"], ran_cnt, d2["results"][0]["changed"]), (1, True, "health_changed", ["bgra-copy"], [k0]))

        for bad in (None, "unknown", "-1"):
            r_m, _, ran_m = self._runner(sysctls={k0: [bad], pt.SYSCTL_KEYS[1]: ["0"], pt.SYSCTL_KEYS[2]: ["0"]})
            rc3, d3, _ = self._invoke(["--run"], r_m)
            self.assertEqual((rc3, d3["executed"], d3["reason"], ran_m), (1, False, "sysctl_unavailable", []))

        r_np, _, ran_np = self._runner(pids=[None])
        rc4, d4, _ = self._invoke(["--run"], r_np)
        self.assertEqual((rc4, d4["executed"], d4["reason"], ran_np), (1, False, "windowserver_pid_unavailable", []))

    def test_fake_success_negative_status_invalid_and_compile_fail(self) -> None:
        matrix = [
            (0, _ok("bgra-copy", ok=False), "fake_success"),
            (0, _ok("bgra-copy", status=-12909), "fake_success"),
            (0, _ok("nv12-scale"), "fake_success"),
            (0, _ok("bgra-copy", stage=""), "invalid_output"),
            (0, _ok("bgra-copy", status=False), "invalid_output"),
            (1, _ok("bgra-copy"), "nonzero_exit"),
            (0, _ok("bgra-copy") + _ok("bgra-copy"), "invalid_output"),
            (0, "not-json\n", "invalid_output"),
        ]
        for prc, out, exp in matrix:
            r, _, ran = self._runner(probe_fn=lambda cmd, c, _rc=prc, _o=out: _cp(cmd, _rc, _o))
            rc, d, _ = self._invoke(["--run"], r)
            self.assertEqual((rc, d["ok"], d["executed"], d["reason"], ran), (1, False, True, exp, ["bgra-copy"]))

        r_cf, _, ran_cf = self._runner(compile_rc=1)
        rc_cf, d_cf, raw_cf = self._invoke(["--run"], r_cf)
        self.assertEqual((rc_cf, d_cf["ok"], d_cf["executed"], d_cf["reason"], ran_cf), (1, False, False, "compile_failed", []))
        for s in ("/var/secret", "clang-stderr"):
            self.assertNotIn(s, raw_cf)

    @unittest.skipUnless(sys.platform == "darwin", "macOS only")
    def test_macos_compile_cli_guards(self) -> None:
        self.assertTrue(pt.PROBE_SRC.is_file(), "missing subsystems/media/pixel_transfer_probe.c")
        with tempfile.TemporaryDirectory(prefix="flmh-pt-test-") as td:
            bin_path, err, rc = pt.compile_probe(Path(td))
            self.assertIsNone(err, f"compile failed: {err} (rc={rc})")
            self.assertIsNotNone(bin_path)
            for argv in ([str(bin_path)], [str(bin_path), "invalid-case"]):
                p = subprocess.run(argv, capture_output=True, text=True, timeout=5, check=False)
                self.assertGreater(p.returncode, 0, f"expected non-zero non-signal exit for {argv}")

    @unittest.skipUnless(sys.platform == "darwin", "macOS only")
    def test_macos_planar_gl_test_cli_guards(self) -> None:
        src = _paths.REPO / "subsystems/graphics-metal/planar_gl_test.m"
        self.assertTrue(src.is_file(), "missing subsystems/graphics-metal/planar_gl_test.m")
        with tempfile.TemporaryDirectory(prefix="flmh-planar-test-") as td:
            bin_path = Path(td) / "planar_gl_test"
            cmd = [
                "xcrun", "clang", "-fobjc-arc", "-O2",
                "-framework", "Foundation", "-framework", "Metal",
                "-framework", "IOSurface", "-framework", "IOKit",
                str(src), "-o", str(bin_path),
            ]
            cc = subprocess.run(cmd, capture_output=True, text=True, timeout=60, check=False)
            self.assertEqual(cc.returncode, 0, f"compile failed (rc={cc.returncode}): {cc.stderr}")
            for extra in ([], ["--bogus"], ["ignored", "--planar-only"]):
                p = subprocess.run([str(bin_path), *extra], capture_output=True, text=True, timeout=5, check=False)
                self.assertEqual((p.returncode, p.stdout), (2, ""), f"expected early rc=2 for {extra}: {p.stderr!r}")
                self.assertIn("usage", p.stderr.lower(), f"expected usage on stderr for {extra}: {p.stderr!r}")


if __name__ == "__main__":
    unittest.main()
