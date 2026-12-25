# Absences and working time

## Absences

"Logbook" → "Absences" lists everybody's absences, "+ Absence" adds one.
An absence has a start, an optional end (else it's a single day), the
number of **days**, the reason and a description.

| Reason | |
| --- | --- |
| Vacation | Counts as working time, up to your vacation entitlement. |
| Sickness | Counts as working time. Only you and personnel administration see the description. |
| Paid leave | E.g. civil service, parental leave or moving house. Counts as working time, confirmed by personnel administration. |
| School attendance of apprentices | Counts as working time. |
| Other reasons (no working time) | Shown in the calendar and in planning, but doesn't count as working time. |
| Working time correction | Entered by personnel administration only, may be negative. Only you and personnel administration see it. |

**Days** are working days at full time, also when you work part-time:
someone working 80% who is off for a week enters 4 days, not 5. Below
the field, the suggestion counts the weekdays without holidays times
your percentage; check it when you don't work the same hours every day.
"Enter hours" converts hours into days. The form warns about more days
than working days (Monday to Friday without holidays) in the period,
except for corrections.

- An absence starts and ends in the same year. Split a vacation over New
  Year into two absences.
- Absences in past years can only be created and changed where late
  logging is allowed. Creating them warns, so do changing their dates,
  days or reason, moving them out of a past year and deleting them;
  changing only the description doesn't.
- Your own absences in an earlier month of the current year warn the same
  way once hours of that month can't be logged anymore: its annual working
  time has been completed, e.g. its balance warnings have gone out.
  Absences of others are reported to personnel administration instead.
- You can enter absences for others, e.g. when someone calls in sick.
  Changing and deleting them is up to the absent person, personnel
  administration and, on the same day, whoever entered them.
- Paid leave counts right away but stays "Unconfirmed" until personnel
  administration confirms it; changing its person, dates, days or reason resets
  the confirmation, unless personnel administration changes it.
- A sickness absence with a description can't be changed to another
  reason, since the description would become visible to everybody.
  Replace it with a new absence without description instead (the error
  links to that).

The **absence calendar** ("Reports" → "Absence calendar", also on teams)
shows everybody's absences on a timeline, for the next twelve months or
a year (with everyone employed that year, also people who left since),
filtered by team (people who left are removed from a team when it's
saved). Clicking an absence opens it. Working time
corrections aren't in it, like in the planning.

## Annual working time

"Reports" → "Annual working time" shows your year, month by month:

- **Target time**: the working days of the month without holidays,
  times your percentage and the hours per day.
- **Working time**: the hours you logged on any project plus your
  absences (days times the hours per day). Breaks don't count as working
  time.
- **Balance per month**: working time minus target time; the **running
  balance** adds them up from January.
- **Vacation days**: your entitlement, the days taken and planned and
  those left. Vacation beyond the entitlement doesn't count as working
  time. Workbench reminds you to plan your vacation when less than half
  of it is planned or no two weeks in one piece (adjacent absences and
  the weekends in between count).

The **balance** tile shows the running balance at the end of the last
completed month. In the current year, **expected balance at the end of
the month** shows where you will be if you work your target time from today
on, with the absences you have entered. Click it for the calculation, also
the balance if you log nothing more: enter your vacation, else its days count as target
time left. Absences which don't count as working time (reason "other reasons",
e.g. days off for overtime) lower it. The monthly chart shows them hatched on top of
the working time: they explain a month below its target, but don't count. If you work
part-time on fixed days, the expected balance may be a few hours too high
after such an absence: your target time counts evenly on all weekdays. The weekly chart counts up to today without the
vacation correction (vacation beyond the entitlement counts there), the
year-end balance includes all twelve months and the vacation days left,
so the three may differ; the monthly table is the reference. Future months already count their full target time,
so the totals of the whole year are negative during the year. Absences
spanning the end of a month are split between the months by calendar
days, so single months may differ slightly while the year is right:
split long absences at the end of the month if the months should be
right too.

The balance tile and "Active users" mark balances beyond ±40 hours, the
weekly chart draws the limit as dashed lines. Where enabled, the people
concerned get a mail at the beginning of a month once the previous one
is locked, and those responsible an overview.

"Active users" lists everybody's vacation days of the current and the
previous year, it helps with planning; older years, other people's
details and sickness days are only visible to personnel administration. Working
time models, employments and holidays are set up by the administrators.
The days of absences are fixed when they are entered: changing or
deleting holidays and employments warns about the absences whose days the
change alters, adjust their days (a sick day on a new holiday would
otherwise credit hours). It also warns about absences which aren't in
any employment anymore, e.g. vacation entered after the last day of
someone leaving: they count as working time anyway.

Ten years after someone was deactivated, Workbench anonymizes them.
Personnel administration (or the admins, if nobody has it) gets a mail
listing who is due and when, at least 30 days ahead; reactivating someone
before then stops it. Their name, initials, email address, absences,
vacation day overrides, breaks and history are removed, their employments
lose their notes, hourly labor costs and green hours targets. Their logged hours, projects, offers and invoices stay
and show "Anonymized user" with a number. Anonymized users can't be
reactivated, they aren't listed in user filters and the annual working
time: years they're missing from don't show totals.

Personnel administration gets a mail on Mondays listing the logged hours
and absences someone else than the person they belong to has entered,
deleted or changed in the previous week: changed hours or days, another
person, reason or month. Changes of the description, of the hours for
invoicing or within the same month don't affect the annual working time
and aren't listed, neither are moves within the same week (except across
the end of a year) nor working time corrections. Entries deleted since are marked as such. The forms
say beforehand when a change will be listed.

## The rings at the top

The two rings next to your name show today's and this week's logged
hours against the targets: a full working day, and five days times your
percentage. Absences and holidays don't lower the targets. A click
lists your logged hours.
