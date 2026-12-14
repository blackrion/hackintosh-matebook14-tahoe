# subsystems/display-kms/builders/ — manifest-driven XeGfx 0.0.44 stack & XeMTLDriver

These are the scripts that built the running kexts, checked into the repo so a build no longer
depends on an undocumented workspace. Pins, patch groups and order all come from
[`platform/manifest.json`](../../../platform/manifest.json); nothing here hard-codes a revision.

| file | role |
|---|---|
| `stack_build.py` | driver: `check`, `build-core`, `build-xemtl`, `verify-kext` |
| `xegfx_fw_gate.py` | Issue #46 hard gate: `XEGFX_FW` explicit + 4 MFT blobs embedded + `__DATA/__const > 2 MB` |
| `scripts/` | vendored upstream build scripts (`build_xegfx.sh`, gated `link.sh`, display/accel/AGDC/IntelFB builders) |
| `tests/test_builders_stack.py` | hermetic tests (no clang, no network) |

## Usage

```sh
# CI / static: patch files, script syntax, firmware env if set
python3 subsystems/display-kms/builders/stack_build.py check

# core stack (XeGfx + XeGfxDisplay + XeGfxAccel + XeGfxAGDC + XeGfxIntelFB)
#   kms_core (including bootguard) apply to the WTLNvidiaGfx tree; kms_drm applies to the drm-kmod
#   subtree (default: <src>/deps/xe-src/drm-kmod, override with --drm-src).
export XEGFX_FW="$HOME/Hackintosh/build/xegfx/deps/xe-src/linux-firmware"
python3 subsystems/display-kms/builders/stack_build.py build-core --src <WTLNvidiaGfx-core-tree> --out build/phase2
#   ... --drm-src <drm-kmod-tree>

# XeMTLDriver (Metal plugin)
python3 subsystems/display-kms/builders/stack_build.py build-xemtl --src <WTLNvidiaGfx-plugin-tree> --out build/phase2

# gate an existing kext
python3 subsystems/display-kms/builders/stack_build.py verify-kext /Library/Extensions/XeGfx.kext
```

## Firmware (Issue #46)

`XEGFX_FW` is mandatory. `scripts/link.sh` refuses to link when it is unset or when any of
`mtl_guc_70.bin`, `mtl_dmc.bin`, `mtl_huc_gsc.bin`, `mtl_gsc_1.bin` is missing, and the post-link
gate fails the build unless all four names are embedded in the binary, `__DATA/__const` exceeds
2 MB, and the same blobs sit in `Contents/Resources`. The 2026-12-10 boot loop happened because an
implicit default path silently produced an empty table.
