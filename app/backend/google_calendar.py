"""Read-only Google Calendar via private iCal or OAuth."""
import base64
import ctypes
import hashlib
import http.client
import io
import json
import os
import re
import secrets
import tempfile
import threading
import time
import zipfile
from contextlib import closing
from ctypes import wintypes
from datetime import UTC, datetime, timedelta
from html import unescape
from urllib.parse import urlencode, urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

SCOPE = "https://www.googleapis.com/auth/calendar.events.readonly"
MEET_SCOPE = "https://www.googleapis.com/auth/meetings.space.readonly"
MEET = re.compile(r"https://meet\.google\.com/[a-z]{3}-[a-z]{4}-[a-z]{3}\Z")
CALENDAR = "www.googleapis.com"
TOKEN = "oauth2.googleapis.com"
ICAL_HOST = "calendar.google.com"
ICAL_PATH = re.compile(r"/calendar/ical/[A-Za-z0-9._+@%-]{1,255}/private-[A-Za-z0-9_-]{12,120}/basic\.ics\Z")
ICAL_MEET = re.compile(r"https://meet\.google\.com/[a-z]{3}-[a-z]{4}-[a-z]{3}(?![\w.\-/])")
TEAMS = re.compile(
    r"https://(?:teams\.microsoft\.com|teams\.live\.com)/"
    r"(?:l/meetup-join/19(?:%3a|:)meeting_[A-Za-z0-9_%@.:-]{8,280}/0|meet/[A-Za-z0-9_-]{4,140})"
    r"(?:\?[A-Za-z0-9_'~%./=&:+-]{1,1000})?",
    re.IGNORECASE,
)
ICAL_BYTES = 4 * 1024 * 1024


class CalendarError(ValueError):
    pass


class DataBlob(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.c_void_p)]


def dpapi(data: bytes, decrypt=False) -> bytes:
    source = ctypes.create_string_buffer(data)
    original = DataBlob(len(data), ctypes.cast(source, ctypes.c_void_p))
    output = DataBlob()
    dll = ctypes.WinDLL("crypt32", use_last_error=True)
    function = dll.CryptUnprotectData if decrypt else dll.CryptProtectData
    function.argtypes = [ctypes.POINTER(DataBlob), ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
                         ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(DataBlob)]
    if not function(ctypes.byref(original), None, None, None, None, 1, ctypes.byref(output)):
        raise CalendarError("Windows no pudo proteger o abrir la conexión guardada de Google.")
    try:
        return ctypes.string_at(output.data, output.size)
    finally:
        release = ctypes.WinDLL("kernel32").LocalFree
        release.argtypes = [ctypes.c_void_p]
        release(output.data)


def google_json(host, path, payload=None, access_token=None):
    local = http.client.HTTPSConnection(host, timeout=15)
    headers = {"Accept": "application/json"}
    if payload is not None:
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    if access_token:
        headers["Authorization"] = "Bearer " + access_token
    try:
        local.request("POST" if payload is not None else "GET", path,
                      urlencode(payload).encode() if payload is not None else None, headers)
        response = local.getresponse()
        raw = response.read(4 * 1024 * 1024 + 1)
        if response.status != 200 or len(raw) > 4 * 1024 * 1024:
            raise CalendarError(f"Google no completó la solicitud (HTTP {response.status}).")
        result = json.loads(raw)
        if not isinstance(result, dict):
            raise CalendarError("Google devolvió una respuesta inválida.")
        return result
    except (OSError, http.client.HTTPException, UnicodeError, json.JSONDecodeError) as error:
        raise CalendarError("No se pudo contactar con Google Calendar.") from error
    finally:
        local.close()


def clean_event(item):
    if not isinstance(item, dict) or item.get("status") == "cancelled":
        return None
    start = item.get("start", {})
    if not isinstance(start, dict):
        return None
    start = start.get("dateTime") or start.get("date")
    if not isinstance(start, str):
        return None
    try:
        datetime.fromisoformat(start)
    except ValueError:
        return None
    links = [item.get("hangoutLink")]
    conference = item.get("conferenceData")
    if isinstance(conference, dict) and isinstance(conference.get("entryPoints"), list):
        links.extend(part.get("uri") for part in conference["entryPoints"]
                     if isinstance(part, dict) and part.get("entryPointType") == "video")
    title = item.get("summary")
    event = {"title": (title.strip()[:200] if isinstance(title, str) and title.strip() else "Sin título"),
             "start": start, "meet": next((url for url in links if isinstance(url, str) and MEET.fullmatch(url)), None)}
    if isinstance(end := item.get("end"), dict):
        value = end.get("dateTime") or end.get("date")
        if isinstance(value, str):
            try:
                datetime.fromisoformat(value)
            except ValueError:
                pass
            else:
                event["end"] = value
    if teams := teams_link(item.get("location"), item.get("description"), *links):
        event["teams"] = teams
    return event


