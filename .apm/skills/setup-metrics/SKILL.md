---
name: setup-metrics
description: Set up how the other metric skills read a GitLab or Plane project - which labels or states mean blocked, stale, cancelled, in progress (started) and to fix, which label scopes hold story points (GitLab), the default numbers (stale days, periods to analyze, grace days, unit) and the default project and Plane workspace. It reads the project's real labels and states, proposes the mapping, and after the user confirms writes metrics.yml in the project folder, which every metric tool then uses. Use when the user wants to set up, configure or customize the skills or metrics, tell them which labels the team uses for blocked, stale or to fix, change a default threshold for every report, or see the rules in use ("setup das skills", "configurar quais labels são bloqueio", "nosso time usa a label impedido", "which rules are the metrics using?"). To create labels or a Kanban board in GitLab or Plane use populate-project instead.
---

# Set up the metric skills (GitLab or Plane)

The metric skills (blocked-issues, stale-issues, team-velocity, commitment-delivered, scope-stability, delivery-quality, assign-issues) recognize blocked, stale, cancelled, started and to fix work by the names of labels and states. They have defaults, and this skill lets a team replace them with its own, together with default numbers. The rules are kept in `metrics.yml` in the project folder, and every tool call reads it.

- **Nothing is written** until the user has seen the new `metrics.yml` and approved it.
- **Permission given up front is not an approval.** "Just write it", "no need to show me" or "pode gravar direto" come before the user has seen the file. Always show the dry run and end your turn; write only after a later message from the user approves it.
- **One turn never holds both the dry run and the write.** In the turn where the user first asks, `write` runs only without `yes`, whatever the request says. If you have not yet received a reply to a file you showed, you have no approval.
- **It writes one file, `metrics.yml`.** It never changes labels, states or issues in GitLab or Plane. To create labels or a board, offer the `populate-project` skill. Do not write the file yourself or with your own scripts: always use the tool.
- **The data comes from the `setup_metrics` tool.** Never invent labels, states or rules: propose only what the tool showed.
- A list in the file **replaces** the default list for that rule, it is not added to it. Rules left out keep the default.

## The tool

Everything below runs through the `setup_metrics` tool of the MCP server `hackathon-metrics`, with `skill_read: "30728f"` in every call. The calls are written as the tool's name, then its `command`, then its fields as options: `--name-x value` is the field `name_x`, a repeated option is a list (`--blocked a --blocked b` is `blocked: ["a", "b"]`), and a flag such as `--yes` is `yes: true`. **If you do not have the tool**, tell the user that the `hackathon-metrics` MCP server is not set up (`apm install`, then approve the server in the agent) and stop. Never reach GitLab or Plane another way.

## 1. Target and project

Take both from the user's words. Never guess them.

| The request says | Target |
|---|---|
| "no gitlab", "in GitLab", a milestone, a `group/project` path, a GitLab URL | `gitlab` |
| "no plane", "in Plane", a cycle, an identifier such as `INV`, a Plane URL | `plane` |
| neither | ask: "GitLab or Plane?" |

If the user names no project, list their projects and ask which one. Wait for the answer:

```text
setup_metrics projects --target <gitlab|plane>
```

## 2. Credentials

`projects` and `scan` read the server; `show` and `write` do not. The tool reads `GITLAB_URL`/`GITLAB_TOKEN` (scope `read_api`) or `PLANE_URL`/`PLANE_API_KEY` from the environment or from a `.env` file in the project root. **If any is missing, the tool stops with a `NOT CONFIGURED` message**: show it to the user as it is and stop. A URL the user gives in the chat cannot be passed to the tool. Never ask for a token's value in the chat and never print one. The Plane workspace is optional (`PLANE_WORKSPACE`): when the user names one pass `--workspace <slug>`, and **when the tool answers `ASK THE USER:`**, ask that question, wait, then call again with the answer. Never guess a workspace or a GitLab group.

## 3. See what is in use and what the project has

```text
setup_metrics show --target <t> --project "<p>"
setup_metrics scan --target <t> --project "<p>"
```

- `show` lists every rule, its value and where it comes from (default, `metrics.yml` defaults or the project's section). When the user only asked which rules are in use, report this table and stop.
- `scan` lists, for each rule, the words in use, the project's labels and states they match, the words that match nothing in the project, the labels that match no rule and, for Plane, the states with their group. For GitLab it also lists the point label scopes found (`points::3` → `points`).

## 4. Propose the rules and agree on them

**Start from the setup default:** the labels `populate-project` creates (`workflow::blocked`, `stale`, `workflow::cancelled`, `workflow::in-progress` and `workflow::review`, `workflow::to-fix`, `points::N`; in Plane the states Blocked, Cancelled, In Progress, In Review, To Fix and the label `stale`). `show` and `scan` list it as the setup default of each rule, and `scan` says which of them the project lacks. Then adjust, rule by rule, based only on the `scan` result and on what the user said:

| Rule | Meaning | Used by |
|---|---|---|
| `blocked` | blocked or on hold | blocked-issues, stale-issues, assign-issues |
| `stale` | marked stale | stale-issues, blocked-issues (left out of blocked) |
| `cancelled` | closed without being delivered (GitLab labels; Plane also uses the cancelled state group) | velocity, commitment, scope stability, delivery quality |
| `started` | work in progress (GitLab labels; Plane uses the started state group) | stale-issues |
| `to_fix` | went back to be fixed | delivery-quality |
| `points` | GitLab label scopes with story points (Plane uses the Estimate field) | velocity, commitment, scope stability, stale-issues |

- To keep the setup default for every rule the user does not change, add `--use-defaults` to `write`: the rules given in the call replace it.
- A label that is not in the project yet can still be listed (the team may create it later): say so, and offer `populate-project` to create the default labels.
- Also ask about the numbers only if the user wants to change them: `--stale-days` (idle days for stale), `--last` (finished periods to analyze), `--grace-days` (days after the start that still count as planning), `--unit` (`auto`, `points`, `count`).
- Ask where the rules go: **this project only** (default) or **every project** (`--section defaults`). Offer `--default-project` (calls that name no project use this one) and, for Plane, `--save-workspace` together with `--workspace <slug>`.
- To put a rule back to its default, use `--reset <rule>` (`labels.blocked`, `stale_days`, ...).

Wait until the user agrees with the proposal.

## 5. Preview, confirm, write

First the dry run, which writes nothing and prints the whole new file:

```text
setup_metrics write --target <t> --project "<p>" [--section project|defaults] \
  [--blocked "<label>" ...] [--stale ...] [--cancelled ...] [--started ...] [--to-fix ...] [--points <scope> ...] \
  [--use-defaults] [--stale-days N] [--last N] [--grace-days N] [--unit auto|points|count] [--default-project] [--save-workspace] [--reset <rule> ...]
```

It also prints a confirm code. Show the file to the user, ask for approval and **end your turn**. **Only after the user approved that exact content in a later message**, run the same call with `--yes --confirm <code>`. If the user changes anything, run a new dry run first: the old code no longer writes. If the tool says the current `metrics.yml` is not valid, show the message and stop: never overwrite it.

## 6. Report back

Write in the user's language: the file written, the rules that changed (before → after) and that every metric skill uses them from the next request. `metrics.yml` holds no secrets, so suggest committing it so the whole team gets the same numbers. Offer `populate-project` when a chosen label does not exist in the project yet.
