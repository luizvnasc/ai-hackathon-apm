"""Burndown and burnup of one GitLab milestone or Plane cycle, day by day, with a text chart for the chat.

Stdlib only (Python 3.8+). Read-only: nothing is written to GitLab or Plane. The sprint_burndown and
sprint_burnup tools share this module: each passes its own --chart.

    burn projects --target gitlab|plane
    burn periods  --target ... --project P
    burn report   --target ... --project P [--chart down|up] [--period NAME] [--unit auto|points|count]
                               [--grace-days 0] [--timezone TZ] [--today YYYY-MM-DD] [--format md|json]

Definitions (each day is read at its end, in the project's days):
  * Scope: the issues in the period that day, not cancelled, sized as they were that day.
  * Done: the part of the scope that is closed that day (cancelled work is out of the scope, never done).
  * Remaining = scope - done. A change of scope shows as a step.
  * Initial scope: the scope at the end of the start day (plus --grace-days), as in scope-stability.
  * Ideal (burndown): from the initial scope on that day down to 0 on the last day, falling only on working days
    (Monday to Friday).
  * Without --period: the period running today. A finished period is shown whole; the current one up to today.
"""
import argparse
import datetime as dt
import json
import os
import re
import sys

from .config import load_dotenv, require_config
from .dates import end_of_day
from .days import timezone_arg
from .gitlab import with_full_path
from .net import ApiError
from .report import md_table
from .settings import apply as apply_settings
from .stability import UTC, GitLab, Plane, known_sizes, mark_status, render_periods

CHARTS = ("down", "up")
TITLES = {"down": "Burndown", "up": "Burnup"}
WORKING_DAYS = range(0, 5)  # Monday to Friday
CHART_WIDTH = 40  # characters of the longest bar
BEHIND_TOLERANCE = 0.05  # of the initial scope: closer than this to the ideal is on track


# ------------------------------------------------------------------ one issue on one day
def state_at(it, moment):
    """(in the period id or None, size or None, done) of an issue at a moment. None as period: not there yet,
    cancelled, or outside every period."""
    born = it["created"] or min((when for when, _ in it["moves"]), default=None)
    if born and born > moment:
        return None, None, False
    if it["cancelled"] and it["cancelled"] <= moment:
        return None, None, False
    return period_at(it, moment), size_at(it, moment), bool(it["closed"] and it["closed"] <= moment)


def period_at(it, moment):
    where = it["initial"]
    for when, destination in it["moves"]:
        if when <= moment:
            where = destination
    return where


def size_at(it, moment):
    """The estimate in force at the moment. Before the first estimate, the first one known sizes the issue."""
    sizes = known_sizes(it)
    size = sizes[0] if sizes else None
    for when, value in it["estimates"]:
        if when <= moment and value is not None:
            size = value
    return size


# ------------------------------------------------------------------ the period, day by day
def days_between(first, last):
    return [first + dt.timedelta(days=n) for n in range((last - first).days + 1)]


def day_totals(issues, period_id, moment, points):
    """(scope, done, issues in scope) at a moment."""
    scope = done = 0.0
    inside = []
    for it in issues:
        where, size, closed = state_at(it, moment)
        if where != period_id:
            continue
        weight = (size or 0.0) if points else 1.0
        scope += weight
        done += weight if closed else 0.0
        inside.append(it)
    return scope, done, inside


def working_days_after(first, last):
    """Working days in (first, last]."""
    return sum(1 for day in days_between(first + dt.timedelta(days=1), last) if day.weekday() in WORKING_DAYS)


def ideal_line(initial, cutoff, end, days):
    """The ideal remaining work of each day: the initial scope until the cutoff, then down to 0 on the last day."""
    total = working_days_after(cutoff, end)
    values = []
    for day in days:
        if day <= cutoff:
            values.append(initial)
        elif total == 0:
            values.append(0.0)
        else:
            values.append(initial * (1 - working_days_after(cutoff, day) / total))
    return values


def series(p, issues, grace, today, tz, points):
    """Every day of the period: date, scope, done and remaining (None after today) and the ideal."""
    start, end = dt.date.fromisoformat(p["start"]), dt.date.fromisoformat(p["end"])
    cutoff = min(start + dt.timedelta(days=grace), end)
    days = days_between(start, end)
    initial = day_totals(issues, p["id"], end_of_day(cutoff, tz), points)[0]
    ideal = ideal_line(initial, cutoff, end, days)
    rows = []
    for day, target in zip(days, ideal):
        row = {"date": day.isoformat(), "scope": None, "done": None, "remaining": None, "ideal": target}
        if day <= today:
            scope, done, _ = day_totals(issues, p["id"], end_of_day(day, tz), points)
            row.update(scope=scope, done=done, remaining=scope - done)
        rows.append(row)
    return {"initial": initial, "cutoff": cutoff.isoformat(), "days": rows}


