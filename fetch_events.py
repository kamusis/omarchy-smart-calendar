#!/usr/bin/env python3
"""Fetch and parse configured HTTPS ICS calendars for the Omarchy clock panel.

Reads calendar URLs from ~/.config/omarchy/calendar.json (never via CLI args)
and emits bounded, plain-text JSON events grouped by local date (yyyy-MM-dd).
"""

from __future__ import annotations

import argparse
import calendar as pycal
import datetime as dt
import hashlib
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

CONFIG_PATH = Path.home() / ".config" / "omarchy" / "calendar.json"
CACHE_PATH = Path.home() / ".cache" / "omarchy" / "calendar-events.json"

MAX_CALENDARS = 10
MAX_ICS_BYTES = 5 * 1024 * 1024  # 5 MiB per feed
HTTP_TIMEOUT_SECONDS = 12
MAX_TOTAL_OCCURRENCES = 2000
MAX_EVENTS_PER_DAY = 50
MAX_TITLE_LEN = 160
MAX_LOCATION_LEN = 120
MAX_CALENDAR_NAME_LEN = 40
MAX_RRULE_ITERATIONS = 5000

DEFAULT_CALENDAR_COLORS = [
    "#7eb6ff",  # sky pastel
    "#f598b0",  # rose pastel
    "#7bd9a8",  # mint pastel
    "#f6cc6e",  # amber pastel
    "#c1a3f9",  # lavender pastel
    "#78d8e6",  # cyan pastel
    "#f6ab7a",  # peach pastel
    "#a8c9f9",  # periwinkle pastel
]

MEETING_PROVIDERS = [
    ("zoom.us", "Zoom"),
    ("meet.google.com", "Google Meet"),
    ("teams.microsoft.com", "Teams"),
    ("teams.live.com", "Teams"),
    ("webex.com", "Webex"),
    ("meeting.tencent.com", "Tencent Meeting"),
    ("voovmeeting.com", "VooV Meeting"),
    ("vc.feishu.cn", "Feishu"),
    ("meeting.dingtalk.com", "DingTalk"),
    ("meet.jit.si", "Jitsi"),
    ("whereby.com", "Whereby"),
]

URL_RE = re.compile(r"https://[^\s<>\"')\]）}]+")
MEETING_CODE_RE = re.compile(
    r"(?:会议号|會議號|meeting\s*(?:id|code))\s*[:：#]?\s*([0-9][0-9\-\s]{7,14}[0-9])",
    re.IGNORECASE,
)


def normalize_hex_color(raw: str | None, fallback_index: int = 0) -> str:
    text = str(raw or "").strip()
    if re.match(r"^#[0-9a-fA-F]{6}$", text):
        return text.lower()
    return DEFAULT_CALENDAR_COLORS[fallback_index % len(DEFAULT_CALENDAR_COLORS)]


def extract_meeting_link(*texts: str | None) -> tuple[str, str]:
    """Return (meeting_url, provider_label) for known HTTPS links or Tencent/WeCom meeting codes."""
    cleaned_texts: list[str] = []
    for raw in texts:
        if not raw:
            continue
        cleaned = clean_text(raw, 2000)
        cleaned_texts.append(cleaned)
        for m in URL_RE.finditer(cleaned):
            candidate = m.group(0).rstrip(".,;:!?")
            try:
                host = (urllib.parse.urlparse(candidate).hostname or "").lower()
            except ValueError:
                continue
            for domain, label in MEETING_PROVIDERS:
                if host == domain or host.endswith("." + domain):
                    return candidate, label

    for cleaned in cleaned_texts:
        m = MEETING_CODE_RE.search(cleaned)
        if not m:
            continue
        digits = re.sub(r"[^0-9]", "", m.group(1))
        if re.fullmatch(r"[0-9]{9,11}", digits):
            return f"wemeet://page/inmeeting?meeting_code={digits}", "Tencent Meeting"
    return "", ""

WEEKDAY_MAP = {
    "MO": 0,
    "TU": 1,
    "WE": 2,
    "TH": 3,
    "FR": 4,
    "SA": 5,
    "SU": 6,
}

