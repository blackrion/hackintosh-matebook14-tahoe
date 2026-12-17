# Graphics builds

See [manifest](../../../platform/manifest.json) for pins and application order. Set `XEGFX_FW` to the firmware directory explicitly. A missing implicit default caused an empty table and boot loop on 2026-12-10. The [firmware gate](xegfx_fw_gate.py) checks the resulting bundle.

## Usage

```sh
# CI / static: patch files, script syntax, firmware env if set
python3 subsystems/display-kms/builders/stack_build.py check

# core stack (XeGfx + XeGfxDisplay + XeGfxAccel + XeGfxAGDC + XeGfxIntelFB)
#   kms_core (including bootguard) apply to the WTLNvidiaGfx tree; kms_drm applies to the drm-kmod
#   subtree (default: <src>/deps/xe-src/drm-kmod, override with --drm-src).
: "${XEGFX_FW:?set the firmware directory}"
python3 subsystems/display-kms/builders/stack_build.py build-core --src <WTLNvidiaGfx-core-tree> --out build/phase2
#   ... --drm-src <drm-kmod-tree>

# XeMTLDriver (Metal plugin)
python3 subsystems/display-kms/builders/stack_build.py build-xemtl --src <WTLNvidiaGfx-plugin-tree> --out build/phase2

# gate an existing kext
python3 subsystems/display-kms/builders/stack_build.py verify-kext /Library/Extensions/XeGfx.kext
```
