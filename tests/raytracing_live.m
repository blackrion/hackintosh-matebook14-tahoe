// Build with clang -fobjc-arc -framework Foundation -framework IOKit -framework Metal.
// Pass an absolute path to a private bundle's Contents/MacOS/XeMTLDriver.
#import <Foundation/Foundation.h>
#import <Metal/Metal.h>
#import <IOKit/IOKitLib.h>
#import <objc/runtime.h>
#include <dlfcn.h>
#include <assert.h>

@interface MTLIOAccelDevice : NSObject
- (instancetype)initWithAcceleratorPort:(mach_port_t)port;
@end

static id<MTLDevice> device;
static id<MTLCommandQueue> queue;

static void finish(id<MTLCommandBuffer> cb) {
    [cb commit];
    [cb waitUntilCompleted];
    if (cb.status != MTLCommandBufferStatusCompleted) {
        NSLog(@"GPU error %@", cb.error);
        exit(1);
    }
}

static id<MTLAccelerationStructure> build(MTLAccelerationStructureDescriptor *desc,
                                           id<MTLAccelerationStructure> old) {
    MTLAccelerationStructureSizes sz = [device accelerationStructureSizesWithDescriptor:desc];
    id<MTLAccelerationStructure> dst = old ?: [device newAccelerationStructureWithSize:sz.accelerationStructureSize];
    id<MTLBuffer> scratch = [device newBufferWithLength:MAX(sz.buildScratchBufferSize, 256)
                                               options:MTLResourceStorageModePrivate];
    assert(dst && scratch && dst.size >= sz.accelerationStructureSize);
    id<MTLCommandBuffer> cb = [queue commandBuffer];
    id<MTLAccelerationStructureCommandEncoder> enc = [cb accelerationStructureCommandEncoder];
    [enc buildAccelerationStructure:dst descriptor:desc scratchBuffer:scratch scratchBufferOffset:0];
    [enc endEncoding];
    finish(cb);
    return dst;
}

static id<MTLComputePipelineState> makePipeline(BOOL instance, NSString *settings, BOOL facing) {
    NSString *src = [NSString stringWithFormat:
        @"#include <metal_stdlib>\nusing namespace metal; using namespace raytracing;\n"
         "kernel void probe(%@_acceleration_structure a [[buffer(7)]], device uint *out [[buffer(0)]],"
         " constant float *x [[buffer(2)]], uint i [[thread_position_in_grid]]) {"
         " ray r(float3(x[i],0,-2),float3(0,0,1));"
         " intersector<triangle_data%@> s; %@"
         " auto h = s.intersect(r,a);"
         " out[i] = h.type == intersection_type::triangle ? %@ : 0u; }",
        instance ? @"instance" : @"primitive", instance ? @", instancing" : @"", settings,
        facing ? @"(h.triangle_front_facing ? 1u : 2u)" : @"h.primitive_id + 1u"];
    MTLCompileOptions *opts = [MTLCompileOptions new];
    opts.languageVersion = MTLLanguageVersion3_0;
    NSError *err = nil;
    id<MTLLibrary> lib = [device newLibraryWithSource:src options:opts error:&err];
    if (!lib) { NSLog(@"compile %@", err); exit(1); }
    id<MTLComputePipelineState> ps = [device newComputePipelineStateWithFunction:[lib newFunctionWithName:@"probe"] error:&err];
    if (!ps) { NSLog(@"pipeline %@", err); exit(1); }
    return ps;
}

static id<MTLComputePipelineState> pipeline(BOOL instance, NSString *settings) {
    return makePipeline(instance, settings, NO);
}

static void check(const char *name, id<MTLComputePipelineState> ps, id<MTLAccelerationStructure> root,
                  id<MTLAccelerationStructure> child, float x0, float x1, uint32_t a, uint32_t b) {
    const float x[] = {x0, x1};
    id<MTLBuffer> out = [device newBufferWithLength:8 options:0];
    memset(out.contents, 0xff, 8); // a skipped dispatch must fail even for two misses
    id<MTLCommandBuffer> cb = [queue commandBuffer];
    id<MTLComputeCommandEncoder> enc = [cb computeCommandEncoder];
    [enc setComputePipelineState:ps];
    [enc setAccelerationStructure:root atBufferIndex:7];
    [enc setBuffer:out offset:0 atIndex:0];
    [enc setBytes:x length:sizeof x atIndex:2];
    if (child) [enc useResource:child usage:MTLResourceUsageRead];
    [enc dispatchThreads:MTLSizeMake(2,1,1) threadsPerThreadgroup:MTLSizeMake(2,1,1)];
    [enc endEncoding];
    finish(cb);
    const uint32_t *got = out.contents;
    printf("%s got %u,%u expected %u,%u\n", name, got[0], got[1], a, b);
    if (got[0] != a || got[1] != b) exit(1);
}

