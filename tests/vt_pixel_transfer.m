// Exercise the same public pixel transfers as AVPlayerItemVideoOutput. Let the
// installed driver populate its own cache. Never copy cache entries between users.
#import <Foundation/Foundation.h>
#import <Metal/Metal.h>
#import <VideoToolbox/VideoToolbox.h>
#include <stdio.h>
#include <time.h>

enum { Width = 1920, Height = 1080 };

static CVPixelBufferRef image(OSType format) {
    CVPixelBufferRef pb = NULL;
    NSDictionary *options = @{
        (id)kCVPixelBufferIOSurfacePropertiesKey: @{},
        (id)kCVPixelBufferMetalCompatibilityKey: @YES,
        (id)kCVPixelBufferBytesPerRowAlignmentKey: @64
    };
    CVReturn rc = CVPixelBufferCreate(NULL, Width, Height, format,
                                       (__bridge CFDictionaryRef)options, &pb);
    return rc == kCVReturnSuccess ? pb : NULL;
}

static BOOL fill(CVPixelBufferRef src, BOOL ten) {
    if (CVPixelBufferGetPlaneCount(src) != 2 || CVPixelBufferLockBaseAddress(src, 0)) return NO;
    BOOL ok = YES;
    for (size_t plane = 0; plane < 2; ++plane) {
        uint8_t *p = CVPixelBufferGetBaseAddressOfPlane(src, plane);
        size_t stride = CVPixelBufferGetBytesPerRowOfPlane(src, plane);
        if (!p || stride < Width * (ten ? 2u : 1u)) { ok = NO; break; }
        for (size_t y = 0; y < CVPixelBufferGetHeightOfPlane(src, plane); ++y, p += stride) {
            // Two neutral gray bands. Ten-bit P010 uses the high bits of each word.
            uint8_t v = plane ? 128 : (y < Height / 2 ? 64 : 192);
            if (ten) {
                for (size_t x = 0; x < Width; ++x) ((uint16_t *)p)[x] = (uint16_t)v << 8;
            } else {
                memset(p, v, Width);
            }
        }
    }
    return !CVPixelBufferUnlockBaseAddress(src, 0) && ok;
}

static BOOL verify(CVPixelBufferRef dst, BOOL full) {
    if (CVPixelBufferLockBaseAddress(dst, kCVPixelBufferLock_ReadOnly)) return NO;
    const uint8_t *base = CVPixelBufferGetBaseAddress(dst);
    size_t stride = CVPixelBufferGetBytesPerRow(dst);
    BOOL ok = base && stride >= 4 * Width;
    for (size_t y = 0; ok && y < Height; ++y) {
        const uint8_t *p = base + stride * y;
        int luma = y < Height / 2 ? 64 : 192;
        int target = full ? luma : ((luma - 16) * 255 + 109) / 219;
        for (size_t x = 0; x < Width; ++x, p += 4) {
            if (abs(p[0] - target) > 2 || abs(p[1] - target) > 2 ||
                abs(p[2] - target) > 2 || p[3] != 255) { ok = NO; break; }
        }
    }
    return !CVPixelBufferUnlockBaseAddress(dst, kCVPixelBufferLock_ReadOnly) && ok;
}

static BOOL transfer(OSType type, BOOL ten, BOOL full) {
    CVPixelBufferRef src = image(type), dst = image(kCVPixelFormatType_32BGRA);
    VTPixelTransferSessionRef session = NULL;
    BOOL ok = src && dst && fill(src, ten) && !VTPixelTransferSessionCreate(NULL, &session) && session;
    if (ok) ok = !VTPixelTransferSessionTransferImage(session, src, dst) && verify(dst, full);
    if (session) { VTPixelTransferSessionInvalidate(session); CFRelease(session); }
    if (src) CVPixelBufferRelease(src);
    if (dst) CVPixelBufferRelease(dst);
    return ok;
}

int main(void) { @autoreleasepool {
    if (!MTLCreateSystemDefaultDevice()) return 2;
    const OSType types[] = {'x420', '420v', 'xf20', '420f'};
    const char *names[] = {"x420", "420v", "xf20", "420f"};
    int passed = 0;
    for (unsigned i = 0; i < 4; ++i) {
        uint64_t start = clock_gettime_nsec_np(CLOCK_UPTIME_RAW);
        BOOL ok = transfer(types[i], !(i & 1), i >= 2);
        double ms = (clock_gettime_nsec_np(CLOCK_UPTIME_RAW) - start) * 1e-6;
        printf("%s BGRA %s %.2f ms\n", names[i], ok ? "PASS" : "FAIL", ms);
        fflush(stdout);
        passed += ok;
    }
    return passed == 4 ? 0 : 1;
}}
