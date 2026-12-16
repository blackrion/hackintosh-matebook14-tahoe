// Physical-device regression. With no path, use the system device. With a
// path, load just that local XeMTL build in this test process, without installing.
#import <Foundation/Foundation.h>
#import <IOKit/IOKitLib.h>
#import <Metal/Metal.h>
#import <objc/runtime.h>
#include <dlfcn.h>
#include <stdio.h>
#include <string.h>

@interface MTLIOAccelDevice : NSObject
- (instancetype)initWithAcceleratorPort:(mach_port_t)port;
@end

typedef struct {
    const char *name;
    MTLPixelFormat logical, source, target;
    unsigned bytes;
} Format;

static id<MTLDevice> deviceForTest(const char *path) {
    if (!path) return MTLCreateSystemDefaultDevice();
    if (*path != '/' || !dlopen(path, RTLD_NOW | RTLD_LOCAL)) return nil;
    Class cls = NSClassFromString(@"XeMTLDevice");
    if (!cls || strcmp(path, class_getImageName(cls))) return nil;
    io_service_t svc = IOServiceGetMatchingService(kIOMainPortDefault, IOServiceMatching("IOAccelerator"));
    if (!svc) return nil;
    id<MTLDevice> dev = [[cls alloc] initWithAcceleratorPort:svc];
    IOObjectRelease(svc);
    return dev;
}

static id<MTLTexture> texture(id<MTLDevice> d, MTLPixelFormat fmt, NSUInteger w,
                              NSUInteger h, BOOL array) {
    MTLTextureDescriptor *desc = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:fmt
                                           width:w height:h mipmapped:NO];
    desc.storageMode = MTLStorageModePrivate;
    desc.usage = MTLTextureUsageShaderRead | MTLTextureUsageRenderTarget | MTLTextureUsagePixelFormatView;
    if (array) { desc.textureType = MTLTextureType2DArray; desc.arrayLength = 2; }
    return [d newTextureWithDescriptor:desc];
}

static id<MTLTexture> view(id<MTLTexture> t, MTLPixelFormat fmt, NSUInteger index) {
    if (t.textureType == MTLTextureType2D && fmt == t.pixelFormat) return t;
    return [t newTextureViewWithPixelFormat:fmt textureType:MTLTextureType2D
                                    levels:NSMakeRange(0, 1) slices:NSMakeRange(index, 1)];
}

static BOOL complete(id<MTLCommandBuffer> b) {
    [b commit];
    [b waitUntilCompleted];
    if (!b.error && b.status == MTLCommandBufferStatusCompleted) return YES;
    fprintf(stderr, "status=%lu domain=%s error=%ld\n", (unsigned long)b.status,
            b.error.domain.UTF8String ?: "none", (long)b.error.code);
    return NO;
}

static void upload(id<MTLBlitCommandEncoder> e, id<MTLBuffer> b, NSUInteger offset,
                   NSUInteger stride, id<MTLTexture> t, NSUInteger slice) {
    [e copyFromBuffer:b sourceOffset:offset sourceBytesPerRow:stride sourceBytesPerImage:0
           sourceSize:MTLSizeMake(t.width,t.height,1) toTexture:t destinationSlice:slice
     destinationLevel:0 destinationOrigin:MTLOriginMake(0,0,0)];
}

static void download(id<MTLBlitCommandEncoder> e, id<MTLTexture> t, NSUInteger slice,
                     id<MTLBuffer> b, NSUInteger offset, NSUInteger stride) {
    [e copyFromTexture:t sourceSlice:slice sourceLevel:0 sourceOrigin:MTLOriginMake(0,0,0)
            sourceSize:MTLSizeMake(t.width,t.height,1) toBuffer:b destinationOffset:offset
 destinationBytesPerRow:stride destinationBytesPerImage:0];
}

