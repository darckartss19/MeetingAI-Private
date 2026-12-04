"""Local-only HTTP entry point for MeetingAI Private."""
import argparse
import asyncio
import hashlib
import hmac
import io
import json
import os
import re
import secrets
import shutil
import socket
import tempfile
import threading
import time
import webbrowser
import zipfile
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from urllib.parse import unquote

import uvicorn
from fastapi import BackgroundTasks, FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response

from .backend.__main__ import DEFAULT_ROOT, find_ffmpeg
from .backend.backup import BackupError
from .backend.browser_captures import PART_LIMIT, BrowserCaptures
from .backend.health import system_status
from .backend.google_calendar import ICAL_BYTES, CalendarError, GoogleCalendar
from .backend.google_meet import fetch_transcript
from .backend.outlook_calendar import OutlookCalendar
from .backend.meetings import FORMATS, MAX_MEDIA_BYTES, MeetingBusy, MeetingError, Meetings
from .backend.minutes import MinuteError
from .backend.transcription import MediaError, validate_media

PORT = 8765
UI = Path(__file__).with_name("web_ui")
OPERA_EXTENSION = UI.parents[1] / "extensions" / "meetingai-opera"


def create_app(store: Meetings, ticket: str, port: int = PORT, tailnet_host: str | None = None, tailnet_http: bool = False) -> FastAPI:
    hosts = {f"meetingai.localhost:{port}", f"127.0.0.1:{port}", f"localhost:{port}"}
    if tailnet_host and tailnet_http:
        tailnet_host = f"{tailnet_host}:{port}"
    remote = ("http://" if tailnet_http else "https://") + tailnet_host if tailnet_host else None
    origins = {host: "http://" + host for host in hosts}
    if remote:
        origins[tailnet_host] = remote
    pairing = {}
    pairing_lock = threading.Lock()
    cookie = "meetingai_session"
    public_api = {"/api/access", "/api/access/claim"}
    calendar = GoogleCalendar(store, port)
    outlook = OutlookCalendar(store, port)
    captures = BrowserCaptures(store)

    @asynccontextmanager
    async def lifespan(_app):
        async def sync_calendar():
            while True:
                await asyncio.gather(run_in_threadpool(calendar.sync_if_due), run_in_threadpool(outlook.sync_if_due))
                await asyncio.sleep(15 * 60)
        worker = asyncio.create_task(sync_calendar())
        try:
            yield
        finally:
            worker.cancel()
            with suppress(asyncio.CancelledError):
                await worker

    app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None, redirect_slashes=False, lifespan=lifespan)

    @app.middleware("http")
    async def protect(request: Request, call_next):
        private_api = request.url.path.startswith("/api/") and request.url.path not in public_api
        host = request.headers.get("host", "").lower()
        origin = request.headers.get("origin")
        if host not in origins or (origin is not None and origin != origins[host]):
            reply = JSONResponse({"detail": "Este sitio solo está disponible en esta PC."}, status_code=403)
        elif private_api and not secrets.compare_digest(
            ((request.headers.get("x-meetingai-key") if host in hosts else None) or request.cookies.get(cookie, "")).encode("utf-8"), ticket.encode("ascii")
        ):
            reply = JSONResponse({"detail": "Abre MeetingAI desde su iniciador local."}, status_code=401)
        elif request.method not in {"GET", "HEAD", "POST"}:
            reply = JSONResponse({"detail": "Método no permitido."}, status_code=405)
        elif request.method == "POST" and origin != origins[host]:
            reply = JSONResponse({"detail": "La solicitud debe venir de esta misma página."}, status_code=403)
        else:
            reply = await call_next(request)
        reply.headers["Cache-Control"] = "no-store"
        reply.headers["Referrer-Policy"] = "no-referrer"
        reply.headers["X-Frame-Options"] = "DENY"
        reply.headers["X-Content-Type-Options"] = "nosniff"
        reply.headers["Permissions-Policy"] = "camera=(), geolocation=(), microphone=(self)"
        reply.headers["Content-Security-Policy"] = (
            "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
            "connect-src 'self'; media-src 'self' blob:; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
        )
        return reply

    @app.exception_handler(MeetingBusy)
    async def busy_error(_request, error):
        return JSONResponse({"detail": str(error)}, status_code=409)

    async def bad_input(_request, error):
        return JSONResponse({"detail": str(error)}, status_code=400)

    for error in (MeetingError, MinuteError, MediaError, BackupError, CalendarError):
        app.add_exception_handler(error, bad_input)

    @app.exception_handler(OSError)
    async def filesystem_error(_request, _error):
        return JSONResponse({"detail": "Windows no pudo completar la operación local."}, status_code=500)

    @app.get("/")
    def home():
        return FileResponse(UI / "index.html", media_type="text/html")

    @app.get("/app.js")
    def script():
        return FileResponse(UI / "app.js", media_type="text/javascript")

    @app.get("/style.css")
    def style():
        return FileResponse(UI / "style.css", media_type="text/css")

    @app.get("/api/download/opera-extension")
    def download_opera_extension():
        output = io.BytesIO()
        with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
            for name in ("manifest.json", "worker.js", "presence.js", "bridge.js", "popup.html", "popup.js"):
                bundle.write(OPERA_EXTENSION / name, "meetingai-opera/" + name)
        return Response(output.getvalue(), media_type="application/zip",
                        headers={"Content-Disposition": 'attachment; filename="MeetingAI-Opera.zip"'})

    @app.get("/session-proof")
    def session_proof(nonce: str):
        if not re.fullmatch(r"[0-9a-f]{32}", nonce):
            raise HTTPException(400)
        return {"proof": hmac.new(ticket.encode("ascii"), nonce.encode("ascii"), hashlib.sha256).hexdigest()}

    @app.get("/api/access")
    def access(request: Request):
        return {"remote": bool(remote and request.headers.get("host", "").lower() == tailnet_host)}

    @app.post("/api/access/claim")
    async def claim(request: Request):
        payload = await json_body(request)
        is_remote = bool(remote and request.headers.get("host", "").lower() == tailnet_host)
        if is_remote:
            code = require_string(payload, "code", 8)
            with pairing_lock:
                if not pairing or pairing["until"] < time.monotonic() or pairing["attempts"] >= 6:
                    raise HTTPException(401, "Genera un nuevo código en la PC de Windows.")
                pairing["attempts"] += 1
                if not re.fullmatch(r"[0-9]{8}", code) or not secrets.compare_digest(code, pairing["code"]):
                    raise HTTPException(401, "El código no coincide.")
                pairing.clear()
        else:
            key = require_string(payload, "key", 43)
            if not secrets.compare_digest(key.encode("utf-8"), ticket.encode("ascii")):
                raise HTTPException(401, "Vuelve a abrir MeetingAI desde el iniciador de Windows.")
        reply = JSONResponse({"connected": True})
        reply.set_cookie(cookie, ticket, httponly=True, secure=is_remote and not tailnet_http, samesite="strict", path="/")
        return reply

    @app.post("/api/access/code")
    async def pair_code(request: Request):
        await json_body(request)
        if not remote or request.headers.get("host", "").lower() not in hosts:
            raise HTTPException(403, "Genera el código desde MeetingAI en la PC de Windows.")
        with pairing_lock:
            pairing.update(code=f"{secrets.randbelow(100_000_000):08d}", until=time.monotonic() + 600, attempts=0)
            return {"code": pairing["code"], "url": remote, "minutes": 10}

    @app.get("/api/session")
    def session(request: Request):
        return {"local": request.headers.get("host", "").lower() in hosts, "remote_url": remote}

    @app.get("/api/meetings")
    def meetings():
        return store.list()

    @app.get("/api/health")
    def health():
        return system_status(DEFAULT_ROOT, store.root)

    @app.get("/api/meetings/{meeting_id}")
    def detail(meeting_id: str):
        meeting = store.get(meeting_id)
        try:
            transcript = store.transcript(meeting_id)
        except MeetingError:
            transcript = None
        return {"meeting": meeting, "transcript": transcript, "minute": store.minute(meeting_id),
                "participants": store.participants(meeting_id)}

    @app.get("/api/meetings/{meeting_id}/work")
    def work(meeting_id: str):
        return store.work_status(meeting_id)

    @app.get("/api/meetings/{meeting_id}/audio/{segment_id}")
    def audio(meeting_id: str, segment_id: int):
        payload = store.segment_audio(meeting_id, segment_id, find_ffmpeg(DEFAULT_ROOT))
        return Response(content=payload, media_type="audio/wav")

    @app.get("/api/meetings/{meeting_id}/translation/{language}")
    def translation(meeting_id: str, language: str):
        return store.translation(meeting_id, language)

    @app.get("/api/meetings/{meeting_id}/transcripts")
    def transcript_history(meeting_id: str):
        return store.transcript_history(meeting_id)

    @app.get("/api/meetings/{meeting_id}/transcripts/{revision_id}")
    def transcript_revision(meeting_id: str, revision_id: str):
        return store.transcript_revision(meeting_id, revision_id)

    @app.get("/api/meetings/{meeting_id}/history")
    def history(meeting_id: str):
        return store.minute_history_index(meeting_id)

    @app.get("/api/meetings/{meeting_id}/history/{revision_id}")
    def minute_revision(meeting_id: str, revision_id: str):
        return store.minute_revision(meeting_id, revision_id)

    @app.post("/api/import")
    async def import_media(request: Request, extension: str):
        if extension not in FORMATS | {".webm", ".ogg"}:
            raise HTTPException(400, "Elige un archivo WAV, MP3 o MP4 compatible.")
        try:
            title = unquote(request.headers.get("x-meetingai-title", ""), errors="strict")
        except UnicodeError as error:
            raise HTTPException(400, "El título no se pudo leer.") from error
        if not title.strip() or len(title) > 200:
            raise HTTPException(400, "Escribe un título de 1 a 200 caracteres.")
        with tempfile.TemporaryDirectory(prefix="web-import-", dir=store.root) as working:
            path = Path(working) / ("captura" + extension)
            await receive_file(request, path)
            if extension in {".webm", ".ogg"}:
                path = await run_in_threadpool(normalize_browser_audio, path)
            await run_in_threadpool(validate_media, find_ffmpeg(DEFAULT_ROOT), path)
            identifier = await run_in_threadpool(store.import_media, path, title)
        return {"id": identifier}

    @app.get("/api/browser-captures")
    def browser_captures():
        return captures.pending()

    @app.post("/api/browser-captures/start")
    async def browser_capture_start(request: Request):
        payload = await json_body(request)
        identifier = await run_in_threadpool(captures.start, require_string(payload, "title", 200),
                                             require_string(payload, "extension", 5))
        return {"id": identifier}

    @app.post("/api/browser-captures/{identifier}/parts/{part}")
    async def browser_capture_part(identifier: str, part: int, request: Request):
        audio = bytearray()
        async for chunk in request.stream():
            if len(audio) + len(chunk) > PART_LIMIT:
                raise HTTPException(413, "El fragmento excede el límite de tamaño.")
            audio.extend(chunk)
        await run_in_threadpool(captures.put, identifier, part, bytes(audio))
        return {"saved": True}

    @app.post("/api/browser-captures/{identifier}/save")
    async def browser_capture_save(identifier: str, request: Request):
        await json_body(request)

        def prepare(path):
            ready = normalize_browser_audio(path)
            validate_media(find_ffmpeg(DEFAULT_ROOT), ready)
            return ready

        return {"id": await run_in_threadpool(captures.save, identifier, prepare)}

    @app.post("/api/browser-captures/{identifier}/discard")
    async def browser_capture_discard(identifier: str, request: Request):
        await json_body(request)
        await run_in_threadpool(captures.discard, identifier)
        return {"discarded": True}

    @app.post("/api/meetings/{meeting_id}/{action}")
    async def action(meeting_id: str, action: str, request: Request):
        payload = await json_body(request)
        return await run_in_threadpool(perform, store, meeting_id, action, payload)

    @app.post("/api/backup")
    async def backup(request: Request):
        await json_body(request)
        path = await run_in_threadpool(store.backup)
        return {"path": str(path)}

    @app.post("/api/meetings/{meeting_id}/download/{extension}")
    async def download(meeting_id: str, extension: str, request: Request):
        payload = await json_body(request)
        revision = require_string(payload, "revision", 32)
        path = await run_in_threadpool(store.export_minute, meeting_id, revision, extension, True)
        return {"path": str(path)}

    @app.post("/api/restore")
    async def restore(request: Request):
        with tempfile.TemporaryDirectory(prefix="web-restore-", dir=store.root) as working:
            archive = Path(working) / "respaldo.zip"
            await receive_file(request, archive)
            restored = await run_in_threadpool(store.restore, archive)
        return {"path": str(restored)}

    @app.get("/api/calendar")
    def calendar_status():
        return {**calendar.status(), "outlook": outlook.status()}

    @app.post("/api/calendar/connect")
    async def calendar_connect(request: Request):
        if request.headers.get("host", "").lower() not in hosts:
            raise HTTPException(400, "Conecta Google una vez desde la PC de Windows. La conexión quedará disponible aquí.")
        return await run_in_threadpool(calendar.start, await json_body(request))

    @app.post("/api/calendar/connect-ical")
    async def calendar_connect_ical(request: Request):
        if request.headers.get("host", "").lower() not in hosts:
            raise HTTPException(403, "Conecta el calendario desde MeetingAI en Windows.")
        payload = await json_body(request)
        return await run_in_threadpool(calendar.connect_ical, require_string(payload, "url", 512))

    @app.post("/api/calendar/import-file")
    async def calendar_import_file(request: Request):
        if request.headers.get("host", "").lower() not in hosts:
            raise HTTPException(403, "Importa el calendario desde MeetingAI en Windows.")
        return await run_in_threadpool(calendar.import_file, await calendar_upload(request))

    @app.post("/api/calendar/outlook/import-file")
    async def outlook_import_file(request: Request):
        if request.headers.get("host", "").lower() not in hosts:
            raise HTTPException(403, "Importa Outlook desde MeetingAI en Windows.")
        return await run_in_threadpool(outlook.import_file, await calendar_upload(request))

    async def calendar_upload(request: Request):
        data = bytearray()
        async for chunk in request.stream():
            if len(data) + len(chunk) > ICAL_BYTES:
                raise HTTPException(413, "El calendario debe ocupar hasta 4 MiB.")
            data.extend(chunk)
        return bytes(data)

    @app.post("/api/calendar/outlook/connect")
    async def outlook_connect(request: Request):
        if request.headers.get("host", "").lower() not in hosts:
            raise HTTPException(403, "Conecta Outlook desde MeetingAI en Windows.")
        body = await json_body(request)
        return await run_in_threadpool(outlook.start, require_string(body, "client_id", 36),
                                       require_string(body, "tenant_id", 36, ""))

    @app.post("/api/calendar/outlook/sync")
    async def outlook_sync(request: Request):
        await json_body(request)
        return await run_in_threadpool(outlook.sync)

    @app.post("/api/calendar/outlook/disconnect")
    async def outlook_disconnect(request: Request):
        await json_body(request)
        return await run_in_threadpool(outlook.disconnect)

    @app.post("/api/calendar/sync")
    async def calendar_sync(request: Request):
        await json_body(request)
        return await run_in_threadpool(calendar.sync)

    @app.post("/api/calendar/disconnect")
    async def calendar_disconnect(request: Request):
        await json_body(request)
        return await run_in_threadpool(calendar.disconnect)

    @app.post("/api/calendar/import-meet")
    async def import_meet(request: Request):
        payload = await json_body(request)
        title = require_string(payload, "title", 200).strip()
        if not title:
            raise HTTPException(400, "Escribe un título para la reunión.")
        link = require_string(payload, "url", 150)
        access = await run_in_threadpool(calendar.meet_access)
        source, language, entries = await run_in_threadpool(fetch_transcript, access, link)
        meeting = await run_in_threadpool(store.import_transcript, "google-meet/" + source, title, language, entries)
        return {"id": meeting}

    @app.get("/oauth/google/callback")
    def calendar_callback(request: Request, background: BackgroundTasks, state: str = "", code: str = ""):
        if request.headers.get("host") != f"127.0.0.1:{port}":
            raise HTTPException(400, "Esta ruta requiere el retorno local de Google.")
        status = "connected"
        try:
            calendar.authorize(state, code)
            background.add_task(calendar.sync_if_due)
        except (CalendarError, ValueError, OSError):
            status = "error"
        return RedirectResponse(f"http://meetingai.localhost:{port}/?calendar={status}", status_code=303)

    @app.get("/oauth/microsoft/callback")
    def outlook_callback(request: Request, state: str = "", code: str = ""):
        if request.headers.get("host") != f"localhost:{port}":
            raise HTTPException(400, "Esta ruta requiere el retorno local de Microsoft.")
        status = "connected"
        try:
            outlook.authorize(state, code)
        except (OSError, ValueError):
            status = "error"
        return RedirectResponse(f"http://meetingai.localhost:{port}/?outlook={status}", status_code=303)

    return app


