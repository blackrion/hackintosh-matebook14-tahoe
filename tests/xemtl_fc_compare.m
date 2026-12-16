// CPU-only consistency check. Supply a local AIR fragment and trusted SPIR-V
// for one byte-valued function constant. No application assets are bundled.
#import <Foundation/Foundation.h>
#import <dispatch/dispatch.h>
#include <dlfcn.h>
#include <errno.h>
#include <limits.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <sys/resource.h>
#include <time.h>
#include <unistd.h>

typedef NSData *(*Translate)(NSString *, NSString *, NSString *, NSDictionary *,
                            const uint32_t *, const uint32_t *, const uint8_t *const *,
                            size_t, NSString **);
typedef unsigned (*Counter)(void);

static BOOL parseUint(const char *s, uint32_t limit, uint32_t *result) {
    if (!s || !s[0] || strspn(s, "0123456789") != strlen(s)) return NO;
    errno = 0;
    char *end;
    unsigned long n = strtoul(s, &end, 10);
    if (errno || *end || n > limit) return NO;
    *result = (uint32_t)n;
    return YES;
}
static double cpuMs(void) {
    struct rusage v;
    if (getrusage(RUSAGE_SELF, &v)) exit(6);
    return 1000.0 * (v.ru_utime.tv_sec + v.ru_stime.tv_sec)
          + 0.001 * (v.ru_utime.tv_usec + v.ru_stime.tv_usec);
}
static uint64_t now(void) { return clock_gettime_nsec_np(CLOCK_MONOTONIC_RAW); }

int main(int argc, char **argv) { @autoreleasepool {
    uint32_t index, value;
    if (argc != 7 || argv[1][0] != '/' || !parseUint(argv[5], UINT32_MAX, &index) ||
        !parseUint(argv[6], UINT8_MAX, &value)) {
        fprintf(stderr, "usage: %s /absolute/XeMTLDriver air.ll expected.spv name index byte\n",argv[0]);
        return 2;
    }
    void *lib = dlopen(argv[1], RTLD_LOCAL | RTLD_NOW);
    if (!lib) { fprintf(stderr, "%s\n", dlerror()); return 3; }
    Translate translate = (Translate)dlsym(lib, "nvmtl_translate_with_fc_cached");
    // Optional counting builds expose both probes. Production has neither.
    Counter starts = (Counter)dlsym(lib, "testStarts");
    Counter joins = (Counter)dlsym(lib, "testJoins");
    if (!translate || !!starts != !!joins) return 4;
    NSString *air = [NSString stringWithContentsOfFile:@(argv[2]) encoding:NSUTF8StringEncoding error:NULL];
    NSData *expected = [NSData dataWithContentsOfFile:@(argv[3])];
    NSString *name = @(argv[4]);
    uint32_t magic = 0;
    if (expected.length >= 20) memcpy(&magic,expected.bytes,sizeof magic);
    if (!air.length || !name.length || magic != 0x07230203 || expected.length % 4) return 5;
    NSString *key = [NSString stringWithFormat:@"%u",index];
    NSDictionary *constants = @{key:@[@(value)]};
    dispatch_queue_t queue = dispatch_get_global_queue(QOS_CLASS_USER_INITIATED,0);
    setlinebuf(stdout);
    alarm(60);
    for (unsigned pass=0;pass<2;pass++) { @autoreleasepool {
        dispatch_group_t work = dispatch_group_create();
        dispatch_semaphore_t ready = dispatch_semaphore_create(0);
        dispatch_semaphore_t start = dispatch_semaphore_create(0);
        unsigned n = starts ? starts() : 0, j = joins ? joins() : 0;
        int failures[2] = {1,1};
        for (int k=0;k<2;k++) {
            int *failed = &failures[k];
            dispatch_group_async(work,queue,^{ @autoreleasepool {
                uint32_t idx = index, size = 1;
                uint8_t byte = (uint8_t)value;
                const uint8_t *data = &byte;
                NSString *err = nil;
                dispatch_semaphore_signal(ready);
                dispatch_semaphore_wait(start,DISPATCH_TIME_FOREVER);
                NSData *result = translate(air,@"fragment",name,constants,&idx,&size,&data,1,&err);
                *failed = err != nil || ![result isEqualToData:expected];
            }});
        }
        for (int k=0;k<2;k++)
            if (dispatch_semaphore_wait(ready,dispatch_time(DISPATCH_TIME_NOW,5*NSEC_PER_SEC))) _exit(7);
        double cpu = cpuMs();
        uint64_t begin = now();
        dispatch_semaphore_signal(start);
        dispatch_semaphore_signal(start);
        if (dispatch_group_wait(work,dispatch_time(DISPATCH_TIME_NOW,25*NSEC_PER_SEC))) _exit(8);
        double wall = (now()-begin)*1e-6, elapsed = cpuMs()-cpu;
        printf("pass=%u bytes=%zu failures=%d wall_ms=%.3f cpu_ms=%.3f starts=%d joins=%d\n",
               pass,(size_t)expected.length,failures[0]+failures[1],wall,elapsed,
               starts?(int)(starts()-n):-1,joins?(int)(joins()-j):-1);
        if (failures[0] || failures[1]) return 1;
    }}
    return 0;
}}
