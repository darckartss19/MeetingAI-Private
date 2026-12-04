import os
import re
import shutil
import sqlite3
import tempfile
import uuid
import zipfile
from contextlib import closing
from pathlib import Path, PurePosixPath

from .privacy import ensure_private_root


DATABASE = "meetings.sqlite"
MEDIA = re.compile(r"media/[0-9a-f]{32}\.(wav|mp3|mp4)\Z")
EXPORT = re.compile(r"exports/minuta-[0-9a-f]{32}\.(txt|docx|pdf)\Z")


class BackupError(ValueError):
    pass


def archive_backup(root: Path, db: sqlite3.Connection) -> Path:
    folder = root / "backups"
    if not folder.resolve().is_relative_to(root):
        raise BackupError("La carpeta de respaldo apunta fuera de los datos privados.")
    folder.mkdir(exist_ok=True)
    path = folder / f"meetingai-{uuid.uuid4().hex}.zip"
    with tempfile.TemporaryDirectory(prefix="backup-", dir=root) as temp:
        staging = Path(temp) / "private"
        ensure_private_root(staging)
        snapshot = staging / DATABASE
        with closing(sqlite3.connect(snapshot)) as copied:
            db.backup(copied)
            names = [f"media/{row[0]}" for row in copied.execute("SELECT media_name FROM meetings WHERE media_name != ''")]
        exports = root / "exports"
        if not exports.resolve().is_relative_to(root):
            raise BackupError("La carpeta de exportaciones no es válida.")
        if exports.exists():
            names.extend(f"exports/{file.name}" for file in exports.iterdir() if EXPORT.fullmatch(f"exports/{file.name}"))
        files = []
        for name in names:
            file = root / name
            if (not (MEDIA.fullmatch(name) or EXPORT.fullmatch(name))
                    or not file.resolve().is_relative_to(root) or not file.is_file() or file.is_symlink()):
                raise BackupError("Hay un adjunto que no se pudo verificar para el respaldo.")
            files.append((name, file))
        if shutil.disk_usage(folder).free < snapshot.stat().st_size + sum(file.stat().st_size for _, file in files) + 1024 * 1024:
            raise BackupError("Espacio insuficiente para el respaldo.")
        staged = staging / "snapshot.zip"
        with zipfile.ZipFile(staged, "x", compression=zipfile.ZIP_STORED) as archive:
            archive.write(snapshot, DATABASE)
            for name, file in files:
                archive.write(file, name)
        os.rename(staged, path)
    return path


def restore_backup(archive_path: Path, parent: Path) -> Path:
    destination = parent / f"restored-{uuid.uuid4().hex}"
    with tempfile.TemporaryDirectory(prefix="restore-", dir=parent) as staging:
        work = Path(staging) / "data"
        ensure_private_root(work)
        try:
            with zipfile.ZipFile(archive_path) as archive:
                members = archive.infolist()
                names = {member.filename for member in members}
                if DATABASE not in names or len(names) != len(members) or len(names) > 100_000 or any(
                    name != DATABASE and not MEDIA.fullmatch(name) and not EXPORT.fullmatch(name) for name in names
                ):
                    raise BackupError("El respaldo contiene archivos desconocidos o repetidos.")
                if sum(member.file_size for member in members) + 1024 * 1024 > shutil.disk_usage(parent).free:
                    raise BackupError("Espacio insuficiente para restaurar este respaldo.")
                for member in members:
                    file = work.joinpath(*PurePosixPath(member.filename).parts)
                    file.parent.mkdir(exist_ok=True)
                    with archive.open(member) as source, file.open("xb") as target:
                        shutil.copyfileobj(source, target)
            with closing(sqlite3.connect((work / DATABASE).as_uri() + "?mode=ro", uri=True)) as db:
                db.execute("PRAGMA trusted_schema=OFF")
                integrity = db.execute("PRAGMA integrity_check").fetchone()
                expected = {f"media/{row[0]}" for row in db.execute("SELECT media_name FROM meetings WHERE media_name != ''")}
                if integrity != ("ok",) or not expected.issubset(names):
                    raise BackupError("El respaldo está incompleto o su base de datos está dañada.")
        except (zipfile.BadZipFile, sqlite3.DatabaseError) as error:
            raise BackupError("El archivo no es un respaldo válido de MeetingAI.") from error
        work.rename(destination)
    return destination
