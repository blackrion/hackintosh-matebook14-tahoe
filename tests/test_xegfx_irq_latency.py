#!/usr/bin/env python3
"""Compile the pinned C and C++ shim together. Substitute only XNU/FreeBSD
services and drive real publish, wait, wake, snapshot and sysctl paths."""
import os
from pathlib import Path
import subprocess
import tempfile

from test_resource_contract import replay, source


C = r"""
#include <assert.h>
#include <errno.h>
#include <pthread.h>
#include <sched.h>
#include <stdatomic.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/queue.h>
#include <sys/types.h>
#include "xg_irq.h"

#define XG_MAXCPU 256
#define XG_IRQOFF_CPUS 64
#define XG_THREAD_UNINT 0
#define XG_THREAD_AWAKENED 0
#define panic(...) abort()
#define PUSER 50
#define atomic_fetchadd_int(p,n) __atomic_fetch_add(p,n,__ATOMIC_RELAXED)
#define atomic_store_rel_ptr(p,x) __atomic_store_n(p,x,__ATOMIC_RELEASE)
typedef int lwpid_t;
typedef int xg_lck_grp_t, xg_lck_spin_t;
typedef pthread_t xg_thread_t;
struct thread {
    struct proc *td_proc;
    void *td_lock, *td_ucred;
    int td_tid, td_priority, td_pflags;
    char td_name[32];
    LIST_ENTRY(thread) td_hash;
    TAILQ_ENTRY(thread) td_plist;
    pthread_t handle;
};
#define atomic_load_acq_int(p) __atomic_load_n(p,__ATOMIC_ACQUIRE)
#define atomic_store_rel_int(p,x) __atomic_store_n(p,x,__ATOMIC_RELEASE)
enum { LO_INITIALIZED=1, MTX_SPIN=2, MTX_RECURSE=4, MTX_DEF=8, MTX_DUPOK=16,
       SV_LP64=1, PRS_NORMAL=1 };
struct sysentvec { const char *sv_name; int sv_flags; };
struct mtx { struct { int lo_flags; } lock_object; };
static int mutexes, groups, identified;
static void mtx_init(struct mtx *m,const char *name,void *type,int opts) {
    assert(!m->lock_object.lo_flags);
    m->lock_object.lo_flags=LO_INITIALIZED;
    mutexes++;
}
static int group;
static int *lck_grp_alloc_init(const char *name,void *attr) {
    assert(++groups==1);
    return &group;
}
static void xg_sched_identify(void) { assert(++identified==1); }
static LIST_HEAD(,proc) allproc;
static struct proc {
    LIST_ENTRY(proc) p_list;
    struct mtx p_mtx,p_slock,p_statmtx,p_itimmtx,p_profmtx;
    struct sysentvec *p_sysent;
    char p_comm[32];
    int p_state;
    TAILQ_HEAD(, thread) p_threads;
    int p_numthreads, p_pid;
} proc0;
static struct mtx xg_thread_lock_mtx;
static int xg_cred0, mp_ncpus, mp_maxid, real_ncpus=8;
static unsigned long long xg_boot_abs;
#define CPU_ZERO(set) ((void)0)
#define CPU_SET(i,set) ((void)0)
static _Thread_local void *key;
static _Thread_local int cpu;
static _Thread_local unsigned long long now;
static _Thread_local unsigned probes;
static atomic_int allocated, freed, ready;
static _Thread_local int synchronize;
static void *current_thread(void) { return key; }
static int cpu_number(void) { return cpu; }
unsigned long long mach_absolute_time(void) { return now; }
static void absolutetime_to_nanoseconds(unsigned long long t, unsigned long long *ns) { *ns = t * 2; }
static void *IOMallocZero(size_t n) {
    allocated++;
    if (synchronize) {
        synchronize = 0;
        ready++;
        while (ready != 8) sched_yield();
    }
    return calloc(1,n);
}
static void IOFree(void *p, size_t n) { freed++; free(p); }
static int *lck_spin_alloc_init(int *grp, void *attr) { assert(grp==&group); return calloc(1,sizeof(int)); }
static void lck_spin_free(int *lock, int *grp) { free(lock); }
void lifecycle(void);
void pause_registration(void);
void await_registration(void);
void release_registration(void);
void xg_sched_td_register(struct thread *);
int ml_set_interrupts_enabled(int);
int enabled(void);
int polls(void);
void log_test(void);
struct xg_irqoff { unsigned long long t0; uintptr_t pc; int what; void *td,*lock; };
#define curthread xg_curthread()
#define PROC_LOCK(p) ((void)0)
#define PROC_UNLOCK(p) ((void)0)
"""

