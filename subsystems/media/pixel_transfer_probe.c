#include <CoreFoundation/CoreFoundation.h>
#include <CoreVideo/CoreVideo.h>
#include <IOSurface/IOSurface.h>
#include <VideoToolbox/VideoToolbox.h>
#include <mach-o/dyld.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static const size_t kSrcW = 1920, kSrcH = 1080, kMargin = 16;
static const int kNeutralTol = 6, kLumaTol = 18, kStepMin = 30;
typedef struct { const char *name; OSType fmt; size_t dw, dh; } CaseSpec;
static const CaseSpec kCases[] = {
    {"bgra-copy", (OSType)kCVPixelFormatType_32BGRA, 1920, 1080},
    {"bgra-scale", (OSType)kCVPixelFormatType_32BGRA, 960, 540},
    {"nv12-scale", (OSType)kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange, 960, 540},
    {"nv12-upscale", (OSType)kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange, 3072, 1728},
    {"p010-scale", (OSType)kCVPixelFormatType_420YpCbCr10BiPlanarVideoRange, 960, 540},
};

static void scan_dyld(bool *gva, bool *xemtl) {
    *gva = false; *xemtl = false;
    for (uint32_t i = 0, n = _dyld_image_count(); i < n; i++) {
        const char *name = _dyld_get_image_name(i);
        if (name == NULL) continue;
        const char *slash = strrchr(name, '/');
        const char *base = (slash != NULL) ? slash + 1 : name;
        if (strcmp(base, "AppleGVACore") == 0) *gva = true;
        if (strcmp(base, "XeMTLDriver") == 0) *xemtl = true;
    }
}

static bool make_pb(size_t w, size_t h, OSType fmt, CFDictionaryRef attrs, CVPixelBufferRef *out,
                    int32_t *st, const char **stage, const char *sc, const char *ss) {
    CVReturn r = CVPixelBufferCreate(kCFAllocatorDefault, w, h, fmt, attrs, out);
    if (r != kCVReturnSuccess || *out == NULL) {
        *out = NULL; *stage = sc; *st = (r != kCVReturnSuccess) ? (int32_t)r : -1;
        return false;
    }
    IOSurfaceRef sf = CVPixelBufferGetIOSurface(*out);
    if (sf == NULL || IOSurfaceGetWidth(sf) != w || IOSurfaceGetHeight(sf) != h) {
        *stage = ss; *st = -1;
        return false;
    }
    return true;
}

