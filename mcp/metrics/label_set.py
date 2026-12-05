"""The standard label set of populate-project (labels.default.json) and how its workflow labels become Plane states.

It is also where setup-metrics takes the rules it proposes by default, so the labels a team gets from
populate-project are the labels the metric tools read."""
import json
import pathlib
import re

DEFAULT_LABELS_FILE = (pathlib.Path(__file__).resolve().parents[2] / ".apm" / "skills" / "populate-project"
                       / "labels.default.json")
WORKFLOW_SCOPES = {"workflow", "status", "state", "stage"}
# normalized workflow value -> (Plane state name, Plane state group).
STATE_SYNONYMS = {
    "backlog": ("Backlog", "backlog"), "icebox": ("Backlog", "backlog"), "triage": ("Backlog", "backlog"),
    "todo": ("Todo", "unstarted"), "to-do": ("Todo", "unstarted"), "ready": ("Todo", "unstarted"),
    "open": ("Todo", "unstarted"), "selected": ("Todo", "unstarted"),
    "in-progress": ("In Progress", "started"), "doing": ("In Progress", "started"),
    "wip": ("In Progress", "started"), "started": ("In Progress", "started"), "development": ("In Progress", "started"),
    "review": ("In Review", "started"), "in-review": ("In Review", "started"), "code-review": ("In Review", "started"),
    "qa": ("In Review", "started"), "testing": ("In Review", "started"),
    "blocked": ("Blocked", "started"), "on-hold": ("Blocked", "started"),
    "to-fix": ("To Fix", "started"), "rework": ("To Fix", "started"),
    "done": ("Done", "completed"), "closed": ("Done", "completed"), "resolved": ("Done", "completed"),
    "canceled": ("Cancelled", "cancelled"), "cancelled": ("Cancelled", "cancelled"),
    "wontfix": ("Cancelled", "cancelled"), "won't-fix": ("Cancelled", "cancelled"), "duplicate": ("Cancelled", "cancelled"),
}


def slug(value):
    return re.sub(r"[\s_]+", "-", str(value).strip().lower())


def split_scope(name):
    if "::" in name:
        scope, value = name.rsplit("::", 1)
        return scope.strip(), value.strip()
    return None, name.strip()


def is_workflow_name(name):
    scope, _ = split_scope(name)
    return (scope or "").lower() in WORKFLOW_SCOPES


def plane_state_for(value):
    """(state name, state group) that a workflow value becomes in Plane."""
    known = STATE_SYNONYMS.get(slug(value))
    if known:
        return known
    return value.replace("-", " ").strip().title(), "started"


def default_label_names(path=DEFAULT_LABELS_FILE):
    """The names in populate-project's default label set."""
    with open(path, encoding="utf-8") as handle:
        data = json.load(handle)
    rows = data.get("labels") if isinstance(data, dict) else data
    return [row if isinstance(row, str) else row["name"] for row in rows]


def plane_name(label_name):
    """What populate-project makes of a label in Plane: a state for a workflow label, else the label's value."""
    _, value = split_scope(label_name)
    if is_workflow_name(label_name):
        return plane_state_for(value)[0]
    return value
