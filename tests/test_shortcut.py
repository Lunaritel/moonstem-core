"""Icon drawing tests (the shortcut itself is Windows-only and checked by hand). python -m unittest -v"""
import struct
import tempfile
import unittest
import zlib
from pathlib import Path

from moonstem import shortcut as S


class IconTest(unittest.TestCase):
    def test_png_is_valid(self):
        data = S.png(16, S.render(16))
        self.assertTrue(data.startswith(b"\x89PNG\r\n\x1a\n"))
        length, kind = struct.unpack(">I4s", data[8:16])
        self.assertEqual((kind, struct.unpack(">II", data[16:24])), (b"IHDR", (16, 16)))
        crc = struct.unpack(">I", data[16 + length:20 + length])[0]
        self.assertEqual(crc, zlib.crc32(data[12:16 + length]) & 0xFFFFFFFF)   # checksum is right

    def test_mark_is_gold_on_a_night_sky_with_transparent_corners(self):
        px = S.render(64)
        at = lambda x, y: tuple(px[(y * 64 + x) * 4:(y * 64 + x) * 4 + 4])
        self.assertEqual(at(0, 0)[3], 0)                                # rounded corner is transparent
        self.assertEqual(at(32, 4)[:3], S.tile_rgb(4.5 / 64))           # sky shows above the moon
        top, bottom = S.tile_rgb(0), S.tile_rgb(1)
        self.assertGreater(top[2], bottom[2])                           # periwinkle-slate at the top, near-black below
        gold = sum(1 for i in range(0, len(px), 4) if px[i:i + 3] == bytes(S.GOLD))
        self.assertGreater(gold, 400)                                   # the mark is really drawn

    def test_sparkle_only_where_it_fits(self):
        cx, cy, _ = S._SPARKLE
        self.assertTrue(S._sparkle(cx, cy) and not S._sparkle(cx + 3, cy + 3))
        with_sparkle = {s: S.render(s) for s in (16, 24)}
        S_SPARKLE, S._SPARKLE = S._SPARKLE, (-99, -99, 0.1)   # move the sparkle off the tile
        try:
            self.assertNotEqual(with_sparkle[24], S.render(24))   # 24 px and up: it is drawn
            self.assertEqual(with_sparkle[16], S.render(16))      # 16 px: too small, left out
        finally:
            S._SPARKLE = S_SPARKLE

    def test_ico_directory(self):
        with tempfile.TemporaryDirectory() as d:
            ico = S.write_icon(Path(d) / "m.ico").read_bytes()
        reserved, kind, count = struct.unpack("<HHH", ico[:6])
        self.assertEqual((reserved, kind, count), (0, 1, len(S.SIZES)))
        first_offset = struct.unpack("<I", ico[6 + 12:6 + 16])[0]
        self.assertEqual(ico[first_offset:first_offset + 4], b"\x89PNG")


if __name__ == "__main__":
    unittest.main()