WAIT = r"""
/* assert_wait registers under the production lock. A wake between unlock
 * and thread_block must be remembered even when the waiter isn't asleep. */
static pthread_mutex_t mu = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t cv = PTHREAD_COND_INITIALIZER;
static void *events[64];
static atomic_int wakes, blocks;
static void assert_wait(void *ev, int flags) {
    assert(!enabled() && ev);
    pthread_mutex_lock(&mu);
    assert(!events[cpu]);
    events[cpu] = ev;
    pthread_mutex_unlock(&mu);
}
static void thread_block(void *unused) {
    assert(enabled());
    blocks++;
    sched_yield();
    pthread_mutex_lock(&mu);
    while (events[cpu]) pthread_cond_wait(&cv,&mu);
    pthread_mutex_unlock(&mu);
}
static void thread_wakeup_prim(void *ev, int one, int result) {
    assert(!enabled() && !one);
    pthread_mutex_lock(&mu);
    for (int i=0;i<64;i++) if (events[i]==ev) { events[i]=NULL; wakes++; }
    pthread_cond_broadcast(&cv);
    pthread_mutex_unlock(&mu);
}
struct launch { void (*fn)(void *,int); void *arg; };
static pthread_t worker;
static void *entry(void *arg) {
    struct launch job=*(struct launch *)arg;
    free(arg);
    cpu=15;
    key=(void *)0x2100;
    job.fn(job.arg,0);
    return NULL;
}
static int fail_start;
static int kernel_thread_start(void (*fn)(void *,int),void *arg,pthread_t *out) {
    if (fail_start) return 1;
    struct launch *job=malloc(sizeof(*job));
    *job=(struct launch){fn,arg};
    int rc=pthread_create(out,NULL,entry,job);
    worker=*out;
    return rc;
}
static void thread_terminate(void *unused) { assert(enabled()); pthread_exit(NULL); }
static void kthread_exit(void) { xg_sched_td_unregister_locked(curthread); thread_terminate(NULL); }
#define thread_deallocate(th) ((void)0)
#define thread_set_thread_name(th,name) ((void)0)
#define malloc(n,kind,flags) calloc(1,n)
#define free(p,kind) free(p)
#define TDP_KTHREAD 1
#define RFSTOPPED 1
#define SRQ_HOLDTD 1
#define XG_TD_XTHREAD(td) ((td)->handle)
#define mtx_owned(l) 0
#define thread_unlock(td) abort()
#define TASK_ENQUEUED 1
#define TASK_NOENQUEUE 2
struct gtask {
    STAILQ_ENTRY(gtask) ta_link;
    unsigned short ta_flags;
    void (*ta_func)(void *);
    void *ta_context;
};
"""

