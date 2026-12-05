"""Set up the team's own rules for the skills: which labels or states mean blocked, stale, cancelled, started and
to fix, the point label scopes and the default numbers. They are kept in metrics.yml in the project folder,
which every tool reads (settings.py).

Stdlib only (Python 3.8+).

    setup projects --target gitlab|plane
    setup show     --target ... [--project P]            the rules in use and where each one comes from
    setup scan     --target ... --project P              the project's labels/states and the rule each one matches
    setup write    --target ... [--project P] [--section project|defaults] [rule options] [--yes]

write prints the new metrics.yml and a confirm code, and writes it only with --yes and --confirm <that code>,
after the user approved it. Rule options:
--blocked, --stale, --cancelled, --started, --to-fix, --points (repeat each for every word), --stale-days, --last,
--grace-days, --unit, --use-defaults (the label rules not given take the setup default: the labels populate-project
creates), --save-workspace (keep --workspace in the file), --default-project (use --project when a call
names none) and --reset KEY (back to the default). A list replaces the one in the file, never adds to it.

Credentials (scan and projects only): GITLAB_URL and GITLAB_TOKEN (read_api), or PLANE_URL and PLANE_API_KEY.
show and write make no request.
"""
import argparse
import hashlib
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

from . import labels as label_rules
from .config import load_dotenv, require_config
from .gitlab import GitLabClient, with_full_path
from .label_set import default_label_names, plane_name
from .net import ApiError
from .plane import PlaneClient, full_label_names
from .report import md_table
from .settings import (FILE_NAME, LABEL_KEYS, SettingsError, default_project, find_section, merged_rules, validate)
from .simple_yaml import YamlError, dump, parse

UA = "setup-metrics-skill/1.0"
NUMBER_KEYS = ("stale_days", "last", "grace_days")
SECTION_ORDER = ("workspace", "project", "labels", "points", "stale_days", "last", "grace_days", "unit")
RESETTABLE = tuple(f"labels.{name}" for name in LABEL_KEYS) + ("points", "workspace") + NUMBER_KEYS + ("unit",)
CODE_DEFAULTS = {"stale_days": "14 (stale-issues), 30 (blocked-issues)", "last": "6", "grace_days": "0",
                 "unit": "auto", "workspace": "PLANE_WORKSPACE"}
HEADER = ("# Rules of the hackathon-metrics skills, read by every tool call.\n"
          "# Written by the setup-metrics skill: run it again to change them, or edit by hand.\n"
          "# A key left out uses the default; a project's section replaces the same keys of defaults.\n"
          "# Never put URLs or tokens here.\n")
NUMERIC = re.compile(r"\d+(\.\d+)?")
NOT_SHOWN = {"gitlab": "workspace", "plane": "points"}  # Plane points come from estimates, not labels


def http(method, url, headers, body=None):
    data = json.dumps(body).encode() if body is not None else None
    request_headers = {"Content-Type": "application/json", "Accept": "application/json", "User-Agent": UA, **headers}
    request = urllib.request.Request(url, data=data, method=method, headers=request_headers)
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return json.loads(response.read().decode() or "null"), response.headers
    except urllib.error.HTTPError as error:
        raise ApiError(error.code, error.read().decode(errors="replace"), method, url) from None
    except urllib.error.URLError as error:
        sys.exit(f"cannot reach {url}: {error.reason}")
    except OSError as error:  # e.g. a timeout while reading the body
        sys.exit(f"cannot reach {url}: {error}")


# ------------------------------------------------------------------ reading the project
class GitLab(GitLabClient):
    def send(self, method, url, body=None):
        return http(method, url, self.headers, body)

    def vocabulary(self):
        """{"labels": [names], "states": []}: GitLab has no states, its workflow is in labels."""
        path = "/projects/" + urllib.parse.quote(self.project, safe="")
        rows = self.rest_pages(path + "/labels", {"include_ancestor_groups": "true"})
        return {"labels": sorted({row["name"] for row in rows}, key=str.lower), "states": []}


