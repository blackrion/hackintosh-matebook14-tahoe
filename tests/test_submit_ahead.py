#!/usr/bin/env python3
"""Offline checks for NVMTLEventSync.m submit-ahead locking and inflight order (host pthread and dispatch, no GPU)."""
from __future__ import annotations

import pathlib
import re
import sys

HERE = pathlib.Path(__file__).resolve().parent
REPO = HERE.parent
sys.path.insert(0, str(HERE))
from _native import run_native  # noqa: E402

PATCH = REPO / "subsystems/display-kms/patches/slices/12-xemtl-submit-tickets.patch"
CLASS_LOCK = r"@synchronized\s*\(\s*\[XeMTLCommandBuffer\s+class\]\s*\)"


def _strip_comments(code: str) -> str:
    return re.sub(r"//[^\n]*|/\*.*?\*/", "", code, flags=re.S)


def _extract_hunks(text: str, rel_path: str) -> list[tuple[str, str]]:
    hunks: list[tuple[str, str]] = []
    in_file, hdr, lines = False, None, []
    for line in text.splitlines():
        if line.startswith("diff --git "):
            if in_file:
                break
            in_file = line.strip() == f"diff --git a/{rel_path} b/{rel_path}"
        elif in_file and line.startswith("@@ "):
            if hdr is not None:
                hunks.append((hdr, "\n".join(lines)))
            hdr, lines = line, []
        elif in_file and hdr is not None and not line.startswith(("--- ", "+++ ", "\\ ")) and line.startswith(("+", " ")):
            lines.append(line[1:])
    if hdr is not None:
        hunks.append((hdr, "\n".join(lines)))
    assert hunks, f"missing {rel_path} hunks"
    return hunks


def _brace_block(code: str, start: int) -> tuple[str, int]:
    idx, depth = code.find("{", start), 0
    assert idx >= 0, "missing opening brace"
    for i in range(idx, len(code)):
        depth += (code[i] == "{") - (code[i] == "}")
        if depth == 0:
            return code[idx : i + 1], i + 1
    raise AssertionError("unbalanced braces")


def _ordered(code: str, *tokens: str) -> None:
    pos = 0
    for token in tokens:
        pos = code.index(token, pos) + len(token)


