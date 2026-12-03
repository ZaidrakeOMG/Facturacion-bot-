import json
import tempfile
import unittest
from pathlib import Path
from MONITOR_ARY_WEB import cargar_reunion

class TestMeeting(unittest.TestCase):
    def test_local_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/"data"
            p.mkdir()
            self.assertEqual(cargar_reunion(tmp), {"configurada":False})
            f=p/"monitor_reunion.json"
            f.write_text(json.dumps({"url":"https://meet.google.com/abc-defg-hij","phone":"+52 55 0000 0000","pin":"123#","more":"https://tel.meet/abc-defg-hij?hs=5"}))
            self.assertTrue(cargar_reunion(tmp)["configurada"])
            self.assertEqual(cargar_reunion(tmp)["pin"], "123#")
            f.write_text(json.dumps({"url":"https://evil.example/abc-defg-hij"}))
            self.assertFalse(cargar_reunion(tmp)["configurada"])
            f.write_text("not json")
            self.assertFalse(cargar_reunion(tmp)["configurada"])