static int32_t fill_buffer(CVPixelBufferRef pb, OSType fmt, const uint8_t lv[4]) {
    CVReturn lr = CVPixelBufferLockBaseAddress(pb, 0);
    if (lr != kCVReturnSuccess) return (int32_t)lr;
    int32_t rc = 0;
    if (fmt == (OSType)kCVPixelFormatType_32BGRA) {
        uint8_t *base = (uint8_t *)CVPixelBufferGetBaseAddress(pb);
        size_t w = CVPixelBufferGetWidth(pb), h = CVPixelBufferGetHeight(pb), s = CVPixelBufferGetBytesPerRow(pb);
        if (base == NULL || s < w * 4) { rc = -1; }
        else for (size_t y = 0; y < h; y++) {
            uint8_t *row = base + y * s;
            uint8_t a = lv[y < h / 2 ? 0 : 2], b = lv[y < h / 2 ? 1 : 3];
            for (size_t x = 0; x < w; x++) {
                uint8_t v = (x < w / 2) ? a : b;
                row[x * 4] = row[x * 4 + 1] = row[x * 4 + 2] = v;
                row[x * 4 + 3] = 255;
            }
        }
    } else if (!CVPixelBufferIsPlanar(pb) || CVPixelBufferGetPlaneCount(pb) != 2u) {
        rc = -1;
    } else {
        uint8_t *yb = (uint8_t *)CVPixelBufferGetBaseAddressOfPlane(pb, 0);
        uint8_t *uvb = (uint8_t *)CVPixelBufferGetBaseAddressOfPlane(pb, 1);
        size_t yw = CVPixelBufferGetWidthOfPlane(pb, 0), yh = CVPixelBufferGetHeightOfPlane(pb, 0);
        size_t ys = CVPixelBufferGetBytesPerRowOfPlane(pb, 0), uvs = CVPixelBufferGetBytesPerRowOfPlane(pb, 1);
        size_t uvw = CVPixelBufferGetWidthOfPlane(pb, 1), uvh = CVPixelBufferGetHeightOfPlane(pb, 1);
        if (yb == NULL || uvb == NULL || yw == 0 || yh == 0 || uvw == 0 || uvh == 0) {
            rc = -1;
        } else if (fmt == (OSType)kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange && ys >= yw && uvs >= uvw * 2) {
            uint8_t y8[4];
            for (int q = 0; q < 4; q++) y8[q] = (uint8_t)(16 + (lv[q] * 219 + 127) / 255);
            for (size_t y = 0; y < yh; y++) {
                size_t bq = (y < yh / 2) ? 0 : 2;
                memset(yb + y * ys, y8[bq], yw / 2);
                memset(yb + y * ys + yw / 2, y8[bq + 1], yw - yw / 2);
            }
            for (size_t y = 0; y < uvh; y++) memset(uvb + y * uvs, 0x80, uvw * 2);
        } else if (fmt == (OSType)kCVPixelFormatType_420YpCbCr10BiPlanarVideoRange && ys >= yw * 2 && uvs >= uvw * 4) {
            uint16_t y16[4];
            for (int q = 0; q < 4; q++) y16[q] = (uint16_t)((64u + ((uint32_t)lv[q] * 876u + 127u) / 255u) << 6);
            for (size_t y = 0; y < yh; y++) {
                uint8_t *row = yb + y * ys;
                uint16_t a = y16[y < yh / 2 ? 0 : 2], b = y16[y < yh / 2 ? 1 : 3];
                for (size_t x = 0; x < yw; x++) {
                    uint16_t v = (x < yw / 2) ? a : b;
                    row[x * 2] = (uint8_t)(v & 0xFFu); row[x * 2 + 1] = (uint8_t)(v >> 8);
                }
            }
            for (size_t y = 0; y < uvh; y++) {
                uint8_t *row = uvb + y * uvs;
                for (size_t i = 0; i < uvw * 2; i++) { row[i * 2] = 0x00; row[i * 2 + 1] = 0x80; }
            }
        } else { rc = -1; }
    }
    CVReturn ur = CVPixelBufferUnlockBaseAddress(pb, 0);
    return rc ? rc : (int32_t)ur;
}

static int32_t verify_bgra(CVPixelBufferRef pb, const uint8_t lv[4], bool asc) {
    CVReturn lr = CVPixelBufferLockBaseAddress(pb, kCVPixelBufferLock_ReadOnly);
    if (lr != kCVReturnSuccess) return (int32_t)lr;
    int32_t rc = 0;
    const uint8_t *base = (const uint8_t *)CVPixelBufferGetBaseAddress(pb);
    size_t w = CVPixelBufferGetWidth(pb), h = CVPixelBufferGetHeight(pb), s = CVPixelBufferGetBytesPerRow(pb);
    int means[4] = {0, 0, 0, 0};
    if (base == NULL || s < w * 4 || w <= kMargin * 4 || h <= kMargin * 4) { rc = -1; goto unlock; }
    for (int q = 0; q < 4; q++) {
        size_t x0 = (q & 1) ? w / 2 + kMargin : kMargin, x1 = (q & 1) ? w - kMargin : w / 2 - kMargin;
        size_t y0 = (q & 2) ? h / 2 + kMargin : kMargin, y1 = (q & 2) ? h - kMargin : h / 2 - kMargin;
        uint64_t sum = 0, cnt = 0;
        for (size_t y = y0; y < y1; y++) {
            const uint8_t *row = base + y * s;
            for (size_t x = x0; x < x1; x++) {
                int b = row[x * 4], g = row[x * 4 + 1], r = row[x * 4 + 2];
                int lo = b < g ? (b < r ? b : r) : (g < r ? g : r);
                int hi = b > g ? (b > r ? b : r) : (g > r ? g : r);
                int lum = (b + g + r) / 3;
                if (hi - lo > kNeutralTol || abs(lum - (int)lv[q]) > kLumaTol) { rc = -2; goto unlock; }
                sum += (uint64_t)lum; cnt++;
            }
        }
        means[q] = (int)(sum / cnt);
    }
    for (int i = 0; i < 3; i++)
        if (!(asc ? (means[i] + kStepMin < means[i + 1]) : (means[i] > means[i + 1] + kStepMin))) { rc = -3; goto unlock; }
unlock:
    lr = CVPixelBufferUnlockBaseAddress(pb, kCVPixelBufferLock_ReadOnly);
    return rc ? rc : (int32_t)lr;
}