STRESS = r"""
#undef malloc
#undef free
static struct thread *ids[4096];
static int *copies[8], tmpl=27;
static void *shadow_race(void *arg) {
    int id=(int)(uintptr_t)arg;
    cpu=id+1;
    key=(void *)0x2100;
    synchronize=1;
    ids[id]=xg_curthread();
    assert(ids[id]->td_priority==PUSER && XG_TD_CRIT(ids[id]));
    copies[id]=xg_dpcpu_block(&tmpl,sizeof(tmpl));
    for(int i=0;i<3000;i++) {
        xg_sched_td_register(ids[id]);
        assert(xg_curthread_lookup()==ids[id]);
    }
    return NULL;
}
static void *fill(void *arg) {
    int id=(int)(uintptr_t)arg;
    cpu=id+1;
    for(int i=16+id;i<XG_TD_SLOTS;i+=8) {
        key=(void *)(uintptr_t)(0x10000ULL*(i+1));
        ids[i]=xg_curthread();
        for(int j=0;j<4;j++) {
            xg_sched_td_unregister_locked(ids[i]);
            assert(xg_curthread()==ids[i]);
            xg_sched_td_register(ids[i]);
        }
    }
    return NULL;
}
static void parallel(void *(*fn)(void *)) {
    pthread_t threads[8];
    for(uintptr_t i=0;i<8;i++) assert(!pthread_create(&threads[i],0,fn,(void *)i));
    for(int i=0;i<8;i++) assert(!pthread_join(threads[i],NULL));
}
static pthread_t registering[8];
static int task_starts;
static void xg_task_init(void) {
    assert(++task_starts==1 && !allocated);
    pause_registration();
    for(uintptr_t i=0;i<8;i++)
        assert(!pthread_create(&registering[i],NULL,shadow_race,(void *)i));
    await_registration();
}
static void xg_misc_init(void) {}
static void xg_vm_init(void) {}
static void xg_pci_init(void) { abort(); }
static void xg_dma_init(void) { abort(); }
static void xg_newbus_dump(void) { abort(); }
static void xg_run_set(const char *name,int reverse) { abort(); }

void verify_locks(void) {
    static void *reg, *start;
    if (!reg) {
        reg=xg_sched_reg_lock.native;
        start=xg_sched_start_lock.native;
        assert(reg && start && reg!=start && xg_lck_grp==&group);
    }
    assert(xg_sched_prepare() && xg_lock_group_prepare());
    xg_sched_init();
    assert(reg==xg_sched_reg_lock.native && start==xg_sched_start_lock.native);
    assert(groups==1 && identified==1 && xg_lck_grp==&group);
    assert(mutexes==6 && LIST_FIRST(&allproc)==&proc0 && !LIST_NEXT(&proc0,p_list));
}
static void shadows(void) {
    assert(!xg_curthread_lookup() && !allocated);
    lifecycle();
    assert(task_starts==1);
    release_registration();
    for(int i=0;i<8;i++) assert(!pthread_join(registering[i],NULL));
    for(int i=0;i<8;i++) assert(ids[i]==ids[0] && copies[i]==copies[0]);
    assert(copies[0][XG_MAXCPU-1]==tmpl && allocated-freed==3);
    assert(proc0.p_numthreads==1 && xg_td_count==1);
    key=(void *)0x2100;
    struct thread *t=ids[0];
    assert(tdfind(t->td_tid,0)==t && !tdfind(t->td_tid,1));
    xg_sched_td_unregister_locked(t);
    assert(!proc0.p_numthreads && !t->td_hash.le_prev && xg_curthread()==t);
    xg_sched_td_register(t);
    /* Force fourteen shared prefixes, then a distinct final nibble. */
    uint64_t inv=1;
    for(int i=0;i<6;i++) inv*=2-0x9e3779b97f4a7c15ULL*inv;
    for(int i=1;i<=15;i++) {
        key=(void *)(inv*(0xa000000000000000ULL+i));
        ids[i]=xg_curthread();
        probes=0;
        assert(xg_curthread_lookup()==ids[i] && probes<=15);
    }
    assert(probes==15);
    parallel(fill);
    int n=0;
    TAILQ_FOREACH(t,&proc0.p_threads,td_plist) n++;
    assert(n==4096 && xg_td_count==4096 && proc0.p_numthreads==4096);
    int old=allocated;
    ml_set_interrupts_enabled(0);
    for(int i=16;i<4096;i++) {
        key=(void *)(uintptr_t)(0x10000ULL*(i+1));
        probes=0;
        assert(xg_curthread_lookup()==ids[i] && probes<=15 && !enabled());
    }
    key=(void *)0x123;
    assert(!xg_curthread_lookup() && old==allocated && !enabled());
    ml_set_interrupts_enabled(1);
    puts("PASS 4096 shadows, 15-probe worst case, same-key CAS, TID removal/reuse and DPCPU");
}

static atomic_int started, hold, entered;
static void callback(void *arg) {
    assert(enabled());
    (*(atomic_int *)arg)++;
}
static void gate(void *arg) {
    assert(enabled());
    entered=1;
    while(hold) sched_yield();
}
static struct gtaskqueue *queue;
static struct gtask jobs[8];
static atomic_int done[8];
static void *producer(void *arg) {
    int id=(int)(uintptr_t)arg;
    cpu=id+1;
    struct gtask *t=&jobs[id];
    t->ta_func=callback;
    t->ta_context=&done[id];
    for(int i=0;i<500;i++) {
        if (id&1) ml_set_interrupts_enabled(0);
        assert(!grouptaskqueue_enqueue(queue,t));
        assert(enabled()==!(id&1));
        ml_set_interrupts_enabled(1);
        xg_sched_gtq_drain(queue,t);
        assert(done[id]==i+1);
    }
    return NULL;
}
static void *contender(void *arg) {
    cpu=1;
    struct xg_irq_state s=xg_irq_enter(&xg_sched_reg_lock);
    assert(!enabled());
    xg_irq_leave(&xg_sched_reg_lock,s);
    assert(enabled());
    return NULL;
}
static void scheduler(void) {
    pthread_t waiter;
    int base=polls();
    struct xg_irq_state s=xg_irq_enter(&xg_sched_reg_lock);
    assert(!pthread_create(&waiter,NULL,contender,NULL));
    while(polls()==base) sched_yield();
    xg_irq_leave(&xg_sched_reg_lock,s);
    pthread_join(waiter,NULL);
    struct thread *td=NULL;
    fail_start=1;
    assert(kthread_add(callback,&started,NULL,&td,0,0,"fail")==ENOMEM);
    assert(!xg_sched_gtq_create("fail"));
    fail_start=0;
    for(int i=0;i<40;i++) {
        assert(!kthread_add(callback,&started,NULL,&td,i%2,0,"worker"));
        if (i%2) {
            assert(started==i);
            ml_set_interrupts_enabled(0);
            sched_add(td,SRQ_HOLDTD);
            assert(!enabled());
            ml_set_interrupts_enabled(1);
        }
        pthread_join(worker,NULL);
        assert(started==i+1 && !((struct xg_shadow *)td)->start);
    }
    queue=xg_sched_gtq_create("irq");
    struct gtask active={.ta_func=gate}, queued={.ta_func=callback,.ta_context=&started};
    hold=1;
    assert(queue && !grouptaskqueue_enqueue(queue,&active));
    while(!entered) sched_yield();
    assert(xg_sched_gtq_cancel(queue,&active)==EBUSY);
    assert(!grouptaskqueue_enqueue(queue,&queued) && !grouptaskqueue_enqueue(queue,&queued));
    assert(!xg_sched_gtq_cancel(queue,&queued));
    queued.ta_flags=TASK_NOENQUEUE;
    assert(grouptaskqueue_enqueue(queue,&queued)==EAGAIN);
    hold=0;
    xg_sched_gtq_drain_all(queue);
    parallel(producer);
    xg_sched_gtq_free(queue);
    pthread_join(worker,NULL);
    assert(started==40 && blocks && blocks==wakes);
    puts("PASS IF-on contention, inherited IF-off, 40 starts, 4000 wake/drains, cancel and shutdown");
}

static void *sample(void *arg) {
    cpu=(int)(uintptr_t)arg+1;
    ml_set_interrupts_enabled(0);
    unsigned long long seen=0;
    for(int i=0;i<10000;i++) {
        unsigned long long t=now;
        now+=500*(cpu+i)+499;
        xg_irq_sample(t);
        unsigned long long v=xg_irq_max_us();
        assert(v>=seen && v>=cpu+i && v<=10007);
        seen=v;
    }
    ml_set_interrupts_enabled(1);
    return NULL;
}
int main(void) {
    shadows();
    scheduler();
    assert(xg_irq_max_us()==0);
    struct xg_irq_state s=xg_irq_enter(&xg_sched_reg_lock);
    now+=3999;
    xg_irq_leave(&xg_sched_reg_lock,s);
    assert(xg_irq_max_us()==7);
    ml_set_interrupts_enabled(0);
    xg_irqoff_mark(2,NULL);
    now+=1000;
    xg_irqoff_mark(1,NULL);
    now+=2000;
    xg_irqoff_clear();
    assert(xg_irqoff[0].t0==3999);
    now+=2000;
    xg_irqoff_clear();
    assert(!xg_irqoff[0].t0 && xg_irq_max_us()==10);
    ml_set_interrupts_enabled(1);
    parallel(sample);
    assert(xg_irq_max_us()==10007);
    puts("PASS nested marks, non-unit clock, 80000 concurrent samples/reads, max 10007 us");
    log_test();
    xg_irq_destroy(&xg_sched_start_lock);
    xg_irq_destroy(&xg_sched_reg_lock);
    return 0;
}
"""

