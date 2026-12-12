"""Weekly digest: what changed this week vs last week and the recent norm, delivered by email.

Code computes every number; the AI (optional) only writes a short headline and nudges from those facts.
Run: `python -m tracker.digest --dry-run` to preview, `--send` from the weekly schedule, `--force` to bypass the
Friday-7pm-to-Saturday-noon window.
"""
from __future__ import annotations

import argparse
import html
import json
import os
import smtplib
import subprocess
import sys
import tempfile
from collections import defaultdict
from datetime import date, datetime, time, timedelta
from email.message import EmailMessage
from pathlib import Path
from zoneinfo import ZoneInfo

from . import analysis, facts, llm, pace, store
from .config import data_dir, out_dir

TZ = ZoneInfo("America/New_York")
SEND_WEEKDAY, SEND_FROM, SEND_HOURS = 4, 19, 17  # Friday 7pm through Saturday noon Eastern (GitHub drops or delays scheduled runs)


def send_day(now: datetime) -> date | None:
    """The Friday whose digest window contains `now` (the window runs past midnight into Saturday), else None."""
    now = now.astimezone(TZ)
    friday = now.date() - timedelta(days=(now.weekday() - SEND_WEEKDAY) % 7)
    start = datetime.combine(friday, time(SEND_FROM), TZ)
    return friday if start <= now < start + timedelta(hours=SEND_HOURS) else None


def should_send(now: datetime, last_sent: str | None) -> bool:
    day = send_day(now)
    return day is not None and last_sent != day.isoformat()


def _net(txns: list[dict], a: date, b: date) -> float:
    return -sum(t["amount"] for t in analysis.spending(txns) if a <= analysis.d(t) <= b)


def _by_cat(txns: list[dict], a: date, b: date) -> dict[str, float]:
    out: dict[str, float] = defaultdict(float)
    for t in analysis.spending(txns):
        if a <= analysis.d(t) <= b:
            out[t["category"]] -= t["amount"]
    return out


def compute(txns, accounts, anomalies, fx, action_view, integrity, today: date, habits=None, pace_info=None) -> dict:
    start = today - timedelta(days=6)
    prev_start, prev_end = start - timedelta(days=7), start - timedelta(days=1)
    bad = set(fx["unreliable_months"])

    def usable(a: date, b: date) -> bool:
        return analysis.month_key(a) not in bad and analysis.month_key(b) not in bad

    base_weeks = [(start - timedelta(days=7 * i), start - timedelta(days=7 * i - 6)) for i in range(2, 6)]
    base_weeks = [(a, a + timedelta(days=6)) for a, _ in base_weeks if usable(a, a + timedelta(days=6))]
    this_cat, prev_cat = _by_cat(txns, start, today), _by_cat(txns, prev_start, prev_end)
    base_cats = [_by_cat(txns, a, b) for a, b in base_weeks]
    base_avg = (sum(_net(txns, a, b) for a, b in base_weeks) / len(base_weeks)) if len(base_weeks) >= 2 else None

    movers = []
    for c, v in this_cat.items():
        usual = sum(w.get(c, 0.0) for w in base_cats) / len(base_cats) if len(base_cats) >= 2 else None
        movers.append({"category": c, "this_week": round(v, 2), "last_week": round(prev_cat.get(c, 0.0), 2),
                       "usual": round(usual, 2) if usual is not None else None})
    movers.sort(key=lambda m: -m["this_week"])
    for m in movers:
        m["delta"] = round(m["this_week"] - m["usual"], 2) if m["usual"] is not None else None

    seen_before: dict[str, str] = {}
    for t in sorted(analysis.spending(txns), key=lambda t: t["date"]):
        seen_before.setdefault(t["merchant_key"], t["date"])
    week_rows = [t for t in analysis.spending(txns) if start <= analysis.d(t) <= today and t["amount"] < 0]
    biggest = sorted(week_rows, key=lambda t: t["amount"])[:5]
    new_merchants = sorted({t["merchant_key"]: round(-t["amount"], 2) for t in week_rows
                            if seen_before[t["merchant_key"]] >= start.isoformat() and -t["amount"] >= 20}.items(), key=lambda kv: -kv[1])[:5]

    mtd = _net(txns, today.replace(day=1), today)
    last_month_end = today.replace(day=1) - timedelta(days=1)
    lm_same = _net(txns, last_month_end.replace(day=1), last_month_end.replace(day=min(today.day, last_month_end.day)))
    in_trip = any(not (b < start or a > today) for a, b in facts.trip_windows(txns))
    latest = max((t["date"] for t in txns), default=None)
    week_flags = [a for a in anomalies if a["type"] != "category_spike" and a["date"] >= start.isoformat() and a["date"][:7] not in bad][:6]
    av = action_view or {"actions": []}
    typical_weekly = round(fx["run_rate"]["typical_monthly_spend"] * 12 / 52, 2) if fx.get("run_rate") else None
    return {
        "today": today.isoformat(), "week_start": start.isoformat(),
        "this_week": round(_net(txns, start, today), 2), "last_week": round(_net(txns, prev_start, prev_end), 2),
        "four_week_avg": round(base_avg, 2) if base_avg is not None else None, "typical_weekly": typical_weekly,
        "month_to_date": round(mtd, 2), "last_month_same_point": round(lm_same, 2),
        "movers": movers[:8], "biggest": [{"date": t["date"], "merchant": t["merchant_key"], "category": t["category"], "amount": round(-t["amount"], 2)} for t in biggest],
        "new_merchants": [{"merchant": m, "amount": a} for m, a in new_merchants],
        "flags": [{"severity": a["severity"], "message": a["message"]} for a in week_flags],
        "trip_week": in_trip,
        "deliberate_habits": [h["merchant"] for h in habits or []],
        "month_pace": pace.sentence(pace_info) if pace_info else None,
        "actions": {"open": sum(1 for a in av["actions"] if a["status"] == "open"), "potential_monthly": av.get("potential_monthly", 0),
                    "achieved_monthly": av.get("achieved_monthly", 0)},
        "data_health": {"latest_transaction": latest, "stale": bool(latest and (today - date.fromisoformat(latest)).days > 3),
                        "integrity_warnings": len(integrity), "baseline_weeks": len(base_weeks)},
    }


