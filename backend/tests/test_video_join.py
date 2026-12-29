import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from backend.app.video_join import join_videos, _probe


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg required")
class JoinVideosTest(unittest.TestCase):
    def test_mixed_audio_and_aspect_ratios(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            a, b, result = (root / n for n in ("a.mp4", "b.mp4", "joined.mp4"))
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                            "color=red:s=180x320:d=1:r=24", "-c:v", "libx264",
                            "-threads", "1", str(a)], check=True)
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                            "color=blue:s=320x180:d=1:r=24", "-f", "lavfi", "-i",
                            "sine=frequency=440:duration=1", "-c:v", "libx264",
                            "-c:a", "aac", "-threads", "1", "-shortest", str(b)], check=True)
            duration = join_videos([a, b], result)
            video, _, has_audio = _probe(result)
            self.assertAlmostEqual(duration, 2, delta=0.15)
            self.assertEqual((video["width"], video["height"]), (720, 1280))
            self.assertTrue(has_audio)
            with self.assertRaises(ValueError):
                join_videos([a], result)
