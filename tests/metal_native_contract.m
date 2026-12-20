// Live native macOS Metal, MPS, MTLHeap and Vision parity probe.
// Covers Phase 4 callback contracts (empty CB, Scheduled->Completed ordering,
// nested commit in completion handler, cross-queue MTLEvent/MTLSharedEvent,
// async enqueue), MTLHeap placed-texture aliasing reuse, MPS GPU-vs-CPU math,
// and Vision OCR GPU-vs-CPU repeatability.
#import <CoreGraphics/CoreGraphics.h>
#import <CoreML/CoreML.h>
#import <CoreText/CoreText.h>
#import <Foundation/Foundation.h>
#import <IOKit/IOKitLib.h>
#import <Metal/Metal.h>
#import <MetalPerformanceShaders/MetalPerformanceShaders.h>
#import <Vision/Vision.h>
#import <objc/runtime.h>
#include <dlfcn.h>
#include <mach/mach_time.h>
#include <math.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

@interface MTLIOAccelDevice : NSObject
- (instancetype)initWithAcceleratorPort:(mach_port_t)port;
@end

static double nowMs(void) {
    static mach_timebase_info_data_t tb = {0, 0};
    if (tb.denom == 0) mach_timebase_info(&tb);
    return (double)mach_absolute_time() * (double)tb.numer / (double)tb.denom / 1e6;
}

static id<MTLDevice> deviceForTest(const char *path) {
    if (!path) return MTLCreateSystemDefaultDevice();
    if (*path != '/' || !dlopen(path, RTLD_NOW | RTLD_LOCAL)) return nil;
    Class cls = NSClassFromString(@"XeMTLDevice");
    if (!cls || strcmp(path, class_getImageName(cls))) return nil;
    io_service_t svc = IOServiceGetMatchingService(kIOMainPortDefault, IOServiceMatching("IOAccelerator"));
    if (!svc) return nil;
    id<MTLDevice> dev = [[cls alloc] initWithAcceleratorPort:svc];
    IOObjectRelease(svc);
    return dev;
}

static id<MTLComputePipelineState> compileKernel(id<MTLDevice> dev, NSString *src, NSString *name,
                                                 NSString **errOut) {
    NSError *err = nil;
    id<MTLLibrary> lib = [dev newLibraryWithSource:src options:nil error:&err];
    if (!lib) {
        if (errOut) *errOut = err.localizedDescription ?: @"library compile failed";
        return nil;
    }
    id<MTLFunction> fn = [lib newFunctionWithName:name];
    if (!fn) {
        if (errOut) *errOut = [NSString stringWithFormat:@"missing function %@", name];
        return nil;
    }
    id<MTLComputePipelineState> pso = [dev newComputePipelineStateWithFunction:fn error:&err];
    if (!pso && errOut) *errOut = err.localizedDescription ?: @"pipeline creation failed";
    return pso;
}

static NSDictionary *makeResult(NSString *name, BOOL ok, double elapsedMs, NSString *detail) {
    return @{
        @"name": name,
        @"ok": @(ok),
        @"elapsed_ms": @(round(elapsedMs * 100.0) / 100.0),
        @"detail": detail ?: @"",
    };
}

// 1. Empty command buffer: Scheduled strictly precedes Completed, status == Completed, no error.
static NSDictionary *testEmptyCallbackOrder(id<MTLCommandQueue> q) {
    double t0 = nowMs();
    __block _Atomic int seq = 0;
    __block int schedSeq = 0;
    __block int compSeq = 0;
    __block MTLCommandBufferStatus compStatus = MTLCommandBufferStatusNotEnqueued;
    __block NSError *compErr = nil;
    dispatch_semaphore_t done = dispatch_semaphore_create(0);

    id<MTLCommandBuffer> cb = [q commandBuffer];
    if (!cb) return makeResult(@"empty_cb_order", NO, nowMs() - t0, @"commandBuffer nil");
    [cb addScheduledHandler:^(__unused id<MTLCommandBuffer> b) {
        schedSeq = atomic_fetch_add(&seq, 1) + 1;
    }];
    [cb addCompletedHandler:^(id<MTLCommandBuffer> b) {
        compSeq = atomic_fetch_add(&seq, 1) + 1;
        compStatus = b.status;
        compErr = b.error;
        dispatch_semaphore_signal(done);
    }];
    [cb commit];
    long waited = dispatch_semaphore_wait(done, dispatch_time(DISPATCH_TIME_NOW, 5 * NSEC_PER_SEC));
    BOOL ok = (waited == 0 && schedSeq == 1 && compSeq == 2 &&
               compStatus == MTLCommandBufferStatusCompleted && compErr == nil);
    NSString *detail = [NSString stringWithFormat:@"wait=%ld sched_seq=%d comp_seq=%d status=%lu err=%@",
                        waited, schedSeq, compSeq, (unsigned long)compStatus,
                        compErr.localizedDescription ?: @"none"];
    return makeResult(@"empty_cb_order", ok, nowMs() - t0, detail);
}