SYSTEM = (
    "You write the opening of a weekly personal spending email. You get FACTS computed by code. Never compute or invent "
    "numbers; copy dollar figures exactly. Be warm, brief and specific. If trip_week is true, say comparisons are skewed by "
    "travel. deliberate_habits are intentional: never suggest cutting them. Mention month_pace in a bullet when present. If data_health.stale or integrity_warnings > 0, add one short caution. Return JSON: "
    "headline (one sentence, <= 25 words), bullets (2-4 short strings on what moved and why it matters), "
    "nudge (one concrete suggestion for the coming week, written without the words 'next week' at the start, or empty string)."
)


def narrative(d: dict) -> dict:
    if llm.available():
        try:
            out = llm.chat_json(SYSTEM, "FACTS:\n" + json.dumps(d, ensure_ascii=False))
            return {"headline": str(out.get("headline", "")), "bullets": [str(b) for b in out.get("bullets", [])][:4],
                    "nudge": str(out.get("nudge", ""))}
        except llm.LLMUnavailable as e:
            print(f"[digest] LLM unavailable: {e}")
    delta = d["this_week"] - d["last_week"]
    return {"headline": f"You spent ${d['this_week']:,.0f} this week, {'up' if delta >= 0 else 'down'} ${abs(delta):,.0f} from last week.",
            "bullets": [], "nudge": ""}


def _usd(x: float | None) -> str:
    return "n/a" if x is None else f"${x:,.0f}"


def _signed(x: float | None) -> str:
    return "" if x is None else f"{'+' if x >= 0 else '-'}${abs(x):,.0f}"


def subject(d: dict) -> str:
    delta = d["this_week"] - d["last_week"]
    return f"Weekly spending digest ({d['today']}): {_usd(d['this_week'])} this week ({_signed(delta)} vs last week)"


def render_text(d: dict, n: dict, link: str | None) -> str:
    L = [n["headline"], ""]
    L += [f"- {b}" for b in n["bullets"]]
    if d.get("month_pace"):
        L += ["", "Month so far: " + d["month_pace"]]
    L += ["", f"This week {_usd(d['this_week'])} | last week {_usd(d['last_week'])} | 4-week avg {_usd(d['four_week_avg'])}",
          f"Month to date {_usd(d['month_to_date'])} vs {_usd(d['last_month_same_point'])} at this point last month", "", "Where it went:"]
    for m in d["movers"][:6]:
        L.append(f"  {m['category']}: {_usd(m['this_week'])}" + (f" (usual {_usd(m['usual'])}, {_signed(m['delta'])})" if m["usual"] is not None else ""))
    if d["biggest"]:
        L += ["", "Biggest purchases:"] + [f"  {b['date']} {b['merchant'].title()}: {_usd(b['amount'])}" for b in d["biggest"]]
    if d["new_merchants"]:
        L += ["", "New this week: " + ", ".join(f"{m['merchant'].title()} ({_usd(m['amount'])})" for m in d["new_merchants"])]
    if d["flags"]:
        L += ["", "Flags:"] + [f"  - {f['message']}" for f in d["flags"]]
    if n["nudge"]:
        L += ["", "Next week: " + n["nudge"]]
    a = d["actions"]
    L += ["", f"Action list: {a['open']} open, {_usd(a['potential_monthly'])}/month potential, {_usd(a['achieved_monthly'])}/month achieved."]
    if link:
        L += ["", f"Dashboard: {link}"]
    return "\n".join(L)


