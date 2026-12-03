import tempfile
import unittest
from pathlib import Path

from helpers import write_png

from app.util import best_aspect_ratio, image_size, prepare_image


class UtilImageTest(unittest.TestCase):
    def test_png_size_and_aspect(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "a.png"
            write_png(path, 120, 160)
            self.assertEqual(image_size(path), (120, 160))
            self.assertEqual(best_aspect_ratio(path), "3:4")

    def test_prepare_image_returns_bytes(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "a.png"
            write_png(path, 120, 160)
            data, mime = prepare_image(path, Path(td) / "cache")
            self.assertTrue(data)
            self.assertIn(mime, ("image/jpeg", "image/png"))


if __name__ == "__main__":
    unittest.main()
