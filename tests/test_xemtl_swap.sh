#!/bin/bash
# Offline tests for subsystems/graphics-metal/xemtl-swap.sh against a scratch GPUBundles tree (no root, no NMTrust sync).
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
fail() { echo "FAIL: $*" >&2; exit 1; }
s="$(mktemp -d)"; trap 'rm -rf "$s"' EXIT
export XEMTL_GPUBUNDLES="$s/GPUBundles" XEMTL_SWAP_NO_SYNC=1
live="$XEMTL_GPUBUNDLES/XeMTLDriver.bundle/Contents/MacOS/XeMTLDriver"
bk="$XEMTL_GPUBUNDLES/.xemtl-backup"
mkdir -p "${live%/*}"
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
grep -aq marker_p2 "$live" || fail "install did not put the new binary live"
first=("$bk"/*.XeMTLDriver)
[ "${#first[@]}" = 1 ] && cmp -s "${first[0]}" "$s/p1" || fail "original backup missing"
swap rollback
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
echo keep > "$mac/air-runtime/fixture"
cp "$live" "$s/old-driver"
cp "$s/p1" "$pkg/XeMTLDriver"
for n in 1 2; do
  echo "int nvmtl_translate(void) {return $n;}" | xcrun clang -arch x86_64 -dynamiclib -x c - -o "$s/lib$n"
  codesign -f -s - "$s/lib$n"
done
cp "$s/lib1" "$fallback/$xe"
cp "$s/lib2" "$pkg/$nv"
check_old() {
  cmp "$s/old-driver" "$live" && cmp "$s/lib1" "$fallback/$xe" &&
    [ ! -e "$mac/$xe" ] && [ ! -e "$mac/$nv" ] || fail "original layout not restored"
}
check_new() {
  grep -aq marker_p1 "$live" || fail "new driver missing"
  for f in "$mac/$xe" "$mac/$nv" "$fallback/$xe"; do
    cmp "$s/lib2" "$f" || fail "stale translator: $f"
    codesign --verify --strict "$f"
  done
  # Verify the standalone Mach-O. Inside .bundle codesign also checks the enclosing resource seal.
  cp "$live" "$s/installed-driver"
  codesign --verify --strict "$s/installed-driver"
  grep -q keep "$mac/air-runtime/fixture" || fail "lost AIR runtime"
}
swap install "$pkg/XeMTLDriver"
check_new
backups=("$bk"/*.XeMTLDriver)
side="${backups[${#backups[@]}-1]}.files"
oldlib="$side/xemtl/$xe"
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
  if [ "$mode" = mismatch ]; then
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