WINDOWS_TZ_MAP = {
    "China Standard Time": "Asia/Shanghai",
    "Taipei Standard Time": "Asia/Taipei",
    "Tokyo Standard Time": "Asia/Tokyo",
    "Korea Standard Time": "Asia/Seoul",
    "Singapore Standard Time": "Asia/Singapore",
    "Pacific Standard Time": "America/Los_Angeles",
    "Mountain Standard Time": "America/Denver",
    "Central Standard Time": "America/Chicago",
    "Eastern Standard Time": "America/New_York",
    "GMT Standard Time": "Europe/London",
    "W. Europe Standard Time": "Europe/Berlin",
    "Central Europe Standard Time": "Europe/Budapest",
    "Romance Standard Time": "Europe/Paris",
    "Arabian Standard Time": "Asia/Dubai",
    "AUS Eastern Standard Time": "Australia/Sydney",
    "UTC": "UTC",
}


def local_tz() -> dt.tzinfo:
    return dt.datetime.now().astimezone().tzinfo or dt.timezone.utc


def resolve_tz(tzid: str | None) -> dt.tzinfo:
    if not tzid:
        return local_tz()
    cleaned = tzid.strip().strip('"')
    cleaned = WINDOWS_TZ_MAP.get(cleaned, cleaned)
    try:
        return ZoneInfo(cleaned)
    except ZoneInfoNotFoundError:
        return local_tz()


def clean_text(raw: str | None, max_len: int) -> str:
    if not raw:
        return ""
    # Unescape RFC 5545 text escapes
    out: list[str] = []
    i = 0
    n = len(raw)
    while i < n:
        ch = raw[i]
        if ch == "\\" and i + 1 < n:
            nxt = raw[i + 1]
            if nxt in ("n", "N"):
                out.append(" ")
            elif nxt in (",", ";", "\\"):
                out.append(nxt)
            else:
                out.append(nxt)
            i += 2
        else:
            out.append(ch)
            i += 1
    text = "".join(out)
    # Remove control characters and collapse whitespace
    text = re.sub(r"[\x00-\x1f\x7f]+", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > max_len:
        text = text[: max_len - 1].rstrip() + "…"
    return text


def unfold_lines(raw_text: str) -> list[str]:
    raw_text = raw_text.replace("\r\n", "\n").replace("\r", "\n")
    lines: list[str] = []
    for line in raw_text.split("\n"):
        if line.startswith((" ", "\t")) and lines:
            lines[-1] += line[1:]
        else:
            lines.append(line)
    return lines


def parse_ics_line(line: str) -> tuple[str, dict[str, str], str] | None:
    if ":" not in line:
        return None
    # Split on first colon outside quotes
    in_quote = False
    colon_idx = -1
    for idx, ch in enumerate(line):
        if ch == '"':
            in_quote = not in_quote
        elif ch == ":" and not in_quote:
            colon_idx = idx
            break
    if colon_idx <= 0:
        return None
    left = line[:colon_idx]
    value = line[colon_idx + 1 :]
    parts = left.split(";")
    name = parts[0].strip().upper()
    params: dict[str, str] = {}
    for part in parts[1:]:
        if "=" in part:
            k, v = part.split("=", 1)
            params[k.strip().upper()] = v.strip().strip('"')
    return name, params, value


def parse_ics_datetime(
    value: str, params: dict[str, str]
) -> tuple[dt.datetime | dt.date | None, bool]:
    val = value.strip()
    is_date_only = params.get("VALUE", "").upper() == "DATE" or (
        len(val) == 8 and val.isdigit()
    )
    if is_date_only:
        m = re.match(r"^(\d{4})(\d{2})(\d{2})$", val)
        if not m:
            return None, True
        try:
            return dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3))), True
        except ValueError:
            return None, True

    m = re.match(r"^(\d{4})(\d{2})(\d{2})T(\d{2})(\d{2})(\d{2})(Z)?$", val)
    if not m:
        return None, False
    try:
        naive = dt.datetime(
            int(m.group(1)),
            int(m.group(2)),
            int(m.group(3)),
            int(m.group(4)),
            int(m.group(5)),
            int(m.group(6)),
        )
    except ValueError:
        return None, False

    if m.group(7) == "Z":
        return naive.replace(tzinfo=dt.timezone.utc), False
    tz = resolve_tz(params.get("TZID"))
    return naive.replace(tzinfo=tz), False


