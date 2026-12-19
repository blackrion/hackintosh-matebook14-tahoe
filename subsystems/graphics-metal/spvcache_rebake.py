#!/usr/bin/env python3
"""Offline companion for NVMTLLibraryLoad.m. Only bake loads native code."""
from __future__ import annotations

import argparse
import base64
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
import ctypes as C
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time

MANIFEST = "spvcache.sha256.json"
HEX = r"[0-9a-f]{64}"
AIR = re.compile(rf"({HEX})(\.u2)?\.ll")
KINDS = "vertex|fragment|kernel|fc1|refl1"
SUFFIX = rf"(-call1)?\.(sha256-{HEX}(?:-u2)?-is1)\.c3\.spv"
ENTRY = re.compile(rf"({HEX})\.({KINDS}){SUFFIX}")
STAGES = ("vertex", "fragment", "kernel")
MARKER = re.compile(r'(?m)^[ \t]*tail call void asm sideeffect "", ""\(\) #(\d+), !srcloc !\d+(?=[ \t]*(?:;|$))')


def require(ok, message):
    if not ok:
        raise ValueError(message)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def regular(path):
    require(not path.is_symlink() and path.is_file(), f"expected regular file: {path.name}")
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
        require(stat.S_ISREG(os.fstat(f.fileno()).st_mode), "nonregular file")
        return f.read()


def directory(path):
    require(not path.is_symlink() and path.is_dir(), f"expected directory: {path.name}")


def strict_json(data):
    def unique(pairs):
        obj = dict(pairs)
        require(len(obj) == len(pairs), "duplicate JSON key")
        return obj

    def invalid(_):
        raise ValueError("non-finite JSON value")

    return json.loads(data.decode("utf-8"), object_pairs_hook=unique, parse_constant=invalid)


def tag(digest, unroll):
    return "sha256-" + digest + ("-u2" if unroll else "") + "-is1"


def normalize(text):
    # Leave inline sampler conversions to the plugin. Never translate the
    # unrewritten operand under a key reserved for the rewritten module.
    if "inttoptr" in text and re.search(r"@air\.[^\n]*inttoptr", text):
        return None
    if all(s in text for s in ('tail call void asm sideeffect "", ""()', "%struct.ANGLE_",
                               "@main0(", "!air.fragment =")):
        def rewrite(m):
            attrs = "\nattributes #" + m[1] + " = { convergent nounwind }\n"
            return "" if attrs in text else m[0]
        text = MARKER.sub(rewrite, text)
    return text


def entry_of(text):
    for stage in STAGES:
        root = re.search(r"!air\." + stage + r" = !\{!(\d+)[,}]", text)
        if root:
            node = re.search(r"\n!" + root[1] + r" = !\{[^\n@]*@([^,}\n]+)", text)
            if node:
                return stage, node[1].strip('"')
    return None


def air_prefix(ll):
    return struct.pack("<Q", len(ll)) + ll


def config(data):
    # NSJSONWritingSortedKeys orders decimal keys numerically and escapes '/'.
    return json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("/", r"\/").encode()


def warm_records(paths):
    records = defaultdict(list)
    seen = set()
    if paths is None:
        return records
    if isinstance(paths, Path):
        paths = [paths]
    for line in (line for path in paths for line in regular(path).splitlines()):
        key, encoded = line.split(b" ")
        require(re.fullmatch(HEX, key.decode("ascii")), "invalid AIR prefix hash")
        raw = base64.b64decode(encoded, validate=True)
        item = strict_json(raw)
        require(isinstance(item, dict) and set(item) == {"constants", "stage", "entry"}
                and item["stage"] in STAGES and isinstance(item["entry"], str), "invalid FC config")
        fc = item["constants"]
        require(isinstance(fc, dict) and 0 < len(fc) <= 4096, "invalid FC count")
        for index, payload in fc.items():
            require(re.fullmatch(r"0|[1-9][0-9]{0,9}", index) and int(index) < 2**32
                    and isinstance(payload, list) and 1 <= len(payload) <= 16
                    and all(type(v) is int and 0 <= v <= 255 for v in payload), "invalid FC bytes")
        ordered = dict(sorted(fc.items(), key=lambda pair: int(pair[0])))
        require(raw == config(dict(constants=ordered, entry=item["entry"], stage=item["stage"])),
                "noncanonical FC config")
        if (key, raw) not in seen:
            seen.add((key, raw))
            records[key.decode()].append((item, raw))
    return records


