import argparse
import json
import os
import re
import sys
from pathlib import Path

from .backup import BackupError
from .health import system_status
from .meetings import MeetingError, Meetings
from .minutes import MinuteError
from .transcription import MediaError, validate_media
from .privacy import ensure_local_path

DEFAULT_ROOT = Path(r"F:\MeetingAI-Private")


def find_ffmpeg(runtime: Path) -> Path:
    ffmpeg = next(iter(sorted((runtime / "runtime" / "ffmpeg").glob("*/bin/ffmpeg.exe"))), None)
    if ffmpeg is None:
        raise MeetingError("No se encontró FFmpeg en el entorno local.")
    return ffmpeg


def read_payload():
    try:
        raw = sys.stdin.buffer.read(2 * 1024 * 1024 + 1)
        if len(raw) > 2 * 1024 * 1024:
            raise ValueError
        return json.loads(raw)
    except (ValueError, UnicodeError) as error:
        raise MeetingError("Los datos recibidos no tienen un formato válido.") from error


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="MeetingAI Private · operaciones locales")
    parser.add_argument("--runtime-root", type=Path, default=DEFAULT_ROOT)
    parser.add_argument("--data-root", type=Path)
    sub = parser.add_subparsers(dest="action", required=True)
    add = sub.add_parser("importar")
    add.add_argument("archivo", type=Path, nargs="?")
    add.add_argument("--titulo")
    sub.add_parser("listar")
    sub.add_parser("estado-local")
    sub.add_parser("crear-respaldo")
    sub.add_parser("borrados-pendientes")
    delete = sub.add_parser("borrar-reunion")
    delete.add_argument("reunion")
    delete.add_argument("--confirmar", required=True)
    restore = sub.add_parser("restaurar-respaldo")
    restore.add_argument("archivo", type=Path)
    for action in ("transcribir", "ver-transcripcion", "editar-transcripcion",
                   "generar-minuta", "ver-minuta", "historial-minutas", "aprobar-minuta", "guardar-minuta", "listar-participantes",
                   "agregar-participante", "retirar-participante", "borrador-correo", "cancelar-transcripcion"):
        command = sub.add_parser(action)
        command.add_argument("reunion")
        if action == "transcribir":
            command.add_argument("--idioma")
        if action in ("editar-transcripcion", "aprobar-minuta", "guardar-minuta"):
            command.add_argument("revision")
        if action == "retirar-participante":
            command.add_argument("participante")
    for action in ("traducir-transcripcion", "ver-traduccion"):
        command = sub.add_parser(action)
        command.add_argument("reunion")
        command.add_argument("idioma", choices=("es", "en"))
    audio = sub.add_parser("audio-segmento")
    audio.add_argument("reunion")
    audio.add_argument("segmento", type=int)
    export = sub.add_parser("exportar-minuta")
    export.add_argument("reunion")
    export.add_argument("revision")
    export.add_argument("formato", choices=("txt", "docx", "pdf"))
    args = parser.parse_args()
    runtime = args.runtime_root.resolve()
    try:
        data_root = os.environ.get("MEETINGAI_DATA_ROOT")
        meetings = Meetings(args.data_root or (Path(data_root) if data_root else runtime / "data" / "meetingai"))
        if args.action == "importar":
            if args.archivo is not None and args.titulo is not None:
                source, title = args.archivo, args.titulo
            elif args.archivo is None and args.titulo is None:
                values = read_payload()
                if not isinstance(values, dict) or any(
                    not isinstance(values.get(key), str) for key in ("archivo", "titulo")
                ):
                    raise MeetingError("El archivo y el título son obligatorios.")
                source, title = Path(values["archivo"]), values["titulo"]
            else:
                raise MeetingError("Indica tanto el archivo como su título.")
            source = ensure_local_path(source)
            validate_media(find_ffmpeg(runtime), source)
            result = {"reunion": meetings.import_media(source, title)}
        elif args.action == "borrados-pendientes":
            result = meetings.pending_deletions()
        elif args.action == "borrar-reunion":
            if args.confirmar != args.reunion:
                raise MeetingError("Confirma el identificador exacto de la reunión.")
            meetings.delete_meeting(args.reunion)
            result = {"borrada": True}
        elif args.action == "crear-respaldo":
            result = {"respaldo": str(meetings.backup())}
        elif args.action == "restaurar-respaldo":
            result = {"carpeta": str(meetings.restore(args.archivo))}
        elif args.action == "estado-local":
            result = system_status(runtime, meetings.root)
        elif args.action == "listar":
            result = meetings.list()
        elif args.action == "transcribir":
            if args.idioma and not re.fullmatch(r"[a-z]{2,3}", args.idioma):
                raise MeetingError("El idioma debe ser un código como es o en.")
            revision = meetings.transcribe(args.reunion, find_ffmpeg(runtime), runtime / "models" / "whisper", args.idioma)
            result = {"revision": revision["id"], "idioma": revision["language"], "segmentos": len(revision["segments"])}
        elif args.action == "cancelar-transcripcion":
            result = {"solicitada": meetings.request_cancel(args.reunion)}
        elif args.action == "audio-segmento":
            payload = meetings.segment_audio(args.reunion, args.segmento, find_ffmpeg(runtime))
            sys.stdout.buffer.write(payload)
            return 0
        elif args.action == "ver-transcripcion":
            result = meetings.transcript(args.reunion)
        elif args.action == "traducir-transcripcion":
            result = meetings.translate_transcript(args.reunion, args.idioma)
        elif args.action == "ver-traduccion":
            result = meetings.translation(args.reunion, args.idioma)
        elif args.action == "generar-minuta":
            result = meetings.generate_minute(args.reunion)
        elif args.action == "historial-minutas":
            result = meetings.minutes_history(args.reunion)
        elif args.action == "ver-minuta":
            result = meetings.minute(args.reunion)
        elif args.action == "exportar-minuta":
            result = {"archivo": str(meetings.export_minute(args.reunion, args.revision, args.formato))}
        elif args.action == "listar-participantes":
            result = meetings.participants(args.reunion)
        elif args.action == "retirar-participante":
            result = {"retirado": meetings.remove_participant(args.reunion, args.participante)}
        elif args.action == "borrador-correo":
            result = meetings.email_draft(args.reunion)
        else:
            content = read_payload()
            if args.action == "agregar-participante":
                result = meetings.add_participant(args.reunion, content)
            elif args.action == "editar-transcripcion":
                result = meetings.revise_transcript(args.reunion, args.revision, content)
            else:
                status = "approved" if args.action == "aprobar-minuta" else "draft"
                result = meetings.review_minute(args.reunion, args.revision, content, status)
        print(json.dumps(result, ensure_ascii=False))
    except (BackupError, MeetingError, MediaError, MinuteError) as error:
        print(str(error), file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("Trabajo cancelado.", file=sys.stderr)
        return 130
    except Exception as error:
        print(f"Falló la operación local ({type(error).__name__}).", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())