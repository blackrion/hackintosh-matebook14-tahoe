#!/bin/bash
# Offline tests for subsystems/graphics-metal/xemtl-swap.sh against a scratch GPUBundles tree (no root, no NMTrust sync).
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
fail() { echo "FAIL: $*" >&2; exit 1; }
s="$(mktemp -d "${TMPDIR:-/tmp}/xemtl-swap.XXXXXX")"; trap 'rm -rf "$s"' EXIT
export XEMTL_GPUBUNDLES="$s/GPUBundles" XEMTL_SWAP_NO_SYNC=1 XEMTL_SWAP_NO_SNAPSHOT=0
live="$XEMTL_GPUBUNDLES/XeMTLDriver.bundle/Contents/MacOS/XeMTLDriver"
bk="$XEMTL_GPUBUNDLES/.xemtl-backup"
mkdir -p "${live%/*}"
bundle="$XEMTL_GPUBUNDLES/XeMTLDriver.bundle"
seal="$bundle/Contents/_CodeSignature/CodeResources"
cat > "$bundle/Contents/Info.plist" <<'PLIST'
<plist version="1.0"><dict>
<key>CFBundleExecutable</key><string>XeMTLDriver</string>
<key>CFBundleIdentifier</key><string>org.watchthelight.XeMTLDriver</string>
<key>CFBundlePackageType</key><string>BNDL</string>
</dict></plist>
PLIST
sealed() { codesign --verify --deep --strict "$bundle" || fail "broken bundle"; }
# Freeze the backup timestamp even if the test straddles a second boundary.
printf '#!/bin/bash\necho 20261214-120000\n' > "$s/date"
chmod +x "$s/date"
# Fake tmutil backed by a state file in $s to test real APFS snapshot delta verification.
snap_db="$s/snaps.txt"
snap_mode="$s/tmutil.mode"
printf 'com.apple.TimeMachine.2026-12-14-115900.local\n' > "$snap_db"
printf 'ok\n' > "$snap_mode"
cat > "$s/tmutil" <<TM
#!/bin/bash
set -euo pipefail
mode="\$(cat "$snap_mode")"
case "\${1:-}" in
  listlocalsnapshots)
    [ "\$mode" != "fail_list" ] || exit 1
    echo "Snapshots for disk /:"
    cat "$snap_db"
    ;;
  localsnapshot)
    [ "\$mode" != "fail_create" ] || exit 1
    if [ "\$mode" = "ok" ]; then
      n="\$(wc -l < "$snap_db" | tr -d ' ')"
      printf 'com.apple.TimeMachine.2026-12-14-1200%02d.local\n' "\$n" >> "$snap_db"
    fi
    echo "Created local snapshot"
    ;;
  *) exit 2 ;;
esac
TM
chmod +x "$s/tmutil"
swap() { PATH="$s:$PATH" bash ../subsystems/graphics-metal/xemtl-swap.sh "$@" >/dev/null; }

# Real x86_64 Objective-C bundles without Foundation headers.
mk() {
  local name="$1"; shift
  xcrun clang -arch x86_64 -bundle -lobjc -x objective-c - "$@" -o "$s/$name" <<EOF || fail "fixture build: $name"
__attribute__((objc_root_class)) @interface XeMTLDevice @end
@implementation XeMTLDevice
- (const char *)v { return "marker_$name"; }
@end
EOF
}
mk p1 &
build=$!
mk p2
wait "$build"

