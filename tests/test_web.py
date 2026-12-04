import hashlib
import hmac
import json
import io
import wave
import tempfile
import unittest
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

from fastapi.testclient import TestClient

from app.backend.google_calendar import CALENDAR, SCOPE, TOKEN, GoogleCalendar, clean_event, dpapi, teams_link
from app.backend.meetings import Meetings
from app.backend.outlook_calendar import GRAPH, LOGIN, VIEW
from app.web import create_app


class WebTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = Meetings(Path(self.temp.name) / "private")
        self.ticket = "a" * 43
        self.origin = "http://meetingai.localhost:8765"
        self.client = TestClient(create_app(self.store, self.ticket), base_url=self.origin)
        self.headers = {"X-MeetingAI-Key": self.ticket, "Origin": self.origin}

    def test_host_session_and_origin_controls(self):
        self.assertEqual(self.client.get("/").status_code, 200)
        self.assertIn("frame-ancestors 'none'", self.client.get("/").headers["Content-Security-Policy"])
        self.assertEqual(self.client.get("/api/meetings").status_code, 401)
        self.assertEqual(self.client.get("/api/meetings", headers={**self.headers, "Host": "public.example"}).status_code, 403)
        self.assertEqual(self.client.post("/api/backup", json={}, headers={**self.headers, "Origin": "https://example.test"}).status_code, 403)
        self.assertEqual(self.client.post("/api/backup", json={}, headers={"X-MeetingAI-Key": self.ticket}).status_code, 403)
        nonce = "a" * 32
        proof = self.client.get("/session-proof", params={"nonce": nonce}).json()["proof"]
        self.assertEqual(proof, hmac.new(self.ticket.encode(), nonce.encode(), hashlib.sha256).hexdigest())

    def test_import_calendar_zip_is_local_and_deduplicates(self):
        buffer = io.BytesIO()
        day = (datetime.now(UTC) - timedelta(days=4)).date()
        join = "https://teams.microsoft.com/meet/123456789012?p=syntheticToken"
        calendar = "\r\n".join([
            "BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//MeetingAI Test//EN",
            "BEGIN:VEVENT", "UID:imported@example.test", f"DTSTART;VALUE=DATE:{day:%Y%m%d}",
            "SUMMARY:Archivo importado", f"LOCATION:{join}", "END:VEVENT", "END:VCALENDAR", "",
        ])
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("test.ics", calendar)
            archive.writestr("other.ics", calendar)
        endpoint = "/api/calendar/import-file"
        with patch("app.backend.google_calendar.http.client.HTTPSConnection") as network:
            response = self.client.post(endpoint, headers=self.headers, content=buffer.getvalue())
            self.assertEqual(response.json(), {"count": 1})
            snapshot = self.client.get("/api/calendar", headers=self.headers).json()
            self.assertEqual(snapshot["mode"], "file")
            self.assertEqual(snapshot["events"], [
                {"title": "Archivo importado", "start": day.isoformat(), "meet": None, "teams": join},
            ])
            sync = self.client.post("/api/calendar/sync", headers=self.headers, json={})
            self.assertEqual(sync.status_code, 400)
            broken = self.client.post(endpoint, headers=self.headers, content=b"PK-invalid")
            self.assertEqual(broken.status_code, 400)
            self.assertEqual(self.client.get("/api/calendar", headers=self.headers).json(), snapshot)
            network.assert_not_called()

    def test_opera_extension_download_requires_session(self):
        endpoint = "/api/download/opera-extension"
        self.assertEqual(self.client.get(endpoint).status_code, 401)
        answer = self.client.get(endpoint, headers=self.headers)
        self.assertEqual(answer.status_code, 200)
        self.assertIn("MeetingAI-Opera.zip", answer.headers["content-disposition"])
        with zipfile.ZipFile(io.BytesIO(answer.content)) as bundle:
            self.assertEqual(set(bundle.namelist()), {
                "meetingai-opera/" + name for name in
                ("manifest.json", "worker.js", "presence.js", "bridge.js", "popup.html", "popup.js")
            })
            manifest = json.loads(bundle.read("meetingai-opera/manifest.json"))
            self.assertEqual(manifest["permissions"], ["storage"])
            self.assertNotIn("<all_urls>", json.dumps(manifest))

    def test_browser_audio_checkpoints_survive_new_app_instance(self):
        base = "/api/browser-captures"
        started = self.client.post(base + "/start", headers=self.headers, json={"title": "Audio parcial", "extension": ".webm"})
        identifier = started.json()["id"]
        path = base + "/" + identifier
        self.assertEqual(self.client.post(path + "/parts/1", headers=self.headers, content=b"late").status_code, 400)
        for _ in range(2):
            self.assertEqual(self.client.post(path + "/parts/0", headers=self.headers, content=b"fixture").status_code, 200)
        self.assertEqual(self.client.post(path + "/parts/0", headers=self.headers, content=b"mismatch").status_code, 400)
        reopened = TestClient(create_app(self.store, self.ticket), base_url=self.origin)
        self.assertEqual(reopened.get(base).status_code, 401)
        pending = reopened.get(base, headers=self.headers).json()
        self.assertEqual([(item["title"], item["size"]) for item in pending], [("Audio parcial", 7)])
        self.assertEqual(reopened.post(path + "/discard", headers=self.headers, json={}).status_code, 200)
        self.assertEqual(reopened.get(base, headers=self.headers).json(), [])

    def test_upload_is_persisted_outside_source_and_available_to_desktop(self):
        headers = {**self.headers, "X-MeetingAI-Title": "Reuni%C3%B3n"}
        buffer = io.BytesIO()
        with wave.open(buffer, "wb") as writer:
            writer.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
            writer.writeframes(b"\0\0" * 500)
        audio = buffer.getvalue()
        response = self.client.post("/api/import?extension=.wav", content=audio, headers=headers)
        self.assertEqual(response.status_code, 200, response.text)
        meeting = self.store.get(response.json()["id"])
        self.assertEqual(meeting["title"], "Reunión")
        self.assertEqual((self.store.media / meeting["media_name"]).read_bytes(), audio)
        self.assertEqual(self.client.get("/api/meetings", headers=self.headers).json()[0]["id"], meeting["id"])
        self.assertEqual(self.client.post("/api/import?extension=.exe", content=b"sample", headers=headers).status_code, 400)
        broken = self.client.post("/api/import?extension=.wav", content=b"broken WAV", headers=headers)
        self.assertEqual(broken.status_code, 400)
        self.assertEqual(len(self.store.list()), 1)

    def test_backup_and_restore_write_to_private_directories(self):
        copied = self.client.post("/api/backup", headers=self.headers, json={})
        self.assertEqual(copied.status_code, 200, copied.text)
        restored = self.client.post("/api/restore", headers=self.headers, content=Path(copied.json()["path"]).read_bytes())
        self.assertEqual(restored.status_code, 200, restored.text)
        root = Path(restored.json()["path"])
        self.assertTrue(root.is_relative_to(self.store.root))
        self.assertEqual(Meetings(root).list(), [])


    def test_tailnet_pairing_is_private_and_one_time(self):
        tailnet = "pclocal.prueba.ts.net"
        local = TestClient(create_app(self.store, self.ticket, 8765, tailnet, True), base_url=self.origin)
        origin = f"http://{tailnet}:8765"
        with TestClient(local.app, base_url=origin) as mac:
            self.assertEqual(mac.get("/api/session", headers={"X-MeetingAI-Key": self.ticket}).status_code, 401)
            issued = local.post("/api/access/code", headers=self.headers, json={}).json()
            self.assertEqual(issued["url"], origin)
            attempt = mac.post("/api/access/claim", headers={"Origin": origin}, json={"code": issued["code"]})
            self.assertEqual(attempt.status_code, 200)
            self.assertIn("HttpOnly", attempt.headers["Set-Cookie"])
            self.assertEqual(mac.get("/api/session").json()["local"], False)
            self.assertEqual(mac.post("/api/access/code", headers={"Origin": origin}, json={}).status_code, 403)
            self.assertEqual(mac.post("/api/access/claim", headers={"Origin": origin},
                                      json={"code": issued["code"]}).status_code, 401)

    def test_google_meet_import_is_idempotent_and_survives_backup(self):
        record = "conferenceRecords/synthetic"
        transcript = record + "/transcripts/session1"
        rows = [
            {"conferenceRecords": [{
                "name":record, "startTime":"2026-11-27T10:00:00Z", "endTime":"2026-11-27T11:00:00Z",
            }]},
            {"transcripts":[{"name":transcript, "state":"FILE_GENERATED"}]},
            {"transcriptEntries":[{
                "startTime":"2026-11-27T10:00:02Z","endTime":"2026-11-27T10:00:05Z",
                "text":"Acuerdo sintético.","languageCode":"es-BO",
            }]},
        ]
        with patch("app.backend.google_calendar.GoogleCalendar.meet_access", return_value="synthetic"), patch(
            "app.backend.google_meet.google_json", side_effect=rows * 2
        ):
            config = {"title":"Reunión de Meet", "url":"https://meet.google.com/abc-defg-hij"}
            first = self.client.post("/api/calendar/import-meet", headers=self.headers, json=config)
            second = self.client.post("/api/calendar/import-meet", headers=self.headers, json=config)
        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual(first.json(), second.json())
        identifier = first.json()["id"]
        self.assertEqual(self.store.get(identifier)["media_name"], "")
        segment = self.store.transcript(identifier)["segments"][0]
        self.assertEqual(segment, {"id":1,"start_ms":2000,"end_ms":5000,"text":"Acuerdo sintético."})
        restored = Meetings(self.store.restore(self.store.backup()))
        self.assertEqual(restored.transcript(identifier)["segments"][0], segment)
        self.store.delete_meeting(identifier)
        self.assertEqual(self.store.list(), [])


