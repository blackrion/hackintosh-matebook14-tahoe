#!/usr/bin/env python3
"""Read-only macOS run identity. Only typed, allow-listed observations leave here."""
import argparse
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import plistlib
import re
import subprocess

ROOT = Path(__file__).resolve().parents[2]
PLUGIN = Path("/Library/GPUBundles/XeMTLDriver.bundle/Contents/MacOS/XeMTLDriver")
UNKNOWN = "unknown"
UUID = r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}"
VERSION = r"[0-9]{1,4}(?:\.[0-9]{1,5}){0,4}"
PINS = {"IntelHybridCores": "intel_hybrid_cores", "S0ixStandby": "s0ixstandby",
        "BTLEAdvFixup": "btleadvfixup"}
GRAPHICS = ("XeGfx", "XeGfxAccel", "XeGfxAGDC", "XeGfxDisplay", "XeGfxIntelFB")
NAMES = (*PINS, *GRAPHICS, "FLMHHybridPM", "AppleMobileFileIntegrity", "NMTrust",
         "Lilu", "VirtualSMC", "AirportItlwm", "VoodooI2C", "VoodooInput")


def command(*args):
    # Never propagate stderr, command arguments, or filenames into the report.
    try:
        return subprocess.check_output(
            args, cwd=ROOT, timeout=8, text=True, errors="replace",
            stderr=subprocess.STDOUT if args[0] == "codesign" else subprocess.DEVNULL,
            env=dict(os.environ, LC_ALL="C", TZ="UTC", GIT_OPTIONAL_LOCKS="0"))
    except (OSError, subprocess.SubprocessError):
        return None


def field(pattern, value):
    match = re.search(pattern, value or "", re.M)
    return match[1] if match else UNKNOWN


def checked(pattern, value):
    value = (value or "").strip()
    return value if re.fullmatch(pattern, value) else UNKNOWN


def digest(data):
    return hashlib.sha256(data).hexdigest()


def uuid_id(value):
    value = checked(UUID, value)
    return digest(value.lower().encode())[:24] if value != UNKNOWN else UNKNOWN


def binary_id(run, path):
    raw = run("dwarfdump", "--uuid", str(path))
    return uuid_id(field(rf"^UUID: ({UUID}) \(x86_64h?\)", raw))


def disk_file(path, run):
    result = dict(node=UNKNOWN, mtime_ns=UNKNOWN, cdhash=UNKNOWN, uuid_digest=UNKNOWN)
    try:
        before = path.stat()
        signature = run("codesign", "-dvvv", str(path))
        build = binary_id(run, path)
        after = path.stat()
    except OSError:
        return result
    if before == after and before.st_ctime_ns == after.st_ctime_ns:
        result.update(node=f"{after.st_dev}:{after.st_ino}", mtime_ns=after.st_mtime_ns,
                      cdhash=field(r"^CDHash=([a-fA-F0-9]{40})$", signature),
                      uuid_digest=build)
    return result


def installed(name, run):
    bundle = Path("/Library/Extensions") / (name + ".kext") / "Contents"
    try:
        info = plistlib.loads((bundle / "Info.plist").read_bytes())
    except (OSError, ValueError, plistlib.InvalidFileException):
        return {}
    if info.get("CFBundleIdentifier") != "org.watchthelight." + name:
        return {}
    exe = info.get("CFBundleExecutable")
    if exe != name:
        return {}
    return dict(version=checked(VERSION, info.get("CFBundleVersion")),
                uuid_digest=binary_id(run, bundle / "MacOS" / exe))


