from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List
from uuid import uuid4
from zoneinfo import ZoneInfo

from app.schemas import CalendarEvent
from app.utils.time_resolution import normalize_timezone_name
from icalendar import Calendar
from icalendar.parser import Contentlines


def _parse_google_time(info: Dict[str, Any], timezone_name: str) -> float:
    dt_str = info.get("dateTime") or info.get("date")
    if not dt_str:
        return 0.0
    dt = datetime.fromisoformat(dt_str.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=ZoneInfo(timezone_name))
    return dt.timestamp()


def parse_google_calendar(data: Dict[str, Any]) -> List[CalendarEvent]:
    events: List[CalendarEvent] = []
    calendar_zone = normalize_timezone_name(data.get("timeZone")) or "UTC"
    for item in data.get("items", []):
        event_id = item.get("id") or str(uuid4())
        summary = item.get("summary") or "Untitled Event"
        start = item.get("start", {})
        end = item.get("end", {})
        timezone_name = start.get("timeZone") or end.get("timeZone") or calendar_zone
        # CalendarEvent validates the declared event zone. Use it for local
        # end times too, unless the end supplies its own valid zone.
        start_zone = normalize_timezone_name(timezone_name) or calendar_zone
        end_zone = normalize_timezone_name(end.get("timeZone")) or start_zone
        start_ts = _parse_google_time(start, start_zone)
        end_ts = None
        if not item.get("endTimeUnspecified") and (
            end.get("dateTime") or end.get("date")
        ):
            end_ts = _parse_google_time(end, end_zone)
        recurrence = item.get("recurrence")
        recurrence_lines = recurrence if isinstance(recurrence, list) else []
        raw_rule = next(
            (
                line
                for line in recurrence_lines
                if str(line).upper().startswith("RRULE:")
            ),
            None,
        )
        recurrence_exceptions = [
            str(line) for line in recurrence_lines if line is not raw_rule
        ]
        rrule_value = (
            str(raw_rule).replace("RRULE:", "", 1)
            if raw_rule and str(raw_rule).upper().startswith("RRULE:")
            else (str(raw_rule) if raw_rule else None)
        )
        events.append(
            CalendarEvent(
                id=event_id,
                title=summary,
                description=item.get("description"),
                location=item.get("location"),
                start_time=start_ts,
                end_time=end_ts,
                rrule=rrule_value,
                recurrence_exceptions=recurrence_exceptions,
                recurrence_import_warning=(
                    "Imported recurrence exceptions are preserved as metadata but "
                    "are not applied to occurrence expansion yet."
                    if recurrence_exceptions
                    else None
                ),
                timezone=timezone_name,
            )
        )
    return events


def _to_timestamp(value: Any) -> float:
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.timestamp()
    if isinstance(value, date):
        dt = datetime(value.year, value.month, value.day, tzinfo=timezone.utc)
        return dt.timestamp()
    return float(value)


def _encoded_ics_properties(component, names: List[str]) -> List[str]:
    encoded: List[str] = []
    for name in names:
        raw = component.get(name)
        if raw is None:
            continue
        values = raw if isinstance(raw, list) else [raw]
        for value in values:
            payload = value.to_ical() if hasattr(value, "to_ical") else str(value)
            text = (
                payload.decode("utf-8") if isinstance(payload, bytes) else str(payload)
            )
            encoded.append(f"{name.upper()}:{text}")
    return encoded


def _ics_nominal_duration_days(ics_bytes: bytes) -> dict[int, int]:
    # icalendar decodes P1D and PT24H to the same timedelta. Retain calendar
    # days from the unfolded source so clock changes keep their meaning.
    days_by_event = {}
    stack = []
    event_index = -1
    for line in Contentlines.from_ical(ics_bytes):
        name, _, value = line.partition(":")
        name = name.partition(";")[0].upper()
        if name == "BEGIN":
            stack.append(value.upper())
            if stack[-1] == "VEVENT":
                event_index += 1
        elif name == "END":
            stack.pop()
        elif name == "DURATION" and stack[-1:] == ["VEVENT"]:
            match = re.match(r"\+?P(\d+)([WD])", line.parts()[2], re.IGNORECASE)
            if match:
                count, unit = match.groups()
                days_by_event[event_index] = int(count) * (
                    7 if unit.upper() == "W" else 1
                )
    return days_by_event


def parse_ics(ics_bytes: bytes) -> List[CalendarEvent]:
    cal = Calendar.from_ical(ics_bytes)
    events: List[CalendarEvent] = []
    components = [component for component in cal.walk() if component.name == "VEVENT"]
    overrides_by_uid: Dict[str, List[str]] = {}
    for component in components:
        if component.get("recurrence-id") is None:
            continue
        override_uid = str(component.get("uid") or "")
        if override_uid:
            overrides_by_uid.setdefault(override_uid, []).extend(
                _encoded_ics_properties(component, ["recurrence-id"])
            )

    nominal_days = (
        _ics_nominal_duration_days(ics_bytes)
        if any("duration" in component for component in components)
        else {}
    )
    for index, component in enumerate(components):
        # A RECURRENCE-ID VEVENT is an override of its master series, not a
        # second event with the same storage id. Preserve its marker on the
        # master until exception expansion is implemented.
        if component.get("recurrence-id") is not None:
            continue
        uid = str(component.get("uid") or uuid4())
        summary = str(component.get("summary", "Untitled Event"))
        start_property = component.get("dtstart")
        start = start_property.dt
        end = component.get("dtend")
        start_ts = _to_timestamp(start)
        end_ts = _to_timestamp(end.dt) if end else None
        recurrence = component.get("rrule")
        rrule_value = None
        if recurrence is not None:
            encoded = recurrence.to_ical()
            rrule_value = (
                encoded.decode("utf-8") if isinstance(encoded, bytes) else str(encoded)
            )
        recurrence_exceptions = _encoded_ics_properties(
            component, ["exdate", "rdate", "exrule", "recurrence-id"]
        )
        recurrence_exceptions.extend(overrides_by_uid.get(uid, []))
        timezone_params = getattr(start_property, "params", {})
        start_timezone = str(
            timezone_params.get("TZID")
            or getattr(getattr(start, "tzinfo", None), "key", None)
            or getattr(getattr(start, "tzinfo", None), "zone", None)
            or "UTC"
        )
        duration = component.get("duration")
        if end is None and duration is not None:
            days = timedelta(days=nominal_days.get(index, 0))
            if days and isinstance(start, datetime) and start.tzinfo is not None:
                start = start.astimezone(ZoneInfo(start_timezone))
            end_ts = _to_timestamp(start + days) + (duration.dt - days).total_seconds()
        events.append(
            CalendarEvent(
                id=uid,
                title=summary,
                description=(
                    str(component.get("description"))
                    if component.get("description") is not None
                    else None
                ),
                location=(
                    str(component.get("location"))
                    if component.get("location") is not None
                    else None
                ),
                start_time=start_ts,
                end_time=end_ts,
                rrule=rrule_value,
                recurrence_exceptions=recurrence_exceptions,
                recurrence_import_warning=(
                    "Imported recurrence exceptions are preserved as metadata but "
                    "are not applied to occurrence expansion yet."
                    if recurrence_exceptions
                    else None
                ),
                timezone=start_timezone,
            )
        )
    return events
