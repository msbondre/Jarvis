"""Natural-language time parsing. `NOW` is a fixed Saturday afternoon so every case is deterministic."""

from datetime import datetime, timedelta

import pytest

from jarvis.services.timeparse import describe, parse_duration, parse_when, strip_when

NOW = datetime(2026, 11, 28, 15, 30, 0)  # Saturday


def due(text: str, now: datetime = NOW):
    w = parse_when(text, now)
    assert w is not None, f"no time found in {text!r}"
    assert w.due is not None, f"{text!r} gave a day but no time"
    return w.due


@pytest.mark.parametrize(
    "text,expected",
    [
        ("in 10 minutes", NOW + timedelta(minutes=10)),
        ("in an hour", NOW + timedelta(hours=1)),
        ("in half an hour", NOW + timedelta(minutes=30)),
        ("in two hours", NOW + timedelta(hours=2)),
        ("in a minute", NOW + timedelta(minutes=1)),
        ("30 minutes from now", NOW + timedelta(minutes=30)),
        ("in 45 seconds", NOW + timedelta(seconds=45)),
        ("in 3 weeks", NOW + timedelta(weeks=3)),
        ("IN 5 MINUTES", NOW + timedelta(minutes=5)),
    ],
)
def test_relative_times(text, expected):
    w = parse_when(text, NOW)
    assert w.due == expected and w.relative is True


def test_relative_days_can_take_a_clock_time():
    assert due("in 2 days at 5pm") == datetime(2026, 11, 30, 17, 0)
    w = parse_when("in 2 days", NOW)
    assert w.due == NOW + timedelta(days=2) and w.has_time is False


@pytest.mark.parametrize(
    "text,expected",
    [
        ("tomorrow", datetime(2026, 11, 29, 9, 0)),
        ("tomorrow at 9:30", datetime(2026, 11, 29, 9, 30)),
        ("tomorrow morning", datetime(2026, 11, 29, 9, 0)),
        ("tomorrow afternoon", datetime(2026, 11, 29, 15, 0)),
        ("tomorrow evening", datetime(2026, 11, 29, 18, 0)),
        ("tomorrow at 5pm", datetime(2026, 11, 29, 17, 0)),
        ("tomorrow at 9 in the morning", datetime(2026, 11, 29, 9, 0)),
        ("today at 5pm", datetime(2026, 11, 28, 17, 0)),
        ("tonight", datetime(2026, 11, 28, 20, 0)),
        ("this evening", datetime(2026, 11, 28, 18, 0)),
        ("day after tomorrow at noon", datetime(2026, 11, 30, 12, 0)),
        ("next week", datetime(2026, 12, 5, 9, 0)),
    ],
)
def test_day_words(text, expected):
    assert due(text) == expected


def test_today_without_a_time_asks_for_one():
    w = parse_when("today", NOW)
    assert w is not None and w.needs_time


@pytest.mark.parametrize(
    "text,expected,rolled",
    [
        ("at 5pm", datetime(2026, 11, 28, 17, 0), False),  # still ahead today
        ("at 5:45 pm", datetime(2026, 11, 28, 17, 45), False),
        ("at 17:30", datetime(2026, 11, 28, 17, 30), False),
        ("at 3pm", datetime(2026, 11, 29, 15, 0), True),  # 3pm has passed today -> tomorrow
        ("at noon", datetime(2026, 11, 29, 12, 0), True),
        ("at midnight", datetime(2026, 11, 29, 0, 0), True),
        ("at 7", datetime(2026, 11, 28, 19, 0), False),  # the next time the clock reads 7: 7pm
        ("at 5", datetime(2026, 11, 28, 17, 0), False),  # 1-6 are taken as the afternoon
        ("at 9 in the evening", datetime(2026, 11, 28, 21, 0), False),
        ("at 5 in the morning", datetime(2026, 11, 29, 5, 0), True),
        ("5 o'clock", datetime(2026, 11, 28, 17, 0), False),
    ],
)
def test_time_of_day_only(text, expected, rolled):
    w = parse_when(text, NOW)
    assert w.due == expected and w.rolled is rolled