def test_static_invariants() -> tuple[str, str, str]:
    code = "\n".join(_strip_comments(body) for _, body in
                     _extract_hunks(PATCH.read_text(), "plugin/NVMTLEventSync.m"))
    for banned in ("nvmtl_ahead_rerun", "nvmtl_gsub_ahead_pass_ex", "pthread_mutex_trylock",
                   "nvmtl_evfold_promised", "nvmtl_ahead_barrier()"):
        assert banned not in code, banned

    def function(signature: str) -> str:
        start = code.index(signature)
        return code[start:_brace_block(code, start)[1]]

    init = function("static void nvmtl_ahead_init(")
    assert "DISPATCH_QUEUE_SERIAL" in init
    assert 'nvmtl_ahead = dispatch_queue_create("nvmtl.ahead", attr)' in init
    assert 'nvmtl_begins = dispatch_queue_create("nvmtl.begins", attr)' in init
    barrier = function("static void nvmtl_ahead_barrier(uint64_t ticket)")
    lock = "pthread_mutex_lock(&nvmtl_ahead_lock);"
    unlock = "pthread_mutex_unlock(&nvmtl_ahead_lock);"
    _ordered(barrier, lock, "while (nvmtl_ahead_published < ticket)",
             "pthread_cond_wait(&nvmtl_ahead_changed, &nvmtl_ahead_lock);", unlock)
    assert code.count(lock) == code.count(unlock) == 2
    assert not re.search(CLASS_LOCK, barrier)

    picker = function("static uint64_t nvmtl_gsub_ahead_pass(")
    assert "pthread_mutex_" not in picker and "nvmtl_vk_submit_begin" not in picker
    assert "static int hold = -1;" in picker and "if (hold < 0)" in picker
    cap = "gsub_pending + atomic_load(&gsub_inflight) >= nvmtl_gsub_cap()"
    selections = [_brace_block(picker, m.end())[0] for m in re.finditer(CLASS_LOCK, picker)]
    prefix, pick, fallback = selections
    assert "p->aheadBusy) waitFor = p->aheadTicket" in prefix
    _ordered(pick, cap, "++gsub_pending;", "part->aheadBusy = YES;", "pickPart = part;")
    _ordered(fallback, "--gsub_pending;", "nvmtl_space_changed_locked();",
             "pickPart->aheadFallback = YES;", "pickPart->aheadBusy = NO;")
    _ordered(picker, pick, "nvmtl_prepare_submission_copies(pickPart)", fallback,
             "pickPart->aheadTicket = ++nvmtl_ahead_issued;", "pickCb->_queue == flush->_queue",
             "waitFor = pickPart->aheadTicket;", "dispatch_async(nvmtl_begins,",
             "nvmtl_ahead_begin(pickCb, pickPart, f);", "return waitFor;")
    assert code.count("++nvmtl_ahead_issued") == 1

    begin = function("static void nvmtl_ahead_begin(")
    sync, = re.finditer(CLASS_LOCK, begin)
    publish = _brace_block(begin, sync.end())[0]
    assert begin.count("atomic_fetch_add(&gsub_inflight") == 1
    _ordered(publish, "--gsub_pending;", "if (r)", "part->aheadFailed = r;",
             "nvmtl_space_changed_locked();", "else", "atomic_fetch_add(&gsub_inflight, 1)",
             "part->inflight = f;", "cb->_nextSubmit++;", "part->aheadBusy = NO;")
    _ordered(begin, "nvmtl_vk_submit_begin(", "ticket = part->aheadTicket;", publish, lock,
             "nvmtl_ahead_published = ticket;", "pthread_cond_broadcast(&nvmtl_ahead_changed);",
             unlock, "nvmtl_pump_buffers();")
    assert "return" not in begin and "pthread_mutex_" not in publish
    assert code.count("nvmtl_ahead_published =") == 1
    retry = function("- (BOOL)nvmtlFlushRetry:")
    _ordered(retry, "NVPickBlocked) return NO", "NVPickBusy) return YES", cap,
             "nvmtl_on_execution_worker()) return NO", "dispatch_group_enter", "*space = nvmtl_space_waiters")
    flush = _brace_block(code, code.index("if (flushAppSurf) {"))[0]
    _ordered(flush, "dispatch_sync(nvmtl_ahead,", "ticket = nvmtl_gsub_ahead_pass(self)",
             "if (ticket)", "nvmtl_ahead_barrier(ticket)", "nvmtlFlushRetry:&space",
             "dispatch_group_wait(space", "_commitFlushing = NO;")
    for m in re.finditer(CLASS_LOCK, flush):
        block = _brace_block(flush, m.end())[0]
        assert not any(x in block for x in ("dispatch_sync", "dispatch_group_wait", "nvmtl_ahead_barrier"))

    kick = function("static void nvmtl_ahead_kick(")
    sync, = re.finditer(CLASS_LOCK, kick)
    pumping = _brace_block(kick, sync.end())[0]
    assert "pumping = nvmtl_pumping;" in pumping
    _ordered(kick, "dispatch_async(nvmtl_ahead,", pumping, "if (pumping) nvmtl_gsub_ahead_pass(nil);",
             "atomic_compare_exchange_strong")
    worker = code[code.index("dispatch_async(worker,"):]
    snap = _brace_block(worker, re.search(CLASS_LOCK, worker).end())[0]
    assert "generation = nvmtl_pump_generation;" in snap
    _ordered(worker, snap, "if (nvmtl_gsub_ahead_on())", "dispatch_sync(nvmtl_ahead,",
             "nvmtl_gsub_ahead_pass(nil);", "for (XeMTLCommandBuffer *cb in batch)")
    assert code.count("nvmtl_gsub_ahead_pass(") == 4  # definition, flush, kick, worker

    declarations = code[code.index("static pthread_mutex_t nvmtl_ahead_lock"):code.index("static _Atomic unsigned gsub_inflight")]
    return declarations, begin[begin.index(lock):begin.index(unlock) + len(unlock)], kick