def tasks(corpus, records, identity, unroll, stats, pairs=None):
    jobs = {}
    used = set()
    for path in sorted(corpus.glob("*.ll")):
        match = AIR.fullmatch(path.name)
        require(match, "expected bitcode SHA256[.u2].ll")
        raw = regular(path).decode("utf-8")
        require(raw and "\0" not in raw, "empty or embedded NUL in AIR")
        if ((match[2] and not unroll) or
                (not match[2] and unroll and "air.simdgroup_matrix_8x8" in raw)):
            stats["other_options"] += 1
            continue
        text = normalize(raw)
        entry = entry_of(text) if text else None
        if not entry:
            stats["unsupported_air"] += 1
            continue
        stage, name = entry
        ll = text.encode()
        prefix = hashlib.sha256(air_prefix(ll))

        def with_tail(tail):
            key = prefix.copy()
            key.update(tail)
            return key.hexdigest()

        suffix = ("-call1" if raw != text else "") + "." + identity + ".c3.spv"

        def add(digest, kind, constants):
            filename = digest + "." + kind + suffix
            task = (ll, stage, kind, constants)
            require(jobs.setdefault(filename, task) == task, "ambiguous AIR inputs")
            return filename

        # The base digest is of bitcode, preserved in the aircache filename.
        add(match[1], stage, {})
        add(with_tail(config(dict(fc={}, fcx=1, stage=stage))), "refl1", {})
        for item, tail in records.get(prefix.hexdigest(), []):
            require((item["stage"], item["entry"]) == entry, "FC stage/entry mismatch")
            fc = item["constants"]
            shader = add(with_tail(tail), "fc1", fc)
            reflection = add(with_tail(config(dict(fc=fc, fcx=1, stage=stage))), "refl1", fc)
            if pairs is not None:
                pairs[shader] = reflection
            used.add((prefix.hexdigest(), tail))
    stats["warm_records"] = sum(len(v) for v in records.values())
    unique = {(key, tail) for key, items in records.items() for _, tail in items}
    stats["duplicate_fc"] = stats["warm_records"] - len(unique)
    stats["unmatched_fc"] = len(unique - used)
    return jobs


class Translator:
    def __init__(self, path):
        lib = self.lib = C.CDLL(str(path.absolute()))
        lib.nvmtl_translate_set_caps.argtypes = [C.c_uint32]
        lib.nvmtl_translate_set_caps.restype = None
        lib.nvmtl_translate_set_caps(3)
        lib.nvmtl_translate_free.argtypes = [C.c_void_p, C.c_size_t]
        lib.nvmtl_translate_free.restype = None
        for base in ("nvmtl_translate", "nvmtl_reflect"):
            for suffix in ("", "_fc"):
                fn = getattr(lib, base + suffix)
                extra = [C.POINTER(C.c_uint32)] * 2 + [C.POINTER(C.c_char_p), C.c_size_t]
                fn.argtypes = [C.c_char_p] * 2 + (extra if suffix else []) + [
                    C.POINTER(C.c_void_p), C.POINTER(C.c_size_t), C.c_char_p, C.c_size_t]
                fn.restype = C.c_int

    def run(self, ll, stage, kind, fc):
        symbol = "nvmtl_reflect" if kind == "refl1" else "nvmtl_translate"
        args = [ll, stage.encode()]
        if fc:
            symbol += "_fc"
            n = len(fc)
            words = C.c_uint32 * n
            args.extend([words(*map(int, fc)), words(*map(len, fc.values())),
                         (C.c_char_p * n)(*map(bytes, fc.values())), n])
        out, size, err = C.c_void_p(), C.c_size_t(), C.create_string_buffer(1024)
        rc = getattr(self.lib, symbol)(*args, C.byref(out), C.byref(size), err, len(err))
        if rc:
            return None  # unsupported specialization/linkage, retain on-demand path
        try:
            require(out.value and size.value, "empty translator output")
            return C.string_at(out, size.value)
        finally:
            self.lib.nvmtl_translate_free(out, size)


