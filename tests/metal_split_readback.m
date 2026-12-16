// Device-only regression for the XeMTL candidate. See the graphics slices README.
// This loads exactly the named local build in this process. No system registration.
#import <Foundation/Foundation.h>
#import <IOKit/IOKitLib.h>
#import <Metal/Metal.h>
#import <objc/runtime.h>
#include <dlfcn.h>
#include <math.h>
#include <stdio.h>
#include <string.h>

@interface MTLIOAccelDevice : NSObject
- (instancetype)initWithAcceleratorPort:(mach_port_t)port;
@end

enum { Width = 256, Height = 64, RowBytes = Width * 4 };
static NSString *const Shaders =
    @"#include <metal_stdlib>\nusing namespace metal;\n"
    @"vertex float4 vs(uint i [[vertex_id]]) {"
    @"  float2 v[6]={{6,62},{234,62},{234,6},{6,62},{234,6},{6,6}};"
    @"  return float4(v[i]*float2(1./128,-1./32)+float2(-1,1),.5,1);"
    @"}"
    @"fragment float4 fs() {return float4(1,0,0,1);}";

static id<MTLTexture> texture(id<MTLDevice> device, MTLPixelFormat format, NSUInteger samples) {
    MTLTextureDescriptor *d = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:format
        width:Width height:Height mipmapped:NO];
    d.storageMode = MTLStorageModePrivate;
    d.usage = MTLTextureUsageRenderTarget;
    d.textureType = samples == 1 ? MTLTextureType2D : MTLTextureType2DMultisample;
    d.sampleCount = samples;
    return [device newTextureWithDescriptor:d];
}

static BOOL complete(id<MTLCommandBuffer> buffer) {
    [buffer commit];
    [buffer waitUntilCompleted];
    if (buffer.status == MTLCommandBufferStatusCompleted && !buffer.error) return YES;
    NSLog(@"Command failed: %@", buffer.error);
    return NO;
}

// Write a nontrivial stencil value in a triangle, then use it to clip a rectangle.
// With strict depth comparison the second draw must fail even inside the mask.
static NSData *render(id<MTLCommandQueue> queue, id<MTLLibrary> library,
                      NSUInteger samples, BOOL separate, BOOL carry, BOOL rejectDepth) {
    id<MTLDevice> device = queue.device;
    MTLPixelFormat df = separate ? MTLPixelFormatDepth32Float : MTLPixelFormatDepth32Float_Stencil8;
    MTLPixelFormat sf = separate ? MTLPixelFormatStencil8 : df;
    id<MTLTexture> depth = texture(device, df, samples);
    id<MTLTexture> stencil = separate ? texture(device, sf, samples) : depth;
    id<MTLTexture> out = texture(device, MTLPixelFormatBGRA8Unorm, 1);
    id<MTLTexture> color = samples == 1 ? out : texture(device, MTLPixelFormatBGRA8Unorm, samples);
    if (!depth || !stencil || !color || !out) return nil;

    MTLRenderPassDescriptor *pass = [MTLRenderPassDescriptor new];
    pass.colorAttachments[0].texture = color;
    pass.colorAttachments[0].loadAction = MTLLoadActionClear;
    pass.colorAttachments[0].clearColor = MTLClearColorMake(0, 0, 0, 1);
    pass.colorAttachments[0].storeAction = samples == 1 ? MTLStoreActionStore : MTLStoreActionMultisampleResolve;
    if (samples != 1) pass.colorAttachments[0].resolveTexture = out;
    pass.depthAttachment.texture = depth;
    pass.stencilAttachment.texture = stencil;
    pass.depthAttachment.clearDepth = 0;
    pass.stencilAttachment.clearStencil = 0;
    pass.depthAttachment.loadAction = pass.stencilAttachment.loadAction = MTLLoadActionClear;
    pass.depthAttachment.storeAction = pass.stencilAttachment.storeAction =
        carry ? MTLStoreActionStore : MTLStoreActionDontCare;

    MTLRenderPipelineDescriptor *p = [MTLRenderPipelineDescriptor new];
    p.vertexFunction = [library newFunctionWithName:@"vs"];
    p.fragmentFunction = [library newFunctionWithName:@"fs"];
    p.depthAttachmentPixelFormat = df;
    p.stencilAttachmentPixelFormat = sf;
    p.rasterSampleCount = samples;
    p.colorAttachments[0].pixelFormat = MTLPixelFormatBGRA8Unorm;
    id<MTLCommandBuffer> cb = [queue commandBuffer];
    id<MTLRenderCommandEncoder> enc = [cb renderCommandEncoderWithDescriptor:pass];
    for (int draw = 0; draw < 2; ++draw) {
        if (draw && carry) {
            [enc endEncoding];
            if (!complete(cb)) return nil;
            pass.depthAttachment.loadAction = pass.stencilAttachment.loadAction = MTLLoadActionLoad;
            pass.depthAttachment.storeAction = pass.stencilAttachment.storeAction = MTLStoreActionDontCare;
            cb = [queue commandBuffer];
            enc = [cb renderCommandEncoderWithDescriptor:pass];
        }
        if (!enc) return nil;
        p.colorAttachments[0].writeMask = draw ? MTLColorWriteMaskAll : MTLColorWriteMaskNone;
        NSError *error = nil;
        id<MTLRenderPipelineState> pipeline = [device newRenderPipelineStateWithDescriptor:p error:&error];
        if (!pipeline) { NSLog(@"Pipeline failed: %@", error); return nil; }
        MTLStencilDescriptor *s = [MTLStencilDescriptor new];
        s.stencilCompareFunction = draw ? MTLCompareFunctionEqual : MTLCompareFunctionAlways;
        s.depthStencilPassOperation = draw ? MTLStencilOperationKeep : MTLStencilOperationReplace;
        MTLDepthStencilDescriptor *ds = [MTLDepthStencilDescriptor new];
        ds.depthCompareFunction = draw && rejectDepth ? MTLCompareFunctionGreater : MTLCompareFunctionGreaterEqual;
        ds.depthWriteEnabled = !draw;
        ds.frontFaceStencil = ds.backFaceStencil = s;
        id<MTLDepthStencilState> state = [device newDepthStencilStateWithDescriptor:ds];
        if (!state) return nil;
        [enc setStencilReferenceValue:0xa5];
        [enc setDepthStencilState:state];
        [enc setRenderPipelineState:pipeline];
        [enc drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:0 vertexCount:draw ? 6 : 3];
    }
    [enc endEncoding];
    id<MTLBuffer> bytes = [device newBufferWithLength:Height * RowBytes options:MTLResourceStorageModeShared];
    id<MTLBlitCommandEncoder> blit = [cb blitCommandEncoder];
    if (!blit || !bytes) return nil;
    [blit copyFromTexture:out sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0,0,0)
        sourceSize:MTLSizeMake(Width,Height,1) toBuffer:bytes destinationOffset:0
        destinationBytesPerRow:RowBytes destinationBytesPerImage:RowBytes * Height];
    [blit endEncoding];
    if (!complete(cb) || !bytes.contents) return nil;
    return [NSData dataWithBytes:bytes.contents length:Height * RowBytes];
}

