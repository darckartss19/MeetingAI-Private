"""Private checkpoints for ongoing browser recordings."""
import re
import shutil
import sqlite3
import tempfile
import uuid
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

from .meetings import MeetingError, utc_now

PART_LIMIT = 4 * 1024 * 1024
CAPTURE_LIMIT = 256 * 1024 * 1024
FORMATS = {".webm", ".ogg", ".mp4"}


class BrowserCaptures:
    def __init__(self, store):
        self.store = store
        self.path = store.root / "browser-captures.sqlite"
        if self.path.is_symlink() or not self.path.resolve().is_relative_to(store.root):
            raise MeetingError("La carpeta de grabaciones pendientes no es válida.")
        with closing(self.connect()) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS captures (
                    id TEXT PRIMARY KEY, title TEXT, extension TEXT, created TEXT,
                    next_part INTEGER DEFAULT 0, size INTEGER DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS parts (
                    capture TEXT REFERENCES captures(id) ON DELETE CASCADE,
                    number INTEGER, audio BLOB, PRIMARY KEY(capture, number)
                );
            """)

    def connect(self):
        db = sqlite3.connect(self.path, timeout=20)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA secure_delete=ON")
        return db

    def start(self, title, extension):
        if not title.strip() or extension not in FORMATS:
            raise MeetingError("Escribe un título y elige un formato de audio válido.")
        identifier = uuid.uuid4().hex
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM captures WHERE size=0 AND created < ?",
                       ((datetime.now(UTC)-timedelta(hours=3)).isoformat(),))
            if db.execute("SELECT count(*) FROM captures").fetchone()[0] >= 8:
                raise MeetingError("Recupera o descarta alguna grabación pendiente antes de iniciar otra.")
            db.execute("INSERT INTO captures (id,title,extension,created) VALUES (?,?,?,?)",
                       (identifier, title.strip(), extension, utc_now()))
        return identifier

    def pending(self):
        with closing(self.connect()) as db:
            return [dict(row) for row in db.execute(
                "SELECT id,title,created,size FROM captures WHERE size > 0 ORDER BY created DESC",
            )]

    @staticmethod
    def valid_id(identifier):
        if not re.fullmatch(r"[a-f0-9]{32}", identifier):
            raise MeetingError("Identificador de grabación inválido.")

    def put(self, identifier, part, audio):
        self.valid_id(identifier)
        if not 0 <= part < 20000 or not 0 < len(audio) <= PART_LIMIT:
            raise MeetingError("El fragmento de audio tiene un tamaño inválido.")
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT next_part,size FROM captures WHERE id=?", (identifier,)).fetchone()
            if not row:
                raise MeetingError("Esta grabación ya no está pendiente.")
            if part < row["next_part"]:
                prior = db.execute("SELECT audio FROM parts WHERE capture=? AND number=?", (identifier, part)).fetchone()
                if prior and prior["audio"] == audio:
                    return
                raise MeetingError("El fragmento recibido no coincide con el ya guardado.")
            if part != row["next_part"] or row["size"] + len(audio) > CAPTURE_LIMIT:
                raise MeetingError("El audio llegó fuera de orden o excedió su límite.")
            db.execute("INSERT INTO parts VALUES (?,?,?)", (identifier, part, audio))
            db.execute("UPDATE captures SET next_part=next_part+1,size=size+? WHERE id=?", (len(audio), identifier))

    def save(self, identifier, prepare):
        self.valid_id(identifier)
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT title,extension,size FROM captures WHERE id=?", (identifier,)).fetchone()
            if not row:
                return self.store.get(identifier)["id"]
            if not row["size"]:
                raise MeetingError("Todavía no llegó audio a Windows.")
            if shutil.disk_usage(self.store.root).free < row["size"] * 2 + 300 * 1024 * 1024:
                raise MeetingError("Falta espacio para recuperar esta grabación.")
            with tempfile.TemporaryDirectory(prefix="capture-merge-", dir=self.store.root) as folder:
                path = Path(folder) / ("grabacion" + row["extension"])
                with path.open("xb") as destination:
                    for part in db.execute("SELECT audio FROM parts WHERE capture=? ORDER BY number", (identifier,)):
                        destination.write(part["audio"])
                ready = prepare(path)
                self.store.import_media(ready, row["title"], capture_id=identifier)
            db.execute("DELETE FROM captures WHERE id=?", (identifier,))
        return identifier

    def discard(self, identifier):
        self.valid_id(identifier)
        with closing(self.connect()) as db, db:
            db.execute("DELETE FROM captures WHERE id=?", (identifier,))
