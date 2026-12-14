#import <CoreFoundation/CoreFoundation.h>
#import <CoreGraphics/CoreGraphics.h>
#import <Foundation/Foundation.h>
#import <IOKit/IOKitLib.h>
#import <Metal/Metal.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

static NSString *sanitizeServiceClass(io_service_t svc, const char *clsName) {
    static const char *const kCls[] = {
        "NMXAccel", "IntelAccelerator", "AGXAccelerator", "AMDAccelerator", "IOAccelerator",
    };
    size_t n = sizeof(kCls) / sizeof(kCls[0]);
    for (size_t i = 0; i < n; i++)
        if (strcmp(clsName, kCls[i]) == 0) return [NSString stringWithUTF8String:kCls[i]] ?: @"other";
    for (size_t i = 0; i + 1 < n; i++)
        if (IOObjectConformsTo(svc, kCls[i])) return [NSString stringWithUTF8String:kCls[i]] ?: @"other";
    return @"other";
}

static NSString *sanitizeGenValue(id val) {
    if (![val isKindOfClass:[NSString class]]) return @"other";
    NSString *s = (NSString *)val;
    NSUInteger len = s.length;
    if (len < 4 || len > 16 || ![s hasPrefix:@"Gen"]) return @"other";
    for (NSUInteger i = 3; i < len; i++) {
        unichar c = [s characterAtIndex:i];
        if (c < '0' || c > '9') return @"other";
    }
    return s;
}

