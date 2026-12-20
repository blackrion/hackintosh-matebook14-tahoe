#import <Foundation/Foundation.h>
#import <IOKit/IOKitLib.h>
#import <Metal/Metal.h>
#import <objc/message.h>
#include <dlfcn.h>
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>

@interface MTLIOAccelDevice : NSObject
- (instancetype)initWithAcceleratorPort:(mach_port_t)port;
@end

static void fail(const char *why) { fprintf(stderr, "metal_gpu_params: FAIL: %s\n", why); exit(1); }

static id<MTLDevice> deviceForTest(const char *path) {
    if (!path) return MTLCreateSystemDefaultDevice();
    void *image = dlopen(path, RTLD_NOW | RTLD_LOCAL);
    if (!image) {
        fprintf(stderr, "metal_gpu_params: dlopen: %s\n", dlerror());
        return nil;
    }
    Class cls = NSClassFromString(@"XeMTLDevice");
    io_service_t svc = IOServiceGetMatchingService(kIOMainPortDefault,
                                                    IOServiceMatching("IOAccelerator"));
    if (!cls || !svc) {
        if (svc) IOObjectRelease(svc);
        return nil;
    }
    id<MTLDevice> device = [[cls alloc] initWithAcceleratorPort:svc];
    IOObjectRelease(svc);
    return device;
}

int main(int argc, char **argv) {
    @autoreleasepool {
        if (argc > 2) fail("usage: metal_gpu_params [/path/to/XeMTLDriver]");
        id<MTLDevice> device = deviceForTest(argc == 2 ? argv[1] : NULL);
        if (!device) fail("no Metal device");
        BOOL metal3 = [device supportsFamily:(MTLGPUFamily)0x1389];
        NSString *name = device.name ?: @"<nil>";
        NSString *architecture = device.architecture.name ?: @"<nil>";
        uint64_t before = device.currentAllocatedSize;
        uint64_t after = before;
        @autoreleasepool {
            id<MTLBuffer> buffer = [device newBufferWithLength:(16u << 20)
                                                        options:MTLResourceStorageModeShared];
            if (!buffer) fail("16 MiB shared buffer allocation failed");
            after = device.currentAllocatedSize;
        }
        uint64_t released = device.currentAllocatedSize;
        printf("name=%s\n", name.UTF8String ?: "<nil>");
        printf("metal3=%s\n", metal3 ? "yes" : "no");
        printf("recommendedMaxWorkingSetSize=%" PRIu64 "\n", (uint64_t)device.recommendedMaxWorkingSetSize);
        printf("gpuCoreCount=%lu\n", (unsigned long)((NSUInteger (*)(id, SEL))objc_msgSend)(device, @selector(gpuCoreCount)));
        printf("architecture=%s\n", architecture.UTF8String ?: "<nil>");
        printf("currentAllocatedSize before=%" PRIu64 " after=%" PRIu64 " released=%" PRIu64 "\n",
               before, after, released);
        if (!metal3 || !device.name.length || [architecture rangeOfString:@"nvk_"].location != NSNotFound ||
            after <= before || released >= after)
            fail("metadata or allocation ledger contract failed");
    }
    return 0;
}
