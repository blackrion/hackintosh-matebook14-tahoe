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

    gap_n, latch_n = stats["gap_samples"], stats["latch_pairs"]
    if not gap_n and not latch_n:
        note = f"truncated kept {len(used)}/{delta}, " if truncated else ""
        return f"n/a ({note}no valid timestamps)"

    def interval(key, count):
        return f"p95={stats[key + '_p95_us']} us max={stats[key + '_max_us']} us" if count else "n/a"

    scope = f"truncated kept {len(used)}/{delta}, gap_n={gap_n}" if truncated else f"gap_n={gap_n}/{delta}"
    return (f"enqueue_gap {interval('gap', gap_n)}; latch_proxy {interval('latch', latch_n)} "
            f">50ms={stats['latch_over_50ms']}/{latch_n}; mark_p50={_fmt_us(stats['mark_p50_us'])}; "
            f"signed_turn_p50={_fmt_us(stats['turn_p50_us'])} "
            f"({scope}, latch_pairs={latch_n}; driver latch proxy, not scanout)")


def main(argv: Sequence[str]) -> int:
    p0 = argv[1] if len(argv) > 1 else ""
    p1 = argv[2] if len(argv) > 2 else ""
    print(summarize_tl(p0, p1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
