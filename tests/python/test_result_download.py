"""A cloud GPU result that fails to download is a failure, and the paid result stays in R2."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))

import cloud_gpu  # noqa: E402
import file_transfer  # noqa: E402
import ltx2  # noqa: E402

RESULT = {"output_url": "https://r2.invalid/ltx2/results/x.mp4", "r2_key": "ltx2/results/x.mp4"}


class FailedDownloadTest(unittest.TestCase):
    def test_ltx2_returns_none_and_keeps_the_r2_object(self):
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(cloud_gpu, "call_cloud_endpoint", return_value=(RESULT, 1.0)), \
                mock.patch.object(ltx2, "download_from_url", return_value=False), \
                mock.patch.object(ltx2, "get_r2_payload_config", return_value=None), \
                mock.patch.object(ltx2, "delete_from_r2") as delete:
            out = ltx2.generate_video(prompt="x", output_path=str(Path(tmp) / "clip.mp4"), open_result=False)
        self.assertIsNone(out)
        delete.assert_not_called()

    def test_ltx2_deletes_the_r2_object_after_a_good_download(self):
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(cloud_gpu, "call_cloud_endpoint", return_value=(RESULT, 1.0)), \
                mock.patch.object(ltx2, "download_from_url", return_value=True), \
                mock.patch.object(ltx2, "get_r2_payload_config", return_value=None), \
                mock.patch.object(ltx2, "delete_from_r2") as delete:
            out = ltx2.generate_video(prompt="x", output_path=str(Path(tmp) / "clip.mp4"), open_result=False)
        self.assertTrue(out.endswith("clip.mp4"))
        delete.assert_called_once_with("ltx2/results/x.mp4")


class DownloadFolderTest(unittest.TestCase):
    def test_download_creates_a_missing_output_folder(self):
        class Resp:
            def raise_for_status(self):
                pass

            def iter_content(self, chunk_size):
                yield b"data"

        with tempfile.TemporaryDirectory() as tmp, mock.patch("requests.get", return_value=Resp()):
            target = Path(tmp) / "new" / "folder" / "a.bin"
            self.assertTrue(file_transfer.download_from_url("https://x.invalid/a", str(target), verbose=False))
            self.assertEqual(target.read_bytes(), b"data")


if __name__ == "__main__":
    unittest.main()
