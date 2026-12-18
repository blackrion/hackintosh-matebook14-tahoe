/* Adapted from ArrowWhatever scripts/tools/genie-fps.m.
MIT License

Copyright (c) 2026 Mountainatic

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
*/
#import <Cocoa/Cocoa.h>
#import <QuartzCore/QuartzCore.h>
#import <CoreVideo/CoreVideo.h>
#include <sys/sysctl.h>
#include <mach/mach_time.h>
#include <pthread.h>

static double now_s(void)
{
    static mach_timebase_info_data_t tb;
    if (!tb.denom) mach_timebase_info(&tb);
    return (double)mach_absolute_time() * tb.numer / tb.denom / 1e9;
}

static long counter(const char *name)
{
    int64_t v = 0; size_t n = sizeof v;
    if (sysctlbyname(name, &v, &n, NULL, 0) != 0) return -1;
    return n == 4 ? (long)(uint32_t)v : (long)v;
}


static long flips(void) { return counter("debug.xegfxaccel_iop_xe_flips"); }
static long queued(void) { return counter("debug.xegfxaccel_iop_xe_defer_queued"); }

static long queueStart, queueEnd, queueAfter;
static BOOL drainTimeout;
static long long drainUs;

// One record per positive poll. The counter is desktop-wide, not scanout.
static pthread_mutex_t lock = PTHREAD_MUTEX_INITIALIZER;
static BOOL active, stopping, invalid;
static long baseline, busy, totalMHz, peakMHz;
static double start;
static NSMutableArray *polls;
static NSString *before;

static NSString *timeline(void)
{
    char text[65536];
    size_t size = sizeof text;
    if (sysctlbyname("debug.nvaccel_iop_xe_tl", text, &size, NULL, 0) || !size)
        return @"";
    return [[NSString alloc] initWithBytes:text length:size - (text[size-1] == 0)
                                 encoding:NSUTF8StringEncoding] ?: @"";
}

// Called under lock, including one final read at state confirmation.
static void recordPoll(long long us, long value)
{
    if (value < baseline || baseline < 0) invalid = YES;
    if (!invalid && value > baseline)
        [polls addObject:@[@(us), @(value - baseline)]];
    baseline = value;
}

static double sample(void)
{
    long value = flips();
    double elapsed = now_s() - start;
    recordPoll(llround(elapsed * 1e6), value);
    return elapsed;
}

static void *sampler(void *unused)
{
    int tickCount = 0;
    for (;;) {
        pthread_mutex_lock(&lock);
        if (stopping) {
            pthread_mutex_unlock(&lock);
            return NULL;
        }
        if (active) {
            @autoreleasepool { sample(); }
            if (++tickCount % 20 == 0) {
                int mhz = 0;
                size_t size = sizeof mhz;
                if (!sysctlbyname("debug.xegfx_gt_act", &mhz, &size, NULL, 0) && mhz > 0) {
                    busy++;
                    totalMHz += mhz;
                    peakMHz = MAX(peakMHz, mhz);
                }
            }
        }
        pthread_mutex_unlock(&lock);
        usleep(500);
    }
}

static void beginCapture(void)
{
    polls = [NSMutableArray array];
    before = timeline();
    pthread_mutex_lock(&lock);
    baseline = flips();
    invalid = baseline < 0;
    start = now_s();
    queueStart = queued();
    active = YES;
    pthread_mutex_unlock(&lock);
}

static void emit(NSString *phase, long long duration, BOOL settled, NSString *after)
{
    NSDictionary *record = @{@"queue_start":@(queueStart), @"queue_end":@(queueEnd),
                             @"queue_after":@(queueAfter), @"drain_timeout":@(drainTimeout),
                             @"drain_us":@(drainUs), @"phase":phase, @"duration_us":@(duration), @"settled":@(settled),
                             @"polls":polls, @"invalid":@(invalid), @"before":before, @"after":after};
    NSData *data = [NSJSONSerialization dataWithJSONObject:record options:0 error:NULL];
    if (!data) exit(1);
    fwrite(data.bytes, 1, data.length, stdout);
    putchar('\n');
}

