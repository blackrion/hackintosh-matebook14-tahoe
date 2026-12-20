// Silent real-time CoreAudio output callback jitter & overload (xrun) probe.
// Opens the default macOS output AudioUnit, renders pure digital silence with
// zero heap allocations or locks on the audio thread, listens for CoreAudio
// kAudioDeviceProcessorOverload events, and reports callback timing percentiles.
#import <AudioToolbox/AudioToolbox.h>
#import <CoreAudio/CoreAudio.h>
#import <Foundation/Foundation.h>
#include <mach/mach_time.h>
#include <math.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

enum { MAX_SAMPLES = 32768 };

typedef struct {
    mach_timebase_info_data_t tb;
    uint64_t lastTicks;
    _Atomic uint32_t count;
    uint32_t intervalsUs[MAX_SAMPLES];
} ProbeState;

static OSStatus renderSilence(void *inRefCon,
                              __unused AudioUnitRenderActionFlags *ioActionFlags,
                              __unused const AudioTimeStamp *inTimeStamp,
                              __unused UInt32 inBusNumber,
                              __unused UInt32 inNumberFrames,
                              AudioBufferList *ioData) {
    ProbeState *st = (ProbeState *)inRefCon;
    uint64_t now = mach_absolute_time();
    if (st->lastTicks != 0) {
        uint64_t dtNs = (now - st->lastTicks) * st->tb.numer / st->tb.denom;
        uint32_t idx = atomic_fetch_add_explicit(&st->count, 1, memory_order_relaxed);
        if (idx < MAX_SAMPLES) {
            st->intervalsUs[idx] = (uint32_t)(dtNs / 1000ULL);
        }
    }
    st->lastTicks = now;

    if (ioData) {
        for (UInt32 i = 0; i < ioData->mNumberBuffers; i++) {
            if (ioData->mBuffers[i].mData && ioData->mBuffers[i].mDataByteSize > 0) {
                memset(ioData->mBuffers[i].mData, 0, ioData->mBuffers[i].mDataByteSize);
            }
        }
    }
    return noErr;
}

static int cmpU32(const void *a, const void *b) {
    uint32_t x = *(const uint32_t *)a;
    uint32_t y = *(const uint32_t *)b;
    return (x > y) - (x < y);
}

static uint32_t percentileU32(const uint32_t *sorted, uint32_t n, int pct) {
    if (n == 0) return 0;
    uint32_t idx = (uint32_t)(((uint64_t)pct * n + 99ULL) / 100ULL);
    if (idx > 0) idx--;
    if (idx >= n) idx = n - 1;
    return sorted[idx];
}

static NSString *transportName(UInt32 t) {
    switch (t) {
        case kAudioDeviceTransportTypeBuiltIn: return @"builtin";
        case kAudioDeviceTransportTypeBluetooth:
        case kAudioDeviceTransportTypeBluetoothLE: return @"bluetooth";
        case kAudioDeviceTransportTypeUSB: return @"usb";
        case kAudioDeviceTransportTypeDisplayPort: return @"displayport";
        case kAudioDeviceTransportTypeHDMI: return @"hdmi";
        case kAudioDeviceTransportTypeAirPlay: return @"airplay";
        case kAudioDeviceTransportTypeVirtual: return @"virtual";
        case kAudioDeviceTransportTypeAggregate: return @"aggregate";
        default: return @"other";
    }
}

static NSString *copyDeviceName(AudioDeviceID dev) {
    CFStringRef cfName = NULL;
    UInt32 sz = sizeof(cfName);
    AudioObjectPropertyAddress addr = {
        kAudioObjectPropertyName, kAudioObjectPropertyScopeGlobal, kAudioObjectPropertyElementMain
    };
    if (AudioObjectGetPropertyData(dev, &addr, 0, NULL, &sz, &cfName) == noErr && cfName) {
        return CFBridgingRelease(cfName);
    }
    return @"unknown";
}

static UInt32 outputChannels(AudioDeviceID dev) {
    AudioObjectPropertyAddress addr = {
        kAudioDevicePropertyStreamConfiguration, kAudioDevicePropertyScopeOutput, kAudioObjectPropertyElementMain
    };
    UInt32 sz = 0;
    if (AudioObjectGetPropertyDataSize(dev, &addr, 0, NULL, &sz) != noErr || sz == 0) return 0;
    AudioBufferList *list = malloc(sz);
    if (!list) return 0;
    UInt32 channels = 0;
    if (AudioObjectGetPropertyData(dev, &addr, 0, NULL, &sz, list) == noErr) {
        for (UInt32 i = 0; i < list->mNumberBuffers; i++) channels += list->mBuffers[i].mNumberChannels;
    }
    free(list);
    return channels;
}

