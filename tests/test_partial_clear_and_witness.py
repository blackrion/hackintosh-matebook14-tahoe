#!/usr/bin/env python3
"""Offline regression for explicit Metal partial clears and the completion witness submit contract."""
from __future__ import annotations
from pathlib import Path
import re
from _paths import REPO, ordered, postimage

PATCH = REPO / "subsystems/display-kms/patches/slices/53-xemtl-partial-clear-and-witness.patch"

def main() -> None:
    text = PATCH.read_text(encoding="utf-8")
    post = "\n".join(line[1:] for line in text.splitlines()
                        if line.startswith(("+", " ")) and not line.startswith(("+++ ", "--- ")))
    added = "\n".join(line[1:] for line in text.splitlines()
                         if line.startswith("+") and not line.startswith("+++ "))
    assert "explicit_rt_size" in added
    assert "partial_clear" in added
    assert "vkCmdClearAttachments" in added
    assert "VK_IMAGE_LAYOUT_UNDEFINED" not in added[added.index("if (ps->explicit_rt_size"):]
    assert "nvmtl_vk_cmd_clear_partial" in added
    clear = added[added.index("static void nvmtl_vk_cmd_clear_partial"):]
    assert "VkClearRect cr = { { { 0, 0 }, { ps->w, ps->h } }, 0" in clear
    assert "nvmtl_vk_cmd_clear_partial(c->cb, ps" in added
    assert "!ps->explicit_rt_size" in added
    assert "if (ps->explicit_rt_size && ps->partial_clear) return 2;" in added
    assert "(w < _pass.colw[i] || h < _pass.colh[i])" in added
    assert "_pass.ds->w || h < _pass.ds->h" in added

    assert "vkInvalidateMappedMemoryRanges" in added
    assert "nvmtl_wit_invalidate" in added
    assert "VK_MEMORY_PROPERTY_HOST_COHERENT_BIT" in added
    assert "wit_recorded" in added
    assert "was not attached to the main fence submit" in added
    assert "completion witness mismatch seq=%u slot=%u observed=%u" in added
    witness = post[post.index("static VkMemoryPropertyFlags nvmtl_wit_memory_flags"):
                    post.index("static uint32_t nvmtl_wit_record", post.index("static VkMemoryPropertyFlags nvmtl_wit_memory_flags"))]
    ordered(witness, "nvmtl_wit_memory_flags", "nvmtl_wit_invalidate", "nvmtl_wit_read")

    manifest = (REPO / "platform/manifest.json").read_text()
    assert 'slices/53-xemtl-partial-clear-and-witness.patch' in manifest
    docs = (REPO / "subsystems/display-kms/patches/README.md").read_text()
    assert "| `53-xemtl-partial-clear-and-witness` | plugin |" in docs
    assert "renderTargetWidth/Height" in docs
    print("PASS: partial clear and completion witness")

if __name__ == "__main__":
    main()
