# subsystems/display-kms

- `patches/` — the active XeGfx 0.0.44 kernel/display/accel patches, the XeMTL plugin patches and the
  bootguard patch, applied in the order declared by `platform/manifest.json` (`kms_core`, `kms_drm`,
  `kms_plugin`). Slice 03 includes the bootguard changes in `kms_core`.
- `builders/` — the manifest-driven driver, the vendored build scripts and the Issue #46 firmware gate.
  Run `./flmh build` (or `python3 subsystems/display-kms/builders/stack_build.py check`).
