"""Supplier availability calculations and batched data adapters."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone as datetime_timezone
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


ONLINE_THRESHOLD = timedelta(minutes=5)
DEFAULT_TIMEZONE = "Africa/Algiers"
DEFAULT_WEEKLY_HOURS = {
    1: ((time(8), time(16)),),
    2: ((time(8), time(16)),),
    3: ((time(8), time(16)),),
    4: ((time(8), time(16)),),
    5: (),
    6: (),
    7: ((time(8), time(16)),),
}
STATUS_CACHE_TTL = 45
HEARTBEAT_CACHE_TTL = 360

STATUS_LABEL_KEYS = {
    "en_ligne": "availability.online",
    "ouvert": "availability.open",
    "ferme": "availability.closed",
    "en_conge": "availability.on_leave",
}


def _aware_utc(value: datetime, name: str) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be timezone-aware.")
    return value.astimezone(datetime_timezone.utc)


def _as_date(value: Any) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value))


def _leave_bounds(period: Any) -> tuple[date, date]:
    if isinstance(period, dict):
        start, end = period["start_date"], period["end_date"]
    else:
        start, end = period.start_date, period.end_date
    return _as_date(start), _as_date(end)


def _weekly_intervals(weekly_hours: Any, weekday: int) -> list[tuple[time, time]]:
    if isinstance(weekly_hours, dict):
        rows = weekly_hours.get(weekday, weekly_hours.get(str(weekday), ()))
    else:
        rows = [
            row
            for row in weekly_hours
            if int(row.weekday) == weekday
        ]

    intervals = []
    for row in rows:
        if isinstance(row, dict):
            start, end = row["start"], row["end"]
        elif hasattr(row, "start"):
            start, end = row.start, row.end
        else:
            start, end = row
        if isinstance(start, str):
            start = time.fromisoformat(start)
        if isinstance(end, str):
            end = time.fromisoformat(end)
        intervals.append((start, end))
    return intervals


def _base_status(local_now: datetime, weekly_hours: Any, leave_periods: list[Any]) -> str:
    current_date = local_now.date()
    for period in leave_periods:
        start_date, end_date = _leave_bounds(period)
        if start_date <= current_date <= end_date:
            return "en_conge"

    for start, end in _weekly_intervals(weekly_hours, current_date.isoweekday()):
        if start <= local_now.timetz().replace(tzinfo=None) < end:
            return "ouvert"
    return "ferme"


def _local_boundary(day: date, at: time, zone: ZoneInfo) -> datetime:
    return datetime.combine(day, at).replace(tzinfo=zone)


def _next_change(
    local_now: datetime,
    zone: ZoneInfo,
    weekly_hours: Any,
    leave_periods: list[Any],
) -> datetime | None:
    base = _base_status(local_now, weekly_hours, leave_periods)
    candidates: set[datetime] = set()

    for offset in range(9):
        day = local_now.date() + timedelta(days=offset)
        for start, end in _weekly_intervals(weekly_hours, day.isoweekday()):
            candidates.add(_local_boundary(day, start, zone))
            candidates.add(_local_boundary(day, end, zone))

    start_day = local_now.date() - timedelta(days=1)
    end_day = local_now.date() + timedelta(days=370)
    for period in leave_periods:
        leave_start, leave_end = _leave_bounds(period)
        if start_day <= leave_start <= end_day:
            candidates.add(_local_boundary(leave_start, time.min, zone))
        leave_return = leave_end + timedelta(days=1)
        if start_day <= leave_return <= end_day:
            candidates.add(_local_boundary(leave_return, time.min, zone))

    for candidate in sorted(candidates):
        if candidate <= local_now:
            continue
        before = _base_status(candidate - timedelta(microseconds=1), weekly_hours, leave_periods)
        after = _base_status(candidate, weekly_hours, leave_periods)
        if before != after and (before == base or after == base):
            return candidate.astimezone(datetime_timezone.utc)
    return None


def compute_availability(
    now_utc: datetime,
    timezone: str,
    weekly_hours: Any,
    leave_periods: list[Any],
    last_seen_utc: datetime | None,
    show_online: bool,
) -> dict[str, Any]:
    """Return a supplier's public status from timezone-aware inputs only."""
    now = _aware_utc(now_utc, "now_utc")
    last_seen = _aware_utc(last_seen_utc, "last_seen_utc") if last_seen_utc else None
    try:
        zone = ZoneInfo(timezone)
    except ZoneInfoNotFoundError as exc:
        raise ValueError(f"Unknown IANA timezone: {timezone}") from exc

    local_now = now.astimezone(zone)
    base_status = _base_status(local_now, weekly_hours, leave_periods)
    active_leave = None
    if base_status == "en_conge":
        for period in leave_periods:
            start_date, end_date = _leave_bounds(period)
            if start_date <= local_now.date() <= end_date:
                active_leave = period
                break

    if base_status == "en_conge":
        status = "en_conge"
        return_date = _leave_bounds(active_leave)[1] + timedelta(days=1)
    elif show_online and last_seen and timedelta(0) <= now - last_seen < ONLINE_THRESHOLD:
        status = "en_ligne"
        return_date = None
    else:
        status = base_status
        return_date = None

    return {
        "status": status,
        "label_key": STATUS_LABEL_KEYS[status],
        "next_change_at": _next_change(local_now, zone, weekly_hours, leave_periods),
        "return_date": return_date,
    }


