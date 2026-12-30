from datetime import datetime

import pytest

from rotatarr.config import ScheduleTime, Settings
from rotatarr.schedule import next_run, next_time, plan_key


def test_daily_time_is_today_or_tomorrow():
    daily = [ScheduleTime(time="04:00")]
    assert next_time(daily, datetime(2027, 1, 4, 3, 59)) == datetime(2027, 1, 4, 4, 0)
    assert next_time(daily, datetime(2027, 1, 4, 4, 0)) == datetime(2027, 1, 5, 4, 0)


def test_weekdays_and_several_times():
    # Monday to Friday 6:00, weekend 9:00. 2027-01-08 is a Friday.
    entries = [ScheduleTime(days=[0, 1, 2, 3, 4], time="06:00"), ScheduleTime(days=[5, 6], time="09:00")]
    assert next_time(entries, datetime(2027, 1, 8, 7, 0)) == datetime(2027, 1, 9, 9, 0)
    assert next_time(entries, datetime(2027, 1, 10, 9, 30)) == datetime(2027, 1, 11, 6, 0)


def test_once_a_week_finds_next_week():
    monday = [ScheduleTime(days=[0], time="06:00")]
    assert next_time(monday, datetime(2027, 1, 4, 6, 1)) == datetime(2027, 1, 11, 6, 0)


def test_no_times_means_manual_only():
    assert next_run("times", 60, [], 1_800_000_000) == 0
    assert next_run("interval", 0, [], 1_800_000_000) == 0
    assert next_run("interval", 60, [], 1_800_000_000) == 1_800_003_600


def test_invalid_times_are_rejected():
    with pytest.raises(ValueError):
        ScheduleTime(time="24:00")
    with pytest.raises(ValueError):
        ScheduleTime(days=[7])
    with pytest.raises(ValueError):
        ScheduleTime(days=[])
    assert ScheduleTime(days=[3, 1, 3]).days == [1, 3]


def test_plan_key_keeps_old_timers_and_sees_changes():
    s = Settings()
    assert plan_key("interval", 60, s.rotation_times) == 60
    a = plan_key("times", 60, [ScheduleTime(time="04:00")])
    b = plan_key("times", 60, [ScheduleTime(time="05:00")])
    assert a != b
