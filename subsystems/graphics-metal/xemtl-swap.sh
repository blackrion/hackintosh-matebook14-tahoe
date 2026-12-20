#!/bin/bash
# xemtl-swap.sh -- swap XeMTLDriver and any companion translator together, with a backup and NMTrust CDHash sync.
#
# The new CDHash is only trusted after NMTrustList.kext is rebuilt into the AuxKC AND the Mac restarts: until then any
# process that newly loads Metal would be refused the plugin.  So swap right before you restart, then restart at once.
#
#   sudo bash subsystems/graphics-metal/xemtl-swap.sh install <XeMTLDriver Mach-O> [--anv] [--corpus AIR --fcwarm RECORDS] [--compare CACHE] [--carry-over]
#   --anv requires a matching XeMTLDriver.anv.sha256.json and xemtl/libvulkan_intel.dylib.
#   The already installed libdrm must match the receipt and is never replaced.
#   sudo bash subsystems/graphics-metal/xemtl-swap.sh rollback                       put the newest backup back, sync NMTrust
#   bash subsystems/graphics-metal/xemtl-swap.sh status                              live file SHA-256 and the backups kept
#
# Env (tests): XEMTL_GPUBUNDLES (default /Library/GPUBundles), XEMTL_SWAP_NO_SYNC=1 skips nmtrust-sync,
#              XEMTL_SWAP_NO_SNAPSHOT=1 skips the pre-write APFS local snapshot guard (tests only).
set -euo pipefail
export LC_ALL=C

GB="${XEMTL_GPUBUNDLES:-/Library/GPUBundles}"
LIVE="$GB/XeMTLDriver.bundle/Contents/MacOS/XeMTLDriver"
BK="$GB/.xemtl-backup"
KEEP=3

die() { echo "xemtl-swap: $*" >&2; exit 1; }
sha() {
  local digest
  digest="$(/usr/bin/openssl dgst -sha256 < "$1")" || return 1
  echo "${digest##* }"
}
need_root() { [ "${XEMTL_GPUBUNDLES:-}" ] || [ "$(id -u)" -eq 0 ] || die "needs root (sudo)"; }

check_binary() {
  local f="$1"
  [ -f "$f" ] || die "not a file: $f"
  # no 'grep -q' on a pipe: under pipefail its early exit SIGPIPEs the producer and the check fails on a large binary
  case "$(file -b "$f")" in *'Mach-O 64-bit bundle x86_64'*) ;; *) die "not an x86_64 Mach-O bundle: $f" ;; esac
  [ "$(strings -a "$f" | grep -c 'XeMTLDevice')" -gt 0 ] || die "no XeMTLDevice class in $f (wrong plugin?)"
}

list_snapshots() {
  local out
  out="$(tmutil listlocalsnapshots /)" || die "tmutil listlocalsnapshots failed; aborted before any write"
  printf '%s\n' "$out" | grep -E '^com\.apple\.TimeMachine\.[0-9]{4}-[0-9]{2}-[0-9]{2}-[0-9]{6}\.local$' | sort -u || true
}

ensure_snapshot() {
  if [ "${XEMTL_SWAP_NO_SNAPSHOT:-0}" = 1 ]; then
    echo "  (APFS local snapshot skipped: XEMTL_SWAP_NO_SNAPSHOT=1)"
    return 0
  fi
  local before after created
  before="$(list_snapshots)"
  tmutil localsnapshot >/dev/null || die "tmutil localsnapshot failed; aborted before any write"
  after="$(list_snapshots)"
  created="$(comm -13 <(printf '%s\n' "$before" | sed '/^$/d') <(printf '%s\n' "$after" | sed '/^$/d') | tail -n 1)"
  [ -n "$created" ] || die "snapshot verification failed (no new APFS snapshot observed); aborted before any write"
  echo "verified new APFS snapshot: $created"
}

