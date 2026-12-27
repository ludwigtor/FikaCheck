"""Spending limits, checked before each review."""

from typing import Any, Dict, Optional

from src.metrics import Metrics


def why_not_now(config: Dict[str, Any], metrics: Metrics) -> Optional[str]:
    """
    The reason to hold back further reviews, or None to go ahead.

    Held-back pull requests are not marked as handled, so they are picked up
    once the limit allows it. A review that has started is not interrupted by
    these limits, which makes `per_review_usd` the most a limit can be
    overshot by, give or take one model response.
    """
    budget = config["budget"]
    monthly, daily = budget.get("monthly_usd"), budget.get("daily_usd")
    hourly = budget.get("max_reviews_per_hour")
    if monthly is not None and metrics.spent_this_month_usd() >= float(monthly):
        return f"The monthly budget of ${float(monthly):.2f} is used up"
    if daily is not None and metrics.spent_usd(days=1) >= float(daily):
        return f"Today's budget of ${float(daily):.2f} is used up"
    if hourly is not None and metrics.reviews_in_last_hour() >= int(hourly):
        return f"The limit of {int(hourly)} reviews per hour is reached"
    return None


def overview(config: Dict[str, Any], metrics: Metrics) -> Dict[str, Any]:
    budget = config["budget"]
    return {
        "monthly_usd": budget.get("monthly_usd"),
        "daily_usd": budget.get("daily_usd"),
        "spent_month_usd": round(metrics.spent_this_month_usd(), 2),
        "spent_today_usd": round(metrics.spent_usd(days=1), 2),
        "paused_by_budget": why_not_now(config, metrics),
    }