int main(int argc, char **argv) {
    const CaseSpec *spec = NULL;
    if (argc == 2)
        for (size_t i = 0; i < sizeof(kCases) / sizeof(kCases[0]); i++)
            if (strcmp(argv[1], kCases[i].name) == 0) spec = &kCases[i];
    if (spec == NULL) {
        fprintf(stderr, "usage: %s <bgra-copy|bgra-scale|nv12-scale|nv12-upscale|p010-scale>\n",
                argc > 0 ? argv[0] : "pixel_transfer_probe");
        return 2;
    }
    CFDictionaryRef empty = NULL, attrs = NULL;
    CVPixelBufferRef src = NULL, dst = NULL;
    VTPixelTransferSessionRef session = NULL;
    const void *keys[1] = {kCVPixelBufferIOSurfacePropertiesKey};
    const void *vals[1] = {NULL};
    const uint8_t zero[4] = {0, 0, 0, 0}, pat[2][4] = {{40, 100, 160, 220}, {220, 160, 100, 40}};
    bool ok = false, gva = false, xemtl = false;
    const char *stage = "attrs";
    int32_t st = -1;
    OSStatus vt = 0;

    empty = CFDictionaryCreate(kCFAllocatorDefault, NULL, NULL, 0,
                               &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
    if (empty == NULL) goto cleanup;
    vals[0] = empty;
    attrs = CFDictionaryCreate(kCFAllocatorDefault, keys, vals, 1,
                               &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
    if (attrs == NULL) goto cleanup;
    if (!make_pb(kSrcW, kSrcH, spec->fmt, attrs, &src, &st, &stage, "create_src", "src_iosurface")) goto cleanup;
    if (!make_pb(spec->dw, spec->dh, (OSType)kCVPixelFormatType_32BGRA, attrs, &dst, &st, &stage, "create_dst", "dst_iosurface")) goto cleanup;
    vt = VTPixelTransferSessionCreate(kCFAllocatorDefault, &session);
    if (vt != 0 || session == NULL) { session = NULL; stage = "create_session"; st = vt ? (int32_t)vt : -1; goto cleanup; }
    if ((st = fill_buffer(dst, (OSType)kCVPixelFormatType_32BGRA, zero)) != 0) { stage = "clear_dst"; goto cleanup; }
    for (int pass = 0; pass < 2; pass++) {
        if ((st = fill_buffer(src, spec->fmt, pat[pass])) != 0) { stage = pass ? "fill_pass1" : "fill_pass0"; goto cleanup; }
        if ((vt = VTPixelTransferSessionTransferImage(session, src, dst)) != 0) { stage = pass ? "transfer_pass1" : "transfer_pass0"; st = (int32_t)vt; goto cleanup; }
        if ((st = verify_bgra(dst, pat[pass], pass == 0)) != 0) { stage = pass ? "verify_pass1" : "verify_pass0"; goto cleanup; }
    }
    ok = true; stage = "done"; st = 0;
cleanup:
    scan_dyld(&gva, &xemtl);
    if (session != NULL) { VTPixelTransferSessionInvalidate(session); CFRelease(session); }
    if (dst != NULL) CFRelease(dst);
    if (src != NULL) CFRelease(src);
    if (attrs != NULL) CFRelease(attrs);
    if (empty != NULL) CFRelease(empty);
    printf("{\"case\":\"%s\",\"ok\":%s,\"stage\":\"%s\",\"status\":%ld,\"apple_gva_loaded\":%s,\"xemtl_loaded\":%s}\n",
           spec->name, ok ? "true" : "false", stage, (long)st, gva ? "true" : "false", xemtl ? "true" : "false");
    return ok ? 0 : 1;
}
