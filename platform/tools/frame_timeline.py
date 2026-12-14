#!/usr/bin/env python3
"""Read-only parser and summary helpers for debug.nvaccel_iop_xe_tl timelines.

Each valid nvXeTlText data row has 10 integer columns (in microseconds):
  0: gap          enqueue-to-enqueue interval from previous frame
  1: queued->pop  queue wait before worker pop
  2: pop->mark    wait for mark flag (may include queue/sync, not pure GPU execution time)
  3: mark->arm    arm delay after mark
  4: arm->latch   latch wait after arm
  5: latch->sig   signal delay after latch
  6: sig->next    driver-reported tail interval
  7: sid          surface id
  8: e            early flag (not an error field)
  9: ok           1 if frame timestamps are valid

For adjacent valid raw rows (a, b) within the same newly advanced slice:
  L(row)   = sum(row[1:5])                 # enqueue -> latch
  latch    = b[0] + L(b) - L(a)            # driver latch proxy interval (> 0 only)
  turn     = b[0] - sum(a[1:6])            # signed sig(a) -> enqueue(b) (negative = overlap)
"""
from __future__ import annotations

import re
import sys
from typing import Sequence

OVER_50MS_US = 50_000
_HEADER_RE = re.compile(r"frames\s+(\d+)\s+\(us\)")


def _is_valid_row(row: object) -> bool:
    return (
        isinstance(row, (tuple, list))
        and len(row) == 10
        and all(isinstance(v, int) and not isinstance(v, bool) for v in row)
    )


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
        s = ln.strip()
        if not s:
            continue
        toks = s.split()
        if not rows and toks[0] == "gap":
            continue
        if len(toks) == 10:
            try:
                rows.append(tuple(int(tok) for tok in toks))
                continue
            except ValueError:
                pass
        rows.append(None)

    if total is None:
        return None, []
    return total, rows


def parse_tl(path: str) -> tuple[int | None, list[tuple[int, ...] | None]]:
    """Parse a debug.nvaccel_iop_xe_tl snapshot into (total_frames, raw_rows).

    Malformed or truncated body lines are preserved as None sentinels so slice
    alignment is kept and adjacent-row pairing never bridges across bad lines.
    """
    if not path or path == "-":
        return None, []
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            txt = fh.read()
    except OSError:
        return None, []
    return parse_tl_lines(txt.splitlines())


def summarize_rows(rows: Sequence[Sequence[int] | None]) -> dict[str, int | None]:
    """Summarize an ordered sequence of 10-column integer frame-timeline rows."""
    gaps: list[int] = []
    marks: list[int] = []
    latches: list[int] = []
    turns: list[int] = []

    for row in rows:
        if not _is_valid_row(row) or row[9] != 1:
            continue
        if row[0] > 0:
            gaps.append(row[0])
        if row[2] >= 0:
            marks.append(row[2])

    for i in range(len(rows) - 1):
        a = rows[i]
        b = rows[i + 1]
        if not (_is_valid_row(a) and _is_valid_row(b)):
            continue
        if a[9] != 1 or b[9] != 1:
            continue
        if any(v < 0 for v in a[1:6]) or any(v < 0 for v in b[:5]):
            continue
        l_a = a[1] + a[2] + a[3] + a[4]
        l_b = b[1] + b[2] + b[3] + b[4]
        latch = b[0] + l_b - l_a
        if latch > 0:
            latches.append(latch)
        turns.append(b[0] - (l_a + a[5]))

    gaps.sort()
    marks.sort()
    latches.sort()
    turns.sort()

    return {
        "gap_samples": len(gaps),
        "gap_p50_us": _nearest_rank(gaps, 50),
        "gap_p95_us": _nearest_rank(gaps, 95),
        "gap_max_us": gaps[-1] if gaps else None,
        "latch_pairs": len(latches),
        "latch_p50_us": _nearest_rank(latches, 50),
        "latch_p95_us": _nearest_rank(latches, 95),
        "latch_max_us": latches[-1] if latches else None,
        "latch_over_50ms": sum(1 for v in latches if v > OVER_50MS_US),
        "mark_samples": len(marks),
        "mark_p50_us": _nearest_rank(marks, 50),
        "mark_p95_us": _nearest_rank(marks, 95),
        "turn_pairs": len(turns),
        "turn_p50_us": _nearest_rank(turns, 50),
        "turn_p95_us": _nearest_rank(turns, 95),
    }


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

    gap_n = stats["gap_samples"]
    latch_n = stats["latch_pairs"]
    if not gap_n and not latch_n:
        note = f"truncated kept {len(used)}/{delta}, " if truncated else ""
        return f"n/a ({note}no valid timestamps)"

    if gap_n:
        gap_part = f"enqueue_gap p95={stats['gap_p95_us']} us max={stats['gap_max_us']} us"
    else:
        gap_part = "enqueue_gap n/a"

    over_50ms = stats["latch_over_50ms"]
    if latch_n:
        latch_part = (
            f"latch_proxy p95={stats['latch_p95_us']} us max={stats['latch_max_us']} us "
            f">50ms={over_50ms}/{latch_n}"
        )
    else:
        latch_part = f"latch_proxy n/a >50ms={over_50ms}/0"

    mark_part = f"mark_p50={_fmt_us(stats['mark_p50_us'])}"
    turn_part = f"signed_turn_p50={_fmt_us(stats['turn_p50_us'])}"

    if truncated:
        scope = f"truncated kept {len(used)}/{delta}, gap_n={gap_n}, latch_pairs={latch_n}"
    else:
        scope = f"gap_n={gap_n}/{delta}, latch_pairs={latch_n}"

    return (
        f"{gap_part}; {latch_part}; {mark_part}; {turn_part} "
        f"({scope}; driver latch proxy, not scanout)"
    )


def main(argv: Sequence[str]) -> int:
    p0 = argv[1] if len(argv) > 1 else ""
    p1 = argv[2] if len(argv) > 2 else ""
    print(summarize_tl(p0, p1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