async def receive_file(request: Request, path: Path) -> None:
    size = request.headers.get("content-length", "")
    if not re.fullmatch(r"[0-9]{1,10}", size) or not 0 < int(size) <= MAX_MEDIA_BYTES:
        raise HTTPException(413, "El archivo debe ocupar entre 1 byte y 1 GiB.")
    if shutil.disk_usage(path.parent).free < int(size) * 2 + 300 * 1024 * 1024:
        raise HTTPException(413, "Espacio insuficiente para recibir el archivo.")
    remaining = int(size)
    with path.open("xb") as destination:
        async for chunk in request.stream():
            remaining -= len(chunk)
            if remaining < 0:
                raise HTTPException(413, "El tamaño del archivo no coincide.")
            if chunk:
                await run_in_threadpool(destination.write, chunk)
    if remaining:
        raise HTTPException(400, "No se recibió el archivo completo.")


async def json_body(request: Request):
    size = request.headers.get("content-length", "")
    if not re.fullmatch(r"[0-9]{1,7}", size) or int(size) > 2 * 1024 * 1024:
        raise HTTPException(413, "La solicitud excede el límite de tamaño.")
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > 2 * 1024 * 1024:
            raise HTTPException(413, "La solicitud excede el límite de tamaño.")
        data.extend(chunk)
    try:
        result = json.loads(data)
    except (ValueError, UnicodeError) as error:
        raise HTTPException(400, "La solicitud no contiene datos válidos.") from error
    if not isinstance(result, dict):
        raise HTTPException(400, "La solicitud no contiene datos válidos.")
    return result