static void checkWinding(id<MTLAccelerationStructure> root, id<MTLAccelerationStructure> child) {
    BOOL instance = child != nil;
    float x = instance ? 10 : 0;
    for (NSString *order in @[@"clockwise", @"counterclockwise"]) {
        BOOL ccw = [order isEqualToString:@"counterclockwise"];
        NSString *settings = [NSString stringWithFormat:@"s.set_triangle_front_facing_winding(winding::%@);", order];
        NSString *label = [NSString stringWithFormat:@"%@ %@", instance ? @"instance" : @"direct", order];
        check([label stringByAppendingString:@" cull back"].UTF8String,
              pipeline(instance, [settings stringByAppendingString:@"s.set_triangle_cull_mode(triangle_cull_mode::back);"]),
              root, child, x, x + 4, ccw ? 1 : 0, ccw ? 0 : 2);
        check([label stringByAppendingString:@" cull front"].UTF8String,
              pipeline(instance, [settings stringByAppendingString:@"s.set_triangle_cull_mode(triangle_cull_mode::front);"]),
              root, child, x, x + 4, ccw ? 0 : 1, ccw ? 2 : 0);
        check([label stringByAppendingString:@" front_facing"].UTF8String,
              makePipeline(instance, settings, YES), root, child, x, x + 4, ccw ? 1 : 2, ccw ? 2 : 1);
    }
}

int main(int argc, char **argv) { @autoreleasepool {
    char path[PATH_MAX];
    if (argc != 2 || !realpath(argv[1], path) || !dlopen(path, RTLD_NOW | RTLD_LOCAL)) return 2;
    io_service_t svc = IOServiceGetMatchingService(kIOMainPortDefault, IOServiceMatching("IOAccelerator"));
    if (!svc) return 2;
    device = [[NSClassFromString(@"XeMTLDevice") alloc] initWithAcceleratorPort:svc];
    if (!device.supportsRaytracing || strcmp(path, class_getImageName([device class]))) return 2;
    printf("device image %s\n", path);
    queue = [device newCommandQueue];
    // Opposite windings. Rays travel in +Z, so the first triangle faces away.
    float v[] = {-1,-1,0, 1,-1,0, 0,1,0,  3,-1,0, 4,1,0, 5,-1,0};
    MTLAccelerationStructureTriangleGeometryDescriptor *g = [MTLAccelerationStructureTriangleGeometryDescriptor descriptor];
    g.vertexBuffer = [device newBufferWithBytes:v length:sizeof v options:0];
    g.vertexStride = 12;
    g.triangleCount = 2;
    MTLPrimitiveAccelerationStructureDescriptor *pd = [MTLPrimitiveAccelerationStructureDescriptor descriptor];
    pd.geometryDescriptors = @[g];
    id<MTLAccelerationStructure> blas = build(pd, nil);
    id<MTLComputePipelineState> direct = pipeline(NO, @"");
    check("hits", direct, blas, nil, 0, 4, 1, 2);
    check("misses", direct, blas, nil, -3, 2, 0, 0);
    check("cull back", pipeline(NO, @"s.set_triangle_cull_mode(triangle_cull_mode::back);"), blas, nil, 0, 4, 0, 2);
    check("cull front", pipeline(NO, @"s.set_triangle_cull_mode(triangle_cull_mode::front);"), blas, nil, 0, 4, 1, 0);

    MTLAccelerationStructureInstanceDescriptor entry = {0};
    entry.mask = 255;
    for (int i = 0; i < 3; ++i) entry.transformationMatrix.columns[i].elements[i] = 1;
    entry.transformationMatrix.columns[3].elements[0] = 10;
    MTLInstanceAccelerationStructureDescriptor *td = [MTLInstanceAccelerationStructureDescriptor descriptor];
    td.instancedAccelerationStructures = @[blas];
    td.instanceCount = 1;
    td.instanceDescriptorBuffer = [device newBufferWithBytes:&entry length:sizeof entry options:0];
    id<MTLAccelerationStructure> tlas = build(td, nil);
    id<MTLComputePipelineState> instanced = pipeline(YES, @"");
    check("translated TLAS", instanced, tlas, blas, 0, 14, 0, 2);
    check("instance cull", pipeline(YES, @"s.set_triangle_cull_mode(triangle_cull_mode::back);"),
          tlas, blas, 10, 14, 0, 2);
    checkWinding(blas, nil);
    checkWinding(tlas, blas);
    for (int i = 0; i < 18; i += 3) v[i] += 20;
    memcpy(g.vertexBuffer.contents, v, sizeof v);
    build(pd, blas);
    check("rebuilt BLAS", direct, blas, nil, 20, 0, 1, 0);
    entry.transformationMatrix.columns[3].elements[0] = -10;
    memcpy(td.instanceDescriptorBuffer.contents, &entry, sizeof entry);
    build(td, tlas);
    check("rebuilt TLAS", instanced, tlas, blas, 10, 34, 1, 0);
    return 0;
} }
