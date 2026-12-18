"""Offline run identity fixtures. No system commands or machine files."""
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "platform/tools"))
import run_identity as ri

A = "11111111-2222-3333-4444-555555555555"
B = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
MANIFEST = json.dumps({
    "platform": {"os_baseline": "Tahoe (25G342)"},
    "upstreams": {"intel_hybrid_cores": {"tag": "v0.5.1"},
                  "btleadvfixup": {"tag": "v0.7.0-beta.4", "component": "BTLEAdvFixup 0.9.13"}}
}).encode()


class RunIdentity(unittest.TestCase):
    def setUp(self):
        self.commands = {
            "git rev-parse HEAD": "a" * 40,
            "git status --porcelain --untracked-files=normal": "",
            "sw_vers -buildVersion": "25G342",
            "sysctl -n kern.osversion": "25G342",
            "sysctl -n kern.uuid": A,
            "dwarfdump --uuid sample.kdk/System/Library/Kernels/kernel":
                f"UUID: {A} (x86_64) kernel",
            "pmset -g": " disksleep 10\n sleep 0 (sleep prevented by test)\n SleepDisabled 1",
            "kextstat -l": f"""27 0 com.apple.driver.AppleMobileFileIntegrity (1.0.5) {A}
70 0 io.github.example.IntelHybridCores (0.5.1) {A}
71 0 com.example.BTLEAdvFixup (0.9.13) {A}
72 0 org.watchthelight.XeGfxAccel (0.1) {A} <10 9>""",
            "diskutil info /": " Device Identifier: disk3s2s1\n APFS Container: disk3\n Sealed: No",
            "diskutil apfs list disk3": """| Snapshot Disk: disk3s5s1
| Snapshot Sealed: No
| Snapshot Disk: disk3s2s1
| Snapshot Sealed: Yes""",
            "csrutil status": "System Integrity Protection status: unknown (Custom Configuration).",
            "csrutil authenticated-root status": "Authenticated Root status: disabled",
            "pgrep -x WindowServer": "100",
            "ps -p 100 -o lstart=": " Thu Jan  1 00:00:10 1970",
        }
        self.disk = dict(node="12:34", mtime_ns=9_000_000_000)
        self.kext = dict(version="0.1", uuid_digest=ri.uuid_id(A))

    def snapshot(self):
        return ri.collect(MANIFEST, lambda *args: self.commands.get(" ".join(args)),
                          "sample.kdk", lambda *_: self.disk, lambda *_: self.kext)

    def test_independent_states(self):
        data = self.snapshot()
        self.assertEqual(data["mismatches"], [])
        self.assertEqual(data["power"], {"sleep": 0, "SleepDisabled": 1})
        self.assertEqual(data["security"], dict(
            snapshot_sealed="Yes", authenticated_root="disabled",
            sip="unknown (Custom Configuration)", amfi_loaded=True, nmtrust_loaded=False))
        self.assertEqual(data["window_server"]["mapped_path_seen"], "unknown")
        self.assertIs(data["window_server"]["start_before_disk"], False)
        self.assertIs(data["repo"]["dirty"], False)

    def test_daily_warnings(self):
        self.commands["kextstat -l"] = self.commands["kextstat -l"].replace("0.5.1", "0.5.0")
        self.commands["pmset -g"] = "sleep 0\n SleepDisabled 0"
        self.disk["mtime_ns"] = 11_000_000_000
        self.assertCountEqual(self.snapshot()["mismatches"], [
            "IntelHybridCores loaded 0.5.0 != manifest 0.5.1", "SleepDisabled=0 != 1",
            "WindowServer started before XeMTLDriver disk mtime"])

    def test_same_version_different_binary(self):
        self.kext["uuid_digest"] = ri.uuid_id(B)
        self.assertEqual(self.snapshot()["mismatches"],
                         ["XeGfxAccel loaded uuid_digest != disk uuid_digest"])

    def test_same_path_replaced_node(self):
        self.commands["vmmap -wide 100"] = f"__TEXT 0000 {ri.PLUGIN}"
        self.commands["lsof -nP -a -p 100 -d txt -FfDin"] = f"p100\nftxt\nD0xc\ni35\nn{ri.PLUGIN}"
        data = self.snapshot()
        self.assertEqual(data["mismatches"], ["WindowServer XeMTLDriver node != disk node"])
        self.assertTrue(data["window_server"]["mapped_path_seen"])
        self.assertEqual(data["window_server"]["mapped_cdhash"], "unknown")

    def test_chosen_device_does_not_identify_efi_or_rescue(self):
        device = "1234567890abcdef"
        self.commands["ioreg -p IODeviceTree -r -n chosen -d 1 -l"] = f'"boot-device-path" = <{device}>'
        boot = self.snapshot()["boot"]
        self.assertNotIn(device, json.dumps(boot))
        self.assertNotEqual(boot["chosen_device_digest"], "unknown")
        self.assertEqual((boot["source"], boot["rescue"]), ("unknown", "unknown"))

    def test_missing_observations(self):
        self.commands.clear()
        data = self.snapshot()
        self.assertEqual(data["mismatches"], [])
        for section in ("power", "security", "window_server", "boot", "kernel"):
            self.assertEqual(set(data[section].values()), {"unknown"})
        self.assertEqual(data["kexts"], "unknown")
        self.assertEqual(data["repo"]["dirty"], "unknown")

    def test_build_and_kdk(self):
        self.commands["sysctl -n kern.uuid"] = B
        self.commands["sysctl -n kern.osversion"] = "25G343"
        self.assertCountEqual(self.snapshot()["mismatches"],
                              ["OS build disagreement", "kernel UUID != KDK UUID"])

    def test_no_raw_identifiers_or_diagnostics(self):
        noise = "private-example SERIAL_EXAMPLE MLB_EXAMPLE " + ":".join(["02"] + ["00"] * 5)
        self.commands["git status --porcelain --untracked-files=normal"] = "?? " + noise
        self.commands["kextstat -l"] += "\n" + noise
        self.commands["vmmap -wide 100"] = noise
        self.commands["sysctl -n kern.uuid"] = B
        data = self.snapshot()
        self.assertIs(data["repo"]["dirty"], True)
        for token in [A, B, *noise.split()]:
            self.assertNotIn(token, json.dumps(data))


if __name__ == "__main__":
    unittest.main()