static int wrongPixels(NSData *image, BOOL rejectDepth) {
    const uint8_t *pixels = image.bytes;
    int bad = 0;
    for (int y = 0; y < Height; ++y) for (int x = 0; x < Width; ++x) {
        double edge = 62.0 - (x + 0.5 - 6) * 56 / 228;
        // Coverage on the diagonal is checked separately by the full-image comparison.
        if (!rejectDepth && fabs(y + 0.5 - edge) < 1) continue;
        BOOL red = !rejectDepth && x >= 6 && x < 234 && y < 62 && y + 0.5 > edge;
        const uint8_t *px = pixels + y * RowBytes + 4 * x;
        if (px[0] || px[1] || px[2] != (red ? 255 : 0) || px[3] != 255) ++bad;
    }
    return bad;
}

int main(int argc, char **argv) { @autoreleasepool {
    if (argc != 2 || argv[1][0] != '/' || !dlopen(argv[1], RTLD_NOW | RTLD_LOCAL)) return 2;
    Class cls = NSClassFromString(@"XeMTLDevice");
    const char *image = cls ? class_getImageName(cls) : NULL;
    if (!image || strcmp(image, argv[1])) return 3;
    io_service_t svc = IOServiceGetMatchingService(kIOMainPortDefault, IOServiceMatching("IOAccelerator"));
    if (!svc) return 4;
    id<MTLDevice> device = [[cls alloc] initWithAcceleratorPort:svc];
    IOObjectRelease(svc);
    id<MTLCommandQueue> queue = [device newCommandQueue];
    if (!device || !queue) return 5;
    NSError *error = nil;
    id<MTLLibrary> lib = [device newLibraryWithSource:Shaders options:nil error:&error];
    if (!lib) { NSLog(@"Library failed: %@", error); return 6; }
    int failures = 0;
    for (NSUInteger n = 1; n <= 4; n *= 4) for (int carry = 0; carry <= 1; ++carry)
        for (int reject = 0; reject <= 1; ++reject) { @autoreleasepool {
            NSData *packed = render(queue, lib, n, NO, carry, reject);
            NSData *split = render(queue, lib, n, YES, carry, reject);
            if (!packed || !split) return 7;
            int a = wrongPixels(packed, reject), b = wrongPixels(split, reject);
            BOOL same = [packed isEqualToData:split];
            printf("samples=%lu carry=%d reject=%d packedBad=%d splitBad=%d allBytesEqual=%d\n",
                   (unsigned long)n, carry, reject, a, b, same);
            if (a || b || !same) ++failures;
        }}
    return failures ? 1 : 0;
}}
