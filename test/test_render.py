import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from core.timeline import Timeline
from exports import render


class RenderSpecTests(unittest.TestCase):
    def test_frames_and_audio_length_share_timeline(self):
        spec = render.RenderSpec.from_args("1280x720", 25, 2.0, .4, "cover")
        clock = Timeline(fps=25, intro=.4)
        self.assertEqual((spec.width, spec.height, spec.fps), (1280, 720, 25))
        self.assertEqual(spec.frames, clock.frames(2.0))
        self.assertEqual(spec.audio_length, clock.origin + clock.sample(2.0))

    def test_invalid_size(self):
        with self.assertRaises(ValueError):
            render.RenderSpec.from_args("0x720", 30, 1.0)


class LayerTests(unittest.TestCase):
    def spec(self, fit="cover", intro=.4):
        return render.RenderSpec.from_args("640x360", 10, 1.5, intro, fit)

    def test_background_layers(self):
        spec = self.spec()
        colour = render.background_layer(spec)
        self.assertEqual(colour.name, "colour")
        self.assertIn("color=c=0x192631:s=640x360:r=10", colour.inputs[-1])
        video = render.background_layer(spec, background_video="clip.mp4")
        self.assertEqual(video.name, "background-video")
        self.assertIn("-stream_loop", video.inputs)
        self.assertIn("format=yuv420p", video.filter)
        image = render.background_layer(spec, background="cover.png")
        self.assertEqual(image.name, "background-image")
        self.assertIn("-framerate", image.inputs)
        self.assertIn("force_original_aspect_ratio=increase", image.filter)

    def test_score_is_last_filter(self):
        spec = self.spec("blur")
        layer = render.background_layer(spec, background="cover.png")
        chain = render.video_filter(layer, spec)
        self.assertTrue(chain.endswith(render.ASS_FILTER))
        self.assertTrue(chain.startswith("setpts=PTS-STARTPTS,fps=10,"))
        self.assertIn("gblur", chain)

    def test_audio_delay_only_when_intro(self):
        # 本机配置的老版 FFmpeg 的 adelay 不接受 0 延迟：片头为零时不能出现 adelay。
        self.assertIn("adelay=19200S|19200S,", render.audio_filter(self.spec(intro=.4)))
        plain = render.audio_filter(self.spec(intro=0))
        self.assertNotIn("adelay", plain)
        self.assertIn("atrim=end_sample=72000", plain)

    def test_preview_and_video_share_fit_chain(self):
        spec = self.spec("contain")
        still = render.still_layer(spec, 1.0, background="cover.png")
        moving = render.background_layer(spec, background="cover.png")
        self.assertIn(still.filter, moving.filter)
        still_cmd = render.still_command("work", spec, time=1.0, background="cover.png")
        self.assertIn(still.filter, still_cmd[still_cmd.index("-vf") + 1])
        self.assertEqual(still_cmd[-3:], ["-frames:v", "1", "preview.png"])

    def test_commands_use_timeline_frames(self):
        spec = self.spec()
        cmd = render.opaque_command("work", spec, background="cover.png")
        self.assertEqual(cmd[cmd.index("-t") + 1], f"{spec.frames / spec.fps:.9f}")
        alpha = render.score_channel_command("work", spec, png=True)
        self.assertEqual(alpha[alpha.index("-frames:v") + 1], str(spec.frames))
        self.assertTrue(alpha[-1].endswith("score_alpha_%05d.png"))


if __name__ == "__main__":
    unittest.main()
