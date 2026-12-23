import datetime as dt
import io
import zipfile

from django.http import HttpResponse
from django.utils.formats import date_format
from django.utils.text import slugify
from django.utils.translation import gettext as _
from pdfdocument.document import PageBreak

from workbench.tools.formats import days, hours, local_date_format
from workbench.tools.pdf import MarkupParagraph, PDFDocument, mm, sanitize
from workbench.tools.xlsx import WorkbenchXLSXDocument


def annual_working_time_pdf(statistics):
    year = statistics["statistics"][0]["months"]["year"]

    if len(statistics["statistics"]) == 1:
        response = HttpResponse(
            user_stats_pdf(statistics["statistics"][0]),
            content_type="application/pdf",
        )
        user = statistics["statistics"][0]["user"]
        response["Content-Disposition"] = (
            f'attachment; filename="{user.get_short_name()}-{year.year}.pdf"'
        )
        return response

    with io.BytesIO() as buf:
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for data in statistics["statistics"]:
                # Short names are unique, full names aren't
                zf.writestr(
                    "{}-{}-{}.pdf".format(
                        slugify(data["user"].get_full_name()),
                        slugify(data["user"].get_short_name()),
                        data["months"]["year"].year,
                    ),
                    user_stats_pdf(data),
                )
            has_holidays = statistics.get("has_holidays", False)
            xlsx = WorkbenchXLSXDocument()
            xlsx.add_sheet(_("running balance"))
            xlsx.table(
                [""]
                + [date_format(day, "M") for day in data["months"]["months"]]
                + (
                    [_("public holiday days"), _("company holiday days")]
                    if has_holidays
                    else []
                )
                + [_("vacation days credit")],
                [
                    [d["user"].get_full_name()]
                    + d["running_sums"]
                    + (
                        [d["totals"]["holiday_public"], d["totals"]["holiday_company"]]
                        if has_holidays
                        else []
                    )
                    + [d["totals"]["vacation_days_credit"]]
                    for d in statistics["statistics"]
                ],
            )
            # Collect all distinct holidays across WTMs (deduplicated by pk).
            seen = {}
            for d in statistics["statistics"]:
                for h in d.get("holiday_list", []):
                    seen.setdefault(h.pk, h)
            all_holidays = sorted(seen.values(), key=lambda h: h.date)
            if all_holidays:
                xlsx.add_sheet(_("holidays"))
                xlsx.table(
                    [_("date"), _("name"), _("kind"), _("days")],
                    [
                        [h.date, h.display_name, h.get_kind_display(), h.fraction]
                        for h in all_holidays
                    ],
                )
            with io.BytesIO() as x:
                xlsx.workbook.save(x)
                zf.writestr("statistics.xlsx", x.getvalue())
        response = HttpResponse(buf.getvalue(), content_type="application/octet-stream")
        response["Content-Disposition"] = f'attachment; filename="awt-{year.year}.zip"'
        return response


def _employments(pdf, employments, awt_table_style):
    table = []
    for employment in employments:
        table.append([
            employment,
            employment.percentage,
            employment.pretty_vacation_weeks,
            MarkupParagraph(sanitize(employment.notes), pdf.style.normal),
        ])

    if table:
        pdf.table(
            [
                [_("employment"), _("percentage"), _("vacation weeks"), _("notes")],
                *table,
            ],
            pdf.table_columns((35 * mm, 15 * mm, 20 * mm, None)),
            (*awt_table_style, ("ALIGN", (0, 0), (-1, -1), "LEFT")),
            split_in_row=True,
        )
        pdf.spacer()