// 2. Nested commit from inside addCompletedHandler must complete without deadlock.
static NSDictionary *testNestedCommit(id<MTLDevice> dev, id<MTLCommandQueue> q,
                                      id<MTLComputePipelineState> fillPso) {
    double t0 = nowMs();
    const uint32_t count = 1024;
    id<MTLBuffer> buf = [dev newBufferWithLength:count * sizeof(uint32_t)
                                         options:MTLResourceStorageModeShared];
    if (!buf.contents) return makeResult(@"nested_commit", NO, nowMs() - t0, @"buffer alloc failed");
    memset(buf.contents, 0, count * sizeof(uint32_t));

    dispatch_semaphore_t done = dispatch_semaphore_create(0);
    __block BOOL innerOk = NO;
    __block NSString *innerErr = @"none";

    id<MTLCommandBuffer> outer = [q commandBuffer];
    [outer addCompletedHandler:^(__unused id<MTLCommandBuffer> b) {
        id<MTLCommandBuffer> inner = [q commandBuffer];
        id<MTLComputeCommandEncoder> enc = [inner computeCommandEncoder];
        uint32_t seed = 0x5A17C0DEu;
        [enc setComputePipelineState:fillPso];
        [enc setBuffer:buf offset:0 atIndex:0];
        [enc setBytes:&seed length:sizeof(seed) atIndex:1];
        [enc dispatchThreads:MTLSizeMake(count, 1, 1)
       threadsPerThreadgroup:MTLSizeMake(64, 1, 1)];
        [enc endEncoding];
        [inner addCompletedHandler:^(id<MTLCommandBuffer> ib) {
            innerOk = (ib.status == MTLCommandBufferStatusCompleted && ib.error == nil);
            if (ib.error) innerErr = ib.error.localizedDescription ?: @"error";
            dispatch_semaphore_signal(done);
        }];
        [inner commit];
    }];
    [outer commit];
    long waited = dispatch_semaphore_wait(done, dispatch_time(DISPATCH_TIME_NOW, 5 * NSEC_PER_SEC));
    uint32_t bad = 0;
    const uint32_t *out = buf.contents;
    for (uint32_t i = 0; i < count; i++) {
        if (out[i] != (0x5A17C0DEu ^ i)) bad++;
    }
    BOOL ok = (waited == 0 && innerOk && bad == 0);
    NSString *detail = [NSString stringWithFormat:@"wait=%ld inner_ok=%d bad=%u/%u err=%@",
                        waited, innerOk, bad, count, innerErr];
    return makeResult(@"nested_commit", ok, nowMs() - t0, detail);
}

// 3. Cross-queue MTLEvent + MTLSharedEvent synchronization chain.
static NSDictionary *testCrossQueueEvents(id<MTLDevice> dev, id<MTLCommandQueue> qA,
                                          id<MTLCommandQueue> qB,
                                          id<MTLComputePipelineState> fillPso,
                                          id<MTLComputePipelineState> xformPso) {
    double t0 = nowMs();
    const uint32_t count = 4096;
    id<MTLBuffer> buf = [dev newBufferWithLength:count * sizeof(uint32_t)
                                         options:MTLResourceStorageModeShared];
    id<MTLEvent> ev = [dev newEvent];
    id<MTLSharedEvent> sharedEv = [dev newSharedEvent];
    if (!buf.contents || !ev || !sharedEv) {
        return makeResult(@"cross_queue_events", NO, nowMs() - t0, @"event/buffer alloc failed");
    }
    memset(buf.contents, 0, count * sizeof(uint32_t));

    dispatch_queue_t dq = dispatch_queue_create("flmh.shared.event", DISPATCH_QUEUE_SERIAL);
    MTLSharedEventListener *listener = [[MTLSharedEventListener alloc] initWithDispatchQueue:dq];
    dispatch_semaphore_t sig = dispatch_semaphore_create(0);
    __block uint64_t observedVal = 0;
    [sharedEv notifyListener:listener atValue:1 block:^(__unused id<MTLSharedEvent> e, uint64_t val) {
        observedVal = val;
        dispatch_semaphore_signal(sig);
    }];

    // Enqueue consumer on Queue B first (waiting on ev == 1), then producer on Queue A.
    id<MTLCommandBuffer> cbB = [qB commandBuffer];
    [cbB encodeWaitForEvent:ev value:1];
    id<MTLComputeCommandEncoder> encB = [cbB computeCommandEncoder];
    [encB setComputePipelineState:xformPso];
    [encB setBuffer:buf offset:0 atIndex:0];
    [encB dispatchThreads:MTLSizeMake(count, 1, 1) threadsPerThreadgroup:MTLSizeMake(64, 1, 1)];
    [encB endEncoding];
    [cbB encodeSignalEvent:sharedEv value:1];

    id<MTLCommandBuffer> cbA = [qA commandBuffer];
    id<MTLComputeCommandEncoder> encA = [cbA computeCommandEncoder];
    uint32_t seed = 0x11223344u;
    [encA setComputePipelineState:fillPso];
    [encA setBuffer:buf offset:0 atIndex:0];
    [encA setBytes:&seed length:sizeof(seed) atIndex:1];
    [encA dispatchThreads:MTLSizeMake(count, 1, 1) threadsPerThreadgroup:MTLSizeMake(64, 1, 1)];
    [encA endEncoding];
    [cbA encodeSignalEvent:ev value:1];

    [cbB commit];
    [cbA commit];

    long waited = dispatch_semaphore_wait(sig, dispatch_time(DISPATCH_TIME_NOW, 5 * NSEC_PER_SEC));
    [cbB waitUntilCompleted];
    [cbA waitUntilCompleted];

    uint32_t bad = 0;
    const uint32_t *out = buf.contents;
    for (uint32_t i = 0; i < count; i++) {
        uint32_t expect = (0x11223344u ^ i) + i * 3u + 7u;
        if (out[i] != expect) bad++;
    }
    BOOL ok = (waited == 0 && observedVal == 1 && bad == 0 &&
               cbA.error == nil && cbB.error == nil &&
               cbA.status == MTLCommandBufferStatusCompleted &&
               cbB.status == MTLCommandBufferStatusCompleted);
    NSString *detail = [NSString stringWithFormat:@"wait=%ld shared_val=%llu bad=%u/%u",
                        waited, (unsigned long long)observedVal, bad, count];
    return makeResult(@"cross_queue_events", ok, nowMs() - t0, detail);
}