// The worker publishes after counting a flip and also publishes failed attempts.
// Freeze the enqueue target once. Never chase fresh work during the drain.
static NSString *drainTimeline(NSString *(^readSnapshot)(void))
{
    double began = now_s();
    NSString *snapshot;
    for (;;) {
        snapshot = readSnapshot();
        long published = -1;
        if (sscanf(snapshot.UTF8String, "frames %ld", &published) != 1) published = -1;
        drainTimeout = queueEnd >= 0 && published < queueEnd;
        if (!drainTimeout || now_s() - began >= 0.039) break;
        usleep(1000);
    }
    drainUs = llround((now_s() - began) * 1e6);
    return snapshot;
}

static void finishCapture(NSString *phase, BOOL settled)
{
    pthread_mutex_lock(&lock);
    queueEnd = queued();
    double elapsed = sample();
    active = NO;
    pthread_mutex_unlock(&lock);
    NSString *after = drainTimeline(^{ return timeline(); });
    queueAfter = queued();
    emit(phase, llround(elapsed * 1e6), settled, after);
}

static NSWindow *gWin;
static NSView *gView;
static CVDisplayLinkRef gLink;
static _Atomic int gAnimate;

static CVReturn tick(CVDisplayLinkRef l, const CVTimeStamp *n, const CVTimeStamp *o, CVOptionFlags f, CVOptionFlags *fo, void *c)
{
    (void)l; (void)n; (void)f; (void)fo; (void)c;
    (void)o;
    if (!gAnimate) return kCVReturnSuccess;
    dispatch_async(dispatch_get_main_queue(), ^{
        static int k; k++;
        [CATransaction begin]; [CATransaction setDisableActions:YES];
        CGColorRef c = CGColorCreateGenericRGB(0.2 + 0.6 * ((k >> 0) & 1), 0.2 + 0.6 * ((k >> 1) & 1), 0.2 + 0.6 * ((k >> 2) & 1), 1);
        gView.layer.backgroundColor = c; CGColorRelease(c);
        [CATransaction commit];
    });
    return kCVReturnSuccess;
}

static void spin(double secs)
{
    double end = now_s() + secs;
    while (now_s() < end)
        [[NSRunLoop currentRunLoop] runMode:NSDefaultRunLoopMode beforeDate:[NSDate dateWithTimeIntervalSinceNow:0.005]];
}

static int wait_until(BOOL (^cond)(void), double timeout)
{
    double end = now_s() + timeout;
    while (!cond()) {
        if (now_s() > end) return 0;
        [[NSRunLoop currentRunLoop] runMode:NSDefaultRunLoopMode beforeDate:[NSDate dateWithTimeIntervalSinceNow:0.002]];
    }
    return 1;
}

