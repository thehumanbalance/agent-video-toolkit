"""tools/r2.py: link lifetimes and what a project backup leaves out."""
import argparse
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))

import r2  # noqa: E402


class ExpiresTest(unittest.TestCase):
    def test_units_become_seconds(self):
        self.assertEqual(r2.parse_expires("90m"), 5400)
        self.assertEqual(r2.parse_expires("2h"), 7200)
        self.assertEqual(r2.parse_expires("7d"), 604800)
        self.assertEqual(r2.parse_expires("600"), 600)

    def test_a_link_cannot_outlive_the_signature_limit(self):
        with self.assertRaises(argparse.ArgumentTypeError):
            r2.parse_expires("8d")

    def test_nonsense_and_zero_are_refused(self):
        for bad in ("soon", "0", "-1h", "3w"):
            with self.assertRaises(argparse.ArgumentTypeError, msg=bad):
                r2.parse_expires(bad)


class BackupContentsTest(unittest.TestCase):
    root = Path("/x/projects/demo")

    def keep(self, rel):
        return r2._keep(self.root / rel, self.root)

    def test_sources_assets_and_finished_videos_are_kept(self):
        for rel in ("src/Root.tsx", "public/audio/scenes/01.mp3", "project.json", "out/video.mp4"):
            self.assertTrue(self.keep(rel), rel)

    def test_installs_and_render_stills_are_left_out(self):
        for rel in ("node_modules/remotion/index.js", "node_modules/.remotion/chrome", "out/stills/f1.png",
                    "out/frame.jpg", "public/audio/.qc-backup/01.mp3"):
            self.assertFalse(self.keep(rel), rel)

    def test_an_image_outside_out_is_an_asset(self):
        self.assertTrue(self.keep("public/images/hook.png"))


if __name__ == "__main__":
    unittest.main()