// 4. Async commit batching: 8 back-to-back buffers commit without error and complete in order.
static NSDictionary *testAsyncBatch(id<MTLDevice> dev, id<MTLCommandQueue> q,
                                    id<MTLComputePipelineState> fillPso) {
    double t0 = nowMs();
    const uint32_t batches = 8;
    const uint32_t count = 2048;
    NSMutableArray<id<MTLBuffer>> *bufs = [NSMutableArray arrayWithCapacity:batches];
    NSMutableArray<id<MTLCommandBuffer>> *cbs = [NSMutableArray arrayWithCapacity:batches];
    __block _Atomic uint32_t completedMask = 0;
    __block _Atomic uint32_t outOfOrder = 0;
    __block _Atomic uint32_t lastIdx = 0;

    for (uint32_t b = 0; b < batches; b++) {
        id<MTLBuffer> buf = [dev newBufferWithLength:count * sizeof(uint32_t)
                                             options:MTLResourceStorageModeShared];
        if (!buf.contents) return makeResult(@"async_batch", NO, nowMs() - t0, @"alloc failed");
        [bufs addObject:buf];
        id<MTLCommandBuffer> cb = [q commandBuffer];
        id<MTLComputeCommandEncoder> enc = [cb computeCommandEncoder];
        uint32_t seed = 0xA0000000u + b;
        [enc setComputePipelineState:fillPso];
        [enc setBuffer:buf offset:0 atIndex:0];
        [enc setBytes:&seed length:sizeof(seed) atIndex:1];
        [enc dispatchThreads:MTLSizeMake(count, 1, 1) threadsPerThreadgroup:MTLSizeMake(64, 1, 1)];
        [enc endEncoding];
        [cb addCompletedHandler:^(__unused id<MTLCommandBuffer> doneCb) {
            uint32_t prev = atomic_exchange(&lastIdx, b + 1);
            if (prev > b + 1) atomic_fetch_add(&outOfOrder, 1);
            atomic_fetch_or(&completedMask, 1u << b);
        }];
        [cbs addObject:cb];
    }

    double commitStart = nowMs();
    for (id<MTLCommandBuffer> cb in cbs) [cb commit];
    double commitMs = nowMs() - commitStart;
    [cbs.lastObject waitUntilCompleted];
    for (id<MTLCommandBuffer> cb in cbs) [cb waitUntilCompleted];

    uint32_t bad = 0;
    for (uint32_t b = 0; b < batches; b++) {
        const uint32_t *out = bufs[b].contents;
        uint32_t seed = 0xA0000000u + b;
        for (uint32_t i = 0; i < count; i++) {
            if (out[i] != (seed ^ i)) bad++;
        }
        if (cbs[b].error != nil || cbs[b].status != MTLCommandBufferStatusCompleted) bad++;
    }
    uint32_t mask = atomic_load(&completedMask);
    uint32_t ooo = atomic_load(&outOfOrder);
    BOOL ok = (bad == 0 && mask == ((1u << batches) - 1u) && ooo == 0);
    NSString *detail = [NSString stringWithFormat:@"batches=%u commit_ms=%.2f bad=%u ooo=%u",
                        batches, commitMs, bad, ooo];
    return makeResult(@"async_batch", ok, nowMs() - t0, detail);
}

