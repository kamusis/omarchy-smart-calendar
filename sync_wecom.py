#!/usr/bin/env python3
"""Optional, opt-in one-way sync from WeCom (wecom-cli) to Google Calendar.

Disabled by default (`wecomSync.enabled: false` in ~/.config/omarchy/calendar.json).
When enabled, periodically mirrors upcoming WeCom meetings and calendar schedules
into Google Calendar (WeCom -> Google Calendar only) with full idempotency:
  - Create newly added WeCom events (skipping pre-existing similar manual events)
  - Update modified WeCom events in place (matched via private extended property)
  - Delete managed Google Calendar events removed from WeCom inside the sync window
  - Silently skip without error if `wecom-cli` is not installed, not authorized,
    or Google Calendar OAuth has not been configured yet.

Uses Python 3 standard library only (zero third-party dependencies).
"""

from __future__ import annotations

import argparse
import base64
import datetime as dt
import fcntl
import hashlib
import html
import http.server
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

CONFIG_PATH = Path.home() / ".config" / "omarchy" / "calendar.json"
DEFAULT_OAUTH_CLIENT_PATH = Path.home() / ".config" / "omarchy" / "google-oauth-client.json"
DEFAULT_TOKEN_PATH = Path.home() / ".config" / "omarchy" / "wecom-gcal-token.json"
STATE_PATH = Path.home() / ".cache" / "omarchy" / "calendar-wecom-sync.json"
LOCK_PATH = Path.home() / ".cache" / "omarchy" / "calendar-wecom-sync.lock"

GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_CALENDAR_API = "https://www.googleapis.com/calendar/v3"
GOOGLE_CALENDAR_SCOPE = "https://www.googleapis.com/auth/calendar.events"
ALLOWED_GOOGLE_HOSTS = {"oauth2.googleapis.com", "www.googleapis.com"}

MANAGED_PROP_FLAG = "omarchyWecomSync"
MANAGED_PROP_KEY = "wecomKey"
MANAGED_PROP_HASH = "wecomHash"
MANAGED_PROP_SOURCE = "wecomSource"

USER_AGENT = "Omarchy-Smart-Calendar/1.0 (+https://github.com/kamusis/omarchy-smart-calendar)"
SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")

HTTP_TIMEOUT_SECONDS = 20
CLI_TIMEOUT_SECONDS = 25
MAX_MEETING_PAGES = 20
MAX_LOOKAHEAD_DAYS = 28  # WeCom calendar schedules API rejects spans >= 30 days (error 90747)
MAX_TITLE_LEN = 200
MAX_LOCATION_LEN = 160
MAX_DESCRIPTION_LEN = 4000
MAX_RESPONSE_BYTES = 8 * 1024 * 1024


class SyncAbortError(RuntimeError):
    """Raised when upstream data cannot be trusted so deletions must not run."""


def expand_path(raw: str, default: Path) -> Path:
    text = str(raw or "").strip()
    if not text:
        return default
    return Path(os.path.expanduser(text))


def clean_text(raw: Any, max_len: int, keep_newlines: bool = False) -> str:
    text = str(raw or "")
    if keep_newlines:
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]+", " ", text)
        lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in text.split("\n")]
        # Collapse runs of >2 blank lines
        collapsed: list[str] = []
        blank_run = 0
        for ln in lines:
            if not ln:
                blank_run += 1
                if blank_run <= 1:
                    collapsed.append("")
            else:
                blank_run = 0
                collapsed.append(ln)
        text = "\n".join(collapsed).strip()
    else:
        text = re.sub(r"[\x00-\x1f\x7f]+", " ", text)
        text = re.sub(r"\s+", " ", text).strip()
    if len(text) > max_len:
        text = text[: max_len - 1].rstrip() + "…"
    return text