def test_next_seven_picks_morning_when_it_is_still_ahead():
    assert due("at 7", datetime(2026, 11, 28, 6, 0)) == datetime(2026, 11, 28, 7, 0)


@pytest.mark.parametrize(
    "text,expected",
    [
        ("on Monday", datetime(2026, 11, 30, 9, 0)),
        ("next monday", datetime(2026, 11, 30, 9, 0)),
        ("friday at 3pm", datetime(2026, 12, 4, 15, 0)),
        ("this Friday", datetime(2026, 12, 4, 9, 0)),
        ("on Saturday at 5pm", datetime(2026, 11, 28, 17, 0)),  # today is Saturday and 5pm is ahead
        ("saturday at 3pm", datetime(2026, 12, 5, 15, 0)),  # 3pm already passed today -> next Saturday
        ("saturday", datetime(2026, 12, 5, 9, 0)),  # 9am already passed -> next Saturday
    ],
)
def test_weekdays(text, expected):
    assert due(text) == expected


@pytest.mark.parametrize(
    "text,expected",
    [
        ("December 3rd at 10am", datetime(2026, 12, 3, 10, 0)),
        ("3 December", datetime(2026, 12, 3, 9, 0)),
        ("on the 25th of December at 6pm", datetime(2026, 12, 25, 18, 0)),
        ("on March 5th", datetime(2027, 3, 5, 9, 0)),  # said in November: next March
        ("2026-12-25 14:00", datetime(2026, 12, 25, 14, 0)),
        ("Dec 31, 2027 at noon", datetime(2027, 12, 31, 12, 0)),
    ],
)
def test_calendar_dates(text, expected):
    assert due(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "buy milk", "call mom", "take 2 apples", "meet me at 5th street", "say good morning to everyone",
        "February 30", "it costs 50%", "the 3 musketeers", "",
    ],
)
def test_text_without_a_time_is_left_alone(text):
    w = parse_when(text, NOW)
    assert w is None


def test_in_the_morning_with_no_day_means_the_next_morning():
    assert due("in the morning") == datetime(2026, 11, 29, 9, 0)


@pytest.mark.parametrize(
    "text,expected",
    [
        ("call mom at 5pm", "call mom"),
        ("take medicine tomorrow morning", "take medicine"),
        ("in 10 minutes call the dentist", "call the dentist"),
        ("buy milk on Friday at 3pm", "buy milk"),
        ("stretch in 5 minutes", "stretch"),
        ("submit the report by tomorrow at 9", "submit the report"),
        ("pay rent on December 1st", "pay rent"),
        ("water the plants tonight", "water the plants"),
    ],
)
def test_strip_when_leaves_just_the_task(text, expected):
    w = parse_when(text, NOW)
    assert strip_when(text, w) == expected


def test_seconds_are_dropped_from_now():
    w = parse_when("in 1 hour", datetime(2026, 11, 28, 15, 30, 42, 999))
    assert w.due == datetime(2026, 11, 28, 16, 30, 42)


@pytest.mark.parametrize(
    "text,expected",
    [("10 minutes", timedelta(minutes=10)), ("an hour", timedelta(hours=1)), ("half an hour", timedelta(minutes=30)),
     ("for 2 days", timedelta(days=2)), ("15 mins", timedelta(minutes=15))],
)
def test_parse_duration(text, expected):
    assert parse_duration(text) == expected


def test_parse_duration_without_a_duration():
    assert parse_duration("banana") is None


def test_describe_reads_naturally():
    assert describe(datetime(2026, 11, 28, 17, 0), NOW) == "today at 5:00 PM"
    assert describe(datetime(2026, 11, 29, 9, 5), NOW) == "tomorrow at 9:05 AM"
    assert describe(datetime(2026, 12, 2, 15, 0), NOW) == "Wednesday at 3:00 PM"
    assert describe(datetime(2026, 12, 25, 18, 0), NOW) == "December 25 at 6:00 PM"
    assert describe(datetime(2027, 1, 3, 8, 0), NOW) == "January 3 2027 at 8:00 AM"