def find_validator():
    return shutil.which(os.environ.get("XEMTL_SPIRV_VAL", "spirv-val"))


def validate(name, data, validator):
    if ".refl1" in name:
        obj = strict_json(data)
        require(isinstance(obj, dict) and obj, "empty reflection")
    else:
        require(len(data) > 20 and len(data) % 4 == 0 and data[:4] == b"\x03\x02\x23\x07",
                "invalid SPIR-V")
        # Word counts alone miss a truncation exactly at an instruction
        # boundary, notably loss of the final one-word OpFunctionEnd.
        offset = 20
        in_function = ended = False
        while offset < len(data):
            opcode, words = struct.unpack_from("<HH", data, offset)
            offset += words * 4
            require(words and offset <= len(data), "invalid SPIR-V instruction length")
            if opcode == 54:  # OpFunction
                require(not in_function and words == 5, "invalid SPIR-V function")
                in_function = True
            elif opcode == 56:  # OpFunctionEnd
                require(in_function and words == 1, "invalid SPIR-V function end")
                in_function = False
            ended = opcode == 56
        require(ended, "incomplete SPIR-V shader")
        if validator:
            result = subprocess.run([validator, "-"], input=data, capture_output=True, timeout=30)
            require(result.returncode == 0, "spirv-val rejected " + name)


def verify(folder, digest, validator=None, receipt=None):
    directory(folder)
    data = regular(folder / MANIFEST)
    require(receipt is None or sha(data) == receipt, "companion receipt mismatch")
    doc = strict_json(data)
    require(isinstance(doc, dict) and doc.get("tag") in (tag(digest, True), tag(digest, False))
            and ((doc.get("format") == "spvcache-v1" and set(doc) == {"format", "tag", "files"})
                 or (doc.get("format") == "spvcache-v2" and
                     set(doc) == {"format", "tag", "files", "pairs", "refused"})),
            "invalid manifest or translator tag")
    files = doc["files"]
    require(isinstance(files, dict) and files and
            {f.name for f in folder.iterdir()} == set(files) | {MANIFEST}, "incomplete cache or extra files")
    for name, row in files.items():
        m = ENTRY.fullmatch(name)
        require(m and m[4] == doc["tag"] and isinstance(row, dict)
                and set(row) == {"sha256", "ll_sha256"}
                and all(isinstance(h, str) and re.fullmatch(HEX, h) for h in row.values()),
                "invalid cache key or manifest row")
        blob = regular(folder / name)
        require(sha(blob) == row["sha256"], "cache hash mismatch: " + name)
        validate(name, blob, validator)
    if "pairs" in doc:
        check_pairs(doc)
    return doc


def check_pairs(doc):
    files, pairs, refused = doc["files"], doc["pairs"], doc["refused"]
    require(isinstance(refused, list) and all(isinstance(n, str) and ENTRY.fullmatch(n)
            and ENTRY.fullmatch(n)[4] == doc["tag"] and n not in files for n in refused)
            and len(set(refused)) == len(refused), "invalid refusal list")
    require(isinstance(pairs, dict) and set(pairs) == {n for n in files if ".fc1" in n},
            "incomplete FC map")
    for shader, reflection in pairs.items():
        require(isinstance(reflection, str) and reflection in files and ".refl1" in reflection
                and ENTRY.fullmatch(shader)[3] == ENTRY.fullmatch(reflection)[3]
                and files[shader]["ll_sha256"] == files[reflection]["ll_sha256"],
                "missing or inconsistent FC reflection")
    require(len(set(pairs.values())) == len(pairs), "duplicate FC reflection")


