#!/usr/bin/env python3
"""Offline regression tests for CI fan-out and the Wi-Fi download contract."""
from copy import deepcopy

from _paths import REPO
import ci_builds as ci


def main():
    m = ci.load_manifest()
    all_builds = list(ci.BUILDS)
    assert len(all_builds) == 5
    assert ci.select("all", "", m) == ci.select("auto", "0" * 40, m) == all_builds
    assert ci.select("tests", "", m) == []
    for name, (key, *_) in ci.BUILDS.items():
        assert ci.select(name, "", m) == [name]
        script, pins, patches = ci.inputs(m, key)
        assert (REPO / script).is_file() and pins
        for path in [script, *patches]:
            assert ci.affected(m, m, {path}) == [name], path
    for path in ci.SHARED:
        assert ci.affected(m, m, {path}) == all_builds
    assert ci.affected(m, m, {"README.md", "subsystems/wireless/docs/awdl-lab-slot.md", "tests/test_flmh.py"}) == []
    assert ci.affected(m, m, {"subsystems/wireless/firmware/test.ucode"}) == ["wifi"]
    assert ci.affected(m, m, {"subsystems/input/touchpad/voodoogpio-mtl/kmod.c"}) == ["touchpad"]
    before = deepcopy(m)
    before["layers"] = {}
    assert ci.affected(before, m, {"platform/manifest.json"}) == []
    before["upstreams"]["mesa"]["rev"] = "old"
    assert ci.affected(before, m, set()) == ["mesa", "videotoolbox"]
    before = deepcopy(m)
    before["upstreams"]["libdrm"]["rev"] = "old"
    assert ci.affected(before, m, set()) == ["libdrm", "mesa"]
    before = deepcopy(m)
    before["patches"]["mesa_anv"].reverse()
    assert ci.affected(before, m, set()) == ["mesa"]
    jobs = ci.matrix(m, all_builds)
    assert len({job["artifact"] for job in jobs}) == len(jobs)
    wifi = next(j for j in jobs if j["name"] == "wifi")
    assert f'ARTIFACT_NAME="{wifi["artifact"]}"' in (REPO / "platform/tools/macos-dev.sh").read_text()
    assert set(wifi["files"].split()) == {"AirportItlwm-Tahoe-FLMH-AX201.zip", "BUILD-REPORT.json"}
    print("PASS: CI components, shared dependencies, manual choices and Wi-Fi artifact")


if __name__ == "__main__":
    main()
