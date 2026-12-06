#import <Foundation/Foundation.h>
#import <Metal/Metal.h>

int main(void) {
    @autoreleasepool {
        NSArray<id<MTLDevice>> *devices = MTLCopyAllDevices();
        printf("Metal devices found: %lu\n", (unsigned long)[devices count]);
        for (id<MTLDevice> dev in devices) {
            printf("  - %s (registryID=0x%llx, lowPower=%d, headless=%d, unifiedMem=%d, maxMem=%llu MB)\n",
                   [[dev name] UTF8String],
                   (unsigned long long)[dev registryID],
                   (int)[dev isLowPower],
                   (int)[dev isHeadless],
                   (int)[dev hasUnifiedMemory],
                   (unsigned long long)([dev recommendedMaxWorkingSetSize] / (1024ULL * 1024ULL)));

            NSError *err = nil;
            NSString *src = @"#include <metal_stdlib>\nusing namespace metal;\n"
                             "kernel void add_one(device uint *buf [[buffer(0)]], uint id [[thread_position_in_grid]]) { buf[id] = id * 3 + 7; }\n";
            id<MTLLibrary> lib = [dev newLibraryWithSource:src options:nil error:&err];
            if (!lib) {
                printf("    [FAIL] newLibraryWithSource: %s\n", [[err localizedDescription] UTF8String]);
                continue;
            }
            id<MTLFunction> fn = [lib newFunctionWithName:@"add_one"];
            id<MTLComputePipelineState> pso = [dev newComputePipelineStateWithFunction:fn error:&err];
            if (!pso) {
                printf("    [FAIL] newComputePipelineState: %s\n", [[err localizedDescription] UTF8String]);
                continue;
            }
            const NSUInteger N = 256;
            id<MTLBuffer> buf = [dev newBufferWithLength:N * sizeof(uint32_t) options:MTLResourceStorageModeShared];
            id<MTLCommandQueue> q = [dev newCommandQueue];
            id<MTLCommandBuffer> cb = [q commandBuffer];
            id<MTLComputeCommandEncoder> enc = [cb computeCommandEncoder];
            [enc setComputePipelineState:pso];
            [enc setBuffer:buf offset:0 atIndex:0];
            [enc dispatchThreads:MTLSizeMake(N, 1, 1) threadsPerThreadgroup:MTLSizeMake(64, 1, 1)];
            [enc endEncoding];
            [cb commit];
            [cb waitUntilCompleted];
            uint32_t *ptr = (uint32_t *)[buf contents];
            int ok = 1;
            for (NSUInteger i = 0; i < N; i++) {
                if (ptr[i] != (uint32_t)(i * 3 + 7)) { ok = 0; break; }
            }
            printf("    [COMPUTE] 256-thread Metal compute kernel: %s (sample: %u, %u, %u)\n",
                   ok ? "PASS!" : "MISMATCH", ptr[0], ptr[1], ptr[255]);
        }
    }
    return 0;
}