def parse_duration(val: str) -> dt.timedelta | None:
    m = re.match(
        r"^([+-])?P(?:(\d+)W)?(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?$",
        val.strip(),
    )
    if not m:
        return None
    sign = -1 if m.group(1) == "-" else 1
    weeks = int(m.group(2) or 0)
    days = int(m.group(3) or 0)
    hours = int(m.group(4) or 0)
    minutes = int(m.group(5) or 0)
    seconds = int(m.group(6) or 0)
    return sign * dt.timedelta(
        weeks=weeks, days=days, hours=hours, minutes=minutes, seconds=seconds
    )


def recurrence_key(val: dt.datetime | dt.date, all_day: bool) -> str:
    if all_day:
        if isinstance(val, dt.datetime):
            return val.date().isoformat()
        return val.isoformat()
    assert isinstance(val, dt.datetime)
    return val.astimezone(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def parse_rrule(rule_str: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for token in rule_str.strip().split(";"):
        if "=" in token:
            k, v = token.split("=", 1)
            out[k.strip().upper()] = v.strip().upper()
    return out


def add_months(year: int, month: int, delta: int) -> tuple[int, int]:
    total = (year * 12 + (month - 1)) + delta
    return total // 12, (total % 12) + 1


def nth_weekday_in_month(year: int, month: int, weekday: int, nth: int) -> int | None:
    days_in_month = pycal.monthrange(year, month)[1]
    matches = [
        d for d in range(1, days_in_month + 1) if dt.date(year, month, d).weekday() == weekday
    ]
    if nth > 0:
        return matches[nth - 1] if nth <= len(matches) else None
    if nth < 0:
        idx = len(matches) + nth
        return matches[idx] if 0 <= idx < len(matches) else None
    return None


def make_candidate(
    base: dt.datetime | dt.date, target_date: dt.date, all_day: bool
) -> dt.datetime | dt.date:
    if all_day:
        return target_date
    assert isinstance(base, dt.datetime)
    return dt.datetime(
        target_date.year,
        target_date.month,
        target_date.day,
        base.hour,
        base.minute,
        base.second,
        tzinfo=base.tzinfo,
    )


def expand_rrule(
    start: dt.datetime | dt.date,
    all_day: bool,
    rrule_str: str,
    window_start: dt.date,
    window_end: dt.date,
) -> list[dt.datetime | dt.date]:
    rule = parse_rrule(rrule_str)
    freq = rule.get("FREQ")
    if freq not in ("DAILY", "WEEKLY", "MONTHLY", "YEARLY"):
        return [start]

    try:
        interval = max(1, int(rule.get("INTERVAL", "1")))
    except ValueError:
        interval = 1

    max_count: int | None = None
    if "COUNT" in rule:
        try:
            max_count = max(1, int(rule["COUNT"]))
        except ValueError:
            max_count = None

    until_val: dt.datetime | dt.date | None = None
    if "UNTIL" in rule:
        parsed_until, _ = parse_ics_datetime(rule["UNTIL"], {})
        if parsed_until is not None:
            until_val = parsed_until

    def after_until(cand: dt.datetime | dt.date) -> bool:
        if until_val is None:
            return False
        if all_day:
            c_date = cand.date() if isinstance(cand, dt.datetime) else cand
            u_date = until_val.date() if isinstance(until_val, dt.datetime) else until_val
            return c_date > u_date
        assert isinstance(cand, dt.datetime)
        if isinstance(until_val, dt.datetime):
            return cand.astimezone(dt.timezone.utc) > until_val.astimezone(dt.timezone.utc)
        return cand.date() > until_val

    def cand_date(cand: dt.datetime | dt.date) -> dt.date:
        return cand.date() if isinstance(cand, dt.datetime) else cand

    start_date = cand_date(start)
    # Give a small padding before window_start to catch multi-day events starting just before
    keep_from = window_start - dt.timedelta(days=14)
    keep_until = window_end + dt.timedelta(days=2)

    results: list[dt.datetime | dt.date] = []
    seen_count = 0
    iterations = 0

    def emit(cand: dt.datetime | dt.date) -> bool:
        nonlocal seen_count
        if all_day:
            if cand_date(cand) < start_date:
                return True
        else:
            assert isinstance(cand, dt.datetime) and isinstance(start, dt.datetime)
            if cand.astimezone(dt.timezone.utc) < start.astimezone(dt.timezone.utc):
                return True
        if after_until(cand):
            return False
        seen_count += 1
        c_d = cand_date(cand)
        if keep_from <= c_d <= keep_until:
            results.append(cand)
        if max_count is not None and seen_count >= max_count:
            return False
        if c_d > keep_until:
            return False
        return True

    if freq == "DAILY":
        cur_date = start_date
        if max_count is None and cur_date < keep_from:
            skip_days = ((keep_from - cur_date).days // interval) * interval
            cur_date += dt.timedelta(days=skip_days)
        while iterations < MAX_RRULE_ITERATIONS:
            iterations += 1
            if cur_date > keep_until:
                break
            if not emit(make_candidate(start, cur_date, all_day)):
                break
            cur_date += dt.timedelta(days=interval)

    elif freq == "WEEKLY":
        byday_raw = rule.get("BYDAY", "")
        if byday_raw:
            weekdays = sorted(
                {WEEKDAY_MAP[p[-2:]] for p in byday_raw.split(",") if p[-2:] in WEEKDAY_MAP}
            )
        else:
            weekdays = [start_date.weekday()]
        if not weekdays:
            weekdays = [start_date.weekday()]
        week_monday = start_date - dt.timedelta(days=start_date.weekday())
        if max_count is None and week_monday < keep_from - dt.timedelta(days=7):
            skip_weeks = (((keep_from - week_monday).days // 7) // interval) * interval
            week_monday += dt.timedelta(weeks=max(0, skip_weeks - interval))
        stop = False
        while iterations < MAX_RRULE_ITERATIONS and not stop:
            iterations += 1
            if week_monday > keep_until + dt.timedelta(days=7):
                break
            for wd in weekdays:
                d = week_monday + dt.timedelta(days=wd)
                if not emit(make_candidate(start, d, all_day)):
                    stop = True
                    break
            week_monday += dt.timedelta(weeks=interval)

    elif freq == "MONTHLY":
        byday_raw = rule.get("BYDAY", "")
        bymonthday_raw = rule.get("BYMONTHDAY", "")
        year, month = start_date.year, start_date.month
        if max_count is None and (year, month) < (keep_from.year, keep_from.month):
            diff_months = (keep_from.year - year) * 12 + (keep_from.month - month)
            skip_m = (diff_months // interval) * interval
            year, month = add_months(year, month, max(0, skip_m - interval))
        stop = False
        while iterations < MAX_RRULE_ITERATIONS and not stop:
            iterations += 1
            if dt.date(year, month, 1) > keep_until:
                break
            days_in_month = pycal.monthrange(year, month)[1]
            candidate_days: list[int] = []
            if byday_raw:
                for token in byday_raw.split(","):
                    m = re.match(r"^([+-]?\d+)?(MO|TU|WE|TH|FR|SA|SU)$", token.strip())
                    if not m:
                        continue
                    wd = WEEKDAY_MAP[m.group(2)]
                    if m.group(1):
                        d_num = nth_weekday_in_month(year, month, wd, int(m.group(1)))
                        if d_num is not None:
                            candidate_days.append(d_num)
                    else:
                        candidate_days.extend(
                            d
                            for d in range(1, days_in_month + 1)
                            if dt.date(year, month, d).weekday() == wd
                        )
            elif bymonthday_raw:
                for token in bymonthday_raw.split(","):
                    try:
                        md = int(token)
                    except ValueError:
                        continue
                    d_num = md if md > 0 else (days_in_month + 1 + md)
                    if 1 <= d_num <= days_in_month:
                        candidate_days.append(d_num)
            else:
                if start_date.day <= days_in_month:
                    candidate_days.append(start_date.day)

            for d_num in sorted(set(candidate_days)):
                d = dt.date(year, month, d_num)
                if not emit(make_candidate(start, d, all_day)):
                    stop = True
                    break
            year, month = add_months(year, month, interval)

    elif freq == "YEARLY":
        year = start_date.year
        bymonth_raw = rule.get("BYMONTH", "")
        months = [start_date.month]
        if bymonth_raw:
            parsed_m = []
            for tok in bymonth_raw.split(","):
                try:
                    m_num = int(tok)
                    if 1 <= m_num <= 12:
                        parsed_m.append(m_num)
                except ValueError:
                    pass
            if parsed_m:
                months = sorted(set(parsed_m))
        if max_count is None and year < keep_from.year:
            skip_y = ((keep_from.year - year) // interval) * interval
            year += max(0, skip_y - interval)
        stop = False
        while iterations < MAX_RRULE_ITERATIONS and not stop:
            iterations += 1
            if year > keep_until.year + 1:
                break
            for m_num in months:
                days_in_month = pycal.monthrange(year, m_num)[1]
                if start_date.day <= days_in_month:
                    d = dt.date(year, m_num, start_date.day)
                    if not emit(make_candidate(start, d, all_day)):
                        stop = True
                        break
            year += interval

    return results


def parse_ics_events(
    ics_text: str,
    calendar_name: str,
    window_start: dt.date,
    window_end: dt.date,
    calendar_color: str = DEFAULT_CALENDAR_COLORS[0],
) -> list[dict]:
    lines = unfold_lines(ics_text)
    raw_events: list[dict] = []
    cur: dict | None = None
    in_subcomponent = 0

    for line in lines:
        upper = line.strip().upper()
        if upper == "BEGIN:VEVENT":
            cur = {"exdates": []}
            in_subcomponent = 0
            continue
        if upper == "END:VEVENT":
            if cur is not None:
                raw_events.append(cur)
            cur = None
            in_subcomponent = 0
            continue
        if cur is None:
            continue
        if upper.startswith("BEGIN:"):
            in_subcomponent += 1
            continue
        if upper.startswith("END:"):
            in_subcomponent = max(0, in_subcomponent - 1)
            continue
        if in_subcomponent > 0:
            continue

        parsed = parse_ics_line(line)
        if not parsed:
            continue
        name, params, value = parsed
        if name == "UID":
            cur["uid"] = value.strip()
        elif name == "SUMMARY":
            cur["summary"] = value
        elif name == "LOCATION":
            cur["location"] = value
        elif name == "DESCRIPTION":
            cur["description"] = value
        elif name == "X-GOOGLE-CONFERENCE":
            cur["conference"] = value
        elif name == "STATUS":
            cur["status"] = value.strip().upper()
        elif name == "RRULE":
            cur["rrule"] = value.strip()
        elif name == "DTSTART":
            cur["dtstart"] = (value, params)
        elif name == "DTEND":
            cur["dtend"] = (value, params)
        elif name == "DURATION":
            cur["duration"] = value.strip()
        elif name == "RECURRENCE-ID":
            cur["recurrence_id"] = (value, params)
        elif name == "EXDATE":
            for item in value.split(","):
                cur["exdates"].append((item.strip(), params))

    # Track RECURRENCE-ID overrides so master recurring events skip replaced instances
    overrides: dict[str, set[str]] = {}
    for ev in raw_events:
        uid = ev.get("uid", "")
        if uid and "recurrence_id" in ev:
            rec_dt, rec_all_day = parse_ics_datetime(*ev["recurrence_id"])
            if rec_dt is not None:
                overrides.setdefault(uid, set()).add(recurrence_key(rec_dt, rec_all_day))

    tz_local = local_tz()
    occurrences: list[dict] = []

    for ev in raw_events:
        if ev.get("status") == "CANCELLED":
            continue
        if "dtstart" not in ev:
            continue
        start_val, all_day = parse_ics_datetime(*ev["dtstart"])
        if start_val is None:
            continue

        # Compute event duration
        duration: dt.timedelta
        if "dtend" in ev:
            end_val, end_all_day = parse_ics_datetime(*ev["dtend"])
            if end_val is not None:
                if all_day:
                    s_d = start_val.date() if isinstance(start_val, dt.datetime) else start_val
                    e_d = end_val.date() if isinstance(end_val, dt.datetime) else end_val
                    duration = max(dt.timedelta(days=1), dt.timedelta(days=(e_d - s_d).days))
                else:
                    assert isinstance(start_val, dt.datetime)
                    if isinstance(end_val, dt.datetime):
                        duration = max(
                            dt.timedelta(0),
                            end_val.astimezone(dt.timezone.utc)
                            - start_val.astimezone(dt.timezone.utc),
                        )
                    else:
                        duration = dt.timedelta(hours=1)
            else:
                duration = dt.timedelta(days=1) if all_day else dt.timedelta(0)
        elif "duration" in ev:
            parsed_dur = parse_duration(ev["duration"])
            duration = (
                parsed_dur
                if parsed_dur is not None and parsed_dur >= dt.timedelta(0)
                else (dt.timedelta(days=1) if all_day else dt.timedelta(0))
            )
        else:
            duration = dt.timedelta(days=1) if all_day else dt.timedelta(0)

        exdate_keys: set[str] = set()
        for ex_val, ex_params in ev.get("exdates", []):
            ex_dt, ex_all_day = parse_ics_datetime(ex_val, ex_params)
            if ex_dt is not None:
                exdate_keys.add(recurrence_key(ex_dt, ex_all_day))

        uid = ev.get("uid", "")
        if "rrule" in ev and "recurrence_id" not in ev:
            starts = expand_rrule(start_val, all_day, ev["rrule"], window_start, window_end)
            override_keys = overrides.get(uid, set())
        else:
            starts = [start_val]
            override_keys = set()

        title = clean_text(ev.get("summary"), MAX_TITLE_LEN) or "(Untitled)"
        location = clean_text(ev.get("location"), MAX_LOCATION_LEN)
        meeting_url, meeting_provider = extract_meeting_link(
            ev.get("conference"), ev.get("location"), ev.get("description")
        )

        for occ_start in starts:
            key = recurrence_key(occ_start, all_day)
            if key in exdate_keys or key in override_keys:
                continue

            if all_day:
                s_date = occ_start.date() if isinstance(occ_start, dt.datetime) else occ_start
                span_days = max(1, duration.days)
                e_date_inclusive = s_date + dt.timedelta(days=span_days - 1)
                if e_date_inclusive < window_start or s_date > window_end:
                    continue
                cur_d = max(s_date, window_start)
                last_d = min(e_date_inclusive, window_end)
                while cur_d <= last_d:
                    occurrences.append(
                        {
                            "date": cur_d.isoformat(),
                            "title": title,
                            "time": "",
                            "allDay": True,
                            "location": location,
                            "calendar": calendar_name,
                            "calendarColor": calendar_color,
                            "sortKey": "00:00",
                            "startIso": "",
                            "endIso": "",
                            "meetingUrl": meeting_url,
                            "meetingProvider": meeting_provider,
                        }
                    )
                    cur_d += dt.timedelta(days=1)
            else:
                assert isinstance(occ_start, dt.datetime)
                local_start = occ_start.astimezone(tz_local)
                local_end = (occ_start.astimezone(dt.timezone.utc) + duration).astimezone(
                    tz_local
                )
                s_date = local_start.date()
                # If an event ends at 00:00 on the next day, treat it as ending on the previous day
                if (
                    duration > dt.timedelta(0)
                    and local_end.hour == 0
                    and local_end.minute == 0
                    and local_end.second == 0
                    and local_end.date() > s_date
                ):
                    e_date = local_end.date() - dt.timedelta(days=1)
                else:
                    e_date = local_end.date()

                if e_date < window_start or s_date > window_end:
                    continue

                cur_d = max(s_date, window_start)
                last_d = min(e_date, window_end)
                while cur_d <= last_d:
                    if s_date == e_date:
                        if duration > dt.timedelta(0):
                            time_str = (
                                f"{local_start.strftime('%H:%M')} - {local_end.strftime('%H:%M')}"
                            )
                        else:
                            time_str = local_start.strftime("%H:%M")
                        sort_key = local_start.strftime("%H:%M")
                    elif cur_d == s_date:
                        time_str = f"{local_start.strftime('%H:%M')} →"
                        sort_key = local_start.strftime("%H:%M")
                    elif cur_d == e_date:
                        time_str = f"→ {local_end.strftime('%H:%M')}"
                        sort_key = "00:01"
                    else:
                        time_str = ""
                        sort_key = "00:00"

                    occurrences.append(
                        {
                            "date": cur_d.isoformat(),
                            "title": title,
                            "time": time_str,
                            "allDay": cur_d != s_date and cur_d != e_date,
                            "location": location,
                            "calendar": calendar_name,
                            "calendarColor": calendar_color,
                            "sortKey": sort_key,
                            "startIso": local_start.isoformat(timespec="seconds") if cur_d == s_date else "",
                            "endIso": local_end.isoformat(timespec="seconds"),
                            "meetingUrl": meeting_url,
                            "meetingProvider": meeting_provider,
                        }
                    )
                    cur_d += dt.timedelta(days=1)

            if len(occurrences) >= MAX_TOTAL_OCCURRENCES:
                break
        if len(occurrences) >= MAX_TOTAL_OCCURRENCES:
            break

    return occurrences


class _HttpsOnlyRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Allow at most 5 redirects strictly over HTTPS (no scheme downgrades or local file schemes)."""

    def __init__(self, max_hops: int = 5) -> None:
        super().__init__()
        self._max_hops = max_hops
        self._hops = 0

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[override]
        self._hops += 1
        if self._hops > self._max_hops:
            raise urllib.error.HTTPError(req.full_url, code, "Too many redirects", headers, fp)
        resolved = urllib.parse.urljoin(req.full_url, newurl)
        parsed = urllib.parse.urlparse(resolved)
        if parsed.scheme.lower() != "https" or not parsed.hostname:
            raise urllib.error.HTTPError(req.full_url, code, "Non-HTTPS redirect blocked", headers, fp)
        new_req = super().redirect_request(req, fp, code, msg, headers, resolved)
        if new_req is not None:
            for sensitive in ("Authorization", "Cookie"):
                new_req.remove_header(sensitive)
        return new_req


def fetch_https_ics(url: str) -> str:
    parsed = urllib.parse.urlparse((url or "").strip())
    if parsed.scheme.lower() != "https" or not parsed.hostname:
        raise ValueError("Only https:// ICS URLs are permitted")
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "Omarchy-Smart-Calendar/1.0 (+https://github.com/kamusis/omarchy-smart-calendar)"},
    )
    opener = urllib.request.OpenerDirector()
    opener.add_handler(urllib.request.HTTPSHandler())
    opener.add_handler(_HttpsOnlyRedirectHandler())
    opener.add_handler(urllib.request.HTTPErrorProcessor())
    opener.add_handler(urllib.request.HTTPDefaultErrorHandler())
    with opener.open(req, timeout=HTTP_TIMEOUT_SECONDS) as resp:
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = resp.read(65536)
            if not chunk:
                break
            total += len(chunk)
            if total > MAX_ICS_BYTES:
                raise ValueError("ICS response exceeds 5 MiB limit")
            chunks.append(chunk)
    return b"".join(chunks).decode("utf-8", errors="replace")


def group_events(occurrences: list[dict]) -> dict[str, list[dict]]:
    grouped: dict[str, list[dict]] = {}
    for occ in occurrences:
        d = occ["date"]
        bucket = grouped.setdefault(d, [])
        if len(bucket) >= MAX_EVENTS_PER_DAY:
            continue
        raw_key = f"{d}|{occ['sortKey']}|{occ['title']}|{occ['location']}"
        travel_key = hashlib.sha256(raw_key.encode("utf-8")).hexdigest()[:16]
        bucket.append(
            {
                "title": occ["title"],
                "time": occ["time"],
                "allDay": occ["allDay"],
                "location": occ["location"],
                "calendar": occ["calendar"],
                "calendarColor": occ.get("calendarColor", DEFAULT_CALENDAR_COLORS[0]),
                "sortKey": occ["sortKey"],
                "startIso": occ.get("startIso", ""),
                "endIso": occ.get("endIso", ""),
                "meetingUrl": occ.get("meetingUrl", ""),
                "meetingProvider": occ.get("meetingProvider", ""),
                "travelKey": travel_key,
            }
        )
    for d, items in grouped.items():
        items.sort(key=lambda x: (0 if x["allDay"] else 1, x["sortKey"], x["title"]))
    return grouped


def write_cache(payload: dict) -> None:
    try:
        CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = CACHE_PATH.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False)
        os.replace(tmp, CACHE_PATH)
    except OSError:
        pass


def trigger_travel_enrichment(config_path: Path) -> None:
    worker = Path(__file__).resolve().parent / "enrich_travel.py"
    if not worker.exists():
        return
    try:
        subprocess.Popen(
            [sys.executable, str(worker), "--config", str(config_path)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            close_fds=True,
        )
    except OSError:
        pass


def load_config(path: Path) -> tuple[list[dict], int, bool]:
    if not path.exists():
        return [], 15, False
    with path.open("r", encoding="utf-8") as fh:
        data = json.load(fh)
    refresh = data.get("refreshMinutes", 15)
    try:
        refresh = max(0, min(1440, int(refresh)))
    except (TypeError, ValueError):
        refresh = 15

    wecom_cfg = data.get("wecomSync") if isinstance(data, dict) else None
    wecom_enabled = bool(isinstance(wecom_cfg, dict) and wecom_cfg.get("enabled") is True)

    calendars: list[dict] = []
    raw_cals = data.get("calendars", [])
    if isinstance(raw_cals, list):
        for idx, entry in enumerate(raw_cals[:MAX_CALENDARS]):
            if not isinstance(entry, dict):
                continue
            url = str(entry.get("url", "")).strip()
            if not url:
                continue
            name = clean_text(str(entry.get("name", "Calendar")), MAX_CALENDAR_NAME_LEN)
            color = normalize_hex_color(entry.get("color"), idx)
            calendars.append({"name": name or "Calendar", "url": url, "color": color})
    return calendars, refresh, wecom_enabled


def main() -> int:
    parser = argparse.ArgumentParser(description="Fetch ICS events for Omarchy clock panel.")
    parser.add_argument("--config", type=Path, default=CONFIG_PATH)
    parser.add_argument("--start", type=str, default="")
    parser.add_argument("--end", type=str, default="")
    parser.add_argument("--test-ics", type=Path, default=None)
    parser.add_argument("--no-cache", action="store_true")
    args = parser.parse_args()

    today = dt.datetime.now().astimezone().date()
    try:
        window_start = (
            dt.date.fromisoformat(args.start) if args.start else today - dt.timedelta(days=45)
        )
        window_end = (
            dt.date.fromisoformat(args.end) if args.end else today + dt.timedelta(days=180)
        )
    except ValueError:
        window_start = today - dt.timedelta(days=45)
        window_end = today + dt.timedelta(days=180)

    now_iso = dt.datetime.now().astimezone().isoformat(timespec="seconds")

    if args.test_ics is not None:
        ics_text = args.test_ics.read_text(encoding="utf-8")
        occs = parse_ics_events(ics_text, "Test", window_start, window_end)
        payload = {
            "status": "ok",
            "error": "",
            "updatedAt": now_iso,
            "refreshMinutes": 15,
            "calendarCount": 1,
            "eventsByDate": group_events(occs),
        }
        print(json.dumps(payload, ensure_ascii=False))
        return 0

    try:
        calendars, refresh_minutes, wecom_sync_enabled = load_config(args.config)
    except (OSError, json.JSONDecodeError) as exc:
        payload = {
            "status": "error",
            "error": f"Invalid calendar.json: {exc}",
            "updatedAt": now_iso,
            "refreshMinutes": 15,
            "calendarCount": 0,
            "wecomSyncEnabled": False,
            "eventsByDate": {},
        }
        print(json.dumps(payload, ensure_ascii=False))
        return 0

    if not calendars:
        payload = {
            "status": "unconfigured",
            "error": "",
            "updatedAt": now_iso,
            "refreshMinutes": refresh_minutes,
            "calendarCount": 0,
            "wecomSyncEnabled": wecom_sync_enabled,
            "eventsByDate": {},
        }
        if not args.no_cache:
            write_cache(payload)
        print(json.dumps(payload, ensure_ascii=False))
        return 0

    all_occs: list[dict] = []
    errors: list[str] = []
    for cal in calendars:
        try:
            ics_text = fetch_https_ics(cal["url"])
            occs = parse_ics_events(ics_text, cal["name"], window_start, window_end, cal["color"])
            all_occs.extend(occs)
        except (urllib.error.URLError, ValueError, TimeoutError, OSError) as exc:
            errors.append(f"{cal['name']}: {exc}")

    cal_meta = [{"name": cal["name"], "color": cal["color"]} for cal in calendars]
    if not all_occs and errors:
        payload = {
            "status": "error",
            "error": "; ".join(errors)[:160],
            "updatedAt": now_iso,
            "refreshMinutes": refresh_minutes,
            "calendarCount": len(calendars),
            "calendars": cal_meta,
            "wecomSyncEnabled": wecom_sync_enabled,
            "eventsByDate": {},
        }
    else:
        payload = {
            "status": "ok",
            "error": "; ".join(errors)[:160] if errors else "",
            "updatedAt": now_iso,
            "refreshMinutes": refresh_minutes,
            "calendarCount": len(calendars),
            "calendars": cal_meta,
            "wecomSyncEnabled": wecom_sync_enabled,
            "eventsByDate": group_events(all_occs),
        }

    if not args.no_cache:
        write_cache(payload)
        if payload.get("status") == "ok":
            trigger_travel_enrichment(args.config)

    print(json.dumps(payload, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
