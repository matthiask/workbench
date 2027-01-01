---
name: workbench-planning
description: Plan a Workbench project (milestones and planned work per person and week) from its offers and a timeline using the `wb` CLI, change existing planned work (e.g. make provisional work definitive once a deal is won, move or remove it, hand over the planned work of someone who leaves), or look at the planning and the capacity of people and teams. Use when the user wants to plan, schedule, reschedule or staff a project in Workbench, or asks who has time when.
---

# Planning Workbench projects

The `wb` CLI talks to Workbench (see `wb --help`). If `wb` isn't installed or
configured, tell the user to run
`uv tool install "git+https://github.com/matthiask/workbench#subdirectory=cli"`
and `wb login URL --write`. Looking at the planning works with `--read` too;
if `wb` answers that the token only allows reading, ask the user to log in
with `--write` instead of working around it.

If a `wb` command which changes something fails (timeout, connection
error, server error), check with `show` or `search` whether it was saved
before running it again: `wb` has retried it already, a new command could
do it twice.

## Looking at the planning

    wb planning export --project <project_id>           # The whole planning of a project
    wb planning export --team "<team>" --period this-quarter
    wb planning export --user <short name> --period next-month
    wb planning export --project <project_id> --csv > <scratchpad>/planning.csv

With users or a team, the table shows the free capacity per person and week
(hours not planned yet, less absences and holidays).

## Planning a project

### 1. Find the project and get the context

    wb projects search <terms>
    wb planning context <project_id> > <scratchpad>/context.json

The context contains the project, its offers with their services, the people
(short names, planning hours per day and `free_hours` per week: employment
and holidays less absences and all planned work, from this week for half a
year or until the last milestone), their absences, the existing
milestones and planned work, and `import_schema`, the exact JSON schema of
the import. Read the project's notes too, debriefings and agreements (e.g.
a prototype first, no launch before a date) change the plan:

    wb notes search --project <project_id>

For weeks beyond the context's `free_hours`, check the capacity:

    wb planning export --team "<team>" --since <first monday> --until <last day>

### 2. Draft the plan

Ask the user for what isn't in the offers: the timeline, fixed dates and who
does what. Then write the plan as YAML to the scratchpad, e.g.
`<scratchpad>/plan.yaml`, following `import_schema`:

- The import only takes `milestones`, `planned_work`, `delete_milestones`
  and `delete_planned_work` and rejects anything else: don't send the
  context back as it is (`project`, `offers`, `users`, `external_work`
  etc. are rejected). External work is changed with `wb planning
  external-work`.
- Weeks are given by their Monday (YYYY-MM-DD) and don't have to be
  consecutive.
- `planned_hours` is the total over all weeks of an entry, not per week.
  For a fixed number of hours every week give `hours_per_week` instead
  (`--hours-per-week`): the total then follows the weeks when they change.
- Respect each person's `free_hours` per week (negative is overbooked). The
  existing planned work of this project is already subtracted. Leave some
  room, plans change.
- Only use the listed people (by short name), service types and offers (by
  code). Planned work references new milestones by their key and existing
  ones by their ID.
- New entries have no `id`. To change existing milestones or planned work,
  include them with their `id` from the context and only the fields to
  change; to remove them, list their IDs in `delete_milestones` or
  `delete_planned_work` (not also among the changed ones, that's an
  error). Nothing else is changed or deleted.
- When you move a milestone earlier, look at its existing planned work in the
  context: the import warns about work after the milestone
  (`work-after-milestone`), also about work which isn't part of the import.
  Move the work too, or tell the user which work now ends after the
  milestone. A phase (`phase_starts_on`) cannot start
  after its milestone.
- Estimate the hours from the offers' services, they should add up to the
  offered hours.
- Mark work as provisional (`is_provisional: true`) unless the user says it's
  definitive.

### 3. Review and import

Show the plan as a table (person, work, weeks, hours) with the totals per
person and week, and list your assumptions. Then validate it:

    wb planning import <project_id> <scratchpad>/plan.yaml --dry-run

Fix the errors and look at the warnings, e.g. work planned in or after the
week of its milestone (`weeks-after-milestone`, only when its weeks, its
milestone or the milestone's date change): move the work or the milestone,
or ask the user before passing `--ignore-warning`. Check the capacity yourself with `wb planning export`
(the import doesn't). Import only after the user explicitly approves:

    wb planning import <project_id> <scratchpad>/plan.yaml

## Changing single planned work

Find the IDs with `wb planning context <project_id>` or `wb planning export
--project <project_id>`. Show the change and use `--dry-run` first, change
only after the user approves:

    wb planning work update <id> --definitive              # The customer decided
    wb planning work update <id> --week 2026-11-02 --week 2026-11-09 --hours 12
    wb planning work update <id> --user <short name> --clear-milestone
    wb planning work add <project_id> --title "Concept" --user <short name> \
        --service-type "<service type>" --week <monday> --hours 8
    wb planning work delete <id>

`--week` takes any day of a week and can be repeated, giving `--week`
replaces all weeks. New work is provisional unless `--definitive` is given.
Planned work needs a service type. Planning work for a declined offer is a
warning (`offer-is-declined`): ask the user before passing `--ignore-warning`.
So is planning someone in weeks outside their employment, e.g. after they
leave (`weeks-outside-employment`): plan someone else instead. Work in or
after the week of its milestone warns too (`weeks-after-milestone`), and so
do weeks after the project's `logging_until` date
(`weeks-after-logging-until`): the work probably belongs to the following
year's project, ask the user.

Milestones and external work (done by the customer or someone else, e.g.
content or photos) are changed the same way, validated like in the web
interface:

    wb planning milestones create <project_id> "Launch" --date <day> --hours 40
    wb planning milestones update <id> --date <day> --dry-run
    wb planning milestones delete <id>       # Its work stays, without milestone
    wb planning external-work create <project_id> "Content" --week <day> \
        --milestone <id>                     # Provided by the customer by default
    wb planning external-work update <id> --provided-by <organization_id>
    wb planning external-work delete <id>

Moving a milestone before its planned or external work warns
(`work-after-milestone`), external work in or after the week of its milestone too
(`weeks-after-milestone`); show the warning to the user before passing
`--ignore-warning`.

## Changing a lot of planned work at once

`wb planning work batch` selects work like `wb planning export` (`--user`,
`--team`, `--project`, `--campaign`, `--since`, `--until`; from this week on
by default) or with `--work <id>` (repeatable), and assigns, moves, makes
provisional or definitive, or deletes all of it. E.g. handing over the
future work of someone who leaves, from next week on (dry run first, then
again without `--dry-run` after the user approves):

    wb planning work batch --user ub --since <next monday> --assign-to aha --dry-run
    wb planning work batch --project <project_id> --move-by-weeks 2 --dry-run
    wb planning work batch --work <id> --work <id> --move-to-project <project_id>

Work overlapping the start of the period changes as a whole (the command
says how many entries have earlier weeks, assigning it warns
`past-weeks`, also `wb planning work update --user`); split it with `wb planning work update` first if its past
weeks have to stay. Closed projects get no new
weeks, `--move-to-project` removes the offer and the milestone.

When a deal is won or lost (see the workbench-deals skill), look for
provisional planned work on the offers related to the deal and offer to make
it definitive or to delete it.

When work is rescheduled or added because something changed (the customer
asked for more, a decision came late), offer to record the reason as a note
on the project, so the deviation from the offer stays traceable; the
project's owner finds it in the daily notes digest mail:

    wb notes create --project <project_id> --title "<title>" --description "<text>"
