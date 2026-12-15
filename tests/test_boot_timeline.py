#!/usr/bin/env python3
"""Offline compact-log fixtures for boot_timeline.py."""
from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

TOOLS = Path(__file__).resolve().parents[1] / "platform/tools"
sys.path.insert(0, str(TOOLS))
import boot_timeline as timeline  # noqa: E402


def logline(second: str, message: str, process: str = "kernel") -> str:
    return f"2026-12-15 00:03:{second} Df {process}[0:1a] {message}"


def switch(second: str, layout: str, us: int, number: int) -> str:
    return logline(second, f"(NMXAccel) iop: atomic plane now 3072x2048 {layout} "
                   f"surf 0x0 ({us} us, switch {number})")


FRAME = "(NMXAccel) iop: atomic plane resize+layout -> 3072x2048 pitch 12288 linear surf 0x0 (831 us)"
EARLY = [
    logline("00.000", "pmap_startup()"),
    logline("00.500", "child XHCI(0)"),
    logline("00.600", "child TXHC(0)"),
    logline("00.890", "[PCIe:0 896000000 ns] Successfully initialized NVMe drive"),
    logline("01.826", "AppleMultitouchDevice::start device Successfully started"),
    logline("27.826", "Marking const DATA read-only"),
    logline("27.830", "[System Event] [27836000000] child XHCI(1)"),
    logline("27.834", "child TXHC(1)"),
    logline("27.874", "Got boot device = example"),
    logline("27.900", "bsd_init pf"),
    logline("00.109", "Sandbox: logd"),
]
DESKTOP = [
    logline("00.209", "child XeGfxFBClaim(1)"),
    logline("00.309", "child XeGfxDisplayNub(1)"),
    logline("01.000", "present: first adapter frame on head 4 (boot-fb preserved) (flip 1)"),
    logline("02.000", "boot-armed: READY in 132 ms"),
    logline("09.000", "M3d: open() RELEASED"),
    logline("09.700", FRAME),
    switch("09.710", "Tile4+CCS", 201, 1),
    switch("09.820", "linear", 108000, 2),
    switch("09.831", "Tile4+CCS", 205, 3),
    switch("09.944", "linear", 108321, 4),
    switch("10.000", "Tile4+CCS", 101, 5),
]
DISP = [
    "[0] kms: boot fb preserved from stolen memory",
    "kms: commit eDP-1 -> -22 in 321 us",
    "kms: commit eDP-1 -> 0 in 1234 us",
    "kms: committed eDP-1 ok: fastset initial_fastset 1 pipe A psr 0",
    "kms: K4 deferred: waiting for first flip",
    "kms: atomic plane -> 0 in 49999 us",
    "kms: atomic plane -> 0 in 108000 us",
]


