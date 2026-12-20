#!/usr/bin/env python3
"""Read the board's existing AML in ACPICA's userspace simulator, never a live EC."""
from pathlib import Path
import plistlib
import re
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
TABLE = ROOT / "subsystems/acpi/sources/SSDT-BTMP.dsl"
AML = ROOT / "efi/reference/OC/ACPI/SSDT-BTMP.aml"
OC = ROOT / "efi/reference/OC"
EC = r"\_SB.PC00.LPCB.HWEC"


class BatterySupplement(unittest.TestCase):
    def test_promoted_in_reference_config(self):
        config = plistlib.loads((OC / "config.plist").read_bytes())
        entries = config["ACPI"]["Add"]
        paths = [item["Path"] for item in entries]
        self.assertIn("SSDT-BAT0.aml", paths)
        self.assertIn("SSDT-BTMP.aml", paths)
        bat_idx = paths.index("SSDT-BAT0.aml")
        btmp_idx = paths.index("SSDT-BTMP.aml")
        self.assertGreater(btmp_idx, bat_idx, "SSDT-BTMP.aml must load after SSDT-BAT0.aml")
        self.assertIs(entries[btmp_idx]["Enabled"], True)
        self.assertTrue(AML.is_file(), f"Missing compiled {AML}")
        text = TABLE.read_text()
        self.assertIn("Field (ECRB, ByteAcc, NoLock, Preserve)", text)
        self.assertNotIn("OperationRegion (", text)
        self.assertNotIn("Notify (", text)

    @unittest.skipUnless(shutil.which("iasl") and shutil.which("acpiexec"), "requires ACPICA tools")
    def test_oem_fields(self):
        with tempfile.TemporaryDirectory(prefix="flmh-battery-") as tmp:
            out = Path(tmp)
            subprocess.run(["iasl", "-we", "-p", out / "btmp", TABLE], cwd=tmp, check=True, timeout=15)
            compiled = (out / "btmp.aml").read_bytes()
            self.assertEqual(compiled, AML.read_bytes(), "efi/reference/OC/ACPI/SSDT-BTMP.aml is out of sync with DSL")
            q = f"execute {EC}.BAT0.CBIS;execute {EC}.BAT0.CBSS"
            for ready, status, raw, expected in (
                (1, 3, 3018, 3018), (1, 2, 2927, 2927), (0, 3, 3000, 0), (1, 1, 3000, 0),
                (1, 3, 0, 0), (1, 3, 0xffff, 0), (1, 3, 271, 0), (1, 3, 4000, 0),
            ):
                with self.subTest(ready=ready, status=status, raw=raw):
                    # Set OEM fields, not BTL8/BTH8. A wrong ECRB offset or byte
                    # order must fail even if both new field names resolve.
                    init = out / "fixture.txt"
                    init.write_text(f"{EC}.EPWS {status:#x}\n{EC}.B0TM {raw:#x}\n")
                    # _REG updates ECAV during interpreter setup, after -fi.
                    commands = (f"set N {EC}.ECAV {ready};execute {EC}.ECAV;"
                                f"osi install Darwin;{q};osi remove Darwin;{q}")
                    result = subprocess.run(
                        ["acpiexec", "-di", "-fi", init, "-b", commands,
                         OC / "ACPI/DSDT-FLMH-SCOPE.aml", OC / "ACPI/SSDT-BAT0.aml", AML],
                        cwd=tmp, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                        text=True, errors="replace", check=True, timeout=20,
                    ).stdout
                    self.assertRegex(result, re.escape(f"Evaluation of {EC}.ECAV returned object") +
                                     rf"[^\n]*\n\s*\[Integer\] = 0*{ready}\b")
                    # The standalone DSDT lacks unrelated platform SSDTs. Check
                    # these four actual method return objects, not the tool exit code.
                    responses = re.findall(
                        re.escape(f"Evaluation of {EC}.BAT0.") +
                        r"(CBIS|CBSS) returned object[^\n]*\n\s*\[Package\][^\n]*\n\s*\[Integer\] = ([\da-fA-F]+)",
                        result,
                    )
                    self.assertEqual([(name, int(value, 16)) for name, value in responses],
                                     [("CBIS", 0x810000), ("CBSS", expected), ("CBIS", 0), ("CBSS", 0)])


if __name__ == "__main__":
    unittest.main()