def coverage(doc, corpus=None, fcwarm=None, reference=None):
    """Optionally replay the input keys without ever loading the translator."""
    files = doc["files"]
    stats = Counter(ENTRY.fullmatch(name)[2] for name in files)
    stats.setdefault("fc1", 0)
    stats["spirv_val"] = len(files) - stats["refl1"]
    refused = set(doc.get("refused", []))
    stats["translator_refused"] = len(refused)
    require(not fcwarm or corpus, "--fcwarm requires --corpus")
    if corpus:
        directory(corpus)
        pairs = {}
        jobs = tasks(corpus, warm_records(fcwarm), doc["tag"], doc["tag"].endswith("-u2-is1"), stats, pairs)
        require(jobs and jobs.keys() == files.keys() | refused, "cache coverage differs from AIR/FC inputs")
        require(all(row["ll_sha256"] == sha(jobs[n][0]) for n, row in files.items()), "AIR hash mismatch")
        require(doc.get("pairs", {}) == {n: r for n, r in pairs.items() if n in files},
                "FC reflection key mismatch")
        stats["fc_candidates"] = len(pairs)
        require(not fcwarm or stats["fc1"], "no usable FC variants")
    print(json.dumps(dict(stats), sort_keys=True))
    if reference:
        counts = compare(reference, doc)
        print(json.dumps(counts, sort_keys=True))
        require(not any(k.endswith("_different") for k in counts), "reference mismatch")
        require(any(k.endswith("_equal") for k in counts), "no matching translator keys")
        require(not any((reference / n).is_file() for n in refused), "reference key refused")
        require(not fcwarm or counts.get("fc1_equal"), "no matching FC reference")


def permissions(path, mode):
    if os.geteuid() == 0:
        os.chown(path, 0, 0)  # root:wheel
    path.chmod(mode)


def check_installed(cache, files):
    directory(cache)
    for name in ("", *files):
        path = cache / name
        info = path.lstat()
        require(stat.S_IMODE(info.st_mode) == (0o644 if name else 0o755)
                and (os.geteuid() != 0 or (info.st_uid, info.st_gid) == (0, 0)),
                "unsafe published permissions")
        if name:
            require(sha(regular(path)) == files[name]["sha256"], "published cache hash mismatch")


def prepare_install(folder, digest, receipt, cache, merged, *, corpus=None, fcwarm=None, reference=None):
    validator = find_validator()
    require(validator, "spirv-val unavailable, refusing companion cache")
    doc = verify(folder, digest, validator, receipt)
    coverage(doc, corpus, fcwarm, reference)
    files = doc["files"]
    stage_cache(cache, merged, files)
    for name in files:
        dest = merged / name
        with dest.open("xb") as f:
            f.write(regular(folder / name))
        permissions(dest, 0o644)
    check_installed(merged, files)
    return files, set(doc.get("refused", []))


def stage_cache(cache, merged, files):
    merged.mkdir()
    permissions(merged, 0o755)
    if cache.exists() or cache.is_symlink():
        directory(cache)
        # Preserve other generations without copying hundreds of MiB. Never
        # write through these links, even when reinstalling the same tag.
        for old in cache.iterdir():
            require(stat.S_ISREG(old.lstat().st_mode), "unexpected live cache object")
            if old.name not in files:
                os.link(old, merged / old.name, follow_symlinks=False)


# Shared runtime entries include variant1, outside the signed companion schema.
SHARED_ENTRY = re.compile(rf"({HEX})\.({KINDS}|variant1){SUFFIX}")


def generation(cache, old, new):
    directory(cache)
    require(old != new and all(re.fullmatch(HEX, h) for h in (old, new)), "invalid translator hashes")
    for src in cache.iterdir():
        match = SHARED_ENTRY.fullmatch(src.name)
        if match and match[4].startswith("sha256-" + old):
            yield src, cache / src.name.replace("sha256-" + old, "sha256-" + new)


