import sqlite3
import struct
import tempfile
import unittest
import wave
import zipfile
from pathlib import Path
from unittest.mock import patch

from app.backend.backup import BackupError
from app.backend.meetings import MeetingBusy, MeetingError, Meetings, utc_now
from app.backend.minutes import ITEMS
from app.backend.transcription import Cancelled, MediaError, transcribe_audio


class MeetingsTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        self.source = self.root / "synthetic.wav"
        self.source.write_bytes(b"synthetic")
        self.store = Meetings(self.root / "private")

    def test_source_is_preserved_and_copied(self):
        meeting_id = self.store.import_media(self.source, " Reunión ")
        reopened = Meetings(self.root / "private")
        meeting = reopened.get(meeting_id)
        self.assertEqual(meeting["title"], "Reunión")
        self.assertEqual(self.source.read_bytes(), b"synthetic")
        self.assertEqual((reopened.media / meeting["media_name"]).read_bytes(), b"synthetic")

    def test_last_valid_transcript_survives_failed_retry(self):
        meeting_id = self.store.import_media(self.source, "Prueba")
        segment = {"id": 1, "start_ms": 0, "end_ms": 400, "text": "Hola"}
        with patch("app.backend.meetings.decode_audio"), patch(
            "app.backend.meetings.transcribe_audio", return_value=("es", [segment])
        ):
            revision = self.store.transcribe(meeting_id, Path("ffmpeg"), self.root, "es")
        with patch("app.backend.meetings.decode_audio", side_effect=MediaError("Audio inválido")):
            with self.assertRaises(MediaError):
                self.store.transcribe(meeting_id, Path("ffmpeg"), self.root, "es")
        self.assertEqual(self.store.transcript(meeting_id), revision)
        self.assertEqual(self.store.list()[0]["status"], "failed")

    def test_second_writer_is_rejected(self):
        with self.store.writer():
            with self.assertRaises(MeetingBusy):
                with self.store.writer():
                    self.fail("Se abrió un segundo escritor.")

    def test_restart_recovers_running_attempt(self):
        meeting = self.store.import_media(self.source, "Prueba")
        db = sqlite3.connect(self.store.db_path)
        try:
            with db:
                db.execute(
                    "INSERT INTO attempts VALUES ('test', ?, 'running', ?, NULL)",
                    (meeting, utc_now()),
                )
        finally:
            db.close()
        self.assertEqual(Meetings(self.store.root).list()[0]["status"], "interrupted")

    def test_rejects_data_inside_repo(self):
        with self.assertRaises(MeetingError):
            Meetings(Path(__file__).resolve().parent / "prohibited")

    def test_edit_invalidates_draft_and_exports_need_approval(self):
        meeting_id = self.store.import_media(self.source, "Reunión de análisis")
        segment = {"id": 1, "start_ms": 0, "end_ms": 1000, "text": "Alba enviará un informe."}
        with patch("app.backend.meetings.decode_audio"), patch(
            "app.backend.meetings.transcribe_audio", return_value=("es", [segment])
        ):
            revision = self.store.transcribe(meeting_id, Path("ffmpeg"), self.root, "es")
        content = {"resumen": "Análisis técnico", **{key: [] for key in ITEMS}}
        content["tareas"] = [{
            "texto": "Enviar un informe", "responsable": "Alba", "fecha": None,
            "evidencia": [{"segmento": 1, "cita": "Alba enviará un informe."}],
        }]
        with patch("app.backend.meetings.draft", return_value=content):
            initial = self.store.generate_minute(meeting_id)
            with self.assertRaises(MeetingError):
                self.store.export_minute(meeting_id, initial["id"], "txt")
            changed = self.store.revise_transcript(meeting_id, revision["id"], {"1": segment["text"] + " Confirmado."})
            self.assertNotEqual(changed["id"], revision["id"])
            self.assertEqual(self.store.minute(meeting_id)["status"], "obsolete")
            with self.assertRaises(MeetingError):
                self.store.approve_minute(meeting_id, initial["id"], content)
            current = self.store.generate_minute(meeting_id)
        approved = self.store.approve_minute(meeting_id, current["id"], content)
        archived = self.store.minute_revision(meeting_id, initial["id"])
        self.assertEqual(archived["transcript_id"], revision["id"])
        self.assertEqual(archived["content"]["tareas"][0]["evidencia"][0]["cita"], segment["text"])
        self.assertEqual(self.store.minute_history_index(meeting_id)[0]["id"], approved["id"])
        self.assertEqual(self.store.transcript_revision(meeting_id, revision["id"])["segments"], [segment])
        text = self.store.export_minute(meeting_id, approved["id"], "txt")
        word = self.store.export_minute(meeting_id, approved["id"], "docx")
        pdf = self.store.export_minute(meeting_id, approved["id"], "pdf")
        self.assertIn("Análisis técnico", text.read_text(encoding="utf-8"))
        with zipfile.ZipFile(word) as archive:
            self.assertIn("Análisis técnico", archive.read("word/document.xml").decode("utf-8"))
        self.assertTrue(pdf.read_bytes().startswith(b"%PDF-"))
        with self.assertRaises(MeetingError):
            self.store.export_minute(meeting_id, approved["id"], "pdf")

    def test_cooperative_cancellation_keeps_original(self):
        meeting = self.store.import_media(self.source, "Prueba de cancelación")

        def cancel_during_decode(_ffmpeg, _media, _target, check):
            self.assertTrue(self.store.request_cancel(meeting))
            check()

        with patch("app.backend.meetings.decode_audio", side_effect=cancel_during_decode):
            with self.assertRaises(Cancelled):
                self.store.transcribe(meeting, Path("ffmpeg"), self.root, "es")
        self.assertEqual(self.store.list()[0]["status"], "cancelled")
        self.assertFalse(self.store.request_cancel(meeting))
        with self.assertRaises(MeetingError):
            self.store.transcript(meeting)

    def test_backup_restores_separately_and_rejects_unsafe_paths(self):
        meeting = self.store.import_media(self.source, "Respaldo")
        person = self.store.add_participant(meeting, {"name": "Alba", "email": "alba@example.test"})
        archive = self.store.backup()
        restored = Meetings(self.store.restore(archive))
        self.assertEqual(restored.participants(meeting), [person])
        media = restored.get(meeting)["media_name"]
        self.assertEqual((restored.media / media).read_bytes(), self.source.read_bytes())
        self.assertNotEqual(restored.root, self.store.root)
        invalid = self.root / "invalid.zip"
        with zipfile.ZipFile(invalid, "w") as file:
            file.writestr("meetings.sqlite", b"not a database")
            file.writestr("../outside.txt", "synthetic")
        with self.assertRaises(BackupError):
            self.store.restore(invalid)
        self.assertFalse((self.root / "outside.txt").exists())

    def test_unsafe_acl_and_unc_are_rejected(self):
        insecure = self.root / "insecure"
        insecure.mkdir()
        with self.assertRaises(MeetingError):
            Meetings(insecure)
        with self.assertRaises(MeetingError):
            self.store.import_media(Path(r"\\invalid.example\share\sample.wav"), "Red")

    def test_deletion_retry_preserves_other_meetings_and_source(self):
        first = self.store.import_media(self.source, "Borrar esta")
        survivor = self.store.import_media(self.source, "Conservar esta")
        deleted_media = self.store.media / self.store.get(first)["media_name"]
        original_unlink = Path.unlink

        def file_in_use(path, *args, **kwargs):
            if path == deleted_media:
                raise PermissionError("in use")
            return original_unlink(path, *args, **kwargs)

        with patch.object(Path, "unlink", file_in_use):
            with self.assertRaises(MeetingError):
                self.store.delete_meeting(first)
        self.assertEqual(self.store.pending_deletions()[0]["id"], first)
        self.assertEqual([item["id"] for item in self.store.list()], [survivor])
        self.store.delete_meeting(first)
        self.assertFalse(deleted_media.exists())
        self.assertTrue(self.source.exists())
        self.assertEqual(self.store.pending_deletions(), [])

    def test_translation_is_tied_to_revision_and_removed_with_meeting(self):
        meeting = self.store.import_media(self.source, "Traducción")
        segment = {"id": 1, "start_ms": 0, "end_ms": 500, "text": "Hola."}
        with patch("app.backend.meetings.decode_audio"), patch(
            "app.backend.meetings.transcribe_audio", return_value=("es", [segment])
        ):
            original = self.store.transcribe(meeting, Path("ffmpeg"), self.root, "es")
        with patch("app.backend.meetings.translate", return_value=[{**segment, "text": "Hello."}]):
            saved = self.store.translate_transcript(meeting, "en")
        self.assertEqual(saved["transcript_id"], original["id"])
        self.assertEqual(self.store.translation(meeting, "en")["segments"][0]["text"], "Hello.")
        self.store.revise_transcript(meeting, original["id"], {"1": "Hola a todos."})
        self.assertIsNone(self.store.translation(meeting, "en"))
        self.store.delete_meeting(meeting)
        connection = sqlite3.connect(self.store.db_path)
        try:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM translations").fetchone()[0], 0)
        finally:
            connection.close()

    def test_whisper_receives_pcm_samples_without_pyav(self):
        with wave.open(str(self.source), "wb") as audio:
            audio.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
            audio.writeframes(struct.pack("<hhh", -32768, 0, 16384))
        with patch("faster_whisper.WhisperModel") as factory:
            factory.return_value.transcribe.return_value = ([], type("Info", (), {"language": "es"})())
            self.assertEqual(transcribe_audio(self.source, self.root, "es"), ("es", []))
            samples = factory.return_value.transcribe.call_args.args[0]
            self.assertEqual(samples.tolist(), [-1.0, 0.0, 0.5])
            self.assertTrue(factory.call_args.kwargs["local_files_only"])


if __name__ == "__main__":
    unittest.main()
