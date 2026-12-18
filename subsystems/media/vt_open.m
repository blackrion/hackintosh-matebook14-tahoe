// Single-frame VT open probe. No Metal warmup, retry or system encoder fallback.
#import <Foundation/Foundation.h>
#import <VideoToolbox/VideoToolbox.h>
#include <dlfcn.h>
#include <stdatomic.h>

static _Atomic int emitted, failure;

static void output(void *ctx, void *frame, OSStatus status, VTEncodeInfoFlags flags,
                   CMSampleBufferRef sample) {
    if (status || !sample || !CMSampleBufferGetTotalSampleSize(sample))
        failure = status ?: -1;
    else
        emitted++;
}

#define CHECK(expr) do { OSStatus e = (expr); if (e) { \
    fprintf(stderr, "%s status=%d\n", #expr, (int)e); return 1; } } while (0)

int main(int argc, char **argv) {
    @autoreleasepool {
        if (argc != 7 && argc != 8) return 2;
        NSString *test = argc == 8 ? @(argv[7]) : nil;
        void *lib = dlopen(argv[1], RTLD_NOW | RTLD_LOCAL);
        int (*reg)(void) = lib ? dlsym(lib, "IntelXeVEnc_Register") : NULL;
        if (!reg || reg() != 1) return 3;
        int w = atoi(argv[2]), h = atoi(argv[3]), gop = atoi(argv[4]);
        BOOL hevc = !strcmp(argv[5], "hevc");
        NSDictionary *spec = @{
            (id)kVTVideoEncoderSpecification_RequireHardwareAcceleratedVideoEncoder: @YES,
            (id)kVTVideoEncoderSpecification_EncoderID:
                [@"io.github.yusufklncc.intelxe.videoencoder." stringByAppendingString:@(argv[5])]
        };
        VTCompressionSessionRef s = NULL;
        CHECK(VTCompressionSessionCreate(NULL, w, h, hevc ? 'hvc1' : 'avc1',
              (__bridge CFDictionaryRef)spec, NULL, NULL, output, NULL, &s));
        CFTypeRef hw = NULL;
        CHECK(VTSessionCopyProperty(s, kVTCompressionPropertyKey_UsingHardwareAcceleratedVideoEncoder, NULL, &hw));
        if (hw != kCFBooleanTrue) return 4;
        CFRelease(hw);
        NSDictionary *props = @{
            (id)kVTCompressionPropertyKey_MaxKeyFrameInterval: @(gop),
            (id)kVTCompressionPropertyKey_MaxKeyFrameIntervalDuration: @10000000,
            (id)kVTCompressionPropertyKey_MaxFrameDelayCount: @0,
            (id)kVTCompressionPropertyKey_PrioritizeEncodingSpeedOverQuality: @YES,
            (id)kVTCompressionPropertyKey_AllowTemporalCompression: @YES,
            (id)kVTCompressionPropertyKey_RealTime: @YES,
            (id)kVTCompressionPropertyKey_AllowFrameReordering: @NO,
            (id)kVTCompressionPropertyKey_ExpectedFrameRate: @60,
            (id)kVTCompressionPropertyKey_AverageBitRate: @5242880,
            (id)kVTCompressionPropertyKey_DataRateLimits: @[@983040, @1]
        };
        // UU also requests open GOP. Unsupported optional hints are nonfatal.
        OSStatus hint = VTSessionSetProperty(s, kVTCompressionPropertyKey_AllowOpenGOP, kCFBooleanTrue);
        if (hint && hint != kVTPropertyNotSupportedErr) return 5;
        NSMutableDictionary *settings = [props mutableCopy];
        if ([test isEqualToString:@"limits-only"])
            [settings removeObjectForKey:(id)kVTCompressionPropertyKey_AverageBitRate];
        // The second pair has a higher byte rate but cannot contain even one picture.
        if ([test isEqualToString:@"tight"])
            settings[(id)kVTCompressionPropertyKey_DataRateLimits] = @[@983040, @1, @1, @0.000001];
        CHECK(VTSessionSetProperties(s, (__bridge CFDictionaryRef)settings));
        if ([test isEqualToString:@"conflict"])
            CHECK(VTSessionSetProperty(s, kVTCompressionPropertyKey_ConstantBitRate, (__bridge CFNumberRef)@5242880));
        CHECK(VTSessionSetProperty(s, kVTCompressionPropertyKey_ProfileLevel, (__bridge CFStringRef)@(argv[6])));
        CVPixelBufferRef p = NULL;
        CHECK(CVPixelBufferCreate(NULL, w, h, kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange,
              (__bridge CFDictionaryRef)@{(id)kCVPixelBufferIOSurfacePropertiesKey:@{}}, &p));
        CHECK(CVPixelBufferLockBaseAddress(p, 0));
        for (int i = 0; i < 2; i++)
            memset(CVPixelBufferGetBaseAddressOfPlane(p, i), i ? 128 : 64,
                   CVPixelBufferGetBytesPerRowOfPlane(p, i) * CVPixelBufferGetHeightOfPlane(p, i));
        CHECK(CVPixelBufferUnlockBaseAddress(p, 0));
        CHECK(VTCompressionSessionEncodeFrame(s, p, kCMTimeZero, CMTimeMake(1, 60), NULL, NULL, NULL));
        CHECK(VTCompressionSessionCompleteFrames(s, kCMTimeInvalid));
        VTCompressionSessionInvalidate(s);
        CFRelease(s);
        CVPixelBufferRelease(p);
        printf("hw=1 emitted=%d status=%d\n", emitted, failure);
        return emitted != 1 || failure;
    }
}