// 5. MTLHeap placed-texture alias recycling (guards Slice 48 heap-alias / zero-fill races).
static NSDictionary *testHeapAliasReuse(id<MTLDevice> dev, id<MTLCommandQueue> q) {
    double t0 = nowMs();
    const NSUInteger w = 128, h = 128, bpr = w * 4;
    MTLHeapDescriptor *hdesc = [MTLHeapDescriptor new];
    hdesc.size = 4 * 1024 * 1024;
    hdesc.storageMode = MTLStorageModePrivate;
    hdesc.hazardTrackingMode = MTLHazardTrackingModeTracked;
    hdesc.type = MTLHeapTypeAutomatic;
    id<MTLHeap> heap = [dev newHeapWithDescriptor:hdesc];
    if (!heap) return makeResult(@"heap_alias_reuse", NO, nowMs() - t0, @"heap alloc failed");

    id<MTLBuffer> up = [dev newBufferWithLength:bpr * h options:MTLResourceStorageModeShared];
    id<MTLBuffer> down = [dev newBufferWithLength:bpr * h options:MTLResourceStorageModeShared];
    if (!up.contents || !down.contents) {
        return makeResult(@"heap_alias_reuse", NO, nowMs() - t0, @"staging alloc failed");
    }

    const uint32_t cycles = 6;
    uint32_t badPixels = 0;
    for (uint32_t c = 0; c < cycles; c++) {
        MTLTextureDescriptor *td = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA8Unorm
                                                                                      width:w height:h mipmapped:NO];
        td.storageMode = MTLStorageModePrivate;
        td.hazardTrackingMode = MTLHazardTrackingModeTracked;
        td.usage = MTLTextureUsageShaderRead | MTLTextureUsageShaderWrite;
        id<MTLTexture> tex = [heap newTextureWithDescriptor:td];
        if (!tex) return makeResult(@"heap_alias_reuse", NO, nowMs() - t0, @"heap texture nil");

        uint32_t fill = (0xFFu << 24) | (((c * 41u + 17u) & 0xFFu) << 16) |
                        (((c * 73u + 53u) & 0xFFu) << 8) | ((c * 19u + 99u) & 0xFFu);
        uint32_t *src = up.contents;
        for (NSUInteger i = 0; i < w * h; i++) src[i] = fill ^ (uint32_t)(i & 0xFFu);
        memset(down.contents, 0x5A, bpr * h);

        id<MTLCommandBuffer> cb = [q commandBuffer];
        id<MTLBlitCommandEncoder> blit = [cb blitCommandEncoder];
        [blit copyFromBuffer:up sourceOffset:0 sourceBytesPerRow:bpr sourceBytesPerImage:0
                  sourceSize:MTLSizeMake(w, h, 1) toTexture:tex destinationSlice:0 destinationLevel:0
           destinationOrigin:MTLOriginMake(0, 0, 0)];
        [blit copyFromTexture:tex sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0, 0, 0)
                   sourceSize:MTLSizeMake(w, h, 1) toBuffer:down destinationOffset:0
            destinationBytesPerRow:bpr destinationBytesPerImage:0];
        [blit endEncoding];
        [cb commit];
        [cb waitUntilCompleted];
        if (cb.error || cb.status != MTLCommandBufferStatusCompleted) {
            return makeResult(@"heap_alias_reuse", NO, nowMs() - t0,
                              cb.error.localizedDescription ?: @"blit failed");
        }
        const uint32_t *dst = down.contents;
        for (NSUInteger i = 0; i < w * h; i++) {
            if (dst[i] != src[i]) badPixels++;
        }
        [tex makeAliasable];
    }
    NSString *detail = [NSString stringWithFormat:@"cycles=%u bad_pixels=%u", cycles, badPixels];
    return makeResult(@"heap_alias_reuse", badPixels == 0, nowMs() - t0, detail);
}