def carry_over_entries(cache, old, new, *, validator=None, refused=frozenset(),
                       files=None, summary=None):
    stats = summary if summary is not None else {}
    stats.update(overlap_same=0, overlap_diff=0, promoted_spv=0, promoted_meta=0,
                 rejected=0, skipped=0, skipped_refused=0)
    # The suffix is fixed (.c3.spv). Keep the kind and -call1 in the key.
    blocked = {name.partition(".sha256-")[0] for name in refused}
    validator = validator or find_validator()

    def checked(path):
        data = regular(path)
        require(".refl1" in path.name or validator, "spirv-val unavailable")
        validate(path.name, data, validator)
        return data

    pending = []
    for src, dst in generation(cache, old, new):
        if dst.exists() or dst.is_symlink():
            try:
                data = checked(src)
                other = regular(dst)
                same = data == other
                stats["overlap_same" if same else "overlap_diff"] += 1
                if not same:
                    validate(dst.name, other, validator)
            except Exception:
                stats["rejected"] += 1
                raise
            stats["skipped"] += 1
        elif src.name.partition(".sha256-")[0] in blocked:
            stats["skipped_refused"] += 1
            stats["skipped"] += 1
        else:
            pending.append((src, dst))
    require(not stats["overlap_diff"],
            "translator overlap differs, rebake with complete --corpus + --fcwarm")
    if not pending:
        return stats
    staged = {}
    # Validate the entire batch before publishing any name. Link is atomic
    # and fails on EEXIST, including a dangling symlink created mid-flight.
    with tempfile.TemporaryDirectory(dir=cache) as tmp:
        for src, dst in pending:
            try:
                data = checked(src)
                copy = Path(tmp) / dst.name
                if sys.platform == "darwin" and subprocess.run(
                        ["/bin/cp", "-cP", src, copy], capture_output=True).returncode == 0:
                    require(regular(copy) == data, "clone changed during carry-over")
                else:
                    copy.unlink(missing_ok=True)
                    copy.write_bytes(data)
                permissions(copy, 0o644)
                staged[dst] = dict(sha256=sha(data))
            except Exception:
                stats["rejected"] += 1
                raise
        published = []
        try:
            for dst in staged:
                os.link(Path(tmp) / dst.name, dst, follow_symlinks=False)
                published.append(dst)
        except BaseException:
            for dst in published:
                dst.unlink()
            raise
    for dst, row in staged.items():
        stats["promoted_meta" if ".refl1" in dst.name else "promoted_spv"] += 1
        if files is not None:
            files[dst.name] = row
    return stats


