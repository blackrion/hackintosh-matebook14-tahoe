#import <CoreVideo/CoreVideo.h>
#import <Foundation/Foundation.h>
#import <IOSurface/IOSurface.h>
#import <Metal/Metal.h>
#include <dlfcn.h>
#include <stdint.h>
#include <stdio.h>

typedef void (*anv_xemtl_stats_fn)(uint64_t out[3]);

static IOSurfaceRef makeSurface(int w, int h) {
    NSDictionary *props = @{
        (id)kIOSurfaceWidth: @(w),
        (id)kIOSurfaceHeight: @(h),
        (id)kIOSurfaceBytesPerElement: @(4),
        (id)kIOSurfaceBytesPerRow: @(w * 4),
        (id)kIOSurfacePixelFormat: @(kCVPixelFormatType_32BGRA),
    };
    return IOSurfaceCreate((__bridge CFDictionaryRef)props);
}

int main(void) {
    @autoreleasepool {
        id<MTLDevice> dev = MTLCreateSystemDefaultDevice();
        if (!dev) {
            fprintf(stderr, "FAIL: MTLCreateSystemDefaultDevice returned nil\n");
            return 1;
        }
        printf("MTLDevice: %s (registryID=0x%llx)\n",
               dev.name.UTF8String, (unsigned long long)dev.registryID);

        NSError *err = nil;
        NSString *src =
            @"#include <metal_stdlib>\n"
             "using namespace metal;\n"
             "kernel void add1(device const uint *in [[buffer(0)]],\n"
             "                 device uint *out [[buffer(1)]],\n"
             "                 uint gid [[thread_position_in_grid]]) {\n"
             "    out[gid] = in[gid] + 1u;\n"
             "}\n";
        id<MTLLibrary> lib = [dev newLibraryWithSource:src options:nil error:&err];
        if (!lib) {
            fprintf(stderr, "FAIL: newLibraryWithSource: %s\n", err.localizedDescription.UTF8String);
            return 2;
        }
        id<MTLFunction> fn = [lib newFunctionWithName:@"add1"];
        id<MTLComputePipelineState> pso = [dev newComputePipelineStateWithFunction:fn error:&err];
        if (!pso) {
            fprintf(stderr, "FAIL: newComputePipelineState: %s\n", err.localizedDescription.UTF8String);
            return 3;
        }

        const NSUInteger N = 64;
        id<MTLBuffer> inBuf = [dev newBufferWithLength:N * sizeof(uint32_t) options:MTLResourceStorageModeShared];
        id<MTLBuffer> outBuf = [dev newBufferWithLength:N * sizeof(uint32_t) options:MTLResourceStorageModeShared];
        uint32_t *inp = (uint32_t *)inBuf.contents;
        uint32_t *outp = (uint32_t *)outBuf.contents;
        for (NSUInteger i = 0; i < N; i++) {
            inp[i] = (uint32_t)(1000 + i);
            outp[i] = 0xDEADBEEFu;
        }

        id<MTLCommandQueue> q = [dev newCommandQueue];
        id<MTLCommandBuffer> cb = [q commandBuffer];
        id<MTLComputeCommandEncoder> enc = [cb computeCommandEncoder];
        [enc setComputePipelineState:pso];
        [enc setBuffer:inBuf offset:0 atIndex:0];
        [enc setBuffer:outBuf offset:0 atIndex:1];
        [enc dispatchThreads:MTLSizeMake(N, 1, 1) threadsPerThreadgroup:MTLSizeMake(N, 1, 1)];
        [enc endEncoding];
        [cb commit];
        [cb waitUntilCompleted];

        if (cb.status != MTLCommandBufferStatusCompleted || cb.error) {
            fprintf(stderr, "FAIL: compute commandBuffer status=%ld err=%s\n",
                    (long)cb.status, cb.error ? cb.error.localizedDescription.UTF8String : "(none)");
            return 4;
        }

        int mismatches = 0;
        for (NSUInteger i = 0; i < N; i++) {
            uint32_t want = (uint32_t)(1000 + i + 1);
            if (outp[i] != want) mismatches++;
        }
        printf("Compute add1(64 lanes): mismatches=%d (in[0]=%u->out[0]=%u, in[63]=%u->out[63]=%u)\n",
               mismatches, inp[0], outp[0], inp[63], outp[63]);

        // Also exercise IOSurface-backed textures so 0033 explicit residency activates live
        MTLTextureDescriptor *td = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatBGRA8Unorm
                                                                                      width:64 height:64 mipmapped:NO];
        td.usage = MTLTextureUsageRenderTarget | MTLTextureUsageShaderRead;
        IOSurfaceRef s1 = makeSurface(64, 64);
        IOSurfaceRef s2 = makeSurface(64, 64);
        id<MTLTexture> t1 = [dev newTextureWithDescriptor:td iosurface:s1 plane:0];
        id<MTLTexture> t2 = [dev newTextureWithDescriptor:td iosurface:s2 plane:0];

        MTLRenderPassDescriptor *rpd = [MTLRenderPassDescriptor renderPassDescriptor];
        rpd.colorAttachments[0].texture = t1;
        rpd.colorAttachments[0].loadAction = MTLLoadActionClear;
        rpd.colorAttachments[0].storeAction = MTLStoreActionStore;
        rpd.colorAttachments[0].clearColor = MTLClearColorMake(0.25, 0.5, 0.75, 1.0);
        id<MTLCommandBuffer> cb2 = [q commandBuffer];
        id<MTLRenderCommandEncoder> renc = [cb2 renderCommandEncoderWithDescriptor:rpd];
        [renc endEncoding];
        [cb2 commit];
        [cb2 waitUntilCompleted];
        printf("IOSurface render clear: status=%ld err=%s (t1=%p t2=%p)\n",
               (long)cb2.status, cb2.error ? cb2.error.localizedDescription.UTF8String : "none",
               (__bridge void *)t1, (__bridge void *)t2);

        void *h = dlopen("/Library/GPUBundles/xemtl/libvulkan_intel.dylib", RTLD_NOLOAD | RTLD_LAZY);
        printf("libvulkan_intel.dylib RTLD_NOLOAD handle: %p\n", h);
        if (h) {
            void *p1 = dlsym(h, "anv_xemtl_memory_explicit");
            void *p2 = dlsym(h, "anv_xemtl_cmd_use_memory");
            void *p3 = dlsym(h, "anv_xemtl_cmd_exclusive");
            anv_xemtl_stats_fn stats_fn = (anv_xemtl_stats_fn)dlsym(h, "anv_xemtl_stats");
            printf("0033 symbols: explicit=%d use=%d exclusive=%d stats=%d\n",
                   p1 != NULL, p2 != NULL, p3 != NULL, stats_fn != NULL);
            if (stats_fn) {
                uint64_t st[3] = {0, 0, 0};
                stats_fn(st);
                printf("anv_xemtl_stats: marked=%llu declared_uses=%llu omitted_from_submits=%llu\n",
                       (unsigned long long)st[0], (unsigned long long)st[1], (unsigned long long)st[2]);
            }
        }
        CFRelease(s1);
        CFRelease(s2);
        return (mismatches || cb2.status != MTLCommandBufferStatusCompleted) ? 5 : 0;
    }
}
