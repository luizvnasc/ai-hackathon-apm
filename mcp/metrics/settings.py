"""The team's own rules: metrics.yml in the project folder, written by the setup-metrics skill.

    defaults:                      # every project
      workspace: my-workspace      # Plane
      project:                     # used when a call names no project (defaults only)
        gitlab: group/inv
        plane: INV
      labels:                      # any of blocked, stale, cancelled, started, to_fix
        blocked: [blocked, "workflow::waiting client"]
      points: [points, sp]         # GitLab label scopes that hold story points
      stale_days: 14
      last: 6
      grace_days: 0
      unit: auto
    projects:
      gitlab:group/inv:            # the same keys as defaults, except project
        stale_days: 7
      plane:INV:
        workspace: other

A key in a project's section replaces the same key of defaults, and a key in defaults replaces the code's default:
lists are never added together. What a call passes explicitly wins over both. The file never holds URLs or tokens,
and unknown keys are refused, so a metrics.yml that came with a cloned repository can only change metric rules.
"""
import os
import re
import sys

from . import labels as label_rules
from .simple_yaml import YamlError, parse

FILE_NAME = "metrics.yml"
TARGETS = ("gitlab", "plane")
LABEL_KEYS = tuple(label_rules.DEFAULT_WORDS)
UNITS = ("auto", "points", "count")
NUMBER_LIMITS = {"stale_days": (0, 3650), "last": (1, 100), "grace_days": (0, 60)}
WHOLE_NUMBERS = {"last", "grace_days"}
SECTION_KEYS = {"workspace", "labels", "points", "stale_days", "last", "grace_days", "unit"}
DEFAULTS_KEYS = SECTION_KEYS | {"project"}
MAX_WORDS = 50
MAX_TEXT = 200
WORKSPACE_SLUG = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")
CONTROL_CHARACTERS = re.compile(r"[\x00-\x1f\x7f]")
GITLAB_ONLY = {"points", "started"}  # Plane has estimates and state groups for these


class SettingsError(ValueError):
    pass


# ------------------------------------------------------------------ reading the file
def read_file(path=FILE_NAME):
    """The validated document, or {} when there is no file. An invalid file stops the call with what to fix."""
    try:
        with open(path, encoding="utf-8") as handle:
            text = handle.read()
    except FileNotFoundError:
        return {}
    except OSError as problem:
        sys.exit(f"cannot read {path}: {problem.strerror}")
    try:
        return validate(parse(text))
    except (YamlError, SettingsError) as problem:
        sys.exit(f"{path} is not valid: {problem}. Fix the file or run the setup-metrics skill again.")


def validate(document):
    """The document, checked key by key. Raises SettingsError."""
    if not isinstance(document, dict):
        raise SettingsError("the file must be a mapping with defaults and projects")
    check_keys(document, {"defaults", "projects"}, "the file")
    defaults = document.get("defaults") or {}
    check_section(defaults, DEFAULTS_KEYS, "defaults")
    projects = document.get("projects") or {}
    if not isinstance(projects, dict):
        raise SettingsError("projects must be a mapping of target:project to rules")
    for key, section in projects.items():
        section_key(key)
        check_section(section or {}, SECTION_KEYS, f"projects.{key}")
    return {"defaults": defaults, "projects": {key: section or {} for key, section in projects.items()}}


def check_keys(mapping, allowed, where):
    unknown = sorted(set(mapping) - allowed)
    if unknown:
        raise SettingsError(f"unknown key(s) in {where}: {', '.join(map(str, unknown))} "
                            f"(allowed: {', '.join(sorted(allowed))})")


def check_section(section, allowed, where):
    if not isinstance(section, dict):
        raise SettingsError(f"{where} must be a mapping")
    check_keys(section, allowed, where)
    if "workspace" in section:
        check_workspace(section["workspace"], f"{where}.workspace")
    if "project" in section:
        check_default_projects(section["project"], f"{where}.project")
    if "labels" in section:
        check_labels(section["labels"], f"{where}.labels")
    if "points" in section:
        check_words(section["points"], f"{where}.points")
    for name in NUMBER_LIMITS:
        if name in section:
            check_number(name, section[name], f"{where}.{name}")
    if "unit" in section and section["unit"] not in UNITS:
        raise SettingsError(f"{where}.unit must be one of {', '.join(UNITS)}")


def check_workspace(value, where):
    is_slug = isinstance(value, str) and WORKSPACE_SLUG.fullmatch(value) and value not in (".", "..")
    if not is_slug:
        raise SettingsError(f"{where} must be a Plane workspace slug (the /<slug>/ of its URL)")


def check_default_projects(value, where):
    if not isinstance(value, dict):
        raise SettingsError(f"{where} must be a mapping with gitlab: and plane: keys")
    check_keys(value, set(TARGETS), where)
    for target, project in value.items():
        check_text(project, f"{where}.{target}")


def check_labels(value, where):
    if not isinstance(value, dict):
        raise SettingsError(f"{where} must be a mapping like blocked: [blocked, on hold]")
    check_keys(value, set(LABEL_KEYS), where)
    for name, words in value.items():
        check_words(words, f"{where}.{name}")


