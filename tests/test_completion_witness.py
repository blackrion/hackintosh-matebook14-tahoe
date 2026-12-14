#!/usr/bin/env python3
"""Offline regression for completion witness quarantine in 06-xemtl-buffer-pool.patch."""
from __future__ import annotations

import re
import sys
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
REPO = TESTS_DIR.parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))
from _native import run_native

PATCH = REPO / "subsystems/display-kms/patches/slices/06-xemtl-buffer-pool.patch"

C_HARNESS = r"""
#undef NDEBUG
#include <assert.h>
#include <stdarg.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#define NVMTL_WSEQ_BLIND __BLIND__
#define NVMTL_WSEQ_LOST __LOST__

typedef struct { uint32_t wseq; } nvk_cmdbuf;
typedef struct { int loss; } nvmtl_inflight;

static int g_state, g_wit_state, g_mock_verdict, g_verdict_calls, g_loss_calls, g_log_calls;
static uint32_t g_mock_slot, g_last_wseq;
static _Atomic int g_keep_retired;
static uint64_t g_wit_lost;
static char g_last_log[256];

static const char *mock_progname(void) { return "test_witness"; }
#define getprogname mock_progname
static int nvmtl_keep_on(void) { return !atomic_load(&g_keep_retired); }
static uint32_t nvmtl_wit_read(uint32_t s) { (void)s; return g_mock_slot; }
__VERDICT_PREFIX__g_verdict_calls++; g_last_wseq = s; return g_mock_verdict;
}
static void nvmtl_loss_mark_down(const char *r, int *loss, int a, int b, int c) {
    (void)r; (void)a; (void)b; (void)c;
    if (loss) *loss = 1;
    g_loss_calls++;
}
static void nvlog(const char *fmt, ...) {
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(g_last_log, sizeof(g_last_log), fmt, ap);
    va_end(ap);
    g_log_calls++;
}

static int run_finish_witness(nvk_cmdbuf *c, nvmtl_inflight *f) {
__BRANCH__
    return 0;
}

static void reset(void) {
    g_state = 1; g_wit_state = 1; g_mock_verdict = 1; g_mock_slot = 0;
    g_verdict_calls = g_loss_calls = g_log_calls = 0; g_last_wseq = 0;
    atomic_store(&g_keep_retired, 0); g_wit_lost = 0; g_last_log[0] = '\0';
}

int main(void) {
    nvk_cmdbuf c; nvmtl_inflight f;

    reset(); c.wseq = 42; f.loss = 0; g_mock_verdict = 1;
    assert(run_finish_witness(&c, &f) == 0 && c.wseq == 0 && g_verdict_calls == 1 && g_last_wseq == 42);
    assert(atomic_load(&g_keep_retired) == 0 && g_loss_calls == 0 && f.loss == 0);

    reset(); c.wseq = 43; f.loss = 0; g_mock_verdict = 0;
    assert(run_finish_witness(&c, &f) == 0 && c.wseq == NVMTL_WSEQ_BLIND && g_verdict_calls == 1);
    assert(atomic_load(&g_keep_retired) == 0 && g_wit_lost == 0 && g_loss_calls == 0);

    reset(); c.wseq = 63; f.loss = 0; g_mock_verdict = -1; g_mock_slot = 0;
    assert(run_finish_witness(&c, &f) == 0 && c.wseq == NVMTL_WSEQ_LOST);
    assert(atomic_load(&g_keep_retired) == 1 && g_wit_lost == 1 && g_loss_calls == 0 && f.loss == 0);
    assert(g_log_calls == 1 && strstr(g_last_log, "63") != NULL && strstr(g_last_log, "backend stays on") != NULL);
    c.wseq = NVMTL_WSEQ_BLIND; assert(run_finish_witness(&c, &f) == 0 && c.wseq == NVMTL_WSEQ_BLIND && g_verdict_calls == 1);
    c.wseq = 0;                assert(run_finish_witness(&c, &f) == 0 && c.wseq == 0 && g_verdict_calls == 1);
    c.wseq = NVMTL_WSEQ_LOST;  assert(run_finish_witness(&c, &f) == 0 && c.wseq == NVMTL_WSEQ_LOST && g_verdict_calls == 1);
    c.wseq = 64; g_mock_verdict = 0; assert(run_finish_witness(&c, &f) == 0 && c.wseq == NVMTL_WSEQ_BLIND && g_loss_calls == 0);

    reset(); c.wseq = 64; f.loss = 0; g_state = 0; g_mock_verdict = -1;
    assert(run_finish_witness(&c, &f) == -2 && g_loss_calls == 1 && f.loss == 1 && c.wseq == 64);
    assert(atomic_load(&g_keep_retired) == 0 && g_wit_lost == 0);

    for (int st = 0; st >= -1; st--) {
        reset(); c.wseq = 65; f.loss = 0; g_wit_state = st; g_mock_verdict = -1;
        assert(run_finish_witness(&c, &f) == -2 && g_loss_calls == 1 && f.loss == 1 && c.wseq == 65);
        assert(atomic_load(&g_keep_retired) == 0 && g_wit_lost == 0);
    }

    reset(); c.wseq = 70; f.loss = 0; g_mock_verdict = -1; g_mock_slot = 0;
    assert(run_finish_witness(&c, &f) == 0 && c.wseq == NVMTL_WSEQ_LOST && g_verdict_calls == 1 && g_last_wseq == 70);
    assert(atomic_load(&g_keep_retired) == 1 && g_wit_lost == 1 && g_loss_calls == 0 && f.loss == 0);
    assert(nvmtl_keep_verdict(c.wseq) < 0 && g_verdict_calls == 1);

    c.wseq = 71; g_mock_verdict = -1; g_mock_slot = 0;
    assert(run_finish_witness(&c, &f) == 0 && c.wseq == NVMTL_WSEQ_LOST && g_verdict_calls == 2 && g_last_wseq == 71);
    assert(atomic_load(&g_keep_retired) == 1 && g_wit_lost == 2 && g_loss_calls == 0 && f.loss == 0);
    assert(nvmtl_keep_verdict(c.wseq) < 0 && g_verdict_calls == 2);

    c.wseq = 72; g_mock_verdict = 1;
    assert(run_finish_witness(&c, &f) == 0 && c.wseq == 0 && g_verdict_calls == 3 && g_last_wseq == 72);
    assert(atomic_load(&g_keep_retired) == 1 && g_wit_lost == 2 && g_loss_calls == 0 && f.loss == 0);
    assert(nvmtl_keep_on() == 0 && nvmtl_keep_verdict(c.wseq) == 0 && g_verdict_calls == 3);

    c.wseq = 0;                assert(run_finish_witness(&c, &f) == 0 && c.wseq == 0 && nvmtl_keep_verdict(c.wseq) == 0);
    c.wseq = NVMTL_WSEQ_BLIND; assert(run_finish_witness(&c, &f) == 0 && c.wseq == NVMTL_WSEQ_BLIND && nvmtl_keep_verdict(c.wseq) == 0);
    c.wseq = NVMTL_WSEQ_LOST;  assert(run_finish_witness(&c, &f) == 0 && c.wseq == NVMTL_WSEQ_LOST && nvmtl_keep_verdict(c.wseq) < 0);
    assert(g_verdict_calls == 3 && g_loss_calls == 0 && f.loss == 0);

    puts("completion_witness_ok");
    return 0;
}
"""