def user_stats_pdf(data):
    with io.BytesIO() as buf:
        pdf = PDFDocument(buf, font_size=7)
        pdf.init_report()

        awt_columns = [9.5 * mm for i in range(12)]
        awt_columns.append(12 * mm)
        awt_columns.insert(0, pdf.bounds.E - pdf.bounds.W - sum(awt_columns))
        awt_table_style = (*pdf.style.tableHead, ("TOPPADDING", (0, 1), (-1, -1), 3))

        # Too long for their cells
        notes = []
        pdf.h1(data["user"])
        pdf.spacer(1 * mm)
        pdf.p(_("annual working time"))
        pdf.spacer(3 * mm)

        table = []
        table.extend((
            [data["months"]["year"]]
            + [date_format(day, "M") for day in data["months"]["months"]]
            + [_("Total")],
            [_("target days for full time employment")]
            + data["months"]["target_days"]
            + [data["totals"]["target_days"]],
            [_("pensum")]
            + ["%.0f%%" % p for p in data["months"]["percentage"]]
            + ["%.0f%%" % data["totals"]["percentage"]],
            [_("vacation days available")]
            + [
                "-" if value is None else days(value)
                for value in data["months"]["available_vacation_days"]
            ]
            + [
                "({})".format(days(data["totals"]["calculated_vacation_days"]))
                if data["totals"]["vacation_days_override"]
                else days(data["totals"]["calculated_vacation_days"])
            ],
        ))
        if override := data["totals"]["vacation_days_override"]:
            table.append(
                [_("vacation days override")]
                + ["" for _i in range(11)]
                + [
                    f"({override.pretty_days})",
                    days(data["totals"]["available_vacation_days"]),
                ]
            )
            if override.notes:
                notes.append(f"{_('vacation days override')}: {override.notes}")
        if data["totals"]["holiday_public"]:
            table.append(
                [_("public holiday days")]
                + [
                    days(value) if value else ""
                    for value in data["months"]["holiday_public"]
                ]
                + [days(data["totals"]["holiday_public"])]
            )
        if data["totals"]["holiday_company"]:
            table.append(
                [_("company holiday days")]
                + [
                    days(value) if value else ""
                    for value in data["months"]["holiday_company"]
                ]
                + [days(data["totals"]["holiday_company"])]
            )
        table.extend((
            [
                "{} ({})".format(
                    _("target time"),
                    data["months"]["year"].pretty_working_time_per_day,
                )
            ]
            + [hours(value) for value in data["months"]["target"]]
            + [hours(data["totals"]["target"])],
            [_("vacation days taken")]
            + [
                days(value) if value else ""
                for value in data["months"]["absence_vacation"]
            ]
            + [days(data["totals"]["absence_vacation"])],
            [_("sickness days")]
            + [
                days(value) if value else ""
                for value in data["months"]["absence_sickness"]
            ]
            + [days(data["totals"]["absence_sickness"])],
        ))
        if data["totals"]["absence_paid"]:
            table.append(
                [_("Paid leave")]
                + [
                    days(value) if value else ""
                    for value in data["months"]["absence_paid"]
                ]
                + [days(data["totals"]["absence_paid"])]
            )
        if data["totals"]["absence_school"]:
            table.append(
                [_("School attendance")]
                + [
                    days(value) if value else ""
                    for value in data["months"]["absence_school"]
                ]
                + [days(data["totals"]["absence_school"])]
            )
        if data["totals"]["absence_correction"]:
            table.append(
                [_("Working time correction")]
                + [
                    days(value) if value else ""
                    for value in data["months"]["absence_correction"]
                ]
                + [days(data["totals"]["absence_correction"])]
            )
        if data["totals"]["vacation_days_correction"]:
            table.append(
                [_("vacation days correction")]
                + [
                    days(value) if value else ""
                    for value in data["months"]["vacation_days_correction"]
                ]
                + [days(data["totals"]["vacation_days_correction"])]
            )
        table.extend((
            [_("countable absence hours")]
            + [hours(value) if value else "" for value in data["absences_time"]]
            + [hours(data["totals"]["absences_time"])],
            [_("logged hours")]
            + [hours(value) if value else "" for value in data["months"]["hours"]]
            + [hours(data["totals"]["hours"])],
            [_("working time")]
            + [hours(value) if value else "" for value in data["working_time"]]
            + [hours(data["totals"]["working_time"])],
            [_("balance per month")]
            + [hours(value) for value in data["monthly_sums"]]
            + [""],
        ))

        pdf.table(table, awt_columns, awt_table_style)
        pdf.spacer(1 * mm)

        table = []
        table.append(
            [_("running balance")]
            + [hours(value) for value in data["running_sums"]]
            + [hours(data["totals"]["running_sum"])]
        )

        if data["totals"]["vacation_days_credit"]:
            table.append(
                [_("vacation days credit")]
                + [""] * 12
                + [days(data["totals"]["vacation_days_credit"])]
            )

        table.append([_("balance")] + [""] * 12 + [hours(data["totals"]["balance"])])

        pdf.table(
            table,
            awt_columns,
            (*awt_table_style, ("FONT", (0, 0), (-1, 0), "Rep", pdf.style.fontSize)),
        )
        pdf.spacer(2 * mm)
        pdf.smaller(
            _(
                "Monthly sums may not be exact: absences spanning month boundaries are split by calendar days, not by working days. The annual total is correct."
            )
        )
        pdf.spacer()

        _employments(pdf, data["employments"], awt_table_style)
        for note in notes:
            pdf.p(note)
            pdf.spacer()

        for key, reason in [
            ("absence_vacation", _("vacation days")),
            ("absence_sickness", _("sickness days")),
            ("absence_paid", _("Paid leave")),
            ("absence_school", _("School attendance of apprentices")),
            ("absence_correction", _("Working time correction")),
        ]:
            table = [
                [
                    absence.pretty_period,
                    days(absence.days),
                    MarkupParagraph(
                        sanitize(
                            " ".join(
                                filter(
                                    None,
                                    [
                                        absence.description,
                                        f"({_('Unconfirmed')})"
                                        if absence.needs_confirmation
                                        else "",
                                    ],
                                )
                            )
                        ),
                        pdf.style.normal,
                    ),
                ]
                for absence in data["absences"][key]
            ]
            if table:
                pdf.table(
                    [[reason, "", ""], *table],
                    pdf.table_columns((35 * mm, 15 * mm, None)),
                    (*awt_table_style, ("ALIGN", (0, 0), (-1, -1), "LEFT")),
                    split_in_row=True,
                )
                pdf.spacer()

        pdf.p(_("Generated on %(day)s") % {"day": local_date_format(dt.date.today())})

        if holiday_list := data.get("holiday_list", []):
            pdf.story.append(PageBreak())
            pdf.table(
                [
                    [_("date"), _("name"), _("kind"), _("days")],
                    *[
                        [
                            local_date_format(h.date),
                            MarkupParagraph(sanitize(h.display_name), pdf.style.normal),
                            h.get_kind_display(),
                            days(h.fraction),
                        ]
                        for h in holiday_list
                    ],
                ],
                pdf.table_columns((25 * mm, None, 25 * mm, 15 * mm)),
                (*awt_table_style, ("ALIGN", (0, 0), (-1, -1), "LEFT")),
            )
            pdf.spacer()

        pdf.generate()
        return buf.getvalue()