// Compare CPU bytes, including both guards, all padding, and neighboring slices.
// The initial uploads, region copy and downloads use separate submissions.
static int run(id<MTLCommandQueue> q, Format fmt, unsigned variant) {
    const BOOL array = variant != 0;
    const BOOL alias = variant == 2;
    const unsigned w = array ? 263 : 151, h = array ? 47 : 29;
    const unsigned tight = w * fmt.bytes;
    const unsigned row = ((tight + 255) & ~255u) + (array ? 512u : 0u);
    const unsigned off = 512, len = off + h * row + 256;
    const unsigned srcX = 7, srcY = 3, dstX = 27, dstY = 8;
    const unsigned cw = w - 33, ch = h - 12;
    const unsigned destSlice = array ? 1 : 0;
    id<MTLDevice> d = q.device;
    id<MTLTexture> a = texture(d,fmt.source,w,h,array);
    id<MTLTexture> b = alias ? a : texture(d,fmt.target,w,h,array);
    id<MTLTexture> source = view(a,fmt.logical,0);
    id<MTLTexture> dest = view(b,fmt.logical,destSlice);
    if (!a || !b || !source || !dest || source.pixelFormat != fmt.logical ||
        dest.pixelFormat != fmt.logical || source.width != w || dest.height != h) return 2;
    id<MTLBuffer> in = [d newBufferWithLength:len options:MTLResourceStorageModeShared];
    id<MTLBuffer> init = [d newBufferWithLength:len options:MTLResourceStorageModeShared];
    id<MTLBuffer> srcRead = [d newBufferWithLength:len options:MTLResourceStorageModeShared];
    id<MTLBuffer> dstRead = [d newBufferWithLength:len options:MTLResourceStorageModeShared];
    id<MTLBuffer> neighbor = [d newBufferWithLength:len options:MTLResourceStorageModeShared];
    if (!in.contents || !init.contents || !srcRead.contents || !dstRead.contents || !neighbor.contents) return 3;
    uint8_t *pattern = in.contents;
    for (unsigned j = 0; j < len; j++) pattern[j] = (j * 29u + j / row * 67u + 11u) & 255u;
    memset(init.contents,0xa7,len);
    memset(srcRead.contents,0x53,len); memset(dstRead.contents,0x53,len); memset(neighbor.contents,0x53,len);
    id<MTLCommandBuffer> cb = [q commandBuffer];
    id<MTLBlitCommandEncoder> e = [cb blitCommandEncoder];
    if (!e) return 4;
    upload(e,in,off,row,a,0);
    upload(e,init,off,row,b,destSlice);
    if (array && !alias) upload(e,init,off,row,b,0);
    [e endEncoding];
    if (!complete(cb)) return 5;
    cb = [q commandBuffer]; e = [cb blitCommandEncoder]; if (!e) return 4;
    [e copyFromTexture:source sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(srcX,srcY,0)
            sourceSize:MTLSizeMake(cw,ch,1) toTexture:dest destinationSlice:0
      destinationLevel:0 destinationOrigin:MTLOriginMake(dstX,dstY,0)];
    [e endEncoding];
    if (!complete(cb)) return 6;
    cb = [q commandBuffer]; e = [cb blitCommandEncoder]; if (!e) return 4;
    download(e,a,0,srcRead,off,row);
    download(e,b,destSlice,dstRead,off,row);
    if (array && !alias) download(e,b,0,neighbor,off,row);
    [e endEncoding];
    if (!complete(cb)) return 7;
    unsigned srcBad=0, copyBad=0, otherBad=0, guardBad=0, neighborBad=0;
    const uint8_t *x = srcRead.contents, *y = dstRead.contents, *z = neighbor.contents;
    for (unsigned j=0;j<len;j++) {
        if (j<off || j>=off+h*row || (j-off)%row>=tight) {
            guardBad += x[j]!=0x53 || y[j]!=0x53 || z[j]!=0x53;
            continue;
        }
        srcBad += x[j]!=pattern[j];
        unsigned col=(j-off)%row, r=(j-off)/row;
        if (col>=dstX*fmt.bytes && col<(dstX+cw)*fmt.bytes && r>=dstY && r<dstY+ch) {
            unsigned ix = off+(r-dstY+srcY)*row+col-(dstX-srcX)*fmt.bytes;
            copyBad += y[j]!=pattern[ix];
        } else otherBad += y[j]!=0xa7;
        neighborBad += z[j]!=((array&&!alias) ? 0xa7 : 0x53);
    }
    printf("%s variant=%u %ux%u row=%u checked=%u src=%u copied=%u outside=%u padding=%u neighbor=%u\n",
           fmt.name,variant,w,h,row,3*len,srcBad,copyBad,otherBad,guardBad,neighborBad);
    return (srcBad || copyBad || otherBad || guardBad || neighborBad) ? 1 : 0;
}

