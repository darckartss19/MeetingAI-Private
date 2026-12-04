"""Read-only Outlook calendar, using delegated OAuth and the Microsoft Graph."""
import base64
import hashlib
import http.client
import json
import re
import secrets
import tempfile
import threading
import time
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urlencode, urlsplit

from .google_calendar import CalendarError, ICAL_MEET, dpapi, read_calendar_file, teams_link

LOGIN = "login.microsoftonline.com"
GRAPH = "graph.microsoft.com"
SCOPE = "offline_access https://graph.microsoft.com/Calendars.ReadBasic"
VIEW = "/v1.0/me/calendarView"
UUID = re.compile(r"[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}\Z")


def request_json(host, path, *, data=None, token=None):
    conn = http.client.HTTPSConnection(host, timeout=15)
    headers = {"Accept": "application/json"}
    if token is not None:
        headers.update({"Authorization": "Bearer " + token, "Prefer": 'outlook.timezone="UTC"'})
    if data is not None:
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    try:
        body = urlencode(data).encode() if data is not None else None
        conn.request("POST" if body is not None else "GET", path, body, headers)
        response = conn.getresponse()
        raw = response.read(4 * 1024 * 1024 + 1)
        if response.status != 200 or len(raw) > 4 * 1024 * 1024:
            raise CalendarError(f"Microsoft no completó la solicitud (HTTP {response.status}).")
        payload = json.loads(raw)
        if not isinstance(payload, dict):
            raise CalendarError("Microsoft devolvió una respuesta inválida.")
        return payload
    except (OSError, http.client.HTTPException, ValueError) as error:
        if isinstance(error, CalendarError):
            raise
        raise CalendarError("No se pudo consultar Outlook Calendar.") from error
    finally:
        conn.close()


def calendar_time(value, all_day):
    if not isinstance(value, dict):
        return None
    try:
        date = datetime.fromisoformat(value.get("dateTime", ""))
    except (TypeError, ValueError):
        return None
    if all_day:
        return date.date().isoformat()
    if date.tzinfo is None:
        if value.get("timeZone") != "UTC":
            return None
        date = date.replace(tzinfo=UTC)
    return date.astimezone(UTC).isoformat()


def outlook_event(item):
    if not isinstance(item, dict) or item.get("isCancelled") is True:
        return None
    all_day = item.get("isAllDay") is True
    start = calendar_time(item.get("start"), all_day)
    if start is None:
        return None
    subject = item.get("subject")
    title = subject.strip()[:200] if isinstance(subject, str) else ""
    online, location = item.get("onlineMeeting"), item.get("location")
    link = online.get("joinUrl") if isinstance(online, dict) else None
    place = location.get("displayName") if isinstance(location, dict) else None
    meet = next((match.group() for value in (link, place)
                 if isinstance(value, str) and (match := ICAL_MEET.search(value))), None)
    result = {"title": title or "Sin título", "start": start, "meet": meet}
    if end := calendar_time(item.get("end"), all_day):
        result["end"] = end
    if teams := teams_link(link, place):
        result["teams"] = teams
    return result


def load_events(token, now):
    params = {
        "startDateTime": (now - timedelta(days=30)).isoformat(),
        "endDateTime": (now + timedelta(days=45)).isoformat(),
        "$select": "subject,start,end,isAllDay,isCancelled,onlineMeeting,location",
        "$top": 250,
    }
    path = VIEW + "?" + urlencode(params)
    rows = []
    for _ in range(10):
        result = request_json(GRAPH, path, token=token)
        items = result.get("value")
        if not isinstance(items, list):
            raise CalendarError("Microsoft devolvió un calendario inválido.")
        rows.extend(row for value in items if (row := outlook_event(value)) is not None)
        next_url = result.get("@odata.nextLink")
        if not next_url:
            return rows
        if not isinstance(next_url, str) or len(next_url) > 8192:
            break
        try:
            url = urlsplit(next_url)
        except ValueError:
            break
        if (url.scheme, url.netloc, url.path, url.fragment) != ("https", GRAPH, VIEW, ""):
            break
        path = VIEW + "?" + url.query
    raise CalendarError("No se completó la paginación del calendario de Outlook.")


