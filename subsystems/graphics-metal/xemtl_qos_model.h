/* Offline model of the XeMTLDriver three-tier GPU QoS (subsystems/display-kms patches/slices/08).
 * The driver implementation lives in plugin/NVMTLQoS.{h,m}; this header is what tests/test_xemtl_qos.py
 * compiles, so classification and token-bucket behaviour can be verified without a Metal device. */
#ifndef FLMH_XEMTL_QOS_MODEL_H
#define FLMH_XEMTL_QOS_MODEL_H
#include <stdint.h>
#include <string.h>
#include <pthread.h>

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
#define FLMH_QOS_BACKGROUND_RATE_Q16_PER_S (60ull << 16)   /* 60 tokens/s in Q16 */

typedef struct { uint64_t tokens_q16; uint64_t last_ns; } flmh_qos_bucket;

/* One lock covers the shared bucket; the driver has the same lock around nvmtl_qos_bucket. */
static pthread_mutex_t flmh_qos_lock = PTHREAD_MUTEX_INITIALIZER;

static inline void flmh_qos_refill_locked(flmh_qos_bucket *b, uint64_t now_ns) {
    if (!b->last_ns) { b->tokens_q16 = FLMH_QOS_BACKGROUND_CAP_Q16; b->last_ns = now_ns; return; }
    uint64_t dt_ns = now_ns - b->last_ns;
    if (dt_ns) {
        uint64_t add = (dt_ns * FLMH_QOS_BACKGROUND_RATE_Q16_PER_S) / 1000000000ull;
        b->tokens_q16 = (b->tokens_q16 + add > FLMH_QOS_BACKGROUND_CAP_Q16)
                      ? FLMH_QOS_BACKGROUND_CAP_Q16 : b->tokens_q16 + add;
        b->last_ns = now_ns;
    }
}

static inline int flmh_qos_try_acquire_locked(flmh_qos_class c, flmh_qos_bucket *b, uint64_t now_ns) {
    if (c != FLMH_QOS_BACKGROUND) return 1;
    flmh_qos_refill_locked(b, now_ns);
    if (b->tokens_q16 >= (1ull << 16)) { b->tokens_q16 -= 1ull << 16; return 1; }
    return 0;
}

static inline int flmh_qos_try_acquire(flmh_qos_class c, flmh_qos_bucket *b, uint64_t now_ns) {
    pthread_mutex_lock(&flmh_qos_lock);
    int ok = flmh_qos_try_acquire_locked(c, b, now_ns);
    pthread_mutex_unlock(&flmh_qos_lock);
    return ok;
}

/* Nanoseconds until the next token; 0 when one is available now.  Used by the driver's blocking acquire. */
static inline uint64_t flmh_qos_wait_ns(flmh_qos_class c, flmh_qos_bucket *b, uint64_t now_ns) {
    if (c != FLMH_QOS_BACKGROUND) return 0;
    pthread_mutex_lock(&flmh_qos_lock);
    flmh_qos_refill_locked(b, now_ns);
    uint64_t wait = 0;
    if (b->tokens_q16 < (1ull << 16)) {
        uint64_t need = (1ull << 16) - b->tokens_q16;
        wait = (need * 1000000000ull + FLMH_QOS_BACKGROUND_RATE_Q16_PER_S - 1) / FLMH_QOS_BACKGROUND_RATE_Q16_PER_S;
    }
    pthread_mutex_unlock(&flmh_qos_lock);
    return wait;
}

/* Blocking acquire: background work waits for a real token instead of sleeping one tick and submitting anyway. */
static inline void flmh_qos_acquire(flmh_qos_class c, flmh_qos_bucket *b, uint64_t now_ns,
                                    void (*advance)(uint64_t *, void *), void *ctx) {
    if (c != FLMH_QOS_BACKGROUND) return;
    for (;;) {
        if (flmh_qos_try_acquire(c, b, now_ns)) return;
        uint64_t wait = flmh_qos_wait_ns(c, b, now_ns);
        if (wait < 1000000ull) wait = 1000000ull;
        if (advance) advance(&wait, ctx); else now_ns += wait;
    }
}
#endif