// Modes 0–4 cover a 2D root, an entire array, one restricted slice,
// a nonzero starting mip and a multi-slice view at a nonzero mip.
// Each level/slice uses a distinct, uniform value. This makes the expected
// output independent of interpolation weights and any channel ordering.
enum { Stride = 1024, NLevels = 5, SubSize = Stride * 51 };
static unsigned value(unsigned slice, unsigned level) { return 21 + slice * 63 + level * 7; }

static BOOL matches(id<MTLCommandQueue> q, id<MTLTexture> t, NSUInteger slice0, NSUInteger n,
                    NSUInteger base, NSUInteger levels, const char *what) {
    unsigned slices=(unsigned)t.arrayLength;
    NSUInteger length=SubSize * NLevels * slices;
    id<MTLBuffer> dest=[q.device newBufferWithLength:length options:MTLResourceStorageModeShared];
    if (!dest.contents) return NO;
    memset(dest.contents,0xdf,length);
    id<MTLCommandBuffer> cb=[q commandBuffer];
    id<MTLBlitCommandEncoder> e=[cb blitCommandEncoder];
    if (!e) return NO;
    for (unsigned s=0;s<slices;s++) for (unsigned l=0;l<NLevels;l++) {
        NSUInteger offset=(s*NLevels+l)*SubSize;
        [e copyFromTexture:t sourceSlice:s sourceLevel:l sourceOrigin:MTLOriginMake(0,0,0)
                sourceSize:MTLSizeMake(t.width>>l,t.height>>l,1) toBuffer:dest destinationOffset:offset
     destinationBytesPerRow:Stride destinationBytesPerImage:0];
    }
    [e endEncoding];
    if (!complete(cb)) return NO;
    const uint8_t *b=dest.contents;
    unsigned bad=0,outside=0,guard=0;
    for (unsigned s=0;s<slices;s++) for (unsigned l=0;l<NLevels;l++) {
        BOOL selected=s>=slice0&&s<slice0+n&&l>base&&l<base+levels;
        unsigned expected=value(s,selected?base:l);
        NSUInteger offset=(s*NLevels+l)*SubSize;
        unsigned mismatch=0;
        for (unsigned i=0;i<SubSize;i++) {
            if (i/Stride<(t.height>>l)&&i%Stride<4*(t.width>>l))
                mismatch+=b[offset+i]!=expected;
            else guard+=b[offset+i]!=0xdf;
        }
        if (mismatch) printf(" %s[z%u,l%u]=%u/%u (%u)",selected?"target":"outside",s,l,b[offset],expected,mismatch);
        if (selected) bad+=mismatch;
        else outside+=mismatch;
    }
    printf(" %s bad=%u outside=%u padding=%u status=%lu\n",what,bad,outside,guard,(unsigned long)cb.status);
    return !(bad||outside||guard);
}

