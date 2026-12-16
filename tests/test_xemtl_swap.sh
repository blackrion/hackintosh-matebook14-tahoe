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
