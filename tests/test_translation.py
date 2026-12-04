import unittest
from unittest.mock import patch

from app.backend.minutes import MinuteError
from app.backend.translation import translate


class TranslationTests(unittest.TestCase):
    def setUp(self):
        self.original = {"language": "es", "segments": [
            {"id": 4, "start_ms": 300, "end_ms": 1500, "text": "Alba enviará el informe."},
            {"id": 7, "start_ms": 2000, "end_ms": 3200, "text": "El viernes."},
        ]}

    def test_preserves_original_and_segment_timing(self):
        response = {"segments": [
            {"id": 4, "translation": "Alba will send the report."},
            {"id": 7, "translation": "On Friday."},
        ]}
        with patch("app.backend.translation.local_chat", return_value=response):
            translated = translate(self.original, "en")
        self.assertEqual(translated[0], {"id": 4, "start_ms": 300, "end_ms": 1500,
                                         "text": "Alba will send the report."})
        self.assertEqual(self.original["segments"][0]["text"], "Alba enviará el informe.")

    def test_rejects_reordered_or_missing_ids(self):
        response = {"segments": [{"id": 7, "translation": "Friday."}] * 2}
        with patch("app.backend.translation.local_chat", return_value=response):
            with self.assertRaises(MinuteError):
                translate(self.original, "en")