def atomic_write_json(path: Path, payload: dict[str, Any], mode: int = 0o600) -> None:
    if path.is_symlink():
        raise OSError(f"Refusing to write through symlink: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".tmp.{secrets.token_hex(6)}")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    fd = os.open(tmp, flags, mode)
    try:
        os.fchmod(fd, mode)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    except Exception:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def load_wecom_config(config_path: Path) -> dict[str, Any]:
    defaults: dict[str, Any] = {
        "enabled": False,
        "syncIntervalMinutes": 30,
        "lookaheadDays": 14,
        "googleCalendarId": "primary",
        "googleOAuthClientFile": str(DEFAULT_OAUTH_CLIENT_PATH),
        "googleTokenFile": str(DEFAULT_TOKEN_PATH),
        "wecomBin": "",
        "includeMeetingRoomsInLocation": False,
        "includeMeetingCode": False,
        "titlePrefix": "",
        "syncMeetings": True,
        "syncSchedules": True,
        "skipExistingSimilarEvents": True,
    }
    if not config_path.exists():
        return defaults
    try:
        with config_path.open("r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, json.JSONDecodeError):
        return defaults
    raw = data.get("wecomSync") if isinstance(data, dict) else None
    if not isinstance(raw, dict):
        return defaults

    cfg = dict(defaults)
    cfg["enabled"] = bool(raw.get("enabled", False))
    try:
        cfg["syncIntervalMinutes"] = max(5, min(1440, int(raw.get("syncIntervalMinutes", 30))))
    except (TypeError, ValueError):
        cfg["syncIntervalMinutes"] = 30
    try:
        cfg["lookaheadDays"] = max(1, min(MAX_LOOKAHEAD_DAYS, int(raw.get("lookaheadDays", 14))))
    except (TypeError, ValueError):
        cfg["lookaheadDays"] = 14
    cal_id = str(raw.get("googleCalendarId", "primary")).strip()
    if not cal_id or re.search(r"[\x00-\x20/\\]", cal_id) or ".." in cal_id:
        cal_id = "primary"
    cfg["googleCalendarId"] = cal_id
    cfg["googleOAuthClientFile"] = str(raw.get("googleOAuthClientFile", "")).strip()
    cfg["googleTokenFile"] = str(raw.get("googleTokenFile", "")).strip()
    cfg["wecomBin"] = str(raw.get("wecomBin", "")).strip()
    cfg["includeMeetingRoomsInLocation"] = bool(raw.get("includeMeetingRoomsInLocation", False))
    cfg["includeMeetingCode"] = bool(raw.get("includeMeetingCode", False))
    cfg["titlePrefix"] = clean_text(raw.get("titlePrefix", ""), 32)
    cfg["syncMeetings"] = bool(raw.get("syncMeetings", True))
    cfg["syncSchedules"] = bool(raw.get("syncSchedules", True))
    cfg["skipExistingSimilarEvents"] = bool(raw.get("skipExistingSimilarEvents", True))
    return cfg


def _safe_id_str(val: Any) -> str:
    if isinstance(val, bool) or not isinstance(val, (str, int)):
        return ""
    return str(val).strip()


def _validate_optional_id(val: Any) -> tuple[str, bool]:
    """Parse an optional WeCom identifier, flagging malformed types or blank strings."""
    if val is None or val == "":
        return "", True
    if isinstance(val, bool) or not isinstance(val, (str, int)):
        return "", False
    cleaned = str(val).strip()
    if not cleaned:
        return "", False
    return cleaned, True


def _is_safe_wecom_executable(path_str: str) -> str | None:
    if not path_str:
        return None
    raw_path = Path(os.path.expanduser(path_str))
    if not raw_path.is_absolute():
        return None
    try:
        resolved = raw_path.resolve(strict=True)
    except OSError:
        return None
    if resolved.name not in ("wecom-cli",):
        return None
    if not resolved.is_file() or not os.access(resolved, os.X_OK):
        return None
    try:
        st = resolved.stat()
        parent_st = resolved.parent.stat()
        raw_parent_st = raw_path.parent.stat()
    except OSError:
        return None
    euid = os.geteuid()
    # Refuse binaries or parent directories owned by untrusted users or group/world-writable
    if st.st_uid not in (0, euid) or (st.st_mode & 0o022) != 0:
        return None
    if parent_st.st_uid not in (0, euid) or (parent_st.st_mode & 0o022) != 0:
        return None
    if raw_parent_st.st_uid not in (0, euid) or (raw_parent_st.st_mode & 0o022) != 0:
        return None
    return str(resolved)


def resolve_wecom_binary(configured: str = "") -> str | None:
    candidates: list[str] = []
    if configured:
        safe_cfg = _is_safe_wecom_executable(configured)
        if safe_cfg:
            return safe_cfg
        return None
    found = shutil.which("wecom-cli")
    if found:
        candidates.append(found)
    candidates.extend(
        [
            str(Path.home() / ".local" / "bin" / "wecom-cli"),
            "/usr/local/bin/wecom-cli",
            "/usr/bin/wecom-cli",
        ]
    )
    for cand in candidates:
        safe = _is_safe_wecom_executable(cand)
        if safe:
            return safe
    return None


def run_wecom_cmd(wecom_bin: str, args: list[str], timeout: int = CLI_TIMEOUT_SECONDS) -> tuple[int, str, str]:
    try:
        proc = subprocess.run(
            [wecom_bin, *args],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=timeout,
            check=False,
        )
        return proc.returncode, proc.stdout or "", proc.stderr or ""
    except (OSError, subprocess.TimeoutExpired) as exc:
        return -1, "", str(exc)


def check_wecom_authorized(wecom_bin: str) -> bool:
    code, stdout, _ = run_wecom_cmd(wecom_bin, ["auth", "show", "--status"], timeout=10)
    if code != 0:
        return False
    text = stdout.strip().lower()
    if not text:
        return False
    # Handle plain "authorized" or JSON {"status": "authorized"}
    if text == "authorized":
        return True
    try:
        obj = json.loads(stdout)
        if isinstance(obj, dict):
            status = str(obj.get("status", "")).strip().lower()
            if status == "authorized":
                return True
            if obj.get("authorized") is True:
                return True
    except json.JSONDecodeError:
        pass
    # Match standalone word "authorized" while rejecting "unauthorized" / "not authorized"
    if re.search(r"(?<![a-z])authorized(?![a-z])", text) and not re.search(
        r"(unauthorized|not\s+authorized)", text
    ):
        return True
    return False


def parse_wecom_json_output(stdout: str, context: str) -> dict[str, Any]:
    try:
        data = json.loads(stdout)
    except json.JSONDecodeError as exc:
        raise SyncAbortError(f"wecom-cli {context} returned invalid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise SyncAbortError(f"wecom-cli {context} returned non-object JSON")
    if "error" in data and data["error"]:
        err = data["error"]
        msg = err.get("message", str(err)) if isinstance(err, dict) else str(err)
        raise SyncAbortError(f"wecom-cli {context} error: {msg}")
    return data


def parse_wecom_datetime(raw: str, tz_info: Any = None) -> dt.datetime | None:
    text = str(raw or "").strip()
    if not text:
        return None
    tz: dt.tzinfo = SHANGHAI_TZ
    if isinstance(tz_info, dict):
        offset = tz_info.get("timezone_offset")
        if isinstance(offset, (int, float)) and -43200 <= int(offset) <= 50400:
            tz = dt.timezone(dt.timedelta(seconds=int(offset)))
        else:
            tz_id = str(tz_info.get("timezone_id", "")).strip()
            if tz_id:
                try:
                    tz = ZoneInfo(tz_id)
                except Exception:
                    tz = SHANGHAI_TZ

    # Try ISO 8601 first
    try:
        parsed = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=tz)
        return parsed
    except ValueError:
        pass

    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            parsed = dt.datetime.strptime(text, fmt)
            return parsed.replace(tzinfo=tz)
        except ValueError:
            continue
    return None


def parse_rfc3339(raw: str) -> dt.datetime | None:
    text = str(raw or "").strip()
    if not text:
        return None
    try:
        parsed = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.timezone.utc)
        return parsed
    except ValueError:
        return None


def _is_non_bool_int(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool)


def _validate_wecom_list_bucket(
    data: dict[str, Any],
    list_key: str,
    count_key: str,
    reason_prefix: str,
    check_count_match: bool = True,
) -> tuple[list[dict[str, Any]], bool, list[str]]:
    """Validate a WeCom JSON list field and its companion *_count field.

    wecom-cli omits empty list keys (e.g. created_meetings) only when the
    companion *_count field is explicitly 0. Missing keys without count == 0,
    non-list payloads, non-dict entries, or count mismatches mark completeness
    as False so callers never treat a malformed/truncated response as empty.
    """
    reasons: list[str] = []
    valid_items: list[dict[str, Any]] = []
    complete = True

    has_count = count_key in data
    raw_count = data.get(count_key) if has_count else None
    if has_count and (not _is_non_bool_int(raw_count) or raw_count < 0):
        complete = False
        reasons.append(f"{reason_prefix}_invalid_count")

    if list_key in data:
        raw_list = data.get(list_key)
        if not isinstance(raw_list, list):
            complete = False
            reasons.append(f"{reason_prefix}_malformed_list")
        else:
            for item in raw_list:
                if isinstance(item, dict):
                    valid_items.append(item)
                else:
                    complete = False
                    if f"{reason_prefix}_malformed_item" not in reasons:
                        reasons.append(f"{reason_prefix}_malformed_item")
            if (
                check_count_match
                and has_count
                and _is_non_bool_int(raw_count)
                and len(valid_items) < raw_count
            ):
                complete = False
                reasons.append(f"{reason_prefix}_count_mismatch")
    else:
        if not (has_count and _is_non_bool_int(raw_count) and raw_count == 0):
            complete = False
            reasons.append(f"{reason_prefix}_missing_list")

    return valid_items, complete, reasons


def _paginated_bucket_counts_valid(page_stats: list[tuple[int, int | None]]) -> bool:
    """Validate declared *_count values across one or more pages.

    Accepts either:
    - per-page counts: every page with a declared count has items >= declared_count; or
    - cumulative total count: every page declares the same total count C and
      sum(items across all pages) >= C.
    """
    declared = [(n, c) for n, c in page_stats if c is not None]
    if not declared:
        return True
    if all(n >= c for n, c in declared):
        return True
    counts = {c for _, c in declared}
    if len(declared) == len(page_stats) and len(counts) == 1:
        total_declared = next(iter(counts))
        total_items = sum(n for n, _ in page_stats)
        if total_items >= total_declared:
            return True
    return False


def fetch_wecom_events(
    wecom_bin: str,
    window_start: dt.datetime,
    window_end: dt.datetime,
    sync_schedules: bool = True,
    sync_meetings: bool = True,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Fetch, merge, deduplicate, and normalize WeCom schedules + meetings.

    Returns ``(normalized_events, completeness)`` where ``completeness``
    records whether each enabled WeCom source returned a complete,
    well-formed listing (required before allowing deletions).
    """
    begin_str = window_start.astimezone(SHANGHAI_TZ).strftime("%Y-%m-%d %H:%M:%S")
    end_str = window_end.astimezone(SHANGHAI_TZ).strftime("%Y-%m-%d %H:%M:%S")

    incomplete_reasons: list[str] = []

    def _add_reason(reason: str) -> None:
        if reason not in incomplete_reasons:
            incomplete_reasons.append(reason)

    schedules: list[dict[str, Any]] = []
    schedules_complete = False
    if sync_schedules:
        payload = json.dumps({"begin_time": begin_str, "end_time": end_str}, ensure_ascii=False)
        code, stdout, stderr = run_wecom_cmd(
            wecom_bin, ["calendar", "schedules", "list", "--json", payload]
        )
        if code != 0:
            raise SyncAbortError(f"wecom-cli calendar schedules list failed (rc={code}): {stderr[:160]}")
        data = parse_wecom_json_output(stdout, "calendar schedules list")
        schedules, sched_ok, sched_reasons = _validate_wecom_list_bucket(
            data, "schedule_list", "schedule_list_count", "schedules", check_count_match=True
        )
        for r in sched_reasons:
            _add_reason(r)
        if data.get("has_more"):
            sched_ok = False
            _add_reason("schedules_truncated_has_more")
        schedules_complete = sched_ok

    meetings: list[dict[str, Any]] = []
    meetings_complete = False
    if sync_meetings:
        cursor = ""
        seen_cursors: set[str] = set()
        pages_ok = True
        reached_end = False
        bucket_page_stats: dict[str, list[tuple[int, int | None]]] = {
            "created_meetings": [],
            "attended_meetings": [],
        }
        for _ in range(MAX_MEETING_PAGES):
            req_obj: dict[str, Any] = {
                "begin_time": begin_str,
                "end_time": end_str,
                "limit": 20,
            }
            if cursor:
                req_obj["cursor"] = cursor
            payload = json.dumps(req_obj, ensure_ascii=False)
            code, stdout, stderr = run_wecom_cmd(wecom_bin, ["meeting", "list", "--json", payload])
            if code != 0:
                raise SyncAbortError(f"wecom-cli meeting list failed (rc={code}): {stderr[:160]}")
            data = parse_wecom_json_output(stdout, "meeting list")

            raw_has_more = data.get("has_more")
            for bucket_name, count_name in (
                ("created_meetings", "created_meetings_count"),
                ("attended_meetings", "attended_meetings_count"),
            ):
                bucket_items, bucket_ok, bucket_reasons = _validate_wecom_list_bucket(
                    data,
                    bucket_name,
                    count_name,
                    f"meetings_{bucket_name}",
                    check_count_match=False,
                )
                meetings.extend(bucket_items)
                raw_cnt = data.get(count_name) if count_name in data else None
                decl_cnt = raw_cnt if _is_non_bool_int(raw_cnt) and raw_cnt >= 0 else None
                bucket_page_stats[bucket_name].append((len(bucket_items), decl_cnt))
                if not bucket_ok:
                    pages_ok = False
                    for r in bucket_reasons:
                        _add_reason(r)

            if not isinstance(raw_has_more, bool):
                pages_ok = False
                _add_reason("meetings_invalid_has_more")
                break
            if not raw_has_more:
                reached_end = True
                break

            raw_next = data.get("next_cursor")
            next_cursor = raw_next.strip() if isinstance(raw_next, str) else ""
            if not next_cursor:
                pages_ok = False
                _add_reason("meetings_invalid_next_cursor")
                break
            if next_cursor == cursor or next_cursor in seen_cursors:
                pages_ok = False
                _add_reason("meetings_cyclic_next_cursor")
                break
            if cursor:
                seen_cursors.add(cursor)
            cursor = next_cursor

        if not reached_end and pages_ok:
            pages_ok = False
            _add_reason("meetings_pagination_limit_reached")
        if reached_end:
            for bucket_name, stats in bucket_page_stats.items():
                if not _paginated_bucket_counts_valid(stats):
                    pages_ok = False
                    _add_reason(f"meetings_{bucket_name}_count_mismatch")
        meetings_complete = pages_ok and reached_end

    normalized: list[dict[str, Any]] = []
    seen_meeting_slots: set[tuple[str, str]] = set()
    seen_subject_slots: set[tuple[str, str, str]] = set()

    # 1) Process calendar schedules first (richer: includes attendees, expanded recurrences, rooms)
    for sched in schedules:
        if sched.get("flag") == 2048:
            continue
        start_dt = parse_wecom_datetime(sched.get("begin_time", ""), sched.get("timezone"))
        end_dt = parse_wecom_datetime(sched.get("end_time", ""), sched.get("timezone"))
        if not start_dt:
            schedules_complete = False
            _add_reason("schedules_dropped_malformed_record")
            continue
        if not end_dt or end_dt <= start_dt:
            end_dt = start_dt + dt.timedelta(minutes=30)
        if start_dt < window_start or start_dt > window_end:
            continue

        subject = clean_text(sched.get("subject"), MAX_TITLE_LEN)
        if not subject:
            schedules_complete = False
            _add_reason("schedules_dropped_malformed_record")
            continue

        raw_meeting = sched.get("meeting")
        if raw_meeting is not None and not isinstance(raw_meeting, dict):
            meeting_info: dict[str, Any] = {}
            meeting_id = ""
            schedules_complete = False
            _add_reason("schedules_invalid_source_identity")
        else:
            meeting_info = raw_meeting if isinstance(raw_meeting, dict) else {}
            meeting_id, mid_ok = _validate_optional_id(meeting_info.get("meeting_id"))
            if not mid_ok:
                schedules_complete = False
                _add_reason("schedules_invalid_source_identity")
        raw_meeting_code = re.sub(r"[^0-9]", "", _safe_id_str(meeting_info.get("meeting_code")))
        meeting_code = raw_meeting_code if re.fullmatch(r"[0-9]{9,11}", raw_meeting_code) else ""
        schedule_id, sid_ok = _validate_optional_id(sched.get("schedule_id"))
        if not sid_ok or (not schedule_id and not meeting_id):
            schedules_complete = False
            _add_reason("schedules_invalid_source_identity")
        raw_repeat = sched.get("repeat_rule")
        if raw_repeat is not None and not isinstance(raw_repeat, dict):
            repeat_rule: dict[str, Any] = {}
            schedules_complete = False
            _add_reason("schedules_invalid_source_identity")
        else:
            repeat_rule = raw_repeat if isinstance(raw_repeat, dict) else {}
        is_repeat = bool(repeat_rule.get("is_repeat"))

        room_obj = sched.get("meeting_room")
        if isinstance(room_obj, dict):
            room_name = clean_text(room_obj.get("meeting_room_name"), MAX_LOCATION_LEN)
        else:
            room_name = clean_text(room_obj, MAX_LOCATION_LEN)
        location_text = clean_text(sched.get("location"), MAX_LOCATION_LEN) or room_name

        attendee_names: list[str] = []
        raw_attendees = sched.get("attendees") or []
        if isinstance(raw_attendees, list):
            for att in raw_attendees:
                if isinstance(att, dict):
                    name = clean_text(att.get("name"), 64)
                    if name and name not in attendee_names:
                        attendee_names.append(name)

        start_utc_key = start_dt.astimezone(dt.timezone.utc).strftime("%Y%m%dT%H%M")
        end_utc_key = end_dt.astimezone(dt.timezone.utc).strftime("%Y%m%dT%H%M")
        if meeting_id:
            seen_meeting_slots.add((meeting_id, start_utc_key))
        seen_subject_slots.add((subject, start_utc_key, end_utc_key))

        normalized.append(
            {
                "origin_feed": "schedule",
                "source": "meeting" if meeting_id else "schedule",
                "meeting_id": meeting_id,
                "meeting_code": meeting_code,
                "sub_meeting_id": "",
                "schedule_id": schedule_id,
                "is_repeat": is_repeat,
                "repeat_rule": repeat_rule,
                "subject": subject,
                "start_dt": start_dt,
                "end_dt": end_dt,
                "all_day": bool(sched.get("is_whole_day")),
                "room": room_name,
                "location": location_text,
                "creator_name": clean_text(sched.get("creator_name"), 64),
                "attendees": attendee_names,
                "description": clean_text(sched.get("description"), 1500, keep_newlines=True),
            }
        )

    # 2) Add any meetings from `meeting list` that were not present in `schedule_list`
    unmatched_meetings: list[dict[str, Any]] = []
    for mtg in meetings:
        meeting_id, mid_ok = _validate_optional_id(mtg.get("meeting_id"))
        start_dt = parse_wecom_datetime(mtg.get("begin_time", ""), mtg.get("timezone"))
        end_dt = parse_wecom_datetime(mtg.get("end_time", ""), mtg.get("timezone"))
        if not start_dt:
            meetings_complete = False
            _add_reason("meetings_dropped_malformed_record")
            continue
        if not end_dt or end_dt <= start_dt:
            end_dt = start_dt + dt.timedelta(minutes=30)
        if start_dt < window_start or start_dt > window_end:
            continue

        subject = clean_text(mtg.get("subject"), MAX_TITLE_LEN)
        if not subject:
            meetings_complete = False
            _add_reason("meetings_dropped_malformed_record")
            continue

        if not mid_ok or not meeting_id:
            meetings_complete = False
            _add_reason("meetings_invalid_source_identity")
        raw_is_repeat = mtg.get("is_repeat_meeting")
        if raw_is_repeat is not None and not isinstance(raw_is_repeat, bool):
            meetings_complete = False
            _add_reason("meetings_invalid_source_identity")

        start_utc_key = start_dt.astimezone(dt.timezone.utc).strftime("%Y%m%dT%H%M")
        end_utc_key = end_dt.astimezone(dt.timezone.utc).strftime("%Y%m%dT%H%M")
        if meeting_id and (meeting_id, start_utc_key) in seen_meeting_slots:
            continue
        if (subject, start_utc_key, end_utc_key) in seen_subject_slots:
            continue

        if meeting_id:
            seen_meeting_slots.add((meeting_id, start_utc_key))
        seen_subject_slots.add((subject, start_utc_key, end_utc_key))
        unmatched_meetings.append(
            {
                "raw": mtg,
                "meeting_id": meeting_id,
                "sub_meeting_id": str(mtg.get("sub_meeting_id") or "").strip(),
                "is_repeat": bool(mtg.get("is_repeat_meeting")),
                "subject": subject,
                "start_dt": start_dt,
                "end_dt": end_dt,
            }
        )

    # Best-effort attendee enrichment via `meeting get` (batches of <= 10) for unmatched meetings
    attendees_by_pair: dict[tuple[str, str], list[str]] = {}
    if unmatched_meetings:
        for i in range(0, len(unmatched_meetings), 10):
            batch = unmatched_meetings[i : i + 10]
            req_ids: list[dict[str, str]] = []
            for item in batch:
                if not item["meeting_id"]:
                    continue
                entry: dict[str, str] = {"meeting_id": item["meeting_id"]}
                if item["sub_meeting_id"]:
                    entry["sub_meeting_id"] = item["sub_meeting_id"]
                req_ids.append(entry)
            if not req_ids:
                continue
            payload = json.dumps({"meeting_ids": req_ids}, ensure_ascii=False)
            code, stdout, _ = run_wecom_cmd(wecom_bin, ["meeting", "get", "--json", payload])
            if code != 0:
                continue
            try:
                details = parse_wecom_json_output(stdout, "meeting get")
            except SyncAbortError:
                continue
            for det in details.get("meetings") or []:
                if not isinstance(det, dict):
                    continue
                mid = str(det.get("meeting_id") or "").strip()
                smid = str(det.get("sub_meeting_id") or "").strip()
                names: list[str] = []
                for att in det.get("attendees") or []:
                    if isinstance(att, dict):
                        name = clean_text(att.get("name"), 64)
                        if name and name not in names:
                            names.append(name)
                if mid:
                    attendees_by_pair[(mid, smid)] = names

    for item in unmatched_meetings:
        raw = item["raw"]
        mid = item["meeting_id"]
        smid = item["sub_meeting_id"]
        room_name = clean_text(raw.get("meeting_room"), MAX_LOCATION_LEN)
        normalized.append(
            {
                "origin_feed": "meeting",
                "source": "meeting",
                "meeting_id": mid,
                "meeting_code": "",
                "sub_meeting_id": smid,
                "schedule_id": "",
                "is_repeat": item["is_repeat"],
                "repeat_rule": {},
                "subject": item["subject"],
                "start_dt": item["start_dt"],
                "end_dt": item["end_dt"],
                "all_day": False,
                "room": room_name,
                "location": room_name,
                "creator_name": clean_text(raw.get("creator_name"), 64),
                "attendees": attendees_by_pair.get((mid, smid), []),
                "description": clean_text(raw.get("description"), 1500, keep_newlines=True),
            }
        )

    # Sort deterministically and assign stable unique wecomKeys
    normalized.sort(key=lambda x: (x["start_dt"], x["subject"], x["meeting_id"], x["schedule_id"]))
    used_keys: set[str] = set()
    for ev in normalized:
        date_str = ev["start_dt"].astimezone(SHANGHAI_TZ).strftime("%Y-%m-%d")
        if ev["meeting_id"]:
            base_key = f"mtg:{ev['meeting_id']}:{date_str}" if ev["is_repeat"] else f"mtg:{ev['meeting_id']}"
        elif ev["schedule_id"]:
            base_key = f"sched:{ev['schedule_id']}:{date_str}" if ev["is_repeat"] else f"sched:{ev['schedule_id']}"
        else:
            fallback = hashlib.sha256(
                f"{ev['subject']}|{ev['start_dt'].isoformat()}".encode("utf-8")
            ).hexdigest()[:16]
            base_key = f"ev:{fallback}"
            if ev.get("origin_feed") == "meeting":
                meetings_complete = False
                _add_reason("meetings_fallback_key_used")
            else:
                schedules_complete = False
                _add_reason("schedules_fallback_key_used")

        key = base_key
        if key in used_keys:
            # Disambiguate rare multiple occurrences of same repeating ID on one day
            key = f"{base_key}:{ev['start_dt'].astimezone(SHANGHAI_TZ).strftime('%H%M')}"
            suffix = 2
            while key in used_keys:
                key = f"{base_key}:{suffix}"
                suffix += 1
        used_keys.add(key)
        ev["wecom_key"] = key

    completeness: dict[str, Any] = {
        "sync_schedules": bool(sync_schedules),
        "sync_meetings": bool(sync_meetings),
        "schedules_complete": schedules_complete,
        "meetings_complete": meetings_complete,
        "complete": (not sync_schedules or schedules_complete) and (not sync_meetings or meetings_complete),
        "reasons": incomplete_reasons,
    }

    return normalized, completeness


def format_repeat_hint(repeat_rule: dict[str, Any]) -> str:
    if not repeat_rule or not repeat_rule.get("is_repeat"):
        return ""
    rtype = str(repeat_rule.get("repeat_type") or "").lower()
    interval = int(repeat_rule.get("repeat_interval") or 1)
    unit_map = {
        "daily": "天",
        "weekly": "周",
        "biweekly": "双周",
        "monthly": "月",
        "yearly": "年",
    }
    if rtype == "biweekly":
        freq = "每2周一次"
    elif rtype in unit_map:
        freq = f"每{interval}{unit_map[rtype]}一次" if interval > 1 else f"每{unit_map[rtype]}一次"
    else:
        freq = "周期日程"
    until_raw = str(repeat_rule.get("repeat_until") or "").strip()
    if until_raw:
        until_date = until_raw.split(" ")[0]
        return f"（{freq}，截止 {until_date}）"
    return f"（{freq}）"


def strip_meeting_codes_from_note(note: str) -> str:
    """Avoid mirroring raw join codes/links from WeCom free-text descriptions."""
    if not note:
        return ""
    lines = []
    for ln in note.split("\n"):
        if re.search(r"(会议号|入会链接|meeting\.tencent\.com|work\.weixin\.qq\.com/m/)", ln, re.I):
            continue
        lines.append(ln)
    return "\n".join(lines).strip()


def build_google_event_body(ev: dict[str, Any], cfg: dict[str, Any]) -> tuple[dict[str, Any], str]:
    """Build Google Calendar API v3 event payload and its deterministic content hash."""
    prefix = cfg.get("titlePrefix", "")
    summary = clean_text(f"{prefix}{ev['subject']}", MAX_TITLE_LEN)

    start_dt: dt.datetime = ev["start_dt"]
    end_dt: dt.datetime = ev["end_dt"]

    if ev.get("all_day"):
        s_date = start_dt.astimezone(SHANGHAI_TZ).date()
        e_date = end_dt.astimezone(SHANGHAI_TZ).date()
        if e_date <= s_date:
            e_date = s_date + dt.timedelta(days=1)
        start_obj: dict[str, str] = {"date": s_date.isoformat()}
        end_obj: dict[str, str] = {"date": e_date.isoformat()}
    else:
        start_obj = {"dateTime": start_dt.isoformat(timespec="seconds")}
        end_obj = {"dateTime": end_dt.isoformat(timespec="seconds")}

    include_room = bool(cfg.get("includeMeetingRoomsInLocation", False))
    location = ev.get("location", "") if include_room else ""

    desc_lines: list[str] = []
    if not ev.get("all_day"):
        sh_start = start_dt.astimezone(SHANGHAI_TZ)
        sh_end = end_dt.astimezone(SHANGHAI_TZ)
        repeat_hint = format_repeat_hint(ev.get("repeat_rule") or {})
        desc_lines.append(
            f"北京时间：{sh_start.strftime('%Y-%m-%d %H:%M')}-{sh_end.strftime('%H:%M')}{repeat_hint}"
        )
    if ev.get("room"):
        desc_lines.append(f"会议室：{ev['room']}")
    elif ev.get("location") and not include_room:
        desc_lines.append(f"地点：{ev['location']}")
    if cfg.get("includeMeetingCode") and ev.get("meeting_code"):
        desc_lines.append(f"会议号：{ev['meeting_code']}")
    if ev.get("creator_name"):
        desc_lines.append(f"发起人：{ev['creator_name']}")
    if ev.get("attendees"):
        desc_lines.append(f"参会人：{'、'.join(ev['attendees'])}")
    cleaned_note = strip_meeting_codes_from_note(ev.get("description", ""))
    if cleaned_note:
        desc_lines.append("")
        desc_lines.append(cleaned_note)
    source_label = "企业微信会议" if ev.get("source") == "meeting" else "企业微信日程"
    desc_lines.append("")
    desc_lines.append(f"来源：{source_label}（自动单向同步）")
    description = clean_text("\n".join(desc_lines), MAX_DESCRIPTION_LEN, keep_newlines=True)

    canonical = {
        "summary": summary,
        "start": start_obj,
        "end": end_obj,
        "location": location,
        "description": description,
    }
    content_hash = hashlib.sha256(
        json.dumps(canonical, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()[:24]

    body: dict[str, Any] = {
        "summary": summary,
        "start": start_obj,
        "end": end_obj,
        "location": location,
        "description": description,
        "extendedProperties": {
            "private": {
                MANAGED_PROP_FLAG: "1",
                MANAGED_PROP_KEY: ev["wecom_key"],
                MANAGED_PROP_HASH: content_hash,
                MANAGED_PROP_SOURCE: str(ev.get("source") or "schedule"),
            }
        },
    }

    return body, content_hash


def normalize_title_for_match(title: str) -> str:
    text = str(title or "").lower()
    # Remove punctuation, spaces, and 4-digit years/年度 so "2026年度" doesn't hide a match
    text = re.sub(r"20\d{2}年度?", "", text)
    text = re.sub(r"[\s\-_—–·•:：,，.。()（）\[\]【】《》<>\"'’“”]+", "", text)
    return text


def titles_look_similar(a: str, b: str) -> bool:
    na = normalize_title_for_match(a)
    nb = normalize_title_for_match(b)
    if not na or not nb:
        return False
    if na == nb:
        return True
    shorter, longer = (na, nb) if len(na) <= len(nb) else (nb, na)
    if len(shorter) >= 4 and shorter in longer:
        return True
    # Check character-set containment + SequenceMatcher ratio
    ratio = SequenceMatcher(None, na, nb).ratio()
    if ratio >= 0.62:
        return True
    if len(shorter) >= 4:
        common = sum(1 for ch in set(shorter) if ch in set(longer))
        if common / len(set(shorter)) >= 0.72 and ratio >= 0.45:
            return True
    return False


def event_start_datetime(gcal_event: dict[str, Any]) -> dt.datetime | None:
    start = gcal_event.get("start")
    if not isinstance(start, dict):
        return None
    if start.get("dateTime"):
        return parse_rfc3339(str(start["dateTime"]))
    if start.get("date"):
        try:
            d = dt.date.fromisoformat(str(start["date"]))
            return dt.datetime(d.year, d.month, d.day, tzinfo=SHANGHAI_TZ)
        except ValueError:
            return None
    return None


def find_similar_manual_event(
    ev: dict[str, Any], manual_events: list[dict[str, Any]]
) -> dict[str, Any] | None:
    target_start: dt.datetime = ev["start_dt"]
    target_title = ev["subject"]
    for existing in manual_events:
        ex_start = event_start_datetime(existing)
        if ex_start is None:
            continue
        delta_seconds = abs((target_start.astimezone(dt.timezone.utc) - ex_start.astimezone(dt.timezone.utc)).total_seconds())
        if delta_seconds > 15 * 60:
            continue
        if titles_look_similar(target_title, str(existing.get("summary") or "")):
            return existing
    return None


def _source_complete_for_managed_event(
    key: str,
    priv: dict[str, Any] | None,
    completeness: dict[str, Any] | None,
) -> bool:
    """Return True only when every possible WeCom source for ``key`` was enabled and completely read.

    Fail closed when ``completeness`` is missing or uncertain:
    - ``sched:*`` keys come exclusively from ``calendar schedules list``, so they
      require ``sync_schedules`` and ``schedules_complete`` (and reject a
      conflicting ``wecomSource`` tag).
    - ``mtg:*``, ``ev:*``, and any legacy/unknown keys can originate from EITHER
      ``calendar schedules list`` (schedules carrying a ``meeting_id``) OR
      ``meeting list``. Therefore BOTH sources must be enabled and validated
      complete before deleting such an event.
    """
    if not isinstance(completeness, dict):
        return False
    sync_schedules = bool(completeness.get("sync_schedules"))
    sync_meetings = bool(completeness.get("sync_meetings"))
    schedules_ok = bool(completeness.get("schedules_complete"))
    meetings_ok = bool(completeness.get("meetings_complete"))

    source_tag = str((priv or {}).get(MANAGED_PROP_SOURCE) or "").strip().lower()

    if key.startswith("sched:"):
        if source_tag and source_tag != "schedule":
            return False
        return sync_schedules and schedules_ok

    # mtg:*, ev:*, or legacy untagged keys can be produced by either schedules or
    # meetings — never delete unless BOTH possible sources were enabled and
    # validated complete.
    return sync_schedules and schedules_ok and sync_meetings and meetings_ok


def compute_sync_plan(
    wecom_events: list[dict[str, Any]],
    gcal_events: list[dict[str, Any]],
    window_start: dt.datetime,
    window_end: dt.datetime,
    cfg: dict[str, Any],
    completeness: dict[str, Any] | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """Pure diff engine: returns create/update/delete/skip/unchanged actions."""
    managed_by_key: dict[str, dict[str, Any]] = {}
    duplicate_managed_to_delete: list[dict[str, Any]] = []
    manual_events: list[dict[str, Any]] = []

    for item in gcal_events:
        if not isinstance(item, dict):
            continue
        if item.get("status") == "cancelled":
            continue
        ext = item.get("extendedProperties")
        priv = ext.get("private") if isinstance(ext, dict) else None
        is_managed = (
            isinstance(priv, dict)
            and priv.get(MANAGED_PROP_FLAG) == "1"
            and bool(priv.get(MANAGED_PROP_KEY))
            and not item.get("recurringEventId")
        )
        if is_managed:
            key = str(priv[MANAGED_PROP_KEY])
            if key in managed_by_key:
                dup_id = _safe_id_str(item.get("id"))
                if dup_id:
                    duplicate_managed_to_delete.append(
                        {
                            "event_id": dup_id,
                            "wecom_key": key,
                            "summary": str(item.get("summary") or ""),
                            "reason": "duplicate_managed",
                        }
                    )
            else:
                managed_by_key[key] = item
        else:
            manual_events.append(item)

    to_create: list[dict[str, Any]] = []
    to_update: list[dict[str, Any]] = []
    to_delete: list[dict[str, Any]] = list(duplicate_managed_to_delete)
    deletions_skipped: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    unchanged: list[dict[str, Any]] = []

    desired_keys: set[str] = set()
    skip_similar = bool(cfg.get("skipExistingSimilarEvents", True))

    for ev in wecom_events:
        key = ev["wecom_key"]
        desired_keys.add(key)
        body, content_hash = build_google_event_body(ev, cfg)

        existing = managed_by_key.get(key)
        if existing is not None:
            priv = (existing.get("extendedProperties") or {}).get("private") or {}
            existing_id = _safe_id_str(existing.get("id"))
            if priv.get(MANAGED_PROP_HASH) == content_hash:
                unchanged.append({"wecom_key": key, "summary": body["summary"]})
            elif existing_id:
                to_update.append(
                    {
                        "event_id": existing_id,
                        "wecom_key": key,
                        "body": body,
                    }
                )
        else:
            if skip_similar:
                similar = find_similar_manual_event(ev, manual_events)
                if similar is not None:
                    skipped.append(
                        {
                            "wecom_key": key,
                            "summary": body["summary"],
                            "matched_manual_summary": str(similar.get("summary") or ""),
                        }
                    )
                    continue
            to_create.append({"wecom_key": key, "body": body})

    # Delete managed events that disappeared from WeCom ONLY if strictly inside
    # the sync window AND the relevant WeCom source listing was validated complete.
    for key, existing in managed_by_key.items():
        if key in desired_keys:
            continue
        ex_start = event_start_datetime(existing)
        if ex_start is None:
            continue
        ex_start_utc = ex_start.astimezone(dt.timezone.utc)
        if ex_start_utc < window_start.astimezone(dt.timezone.utc):
            continue
        if ex_start_utc > window_end.astimezone(dt.timezone.utc):
            continue
        ev_id = str(existing.get("id") or "").strip()
        if not ev_id:
            continue
        priv = (existing.get("extendedProperties") or {}).get("private")
        priv_dict = priv if isinstance(priv, dict) else None
        if not _source_complete_for_managed_event(key, priv_dict, completeness):
            deletions_skipped.append(
                {
                    "event_id": ev_id,
                    "wecom_key": key,
                    "summary": str(existing.get("summary") or ""),
                    "reason": "incomplete_wecom_source",
                }
            )
            continue
        to_delete.append(
            {
                "event_id": ev_id,
                "wecom_key": key,
                "summary": str(existing.get("summary") or ""),
                "reason": "removed_in_wecom",
                "source_priv": priv_dict,
            }
        )

    return {
        "create": to_create,
        "update": to_update,
        "delete": to_delete,
        "deletions_skipped": deletions_skipped,
        "skipped": skipped,
        "unchanged": unchanged,
    }


def _build_no_redirect_https_opener() -> urllib.request.OpenerDirector:
    """Build an HTTPS-only OpenerDirector with redirects disabled (no token cross-origin leak)."""
    opener = urllib.request.OpenerDirector()
    opener.add_handler(urllib.request.HTTPSHandler())
    opener.add_handler(urllib.request.HTTPErrorProcessor())
    opener.add_handler(urllib.request.HTTPDefaultErrorHandler())
    return opener


def _http_json(
    url: str,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    body_bytes: bytes | None = None,
    timeout: int = HTTP_TIMEOUT_SECONDS,
) -> tuple[int, dict[str, Any]]:
    parsed = urllib.parse.urlparse((url or "").strip())
    host = (parsed.hostname or "").lower()
    if parsed.scheme.lower() != "https" or host not in ALLOWED_GOOGLE_HOSTS:
        raise SyncAbortError("Blocked non-allowlisted Google API destination")
    req_headers = {"User-Agent": USER_AGENT}
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, data=body_bytes, headers=req_headers, method=method)
    opener = _build_no_redirect_https_opener()
    try:
        with opener.open(req, timeout=timeout) as resp:
            status = resp.status
            raw = resp.read(MAX_RESPONSE_BYTES + 1)
            if len(raw) > MAX_RESPONSE_BYTES:
                raise SyncAbortError("Google API response exceeded size limit")
            if not raw:
                return status, {}
            decoded = json.loads(raw.decode("utf-8", errors="replace"))
            if not isinstance(decoded, dict):
                raise SyncAbortError("Google API returned non-object JSON")
            return status, decoded
    except urllib.error.HTTPError as exc:
        err_tag = ""
        try:
            err_raw = exc.read(4096).decode("utf-8", errors="replace")
            err_obj = json.loads(err_raw)
            if isinstance(err_obj, dict):
                if isinstance(err_obj.get("error"), dict):
                    err_tag = str(err_obj["error"].get("status") or "")[:40]
                elif isinstance(err_obj.get("error"), str):
                    err_tag = err_obj["error"][:40]
        except Exception:
            pass
        suffix = f" ({err_tag})" if err_tag else ""
        raise SyncAbortError(f"Google API HTTP {exc.code}{suffix}") from exc
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
        raise SyncAbortError(f"Google API request failed: {type(exc).__name__}") from exc


def load_oauth_client(client_path: Path) -> tuple[str, str]:
    if not client_path.exists():
        raise FileNotFoundError(f"OAuth client file not found: {client_path}")
    with client_path.open("r", encoding="utf-8") as fh:
        raw = json.load(fh)
    section = raw.get("installed") or raw.get("web") or raw
    client_id = str(section.get("client_id") or "").strip()
    client_secret = str(section.get("client_secret") or "").strip()
    if not client_id:
        raise ValueError("Invalid OAuth client JSON: missing client_id")
    return client_id, client_secret


class GoogleCalendarClient:
    """Minimal Google Calendar REST API v3 client using stdlib urllib + OAuth2."""

    def __init__(self, token_path: Path, client_path: Path | None = None) -> None:
        self.token_path = token_path
        self.client_path = client_path
        self._token_data: dict[str, Any] = {}

    def has_token(self) -> bool:
        if not self.token_path.exists():
            return False
        try:
            with self.token_path.open("r", encoding="utf-8") as fh:
                data = json.load(fh)
            if not isinstance(data, dict):
                return False
            self._token_data = data
            return bool(data.get("refresh_token") or data.get("access_token"))
        except (OSError, json.JSONDecodeError):
            return False

    def _access_token(self) -> str:
        if not self._token_data and not self.has_token():
            raise SyncAbortError("Google OAuth token not found")
        now = time.time()
        access_token = str(self._token_data.get("access_token") or "").strip()
        expires_at = float(self._token_data.get("expires_at") or 0)
        if access_token and expires_at > now + 90:
            return access_token

        refresh_token = str(self._token_data.get("refresh_token") or "").strip()
        if not refresh_token:
            raise SyncAbortError("Google OAuth token expired and has no refresh_token")

        client_id = ""
        client_secret = ""
        if self.client_path and self.client_path.exists():
            try:
                client_id, client_secret = load_oauth_client(self.client_path)
            except (OSError, ValueError):
                pass
        if not client_id:
            client_id = str(self._token_data.get("client_id") or "").strip()
        if not client_secret:
            client_secret = str(self._token_data.get("client_secret") or "").strip()
        if not client_id:
            raise SyncAbortError("Missing OAuth client_id for token refresh")

        form: dict[str, str] = {
            "client_id": client_id,
            "refresh_token": refresh_token,
            "grant_type": "refresh_token",
        }
        if client_secret:
            form["client_secret"] = client_secret
        encoded = urllib.parse.urlencode(form).encode("utf-8")
        _, resp = _http_json(
            GOOGLE_TOKEN_URL,
            method="POST",
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            body_bytes=encoded,
        )
        new_access = str(resp.get("access_token") or "").strip()
        if not new_access:
            raise SyncAbortError("Google OAuth refresh returned no access_token")
        expires_in = int(resp.get("expires_in") or 3600)
        self._token_data["access_token"] = new_access
        self._token_data["expires_at"] = now + expires_in
        self._token_data.pop("client_secret", None)
        self._token_data.pop("client_id", None)
        if resp.get("refresh_token"):
            self._token_data["refresh_token"] = str(resp["refresh_token"])
        try:
            atomic_write_json(self.token_path, self._token_data, mode=0o600)
        except OSError:
            pass
        return new_access

    def _auth_headers(self, json_body: bool = False) -> dict[str, str]:
        headers = {"Authorization": f"Bearer {self._access_token()}"}
        if json_body:
            headers["Content-Type"] = "application/json; charset=utf-8"
        return headers

    def list_events(
        self, calendar_id: str, window_start: dt.datetime, window_end: dt.datetime
    ) -> list[dict[str, Any]]:
        cal_seg = urllib.parse.quote(calendar_id, safe="")
        items: list[dict[str, Any]] = []
        page_token = ""
        seen_tokens: set[str] = set()
        reached_end = False
        for _ in range(20):
            params: dict[str, str] = {
                "timeMin": window_start.astimezone(dt.timezone.utc).isoformat().replace("+00:00", "Z"),
                "timeMax": window_end.astimezone(dt.timezone.utc).isoformat().replace("+00:00", "Z"),
                "singleEvents": "true",
                "showDeleted": "false",
                "maxResults": "250",
            }
            if page_token:
                params["pageToken"] = page_token
            url = f"{GOOGLE_CALENDAR_API}/calendars/{cal_seg}/events?{urllib.parse.urlencode(params)}"
            _, resp = _http_json(url, method="GET", headers=self._auth_headers())
            if "items" in resp:
                batch = resp.get("items")
                if not isinstance(batch, list):
                    raise SyncAbortError("Google Calendar events response items is not a list")
                items.extend(x for x in batch if isinstance(x, dict))
            raw_next = resp.get("nextPageToken")
            next_token = raw_next.strip() if isinstance(raw_next, str) else ""
            if not next_token:
                reached_end = True
                break
            if next_token == page_token or next_token in seen_tokens:
                raise SyncAbortError("Google Calendar events pagination token repeated")
            if page_token:
                seen_tokens.add(page_token)
            page_token = next_token
        if not reached_end:
            raise SyncAbortError("Google Calendar events pagination limit reached")
        return items

    def create_event(self, calendar_id: str, body: dict[str, Any]) -> dict[str, Any]:
        cal_seg = urllib.parse.quote(calendar_id, safe="")
        url = f"{GOOGLE_CALENDAR_API}/calendars/{cal_seg}/events?sendUpdates=none"
        _, resp = _http_json(
            url,
            method="POST",
            headers=self._auth_headers(json_body=True),
            body_bytes=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        )
        return resp

    def patch_event(self, calendar_id: str, event_id: str, body: dict[str, Any]) -> dict[str, Any]:
        clean_ev_id = str(event_id or "").strip()
        if not clean_ev_id:
            raise SyncAbortError("Refusing to patch Google Calendar event with empty event_id")
        cal_seg = urllib.parse.quote(calendar_id, safe="")
        ev_seg = urllib.parse.quote(clean_ev_id, safe="")
        url = f"{GOOGLE_CALENDAR_API}/calendars/{cal_seg}/events/{ev_seg}?sendUpdates=none"
        _, resp = _http_json(
            url,
            method="PATCH",
            headers=self._auth_headers(json_body=True),
            body_bytes=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        )
        return resp

    def delete_event(self, calendar_id: str, event_id: str) -> None:
        clean_ev_id = str(event_id or "").strip()
        if not clean_ev_id:
            raise SyncAbortError("Refusing to delete Google Calendar event with empty event_id")
        cal_seg = urllib.parse.quote(calendar_id, safe="")
        ev_seg = urllib.parse.quote(clean_ev_id, safe="")
        url = f"{GOOGLE_CALENDAR_API}/calendars/{cal_seg}/events/{ev_seg}?sendUpdates=none"
        _http_json(url, method="DELETE", headers=self._auth_headers())


def run_interactive_google_auth(client_path: Path, token_path: Path) -> int:
    """Interactive loopback OAuth2 PKCE flow to authorize Google Calendar events."""
    try:
        client_id, client_secret = load_oauth_client(client_path)
    except (OSError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        print(
            "\nCreate a Desktop App OAuth 2.0 Client in Google Cloud Console "
            "(with Google Calendar API enabled) and save the downloaded JSON to:\n"
            f"  {client_path}",
            file=sys.stderr,
        )
        return 1

    state = secrets.token_urlsafe(24)
    code_verifier = secrets.token_urlsafe(48)
    code_challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(code_verifier.encode("ascii")).digest())
        .decode("ascii")
        .rstrip("=")
    )

    result: dict[str, str] = {}
    result_lock = threading.Lock()
    done_event = threading.Event()

    class CallbackHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path != "/callback":
                self.send_response(404)
                self.end_headers()
                return
            qs = urllib.parse.parse_qs(parsed.query)
            got_state = (qs.get("state") or [""])[0]
            if not secrets.compare_digest(got_state, state):
                # Ignore stray/spoofed local requests without aborting the legitimate flow
                msg = "Authentication failed: state mismatch."
                self.send_response(400)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write(f"<html><body><h3>{msg}</h3></body></html>".encode("utf-8"))
                return

            with result_lock:
                if done_event.is_set():
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.end_headers()
                    self.wfile.write(b"<html><body><h3>Authorization already completed.</h3></body></html>")
                    return
                if "error" in qs:
                    result["error"] = (qs.get("error") or ["unknown"])[0]
                    msg = f"Authentication cancelled: {html.escape(result['error'])}"
                    self.send_response(400)
                elif "code" in qs:
                    result["code"] = qs["code"][0]
                    msg = "Google Calendar authorized for Omarchy Smart Calendar. You may close this tab."
                    self.send_response(200)
                else:
                    result["error"] = "Missing authorization code"
                    msg = "Authentication failed: missing code."
                    self.send_response(400)
                done_event.set()
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(f"<html><body><h3>{msg}</h3></body></html>".encode("utf-8"))

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

    server = http.server.HTTPServer(("127.0.0.1", 0), CallbackHandler)
    port = server.server_address[1]
    redirect_uri = f"http://127.0.0.1:{port}/callback"

    auth_params = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": GOOGLE_CALENDAR_SCOPE,
        "access_type": "offline",
        "prompt": "consent",
        "state": state,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
    }
    auth_url = f"{GOOGLE_AUTH_URL}?{urllib.parse.urlencode(auth_params)}"

    srv_thread = threading.Thread(target=server.serve_forever, daemon=True)
    srv_thread.start()

    print("Opening browser for Google Calendar OAuth consent...")
    print(f"If the browser does not open automatically, visit:\n  {auth_url}\n")
    try:
        if shutil.which("xdg-open"):
            subprocess.Popen(
                ["xdg-open", auth_url],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
    except OSError:
        pass

    try:
        if not done_event.wait(timeout=300):
            print("Timed out waiting for OAuth callback (5 minutes).", file=sys.stderr)
            return 1
    finally:
        server.shutdown()
        server.server_close()

    if "error" in result or "code" not in result:
        print(f"Authorization failed: {result.get('error', 'unknown error')}", file=sys.stderr)
        return 1

    token_form: dict[str, str] = {
        "client_id": client_id,
        "code": result["code"],
        "code_verifier": code_verifier,
        "redirect_uri": redirect_uri,
        "grant_type": "authorization_code",
    }
    if client_secret:
        token_form["client_secret"] = client_secret
    try:
        _, token_resp = _http_json(
            GOOGLE_TOKEN_URL,
            method="POST",
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            body_bytes=urllib.parse.urlencode(token_form).encode("utf-8"),
        )
    except SyncAbortError as exc:
        print(f"Token exchange failed: {exc}", file=sys.stderr)
        return 1

    access_token = str(token_resp.get("access_token") or "").strip()
    refresh_token = str(token_resp.get("refresh_token") or "").strip()
    if not access_token or not refresh_token:
        print(
            "Token exchange did not return a refresh_token. "
            "Revoke previous app access in your Google Account and retry --auth.",
            file=sys.stderr,
        )
        return 1

    token_payload = {
        "access_token": access_token,
        "refresh_token": refresh_token,
        "scope": token_resp.get("scope", GOOGLE_CALENDAR_SCOPE),
        "expires_at": time.time() + int(token_resp.get("expires_in") or 3600),
        "updated_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
    }
    atomic_write_json(token_path, token_payload, mode=0o600)
    print(f"Saved Google Calendar OAuth token to {token_path} (mode 0600).")
    return 0


def load_state(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        with path.open("r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def save_state(path: Path, payload: dict[str, Any]) -> None:
    try:
        atomic_write_json(path, payload, mode=0o600)
    except OSError:
        pass


def is_in_cooldown(state: dict[str, Any], interval_minutes: int, now_ts: float) -> bool:
    last_ts = state.get("lastRunEpoch")
    if not isinstance(last_ts, (int, float)):
        return False
    return (now_ts - float(last_ts)) < (interval_minutes * 60)


def sync_once(
    config_path: Path,
    force: bool = False,
    dry_run: bool = False,
    state_path: Path = STATE_PATH,
    lock_path: Path = LOCK_PATH,
    gcal_client: GoogleCalendarClient | None = None,
) -> dict[str, Any]:
    now_dt = dt.datetime.now(dt.timezone.utc)
    now_ts = now_dt.timestamp()
    now_iso = now_dt.astimezone().isoformat(timespec="seconds")

    cfg = load_wecom_config(config_path)
    if not cfg["enabled"] and not dry_run:
        return {"status": "disabled", "changed": 0}

    # Acquire non-blocking lock so overlapping background runs silently skip
    if lock_path.is_symlink():
        return {"status": "skipped", "reason": "unsafe_lock_path", "changed": 0}
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    lock_flags = os.O_CREAT | os.O_RDWR
    if hasattr(os, "O_NOFOLLOW"):
        lock_flags |= os.O_NOFOLLOW
    try:
        lock_fd = os.open(lock_path, lock_flags, 0o600)
    except OSError:
        return {"status": "skipped", "reason": "lock_error", "changed": 0}
    try:
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {"status": "skipped", "reason": "already_running", "changed": 0}

        state = load_state(state_path)
        if not force and not dry_run and is_in_cooldown(state, cfg["syncIntervalMinutes"], now_ts):
            return {"status": "cooldown", "changed": 0}

        wecom_bin = resolve_wecom_binary(cfg["wecomBin"])
        if not wecom_bin:
            out = {
                "status": "skipped",
                "reason": "wecom_cli_not_installed",
                "changed": 0,
                "lastRunEpoch": now_ts,
                "updatedAt": now_iso,
            }
            if not dry_run:
                save_state(state_path, out)
            return out

        if not check_wecom_authorized(wecom_bin):
            out = {
                "status": "skipped",
                "reason": "wecom_not_authorized",
                "changed": 0,
                "lastRunEpoch": now_ts,
                "updatedAt": now_iso,
            }
            if not dry_run:
                save_state(state_path, out)
            return out

        client_path = expand_path(cfg["googleOAuthClientFile"], DEFAULT_OAUTH_CLIENT_PATH)
        token_path = expand_path(cfg["googleTokenFile"], DEFAULT_TOKEN_PATH)
        client = gcal_client or GoogleCalendarClient(token_path=token_path, client_path=client_path)

        if gcal_client is None and not client.has_token():
            out = {
                "status": "skipped",
                "reason": "google_not_authorized",
                "changed": 0,
                "lastRunEpoch": now_ts,
                "updatedAt": now_iso,
            }
            if not dry_run:
                save_state(state_path, out)
            return out

        today_shanghai = dt.datetime.now(SHANGHAI_TZ).date()
        window_start = dt.datetime(
            today_shanghai.year, today_shanghai.month, today_shanghai.day, 0, 0, 0, tzinfo=SHANGHAI_TZ
        )
        end_date = today_shanghai + dt.timedelta(days=cfg["lookaheadDays"])
        window_end = dt.datetime(
            end_date.year, end_date.month, end_date.day, 23, 59, 59, tzinfo=SHANGHAI_TZ
        )

        try:
            wecom_events, completeness = fetch_wecom_events(
                wecom_bin,
                window_start=window_start,
                window_end=window_end,
                sync_schedules=cfg["syncSchedules"],
                sync_meetings=cfg["syncMeetings"],
            )
            gcal_events = client.list_events(
                calendar_id=cfg["googleCalendarId"],
                window_start=window_start,
                window_end=window_end,
            )
            plan = compute_sync_plan(
                wecom_events=wecom_events,
                gcal_events=gcal_events,
                window_start=window_start,
                window_end=window_end,
                cfg=cfg,
                completeness=completeness,
            )
        except SyncAbortError:
            # Never mutate or delete anything if either upstream read failed
            out = {
                "status": "skipped",
                "reason": "upstream_error",
                "changed": 0,
                "lastRunEpoch": now_ts,
                "updatedAt": now_iso,
            }
            if not dry_run:
                save_state(state_path, out)
            return out

        if dry_run:
            return {
                "status": "dry_run",
                "windowStart": window_start.isoformat(timespec="seconds"),
                "windowEnd": window_end.isoformat(timespec="seconds"),
                "wecomCount": len(wecom_events),
                "sourceComplete": bool(completeness.get("complete")),
                "incompleteReasons": list(completeness.get("reasons") or []),
                "created": len(plan["create"]),
                "updated": len(plan["update"]),
                "deleted": len(plan["delete"]),
                "deletionsSkipped": len(plan.get("deletions_skipped", [])),
                "skipped": len(plan["skipped"]),
                "unchanged": len(plan["unchanged"]),
                "changed": len(plan["create"]) + len(plan["update"]) + len(plan["delete"]),
                "plan": {
                    "create": [
                        {"summary": x["body"]["summary"], "start": x["body"]["start"]}
                        for x in plan["create"]
                    ],
                    "update": [
                        {"summary": x["body"]["summary"], "start": x["body"]["start"]}
                        for x in plan["update"]
                    ],
                    "delete": [
                        {"summary": x["summary"], "reason": x["reason"]}
                        for x in plan["delete"]
                    ],
                    "deletionsSkipped": [
                        {"summary": x["summary"], "reason": x["reason"]}
                        for x in plan.get("deletions_skipped", [])
                    ],
                    "skipped": [
                        {
                            "summary": x["summary"],
                            "matchedManual": x["matched_manual_summary"],
                        }
                        for x in plan["skipped"]
                    ],
                },
            }

        created = 0
        updated = 0
        deleted = 0
        deletions_skipped_count = len(plan.get("deletions_skipped", []))
        errors: list[str] = []
        cal_id = cfg["googleCalendarId"]

        for item in plan["create"]:
            try:
                client.create_event(cal_id, item["body"])
                created += 1
            except SyncAbortError as exc:
                errors.append(clean_text(str(exc), 120))

        for item in plan["update"]:
            try:
                client.patch_event(cal_id, item["event_id"], item["body"])
                updated += 1
            except SyncAbortError as exc:
                errors.append(clean_text(str(exc), 120))

        for item in plan["delete"]:
            if item.get("reason") == "removed_in_wecom" and not _source_complete_for_managed_event(
                str(item.get("wecom_key") or ""),
                item.get("source_priv"),
                completeness,
            ):
                deletions_skipped_count += 1
                continue
            try:
                client.delete_event(cal_id, item["event_id"])
                deleted += 1
            except SyncAbortError as exc:
                errors.append(clean_text(str(exc), 120))

        out = {
            "status": "ok" if not errors and completeness.get("complete") else "partial",
            "created": created,
            "updated": updated,
            "deleted": deleted,
            "deletionsSkipped": deletions_skipped_count,
            "sourceComplete": bool(completeness.get("complete")),
            "incompleteReasons": list(completeness.get("reasons") or []),
            "skipped": len(plan["skipped"]),
            "unchanged": len(plan["unchanged"]),
            "changed": created + updated + deleted,
            "errorCount": len(errors),
            "lastRunEpoch": now_ts,
            "updatedAt": now_iso,
        }
        save_state(state_path, out)
        return out
    finally:
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
        except OSError:
            pass
        os.close(lock_fd)


def status_report(config_path: Path) -> dict[str, Any]:
    cfg = load_wecom_config(config_path)
    wecom_bin = resolve_wecom_binary(cfg["wecomBin"])
    wecom_auth = check_wecom_authorized(wecom_bin) if wecom_bin else False
    client_path = expand_path(cfg["googleOAuthClientFile"], DEFAULT_OAUTH_CLIENT_PATH)
    token_path = expand_path(cfg["googleTokenFile"], DEFAULT_TOKEN_PATH)
    gcal_client = GoogleCalendarClient(token_path=token_path, client_path=client_path)
    return {
        "enabled": cfg["enabled"],
        "syncIntervalMinutes": cfg["syncIntervalMinutes"],
        "lookaheadDays": cfg["lookaheadDays"],
        "googleCalendarId": cfg["googleCalendarId"],
        "wecomCliInstalled": bool(wecom_bin),
        "wecomCliAuthorized": wecom_auth,
        "googleOAuthClientPresent": client_path.exists(),
        "googleTokenPresent": gcal_client.has_token(),
        "lastState": load_state(STATE_PATH),
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="One-way idempotent WeCom -> Google Calendar sync for Omarchy Smart Calendar."
    )
    parser.add_argument("--config", type=Path, default=CONFIG_PATH)
    parser.add_argument("--auth", action="store_true", help="Authorize Google Calendar OAuth2 via browser")
    parser.add_argument("--dry-run", action="store_true", help="Preview sync diff without modifying Google Calendar")
    parser.add_argument("--force", action="store_true", help="Ignore syncIntervalMinutes cooldown")
    parser.add_argument("--status", action="store_true", help="Print integration readiness status")
    args = parser.parse_args()

    if args.auth:
        cfg = load_wecom_config(args.config)
        client_path = expand_path(cfg["googleOAuthClientFile"], DEFAULT_OAUTH_CLIENT_PATH)
        token_path = expand_path(cfg["googleTokenFile"], DEFAULT_TOKEN_PATH)
        return run_interactive_google_auth(client_path, token_path)

    if args.status:
        print(json.dumps(status_report(args.config), ensure_ascii=False, indent=2))
        return 0

    result = sync_once(args.config, force=args.force, dry_run=args.dry_run)
    print(json.dumps(result, ensure_ascii=False))
    # Always exit 0 in normal/background mode so missing wecom-cli / auth never surfaces as an error
    return 0


if __name__ == "__main__":
    sys.exit(main())
