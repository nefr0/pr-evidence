"""Test recording conversion with synthetic fixtures, never application evidence."""

import argparse
import importlib.machinery
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.dont_write_bytecode = True
helper = importlib.machinery.SourceFileLoader(
    "pr_evidence_gif", str(Path(__file__).resolve().parents[1] / "bin/pr-evidence-gif")
).load_module()


class GifCommandTests(unittest.TestCase):
    def test_default_keeps_frames_timing_and_dimensions(self):
        command = helper.command("input.webm", "output.gif")
        self.assertNotIn("-r", command)
        self.assertNotIn("-ss", command)
        self.assertNotIn("-t", command)
        self.assertEqual(command[command.index("-fps_mode") + 1], "passthrough")
        filters = command[command.index("-filter_complex") + 1]
        self.assertNotIn("fps=", filters)
        self.assertNotIn("scale=", filters)
        self.assertIn("palettegen=", filters)
        self.assertIn("paletteuse=", filters)
        self.assertEqual(command[command.index("-loop") + 1], "0")
        self.assertIn("-n", command)

    def test_only_explicit_options_trim_or_resize(self):
        command = helper.command("input.webm", "output.gif", start=1.5, duration=2.0, width=640)
        self.assertEqual(command[command.index("-ss") + 1], "1.5")
        self.assertEqual(command[command.index("-t") + 1], "2.0")
        self.assertIn("scale=640:-1", command[command.index("-filter_complex") + 1])

    def test_invalid_numeric_arguments(self):
        for value in ("-1", "nan", "inf"):
            with self.subTest(value=value), self.assertRaises(argparse.ArgumentTypeError):
                helper.start_number(value)
        with self.assertRaises(argparse.ArgumentTypeError):
            helper.positive_number("0")
        with self.assertRaises(argparse.ArgumentTypeError):
            helper.positive_integer("0")


@unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg is required for synthetic conversion tests")
class GifConversionTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.source = self.root / "synthetic.webm"

    def make_video(self, fixture="testsrc2=size=96x64:rate=20:duration=0.5"):
        subprocess.run(
            [
                "ffmpeg",
                "-hide_banner",
                "-loglevel",
                "error",
                "-nostdin",
                "-n",
                "-f",
                "lavfi",
                "-i",
                fixture,
                "-c:v",
                "libvpx",
                str(self.source),
            ],
            check=True,
            capture_output=True,
        )

    def test_real_conversion_keeps_every_frame_and_loops(self):
        from PIL import Image

        self.make_video()
        target = self.root / "moving.gif"
        self.assertEqual(helper.convert(self.source, target), 10)
        with Image.open(target) as animation:
            self.assertEqual(animation.size, (96, 64))
            self.assertEqual(animation.info["loop"], 0)
            duration = 0
            for frame in range(animation.n_frames):
                animation.seek(frame)
                duration += animation.info["duration"]
            self.assertEqual(duration, 500)

    def test_existing_file_is_untouched(self):
        self.source.write_bytes(b"fixture")
        target = self.root / "existing.gif"
        target.write_bytes(b"preserve")
        with self.assertRaisesRegex(ValueError, "already exists"):
            helper.convert(self.source, target)
        self.assertEqual(target.read_bytes(), b"preserve")

    def test_explicit_trim_and_resize(self):
        from PIL import Image

        self.make_video()
        target = self.root / "trimmed.gif"
        self.assertEqual(helper.convert(self.source, target, start=0.1, duration=0.2, width=48), 4)
        with Image.open(target) as animation:
            self.assertEqual(animation.size, (48, 32))

    def test_single_frame_is_rejected_without_output(self):
        self.make_video("color=c=black:size=96x64:rate=1:duration=1")
        target = self.root / "still.gif"
        with self.assertRaisesRegex(ValueError, "still image"):
            helper.convert(self.source, target)
        self.assertFalse(target.exists())


if __name__ == "__main__":
    unittest.main()
