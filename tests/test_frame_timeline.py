#!/usr/bin/env python3
"""Replay XeGfxAccel timeline rows from the MateBook with no hardware access."""
import json
import sys
import subprocess
import tempfile
from pathlib import Path

from _paths import REPO, run_cases
from frame_timeline import driver_delta, hitch_time_ratio, poll_stats, parse_tl_lines, summarize_rows, summarize_tl


# Real deferred flips in us. The repeated row on the next read supplies
# sig->next. No pixels, application identity or absolute timestamps.
BURST = """200770 10 180857 2434 6095 53 77 41 0 1
189528 8 200103 -1 -1 -1 176587 26 0 0
376746 16 200868 -1 -1 -1 23692 21 0 0
224626 15 200420 -1 -1 -1 19850 26 0 0
220331 14 200824 -1 -1 -1 71660 21 0 0
272548 15 200514 -1 -1 -1 33607 26 0 0
234191 19 200033 -1 -1 -1 58717 41 0 0
258807 9 200249 -1 -1 -1 87524 21 0 0
287813 10 200681 -1 -1 -1 17510 26 0 0
218236 9 200042 -1 -1 -1 79 21 0 0
200193 6 200170 -1 -1 -1 26127 41 0 0
226342 8 201036 -1 -1 -1 99862 21 0 0
300963 11 200961 -1 -1 -1 61 26 0 0
201079 6 176820 13 3206 69 17615 41 0 1"""

SINGLE = """50038 13 50795 13 7600 14 81 21 0 1
58519 13 36216 12 5308 12 75 26 0 1
41638 16 40583 10 863 14 18483 41 0 1
59972 16 200356 -1 -1 -1 109 21 0 0
200531 9 163177 519 7953 17 92 26 0 1
171770 17 97555 21 2025 29 79 41 0 1"""


def parse(text):
    return parse_tl_lines(["frames 20 (us)", *text.splitlines()])[1]


def test_driver_latches_and_failed_attempts_are_separate():
    burst = summarize_rows(parse(BURST))
    assert burst["failed_rows"] == 12 and burst["failed_unpaired"] == 0
    assert burst["failure_gaps"] == 1 and burst["failure_gap_max_us"] == 3_202_052
    assert burst["latch_pairs"] == burst["turn_pairs"] == 0
    assert burst["latch_max_us"] is None and burst["latch_over_50ms"] == 0
    one = summarize_rows(parse(SINGLE))
    assert one["failed_rows"] == one["failure_gaps"] == 1 and one["failed_unpaired"] == 0
    assert one["failure_gap_max_us"] == 390_689
    assert one["latch_pairs"] == one["turn_pairs"] == 3
    assert one["latch_max_us"] == 99_730


def test_partial_or_inconsistent_runs_are_not_joined():
    rows = parse(BURST)
    for clipped in (rows[1:], rows[:-1], rows[1:-1], rows[:4] + [None] + rows[4:],
                    rows[:1] + rows[2:], rows[:1] + [rows[1]] + rows[1:]):
        result = summarize_rows(clipped)
        assert result["failed_rows"] == result["failed_unpaired"] > 0
        assert result["failure_gaps"] == 0 and result["failure_gap_max_us"] is None
    # Only the diagnostic reader is exercised with broken copies of a captured row.
    for i, col, bad in ((1, 0, 0), (0, 6, -1), (2, 8, 1), (2, 9, 2),
                        (4, 3, 1), (4, 4, 1), (4, 7, 0), (4, 2, -1), (12, 6, -1)):
        damaged = [list(r) for r in rows]
        damaged[i][col] = bad
        assert summarize_rows(damaged)["failure_gap_max_us"] is None
    following = summarize_rows([*rows[:-1], None, *parse(SINGLE)])
    assert following["failed_unpaired"] == 12
    assert following["failure_gap_max_us"] == 390_689


