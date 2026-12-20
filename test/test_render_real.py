"""使用真实 FFmpeg 和合成媒体，验证编码后音画、循环背景与透明通道。"""
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

import numpy as np
import soundfile as sf
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from core.ffmpeg import ffmpeg, NO_WINDOW
from exports import subtitles
from exports.render import Cancelled, FrameRange, RenderSpec


def run(*args):
    return subprocess.check_output([ffmpeg(), "-v", "error", "-nostdin", "-y", *map(str, args)], **NO_WINDOW)


def frames(path):
    raw = run("-i", path, "-map", "0:v:0", "-f", "rawvideo", "-pix_fmt", "rgb24", "-")
    return np.frombuffer(raw, np.uint8).reshape(-1,180,320,3)


class RenderReal(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.ass = self.root/"score.ass"
        data = dict(duration=1., intro_seconds=.2, beat_seconds=.5,
                    notes=[dict(start=.08,end=.85,phrase=1,pitch=60,label="1")])
        self.ass.write_text(subtitles.make_ass(data,2.4,160),encoding="utf8")
        self.audio = self.root/"声轨.wav"
        t = np.arange(48000)/48000
        sf.write(self.audio,np.column_stack([.3*np.sin(2*np.pi*f*t) for f in (440,660)]),48000)
        self.options = dict(size="320x180",fps=25)
        self.out = self.root/"测试.mp4"

    def test_composition_order_and_absolute_time(self):
        from exports.render import Overlay
        movie, badge = self.root/"循环.mp4", self.root/"角标.png"
        run("-f","lavfi","-i","testsrc2=size=160x90:rate=25:duration=0.4",movie)
        Image.new("RGBA",(32,32),"red").save(badge)
        opts = dict(self.options, overlays=(Overlay(movie,video=True), Overlay(badge,8,8)))
        subtitles.video(self.ass,self.audio,self.out,1.,intro=.2,**opts)
        full = frames(self.out)
        self.assertGreater(full[21,16,16,0],230)
        self.assertLess(full[21,16,16,1],25)
        still = self.root/"frame.png"
        subtitles.preview(self.ass,still,.85,**opts)
        with Image.open(still) as image:
            self.assertLess(abs(np.asarray(image,dtype=float)-full[21]).mean(),5)
        subtitles.video(self.ass,self.audio,self.out,1.,intro=.2,clip=(.85,5),**opts)
        self.assertLess(abs(frames(self.out).astype(float)-full[21:]).mean(),5)
        self.assertTrue(run("-i",self.out,"-vn","-f","f32le","-"))

    def test_loop_still_and_segment_match_full(self):
        bg = self.root/"loop.mp4"
        run("-f","lavfi","-i","testsrc2=size=320x180:rate=20:duration=0.4",bg)
        options = dict(self.options,background_video=bg)
        subtitles.video(self.ass,self.audio,self.out,1.,intro=.2,**options)
        full = frames(self.out)
        self.assertEqual(len(full),30)
        audio = np.frombuffer(run("-i",self.out,"-vn","-f","f32le","-"),np.float32).reshape(-1,2)
        self.assertLess(abs(len(audio)-57600),1025)
        self.assertLess(abs(audio[:9000]).max(),.01)
        self.assertTrue((audio[9800:15000].std(axis=0)>.1).all())
        still = self.root/"跨循环.png"
        subtitles.preview(self.ass,still,.85,**options)
        with Image.open(still) as im:
            self.assertLess(np.abs(np.asarray(im,dtype=float)-full[21]).mean(),5)
        clip = self.root/"样片.mp4"
        subtitles.video(self.ass,self.audio,clip,1.,intro=.2,clip=(.85,5),**options)
        part = frames(clip)
        self.assertEqual(len(part),9)
        self.assertLess(abs(part.astype(float)-full[21:]).mean(),5)
        sound = np.frombuffer(run("-i",clip,"-vn","-f","f32le","-"),np.float32).reshape(-1,2)
        self.assertGreater(np.corrcoef(sound[500:12000,0],audio[40820:52320,0])[0,1],.98)

    def test_absolute_subtitle_event_survives_cut(self):
        # 只在成片 0.80–1.00 s 显示白块。若先将样片时间归零，首帧就会丢失它。
        with self.ass.open("a",encoding="utf8") as file:
            file.write(r"Dialogue: 5,0:00:00.80,0:00:01.00,Notes,,0,0,0,,"
                       r"{\an7\pos(0,0)\bord0\shad0\c&HFFFFFF&\p1}m 0 0 l 300 0 300 300 0 300" + "\n")
        subtitles.video(self.ass,self.audio,self.out,1.,intro=.2,clip=(.84,.32),**self.options)
        part = frames(self.out)
        self.assertGreater(part[0,20,20].min(),230)
        self.assertLess(part[-1,20,20].max(),100)
        still = self.root/"frame.png"
        subtitles.preview(self.ass,still,.84,**self.options)
        with Image.open(still) as im:
            self.assertGreater(min(im.getpixel((20,20))),230)

    def test_transparent_sequence_and_cancel(self):
        dest = self.root/"png"
        subtitles.video(self.ass,None,dest,1.,png=True,intro=.2,**self.options)
        files = sorted(dest.glob("*.png"))
        self.assertEqual(len(files),30)
        with Image.open(files[14]) as im:
            self.assertEqual(im.mode,"RGBA")
            lo,hi = im.getchannel("A").getextrema()
            self.assertEqual(lo,0)
            self.assertGreater(hi,180)
        self.out.write_bytes(b"prior")
        event = threading.Event()
        event.set()
        with self.assertRaises(Cancelled):
            subtitles.video(self.ass,self.audio,self.out,1.,clip=(0,5),cancel=event,**self.options)
        self.assertEqual(self.out.read_bytes(),b"prior")

    def test_studio_audio_sources_and_range(self):
        import io
        import json
        from unittest.mock import Mock
        from web import video_preview
        doc = self.root/"notes.json"
        doc.write_text(json.dumps(dict(duration=1.,intro_seconds=.25,backing=self.audio.name,
                                       notes=[dict(phrase=1,start=.3,end=.7,label="1")])),encoding="utf8")
        (self.root/"recordings").mkdir()
        (self.root/"recordings"/"整曲混音.wav").write_bytes(self.audio.read_bytes())
        data = video_preview.describe(doc,dict(folder=str(self.root),record=str(self.audio)))
        self.assertEqual(set(data["tracks"]),{"backing","record","mix"})
        self.assertAlmostEqual(data["phrases"][0]["start"],.55)
        self.assertEqual(data["samples"],60000)
        for value,code,expected in [("bytes=2-5",206,b"2345"),("bytes=-3",206,b"789"),
                                    ("bytes=15-",416,b""),(None,200,b"0123456789")]:
            handler = Mock(headers={"Range":value},wfile=io.BytesIO())
            video_preview.serve_clip(handler,io.BytesIO(b"0123456789"))
            handler.send_response.assert_called_once_with(code)
            self.assertEqual(handler.wfile.getvalue(),expected)

    def test_image_and_intro(self):
        pic = self.root/"cover.png"
        Image.new("RGB",(256,256),"navy").save(pic)
        subtitles.video(self.ass,self.audio,self.out,1.,intro=.2,clip=(.08,.4),
                        background=pic,fit="blur",cancel=threading.Event(),**self.options)
        self.assertEqual(len(frames(self.out)),10)
        raw = np.frombuffer(run("-i",self.out,"-vn","-f","f32le","-"),np.float32).reshape(-1,2)
        self.assertLess(abs(raw[:5200]).max(),.01)
        self.assertGreater(raw[6100:].std(),.1)
        with self.assertRaises(ValueError):
            FrameRange.select(RenderSpec.from_args(duration=1.),1.,5)