def teams_link(*fields):
    for value in fields:
        if not isinstance(value, str):
            continue
        for match in re.finditer(r"https://[^\s<>\"\[\]]+", unescape(value), re.IGNORECASE):
            link = match.group().rstrip("),.;")
            if TEAMS.fullmatch(link):
                return link
    return None


def ical_path(value):
    if not isinstance(value, str) or len(value) > 512:
        raise CalendarError("Pega la dirección secreta en formato iCal de Google Calendar.")
    try:
        url = urlsplit(value.strip())
    except ValueError as error:
        raise CalendarError("La dirección iCal no es válida.") from error
    if (url.scheme != "https" or url.netloc != ICAL_HOST or url.query or url.fragment
            or not ICAL_PATH.fullmatch(url.path)):
        raise CalendarError("Usa la dirección secreta iCal de calendar.google.com.")
    return url.path


def ical_events(path, now):
    connection = http.client.HTTPSConnection(ICAL_HOST, timeout=15)
    try:
        connection.request("GET", path, headers={"Accept": "text/calendar"})
        response = connection.getresponse()
        if response.status != 200:
            raise CalendarError(f"Google rechazó el enlace privado (HTTP {response.status}). Comprueba la dirección iCal.")
        raw = response.read(ICAL_BYTES + 1)
        if len(raw) > ICAL_BYTES:
            raise CalendarError("La copia del calendario supera el límite de 4 MiB.")
    except (OSError, http.client.HTTPException) as error:
        raise CalendarError("No se pudo contactar con Google Calendar.") from error
    finally:
        connection.close()
    return read_ical(raw, now)


def read_ical(raw, now, past_days=1):
    from icalendar import Calendar
    import recurring_ical_events

    results = []
    try:
        calendar = Calendar.from_ical(raw)
        try:
            timezone = ZoneInfo(str(calendar.get("X-WR-TIMEZONE", "UTC")))
        except ZoneInfoNotFoundError:
            timezone = UTC
        for event in calendar.walk("VEVENT"):
            rules = event.get("RRULE")
            for rule in rules if isinstance(rules, list) else [rules]:
                if rule and ({"MINUTELY", "SECONDLY"}.intersection(rule.get("FREQ", []))
                             or any(key in rule for key in ("BYMINUTE", "BYSECOND", "BYHOUR"))):
                    raise CalendarError("El calendario contiene una repetición con una frecuencia no compatible.")
        pages = recurring_ical_events.of(calendar, skip_bad_series=True).paginate(
            2501, now - timedelta(days=past_days), now + timedelta(days=30),
        )
        occurrences = pages.generate_next_page()
        for number, event in enumerate(occurrences, 1):
            if number > 2500:
                raise CalendarError("El calendario excede el límite de eventos de la ventana de sincronización.")
            if str(event.get("STATUS", "")).upper() == "CANCELLED":
                continue
            start = event.decoded("DTSTART")
            if isinstance(start, datetime) and start.tzinfo is None:
                start = start.replace(tzinfo=timezone)
            fields = [str(event.get(key, "")) for key in (
                "CONFERENCE", "LOCATION", "DESCRIPTION", "URL", "X-MICROSOFT-SKYPETEAMSMEETINGURL",
            )]
            link = ICAL_MEET.search(" ".join(fields))
            title = str(event.get("SUMMARY", "")).strip()[:200] or "Sin título"
            result = {"title": title, "start": start.isoformat(), "meet": link.group() if link else None}
            if teams := teams_link(*fields):
                result["teams"] = teams
            results.append(result)
    except CalendarError:
        raise
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError) as error:
        raise CalendarError("No se pudo leer un calendario iCal válido.") from error
    return results


def read_calendar_file(raw, now):
    if not raw or len(raw) > ICAL_BYTES:
        raise CalendarError("El calendario debe ocupar entre 1 byte y 4 MiB.")
    if not raw.startswith(b"PK"):
        return read_ical(raw, now, past_days=30)
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            files = [member for member in archive.infolist()
                     if not member.is_dir() and member.filename.lower().endswith(".ics")]
            if not 1 <= len(files) <= 16 or sum(member.file_size for member in files) > ICAL_BYTES:
                raise CalendarError("El ZIP debe contener de 1 a 16 calendarios ICS de hasta 4 MiB en total.")
            events = {}
            for member in files:
                for event in read_ical(archive.read(member), now, past_days=30):
                    key = (event["start"], event["title"], event["meet"], event.get("teams"))
                    events[key] = event
                    if len(events) > 2500:
                        raise CalendarError("El archivo excede el límite de 2500 citas en la ventana de importación.")
    except (zipfile.BadZipFile, RuntimeError, NotImplementedError, OSError) as error:
        raise CalendarError("No se pudo abrir el ZIP de Google Calendar.") from error
    return sorted(events.values(), key=lambda event: event["start"])


