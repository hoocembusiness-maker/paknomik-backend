from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from django.test import SimpleTestCase

from user.availability import DEFAULT_WEEKLY_HOURS, compute_availability


class AvailabilityCalculationTests(SimpleTestCase):
    zone = "Africa/Algiers"
    hours = DEFAULT_WEEKLY_HOURS

    def calculate(self, local_time, **overrides):
        local = datetime.fromisoformat(local_time).replace(tzinfo=ZoneInfo(self.zone))
        values = {
            "now_utc": local.astimezone(timezone.utc),
            "timezone": self.zone,
            "weekly_hours": self.hours,
            "leave_periods": [],
            "last_seen_utc": None,
            "show_online": True,
        }
        values.update(overrides)
        return compute_availability(**values)

    def test_default_schedule_is_sunday_through_thursday_8_to_16(self):
        self.assertEqual(self.calculate("2026-11-22T08:00")['status'], "ouvert")
        self.assertEqual(self.calculate("2026-11-26T15:59")['status'], "ouvert")
        self.assertEqual(self.calculate("2026-11-27T10:00")['status'], "ferme")
        self.assertEqual(self.calculate("2026-11-22T16:00")['status'], "ferme")

    def test_online_priority_and_five_minute_boundary(self):
        now = datetime(2026, 11, 22, 7, 0, tzinfo=timezone.utc)
        self.assertEqual(
            self.calculate(
                "2026-11-22T08:00",
                last_seen_utc=now - timedelta(minutes=4, seconds=59),
            )["status"],
            "en_ligne",
        )
        self.assertEqual(
            self.calculate(
                "2026-11-22T08:00",
                last_seen_utc=now - timedelta(minutes=5),
            )["status"],
            "ouvert",
        )

    def test_leave_has_priority_over_online_and_includes_both_dates(self):
        leaves = [{"start_date": date(2026, 11, 22), "end_date": date(2026, 11, 23)}]
        result = self.calculate(
            "2026-11-22T09:00",
            leave_periods=leaves,
            last_seen_utc=datetime(2026, 11, 22, 8, 59, tzinfo=timezone.utc),
        )
        self.assertEqual(result["status"], "en_conge")
        self.assertEqual(result["return_date"], date(2026, 11, 24))
        self.assertEqual(
            self.calculate("2026-11-23T23:59", leave_periods=leaves)["status"],
            "en_conge",
        )
        self.assertEqual(
            self.calculate("2026-11-24T00:00", leave_periods=leaves)["status"],
            "ferme",
        )

    def test_show_online_false_uses_working_hours_status(self):
        now = datetime(2026, 11, 22, 7, 59, tzinfo=timezone.utc)
        self.assertEqual(
            self.calculate(
                "2026-11-22T08:00",
                last_seen_utc=now,
                show_online=False,
            )["status"],
            "ouvert",
        )

    def test_multiple_slots_and_start_included_end_excluded(self):
        hours = {7: [(time(8), time(10)), (time(13), time(16))]}
        self.assertEqual(
            self.calculate("2026-11-22T08:00", weekly_hours=hours)["status"], "ouvert"
        )
        self.assertEqual(
            self.calculate("2026-11-22T10:00", weekly_hours=hours)["status"], "ferme"
        )
        self.assertEqual(
            self.calculate("2026-11-22T13:00", weekly_hours=hours)["status"], "ouvert"
        )

    def test_next_change_skips_the_current_instant_and_returns_utc(self):
        result = self.calculate("2026-11-22T09:00")
        self.assertEqual(result["next_change_at"], datetime(2026, 11, 22, 15, 0, tzinfo=timezone.utc))

    def test_other_timezone_and_daylight_saving_transition(self):
        now = datetime(2026, 3, 29, 0, 30, tzinfo=timezone.utc)
        result = compute_availability(
            now_utc=now,
            timezone="Europe/Paris",
            weekly_hours={7: [(time(1), time(4))]},
            leave_periods=[],
            last_seen_utc=None,
            show_online=True,
        )
        self.assertEqual(result["status"], "ouvert")
        self.assertEqual(result["next_change_at"], datetime(2026, 3, 29, 2, 0, tzinfo=timezone.utc))

    def test_naive_instants_and_invalid_timezone_are_rejected(self):
        with self.assertRaises(ValueError):
            self.calculate(
                "2026-11-22T08:00",
                now_utc=datetime(2026, 11, 22, 7, 0),
            )
        with self.assertRaises(ValueError):
            compute_availability(
                now_utc=datetime.now(timezone.utc),
                timezone="Unknown/Place",
                weekly_hours=self.hours,
                leave_periods=[],
                last_seen_utc=None,
                show_online=False,
            )