# The loader prefers MacOS/libxemtl_translate.dylib over the external fallback.
# Exchange the entire sealed bundle as one unit. Keep the displaced directory outside NMTrust's scan.
transaction() {
  need_root
  [ -f "$LIVE" ] || die "no live plugin at $LIVE"
  if [ "$1" = install ]; then check_binary "$2"; fi
  ensure_snapshot
  /usr/bin/python3 -I -B - "$GB" "$KEEP" "$(dirname "${BASH_SOURCE[0]}")" "$@" <<'PY'
import argparse, ctypes, fcntl, hashlib, json, os, re, runpy, shutil, subprocess, sys, tempfile
from pathlib import Path

gb = Path(sys.argv[1]).resolve()
keep, tools, action = int(sys.argv[2]), Path(sys.argv[3]).resolve(), sys.argv[4]
parser = argparse.ArgumentParser()
parser.add_argument("--corpus", type=Path)
parser.add_argument("--fcwarm", type=Path, action="append")
parser.add_argument("--carry-over", action="store_true")
parser.add_argument("--compare", type=Path)
parser.add_argument("--anv", action="store_true")
inputs = parser.parse_args(sys.argv[6:])
sync = tools / "../security/nmtrust-sync.sh"
cache_manifest = "spvcache/spvcache.sha256.json"
bundle = gb / "XeMTLDriver.bundle"
live = bundle / "Contents/MacOS"
bk = gb / ".xemtl-backup"
driver = "XeMTLDriver"
xe, nv = "libxemtl_translate.dylib", "libnvmtl_translate.dylib"
notice = "THIRD-PARTY-NOTICES-TRANSLATOR.txt"
receipt = "XeMTLDriver.sha256.json"
external = ("xemtl/" + xe, "xemtl/" + nv)
anv, drm = "xemtl/libvulkan_intel.dylib", "xemtl/libdrm.2.dylib"
pair_receipt = "XeMTLDriver.anv.sha256.json"
paths = {driver: live / driver, xe: live / xe, nv: live / nv,
         **{key: gb / key for key in external}}

# Bind the envelope and executable to the same backup checksum.
legacy_keys = set(paths)
metadata = ("Info.plist", "_CodeSignature/CodeResources")
paths.update({key: bundle / "Contents" / key for key in metadata})

def require(ok, message):
    if not ok:
        raise RuntimeError(message)

def digest(path):
    require(not path.is_symlink(), f"refusing symlink: {path}")
    if not path.exists():
        return None
    require(path.is_file(), f"not a regular file: {path}")
    return hashlib.sha256(path.read_bytes()).hexdigest()

def verify(path, is_driver=False, *, signed=True):
    kind = subprocess.check_output(["/usr/bin/file", "-b", path], text=True)
    expected = "bundle" if is_driver else "dynamically linked shared library"
    require("Mach-O 64-bit " + expected + " x86_64" in kind, f"wrong Mach-O: {path}")
    if is_driver:
        require(b"XeMTLDevice" in path.read_bytes(), "wrong driver")
    else:
        exports = subprocess.check_output(["/usr/bin/nm", "-gUj", path], text=True)
        require("_nvmtl_translate" in exports.splitlines(), f"wrong translator: {path}")
    if signed:
        subprocess.run(["/usr/bin/codesign", "--verify", "--strict", path], check=True)

def verify_bundle(path):
    subprocess.run(["/usr/bin/codesign", "--verify", "--deep", "--strict", path], check=True)

def verify_anv(path):
    require(subprocess.check_output(["/usr/bin/lipo", "-archs", path], text=True).strip() == "x86_64",
            "wrong ANV architecture")
    subprocess.run(["/usr/bin/codesign", "--verify", "--strict", path], check=True)
    libs = subprocess.check_output(["/usr/bin/otool", "-L", path], text=True).splitlines()[1:]
    deps = [line.strip().split(" (compatibility version")[0] for line in libs]
    require(deps and deps[0] == "@loader_path/libvulkan_intel.dylib" and
            "@loader_path/libdrm.2.dylib" in deps and
            all(d == "@loader_path/libdrm.2.dylib" or d.startswith(("/usr/lib/", "/System/Library/"))
                for d in deps[1:]), "unexpected ANV dependencies")
    exports = set(subprocess.check_output(["/usr/bin/nm", "-gUj", path], text=True).splitlines())
    require({"_vk_icdGetInstanceProcAddr", "_vk_icdGetPhysicalDeviceProcAddr",
             "_vk_icdNegotiateLoaderICDInterfaceVersion", "_anv_xemtl_cmd_exclusive",
             "_anv_xemtl_cmd_use_memory", "_anv_xemtl_memory_explicit", "_anv_xemtl_stats",
             "_anv_xemtl_trim_bo_cache"} <= exports, "missing ANV entry points")

def seal(staged, restore_envelope):
    # A sealed main executable cannot be verified out of context (Info.plist).
    # Restore a valid signed set byte-for-byte. For legacy loose Mach-Os,
    # check the detached input first, then bind it to the staged resources.
    exe = staged / "Contents/MacOS" / driver
    if restore_envelope and not subprocess.run(
            ["/usr/bin/codesign", "--verify", "--deep", "--strict", staged],
            capture_output=True).returncode:
        verify(exe, True, signed=False)
        return
    detached = staged.parent / "input"
    shutil.copyfile(exe, detached)
    info = subprocess.run(["/usr/bin/codesign", "-d", detached], capture_output=True)
    verify(detached, True, signed=b"not signed at all" not in info.stderr)
    # No --deep on signing: translator bytes are the cache namespace and the
    # runtime libraries already have their own signatures.
    subprocess.run(["/usr/bin/codesign", "--force", "--sign", "-", staged], check=True)
    verify_bundle(staged)

def copy_checked(src, dst, expected):
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)
    require(digest(dst) == expected, f"copy mismatch: {dst}")

