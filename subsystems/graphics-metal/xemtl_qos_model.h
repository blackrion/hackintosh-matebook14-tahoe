/* Offline model of the XeMTLDriver three-tier GPU QoS (subsystems/display-kms patches/slices/08).
 * The driver implementation lives in plugin/NVMTLQoS.{h,m}; this header is what tests/test_xemtl_qos.py
 * compiles, so classification and token-bucket behaviour can be verified without a Metal device. */
#ifndef FLMH_XEMTL_QOS_MODEL_H
#define FLMH_XEMTL_QOS_MODEL_H
#include <stdint.h>
#include <string.h>

typedef enum { FLMH_QOS_WS = 0, FLMH_QOS_FOREGROUND = 1, FLMH_QOS_BACKGROUND = 2 } flmh_qos_class;

static const char *const flmh_qos_background_names[] = {
    "mediaanalysisd", "photoanalysisd", "photolibraryd", "mds", "mds_stores", "mdworker", "mdworker_shared",
    "backupd", "backupd-helper", "Spotlight", "cloudd", "bird", "fileproviderd", 0
};

static inline flmh_qos_class flmh_qos_classify(const char *name, int frontmost) {
    (void)frontmost;
    if (name && !strcmp(name, "WindowServer")) return FLMH_QOS_WS;
    if (name) for (int i = 0; flmh_qos_background_names[i]; i++)
        if (!strcmp(name, flmh_qos_background_names[i])) return FLMH_QOS_BACKGROUND;
    return FLMH_QOS_FOREGROUND;
}

static inline int flmh_qos_global_priority(flmh_qos_class c) {
    return c == FLMH_QOS_WS ? 2 : c == FLMH_QOS_FOREGROUND ? 1 : 0;   /* HIGH / MEDIUM / LOW */
}

static inline float flmh_qos_queue_priority(flmh_qos_class c) {
    return c == FLMH_QOS_WS ? 1.0f : c == FLMH_QOS_FOREGROUND ? 0.75f : 0.25f;
}

#define FLMH_QOS_BACKGROUND_CAP_Q16  (4ull << 16)
#define FLMH_QOS_BACKGROUND_RATE_Q16 ((60ull << 16) / 1000ull)   /* tokens per millisecond */

typedef struct { uint64_t tokens_q16; uint64_t last_ns; } flmh_qos_bucket;

static inline int flmh_qos_allow(flmh_qos_class c, flmh_qos_bucket *b, uint64_t now_ns) {
    if (c != FLMH_QOS_BACKGROUND) return 1;
    if (!b->last_ns) { b->tokens_q16 = FLMH_QOS_BACKGROUND_CAP_Q16; b->last_ns = now_ns; }
    uint64_t dt_ms = (now_ns - b->last_ns) / 1000000ull;
    if (dt_ms) {
        uint64_t add = dt_ms * FLMH_QOS_BACKGROUND_RATE_Q16;
        b->tokens_q16 = (b->tokens_q16 + add > FLMH_QOS_BACKGROUND_CAP_Q16)
                      ? FLMH_QOS_BACKGROUND_CAP_Q16 : b->tokens_q16 + add;
        b->last_ns += dt_ms * 1000000ull;
    }
    if (b->tokens_q16 >= (1ull << 16)) { b->tokens_q16 -= 1ull << 16; return 1; }
    return 0;
}
#endif
