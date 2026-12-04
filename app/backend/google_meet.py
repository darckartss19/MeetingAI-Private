"""Import an existing Google Meet transcript without joining the call."""
from collections import Counter
from datetime import datetime
from urllib.parse import urlencode
import re

from .google_calendar import CalendarError, MEET, google_json

MEET_HOST = "meet.googleapis.com"
RECORD = re.compile(r"conferenceRecords/[A-Za-z0-9_-]{1,256}\Z")
TRANSCRIPT = re.compile(r"conferenceRecords/[A-Za-z0-9_-]{1,256}/transcripts/[A-Za-z0-9_-]{1,256}\Z")


def page(path, field, access, options=None, pages=10):
    query = {"pageSize": 100, **(options or {})}
    for _ in range(pages):
        result = google_json(MEET_HOST, path + "?" + urlencode(query), access_token=access)
        items = result.get(field, [])
        if not isinstance(items, list):
            raise CalendarError("Google Meet devolvió datos inválidos.")
        yield from (item for item in items if isinstance(item, dict))
        token = result.get("nextPageToken")
        if not token:
            return
        if not isinstance(token, str) or len(token) > 5000:
            raise CalendarError("Google Meet devolvió una página inválida.")
        query["pageToken"] = token
    raise CalendarError("La transcripción superó el límite de la consulta.")


def parse_time(value):
    try:
        timestamp = datetime.fromisoformat(value)
        return timestamp if timestamp.tzinfo else None
    except (ValueError, TypeError):
        return None


def fetch_transcript(access, url):
    if not MEET.fullmatch(url):
        raise CalendarError("Escribe un enlace oficial de Google Meet.")
    code = url.rsplit("/", 1)[1]
    records = list(page("/v2/conferenceRecords", "conferenceRecords", access,
                        {"filter": f'space.meeting_code = "{code}" AND end_time IS NOT NULL'}, pages=3))
    records = [
        (ended, started, name) for record in records
        if (ended := parse_time(record.get("endTime"))) and (started := parse_time(record.get("startTime")))
        and isinstance(name := record.get("name"), str) and RECORD.fullmatch(name)
    ]
    records.sort(reverse=True)
    for _, started, record in records[:5]:
        available = list(page("/v2/" + record + "/transcripts", "transcripts", access, pages=2))
        names = [name for item in available
                 if isinstance(name := item.get("name"), str) and TRANSCRIPT.fullmatch(name)
                 and name.startswith(record + "/transcripts/") and item.get("state") in {"ENDED", "FILE_GENERATED"}]
        if not names:
            continue
        # When Meet has multiple transcript sessions, prefer the latest session start time.
        available.sort(key=lambda item: item.get("startTime") if isinstance(item.get("startTime"), str) else "",
                       reverse=True)
        transcript = next(item["name"] for item in available if item.get("name") in names)
        segments = []
        languages = Counter()
        total = 0
        for entry in page("/v2/" + transcript + "/entries", "transcriptEntries", access, pages=30):
            start, end, value = parse_time(entry.get("startTime")), parse_time(entry.get("endTime")), entry.get("text")
            if not start or not end or not isinstance(value, str) or not value.strip():
                continue
            first = max(0, round((start - started).total_seconds() * 1000))
            last = round((end - started).total_seconds() * 1000)
            if last <= first:
                continue
            text = value.strip()
            total += len(text.encode("utf-8"))
            if len(text) > 12000 or total > 2 * 1024 * 1024:
                raise CalendarError("La transcripción de Meet excede el tamaño admitido.")
            lang = entry.get("languageCode")
            if isinstance(lang, str) and re.fullmatch(r"[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})*", lang):
                languages[lang.split("-")[0].lower()] += 1
            segments.append({"start_ms": first, "end_ms": last, "text": text})
        if segments:
            segments.sort(key=lambda item: item["start_ms"])
            return transcript, languages.most_common(1)[0][0] if languages else "und", [
                {"id": i, **segment} for i, segment in enumerate(segments, 1)
            ]
    raise CalendarError("Google Meet no muestra una transcripción terminada para ese enlace.")
