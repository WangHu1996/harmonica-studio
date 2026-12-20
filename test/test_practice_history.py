import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

import numpy as np
import soundfile as sf

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from web import practice_history as history


class HistoryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.doc = Path(temp.name)/"notes.json"
        self.item = dict(first=1, last=2, complete=True, end=.5, points=88, targets=[dict(start=0,end=.5)],
                         session=dict(input="microphone", revision="a", speed=.73, version=1, events=[]))
        self.pcm = np.full(8000, .15, dtype="<f4")
        self.host = Mock()

    def call(self, action, raw=b"", **args):
        return history.request(self.doc,self.host,"a",2.,dict(action=action,**args),raw)

    def test_browser_blob_restart_and_delete(self):
        self.assertEqual(self.call("list"), [])
        meta = json.dumps(dict(action="save",item=self.item,rate=8000)).encode()
        req, raw = history.unpack(meta+self.pcm.tobytes(),str(len(meta)))
        info = history.request(self.doc,self.host,"a",2.,req,raw)
        self.host = Mock()
        self.assertEqual(self.call("list"),[info])
        self.assertEqual(info["percent"],73)
        self.assertEqual(self.call("load",id=info["id"]),self.item)
        data, rate = sf.read(io.BytesIO(self.call("audio",id=info["id"])))
        self.assertEqual(rate,8000)
        np.testing.assert_allclose(data,self.pcm,atol=4e-5)
        self.call("delete",id=info["id"])
        self.assertEqual(self.call("list"),[])
        with self.assertRaises(ValueError):
            self.call("audio",id=info["id"])

    def test_native_and_keyboard_are_independent(self):
        self.host.practice_audio.return_value=dict(samples=self.pcm,speed=.73,rate=8000)
        mic=self.call("save",temporary="x",item=self.item)
        self.item["session"]["input"]="keyboard"
        self.item["points"]=900000
        key=self.call("save",item=self.item)
        self.assertEqual(self.call("list"),[key,mic])
        with self.assertRaises(ValueError):
            self.call("audio",id=key["id"])
        self.assertTrue(self.call("audio",id=mic["id"]).startswith(b"RIFF"))
        self.item["session"]["revision"]="changed"
        with self.assertRaises(ValueError):
            self.call("save",item=self.item)
        self.assertEqual(self.call("list"),[key,mic])

    def test_database_lives_in_project_folder_and_keeps_notes_untouched(self):
        self.host.practice_audio.return_value = dict(samples=self.pcm, speed=.73, rate=8000)
        self.assertFalse((self.doc.parent / "practice-history.sqlite3").exists())
        self.call("save", item=self.item, temporary="x")
        self.assertTrue((self.doc.parent / "practice-history.sqlite3").is_file())
        self.assertFalse(self.doc.exists())   # history is independent of notes.json
        self.item["complete"] = False
        info = self.call("save", item=self.item, temporary="x")
        self.assertIs(info["complete"], False)

    def test_invalid_summary_is_rejected_and_not_stored(self):
        bad = dict(self.item)
        bad["points"] = 101                     # microphone scores are 0..100
        with self.assertRaises(ValueError):
            self.call("save", item=bad, temporary="x")
        bad = dict(self.item, session={**self.item["session"], "version": 2})
        with self.assertRaises(ValueError):
            self.call("save", item=bad, temporary="x")
        self.assertEqual(self.call("list"), [])

