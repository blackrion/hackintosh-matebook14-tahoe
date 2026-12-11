#!/usr/bin/env python3
"""Three-tier XeMTL GPU QoS: classification, queue priority and background token bucket."""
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
#include <stdint.h>
#include <stdio.h>
#include "xemtl_qos_model.h"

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

    /* Background burst is 4: the 5th submit in the same millisecond blocks. */
    flmh_qos_bucket b = {0};
    uint64_t t = 1000000000ull;
    for (int i = 0; i < 4; i++) assert(flmh_qos_allow(FLMH_QOS_BACKGROUND, &b, t) == 1);
    assert(flmh_qos_allow(FLMH_QOS_BACKGROUND, &b, t) == 0);
    /* 100 ms refills 6 tokens: the next submit fits. */
    assert(flmh_qos_allow(FLMH_QOS_BACKGROUND, &b, t + 100000000ull) == 1);

    /* WindowServer and foreground apps are never throttled, even after a long burst. */
    flmh_qos_bucket w = {0}, f = {0};
    for (int i = 0; i < 10000; i++) {
        assert(flmh_qos_allow(FLMH_QOS_WS, &w, t) == 1);
        assert(flmh_qos_allow(FLMH_QOS_FOREGROUND, &f, t) == 1);
    }
    puts("PASS: QoS classifies WindowServer > foreground > analysis daemons and throttles only the last tier");
    return 0;
}
"""
    inc = str(REPO / "subsystems/graphics-metal")
    return cached_compile_and_run("xemtl_qos", src, "c", ["-O2", "-Wall", "-Wextra", "-Werror", f"-I{inc}"], extra_hash=(REPO / "subsystems/graphics-metal/xemtl_qos_model.h").read_text(encoding="utf-8"))


def test_qos_slice_markers() -> str:
    txt = SLICE08.read_text(encoding="utf-8")
    added = "\n".join(l[1:] for l in txt.splitlines() if l.startswith("+") and not l.startswith("+++"))
    for name in ('"mediaanalysisd"', '"photoanalysisd"', '"mds_stores"', '"backupd"'):
        assert name in added, f"QoS background list missing {name}"
    assert "nvmtl_qos_classify(me, nvmtl_qos_is_frontmost())" in added, "queue creation must classify the process"
    assert "VK_QUEUE_GLOBAL_PRIORITY_HIGH_KHR" in added and "VK_QUEUE_GLOBAL_PRIORITY_MEDIUM_KHR" in added \
        and "VK_QUEUE_GLOBAL_PRIORITY_LOW_KHR" in added, "three global queue priorities must be selected"
    assert "nvmtl_qos_commit_gate();" in added, "commit path must call the QoS gate"
    assert "(60ull << 16) / 1000ull" in added, "background token rate must be 60 submits/s"
    return "PASS: QoS slice wires classification, three priorities and the commit gate"


def main() -> int:
    print(test_qos_model())
    print(test_qos_slice_markers())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