def drivers(raw, pins, disk, mismatches):
    rows = {}
    pattern = rf"\b([\w.-]+)\.([\w]+)\s+\(({VERSION})\)(?:[ \t]+({UUID})\b)?"
    for prefix, name, version, uid in re.findall(pattern, raw or ""):
        if name not in NAMES or (name in GRAPHICS and prefix != "org.watchthelight"):
            continue
        row = rows[name] = dict(version=version, uuid_digest=uuid_id(uid))
        if name in PINS:
            pin = pins.get(PINS[name], {})
            # ForbiddenItlwm's release tag is not the BTLEAdvFixup component version.
            expected = (field(rf"^{name} ({VERSION})$", pin.get("component"))
                        if name == "BTLEAdvFixup" else
                        field(rf"^v?({VERSION})$", pin.get("tag")))
            row["manifest_version"] = expected
            if expected != UNKNOWN and expected != version:
                mismatches.append(f"{name} loaded {version} != manifest {expected}")
        if name in GRAPHICS:
            reference = disk(name)
            for key in ("version", "uuid_digest"):
                other = row["disk_" + key] = reference.get(key, UNKNOWN)
                if UNKNOWN not in (other, row[key]) and other != row[key]:
                    mismatches.append(f"{name} loaded {key} != disk {key}")
    return rows


def mapped_node(run, pid):
    # lsof reports the vnode held by the process, even if the path was replaced.
    files = run("lsof", "-nP", "-a", "-p", pid, "-d", "txt", "-FfDin")
    nodes = set()
    for record in (files or "").split("\nftxt\n")[1:]:
        fields = {line[0]: line[1:] for line in record.splitlines() if line}
        if fields.get("n") != str(PLUGIN):
            continue
        device = checked(r"0x[0-9a-fA-F]+", fields.get("D"))
        inode = checked(r"[0-9]+", fields.get("i"))
        if UNKNOWN not in (device, inode):
            nodes.add(f"{int(device, 16)}:{inode}")
    return nodes.pop() if len(nodes) == 1 else UNKNOWN


def window_server(run, disk, mismatches):
    # vmmap establishes a mapped path only. A replacement can reuse that path.
    result = dict(start_utc=UNKNOWN, mapped_path_seen=UNKNOWN, mapped_node=UNKNOWN,
                  mapped_mtime_ns=UNKNOWN, mapped_cdhash=UNKNOWN, start_before_disk=UNKNOWN)
    pid = checked(r"[1-9][0-9]*", run("pgrep", "-x", "WindowServer"))
    if pid == UNKNOWN:
        return result
    stamp = run("ps", "-p", pid, "-o", "lstart=")
    maps = run("vmmap", "-wide", pid)
    if maps and re.search(rf"\s{re.escape(str(PLUGIN))}[ \t]*$", maps, re.M):
        result["mapped_path_seen"] = True
    node = result["mapped_node"] = mapped_node(run, pid)
    if UNKNOWN not in (node, disk["node"]) and node != disk["node"]:
        mismatches.append("WindowServer XeMTLDriver node != disk node")
    try:
        started = dt.datetime.strptime((stamp or "").strip(), "%a %b %d %H:%M:%S %Y")
    except ValueError:
        return result
    started = started.replace(tzinfo=dt.timezone.utc)
    result["start_utc"] = started.isoformat()
    if disk["mtime_ns"] != UNKNOWN:
        # ps has only second precision. Within one second ordering is unknown.
        delta = disk["mtime_ns"] // 10**9 - int(started.timestamp())
        if delta:
            result["start_before_disk"] = delta > 0
        if delta > 0:
            mismatches.append("WindowServer started before XeMTLDriver disk mtime")
    return result


def security(run, rows, complete):
    info = run("diskutil", "info", "/")
    container = field(r"^\s*APFS Container:\s+(disk\d+)\s*$", info)
    root = field(r"^\s*Device Identifier:\s+(disk\d+s\d+s\d+)\s*$", info)
    sealed = UNKNOWN
    if UNKNOWN not in (container, root):
        listing = run("diskutil", "apfs", "list", container)
        for block in re.split(r"Snapshot Disk:\s+", listing or "")[1:]:
            if block.splitlines()[0].strip() == root:
                sealed = field(r"Snapshot Sealed:[ \t]+(Yes|No)\s*$", block)
                break
    def loaded(name):
        return True if name in rows else (False if complete else UNKNOWN)

    return dict(snapshot_sealed=sealed,
                authenticated_root=field(r"^Authenticated Root status: (enabled|disabled)\b",
                                         run("csrutil", "authenticated-root", "status")),
                sip=field(r"^System Integrity Protection status: (enabled|disabled|unknown \(Custom Configuration\))",
                          run("csrutil", "status")),
                amfi_loaded=loaded("AppleMobileFileIntegrity"), nmtrust_loaded=loaded("NMTrust"))


