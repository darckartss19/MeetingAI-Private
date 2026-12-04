from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import tempfile
import uuid
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path

from .backup import archive_backup, restore_backup
from .exports import render, save_new
from .minutes import ITEMS, MODEL, draft, valid_entries
from .privacy import ensure_local_path, ensure_private_root
from .translation import LANGUAGES, translate
from .transcription import Cancelled, audio_clip, decode_audio, transcribe_audio

MAX_MEDIA_BYTES = 1024 * 1024 * 1024
FORMATS = {".wav", ".mp3", ".mp4"}
SOURCE_ROOT = Path(__file__).resolve().parents[2]


class MeetingError(ValueError):
    pass


class MeetingBusy(MeetingError):
    pass


def utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class Meetings:
    def __init__(self, data_root: Path):
        try:
            self.root = ensure_local_path(data_root)
        except OSError as error:
            raise MeetingError("Selecciona una carpeta de almacenamiento en un disco local.") from error
        if self.root.is_relative_to(SOURCE_ROOT):
            raise MeetingError("El almacenamiento privado debe estar fuera del repositorio.")
        try:
            ensure_private_root(self.root)
        except OSError as error:
            raise MeetingError("No se pudo verificar un almacén privado de Windows. Usa una carpeta nueva en NTFS.") from error
        self.media = self.root / "media"
        self.media.mkdir(exist_ok=True)
        self.db_path = self.root / "meetings.sqlite"
        if not all(path.resolve().is_relative_to(self.root) for path in (self.media, self.db_path)):
            raise MeetingError("Las rutas privadas deben permanecer en su carpeta configurada.")
        with closing(self.connect()) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS meetings (
                    id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    media_name TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS deletions (
                    meeting_id TEXT PRIMARY KEY REFERENCES meetings(id)
                );
                CREATE TABLE IF NOT EXISTS attempts (
                    id TEXT PRIMARY KEY,
                    meeting_id TEXT NOT NULL REFERENCES meetings(id),
                    status TEXT NOT NULL,
                    started_at TEXT NOT NULL,
                    finished_at TEXT
                );
                CREATE TABLE IF NOT EXISTS cancellations (
                    attempt_id TEXT PRIMARY KEY REFERENCES attempts(id)
                );
                CREATE TABLE IF NOT EXISTS transcripts (
                    id TEXT PRIMARY KEY REFERENCES attempts(id),
                    meeting_id TEXT NOT NULL REFERENCES meetings(id),
                    language TEXT NOT NULL,
                    segments TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS remote_transcripts (
                    provider_id TEXT PRIMARY KEY,
                    meeting_id TEXT NOT NULL REFERENCES meetings(id)
                );
                CREATE TABLE IF NOT EXISTS translations (
                    transcript_id TEXT NOT NULL REFERENCES transcripts(id),
                    language TEXT NOT NULL,
                    segments TEXT NOT NULL,
                    model TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY (transcript_id, language)
                );
                CREATE TABLE IF NOT EXISTS participants (
                    id TEXT PRIMARY KEY,
                    meeting_id TEXT NOT NULL REFERENCES meetings(id),
                    name TEXT NOT NULL,
                    role TEXT NOT NULL,
                    email TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS minutes (
                    id TEXT PRIMARY KEY,
                    meeting_id TEXT NOT NULL REFERENCES meetings(id),
                    transcript_id TEXT NOT NULL REFERENCES transcripts(id),
                    model TEXT NOT NULL,
                    content TEXT NOT NULL,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
            """)

    def connect(self):
        db = sqlite3.connect(self.db_path)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA secure_delete=ON")
        return db

    @contextmanager
    def writer(self):
        import msvcrt

        lock_path = self.root / "writer.lock"
        if not lock_path.resolve().is_relative_to(self.root):
            raise MeetingError("La ruta del bloqueo privado es inválida.")
        with lock_path.open("a+b") as lock:
            lock.seek(0)
            try:
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as error:
                raise MeetingBusy("Hay otro trabajo de MeetingAI en curso.") from error
            try:
                with closing(self.connect()) as db, db:
                    db.execute(
                        "UPDATE attempts SET status='interrupted', finished_at=? WHERE status='running'",
                        (utc_now(),),
                    )
                yield
            finally:
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)

    def get(self, meeting_id: str) -> dict:
        with closing(self.connect()) as db:
            row = db.execute("SELECT * FROM meetings WHERE id=? AND id NOT IN (SELECT meeting_id FROM deletions)", (meeting_id,)).fetchone()
        if row is None:
            raise MeetingError("No se encontró la reunión.")
        return dict(row)

    def list(self) -> list[dict]:
        try:
            with self.writer():
                pass
        except MeetingBusy:
            pass
        with closing(self.connect()) as db:
            return [dict(row) for row in db.execute("""
                SELECT id, title, created_at,
                       COALESCE((SELECT status FROM attempts WHERE meeting_id=meetings.id
                                 ORDER BY rowid DESC LIMIT 1), 'imported') AS status
                FROM meetings WHERE id NOT IN (SELECT meeting_id FROM deletions)
                ORDER BY created_at DESC, rowid DESC
            """)]

    def import_media(self, source: Path, title: str, *, capture_id: str | None = None) -> str:
        title = title.strip()
        if not title or len(title) > 200:
            raise MeetingError("Escribe un título de 1 a 200 caracteres.")
        try:
            source = ensure_local_path(source)
        except OSError as error:
            raise MeetingError("Selecciona un archivo de un disco local.") from error
        extension = source.suffix.lower()
        if extension not in FORMATS or not source.is_file():
            raise MeetingError("Selecciona un archivo WAV, MP3 o MP4.")
        size = source.stat().st_size
        if size < 1 or size > MAX_MEDIA_BYTES:
            raise MeetingError("El archivo está vacío o supera el límite de 1 GiB.")
        if capture_id is not None and not re.fullmatch(r"[a-f0-9]{32}", capture_id):
            raise MeetingError("Identificador de grabación inválido.")
        meeting_id = capture_id or uuid.uuid4().hex
        target = self.media / (meeting_id + extension)
        with self.writer():
            if capture_id is not None:
                with closing(self.connect()) as db:
                    if db.execute("SELECT 1 FROM meetings WHERE id=?", (meeting_id,)).fetchone():
                        return meeting_id
                if target.is_file() and not target.is_symlink():
                    target.unlink()
            if shutil.disk_usage(self.media).free < size + 256 * 1024 * 1024:
                raise MeetingError("Espacio insuficiente para importar el medio.")
            created = False
            try:
                with source.open("rb") as original, target.open("xb") as output:
                    created = True
                    remaining = size
                    while remaining:
                        block = original.read(min(remaining, 1024 * 1024))
                        if not block:
                            raise MeetingError("El archivo cambió durante la importación.")
                        output.write(block)
                        remaining -= len(block)
                    if original.read(1):
                        raise MeetingError("El archivo cambió durante la importación.")
                    output.flush()
                    os.fsync(output.fileno())
                with closing(self.connect()) as db, db:
                    db.execute("INSERT INTO meetings VALUES (?, ?, ?, ?)",
                               (meeting_id, title, target.name, utc_now()))
            except (Exception, KeyboardInterrupt):
                if created:
                    target.unlink(missing_ok=True)
                raise
        return meeting_id

    def transcribe(self, meeting_id: str, ffmpeg: Path, cache: Path, language: str | None) -> dict:
        meeting = self.get(meeting_id)
        if not meeting["media_name"]:
            raise MeetingError("Esta reunión contiene una transcripción importada sin audio.")
        media = self.media / meeting["media_name"]
        if not media.resolve().is_relative_to(self.media):
            raise MeetingError("El medio de la reunión apunta fuera del almacenamiento privado.")
        attempt = uuid.uuid4().hex
        with self.writer():
            with closing(self.connect()) as db, db:
                db.execute("INSERT INTO attempts VALUES (?, ?, 'running', ?, NULL)",
                           (attempt, meeting_id, utc_now()))
            try:
                with (tempfile.TemporaryDirectory(prefix="decode-", dir=self.root) as work,
                      closing(self.connect()) as observer):
                    def check_cancelled():
                        self._check_cancelled(attempt, observer)

                    wave_path = Path(work) / "audio.wav"
                    decode_audio(ffmpeg, media, wave_path, check_cancelled)
                    check_cancelled()
                    detected, segments = transcribe_audio(wave_path, cache, language, check_cancelled)
                result = {"id": attempt, "language": detected, "segments": segments}
                with closing(self.connect()) as db, db:
                    db.execute("BEGIN IMMEDIATE")
                    self._check_cancelled(attempt, db)
                    db.execute("INSERT INTO transcripts VALUES (?, ?, ?, ?, ?)",
                               (attempt, meeting_id, detected, json.dumps(segments, ensure_ascii=False), utc_now()))
                    db.execute("UPDATE attempts SET status='completed', finished_at=? WHERE id=?",
                               (utc_now(), attempt))
            except (Exception, KeyboardInterrupt) as error:
                status = "cancelled" if isinstance(error, (Cancelled, KeyboardInterrupt)) else "failed"
                with closing(self.connect()) as db, db:
                    db.execute("UPDATE attempts SET status=?, finished_at=? WHERE id=?",
                               (status, utc_now(), attempt))
                raise
        return result

    def transcript(self, meeting_id: str) -> dict:
        self.get(meeting_id)
        with closing(self.connect()) as db:
            row = self._current_transcript(db, meeting_id)
        if row is None:
            raise MeetingError("La reunión aún no tiene transcripción.")
        return {**dict(row), "segments": json.loads(row["segments"])}

    @staticmethod
    def _current_transcript(db, meeting_id):
        return db.execute(
            "SELECT id, language, segments FROM transcripts WHERE meeting_id=? ORDER BY rowid DESC LIMIT 1",
            (meeting_id,),
        ).fetchone()

    def revise_transcript(self, meeting_id: str, expected_revision: str, edits: dict) -> dict:
        if not isinstance(edits, dict) or not edits or any(
            not isinstance(text, str) or not text.strip() or len(text) > 12_000 for text in edits.values()
        ):
            raise MeetingError("Los segmentos editados deben contener texto válido.")
        with self.writer(), closing(self.connect()) as db, db:
            row = self._current_transcript(db, meeting_id)
            if row is None or row["id"] != expected_revision:
                raise MeetingError("La transcripción cambió. Abre la revisión reciente.")
            segments = json.loads(row["segments"])
            if not set(edits).issubset({str(segment["id"]) for segment in segments}):
                raise MeetingError("La edición contiene segmentos desconocidos.")
            for segment in segments:
                key = str(segment["id"])
                if key in edits:
                    segment["text"] = edits[key].strip()
            revision = uuid.uuid4().hex
            now = utc_now()
            db.execute("INSERT INTO attempts VALUES (?, ?, 'completed', ?, ?)", (revision, meeting_id, now, now))
            db.execute("INSERT INTO transcripts VALUES (?, ?, ?, ?, ?)",
                       (revision, meeting_id, row["language"], json.dumps(segments, ensure_ascii=False), now))
        return {"id": revision, "language": row["language"], "segments": segments}

    def generate_minute(self, meeting_id: str) -> dict:
        with self.writer():
            transcript = self.transcript(meeting_id)
            content = draft(transcript["segments"])
            with closing(self.connect()) as db, db:
                return self._save_minute(db, meeting_id, transcript["id"], MODEL, content, "draft")

    @staticmethod
    def _save_minute(db, meeting_id: str, transcript_id: str, model: str, content: dict, status: str) -> dict:
        minute_id = uuid.uuid4().hex
        db.execute(
            "INSERT INTO minutes VALUES (?, ?, ?, ?, ?, ?, ?)",
            (minute_id, meeting_id, transcript_id, model, json.dumps(content, ensure_ascii=False), status, utc_now()),
        )
        return {"id": minute_id, "transcript_id": transcript_id, "content": content, "status": status}

    @staticmethod
    def _latest_minute(db, meeting_id):
        return db.execute(
            "SELECT * FROM minutes WHERE meeting_id=? ORDER BY rowid DESC LIMIT 1", (meeting_id,),
        ).fetchone()

    def minute(self, meeting_id: str) -> dict | None:
        self.get(meeting_id)
        with closing(self.connect()) as db:
            row = self._latest_minute(db, meeting_id)
            transcript = self._current_transcript(db, meeting_id)
        if row is None:
            return None
        minute = {**dict(row), "content": json.loads(row["content"])}
        if transcript is None or transcript["id"] != row["transcript_id"]:
            minute["status"] = "obsolete"
        return minute

    def approve_minute(self, meeting_id: str, minute_id: str, revised_content: dict) -> dict:
        return self.review_minute(meeting_id, minute_id, revised_content, "approved")

    def review_minute(self, meeting_id: str, minute_id: str, revised_content: dict, status: str = "draft") -> dict:
        if status not in {"draft", "approved"}:
            raise MeetingError("Estado de revisión inválido.")
        with self.writer(), closing(self.connect()) as db, db:
            transcript = self._current_transcript(db, meeting_id)
            latest = self._latest_minute(db, meeting_id)
            if (latest is None or transcript is None or latest["id"] != minute_id
                    or latest["transcript_id"] != transcript["id"] or latest["status"] != "draft"):
                raise MeetingError("Solo se puede revisar el último borrador de la transcripción actual.")
            batch = [{"segmento": item["id"], "texto": item["text"]} for item in json.loads(transcript["segments"])]
            checked, rejected = valid_entries(revised_content, batch)
            if rejected or not checked["resumen"]:
                raise MeetingError("La minuta requiere un resumen y citas localizables para cada elemento.")
            for key in ITEMS:
                for supplied, value in zip(revised_content[key], checked[key], strict=True):
                    if any(supplied.get(field) and value[field] is None for field in ("responsable", "fecha")):
                        raise MeetingError("Ubica una cita para cada responsable y fecha asignados.")
            return self._save_minute(db, meeting_id, transcript["id"], latest["model"], checked, status)

    def export_minute(self, meeting_id: str, minute_id: str, extension: str, existing_ok: bool = False) -> Path:
        if extension not in {"txt", "docx", "pdf"}:
            raise MeetingError("Selecciona un formato TXT, DOCX o PDF.")
        with self.writer():
            meeting = self.get(meeting_id)
            minute = self.minute(meeting_id)
            if minute is None or minute["id"] != minute_id or minute["status"] != "approved":
                raise MeetingError("Aprueba la minuta de la transcripción actual antes de exportar.")
            folder = self.root / "exports"
            if not folder.resolve().is_relative_to(self.root):
                raise MeetingError("La carpeta de exportación apunta fuera del almacenamiento privado.")
            folder.mkdir(exist_ok=True)
            path = folder / f"minuta-{minute['id']}.{extension}"
            if path.is_symlink():
                raise MeetingError("El destino de exportación no es un archivo local válido.")
            try:
                save_new(path, render(meeting["title"], minute, extension))
            except FileExistsError as error:
                if existing_ok and path.is_file():
                    return path
                raise MeetingError("Esta versión ya se exportó con ese formato.") from error
        return path

    def participants(self, meeting_id: str) -> list[dict]:
        self.get(meeting_id)
        with closing(self.connect()) as db:
            return [dict(row) for row in db.execute(
                "SELECT id, name, role, email FROM participants WHERE meeting_id=? ORDER BY rowid",
                (meeting_id,),
            )]

    def add_participant(self, meeting_id: str, values: dict) -> dict:
        if not isinstance(values, dict) or any(
            not isinstance(values.get(key, ""), str) for key in ("name", "role", "email")
        ):
            raise MeetingError("Los datos del participante deben ser texto.")
        name, role, email = (values.get(key, "").strip() for key in ("name", "role", "email"))
        if not name or len(name) > 160 or len(role) > 160 or len(email) > 254:
            raise MeetingError("Revisa el nombre y la longitud de los datos del participante.")
        if email and not re.fullmatch(r"[^\s@<>]+@[^\s@<>]+\.[^\s@<>]+", email):
            raise MeetingError("Escribe un correo electrónico válido o deja el campo vacío.")
        self.get(meeting_id)
        participant = {"id": uuid.uuid4().hex, "name": name, "role": role, "email": email}
        with self.writer(), closing(self.connect()) as db, db:
            db.execute("INSERT INTO participants VALUES (?, ?, ?, ?, ?)",
                       (participant["id"], meeting_id, name, role, email))
        return participant

    def remove_participant(self, meeting_id: str, participant_id: str) -> bool:
        with self.writer(), closing(self.connect()) as db, db:
            return db.execute("DELETE FROM participants WHERE meeting_id=? AND id=?",
                              (meeting_id, participant_id)).rowcount == 1

    def email_draft(self, meeting_id: str) -> dict:
        meeting = self.get(meeting_id)
        minute = self.minute(meeting_id)
        if not minute or minute["status"] != "approved":
            raise MeetingError("Aprueba la minuta actual antes de preparar un correo.")
        return {
            "recipient_suggestions": [person["email"] for person in self.participants(meeting_id) if person["email"]],
            "subject": f"Minuta de reunión — {meeting['title']}",
            "body": render(meeting["title"], minute, "txt").decode("utf-8"),
        }

    def backup(self) -> Path:
        with self.writer(), closing(self.connect()) as db:
            if db.execute("SELECT 1 FROM deletions LIMIT 1").fetchone():
                raise MeetingError("Completa el borrado pendiente antes de respaldar.")
            return archive_backup(self.root, db)

    def restore(self, archive: Path) -> Path:
        try:
            archive = ensure_local_path(archive)
        except OSError as error:
            raise MeetingError("Selecciona un respaldo de un disco local.") from error
        with self.writer():
            return restore_backup(archive, self.root)

    def request_cancel(self, meeting_id: str) -> bool:
        with closing(self.connect()) as db, db:
            active = db.execute(
                """INSERT OR IGNORE INTO cancellations
                   SELECT id FROM attempts WHERE meeting_id=? AND status='running'
                   ORDER BY rowid DESC LIMIT 1""",
                (meeting_id,),
            )
            return active.rowcount == 1

    def _check_cancelled(self, attempt: str, db: sqlite3.Connection) -> None:
        if db.execute("SELECT 1 FROM cancellations WHERE attempt_id=?", (attempt,)).fetchone():
            raise Cancelled("Transcripción cancelada.")

    def pending_deletions(self) -> list[dict]:
        with closing(self.connect()) as db:
            return [dict(row) for row in db.execute(
                "SELECT m.id, m.title FROM meetings m JOIN deletions d ON d.meeting_id=m.id ORDER BY m.rowid",
            )]

    def delete_meeting(self, meeting_id: str) -> None:
        if not re.fullmatch(r"[0-9a-f]{32}", meeting_id):
            raise MeetingError("Identificador de reunión inválido.")
        with self.writer(), closing(self.connect()) as db:
            with db:
                row = db.execute("SELECT media_name FROM meetings WHERE id=?", (meeting_id,)).fetchone()
                if row is None:
                    raise MeetingError("No se encontró la reunión.")
                db.execute("INSERT OR IGNORE INTO deletions VALUES (?)", (meeting_id,))
                minutes = [row[0] for row in db.execute("SELECT id FROM minutes WHERE meeting_id=?", (meeting_id,))]
            if row["media_name"] and not re.fullmatch(meeting_id + r"\.(wav|mp3|mp4)", row["media_name"]):
                raise MeetingError("El medio asociado tiene una ruta inesperada.")
            if any(not re.fullmatch(r"[0-9a-f]{32}", item) for item in minutes):
                raise MeetingError("La reunión contiene una minuta con identificador inválido.")
            exports = self.root / "exports"
            paths = [self.media / row["media_name"]] if row["media_name"] else []
            paths.extend(exports / f"minuta-{item}.{suffix}" for item in minutes for suffix in ("txt", "docx", "pdf"))
            if any(not path.resolve().is_relative_to(self.root) or path.is_symlink() for path in paths):
                raise MeetingError("No se pudieron verificar los archivos que se deben borrar.")
            try:
                for path in paths:
                    path.unlink(missing_ok=True)
            except OSError as error:
                raise MeetingError("Borrado pendiente. Cierra los archivos abiertos y reintenta.") from error
            with db:
                db.execute("DELETE FROM participants WHERE meeting_id=?", (meeting_id,))
                db.execute("DELETE FROM minutes WHERE meeting_id=?", (meeting_id,))
                db.execute("DELETE FROM translations WHERE transcript_id IN (SELECT id FROM transcripts WHERE meeting_id=?)",
                           (meeting_id,))
                db.execute("DELETE FROM transcripts WHERE meeting_id=?", (meeting_id,))
                db.execute("DELETE FROM cancellations WHERE attempt_id IN (SELECT id FROM attempts WHERE meeting_id=?)",
                           (meeting_id,))
                db.execute("DELETE FROM attempts WHERE meeting_id=?", (meeting_id,))
                db.execute("DELETE FROM deletions WHERE meeting_id=?", (meeting_id,))
                db.execute("DELETE FROM remote_transcripts WHERE meeting_id=?", (meeting_id,))
                db.execute("DELETE FROM meetings WHERE id=?", (meeting_id,))

    def segment_audio(self, meeting_id: str, segment_id: int, ffmpeg: Path) -> bytes:
        with self.writer():
            meeting = self.get(meeting_id)
            if not meeting["media_name"]:
                raise MeetingError("Esta reunión contiene una transcripción importada sin audio.")
            media = self.media / meeting["media_name"]
            if not media.resolve().is_relative_to(self.media):
                raise MeetingError("El audio apunta fuera del almacenamiento privado.")
            transcript = self.transcript(meeting_id)
            segment = next((item for item in transcript["segments"] if item["id"] == segment_id), None)
            if segment is None:
                raise MeetingError("No se encontró el segmento en la transcripción actual.")
            return audio_clip(ffmpeg, media, self.root, segment["start_ms"], segment["end_ms"])

    def minute_history_index(self, meeting_id: str) -> list[dict]:
        self.get(meeting_id)
        with closing(self.connect()) as db:
            return [dict(row) for row in db.execute(
                "SELECT id, status, created_at FROM minutes WHERE meeting_id=? ORDER BY rowid DESC",
                (meeting_id,),
            )]

    def minute_revision(self, meeting_id: str, revision_id: str) -> dict:
        self.get(meeting_id)
        with closing(self.connect()) as db:
            row = db.execute(
                "SELECT * FROM minutes WHERE meeting_id=? AND id=?", (meeting_id, revision_id),
            ).fetchone()
        if row is None:
            raise MeetingError("No se encontró esa revisión de minuta.")
        return {**dict(row), "content": json.loads(row["content"])}

    def minutes_history(self, meeting_id: str) -> list[dict]:
        self.get(meeting_id)
        with closing(self.connect()) as db:
            return [
                {**dict(row), "content": json.loads(row["content"])}
                for row in db.execute(
                    "SELECT id, transcript_id, status, created_at, content FROM minutes "
                    "WHERE meeting_id=? ORDER BY rowid DESC LIMIT 20", (meeting_id,),
                )
            ]

    def translate_transcript(self, meeting_id: str, target: str) -> dict:
        with self.writer():
            transcript = self.transcript(meeting_id)
            segments = translate(transcript, target)
            with closing(self.connect()) as db, db:
                db.execute(
                    """INSERT INTO translations VALUES (?, ?, ?, ?, ?)
                       ON CONFLICT(transcript_id, language) DO UPDATE SET
                       segments=excluded.segments, model=excluded.model, created_at=excluded.created_at""",
                    (transcript["id"], target, json.dumps(segments, ensure_ascii=False), MODEL, utc_now()),
                )
        return {"transcript_id": transcript["id"], "language": target, "segments": segments}

    def translation(self, meeting_id: str, target: str) -> dict | None:
        if target not in LANGUAGES:
            raise MeetingError("Selecciona español o inglés como idioma de traducción.")
        transcript = self.transcript(meeting_id)
        with closing(self.connect()) as db:
            row = db.execute(
                "SELECT * FROM translations WHERE transcript_id=? AND language=?",
                (transcript["id"], target),
            ).fetchone()
        return {**dict(row), "segments": json.loads(row["segments"])} if row else None

    def import_transcript(self, provider: str, title: str, language: str, segments: list[dict]) -> str:
        title = title.strip()
        if not title or len(title) > 200 or not segments:
            raise MeetingError("La importación requiere título y segmentos de transcripción.")
        with self.writer(), closing(self.connect()) as db, db:
            previous = db.execute("SELECT meeting_id FROM remote_transcripts WHERE provider_id=?",
                                  (provider,)).fetchone()
            if previous:
                return previous["meeting_id"]
            meeting_id, revision = uuid.uuid4().hex, uuid.uuid4().hex
            now = utc_now()
            db.execute("INSERT INTO meetings VALUES (?, ?, '', ?)", (meeting_id, title, now))
            db.execute("INSERT INTO attempts VALUES (?, ?, 'completed', ?, ?)",
                       (revision, meeting_id, now, now))
            db.execute("INSERT INTO transcripts VALUES (?, ?, ?, ?, ?)",
                       (revision, meeting_id, language, json.dumps(segments, ensure_ascii=False), now))
            db.execute("INSERT INTO remote_transcripts VALUES (?, ?)", (provider, meeting_id))
        return meeting_id

    def work_status(self, meeting_id: str) -> dict:
        self.get(meeting_id)
        with closing(self.connect()) as db:
            row = db.execute(
                "SELECT status, started_at, finished_at FROM attempts WHERE meeting_id=? ORDER BY rowid DESC LIMIT 1",
                (meeting_id,),
            ).fetchone()
        return dict(row) if row else {"status": "imported", "started_at": None, "finished_at": None}

    def transcript_history(self, meeting_id: str) -> list[dict]:
        self.get(meeting_id)
        with closing(self.connect()) as db:
            return [dict(row) for row in db.execute(
                "SELECT id, language, created_at FROM transcripts WHERE meeting_id=? ORDER BY rowid DESC",
                (meeting_id,),
            )]

    def transcript_revision(self, meeting_id: str, revision_id: str) -> dict:
        self.get(meeting_id)
        with closing(self.connect()) as db:
            row = db.execute(
                "SELECT id, language, created_at, segments FROM transcripts WHERE meeting_id=? AND id=?",
                (meeting_id, revision_id),
            ).fetchone()
        if row is None:
            raise MeetingError("No se encontró esa revisión de la transcripción.")
        return {**dict(row), "segments": json.loads(row["segments"])}
