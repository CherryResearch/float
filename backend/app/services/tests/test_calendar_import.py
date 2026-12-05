from datetime import datetime, timezone

import pytest
from app.services.calendar_import import parse_google_calendar, parse_ics


def test_parse_google_calendar():
    data = {
        "items": [
            {
                "id": "evt1",
                "summary": "Meeting",
                "description": "Nightly review",
                "location": "Float",
                "start": {
                    "dateTime": "2024-01-01T09:00:00Z",
                    "timeZone": "America/Vancouver",
                },
                "end": {"dateTime": "2024-01-01T10:00:00Z"},
                "recurrence": [
                    "RRULE:FREQ=DAILY;COUNT=365",
                    "EXDATE:20240102T090000Z",
                ],
            }
        ]
    }
    events = parse_google_calendar(data)
    assert len(events) == 1
    event = events[0]
    assert event.id == "evt1"
    assert event.title == "Meeting"
    expected_start = datetime(2024, 1, 1, 9, 0, tzinfo=timezone.utc)
    expected_start = expected_start.timestamp()
    assert event.start_time == expected_start
    assert event.rrule == "FREQ=DAILY;COUNT=365"
    assert event.timezone == "America/Vancouver"
    assert event.description == "Nightly review"
    assert event.location == "Float"
    assert event.recurrence_exceptions == ["EXDATE:20240102T090000Z"]
    assert "not applied" in event.recurrence_import_warning


def test_google_import_resolves_each_local_time_in_its_own_zone():
    data = {
        "timeZone": "Europe/London",
        "items": [
            {
                "start": {
                    "dateTime": "2024-01-01T09:00:00",
                    "timeZone": "America/Vancouver",
                },
                "end": {
                    "dateTime": "2024-01-01T14:00:00",
                    "timeZone": "America/Toronto",
                },
            }
        ],
    }

    (event,) = parse_google_calendar(data)

    assert event.timezone == "America/Vancouver"
    assert event.start_time == datetime(2024, 1, 1, 17, tzinfo=timezone.utc).timestamp()
    assert event.end_time == datetime(2024, 1, 1, 19, tzinfo=timezone.utc).timestamp()


def test_google_import_uses_calendar_zone_for_all_day_event_across_dst():
    data = {
        "timeZone": "America/Vancouver",
        "items": [{"start": {"date": "2024-03-10"}, "end": {"date": "2024-03-11"}}],
    }

    (event,) = parse_google_calendar(data)

    assert event.timezone == "America/Vancouver"
    assert event.start_time == datetime(2024, 3, 10, 8, tzinfo=timezone.utc).timestamp()
    assert event.end_time == datetime(2024, 3, 11, 7, tzinfo=timezone.utc).timestamp()


@pytest.mark.parametrize(
    "fields",
    [
        {},
        {"endTimeUnspecified": True, "end": {"dateTime": "2024-05-01T14:00:00Z"}},
    ],
)
def test_google_import_preserves_unspecified_end(fields):
    data = {"items": [{"start": {"dateTime": "2024-05-01T13:00:00Z"}, **fields}]}

    (event,) = parse_google_calendar(data)

    assert event.end_time is None


def test_google_import_falls_back_for_invalid_calendar_and_secondary_zones():
    data = {
        "timeZone": "Unknown/Calendar",
        "items": [
            {
                "start": {
                    "dateTime": "2024-01-01T09:00:00",
                    "timeZone": " America/Vancouver ",
                },
                "end": {
                    "dateTime": "2024-01-01T10:00:00",
                    "timeZone": "Unknown/End",
                },
            },
            {"start": {"dateTime": "2024-01-01T09:00:00"}},
        ],
    }

    local_event, utc_event = parse_google_calendar(data)

    assert local_event.timezone == "America/Vancouver"
    assert (
        local_event.end_time
        == datetime(2024, 1, 1, 18, tzinfo=timezone.utc).timestamp()
    )
    assert utc_event.timezone == "UTC"
    assert (
        utc_event.start_time == datetime(2024, 1, 1, 9, tzinfo=timezone.utc).timestamp()
    )


def test_parse_ics():
    ics = """BEGIN:VCALENDAR
BEGIN:VEVENT
UID:abc123
SUMMARY:Party
DTSTART:20240101T090000Z
DTEND:20240101T100000Z
RRULE:FREQ=MINUTELY;INTERVAL=2;COUNT=30
EXDATE:20240101T090200Z
DESCRIPTION:Continuous review
END:VEVENT
END:VCALENDAR"""
    events = parse_ics(ics.encode())
    assert len(events) == 1
    event = events[0]
    assert event.id == "abc123"
    assert event.title == "Party"
    expected_start = datetime(2024, 1, 1, 9, 0, tzinfo=timezone.utc)
    expected_start = expected_start.timestamp()
    assert event.start_time == expected_start
    assert event.rrule == "FREQ=MINUTELY;COUNT=30;INTERVAL=2"
    assert event.description == "Continuous review"
    assert event.recurrence_exceptions == ["EXDATE:20240101T090200Z"]
    assert "not applied" in event.recurrence_import_warning


@pytest.mark.parametrize(
    ("start", "duration", "expected_end"),
    [
        (
            "DTSTART:20240501T233000Z",
            "PT90M",
            datetime(2024, 5, 2, 1, tzinfo=timezone.utc),
        ),
        (
            "DTSTART;VALUE=DATE:20240501",
            "P2D",
            datetime(2024, 5, 3, tzinfo=timezone.utc),
        ),
        (
            "DTSTART;TZID=America/New_York:20240309T120000",
            "P1D",
            datetime(2024, 3, 10, 16, tzinfo=timezone.utc),
        ),
        (
            "DTSTART;TZID=America/New_York:20240309T120000",
            "PT24H",
            datetime(2024, 3, 10, 17, tzinfo=timezone.utc),
        ),
    ],
)
def test_ics_import_retains_event_duration(start, duration, expected_end):
    ics = f"""BEGIN:VCALENDAR
VERSION:2.0
BEGIN:VEVENT
UID:duration
{start}
DURATION:{duration}
BEGIN:VALARM
ACTION:DISPLAY
DESCRIPTION:reminder
TRIGGER:-PT15M
DURATION:PT1M
REPEAT:1
END:VALARM
END:VEVENT
END:VCALENDAR"""

    (event,) = parse_ics(ics.encode())

    assert event.end_time == expected_end.timestamp()


def test_parse_ics_keeps_tzid_and_folds_override_into_master_metadata():
    ics = """BEGIN:VCALENDAR
VERSION:2.0
BEGIN:VEVENT
UID:nightly-vancouver
SUMMARY:Nightly review
DTSTART;TZID=America/Vancouver:20270313T023000
DTEND;TZID=America/Vancouver:20270313T033000
RRULE:FREQ=DAILY;COUNT=3
END:VEVENT
BEGIN:VEVENT
UID:nightly-vancouver
RECURRENCE-ID;TZID=America/Vancouver:20270314T023000
SUMMARY:Nightly review adjusted
DTSTART;TZID=America/Vancouver:20270314T040000
DTEND;TZID=America/Vancouver:20270314T050000
END:VEVENT
END:VCALENDAR"""

    events = parse_ics(ics.encode())

    assert len(events) == 1
    event = events[0]
    assert event.id == "nightly-vancouver"
    assert event.timezone == "America/Vancouver"
    assert event.rrule == "FREQ=DAILY;COUNT=3"
    assert event.recurrence_exceptions == ["RECURRENCE-ID:20270314T023000"]
    assert "not applied" in event.recurrence_import_warning