CPP = r"""
#include <algorithm>
#include <atomic>
#include <cassert>
#include <cstdarg>
#include <cstdint>
#include <cstring>
#include <cstdio>
#include <mutex>
#include <thread>
#include <vector>
#include "xg_irq.h"
#define MIN(a,b) ((a)<(b)?(a):(b))
using IOSimpleLock=std::mutex;
static thread_local int irq=1;
static thread_local size_t bytes, sections;
static thread_local bool pause_reader;
static std::atomic<int> paused, spins;
extern "C" unsigned long long mach_absolute_time();
extern "C" int enabled() { return irq; }
extern "C" int polls() { return spins; }
extern "C" int ml_set_interrupts_enabled(int v) {
    int prev=irq;
    irq=v;
    if(v && !prev) {
        // Two ring spans of <=511 each, plus at most 600 breadcrumb bytes.
        assert(bytes<=1622);
        if (bytes) sections++;
        if (bytes && pause_reader) {
            pause_reader=false;
            paused=1;
            while(paused==1) std::this_thread::yield();
        }
        bytes=0;
    }
    return prev;
}
static IOSimpleLock *IOSimpleLockAlloc() { return new IOSimpleLock; }
static void IOSimpleLockFree(IOSimpleLock *l) { delete l; }
// Freeze the first registering worker *inside* the native lock across retries.
static std::atomic<int> registration;
static thread_local IOSimpleLock *owned;
extern "C" void pause_registration() { registration=1; }
extern "C" void await_registration() {
    while(registration!=2) std::this_thread::yield();
}
extern "C" void release_registration() { registration=0; }
static void IOSimpleLockLock(IOSimpleLock *l) {
    assert(!irq && l && !owned);
    l->lock();
    owned=l;
    int armed=1;
    if(registration.compare_exchange_strong(armed,2))
        while(registration==2) std::this_thread::yield();
}
static void IOSimpleLockUnlock(IOSimpleLock *l) {
    assert(!irq && l && owned==l);
    owned=nullptr;
    l->unlock();
}
static void poll_enabled() { assert(irq); ++spins; std::this_thread::yield(); }
#define __builtin_ia32_pause poll_enabled
static void *measured(void *p,const void *q,size_t n) {
    if (!irq) bytes+=n;
    return std::memcpy(p,q,n);
}
static void *moved(void *p,const void *q,size_t n) {
    if (!irq) bytes+=n;
    return std::memmove(p,q,n);
}
static int xg_fmt(char *p,size_t len,const char *fmt,va_list *ap) {
    assert(irq);
    return vsnprintf(p,len,fmt,*ap);
}
#define memcpy measured
#define memmove moved
#define printf(fmt,str) ((int)strlen(str))
static std::mutex reader;
static auto *gSnapLock=&reader;
#define IOLockLock(l) (l)->lock()
#define IOLockUnlock(l) (l)->unlock()
struct sysctl_oid {};
struct sysctl_req { std::vector<char> out; int *newptr=nullptr; };
static int output(sysctl_req *r,const void *p,size_t n) {
    assert(irq);
    const char *s=static_cast<const char *>(p);
    r->out.assign(s,s+n);
    return 0;
}
#define SYSCTL_OUT output
"""

