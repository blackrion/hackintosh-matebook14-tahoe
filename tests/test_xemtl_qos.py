#!/usr/bin/env python3
"""Three-tier XeMTL GPU QoS: classification, queue priority, thread-safe token bucket and real 60/s throttle."""
from __future__ import annotations

import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent
REPO = HERE.parent
sys.path.insert(0, str(HERE))
import _paths  # noqa: F401,E402

from test_kms_xemtl import cached_compile_and_run  # noqa: E402

SLICE08 = REPO / "subsystems/display-kms/patches/slices/08-xemtl-safety-video-qos.patch"


def test_qos_model() -> str:
    src = r"""
#include <assert.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include "xemtl_qos_model.h"

#define THREADS 16
#define TRIES 1000

static flmh_qos_bucket g_shared;
static atomic_int g_start, g_ok;

static void *worker(void *arg) {
    (void)arg;
    while (!atomic_load(&g_start)) { }
    for (int i = 0; i < TRIES; i++)
        if (flmh_qos_try_acquire(FLMH_QOS_BACKGROUND, &g_shared, 1000000000ull)) atomic_fetch_add(&g_ok, 1);
    return NULL;
}

int main(void) {
    assert(flmh_qos_classify("WindowServer", 0) == FLMH_QOS_WS);
    assert(flmh_qos_global_priority(FLMH_QOS_WS) == 2);
    assert(flmh_qos_queue_priority(FLMH_QOS_WS) == 1.0f);

    assert(flmh_qos_classify("mediaanalysisd", 0) == FLMH_QOS_BACKGROUND);
    assert(flmh_qos_classify("photoanalysisd", 0) == FLMH_QOS_BACKGROUND);
    assert(flmh_qos_classify("mds_stores", 1) == FLMH_QOS_BACKGROUND);
    assert(flmh_qos_global_priority(FLMH_QOS_BACKGROUND) == 0);
    assert(flmh_qos_queue_priority(FLMH_QOS_BACKGROUND) == 0.25f);

    assert(flmh_qos_classify("Safari", 1) == FLMH_QOS_FOREGROUND);
    assert(flmh_qos_global_priority(FLMH_QOS_FOREGROUND) == 1);
    assert(flmh_qos_queue_priority(FLMH_QOS_FOREGROUND) == 0.75f);

    /* Concurrency: at one fixed instant only the 4-token burst may pass, no matter how many threads race. */
    pthread_t th[THREADS];
    for (int i = 0; i < THREADS; i++) pthread_create(&th[i], NULL, worker, NULL);
    atomic_store(&g_start, 1);
    for (int i = 0; i < THREADS; i++) pthread_join(th[i], NULL);
    assert(atomic_load(&g_ok) == 4);

    /* A fresh bucket: 4 burst tokens, then a real 60 tokens/s refill. */
    flmh_qos_bucket b = {0};
    const uint64_t t0 = 1000000000ull;
    int burst = 0;
    for (int i = 0; i < 10; i++) if (flmh_qos_try_acquire(FLMH_QOS_BACKGROUND, &b, t0)) burst++;
    assert(burst == 4);
    assert(flmh_qos_try_acquire(FLMH_QOS_BACKGROUND, &b, t0) == 0);
    uint64_t wait = flmh_qos_wait_ns(FLMH_QOS_BACKGROUND, &b, t0);
    assert(wait > 16000000ull && wait < 17000000ull);
    assert(flmh_qos_try_acquire(FLMH_QOS_BACKGROUND, &b, t0 + wait) == 1);

    /* One second of steady state after the burst gives exactly 60 more submissions (not 1000). */
    flmh_qos_bucket c = {0};
    for (int i = 0; i < 4; i++) assert(flmh_qos_try_acquire(FLMH_QOS_BACKGROUND, &c, t0));
    int steady = 0;
    for (int i = 1; i <= 60; i++) {
        uint64_t t = t0 + (uint64_t)i * 16666667ull;
        if (flmh_qos_try_acquire(FLMH_QOS_BACKGROUND, &c, t)) steady++;
    }
    assert(steady == 60);
    assert(flmh_qos_try_acquire(FLMH_QOS_BACKGROUND, &c, t0 + 60ull * 16666667ull) == 0);

    /* WindowServer and foreground apps are never throttled. */
    flmh_qos_bucket w = {0}, f = {0};
    for (int i = 0; i < 10000; i++) {
        assert(flmh_qos_try_acquire(FLMH_QOS_WS, &w, t0) == 1);
        assert(flmh_qos_try_acquire(FLMH_QOS_FOREGROUND, &f, t0) == 1);
    }
    puts("PASS: QoS classifies WindowServer > foreground > analysis daemons, is race-safe and truly throttles to 60/s");
    return 0;
}
"""
    inc = str(REPO / "subsystems/graphics-metal")
    return cached_compile_and_run("xemtl_qos", src, "c",
                                  ["-O2", "-Wall", "-Wextra", "-Werror", "-pthread", f"-I{inc}"],
                                  extra_hash=(REPO / "subsystems/graphics-metal/xemtl_qos_model.h").read_text(encoding="utf-8"))


def test_qos_slice_markers() -> str:
    txt = SLICE08.read_text(encoding="utf-8")
    added = "\n".join(l[1:] for l in txt.splitlines() if l.startswith("+") and not l.startswith("+++"))
    for name in ('"mediaanalysisd"', '"photoanalysisd"', '"mds_stores"', '"backupd"'):
        assert name in added, f"QoS background list missing {name}"
    assert "nvmtl_qos_classify(me, nvmtl_qos_is_frontmost())" in added, "queue creation must classify the process"
    assert "VK_QUEUE_GLOBAL_PRIORITY_HIGH_KHR" in added and "VK_QUEUE_GLOBAL_PRIORITY_MEDIUM_KHR" in added \
        and "VK_QUEUE_GLOBAL_PRIORITY_LOW_KHR" in added, "three global queue priorities must be selected"
    assert "nvmtl_qos_commit_gate();" in added, "commit path must call the QoS gate"
    assert "pthread_mutex_lock(&g_qos_lock)" in added, "the shared token bucket must be mutex-protected"
    assert "for (;;)" in added and "nvmtl_qos_acquire(cls)" in added, \
        "background commits must block until a real token is available"
    assert "60ull << 16" in added, "background token rate must be 60 submits/s"
    return "PASS: QoS slice wires race-safe classification, three priorities and a blocking commit gate"


def main() -> int:
    print(test_qos_model())
    print(test_qos_slice_markers())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