def post_image(patch_text: str) -> str:
    out: list[str] = []
    for line in patch_text.splitlines():
        if line.startswith(("diff ", "index ", "--- ", "+++ ", "@@", "\\ ")) or line.startswith("-"):
            continue
        if line.startswith(("+", " ")):
            out.append(line[1:])
    return "\n".join(out) + "\n"


def extract_macro(text: str, name: str) -> str:
    m = re.search(rf"^#define\s+{re.escape(name)}\s+(\S+)", text, re.M)
    assert m, f"missing macro {name}"
    return m.group(1)


def main() -> None:
    post = post_image(PATCH.read_text(encoding="utf-8"))
    blind = extract_macro(post, "NVMTL_WSEQ_BLIND")
    lost = extract_macro(post, "NVMTL_WSEQ_LOST")
    assert blind != lost and blind != "0" and lost != "0"

    v_start = post.index("static int nvmtl_keep_verdict(uint32_t s)")
    v_v0 = post.index("const uint32_t v0 = nvmtl_wit_read(s);", v_start)
    verdict_prefix = post[v_start:v_v0]
    assert "if (!nvmtl_keep_on()" not in verdict_prefix
    assert (
        verdict_prefix.index("if (s == NVMTL_WSEQ_LOST) return -1;")
        < verdict_prefix.index("if (s == NVMTL_WSEQ_BLIND) return 0;")
        < verdict_prefix.index("if (s == 0) return nvmtl_keep_on();")
        < verdict_prefix.index("if (g_state != 1 || g_wit_state <= 0) return -1;")
    )
    k_start = post.index("static int nvmtl_keep_on(void)")
    k_body = post[k_start : post.index("}", k_start) + 1]
    assert "return nvmtl_wit_on() && !atomic_load_explicit(&g_keep_retired, memory_order_acquire);" in k_body
    assert "const uint32_t wseq = nvmtl_wit_on() ? nvmtl_wit_record(c) : 0;" in post
    assert re.search(
        r"do\s+s\s*=\s*__atomic_add_fetch\(&g_wit_seq,\s*1,\s*__ATOMIC_RELAXED\);\s*"
        r"while\s*\(\s*s\s*==\s*0\s*\|\|\s*s\s*==\s*NVMTL_WSEQ_LOST\s*\|\|\s*s\s*==\s*NVMTL_WSEQ_BLIND\s*\);",
        post,
    )
    assert re.search(
        r"if\s*\(\s*keep\s*>=\s*0\s*&&\s*!\(\s*keep\s*>\s*0\s*&&\s*nvmtl_keep_page_push\(page\)\)\)\s*\{[^}]*"
        r"nvmtl_vk_buffer_destroy\(&page->buffer\);\s*free\(page\);",
        post,
    )
    cb_end = post.index("c->cb = NULL; c->pool = NULL;")
    cb_block = post[post.rindex("if (c->cb && c->pool)", 0, cb_end) : cb_end]
    assert cb_block.index("if (keep >= 0") < cb_block.index("pvkFreeCommandBuffers")
    assert re.search(
        r"if\s*\(\s*keep\s*>=\s*0\s*&&\s*!\(\s*keep\s*>\s*0\s*&&\s*"
        r"nvmtl_keep_pool_push\(\(VkCommandPool\)c->pool,\s*cb\)\)\)\s*\{[^}]*"
        r"pvkFreeCommandBuffers\(g_dev, \(VkCommandPool\)c->pool, 1, &cb\);\s*pvkDestroyCommandPool\(g_dev, \(VkCommandPool\)c->pool, NULL\);",
        cb_block,
    )

    end = post.index("    c->timing.host_after_ns")
    branch = post[post.rindex("    if (c->wseq &&", 0, end) : end]
    assert "nvmtl_keep_verdict" in branch and "NVMTL_WSEQ_LOST" in branch

    src = (
        C_HARNESS.replace("__BLIND__", blind)
        .replace("__LOST__", lost)
        .replace("__VERDICT_PREFIX__", verdict_prefix)
        .replace("__BRANCH__", branch)
    )
    out = run_native("completion_witness", src, "c", ["-std=c11", "-Wall", "-Wextra", "-Werror"])
    assert out == "completion_witness_ok", out
    print("PASS: completion witness quarantine")


if __name__ == "__main__":
    main()