def test_live_and_file_readers_preserve_evidence():
    result = subprocess.run(["bash", "-c", 'source "$1" && tl_summary', "test",
                             str(REPO / "platform/tools/smooth.sh")],
                            text=True, input=BURST + "\n", capture_output=True, check=True)
    report = dict(s.split("=", 1) for s in result.stdout.splitlines())
    assert report["latch_pairs"] == "0" and report["failed_rows"] == "12"
    assert report["failure_gaps"] == "1" and report["failure_gap_max_us"] == "3202052"
    with tempfile.TemporaryDirectory() as work:
        before, after = Path(work) / "before", Path(work) / "after"
        before.write_text("frames 6 (us)\n")
        after.write_text("frames 20 (us)\n" + BURST + "\n")
        assert "failure_gap_max=3202052 us" in summarize_tl(str(before), str(after))
        before.write_text("frames 7 (us)\n")
        assert "unpaired=12" in summarize_tl(str(before), str(after))
        after.write_text("frames 19 (us)\n" + "\n".join(BURST.splitlines()[1:-1]))
        assert "failed_rows=12 unpaired=12" in summarize_tl(str(before), str(after))


def test_empty_single_and_timeout():
    empty = poll_stats(50000, [])
    assert empty["legacy_maxgap_us"] == 50000 and empty["flips"] == 0
    assert empty["first_wait_us"] is empty["tail_wait_us"] is empty["motion_max_us"] is None
    single = poll_stats(50000, [(30000, 1)])
    assert single["first_wait_us"] == single["legacy_maxgap_us"] == 30000
    assert single["tail_wait_us"] == 20000 and single["motion_p50_us"] is None
    assert single["uncertain_pairs"] == single["motion_pairs"] == 0
    assert poll_stats(50000, [(30000, 1)], False)["tail_wait_us"] is None


def test_waits_and_motion_are_independent():
    normal = poll_stats(300000, [(100000, 1), (108000, 1), (117000, 1)])
    assert normal["first_wait_us"] == 100000
    assert normal["legacy_maxgap_us"] == normal["tail_wait_us"] == 183000
    assert normal["motion_p50_us"] == 8000 and normal["motion_max_us"] == 9000
    stall = poll_stats(100000, [(0, 1), (8000, 1), (92000, 1), (100000, 1)])
    assert stall["motion_max_us"] == stall["legacy_maxgap_us"] == 84000
    assert stall["first_wait_us"] == stall["tail_wait_us"] == 0
    ticks = [0]
    for i in range(1, 101):
        ticks.append(ticks[-1] + i)
    ranked = poll_stats(ticks[-1], [(t, 1) for t in ticks])
    for pct in (50, 90, 95, 99):
        assert ranked[f"motion_p{pct}_us"] == pct


def test_collisions_never_bridge_or_create_zero_intervals():
    stats = poll_stats(80000, [(1000, 1), (2000, 1), (62000, 3), (70000, 1), (78000, 1)])
    assert stats["flips"] == 7 and stats["collapsed_flips"] == 2
    assert stats["motion_pairs"] == 2 and stats["uncertain_pairs"] == 4
    assert stats["motion_max_us"] == 8000 and stats["legacy_maxgap_us"] == 60000
    tied = poll_stats(100, [(30, 1), (30, 2)])
    assert tied["first_poll_multi"] == tied["last_poll_multi"] == 1
    assert tied["uncertain_pairs"] == tied["collapsed_flips"] == 2
    assert tied["motion_max_us"] is None


