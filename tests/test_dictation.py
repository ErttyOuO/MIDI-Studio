from unittest import TestCase
from unittest.mock import patch

from app import APP, DICTATION_LOCK
from dictation import InvalidRecording, MAX_RECORDING_BYTES


class DictationTests(TestCase):
    def setUp(self):
        self.client = APP.test_client()
        self.headers = {"X-MIDI-Studio": "1"}

    def record(self, data=b"voice", mime="audio/webm"):
        return self.client.post("/prompt-dictation", headers=self.headers, data=data, content_type=mime)

    def test_accepts_browser_recordings_and_returns_only_text(self):
        for mime in ("audio/webm;codecs=opus", "audio/ogg;codecs=opus"):
            with self.subTest(mime=mime), patch("dictation.transcribe", return_value="鋼琴音尾太短") as transcribe:
                self.assertEqual(self.record(mime=mime).json, {"text": "鋼琴音尾太短"})
                transcribe.assert_called_once_with(b"voice")

    def test_requests_are_bounded_and_require_local_header(self):
        with patch("dictation.transcribe") as transcribe:
            self.assertEqual(self.client.post("/prompt-dictation").status_code, 403)
            self.assertEqual(self.record(mime="application/json").status_code, 415)
            self.assertEqual(self.record(data=b"").status_code, 400)
            self.assertEqual(self.record(data=b"x" * (MAX_RECORDING_BYTES + 1)).status_code, 413)
            with DICTATION_LOCK:
                self.assertEqual(self.record().status_code, 409)
            transcribe.assert_not_called()

    def test_no_speech_or_invalid_audio_keeps_the_form_retryable(self):
        with patch("dictation.transcribe", side_effect=[InvalidRecording("請再錄一次。"), "", "再試成功"]):
            self.assertEqual(self.record().status_code, 422)
            self.assertEqual(self.record().status_code, 422)
            self.assertEqual(self.record().json, {"text": "再試成功"})