def check_state(expected):
    for key, path in paths.items():
        require(digest(path) == expected[key], f"hash mismatch: {path}")

def exchange(a, b):
    # Darwin renamex_np(RENAME_SWAP) fails without changing either name.
    if ctypes.CDLL(None, use_errno=True).renamex_np(os.fsencode(a), os.fsencode(b), 2):
        raise OSError(ctypes.get_errno(), f"cannot exchange {a} and {b}")

def sync_trust():
    if os.environ.get("XEMTL_SWAP_NO_SYNC") != "1":
        subprocess.run(["/bin/bash", sync], check=True)

def save_backup(work, before, backups):
    stamp = subprocess.check_output(["date", "+%Y%m%d-%H%M%S"], text=True).strip()
    seq = 0
    if backups:
        match = re.match(r"^(\d{8}-\d{6})-(?:v(\d{6})-)?", backups[-1].name)
        if match and match[1] >= stamp:
            stamp, seq = match[1], int(match[2] or -1) + 1
    require(seq < 1000000, "backup sequence exhausted")
    data = json.dumps(before, sort_keys=True).encode()
    name = f"{stamp}-v{seq:06d}-set-{hashlib.sha256(data).hexdigest()}.XeMTLDriver"
    backup = bk / name
    side = bk / (name + ".files")
    require(not backup.exists() and not side.exists(), "backup collision")
    files = work / "files"
    files.mkdir()
    (files / "state.json").write_bytes(data)
    for key, value in before.items():
        if value is not None:
            copy_checked(paths[key], work / driver if key == driver else files / key, value)
    files.rename(side)
    (work / driver).rename(backup)  # publish only after all sidecars exist
    return backup