class GoogleCalendar:
    def __init__(self, store, port):
        self.store = store
        self.callback = f"http://127.0.0.1:{port}/oauth/google/callback"
        self.file = store.root / "google-calendar.dpapi"
        if self.file.is_symlink() or not self.file.resolve().is_relative_to(store.root):
            raise CalendarError("La conexión de Google apunta fuera del almacén privado.")
        self.pending = {}
        self.last_error = None
        self.lock = threading.Lock()
        with closing(store.connect()) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS google_calendar_snapshot (
                           id INTEGER PRIMARY KEY CHECK (id=1), synced_at TEXT NOT NULL, events TEXT NOT NULL)""")

    def start(self, body):
        installed = body.get("installed")
        if not isinstance(installed, dict):
            raise CalendarError("Selecciona un JSON de OAuth de tipo aplicación de escritorio.")
        client, secret = installed.get("client_id"), installed.get("client_secret")
        if (not isinstance(client, str) or not re.fullmatch(r"[A-Za-z0-9_-]{5,180}\.apps\.googleusercontent\.com", client)
                or not isinstance(secret, str) or not re.fullmatch(r"[A-Za-z0-9_-]{8,150}", secret)):
            raise CalendarError("El archivo no contiene credenciales de escritorio válidas.")
        meet = body.get("meet") is True
        verifier = secrets.token_urlsafe(48)
        state = secrets.token_urlsafe(32)
        digest = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        with self.lock:
            self.pending = {state: (time.monotonic() + 600, client, secret, verifier, meet)}
        query = {
            "client_id": client, "redirect_uri": self.callback, "response_type": "code", "scope": SCOPE + (" " + MEET_SCOPE if meet else ""),
            "access_type": "offline", "prompt": "consent", "code_challenge": digest,
            "code_challenge_method": "S256", "state": state,
        }
        return {"url": "https://accounts.google.com/o/oauth2/v2/auth?" + urlencode(query)}

    def authorize(self, state, code):
        with self.lock:
            entry = self.pending.pop(state, None)
            if not entry or entry[0] < time.monotonic() or not code or len(code) > 2048:
                raise CalendarError("La autorización no es válida o caducó.")
            _, client, secret, verifier, meet = entry
            answer = google_json(TOKEN, "/token", {
                "client_id": client, "client_secret": secret, "code": code, "code_verifier": verifier,
                "grant_type": "authorization_code", "redirect_uri": self.callback,
            })
            refresh = answer.get("refresh_token")
            if not isinstance(refresh, str) or not refresh or len(refresh) > 4096:
                raise CalendarError("Google no entregó un token para volver a sincronizar.")
            scopes = answer.get("scope")
            meet_allowed = meet and (not isinstance(scopes, str) or MEET_SCOPE in scopes.split())
            credentials = {"client_id": client, "client_secret": secret, "refresh_token": refresh, "meet": meet_allowed}
            self.save_connection(credentials)

    def connect_ical(self, value):
        path = ical_path(value)
        with self.lock:
            now = datetime.now(UTC)
            events = ical_events(path, now)
            self.save_connection({"ical_path": path}, now, events)
            self.pending.clear()
        return {"count": len(events)}

    def import_file(self, raw):
        now = datetime.now(UTC)
        events = read_calendar_file(raw, now)
        with self.lock:
            if self.file.is_file() and not self.credentials().get("imported"):
                raise CalendarError("Desconecta el calendario sincronizado antes de cargar un archivo.")
            self.save_connection({"imported": True}, now, events)
            self.pending.clear()
        return {"count": len(events)}

    def save_connection(self, credentials, now=None, events=None):
        encrypted = dpapi(json.dumps(credentials).encode())
        with tempfile.NamedTemporaryFile(dir=self.store.root, delete=False) as staging:
            temporary = staging.name
            staging.write(encrypted)
        try:
            with closing(self.store.connect()) as db, db:
                db.execute("DELETE FROM google_calendar_snapshot")
                if events is not None:
                    self.save_events(db, now, events)
                os.replace(temporary, self.file)
            self.last_error = None
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)

    @staticmethod
    def save_events(db, now, events):
        db.execute("INSERT OR REPLACE INTO google_calendar_snapshot VALUES (1, ?, ?)",
                   (now.isoformat(), json.dumps(events, ensure_ascii=False)))

    def status(self):
        with self.lock, closing(self.store.connect()) as db:
            data = db.execute("SELECT synced_at, events FROM google_calendar_snapshot WHERE id=1").fetchone()
            connected = self.file.is_file()
            credentials = {}
            if connected:
                try:
                    credentials = self.credentials()
                except CalendarError as error:
                    self.last_error = str(error)
            mode = None
            if connected:
                mode = "file" if credentials.get("imported") else "ical" if "ical_path" in credentials else "oauth"
            return {"connected": connected, "mode": mode,
                    "meet_enabled": credentials.get("meet") is True,
                    "last_sync": data["synced_at"] if data else None,
                    "events": json.loads(data["events"]) if data else [], "last_error": self.last_error}

    def credentials(self):
        try:
            return json.loads(dpapi(self.file.read_bytes(), decrypt=True))
        except (OSError, ValueError) as error:
            raise CalendarError("No se pudo abrir la conexión de Google. Vuelve a conectarla.") from error

    @staticmethod
    def access_token(credentials):
        fields = {key: credentials[key] for key in ("client_id", "client_secret", "refresh_token")}
        answer = google_json(TOKEN, "/token", {**fields, "grant_type": "refresh_token"})
        access = answer.get("access_token")
        if not isinstance(access, str) or not re.fullmatch(r"[A-Za-z0-9._~+/-]{1,4096}={0,2}", access):
            raise CalendarError("Google no devolvió un acceso válido.")
        return access

    def meet_access(self):
        with self.lock:
            if not self.file.is_file():
                raise CalendarError("Conecta Google y autoriza el permiso de Google Meet.")
            credentials = self.credentials()
            if credentials.get("meet") is not True:
                raise CalendarError("Vuelve a conectar Google y elige importar transcripciones de Meet.")
            return self.access_token(credentials)

    def sync(self):
        with self.lock:
            if not self.file.is_file():
                raise CalendarError("Conecta una cuenta de Google primero.")
            credentials = self.credentials()
            now = datetime.now(UTC)
            if credentials.get("imported"):
                raise CalendarError("Importa un archivo más reciente para actualizar este calendario.")
            if "ical_path" in credentials:
                path = ical_path("https://" + ICAL_HOST + credentials["ical_path"])
                events = ical_events(path, now)
                with closing(self.store.connect()) as db, db:
                    self.save_events(db, now, events)
                self.last_error = None
                return {"count": len(events)}
            access = self.access_token(credentials)
            params = {
                "singleEvents": "true", "orderBy": "startTime", "maxResults": "250",
                "timeMin": (now - timedelta(days=1)).isoformat(),
                "timeMax": (now + timedelta(days=30)).isoformat(),
                "fields": "nextPageToken,items(status,summary,start,end,hangoutLink,location,description,conferenceData(entryPoints))",
            }
            events = []
            for _ in range(10):
                result = google_json(CALENDAR, "/calendar/v3/calendars/primary/events?" + urlencode(params),
                                     access_token=access)
                items = result.get("items", [])
                if not isinstance(items, list):
                    raise CalendarError("Google devolvió un calendario inválido.")
                events.extend(event for item in items if (event := clean_event(item)) is not None)
                token = result.get("nextPageToken")
                if not token:
                    break
                if not isinstance(token, str) or len(token) > 5000:
                    raise CalendarError("Google devolvió una página inválida.")
                params["pageToken"] = token
            else:
                raise CalendarError("El calendario excedió el límite de la ventana de sincronización.")
            with closing(self.store.connect()) as db, db:
                self.save_events(db, now, events)
            self.last_error = None
            return {"count": len(events)}

    def sync_if_due(self):
        state = self.status()
        if not state["connected"] or state["mode"] == "file":
            return
        previous = state["last_sync"]
        if previous and datetime.now(UTC) - datetime.fromisoformat(previous) < timedelta(minutes=15):
            return
        try:
            self.sync()
        except (CalendarError, OSError, ValueError):
            with self.lock:
                if self.file.is_file():
                    self.last_error = "La última sincronización con Google no se completó."

    def disconnect(self):
        with self.lock, closing(self.store.connect()) as db, db:
            self.pending.clear()
            self.last_error = None
            self.file.unlink(missing_ok=True)
            db.execute("DELETE FROM google_calendar_snapshot")
        return {"connected": False}