def involved_issues(p, issues, today, tz):
    """The issues that were in the period on any day up to today."""
    start, end = dt.date.fromisoformat(p["start"]), dt.date.fromisoformat(p["end"])
    seen = {}
    for day in days_between(start, min(end, today)):
        for it in day_totals(issues, p["id"], end_of_day(day, tz), False)[2]:
            seen[id(it)] = it
    return list(seen.values())


# ------------------------------------------------------------------ summary
def summarize(burn, status):
    """The latest day with data: scope, done, remaining, ideal, and how far from the ideal."""
    shown = [d for d in burn["days"] if d["remaining"] is not None]
    if not shown:
        return None
    last = shown[-1]
    gap = last["remaining"] - last["ideal"]
    tolerance = BEHIND_TOLERANCE * burn["initial"]
    pace = "on track" if abs(gap) <= tolerance else "behind" if gap > 0 else "ahead"
    return {"date": last["date"], "scope": last["scope"], "done": last["done"], "remaining": last["remaining"],
            "ideal": last["ideal"], "gap": gap, "pace": pace,
            "done_share": last["done"] / last["scope"] if last["scope"] else None,
            "scope_change": last["scope"] - burn["initial"], "finished": status == "finished"}


# ------------------------------------------------------------------ choosing the period
def choose(periods, wanted):
    """The period to chart: the one named, else the one running today. Stops with a question when there is none."""
    if wanted:
        name = wanted.strip().lower()
        found = [p for p in periods if p["name"].strip().lower() == name]
        if not found:
            names = ", ".join(p["name"] for p in periods) or "none with dates"
            sys.exit(f"not found (or without start and end dates): {wanted}. Available: {names}")
        return found[0]
    current = [p for p in periods if p["status"] == "current"]
    if current:
        return current[-1]
    names = ", ".join(f"{p['name']} ({p['status']})" for p in periods) or "none with dates"
    sys.exit(f"No milestone or cycle is running today. ASK THE USER: which one? Available: {names}. "
             "Then call again with period set to its name.")


def choose_unit(unit, involved):
    unpointed = [it for it in involved if not known_sizes(it)]
    if unit == "count" or (unit == "auto" and (unpointed or not involved)):
        return "issues", unpointed
    return "points", unpointed


# ------------------------------------------------------------------ analysis (no API calls)
def analyze(name, kind, p, issues, a, today, tz):
    involved = involved_issues(p, issues, today, tz)
    unit, unpointed = choose_unit(a.unit, involved)
    burn = series(p, issues, a.grace_days, today, tz, unit == "points")
    res = {"project": name, "kind": kind, "chart": a.chart, "unit": unit, "grace_days": a.grace_days,
           "today": today.isoformat(), "timezone": str(tz),
           "period": {k: p[k] for k in ("id", "name", "start", "end", "status")},
           "initial": burn["initial"], "cutoff": burn["cutoff"], "days": burn["days"],
           "summary": summarize(burn, p["status"])}
    res["notes"] = notes(res, kind, involved, unpointed, a.unit)
    return res


def notes(res, kind, involved, unpointed, unit_asked):
    out = []
    if res["period"]["status"] == "upcoming":
        out.append(f"{res['period']['name']} has not started: there is nothing to chart yet.")
    if res["period"]["status"] == "current":
        out.append(f"The {kind} is still running: the chart ends today ({res['today']}); the table has the ideal "
                   "of the days left.")
    if unpointed and unit_asked == "auto":
        where = "an Estimate" if kind == "cycle" else "a `points::N` label"
        out.append(f"{len(unpointed)} issue(s) have no points ({where}), so every issue counts as 1.")
    elif unpointed and res["unit"] == "points":
        out.append(f"{len(unpointed)} issue(s) have no points and count as 0.")
    if not res["initial"] and res["summary"]:
        out.append("The initial scope is empty, so the ideal line stays at 0.")
    out += history_notes(kind, involved)
    return out