int main(int argc, const char **argv) {
    @autoreleasepool {
        BOOL jsonOut = NO;
        double seconds = 3.0;
        for (int i = 1; i < argc; i++) {
            if (!strcmp(argv[i], "--json")) {
                jsonOut = YES;
            } else if (!strcmp(argv[i], "--seconds") && i + 1 < argc) {
                seconds = strtod(argv[++i], NULL);
                if (!isfinite(seconds) || seconds < 0.5) seconds = 0.5;
                if (seconds > 30.0) seconds = 30.0;
            }
        }

        AudioDeviceID dev = kAudioObjectUnknown;
        UInt32 sz = sizeof(dev);
        AudioObjectPropertyAddress defAddr = {
            kAudioHardwarePropertyDefaultOutputDevice,
            kAudioObjectPropertyScopeGlobal,
            kAudioObjectPropertyElementMain,
        };
        OSStatus err = AudioObjectGetPropertyData(kAudioObjectSystemObject, &defAddr, 0, NULL, &sz, &dev);
        if (err != noErr || dev == kAudioObjectUnknown) {
            fprintf(stderr, "ERROR: no default CoreAudio output device (status=%d)\n", (int)err);
            return 2;
        }

        NSString *devName = copyDeviceName(dev);
        Float64 sampleRate = 0;
        sz = sizeof(sampleRate);
        AudioObjectPropertyAddress srAddr = {
            kAudioDevicePropertyNominalSampleRate, kAudioObjectPropertyScopeGlobal, kAudioObjectPropertyElementMain
        };
        if (AudioObjectGetPropertyData(dev, &srAddr, 0, NULL, &sz, &sampleRate) != noErr ||
            !isfinite(sampleRate) || sampleRate <= 0) return 2;

        UInt32 bufFrames = 0;
        sz = sizeof(bufFrames);
        AudioObjectPropertyAddress bfAddr = {
            kAudioDevicePropertyBufferFrameSize, kAudioObjectPropertyScopeGlobal, kAudioObjectPropertyElementMain
        };
        if (AudioObjectGetPropertyData(dev, &bfAddr, 0, NULL, &sz, &bufFrames) != noErr || !bufFrames)
            return 2;

        UInt32 transport = 0;
        sz = sizeof(transport);
        AudioObjectPropertyAddress trAddr = {
            kAudioDevicePropertyTransportType, kAudioObjectPropertyScopeGlobal, kAudioObjectPropertyElementMain
        };
        AudioObjectGetPropertyData(dev, &trAddr, 0, NULL, &sz, &transport);
        UInt32 channels = outputChannels(dev);

        ProbeState *st = calloc(1, sizeof(ProbeState));
        if (!st) return 2;
        mach_timebase_info(&st->tb);

        AudioObjectPropertyAddress ovAddr = {
            kAudioDeviceProcessorOverload, kAudioObjectPropertyScopeGlobal, kAudioObjectPropertyElementMain
        };
        dispatch_queue_t dq = dispatch_queue_create("flmh.coreaudio.overload", DISPATCH_QUEUE_SERIAL);
        // HAL can have a queued notification when the output unit stops.
        // Keep its counter owned by the block, separate from render state.
        __block _Atomic uint32_t overloadCount = 0;
        AudioObjectPropertyListenerBlock ovBlock = ^(__unused UInt32 inNumberAddresses,
                                                     __unused const AudioObjectPropertyAddress *inAddresses) {
            atomic_fetch_add_explicit(&overloadCount, 1, memory_order_relaxed);
        };
        err = AudioObjectAddPropertyListenerBlock(dev, &ovAddr, dq, ovBlock);
        if (err != noErr) {
            fprintf(stderr, "ERROR: CoreAudio overload listener unavailable (status=%d)\n", (int)err);
            free(st);
            return 2;
        }

        AudioComponentDescription desc = {
            .componentType = kAudioUnitType_Output,
            .componentSubType = kAudioUnitSubType_DefaultOutput,
            .componentManufacturer = kAudioUnitManufacturer_Apple,
            .componentFlags = 0,
            .componentFlagsMask = 0,
        };
        AudioComponent comp = AudioComponentFindNext(NULL, &desc);
        AudioUnit unit = NULL;
        if (!comp || AudioComponentInstanceNew(comp, &unit) != noErr) {
            AudioObjectRemovePropertyListenerBlock(dev, &ovAddr, dq, ovBlock);
            free(st);
            fprintf(stderr, "ERROR: failed to create DefaultOutput AudioUnit\n");
            return 2;
        }

        AURenderCallbackStruct cb = { .inputProc = renderSilence, .inputProcRefCon = st };
        err = AudioUnitSetProperty(unit, kAudioUnitProperty_SetRenderCallback,
                                   kAudioUnitScope_Input, 0, &cb, sizeof(cb));
        if (err == noErr) err = AudioUnitInitialize(unit);
        if (err == noErr) err = AudioOutputUnitStart(unit);
        if (err != noErr) {
            AudioComponentInstanceDispose(unit);
            AudioObjectRemovePropertyListenerBlock(dev, &ovAddr, dq, ovBlock);
            free(st);
            fprintf(stderr, "ERROR: failed to start AudioUnit (status=%d)\n", (int)err);
            return 2;
        }

        usleep((useconds_t)(seconds * 1e6));

        AudioOutputUnitStop(unit);
        AudioUnitUninitialize(unit);
        AudioComponentInstanceDispose(unit);
        err = AudioObjectRemovePropertyListenerBlock(dev, &ovAddr, dq, ovBlock);
        dispatch_sync(dq, ^{});
        AudioDeviceID finalDevice = kAudioObjectUnknown;
        sz = sizeof(finalDevice);
        BOOL stable = AudioObjectGetPropertyData(kAudioObjectSystemObject, &defAddr, 0, NULL,
                                                 &sz, &finalDevice) == noErr && finalDevice == dev;
        uint32_t rawCount = atomic_load_explicit(&st->count, memory_order_relaxed);
        uint32_t stored = rawCount < MAX_SAMPLES ? rawCount : MAX_SAMPLES;
        uint32_t overloads = atomic_load_explicit(&overloadCount, memory_order_relaxed);

        // Skip first 2 startup callbacks when evaluating steady-state jitter/lateness.
        uint32_t skip = stored > 4 ? 2 : 0;
        uint32_t n = stored > skip ? (stored - skip) : 0;
        uint32_t *sorted = n ? malloc(n * sizeof(uint32_t)) : NULL;
        double nominalUs = (double)bufFrames * 1e6 / sampleRate;
        uint32_t lateThresholdUs = (uint32_t)llround(nominalUs * 1.5);
        uint32_t lateCount = 0;
        if (sorted) {
            memcpy(sorted, st->intervalsUs + skip, n * sizeof(uint32_t));
            for (uint32_t i = 0; i < n; i++) {
                if (sorted[i] > lateThresholdUs) lateCount++;
            }
            qsort(sorted, n, sizeof(uint32_t), cmpU32);
        }

        uint32_t p50 = percentileU32(sorted, n, 50);
        uint32_t p95 = percentileU32(sorted, n, 95);
        uint32_t p99 = percentileU32(sorted, n, 99);
        uint32_t mx = n ? sorted[n - 1] : 0;
        BOOL ok = (stable && err == noErr && sorted && n >= 20 && rawCount == stored &&
                   overloads == 0 && lateCount == 0);

        if (jsonOut) {
            NSDictionary *payload = @{
                @"ok": @(ok),
                @"same_output_at_end": @(stable),
                @"truncated": @(rawCount != stored),
                @"transport": transportName(transport),
                @"sample_rate_hz": @(sampleRate),
                @"channels": @(channels),
                @"buffer_frames": @(bufFrames),
                @"nominal_period_ms": @(round(nominalUs / 10.0) / 100.0),
                @"duration_s": @(seconds),
                @"callbacks": @(n),
                @"overload_xruns": @(overloads),
                @"late_callbacks": @(lateCount),
                @"interval_p50_ms": @(round((double)p50 / 10.0) / 100.0),
                @"interval_p95_ms": @(round((double)p95 / 10.0) / 100.0),
                @"interval_p99_ms": @(round((double)p99 / 10.0) / 100.0),
                @"interval_max_ms": @(round((double)mx / 10.0) / 100.0),
            };
            NSData *data = [NSJSONSerialization dataWithJSONObject:payload options:0 error:nil];
            fwrite(data.bytes, 1, data.length, stdout);
            fputc('\n', stdout);
        } else {
            printf("CoreAudio output: %s (%s, %uch, %.0f Hz, %u frames, nominal %.2f ms)\n",
                   devName.UTF8String, transportName(transport).UTF8String,
                   (unsigned)channels, sampleRate, (unsigned)bufFrames, nominalUs / 1000.0);
            printf("  callbacks=%u overloads=%u late(>1.5x)=%u p50=%.2fms p95=%.2fms p99=%.2fms max=%.2fms [%s]\n",
                   n, overloads, lateCount, p50 / 1000.0, p95 / 1000.0, p99 / 1000.0, mx / 1000.0,
                   ok ? "PASS" : "FAIL");
        }
        free(sorted);
        free(st);
        return ok ? 0 : 1;
    }
}
