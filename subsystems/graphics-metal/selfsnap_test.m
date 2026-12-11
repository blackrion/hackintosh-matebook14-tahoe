// selfsnap_test: load a given XeMTLDriver build directly (not the installed one) and check self-sampling semantics.
//   pass 1 clears a 64x64 target to red; pass 2 (load) samples its own target, so the plugin learns it is self-sampled;
//   pass 3 (load) draws out = 1 - sample(target), rebinds the target inside the same pass (must keep _snap),
//   and with barrier=1 issues consecutive RenderTargets barriers plus two subsequent load encoders hitting nvmtl_snap_current.
// Build: clang -fobjc-arc -framework Foundation -framework Metal -framework IOKit selfsnap_test.m -o selfsnap_test
// Run:   copy the installed /Library/GPUBundles/XeMTLDriver.bundle somewhere (the plugin needs its air-runtime/ next to
//        the binary), put the build under test in Contents/MacOS, then
//        XEMTL_VERBOSE=1 ./selfsnap_test <bundle>/Contents/MacOS/XeMTLDriver [barrier=1]   (or "system" for the installed one)
//        and read $TMPDIR/xemtl.log for "self-sampled target" / "texture barrier" lines.
// Bench: SELFSNAP_BENCH=200 [SELFSNAP_BENCH_W=3072 SELFSNAP_BENCH_H=2048] ./selfsnap_test ... prints the GPU-time
//        p50 of a self-sampling pass; SELFSNAP_STRICT=1 exits 5 when p50 > 5 ms (#38 acceptance).
#import <Foundation/Foundation.h>
#import <Metal/Metal.h>
#include <dlfcn.h>
#include <stdlib.h>
#include <IOKit/IOKitLib.h>
@interface MTLIOAccelDevice : NSObject
- (instancetype)initWithAcceleratorPort:(mach_port_t)port;
@end
static int is_red(const uint8_t *px)  { return px[2] > 200 && px[1] < 50 && px[0] < 50; }
static int is_cyan(const uint8_t *px) { return px[2] < 50 && px[1] > 200 && px[0] > 200; }
int main(int argc, char **argv) {
  @autoreleasepool {
    if (argc < 2) { fprintf(stderr, "usage: %s <XeMTLDriver>|system [barrier=1]\n", argv[0]); return 2; }
    const int barrier = argc > 2 ? atoi(argv[2]) : 1;
    id<MTLDevice> dev = nil;
    if (!strcmp(argv[1], "system")) dev = MTLCreateSystemDefaultDevice();
    else {
      if (!dlopen(argv[1], RTLD_NOW | RTLD_LOCAL)) { fprintf(stderr, "dlopen: %s\n", dlerror()); return 2; }
      Class cls = NSClassFromString(@"XeMTLDevice");
      io_service_t svc = IOServiceGetMatchingService(kIOMainPortDefault, IOServiceMatching("IOAccelerator"));
      if (!cls || !svc) { fprintf(stderr, "no XeMTLDevice class or no accelerator\n"); return 2; }
      dev = [[cls alloc] initWithAcceleratorPort:svc];
    }
    if (!dev) { fprintf(stderr, "device init failed\n"); return 2; }
    printf("device: %s\n", dev.name.UTF8String);
    NSString *src = @"#include <metal_stdlib>\nusing namespace metal;\n"
      "struct V { float4 p [[position]]; float2 uv; };\n"
      "vertex V vs(uint i [[vertex_id]]) { float2 q[3] = { float2(-1,-1), float2(3,-1), float2(-1,3) };"
      " V o; o.p = float4(q[i], 0, 1); o.uv = q[i] * float2(0.5, -0.5) + 0.5; return o; }\n"
      "fragment float4 inv(V in [[stage_in]], texture2d<float> t [[texture(0)]]) {"
      " constexpr sampler s(coord::normalized, filter::nearest); float4 c = t.sample(s, in.uv); return float4(1.0 - c.rgb, 1.0); }\n";
    NSError *err = nil;
    id<MTLLibrary> lib = [dev newLibraryWithSource:src options:nil error:&err];
    if (!lib) { fprintf(stderr, "library: %s\n", err.description.UTF8String); return 3; }
    MTLRenderPipelineDescriptor *pd = [MTLRenderPipelineDescriptor new];
    pd.vertexFunction = [lib newFunctionWithName:@"vs"]; pd.fragmentFunction = [lib newFunctionWithName:@"inv"];
    pd.colorAttachments[0].pixelFormat = MTLPixelFormatBGRA8Unorm;
    id<MTLRenderPipelineState> ps = [dev newRenderPipelineStateWithDescriptor:pd error:&err];
    if (!ps) { fprintf(stderr, "pipeline: %s\n", err.description.UTF8String); return 3; }

    // #38 acceptance benchmark: N self-sampling passes, report the p50 GPU time of one pass.
    const char *bench_env = getenv("SELFSNAP_BENCH");
    int bench = bench_env ? atoi(bench_env) : 0;
    if (bench > 0) {
        int bw = getenv("SELFSNAP_BENCH_W") ? atoi(getenv("SELFSNAP_BENCH_W")) : 3072;
        int bh = getenv("SELFSNAP_BENCH_H") ? atoi(getenv("SELFSNAP_BENCH_H")) : 2048;
        MTLTextureDescriptor *bd = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatBGRA8Unorm
                                                                                      width:(NSUInteger)bw height:(NSUInteger)bh mipmapped:NO];
        bd.usage = MTLTextureUsageRenderTarget | MTLTextureUsageShaderRead; bd.storageMode = MTLStorageModePrivate;
        id<MTLTexture> brt = [dev newTextureWithDescriptor:bd];
        if (!brt) { fprintf(stderr, "bench: cannot allocate %dx%d target\n", bw, bh); return 3; }
        id<MTLCommandQueue> q = [dev newCommandQueue];
        double *t = calloc((size_t)bench, sizeof(double));
        MTLRenderPassDescriptor *bp = [MTLRenderPassDescriptor new];
        bp.colorAttachments[0].texture = brt; bp.colorAttachments[0].loadAction = MTLLoadActionClear;
        bp.colorAttachments[0].clearColor = MTLClearColorMake(1, 0, 0, 1); bp.colorAttachments[0].storeAction = MTLStoreActionStore;
        for (int i = 0; i < bench; i++) {
            @autoreleasepool {
                id<MTLCommandBuffer> bcb = [q commandBuffer];
                [[bcb renderCommandEncoderWithDescriptor:bp] endEncoding];
                MTLRenderPassDescriptor *lp = [bp copy]; lp.colorAttachments[0].loadAction = MTLLoadActionLoad;
                id<MTLRenderCommandEncoder> e = [bcb renderCommandEncoderWithDescriptor:lp];
                [e setRenderPipelineState:ps]; [e setFragmentTexture:brt atIndex:0];
                [e drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:0 vertexCount:3];
                [e endEncoding]; [bcb commit]; [bcb waitUntilCompleted];
                t[i] = (bcb.GPUEndTime - bcb.GPUStartTime) * 1000.0;
            }
        }
        for (int i = 1; i < bench; i++) for (int j = i; j > 0 && t[j] < t[j-1]; j--) { double x = t[j]; t[j] = t[j-1]; t[j-1] = x; }
        double p50 = t[bench / 2], p90 = t[(bench * 9) / 10];
        printf("selfsnap bench: %d passes on %dx%d, GPU p50 %.2f ms, p90 %.2f ms%s\n", bench, bw, bh, p50, p90,
               p50 <= 5.0 ? " -> PASS (#38 <= 5 ms)" : " -> SLOW (#38 target <= 5 ms)");
        free(t);
        return (getenv("SELFSNAP_STRICT") && p50 > 5.0) ? 5 : 0;
    }
    MTLTextureDescriptor *td = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatBGRA8Unorm width:64 height:64 mipmapped:NO];
    td.usage = MTLTextureUsageRenderTarget | MTLTextureUsageShaderRead; td.storageMode = MTLStorageModePrivate;
    id<MTLTexture> rt = [dev newTextureWithDescriptor:td];
    id<MTLBuffer> rb = [dev newBufferWithLength:64 * 64 * 4 options:MTLResourceStorageModeShared];
    id<MTLCommandBuffer> cb = [[dev newCommandQueue] commandBuffer];
    MTLRenderPassDescriptor *clear = [MTLRenderPassDescriptor new];
    clear.colorAttachments[0].texture = rt; clear.colorAttachments[0].loadAction = MTLLoadActionClear;
    clear.colorAttachments[0].clearColor = MTLClearColorMake(1, 0, 0, 1); clear.colorAttachments[0].storeAction = MTLStoreActionStore;
    MTLRenderPassDescriptor *load = [clear copy]; load.colorAttachments[0].loadAction = MTLLoadActionLoad;
    [[cb renderCommandEncoderWithDescriptor:clear] endEncoding];                         // pass 1: red

    // pass 2: first self-sampling pass establishes _snap entry; restore red before pass 3
    {
      id<MTLRenderCommandEncoder> e2 = [cb renderCommandEncoderWithDescriptor:load];
      [e2 setRenderPipelineState:ps]; [e2 setFragmentTexture:rt atIndex:0];
      [e2 drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:0 vertexCount:3];
      [e2 endEncoding];
      [[cb renderCommandEncoderWithDescriptor:clear] endEncoding];
    }

    // pass 3: red -> draw (cyan) -> rebind rt without barrier (must keep reading red -> cyan) -> barrier -> draw (red)
    {
      id<MTLRenderCommandEncoder> e3 = [cb renderCommandEncoderWithDescriptor:load];
      [e3 setRenderPipelineState:ps]; [e3 setFragmentTexture:rt atIndex:0];
      [e3 drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:0 vertexCount:3];        // red -> cyan
      [e3 setFragmentTexture:rt atIndex:0];                                             // same-pass rebind after draw
      [e3 drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:0 vertexCount:3];        // must still read red -> cyan
      if (barrier) {
        [e3 memoryBarrierWithScope:MTLBarrierScopeRenderTargets afterStages:MTLRenderStageFragment beforeStages:MTLRenderStageFragment];
        [e3 setFragmentTexture:rt atIndex:0];                                           // rebind after barrier
        [e3 drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:0 vertexCount:3];      // cyan -> red
        // Sync red back into _snap with no follow-up draw so subsequent fresh encoders hit nvmtl_snap_current
        [e3 memoryBarrierWithScope:MTLBarrierScopeRenderTargets afterStages:MTLRenderStageFragment beforeStages:MTLRenderStageFragment];
      }
      [e3 endEncoding];
    }

    if (barrier) {
      // pass 4: fresh encoder (e4->_snap == nil) hitting nvmtl_snap_current(root, snap) == YES without drawing
      id<MTLRenderCommandEncoder> e4 = [cb renderCommandEncoderWithDescriptor:load];
      [e4 setRenderPipelineState:ps]; [e4 setFragmentTexture:rt atIndex:0];
      [e4 endEncoding];

      // pass 5: second fresh encoder hitting nvmtl_snap_current, then two barrier-separated scissor draws
      id<MTLRenderCommandEncoder> e5 = [cb renderCommandEncoderWithDescriptor:load];
      [e5 setRenderPipelineState:ps]; [e5 setFragmentTexture:rt atIndex:0];
      [e5 drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:0 vertexCount:3];        // red -> cyan everywhere
      [e5 memoryBarrierWithScope:MTLBarrierScopeRenderTargets afterStages:MTLRenderStageFragment beforeStages:MTLRenderStageFragment];
      [e5 setScissorRect:(MTLScissorRect){ 0, 0, 32, 32 }];
      [e5 drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:0 vertexCount:3];        // top-left -> red; bottom-right stays cyan
      [e5 memoryBarrierWithScope:MTLBarrierScopeRenderTargets afterStages:MTLRenderStageFragment beforeStages:MTLRenderStageFragment];
      [e5 setScissorRect:(MTLScissorRect){ 0, 0, 64, 64 }];
      [e5 drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:0 vertexCount:3];        // top-left red -> cyan, bottom-right cyan -> red
      [e5 endEncoding];
    }

    id<MTLBlitCommandEncoder> b = [cb blitCommandEncoder];
    [b copyFromTexture:rt sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0, 0, 0) sourceSize:MTLSizeMake(64, 64, 1)
              toBuffer:rb destinationOffset:0 destinationBytesPerRow:256 destinationBytesPerImage:256 * 64];
    [b endEncoding]; [cb commit]; [cb waitUntilCompleted];
    if (cb.status != MTLCommandBufferStatusCompleted) { fprintf(stderr, "command buffer status %ld\n", (long)cb.status); return 4; }
    const uint8_t *tl = (const uint8_t *)rb.contents + (8 * 64 + 8) * 4;
    const uint8_t *br = (const uint8_t *)rb.contents + (48 * 64 + 48) * 4;
    const int pass = barrier ? (is_cyan(tl) && is_red(br)) : is_cyan(br);
    printf("pixel TL BGRA %u %u %u %u, BR BGRA %u %u %u %u -> %s\n",
           tl[0], tl[1], tl[2], tl[3], br[0], br[1], br[2], br[3],
           pass ? (barrier ? "PASS (same-pass rebind + dual-encoder nvmtl_snap_current + scissor barrier OK)"
                           : "CYAN (no-barrier pass kept reading pass start across rebind)")
                : "FAIL");
    return pass ? 0 : 1;
  }
}
