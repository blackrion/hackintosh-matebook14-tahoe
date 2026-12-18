"""Offline contracts for VT input extraction, process isolation and HEVC output."""
import os
from fractions import Fraction
from pathlib import Path
import struct
import sys
import unittest
from unittest.mock import patch

sys.dont_write_bytecode = True
MEDIA = Path(__file__).resolve().parents[1] / "subsystems/media"
sys.path.insert(0, str(MEDIA))
import verify_uu_hevc as uu
import verify_vt_cold as cold


def box(tag, payload):
    return struct.pack(">I4s", len(payload) + 8, tag) + payload


class TestCold(unittest.TestCase):
    def test_visual_entry_bounds(self):
        children = box(b"pasp", b"abcdefgh") + box(b"hvcC", b"config")
        entry = box(b"hvc1", bytes(78) + children)
        data = box(b"stsd", bytes(8) + entry)
        self.assertEqual(cold.config_atom(data, "hvcC"), b"config")
        for malformed in (data[:-1], data.replace(b"hvcC", b"avcC"), data.replace(children[:4], bytes(4))):
            with self.assertRaises(ValueError):
                cold.config_atom(malformed, "hvcC")

    def test_process_environment(self):
        with patch.dict(os.environ, {"XEMTL_NO_VIDEOENC": "0", "XEMTL_NO_VIDEODEC": "1",
                                     "INTELXEDEC_DIRECT": "0", "INTELXE_ANV": "override"}, clear=True):
            self.assertEqual(cold.environment("direct"), {"XEMTL_NO_VIDEOENC": "1", "XEMTL_NO_VIDEODEC": "1"})
            self.assertEqual(cold.environment("cold"), {})
            self.assertEqual(cold.environment("metal"), {})
            self.assertEqual(os.environ["INTELXE_ANV"], "override")

    def test_first_attempt(self):
        self.assertEqual(set(cold.CASES), {"h264", "hevc", "main10", "av1", "vp9"})
        source = (MEDIA / "vt_first.m").read_text()
        self.assertEqual(source.count("VTDecompressionSessionCreate("), 1)
        self.assertNotIn("VTIsHardwareDecodeSupported", source)
        self.assertIn("VTRegisterSupplementalVideoDecoderIfAvailable", source)


class TestLongGOP(unittest.TestCase):
    def test_sps_and_reference_order(self):
        trace = "log2_max_pic_order_cnt_lsb_minus4 0001101 = 12\nsps_max_num_reorder_pics[0] 1 = 0\n"
        trace += "".join(f"slice_pic_order_cnt_lsb {i:016b} = {i}\nnum_positive_pics 1 = 0\n"
                         for i in range(1, 60))
        for gop in (65535, 65536, uu.GOP):
            uu.check_headers(trace, True, gop)
        for bad in (trace.replace("= 12\n", "= 20\n", 1), trace.replace("1 = 0", "010 = 1", 1),
                    trace.replace("= 59\n", "= 58\n"), trace.replace("num_positive_pics 1 = 0", "num_positive_pics 010 = 1")):
            with self.assertRaises(RuntimeError):
                uu.check_headers(bad, True, uu.GOP)

    def test_readback(self):
        output = ("encoder: io.github.yusufklncc.intelxe.videoencoder.hevc (hardware yes)\n"
                  "scroll 60/60 1 5240 -0.1% 62.1 40.1 41.0 42.0 40.5 39.2 sw 0 0 abc\n"
                  "stream abc bytes=655020\n")
        with self.assertRaises(RuntimeError):
            uu.check_row(output)
        output += "".join(f"sample {i} {i-3} 60 10917\n" for i in range(60))
        uu.check_row(output)
        for key, value in (("yes", "no"), ("60/60", "59/60"), ("40.1", "nan"),
                           ("655020", "655021"), ("5240", "30239"),
                           ("sample 2 -1", "sample 2 -2"), ("sample 5", "sample 6"),
                           ("10917", "63000"), (" 60 10917", " 0 10917"),
                           ("sw", "hw"), ("sw 0 0", "sw 1 0"), ("sw 0 0", "sw 0 1")):
            with self.assertRaises(RuntimeError):
                uu.check_row(output.replace(key, value))

    def test_decode_window(self):
        points = [(Fraction(-1, 3), 7), (Fraction(1, 4), 2), (Fraction(2, 3), 8)]
        self.assertEqual(uu.window_peak(points), 10)
        self.assertEqual(uu.window_peak(points, Fraction(1, 4)), 8)
        self.assertEqual(uu.window_peak([(0, uu.LIMIT), (1, 1)]), uu.LIMIT)
        for samples in ([(0, 1), (0, 1)], [(1, 1), (0, 1)], [(0, 0)]):
            with self.assertRaises(RuntimeError):
                uu.window_peak(samples)

    def test_cross_second_burst(self):
        # Both aligned seconds and the full-stream average pass. Only a
        # sliding window catches the one-byte excess across the boundary.
        for excess in (0, 1):
            sizes = [5461] * 30 + [16384] * 60 + [5461] * 30
            sizes[60] += excess
            output = ("encoder: io.github.yusufklncc.intelxe.videoencoder.hevc (hardware yes)\n"
                      "scroll 120/120 1 5243 0% 60 40 41 42 40 39 sw 0 0 abc\n"
                      f"stream abc bytes={sum(sizes)}\n")
            output += "".join(f"sample {i} {i} 60 {n}\n" for i, n in enumerate(sizes))
            if excess:
                with self.assertRaisesRegex(RuntimeError, "983041 > 983040"):
                    uu.check_row(output, 120)
            else:
                uu.check_row(output, 120)

    def test_patch_order(self):
        builder = (MEDIA / "build_videotoolbox_flmh.py").read_text()
        self.assertLess(builder.index("apply-patches.sh"), builder.index("apply_patch_series(FFMPEG_SRC"))
        self.assertLess(builder.index("apply_patch_series(FFMPEG_SRC"), builder.index("configure-shared.sh"))
        diff = (MEDIA / "patches/ffmpeg-vulkan-hevc-poc.patch").read_text()
        self.assertIn("av_clip(av_ceil_log2(base_ctx->gop_size) - 4, 0, 12)", diff)
        caps = (MEDIA / "patches/videotoolbox-encoder-caps.patch").read_text()
        self.assertLess(caps.index("check_caps(s, c"), caps.index("avcodec_open2("))


if __name__ == "__main__":
    unittest.main()
