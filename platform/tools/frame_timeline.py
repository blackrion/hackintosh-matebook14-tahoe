#!/usr/bin/env python3
"""Driver timeline in us: gap, queue, mark, arm, latch, signal, next, sid, early, ok.
Malformed rows break adjacency. Negative turn means the next enqueue overlaps signaling.
"""
from __future__ import annotations

import json
import math
import re
import sys
from typing import Sequence

OVER_50MS_US = 50_000
HITCH_GOOD_MS_PER_S = 5.0
HITCH_WARN_MS_PER_S = 10.0
_HEADER_RE = re.compile(r"frames\s+(\d+)\s+\(us\)")


def hitch_time_ratio(intervals_us: Sequence[int], hz: float) -> tuple[float | None, str]:
    """Apple WWDC20 10077 Hitch Time Ratio (ms/s) over continuous frame intervals."""
    if not intervals_us or not math.isfinite(hz) or hz <= 0.0:
        return None, "n/a"
    budget = 1e6 / hz
    limit = 1.5 * budget
    total_us = 0.0
    hitch_us = 0.0
    for dt in intervals_us:
        if dt <= 0:
            continue
        total_us += dt
        if dt > limit:
            hitch_us += dt - budget
    if total_us <= 0.0:
        return None, "n/a"
    ratio = (hitch_us / total_us) * 1000.0
    if ratio < HITCH_GOOD_MS_PER_S:
        grade = "good"
    elif ratio < HITCH_WARN_MS_PER_S:
        grade = "warning"
    else:
        grade = "critical"
    return ratio, grade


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


def _timings(rows):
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

    return gaps, marks, latches, turns


def summarize_rows(rows: Sequence[Sequence[int] | None]) -> dict[str, int | None]:
    gaps, marks, latches, turns = _timings(rows)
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


def driver_delta(before: str, after: str, hz: float, *, queue_start=-1, queue_end=-1,
                 queue_after=-1, duration_us=None, drain_timeout=False, drain_us=0) -> str:
    """Bound FIFO publication ranks by enqueue counters, including failed attempts."""
    start, _ = parse_tl_lines(before.splitlines())
    end, rows = parse_tl_lines(after.splitlines())
    valid = (start is not None and end is not None and
             0 <= start <= queue_start <= queue_end <= queue_after and end <= queue_after)
    pending = max(0, queue_end - max(queue_start, end)) if valid else "unknown"
    drain = f"drain_us={drain_us} drain_timeout={int(drain_timeout)} tail_uncertain={pending}"
    if start is None or end is None:
        return f"n/a (missing timeline) {drain}"
    delta = end - start
    if delta <= 0:
        note = "reset" if delta < 0 else "no timeline advance"
        return f"n/a ({note}) {drain}"

    rows = rows[-delta:]
    kept = len(rows)
    lost = delta - kept
    malformed = rows.count(None)
    # The worker publishes in FIFO order. Retired requests can leave holes:
    # at most queue_start rows could predate the request, and at most
    # queue_after - queue_end rows could have entered during the drain.
    # Without enqueue bounds no publication alone proves window membership.
    first = max(0, queue_start - (end - kept)) if valid else kept
    stop = kept - (queue_after - queue_end) if valid else kept
    uncertain = 0
    for i, row in enumerate(rows):
        if row is None:
            continue
        if (i < first or i >= stop or
                (duration_us is not None and sum(max(0, t) for t in row[1:3]) > duration_us)):
            rows[i] = None
            uncertain += 1
    # gap is relative to the preceding enqueue, even for a failed attempt.
    # Do not bridge the snapshot boundary or a malformed row.
    for i, row in enumerate(rows):
        if row and (not i or rows[i-1] is None):
            rows[i] = (-1, *row[1:])
    gaps, marks, latches, _ = _timings(rows)
    budget = 1e6 / hz

    def column(name, values, limit):
        values.sort()
        if not values:
            return f"{name} n=0 p95_us=n/a over_budget_pct=n/a"
        pct = 100 * sum(v > limit for v in values) / len(values)
        return (f"{name} n={len(values)} p50_us={_nearest_rank(values, 50)} "
                f"p95_us={_nearest_rank(values, 95)} max_us={values[-1]} over_budget_pct={pct:.1f}")

    hitch_ratio, hitch_grade = hitch_time_ratio(latches, hz)
    hitch_text = (f"hitch_proxy_ms_per_s={hitch_ratio:.2f} hitch_grade={hitch_grade}"
                  if hitch_ratio is not None else "hitch_proxy_ms_per_s=n/a hitch_grade=n/a")
    failures = " ".join(f"{k}={v if v is not None else 'n/a'}" for k, v in _failure_gaps(rows).items())
    return " | ".join([f"kept={kept}/{delta} truncated={lost} malformed={malformed} "
                       f"boundary_uncertain={uncertain} {drain}",
                       column("enqueue_gap", gaps, 1.5 * budget),
                       column("composite pop->mark", marks, budget),
                       column("latch_proxy", latches, 1.5 * budget), hitch_text, failures])