def sources(backups, before):
    if action == "rollback":
        require(backups, "no backup")
        src = backups[-1]
        if "-set-" not in src.name:  # pre-set backup, driver only
            return {driver: src}, {driver: digest(src)}, None
        side = bk / (src.name + ".files")
        data = (side / "state.json").read_bytes()
        require(src.name.endswith("-set-" + hashlib.sha256(data).hexdigest() + ".XeMTLDriver"),
                "corrupt backup manifest")
        hashes = json.loads(data)
        require(hashes.keys() in (legacy_keys, paths.keys(), set(paths) | {anv, drm}) and hashes[driver],
                "incomplete backup")
        return {k: src if k == driver else side / k for k in hashes}, hashes, None

    src = Path(sys.argv[5]).absolute()
    folder = src.parent
    libs = [folder / n for n in (xe, nv) if digest(folder / n) is not None]
    candidate = {driver: digest(src), **{lib.name: digest(lib) for lib in libs}}
    companion = folder / "spvcache"
    present = companion.exists() or companion.is_symlink()
    cache_hash = None
    if digest(folder / receipt) or digest(folder / notice):
        hashes = json.loads((folder / receipt).read_text())
        require((cache_manifest in hashes) == present,
                "spvcache directory and receipt must match")
        if cache_manifest in hashes:
            cache_hash = hashes.pop(cache_manifest)
            require(isinstance(cache_hash, str) and re.fullmatch("[0-9a-f]{64}", cache_hash),
                    "invalid spvcache receipt")
        require(set(hashes) == {driver, xe, nv, notice, "LICENSE", "COPYING"}, "incomplete package")
        for name, value in hashes.items():
            actual = candidate[name] if name in candidate else digest(folder / name)
            require(value and actual == value,
                    f"package hash mismatch: {name}")
    files = {driver: src}
    expected = {driver: candidate[driver]}
    pair = folder / pair_receipt
    require(inputs.anv == (digest(pair) is not None), "paired ANV install requires --anv and a receipt")
    if inputs.anv:
        spec = json.loads(pair.read_text())
        require(set(spec) == {driver, anv, drm} and spec[driver] == expected[driver]
                and (folder / "xemtl").resolve() == folder.resolve() / "xemtl"
                and digest(folder / anv) == spec[anv], "ANV pair receipt mismatch")
        files.update({anv: folder / anv, drm: gb / drm})
        expected.update(spec)
    if libs:
        value = candidate[libs[0].name]
        for lib in libs:
            require(candidate[lib.name] == value, "translator copies differ")
            verify(lib)
        # Always provide the preferred name. Refresh every existing alias too.
        for key in (xe, nv, *external):
            if key == xe or before[key] or (key == nv and (folder / nv) in libs):
                files[key] = libs[0]
                expected[key] = value
    return files, expected, (companion, cache_hash) if present else None

