// Live GPU verification for XeMTLDriver:
//   usage: planar_gl_test <XeMTLDriver> | --planar-only
//   1. NV12 ('420v') 1920x1080 2-plane zero-copy IOSurface + CPU mutation clflushopt coherence
//   2. P010 ('x420') 1920x1080 2-plane zero-copy IOSurface sampling
//   3. AppleMetalOpenGLRenderer Intel provoking-vertex live patch (0x44 -> 0x4c; skipped in --planar-only)
//   (--planar-only uses MTLCreateSystemDefaultDevice() with no dlopen and verifies a single XeMTLDriver image)
#import <Foundation/Foundation.h>
#import <Metal/Metal.h>
#import <IOSurface/IOSurface.h>
#include <IOKit/IOKitLib.h>
#include <dlfcn.h>
#include <mach-o/dyld.h>
#include <mach-o/loader.h>
#include <mach-o/nlist.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

@interface MTLIOAccelDevice : NSObject
- (instancetype)initWithAcceleratorPort:(mach_port_t)port;
@end

static IOSurfaceRef make_planar_surface(uint32_t fmt, int w, int h, int bpe0, int bpe1) {
    int w1 = w / 2, h1 = h / 2;
    int bpr0 = ((w * bpe0) + 63) & ~63;
    int bpr1 = ((w1 * bpe1) + 63) & ~63;
    int sz0 = bpr0 * h;
    int off1 = (sz0 + 4095) & ~4095;
    int sz1 = bpr1 * h1;
    int total = (off1 + sz1 + 4095) & ~4095;
    NSDictionary *p0 = @{
        (id)kIOSurfacePlaneWidth: @(w),
        (id)kIOSurfacePlaneHeight: @(h),
        (id)kIOSurfacePlaneBytesPerRow: @(bpr0),
        (id)kIOSurfacePlaneBytesPerElement: @(bpe0),
        (id)kIOSurfacePlaneOffset: @(0),
        (id)kIOSurfacePlaneSize: @(sz0),
    };
    NSDictionary *p1 = @{
        (id)kIOSurfacePlaneWidth: @(w1),
        (id)kIOSurfacePlaneHeight: @(h1),
        (id)kIOSurfacePlaneBytesPerRow: @(bpr1),
        (id)kIOSurfacePlaneBytesPerElement: @(bpe1),
        (id)kIOSurfacePlaneOffset: @(off1),
        (id)kIOSurfacePlaneSize: @(sz1),
    };
    NSDictionary *props = @{
        (id)kIOSurfaceWidth: @(w),
        (id)kIOSurfaceHeight: @(h),
        (id)kIOSurfacePixelFormat: @(fmt),
        (id)kIOSurfaceAllocSize: @(total),
        (id)kIOSurfacePlaneInfo: @[p0, p1],
    };
    return IOSurfaceCreate((__bridge CFDictionaryRef)props);
}

static int lock_two_planes(IOSurfaceRef s, size_t min0, size_t min1,
                           uint8_t **p0, size_t *bpr0, uint8_t **p1, size_t *bpr1) {
    if (IOSurfaceGetPlaneCount(s) < 2 || IOSurfaceLock(s, 0, NULL) != kIOReturnSuccess) return -1;
    *p0 = IOSurfaceGetBaseAddressOfPlane(s, 0);
    *bpr0 = IOSurfaceGetBytesPerRowOfPlane(s, 0);
    *p1 = IOSurfaceGetBaseAddressOfPlane(s, 1);
    *bpr1 = IOSurfaceGetBytesPerRowOfPlane(s, 1);
    if (!*p0 || !*p1 || *bpr0 < min0 || *bpr1 < min1) { IOSurfaceUnlock(s, 0, NULL); return -1; }
    return 0;
}

static int fill_nv12(IOSurfaceRef s, uint8_t y, uint8_t u, uint8_t v) {
    uint8_t *yp = NULL, *uvp = NULL;
    size_t y_bpr = 0, uv_bpr = 0;
    if (lock_two_planes(s, 1920, 960 * 2, &yp, &y_bpr, &uvp, &uv_bpr) != 0) return -1;
    for (int r = 0; r < 1080; r++) memset(yp + r * y_bpr, y, 1920);
    for (int r = 0; r < 540; r++) for (int c = 0; c < 960; c++) { uvp[r * uv_bpr + c * 2] = u; uvp[r * uv_bpr + c * 2 + 1] = v; }
    return IOSurfaceUnlock(s, 0, NULL) == kIOReturnSuccess ? 0 : -1;
}