class Plane(PlaneClient):
    def __init__(self, url, workspace, api_key, project, rate_per_min=60):
        super().__init__(url, workspace, api_key, rate_per_min)
        self.select_project(project)

    def send(self, method, url, body=None):
        return http(method, url, self.headers, body)

    def vocabulary(self):
        """{"labels": [names, group::label inside a group], "states": [{name, group}]}."""
        rows = self.list(f"/projects/{self.pid}/labels/")
        names_by_id = {row["id"]: row["name"] for row in rows}
        group_ids = {row.get("parent") for row in rows if row.get("parent")}
        leaves = [row for row in rows if row["id"] not in group_ids]
        labels = sorted(set(full_label_names(leaves, names_by_id)), key=str.lower)
        states = [{"name": row["name"], "group": (row.get("group") or "").lower()}
                  for row in self.list(f"/projects/{self.pid}/states/")]
        return {"labels": labels, "states": states}


def connect(args):
    if args.target == "gitlab":
        project = (args.project or "").strip("/") or None
        return with_full_path(GitLab(args.gitlab_url, os.environ["GITLAB_TOKEN"], project))
    return Plane(args.plane_url, args.workspace, os.environ["PLANE_API_KEY"], args.project, args.rate)


# ------------------------------------------------------------------ show
def rules_in_use(document, target, project):
    """[{rule, value, source}] for every rule, with where its value comes from."""
    rules, key = merged_rules(document, target, project)
    defaults = document.get("defaults") or {}
    section = (document.get("projects") or {}).get(key) or {}
    proposal = proposed_defaults(target)
    rows = []
    for name in LABEL_KEYS:
        in_section = name in (section.get("labels") or {})
        in_defaults = name in (defaults.get("labels") or {})
        value = (rules.get("labels") or {}).get(name) or list(label_rules.DEFAULT_WORDS[name])
        rows.append({"rule": f"labels.{name}", "value": value, "source": source_of(in_section, in_defaults, key),
                     "proposed": proposal.get(name)})
    for name in ("points",) + NUMBER_KEYS + ("unit", "workspace"):
        if name == NOT_SHOWN[target]:
            continue
        code_default = list(label_rules.DEFAULT_POINT_SCOPES) if name == "points" else CODE_DEFAULTS[name]
        rows.append({"rule": name, "value": rules.get(name, code_default),
                     "source": source_of(name in section, name in defaults, key), "proposed": proposal.get(name)})
    return {"file": FILE_NAME, "exists": os.path.exists(FILE_NAME), "target": target, "project": project,
            "section": key, "rules": rows}


def source_of(in_section, in_defaults, key):
    if in_section:
        return f"{FILE_NAME} projects.{key}"
    if in_defaults:
        return f"{FILE_NAME} defaults"
    return "default"


def render_show(result):
    rows = [[row["rule"], cell(row["value"]), row["source"], cell(row["proposed"] or "—")] for row in result["rules"]]
    where = f"section `{result['section']}`" if result["section"] else "no section for this project"
    found = "found" if result["exists"] else "not created yet: every rule is the default"
    lines = [f"# Rules in use — {result['target']} {result['project'] or '(no project)'}", "",
             f"`{result['file']}` {found}; {where}.", "", md_table(["Rule", "Value", "From", "Setup default (populate-project labels)"], rows), "",
             "The tools use the Value column. The setup default is what `write --use-defaults` writes: the labels "
             "populate-project creates."]
    return "\n".join(lines)


def cell(value):
    if isinstance(value, list):
        return ", ".join(str(item) for item in value)
    return str(value)


# ------------------------------------------------------------------ scan
def scan(vocabulary, target, to_fix):
    """What each rule in use matches among the project's labels and states, and what matches nothing.
    `to_fix` is the to fix list in use: delivery-quality takes it as an option, not from labels.py."""
    names = vocabulary["labels"] + [state["name"] for state in vocabulary["states"]]
    proposal = proposed_defaults(target)
    matched = set()
    rules = {}
    for name in LABEL_KEYS:
        words = list(to_fix) if name == "to_fix" else sorted(label_rules.WORDS_IN_USE[name])
        compared = comparison_for(name)
        wanted = {compared(word) for word in words}
        matches = [candidate for candidate in names if compared(label_rules.label_value(candidate)) in wanted]
        found = {compared(label_rules.label_value(candidate)) for candidate in names}
        matched.update(matches)
        proposed = proposal.get(name) or []
        rules[name] = {"words": words, "matches": matches,
                       "words_not_found": [word for word in words if compared(word) not in found],
                       "proposed": proposed,
                       "proposed_not_found": [word for word in proposed if compared(label_rules.label_value(word)) not in found]}
    result = {"target": target, "rules": rules, "states": vocabulary["states"],
              "other_labels": [label for label in vocabulary["labels"] if label not in matched]}
    if target == "gitlab":
        result["points"] = {"scopes": list(label_rules.POINT_SCOPES), "found": point_scopes(vocabulary["labels"]),
                            "proposed": proposal.get("points") or []}
    return result


