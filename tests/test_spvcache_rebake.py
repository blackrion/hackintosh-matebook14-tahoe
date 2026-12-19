#!/usr/bin/env python3
"""Offline vectors, patched plugin key oracle and signed translator integration."""
import base64
from collections import Counter
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from _paths import REPO
import spvcache_rebake as spv
import upstream_canary

LIB = Path("/Library/GPUBundles/XeMTLDriver.bundle/Contents/MacOS/libxemtl_translate.dylib")
TOOL = Path(spv.__file__)
LL = b'''target triple = "air64_v27-apple-macosx15.7.0"

@level.MTL_FC_INIT_2_j = internal local_unnamed_addr addrspace(2) externally_initialized constant i32 undef, section "air.fc_initializer", align 4

define void @paint(ptr addrspace(1) %dst) {
entry:
  %value = load i32, ptr addrspace(2) @level.MTL_FC_INIT_2_j, align 4
  store i32 %value, ptr addrspace(1) %dst, align 4
  ret void
}

!air.kernel = !{!0}
!air.function_constants = !{!4}
!0 = !{ptr @paint, !1, !2}
!1 = !{}
!2 = !{!3}
!3 = !{i32 0, !"air.buffer", !"air.location_index", i32 0, i32 1, !"air.write", !"air.address_space", i32 1, !"air.arg_type_size", i32 4, !"air.arg_type_align_size", i32 4, !"air.arg_type_name", !"uint", !"air.arg_name", !"dst"}
!4 = !{ptr addrspace(2) @level.MTL_FC_INIT_2_j, !"uint", !"level", i32 2, i1 false}
'''


def corpus(root):
    air = root / "air"
    air.mkdir()
    (air / (spv.sha(LL) + ".ll")).write_bytes(LL)
    warm = root / ".fcwarm.v1"
    with warm.open("wb") as f:
        for value in (7, 19):
            tail = b'{"constants":{"2":[' + str(value).encode() + b',0,0,0]},"entry":"paint","stage":"kernel"}'
            f.write(spv.sha(spv.air_prefix(LL)).encode() + b" " + base64.b64encode(tail) + b"\n")
    return air, warm


def run_bake(root, lib, cache):
    air, warm = corpus(root)
    cmd = [sys.executable, "-B", str(TOOL), "bake", "--translator", str(lib), "--cache", str(cache),
           "--corpus", str(air), "--fcwarm", str(warm), "--jobs", "2"]
    subprocess.run(cmd, check=True)
    return cmd


# Minimal SPIR-V 1.0 compute shader with an empty main, assembled using spirv-as.
SHADER = bytes.fromhex(
    "030223070000010000000700050000000000000011000200010000000e00"
    "030000000000010000000f00050005000000010000006d61696e00000000"
    "100006000100000011000000010000000100000001000000130002000200"
    "000021000300030000000200000036000500020000000100000000000000"
    "03000000f800020004000000fd00010038000100")


def companion_fixture(folder, digest, blob):
    folder.mkdir(exist_ok=True)
    identity = spv.tag(digest, True)
    name = f"{spv.sha(LL)}.kernel.{identity}.c3.spv"
    (folder / name).write_bytes(blob)
    doc = dict(format="spvcache-v1", tag=identity,
               files={name: dict(sha256=spv.sha(blob), ll_sha256=spv.sha(LL))})
    data = json.dumps(doc).encode()
    (folder / spv.MANIFEST).write_bytes(data)
    return spv.sha(data)