def history_notes(kind, involved):
    out = []
    missing = sum(1 for it in involved if it["missing_history"])
    if missing:
        out.append(f"{missing} of {len(involved)} issue(s) have no {kind} history: they count as in their current "
                   f"{kind} since they were created, so the scope line is approximate.")
    odd = sum(1 for it in involved if it["inconsistent"])
    if odd:
        out.append(f"{odd} issue(s) have a history that does not end in their current {kind}: some changes were not "
                   "recorded, so the result is approximate.")
    if any(it["approx_cancel"] for it in involved):
        out.append("Some cancellations have no state history and are dated by the issue's last update.")
    if involved:
        out.append("An issue counts as done from its last close: one reopened and closed again is not done in "
                   "between, and deleted or archived issues are not seen.")
    return out


# ------------------------------------------------------------------ output
def f1(x):
    return "—" if x is None else f"{x:.0f}" if abs(x - round(x)) < 0.05 else f"{x:.1f}"


def cell(text):
    return re.sub(r"[\r\n]+", " ", str(text)).replace("|", "\\|")


def cells(value, top):
    """How many chart cells a value takes, on a scale where `top` fills the whole width."""
    return round(CHART_WIDTH * value / top) if top else 0


def burndown_bar(day, top):
    """Remaining work as █, with │ where the ideal is (┃ when it falls inside the bar)."""
    filled = cells(day["remaining"], top)
    bar = ["█" if n < filled else " " for n in range(CHART_WIDTH)]
    mark = min(cells(day["ideal"], top), CHART_WIDTH - 1)
    bar[mark] = "┃" if mark < filled else "│"
    return "".join(bar), f"{f1(day['remaining'])} (ideal {f1(day['ideal'])})"


def burnup_bar(day, top):
    """Done work as █, the rest of the scope as ░."""
    done, scope = cells(day["done"], top), cells(day["scope"], top)
    bar = "█" * done + "░" * max(scope - done, 0)
    return bar.ljust(CHART_WIDTH), f"{f1(day['done'])} of {f1(day['scope'])}"


def text_chart(res):
    """One bar per day up to the last day with data, in a text block the agent shows as it is."""
    shown = [d for d in res["days"] if d["remaining"] is not None]
    if not shown:
        return []
    top = max([d["scope"] for d in shown] + [d["ideal"] for d in shown] + [1.0])
    draw = burndown_bar if res["chart"] == "down" else burnup_bar
    lines = []
    for day in shown:
        bar, value = draw(day, top)
        weekend = "·" if dt.date.fromisoformat(day["date"]).weekday() not in WORKING_DAYS else " "
        lines.append(f"{day['date'][5:]}{weekend}|{bar}| {value}")
    return ["```text"] + lines + ["```"]


def legend(chart):
    if chart == "down":
        return "█ remaining work at the end of each day · │ the ideal (┃ inside the bar) · dates with · are weekend days."
    return "█ done work at the end of each day · ░ the rest of the scope · dates with · are weekend days."


def table(res):
    if res["chart"] == "down":
        head = ["Day", "Date", "Remaining", "Ideal", "Scope", "Done"]
        rows = [[n, d["date"], f1(d["remaining"]), f1(d["ideal"]), f1(d["scope"]), f1(d["done"])]
                for n, d in enumerate(res["days"], 1)]
    else:
        head = ["Day", "Date", "Done", "Scope", "Remaining"]
        rows = [[n, d["date"], f1(d["done"]), f1(d["scope"]), f1(d["remaining"])]
                for n, d in enumerate(res["days"], 1)]
    return md_table(head, rows)


def headline(res):
    s, unit = res["summary"], res["unit"]
    when = "at the end" if s["finished"] else f"on {s['date']}"
    done = "—" if s["done_share"] is None else f"{100 * s['done_share']:.0f}%"
    parts = [f"Done {when}: **{f1(s['done'])} of {f1(s['scope'])} {unit}** ({done})",
             f"remaining: **{f1(s['remaining'])}**",
             f"scope change since the start: {'+' if s['scope_change'] >= 0 else ''}{f1(s['scope_change'])}"]
    if res["chart"] == "down":
        parts.append(f"ideal: {f1(s['ideal'])}, so **{s['pace']}**"
                     + ("" if s["pace"] == "on track" else f" by {f1(abs(s['gap']))}"))
    return " · ".join(parts)