static uint8_t *find_local_sym(const struct mach_header_64 *mh, const char *name) {
    const struct load_command *lc = (const struct load_command *)(mh + 1);
    const struct segment_command_64 *text = NULL, *linkedit = NULL;
    const struct symtab_command *st = NULL;
    for (uint32_t i = 0; i < mh->ncmds; i++, lc = (const struct load_command *)((const char *)lc + lc->cmdsize)) {
        if (lc->cmd == LC_SEGMENT_64) {
            const struct segment_command_64 *sg = (const struct segment_command_64 *)lc;
            if (!strcmp(sg->segname, SEG_TEXT)) text = sg;
            else if (!strcmp(sg->segname, SEG_LINKEDIT)) linkedit = sg;
        } else if (lc->cmd == LC_SYMTAB) st = (const struct symtab_command *)lc;
    }
    if (!text || !linkedit || !st) return NULL;
    intptr_t slide = (intptr_t)mh - (intptr_t)text->vmaddr;
    const char *base = (const char *)(slide + linkedit->vmaddr - linkedit->fileoff);
    const struct nlist_64 *sym = (const struct nlist_64 *)(base + st->symoff);
    const char *strs = base + st->stroff;
    for (uint32_t i = 0; i < st->nsyms; i++) {
        if (!(sym[i].n_type & N_STAB) && sym[i].n_value && !strcmp(strs + sym[i].n_un.n_strx, name))
            return (uint8_t *)(sym[i].n_value + slide);
    }
    return NULL;
}

static int sample_two_planes(id<MTLDevice> dev, id<MTLCommandQueue> q, id<MTLRenderPipelineState> ps,
                             id<MTLTexture> t0, id<MTLTexture> t1, uint8_t out_rgba[4]) {
    MTLTextureDescriptor *od = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA8Unorm
                                                                                  width:4 height:4 mipmapped:NO];
    od.usage = MTLTextureUsageRenderTarget;
    od.storageMode = MTLStorageModeShared;
    id<MTLTexture> rt = [dev newTextureWithDescriptor:od];
    if (!rt) return -1;
    MTLRenderPassDescriptor *rp = [MTLRenderPassDescriptor new];
    rp.colorAttachments[0].texture = rt;
    rp.colorAttachments[0].loadAction = MTLLoadActionClear;
    rp.colorAttachments[0].clearColor = MTLClearColorMake(0, 0, 0, 1);
    rp.colorAttachments[0].storeAction = MTLStoreActionStore;
    id<MTLCommandBuffer> cb = [q commandBuffer];
    if (!cb) { fprintf(stderr, "commandBuffer nil\n"); return -1; }
    id<MTLRenderCommandEncoder> enc = [cb renderCommandEncoderWithDescriptor:rp];
    if (!enc) { fprintf(stderr, "renderCommandEncoder nil\n"); return -1; }
    [enc setRenderPipelineState:ps];
    [enc setFragmentTexture:t0 atIndex:0];
    [enc setFragmentTexture:t1 atIndex:1];
    [enc drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:0 vertexCount:3];
    [enc endEncoding];
    [cb commit];
    [cb waitUntilCompleted];
    if (cb.error) { fprintf(stderr, "cb error: %s\n", cb.error.description.UTF8String); return -2; }
    uint8_t px[4 * 4 * 4] = {0};
    [rt getBytes:px bytesPerRow:16 fromRegion:MTLRegionMake2D(0, 0, 4, 4) mipmapLevel:0];
    memcpy(out_rgba, px + 4 * 5, 4); // center pixel (1,1)
    return 0;
}

static int check_single_xemtl_image(const char *stage) {
    uint32_t count = 0;
    for (uint32_t i = 0; i < _dyld_image_count(); i++) {
        const char *name = _dyld_get_image_name(i);
        if (!name) continue;
        const char *slash = strrchr(name, '/');
        const char *base = slash ? slash + 1 : name;
        if (!strcmp(base, "XeMTLDriver")) count++;
    }
    if (count != 1) {
        fprintf(stderr, "expected 1 XeMTLDriver image (%s), found %u\n", stage, (unsigned)count);
        return -1;
    }
    return 0;
}

