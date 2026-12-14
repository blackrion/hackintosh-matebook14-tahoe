#!/usr/bin/env python3
"""Offline checks for NVMTLEventSync.m submit-ahead locking and inflight order (host pthread only, no GPU)."""
from __future__ import annotations

import pathlib
import re
import sys

HERE = pathlib.Path(__file__).resolve().parent
REPO = HERE.parent
sys.path.insert(0, str(HERE))
from _native import run_native  # noqa: E402

PATCH = REPO / "subsystems/display-kms/patches/slices/06-xemtl-buffer-pool.patch"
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


def test_static_invariants() -> tuple[str, str, str, str, str, str]:
    clean_hunks = [_strip_comments(b) for _, b in _extract_hunks(PATCH.read_text(encoding="utf-8"), "plugin/NVMTLEventSync.m")]
    all_clean = "\n".join(clean_hunks)
    for banned in ("nvmtl_ahead_rerun", "nvmtl_gsub_ahead_pass_ex", "pthread_mutex_trylock"):
        assert banned not in all_clean, f"legacy submit-ahead symbol remained: {banned}"

    m_decl = re.search(r"^\s*(static\s+pthread_mutex_t\s+nvmtl_ahead_lock\s*=\s*PTHREAD_MUTEX_INITIALIZER\s*;)", all_clean, re.M)
    m_bar = re.search(r"\bstatic\s+void\s+nvmtl_ahead_barrier\s*\(\s*void\s*\)", all_clean)
    assert m_decl and m_bar, "missing nvmtl_ahead_lock or nvmtl_ahead_barrier"
    bar_blk, _ = _brace_block(all_clean, m_bar.end())
    m_bl = re.search(r"(pthread_mutex_lock\s*\(\s*&nvmtl_ahead_lock\s*\)\s*;)", bar_blk)
    m_bu = re.search(r"(pthread_mutex_unlock\s*\(\s*&nvmtl_ahead_lock\s*\)\s*;)", bar_blk)
    assert m_bl and m_bu and m_bl.end() < m_bu.start(), "barrier must lock/unlock nvmtl_ahead_lock"

    m_pass = re.search(r"\bstatic\s+void\s+nvmtl_gsub_ahead_pass\s*\(\s*void\s*\)", all_clean)
    assert m_pass, "missing unified static void nvmtl_gsub_ahead_pass(void)"
    pass_blk, _ = _brace_block(all_clean, m_pass.end())
    locks = list(re.finditer(r"(pthread_mutex_lock\s*\(\s*&nvmtl_ahead_lock\s*\)\s*;)", pass_blk))
    unlocks = list(re.finditer(r"(pthread_mutex_unlock\s*\(\s*&nvmtl_ahead_lock\s*\)\s*;)", pass_blk))
    assert len(locks) == 1 and len(unlocks) == 1 and locks[0].end() < unlocks[0].start()
    assert not re.search(r"\breturn\b", pass_blk[locks[0].end() : unlocks[0].start()])
    assert pass_blk[unlocks[0].end() :].strip() == "}", "nvmtl_gsub_ahead_pass must unlock at end"
    m_hold = re.search(r"\bstatic\s+int\s+hold\s*=\s*-1\s*;\s*if\s*\(\s*hold\s*<\s*0\s*\)", pass_blk)
    assert m_hold and locks[0].end() < m_hold.start()
    hold_blk, hold_end = _brace_block(pass_blk, m_hold.end())
    assert hold_end < unlocks[0].start() and re.search(r"\bhold\s*=", hold_blk)
    syncs = [m.start() for m in re.finditer(CLASS_LOCK, pass_blk)]
    assert syncs and locks[0].end() < syncs[0] and _brace_block(pass_blk, syncs[-1])[1] < unlocks[0].start()

    m_sub = re.search(r"\b(\w+)\s*=\s*nvmtl_vk_submit_begin\s*\(", pass_blk)
    inc_re = r"atomic_fetch_add(?:_explicit)?\s*\(\s*&gsub_inflight\s*,\s*1\b"
    incs = list(re.finditer(inc_re, pass_blk))
    m_pub = re.search(r"pickPart->inflight\s*=\s*f\s*;", pass_blk)
    assert m_sub and len(incs) == 1 and m_pub and m_sub.end() < incs[0].start() < m_pub.start()
    assert re.search(rf"\bif\s*\(\s*!\s*{re.escape(m_sub.group(1))}\s*\)\s*n\s*=\s*{inc_re}", pass_blk[m_sub.end() : m_pub.start()])

    kick = next((c for c in clean_hunks if "dispatch_async(ahead," in c), "")
    m_ks = re.search(CLASS_LOCK, kick)
    assert "dispatch_async(ahead," in kick and m_ks
    ks_blk, ks_end = _brace_block(kick, m_ks.end())
    assert re.search(r"\bpumping\s*=\s*nvmtl_pumping\s*;", ks_blk) and "nvmtl_gsub_ahead_pass" not in ks_blk
    m_kc = re.search(r"(if\s*\(\s*pumping\s*\)\s*nvmtl_gsub_ahead_pass\s*\(\s*\)\s*;)", kick[ks_end:])
    assert m_kc and len(re.findall(r"\bnvmtl_gsub_ahead_pass\s*\(\s*\)", kick)) == 1

    worker = next((c for c in clean_hunks if "dispatch_async(worker," in c), "")
    m_wp = re.search(r"if\s*\(\s*nvmtl_gsub_ahead_on\s*\(\s*\)\s*\)\s*nvmtl_gsub_ahead_pass\s*\(\s*\)\s*;", worker)
    m_ws = re.search(CLASS_LOCK, worker)
    assert m_wp and m_ws and m_wp.end() < m_ws.start() and len(re.findall(r"\bnvmtl_gsub_ahead_pass\s*\(\s*\)", worker)) == 1

    return m_decl.group(1), locks[0].group(1), unlocks[0].group(1), m_bl.group(1), m_bu.group(1), m_kc.group(1)


