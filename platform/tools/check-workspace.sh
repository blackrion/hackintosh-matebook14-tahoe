#!/usr/bin/env bash
# Fast parallel workspace governance gate (--full verifies vendor SHA-256).
set -euo pipefail
export LC_ALL=C

# Lives in <repo>/platform/tools (workspace/scripts links here); resolve symlinks to find the repo.
_SELF="$(/usr/bin/python3 -c 'import os,sys; print(os.path.realpath(sys.argv[1]))' "${BASH_SOURCE[0]}")"
REPO="$(cd "$(dirname "$_SELF")/../.." && pwd)"
ROOT="${HACKINTOSH_ROOT:-$(cd "$REPO/.." && pwd)}"
FULL=0
for arg in "$@"; do
  case "$arg" in
    --full) FULL=1 ;;
    -h|--help) printf "Usage: %s [--full]\n" "$(basename "$0")"; exit 0 ;;
    *) printf "ERROR: unknown option: %s\n" "$arg" >&2; exit 2 ;;
  esac
done

TMP="$(mktemp -d "${TMPDIR:-/tmp}/flmh-ws-gate.XXXXXX")"
trap 'rm -rf "$TMP"' EXIT

summarize() { awk -v skip="$1" 'NF && (skip == "" || $0 !~ skip) { if (++n <= 3) s = (n == 1 ? $0 : s " | " $0) } END { print s }'; }
emit() {
  local idx="$1" label="$2" ok="$3"; shift 3
  if [ "$#" -eq 0 ]; then
    printf "0\n[PASS] %s%s\n" "$label" "${ok:+ ($ok)}" > "$TMP/$idx.out"
  else
    { printf "1\n[FAIL] %s (%d issue(s))\n" "$label" "$#"; for m in "$@"; do [ -n "$m" ] && printf "       %s\n" "$m"; done; } > "$TMP/$idx.out"
  fi
}
emit_skip() {
  local idx="$1" label="$2" reason="$3"
  printf "2\n[SKIP] %s (%s)\n" "$label" "$reason" > "$TMP/$idx.out"
}

check_layout() {
  local issues=() p
  for p in .snow .alma-snapshots hackintosh-matebook14-tahoe upstream firmware/golden vendor; do [ -d "$ROOT/$p" ] || issues+=("missing dir: $p"); done
  for p in Makefile README.md; do [ -f "$ROOT/$p" ] || issues+=("missing file: $p"); done
  [ -x "$ROOT/tools/bin/ocvalidate" ] || issues+=("missing executable: tools/bin/ocvalidate")
  for p in downloads PostInstall periph-work xegfx-work xegfx-build src archive Documentation MAINTAINERS logs system efi-backup-baseline efi-phase2 firmware/snapshots/efi-phase2-20261202; do
    if [ -e "$ROOT/$p" ] || [ -L "$ROOT/$p" ]; then issues+=("removed clutter exists: $p"); fi
  done
  emit 1 "1/6 Layout & tool metadata" "" ${issues[@]+"${issues[@]}"}
}

