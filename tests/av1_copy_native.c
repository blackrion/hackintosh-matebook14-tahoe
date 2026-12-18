// Compile the patched decoder itself with a deterministic Vulkan queue.
// CoreVideo, IOSurface, AVFrame storage and the serial dispatch queue are real.
#include <assert.h>
#include "vtplugin.h"
#include <IOSurface/IOSurfaceRef.h>
#include <libavutil/hwcontext.h>
#include <libavutil/frame.h>

static int unlocks, releases, callbacks, downloads, resets, copies, destroys;
static int download_fault, short_uv;
static size_t limit = SIZE_MAX;
static size_t injected_capacity(CVPixelBufferRef b) {
    size_t size = CVPixelBufferGetDataSize(b);
    return size < limit ? size : limit;
}
static size_t injected_pitch(CVPixelBufferRef b, size_t i) {
    return short_uv && i ? 1 : CVPixelBufferGetBytesPerRowOfPlane(b, i);
}
static void unlock_surface(IOSurfaceRef s, int flags, uint32_t *seed) {
    assert(!IOSurfaceUnlock(s, flags, seed));
    unlocks++;
}
static void release_buffer(CVPixelBufferRef b) { releases++; CVPixelBufferRelease(b); }
static OSStatus receive(VTVideoDecoderSession session, VTVideoDecoderFrame frame, OSStatus status,
                        VTDecodeInfoFlags flags, CVImageBufferRef image) {
    assert(!image && status == kVTVideoDecoderMalfunctionErr);
    callbacks++;
    return 0;
}
static int download(AVFrame *dst, const AVFrame *src, int flags) {
    const AVHWFramesContext *fc = (const void *)src->hw_frames_ctx->data;
    downloads++;
    dst->format = fc->sw_format;
    dst->width = src->width; dst->height = src->height;
    assert(!av_frame_get_buffer(dst, 32));
    memset(dst->buf[0]->data, 0x45, dst->buf[0]->size);
    switch (download_fault) {
    case 1: dst->format = dst->format == AV_PIX_FMT_NV12 ? AV_PIX_FMT_P010 : AV_PIX_FMT_NV12; break;
    case 2: dst->linesize[1] = 1; break;
    case 3: dst->buf[0]->size = dst->data[1] - dst->data[0] + 1; break;
    case 4: dst->height--; break;
    }
    return 0;
}
#define CVPixelBufferGetDataSize injected_capacity
#define CVPixelBufferGetBytesPerRowOfPlane injected_pitch
#define IOSurfaceUnlock unlock_surface
#define CVPixelBufferRelease release_buffer
#define VTDecoderSessionEmitDecodedFrame receive
#define av_hwframe_transfer_data download
#include "intelxeav1.c"
#undef CVPixelBufferRelease