class BootTimelineTests(unittest.TestCase):
    def test_bidirectional_anchor_steps_and_real_elapsed_time(self):
        # Ten seconds of uptime pass between anchors. Even the backward
        # step leaves wall time increasing, so adjacent timestamps alone fail.
        for wall, signed, direction in [
            ("24.660", 4.66, "forward"), ("15.960", -4.04, "backward"),
            ("22.000", 0, "none"), ("18.000", 0, "none"), ("20.000", 0, "none"),
        ]:
            with self.subTest(wall=wall):
                report = timeline.analyze([
                    logline("00.000", "pmap_startup"),
                    logline("10.000", "[PCIe:0 10000000000 ns]"),
                    logline(wall, "[System Event] [20000000000] Got boot device = disk"),
                ])
                self.assertEqual(report["wall_clock_step_s"], abs(signed))
                self.assertEqual(report["wall_clock_step_signed_s"], signed)
                self.assertEqual(report["wall_clock_step_direction"], direction)
                self.assertIn(f"wall_clock_step_s={abs(signed):.3f} {direction}", timeline.waterfall(report))
                self.assertEqual(report["milestones"]["got_boot_device"]["t_mono_s"], 20)
                self.assertEqual(report["unanchored_steps"], 0)

    def test_steps_correct_records_between_anchors(self):
        report = timeline.analyze([
            logline("10.000", "[PCIe:0 10000000000 ns]"),
            logline("10.500", "M3d: open() RELEASED"),
            logline("15.660", FRAME),
            logline("16.660", "[System Event] [12000000000]"),
            logline("17.160", "login state: LoginComplete", "loginwindow"),
            logline("13.620", "Posting session ready", "loginwindow"),
            logline("14.620", "[System Event] [14000000000]"),
        ])
        self.assertEqual(report["wall_clock_step_signed_s"], 4.66)
        self.assertEqual(report["milestones"]["first_atomic_desktop_frame"]["t_mono_s"], 11)
        self.assertEqual(report["milestones"]["session_ready"]["t_mono_s"], 13)
        self.assertEqual(report["post_login"]["fcp_to_tti_s"], 2)

    def test_timed_success_without_late_anchor_and_no_double_count(self):
        apply = "[com.apple.timed:data] cmd,apply,src,settimeofday,mach,21364871005,adjust,"
        for wall, delta in [("15.657", 4.657313824), ("06.954", -4.046457410)]:
            lines = [
                logline("10.000", "[System Event] [10000000000]"),
                logline("10.500", FRAME),
                logline("10.600", apply + "9.0,success,0", "timed"),
                logline("10.700", apply.replace("settimeofday", "adjtime") + "8.0,success,1", "timed"),
                logline("11.000", "(AppleRTC) RTC: setGMTTimeOfDay 1797300669"),
                logline(wall, apply + f"{delta},success,1,after_m,21364871271", "timed"),
                logline(wall, "Posting session ready", "loginwindow"),
            ]
            for tail in ([], [logline(wall, "[System Event] [11000000000]")]):
                with self.subTest(delta=delta, tail=tail):
                    report = timeline.analyze(lines + tail)
                    self.assertEqual(report["wall_clock_step_signed_s"], delta)
                    self.assertEqual(report["unanchored_steps"], 0)
                    self.assertAlmostEqual(report["post_login"]["fcp_to_tti_s"], 0.5, places=3)

    def test_post_login_offline_cli(self):
        delayed = "Render::Server callback delayed by "
        connection = "[com.apple.SkyLight:default] New connection 0x4a703 main"
        lines = [
            logline("00.000", "pmap_startup"),
            logline("09.900", delayed + "8.00s", "WindowServer"),
            logline("09.950", "timed out fence 1", "WindowServer"),
            logline("10.000", FRAME),
            logline("10.100", "Posting com.apple.desktop.ready", "Dock"),
            logline("10.200", "login state: LoginComplete", "loginwindow"),
            logline("10.300", "Posting session ready", "loginwindow"),
            logline("10.400", "SignalReady: pid=473", "ControlCenter"),
            logline("10.500", "SignalReady: pid=473", "ControlCenter"),
            logline("10.600", delayed + "1.88s", "WindowServer"),
            logline("10.600", delayed + "1.77s", "WindowServer"),
            logline("10.700", "timed out fence 42", "WindowServer"),
            logline("10.800", "synchronize timed out for 123", "WindowServer"),
            logline("10.810", "synchronize timed out for 456", "WindowServer"),
            logline("10.900", "pid 473 failed to act on a ping it dequeued before timing out.", "WindowServer"),
            logline("11.000", connection, "spindump"),
            logline("11.100", connection, "Dock"),
            logline("11.200", "New connection", "spindump"),
            logline("11.300", delayed + "3.50s", "kernel"),
        ]
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "compact.log"
            path.write_text("\n".join(lines), encoding="utf-8")
            cmd = [sys.executable, str(TOOLS / "boot_timeline.py"), "--from-log", str(path), "--json"]
            report = json.loads(subprocess.check_output(cmd, text=True))
        for name, t in [("desktop_ready", 10.1), ("login_complete", 10.2),
                        ("session_ready", 10.3), ("controlcenter_ready", 10.4)]:
            self.assertEqual(report["milestones"][name]["t_mono_s"], t)
        self.assertEqual(report["post_login"], {
            "tti_marker": "controlcenter_ready", "fcp_to_tti_s": 0.4,
            "render_server_delays": {"count": 2, "total_s": 3.65, "max_s": 1.88},
            "ca_fence_timeouts": 1, "ca_sync_timeouts": 2, "ws_ping_timeouts": 1, "spindump_conns": 1,
        })
        text = timeline.waterfall(report)
        self.assertIn("fcp_to_tti_s=0.400", text)
        self.assertIn("total_s=3.650 (TBT proxy)", text)
        self.assertIn("ws_ping_timeouts=1", text)

    def test_kernel_only_and_partial_userspace_logs(self):
        report = timeline.analyze(EARLY + DESKTOP)
        self.assertIsNone(report["post_login"])
        self.assertNotIn("post_login", timeline.waterfall(report))
        self.assertEqual(report["wall_clock_step_signed_s"], -27.791)
        partial = timeline.analyze([logline("01.000", "timed out fence 1", "WindowServer")])
        self.assertEqual(partial["post_login"]["ca_fence_timeouts"], 1)
        self.assertIsNone(partial["post_login"]["fcp_to_tti_s"])
        self.assertIn("FCP n/a", timeline.waterfall(partial))

    def test_driver_starts_ranked_by_duration_and_deduplicated(self):
        slow = logline("27.820", "(IOKit) Vendor.A-B_C::Device[0xaBcD]::start took 25999 ms")
        report = timeline.analyze(EARLY[:5] + [
            logline("02.000", "Foo::start took 99 ms"),
            logline("02.100", "Foo[0x1]::start took 99 ms"),
            logline("02.200", "Foo[0x2]::probe took 30000 ms"),
            slow, slow,
        ] + EARLY[5:])
        self.assertEqual(report["slow_driver_starts"], [
            {"driver": "Vendor.A-B_C::Device", "ms": 25999, "t_mono_s": 27.826},
            {"driver": "Foo", "ms": 99, "t_mono_s": 2.006},
            {"driver": "Foo", "ms": 99, "t_mono_s": 2.106},
        ])
        text = timeline.waterfall(report)
        self.assertIn("slow_driver_starts:", text)
        self.assertIn("Vendor.A-B_C::Device  25999 ms", text)
        self.assertNotIn("slow_driver_starts:", timeline.waterfall(timeline.analyze(EARLY)))
        many = [logline("27.821", f"Driver{i}::start took {i} ms") for i in range(12)]
        top = timeline.analyze(EARLY[:5] + many)["slow_driver_starts"]
        self.assertEqual([s["ms"] for s in top], list(range(11, 1, -1)))

    def test_display_handoff_offline_cli(self):
        with tempfile.TemporaryDirectory() as td:
            compact = Path(td) / "compact.log"
            disp = Path(td) / "disp.log"
            compact.write_text("\n".join(EARLY + DESKTOP), encoding="utf-8")
            disp.write_text("\n".join(DISP + [
                "kms: commit eDP-1 -> 0 in 4567 us",
                "kms: committed eDP-1 ok: modeset initial_fastset 0 pipe A psr 1",
            ]), encoding="utf-8")
            cmd = [sys.executable, str(TOOLS / "boot_timeline.py"), "--from-log", str(compact),
                   "--disp-log", str(disp), "--json"]
            report = json.loads(subprocess.check_output(cmd, text=True))
        self.assertEqual(report["display_handoff"], {
            "boot_fb_stolen": True, "initial_commit_mode": "fastset", "duration_us": 1234,
            "psr": 0, "k4_deferred": True,
            "kms_atomic_count": 2, "kms_atomic_stalls": [{"us": 108000, "line": DISP[-1]}],
        })
        text = timeline.waterfall(report)
        self.assertIn("display_handoff: boot_fb=stolen commit=fastset", text)
        self.assertIn("kms_atomic_stalls>=50ms=1 max_us=108000", text)

    def test_placeholder_and_partial_display_log(self):
        for mode in ("modeset", "unchanged"):
            handoff = timeline.parse_display_handoff([
                "kms: boot fb unavailable, falling back to zeroed placeholder",
                f"kms: committed eDP-1 ok: {mode} initial_fastset 0 psr 1",
                "kms: atomic update in 50000 us",
            ])
            self.assertIs(handoff["boot_fb_stolen"], False)
            self.assertFalse(handoff["k4_deferred"])
            self.assertIsNone(handoff["duration_us"])
            self.assertEqual(handoff["initial_commit_mode"], mode)
            self.assertEqual(handoff["psr"], 1)
            self.assertEqual(handoff["kms_atomic_stalls"][0]["us"], 50000)
        partial = timeline.analyze(EARLY + DESKTOP, [DISP[5]])["display_handoff"]
        self.assertIsNone(partial["boot_fb_stolen"])
        self.assertEqual(partial["kms_atomic_stalls"], [])
        self.assertEqual(partial["kms_atomic_count"], 1)
        self.assertIsNone(timeline.parse_display_handoff(["kms: unrelated"]))
        self.assertNotIn("kms_atomic_stalls", timeline.waterfall(timeline.analyze(EARLY, DISP[:1])))

    def test_stitch_and_gap(self):
        report = timeline.analyze(EARLY + DESKTOP)
        self.assertEqual(report["origin"], "pmap_startup")
        self.assertEqual(report["anchor_count"], 2)
        self.assertEqual(report["wall_clock_step_s"], 27.791)
        self.assertEqual(report["unanchored_steps"], 1)
        self.assertIn("lower bound", timeline.waterfall(report))
        self.assertEqual(report["early_kernel_max_gap_s"], 26.0)
        self.assertEqual(report["early_kernel_max_gap"], {
            "before": EARLY[4], "after": EARLY[5], "flagged": True,
        })
        events = report["milestones"]
        self.assertEqual({name: e["t_mono_s"] for name, e in events.items()}, {
            "pmap_startup": 0, "nvme_ready": 0.896, "multitouch_ready": 1.832,
            "const_data_ro": 27.832, "xhci_published": 27.836, "txhc_published": 27.840,
            "got_boot_device": 27.880, "xegfx_claim": 28.006, "xegfx_nub": 28.106,
            "boot_fb_preserved": 28.797, "accel_boot_armed_ready": 29.797,
            "ws_fb_open": 36.797, "first_atomic_desktop_frame": 37.497,
        })
        self.assertEqual(events["accel_boot_armed_ready"]["ready_ms"], 132)
        self.assertEqual(events["first_atomic_desktop_frame"]["duration_us"], 831)
        self.assertIn(EARLY[5], timeline.waterfall(report))

    def test_post_step_anchor_backfills_and_preserves_precision(self):
        lines = EARLY + [DESKTOP[0], logline("00.309", "[System Event] [28123456789] child XeGfxDisplayNub")]
        times, steps, unanchored = timeline.synchronize(timeline.parse_log(lines))
        self.assertEqual(steps, [27_791_000_000])
        self.assertEqual(unanchored, 0)
        self.assertEqual(times[-3:], [27_923_456_789, 28_023_456_789, 28_123_456_789])
        self.assertEqual(times, sorted(times))

    def test_anchor_wins_over_rounded_wall_time(self):
        lines = [
            logline("00.000", "pmap_startup"), logline("00.897", "intervening kernel record"),
            logline("00.897", "[PCIe:0 896999999 ns] Successfully initialized NVMe drive"),
        ]
        times, _, _ = timeline.synchronize(timeline.parse_log(lines))
        self.assertEqual(times, [0, 896999999, 896999999])

    def test_layout_thrash(self):
        # ALOG emits each kernel line twice (kprintf + IOLog); switches must be deduplicated.
        dup_desktop = DESKTOP[:6] + [ln for ln in DESKTOP[6:] for _ in range(2)]
        report = timeline.analyze(EARLY + dup_desktop)
        events = report["layout_switches"]
        self.assertEqual([s["layout"] for s in events], ["Tile4+CCS", "linear"] * 2 + ["Tile4+CCS"])
        self.assertEqual(events[0]["t_mono_s"], 37.507)
        self.assertEqual(report["layout_summary"], {
            "count": 5, "max_us": 108321, "stalls": [events[1], events[3]],
        })
        self.assertEqual([s["switch"] for s in events], [1, 2, 3, 4, 5])
        self.assertIn("stalls>=50ms=2", timeline.waterfall(report))

    def test_multiple_boots_keeps_latest_pmap_cluster(self):
        old_boot = [
            "2026-12-15 00:01:00.000 Df kernel[0:0] pmap_startup() delaying",
            "2026-12-15 00:01:00.020 Df kernel[0:0] pmap_startup() delayed",
            "2026-12-15 00:01:10.000 Df kernel[0:1] Got boot device = old",
        ]
        new_boot = [
            logline("00.008", "pmap_startup() delaying"),
            logline("00.026", "pmap_startup() delayed"),
            logline("00.500", "Got boot device = new"),
        ]
        report = timeline.analyze(old_boot + new_boot)
        self.assertEqual(report["milestones"]["pmap_startup"]["line"], new_boot[0])
        self.assertAlmostEqual(report["milestones"]["got_boot_device"]["t_mono_s"], 0.492)

    def test_window_and_threshold_boundaries(self):
        lines = [logline("00.000", "pmap_startup"), switch("00.001", "linear", 60000, 1)]
        self.assertEqual(timeline.analyze(lines)["layout_switches"], [])
        report = timeline.analyze(lines + [
            logline("01.000", FRAME), switch("01.100", "Tile4", 49999, 2),
            logline("02.000", FRAME), switch("16.000", "linear", 50000, 3),
            switch("16.001", "Tile4", 200000, 4),
        ])
        self.assertEqual(report["layout_summary"]["count"], 2)
        self.assertEqual(report["layout_summary"]["max_us"], 50000)
        self.assertEqual([s["switch"] for s in report["layout_summary"]["stalls"]], [3])

    def test_clean_boot_counts_intervening_kernel_lines_only(self):
        lines = [
            "Timestamp Ty Process[PID:TID]", "2026-90-55 00:00:00.000 Df kernel[0:1] invalid",
            logline("52.000", "old boot tail"), logline("00.000", "pmap_startup"),
            logline("00.100", "child XHCI(0)"), logline("00.200", "child XHCI(1)"),
            logline("30.000", "unrelated", "Finder"),
            logline("01.200", "intervening driver"), logline("02.200", "Got boot device = example"),
            logline("20.000", "claim start: display"), logline("21.000", "claiming XeGfxDisplayNub"),
            logline("22.000", FRAME),
        ]
        report = timeline.analyze(lines)
        self.assertEqual(report["wall_clock_step_s"], 0)
        self.assertEqual(report["early_kernel_max_gap_s"], 1)
        self.assertFalse(report["early_kernel_max_gap"]["flagged"])
        events = report["milestones"]
        self.assertEqual(events["xhci_published"]["t_mono_s"], 0.2)
        self.assertEqual(events["xegfx_claim"]["t_mono_s"], 20)
        self.assertEqual(events["xegfx_nub"]["t_mono_s"], 21)
        self.assertEqual(report["layout_summary"], {"count": 0, "max_us": None, "stalls": []})

    def test_partial_log_and_small_negative_delta(self):
        lines = [
            logline("01.000", "Successfully initialized NVMe drive"),
            logline("02.000", "[PCIe:0 3000000000 ns] child TXHC(1)"),
            logline("00.000", "child XHCI(1)"),
        ]
        report = timeline.analyze(lines)
        self.assertEqual(report["origin"], "monotonic_anchor")
        self.assertEqual(report["milestones"]["nvme_ready"]["t_mono_s"], 2)
        self.assertEqual(report["wall_clock_step_s"], 0)
        self.assertIsNone(report["early_kernel_max_gap_s"])
        self.assertEqual(report["milestones"]["xhci_published"]["t_mono_s"], 3)

    def test_offline_cli_and_empty_input(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "compact.log"
            cmd = [sys.executable, str(TOOLS / "boot_timeline.py"), "--from-log", str(path)]
            missing = subprocess.run(cmd + ["--json"], text=True, capture_output=True)
            self.assertEqual(missing.returncode, 1)
            self.assertEqual(json.loads(missing.stdout)["status"], "unavailable")
            for contents in ("", "Timestamp Ty Process[PID:TID]\n", logline("01.000", "unrelated")):
                path.write_text(contents, encoding="utf-8")
                self.assertIn("unavailable", subprocess.check_output(cmd, text=True))
            path.write_text("\n".join(EARLY + DESKTOP), encoding="utf-8")
            self.assertEqual(json.loads(subprocess.check_output(cmd + ["--json"], text=True)),
                             timeline.analyze(EARLY + DESKTOP))
            self.assertIn("mono(s)", subprocess.check_output(cmd, text=True))

    @patch.object(timeline.subprocess, "check_output")
    def test_live_post_login_in_one_log_query(self, read):
        compact = "\n".join([
            logline("00.000", "pmap_startup"),
            logline("10.000", FRAME, "NMXAccel"),
            logline("15.657", "cmd,apply,src,settimeofday,mach,11000000000,adjust,4.657,success,1", "timed"),
            logline("16.657", "SignalReady: pid=473", "ControlCenter"),
            logline("17.657", "Render::Server callback delayed by 1.88s", "WindowServer"),
        ])
        read.side_effect = ["{ sec = 1700000000, usec = 123 }", compact, ""]
        with patch.object(sys, "argv", ["boot_timeline.py", "--live", "--json"]), \
                patch("builtins.print") as output:
            self.assertEqual(timeline.main(), 0)
        report = json.loads(output.call_args.args[0])
        self.assertEqual(report["wall_clock_step_signed_s"], 4.657)
        self.assertEqual(report["post_login"]["fcp_to_tti_s"], 2)
        self.assertEqual(report["post_login"]["render_server_delays"]["total_s"], 1.88)
        self.assertEqual([call.args[0][0] for call in read.call_args_list],
                         ["/usr/sbin/sysctl", "/usr/bin/log", "/usr/sbin/sysctl"])

    @patch.object(timeline.subprocess, "check_output")
    def test_live_query(self, read):
        read.side_effect = ["{ sec = 1700000000, usec = 123 }", "\n".join(EARLY)]
        self.assertEqual(timeline.live_log(47), "\n".join(EARLY))
        self.assertEqual(read.call_args_list[0].args[0], ("/usr/sbin/sysctl", "-n", "kern.boottime"))
        cmd = read.call_args.args[0]
        self.assertEqual(cmd[:4], ("/usr/bin/log", "show", "--style", "compact"))
        predicate = cmd[cmd.index("--predicate") + 1]
        for process in ("kernel", "NMXAccel", "timed", "WindowServer", "Dock", "loginwindow",
                        "ControlCenter", "spindump"):
            self.assertIn(f'process == "{process}"', predicate)
        for option, offset in (("--start", -47), ("--end", 47)):
            expected = datetime.fromtimestamp(1700000000 + offset).strftime("%Y-%m-%d %H:%M:%S")
            self.assertEqual(cmd[cmd.index(option) + 1], expected)
        self.assertGreater(read.call_args.kwargs["timeout"], 0)

    def test_optional_live_display_query(self):
        for result in ("\n".join(DISP), FileNotFoundError(), subprocess.TimeoutExpired("sysctl", 3),
                       subprocess.CalledProcessError(1, "sysctl")):
            with patch.object(timeline, "live_log", return_value="\n".join(EARLY)), \
                    patch.object(timeline.subprocess, "check_output", side_effect=[result]) as read, \
                    patch.object(sys, "argv", ["boot_timeline.py", "--live", "--json"]), \
                    patch("builtins.print") as output:
                self.assertEqual(timeline.main(), 0)
                report = json.loads(output.call_args.args[0])
                self.assertEqual(read.call_args.args[0], ("/usr/sbin/sysctl", "-n", "debug.xegfx_disp"))
                self.assertEqual(report["status"], "ok")
                if isinstance(result, str):
                    self.assertEqual(report["display_handoff"], timeline.parse_display_handoff(DISP))
                else:
                    self.assertIsNone(report["display_handoff"])
                    self.assertNotIn("display_handoff:", timeline.waterfall(report))

    def test_live_unavailable(self):
        for error in (FileNotFoundError(), subprocess.TimeoutExpired("log", 15),
                      subprocess.CalledProcessError(1, "log")):
            with patch.object(timeline, "live_log", side_effect=error), \
                    patch.object(sys, "argv", ["boot_timeline.py", "--live", "--json"]), \
                    patch("builtins.print") as output:
                self.assertEqual(timeline.main(), 0)
                self.assertEqual(json.loads(output.call_args.args[0])["status"], "unavailable")


if __name__ == "__main__":
    unittest.main()