def atomic(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        try:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
            tmp.replace(path)
        finally:
            tmp.unlink(missing_ok=True)


def bake(args, digest, validator):
    directory(args.corpus)
    unroll = "XEMTL_NO_AIR_UNROLL" not in os.environ
    identity = tag(digest, unroll)
    stats = Counter()
    records = warm_records(args.fcwarm)
    pairs = {}
    jobs = tasks(args.corpus, records, identity, unroll, stats, pairs)
    require(jobs, "no usable AIR inputs")
    folder = args.cache
    require(not folder.is_symlink(), "symlink output")
    require(not folder.resolve().is_relative_to("/Library/GPUBundles"),
            "bake requires a staging directory outside GPUBundles")
    folder.mkdir(parents=True, exist_ok=True)
    files = {}
    if any(folder.iterdir()):
        previous = verify(folder, digest, validator)
        files = previous["files"]
        require(previous["tag"] == identity and files.keys() <= jobs.keys(), "use fresh output for changed corpus")
        for name, row in files.items():
            require(row["ll_sha256"] == sha(jobs[name][0]), "changed AIR, use fresh output")
        stats["reused"] = len(files)
    require(not args.fcwarm or pairs, "no matching FC inputs")
    translator = Translator(args.translator)

    def translate(name):
        task = jobs[name]
        data = translator.run(*task)
        if data is None:
            return name, None
        validate(name, data, validator)
        return name, data

    # Rust translation releases the GIL. Darwin's small default worker stack
    # is insufficient for recursive passes on large modules.
    threading.stack_size(16 << 20)
    workers = min(args.jobs, os.cpu_count() or 1)
    with ThreadPoolExecutor(max_workers=workers) as pool, tempfile.TemporaryDirectory(dir=folder.parent) as tmp:
        pending = {}
        for name, data in pool.map(translate, sorted(jobs.keys() - files.keys())):
            if data is None:
                stats["translator_refused_" + jobs[name][2]] += 1
                continue
            atomic(Path(tmp) / name, data)
            pending[name] = dict(sha256=sha(data), ll_sha256=sha(jobs[name][0]))
            stats["fresh_" + jobs[name][2]] += 1
        require(sha(regular(args.translator)) == digest, "translator changed during bake")
        require(files or pending, "no successful translations")
        files.update(pending)
        doc = dict(format="spvcache-v2", tag=identity, files=files,
                   pairs={n: r for n, r in pairs.items() if n in files},
                   refused=sorted(jobs.keys() - files.keys()))
        check_pairs(doc)
        # Do not publish a receipt for an input or reference mismatch.
        coverage(doc, args.corpus, args.fcwarm, args.compare)
        for name in pending:
            (Path(tmp) / name).replace(folder / name)
        atomic(folder / MANIFEST, (json.dumps(doc, sort_keys=True, indent=2) + "\n").encode())
    verify(folder, digest)
    print(json.dumps(dict(stats), sort_keys=True))
    return doc


def compare(folder, doc):
    """Read reference outputs only after verification. Keep option and stage namespaces separate."""
    directory(folder)
    counts = Counter()
    for path in folder.iterdir():
        m = ENTRY.fullmatch(path.name)
        if not m or m[4] != doc["tag"]:
            continue
        row = doc["files"].get(path.name)
        if row is None:
            counts[m[2] + "_missing"] += 1
        else:
            equal = sha(regular(path)) == row["sha256"]
            counts[m[2] + ("_equal" if equal else "_different")] += 1
    return dict(counts)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    if sys.argv[1:2] == ["carry-over"]:
        parser.add_argument("--cache", type=Path, required=True)
        parser.add_argument("--old-sha256", required=True)
        parser.add_argument("--new-sha256", required=True)
        parser.add_argument("--manifest", type=Path, help="optional spvcache.sha256.json providing refused keys")
        parser.add_argument("--validator")
        args = parser.parse_args(sys.argv[2:])
        refused = set()
        if args.manifest is not None:
            doc = strict_json(regular(args.manifest))
            require(isinstance(doc, dict)
                    and doc.get("tag") in (tag(args.new_sha256, True), tag(args.new_sha256, False))
                    and ((doc.get("format") == "spvcache-v1" and set(doc) == {"format", "tag", "files"})
                         or (doc.get("format") == "spvcache-v2" and
                             set(doc) == {"format", "tag", "files", "pairs", "refused"})),
                    "invalid manifest or translator tag")
            raw_refused = doc.get("refused", [])
            require(isinstance(raw_refused, list)
                    and all(isinstance(x, str) and ENTRY.fullmatch(x) for x in raw_refused),
                    "invalid manifest refused list")
            refused = set(raw_refused)
        stats = {}
        try:
            carry_over_entries(args.cache, args.old_sha256, args.new_sha256,
                               validator=args.validator, refused=refused, summary=stats)
        finally:
            print(json.dumps(stats))
        return
    parser.add_argument("mode", choices=("bake", "verify", "carry-over"))
    parser.add_argument("--translator", type=Path, required=True)
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--corpus", type=Path, help="trusted aircache directory")
    parser.add_argument("--fcwarm", action="append", type=Path, help="explicit .fcwarm.v1 records")
    parser.add_argument("--compare", type=Path, help="compare verified output to a read-only spvcache")
    parser.add_argument("--jobs", type=int, default=4)
    args = parser.parse_args()
    start = time.monotonic()
    digest = sha(regular(args.translator))
    if sys.platform == "darwin":
        subprocess.run(["/usr/bin/codesign", "--verify", "--strict", args.translator], check=True)
    validator = find_validator()
    require(validator, "spirv-val unavailable")
    if args.mode == "bake":
        require(args.corpus and args.jobs > 0, "bake requires --corpus and positive --jobs")
        doc = bake(args, digest, validator)
    else:
        doc = verify(args.cache, digest, validator)
        coverage(doc, args.corpus, args.fcwarm, args.compare)
    print(f"verified {len(doc['files'])} entries, {doc['tag']}, spirv-val={bool(validator)}, "
          f"{time.monotonic() - start:.3f}s")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, AttributeError, subprocess.SubprocessError) as exc:
        sys.exit(f"spvcache: {exc}")