def proposed_defaults(target):
    """What setup-metrics proposes by default: the labels of populate-project's default set that each rule matches,
    as that skill creates them in this tool (in Plane a workflow label is a state). {rule: [words]}, plus "points"
    (the point label scopes) for GitLab."""
    names = default_label_names()
    proposal = {}
    for rule in LABEL_KEYS:
        compared = comparison_for(rule)
        wanted = {compared(word) for word in label_rules.DEFAULT_WORDS[rule]}
        chosen = [name for name in names if compared(label_rules.label_value(name)) in wanted]
        if target == "plane":
            chosen = clean_words(plane_name(name) for name in chosen)
        if chosen:
            proposal[rule] = chosen
    scopes = point_scopes(names)
    if target == "gitlab" and scopes:
        proposal["points"] = scopes
    return proposal


def comparison_for(rule):
    """The same test the tools use: a label's value, or for to fix its simplified name."""
    if rule == "to_fix":
        return lambda word: simplified(label_rules.label_value(word))
    return label_rules.label_value


def simplified(name):
    """As delivery-quality compares to fix names: 'To-Fix', 'to fix' and 'tofix' are the same."""
    return re.sub(r"[\s_-]+", "", (name or "").lower())


def point_scopes(labels):
    """The scopes of `scope::N` labels with a number, e.g. points::3 -> points."""
    scopes = set()
    for label in labels:
        if "::" not in label:
            continue
        scope, value = label.rsplit("::", 1)
        if NUMERIC.fullmatch(value.strip()):
            scopes.add(scope.strip().lower())
    return sorted(scopes)


def render_scan(result, project):
    rows = []
    for name, rule in result["rules"].items():
        rows.append([name, cell(rule["words"]), cell(rule["matches"]) or "—", cell(rule["words_not_found"]) or "—",
                     cell(rule["proposed"]) or "—", cell(rule["proposed_not_found"]) or "—"])
    headers = ["Rule", "Words in use", "Matches in the project", "Words not in the project",
               "Setup default (populate-project)", "Default not in the project"]
    lines = [f"# Labels and states of {project} and the rules in use", "", md_table(headers, rows), ""]
    if result["states"]:
        states = [[state["name"], state["group"]] for state in result["states"]]
        lines += ["## Plane states", "", md_table(["State", "Group"], states), "",
                  "In Plane, cancelled and started also come from the state group, whatever the words.", ""]
    if "points" in result:
        lines += [f"Point label scopes in use: {cell(result['points']['scopes'])}. "
                  f"Found in the project: {cell(result['points']['found']) or 'none'}. "
                  f"Setup default: {cell(result['points']['proposed']) or 'none'}.", ""]
    others = cell(result["other_labels"]) or "none"
    lines.append(f"Labels that match no rule: {others}.")
    return "\n".join(lines)


# ------------------------------------------------------------------ write
def changed_document(document, args):
    """A copy of the document with the call's changes. Raises SettingsError when the change is not valid."""
    new = {"defaults": dict(document.get("defaults") or {}),
           "projects": {key: dict(section) for key, section in (document.get("projects") or {}).items()}}
    section = target_section(new, args)
    set_rules(section, args)
    for key in args.reset or []:
        reset(section, key)
    if args.default_project:
        if not args.project:
            raise SettingsError("--default-project needs --project")
        projects = dict(new["defaults"].get("project") or {})
        projects[args.target] = args.project
        new["defaults"]["project"] = projects
    tidied = tidy(new)
    validate(tidied)
    return tidied


