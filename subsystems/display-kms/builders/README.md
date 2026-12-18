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

## Optional shared shader cache

Build in a fresh output directory with a trusted, local corpus. The builder runs
[spvcache_rebake.py](../../graphics-metal/spvcache_rebake.py) after signing the
translator and binds the companion manifest to the package receipt. Omit
`--fcwarm` when function constant records are unavailable. Without
`--spvcache-corpus`, the original package format is unchanged.

```sh
python3 -B subsystems/display-kms/builders/stack_build.py build-xemtl \
  --src "$PLUGIN_TREE" --out "$OUT" --spvcache-corpus "$AIR" --fcwarm "$RECORDS"

# Independent bake or incremental extension in a separate staging directory
tool=subsystems/graphics-metal/spvcache_rebake.py
lib="$OUT/libxemtl_translate.dylib"
python3 -B "$tool" bake --translator "$lib" --corpus "$AIR" --cache "$STAGE/spvcache" --jobs 4
python3 -B "$tool" verify --translator "$lib" --cache "$STAGE/spvcache"
```

Keep the corpus, records and staged shaders private. Supply only trusted
translator binaries and plugin-produced AIR. Signatures and checksums detect
damage but do not establish provenance. Use a single writer and a fresh
staging directory when changing translators, options or existing inputs.
Incremental baking checks previous hashes, keys, normalized text and file sets.
Only new entries invoke the C ABI. An incomplete directory fails verification.
Add `--compare "$OLD_SPVCACHE"` to count matching and differing outputs by
input digest, stage and options across translator tags. Comparison reads only
after verification and never supplies inputs. Both commands use `spirv-val` when available. Reflection files contain nonempty
JSON objects even though their extension is `.spv`.

### Input and key contract

* Supply `aircache/<bitcode SHA256>.ll` and, for matrix unrolling,
  `<bitcode SHA256>.u2.ll`. The basename preserves the original bitcode
  digest. It cannot be recomputed from decoded text. The entry and stage
  come from AIR metadata. Index plists and library-key memo files contain
  no recoverable function constant payloads.
* The plugin first tries its selected writable cache, then the same leaf
  under `/Library/GPUBundles/xemtl/{aircache,spvcache}` on an empty/missing
  read. Keys are `<digest>.<kind>[-call1].sha256-<signed dylib SHA256>[-u2]-is1.c3.spv`.
  Set `XEMTL_NO_AIR_UNROLL` only to match a runtime with that variable set.
  Caps are 3. Only normalized ANGLE loop markers select `-call1`.
* Base vertex, fragment and kernel entries use the bitcode digest. For
  `fc1` and `refl1`, let P be the little-endian 64-bit byte length followed
  by the plugin-normalized UTF-8 AIR text. Hash P followed by compact
  Foundation sorted-key JSON. The FC object has `constants`, `entry`, `stage`.
  The reflection object has `fc`, `fcx` (integer 1) and `stage`. Decimal
  constant indices sort numerically. Each value is an array of 1–16 bytes.
* Pass a matching plugin `spvcache/.fcwarm.v1` capture explicitly. Its
  line format is `hex(SHA256(P)) SPACE base64(FC JSON)`. The same format
  accepts an explicit corpus of recorded values. Old SPIR-V and reflection
  outputs contain no invertible key. Without records, only base translation
  and unspecialized reflection run. Unmatched records, unsupported stages,
  inline sampler rewrites, linked/sampler/pipeline variants and translator
  refusals remain on the runtime path. Check the bake counts before use.

During an authorized install, [xemtl-swap.sh](../../graphics-metal/xemtl-swap.sh)
checks the adjacent `spvcache/spvcache.sha256.json` and translator identity.
For packages with a receipt, the companion and its manifest digest must
both be present or both absent. Publishing a companion requires a trusted
`spirv-val` on PATH (or `XEMTL_SPIRV_VAL` pointing to the trusted executable).
If recovery sync or disk verification fails, keep the backup and staging
directory and do not reboot until trust and disk state are restored.

The installer prepares a merged directory with previous generations retained, switches
the directory atomically and rechecks published hashes and permissions.
A failed trust sync reverses the exchange. Normal rollback restores the
driver set and keeps both cache generations. See the
[recovery procedure](../../../docs/runbooks/recovery.md) before deployment.
Offline verification cannot establish actual cache hits or frame timing.
