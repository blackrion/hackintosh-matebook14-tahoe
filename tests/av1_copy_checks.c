// Portable harness for the production wait/reap and layout functions.
#include <assert.h>
#include <stdint.h>
#include <stddef.h>
#include <limits.h>

enum { RING=8, VK_SUCCESS=0, VK_TIMEOUT=2, VK_ERROR_DEVICE_LOST=-4, VK_ERROR_UNKNOWN=-13,
       VK_STRUCTURE_TYPE_SEMAPHORE_WAIT_INFO=1, VK_IMAGE_USAGE_TRANSFER_SRC_BIT=1,
       AV_PIX_FMT_VULKAN, AV_PIX_FMT_NV12, AV_PIX_FMT_P010,
       VK_FORMAT_G10X6_B10X6R10X6_2PLANE_420_UNORM_3PACK16, VK_FORMAT_G8_B8R8_2PLANE_420_UNORM,
       VK_FORMAT_R16_UNORM, VK_FORMAT_R8_UNORM, VK_FORMAT_R16G16_UNORM, VK_FORMAT_R8G8_UNORM };
typedef int VkFormat, VkResult, OSType;
typedef struct { int type; void *next; int flags, count; int *sem; uint64_t *value; } VkSemaphoreWaitInfo;
typedef struct { int lock_frame, unlock_frame, usage, format[3]; } AVVulkanFramesContext;
typedef struct { int format, sw_format, width, height; void *hwctx; } AVHWFramesContext;
typedef struct { int img[3], sem[2]; } AVVkFrame;
typedef struct { void *data; } Buffer;
typedef struct { int format, width, height, freed; Buffer *hw_frames_ctx; void *data[1]; } AVFrame;
typedef struct { int width, height, ten, columns, offset[2], stride[2]; } FGParams;
typedef struct {
    int width, height, fmt, planes, unlocked, released;
    size_t bytes, size, cols[2], rows[2], pitch[2], offset[2];
    unsigned char base[256];
} Surface, *IOSurfaceRef, *CVPixelBufferRef;
typedef struct { uint64_t value; CVPixelBufferRef pb; AVFrame *pic; } RetiredCopy;
typedef struct {
    int w,h,ten,codec,d,done;
    struct { VkResult (*Wait)(int, const VkSemaphoreWaitInfo *, uint64_t); } vk;
    RetiredCopy retired[RING];
} Dec;
#define CVPixelBufferGetIOSurface(p) (p)
#define CVPixelBufferGetPlaneCount(p) ((p)->planes)
#define CVPixelBufferGetPixelFormatType(p) ((p)->fmt)
#define CVPixelBufferGetWidth(p) ((size_t)(p)->width)
#define CVPixelBufferGetHeight(p) ((size_t)(p)->height)
#define CVPixelBufferGetDataSize(p) ((p)->bytes)
#define CVPixelBufferGetWidthOfPlane(p,i) ((p)->cols[i])
#define CVPixelBufferGetHeightOfPlane(p,i) ((p)->rows[i])
#define CVPixelBufferGetBytesPerRowOfPlane(p,i) ((p)->pitch[i])
#define IOSurfaceGetPlaneCount CVPixelBufferGetPlaneCount
#define IOSurfaceGetPixelFormat CVPixelBufferGetPixelFormatType
#define IOSurfaceGetWidthOfPlane CVPixelBufferGetWidthOfPlane
#define IOSurfaceGetHeightOfPlane CVPixelBufferGetHeightOfPlane
#define IOSurfaceGetBytesPerRowOfPlane CVPixelBufferGetBytesPerRowOfPlane
#define IOSurfaceGetBaseAddress(p) ((p)->base)
#define IOSurfaceGetBaseAddressOfPlane(p,i) ((p)->base+(p)->offset[i])
#define IOSurfaceGetAllocSize(p) ((p)->size)
#define IOSurfaceUnlock(p,flags,seed) assert(!(p)->unlocked++)
#define CVPixelBufferRelease(p) assert((p)->unlocked && !(p)->released++)
static void av_frame_free(AVFrame **f) { assert(!(*f)->freed++); *f=NULL; }
#include "copy_checks.h"

static int fault=VK_TIMEOUT, polls;
static uint64_t completed;
static VkResult wait_injected(int d, const VkSemaphoreWaitInfo *wi, uint64_t timeout) {
    assert(wi->count==1 && *wi->sem==9 && *wi->value);
    if (!timeout) polls++;
    return *wi->value <= completed ? VK_SUCCESS : fault;
}
int main(void) {
    Dec s={.w=7,.h=5,.codec='av01',.vk.Wait=wait_injected,.done=9};
    Surface pb[RING]={0};
    AVFrame pic[RING]={0};
    for (int i=0; i<RING; i++) {
        assert(finish_copy(&s,i+1,&pb[i],&pic[i])==VK_TIMEOUT);
        assert(s.retired[i].value==(uint64_t)i+1);
    }
    fault=VK_ERROR_UNKNOWN;
    reap_copies(&s,0);
    assert(polls>=RING);
    for (int i=0;i<RING;i++) assert(!pb[i].unlocked && !pb[i].released && !pic[i].freed);
    completed=3;
    reap_copies(&s,0);
    for (int i=0;i<RING;i++) assert(pb[i].released==(i<3) && pic[i].freed==(i<3));
    fault=VK_ERROR_DEVICE_LOST;
    reap_copies(&s,0);
    reap_copies(&s,0);
    for (int i=0;i<RING;i++) assert(pb[i].released && pic[i].freed && !s.retired[i].value);

    AVVkFrame vk={.img={1},.sem={2}};
    AVVulkanFramesContext vf={.lock_frame=1,.unlock_frame=1,.usage=1};
    AVHWFramesContext fc={.format=AV_PIX_FMT_VULKAN,.width=8,.height=6,.hwctx=&vf};
    AVFrame f={.format=AV_PIX_FMT_VULKAN,.width=7,.height=5,.hw_frames_ctx=&(Buffer){&fc},.data={&vk}};
    FGParams pc;
    for (int ten=0;ten<=1;ten++) {
        s.ten=ten;
        fc.sw_format=ten ? AV_PIX_FMT_P010 : AV_PIX_FMT_NV12;
        vf.format[0]=ten ? VK_FORMAT_G10X6_B10X6R10X6_2PLANE_420_UNORM_3PACK16 : VK_FORMAT_G8_B8R8_2PLANE_420_UNORM;
        Surface b={.width=7,.height=5,.fmt=ten?'xf20':'420f',.planes=2,.bytes=128,.size=128,
                   .cols={7,4},.rows={5,3},.pitch={16,16},.offset={0,80}};
        assert(copy_source(&s,&f)==1 && copy_layout(&s,&b,&pc));
        s.ten=!ten;
        assert(!copy_source(&s,&f) && !copy_layout(&s,&b,&pc));
        s.ten=ten;
        f.height=6; assert(!copy_source(&s,&f)); f.height=5;
        fc.width=6; assert(!copy_source(&s,&f)); fc.width=8;
        b.bytes--; assert(!copy_layout(&s,&b,&pc)); b.bytes++;
        b.size--; assert(!copy_layout(&s,&b,&pc)); b.size++;
        b.offset[1]-=4; assert(!copy_layout(&s,&b,&pc)); b.offset[1]+=4;
        b.cols[1]--; assert(!copy_layout(&s,&b,&pc)); b.cols[1]++;
        b.rows[1]--; assert(!copy_layout(&s,&b,&pc)); b.rows[1]++;
        b.pitch[1]=7*(1+ten); assert(!copy_layout(&s,&b,&pc));
    }
}