static VkResult wait_result, submit_result;
static VkResult wait_injected(VkDevice d, const VkSemaphoreWaitInfo *wi, uint64_t ns) {
    assert(wi->semaphoreCount == 1 && *wi->pValues == 1);
    return wait_result;
}
static VkResult submit(VkQueue q, uint32_t n, const VkSubmitInfo2 *si, VkFence fence) {
    assert(n == 1 && si->waitSemaphoreInfoCount == 1 && si->signalSemaphoreInfoCount == 2);
    const VkSemaphoreSubmitInfo *w = si->pWaitSemaphoreInfos, *sig = si->pSignalSemaphoreInfos;
    assert(w->semaphore == sig->semaphore && sig->value == w->value+1);
    assert(sig[1].semaphore != sig->semaphore && sig[1].value == 1);
    return submit_result;
}
static VkResult reset(VkCommandBuffer cb, VkCommandBufferResetFlags flags) { resets++; return VK_SUCCESS; }
static VkResult begin(VkCommandBuffer cb, const VkCommandBufferBeginInfo *info) { return VK_SUCCESS; }
static VkResult end(VkCommandBuffer cb) { return VK_SUCCESS; }
static void lock_frame(AVHWFramesContext *fc, AVVkFrame *f) {}
static void barrier(VkCommandBuffer cb, const VkDependencyInfo *info) {}
static void copy_image(VkCommandBuffer cb, VkImage im, VkImageLayout layout, VkBuffer b,
                       uint32_t n, const VkBufferImageCopy *region) {
    assert(n == 1 && region->bufferRowLength >= region->imageExtent.width);
    copies++;
}
static void destroy_buffer(VkDevice d, VkBuffer b, const VkAllocationCallbacks *a) { destroys++; }
static void destroy_pipeline(VkDevice d, VkPipeline p, const VkAllocationCallbacks *a) { destroys++; }
static void destroy_sem(VkDevice d, VkSemaphore sem, const VkAllocationCallbacks *a) { destroys++; }
static void free_memory(VkDevice d, VkDeviceMemory m, const VkAllocationCallbacks *a) { destroys++; }
static PFN_vkVoidFunction device_proc(VkDevice d, const char *name) {
    if (!strcmp(name, "vkDestroySemaphore")) return (PFN_vkVoidFunction)destroy_sem;
    assert(!strcmp(name, "vkDestroyPipeline"));
    return (PFN_vkVoidFunction)destroy_pipeline;
}
static PFN_vkVoidFunction instance_proc(VkInstance i, const char *name) {
    assert(!strcmp(name, "vkGetDeviceProcAddr"));
    return (PFN_vkVoidFunction)device_proc;
}
static CVPixelBufferRef pixel(OSType fmt) {
    CFDictionaryRef props = CFDictionaryCreate(NULL, NULL, NULL, 0, &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
    const void *key = kCVPixelBufferIOSurfacePropertiesKey, *value = props;
    CFDictionaryRef attrs = CFDictionaryCreate(NULL, &key, &value, 1, &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
    CVPixelBufferRef pb;
    assert(!CVPixelBufferCreate(NULL, 70, 66, fmt, attrs, &pb));
    CFRelease(attrs); CFRelease(props);
    return pb;
}
static void rejected(Dec *s, AVFrame *pic, CVPixelBufferRef pb) {
    AVFilmGrainParams grain = {.width=70, .height=66};
    int before = downloads, recorded = copies;
    for (int i=0; i<2; i++) {
        assert(!gpu_copy(s, pic, pb, i ? &grain : NULL));
        assert(cpu_copy(s, pic, pb, i ? &grain : NULL) == kVTVideoDecoderBadDataErr);
    }
    assert(before == downloads && recorded == copies && !s->submitted && !s->fg_disabled);
}
static void run(int ten, VkResult completion) {
    AVVulkanDeviceContext hw = {0};
    AVHWDeviceContext dc = {.hwctx=&hw};
    AVBufferRef dev = {.data=(uint8_t *)&dc};
    Dec s = {.w=70,.h=66,.codec='av01',.ten=ten,.dev=&dev,.d=(VkDevice)1,.done=(VkSemaphore)2,
             .sw=av_frame_alloc(),.vk={.Wait=wait_injected,.Reset=reset,.Begin=begin,.End=end,
             .Submit=submit,.Barrier=barrier,.Copy=copy_image,.DestroyBuffer=destroy_buffer,.Free=free_memory}};
    VkFormat formats[] = {VK_FORMAT_G8_B8R8_2PLANE_420_UNORM, VK_FORMAT_G10X6_B10X6R10X6_2PLANE_420_UNORM_3PACK16};
    int sw[] = {AV_PIX_FMT_NV12, AV_PIX_FMT_P010};
    AVVulkanFramesContext vf = {.lock_frame=lock_frame,.unlock_frame=lock_frame,.usage=VK_IMAGE_USAGE_TRANSFER_SRC_BIT};
    AVHWFramesContext fc = {.format=AV_PIX_FMT_VULKAN,.width=70,.height=66,.hwctx=&vf};
    AVVkFrame image = {.img={(VkImage)3},.sem={(VkSemaphore)4},.sem_value={42}};
    AVBufferRef ref = {.data=(uint8_t *)&fc};
    AVFrame pic = {.width=70,.height=66,.format=AV_PIX_FMT_VULKAN,.hw_frames_ctx=&ref,.data={(uint8_t *)&image}};
    CVPixelBufferRef pb = pixel(ten ? 'x420' : '420v'), other = pixel(ten ? '420f' : 'xf20');
    IOSurfaceRef surf = CVPixelBufferGetIOSurface(pb);
    s.imp[0] = (Imported){IOSurfaceGetID(surf), (IOSurfaceRef)CFRetain(surf), (VkBuffer)5, (VkDeviceMemory)6};
    fc.sw_format=sw[!ten]; vf.format[0]=formats[!ten]; rejected(&s,&pic,pb);
    fc.sw_format=sw[ten]; rejected(&s,&pic,pb);
    vf.format[0]=formats[ten]; rejected(&s,&pic,other);
    CVPixelBufferRelease(other);
    pic.width--; rejected(&s,&pic,pb); pic.width++;
    fc.height--; rejected(&s,&pic,pb); fc.height++;
    short_uv=1; rejected(&s,&pic,pb); short_uv=0;
    limit=IOSurfaceGetBytesPerRowOfPlane(surf,0)*66; rejected(&s,&pic,pb); limit=SIZE_MAX;

    uint8_t *y=IOSurfaceGetBaseAddressOfPlane(surf,0);
    *y=0x99;
    for (download_fault=1; download_fault<=4; download_fault++) {
        assert(cpu_copy(&s,&pic,pb,NULL)==kVTVideoDecoderBadDataErr);
        assert(*y==0x99); // no partial luma writes on a bad chroma plane
    }
    download_fault=0;
    assert(!cpu_copy(&s,&pic,pb,NULL) && *y==0x45);
    assert(!IOSurfaceLock(surf,0,NULL));
    submit_result=VK_ERROR_OUT_OF_HOST_MEMORY;
    assert(!gpu_copy(&s,&pic,pb,NULL) && image.sem_value[0]==42 && !s.submitted);
    submit_result=VK_SUCCESS;
    assert(gpu_copy(&s,&pic,pb,NULL)==1 && image.sem_value[0]==43 && s.cmd_value[0]==1);
    s.next_cmd=RING;
    wait_result=VK_TIMEOUT;
    int prior=resets;
    assert(!gpu_copy(&s,&pic,pb,NULL) && prior==resets && s.submitted==1);
    s.fg=calloc(1,sizeof *s.fg); s.fg->pipeline=(VkPipeline)7;
    AVFrame *hold=av_frame_alloc();
    AVBufferRef *watch=av_buffer_alloc(1);
    hold->buf[0]=av_buffer_ref(watch);
    s.emitq=dispatch_queue_create("copy.test",DISPATCH_QUEUE_SERIAL);
    callbacks=unlocks=releases=destroys=0;
    emit_held(&s,NULL,0,0,pb,1,now_ns(),hold,(Tr){0});
    dispatch_sync(s.emitq, ^{});
    assert(callbacks==1 && s.errors==1 && !s.frames);
    assert(s.retired[0].pb==pb && s.retired[0].pic==hold);
    assert(!copy_engine_fini(&s));
    wait_result=VK_ERROR_OUT_OF_HOST_MEMORY;
    reap_copies(&s,0);
    assert(!copy_engine_fini(&s));
    assert(!destroys && !unlocks && !releases && av_buffer_get_ref_count(watch)==2);
    wait_result=completion;
    if (completion==VK_SUCCESS) {
        reap_copies(&s,0);
        assert(unlocks==1 && releases==1 && !destroys);
    }
    assert(copy_engine_fini(&s));
    assert(unlocks==1 && releases==1 && destroys==4 && av_buffer_get_ref_count(watch)==1);
    assert(!s.retired[0].value && !s.fg && !s.d);
    dispatch_release(s.emitq);
    av_buffer_unref(&watch);
    av_frame_free(&s.sw);
}
int main(void) {
    G.gipa=instance_proc;
    run(0,VK_SUCCESS);
    run(1,VK_ERROR_DEVICE_LOST);
}