def render_html(d: dict, n: dict, link: str | None) -> str:
    e = html.escape
    delta = d["this_week"] - d["last_week"]
    color = "#e5484d" if delta > 0 else "#1aa575"

    def stat(label: str, value: str, sub: str = "") -> str:
        return (f'<td style="padding:12px;background:#f4f6fa;border-radius:10px;text-align:center"><div style="font-size:12px;color:#6b7488;text-transform:uppercase">{label}</div>'
                f'<div style="font-size:22px;font-weight:650">{value}</div><div style="font-size:12px;color:#6b7488">{sub}</div></td>')

    rows = "".join(
        f'<tr><td style="padding:6px 0">{e(m["category"])}</td><td style="text-align:right">{_usd(m["this_week"])}</td>'
        f'<td style="text-align:right;color:#6b7488">{"usual " + _usd(m["usual"]) if m["usual"] is not None else ""}</td>'
        f'<td style="text-align:right;color:{"#e5484d" if (m["delta"] or 0) > 25 else "#1aa575" if (m["delta"] or 0) < -25 else "#6b7488"}">{_signed(m["delta"])}</td></tr>'
        for m in d["movers"][:6])
    big = "".join(f'<tr><td style="padding:4px 0;color:#6b7488">{b["date"][5:]}</td><td>{e(b["merchant"].title())}</td><td style="text-align:right">{_usd(b["amount"])}</td></tr>' for b in d["biggest"])
    bullets = "".join(f"<li>{e(b)}</li>" for b in n["bullets"])
    flags = "".join(f"<li>{e(f['message'])}</li>" for f in d["flags"])
    new = ", ".join(f"{e(m['merchant'].title())} ({_usd(m['amount'])})" for m in d["new_merchants"])
    a = d["actions"]
    return f"""<!doctype html><html><body style="margin:0;background:#fff;color:#1c2333;font:15px/1.5 -apple-system,Segoe UI,Roboto,sans-serif">
<div style="max-width:620px;margin:0 auto;padding:24px">
<h2 style="margin:0 0 6px;font-size:20px">{e(n["headline"])}</h2>
<ul style="margin:8px 0 18px;padding-left:20px">{bullets}</ul>
<table width="100%" cellspacing="6" style="border-collapse:separate"><tr>
{stat("This week", _usd(d["this_week"]), f'<span style="color:{color}">{_signed(delta)} vs last week</span>')}
{stat("4-week avg", _usd(d["four_week_avg"]), "typical week " + _usd(d["typical_weekly"]))}
{stat("Month to date", _usd(d["month_to_date"]), "last month " + _usd(d["last_month_same_point"]))}
</tr></table>
{f'<p style="margin:14px 0 0;padding:10px 12px;background:#f4f6fa;border-radius:10px;font-size:14px"><b>Month so far:</b> {e(d["month_pace"])}</p>' if d.get("month_pace") else ""}
<h3 style="margin:22px 0 6px;font-size:15px">Where it went</h3>
<table width="100%" style="border-collapse:collapse;font-size:14px">{rows}</table>
{f'<h3 style="margin:22px 0 6px;font-size:15px">Biggest purchases</h3><table width="100%" style="font-size:14px">{big}</table>' if big else ""}
{f'<p style="margin:18px 0 0"><b>New merchants:</b> {new}</p>' if new else ""}
{f'<h3 style="margin:22px 0 6px;font-size:15px">Flags</h3><ul style="margin:0;padding-left:20px">{flags}</ul>' if flags else ""}
{f'<p style="margin:18px 0 0;padding:12px;background:#eef1ff;border-radius:10px"><b>Next week:</b> {e(n["nudge"])}</p>' if n["nudge"] else ""}
<p style="margin:18px 0 0;color:#6b7488;font-size:13px">Action list: {a["open"]} open, {_usd(a["potential_monthly"])}/month potential, {_usd(a["achieved_monthly"])}/month achieved.</p>
{f'<p style="margin:10px 0 0;font-size:13px"><a href="{e(link)}">Open the full dashboard</a> (download the dashboard artifact)</p>' if link else ""}
</div></body></html>"""


