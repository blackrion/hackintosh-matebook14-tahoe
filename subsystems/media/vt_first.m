// One generated clip and exactly one VT creation attempt per process.
#import <Foundation/Foundation.h>
#import <VideoToolbox/VideoToolbox.h>
#include <dlfcn.h>
#include <stdatomic.h>

static _Atomic unsigned long long seen;
static _Atomic int frames, error;

static void decoded(void *ref, void *token, OSStatus status, VTDecodeInfoFlags flags,
                    CVImageBufferRef image, CMTime pts, CMTime duration) {
    if (status || !image || !CMTIME_IS_NUMERIC(pts)) {
        error = status ?: -1;
        return;
    }
    int64_t i = CMTimeConvertScale(pts, 30, kCMTimeRoundingMethod_Default).value;
    if (i < 0 || i >= 60 || CMTimeCompare(pts, CMTimeMake(i, 30))) {
        error = -2;
        return;
    }
    atomic_fetch_or(&seen, 1ULL << i);
    frames++;
}

static BOOL hardware(VTSessionRef session) {
    CFTypeRef value = NULL;
    OSStatus status = VTSessionCopyProperty(session,
        kVTDecompressionPropertyKey_UsingHardwareAcceleratedVideoDecoder, NULL, &value);
    BOOL ok = !status && value == kCFBooleanTrue;
    if (value) CFRelease(value);
    return ok;
}

static OSStatus inject(const char *library, CMVideoCodecType codec) {
    void *handle = dlopen(library, RTLD_NOW | RTLD_LOCAL);
    if (!handle) { fprintf(stderr, "%s\n", dlerror()); return -1; }
    NSDictionary *symbols = @{@((uint32_t)'avc1'):@"IntelXeH264Dec_CreateInstance",
                              @((uint32_t)'hvc1'):@"IntelXeHEVCDec_CreateInstance",
                              @((uint32_t)'av01'):@"IntelXeAV1_CreateInstance",
                              @((uint32_t)'vp09'):@"IntelXeVP9Dec_CreateInstance"};
    NSString *name = symbols[@(codec)];
    if (!name) return -2;
    void *factory = dlsym(handle, name.UTF8String);
    OSStatus (*reg)(uint32_t, CFDictionaryRef, void *) =
        dlsym(RTLD_DEFAULT, "VTRegisterVideoDecoderWithInfo");
    if (!reg || !factory) return -3;
    if (codec == 'vp09') VTRegisterSupplementalVideoDecoderIfAvailable(codec);
    NSDictionary *info = @{@"CMClassImplementationID":[@"local.vtfirst." stringByAppendingString:name],
                           @"VTRating":@1000, @"VTIsHardwareAccelerated":@YES};
    return reg(codec, (__bridge CFDictionaryRef)info, factory);
}

#define CHECK(expr) do { OSStatus e = (expr); if (e) { \
    fprintf(stderr, "%s error=%d\n", #expr, (int)e); return 1; } } while (0)

int main(int argc, char **argv) {
    @autoreleasepool {
        if (argc != 4) return 2;
        NSDictionary *clip = [NSDictionary dictionaryWithContentsOfFile:@(argv[2])];
        if ([clip[@"packets"] count] != 60) return 2;
        CMVideoCodecType codec = [clip[@"codec"] unsignedIntValue];
        if (!strcmp(argv[1], "direct")) {
            CHECK(inject(argv[3], codec));
        } else if (!strcmp(argv[1], "metal")) {
            id (*create)(void) = dlsym(RTLD_DEFAULT, "MTLCreateSystemDefaultDevice");
            if (!create || !create()) return 3;
        } else if (strcmp(argv[1], "cold")) return 2;

        NSDictionary *extensions = @{(id)kCMFormatDescriptionExtension_SampleDescriptionExtensionAtoms:
                                      @{clip[@"atom"]:clip[@"config"]}};
        CMVideoFormatDescriptionRef fmt = NULL;
        CHECK(CMVideoFormatDescriptionCreate(NULL, codec, [clip[@"width"] intValue],
              [clip[@"height"] intValue], (__bridge CFDictionaryRef)extensions, &fmt));
        VTDecompressionOutputCallbackRecord callback = {decoded, NULL};
        VTDecompressionSessionRef session = NULL;
        NSDictionary *spec = @{(id)kVTVideoDecoderSpecification_RequireHardwareAcceleratedVideoDecoder:@YES};
        OSStatus status = VTDecompressionSessionCreate(NULL, fmt, (__bridge CFDictionaryRef)spec,
                                                       NULL, &callback, &session);
        if (status) { printf("create=%d\n", (int)status); return 1; }
        if (!hardware(session)) { fprintf(stderr, "initial hw=0\n"); return 4; }
        for (NSDictionary *packet in clip[@"packets"]) {
            NSData *data = packet[@"data"];
            size_t size = data.length;
            CMBlockBufferRef block = NULL;
            CMSampleBufferRef sample = NULL;
            CHECK(CMBlockBufferCreateWithMemoryBlock(NULL, NULL, size, NULL, NULL, 0, size, 0, &block));
            CHECK(CMBlockBufferReplaceDataBytes(data.bytes, block, 0, size));
            CMSampleTimingInfo timing = {CMTimeMake(1, 30), CMTimeMake([packet[@"pts"] intValue], 30),
                                         CMTimeMake([packet[@"dts"] intValue], 30)};
            CHECK(CMSampleBufferCreateReady(NULL, block, fmt, 1, 1, &timing, 1, &size, &sample));
            CHECK(VTDecompressionSessionDecodeFrame(session, sample, 0, NULL, NULL));
            CFRelease(sample);
            CFRelease(block);
        }
        CHECK(VTDecompressionSessionFinishDelayedFrames(session));
        CHECK(VTDecompressionSessionWaitForAsynchronousFrames(session));
        BOOL hw = hardware(session);
        VTDecompressionSessionInvalidate(session);
        CFRelease(session);
        CFRelease(fmt);
        int unique = __builtin_popcountll(seen);
        printf("hw=%d frames=%d/60 unique=%d error=%d\n", hw, frames, unique, error);
        return !hw || frames != 60 || unique != 60 || error;
    }
}