def test_driver_delta_scope_budget_and_failures():
    before = "frames 6 (us)"
    assert "missing" in driver_delta("", before, 120)
    assert "reset" in driver_delta(before, "frames 5 (us)", 120)
    assert "no timeline advance" in driver_delta(before, before, 120)
    after = "frames 20 (us)\n" + BURST
    result = driver_delta(before, after, 120, queue_start=6, queue_end=20, queue_after=20)
    assert "failure_gaps=1 failure_gap_max_us=3202052" in result
    assert "enqueue_gap n=1" in result and "latch_proxy n=0" in result
    clipped = driver_delta(before, "frames 21 (us)\n" + "\n".join(BURST.splitlines()[1:]), 120,
                           queue_start=6, queue_end=21, queue_after=21)
    assert "kept=13/15 truncated=2" in clipped
    assert "failed_rows=12 failed_unpaired=12 failure_gaps=0" in clipped
    # The stale row and first cross-boundary gap cannot affect this segment.
    row = "16000 0 11000 0 0 0 0 1 0 1"
    snapshot = "frames 9 (us)\n999999 0 999999 0 0 0 0 1 0 1\n" + "\n".join(
        [row.replace("16000", "900000"), row, row.replace("16000", "15000")])
    report = driver_delta(before, snapshot, 100, queue_start=6, queue_end=9, queue_after=9)
    assert "enqueue_gap n=2" in report and "latch_proxy n=2" in report
    assert report.count("max_us=16000 over_budget_pct=50.0") == 2
    assert "composite pop->mark n=3" in report and "max_us=11000 over_budget_pct=100.0" in report
    broken = driver_delta(before, "frames 9 (us)\n" + row + "\nbad\n" + row, 100,
                          queue_start=6, queue_end=9, queue_after=9)
    assert "malformed=1" in broken and "enqueue_gap n=0" in broken and "latch_proxy n=0" in broken


def test_driver_publication_is_not_enqueue():
    before = "frames 10 (us)"
    slow = "1000 0 200000 0 0 0 0 1 0 1"
    fast = "1000 0 300 0 0 0 0 1 0 1"
    after = "frames 11 (us)\n" + slow
    for bounds in ({}, dict(queue_start=11, queue_end=11, queue_after=11),
                   dict(queue_start=10, queue_end=11, queue_after=11)):
        result = driver_delta(before, after, 120, duration_us=1000, **bounds)
        assert "boundary_uncertain=1" in result and "composite pop->mark n=0" in result
        assert "200000" not in result and "over_budget_pct=100.0" not in result
    # Two previously queued rows, one animation row and one post-window row.
    after = "frames 14 (us)\n" + "\n".join([slow, fast, fast, fast])
    result = driver_delta(before, after, 120, queue_start=12, queue_end=13, queue_after=14)
    assert "boundary_uncertain=3" in result and "composite pop->mark n=1 p50_us=300" in result
    assert "enqueue_gap n=0" in result and "latch_proxy n=0" in result


def check_drain(binary):
    before = "frames 10 (us)"
    after = "frames 11 (us)\n-1 0 300 0 0 0 -1 1 0 1"
    for delayed in (True, False):
        fixture = dict(duration_us=1000, before=before, queue_start=10, queue_end=11,
                       queue_after=11, reads=[before, after] if delayed else [before])
        raw = subprocess.check_output([str(binary), "--replay-drain"], text=True,
                                      input=json.dumps(fixture), timeout=3)
        record = json.loads(raw)
        assert record["duration_us"] == 1000 and record["drain_us"] > 0
        assert record["drain_timeout"] == (not delayed)
        args = {k: record[k] for k in fixture if k != "reads"}
        result = driver_delta(after=record["after"], hz=120, drain_timeout=record["drain_timeout"], **args)
        if delayed:
            assert "tail_uncertain=0" in result and "composite pop->mark n=1" in result
        else:
            assert "no timeline advance" in result and "drain_timeout=1 tail_uncertain=1" in result