// 6. MPSMatrixMultiplication + MPSImageGaussianBlur GPU-vs-CPU parity.
static NSDictionary *testMPSParity(id<MTLDevice> dev, id<MTLCommandQueue> q) {
    double t0 = nowMs();
    if (!MPSSupportsMTLDevice(dev)) {
        return makeResult(@"mps_gpu_vs_cpu", NO, nowMs() - t0, @"MPSSupportsMTLDevice=NO");
    }

    // 6a. 64x64 float32 GEMM compared to double-precision CPU reference.
    const NSUInteger N = 64;
    const NSUInteger rowBytes = N * sizeof(float);
    id<MTLBuffer> bufA = [dev newBufferWithLength:N * rowBytes options:MTLResourceStorageModeShared];
    id<MTLBuffer> bufB = [dev newBufferWithLength:N * rowBytes options:MTLResourceStorageModeShared];
    id<MTLBuffer> bufC = [dev newBufferWithLength:N * rowBytes options:MTLResourceStorageModeShared];
    if (!bufA.contents || !bufB.contents || !bufC.contents) {
        return makeResult(@"mps_gpu_vs_cpu", NO, nowMs() - t0, @"matrix alloc failed");
    }
    float *A = bufA.contents, *B = bufB.contents;
    for (NSUInteger i = 0; i < N * N; i++) {
        A[i] = (float)(((int)(i * 37 % 101) - 50) * 0.02);
        B[i] = (float)(((int)(i * 53 % 97) - 48) * 0.02);
    }
    memset(bufC.contents, 0, N * rowBytes);

    MPSMatrixDescriptor *md = [MPSMatrixDescriptor matrixDescriptorWithRows:N columns:N
                                                                   rowBytes:rowBytes
                                                                   dataType:MPSDataTypeFloat32];
    MPSMatrix *mA = [[MPSMatrix alloc] initWithBuffer:bufA descriptor:md];
    MPSMatrix *mB = [[MPSMatrix alloc] initWithBuffer:bufB descriptor:md];
    MPSMatrix *mC = [[MPSMatrix alloc] initWithBuffer:bufC descriptor:md];
    MPSMatrixMultiplication *gemm = [[MPSMatrixMultiplication alloc] initWithDevice:dev
                                                                      transposeLeft:NO
                                                                     transposeRight:NO
                                                                         resultRows:N
                                                                      resultColumns:N
                                                                    interiorColumns:N
                                                                              alpha:1.0
                                                                               beta:0.0];
    id<MTLCommandBuffer> cb = [q commandBuffer];
    [gemm encodeToCommandBuffer:cb leftMatrix:mA rightMatrix:mB resultMatrix:mC];
    [cb commit];
    [cb waitUntilCompleted];
    if (cb.error || cb.status != MTLCommandBufferStatusCompleted) {
        return makeResult(@"mps_gpu_vs_cpu", NO, nowMs() - t0, @"MPS GEMM failed");
    }

    const float *C = bufC.contents;
    double maxGemmErr = 0.0;
    for (NSUInteger r = 0; r < N; r++) {
        for (NSUInteger c = 0; c < N; c++) {
            double acc = 0.0;
            for (NSUInteger k = 0; k < N; k++) acc += (double)A[r * N + k] * (double)B[k * N + c];
            double err = fabs((double)C[r * N + c] - acc);
            if (!isfinite((double)C[r * N + c]) || err > maxGemmErr) maxGemmErr = err;
        }
    }

    // 6b. MPSImageGaussianBlur on uniform + ramp interior check.
    const NSUInteger W = 128, H = 128, bpr = W * 4;
    MTLTextureDescriptor *td = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA8Unorm
                                                                                  width:W height:H mipmapped:NO];
    td.storageMode = MTLStorageModeShared;
    td.usage = MTLTextureUsageShaderRead | MTLTextureUsageShaderWrite;
    id<MTLTexture> srcTex = [dev newTextureWithDescriptor:td];
    id<MTLTexture> dstTex = [dev newTextureWithDescriptor:td];
    uint8_t *inPx = calloc(H, bpr);
    uint8_t *outPx = calloc(H, bpr);
    if (!srcTex || !dstTex || !inPx || !outPx) {
        free(inPx); free(outPx);
        return makeResult(@"mps_gpu_vs_cpu", NO, nowMs() - t0, @"blur alloc failed");
    }
    // Linear ramp in R/G/B: a symmetric Gaussian blur preserves a linear function in the interior.
    for (NSUInteger y = 0; y < H; y++) {
        for (NSUInteger x = 0; x < W; x++) {
            NSUInteger idx = y * bpr + x * 4;
            inPx[idx + 0] = (uint8_t)(20 + x);
            inPx[idx + 1] = (uint8_t)(20 + y);
            inPx[idx + 2] = 180;
            inPx[idx + 3] = 255;
        }
    }
    [srcTex replaceRegion:MTLRegionMake2D(0, 0, W, H) mipmapLevel:0 withBytes:inPx bytesPerRow:bpr];
    MPSImageGaussianBlur *blur = [[MPSImageGaussianBlur alloc] initWithDevice:dev sigma:2.0f];
    blur.edgeMode = MPSImageEdgeModeClamp;
    id<MTLCommandBuffer> cb2 = [q commandBuffer];
    [blur encodeToCommandBuffer:cb2 sourceTexture:srcTex destinationTexture:dstTex];
    [cb2 commit];
    [cb2 waitUntilCompleted];
    [dstTex getBytes:outPx bytesPerRow:bpr fromRegion:MTLRegionMake2D(0, 0, W, H) mipmapLevel:0];

    int maxBlurDiff = 0;
    for (NSUInteger y = 12; y < H - 12; y++) {
        for (NSUInteger x = 12; x < W - 12; x++) {
            NSUInteger idx = y * bpr + x * 4;
            for (int ch = 0; ch < 4; ch++) {
                int diff = abs((int)outPx[idx + ch] - (int)inPx[idx + ch]);
                if (diff > maxBlurDiff) maxBlurDiff = diff;
            }
        }
    }
    free(inPx);
    free(outPx);

    BOOL ok = (cb2.error == nil && maxGemmErr <= 1e-3 && maxBlurDiff <= 2);
    NSString *detail = [NSString stringWithFormat:@"gemm_max_err=%.6f blur_interior_max_lsb=%d",
                        maxGemmErr, maxBlurDiff];
    return makeResult(@"mps_gpu_vs_cpu", ok, nowMs() - t0, detail);
}