# Put >1.5 MB of strings after the class name without compiling 60,000 literals.
(
  awk 'BEGIN { for (i = 0; i < 60000; i++) printf "padding string number %08d%c", i, 0 }' > "$s/pad"
  mk big -Wl,-sectcreate,__DATA,__pad,"$s/pad"
) &
build=$!
cp "$s/p1" "$live"
swap install "$s/p2"
sealed
grep -aq marker_p2 "$live" || fail "install did not put the new binary live"
first=("$bk"/*.XeMTLDriver)
[ "${#first[@]}" = 1 ] && cmp -s "${first[0]}" "$s/p1" || fail "original backup missing"
swap rollback
sealed
grep -aq marker_p1 "$live" || fail "rollback did not restore the old binary"
echo 'not a plugin' > "$s/bogus"
swap install "$s/bogus" 2>/dev/null && fail "accepted a non-Mach-O file"
grep -aq marker_p1 "$live" || fail "a refused install changed the live binary"

# Consecutive installs of the same binary must preserve both identical preimages.
swap install "$s/p2"
cp "$live" "$s/signed"
swap install "$s/p2"
before=("$bk"/*.XeMTLDriver)
[ "${#before[@]}" = 3 ] && [ -e "${first[0]}" ] || fail "backup rotation"
swap install "$s/p1"
after=("$bk"/*.XeMTLDriver)
[ "${#after[@]}" = 3 ] && [ ! -e "${before[0]}" ] || fail "same-second rotation"
cmp -s "${after[1]}" "$s/signed" && cmp -s "${after[2]}" "$s/signed" || fail "same-second backups"
wait "$build"
# The newest backup must win even when the live file has an older mtime.
touch -t 200001010000 "$live"
swap install "$s/big" || fail "large plugin binary refused"
swap rollback
grep -aq marker_p1 "$live" || fail "rollback did not select newest backup"

# Reproduce a loose replacement under stale CodeResources, including
# legacy rollback where the old driver must be bound to resources again.
cp "$s/p1" "$s/loose"
codesign -s - "$s/loose"
cp "$s/loose" "$live"
codesign --verify --deep --strict "$bundle" 2>/dev/null && fail "expected stale signature"
swap install "$s/p2"
sealed
swap rollback
sealed
grep -aq marker_p1 "$live" || fail "lost stale backup driver"
echo "PASS: stale envelope / legacy rollback reseal"

# Pre-write APFS snapshot guard: refuse install/rollback before touching $live or $bk when snapshot fails or adds nothing.
for bad_mode in fail_list fail_create no_delta; do
  printf '%s\n' "$bad_mode" > "$snap_mode"
  before_bk=("$bk"/*.XeMTLDriver)
  swap install "$s/p2" 2>/dev/null && fail "install succeeded under snapshot mode=$bad_mode"
  grep -aq marker_p1 "$live" || fail "failed snapshot ($bad_mode) modified live binary"
  after_bk=("$bk"/*.XeMTLDriver)
  [ "${#before_bk[@]}" = "${#after_bk[@]}" ] || fail "failed snapshot ($bad_mode) touched backups"
  swap rollback 2>/dev/null && fail "rollback succeeded under snapshot mode=$bad_mode"
  grep -aq marker_p1 "$live" || fail "failed rollback snapshot ($bad_mode) modified live binary"
done
printf 'ok\n' > "$snap_mode"
# Also verify creating the very first APFS snapshot from an empty list succeeds.
: > "$snap_db"
swap install "$s/p2" || fail "install failed starting from zero existing snapshots"
grep -aq marker_p2 "$live" || fail "install from zero snapshots did not update live binary"
echo "PASS: xemtl-swap.sh install / rollback / refusal / rotation / snapshot guard"

# A signed translator is required even for candidates from before package receipts.
mac=${live%/*}
xe=libxemtl_translate.dylib
nv=libnvmtl_translate.dylib
fallback="$XEMTL_GPUBUNDLES/xemtl"
pkg="$s/package"
mkdir -p "$pkg" "$fallback" "$mac/air-runtime"
mkdir -p "$bundle/Contents/Resources"
echo keep > "$bundle/Contents/Resources/fixture"

cp "$s/p1" "$pkg/XeMTLDriver"
for n in 1 2; do
  echo "int nvmtl_translate(void) {return $n;}" | xcrun clang -arch x86_64 -dynamiclib -x c - -o "$s/lib$n"
  codesign -f -s - "$s/lib$n"
done
cp "$s/lib1" "$mac/air-runtime/runtime.dylib"
remember_old() {
  codesign -f -s - "$bundle"
  sealed
  cp "$live" "$s/old-driver"
  cp "$seal" "$s/old-seal"
}
remember_old
cp "$s/lib1" "$fallback/$xe"
cp "$s/lib2" "$pkg/$nv"
check_old() {
  sealed
  cmp "$seal" "$s/old-seal" || fail "original seal not restored"
  cmp "$s/old-driver" "$live" && cmp "$s/lib1" "$fallback/$xe" &&
    [ ! -e "$mac/$xe" ] && [ ! -e "$mac/$nv" ] || fail "original layout not restored"
}
check_new() {
  grep -aq marker_p1 "$live" || fail "new driver missing"
  for f in "$mac/$xe" "$mac/$nv" "$fallback/$xe"; do
    cmp "$s/lib2" "$f" || fail "stale translator: $f"
    codesign --verify --strict "$f"
  done
  sealed
  cmp "$s/lib1" "$mac/air-runtime/runtime.dylib" || fail "runtime changed"
  grep -q keep "$bundle/Contents/Resources/fixture" || fail "lost resource"
}
swap install "$pkg/XeMTLDriver"
check_new
backups=("$bk"/*.XeMTLDriver)
side="${backups[${#backups[@]}-1]}.files"
oldlib="$side/xemtl/$xe"
cmp "$s/old-seal" "$side/_CodeSignature/CodeResources"
mv "$side/_CodeSignature/CodeResources" "$s/missing-seal"
swap rollback 2>/dev/null && fail "accepted missing backup seal"
check_new
mv "$s/missing-seal" "$side/_CodeSignature/CodeResources"
cmp "$s/lib1" "$oldlib" || fail "missing translator backup"
mv "$oldlib" "$s/missing"
swap rollback 2>/dev/null && fail "accepted missing backup library"
check_new
cp "$s/lib2" "$oldlib"
swap rollback 2>/dev/null && fail "accepted wrong backup hash"
check_new
mv "$s/missing" "$oldlib"
swap rollback
check_old

cp "$s/lib1" "$pkg/$xe"
swap install "$pkg/XeMTLDriver" 2>/dev/null && fail "accepted conflicting aliases"
rm "$pkg/$nv"
cp "$s/p1" "$pkg/$xe"
swap install "$pkg/XeMTLDriver" 2>/dev/null && fail "accepted bundle as translator"
cp "$s/lib2" "$pkg/$xe"
codesign --remove-signature "$pkg/$xe"
swap install "$pkg/XeMTLDriver" 2>/dev/null && fail "accepted unsigned library"
check_old

# Exercise the same receipt format that the builder publishes.
cp "$s/lib2" "$pkg/$xe"
cp "$s/lib2" "$pkg/$nv"
for f in LICENSE COPYING THIRD-PARTY-NOTICES-TRANSLATOR.txt; do echo fixture > "$pkg/$f"; done
python3 -B - "$pkg" <<'PY'
import hashlib, json, pathlib, sys
p = pathlib.Path(sys.argv[1])
(p / "XeMTLDriver.sha256.json").write_text(json.dumps(
    {f.name: hashlib.sha256(f.read_bytes()).hexdigest() for f in p.iterdir()}))
PY
rm "$pkg/$nv"
swap install "$pkg/XeMTLDriver" 2>/dev/null && fail "accepted partial package"
rm "$pkg/$xe"
swap install "$pkg/XeMTLDriver" 2>/dev/null && fail "downgraded incomplete package to driver-only"
cp "$s/lib1" "$pkg/$xe"
cp "$s/lib1" "$pkg/$nv"
swap install "$pkg/XeMTLDriver" 2>/dev/null && fail "accepted stale receipt"
check_old
cp "$s/lib2" "$pkg/$xe"
cp "$s/lib2" "$pkg/$nv"

# A private copy can invoke only this fixture, never the system trust script.
mkdir -p "$s/mock/graphics-metal" "$s/mock/security"
cp ../subsystems/graphics-metal/xemtl-swap.sh "$s/mock/graphics-metal/"
cat > "$s/mock/security/nmtrust-sync.sh" <<'MOCK'
set -eu
if [ -f "$XEMTL_GPUBUNDLES/inject" ]; then
  mode=$(cat "$XEMTL_GPUBUNDLES/inject")
  rm "$XEMTL_GPUBUNDLES/inject"
  if [ "$mode" = double_failure ]; then
    echo broken > "$(cat "$XEMTL_GPUBUNDLES/cache_target")"
    echo second > "$XEMTL_GPUBUNDLES/inject"
  elif [ "$mode" = second ]; then
    echo "compensating sync failed" >&2
    exit 2
  elif [ "$mode" = cache_mismatch ]; then
    echo broken > "$(cat "$XEMTL_GPUBUNDLES/cache_target")"
  elif [ "$mode" = anv_mismatch ]; then
    echo broken > "$XEMTL_GPUBUNDLES/xemtl/libvulkan_intel.dylib"
  elif [ "$mode" = mismatch ]; then
    echo broken > "$XEMTL_GPUBUNDLES/xemtl/libxemtl_translate.dylib"
  else
    exit 1
  fi
fi
MOCK
inject() {
  echo "$1" > "$XEMTL_GPUBUNDLES/inject"
  shift
  PATH="$s:$PATH" XEMTL_SWAP_NO_SYNC=0 bash "$s/mock/graphics-metal/xemtl-swap.sh" "$@" 2>/dev/null &&
    fail "injected failure did not abort"
  [ ! -e "$XEMTL_GPUBUNDLES/inject" ] || fail "never reached sync"
}
# A paired update is explicit, verifies the unchanged dependency and has
# a single rollback point for both binaries. No fixture is loaded.
pair="$s/pair"
anv=libvulkan_intel.dylib
drm=libdrm.2.dylib
mkdir -p "$pair/xemtl"
cp "$s/p1" "$pair/XeMTLDriver"
echo 'int fixture_drm(void) {return 42;}' | xcrun clang -arch x86_64 -dynamiclib \
  -install_name "@loader_path/$drm" -x c - -o "$fallback/$drm"
codesign -f -s - "$fallback/$drm"
for n in 1 2; do
  xcrun clang -arch x86_64 -dynamiclib -install_name "@loader_path/$anv" \
    "$fallback/$drm" -x c - -o "$s/anv$n" <<EOF
extern int fixture_drm(void);
int vk_icdGetInstanceProcAddr(void) {return fixture_drm() + $n;}
void vk_icdGetPhysicalDeviceProcAddr(void) {}
void vk_icdNegotiateLoaderICDInterfaceVersion(void) {}
void anv_xemtl_cmd_exclusive(void) {}
void anv_xemtl_cmd_use_memory(void) {}
void anv_xemtl_memory_explicit(void) {}
void anv_xemtl_stats(void) {}
void anv_xemtl_trim_bo_cache(void) {}
EOF
  codesign -f -s - "$s/anv$n"
done
cp "$s/anv1" "$fallback/$anv"
cp "$s/anv2" "$pair/xemtl/$anv"
cp "$fallback/$drm" "$pair/xemtl/$drm"
swap install "$pair/XeMTLDriver" --anv 2>/dev/null && fail "accepted missing ANV receipt"
python3 -B - "$pair" <<'PY'
import hashlib, json, pathlib, sys
root = pathlib.Path(sys.argv[1])
files = ("XeMTLDriver", "xemtl/libvulkan_intel.dylib", "xemtl/libdrm.2.dylib")
(root / "XeMTLDriver.anv.sha256.json").write_text(json.dumps(
    {name: hashlib.sha256((root / name).read_bytes()).hexdigest() for name in files}))
PY
swap install "$pair/XeMTLDriver" 2>/dev/null && fail "silently omitted requested ANV"
cp "$s/anv1" "$pair/xemtl/$anv"
swap install "$pair/XeMTLDriver" --anv 2>/dev/null && fail "accepted mismatched ANV"
cp "$s/anv2" "$pair/xemtl/$anv"
inject anv_mismatch install "$pair/XeMTLDriver" --anv
check_old
cmp "$s/anv1" "$fallback/$anv"
swap install "$pair/XeMTLDriver" --anv
cmp "$s/anv2" "$fallback/$anv"
sealed
echo drift > "$fallback/$drm"
swap rollback 2>/dev/null && fail "ignored libdrm drift"
cmp "$s/anv2" "$fallback/$anv"
cp "$pair/xemtl/$drm" "$fallback/$drm"
inject failure rollback
cmp "$s/anv2" "$fallback/$anv"
swap rollback
check_old
cmp "$s/anv1" "$fallback/$anv"
cmp "$pair/xemtl/$drm" "$fallback/$drm"
echo "PASS: paired ANV and plugin update, dependency guard, sync recovery and rollback"

inject mismatch install "$pkg/XeMTLDriver"
check_old
swap install "$pkg/XeMTLDriver"
check_new
inject failure rollback
check_new
swap rollback
check_old
# Existing local aliases may have distinct preimages. Restore both exactly.
cp "$s/lib1" "$mac/$nv"
cp "$s/lib1" "$mac/$xe"
remember_old
swap install "$pkg/XeMTLDriver"
check_new
swap rollback
cmp "$s/old-driver" "$live"
for f in "$mac/$xe" "$mac/$nv" "$fallback/$xe"; do cmp "$s/lib1" "$f"; done
echo "PASS: signed translator set / fallback / receipt / partial backup / atomic recovery"

# Driver-only installs leave even an unsigned, unused legacy alias untouched.
codesign --verify --strict "$mac/$xe"
cp "$s/lib2" "$s/unsigned-nv"
codesign --remove-signature "$s/unsigned-nv"
cp "$s/unsigned-nv" "$fallback/$nv"
codesign --verify "$fallback/$nv" 2>/dev/null && fail "expected unsigned NV fixture"
swap install "$s/p1"
grep -aq marker_p1 "$live" || fail "driver-only install failed"
cmp "$s/unsigned-nv" "$fallback/$nv"
# A changed alias would require installing the unsigned backup. Refuse it.
cp "$s/lib1" "$fallback/$nv"
swap rollback 2>/dev/null && fail "restored an unsigned library over a changed alias"
grep -aq marker_p1 "$live" || fail "refused rollback changed driver"
cmp "$s/lib1" "$fallback/$nv"
cp "$s/unsigned-nv" "$fallback/$nv"
swap rollback
cmp "$s/old-driver" "$live"
cmp "$s/unsigned-nv" "$fallback/$nv"
for f in "$mac/$xe" "$mac/$nv" "$fallback/$xe"; do cmp "$s/lib1" "$f"; done
echo "PASS: driver-only rollback preserves signed local and unsigned external translators"

cp ../subsystems/graphics-metal/spvcache_rebake.py "$s/mock/graphics-metal/"
cp "$s/lib1" "$fallback/$nv"
# Exercise receipt and transaction handling even on hosts without a translator.
# Only substitute a validator for success paths if the real tool is absent.
export XEMTL_SPIRV_VAL="$(command -v spirv-val || echo /usr/bin/true)"
fixture() {
  python3 -B - "$pkg" "$xe" "$1" "${2:-}" <<'PY'
import json, sys
from pathlib import Path
from test_spvcache_rebake import SHADER, companion_fixture, spv
p, lib, mode = Path(sys.argv[1]), *sys.argv[2:4]
blob = {"header": SHADER[:20], "short": SHADER[:-4]}.get(mode, SHADER)
digest = companion_fixture(p / "spvcache", spv.sha((p / lib).read_bytes()), blob)
if mode == "refused":
    manifest = p / "spvcache" / spv.MANIFEST
    cache_doc = json.loads(manifest.read_bytes())
    cache_doc.update(format="spvcache-v2", pairs={}, refused=[sys.argv[4]])
    manifest.write_text(json.dumps(cache_doc))
    digest = spv.sha(manifest.read_bytes())
if mode != "stray":
    path = p / "XeMTLDriver.sha256.json"
    doc = json.loads(path.read_bytes())
    doc["spvcache/spvcache.sha256.json"] = digest
    path.write_text(json.dumps(doc))
PY
}
refuse_cache() {
  swap install "$pkg/XeMTLDriver" 2>"$s/error" && fail "accepted $1"
  grep -Fq "$1" "$s/error" || { cat "$s/error"; fail "unexpected refusal"; }
  [ ! -e "$fallback/spvcache" ] || fail "published rejected cache"
  cmp "$s/old-driver" "$live"
}
fixture stray
refuse_cache "spvcache directory and receipt must match"
for mode in header short; do
  fixture "$mode"
  refuse_cache "SPIR-V"
done
fixture valid
XEMTL_SPIRV_VAL="$s/missing" refuse_cache "spirv-val unavailable"
XEMTL_SPIRV_VAL=/usr/bin/false refuse_cache "spirv-val rejected"
echo "PASS: six-entry compatibility / unbound cache / matching malformed cache / required validator"

# A missing sandbox FC variant must be visible even without a companion.
cache="$fallback/spvcache"
mkdir "$cache"
old_hash="$(shasum -a 256 < "$mac/$xe" | cut -d' ' -f1)"
new_hash="$(shasum -a 256 < "$pkg/$xe" | cut -d' ' -f1)"
target=("$pkg/spvcache/"*.spv)
old_fc="$cache/$old_hash.fc1.sha256-$old_hash-u2-is1.c3.spv"
new_fc="$cache/$old_hash.fc1.sha256-$new_hash-u2-is1.c3.spv"
cp "${target[0]}" "$old_fc"
PATH="$s:$PATH" bash ../subsystems/graphics-metal/xemtl-swap.sh install "$pkg/XeMTLDriver" > "$s/out"
grep -Fq 'missing 1 .fc1. entries. Run spvcache_rebake.py carry-over' "$s/out" || fail "missing FC warning"
[ ! -e "$new_fc" ] || fail "implicit carry-over"
swap rollback
fixture refused "${new_fc##*/}"
PATH="$s:$PATH" bash ../subsystems/graphics-metal/xemtl-swap.sh install "$pkg/XeMTLDriver" --carry-over > "$s/out"
grep -Fq '"skipped_refused": 1' "$s/out" || fail "missing refusal count"
[ -f "$old_fc" ] && [ ! -e "$new_fc" ] || fail "refused FC carried over or original lost"
swap rollback
fixture valid
echo "$new_fc" > "$XEMTL_GPUBUNDLES/cache_target"
inject cache_mismatch install "$pkg/XeMTLDriver" --carry-over
[ ! -e "$new_fc" ] || fail "partial FC publication"
cmp "$s/old-driver" "$live"
mkdir "$s/carry-loose"
cp "$pkg/XeMTLDriver" "$pkg/$xe" "$s/carry-loose/"
swap install "$s/carry-loose/XeMTLDriver" --carry-over
cmp "$old_fc" "$new_fc"
[ "$(stat -f %Lp "$new_fc")" = 644 ] || fail "FC mode"
swap rollback
mv "$cache" "$s/carried"
echo "PASS: FC warning / transactional carry-over / loose translator"