def run(work):
    backups = sorted(bk.glob("*.XeMTLDriver"))
    if action == "rollback":
        sides = sorted(bk.glob("*-set-*.XeMTLDriver.files"))
        if sides:
            require(backups and sides[-1].name[:-6] <= backups[-1].name, "missing backup driver")
    before = {k: digest(p) for k, p in paths.items()}
    files, hashes, companion_spec = sources(backups, before)
    if anv in files:
        paths.update({anv: gb / anv, drm: gb / drm})
        before.update({k: digest(paths[k]) for k in (anv, drm)})
        require(before[anv] and hashes[anv] and before[drm] and before[drm] == hashes[drm],
                "ANV requires an existing matched libdrm and a restorable driver")
        require(digest(files[drm]) == before[drm], "libdrm reference mismatch")
        subprocess.run(["/usr/bin/codesign", "--verify", "--strict", paths[drm]], check=True)
        if action == "install":
            verify_anv(paths[anv])
    cache = gb / "xemtl/spvcache"
    merged = work / "spvcache"
    cache_files = {}
    refused = set()
    require(companion_spec or not (inputs.corpus or inputs.fcwarm or inputs.compare),
            "cache checks require a companion")
    old = next((before[k] for k in (xe, nv, *external) if before[k]), None)
    new = hashes.get(xe)
    changed = action == "install" and old and new and old != new
    missing = 0
    if companion_spec or (changed and cache.is_dir() and not cache.is_symlink()):
        helper = runpy.run_path(str(tools / "spvcache_rebake.py"))
    if companion_spec:
        companion, cache_hash = companion_spec
        require(xe in hashes, "companion needs a packaged translator")
        # Use the operator's validator and our own helper, never load the candidate.
        cache_files, refused = helper["prepare_install"](
            companion, hashes[xe], cache_hash, cache, merged,
            corpus=inputs.corpus, fcwarm=inputs.fcwarm, reference=inputs.compare)
    if changed and (cache.exists() or cache.is_symlink()):
        target = merged if companion_spec else cache
        if inputs.carry_over:
            require(not cache.is_symlink() and cache.is_dir(), "unsafe shared cache")
            if next(helper["generation"](target, old, new), None):
                if not companion_spec:
                    helper["stage_cache"](cache, merged, {})
                stats = helper["carry_over_entries"](merged, old, new, files=cache_files, refused=refused)
                helper["check_installed"](merged, cache_files)
                print(json.dumps(stats))
        elif target.is_dir() and not target.is_symlink():
            try:
                blocked = {n.partition(".sha256-")[0] for n in refused}
                missing = sum(".fc1." in src.name and not dst.is_file()
                              and src.name.partition(".sha256-")[0] not in blocked
                              for src, dst in helper["generation"](target, old, new))
            except OSError as exc:
                print(f"warning: cannot count missing FC entries: {exc}", file=sys.stderr)
    if cache_files:
        cache_before = {name: digest(cache / name) for name in cache_files}
    if action == "install" and xe in files:
        for key, path in paths.items():
            if key in legacy_keys and key != driver and before[key]:
                verify(path)  # refuse to publish a set without a usable rollback
    staged = work / bundle.name
    subprocess.run(["/bin/cp", "-a", bundle, staged], check=True)
    stage = staged / "Contents/MacOS"
    after = before.copy()
    for key, src in files.items():
        if key == drm:
            continue  # guard the companion identity, never replace libdrm
        # A driver-only rollback must not re-sign or revalidate an untouched
        # legacy library. Still check its backup and keep the live hash guards.
        if action == "rollback" and key != driver and before[key] == hashes[key]:
            require(digest(src) == hashes[key], f"backup hash mismatch: {src}")
            continue
        if key in metadata:
            dst = staged / "Contents" / key
        else:
            dst = work / key if key in external or key == anv else stage / key
        if dst.exists():
            dst.unlink()
        after[key] = hashes[key]
        if hashes[key] is None:
            continue
        copy_checked(src, dst, hashes[key])
        dst.chmod(0o644 if key in metadata else 0o755)
        if key in legacy_keys and key != driver:
            verify(dst)
        if key == anv:
            verify_anv(dst)

    seal(staged, action == "rollback" and metadata[1] in files)
    after[driver] = digest(stage / driver)
    after[metadata[1]] = digest(staged / "Contents" / metadata[1])
    for key in (xe, nv):
        require(digest(stage / key) == after[key], "signing changed translator")
    check_state(before)
    if action == "install":
        backup = save_backup(work, before, backups)
    # Restore fallback first if rollback will remove the bundled translator.
    changes = [(staged, bundle)]
    for key in external:
        if before[key] != after[key]:
            require(before[key] and after[key], "external translator layout changed")
            changes.append((work / key, paths[key]))
    if not after[xe]:
        changes.reverse()
    if before.get(anv) != after.get(anv):
        changes.insert(0, (work / anv, paths[anv]))
    new_cache = bool(cache_files) and not cache.exists()
    if cache_files:
        changes.insert(0, (merged, cache))
    done = []
    marker = work / "exchange-in-progress"
    marker.touch()
    syncing = False
    try:
        for a, b in changes:
            if new_cache and b == cache:
                b.parent.mkdir(mode=0o755, exist_ok=True)
                a.rename(b)
            else:
                exchange(a, b)
            done.append((a, b))
        check_state(after)
        verify_bundle(bundle)
        if cache_files:
            helper["check_installed"](cache, cache_files)
        syncing = True
        sync_trust()
        check_state(after)
        verify_bundle(bundle)
        if cache_files:
            helper["check_installed"](cache, cache_files)
    except BaseException:
        for a, b in reversed(done):
            if new_cache and b == cache:
                b.rename(a)
            else:
                exchange(a, b)
        def check_restored():
            check_state(before)
            if cache_files:
                require(not cache.is_symlink() and (not cache.exists() if new_cache else cache.is_dir()),
                        "cache layout not restored")
                for name, expected in cache_before.items():
                    require(digest(cache / name) == expected, f"cache rollback mismatch: {name}")

        check_restored()
        if syncing:
            sync_trust()
            check_restored()
        marker.unlink()
        if action == "install":
            backup.unlink()
            shutil.rmtree(bk / (backup.name + ".files"))
        raise
    marker.unlink()
    if action == "install":
        print(f"installed {after[driver][:12]}, backup {backup}")
        if missing:
            hint = (f"spvcache_rebake.py carry-over --cache {cache} --old-sha256 {old} --new-sha256 {new}")
            if companion_spec:
                hint += f" --manifest {companion_spec[0] / 'spvcache.sha256.json'}"
            print(f"WARNING: missing {missing} .fc1. entries. Run {hint}")
        for old in backups[:max(0, len(backups) + 1 - keep)]:
            old.unlink()
            side = bk / (old.name + ".files")
            if side.is_dir():
                shutil.rmtree(side)
    else:
        print(f"restored {backups[-1].name}")