def send_email(subj: str, text: str, body_html: str) -> bool:
    user, pw = os.environ.get("GMAIL_USER", "").strip(), os.environ.get("GMAIL_APP_PASSWORD", "")
    if user and "@" not in user:
        user += "@gmail.com"  # a bare username fails SMTP login
    pw = "".join(pw.split())  # Google shows app passwords in groups of four; pasted copies may carry (non-breaking) spaces
    if not (user and pw):
        return False
    msg = EmailMessage()
    msg["Subject"], msg["From"], msg["To"] = subj, user, os.environ.get("DIGEST_TO", "").strip() or user  # default: mail yourself
    msg.set_content(text)
    msg.add_alternative(body_html, subtype="html")
    print(f"[digest] sending as a {user.split('@')[-1]} address, app password length {len(pw)} (Google app passwords have 16)")
    last: Exception | None = None
    for port, starttls in ((465, False), (587, True)):
        try:
            with (smtplib.SMTP("smtp.gmail.com", port, timeout=60) if starttls else smtplib.SMTP_SSL("smtp.gmail.com", port, timeout=60)) as s:
                if starttls:
                    s.starttls()
                s.login(user, pw)
                s.send_message(msg)
            return True
        except (smtplib.SMTPException, OSError) as e:
            last = e
            print(f"[digest] SMTP port {port} failed: {type(e).__name__}: {str(e)[:120]}")
    raise RuntimeError(f"could not send email: {last}")


def post_issue(subj: str, text: str) -> None:
    """Fallback without email credentials: GitHub emails the repo owner about a new issue in the private repo."""
    with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False) as f:
        f.write(text)
    subprocess.run(["gh", "issue", "create", "--title", subj, "--body-file", f.name], check=True)


def load_context(ddir: Path, today: date):
    txns = store.load(ddir / "transactions.json", [])
    accounts = store.load(ddir / "accounts.json", [])
    subs = analysis.subscriptions(txns, today)
    gaps = analysis.data_gaps(txns, store.load(ddir / "known_gaps.json", []))
    integrity = analysis.integrity(txns, accounts, store.load(ddir / "statement_balances.json", []), today, store.load(ddir / "balances.json", []))
    fx = facts.compute(txns, subs, gaps, integrity, today)
    anomalies = analysis.detect(txns, today, subs, set(fx["unreliable_months"]))
    from . import actions as actions_mod

    av = actions_mod.summarize(store.load(ddir / "actions.json", []), txns, today, set(fx["unreliable_months"]))
    return txns, accounts, anomalies, fx, av, integrity


def main() -> int:
    p = argparse.ArgumentParser(prog="tracker.digest")
    p.add_argument("--send", action="store_true", help="send if inside the Friday-evening window")
    p.add_argument("--force", action="store_true", help="send now, ignoring the window and the already-sent check")
    p.add_argument("--dry-run", action="store_true", help="write out/digest.html and print the text, send nothing")
    p.add_argument("--today", help="pretend today is YYYY-MM-DD (reproducible previews)")
    args = p.parse_args()
    ddir = data_dir()
    state_path = ddir / "digest_state.json"
    now = datetime.now(TZ)
    if args.send and not args.force and not should_send(now, store.load(state_path, {}).get("last_sent")):
        print("[digest] outside the Friday 7pm-Saturday noon window or already sent; skipping")
        return 0
    today = date.fromisoformat(args.today) if args.today else send_day(now) or now.date()  # a Saturday-morning send still covers the week ending Friday
    ctx = load_context(ddir, today)
    d = compute(*ctx, today, store.load(ddir / "habits.json", []), pace.compute(ctx[0], ctx[3], today))
    n = narrative(d)
    link = None
    if os.environ.get("GITHUB_REPOSITORY") and os.environ.get("GITHUB_RUN_ID"):
        link = f"{os.environ.get('GITHUB_SERVER_URL', 'https://github.com')}/{os.environ['GITHUB_REPOSITORY']}/actions/runs/{os.environ['GITHUB_RUN_ID']}"
    text, body = render_text(d, n, link), render_html(d, n, link)
    if args.dry_run or not (args.send or args.force):
        out = out_dir()
        out.mkdir(parents=True, exist_ok=True)
        (out / "digest.html").write_text(body)
        print(subject(d) + "\n\n" + text)
        return 0
    if send_email(subject(d), text, body):
        print("[digest] emailed")
    else:
        post_issue(subject(d), text)
        print("[digest] no GMAIL_USER/GMAIL_APP_PASSWORD set; posted as a GitHub issue instead")
    if not args.force:  # a manual test send must not suppress the scheduled one
        store.save(state_path, {"last_sent": today.isoformat()})
    return 0


if __name__ == "__main__":
    sys.exit(main())