static CGImageRef renderSyntheticOCRImage(void) {
    const size_t width = 1024, height = 360;
    CGColorSpaceRef cs = CGColorSpaceCreateDeviceRGB();
    CGContextRef ctx = CGBitmapContextCreate(NULL, width, height, 8, width * 4, cs,
                                             kCGImageAlphaPremultipliedLast | kCGBitmapByteOrder32Big);
    CGColorSpaceRelease(cs);
    if (!ctx) return NULL;
    CGContextSetRGBFillColor(ctx, 1.0, 1.0, 1.0, 1.0);
    CGContextFillRect(ctx, CGRectMake(0, 0, width, height));

    CTFontRef font = CTFontCreateWithName(CFSTR("Menlo-Regular"), 34.0, NULL);
    NSArray<NSString *> *lines = @[
        @"MACOS NATIVE PARITY TEST 2026",
        @"METAL MPS VISION CHECK 0123456789",
        @"THE QUICK BROWN FOX JUMPS OVER LAZY DOG",
    ];
    CGColorRef black = CGColorCreateGenericRGB(0.0, 0.0, 0.0, 1.0);
    for (NSUInteger i = 0; i < lines.count; i++) {
        NSDictionary *attrs = @{
            (id)kCTFontAttributeName: (__bridge id)font,
            (id)kCTForegroundColorAttributeName: (__bridge id)black,
        };
        NSAttributedString *as = [[NSAttributedString alloc] initWithString:lines[i] attributes:attrs];
        CTLineRef line = CTLineCreateWithAttributedString((__bridge CFAttributedStringRef)as);
        CGContextSetTextPosition(ctx, 48.0, (CGFloat)(height - 96 - i * 92));
        CTLineDraw(line, ctx);
        CFRelease(line);
    }
    CGColorRelease(black);
    CFRelease(font);
    CGImageRef img = CGBitmapContextCreateImage(ctx);
    CGContextRelease(ctx);
    return img;
}

static NSString *runVisionOCR(CGImageRef img, BOOL forceCPU, double *msOut, NSString **errOut) {
    double t0 = nowMs();
    VNRecognizeTextRequest *req = [[VNRecognizeTextRequest alloc] init];
    req.recognitionLevel = VNRequestTextRecognitionLevelAccurate;
    req.usesLanguageCorrection = NO;
    req.recognitionLanguages = @[@"en-US"];

    NSError *err = nil;
    NSDictionary<VNComputeStage, NSArray<id<MLComputeDeviceProtocol>> *> *stages =
        [req supportedComputeStageDevicesAndReturnError:&err];
    if (stages) {
        for (VNComputeStage stage in stages) {
            id<MLComputeDeviceProtocol> chosen = nil;
            for (id<MLComputeDeviceProtocol> dev in stages[stage]) {
                if (forceCPU && [dev isKindOfClass:[MLCPUComputeDevice class]]) { chosen = dev; break; }
                if (!forceCPU && [dev isKindOfClass:[MLGPUComputeDevice class]]) { chosen = dev; break; }
            }
            if (chosen) [req setComputeDevice:chosen forComputeStage:stage];
        }
    }

    VNImageRequestHandler *handler = [[VNImageRequestHandler alloc] initWithCGImage:img options:@{}];
    BOOL ok = [handler performRequests:@[req] error:&err];
    if (msOut) *msOut = nowMs() - t0;
    if (!ok) {
        if (errOut) *errOut = err.localizedDescription ?: @"performRequests failed";
        return nil;
    }
    NSMutableArray<NSString *> *parts = [NSMutableArray array];
    for (VNRecognizedTextObservation *obs in req.results) {
        VNRecognizedText *top = [obs topCandidates:1].firstObject;
        if (top.string) [parts addObject:top.string];
    }
    return [[parts componentsJoinedByString:@" "] uppercaseString];
}