def test_sampler_to_bench_report_without_window():
    tools = REPO / "platform/tools"
    if sys.platform == "darwin":
        with tempfile.TemporaryDirectory() as work:
            binary = Path(work) / "genie"
            build = ["bash", "-c", 'source ./smooth.sh && build_genie "$1" "$2"', "test"]
            for source in ("missing-genie-source.m", "genie_fps.m"):
                proc = subprocess.run([*build, source, str(binary)], cwd=tools,
                                      capture_output=True, text=True)
                output = proc.stdout + proc.stderr
                assert str(Path.home()) not in output and "/Users/" not in output
                if source == "genie_fps.m":
                    assert proc.returncode == 0, output
                else:
                    assert proc.returncode != 0 and "error:" in output
            check_drain(binary)
            def replay(data):
                return json.loads(subprocess.check_output([str(binary), "--replay"], text=True, input=data))
            assert replay("100 20 3 50 1")["invalid"]
            sample = replay("80000 1000 1 1500 1 2000 2 62000 5 70000 6 78000 7")
            assert sample["polls"][2] == [62000, 3] and len(sample["polls"]) == 5
    else:
        sample = dict(duration_us=80000, settled=True, invalid=False,
                      polls=[[1000, 1], [2000, 1], [62000, 3], [70000, 1], [78000, 1]])
    # Short failure span that fits the 80 ms poll fixture.
    sample.update(before="frames 6 (us)", after="frames 9 (us)\n"
                  "-1 0 100 0 0 0 900 1 0 1\n1000 0 200 -1 -1 -1 800 1 0 0\n"
                  "1000 0 100 0 0 0 -1 1 0 1", queue_start=6, queue_end=9, queue_after=9)
    phases = ["steady"] + ["minimize", "restore"] * 3
    lines = [json.dumps(dict(sample, phase=phase)) for phase in phases]
    cmd = ["bash", "-c", 'source "$1" && bench_summary', "test", str(tools / "smooth.sh")]
    report = subprocess.check_output(cmd, text=True, input="\n".join(lines))
    assert report.count("collapsed_flips=2 uncertain_pairs=4") == 7
    assert report.count("driver genie ") == 6 and report.count("failure_gaps=1") == 7
    assert "genie restore cycle=3" in report and "average over 6/6" in report
    assert "motion_max_us=8000 legacy_maxgap_avg_us=60000" in report
    legacy = "steady   90 fps\ngenie minimize 30 fps\ngenie restore 40 fps\ngenie   35 fps average"
    fallback = subprocess.check_output(cmd, text=True, input=legacy)
    assert "legacy override" in fallback and legacy in fallback
    colon = legacy.replace("steady   90", "steady: 96.0")
    assert colon in subprocess.check_output(cmd, text=True, input=colon)
    for bad in (lines[:-1], [json.dumps(dict(sample, phase="steady", invalid=True))] + lines[1:],
                lines[:-1] + [json.dumps(dict(sample, phase="restore", settled=False))]):
        assert subprocess.run(cmd, input="\n".join(bad), text=True, capture_output=True).returncode == 1


def test_hitch_time_ratio_thresholds():
    # Steady 120 Hz (8333 us budget): 0 ms/s -> good.
    ratio, grade = hitch_time_ratio([8333] * 120, 120.0)
    assert ratio == 0.0 and grade == "good"
    # Single 1-frame miss (16667 us) over 2 s -> ~4.17 ms/s -> good (< 5 ms/s).
    ratio, grade = hitch_time_ratio([8333] * 238 + [16667], 120.0)
    assert ratio is not None and 4.0 < ratio < 5.0 and grade == "good"
    # Single 1-frame miss over 1 s -> ~8.33 ms/s -> warning (5..10 ms/s).
    ratio, grade = hitch_time_ratio([8333] * 118 + [16667], 120.0)
    assert ratio is not None and 5.0 <= ratio < 10.0 and grade == "warning"
    # Repeated misses -> critical (>= 10 ms/s).
    ratio, grade = hitch_time_ratio([8333] * 20 + [25000] * 3, 120.0)
    assert ratio is not None and ratio >= 10.0 and grade == "critical"
    assert hitch_time_ratio([], 120.0) == (None, "n/a")
    assert hitch_time_ratio([8333], 0.0) == (None, "n/a")


if __name__ == "__main__":
    run_cases(globals())
