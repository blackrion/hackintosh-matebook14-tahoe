// Local integration test. Use a trusted standalone XeMTLDriver binary in
// its bundle, or "system" for the default Metal device.
#import <Foundation/Foundation.h>
#import <IOKit/IOKitLib.h>
#import <Metal/Metal.h>
#import <objc/runtime.h>
#include <dlfcn.h>
#include <stdatomic.h>
#include <stdio.h>
#include <time.h>

@interface MTLIOAccelDevice : NSObject
- (instancetype)initWithAcceleratorPort:(mach_port_t)port;
@end

static id<MTLDevice> device(const char *driver) {
    if (!strcmp(driver, "system")) return MTLCreateSystemDefaultDevice();
    if (!dlopen(driver, RTLD_NOW | RTLD_LOCAL)) {
        fprintf(stderr, "dlopen: %s\n", dlerror());
        return nil;
    }
    Class cls = NSClassFromString(@"XeMTLDevice");
    if (!cls || strcmp(class_getImageName(cls), driver)) return nil;
    io_service_t svc = IOServiceGetMatchingService(kIOMainPortDefault, IOServiceMatching("NMXAccel"));
    if (!svc) return nil;
    id dev = [[cls alloc] initWithAcceleratorPort:svc];
    IOObjectRelease(svc);
    return dev;
}

static double millis(void) {
    return clock_gettime_nsec_np(CLOCK_UPTIME_RAW) * 1e-6;
}

static atomic_uint callbacks, onMain;
static void noteCallback(void) {
    atomic_fetch_add(&callbacks, 1);
    if (NSThread.isMainThread) atomic_fetch_add(&onMain, 1);
}

static BOOL waitFor(dispatch_semaphore_t done) {
    return dispatch_semaphore_wait(done, dispatch_time(DISPATCH_TIME_NOW, 30LL * NSEC_PER_SEC)) == 0;
}

static BOOL readback(id<MTLDevice> dev, id<MTLFunction> f, uint32_t value) {
    if (!f) return NO;
    NSError *error = nil;
    id<MTLComputePipelineState> ps = [dev newComputePipelineStateWithFunction:f error:&error];
    if (!ps) {
        fprintf(stderr, "pipeline: %s\n", error.localizedDescription.UTF8String);
        return NO;
    }
    id<MTLCommandQueue> q = [dev newCommandQueue];
    id<MTLBuffer> buf = [dev newBufferWithLength:sizeof(uint32_t) options:MTLResourceStorageModeShared];
    if (!buf.contents || !q) return NO;
    *(uint32_t *)buf.contents = 0;
    id<MTLCommandBuffer> cb = [q commandBuffer];
    id<MTLComputeCommandEncoder> enc = [cb computeCommandEncoder];
    [enc setComputePipelineState:ps];
    [enc setBuffer:buf offset:0 atIndex:0];
    [enc dispatchThreadgroups:MTLSizeMake(1,1,1) threadsPerThreadgroup:MTLSizeMake(1,1,1)];
    [enc endEncoding];
    [cb commit];
    [cb waitUntilCompleted];
    printf("readback=%u expected=%u status=%lu\n", *(uint32_t *)buf.contents, value, (unsigned long)cb.status);
    return cb.status == MTLCommandBufferStatusCompleted && *(uint32_t *)buf.contents == value;
}

int main(int argc, char **argv) { @autoreleasepool {
    if (argc != 2) return 2;
    id<MTLDevice> dev = device(argv[1]);
    if (!dev) return 3;
    dispatch_semaphore_t done = dispatch_semaphore_create(0);
    NSMutableString *src = [@"#include <metal_stdlib>\nusing namespace metal;\n"
        "constant uint factor [[function_constant(0)]];\n"
        "kernel void product(device uint *dst [[buffer(0)]]) { *dst = factor * BIAS; }" mutableCopy];
    MTLCompileOptions *opt = [MTLCompileOptions new];
    opt.preprocessorMacros = @{@"BIAS": @7};
    __block id<MTLLibrary> lib = nil;
    double start = millis();
    [dev newLibraryWithSource:src options:opt completionHandler:^(id<MTLLibrary> l, NSError *e) {
        noteCallback();
        if (!l) fprintf(stderr, "compile: %s\n", e.localizedDescription.UTF8String);
        lib = l;
        dispatch_semaphore_signal(done);
    }];
    double libMs = millis() - start;
    [src setString:@"not a shader"];
    opt.preprocessorMacros = @{@"BIAS": @2};
    if (!waitFor(done) || !lib) return 4;
    double elapsed = millis() - start;

    __block id<MTLFunction> first = nil, second = nil;
    __block BOOL missing = NO;
    MTLFunctionConstantValues *cv = [MTLFunctionConstantValues new];
    uint32_t v = 11;
    [cv setConstantValue:&v type:MTLDataTypeUInt atIndex:0];
    NSMutableString *name = [@"product" mutableCopy];
    start = millis();
    [lib newFunctionWithName:name constantValues:cv completionHandler:^(id<MTLFunction> f, NSError *e) {
        noteCallback();
        if (!e) first = f;
        dispatch_semaphore_signal(done);
    }];
    double nameMs = millis() - start;
    [name setString:@"missing"];
    [cv reset];
    if (!waitFor(done) || !first) return 5;

    MTLFunctionDescriptor *desc = [MTLFunctionDescriptor functionDescriptor];
    desc.name = @"product";
    v = 13;
    [cv setConstantValue:&v type:MTLDataTypeUInt atIndex:0];
    desc.constantValues = cv;
    start = millis();
    [lib newFunctionWithDescriptor:desc completionHandler:^(id<MTLFunction> f, NSError *e) {
        noteCallback();
        if (!e) second = f;
        // With one compile slot, a callback holding that slot would deadlock.
        dispatch_semaphore_t inner = dispatch_semaphore_create(0);
        MTLFunctionDescriptor *bad = [MTLFunctionDescriptor functionDescriptor];
        bad.name = @"missing";
        [lib newFunctionWithDescriptor:bad completionHandler:^(id<MTLFunction> result, NSError *err) {
            noteCallback();
            missing = !result && err != nil;
            dispatch_semaphore_signal(inner);
        }];
        if (waitFor(inner)) dispatch_semaphore_signal(done);
    }];
    double descMs = millis() - start;
    desc.name = @"missing";
    [desc.constantValues reset];
    if (!waitFor(done) || !second || !missing) return 6;
    BOOL a = readback(dev, first, 77), b = readback(dev, second, 91);
    printf("return_ms source=%.3f name=%.3f descriptor=%.3f source_done_ms=%.3f "
           "callbacks=%u main=%u missing_error=%d\n", libMs, nameMs, descMs, elapsed,
           atomic_load(&callbacks), atomic_load(&onMain), missing);
    return a && b && callbacks == 4 && onMain == 0 ? 0 : 7;
}}