// 7. Apple Vision OCR GPU-vs-CPU parity & repeatability (3 consecutive GPU runs).
static NSDictionary *testVisionOCRParity(void) {
    double t0 = nowMs();
    CGImageRef img = renderSyntheticOCRImage();
    if (!img) return makeResult(@"vision_ocr_gpu_vs_cpu", NO, nowMs() - t0, @"CGImage render failed");

    NSArray<NSString *> *expected = @[
        @"MACOS", @"NATIVE", @"PARITY", @"METAL", @"VISION", @"0123456789", @"QUICK", @"BROWN"
    ];
    auto int (^scoreText)(NSString *) = ^int(NSString *txt) {
        if (!txt) return 0;
        int hit = 0;
        for (NSString *tok in expected) {
            if ([txt containsString:tok]) hit++;
        }
        return hit;
    };

    double cpuMs = 0.0;
    NSString *err = nil;
    NSString *cpuText = runVisionOCR(img, YES, &cpuMs, &err);
    int cpuHits = scoreText(cpuText);

    int gpuRuns = 3;
    int gpuMinHits = (int)expected.count;
    int gpuPassRuns = 0;
    double gpuMsSum = 0.0;
    NSString *gpuErr = nil;
    for (int i = 0; i < gpuRuns; i++) {
        double ms = 0.0;
        NSString *gText = runVisionOCR(img, NO, &ms, &gpuErr);
        gpuMsSum += ms;
        int hits = scoreText(gText);
        if (hits < gpuMinHits) gpuMinHits = hits;
        if (hits == (int)expected.count) gpuPassRuns++;
    }
    CGImageRelease(img);

    BOOL ok = (cpuHits == (int)expected.count && gpuPassRuns == gpuRuns && err == nil && gpuErr == nil);
    NSString *detail = [NSString stringWithFormat:@"cpu=%d/%lu(%.0fms) gpu_runs=%d/%d(min=%d/%lu avg=%.0fms)",
                        cpuHits, (unsigned long)expected.count, cpuMs, gpuPassRuns, gpuRuns,
                        gpuMinHits, (unsigned long)expected.count, gpuMsSum / gpuRuns];
    if (err || gpuErr) {
        detail = [detail stringByAppendingFormat:@" err=%@", err ?: gpuErr];
    }
    return makeResult(@"vision_ocr_gpu_vs_cpu", ok, nowMs() - t0, detail);
}

// Force distinct descriptor snapshots in one command buffer. A second pass
// changes every value to catch stale bindings when recycled sets are reused.
static NSDictionary *testDescriptorPressure(id<MTLDevice> dev, id<MTLCommandQueue> q) {
    NSString *name = @"descriptor_pressure";
    double t0 = nowMs();
    const NSUInteger count = 1024, stride = 256;
    NSString *error = nil;
    id<MTLComputePipelineState> ps = compileKernel(dev,
        @"#include <metal_stdlib>\nusing namespace metal;\n"
         "kernel void stamp(texture2d<uint, access::write> dst [[texture(0)]],"
         " constant uint &v [[buffer(0)]]) { dst.write(uint4(v),uint2(0)); }", @"stamp", &error);
    if (!ps) return makeResult(name, NO, nowMs() - t0, error);
    id<MTLBuffer> out = [dev newBufferWithLength:stride * count options:MTLResourceStorageModeShared];
    if (!out.contents) return makeResult(name, NO, nowMs() - t0, @"readback allocation failed");
    MTLTextureDescriptor *desc = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatR32Uint
        width:1 height:1 mipmapped:NO];
    desc.storageMode = MTLStorageModePrivate;
    desc.usage = MTLTextureUsageShaderWrite;
    NSMutableArray<id<MTLTexture>> *textures = [NSMutableArray arrayWithCapacity:count];
    for (NSUInteger i = 0; i < count; ++i) {
        id<MTLTexture> tex = [dev newTextureWithDescriptor:desc];
        if (!tex) return makeResult(name, NO, nowMs() - t0, @"texture allocation failed");
        [textures addObject:tex];
    }
    NSUInteger bad = 0;
    for (uint32_t round = 1; round <= 2; ++round) @autoreleasepool {
        memset(out.contents, 0, out.length);
        id<MTLCommandBuffer> cb = [q commandBuffer];
        id<MTLComputeCommandEncoder> compute = [cb computeCommandEncoder];
        [compute setComputePipelineState:ps];
        for (uint32_t i = 0; i < count; ++i) {
            uint32_t value = (round << 20) | i;
            [compute setTexture:textures[i] atIndex:0];
            [compute setBytes:&value length:sizeof(value) atIndex:0];
            [compute dispatchThreadgroups:MTLSizeMake(1,1,1) threadsPerThreadgroup:MTLSizeMake(1,1,1)];
        }
        [compute endEncoding];
        id<MTLBlitCommandEncoder> blit = [cb blitCommandEncoder];
        for (NSUInteger i = 0; i < count; ++i) {
            [blit copyFromTexture:textures[i] sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0,0,0)
                       sourceSize:MTLSizeMake(1,1,1) toBuffer:out destinationOffset:i * stride
           destinationBytesPerRow:stride destinationBytesPerImage:stride];
        }
        [blit endEncoding];
        [cb commit];
        [cb waitUntilCompleted];
        if (cb.status != MTLCommandBufferStatusCompleted)
            return makeResult(name, NO, nowMs() - t0, cb.error.localizedDescription ?: @"command failed");
        for (uint32_t i = 0; i < count; ++i)
            bad += ((uint32_t *)out.contents)[i * stride / sizeof(uint32_t)] != ((round << 20) | i);
    }
    return makeResult(name, bad == 0, nowMs() - t0,
        [NSString stringWithFormat:@"bad=%lu/%lu", (unsigned long)bad, (unsigned long)(2 * count)]);
}

