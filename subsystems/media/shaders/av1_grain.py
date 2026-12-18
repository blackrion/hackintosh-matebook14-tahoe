"""Rebuild or verify the AV1 grain array without changing the build toolchain.

Run with --emit to print the replacement C declaration for intelxeav1.c.
With no arguments, check the patch. The package builder never calls this tool.
"""
import hashlib
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
ASM = HERE / "av1_grain.spvasm"
GLSL = HERE / "av1_grain.comp"
PATCH = HERE.parent / "patches/videotoolbox-gen12-av1-and-64-bindings.patch"
DECL = "static const uint32_t fg_spv[] = {"
# Covers both sources and the assembled module on builders without SPIRV-Tools.
DIGEST = "dd41891334fba254b883b26690ab5f87aec4c20691210bd4b6e7a8ed473fb557"


def digest(data):
    return hashlib.sha256(GLSL.read_bytes() + ASM.read_bytes() + data).hexdigest()


def assemble(out):
    subprocess.run(["spirv-as", "--target-env", "spv1.3", ASM, "-o", out], check=True)
    return out.read_bytes()


def check():
    c = "\n".join(line[1:] for line in PATCH.read_text().splitlines() if line.startswith("+"))
    assert c.count(DECL) == 1
    body = c.split(DECL)[1].split("\n};")[0]
    assert re.fullmatch(r"(?:\s*0x[0-9a-f]{8},)+", body)
    data = b"".join(struct.pack("<I", int(word, 16)) for word in body.split(",")[:-1])
    assert struct.unpack_from("<II", data) == (0x07230203, 0x00010300)
    assert digest(data) == DIGEST, "grain source, assembly or embedded shader changed"
    asm = ASM.read_text()
    assert "OpExecutionMode %main LocalSize 32 4 1" in asm
    assert "OpTypeFloat" not in asm and "OpTypeImage" not in asm
    assert re.findall(r"OpMemberDecorate %Params \d+ Offset (\d+)", asm) == [
        "0", "4", "8", "12", "16", "24", "32", "36", "40", "44", "48", "52", "60", "64", "72", "80"]
    assert re.findall(r"OpMemberDecorate %Templates \d+ Offset (\d+)", asm) == ["0", "18660", "21732"]
    checks = ["digest", "ABI"]
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "grain.spv"
        if shutil.which("spirv-as"):
            assert assemble(out) == data, "embedded shader differs from assembly"
            checks.append("spirv-as")
        if shutil.which("spirv-val"):
            out.write_bytes(data)
            subprocess.run(["spirv-val", "--target-env", "vulkan1.1", out], check=True)
            checks.append("spirv-val")
    print("AV1 GPU grain shader OK (" + ", ".join(checks) + ")")


def emit():
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "grain.spv"
        data = assemble(out)
        subprocess.run(["spirv-val", "--target-env", "vulkan1.1", out], check=True)
    words = struct.unpack(f"<{len(data)//4}I", data)
    print(DECL)
    for i in range(0, len(words), 8):
        print("\t" + ", ".join(f"0x{word:08x}" for word in words[i:i+8]) + ",")
    print("};")
    print(f'DIGEST = "{digest(data)}"', file=sys.stderr)


if __name__ == "__main__":
    if sys.argv[1:] == ["--emit"]:
        emit()
    else:
        check()