def render(res):
    p, kind = res["period"], res["kind"]
    out = [f"# {TITLES[res['chart']]} — {cell(p['name'])} ({cell(res['project'])})", "",
           f"{kind.capitalize()} {p['start']} → {p['end']} ({p['status']}) · unit: **{res['unit']}** · initial scope "
           f"{f1(res['initial'])} at the end of {res['cutoff']} · days in {res['timezone']} · today {res['today']}", ""]
    if res["summary"]:
        out += [headline(res), ""] + text_chart(res) + ["", legend(res["chart"]), "", table(res)]
    return "\n".join(out + [""] + [f"- {n}" for n in res["notes"]])


# ------------------------------------------------------------------ main
def at_least(low):
    def check(value):
        if not value.isdigit() or int(value) < low:
            raise argparse.ArgumentTypeError(f"must be a whole number >= {low}")
        return int(value)
    return check


def date_arg(value):
    try:
        return dt.date.fromisoformat(value)
    except ValueError:
        raise argparse.ArgumentTypeError("use YYYY-MM-DD") from None


def parse_arguments(argv):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["projects", "periods", "report"])
    ap.add_argument("--chart", choices=CHARTS, default="down", help="burndown (down) or burnup (up)")
    ap.add_argument("--target", required=True, choices=["gitlab", "plane"])
    ap.add_argument("--project")
    ap.add_argument("--period", help="the milestone/cycle to chart (default: the one running today)")
    ap.add_argument("--unit", choices=["auto", "points", "count"], help="default: metrics.yml, then auto")
    ap.add_argument("--grace-days", type=at_least(0),
                    help="days after the start day that are still planning (default: metrics.yml, then 0)")
    ap.add_argument("--timezone", type=timezone_arg, help="IANA name or +HH:MM: where a day begins and ends")
    ap.add_argument("--today", type=date_arg)
    ap.add_argument("--format", choices=["md", "json"], default="md")
    ap.add_argument("--gitlab-url", default=os.environ.get("GITLAB_URL"))
    ap.add_argument("--plane-url", default=os.environ.get("PLANE_URL"))
    ap.add_argument("--workspace", help="Plane workspace slug (default: metrics.yml, then PLANE_WORKSPACE)")
    ap.add_argument("--rate", type=at_least(3), default=60)
    return ap.parse_args(argv)


def open_source(a):
    if a.target == "gitlab":
        return with_full_path(GitLab(a.gitlab_url, os.environ["GITLAB_TOKEN"], (a.project or "").strip("/") or None))
    return Plane(a.plane_url, a.workspace, os.environ["PLANE_API_KEY"], a.project, a.rate)


def list_projects(src, a):
    rows = src.my_projects()
    if a.format == "json":
        return print(json.dumps(rows, indent=2))
    print("\n".join([f"# Your {'GitLab' if a.target == 'gitlab' else 'Plane'} projects", "",
                     md_table(["#", "Project", "Name"],
                              [[n, f"[{r['path']}]({r['url']})", cell(r["name"])] for n, r in enumerate(rows, 1)])]))


def main(argv=None):
    load_dotenv()
    a = parse_arguments(argv)
    apply_settings(a, reads=("cancelled", "points"), unit="auto", grace_days=0)
    require_config(gitlab=a.target == "gitlab", plane=a.target == "plane", gitlab_url=a.gitlab_url,
                   plane_url=a.plane_url, workspace=a.workspace)
    if a.command != "projects" and not a.project:
        sys.exit(f"{a.command} needs --project (run `projects` to list yours)")
    try:
        src = open_source(a)
        src.set_days(a.timezone, a.today)
        if a.command == "projects":
            return list_projects(src, a)
        today = src.today()
        periods = mark_status(src.periods(), today)
        if a.command == "periods":
            src.warn_about_days()
            res = {"project": src.name, "kind": src.kind, "periods": periods}
            return print(json.dumps(res, indent=2) if a.format == "json" else render_periods(res))
        p = choose(periods, a.period)
        since = dt.datetime.combine(dt.date.fromisoformat(p["start"]) - dt.timedelta(days=1), dt.time(), tzinfo=UTC)
        issues = src.issues(since) if p["status"] != "upcoming" else []
    except ApiError as e:
        sys.exit(f"API error: {e}")
    res = analyze(src.name, src.kind, p, issues, a, today, src.tz)
    if src.tz_note:
        res["notes"].append(src.tz_note)
    print(json.dumps(res, indent=2, default=str) if a.format == "json" else render(res))