class Vectors(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.validator = spv.find_validator()
        if not self.validator:
            vtmp = tempfile.TemporaryDirectory()
            self.addCleanup(vtmp.cleanup)
            fake = Path(vtmp.name) / "spirv-val"
            fake.write_text(
                f"#!{sys.executable}\n"
                "import struct, sys\n"
                "d = sys.stdin.buffer.read()\n"
                "ok = len(d) >= 20 and len(d) % 4 == 0 and struct.unpack('<5I', d[:20])[0] == 0x07230203 and struct.unpack('<5I', d[:20])[3] > 0\n"
                "sys.exit(0 if ok else 1)\n"
            )
            fake.chmod(0o755)
            self.validator = str(fake)

    def test_multiple_warm(self):
        _, first = corpus(self.root)
        a, b = first.read_bytes().splitlines(keepends=True)
        second = self.root / "other"
        first.write_bytes(a)
        second.write_bytes(a + b + b)
        records = spv.warm_records([first, second])
        self.assertEqual([len(rows) for rows in records.values()], [2])

    def carry(self, *options):
        args = [sys.executable, "-B", TOOL, "carry-over", "--cache", self.root,
                "--old-sha256", "a"*64, "--new-sha256", "b"*64]
        if "--validator" not in options:
            args.extend(["--validator", self.validator])
        return subprocess.run([*args, *options], capture_output=True, text=True)

    def pair(self, kind):
        return [self.root / f"{spv.sha(LL)}.{kind}.{spv.tag(c*64, True)}.c3.spv" for c in "ab"]

    def test_overlap(self):
        src, dst = self.pair("fragment")
        src.write_bytes(SHADER)
        dst.write_bytes(SHADER)
        inode = dst.stat().st_ino
        for kind in ("vertex", "kernel", "variant1", "fc1", "refl1-call1"):
            self.pair(kind)[0].write_bytes(b'{"ok":1}' if kind.startswith("refl") else SHADER)
        result = self.carry()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), dict(overlap_same=1, overlap_diff=0,
                         promoted_spv=4, promoted_meta=1, rejected=0, skipped=1, skipped_refused=0))
        self.assertEqual(dst.stat().st_ino, inode)
        for kind in ("variant1", "refl1-call1"):
            old, new = self.pair(kind)
            self.assertEqual(old.read_bytes(), new.read_bytes())

    def test_different_overlap(self):
        src, dst = self.pair("refl1")
        src.write_bytes(b'{"a":1}')
        dst.write_bytes(b'{"a":2}')
        old, new = self.pair("fc1")
        old.write_bytes(SHADER)
        result = self.carry()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("--corpus", result.stderr)
        self.assertEqual(json.loads(result.stdout)["overlap_diff"], 1)
        self.assertFalse(new.exists())
        bypass = self.carry("--no-require-identical-overlap")
        self.assertEqual(bypass.returncode, 2)
        self.assertIn("unrecognized arguments", bypass.stderr)
        self.assertFalse(new.exists())
        self.assertEqual(dst.read_bytes(), b'{"a":2}')

    def test_invalid_overlap(self):
        old, new = self.pair("vertex")
        old.write_bytes(SHADER)
        for kind, bad in (("fc1", bytes(4) + SHADER[4:]),
                          ("fc1", SHADER[:12] + bytes(4) + SHADER[16:]),
                          ("refl1", b"{}"), ("refl1-call1", b'{"x":1,"x":2}')):
            with self.subTest(kind=kind, bad=bad):
                src, dst = self.pair(kind)
                src.write_bytes(bad)
                dst.write_bytes(bad)
                result = self.carry()
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(json.loads(result.stdout)["rejected"], 1)
                self.assertFalse(new.exists())
                src.unlink()
                dst.unlink()

    def test_refused(self):
        refused = set()
        for kind, index in (("fc1", 1), ("refl1-call1", 0)):
            src, dst = self.pair(kind)
            src.write_bytes(SHADER if kind == "fc1" else b'{"ok":1}')
            refused.add((src, dst)[index].name)
        src, dst = self.pair("fc1-call1")
        src.write_bytes(SHADER)
        stats = spv.carry_over_entries(self.root, "a"*64, "b"*64, validator=self.validator, refused=refused)
        self.assertEqual(stats["skipped_refused"], 2)
        self.assertFalse(self.pair("fc1")[1].exists())
        self.assertFalse(self.pair("refl1-call1")[1].exists())
        self.assertEqual(dst.read_bytes(), SHADER)
        # An overlapping refused key with different bytes must still fail overlap validation.
        r_src, r_dst = self.pair("refl1")
        r_src.write_bytes(b'{"v":1}')
        r_dst.write_bytes(b'{"v":2}')
        with self.assertRaisesRegex(ValueError, "overlap differs"):
            spv.carry_over_entries(self.root, "a"*64, "b"*64, validator=self.validator, refused={r_dst.name})
        r_src.unlink()
        r_dst.unlink()
        # CLI --manifest accepts real spvcache-v1 and spvcache-v2 manifests and respects refused keys.
        m_src, m_dst = self.pair("fc1")
        manifest = self.root / "spvcache.sha256.json"
        v2_doc = {"format": "spvcache-v2", "tag": spv.tag("b"*64, True),
                  "files": {}, "pairs": {}, "refused": [m_dst.name]}
        manifest.write_text(json.dumps(v2_doc))
        res = self.carry("--manifest", str(manifest))
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(json.loads(res.stdout)["skipped_refused"], 1)
        self.assertFalse(m_dst.exists())
        # Wrong translator tag in manifest is rejected.
        bad_doc = dict(v2_doc, tag=spv.tag("c"*64, True))
        manifest.write_text(json.dumps(bad_doc))
        self.assertNotEqual(self.carry("--manifest", str(manifest)).returncode, 0)
        # Valid spvcache-v1 manifest (no refused list) is also accepted.
        manifest.write_text(json.dumps({"format": "spvcache-v1", "tag": spv.tag("b"*64, True), "files": {}}))
        res_v1 = self.carry("--manifest", str(manifest))
        self.assertEqual(res_v1.returncode, 0, res_v1.stderr)
        self.assertTrue(m_dst.exists())

    def test_rejected_batch(self):
        old, new = self.pair("refl1")
        old.write_bytes(b'{"ok":1}')
        src, dst = self.pair("refl1-call1")
        for bad in (b"{}", b"[]", b'{"x":1,"x":2}', b'{"x":NaN}'):
            src.write_bytes(bad)
            result = self.carry()
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(json.loads(result.stdout)["rejected"], 1)
            self.assertFalse(new.exists() or dst.exists())
        src.unlink()
        src.symlink_to(old)
        self.assertNotEqual(self.carry().returncode, 0)
        src.unlink()
        src, dst = self.pair("fc1")
        # Zero ID bound passes structural checks but fails spirv-val.
        src.write_bytes(SHADER[:12] + bytes(4) + SHADER[16:])
        result = self.carry("--validator", self.validator)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("spirv-val rejected", result.stderr)
        self.assertFalse(new.exists() or dst.exists())

    def test_keys(self):
        self.assertEqual(spv.tag("a" * 64, False), "sha256-" + "a" * 64 + "-is1")
        self.assertEqual(spv.tag("a" * 64, True), "sha256-" + "a" * 64 + "-u2-is1")
        fc = {"2": [1], "12": [2, 0]}
        for cfg, expected in (
            (dict(constants=fc, entry="k", stage="kernel"),
             "1de05db11a145d7187661742bcb1ba4c11c9362cdefdd46bbe8d4d4ee74e7482"),
            (dict(fc=fc, fcx=1, stage="kernel"),
             "c76a6d51a700c89dcf692719b2d6575e40771ecd3777a24daa0bf30defa86604"),
        ):
            self.assertEqual(spv.sha(spv.air_prefix(b"AIR") + spv.config(cfg)), expected)
        self.assertEqual(spv.config("a/b"), b'"a\\/b"')
        self.assertEqual(spv.entry_of(LL.decode()), ("kernel", "paint"))
        air, warm = corpus(self.root)
        jobs = spv.tasks(air, spv.warm_records(warm), "test", True, Counter())
        self.assertIn(spv.sha(LL) + ".kernel.test.c3.spv", jobs)
        self.assertEqual(len(jobs), 6)
        for bad in (b'{"constants":{"1":[256]},"entry":"k","stage":"kernel"}',
                    b'{"constants":{"1":[2],"1":[3]},"entry":"k","stage":"kernel"}'):
            warm.write_bytes(b"a" * 64 + b" " + base64.b64encode(bad))
            with self.assertRaises(ValueError):
                spv.warm_records(warm)

    def test_reference_namespace(self):
        folder = self.root / "reference"
        digest = "1" * 64
        companion_fixture(folder, digest, SHADER)
        doc = spv.verify(folder, digest)
        key, = doc["files"]
        for other in (spv.tag("2" * 64, True), spv.tag(digest, False)):
            (folder / key.replace(doc["tag"], other)).write_bytes(b"stale")
        self.assertEqual(spv.compare(folder, doc), {"kernel_equal": 1})
        (folder / key).write_bytes(b"different")
        with self.assertRaisesRegex(ValueError, "reference mismatch"):
            spv.coverage(doc, reference=folder)
        (folder / key).unlink()
        with self.assertRaisesRegex(ValueError, "no matching"):
            spv.coverage(doc, reference=folder)

    def test_normalization(self):
        raw = ('%struct.ANGLE_x = type {}\ndefine void @main0() {\n'
               '  tail call void asm sideeffect "", ""() #7, !srcloc !3\n}\n'
               'attributes #7 = { convergent nounwind }\n!air.fragment = !{!0}\n!0 = !{ptr @main0}\n')
        self.assertNotIn("asm", spv.normalize(raw))
        other = raw.replace("ANGLE", "other")
        self.assertEqual(spv.normalize(other), other)
        (self.root / ("1" * 64 + ".u2.ll")).write_text(raw)
        jobs = spv.tasks(self.root, {}, "tag", True, Counter())
        self.assertEqual(len(jobs), 2)
        self.assertTrue(all("-call1.tag." in name for name in jobs))
        self.assertFalse(spv.tasks(self.root, {}, "tag", False, Counter()))

    def test_reject_invalid(self):
        for blob in (b"", b"!" * 20, b"\x03\x02\x23\x07" + bytes(17)):
            with self.assertRaises(ValueError):
                spv.validate("x.kernel.", blob, None)
        for blob in (b"", b"{}", b"[]", b"null"):
            with self.assertRaises(ValueError):
                spv.validate("x.refl1.", blob, None)
        cache = self.root / "cache"
        cache.mkdir()
        manifest = cache / spv.MANIFEST
        manifest.write_bytes(b"{")
        with self.assertRaises(ValueError):
            spv.verify(cache, "a"*64)
        manifest.unlink()
        manifest.symlink_to(TOOL)
        with self.assertRaises(ValueError):
            spv.verify(cache, "a"*64)

    def test_matching_manifest_does_not_validate_shader(self):
        folder = self.root / "companion"
        digest = "a" * 64

        def install():
            spv.prepare_install(folder, digest, receipt, self.root / "live", self.root / "merged")

        for blob in (SHADER[:20], SHADER[:-4], SHADER[:24], SHADER + bytes(4)):
            receipt = companion_fixture(folder, digest, blob)
            with self.subTest(size=len(blob)), patch.dict(os.environ, {"XEMTL_SPIRV_VAL": "/usr/bin/true"}):
                with patch.object(subprocess, "run", side_effect=AssertionError("validator invoked")):
                    with self.assertRaisesRegex(ValueError, "SPIR-V"):
                        spv.verify(folder, digest, "/usr/bin/true", receipt)
                    with self.assertRaisesRegex(ValueError, "SPIR-V"):
                        install()
        receipt = companion_fixture(folder, digest, SHADER)
        with patch.dict(os.environ, {"XEMTL_SPIRV_VAL": str(self.root / "missing")}):
            with self.assertRaisesRegex(ValueError, "spirv-val unavailable"):
                install()
        with patch.dict(os.environ, {"XEMTL_SPIRV_VAL": "/usr/bin/false"}):
            with self.assertRaisesRegex(ValueError, "spirv-val rejected"):
                install()
        self.assertFalse((self.root / "merged").exists())

    def test_semantic_validation(self):
        validator = spv.find_validator()
        if not validator:
            self.skipTest("spirv-val unavailable")
        spv.validate("x.kernel.", SHADER, validator)
        # Header ID bound too small, instruction stream still intact.
        bad = SHADER[:12] + bytes(4) + SHADER[16:]
        with self.assertRaisesRegex(ValueError, "spirv-val rejected"):
            spv.validate("x.kernel.", bad, validator)

    @unittest.skipUnless(LIB.is_file(), "no installed XeMTL translator")
    def test_signed_translator(self):
        cache = self.root / "spvcache"
        cmd = run_bake(self.root, LIB, cache)
        digest = spv.sha(LIB.read_bytes())
        doc = spv.verify(cache, digest)
        files = list(cache.glob("*.fc1.*"))
        self.assertEqual(len(files), 2)
        self.assertNotEqual(files[0].read_bytes(), files[1].read_bytes())
        self.assertEqual(len(list(cache.glob("*.refl1.*"))), 3)
        self.assertEqual(len(list(cache.glob("*.kernel.*"))), 1)
        self.assertEqual(spv.compare(cache, doc), {"kernel_equal": 1, "fc1_equal": 2, "refl1_equal": 3})
        verify = cmd[:3] + ["verify"] + cmd[4:-2] + ["--compare", str(cache)]
        report = subprocess.check_output(verify, text=True)
        self.assertIn('"fc1_equal": 2', report)
        self.assertIn('"spirv_val": 3', report)
        warm = self.root / ".fcwarm.v1"
        saved = warm.read_bytes()
        warm.write_bytes(saved.splitlines()[0] + b"\n")
        result = subprocess.run(verify, capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("coverage differs", result.stderr)
        warm.write_bytes(saved)
        original = (cache / spv.MANIFEST).read_bytes()
        bad = json.loads(original)
        shader = files[0].name
        bad["pairs"][shader] = shader
        (cache / spv.MANIFEST).write_text(json.dumps(bad))
        with self.assertRaisesRegex(ValueError, "inconsistent FC reflection"):
            spv.verify(cache, digest)
        other = files[1].name
        bad["pairs"][shader] = doc["pairs"][other]
        bad["pairs"][other] = doc["pairs"][shader]
        (cache / spv.MANIFEST).write_text(json.dumps(bad))
        result = subprocess.run(verify, capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("reflection key mismatch", result.stderr)
        (cache / spv.MANIFEST).write_bytes(original)
        extra = cache / "unknown"
        extra.touch()
        with self.assertRaisesRegex(ValueError, "extra"):
            spv.verify(cache, digest)
        extra.unlink()
        self.assertIn('"reused": 6', subprocess.check_output(cmd, text=True))
        air = next((self.root / "air").glob("*.ll"))
        air.write_bytes(LL + b"\n")
        changed = subprocess.run(cmd, capture_output=True, text=True)
        self.assertNotEqual(changed.returncode, 0)
        self.assertIn("changed corpus", changed.stderr)
        air.write_bytes(LL)
        subprocess.run(cmd[:3] + ["verify"] + cmd[4:8], check=True)
        with self.assertRaisesRegex(ValueError, "tag"):
            spv.verify(cache, "0" * 64)
        path = files[0]
        data = path.read_bytes()
        path.write_bytes(b"fail" + data[4:])
        with self.assertRaisesRegex(ValueError, "hash"):
            spv.verify(cache, digest)
        doc["files"][path.name]["sha256"] = spv.sha(path.read_bytes())
        (cache / spv.MANIFEST).write_text(json.dumps(doc))
        with self.assertRaisesRegex(ValueError, "SPIR-V"):
            spv.verify(cache, digest)
        path.unlink()
        path.symlink_to(files[1])
        with self.assertRaisesRegex(ValueError, "regular"):
            spv.verify(cache, digest)

    @unittest.skipUnless(os.environ.get("FLMH_CANARY_PINS"), "offline pins not configured")
    def test_plugin_keys(self):
        targets = upstream_canary.load_targets(json.loads(upstream_canary.MANIFEST.read_bytes()))
        plugin = next(t for t in targets if t["upstream"] == "wtl_nvidia_gfx_plugin")
        result = upstream_canary.run_target(plugin, self.root, REPO, pins=Path(os.environ["FLMH_CANARY_PINS"]))
        self.assertFalse(result["error"])
        self.assertTrue(all(p["status"] == "ok" for p in result["patches"]))
        source = next(self.root.glob("*/plugin/NVMTLLibraryLoad.m")).read_text()
        self.assertIn("setcaps(3u)", source)
        self.assertIn('@"%s.%@.%s.c3.spv"', source)
        self.assertIn('@"fcx": @(xlate_refl_fc != NULL)', source)
        self.assertIn('@"entry": name ?: @"", @"constants": constants', source)
        if sys.platform != "darwin":
            return

        def section(start, stop):
            i = source.index(start)
            return source[i:source.index(stop, i)]

        # Use the patched ObjC functions themselves. Only directory selection
        # and maintenance are stubbed, so the oracle cannot touch live caches.
        program = """
#import <Foundation/Foundation.h>
#import <CommonCrypto/CommonDigest.h>
#import <objc/runtime.h>
#include <fcntl.h>
#include <unistd.h>
#define nvlog(...)
#define nvmtl_spvcache_dir() @"scratch"
#define nvmtl_spvcache_trim_async(x)
#define nvmtl_spvcache_drop_stale(x)
""" + section("static char gXlateTag", "typedef int (*nvmtl_sampler_fn)") + section(
            "static NSString *nvmtl_spvcache_path_digest", "/* The cache key") + section(
            "@interface XeMTLAirDigest", "static const void *NVMTL_AIRTG_KEY") + section(
            "static const void *NVMTL_CALLS_KEY", "static NSString *nvmtl_normalize_air_calls") + section(
            "static XeMTLAirDigest *nvmtl_air_state", "// <wtl>") + """
int main(int argc, char **argv) { @autoreleasepool {
    void *h = (void *)1, *xlate_refl_fc = h;
    const char *xpath = argv[1];
""" + section("if (h) nvmtl_translator_cache_tag", 'strlcat(gXlateTag, "-is1", sizeof gXlateTag);') + """
    strlcat(gXlateTag, "-is1", sizeof gXlateTag);
    NSString *stage = @"kernel", *name = @"k", *ll = @"AIR";
    NSDictionary *fc = @{@"12":@[@2,@0], @"2":@[@1]}, *constants = fc;
    XeMTLAirDigest *ad = nvmtl_air_state(ll);
    puts(nvmtl_spvcache_path([ll dataUsingEncoding:NSUTF8StringEncoding], stage).lastPathComponent.UTF8String);
    {
""" + section('NSDictionary *config = @{ @"stage": stage ?: @"", @"entry":', "XeMTLAirDigest *airDigest") + """
    puts(nvmtl_spvcache_path_air(ad, json, @"fc1").lastPathComponent.UTF8String);
    }
""" + section('NSDictionary *config = @{ @"stage": stage ?: @"", @"fc": fc,', "NSString *path =") + """
    puts(nvmtl_spvcache_path_air(ad, json, @"refl1").lastPathComponent.UTF8String);
} }
"""
        exe = self.root / "oracle"
        subprocess.run(["xcrun", "clang", "-fobjc-arc", "-Wno-deprecated-declarations",
                        "-framework", "Foundation", "-x", "objective-c", "-", "-o", exe],
                       input=program, text=True, check=True)
        for unroll in (True, False):
            env = os.environ.copy()
            env.pop("XEMTL_NO_AIR_UNROLL", None)
            if not unroll:
                env["XEMTL_NO_AIR_UNROLL"] = "1"
            actual = subprocess.check_output([exe, exe], env=env, text=True).splitlines()
            suffix = "." + spv.tag(spv.sha(exe.read_bytes()), unroll) + ".c3.spv"
            fc = {"2": [1], "12": [2, 0]}
            prefix = spv.air_prefix(b"AIR")
            self.assertEqual(actual, [
                spv.sha(b"AIR") + ".kernel" + suffix,
                spv.sha(prefix + spv.config(dict(constants=fc, entry="k", stage="kernel"))) + ".fc1" + suffix,
                spv.sha(prefix + spv.config(dict(fc=fc, fcx=1, stage="kernel"))) + ".refl1" + suffix,
            ])


if __name__ == "__main__":
    unittest.main(verbosity=2)