BOOT = r"""
extern "C" int xg_sched_prepare();
extern "C" void verify_locks();
extern "C" void xg_start_stage(int);
static std::mutex stage;
static auto *gStageLock=&stage;
static int gResult[8], checks, queries;
struct Resident { void setProperty(const char *,unsigned long long,int) {} };
static Resident *gResident;
static int sysctl_handle_int(void *,int *v,int,sysctl_req *r) {
    if(r->newptr) *v=*r->newptr;
    return 0;
}
#undef USER_ADDR_NULL
#define USER_ADDR_NULL nullptr
static bool xg_sleep_gate_closed() { return false; }
static int xg_i915_gt_act_mhz() { queries++; return 900; }
static int xg_i915_gt_min_mhz(int) { queries++; return 300; }
static int xg_i915_gt_text(char *,int) { abort(); }
static int xg_dyn_psr_get() { abort(); }
static int xg_dyn_psr_set(int) { abort(); }
static int xg_i915_pm_diag_text(char *,int) { abort(); }
static void *IOMalloc(size_t) { abort(); }
static void IOFree(void *,size_t) { abort(); }
static int xg_vm_vmap_selftest() { return ++checks<=64 ? -1 : 0; }
"""

RETRY = r"""
static int xg_run_stage(int s) { assert(s==1); return xg_stage_one(); }
static int frequency() {
    sysctl_req r;
    assert(!xegfx_gt_act_sysctl(nullptr,nullptr,0,&r) && r.out.size()==sizeof(int));
    int v;
    memcpy(&v,r.out.data(),sizeof(v));
    return v;
}
static void early_queries() {
    assert(frequency()==0);
    int value=500;
    sysctl_req r;
    r.newptr=&value;
    for(auto handler : {xegfx_gt_sysctl,xegfx_gt_min_sysctl,xegfx_pm_diag_sysctl,xegfx_dyn_psr_sysctl})
        assert(handler(nullptr,nullptr,0,&r)==ENXIO);
    assert(!queries);
}
static int *gOids[]={nullptr};
static void sysctl_register_oid(int *) {
    early_queries();
    verify_locks();
}
#define KERN_FAILURE 1
static int publish() {
"""