def check_words(words, where):
    if not isinstance(words, list) or not words:
        raise SettingsError(f"{where} must be a non-empty [list]")
    if len(words) > MAX_WORDS:
        raise SettingsError(f"{where} has more than {MAX_WORDS} entries")
    for word in words:
        check_text(word, where)


def check_text(value, where):
    is_text = isinstance(value, str) and value.strip() and len(value) <= MAX_TEXT
    if not is_text or CONTROL_CHARACTERS.search(value):
        raise SettingsError(f"{where} must be text of 1 to {MAX_TEXT} characters on one line")


def check_number(name, value, where):
    lowest, highest = NUMBER_LIMITS[name]
    is_number = isinstance(value, (int, float)) and not isinstance(value, bool)
    if name in WHOLE_NUMBERS:
        is_number = isinstance(value, int) and not isinstance(value, bool)
    if not is_number or not lowest <= value <= highest:
        kind = "a whole number" if name in WHOLE_NUMBERS else "a number"
        raise SettingsError(f"{where} must be {kind} from {lowest} to {highest}")


def section_key(key):
    """(target, project) of a `target:project` key of projects."""
    target, separator, project = str(key).partition(":")
    if not separator or target not in TARGETS or not project.strip():
        raise SettingsError(f"projects key {key!r} must be gitlab:<group/project> or plane:<IDENTIFIER>")
    return target, project.strip()


# ------------------------------------------------------------------ the rules of one call
def default_project(document, target):
    return ((document.get("defaults") or {}).get("project") or {}).get(target)


def find_section(document, target, project):
    """The key of the project's section, or None. GitLab's `inv` and `group/inv` are the same project when
    only one section could be it."""
    if not project:
        return None
    wanted = project.strip().strip("/").lower()
    matches = []
    for key in document.get("projects") or {}:
        key_target, key_project = section_key(key)
        if key_target != target:
            continue
        written = key_project.strip("/").lower()
        if written == wanted:
            return key
        if target == "gitlab" and same_project_name(written, wanted):
            matches.append(key)
    return matches[0] if len(matches) == 1 else None


def same_project_name(written, wanted):
    """`group/inv` and `inv`: one of them has no group and both end with the same project path."""
    one_has_no_group = "/" not in written or "/" not in wanted
    return one_has_no_group and written.rsplit("/", 1)[-1] == wanted.rsplit("/", 1)[-1]


def merged_rules(document, target, project):
    """The rules for this project: defaults, then its section on top, key by key. Labels merge per word list."""
    defaults = document.get("defaults") or {}
    key = find_section(document, target, project)
    section = (document.get("projects") or {}).get(key) or {}
    rules = {name: value for name, value in defaults.items() if name != "project"}
    for name, value in section.items():
        if name == "labels":
            rules["labels"] = {**(defaults.get("labels") or {}), **value}
        else:
            rules[name] = value
    return rules, key


def apply(args, reads=(), **code_defaults):
    """Fill the call's arguments from metrics.yml and put its label words in use. `reads` names the label lists
    (and "points") the tool looks at, for the note. `code_defaults` are the tool's own defaults for the options it
    has (last, unit, grace_days, stale_days, fix_names); an option the call gave is kept. Returns the rules used."""
    document = read_file()
    needs_project = getattr(args, "command", None) != "projects"
    if needs_project and not args.project:
        args.project = default_project(document, args.target)
    rules, key = merged_rules(document, args.target, args.project)
    workspace_from_file = not getattr(args, "workspace", None) and "workspace" in rules
    if hasattr(args, "workspace"):
        args.workspace = args.workspace or rules.get("workspace") or os.environ.get("PLANE_WORKSPACE")
    filled = fill_options(args, rules, code_defaults)
    label_rules.use_label_rules(rules.get("labels") or {}, rules.get("points"))
    used = rules_read(rules, reads, args.target) + filled
    if workspace_from_file and args.target == "plane":
        used.append("workspace")
    tell_what_was_used(args, used, key)
    return rules


def fill_options(args, rules, code_defaults):
    """Set every option the call left out. Returns the names of the rules that came from metrics.yml."""
    from_file = []
    for option, code_default in code_defaults.items():
        if getattr(args, option) is not None:
            continue
        value = rule_for_option(rules, option)
        if value is None:
            value = code_default
        else:
            from_file.append("labels.to_fix" if option == "fix_names" else option)
        setattr(args, option, value)
    return from_file


def rule_for_option(rules, option):
    if option == "fix_names":
        words = (rules.get("labels") or {}).get("to_fix")
        # delivery-quality compares plain names: `workflow::to-fix` counts as `to-fix`, like every other rule
        return [label_rules.label_value(word) for word in words] if words else None
    return rules.get(option)


def rules_read(rules, reads, target):
    """The label lists and point scopes from metrics.yml that this tool looks at."""
    used = []
    for name in reads:
        if target == "plane" and name in GITLAB_ONLY:
            continue
        if name == "points" and "points" in rules:
            used.append("points")
        elif name in (rules.get("labels") or {}):
            used.append(f"labels.{name}")
    return used


def tell_what_was_used(args, used, key):
    """One note under a markdown report, so the reader knows the team's rules shaped the numbers."""
    if not used or getattr(args, "format", "md") == "json":
        return
    where = f"defaults + {key}" if key else "defaults"
    print(f"\nNote: team rules from {FILE_NAME} ({where}): {', '.join(used)}.", file=sys.stderr)