def _status_cache_key(supplier_id: int) -> str:
    return f"supplier-availability:status:{supplier_id}"


def _heartbeat_cache_key(supplier_id: int) -> str:
    return f"supplier-availability:last-seen:{supplier_id}"


def record_supplier_heartbeat(supplier_id: int, seen_at: datetime | None = None) -> None:
    """Record a short-lived presence marker without writing to the database."""
    from django.core.cache import cache

    moment = _aware_utc(seen_at or datetime.now(datetime_timezone.utc), "seen_at")
    cache.set(_heartbeat_cache_key(supplier_id), moment.isoformat(), HEARTBEAT_CACHE_TTL)
    cache.delete(_status_cache_key(supplier_id))


def clear_supplier_availability_cache(supplier_id: int) -> None:
    from django.core.cache import cache

    cache.delete(_status_cache_key(supplier_id))


def _cached_heartbeat(supplier_id: int) -> datetime | None:
    from django.core.cache import cache

    raw = cache.get(_heartbeat_cache_key(supplier_id))
    if not raw:
        return None
    try:
        moment = datetime.fromisoformat(raw)
        return _aware_utc(moment, "cached heartbeat")
    except (TypeError, ValueError):
        return None


def get_availability_for_suppliers(
    suppliers: Any,
    now_utc: datetime | None = None,
    *,
    use_cache: bool = True,
    ignore_leaves: bool = False,
) -> dict[int, dict[str, Any]]:
    """Compute statuses for a batch of suppliers with a bounded query count."""
    from django.core.cache import cache
    from user.models import LeavePeriod, SupplierAvailabilitySettings, WorkingHours
    from user.platform_config import (
        availability_default_timezone,
        availability_default_weekly_hours,
    )

    suppliers = list(suppliers)
    if not suppliers:
        return {}
    now = _aware_utc(now_utc or datetime.now(datetime_timezone.utc), "now_utc")
    result = {}
    uncached = []
    for supplier in suppliers:
        payload = cache.get(_status_cache_key(supplier.pk)) if use_cache and now_utc is None else None
        if payload is None:
            uncached.append(supplier)
        else:
            result[supplier.pk] = payload
            supplier.availability = payload

    if not uncached:
        return result

    supplier_ids = [supplier.pk for supplier in uncached]
    settings_by_supplier = {
        row.supplier_id: row
        for row in SupplierAvailabilitySettings.objects.filter(supplier_id__in=supplier_ids)
    }
    hours_by_supplier: dict[int, list[WorkingHours]] = {}
    for row in WorkingHours.objects.filter(supplier_id__in=supplier_ids).order_by(
        "supplier_id", "weekday", "start"
    ):
        hours_by_supplier.setdefault(row.supplier_id, []).append(row)
    local_today = now.date()
    leaves_by_supplier: dict[int, list[LeavePeriod]] = {}
    for row in LeavePeriod.objects.filter(
        supplier_id__in=supplier_ids,
        cancelled_at__isnull=True,
        start_date__lte=local_today + timedelta(days=371),
        end_date__gte=local_today - timedelta(days=1),
    ).order_by("supplier_id", "start_date"):
        leaves_by_supplier.setdefault(row.supplier_id, []).append(row)

    platform_timezone = availability_default_timezone()
    platform_hours = availability_default_weekly_hours()
    for supplier in uncached:
        settings = settings_by_supplier.get(supplier.pk)
        timezone_name = (settings.timezone if settings else "") or platform_timezone
        custom_hours = hours_by_supplier.get(supplier.pk, [])
        weekly_hours = (
            custom_hours
            if settings and not settings.uses_default_hours
            else platform_hours
        )
        payload = compute_availability(
            now_utc=now,
            timezone=timezone_name,
            weekly_hours=weekly_hours,
            leave_periods=[] if ignore_leaves else leaves_by_supplier.get(supplier.pk, []),
            last_seen_utc=_cached_heartbeat(supplier.pk),
            show_online=settings.show_online if settings else True,
        )
        payload["timezone"] = timezone_name
        result[supplier.pk] = payload
        supplier.availability = payload
        if use_cache and now_utc is None:
            cache.set(_status_cache_key(supplier.pk), payload, STATUS_CACHE_TTL)
    return result


def get_supplier_availability(supplier: Any) -> dict[str, Any]:
    return get_availability_for_suppliers([supplier])[supplier.pk]


def is_within_working_hours(supplier: Any, moment: datetime) -> bool:
    payload = get_availability_for_suppliers(
        [supplier],
        now_utc=moment,
        use_cache=False,
        ignore_leaves=True,
    )[supplier.pk]
    return payload["status"] == "ouvert"


def is_on_leave(supplier: Any, day: date) -> bool:
    from user.models import LeavePeriod

    return LeavePeriod.objects.filter(
        supplier_id=supplier.pk,
        cancelled_at__isnull=True,
        start_date__lte=day,
        end_date__gte=day,
    ).exists()

