#!/usr/bin/env python3
"""Exercise both runner modes with isolated fixture scripts, including failing children."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from unittest.mock import patch

from _native import cache_dir


def main():
    repo = Path(__file__).resolve().parents[1]
    with tempfile.TemporaryDirectory(prefix="runner test ") as tmp:
        root = Path(tmp).resolve()
        cache = root / "native"
        with patch.dict(os.environ, FLMH_TEST_CACHE=str(cache)):
            assert cache_dir() == cache and cache.stat().st_mode & 0o077 == 0
            cache.chmod(0o755)
            try:
                cache_dir()
            except PermissionError:
                pass
            else:
                raise AssertionError("a shared native test cache should be rejected")
        tests, tools = root / "tests", root / "platform/tools"
        tests.mkdir()
        tools.mkdir(parents=True)
        runner = tools / "run-tests.py"
        shutil.copyfile(repo / "platform/tools/run-tests.py", runner)
        (tools / "check-workspace.sh").write_text('echo "gate $1" >> calls\n')
        (tests / "test_shell.sh").write_text("echo shell >> calls\n")
        (tests / "helper.py").write_text("raise RuntimeError('not a suite')\n")
        ssdt = str(root / "efi/reference/OC/ACPI/SSDT-TPDX.aml")
        (tests / "test_voodoogpio_mtl.py").write_text(
            f"import sys\nassert sys.argv[1:] == ['--ssdt', {ssdt!r}]\n"
            "with open('calls', 'a') as f: print('gpio', file=f)\n"
        )
        calls = root / "calls"
        for mode, extra in [("--ci", []), ("--full", ["gate --full"])]:
            calls.write_text("")
            subprocess.run([sys.executable, str(runner), mode], cwd=tests, check=True, timeout=30)
            assert sorted(calls.read_text().splitlines()) == sorted(["shell", "gpio", *extra])

        (tests / "test_loud.py").write_text(
            "import sys\nprint('a' * 131072)\nprint('b' * 262144, file=sys.stderr)\nsys.exit(7)\n"
        )
        failed = subprocess.run([sys.executable, str(runner), "--ci"], cwd=tests,
                                capture_output=True, text=True, timeout=30)
        assert failed.returncode == 1 and "rc=7" in failed.stderr
        assert "a" * 131072 in failed.stderr and "b" * 262144 in failed.stderr
        assert "[PASS] test_shell.sh" in failed.stdout
    print("PASS: local and CI suites, SSDT argument, workspace gate and failure output")


if __name__ == "__main__":
    main()