int main(int argc, char **argv)
{
    @autoreleasepool {
        setvbuf(stdout, NULL, _IONBF, 0);
        // Exercise the production poll encoder without AppKit or sysctls.
        if (argc == 2 && !strcmp(argv[1], "--replay-drain")) {
            NSData *input = [[NSFileHandle fileHandleWithStandardInput] readDataToEndOfFile];
            NSDictionary *fixture = [NSJSONSerialization JSONObjectWithData:input options:0 error:NULL];
            NSArray *reads = fixture[@"reads"];
            if (!reads.count) return 2;
            polls = [NSMutableArray array];
            before = fixture[@"before"];
            queueStart = [fixture[@"queue_start"] longValue];
            queueEnd = [fixture[@"queue_end"] longValue];
            queueAfter = [fixture[@"queue_after"] longValue];
            __block NSUInteger index = 0;
            NSString *after = drainTimeline(^NSString *{
                NSString *snapshot = reads[index];
                if (index + 1 < reads.count) index++;
                return snapshot;
            });
            emit(@"restore", [fixture[@"duration_us"] longLongValue], YES, after);
            return 0;
        }
        if (argc == 2 && !strcmp(argv[1], "--replay")) {
            queueStart = queueEnd = queueAfter = -1;
            polls = [NSMutableArray array];
            before = @"";
            baseline = 0;
            start = 0;
            long long us, duration;
            long value;
            if (scanf("%lld", &duration) != 1) return 2;
            while (scanf("%lld %ld", &us, &value) == 2) recordPoll(us, value);
            emit(@"minimize", duration, YES, @"");
            return 0;
        }
        double steady = argc > 1 ? atof(argv[1]) : 5;
        int cycles = argc > 2 ? atoi(argv[2]) : 4;
        double w = argc > 3 ? atof(argv[3]) : 1400, h = argc > 4 ? atof(argv[4]) : 900;
        if (flips() < 0) { fprintf(stderr, "cannot read debug.xegfxaccel_iop_xe_flips (XeGfx accel not loaded?)\n"); return 1; }

        [NSApplication sharedApplication];
        [NSApp setActivationPolicy:NSApplicationActivationPolicyRegular];
        NSRect vis = NSScreen.mainScreen.visibleFrame;
        NSRect r = NSMakeRect(NSMidX(vis) - w / 2, NSMidY(vis) - h / 2, w, h);
        gWin = [[NSWindow alloc] initWithContentRect:r
                                           styleMask:NSWindowStyleMaskTitled | NSWindowStyleMaskMiniaturizable | NSWindowStyleMaskClosable
                                             backing:NSBackingStoreBuffered defer:NO];
        gWin.title = @"genie-fps";
        gWin.releasedWhenClosed = NO;
        gView = [[NSView alloc] initWithFrame:NSMakeRect(0, 0, w, h)];
        gView.wantsLayer = YES;
        gView.layer.backgroundColor = CGColorGetConstantColor(kCGColorWhite);
        NSTextField *label = [NSTextField labelWithString:@"genie-fps: measuring, please don't touch this window"];
        label.font = [NSFont systemFontOfSize:28 weight:NSFontWeightSemibold];
        label.frame = NSMakeRect(40, h / 2 - 20, w - 80, 40);
        [gView addSubview:label];
        gWin.contentView = gView;
        [gWin makeKeyAndOrderFront:nil];
        [NSApp activateIgnoringOtherApps:YES];

        pthread_t thread;
        if (pthread_create(&thread, NULL, sampler, NULL) ||
            CVDisplayLinkCreateWithActiveCGDisplays(&gLink) ||
            CVDisplayLinkSetOutputCallback(gLink, tick, NULL) ||
            CVDisplayLinkStart(gLink)) return 1;
        spin(1);
        gAnimate = 1;
        spin(0.2);
        beginCapture();
        spin(steady - 0.2);
        finishCapture(@"steady", YES);
        gAnimate = 0;
        CVDisplayLinkStop(gLink);
        if (busy) printf("gpu clock while busy: avg %ld MHz, max %ld MHz\n", totalMHz / busy, peakMHz);
        spin(0.5);

        for (int i = 0; i < cycles; i++) {
            for (int dir = 0; dir < 2; dir++) {
                beginCapture();
                if (dir == 0) [gWin miniaturize:nil]; else [gWin deminiaturize:nil];
                BOOL ok = wait_until(^BOOL {
                    return dir == 0 ? gWin.isMiniaturized : (!gWin.isMiniaturized && gWin.isVisible);
                }, 5);
                finishCapture(dir ? @"restore" : @"minimize", ok);
                spin(0.65);
            }
        }
        pthread_mutex_lock(&lock);
        stopping = YES;
        pthread_mutex_unlock(&lock);
        pthread_join(thread, NULL);
        CVDisplayLinkRelease(gLink);
        [gWin close];
    }
    return 0;
}
