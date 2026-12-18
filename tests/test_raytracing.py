#!/usr/bin/env python3
"""Descriptor tests plus offline winding checks with --translator DYLIB or XEMTL_TEST_TRANSLATOR.
--live DRIVER tests its sibling translator and runs the Metal readbacks.
"""
import ctypes as ct
import os
import struct
from pathlib import Path
import subprocess
import sys
import tempfile

from _native import run_native, WARN
from _paths import REPO


def offline():
    patch = REPO / "subsystems/display-kms/patches/slices/26-xemtl-vk-conformance.patch"
    name = "plugin/nvmtl_ray_bindings.h"
    with tempfile.TemporaryDirectory() as td:
        subprocess.run(["git", "apply", "--include=" + name, str(patch)], check=True, cwd=td)
        header = (Path(td) / name).read_text()
    run_native("ray_bindings", r"""
#include <assert.h>
#include <string.h>
#include "nvmtl_ray_bindings.h"
#define OP(len, op) (((len) << 16) | (op))
int main(void) {
    // Two direct structures, one sampled resource and the address table.
    // Their decorations intentionally precede the types and are interleaved.
    uint32_t w[] = {
        0x07230203, 0x10400, 0, 100, 0,
        OP(2,17), 1, OP(2,17), 4472,
        OP(4,71), 37, 34, 0, OP(4,71), 69, 34, 0,
        OP(4,71), 69, 33, 640, OP(4,71), 38, 33, 7,
        OP(4,71), 39, 34, 0, OP(4,71), 39, 33, 35,
        OP(4,71), 37, 33, 0, OP(4,71), 38, 34, 0,
        OP(2,5341), 35, OP(4,32), 36, 0, 35,
        OP(4,59), 36, 37, 0, OP(4,59), 36, 38, 0,
        OP(4,59), 40, 39, 0, OP(4,59), 41, 69, 2
    };
    uint32_t copy[sizeof w / sizeof *w], mask;
    assert(nvmtl_ray_module(w, sizeof w));
    assert(!nvmtl_ray_module(w, 7 * sizeof *w));
    for (uint32_t set = 2; set <= 3; ++set) {
        memcpy(copy, w, sizeof w);
        assert(!nvmtl_ray_remap(copy, sizeof copy, set, &mask));
        assert(mask == 0x81 && copy[12] == set && copy[40] == set);
        copy[12] = copy[40] = 0;
        assert(!memcmp(copy, w, sizeof w));
    }
    assert(nvmtl_ray_remap(copy, sizeof copy - 4, 3, &mask));
    memcpy(copy, w, sizeof w);
    copy[24] = 32;
    assert(nvmtl_ray_remap(copy, sizeof copy, 3, &mask));
    memcpy(copy, w, sizeof w);
    copy[12] = 2;
    assert(nvmtl_ray_remap(copy, sizeof copy, 3, &mask));
    memcpy(copy, w, sizeof w);
    copy[9] = 0;
    assert(nvmtl_ray_remap(copy, sizeof copy, 3, &mask));
    // A ray module without direct AS variables must not require a push set.
    assert(!nvmtl_ray_remap(w, 47 * sizeof *w, 3, &mask) && !mask);
    return 0;
}
""", "c", WARN, {"nvmtl_ray_bindings.h": header})
    print("PASS direct ray descriptor remapping, isolation and malformed input")


def ray_air(instance, winding, cull):
    # AIR puts the instance mask before the table and an extra bool before accept_any.
    kind = "instance" if instance else "primitive"
    fn = "air.intersect." + ("instancing." if instance else "") + "triangle_data"
    result = "{ i32, float, i32, i32, ptr addrspace(1), " + ("i32, i32, " if instance else "") + "<2 x float>, i1 }"
    args = ["<3 x float> zeroinitializer", "<3 x float> <float 0.0, float 0.0, float 1.0>",
            "float 0.0", "float 10.0", "ptr addrspace(1) %a"]
    if instance:
        args.append("i32 -1")
    args += ["ptr addrspace(1) %table", "ptr null", "i64 0"]
    args += [f"i32 {n}" for n in (winding, cull, 0, 0, 0, 3, 0, 0, 0)]
    if instance:
        args.append("i1 false")
    args.append("i1 false")
    return f"""
define void @probe(ptr addrspace(1) %a, ptr addrspace(1) %out) {{
entry:
  %table = call ptr addrspace(1) @air.get_null_intersection_function_table()
  %hit = call {result} @{fn}({', '.join(args)})
  %face = extractvalue {result} %hit, {8 if instance else 6}
  %value = zext i1 %face to i32
  store i32 %value, ptr addrspace(1) %out, align 4
  ret void
}}
declare ptr addrspace(1) @air.get_null_intersection_function_table()
declare {result} @{fn}(<3 x float>, <3 x float>, float, float, ptr addrspace(1), {'i32, ' if instance else ''}ptr addrspace(1), ptr, i64, i32, i32, i32, i32, i32, i32, i32, i32, i32, {'i1, ' if instance else ''}i1)
!air.kernel = !{{!0}}
!0 = !{{ptr @probe, !1, !2}}
!1 = !{{}}
!2 = !{{!3, !4}}
!3 = !{{i32 0, !"air.{kind}_acceleration_structure", !"air.location_index", i32 7, i32 1, !"air.read", !"air.arg_type_name", !"acceleration_structure<{'instancing' if instance else ''}>", !"air.arg_name", !"a"}}
!4 = !{{i32 1, !"air.buffer", !"air.location_index", i32 0, i32 1, !"air.read_write", !"air.address_space", i32 1, !"air.arg_type_size", i32 4, !"air.arg_type_align_size", i32 4, !"air.arg_type_name", !"uint", !"air.arg_name", !"out"}}
"""