def boot_state(run):
    # The chosen macOS device can differ from the EFI that launched OpenCore.
    # A stable digest permits comparison without publishing partition identifiers.
    chosen = run("ioreg", "-p", "IODeviceTree", "-r", "-n", "chosen", "-d", "1", "-l")
    device = field(r'"boot-device-path" = <((?:[a-fA-F0-9]{2})+)>$', chosen)
    fingerprint = digest(bytes.fromhex(device))[:24] if device != UNKNOWN else UNKNOWN
    return dict(source=UNKNOWN, rescue=UNKNOWN, chosen_device_digest=fingerprint,
                safe_boot=checked("[01]", run("sysctl", "-n", "kern.safeboot")))


def collect(manifest, run=command, kdk=None, read_file=disk_file, read_kext=installed):
    errors = []
    config = json.loads(manifest)
    head = checked(r"[a-f0-9]{40}", run("git", "rev-parse", "HEAD"))
    status = run("git", "status", "--porcelain", "--untracked-files=normal")
    repo = dict(head=head, dirty=UNKNOWN if status is None else bool(status.strip()),
                manifest_sha256=digest(manifest))
    build = r"\d{2}[A-Z]\d{1,5}[a-z]?"
    system = dict(sw_vers=checked(build, run("sw_vers", "-buildVersion")),
                  kern_osversion=checked(build, run("sysctl", "-n", "kern.osversion")),
                  manifest=field(rf"\(({build})\)", config.get("platform", {}).get("os_baseline")))
    if len(set(system.values()) - {UNKNOWN}) > 1:
        errors.append("OS build disagreement")
    kernel = dict(uuid_digest=uuid_id(run("sysctl", "-n", "kern.uuid")))
    if kdk:
        path = Path(kdk) / "System/Library/Kernels/kernel"
        kernel["kdk_uuid_digest"] = binary_id(run, path)
        if UNKNOWN not in kernel.values() and len(set(kernel.values())) > 1:
            errors.append("kernel UUID != KDK UUID")
    raw = run("kextstat", "-l")
    rows = drivers(raw, config.get("upstreams", {}), lambda n: read_kext(n, run), errors)
    complete = bool(re.search(r"\bcom\.apple\.\S+ \(", raw or ""))
    power = {}
    pmset = run("pmset", "-g")
    for key in ("sleep", "SleepDisabled"):
        value = field(rf"^[ \t]*{key}[ \t]+(\d+)\b", pmset)
        power[key] = int(value) if value != UNKNOWN else UNKNOWN
    if power["SleepDisabled"] not in (UNKNOWN, 1):
        errors.append(f"SleepDisabled={power['SleepDisabled']} != 1")
    disk = read_file(PLUGIN, run)
    return dict(repo=repo, os_build=system, kernel=kernel, kexts=rows or UNKNOWN,
                security=security(run, rows, complete), power=power,
                boot=boot_state(run),
                xemtl_disk=disk, window_server=window_server(run, disk, errors),
                mismatches=errors)


def summary(report):
    for key, values in report.items():
        if key == "mismatches":
            print(f"mismatches ({len(values)})")
            for item in values:
                print("  -", item)
        elif key == "kexts" and isinstance(values, dict):
            print("loaded", ", ".join(f"{k} {v['version']}" for k, v in values.items()))
        elif isinstance(values, dict):
            print(key, " ".join(f"{k}={v}" for k, v in values.items()))
        else:
            print(key, values)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--kdk", metavar="DIR", help="KDK bundle root")
    args = parser.parse_args()
    report = collect((ROOT / "platform/manifest.json").read_bytes(), kdk=args.kdk)
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        summary(report)