def require_string(payload, key, length, default=None):
    value = payload.get(key, default)
    if not isinstance(value, str) or len(value) > length:
        raise HTTPException(400, "Hay un campo con un valor inválido.")
    return value


def perform(store, meeting_id, action, payload):
    if action == "transcribe":
        language = require_string(payload, "language", 3, "")
        if language not in {"", "es", "en"}:
            raise HTTPException(400, "Idioma no disponible.")
        return store.transcribe(meeting_id, find_ffmpeg(DEFAULT_ROOT), DEFAULT_ROOT / "models" / "whisper", language or None)
    if action == "cancel":
        return {"requested": store.request_cancel(meeting_id)}
    if action == "edit":
        return store.revise_transcript(meeting_id, require_string(payload, "revision", 32), payload.get("edits"))
    if action == "translate":
        return store.translate_transcript(meeting_id, require_string(payload, "language", 3))
    if action == "minute":
        return store.generate_minute(meeting_id)
    if action in {"approve", "draft"}:
        status = "approved" if action == "approve" else "draft"
        return store.review_minute(meeting_id, require_string(payload, "revision", 32), payload.get("content"), status)
    if action == "participant":
        return store.add_participant(meeting_id, payload)
    if action == "remove-participant":
        return {"removed": store.remove_participant(meeting_id, require_string(payload, "participant", 32))}
    if action == "email":
        return store.email_draft(meeting_id)
    if action == "delete":
        if payload.get("confirm") != meeting_id:
            raise HTTPException(400, "Confirma el borrado de esta reunión.")
        store.delete_meeting(meeting_id)
        return {"deleted": True}
    raise HTTPException(404, "Acción no disponible.")