static int runMip(id<MTLCommandQueue> q, unsigned mode) {
    printf("mip mode=%u ",mode);
    BOOL array=mode==1||mode==2||mode==4;
    const NSUInteger z0=(mode==2||mode==4)?1:0, n=mode==1?3:mode==4?2:1;
    const NSUInteger base=(mode==3||mode==4)?1:0, levels=mode>=2?3:NLevels;
    MTLTextureDescriptor *desc=[MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA8Unorm
                                            width:157 height:51 mipmapped:YES];
    desc.mipmapLevelCount=NLevels;
    if (array) { desc.textureType=MTLTextureType2DArray;desc.arrayLength=3; }
    desc.storageMode=MTLStorageModePrivate;
    desc.usage=MTLTextureUsageRenderTarget|MTLTextureUsageShaderRead|MTLTextureUsagePixelFormatView;
    id<MTLTexture> t=[q.device newTextureWithDescriptor:desc];
    if (!t) return 2;
    id<MTLTexture> target=t;
    if (mode>=2) target=[t newTextureViewWithPixelFormat:t.pixelFormat
                   textureType:n==1?MTLTextureType2D:MTLTextureType2DArray
                   levels:NSMakeRange(base,levels) slices:NSMakeRange(z0,n)];
    if (!target||target.mipmapLevelCount!=levels||target.arrayLength!=n||target.width!=(t.width>>base)) return 3;
    const unsigned slices=(unsigned)t.arrayLength;
    id<MTLBuffer> input=[q.device newBufferWithLength:SubSize*NLevels*slices options:MTLResourceStorageModeShared];
    if (!input.contents) return 4;
    id<MTLCommandBuffer> cb=[q commandBuffer];
    id<MTLBlitCommandEncoder> e=[cb blitCommandEncoder];if(!e)return 5;
    // Initialize upper levels first so setup cannot trigger implicit generation.
    for (unsigned s=0;s<slices;s++) for (int l=NLevels-1;l>=0;l--) {
        unsigned off=(s*NLevels+l)*SubSize;
        memset((uint8_t *)input.contents+off,value(s,l),SubSize);
        [e copyFromBuffer:input sourceOffset:off sourceBytesPerRow:Stride sourceBytesPerImage:0
               sourceSize:MTLSizeMake(t.width>>l,t.height>>l,1) toTexture:t destinationSlice:s
         destinationLevel:l destinationOrigin:MTLOriginMake(0,0,0)];
    }
    [e endEncoding];if (!complete(cb)||!matches(q,t,0,0,0,0,"before"))return 6;
    cb=[q commandBuffer];e=[cb blitCommandEncoder];if(!e)return 7;
    [e generateMipmapsForTexture:target];[e endEncoding];
    if (!complete(cb))return 8;
    printf("generation status=%lu error=%ld",(unsigned long)cb.status,(long)cb.error.code);
    return matches(q,t,z0,n,base,levels,"after")?0:1;
}

int main(int argc, char **argv) { @autoreleasepool {
    if (argc>2) return 64;
    id<MTLDevice> d = deviceForTest(argc == 2 ? argv[1] : NULL);
    id<MTLCommandQueue> q = [d newCommandQueue];
    if (!d || !q) return 65;
    const MTLPixelFormat s=MTLPixelFormatStencil8, z=MTLPixelFormatDepth16Unorm;
    const MTLPixelFormat r=MTLPixelFormatRGBA8Unorm, rs=MTLPixelFormatRGBA8Unorm_sRGB;
    const MTLPixelFormat b=MTLPixelFormatBGRA8Unorm, bs=MTLPixelFormatBGRA8Unorm_sRGB;
    const Format formats[] = {
        {"s8",s,s,s,1},{"d16",z,z,z,2},{"rgba",r,r,r,4},{"bgra",b,b,b,4},
        {"rgba-srgb-target",r,r,rs,4},{"rgba-srgb-source",r,rs,r,4},
        {"bgra-srgb-target",b,b,bs,4},{"bgra-srgb-source",b,bs,b,4},
        {"rgba-srgb-view",rs,r,rs,4},{"bgra-srgb-view",bs,b,bs,4}
    };
    unsigned count=0, failed=0;
    for (unsigned i=0;i<sizeof(formats)/sizeof(*formats);i++) {
        for (unsigned v=0;v<(formats[i].source==formats[i].target?3:2);v++) { @autoreleasepool {
            int rc=run(q,formats[i],v);count++;
            if (rc) { failed++;fprintf(stderr,"%s variant=%u failed=%d\n",formats[i].name,v,rc); }
        }}
    }
    for (unsigned mode = 0; mode < 5; mode++) { @autoreleasepool {
        int rc = runMip(q, mode);
        count++;
        if (rc) {
            failed++;
            fprintf(stderr, "mip mode=%u failed=%d\n", mode, rc);
        }
    }}
    printf("total=%u failed=%u\n",count,failed);
    return failed?1:0;
}}
