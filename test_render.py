"""Integration checks. Everything is generated under a fresh temporary directory."""

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
import wave
import zipfile

from PIL import Image, ImageSequence

SCRIPT = (
    Path(__file__).resolve().parents[1] / "skills/storybook-animation/scripts/render.py"
)


class RenderTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "测试 film"
        self.root.mkdir()
        self.out = self.root / "result"
        self.file = self.root / "film.json"
        self.shot = dict(sheet="stills.png", grid=[2, 1], ticks=[3, 5], fade=2)
        self.data = dict(fps=25, shots=[self.shot])
        im = Image.new("RGB", (160, 45), "#e0c080")
        im.paste((0, 100, 200), (80, 0, 160, 45))
        im.save(self.root / "stills.png")

    def render(self, *flags, fail=False, raw=None):
        self.file.write_text(
            json.dumps(self.data) if raw is None else raw, encoding="utf8"
        )
        out = subprocess.run(
            [
                sys.executable,
                "-I",
                "-X",
                "utf8",
                str(SCRIPT),
                str(self.file),
                str(self.out),
                *flags,
            ],
            cwd=self.root,
            capture_output=True,
            encoding="utf8",
            timeout=30,
        )
        if fail:
            self.assertNotEqual(out.returncode, 0)
            self.assertIn("Render failed:", out.stderr)
            self.assertNotIn("Traceback", out.stderr)
        else:
            self.assertEqual(out.returncode, 0, out.stderr)
            return json.loads((self.out / "timing.json").read_text())

    def test_timing_palette_canvas_and_zip(self):
        info = self.render("--gif-only", "--canvas", "--zip")
        self.assertEqual(info["frames"], 8)
        self.assertEqual(
            info["shots"][0]["plan"],
            [[0, 0, 0, 1], [0, 1, 0.34, 1], [0, 1, 0.67, 1], [1, 1, 0, 5]],
        )
        with Image.open(self.out / "S001.gif") as im:
            self.assertEqual(
                [x.info["duration"] for x in ImageSequence.Iterator(im)],
                [40, 40, 40, 200],
            )
        with zipfile.ZipFile(self.out / "S001.zip") as z:
            self.assertEqual(sorted(z.namelist()), ["0000.png", "0001.png"])
        with zipfile.ZipFile(self.out / "canvas.zip") as z:
            pack = json.loads(z.read("projects.json"))["projects"][0]
            self.assertEqual(len(pack["project"]["nodes"]), 2)
            for f in pack["files"]:
                data = z.read(f["path"])
                self.assertTrue(
                    f["storageKey"].endswith(hashlib.sha256(data).hexdigest()[:28])
                )
            self.assertNotIn(str(self.root).encode(), z.read("projects.json"))
        self.assertFalse((self.out / "film.mp4").exists())

    def test_still_and_duplicate_poses(self):
        self.data["shots"] = [
            dict(frames=["stills.png"]),
            dict(frames=["stills.png"] * 2),
        ]
        info = self.render("--gif-only", "--canvas")
        self.assertEqual(info["frames"], 15)
        with zipfile.ZipFile(self.out / "canvas.zip") as z:
            p = json.loads(z.read("projects.json"))["projects"][0]
            self.assertEqual((len(p["files"]), len(p["project"]["nodes"])), (1, 3))

    def test_direct_cut_and_order(self):
        self.shot.update(fade=0, order=[1, 0])
        info = self.render("--gif-only")
        self.assertEqual(info["shots"][0]["plan"], [[0, 0, 0, 3], [1, 1, 0, 5]])
        with Image.open(self.out / "S001/0000.png") as first:
            self.assertEqual(first.getpixel((0, 0)), (0, 100, 200))

    def test_bad_paths(self):
        outside = self.root.parent / "outside.png"
        shutil.copy(self.root / "stills.png", outside)
        for asset in [
            "../outside.png",
            r"..\outside.png",
            str(outside),
            "/outside.png",
            "https://invalid.example/file.png",
            r"\\invalid.example\share\a.png",
            "stills.png:stream",
            "CON.png",
            "invalid.txt",
        ]:
            with self.subTest(asset=asset):
                self.shot["sheet"] = asset
                self.render("--gif-only", fail=True)
                self.assertFalse(self.out.exists())

    def test_link_escape(self):
        real = self.root.parent / "outside"
        real.mkdir()
        shutil.copy(self.root / "stills.png", real)
        link = self.root / "via"
        try:
            link.symlink_to(real, target_is_directory=True)
        except OSError:
            if os.name != "nt":
                self.skipTest("No symlink permission")
            import _winapi

            _winapi.CreateJunction(str(real), str(link))
        self.shot["sheet"] = "via/stills.png"
        self.render("--gif-only", fail=True)
        self.assertFalse(self.out.exists())

    def test_malformed_or_excessive(self):
        for patch in [
            dict(ticks=10**10),
            dict(grid=[90000000, 3]),
            dict(order=[4]),
            dict(fade=3),
            dict(wrap="no"),
            dict(inset=[40, 0]),
            dict(frames=["stills.png"]),
        ]:
            self.data["shots"] = [{**self.shot, **patch}]
            self.render("--gif-only", fail=True)
        self.render("--gif-only", fail=True, raw='{"fps":25,"fps":10,"shots":[]}')
        self.data.update(shots=[self.shot], size=[160000, 90000])
        self.render("--gif-only", fail=True)
        self.assertFalse(self.out.exists())

    def test_refuse_overwrite(self):
        self.out.mkdir()
        (self.out / "film.mp4").write_bytes(b"keep")
        self.render("--gif-only", fail=True)
        self.assertEqual((self.out / "film.mp4").read_bytes(), b"keep")

    def test_audio_and_options(self):
        (self.root / "bad.wav").write_bytes(b"not a wave")
        for fields in [
            dict(audio="bad.wav"),
            dict(audio="../bad.wav"),
            dict(audio_start=-1),
            dict(ffmpeg="local"),
            dict(audio_start=float("nan")),
        ]:
            self.data = dict(shots=[self.shot], **fields)
            self.render("--gif-only", fail=True)
            self.assertFalse(self.out.exists())

    def test_rollback(self):
        self.data["shots"].append(dict(frames=["unknown.png"]))
        self.render("--gif-only", fail=True)
        self.assertFalse(self.out.exists())
        self.assertFalse(list(self.root.glob("story-*")))

    def test_transparent_input(self):
        Image.new("RGBA", (80, 45)).save(self.root / "stills.png")
        self.render("--gif-only", fail=True)
        self.assertFalse(self.out.exists())

    @unittest.skipUnless(
        os.environ.get("FFMPEG") or shutil.which("ffmpeg"), "No FFmpeg"
    )
    def test_mp4_with_audio(self):
        self.data.update(
            size=[320, 180], audio="track.wav", shots=[self.shot, self.shot]
        )
        with wave.open(str(self.root / "track.wav"), "wb") as w:
            w.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
            w.writeframes(bytes(3200))
        info = self.render()
        self.assertEqual(info["frames"], 16)
        self.assertTrue(info["audio"])
        self.assertGreater((self.out / "film.mp4").stat().st_size, 0)


if __name__ == "__main__":
    unittest.main()