class CalendarTests(unittest.TestCase):
    def test_outlook_oauth_preserves_google_calendar_and_minimal_fields(self):
        origin = "http://meetingai.localhost:8765"
        ticket = "a" * 43
        app_id = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
        when = datetime.now(UTC)
        join = "https://teams.microsoft.com/meet/0123456789?p=synthetic"
        with tempfile.TemporaryDirectory() as directory:
            store = Meetings(Path(directory) / "private")
            headers = {"Origin": origin, "X-MeetingAI-Key": ticket}
            client = TestClient(create_app(store, ticket), base_url=origin)
            valid = client.post("/api/calendar/outlook/connect", json={"client_id": app_id}, headers=headers)
            query = parse_qs(urlparse(valid.json()["url"]).query)
            self.assertEqual(query["code_challenge_method"], ["S256"])
            self.assertIn("Calendars.ReadBasic", query["scope"][0])
            self.assertEqual(query["redirect_uri"], ["http://localhost:8765/oauth/microsoft/callback"])
            google = GoogleCalendar(store, 8765)
            google.save_connection({"imported": True}, when, [{"title": "Google", "start": when.isoformat(), "meet": None}])
            payload = {"value": [{
                "subject": "Teams de prueba", "start": {"dateTime": when.replace(tzinfo=None).isoformat(), "timeZone": "UTC"},
                "end": {"dateTime": (when + timedelta(minutes=30)).isoformat(), "timeZone": "UTC"},
                "onlineMeeting": {"joinUrl": join}, "body": {"content": "private-body-marker"},
            }]}
            with patch("app.backend.outlook_calendar.request_json",
                       side_effect=[{"access_token": "synthetic-bearer", "refresh_token": "synthetic-renewal"}, payload]) as microsoft:
                callback = client.get("http://localhost:8765/oauth/microsoft/callback", params={
                    "state": query["state"][0], "code": "test-code",
                }, follow_redirects=False)
            self.assertIn("outlook=connected", callback.headers["location"])
            token_call, graph_call = microsoft.call_args_list
            self.assertEqual(token_call.args[0], LOGIN)
            self.assertIn("code_verifier", token_call.kwargs["data"])
            self.assertEqual(graph_call.args[0], GRAPH)
            self.assertTrue(graph_call.args[1].startswith(VIEW + "?"))
            state = client.get("/api/calendar", headers=headers).json()
            self.assertEqual(state["events"][0]["title"], "Google")
            self.assertEqual(state["outlook"]["mode"], "oauth")
            self.assertEqual(state["outlook"]["events"], [{
                "title": "Teams de prueba", "start": when.isoformat(), "end": (when + timedelta(minutes=30)).isoformat(),
                "meet": None, "teams": join,
            }])
            self.assertNotIn("private-body-marker", json.dumps(state))
            blob = (store.root / "outlook-calendar.dpapi").read_bytes()
            self.assertNotIn(b"synthetic-renewal", blob)
            self.assertEqual(json.loads(dpapi(blob, decrypt=True))["refresh"], "synthetic-renewal")
            with patch("app.backend.outlook_calendar.request_json", side_effect=[
                {"access_token": "fresh-bearer"}, {"value": [], "@odata.nextLink": "https://invalid.test/v1.0/me/calendarView"},
            ]) as microsoft:
                rejected = client.post("/api/calendar/outlook/sync", json={}, headers=headers)
                self.assertEqual(rejected.status_code, 400)
                self.assertEqual(len(microsoft.call_args_list), 2)
            client.post("/api/calendar/outlook/disconnect", json={}, headers=headers)
            self.assertEqual(client.get("/api/calendar", headers=headers).json()["events"], state["events"])

    def test_teams_links_accept_only_official_meeting_paths(self):
        classic = "https://teams.microsoft.com/l/meetup-join/19%3ameeting_sample123%40thread.v2/0?context=%7B%7D"
        self.assertEqual(teams_link(f"Reunión ({classic})."), classic)
        short = "https://teams.live.com/meet/0123456?p=passcode&amp;src=calendar"
        self.assertEqual(teams_link(short), short.replace("&amp;", "&"))
        for invalid in ("https://teams.microsoft.com.evil.test/meet/0123456",
                        "https://teams.microsoft.com/meet/../../example",
                        "https://teams.microsoft.com/v2/"):
            self.assertIsNone(teams_link(invalid))

    def test_event_keeps_only_minimal_fields_and_official_meet_link(self):
        event = {"summary":"Prueba", "start":{"date":"2026-11-29"}, "hangoutLink":"https://example.test/meeting",
                 "description":"omit", "conferenceData":{"entryPoints":[
                     {"entryPointType":"video","uri":"https://meet.google.com/abc-defg-hij"}]}}
        self.assertEqual(clean_event(event), {"title":"Prueba","start":"2026-11-29","meet":"https://meet.google.com/abc-defg-hij"})
        self.assertIsNone(clean_event({**event,"status":"cancelled"}))

    def test_private_ical_connects_without_oauth_and_keeps_only_calendar_fields(self):
        origin = "http://meetingai.localhost:8765"
        secret = "fake-secret-for-test"
        path = "/calendar/ical/user%40example.test/private-" + secret + "/basic.ics"
        preferred = "https://calendar.google.com" + path
        day = (datetime.now(UTC) + timedelta(days=2)).date()
        omitted = day + timedelta(days=7)
        ical = "\r\n".join([
            "BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//MeetingAI Test//EN", "BEGIN:VEVENT",
            "UID:sample@example.test", f"DTSTART:{day:%Y%m%d}T130000Z", "RRULE:FREQ=WEEKLY;COUNT=3",
            f"EXDATE:{omitted:%Y%m%d}T130000Z", "SUMMARY:Revisión técnica", "LOCATION:https://meet.google.com/abc-defg-hij",
            "DESCRIPTION:contenido para omitir", "ATTENDEE:mailto:person@example.test", "END:VEVENT", "END:VCALENDAR", "",
        ]).encode()
        with tempfile.TemporaryDirectory() as directory:
            store = Meetings(Path(directory) / "private")
            headers = {"Origin": origin, "X-MeetingAI-Key": "a" * 43}
            client = TestClient(create_app(store, "a" * 43), base_url=origin)
            with patch("app.backend.google_calendar.http.client.HTTPSConnection") as https:
                connection = https.return_value
                response = connection.getresponse.return_value
                response.status = 200
                response.read.return_value = ical
                for invalid in (preferred.replace("calendar.google.com", "other.test"), preferred + "?x=1",
                                preferred.replace("/private-" + secret + "/", "/public/")):
                    denied = client.post("/api/calendar/connect-ical", headers=headers, json={"url": invalid})
                    self.assertEqual(denied.status_code, 400)
                    self.assertNotIn(secret, denied.text)
                https.assert_not_called()
                connected = client.post("/api/calendar/connect-ical", headers=headers, json={"url": preferred})
                self.assertEqual(connected.status_code, 200, connected.text)
                self.assertEqual(connected.json(), {"count": 2})
                https.assert_called_once_with("calendar.google.com", timeout=15)
                connection.request.assert_called_once_with("GET", path, headers={"Accept": "text/calendar"})
                self.assertEqual(client.post("/api/calendar/sync", headers=headers, json={}).json(), {"count": 2})
                result = client.get("/api/calendar", headers=headers)
                snapshot = result.json()
                self.assertTrue(snapshot["connected"])
                self.assertEqual(snapshot["mode"], "ical")
                self.assertFalse(snapshot["meet_enabled"])
                self.assertEqual(snapshot["events"][0], {"title": "Revisión técnica", "start": day.isoformat() + "T13:00:00+00:00",
                                                       "meet": "https://meet.google.com/abc-defg-hij"})
                self.assertNotIn(secret, result.text)
                self.assertNotIn("person@example", result.text)
                encrypted = (store.root / "google-calendar.dpapi").read_bytes()
                self.assertNotIn(secret.encode(), encrypted)
                self.assertEqual(json.loads(dpapi(encrypted, decrypt=True)), {"ical_path": path})
                response.status = 302
                failure = client.post("/api/calendar/connect-ical", headers=headers, json={"url": preferred})
                self.assertEqual(failure.status_code, 400)
                self.assertEqual(client.get("/api/calendar", headers=headers).json(), snapshot)
                self.assertEqual(client.post("/api/calendar/disconnect", headers=headers, json={}).status_code, 200)
                self.assertFalse((store.root / "google-calendar.dpapi").exists())
                self.assertEqual(client.get("/api/calendar", headers=headers).json()["events"], [])

    def test_pkce_encrypted_token_and_read_only_snapshot(self):
        with tempfile.TemporaryDirectory() as directory:
            store = Meetings(Path(directory) / "private")
            calendar = GoogleCalendar(store, 8765)
            data = {"installed":{"client_id":"local123.apps.googleusercontent.com","client_secret":"test_secret",
                                  "auth_uri":"https://untrusted.example"}}
            url = urlparse(calendar.start(data)["url"])
            query = parse_qs(url.query)
            self.assertEqual(url.hostname, "accounts.google.com")
            self.assertEqual(query["scope"], [SCOPE])
            self.assertEqual(query["code_challenge_method"], ["S256"])
            with patch("app.backend.google_calendar.google_json", return_value={"refresh_token":"private_sample"}) as google:
                calendar.authorize(query["state"][0], "test_code")
            self.assertEqual(google.call_args.args[0], TOKEN)
            content = calendar.file.read_bytes()
            self.assertNotIn(b"private_sample", content)
            self.assertEqual(json.loads(dpapi(content, decrypt=True))["refresh_token"], "private_sample")
            mocked = [{"access_token":"local_example"}, {"items":[{"summary":"Turno","start":{"dateTime":"2026-11-29T10:00:00-04:00"}}]}]
            with patch("app.backend.google_calendar.google_json", side_effect=mocked) as google:
                self.assertEqual(calendar.sync(), {"count":1})
            self.assertEqual(google.call_args.args[0], CALENDAR)
            self.assertEqual(calendar.status()["events"][0]["title"], "Turno")
            calendar.disconnect()
            self.assertFalse(calendar.status()["connected"])
            self.assertEqual(calendar.status()["events"], [])
