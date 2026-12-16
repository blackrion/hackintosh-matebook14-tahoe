#!/usr/bin/env python3
"""Replay XeGfxAccel timeline rows from the MateBook with no hardware access."""
import subprocess
import tempfile
from pathlib import Path

from _paths import REPO, run_cases
from frame_timeline import parse_tl_lines, summarize_rows, summarize_tl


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


if __name__ == "__main__":
    run_cases(globals())
