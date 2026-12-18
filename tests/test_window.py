"""The app window's kept size and place (server/window.py). The window itself
is checked by packaging/build.py, against the built app."""

import tempfile
import unittest
from pathlib import Path

from server.window import MIN_SIZE, SIZE, load, placement, save

SCREEN = [(0, 0, 1707, 1067)]


class PlacementTest(unittest.TestCase):
    def test_nothing_saved_is_the_default_size_centred(self):
        self.assertEqual(placement({}, SCREEN), {"width": SIZE[0], "height": SIZE[1], "maximized": False})

    def test_the_default_size_fits_a_small_screen(self):
        self.assertEqual(placement({}, [(0, 0, 1366, 768)]), {"width": 1229, "height": 691, "maximized": False})
        self.assertEqual(placement({}, []), {"width": SIZE[0], "height": SIZE[1], "maximized": False})

    def test_saved_size_and_place_come_back(self):
        saved = {"x": 100, "y": 50, "width": 1200, "height": 800, "maximized": False}
        self.assertEqual(placement(saved, SCREEN), saved)

    def test_maximized_comes_back_with_the_size_it_restores_to(self):
        saved = {"x": 100, "y": 50, "width": 1200, "height": 800, "maximized": True}
        self.assertEqual(placement(saved, SCREEN), saved)

    def test_off_every_screen_is_centred_keeping_the_size(self):
        # A second monitor that's been unplugged.
        out = placement({"x": 2000, "y": 100, "width": 1200, "height": 800}, SCREEN)
        self.assertNotIn("x", out)
        self.assertEqual((out["width"], out["height"]), (1200, 800))

    def test_on_a_second_screen_left_of_the_first(self):
        screens = SCREEN + [(-1920, 0, 1920, 1080)]
        out = placement({"x": -1500, "y": 100, "width": 1200, "height": 800}, screens)
        self.assertEqual((out["x"], out["y"]), (-1500, 100))

    def test_title_bar_above_the_screen_is_centred(self):
        self.assertNotIn("x", placement({"x": 100, "y": -200, "width": 1200, "height": 800}, SCREEN))

    def test_too_small_or_nonsense_is_the_default_size(self):
        for saved in ({"width": MIN_SIZE[0] - 1, "height": 800}, {"width": "wide", "height": None},
                      {"x": "left", "y": 0}, {"maximized": "yes"}):
            with self.subTest(saved=saved):
                out = placement(saved, SCREEN)
                self.assertEqual((out["width"], out["height"]), SIZE)
                self.assertNotIn("x", out)
                self.assertFalse(out["maximized"])


class SavedTest(unittest.TestCase):
    def test_round_trip_and_unreadable_files(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "data" / "window.json"
            self.assertEqual(load(path), {})
            save(path, {"x": 1, "y": 2, "width": 1200, "height": 800, "maximized": False})
            self.assertEqual(load(path)["width"], 1200)
            for text in ("not json", "[1, 2]"):
                path.write_text(text, encoding="utf-8")
                self.assertEqual(load(path), {})


if __name__ == "__main__":
    unittest.main()