def translate(lib, source):
    data, size, error = ct.c_void_p(), ct.c_size_t(), ct.create_string_buffer(4096)
    if lib.nvmtl_translate(source.encode(), b"kernel", ct.byref(data), ct.byref(size), error, ct.c_size_t(len(error))):
        raise AssertionError(error.value.decode())
    try:
        return struct.unpack(f"<{size.value // 4}I", ct.string_at(data, size.value))
    finally:
        lib.nvmtl_translate_free(data, size)


def ray_result(words, raw_face):
    """Evaluate the constant flags and hit's last field, without a Vulkan device."""
    values = {}
    flags = face = None
    i = 5
    while i < len(words):
        length, op = divmod(words[i], 65536)
        if not length or i + length > len(words):
            raise AssertionError("invalid SPIR-V instruction length")
        args = words[i + 1:i + length]
        i += length
        if op == 43:  # OpConstant
            values[args[1]] = args[2]
        elif op == 197:  # OpBitwiseOr, after constant folding of flag selects
            values[args[1]] = values[args[2]] | values[args[3]]
        elif op == 4473:  # OpRayQueryInitializeKHR
            flags = values[args[2]]
        elif op == 6025:  # OpRayQueryGetIntersectionFrontFaceKHR
            values[args[1]] = raw_face
        elif op in (170, 165):  # OpIEqual, OpLogicalNotEqual
            if args[2] in values and args[3] in values:
                equal = values[args[2]] == values[args[3]]
                values[args[1]] = equal if op == 170 else not equal
        elif op == 80 and len(args) in (9, 11):  # OpCompositeConstruct of the hit
            face = values[args[-1]]
    return flags, face


def check_translator(path):
    lib = ct.CDLL(str(Path(path).resolve(strict=True)))
    lib.nvmtl_translate_free.restype = None
    for instance in (False, True):
        # (winding, Metal cull mode, Vulkan ray flags, facing for the two triangles)
        for winding, back, front, faces in [(0, 0x10, 0x20, (False, True)),
                                            (1, 0x20, 0x10, (True, False))]:
            for cull, flags in [(2, back), (1, front), (0, 0)]:
                words = translate(lib, ray_air(instance, winding, cull))
                for raw, face in zip((False, True), faces):
                    got = ray_result(words, raw)
                    if got != (flags, face):
                        raise AssertionError((instance, winding, cull, raw, got, (flags, face)))
    print("PASS AIR to SPIR-V direct/instance winding, cull flags and triangle_front_facing")


def live(driver):
    with tempfile.TemporaryDirectory() as td:
        exe = Path(td) / "raytracing_live"
        subprocess.run(["clang", "-fobjc-arc", "-framework", "Foundation", "-framework", "IOKit",
                        "-framework", "Metal", str(Path(__file__).with_name("raytracing_live.m")),
                        "-o", str(exe)], check=True)
        subprocess.run([str(exe), str(Path(driver).resolve(strict=True))], check=True)


if __name__ == "__main__":
    offline()
    if len(sys.argv) == 3 and sys.argv[1] == "--live":
        check_translator(Path(sys.argv[2]).with_name("libxemtl_translate.dylib"))
        live(sys.argv[2])
    elif len(sys.argv) == 3 and sys.argv[1] == "--translator":
        check_translator(sys.argv[2])
    elif len(sys.argv) != 1:
        raise SystemExit("usage: test_raytracing.py [--translator DYLIB | --live DRIVER]")
    elif os.environ.get("XEMTL_TEST_TRANSLATOR"):
        check_translator(os.environ["XEMTL_TEST_TRANSLATOR"])
    else:
        print("Set XEMTL_TEST_TRANSLATOR to run offline AIR winding checks")