# Two independently signed translator images, each run against the same AIR.
# No privileged actions, even when a real translator is available.
installed="/Library/GPUBundles/XeMTLDriver.bundle/Contents/MacOS/$xe"
if [ -f "$installed" ]; then
  cp "$s/lib1" "$fallback/$nv"
  for gen in previous next; do
    dir="$s/$gen"
    mkdir "$dir"
    cp "$s/p1" "$dir/XeMTLDriver"
    cp "$installed" "$dir/$xe"
    if [ "$gen" = previous ]; then
      codesign -f -s - -i org.test.previous "$dir/$xe"
    fi
    python3 -B - "$dir" "$xe" <<'PY'
import sys
from pathlib import Path
from test_spvcache_rebake import run_bake
p = Path(sys.argv[1])
run_bake(p, p / sys.argv[2], p / "spvcache")
PY
  done
  cache="$fallback/spvcache"
  swap install "$s/previous/XeMTLDriver"
  check_cache() {
    local f
    [ "$(stat -f %Lp "$cache")" = 755 ] || fail "cache mode"
    for f in "$s/$1/spvcache/"*.spv; do
      cmp "$f" "$cache/${f##*/}" || fail "lost $1 entry"
      [ "$(stat -f %Lp "$cache/${f##*/}")" = 644 ] || fail "file mode"
    done
  }
  check_cache previous
  next="$s/next"
  candidate="$next/XeMTLDriver"
  entry=("$next/spvcache/"*.fc1.*)
  [ -f "${entry[0]}" ] && [ ! -e "$cache/${entry[0]##*/}" ] || fail "expected fresh FC key"
  mv "${entry[0]}" "$s/held"
  ln -s "$s/held" "${entry[0]}"
  swap install "$candidate" 2>/dev/null && fail "accepted symlink"
  rm "${entry[0]}"
  mv "$s/held" "${entry[0]}"
  mv "$next/spvcache" "$s/held"
  ln -s "$s/held" "$next/spvcache"
  swap install "$candidate" 2>/dev/null && fail "accepted cache symlink"
  rm "$next/spvcache"
  mv "$s/held" "$next/spvcache"
  cp "$s/previous/$xe" "$next/$xe"
  swap install "$candidate" 2>/dev/null && fail "accepted wrong translator tag"
  cp "$installed" "$next/$xe"
  python3 -B - "$next" "$xe" "$nv" <<'PY'
from pathlib import Path
import hashlib, json, shutil, sys
p = Path(sys.argv[1])
shutil.copyfile(p / sys.argv[2], p / sys.argv[3])
names = ["XeMTLDriver", *sys.argv[2:], "spvcache/spvcache.sha256.json"]
for n in ("LICENSE", "COPYING", "THIRD-PARTY-NOTICES-TRANSLATOR.txt"):
    (p / n).write_text("fixture")
    names.append(n)
(p / "XeMTLDriver.sha256.json").write_text(json.dumps({
    n: hashlib.sha256((p / n).read_bytes()).hexdigest() for n in names}))
PY
  mv "$next/spvcache" "$s/held"
  swap install "$candidate" 2>/dev/null && fail "stripped companion"
  mv "$s/held" "$next/spvcache"
  manifest="$next/spvcache/spvcache.sha256.json"
  cp "$manifest" "$s/held"
  echo >> "$manifest"
  swap install "$candidate" 2>/dev/null && fail "changed companion receipt"
  mv "$s/held" "$manifest"
  inject failure install "$candidate"
  check_cache previous
  [ ! -e "$cache/${entry[0]##*/}" ] || fail "failed sync published cache"
  echo "$cache/${entry[0]##*/}" > "$XEMTL_GPUBUNDLES/cache_target"
  inject cache_mismatch install "$candidate"
  check_cache previous
  [ ! -e "$cache/${entry[0]##*/}" ] || fail "corrupt publication survived"
  swap install "$candidate" --fcwarm "$next/.fcwarm.v1" 2>/dev/null && fail "ignored missing AIR"
  swap install "$candidate" --corpus "$next/air" --fcwarm "$next/.fcwarm.v1" --compare "$cache" 2>/dev/null &&
    fail "accepted wrong reference generation"
  swap install "$candidate" --corpus "$next/air" --fcwarm "$next/.fcwarm.v1" --fcwarm "$next/.fcwarm.v1" --compare "$next/spvcache"
  check_cache previous
  check_cache next
  sealed
  bash ../subsystems/security/nmtrust-sync.sh --dry-run --bundles-dir "$XEMTL_GPUBUNDLES" --out "$s/trust"
  python3 -B - "$s/trust" "$live" "$mac/$xe" "$mac/$nv" "$fallback/$xe" "$fallback/$nv" "$mac/air-runtime/runtime.dylib" <<'PYHASH'
import pathlib, plistlib, re, subprocess, sys
info = pathlib.Path(sys.argv[1]) / "NMTrustList.kext/Contents/Info.plist"
hashes = plistlib.loads(info.read_bytes())["IOKitPersonalities"]["NMTrustList"]["NMTrustCDHashes"]
for path in sys.argv[2:]:
    out = subprocess.check_output(["codesign", "-dvvv", path], stderr=subprocess.STDOUT)
    digest = re.search(rb"^CDHash=([0-9a-f]{40})$", out, re.M)[1]
    assert bytes.fromhex(digest.decode()) in hashes, "missing CDHash"
PYHASH
  swap rollback
  sealed
  cmp "$s/previous/$xe" "$mac/$xe"
  check_cache previous
  check_cache next
  echo "PASS: real SPIR-V companion install / sync recovery / warm rollback"
else
  echo "SKIP: signed XeMTL translator unavailable for companion test"
fi

# First sync succeeds but corrupts the publication. Recovery must survive
# failure of the second sync even when the live files have been restored.
cp "$live" "$s/before-double"
prior=("$bk/"*.XeMTLDriver)
target=("$pkg/spvcache/"*.spv)
echo "$fallback/spvcache/${target[0]##*/}" > "$XEMTL_GPUBUNDLES/cache_target"
echo double_failure > "$XEMTL_GPUBUNDLES/inject"
PATH="$s:$PATH" XEMTL_SWAP_NO_SYNC=0 bash "$s/mock/graphics-metal/xemtl-swap.sh" install "$pkg/XeMTLDriver" 2>"$s/error" &&
  fail "double failure reported success"
grep -Fq "compensating sync failed" "$s/error" || fail "second sync not attempted"
grep -Fq "DO NOT REBOOT until trust is restored" "$s/error" || fail "missing fatal warning"
staging=("$bk/".swap-*)
[ "${#staging[@]}" = 1 ] && [ -f "${staging[0]}/exchange-in-progress" ] &&
  [ -f "${staging[0]}/XeMTLDriver.bundle/Contents/MacOS/XeMTLDriver" ] || fail "lost recovery staging"
saved=("$bk/"*.XeMTLDriver)
[ "${#saved[@]}" -eq "$((${#prior[@]} + 1))" ] || fail "lost transaction backup"
last=${saved[${#prior[@]}]}
cmp "$s/before-double" "$last"
cmp "$last" "$live"
cmp "$last.files/$xe" "$mac/$xe"
[ -f "$last.files/state.json" ] || fail "lost backup manifest"
[ ! -e "$(cat "$XEMTL_GPUBUNDLES/cache_target")" ] || fail "failed cache still live"
echo "PASS: failed rollback sync retains backup, marker and staging"
