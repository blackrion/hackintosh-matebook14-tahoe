#!/usr/bin/env python3
"""Offline unit tests and macOS arg-guard compile test for platform/tools/indexed_draw.py."""
from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
import io, json, os, stat, subprocess, sys, tempfile
from pathlib import Path
from unittest.mock import patch

import _paths  # noqa: F401
import indexed_draw

HOME_PREFIX = "/" + "User" + "s/"
SECRET_PATH = HOME_PREFIX + "alice/private/probe.c"


def _cp(rc: int = 0, out: str = "", err: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(["mock"], rc, out, err)


def _ok_line(case: str, **ov: object) -> str:
    d: dict[str, object] = {"case": case, "ok": True, "stage": "done", "gl_error": 0, "apple_gl_loaded": True, "xemtl_count": 1}
    d.update(ov)
    return json.dumps(d) + "\n"


def _make_runner(case_fn, pgrep_seq=None, sysctl_seq=None, cc_res=None):
    pg_q, sc_q, calls = list(pgrep_seq or []), list(sysctl_seq or []), []
    def runner(cmd, **kw):
        calls.append((list(cmd), kw))
        if cmd == list(indexed_draw.PGREP_CMD):
            return pg_q.pop(0) if pg_q else _cp(0, "123\n")
        if cmd == list(indexed_draw.SYSCTL_CMD):
            return sc_q.pop(0) if sc_q else _cp(0, "0\n0\n0\n")
        if cmd[0] == "xcrun":
            assert (stat.S_IMODE(Path(cmd[-1]).parent.stat().st_mode) & 0o077) == 0
            assert cmd[: len(indexed_draw.COMPILE_PREFIX)] == list(indexed_draw.COMPILE_PREFIX)
            return cc_res if cc_res is not None else _cp(0)
        assert len(cmd) == 2 and kw.get("timeout") == 12
        return case_fn(cmd[1])
    return runner, calls


def test_dry_run_and_cli() -> None:
    out = io.StringIO()
    with patch.object(subprocess, "run", side_effect=AssertionError("dry-run must not exec")), redirect_stdout(out):
        rc = indexed_draw.main([])
    raw = out.getvalue()
    plan = json.loads(raw)
    assert rc == 0 and plan["mode"] == "plan" and plan["executed"] is False and plan["wps_verified"] is False
    assert plan["cases"] == list(indexed_draw.CASES) and plan["timeout_s"] == 12
    assert plan["compile_cmd"][: len(indexed_draw.COMPILE_PREFIX)] == list(indexed_draw.COMPILE_PREFIX)
    assert HOME_PREFIX not in raw and str(Path.home()) not in raw
    for bad in (["--r"], ["--ru"], ["--run", "ext.c"], ["--source", "ext.c"]):
        err = io.StringIO()
        try:
            with redirect_stderr(err):
                indexed_draw.main(bad)
            raise AssertionError(f"expected SystemExit for {bad}")
        except SystemExit as exc:
            assert exc.code == 2 and HOME_PREFIX not in err.getvalue()


def test_mock_scenarios(src: Path) -> None:
    r_ok, calls = _make_runner(
        lambda c: _cp(0, _ok_line(c, leak=SECRET_PATH), f"CASE_STDERR {SECRET_PATH}\n"),
        cc_res=_cp(0, "", f"CLANG_STDERR {SECRET_PATH}\n"),
    )
    rc, rep = indexed_draw.run_suite(r_ok, src)
    dump = json.dumps(rep)
    assert rc == 0 and rep["status"] == "passed" and rep["ok"] is True and rep["executed"] is True and rep["wps_verified"] is False
    assert [r["case"] for r in rep["results"]] == list(indexed_draw.CASES) and any(c[0] == "xcrun" for c, _ in calls)
    assert all(t not in dump for t in (SECRET_PATH, "CLANG_STDERR", "CASE_STDERR", HOME_PREFIX, str(Path.home())))

    rc_cc, rep_cc = indexed_draw.run_suite(_make_runner(lambda _: _cp(0), cc_res=_cp(1, "", f"CC_ERR {SECRET_PATH}"))[0], src)
    assert rc_cc != 0 and rep_cc["reason"] == "compile_failed" and rep_cc["executed"] is False and rep_cc["results"] == []
    assert all(t not in json.dumps(rep_cc) for t in (SECRET_PATH, "CC_ERR"))

    rc_src, rep_src = indexed_draw.run_suite(_make_runner(lambda _: _cp(0))[0], src.parent / "missing_probe.c")
    assert rc_src != 0 and rep_src["reason"] == "source_missing" and rep_src["executed"] is False and rep_src["results"] == []

    r_nz, _ = _make_runner(lambda c: _cp(3, "", f"NZ {SECRET_PATH}") if c == "range" else _cp(0, _ok_line(c)))
    rc, rep = indexed_draw.run_suite(r_nz, src)
    assert rc != 0 and rep["reason"] == "nonzero_exit" and rep["executed"] is True and len(rep["results"]) == 2 and SECRET_PATH not in json.dumps(rep)

    r_nz_diag, _ = _make_runner(
        lambda c: _cp(1, _ok_line(c, ok=False, stage="gl_error", gl_error=1282), f"NZ_DIAG {SECRET_PATH}")
    )
    rc, rep = indexed_draw.run_suite(r_nz_diag, src)
    assert rc != 0 and rep["reason"] == "nonzero_exit" and rep["executed"] is True
    assert rep["results"][0]["rc"] == 1 and rep["results"][0]["stage"] == "gl_error" and rep["results"][0]["gl_error"] == 1282
    assert SECRET_PATH not in json.dumps(rep)

    r_nz_mismatch, _ = _make_runner(
        lambda _: _cp(1, _ok_line("range", ok=False, stage="gl_error", gl_error=1282))
    )
    rc, rep = indexed_draw.run_suite(r_nz_mismatch, src)
    assert rc != 0 and rep["reason"] == "nonzero_exit" and "stage" not in rep["results"][0] and "gl_error" not in rep["results"][0]

    r_nz_spoof, _ = _make_runner(
        lambda c: _cp(1, _ok_line(c, ok=False, stage=SECRET_PATH, gl_error=1282))
    )
    rc, rep = indexed_draw.run_suite(r_nz_spoof, src)
    assert rc != 0 and rep["reason"] == "nonzero_exit" and "stage" not in rep["results"][0] and rep["results"][0]["gl_error"] == 1282
    assert SECRET_PATH not in json.dumps(rep) and HOME_PREFIX not in json.dumps(rep)

    for bad in (_ok_line("elements", ok=False), _ok_line("elements", gl_error=1282), _ok_line("elements", stage="draw")):
        rc, rep = indexed_draw.run_suite(_make_runner(lambda _, o=bad: _cp(0, o))[0], src)
        assert rc != 0 and rep["status"] == "failed" and rep["reason"] == "probe_failed"

    for inv in (_ok_line("elements", gl_error=False), _ok_line("elements", xemtl_count=True), _ok_line("range"),
                _ok_line("elements", ok=False, stage=SECRET_PATH), _ok_line("elements", stage="../escape"),
                _ok_line("elements", stage="UPPER"), _ok_line("elements", stage="a" * 41),
                _ok_line("elements") + _ok_line("elements"), "not-json\n"):
        rc, rep = indexed_draw.run_suite(_make_runner(lambda _, o=inv: _cp(0, o))[0], src)
        dump_inv = json.dumps(rep)
        assert rc != 0 and rep["status"] == "failed" and rep["reason"] == "invalid_output"
        assert SECRET_PATH not in dump_inv and HOME_PREFIX not in dump_inv and "stage" not in rep["results"][0]

    for unv in (_ok_line("elements", apple_gl_loaded=False), _ok_line("elements", xemtl_count=0), _ok_line("elements", xemtl_count=2)):
        rc, rep = indexed_draw.run_suite(_make_runner(lambda _, o=unv: _cp(0, o))[0], src)
        assert rc != 0 and rep["status"] == "unverified" and rep["ok"] is False and rep["reason"] == "image_unverified"

    def _to(c: str):
        raise subprocess.TimeoutExpired(["probe", c], 12)
    rc, rep = indexed_draw.run_suite(_make_runner(_to)[0], src)
    assert rc != 0 and rep["reason"] == "timeout" and len(rep["results"]) == 1

    rc, rep = indexed_draw.run_suite(_make_runner(lambda _: _cp(-11))[0], src)
    assert rc != 0 and rep["reason"] == "signal" and rep["results"][0]["signal"] == 11 and len(rep["results"]) == 1

    r_miss, c_miss = _make_runner(lambda c: _cp(0, _ok_line(c)), sysctl_seq=[_cp(0, "0\n0\n")])
    rc, rep = indexed_draw.run_suite(r_miss, src)
    assert rc != 0 and rep["reason"] == "health_missing" and rep["executed"] is False and not any(c[0] == "xcrun" for c, _ in c_miss)

    for kw in ({"pgrep_seq": [_cp(0, "100\n"), _cp(0, "200\n")]}, {"sysctl_seq": [_cp(0, "0\n0\n0\n"), _cp(0, "0\n1\n0\n")]}):
        rc, rep = indexed_draw.run_suite(_make_runner(lambda c: _cp(0, _ok_line(c)), **kw)[0], src)
        assert rc != 0 and rep["reason"] == "health_changed" and len(rep["results"]) == 1


def test_macos_compile_cli_guards() -> None:
    if sys.platform != "darwin":
        return
    assert indexed_draw.SRC.is_file(), f"missing probe source: {indexed_draw.SRC_REL}"
    with tempfile.TemporaryDirectory(prefix="flmh-test-idx-") as td:
        os.chmod(td, 0o700)
        exe = Path(td) / "indexed_draw_probe"
        ok, reason = indexed_draw.compile_probe(indexed_draw.SRC, exe)
        assert ok and reason is None and exe.is_file()
        for argv in ([str(exe)], [str(exe), "invalid-case"]):
            assert subprocess.run(argv, capture_output=True, text=True, timeout=5, check=False).returncode == 2


def main() -> int:
    test_dry_run_and_cli()
    with tempfile.TemporaryDirectory(prefix="flmh-test-src-") as td:
        fake_src = Path(td) / "indexed_draw_probe.c"
        fake_src.write_text("int main(void) { return 0; }\n", encoding="utf-8")
        test_mock_scenarios(fake_src)
    test_macos_compile_cli_guards()
    print("PASS: indexed_draw wrapper and arg-guard tests OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