def test_lock_contention(stmts: tuple[str, str, str, str, str, str]) -> None:
    lock_decl, pass_lock, pass_unlock, bar_lock, bar_unlock, kick_call = stmts
    c_src = f"""#define _POSIX_C_SOURCE 200809L
#include <errno.h>
#include <pthread.h>
#include <sched.h>
#include <stdatomic.h>
#include <stdio.h>
#include <time.h>
#include <unistd.h>
{lock_decl}
static pthread_mutex_t g_mu = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t g_cv = PTHREAD_COND_INITIALIZER;
static _Atomic int g_holder_slot, g_pending, g_runs, g_releasing;
static int g_in_cs, g_arrived, g_hdone, g_kdone;
static void fail(const char *m) {{ fprintf(stderr, "FAIL: %s\\n", m); _exit(1); }}
static void set_flag(int *f) {{
    pthread_mutex_lock(&g_mu); *f = 1; pthread_cond_broadcast(&g_cv); pthread_mutex_unlock(&g_mu);
}}
static void wait_flag(const int *f, const char *w) {{
    struct timespec dl; if (clock_gettime(CLOCK_REALTIME, &dl) != 0) fail("clock");
    dl.tv_sec += 10;
    pthread_mutex_lock(&g_mu);
    while (!*f) {{
        int rc = pthread_cond_timedwait(&g_cv, &g_mu, &dl);
        if (rc != 0) {{ pthread_mutex_unlock(&g_mu); fail(rc == ETIMEDOUT ? w : "cond"); }}
    }}
    pthread_mutex_unlock(&g_mu);
}}
static void hold_cs(void) {{
    if (atomic_load(&g_pending) != 0) fail("work before kick");
    set_flag(&g_in_cs);
    wait_flag(&g_arrived, "timeout: kick arrival");
    for (int i = 0; i < 4; i++) sched_yield();
    if (atomic_load(&g_runs) != 0) fail("kick ran while lock held");
    atomic_store(&g_releasing, 1);
}}
static void nvmtl_gsub_ahead_pass(void) {{
    {pass_lock}
    if (atomic_exchange(&g_holder_slot, 0) == 1) hold_cs();
    else {{
        if (atomic_load(&g_releasing) != 1) fail("kick entered before release");
        if (atomic_exchange(&g_pending, 0) == 1) atomic_fetch_add(&g_runs, 1);
    }}
    {pass_unlock}
}}
static void *holder_fn(void *arg) {{
    if (*(int *)arg) {{ {bar_lock} hold_cs(); {bar_unlock} }}
    else nvmtl_gsub_ahead_pass();
    set_flag(&g_hdone); return NULL;
}}
static void *kick_fn(void *arg) {{
    (void)arg;
    wait_flag(&g_in_cs, "timeout: holder cs");
    int tr = pthread_mutex_trylock(&nvmtl_ahead_lock);
    if (tr == 0) {{ pthread_mutex_unlock(&nvmtl_ahead_lock); fail("lock unexpectedly free"); }}
    if (tr != EBUSY) fail("expected EBUSY");
    atomic_store(&g_pending, 1);
    set_flag(&g_arrived);
    int pumping = 1;
    {kick_call}
    set_flag(&g_kdone); return NULL;
}}
static void run_case(int is_barrier) {{
    g_in_cs = g_arrived = g_hdone = g_kdone = 0;
    atomic_store(&g_holder_slot, is_barrier ? 0 : 1);
    atomic_store(&g_pending, 0); atomic_store(&g_runs, 0); atomic_store(&g_releasing, 0);
    pthread_t th, tk;
    if (pthread_create(&th, NULL, holder_fn, &is_barrier) || pthread_create(&tk, NULL, kick_fn, NULL)) fail("create");
    wait_flag(&g_hdone, "timeout: holder"); wait_flag(&g_kdone, "timeout: kick");
    if (pthread_join(th, NULL) || pthread_join(tk, NULL)) fail("join");
    if (atomic_load(&g_pending) != 0 || atomic_load(&g_runs) != 1) fail("kick must run exactly once");
}}
int main(void) {{
    alarm(30);
    for (int i = 0; i < 4; i++) {{ run_case(0); run_case(1); }}
    int pumping = 0; atomic_store(&g_pending, 1); atomic_store(&g_runs, 0); atomic_store(&g_releasing, 1);
    {kick_call}
    if (atomic_load(&g_runs) != 0) fail("kick ran when pumping=0");
    puts("PASS");
    return 0;
}}
"""
    out = run_native("submit_ahead_lock", c_src, "c", ["-std=c11", "-O2", "-Wall", "-Wextra", "-Werror", "-pthread"])
    assert out == "PASS", out


def main() -> int:
    test_lock_contention(test_static_invariants())
    print("PASS: submit-ahead static patch checks & host pthread contention (no GPU tested)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
