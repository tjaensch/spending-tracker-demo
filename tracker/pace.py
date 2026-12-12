"""Month-so-far gauge: where this month stands against a typical month, with an honest range.

Expected finish = spent so far + a typical month's habitual spending for the remaining days. The range comes from a
walk-forward backtest on your own reliable months (actual / forecast at the same day of month), so it is as wide as
past forecasts really were. Trips and one-offs are not predictable, so they show up as a spread, not a promise.
"""
from __future__ import annotations

import calendar
import statistics as st
from datetime import date

from . import analysis, facts

MIN_MONTHS = 5


def _quantile(vals: list[float], q: float) -> float:
    v = sorted(vals)
    pos = q * (len(v) - 1)
    lo = int(pos)
    hi = min(lo + 1, len(v) - 1)
    return v[lo] + (v[hi] - v[lo]) * (pos - lo)


def compute(txns: list[dict], fx: dict, today: date) -> dict | None:
    good = list(fx["reliable_months_used"])
    if len(good) < MIN_MONTHS:
        return None
    trips, oneoffs = facts.trip_windows(txns), facts.one_off_ids(txns)
    cur = analysis.month_key(today)
    dim_now = calendar.monthrange(today.year, today.month)[1]
    month_days = {m: calendar.monthrange(int(m[:4]), int(m[5:]))[1] for m in [*good, cur]}
    all_daily = {m: [0.0] * month_days[m] for m in month_days}
    norm_daily = {m: [0.0] * month_days[m] for m in month_days}
    trip_so_far = 0.0
    for t in analysis.spending(txns):
        m = analysis.month_key(analysis.d(t))
        if m not in all_daily:
            continue
        day = analysis.d(t).day - 1
        all_daily[m][day] -= t["amount"]
        in_trip = any(a <= analysis.d(t) <= b for a, b in trips)
        if t["id"] not in oneoffs and not in_trip:
            norm_daily[m][day] -= t["amount"]
        elif m == cur and in_trip:
            trip_so_far -= t["amount"]
    day = today.day
    norm_total = {m: sum(norm_daily[m]) for m in good}
    all_total = {m: sum(all_daily[m]) for m in good}

    def forecast(m: str, typical: float, d: int) -> float:
        d = min(d, month_days[m])
        return sum(all_daily[m][:d]) + typical * (month_days[m] - d) / month_days[m]

    ratios = []
    for i in range(3, len(good)):  # walk-forward: each month is predicted only from the months before it
        typical_i = st.median(norm_total[x] for x in good[max(0, i - 6):i])
        f = forecast(good[i], typical_i, day)
        if f > 0:
            ratios.append(all_total[good[i]] / f)
    typical = st.median(norm_total[x] for x in good[-6:])
    so_far = sum(all_daily[cur][:day])
    expected = so_far + typical * (dim_now - day) / dim_now
    q_lo, q_hi = (_quantile(ratios, 0.1), _quantile(ratios, 0.9)) if len(ratios) >= 4 else (0.8, 1.25)
    low = max(so_far, expected * min(q_lo, 0.9))
    high = expected * max(q_hi, 1.1)
    to_date_norm = st.median(sum(norm_daily[m][:min(day, month_days[m])]) for m in good[-6:])
    so_far_norm = sum(norm_daily[cur][:day])
    ratio = so_far_norm / to_date_norm if to_date_norm > 0 else 1.0
    status = "above" if ratio > 1.15 else "below" if ratio < 0.85 else "in line"
    return {
        "month": cur, "day": day, "days_in_month": dim_now, "so_far": round(so_far, 2),
        "typical_month": round(typical, 2), "typical_to_date": round(to_date_norm, 2), "so_far_habitual": round(so_far_norm, 2),
        "status": status, "vs_typical_pct": round((ratio - 1) * 100), "expected_finish": round(expected, 2),
        "range_low": round(low, 2), "range_high": round(high, 2), "trip_so_far": round(trip_so_far, 2),
        "basis_months": len(good[-6:]), "backtest_points": len(ratios),
    }


def sentence(p: dict) -> str:
    usd = lambda x: f"${x:,.0f}"  # noqa: E731
    s = (f"{usd(p['so_far'])} spent by day {p['day']} of {p['days_in_month']}; habitual spending is {p['status']} "
         f"({p['vs_typical_pct']:+d}% vs a typical month to date). Likely finish {usd(p['range_low'])}-{usd(p['range_high'])} "
         f"(typical month {usd(p['typical_month'])}).")
    return s + (f" Includes {usd(p['trip_so_far'])} of trip spending." if p["trip_so_far"] >= 50 else "")