def target_section(document, args):
    """The section the call changes: the project's (found or new) or defaults."""
    if args.section == "defaults":
        return document["defaults"]
    if not args.project:
        raise SettingsError("a project's rules need --project, or use --section defaults")
    key = find_section(document, args.target, args.project) or f"{args.target}:{args.project.strip().strip('/')}"
    document["projects"].setdefault(key, {})
    return document["projects"][key]


def set_rules(section, args):
    """The call's rules into the section. With --use-defaults, every label rule and the point scopes the call does
    not give take the setup default (the labels of populate-project)."""
    proposal = proposed_defaults(args.target) if args.use_defaults else {}
    words = {name: clean_words(getattr(args, name)) or proposal.get(name) for name in LABEL_KEYS}
    chosen = {name: value for name, value in words.items() if value}
    if chosen:
        section["labels"] = {**(section.get("labels") or {}), **chosen}
    points = clean_words(args.points) or proposal.get("points")
    if points:
        section["points"] = points
    for name in NUMBER_KEYS + ("unit",):
        value = getattr(args, name)
        if value is not None:
            section[name] = value
    if args.save_workspace:
        if not args.workspace:
            raise SettingsError("--save-workspace needs --workspace")
        section["workspace"] = args.workspace


def clean_words(words):
    """The words without blanks and repeats, in the order given."""
    cleaned = []
    for word in words or []:
        text = word.strip()
        if text and text not in cleaned:
            cleaned.append(text)
    return cleaned


def reset(section, key):
    if key.startswith("labels."):
        labels = dict(section.get("labels") or {})
        labels.pop(key.split(".", 1)[1], None)
        section["labels"] = labels
    else:
        section.pop(key, None)


def tidy(document):
    """Empty sections left out, and every section's keys in one order, so the file reads the same every time."""
    tidied = {}
    defaults = ordered_section(document["defaults"])
    if defaults:
        tidied["defaults"] = defaults
    projects = {}
    for key, section in document["projects"].items():
        ordered = ordered_section(section)
        if ordered:
            projects[key] = ordered
    if projects:
        tidied["projects"] = projects
    return tidied


def ordered_section(section):
    ordered = {}
    for name in SECTION_ORDER:
        value = section.get(name)
        if name == "labels" and value:
            value = {label: value[label] for label in LABEL_KEYS if label in value}
        if value or value == 0:
            ordered[name] = value
    return ordered


def file_text(document):
    return HEADER + "\n" + dump(document)