int main(int argc, char **argv) {
    @autoreleasepool {
        if (argc != 2 || !argv[1][0]) {
            fprintf(stderr, "usage: %s <XeMTLDriver> | --planar-only\n", argv[0]);
            return 2;
        }
        int planar_only = !strcmp(argv[1], "--planar-only");
        if (!planar_only && argv[1][0] == '-') {
            fprintf(stderr, "usage: %s <XeMTLDriver> | --planar-only\n", argv[0]);
            return 2;
        }
        id<MTLDevice> dev = nil;
        if (planar_only) {
            dev = MTLCreateSystemDefaultDevice();
            Class cls = NSClassFromString(@"XeMTLDevice");
            if (!dev || !cls || ![dev isKindOfClass:cls]) {
                fprintf(stderr, "default Metal device is not XeMTLDevice (%s)\n",
                        dev ? (NSStringFromClass([dev class]).UTF8String ?: "unknown") : "nil");
                return 2;
            }
            if (check_single_xemtl_image("pre-planar") != 0) return 2;
        } else {
            if (!dlopen(argv[1], RTLD_NOW | RTLD_LOCAL)) {
                fprintf(stderr, "dlopen failed: %s\n", dlerror());
                return 2;
            }
            Class cls = NSClassFromString(@"XeMTLDevice");
            io_service_t svc = IOServiceGetMatchingService(kIOMainPortDefault, IOServiceMatching("IOAccelerator"));
            if (!cls || !svc) { if (svc) IOObjectRelease(svc); fprintf(stderr, "no XeMTLDevice or IOAccelerator\n"); return 2; }
            dev = [[cls alloc] initWithAcceleratorPort:svc];
            IOObjectRelease(svc);
            if (!dev) { fprintf(stderr, "device init failed\n"); return 2; }
        }
        printf("device: %s\n", dev.name.UTF8String);

        NSString *src = @"#include <metal_stdlib>\nusing namespace metal;\n"
            "struct V { float4 p [[position]]; float2 uv; };\n"
            "vertex V vs(uint i [[vertex_id]]) { float2 q[3] = { float2(-1,-1), float2(3,-1), float2(-1,3) };"
            " V o; o.p = float4(q[i], 0, 1); o.uv = float2(0.5, 0.5); return o; }\n"
            "fragment float4 fs(V in [[stage_in]], texture2d<float> y [[texture(0)]], texture2d<float> uv [[texture(1)]]) {"
            " constexpr sampler s(coord::normalized, filter::nearest);"
            " float py = y.sample(s, in.uv).r; float2 puv = uv.sample(s, in.uv).rg;"
            " return float4(py, puv.x, puv.y, 1.0); }\n";
        NSError *err = nil;
        id<MTLLibrary> lib = [dev newLibraryWithSource:src options:nil error:&err];
        if (!lib) { fprintf(stderr, "lib: %s\n", err.description.UTF8String); return 3; }
        MTLRenderPipelineDescriptor *pd = [MTLRenderPipelineDescriptor new];
        pd.vertexFunction = [lib newFunctionWithName:@"vs"];
        pd.fragmentFunction = [lib newFunctionWithName:@"fs"];
        pd.colorAttachments[0].pixelFormat = MTLPixelFormatRGBA8Unorm;
        id<MTLRenderPipelineState> ps = [dev newRenderPipelineStateWithDescriptor:pd error:&err];
        if (!ps) { fprintf(stderr, "pso: %s\n", err.description.UTF8String); return 3; }
        id<MTLCommandQueue> q = [dev newCommandQueue];
        if (!q) { fprintf(stderr, "commandQueue nil\n"); return 3; }

        // --- Test 1: NV12 ('420v') 1920x1080 ---
        IOSurfaceRef nv12 = make_planar_surface('420v', 1920, 1080, 1, 2);
        if (!nv12) { fprintf(stderr, "NV12 IOSurfaceCreate failed\n"); return 4; }
        if (fill_nv12(nv12, 0x40, 0x80, 0xC0) != 0) { fprintf(stderr, "NV12 fill 1 failed\n"); CFRelease(nv12); return 4; }

        MTLTextureDescriptor *dY = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatR8Unorm width:1920 height:1080 mipmapped:NO];
        dY.usage = MTLTextureUsageShaderRead;
        MTLTextureDescriptor *dUV = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRG8Unorm width:960 height:540 mipmapped:NO];
        dUV.usage = MTLTextureUsageShaderRead;
        id<MTLTexture> tY = [dev newTextureWithDescriptor:dY iosurface:nv12 plane:0];
        id<MTLTexture> tUV = [dev newTextureWithDescriptor:dUV iosurface:nv12 plane:1];
        if (!tY || !tUV) { fprintf(stderr, "NV12 textures nil\n"); return 4; }
        uint8_t px[4] = {0};
        if (sample_two_planes(dev, q, ps, tY, tUV, px) != 0) return 4;
        printf("NV12 pass 1 (expect 0x40 0x80 0xC0): got 0x%02X 0x%02X 0x%02X\n", px[0], px[1], px[2]);
        if (abs((int)px[0] - 0x40) > 1 || abs((int)px[1] - 0x80) > 1 || abs((int)px[2] - 0xC0) > 1) return 4;

        // Mutate CPU contents & bump IOSurface seed -> verifies clflushopt coherence
        if (fill_nv12(nv12, 0xAA, 0x33, 0x77) != 0) { fprintf(stderr, "NV12 fill 2 failed\n"); CFRelease(nv12); return 5; }
        if (sample_two_planes(dev, q, ps, tY, tUV, px) != 0) return 5;
        printf("NV12 pass 2 after CPU write (expect 0xAA 0x33 0x77): got 0x%02X 0x%02X 0x%02X\n", px[0], px[1], px[2]);
        if (abs((int)px[0] - 0xAA) > 1 || abs((int)px[1] - 0x33) > 1 || abs((int)px[2] - 0x77) > 1) return 5;
        CFRelease(nv12);

        // --- Test 2: P010 ('x420') 1920x1080 10-bit HDR ---
        IOSurfaceRef p010 = make_planar_surface('x420', 1920, 1080, 2, 4);
        if (!p010) { fprintf(stderr, "P010 IOSurfaceCreate failed\n"); return 6; }
        uint8_t *py16 = NULL, *puv16 = NULL;
        size_t py_bpr = 0, puv_bpr = 0;
        if (lock_two_planes(p010, 1920 * 2, 960 * 4, &py16, &py_bpr, &puv16, &puv_bpr) != 0) { fprintf(stderr, "P010 lock/plane invalid\n"); CFRelease(p010); return 6; }
        for (int r = 0; r < 1080; r++) {
            uint16_t *rowp = (uint16_t *)(py16 + r * py_bpr);
            for (int c = 0; c < 1920; c++) rowp[c] = 0x6000;
        }
        for (int r = 0; r < 540; r++) {
            uint16_t *rowp = (uint16_t *)(puv16 + r * puv_bpr);
            for (int c = 0; c < 960; c++) { rowp[c * 2] = 0x9000; rowp[c * 2 + 1] = 0xE000; }
        }
        if (IOSurfaceUnlock(p010, 0, NULL) != kIOReturnSuccess) { fprintf(stderr, "P010 IOSurfaceUnlock failed\n"); CFRelease(p010); return 6; }

        MTLTextureDescriptor *dY16 = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatR16Unorm width:1920 height:1080 mipmapped:NO];
        dY16.usage = MTLTextureUsageShaderRead;
        MTLTextureDescriptor *dUV16 = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRG16Unorm width:960 height:540 mipmapped:NO];
        dUV16.usage = MTLTextureUsageShaderRead;
        id<MTLTexture> tY16 = [dev newTextureWithDescriptor:dY16 iosurface:p010 plane:0];
        id<MTLTexture> tUV16 = [dev newTextureWithDescriptor:dUV16 iosurface:p010 plane:1];
        if (!tY16 || !tUV16) { fprintf(stderr, "P010 textures nil\n"); return 6; }
        if (sample_two_planes(dev, q, ps, tY16, tUV16, px) != 0) return 6;
        printf("P010 pass 1 (expect ~0x60 0x90 0xE0): got 0x%02X 0x%02X 0x%02X\n", px[0], px[1], px[2]);
        if (abs((int)px[0] - 0x60) > 2 || abs((int)px[1] - 0x90) > 2 || abs((int)px[2] - 0xE0) > 2) return 6;
        CFRelease(p010);
        if (planar_only) {
            if (check_single_xemtl_image("post-planar") != 0) return 2;
            printf("PLANAR_ONLY_PASS\n");
            return 0;
        }

        // --- Test 3: Intel GL Provoking Vertex live patch ---
        const char *gl_path = "/System/Library/Extensions/AppleMetalOpenGLRenderer.bundle/Contents/MacOS/AppleMetalOpenGLRenderer";
        void *glh = dlopen(gl_path, RTLD_NOW | RTLD_LOCAL);
        if (!glh) { fprintf(stderr, "dlopen AppleMetalOpenGLRenderer failed: %s\n", dlerror()); return 7; }
        uint8_t *intel_caps = NULL;
        for (uint32_t i = 0; i < _dyld_image_count(); i++) {
            const char *name = _dyld_get_image_name(i);
            if (name && strstr(name, "AppleMetalOpenGLRenderer")) {
                intel_caps = find_local_sym((const struct mach_header_64 *)_dyld_get_image_header(i),
                                            "__ZZN12GLDDeviceRec19initWithDisplayMaskEjE5intel");
                break;
            }
        }
        if (!intel_caps) { fprintf(stderr, "could not locate Intel GL caps symbol\n"); return 7; }
        printf("AppleMetalOpenGLRenderer Intel caps[0]: 0x%02x (expect 0x4c = 0x44 | 0x08 PROVOKING_VERTEX)\n", intel_caps[0]);
        if ((intel_caps[0] & 0x08) == 0) { fprintf(stderr, "FAIL: Intel GL provoking vertex bit not set!\n"); return 7; }

        printf("ALL_TESTS_PASSED\n");
        return 0;
    }
}