LIFECYCLE = r"""
    return 0;
}
extern "C" void lifecycle() {
    assert(!publish());
    int target=1;
    sysctl_req r;
    r.newptr=&target;
    for(int i=1;i<=65;i++) {
        assert(!xegfx_stage_sysctl(nullptr,nullptr,0,&r));
        assert(checks==i && gShimStarted && gStage==(i==65));
        assert(gResult[1]==(i==65 ? 1 : -12));
        verify_locks();
        early_queries();
    }
    gStage=3;
    early_queries();
    gStage=4;
    assert(frequency()==900 && queries==1);
    puts("PASS early sysctls, 64 failed vmap checks and successful retry with registry lock held");
}
"""

LOG = r"""
#undef memcpy
#undef memmove
#undef printf
static std::vector<char> stream(4*sizeof(gLog)+71);
static void append(size_t start,size_t end) {
    while(start<end) {
        size_t len=std::min<size_t>(end-start,511);
        assert(xg_printf("%.*s",(int)len,stream.data()+start)==(int)len);
        start+=len;
    }
}
static void snapshot(size_t end) {
    sysctl_req r;
    assert(!xegfx_log_sysctl(nullptr,nullptr,0,&r));
    assert(r.out.size()==std::min(end,sizeof(gLog)));
    assert(std::equal(r.out.begin(),r.out.end(),stream.begin()+end-r.out.size()));
}
extern "C" void log_test() {
    sysctl_req r;
    assert(!xegfx_irq_max_us_sysctl(nullptr,nullptr,0,&r));
    uint64_t us;
    assert(r.out.size()==sizeof(us));
    memcpy(&us,r.out.data(),sizeof(us));
    assert(us==10007 && xg_irq_max_us()==us);
    assert(xg_irq_init(&gLogLock));
    uint32_t seed=42;
    for(auto &c:stream) { seed=seed*1664525+1013904223; c='!'+(seed>>24)%90; }
    snapshot(0);
    append(0,19);
    snapshot(19);
    size_t end=sizeof(gLog)+13;
    append(19,end);
    sections=0;
    snapshot(end);
    assert(sections==512);
    std::thread slow([&]{pause_reader=true; snapshot(end);});
    while(!paused) std::this_thread::yield();
    append(end,stream.size());
    std::thread next([]{snapshot(stream.size());});
    paused=2;
    slow.join();
    next.join();
    snapshot(stream.size());
    // Four concurrent producers. No partial record or duplicate may survive.
    std::thread writers[4];
    for(int i=0;i<4;i++) writers[i]=std::thread([i] {
        for(int j=0;j<1024;j++) assert(xg_printf("%064d",1024*i+j)==64);
    });
    for(auto &w:writers) w.join();
    assert(!xegfx_log_sysctl(nullptr,nullptr,0,&r) && r.out.size()==sizeof(gLog));
    bool seen[4096]={};
    for(size_t i=0;i<r.out.size();i+=64) {
        char line[65]={};
        memcpy(line,r.out.data()+i,64);
        int v=atoi(line);
        assert(v>=0 && v<4096 && !seen[v]);
        seen[v]=true;
        char expected[65];
        snprintf(expected,sizeof(expected),"%064d",v);
        assert(!memcmp(line,expected,64));
    }
    xg_irq_destroy(&gLogLock);
    puts("PASS 256 KiB, 512 sections, paused reader overtaken by 3 wraps, 4096 intact concurrent writes");
}
"""


