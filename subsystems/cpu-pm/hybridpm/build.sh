#!/bin/bash
# build.sh <Lilu> <MacKernelSDK> <out> [VirtualSMC SDK or VSMC_SDK]
# Same toolchain as NMTrust: Command Line Tools clang + acidanthera MacKernelSDK + the Lilu SDK; no Xcode needed.
set -euo pipefail
cd "$(dirname "$0")"
LILU=$1; MKSDK=$2; OUT=$3; VSMC_SDK=${4:-${VSMC_SDK:-}}; SDK="$LILU/Contents/Resources"; K="$MKSDK/Headers"
[ -f "$SDK/Headers/plugin_start.hpp" ] || { echo "STOP: no Lilu SDK in $LILU (use the DEBUG Lilu.kext)" >&2; exit 1; }
[ -d "$K" ] || { echo "STOP: no MacKernelSDK at $MKSDK" >&2; exit 1; }
if [ -z "$VSMC_SDK" ]; then VSMC_SDK="$(dirname "$LILU")/../vsmc"; fi
[ -f "$VSMC_SDK/VirtualSMCSDK/kern_vsmcapi.hpp" ] || { echo "STOP: no VirtualSMC SDK at $VSMC_SDK" >&2; exit 1; }
mkdir -p "$OUT/FLMHHybridPM.kext/Contents/MacOS"; : > "$OUT/build.err"
FLAGS=(-arch x86_64 -mmacosx-version-min=15.0 -fapple-kext -mkernel -mno-sse -mno-sse2 -nostdinc -I"$K" -isystem "$SDK" -isystem "$VSMC_SDK" -I.
       -DKERNEL -DKERNEL_PRIVATE -DDRIVER_PRIVATE -DAPPLE -DNeXT -DPRODUCT_NAME=FLMHHybridPM -DMODULE_VERSION=0.5.1
       -std=c++17 -fno-rtti -fno-exceptions -fno-builtin -fno-common -O2 -Wall -Wno-unused-parameter -g0)
xcrun clang++ "${FLAGS[@]}" -c FLMHHybridPM.cpp -o "$OUT/hybridpm.o" 2>> "$OUT/build.err" || { cat "$OUT/build.err"; exit 1; }
xcrun clang++ "${FLAGS[@]}" -c FLMHSmcSensors.cpp -o "$OUT/smc.o" 2>> "$OUT/build.err" || { cat "$OUT/build.err"; exit 1; }
xcrun clang++ "${FLAGS[@]}" -Wno-sign-conversion -Wno-shadow -c "$SDK/Library/plugin_start.cpp" -o "$OUT/plugin_start.o" 2>> "$OUT/build.err" || { cat "$OUT/build.err"; exit 1; }
xcrun clang++ -arch x86_64 -mmacosx-version-min=15.0 -fapple-kext -nostdlib -Xlinker -kext -L"$MKSDK/Library/x86_64" -lkmodc++ -lkmod -lcc_kext \
  "$OUT/hybridpm.o" "$OUT/smc.o" "$OUT/plugin_start.o" -o "$OUT/FLMHHybridPM.kext/Contents/MacOS/FLMHHybridPM" 2> "$OUT/link.err" || { cat "$OUT/link.err"; exit 1; }
cp Info.plist "$OUT/FLMHHybridPM.kext/Contents/Info.plist"
# no _kmod_info = the kernel and OpenCore silently skip the kext (the first 0.1.0 trial boot, 2026-12-10)
nm "$OUT/FLMHHybridPM.kext/Contents/MacOS/FLMHHybridPM" | grep -q " D _kmod_info$" || { echo "STOP: no _kmod_info in the binary" >&2; exit 1; }
codesign -f -s - "$OUT/FLMHHybridPM.kext" >/dev/null || { echo "STOP: codesign failed for $OUT/FLMHHybridPM.kext" >&2; exit 1; }
echo "FLMHHybridPM $(shasum -a 256 "$OUT/FLMHHybridPM.kext/Contents/MacOS/FLMHHybridPM" | cut -c1-12) $(stat -f %z "$OUT/FLMHHybridPM.kext/Contents/MacOS/FLMHHybridPM") B, warnings $(grep -c ': warning:' "$OUT/build.err" || true)"