def write_file(text):
    """Replace metrics.yml in one step. A link or anything but a regular file is refused."""
    if os.path.islink(FILE_NAME) or (os.path.exists(FILE_NAME) and not os.path.isfile(FILE_NAME)):
        sys.exit(f"{FILE_NAME} is a link or not a regular file: nothing was written. Replace it with a plain file.")
    temporary = FILE_NAME + ".tmp"
    try:
        with open(temporary, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
        os.replace(temporary, FILE_NAME)
    except OSError as problem:
        sys.exit(f"cannot write {FILE_NAME}: {problem.strerror}. Nothing was changed.")


def read_current():
    """The current document, or {}. A file that is not valid stops the setup: it is never overwritten blindly."""
    if not os.path.exists(FILE_NAME):
        return {}
    try:
        with open(FILE_NAME, encoding="utf-8") as handle:
            return validate(parse(handle.read()))
    except (YamlError, SettingsError) as problem:
        sys.exit(f"{FILE_NAME} is not valid: {problem}. Fix it by hand, or move it away and run the setup again.")
    except OSError as problem:
        sys.exit(f"cannot read {FILE_NAME}: {problem.strerror}")


def confirm_code(current, text):
    """A short code of the current file and the new one: a write must repeat the dry run the user saw, and it
    fails when the file changed since."""
    seen = json.dumps(current, sort_keys=True) + "\n" + text
    return hashlib.sha256(seen.encode("utf-8")).hexdigest()[:8]


def write(args):
    current = read_current()
    try:
        new = changed_document(current, args)
    except SettingsError as problem:
        sys.exit(f"invalid rules: {problem}. Nothing was written.")
    text = file_text(new)
    if new == tidy({"defaults": current.get("defaults") or {}, "projects": current.get("projects") or {}}):
        return print(f"No change: {FILE_NAME} already holds these rules.")
    code = confirm_code(current, text)
    if not args.yes:
        return print(f"DRY RUN, nothing written. The new {FILE_NAME} would be:\n\n```yaml\n{text}```\n\n"
                     f"Confirm code: {code}. Show the file to the user and end your turn. Only after a later message "
                     "of the user approves it, call write again with the same rules, yes and this confirm code.")
    if args.confirm != code:
        sys.exit(f"Nothing written: yes needs the confirm code of the dry run the user approved. Run the dry run, "
                 "show the file to the user and wait for their approval.")
    write_file(text)
    print(f"Wrote {FILE_NAME}:\n\n```yaml\n{text}```\n\nEvery skill uses these rules from the next call.")


# ------------------------------------------------------------------ main
def parse_args(argv):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=["projects", "show", "scan", "write"])
    parser.add_argument("--target", required=True, choices=["gitlab", "plane"])
    parser.add_argument("--project")
    parser.add_argument("--section", choices=["project", "defaults"], default="project")
    for name in LABEL_KEYS:
        parser.add_argument("--" + name.replace("_", "-"), action="append", metavar="WORD")
    parser.add_argument("--points", action="append", metavar="SCOPE")
    parser.add_argument("--stale-days", type=float)
    parser.add_argument("--last", type=int)
    parser.add_argument("--grace-days", type=int)
    parser.add_argument("--unit", choices=["auto", "points", "count"])
    parser.add_argument("--use-defaults", action="store_true",
                        help="write: the rules not given take the setup default (the labels of populate-project)")
    parser.add_argument("--save-workspace", action="store_true")
    parser.add_argument("--default-project", action="store_true")
    parser.add_argument("--reset", action="append", choices=RESETTABLE)
    parser.add_argument("--yes", action="store_true", help="write: write the file (only after the user confirmed it)")
    parser.add_argument("--confirm", help="write: the confirm code the dry run printed")
    parser.add_argument("--format", choices=["md", "json"], default="md")
    parser.add_argument("--gitlab-url", default=os.environ.get("GITLAB_URL"))
    parser.add_argument("--plane-url", default=os.environ.get("PLANE_URL"))
    parser.add_argument("--workspace", help="Plane workspace slug (default: metrics.yml, then PLANE_WORKSPACE)")
    parser.add_argument("--rate", type=int, default=60)
    return parser.parse_args(argv)


def show(args, value, render):
    print(json.dumps(value, indent=2) if args.format == "json" else render(value))


def main(argv=None):
    load_dotenv()
    args = parse_args(argv)
    document = read_current()
    if args.command in ("show", "scan") and not args.project:
        args.project = default_project(document, args.target)
    if args.command == "write":
        return write(args)
    rules, _ = merged_rules(document, args.target, args.project)
    label_rules.use_label_rules(rules.get("labels") or {}, rules.get("points"))
    if args.command == "show":
        return show(args, rules_in_use(document, args.target, args.project), render_show)
    read_from_the_server(args, rules)


def read_from_the_server(args, rules):
    """projects and scan: the only commands that call the API."""
    args.workspace = args.workspace or rules.get("workspace") or os.environ.get("PLANE_WORKSPACE")
    require_config(gitlab=args.target == "gitlab", plane=args.target == "plane", gitlab_url=args.gitlab_url,
                   plane_url=args.plane_url, workspace=args.workspace)
    if args.command == "scan" and not args.project:
        sys.exit("scan needs --project (run `projects` to list yours)")
    try:
        source = connect(args)
        if args.command == "projects":
            return show(args, source.my_projects(), lambda rows: render_projects(args.target, rows))
        to_fix = (rules.get("labels") or {}).get("to_fix") or label_rules.DEFAULT_WORDS["to_fix"]
        result = scan(source.vocabulary(), args.target, to_fix)
    except ApiError as error:
        sys.exit(f"API error: {error}")
    result["project"] = getattr(source, "name", None) or source.project
    show(args, result, lambda value: render_scan(value, value["project"]))


def render_projects(target, rows):
    table = md_table(["#", "Project", "Name"], [[n, f"[{r['path']}]({r['url']})", r["name"]] for n, r in enumerate(rows, 1)])
    return "\n".join([f"# Your {'GitLab' if target == 'gitlab' else 'Plane'} projects", "", table])


if __name__ == "__main__":
    main()