class OutlookCalendar:
    def __init__(self, store, port):
        self.store = store
        self.callback = f"http://localhost:{port}/oauth/microsoft/callback"
        self.file = store.root / "outlook-calendar.dpapi"
        if self.file.is_symlink() or not self.file.resolve().is_relative_to(store.root):
            raise CalendarError("La conexión de Outlook apunta fuera del almacén privado.")
        self.lock = threading.Lock()
        self.pending = {}
        self.last_error = None
        with closing(store.connect()) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS outlook_calendar_snapshot (
                       id INTEGER PRIMARY KEY CHECK (id=1), mode TEXT NOT NULL, synced_at TEXT NOT NULL, events TEXT NOT NULL)""")

    def start(self, client, tenant=""):
        if not UUID.fullmatch(client):
            raise CalendarError("Escribe el Id. de aplicación (cliente) de Microsoft Entra.")
        if tenant and not UUID.fullmatch(tenant):
            raise CalendarError("Escribe el Id. de directorio (inquilino) de Microsoft Entra.")
        authority = tenant or "common"
        verifier = secrets.token_urlsafe(48)
        state = secrets.token_urlsafe(32)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
        with self.lock:
            self.pending = {state: (time.monotonic() + 600, client, verifier, authority)}
        return {"url": f"https://{LOGIN}/{authority}/oauth2/v2.0/authorize?" + urlencode({
            "client_id": client, "response_type": "code", "redirect_uri": self.callback, "scope": SCOPE,
            "state": state, "code_challenge": challenge, "code_challenge_method": "S256",
            "prompt": "select_account",
        })}

    def authorize(self, state, code):
        with self.lock:
            pending = self.pending.pop(state, None)
            if not pending or pending[0] < time.monotonic() or not 1 <= len(code) <= 4096:
                raise CalendarError("La autorización de Outlook no es válida o caducó.")
            _, client, verifier, authority = pending
            answer = self.token(client, authority, grant_type="authorization_code", code=code,
                                code_verifier=verifier, redirect_uri=self.callback)
            self.sync_with_token(client, authority, answer)

    @staticmethod
    def token(client, authority, **fields):
        return request_json(LOGIN, f"/{authority}/oauth2/v2.0/token", data={"client_id": client, "scope": SCOPE, **fields})

    def sync_with_token(self, client, authority, answer, previous=None):
        access, refresh = answer.get("access_token"), answer.get("refresh_token", previous)
        if (not isinstance(access, str) or not re.fullmatch(r"[\x21-\x7e]{1,16384}", access)
                or not isinstance(refresh, str) or not 1 <= len(refresh) <= 16384):
            raise CalendarError("Microsoft no devolvió acceso para sincronizar Outlook.")
        now = datetime.now(UTC)
        items = load_events(access, now)
        encrypted = dpapi(json.dumps({"client": client, "authority": authority, "refresh": refresh}).encode())
        staged = None
        try:
            with tempfile.NamedTemporaryFile(dir=self.store.root, delete=False) as temp:
                staged = Path(temp.name)
                temp.write(encrypted)
            with closing(self.store.connect()) as db, db:
                self.save(db, "oauth", now, items)
                staged.replace(self.file)
        finally:
            if staged is not None:
                staged.unlink(missing_ok=True)
        self.last_error = None
        return {"count": len(items)}

    @staticmethod
    def save(db, mode, now, events):
        db.execute("INSERT OR REPLACE INTO outlook_calendar_snapshot VALUES (1, ?, ?, ?)",
                   (mode, now.isoformat(), json.dumps(events, ensure_ascii=False)))

    def import_file(self, content):
        now = datetime.now(UTC)
        events = read_calendar_file(content, now)
        with self.lock, closing(self.store.connect()) as db, db:
            if self.file.is_file():
                raise CalendarError("Desconecta Outlook antes de reemplazar su copia con un archivo.")
            self.save(db, "file", now, events)
            self.last_error = None
        return {"count": len(events)}

    def status(self):
        with self.lock, closing(self.store.connect()) as db:
            row = db.execute("SELECT mode, synced_at, events FROM outlook_calendar_snapshot WHERE id=1").fetchone()
            mode = row["mode"] if row else None
            if mode == "oauth" and not self.file.is_file():
                mode = "file"
            return {"mode": mode, "last_sync": row["synced_at"] if row else None,
                    "events": json.loads(row["events"]) if row else [], "last_error": self.last_error}

    def sync(self):
        with self.lock:
            if not self.file.is_file():
                raise CalendarError("Conecta Outlook para sincronizar, o importa un archivo actualizado.")
            try:
                config = json.loads(dpapi(self.file.read_bytes(), decrypt=True))
                client, authority, refresh = config["client"], config.get("authority", "common"), config["refresh"]
                if authority != "common" and not UUID.fullmatch(authority):
                    raise ValueError("El directorio almacenado no es válido.")
            except (OSError, ValueError, KeyError, TypeError) as error:
                raise CalendarError("No se pudo abrir la conexión de Outlook. Vuelve a conectarla.") from error
            answer = self.token(client, authority, grant_type="refresh_token", refresh_token=refresh)
            return self.sync_with_token(client, authority, answer, refresh)

    def sync_if_due(self):
        status = self.status()
        if status["mode"] != "oauth" or datetime.now(UTC) - datetime.fromisoformat(status["last_sync"]) < timedelta(minutes=15):
            return
        try:
            self.sync()
        except (OSError, ValueError):
            with self.lock:
                self.last_error = "La última sincronización con Outlook no se completó."

    def disconnect(self):
        with self.lock, closing(self.store.connect()) as db, db:
            self.pending.clear()
            self.file.unlink(missing_ok=True)
            db.execute("DELETE FROM outlook_calendar_snapshot")
            self.last_error = None
        return {"connected": False}