def poll_stats(duration_us, polls, settled=True):
    """Poll times relative to request, plus counter increments, not scanout times."""
    batches = []
    for t, count in polls:
        if not 0 <= t <= duration_us or count < 1 or (batches and t < batches[-1][0]):
            raise ValueError("invalid flip poll")
        if batches and t == batches[-1][0]:
            count += batches.pop()[1]
        batches.append((t, count))
    flips = sum(n for _, n in batches)
    # Legacy max included both boundaries and treated a batch as a single tick.
    ticks = [0, *(t for t, _ in batches), duration_us]
    legacy = max(b - a for a, b in zip(ticks, ticks[1:]))
    motion = sorted(b - a for (a, n), (b, m) in zip(batches, batches[1:]) if n == m == 1)
    return {
        "flips": flips,
        "first_wait_us": batches[0][0] if batches else None,
        "tail_wait_us": duration_us - batches[-1][0] if batches and settled else None,
        "motion_pairs": len(motion),
        **{f"motion_p{p}_us": _nearest_rank(motion, p) for p in (50, 90, 95, 99)},
        "motion_max_us": motion[-1] if motion else None,
        "legacy_maxgap_us": legacy,
        "collapsed_flips": flips - len(batches),
        "uncertain_pairs": max(0, flips - 1) - len(motion),
        "first_poll_multi": int(bool(batches and batches[0][1] > 1)),
        "last_poll_multi": int(bool(batches and batches[-1][1] > 1)),
    }


def bench_report(lines, hz, cycles):
    if not math.isfinite(hz) or hz <= 0:
        raise ValueError("invalid panel Hz")
    expected = ["steady"] + ["minimize", "restore"] * cycles
    rates, legacy, maxima = [], [], []
    seen = 0
    invalid_capture = False
    for line in lines:
        if line.startswith("gpu clock"):
            print(line.rstrip())
            continue
        record = json.loads(line)
        phase = record["phase"]
        if seen >= len(expected) or phase != expected[seen]:
            raise ValueError(f"unexpected benchmark phase {phase}")
        label = "steady" if not seen else f"genie {phase} cycle={(seen+1)//2}"
        seen += 1
        duration = record["duration_us"]
        settled = record["settled"]
        if record["invalid"] or duration <= 0:
            invalid_capture = True
            print(f"{label} fps=n/a (counter unavailable/reset or empty window)")
        else:
            stats = poll_stats(duration, record["polls"], settled)
            fps = stats["flips"] * 1e6 / duration
            fields = " ".join(f"{k}={v if v is not None else 'n/a'}" for k, v in stats.items())
            print(f"{label} {fps:.1f} fps duration_us={duration} settled={int(settled)} {fields}")
            if phase != "steady" and settled:
                rates.append(fps)
                legacy.append(stats["legacy_maxgap_us"])
                if stats["motion_pairs"]:
                    maxima.append(stats["motion_max_us"])
        bounds = {key: record[key] for key in ("queue_start", "queue_end", "queue_after",
                                              "drain_timeout", "drain_us") if key in record}
        print(f"  driver {label} " + driver_delta(record["before"], record["after"], hz,
                                                  duration_us=duration, **bounds))
    if seen != len(expected):
        raise ValueError(f"incomplete benchmark ({seen}/{len(expected)} phases)")
    if rates:
        print(f"genie {sum(rates)/len(rates):.1f} fps average over {len(rates)}/{cycles*2} animations "
              f"motion_max_us={max(maxima, default='n/a')} "
              f"legacy_maxgap_avg_us={sum(legacy)/len(legacy):.0f} legacy_maxgap_worst_us={max(legacy)}")
    if invalid_capture or len(rates) != 2 * cycles:
        raise ValueError("timed out or invalid benchmark capture")


def main(argv: Sequence[str]) -> int:
    if argv[1:2] == ["--bench"]:
        try:
            bench_report(sys.stdin, float(argv[2]), int(argv[3]))
        except (ValueError, KeyError, TypeError, IndexError) as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 1
        return 0
    p0 = argv[1] if len(argv) > 1 else ""
    p1 = argv[2] if len(argv) > 2 else ""
    print(summarize_tl(p0, p1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