def main():
    if not os.environ.get('FLMH_CANARY_PINS'):
        print('SKIP XeGfx IRQ latency (set FLMH_CANARY_PINS for offline replay)')
        return
    with tempfile.TemporaryDirectory(prefix='xegfx-irq-') as tmp:
        dest = Path(tmp)
        os.environ.update(GIT_ALLOW_PROTOCOL='file', GIT_NO_LAZY_FETCH='1',
                          CLANG_MODULE_CACHE_PATH=str(dest / 'modules'))
        replay(dest)
        shim = dest / 'core/gpu/xegfx/shim'
        k = source(shim / 'src/fbsd/xg_kern.c')
        s = source(shim / 'src/fbsd/xg_sched.c')
        x = source(shim / 'src/xnu/xg_kext.cpp')
        init = source(shim / 'src/fbsd/xg_init.c')
        h = source(shim / 'include/xg_sched_xnu.h')
        oid = x('SYSCTL_PROC(_debug, OID_AUTO, xegfx_irq_max_us,', ');')
        if 'CTLFLAG_RD' not in oid or 'CTLFLAG_RW' in oid:
            raise RuntimeError('IRQ telemetry must remain read-only')
        x('&sysctl__debug_xegfx_irq_max_us,')
        code = (C + h('struct xg_shadow {', 'int xg_sched_prepare') +
                k('static struct __attribute__((aligned(64))) xg_peak', 'static struct xg_shadow *\nxg_td_find') +
                '#define __atomic_load_n(p,o) (probes++,__atomic_load_n(p,o))\n' +
                k('static struct xg_shadow *\nxg_td_find', '/* critical sections:') +
                '#undef __atomic_load_n\n' +
                k('struct xg_irqoff xg_irqoff[', '/* §37.15: an MMIO') +
                k('void\nxg_irqoff_clear', 'void\nspinlock_enter') +
                k('int\nxg_lock_group_prepare', '/* the shim') +
                k('void\nxg_kern_init', '\n}\n') + '}\n' +
                s('#define XG_TID_BUCKETS', 'static void\nxg_sched_sysinit') +
                s('static u_int\nxg_sched_tid_bucket', '/* ---- signals') + WAIT +
                s('struct xg_sched_start {', 'void\nkthread_exit(') +
                s('struct gtaskqueue {', '/* ---- kernel FPU') + STRESS +
                init('void\nxg_start_stage(', 'void\nxg_start('))
        publish = x('\tif (!xg_sched_prepare())', 'IOService::publishResource("XeGfxArm")')
        assert 'sysctl_register_oid(o)' in publish
        assert 'rc = xg_stage_one();' in x('static int\nxg_run_stage(', 'static int\nxegfx_stage_sysctl')
        handlers = ''.join(x('static int\nxegfx_' + name + '_sysctl(', 'SYSCTL_PROC')
                           for name in ('gt', 'gt_act', 'gt_min', 'pm_diag', 'dyn_psr'))
        cpp = (CPP + x('static char gLast[', 'static char gAccel[') +
               x('int\nxg_irq_init(', 'static IOLock *gSnapLock;') +
               x('static int\nxegfx_irq_max_us_sysctl', 'SYSCTL_PROC') +
               x('extern "C" int\nxg_vprintf', 'extern "C" void\nxg_unimpl') + LOG +
               BOOT + x('static _Atomic(int) gStage;') +
               x('static _Atomic(int) gShimStarted;', 'static int\nxg_run_stage(') +
               handlers + 'static int xg_run_stage(int);\n' +
               x('static int\nxegfx_stage_sysctl(', 'static int\nxegfx_results_sysctl') +
               RETRY + publish + LIFECYCLE)
        flags = ['-O2', '-pthread', '-fsanitize=address,undefined', '-fno-sanitize-recover=all',
                 '-iquote', str(shim / 'include')]
        for compiler, std, suffix, data in [('clang', 'gnu11', 'c', code),
                                             ('clang++', 'c++17', 'cpp', cpp)]:
            name = 'irq.' + suffix
            (dest / name).write_text(data)
            subprocess.run([compiler, '-std=' + std, *flags, '-c', name, '-o', name + '.o'],
                           cwd=dest, check=True, timeout=30)
        subprocess.run(['clang++', *flags, 'irq.c.o', 'irq.cpp.o', '-o', 'irq'],
                       cwd=dest, check=True, timeout=30)
        subprocess.run([dest / 'irq'], cwd=dest, check=True, timeout=25)


if __name__ == '__main__':
    main()