def normalize_browser_audio(source: Path) -> Path:
    import subprocess

    output = source.with_suffix(".wav")
    permitted = "mov,mp4,m4a,3gp,3g2,mj2" if source.suffix == ".mp4" else "matroska,webm,ogg"
    command = [
        str(find_ffmpeg(DEFAULT_ROOT)), "-nostdin", "-loglevel", "error", "-xerror",
        "-protocol_whitelist", "file,pipe", "-format_whitelist", permitted,
        "-i", str(source), "-map", "0:a:0", "-vn", "-ac", "1", "-ar", "16000", "-t", "7201",
        "-f", "wav", str(output),
    ]
    try:
        result = subprocess.run(
            command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=600, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise MediaError("No se pudo preparar el audio capturado.") from error
    if result.returncode or not output.is_file() or output.stat().st_size <= 78:
        raise MediaError("El navegador no produjo una grabación válida.")
    return output


def open_session(url: str, prefer_opera: bool) -> None:
    if prefer_opera:
        folders = [Path(value) for name in ("LOCALAPPDATA", "ProgramFiles", "ProgramFiles(x86)")
                   if (value := os.environ.get(name))]
        if os.environ.get("LOCALAPPDATA"):
            folders.insert(0, Path(os.environ["LOCALAPPDATA"]) / "Programs")
        for folder in folders:
            for name in ("Opera GX", "Opera"):
                executable = folder / name / "opera.exe"
                if executable.is_file() and webbrowser.BackgroundBrowser(str(executable)).open(url, new=2):
                    return
    webbrowser.open(url)


def main():
    parser = argparse.ArgumentParser(description="MeetingAI Private Web")
    parser.add_argument("--port", type=int, default=PORT)
    parser.add_argument("--data-root", type=Path)
    parser.add_argument("--quiet", action="store_true")
    parser.add_argument("--tailnet-host")
    parser.add_argument("--tailnet-http", action="store_true")
    parser.add_argument("--opera", action="store_true", help="Abre la sesión en Opera si está instalado.")
    args = parser.parse_args()
    configured = os.environ.get("MEETINGAI_DATA_ROOT")
    storage = Meetings(args.data_root or (Path(configured) if configured else DEFAULT_ROOT / "data" / "meetingai"))
    config = storage.root / "web-connection.json"
    tailnet_host = args.tailnet_host
    tailnet_http = args.tailnet_http
    if tailnet_host is None and config.is_file():
        saved = json.loads(config.read_text(encoding="utf-8-sig"))
        tailnet_host = saved.get("tailnet_host")
        tailnet_http = saved.get("tailnet_http") is True
    if tailnet_host is not None and (
        not isinstance(tailnet_host, str) or not re.fullmatch(r"(?:[a-z0-9-]+\.)+[a-z0-9-]+\.ts\.net", tailnet_host)
    ):
        raise SystemExit("El nombre Tailscale configurado no es válido.")
    base = f"http://meetingai.localhost:{args.port}/"
    session_file = storage.root / f"web-session-{args.port}.json"

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            listener.bind(("127.0.0.1", args.port))
        except OSError:
            existing = find_session(session_file, args.port)
            if existing:
                if not args.quiet:
                    open_session(base + "#key=" + existing, args.opera)
                return
            raise SystemExit("El puerto local ya está ocupado por otro programa.")
        ticket = secrets.token_urlsafe(32)
        app = create_app(storage, ticket, args.port, tailnet_host, tailnet_http)
        server = uvicorn.Server(uvicorn.Config(app, port=args.port, log_level="warning",
                                               access_log=False, proxy_headers=False, server_header=False,
                                               timeout_keep_alive=5, limit_concurrency=25))
        state = {"ticket": ticket}
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=storage.root, delete=False) as stage:
            json.dump(state, stage)
            staged = Path(stage.name)
        staged.replace(session_file)

        def open_when_ready():
            for _ in range(50):
                if server.started:
                    if not args.quiet:
                        open_session(base + "#key=" + ticket, args.opera)
                    return
                time.sleep(0.1)

        threading.Thread(target=open_when_ready, daemon=True).start()
        try:
            server.run(sockets=[listener])
        finally:
            session_file.unlink(missing_ok=True)


def find_session(path: Path, port: int) -> str | None:
    import http.client

    local = http.client.HTTPConnection("127.0.0.1", port, timeout=1)
    try:
        ticket = json.loads(path.read_text(encoding="utf-8"))["ticket"]
        if not re.fullmatch(r"[A-Za-z0-9_-]{43}", ticket):
            return None
        nonce = secrets.token_hex(16)
        local.request("GET", "/session-proof?nonce=" + nonce)
        response = local.getresponse()
        proof = json.loads(response.read(512)).get("proof") if response.status == 200 else None
        expected = hmac.new(ticket.encode("ascii"), nonce.encode("ascii"), hashlib.sha256).hexdigest()
        return ticket if isinstance(proof, str) and secrets.compare_digest(proof.encode(), expected.encode()) else None
    except (ValueError, OSError, KeyError, TypeError, http.client.HTTPException):
        return None
    finally:
        local.close()


if __name__ == "__main__":
    main()