check_ocvalidate() {
  local ocval="$ROOT/tools/bin/ocvalidate" issues=() plists=("$REPO/efi/reference/OC/config.plist") d p idx=0 pids=()
  [ -x "$ocval" ] || { emit 2 "2/6 OpenCore ocvalidate" "" "missing executable: tools/bin/ocvalidate"; return; }
  shopt -s nullglob; local gdirs=("$ROOT"/firmware/golden/baseline-*/); shopt -u nullglob
  if [ "${#gdirs[@]}" -eq 0 ]; then issues+=("no firmware/golden/baseline-*/ directories found")
  else for d in "${gdirs[@]}"; do plists+=("${d%/}/EFI/OC/config.plist"); done; fi
  for p in "${plists[@]}"; do
    idx=$((idx + 1))
    (
      if [ ! -f "$p" ]; then
        printf "missing plist: %s\n" "${p#"$ROOT/"}" > "$TMP/oc.$idx.err"
        exit 0
      fi
      set +e; out="$("$ocval" "$p" 2>&1)"; rc=$?; set -e
      if [ "$rc" -ne 0 ]; then
        err="$(printf '%s\n' "$out" | summarize '^NOTE:')"
        printf "%s (exit %d): %s\n" "${p#"$ROOT/"}" "$rc" "${err:-no diagnostic output}" > "$TMP/oc.$idx.err"
      fi
    ) & pids+=($!)
  done
  for pid in "${pids[@]}"; do wait "$pid" || true; done
  local i err
  for ((i = 1; i <= idx; i++)); do
    if [ -s "$TMP/oc.$i.err" ]; then
      IFS= read -r err < "$TMP/oc.$i.err"
      issues+=("$err")
    fi
  done
  emit 2 "2/6 OpenCore ocvalidate" "${#plists[@]} plists passed" ${issues[@]+"${issues[@]}"}
}

check_upstream() {
  local issues=() mirrors=(upstream/WTLIntelGfx upstream/samwu07 upstream/IntelHybridCores upstream/deps/Vulkan-Headers) pids=() idx=0 m dir
  for m in "${mirrors[@]}"; do
    idx=$((idx + 1))
    dir="$ROOT/$m"
    (
      if [ ! -e "$dir/.git" ]; then
        printf "missing git mirror: %s\n" "$m" > "$TMP/up.$idx.err"
        exit 0
      fi
      set +e; dirty="$(git -C "$dir" status --porcelain 2>/dev/null)"; rc=$?; set -e
      if [ "$rc" -ne 0 ]; then
        printf "missing git mirror: %s\n" "$m" > "$TMP/up.$idx.err"
      elif [ -n "$dirty" ]; then
        printf "dirty mirror %s: %s\n" "$m" "$(printf '%s\n' "$dirty" | summarize '')" > "$TMP/up.$idx.err"
      fi
    ) & pids+=($!)
  done
  for pid in "${pids[@]}"; do wait "$pid" || true; done
  local i err
  for ((i = 1; i <= idx; i++)); do
    if [ -s "$TMP/up.$i.err" ]; then
      IFS= read -r err < "$TMP/up.$i.err"
      issues+=("$err")
    fi
  done
  emit 4 "4/6 Upstream clean mirrors" "${#mirrors[@]}/${#mirrors[@]} clean" ${issues[@]+"${issues[@]}"}
}