def test_lock_contention(parts: tuple[str, str, str]) -> None:
    """Run the real queues, barrier, publication and kick loop with a blocked fake picker."""
    declarations, publish, kick = parts
    src = r"""
#import <Foundation/Foundation.h>
#include <assert.h>
#include <pthread.h>
#include <stdatomic.h>
#include <unistd.h>
#define XeMTLCommandBuffer NSObject
static dispatch_semaphore_t entered, resume, waiting, done;
static atomic_int nvmtl_ahead_state, runs;
static BOOL nvmtl_pumping = YES;
static void wait_for(dispatch_semaphore_t s) {
    assert(!dispatch_semaphore_wait(s, dispatch_time(DISPATCH_TIME_NOW, 5 * NSEC_PER_SEC)));
}
static int observed_wait(pthread_cond_t *c, pthread_mutex_t *m) {
    dispatch_semaphore_signal(waiting);
    return pthread_cond_wait(c, m);
}
#define pthread_cond_wait observed_wait
""" + declarations + r"""
static void publish(uint64_t ticket) {
""" + publish + r"""
}
static uint64_t nvmtl_gsub_ahead_pass(id flush) {
    assert(!flush);
    if (++runs % 2 == 1) {
        dispatch_semaphore_signal(entered);
        wait_for(resume);
    }
    return 0;
}
""" + kick + r"""
int main(void) {
    alarm(30);
    nvmtl_ahead_init();
    entered = dispatch_semaphore_create(0);
    resume = dispatch_semaphore_create(0);
    waiting = dispatch_semaphore_create(0);
    done = dispatch_semaphore_create(0);
    for (int i = 1; i <= 8; ++i) {
        uint64_t first = ++nvmtl_ahead_issued, last = ++nvmtl_ahead_issued;
        dispatch_async(dispatch_get_global_queue(0, 0), ^{
            nvmtl_ahead_barrier(last);
            dispatch_semaphore_signal(done);
        });
        wait_for(waiting);
        dispatch_sync(nvmtl_begins, ^{ publish(first); });
        wait_for(waiting);  // a broadcast for an earlier ticket must re-park this waiter
        nvmtl_ahead_barrier(first);
        assert(dispatch_semaphore_wait(done, DISPATCH_TIME_NOW) != 0);
        nvmtl_ahead_kick();
        wait_for(entered);
        // A blocked scan cannot hold the ticket mutex or stop publication.
        dispatch_sync(nvmtl_begins, ^{ publish(last); });
        wait_for(done);
        for (int k = 0; k < 10; ++k) nvmtl_ahead_kick();
        assert(runs == 2*i-1);
        dispatch_semaphore_signal(resume);
        dispatch_sync(nvmtl_ahead, ^{});
        assert(runs == 2*i && nvmtl_ahead_state == 0 && !gsub_pending);
    }
    nvmtl_pumping = NO;
    nvmtl_ahead_kick();
    dispatch_sync(nvmtl_ahead, ^{});
    assert(runs == 16 && !nvmtl_ahead_state);
    puts("PASS");
    return 0;
}
"""
    assert run_native("submit_ahead_lock", src, "m", ["-std=c11", "-fobjc-arc", "-framework",
                      "Foundation", "-O2", "-Wall", "-Wextra", "-Werror"]) == "PASS"


def main() -> int:
    test_lock_contention(test_static_invariants())
    print("PASS: submit-ahead lock order, capacity, ticket barrier and concurrent kick coalescing")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