try:
    lock = os.open(gb, os.O_RDONLY)
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    for path in (bk, live, bundle / "Contents/_CodeSignature", gb / "xemtl"):
        require(path.resolve() == path, f"unexpected symlink: {path}")
    bk.mkdir(mode=0o700, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix=".swap-", dir=bk))
    try:
        run(work)
    finally:
        if (work / "exchange-in-progress").exists():
            print(f"FATAL: Recovery required, displaced files retained in {work}. DO NOT REBOOT until trust is restored and disk state verified.", file=sys.stderr)
        else:
            shutil.rmtree(work)
except Exception as exc:
    sys.exit(f"xemtl-swap: {exc}")
PY
  if [ "${XEMTL_SWAP_NO_SYNC:-0}" = 1 ]; then
    echo "DONE. Trust sync skipped."
  else
    echo "DONE. Restart now so the new CDHash is trusted."
  fi
}

shopt -s nullglob
load_backups() {
  backups=("$BK"/*.XeMTLDriver)
  count=${#backups[@]}
}

cmd_status() {
  [ -f "$LIVE" ] && echo "live   $(sha "$LIVE" | cut -c1-12)  $LIVE" || echo "live   (missing) $LIVE"
  local i f
  for f in "${LIVE%/*}"/lib{xe,nv}mtl_translate.dylib "$GB"/xemtl/lib{xe,nv}mtl_translate.dylib; do
    if [ -f "$f" ]; then echo "live   $(sha "$f" | cut -c1-12)  $f"; fi
  done
  load_backups
  for ((i=count-1; i>=0; i--)); do echo "backup ${backups[i]}"; done
}

case "${1:-}" in
  install)  [ $# -ge 2 ] || die "usage: install <XeMTLDriver Mach-O> [--anv] [--corpus AIR --fcwarm RECORDS] [--compare CACHE] [--carry-over]"; transaction "$@" ;;
  rollback) transaction rollback ;;
  status)   cmd_status ;;
  *)        sed -n '/^#   sudo/,/^#   bash/p' "$0" | sed 's/^#   //'; exit 2 ;;
esac
