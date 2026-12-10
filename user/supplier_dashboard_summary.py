"""Read-only data adapter for the supplier dashboard summary."""

from datetime import timedelta

from user.reporting_period import ReportPeriod
from user.supplier_dashboard_metrics import _local_day, build_supplier_dashboard_sections
from user.models import Event


def _metric(items, key):
    return next(item for item in items if item["key"] == key)


def _daily_series(period, values):
    return [
        {"date": (period.start + timedelta(days=index)).isoformat(), "value": int(value)}
        for index, value in enumerate(values)
    ]


def _score_levels(supplier_id, period, fallback):
    days = [period.start + timedelta(days=offset) for offset in range(period.days)]
    if not days:
        return []
    events = Event.objects.filter(
        event_type=Event.EventType.SYSTEM_SCORE_UPDATED,
        context__supplier_id=supplier_id,
    ).order_by("created_at").values_list("created_at", "context")
    history = []
    for created_at, context in events:
        if created_at is None or not isinstance(context, dict):
            continue
        try:
            score = int(context.get("score_total"))
        except (TypeError, ValueError):
            continue
        history.append((_local_day(created_at), score))
    earlier = [score for day, score in history if day < days[0]]
    running = earlier[-1] if earlier else fallback
    last_by_day = {day: score for day, score in history if days[0] <= day <= days[-1]}
    result = []
    for day in days:
        running = last_by_day.get(day, running)
        result.append({"date": day.isoformat(), "value": running})
    return result


def build_supplier_dashboard_summary(supplier, period, subcategory_id=None):
    current = build_supplier_dashboard_sections(supplier, period, subcategory_id)
    previous_period = ReportPeriod(
        preset=period.preset,
        start=period.prev_start,
        end=period.prev_end,
        prev_start=period.prev_start,
        prev_end=period.prev_end,
    )
    previous = build_supplier_dashboard_sections(supplier, previous_period, subcategory_id)
    current_score = int(_metric(current["activity"], "score")["value"])
    current_score_series = _score_levels(supplier.id, period, current_score)
    previous_score_series = _score_levels(
        supplier.id,
        previous_period,
        int(_metric(previous["activity"], "score")["value"]),
    )
    previous_score = previous_score_series[-1]["value"] if previous_score_series else current_score
    current_series = {item["name"]: item["detailed"] for item in current["chart"]["series"]}
    previous_series = {item["name"]: item["detailed"] for item in previous["chart"]["series"]}

    def count_metric(key, series_name):
        current_card = _metric(current["visibility"], key)
        previous_card = _metric(previous["visibility"], key)
        return {
            "total": int(current_card["value"]),
            "previousTotal": int(previous_card["value"]),
            "changePct": current_card["change"],
            "series": _daily_series(period, current_series[series_name]),
            "previousSeries": _daily_series(previous_period, previous_series[series_name]),
        }

    rank = _metric(current["activity"], "rank")["value"]
    metrics = {
        "searchAppearances": count_metric("search_appearances", "Apparition"),
        "allVisits": count_metric("all_visits", "Visite"),
        "interactions": count_metric("interactions", "Interaction"),
        "score": {
            "total": current_score,
            "previousTotal": previous_score,
            "changePct": None,
            "changePoints": current["chart"]["totals"]["Variation de score"],
            "rank": rank,
            "series": current_score_series,
            "previousSeries": previous_score_series,
        },
    }
    return {
        "companyName": supplier.company_name,
        "period": period.as_dict(),
        "subcategoryId": current["subcategoryId"],
        "metrics": metrics,
    }