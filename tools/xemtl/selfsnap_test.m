// selfsnap_test: load a given XeMTLDriver build directly (not the installed one) and check self-sampling semantics.
//   pass 1 clears a 64x64 target to red; pass 2 (load) samples its own target, so the plugin learns it is self-sampled;
//   pass 3 (load) draws out = 1 - sample(target) twice.  With a texture barrier between the draws Apple semantics give
//   red -> cyan -> red; without one the second draw reads the pass start and gives cyan.
// Build: clang -fobjc-arc -framework Foundation -framework Metal -framework IOKit selfsnap_test.m -o selfsnap_test
// Run:   copy the installed /Library/GPUBundles/XeMTLDriver.bundle somewhere (the plugin needs its air-runtime/ next to
//        the binary), put the build under test in Contents/MacOS, then
//        XEMTL_VERBOSE=1 ./selfsnap_test <bundle>/Contents/MacOS/XeMTLDriver [barrier=1]   (or "system" for the installed one)
//        and read $TMPDIR/xemtl.log for "self-sampled target" / "texture barrier" lines.
#import <Foundation/Foundation.h>
#import <Metal/Metal.h>
#include <dlfcn.h>
#include <IOKit/IOKitLib.h>
@interface MTLIOAccelDevice : NSObject
- (instancetype)initWithAcceleratorPort:(mach_port_t)port;
@end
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
    for (int pass = 2; pass <= 3; pass++) {
      id<MTLRenderCommandEncoder> e = [cb renderCommandEncoderWithDescriptor:load];
      [e setRenderPipelineState:ps]; [e setFragmentTexture:rt atIndex:0];
      [e drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:0 vertexCount:3];
      if (pass == 3) {
        if (barrier) [e memoryBarrierWithScope:MTLBarrierScopeRenderTargets afterStages:MTLRenderStageFragment beforeStages:MTLRenderStageFragment];
        [e drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:0 vertexCount:3];
      }
      [e endEncoding];
      if (pass == 2) [[cb renderCommandEncoderWithDescriptor:clear] endEncoding];        // back to red for pass 3
    }
    id<MTLBlitCommandEncoder> b = [cb blitCommandEncoder];
    [b copyFromTexture:rt sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0, 0, 0) sourceSize:MTLSizeMake(64, 64, 1)
              toBuffer:rb destinationOffset:0 destinationBytesPerRow:256 destinationBytesPerImage:256 * 64];
    [b endEncoding]; [cb commit]; [cb waitUntilCompleted];
    if (cb.status != MTLCommandBufferStatusCompleted) { fprintf(stderr, "command buffer status %ld\n", (long)cb.status); return 4; }
    const uint8_t *px = (const uint8_t *)rb.contents + (32 * 64 + 32) * 4;   // BGRA
    const int red = px[2] > 200 && px[1] < 50 && px[0] < 50, cyan = px[2] < 50 && px[1] > 200 && px[0] > 200;
    printf("pixel BGRA %u %u %u %u -> %s\n", px[0], px[1], px[2], px[3],
           red ? "RED (barrier honoured)" : cyan ? "CYAN (second draw read the pass start)" : "OTHER");
    return (barrier ? red : cyan) ? 0 : 1;
  }
}
