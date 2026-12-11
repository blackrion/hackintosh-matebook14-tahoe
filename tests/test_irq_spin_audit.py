#!/usr/bin/env python3
"""XeGfx IRQ-off long-spin static audit: patch added lines, delay proximity and deterministic report."""
from __future__ import annotations

import json
import pathlib
import subprocess
import sys
import tempfile

HERE = pathlib.Path(__file__).resolve().parent
REPO = HERE.parent
sys.path.insert(0, str(REPO / "subsystems" / "display-kms"))

import irq_spin_audit  # noqa: E402


def test_real_repo_report() -> str:
    report = irq_spin_audit.audit(list(irq_spin_audit.DEFAULT_ROOTS))
    assert report["summary"]["files"] >= 20
    assert report["summary"]["high"] >= 3
    assert report["summary"]["critical"] == 0
    assert any("02-cross-process-surfaces.patch" in f["file"] for f in report["findings"])
    return "PASS: real graphics slices audit finds 3 IRQ-off spin locks and no long-wait delay hotspot"


def test_patch_added_lines_and_critical_delay() -> str:
    with tempfile.TemporaryDirectory() as td:
        root = pathlib.Path(td)
        patch = root / "long-spin.patch"
        patch.write_text("""--- a/x.c
+++ b/x.c
@@ -1,3 +1,6 @@
 int f(void) {
-    spin_lock_irqsave(&old, flags);
+    spin_lock_irqsave(&l, flags);
+    udelay(5000);
+    spin_unlock_irqrestore(&l, flags);
     return 0;
 }
""")
        report = irq_spin_audit.audit([root])
        assert report["summary"]["findings"] >= 2
        assert report["summary"]["critical"] == 1
        crit = [f for f in report["findings"] if f["risk"] == "critical"][0]
        assert crit["category"] == "irqsave-lock" and crit["long_wait"] is True
        # Removed lines are not scanned.
        assert all("spin_lock_irqsave(&old" not in f["text"] for f in report["findings"])
    return "PASS: audit scans only added patch lines and marks an irqsave+udelay pair as critical"


def test_cpu_relax_poll_loop_and_unlock_window() -> str:
    with tempfile.TemporaryDirectory() as td:
        root = pathlib.Path(td)
        (root / "poll.c").write_text("""int f(void) {
    spin_lock_irqsave(&l, flags);
    while (!done) {
        cpu_relax();
    }
    spin_unlock_irqrestore(&l, flags);
    udelay(1000);   // after unlock: not part of the IRQ-off window
    return 0;
}
""")
        report = irq_spin_audit.audit([root])
        cats = {(f["category"], f["risk"]) for f in report["findings"]}
        assert ("cpu-relax", "medium") in cats
        assert report["summary"]["critical"] >= 1, report["summary"]
        lock = [f for f in report["findings"] if f["category"] == "irqsave-lock"][0]
        assert lock["risk"] == "critical" and lock["long_wait"] is True
        # The udelay is after spin_unlock_irqrestore, so it is not attributed to the lock.
        delays = [f for f in report["findings"] if f["category"] == "udelay"]
        assert all(f["risk"] == "medium" for f in delays)
    return "PASS: cpu_relax polling loops are detected and unlock_irqrestore closes the IRQ-off window"


def test_cli_json_and_strict_exit() -> str:
    with tempfile.TemporaryDirectory() as td:
        root = pathlib.Path(td)
        (root / "x.c").write_text("void f(void) { local_irq_save(flags); udelay(100); }\n")
        cli = [sys.executable, str(REPO / "subsystems/display-kms/irq_spin_audit.py"), "--root", td, "--json", "--strict"]
        strict = subprocess.run(cli, capture_output=True, text=True)
        assert strict.returncode == 1
        data = json.loads(strict.stdout)
        assert data["summary"]["critical"] >= 1
        ok = subprocess.run(cli[:-1], capture_output=True, text=True)
        assert ok.returncode == 0 and json.loads(ok.stdout)["summary"]["critical"] >= 1
    return "PASS: audit CLI emits JSON and --strict fails only on critical long waits"


def main() -> int:
    print(test_real_repo_report())
    print(test_patch_added_lines_and_critical_delay())
    print(test_cpu_relax_poll_loop_and_unlock_window())
    print(test_cli_json_and_strict_exit())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