int main(int argc, const char **argv) {
    @autoreleasepool {
        BOOL jsonOut = NO;
        BOOL skipVision = NO;
        BOOL descriptorPressure = NO;
        const char *pluginPath = NULL;
        for (int i = 1; i < argc; i++) {
            if (!strcmp(argv[i], "--json")) jsonOut = YES;
            else if (!strcmp(argv[i], "--skip-vision")) skipVision = YES;
            else if (!strcmp(argv[i], "--descriptor-pressure")) descriptorPressure = YES;
            else if (argv[i][0] == '/') pluginPath = argv[i];
        }

        id<MTLDevice> dev = deviceForTest(pluginPath);
        if (!dev) {
            fprintf(stderr, "ERROR: no Metal device available\n");
            return 2;
        }
        id<MTLCommandQueue> qA = [dev newCommandQueue];
        id<MTLCommandQueue> qB = [dev newCommandQueue];
        if (!qA || !qB) {
            fprintf(stderr, "ERROR: failed to create command queues\n");
            return 2;
        }

        NSString *src =
            @"#include <metal_stdlib>\n"
             "using namespace metal;\n"
             "kernel void fill_u32(device uint *out [[buffer(0)]], constant uint &seed [[buffer(1)]], uint id [[thread_position_in_grid]]) {\n"
             "    out[id] = seed ^ id;\n"
             "}\n"
             "kernel void xform_u32(device uint *buf [[buffer(0)]], uint id [[thread_position_in_grid]]) {\n"
             "    buf[id] = buf[id] + id * 3u + 7u;\n"
             "}\n";
        NSString *errStr = nil;
        id<MTLComputePipelineState> fillPso = compileKernel(dev, src, @"fill_u32", &errStr);
        id<MTLComputePipelineState> xformPso = compileKernel(dev, src, @"xform_u32", &errStr);
        if (!fillPso || !xformPso) {
            fprintf(stderr, "ERROR: kernel build failed: %s\n", errStr.UTF8String ?: "unknown");
            return 2;
        }

        NSMutableArray<NSDictionary *> *results = [NSMutableArray array];
        [results addObject:testEmptyCallbackOrder(qA)];
        [results addObject:testNestedCommit(dev, qA, fillPso)];
        [results addObject:testCrossQueueEvents(dev, qA, qB, fillPso, xformPso)];
        [results addObject:testAsyncBatch(dev, qA, fillPso)];
        [results addObject:testHeapAliasReuse(dev, qA)];
        [results addObject:testMPSParity(dev, qA)];
        if (descriptorPressure) [results addObject:testDescriptorPressure(dev, qA)];
        if (!skipVision) {
            [results addObject:testVisionOCRParity()];
        }

        int failed = 0;
        for (NSDictionary *r in results) {
            if (![r[@"ok"] boolValue]) failed++;
        }

        if (jsonOut) {
            NSDictionary *payload = @{
                @"device": dev.name ?: @"unknown",
                @"passed": @((int)results.count - failed),
                @"total": @(results.count),
                @"ok": @(failed == 0),
                @"checks": results,
            };
            NSData *data = [NSJSONSerialization dataWithJSONObject:payload options:0 error:nil];
            fwrite(data.bytes, 1, data.length, stdout);
            fputc('\n', stdout);
        } else {
            printf("Metal device: %s\n", (dev.name ?: @"unknown").UTF8String);
            for (NSDictionary *r in results) {
                printf("  [%s] %-22s (%6.2f ms) %s\n",
                       [r[@"ok"] boolValue] ? "PASS" : "FAIL",
                       [r[@"name"] UTF8String],
                       [r[@"elapsed_ms"] doubleValue],
                       [r[@"detail"] UTF8String]);
            }
            printf("Summary: %d/%lu passed\n", (int)results.count - failed,
                   (unsigned long)results.count);
        }
        return failed == 0 ? 0 : 1;
    }
}