static NSString *sanitizeBundleName(id val) {
    if (![val isKindOfClass:[NSString class]]) return @"other";
    NSString *s = (NSString *)val;
    NSUInteger len = s.length, start = 0;
    if (len == 0) return @"other";
    for (NSUInteger i = len; i > 0; i--) {
        unichar c = [s characterAtIndex:i - 1];
        if (c == '/' || c == '\\') { start = i; break; }
    }
    NSString *base = (start == 0) ? s : [s substringFromIndex:start];
    NSUInteger blen = base.length;
    if (blen == 0 || blen > 64 || [base containsString:@".."]) return @"other";
    for (NSUInteger i = 0; i < blen; i++) {
        unichar c = [base characterAtIndex:i];
        BOOL alpha = (c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z');
        BOOL ok = alpha || (c >= '0' && c <= '9') || c == '.' || c == '_' || c == '-';
        if (!ok || (i == 0 && !alpha)) return @"other";
    }
    NSArray<NSString *> *prefixes = @[
        @"XeMTL", @"XeVA", @"XeGfx", @"AppleIntel", @"AppleGVA",
        @"AGXMetal", @"AMDRadeon", @"AMDMTL", @"IntelGraphics", @"IntelMTL", @"IntelVA",
    ];
    for (NSString *p in prefixes) if ([base hasPrefix:p]) return base;
    return @"other";
}

static id sanitizeRendererID(id val) {
    if (![val isKindOfClass:[NSNumber class]]) return @"invalid";
    CFTypeRef ref = (__bridge CFTypeRef)val;
    if (CFGetTypeID(ref) != CFNumberGetTypeID()) return @"invalid";
    if (CFNumberIsFloatType((CFNumberRef)ref)) return @"invalid";
    int64_t n = 0;
    if (!CFNumberGetValue((CFNumberRef)ref, kCFNumberSInt64Type, &n)) return @"invalid";
    if (n <= 0 || n > (int64_t)UINT32_MAX) return @"invalid";
    return @(n);
}

static id sanitizePipeBool(id val) {
    if (val == nil) return @"invalid";
    CFTypeRef ref = (__bridge CFTypeRef)val;
    if (CFGetTypeID(ref) != CFBooleanGetTypeID()) return @"invalid";
    return CFBooleanGetValue((CFBooleanRef)ref) ? @YES : @NO;
}

int main(int argc, char **argv) {
    if (argc != 2 || strcmp(argv[1], "--collect") != 0) return 2;
    @autoreleasepool {
        id<MTLDevice> dev = MTLCreateSystemDefaultDevice();
        uint64_t regID = (dev != nil) ? dev.registryID : 0;
        if (regID == 0) return 1;
        CGDirectDisplayID mainDisplay = CGMainDisplayID();
        id<MTLDevice> mainDev = (mainDisplay != kCGNullDirectDisplay)
            ? CGDirectDisplayCopyCurrentMetalDevice(mainDisplay)
            : nil;
        uint64_t mainRegID = (mainDev != nil) ? mainDev.registryID : 0;
        id mainDisplayMatch = [NSNull null];
        if (regID != 0 && mainRegID != 0) mainDisplayMatch = (mainRegID == regID) ? @YES : @NO;
        CFMutableDictionaryRef idMatch = IORegistryEntryIDMatching(regID);
        if (idMatch == NULL) return 1;
        io_service_t svc = IOServiceGetMatchingService(kIOMainPortDefault, idMatch);
        if (svc == IO_OBJECT_NULL) return 1;

        uint64_t svcID = 0;
        io_name_t clsName = {0};
        if (IORegistryEntryGetRegistryEntryID(svc, &svcID) != KERN_SUCCESS ||
            svcID != regID || IOObjectGetClass(svc, clsName) != KERN_SUCCESS) {
            IOObjectRelease(svc);
            return 1;
        }
        CFMutableDictionaryRef accMatch = IOServiceMatching("IOAccelerator");
        io_iterator_t iter = IO_OBJECT_NULL;
        if (accMatch == NULL ||
            IOServiceGetMatchingServices(kIOMainPortDefault, accMatch, &iter) != KERN_SUCCESS ||
            iter == IO_OBJECT_NULL) {
            if (iter != IO_OBJECT_NULL) IOObjectRelease(iter);
            IOObjectRelease(svc);
            return 1;
        }
        NSUInteger accelCount = 0;
        BOOL accelMatch = NO;
        BOOL enumOK = YES;
        for (io_registry_entry_t e = IOIteratorNext(iter); e != IO_OBJECT_NULL; e = IOIteratorNext(iter)) {
            uint64_t eid = 0;
            kern_return_t idkr = IORegistryEntryGetRegistryEntryID(e, &eid);
            IOObjectRelease(e);
            if (idkr != KERN_SUCCESS || eid == 0) {
                enumOK = NO;
                break;
            }
            accelCount++;
            if (eid == regID) accelMatch = YES;
        }
        if (enumOK && !IOIteratorIsValid(iter)) enumOK = NO;
        IOObjectRelease(iter);
        if (!enumOK) {
            IOObjectRelease(svc);
            return 1;
        }

        CFMutableDictionaryRef cfProps = NULL;
        kern_return_t kr = IORegistryEntryCreateCFProperties(svc, &cfProps, kCFAllocatorDefault, 0);
        NSString *service = sanitizeServiceClass(svc, clsName);
        IOObjectRelease(svc);
        if (kr != KERN_SUCCESS || cfProps == NULL) { if (cfProps != NULL) CFRelease(cfProps); return 1; }
        id rawObj = CFBridgingRelease(cfProps);
        if (![rawObj isKindOfClass:[NSDictionary class]]) return 1;
        NSDictionary *raw = (NSDictionary *)rawObj;

        NSMutableDictionary *props = [NSMutableDictionary dictionary];
        if (raw[@"IOGVAScaler"] != nil) props[@"IOGVAScaler"] = sanitizeGenValue(raw[@"IOGVAScaler"]);
        if (raw[@"IOGVACodec"] != nil) props[@"IOGVACodec"] = sanitizeGenValue(raw[@"IOGVACodec"]);
        if (raw[@"IOVARendererID"] != nil) props[@"IOVARendererID"] = sanitizeRendererID(raw[@"IOVARendererID"]);
        if (raw[@"IODVDBundleName"] != nil) props[@"IODVDBundleName"] = sanitizeBundleName(raw[@"IODVDBundleName"]);
        if (raw[@"MetalPluginName"] != nil) props[@"MetalPluginName"] = sanitizeBundleName(raw[@"MetalPluginName"]);
        id rawCaps = raw[@"IOAccelDisplayPipeCapabilities"];
        if (rawCaps != nil) {
            if ([rawCaps isKindOfClass:[NSDictionary class]]) {
                NSDictionary *rp = (NSDictionary *)rawCaps;
                NSMutableDictionary *pipe = [NSMutableDictionary dictionary];
                if (rp[@"DisplayPipeSupported"] != nil)
                    pipe[@"DisplayPipeSupported"] = sanitizePipeBool(rp[@"DisplayPipeSupported"]);
                if (rp[@"TransactionsSupported"] != nil)
                    pipe[@"TransactionsSupported"] = sanitizePipeBool(rp[@"TransactionsSupported"]);
                if (pipe.count > 0) props[@"IOAccelDisplayPipeCapabilities"] = pipe;
            } else {
                props[@"IOAccelDisplayPipeCapabilities"] = @"invalid";
            }
        }
        NSDictionary *out = @{
            @"service": service, @"accelerator_count": @(accelCount),
            @"accelerator_match": @(accelMatch), @"main_display_match": mainDisplayMatch,
            @"properties": props,
        };
        NSData *json = [NSJSONSerialization dataWithJSONObject:out options:NSJSONWritingSortedKeys error:nil];
        if (json == nil || fwrite(json.bytes, 1, json.length, stdout) != json.length ||
            fputc('\n', stdout) == EOF || fflush(stdout) != 0) return 1;
    }
    return 0;
}
