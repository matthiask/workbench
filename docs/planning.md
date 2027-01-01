# Planning

Planning shows who works on what in which weeks, next to absences and
the capacity left. It's about hours per week, not days or individual
tasks: a rough budget over a few weeks ("design, 3 weeks, 40 h in total")
shows whether the work fits and when it gets tight, and stays valid when
days shift. Planning more precisely means updating it all the time; which
day something happens and the tasks themselves belong in the task
management tool. Planning is available where your installation has
enabled it.

## Where

- **Project**: "Planning" on the project page, with the project's
  milestones, its offers and the work planned for them.
- **Person**: "Planning" on your page (or "planned work" in the menu with
  your name) shows your weeks across all projects; "Retrospective" shows
  the past months.
- **Team** and **campaign** pages have their own planning.
- "Download Gantt Chart" on the project's planning saves it as an Excel
  file. The version "For customers" next to it has only the milestones and
  the definite work below them: no hours, people or statuses, no
  provisional work and no work of offers which haven't been accepted.

## What's planned

- **Planned work**: a person, a title, the weeks (they need not be
  consecutive, at most two years ahead) and either total hours or hours
  per week.
  Optionally an offer and a milestone. **Provisional** work is planned
  but not definite, e.g. before an offer is accepted.
- **Milestones**: a date (at most two years ahead), optionally the start of their phase and a
  colour; work belonging to a milestone is drawn in its colour.
- **External work**: work done by the customer or others (e.g. feedback
  rounds, a print shop), without hours.

## Planning work

- Drag across weeks in the row of the project, an offer or a milestone,
  or click a single week: the form opens with those weeks. In the
  planning of a person, new work is for this person.
- Drag a bar to move it, or its edges to make it longer or shorter. Changes are
  saved right away; if there are warnings (e.g. weeks after the
  milestone), "Ignore warnings" saves them anyway.
- "Plan work" in the menu of an offer or a service on the project page
  fills in the title, notes and hours.
- In the form, the weeks are a calendar with a row per month: drag across
  weeks to select them (starting on a selected week deselects), click a
  week to add or remove it, shift-click to extend the last selection.
- Enter either "Total hours" or "Hours per week". The calculated value
  appears below the calendar. When you edit or copy the work, the field
  you used stays filled in. Changing the selected weeks or resizing the
  bar spreads a fixed total evenly across the weeks. With fixed weekly
  hours, the total changes. For example, 5 hours per week add up to
  15 hours over 3 weeks and 20 hours over 4 weeks.
- "Batch update" in the project's menu moves, reassigns or deletes
  several entries at once, or makes them definite. Across projects, e.g.
  to hand over the future work of someone who leaves, use
  `wb planning work batch`.

Workbench warns when work is planned after its milestone, after the date
until which hours can be logged on its project, or belongs to
a declined offer, also in the batch update, and when work with weeks
before this week is reassigned to someone else (they go to the new
person too). Closed projects don't get
new planned work. Closing a project or declining an
offer asks whether to delete the planned work after the
current week; past work stays. Winning or losing a deal doesn't change
the planning: make provisional work definite yourself. Whenever planned or
external work is deleted, or planned work is moved to another project,
milestones after the current week go with it when no work is left on
them.

## Capacity

The remaining capacity per week is your working days times your
"planning hours per day" (in your settings) and your percentage, minus
holidays, absences and **all** your planned work, provisional work
included. Negative capacity is shown in orange: someone is overbooked.
Weeks outside someone's employment (e.g. after they left) have no
capacity; planning work in them warns. The team planning also lists
members who left while they have planned work in the shown weeks, so
that it gets handed over; saving the team removes members who left, hand
over their work first. Ending someone's employment or deactivating
them warns about their planned work after the last day; it stays until
someone moves it.
The clean-up page lists provisional work of the next weeks (to the
planned person, whoever planned it and the project owner) so that it gets
decided, not on closed projects; work of declined offers is marked as
such.

## Importing a planning

"Import planning" in the project's menu creates a prompt for an AI tool
with the project, its offers, the people (by short name) and their
absences (without reasons). The prompt contains the project's
description and customer; only paste it into tools you may share that
with. Paste the tool's answer back: "Check" shows errors, warnings and a
preview, "Import" applies it. Warnings, e.g. about work planned in the
week of its milestone, can be ignored.

## Mails

On Mondays, people involved get a mail with last week's changes to the
planned work, milestones and external work of their projects and with the absences of
people in their projects (working time corrections aren't absences:
an absence changed into one is listed as deleted; confirming paid leave
isn't a change, neither are the notes or the service type of planned
work and external work). Nobody gets a mail listing only their own changes. A project can turn these mails off for everybody
(work moved there is reported on the project it came from).
