"""tools/r2.py: link lifetimes, what a project backup leaves out, and folder sync that stays in its folder."""
import argparse
import hashlib
import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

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


class FakeS3:
    """The few S3 calls push-dir and pull-dir make, on a dict of key -> bytes."""

    def __init__(self, objects=None):
        self.objects = dict(objects or {})
        self.sent = []

    def get_paginator(self, _name):
        objects = self.objects

        class Pages:
            def paginate(self, Bucket, Prefix):  # noqa: N803 (boto3's names)
                yield {"Contents": [{"Key": k, "Size": len(v), "ETag": f'"{hashlib.md5(v).hexdigest()}"'}
                                    for k, v in sorted(objects.items()) if k.startswith(Prefix)]}
        return Pages()

    def get_object(self, Bucket, Key):  # noqa: N803
        return {"Body": io.BytesIO(self.objects[Key])}

    def download_file(self, Bucket, Key, Filename):  # noqa: N803
        Path(Filename).write_bytes(self.objects[Key])

    def head_object(self, Bucket, Key):  # noqa: N803
        return {"ContentLength": len(self.objects[Key]), "Metadata": {}}

    def put_object(self, Bucket, Key, Body, ContentType, Metadata):  # noqa: N803
        self.objects[Key] = Body.read()
        self.sent.append(Key)

    def upload_file(self, Filename, Bucket, Key, ExtraArgs=None):  # noqa: N803
        self.objects[Key] = Path(Filename).read_bytes()
        self.sent.append(Key)


class FolderSyncTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        patches = [mock.patch.object(r2, "find_workspace_root", return_value=self.root)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(self.tmp.cleanup)

    def run_with(self, fake, fn, **kw):
        with mock.patch.object(r2, "client_or_exit", return_value=(fake, "bucket")):
            return fn(argparse.Namespace(**kw))

    def pull(self, fake, prefix, **kw):
        args = {"prefix": prefix, "dest": None, "dry_run": False, "no_exclude": True, **kw}
        return self.run_with(fake, r2.cmd_pull_dir, **args)

    def test_pull_writes_only_inside_the_folder(self):
        fake = FakeS3({
            "brands/x/brand.json": b"{}",
            "brands/x/assets/mark.svg": b"<svg/>",
            "brands/x/../../escape.txt": b"no",
            "brands/x//abs.txt": b"no",
            "brands/x/node_modules/a.js": b"no",
            "brands/x/folder/": b"",
            "brands/xy/other.txt": b"not under brands/x/",
        })
        with mock.patch("sys.stderr", new=io.StringIO()):
            result = self.pull(fake, "brands/x")
        self.assertEqual(result["downloaded"], 2)
        written = sorted(p.relative_to(self.root).as_posix() for p in self.root.rglob("*") if p.is_file())
        self.assertEqual(written, ["brands/x/assets/mark.svg", "brands/x/brand.json"])

    def test_a_second_pull_downloads_nothing(self):
        fake = FakeS3({"kits/k/a.txt": b"a", "kits/k/b/c.txt": b"c"})
        self.pull(fake, "kits/k")
        again = self.pull(fake, "kits/k")
        self.assertEqual((again["downloaded"], again["unchanged"]), (0, 2))

    def test_an_empty_prefix_or_an_empty_folder_is_refused(self):
        for prefix in ("", "/"):
            with self.assertRaises(SystemExit, msg=repr(prefix)):
                self.pull(FakeS3({"a.txt": b"a"}), prefix)
        with self.assertRaises(SystemExit):
            self.pull(FakeS3(), "brands/missing")

    def test_a_destination_outside_the_toolkit_or_the_toolkit_itself_is_refused(self):
        for dest in ("..", "../elsewhere", "/tmp", "."):
            with self.assertRaises(SystemExit, msg=dest):
                self.pull(FakeS3({"brands/x/a": b"a"}), "brands/x", dest=dest)

    def test_push_sends_changed_files_and_skips_installs_and_junk(self):
        folder = self.root / "brands" / "x"
        (folder / "assets").mkdir(parents=True)
        (folder / "brand.json").write_bytes(b"{}")
        (folder / "assets" / "mark.svg").write_bytes(b"<svg/>")
        (folder / ".DS_Store").write_bytes(b"junk")
        (folder / "node_modules").mkdir()
        (folder / "node_modules" / "a.js").write_bytes(b"x")
        fake = FakeS3({"brands/x/brand.json": b"{}"})  # already there, unchanged
        result = self.run_with(fake, r2.cmd_push_dir, folder="brands/x", prefix=None, dry_run=False)
        self.assertEqual(result["unchanged"], 1)
        self.assertEqual(fake.sent, ["brands/x/assets/mark.svg"])

    def test_a_dry_run_sends_nothing(self):
        folder = self.root / "kits" / "k"
        folder.mkdir(parents=True)
        (folder / "a.txt").write_bytes(b"a")
        fake = FakeS3()
        result = self.run_with(fake, r2.cmd_push_dir, folder="kits/k", prefix=None, dry_run=True)
        self.assertEqual((result["uploaded"], fake.sent), (1, []))


if __name__ == "__main__":
    unittest.main()
