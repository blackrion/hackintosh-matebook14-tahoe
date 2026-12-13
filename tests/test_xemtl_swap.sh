#!/bin/bash
# Offline tests for subsystems/graphics-metal/xemtl-swap.sh against a scratch GPUBundles tree (no root, no NMTrust sync).
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
fail() { echo "FAIL: $*" >&2; exit 1; }
s="$(mktemp -d)"; trap 'rm -rf "$s"' EXIT
export XEMTL_GPUBUNDLES="$s/GPUBundles" XEMTL_SWAP_NO_SYNC=1
mkdir -p "$XEMTL_GPUBUNDLES/XeMTLDriver.bundle/Contents/MacOS"
mk() { printf '#import <Foundation/Foundation.h>\n@interface XeMTLDevice : NSObject @end\n@implementation XeMTLDevice\n- (const char *)v { return "marker_%s"; }\n@end\n' "$1" > "$s/p$1.m"
       xcrun clang -arch x86_64 -bundle -fobjc-arc -framework Foundation "$s/p$1.m" -o "$s/p$1" || fail "fixture build"; }
mk 1; mk 2
cp "$s/p1" "$XEMTL_GPUBUNDLES/XeMTLDriver.bundle/Contents/MacOS/XeMTLDriver"
live="$XEMTL_GPUBUNDLES/XeMTLDriver.bundle/Contents/MacOS/XeMTLDriver"
bash ../subsystems/graphics-metal/xemtl-swap.sh install "$s/p2" >/dev/null
strings -a "$live" | grep -q marker_2 || fail "install did not put the new binary live"
[ "$(ls "$XEMTL_GPUBUNDLES/.xemtl-backup" | wc -l | tr -d ' ')" = 1 ] || fail "no backup kept"
bash ../subsystems/graphics-metal/xemtl-swap.sh rollback >/dev/null
strings -a "$live" | grep -q marker_1 || fail "rollback did not restore the old binary"
# refuses a file that is not an XeMTL plugin bundle, live binary untouched
echo 'not a plugin' > "$s/bogus"
bash ../subsystems/graphics-metal/xemtl-swap.sh install "$s/bogus" >/dev/null 2>&1 && fail "accepted a non-Mach-O file"
strings -a "$live" | grep -q marker_1 || fail "a refused install changed the live binary"
# keeps at most 3 backups
for i in 1 2 3 4; do bash ../subsystems/graphics-metal/xemtl-swap.sh install "$s/p2" >/dev/null; sleep 1; done
[ "$(ls "$XEMTL_GPUBUNDLES/.xemtl-backup" | wc -l | tr -d ' ')" -le 3 ] || fail "backup rotation"
# a large real-size binary must pass the class check too (pipefail + early-exit grep regression)
# the class name early in the string table, then ~1.5 MB of printable strings after it, as in the real plugin
{ printf '#import <Foundation/Foundation.h>\n@interface XeMTLDevice : NSObject @end\n@implementation XeMTLDevice @end\n'
  printf 'const char *const early = "XeMTLDevice early marker";\nconst char *const pad[] = {\n'
  awk 'BEGIN { for (i = 0; i < 60000; i++) printf "\"padding string number %08d\",\n", i }'
  printf '};\n'; } > "$s/big.m"
xcrun clang -arch x86_64 -bundle -fobjc-arc -framework Foundation "$s/big.m" -o "$s/big" || fail "fixture build (big)"
bash ../subsystems/graphics-metal/xemtl-swap.sh install "$s/big" >/dev/null || fail "large plugin binary refused"
echo "PASS: xemtl-swap.sh install / rollback / refusal / rotation"
