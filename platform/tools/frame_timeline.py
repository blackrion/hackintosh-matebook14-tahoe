#!/usr/bin/env python3
"""Driver timeline in us: gap, queue, mark, arm, latch, signal, next, sid, early, ok.
Malformed rows break adjacency. Negative turn means the next enqueue overlaps signaling.
"""
from __future__ import annotations

import re
import sys
from typing import Sequence

OVER_50MS_US = 50_000
_HEADER_RE = re.compile(r"frames\s+(\d+)\s+\(us\)")


def _is_valid_row(row: object) -> bool:
    return isinstance(row, (tuple, list)) and len(row) == 10 and all(type(v) is int for v in row)


def _nearest_rank(sorted_vals: Sequence[int], pct: int) -> int | None:
    n = len(sorted_vals)
    if n == 0:
        return None
    idx = min(n - 1, max(0, (pct * n + 99) // 100 - 1))
    return sorted_vals[idx]


def parse_tl_lines(lines: Sequence[str]) -> tuple[int | None, list[tuple[int, ...] | None]]:
    """Parse debug.nvaccel_iop_xe_tl lines into (total_frames, raw_rows)."""
    total: int | None = None
    rows: list[tuple[int, ...] | None] = []
    for ln in lines:
        if total is None:
            m = _HEADER_RE.search(ln)
            if m:
                total = int(m.group(1))
            continue
        toks = ln.split()
        if not toks or (not rows and toks[0] == "gap"):
            continue
        try:
            rows.append(tuple(map(int, toks)) if len(toks) == 10 else None)
        except ValueError:
            rows.append(None)
    return total, rows


def parse_tl(path: str) -> tuple[int | None, list[tuple[int, ...] | None]]:
    if not path or path == "-":
        return None, []
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return parse_tl_lines(fh.read().splitlines())
    except OSError:
        return None, []


def _failure_gaps(rows: Sequence[Sequence[int] | None]) -> dict[str, int | None]:
    """Bracket pre-arm failures with successful driver latches in the same run.

    Keep these intervals separate from adjacent successful pairs. Each gap is
    measured from *the previous enqueue*, even when that attempt failed. A
    failed attempt has no latch timestamp of its own. Its signal-to-next
    interval is still available, so reject inconsistent or incomplete joins.
    """
    failed = covered = spans = 0
    maximum = None
    anchor = None
    elapsed = 0
    for i, row in enumerate(rows):
        if not _is_valid_row(row):
            anchor = None
            continue
        if row[9] == 0:
            failed += 1
        success = row[9] == 1 and min(row[1:6]) >= 0
        pre_arm = row[9] == 0 and min(row[1:3]) >= 0 and tuple(row[3:6]) == (-1, -1, -1)
        if not (success or pre_arm) or row[8] != 0 or row[7] <= 0:
            anchor = None
            continue

        if anchor is not None:
            prev = rows[i - 1]
            # Six independently truncated intervals can be up to 5 us
            # shorter than their sum measured once. For a failed attempt
            # there is no mark-to-signal timestamp, only a lower bound.
            known = sum(prev[1:6] if prev[9] else prev[1:3]) + prev[6]
            if row[0] <= 0 or prev[6] < 0 or row[0] < known or (prev[9] and row[0] - known > 5):
                anchor = None
            else:
                elapsed += row[0]

        if success:
            if anchor is not None and i > anchor + 1:
                latch = elapsed + sum(row[1:5]) - sum(rows[anchor][1:5])
                if latch > 0:
                    maximum = latch if maximum is None else max(maximum, latch)
                    covered += i - anchor - 1
                    spans += 1
            anchor, elapsed = i, 0
    return {"failed_rows": failed, "failed_unpaired": failed - covered,
            "failure_gaps": spans, "failure_gap_max_us": maximum}


def summarize_rows(rows: Sequence[Sequence[int] | None]) -> dict[str, int | None]:
    gaps, marks, latches, turns = [], [], [], []
    previous = None
    for row in rows:
        if not _is_valid_row(row) or row[9] != 1:
            previous = None
            continue
        if row[0] > 0:
            gaps.append(row[0])
        if row[2] >= 0:
            marks.append(row[2])
        if previous and min(previous[1:6]) >= 0 and min(row[:5]) >= 0:
            latch = sum(row[:5]) - sum(previous[1:5])
            if latch > 0:
                latches.append(latch)
            turns.append(row[0] - sum(previous[1:6]))
        previous = row

    stats = {"latch_over_50ms": sum(v > OVER_50MS_US for v in latches)}
    for key, values in (("gap", gaps), ("mark", marks), ("latch", latches), ("turn", turns)):
        values.sort()
        count = "samples" if key in ("gap", "mark") else "pairs"
        stats[f"{key}_{count}"] = len(values)
        for pct in (50, 95):
            stats[f"{key}_p{pct}_us"] = _nearest_rank(values, pct)
        if key in ("gap", "latch"):
            stats[f"{key}_max_us"] = values[-1] if values else None
    stats.update(_failure_gaps(rows))
    return stats


def _fmt_us(val: int | None) -> str:
    return f"{val} us" if val is not None else "n/a"


def summarize_tl(p0: str, p1: str) -> str:
    """Compare two debug.nvaccel_iop_xe_tl snapshots and return a one-line summary."""
    t0, _ = parse_tl(p0)
    t1, rows1 = parse_tl(p1)
    if t1 is None:
        return "n/a (missing timeline)"
    if t0 is not None and t1 < t0:
        return "n/a (reset)"
    if t0 is not None and t1 == t0:
        return "n/a (no timeline advance)"

    delta = (t1 - t0) if t0 is not None else len(rows1)
    if delta <= 0 or not rows1:
        return "n/a (empty timeline)"

    truncated = delta > len(rows1)
    used = rows1[-delta:] if delta < len(rows1) else rows1
    stats = summarize_rows(used)

    failures = ""
    if stats["failed_rows"]:
        failures = (f" failed_rows={stats['failed_rows']} unpaired={stats['failed_unpaired']}"
                    f" failure_gaps={stats['failure_gaps']}"
                    f" failure_gap_max={_fmt_us(stats['failure_gap_max_us'])}")
    gap_n, latch_n = stats["gap_samples"], stats["latch_pairs"]
    if not gap_n and not latch_n:
        note = f"truncated kept {len(used)}/{delta}, " if truncated else ""
        return f"n/a ({note}no valid timestamps){failures}"

    def interval(key, count):
        return f"p95={stats[key + '_p95_us']} us max={stats[key + '_max_us']} us" if count else "n/a"

    scope = f"truncated kept {len(used)}/{delta}, gap_n={gap_n}" if truncated else f"gap_n={gap_n}/{delta}"
    return (f"enqueue_gap {interval('gap', gap_n)}; latch_proxy {interval('latch', latch_n)} "
            f">50ms={stats['latch_over_50ms']}/{latch_n}; mark_p50={_fmt_us(stats['mark_p50_us'])}; "
            f"signed_turn_p50={_fmt_us(stats['turn_p50_us'])} "
            f"({scope}, latch_pairs={latch_n}; driver latch proxy, not scanout){failures}")


def main(argv: Sequence[str]) -> int:
    p0 = argv[1] if len(argv) > 1 else ""
    p1 = argv[2] if len(argv) > 2 else ""
    print(summarize_tl(p0, p1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
