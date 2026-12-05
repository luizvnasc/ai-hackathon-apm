"""What labels say: `scope::value`, points, and the words for cancelled, blocked, stale, started and to fix.

The words have defaults, and a team can replace them in metrics.yml (see settings.py). The sets below are the
ones in use: every tool imports them once, so use_label_rules() changes them in place, at the start of every call.
"""
import re

DEFAULT_WORDS = {
    "blocked": ("blocked", "on-hold", "on hold", "onhold", "impeded", "bloqueado", "bloqueada"),
    "stale": ("stale",),
    "cancelled": ("canceled", "cancelled", "wontfix", "won't-fix", "duplicate"),
    "started": ("in-progress", "in progress", "doing", "wip", "review", "in review", "in-review", "code review",
                "testing", "qa", "em andamento", "em revisão", "em revisao"),
    "to_fix": ("to fix",),
}
DEFAULT_POINT_SCOPES = ("points", "sp", "estimate")  # in order of preference

BLOCKED_VALUES = set(DEFAULT_WORDS["blocked"])
STALE_VALUES = set(DEFAULT_WORDS["stale"])
CANCELLED = set(DEFAULT_WORDS["cancelled"])
STARTED_VALUES = set(DEFAULT_WORDS["started"])
POINT_SCOPES = list(DEFAULT_POINT_SCOPES)
WORDS_IN_USE = {"blocked": BLOCKED_VALUES, "stale": STALE_VALUES, "cancelled": CANCELLED, "started": STARTED_VALUES}


def use_label_rules(words, point_scopes):
    """Use the team's words (a dict like DEFAULT_WORDS) and point scopes; a missing one goes back to its default.
    A word may be a whole label (`workflow::Blocked`): only its value counts, as for every label."""
    for name, in_use in WORDS_IN_USE.items():
        chosen = words.get(name) or DEFAULT_WORDS[name]
        in_use.clear()
        in_use.update(label_value(word) for word in chosen)
    chosen_scopes = point_scopes or DEFAULT_POINT_SCOPES
    POINT_SCOPES[:] = [scope.strip().rstrip(":").strip().lower() for scope in chosen_scopes]


def label_value(label):
    """`workflow::Doing` -> `doing`. A label without scope is its own value."""
    return (label or "").rsplit("::", 1)[-1].strip().lower()


def scoped(labels, scope):
    """The values of the labels of one scope. The last :: is the separator."""
    values = []
    for label in labels:
        if "::" not in label:
            continue
        label_scope = label.rsplit("::", 1)[0]
        if label_scope.strip().lower() == scope:
            values.append(label_value(label))
    return values


def number(value):
    """The value as a float, or None when it is not a plain number (XL, 2h, -1)."""
    if value is None:
        return None
    text = str(value).strip()
    return float(text) if re.fullmatch(r"\d+(\.\d+)?", text) else None


def label_points(labels):
    """The first numeric value of points::, sp:: or estimate::."""
    for scope in POINT_SCOPES:
        for value in scoped(labels, scope):
            points = number(value)
            if points is not None:
                return points
    return None


def has_cancelled_label(labels):
    values = scoped(labels, "workflow") + scoped(labels, "status")
    return bool(set(values) & CANCELLED)