# Single shared Python process executes 3/6 (golden seals), 5/6 (hygiene + vendor), and 6/6 (broken symlinks) in parallel.
check_python_checks() {
  python3 - "$ROOT" "$REPO" "$TMP" "$FULL" <<'PY'
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hashlib
import os
import pathlib
import re
import stat
import sys

root = pathlib.Path(sys.argv[1])
repo = pathlib.Path(sys.argv[2])
tmp = pathlib.Path(sys.argv[3])
full = sys.argv[4] == "1"

sys.path.insert(0, str(repo / "platform/tools"))
import check_invariants as ci


def emit(idx: int, label: str, ok: str, issues: list[str]) -> None:
    if not issues:
        suffix = f" ({ok})" if ok else ""
        content = f"0\n[PASS] {label}{suffix}\n"
    else:
        lines = [f"1\n[FAIL] {label} ({len(issues)} issue(s))"]
        lines.extend(f"       {m}" for m in issues if m)
        content = "\n".join(lines) + "\n"
    (tmp / f"{idx}.out").write_text(content, encoding="utf-8")


def emit_skip(idx: int, label: str, reason: str) -> None:
    (tmp / f"{idx}.out").write_text(f"2\n[SKIP] {label} ({reason})\n", encoding="utf-8")


def sha256_file(fp: pathlib.Path) -> str:
    h = hashlib.sha256()
    with open(fp, "rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def run_golden_seals(gdirs: list[pathlib.Path]) -> None:
    if not gdirs:
        emit(3, "3/6 Golden firmware seals", "", ["no firmware/golden/baseline-*/ directories found"])
        return

    def verify_baseline(d: pathlib.Path) -> list[str]:
        errs: list[str] = []
        base = d.name
        if not (d / "EFI").is_dir():
            errs.append(f"{base}: missing EFI/")
        sf = d / "SHA256SUMS"
        sf_ok = sf.is_file() and sf.stat().st_size > 0
        if not sf_ok:
            errs.append(f"{base}: missing or empty SHA256SUMS")
        bad_w: list[str] = []
        for sub in ("EFI", "SHA256SUMS", "AuxKC-Kexts", "GPUBundles"):
            sp = d / sub
            if not sp.exists():
                continue
            stack = [sp]
            while stack:
                cur = stack.pop()
                st = os.lstat(cur)
                if stat.S_ISLNK(st.st_mode):
                    continue
                if st.st_mode & 0o222:
                    bad_w.append(f"{cur.relative_to(root)} ({oct(st.st_mode & 0o777)[2:]})")
                if stat.S_ISDIR(st.st_mode):
                    with os.scandir(cur) as it:
                        for e in it:
                            stack.append(pathlib.Path(e.path))
        if bad_w:
            errs.append(f"{base} writable: {', '.join(bad_w[:3])}")
        if sf_ok:
            to_hash: list[tuple[str, str, pathlib.Path]] = []
            for ln in sf.read_text(encoding="utf-8").splitlines():
                parts = ln.strip().split(None, 1)
                if not parts:
                    continue
                if len(parts) != 2:
                    errs.append(f"{base} SHA256SUMS: malformed line {ln!r}")
                    continue
                want, rel = parts[0].lower(), parts[1].lstrip("*").strip()
                fp = d / rel
                if not fp.is_file():
                    errs.append(f"{base} SHA256SUMS: missing {rel}")
                    continue
                to_hash.append((want, rel, fp))

            def _chk(item: tuple[str, str, pathlib.Path]) -> str | None:
                want, rel, fp = item
                return None if sha256_file(fp) == want else f"{base} SHA256SUMS: mismatch {rel}"

            with ThreadPoolExecutor(max_workers=min(4, max(1, len(to_hash)))) as hpool:
                for res in hpool.map(_chk, to_hash):
                    if res:
                        errs.append(res)
        return errs

    with ThreadPoolExecutor(max_workers=min(4, len(gdirs))) as pool:
        all_errs = [e for sub in pool.map(verify_baseline, gdirs) for e in sub]
    emit(3, "3/6 Golden firmware seals", f"{len(gdirs)} baseline(s) sealed + SHA256SUMS OK", all_errs)


def _walk_files(base: pathlib.Path, sub: str) -> set[str]:
    sdir = base / sub
    if not sdir.is_dir():
        return set()
    out: set[str] = set()
    prefix_len = len(str(base)) + 1
    stack = [str(sdir)]
    while stack:
        cur = stack.pop()
        with os.scandir(cur) as it:
            for e in it:
                if e.is_dir(follow_symlinks=False):
                    stack.append(e.path)
                elif e.is_file(follow_symlinks=False) and e.name != ".DS_Store" and not e.name.startswith("._"):
                    out.add(e.path[prefix_len:].replace(os.sep, "/"))
    return out


def run_hygiene_and_vendor(gdirs: list[pathlib.Path]) -> None:
    errors, repo_sum = ci.check_repo(repo)
    if full and not gdirs:
        errors.append("no firmware/golden/baseline-* directories found")
    for d in gdirs:
        perrs, _ = ci.check_plist(
            d / "EFI/OC/config.plist",
            acpi_dir=d / "EFI/OC/ACPI",
            kext_dir=d / "EFI/OC/Kexts",
        )
        # Sealed goldens are historical archives: live-only rules (dead/required boot-args, UIScale)
        # drift by design. Keep structural, privacy and SMBIOS checks fatal; note the rest.
        stale = [e for e in perrs if any(k in e for k in
                 ("Dead boot-arg", "UIScale", "required boot-arg", "Banned boot-arg"))]
        for e in stale:
            print(f"       note: {d.name}: stale-golden rule ignored: {e}")
        errors.extend(f"{d.name}: {e}" for e in perrs if e not in stale)
        sf_g = d / "SHA256SUMS"
        if sf_g.is_file():
            listed_g = {
                ln.strip().split(None, 1)[1].lstrip("*").strip().removeprefix("./")
                for ln in sf_g.read_text(encoding="utf-8").splitlines()
                if len(ln.strip().split(None, 1)) == 2
            }
            actual_g: set[str] = set()
            for sub in ("AuxKC-Kexts", "EFI", "GPUBundles"):
                actual_g.update(_walk_files(d, sub))
            errors.extend(f"{d.name}: unhashed file {m}" for m in sorted(actual_g - listed_g))

    home_pat = re.compile(r"(?<![A-Za-z0-9_])/" + "User" + r"s/[A-Za-z0-9._-]+")
    for rel, chk_p in [
        ("Makefile", True),
        ("README.md", False),
        ("scripts/check-workspace.sh", True),
        ("scripts/seal-golden.sh", True),
        ("scripts/run-tests.py", True),
    ]:
        p = root / rel
        if not p.is_file():
            continue
        raw = p.read_bytes()
        if b"\r" in raw:
            errors.append(f"CR byte in {rel}")
        if chk_p:
            text = raw.decode("utf-8", errors="replace")
            if ("/" + "User" + "s/") in text:
                for ln, line in enumerate(text.splitlines(), 1):
                    m = home_pat.search(line)
                    if m:
                        errors.append(f"{rel}:{ln}: hardcoded path ({m.group(0)})")

    vdir, actual, sf = root / "vendor", set(), root / "vendor/SHA256SUMS"
    errors.extend(ci.check_vendor(vdir)[0])
    vendor_entries: list[tuple[str, str]] = []
    if not sf.is_file() or sf.stat().st_size == 0:
        errors.append("missing or empty vendor/SHA256SUMS")
    else:
        listed: set[str] = set()
        for ln, line in enumerate(sf.read_text(encoding="utf-8").splitlines(), 1):
            parts = line.strip().split(None, 1)
            if not parts:
                continue
            if len(parts) != 2:
                errors.append(f"vendor/SHA256SUMS:{ln}: malformed line")
                continue
            want = parts[0].lower()
            rel_v = parts[1].lstrip("*").strip().removeprefix("./")
            listed.add(rel_v)
            vendor_entries.append((want, rel_v))
        for sub in ("releases", "legacy"):
            sdir = vdir / sub
            if not sdir.is_dir():
                errors.append(f"missing directory vendor/{sub}")
                continue
            actual.update(p.relative_to(vdir).as_posix() for p in sdir.rglob("*") if p.is_file())
        errors.extend(f"untracked vendor file: vendor/{m}" for m in sorted(actual - listed))
        errors.extend(f"missing vendor file: vendor/{m}" for m in sorted(listed - actual))

    summary = f"{repo_sum}, {len(gdirs)} golden plists OK, {len(actual)} vendor archive(s)"
    if full and vendor_entries:
        def _chk_v(item: tuple[str, str]) -> str | None:
            want, rel_v = item
            fp = vdir / rel_v
            if not fp.is_file():
                return f"vendor SHA256SUMS: missing {rel_v}"
            return None if sha256_file(fp) == want else f"vendor SHA256SUMS: mismatch {rel_v}"

        with ThreadPoolExecutor(max_workers=min(8, len(vendor_entries))) as vpool:
            v_errs = [e for e in vpool.map(_chk_v, vendor_entries) if e]
        if v_errs:
            errors.extend(v_errs)
        else:
            summary += " + vendor SHA-256 OK"

    emit(5, "5/6 Hygiene & vendor manifest", summary, errors)


def run_symlinks() -> None:
    prune_top = {".alma-snapshots", ".snow", "upstream"}
    root_s = str(root)
    prefix_len = len(root_s) + 1

    def scan_subtree(start_path: str, start_depth: int) -> list[str]:
        bad: list[str] = []
        stack: list[tuple[str, int]] = [(start_path, start_depth)]
        while stack:
            cur, depth = stack.pop()
            try:
                it = os.scandir(cur)
            except OSError:
                continue
            with it:
                for e in it:
                    if e.is_symlink():
                        if not os.path.exists(e.path):
                            bad.append(f"broken symlink: {e.path[prefix_len:]}")
                    elif depth < 6 and e.is_dir(follow_symlinks=False):
                        stack.append((e.path, depth + 1))
        return bad

    broken: list[str] = []
    top_dirs: list[str] = []
    with os.scandir(root_s) as it:
        for e in it:
            if e.name in prune_top:
                continue
            if e.is_symlink():
                if not os.path.exists(e.path):
                    broken.append(f"broken symlink: {e.path[prefix_len:]}")
            elif e.is_dir(follow_symlinks=False):
                top_dirs.append(e.path)

    if top_dirs:
        with ThreadPoolExecutor(max_workers=min(8, len(top_dirs))) as pool:
            for sub_bad in pool.map(lambda p: scan_subtree(p, 2), top_dirs):
                broken.extend(sub_bad)
    broken.sort()
    emit(6, "6/6 Zero broken symlinks", "", broken)


if not full:
    run_hygiene_and_vendor([])
    emit_skip(3, "3/6 Golden firmware seals", "pass --full for SHA-256 seal audit")
    emit_skip(6, "6/6 Zero broken symlinks", "pass --full for workspace symlink audit")
else:
    gdirs = sorted(p for p in (root / "firmware/golden").glob("baseline-*") if p.is_dir())
    with ThreadPoolExecutor(max_workers=3) as pool:
        futs = [
            pool.submit(run_golden_seals, gdirs),
            pool.submit(run_hygiene_and_vendor, gdirs),
            pool.submit(run_symlinks),
        ]
        for f in futs:
            f.result()
PY
}

printf "=== FLMH-XX-PCB Workspace Gate ===\n"
check_layout & p1=$!
check_ocvalidate & p2=$!
if [ "$FULL" -eq 1 ]; then
  check_upstream & p4=$!
else
  emit_skip 4 "4/6 Upstream clean mirrors" "pass --full for mirror check"
  p4=""
fi
check_python_checks & p_py=$!
wait "$p1" || true
wait "$p2" || true
[ -n "$p4" ] && wait "$p4" || true
wait "$p_py" || true

PASS=0; SKIP=0; FAIL=0
for i in 1 2 3 4 5 6; do
  if [ ! -s "$TMP/$i.out" ]; then
    FAIL=$((FAIL + 1))
    printf "[FAIL] %d/6 Subcheck crashed without output\n" "$i" >&2
    continue
  fi
  rc="$(head -n 1 "$TMP/$i.out")"
  if [ "$rc" -eq 0 ]; then PASS=$((PASS + 1)); tail -n +2 "$TMP/$i.out"
  elif [ "$rc" -eq 2 ]; then SKIP=$((SKIP + 1)); tail -n +2 "$TMP/$i.out"
  else FAIL=$((FAIL + 1)); tail -n +2 "$TMP/$i.out" >&2; fi
done
if [ "$SKIP" -gt 0 ]; then
  printf "=== Summary: %d passed, %d skipped, %d failed (pass --full for all 6) ===\n" "$PASS" "$SKIP" "$FAIL"
else
  printf "=== Summary: %d passed, %d failed ===\n" "$PASS" "$FAIL"
fi
[ "$FAIL" -eq 0 ]
