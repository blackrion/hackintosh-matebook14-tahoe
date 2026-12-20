// Userspace CK replay. CPU numbers are thread-local slots. No real interrupt
// delivery, kernel calls, affinity changes or privileged instructions.
#include <assert.h>
#include <limits.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/param.h>
#include <sys/queue.h>
#define _KERNEL 1
#define SMP 1
#include <ck_epoch.h>
#undef _KERNEL

enum { RCU_TYPE_REGULAR, RCU_TYPE_SLEEPABLE, RCU_TYPE_MAX, NCPU = 4 };
#define TS_RCU_TYPE_MAX RCU_TYPE_MAX
#define CACHE_LINE_SIZE 64
#ifndef __aligned
#define __aligned(x) __attribute__((aligned(x)))
#endif
#define LINUX_KFREE_RCU_OFFSET_MAX 4096
#define CTASSERT(x) _Static_assert(x, #x)
#define MPASS assert
#define unlikely(x) (x)
#define SCHEDULER_STOPPED() false
#define kdb_active false
#define WITNESS_WARN(...) ((void)0)
#define DROP_GIANT() ((void)0)
#define PICKUP_GIANT() ((void)0)
#define SYSINIT(...)
#define CPU_FOREACH(i) for ((i) = 0; (i) < NCPU; ++(i))
#define DPCPU_DEFINE_STATIC(t, a) static struct { t a; } pcpu[NCPU]
#define DPCPU_ID_GET(i, f) pcpu[i].f
#define DPCPU_GET(f) DPCPU_ID_GET(cpu, f)
#define container_of(p,t,f) ((t *)((char *)(p) - offsetof(t,f)))
#define atomic_interrupt_fence() atomic_signal_fence(memory_order_seq_cst)
struct thread { unsigned td_pinned, crit; };
struct task_struct { int rcu_recurse[2]; unsigned rcu_section[2]; };
static _Thread_local struct thread test_thread;
static _Thread_local struct task_struct task;
static _Thread_local int cpu;
#define curthread (&test_thread)
#define current (&task)
#define critical_enter() (++test_thread.crit)
#define critical_exit() (assert(test_thread.crit), --test_thread.crit)
#define sched_pin xg_sched_pin
#define sched_unpin xg_sched_unpin

struct llist_node { struct llist_node *next; };
struct llist_head { struct llist_node *first; };
struct rcu_head { void *data[2]; };
struct srcu_struct { int unused; };
typedef void (*rcu_callback_t)(struct rcu_head *);
struct task { void (*run)(void *, int); void *arg; int pending; };
#define TASK_INIT(t, p, f, a) (*(t) = (struct task){f,a,0})
#define init_llist_head(h) ((h)->first = NULL)
#define llist_add(n,h) ((n)->next = (h)->first, (h)->first = (n))
#define llist_del_all(h) __atomic_exchange_n(&(h)->first,NULL,__ATOMIC_RELAXED)
#define llist_for_each_safe(n,tmp,head) for ((n)=(head); (n) && ((tmp)=(n)->next,1); (n)=(tmp))
#define kfree(p) abort()
#define taskqueue_enqueue(q,t) (++(t)->pending)
#define taskqueue_drain(q,t) drain(t)
static void drain(struct task *t) {
    while (t->pending) {
        int count = t->pending;
        t->pending = 0;
        t->run(t->arg, count);
    }
}
static void checkpoint(void);
#define ck_pr_stall() do { (ck_pr_stall)(); checkpoint(); } while (0)
void linux_synchronize_rcu(unsigned);
#include "production.inc"

static struct rcu_head jobs[3];
static struct srcu_struct srcu;
static atomic_uint called;
static unsigned kind;
static atomic_uint waiting;
static _Thread_local bool waiting_once;
static void checkpoint(void) {
    // A reader remains parked until BOTH writers reach a CK wait with no
    // thread lock or critical section. No timeout frees it in the driver.
    assert(!test_thread.crit && !test_thread.td_pinned && cpu > 0);
    if (!waiting_once) {
        waiting_once = true;
        atomic_fetch_add(&waiting, 1);
    }
}
static void reclaim(struct rcu_head *job) {
    assert(job == &jobs[called] && !pcpu[0].linux_epoch_record[kind].epoch_record.active);
    if (++called == 1)
        linux_call_rcu(kind, &jobs[2], reclaim);
}
static void *synchronize(void *arg) {
    cpu = (int)(uintptr_t)arg;
    if (cpu == 1) linux_rcu_barrier(kind);
    else if (kind == RCU_TYPE_SLEEPABLE) synchronize_srcu(&srcu);
    else linux_synchronize_rcu(kind);
    assert(waiting_once && !test_thread.td_pinned && !test_thread.crit);
    return NULL;
}
static void run(unsigned type, unsigned initial) {
    kind = type;
    called = 0;
    atomic_store(&waiting, 0);
    linux_epoch[kind].epoch = initial;
    if (kind == RCU_TYPE_SLEEPABLE) srcu_read_lock(&srcu);
    else linux_rcu_read_lock(kind);
    linux_rcu_read_lock(kind);
    assert(test_thread.td_pinned == 1 && test_thread.crit == 1);
    // The other RCU domain remains independent and must preserve outer pins.
    linux_synchronize_rcu(1 - kind);
    assert(test_thread.td_pinned == 1 && test_thread.crit == 1);
    linux_call_rcu(kind, &jobs[0], reclaim);
    linux_call_rcu(kind, &jobs[1], reclaim);
    pthread_t cleaner, writer;
    assert(!pthread_create(&cleaner, NULL, synchronize, (void *)1));
    assert(!pthread_create(&writer, NULL, synchronize, (void *)2));
    while (atomic_load(&waiting) != 2) (ck_pr_stall)();
    linux_rcu_read_unlock(kind);
    assert(test_thread.td_pinned == 1 && test_thread.crit == 1 && !called);
    if (kind == RCU_TYPE_SLEEPABLE) srcu_read_unlock(&srcu, 0);
    else linux_rcu_read_unlock(kind);
    assert(!pthread_join(cleaner, NULL) && !pthread_join(writer, NULL));
    assert(called == 3 && !test_thread.crit && !test_thread.td_pinned);
    assert(!linux_epoch_head[kind].cb_head.first && !linux_epoch_head[kind].task.pending);
}
int main(void) {
    linux_rcu_runtime_init(NULL);
    for (unsigned type = 0; type < RCU_TYPE_MAX; ++type)
        for (unsigned i = 0; i < 64; ++i) run(type, i % 2 ? UINT_MAX : 1);
    puts("PASS 128 RCU/SRCU nested waits, 2 writers each, 384 ordered callbacks including requeue");
}
