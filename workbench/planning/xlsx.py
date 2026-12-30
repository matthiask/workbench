from io import BytesIO
from itertools import groupby

from django.http import HttpResponse
from django.utils.http import content_disposition_header
from django.utils.translation import gettext as _
from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from workbench.planning.reporting import project_planning
from workbench.tools.formats import hours, local_date_format


class PlanningXLSXDocument:
    def __init__(self):
        self.workbook = Workbook()
        # Remove default sheet
        if "Sheet" in self.workbook.sheetnames:
            self.workbook.remove(self.workbook["Sheet"])

    def to_response(self, filename):
        """Convert to HTTP response for download"""
        output = BytesIO()
        self.workbook.save(output)
        output.seek(0)

        response = HttpResponse(
            output.getvalue(),
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        # Titles may contain quotes and non-ASCII characters
        response["Content-Disposition"] = content_disposition_header(
            as_attachment=True, filename=filename
        )
        return response

    def cell(self, ws, *, row, column, value=None):
        """Titles are text, also with a leading = (a formula else) or with
        control characters (e.g. vertical tabs pasted from Word, refused by
        openpyxl), like in ``XLSXDocument``"""
        if isinstance(value, str):
            value = ILLEGAL_CHARACTERS_RE.sub("", value)
        cell = ws.cell(row=row, column=column, value=value)
        if isinstance(value, str):
            cell.data_type = "s"
        return cell

    def _is_dark_color(self, hex_color):
        """Determine if a color is dark (for choosing text color)"""
        try:
            # Convert hex to RGB
            r = int(hex_color[0:2], 16)
            g = int(hex_color[2:4], 16)
            b = int(hex_color[4:6], 16)

            # Calculate luminance
            luminance = (0.299 * r + 0.587 * g + 0.114 * b) / 255
            return luminance < 0.5
        except Exception:  # noqa: BLE001
            return False

    def gantt_chart(self, project, *, customer=False):  # noqa: C901
        """Create a Gantt chart for a project with planned work and milestones,
        returns whether there was anything to chart

        The version for ``customer`` has neither hours nor people (nor
        providers of external work) nor statuses, only the milestones and
        the definite work below them: not provisional, and of accepted offers
        if of any. Without milestones, it has nothing to chart."""

        # Use the existing planning reporting infrastructure
        planning_data = project_planning(project)

        if not planning_data["projects_offers"]:
            return False
        if customer and not any(
            project_data["project"].get("milestones")
            for project_data in planning_data["projects_offers"]
        ):
            return False

        # Get service type colors
        service_types = {st["id"]: st for st in planning_data["service_types"]}

        # Create the main Gantt chart sheet
        ws = self.workbook.create_sheet(_("Gantt Chart"))

        # Build headers
        columns = [
            ("type", _("Type")),
            ("title", _("Title")),
            ("responsible", _("Responsible")),
            ("service_type", _("Service Type")),
            ("hours", _("Hours")),
            ("start", _("Start")),
            ("end", _("End")),
            ("status", _("Status")),
        ]
        if customer:
            columns = [
                (key, label)
                for key, label in columns
                if key not in {"responsible", "hours", "status"}
            ]
        headers = [label for key, label in columns]

        def write(row, values):
            for col, (key, _label) in enumerate(columns, 1):
                cell = self.cell(ws, row=row, column=col, value=values.get(key, ""))
                if key in {"start", "end"}:
                    cell.number_format = "DD.MM.YYYY"

        # Add week headers
        week_start_col = len(headers) + 1
        headers.extend(
            _("CW%(week)s") % {"week": week_data["week"]}
            for week_data in planning_data["weeks"]
        )

        # The months above the weeks, long projects have weeks with the same
        # number
        single_weeks = set()
        for (_year, _month), weeks in groupby(
            enumerate(planning_data["weeks"], week_start_col),
            key=lambda item: (item[1]["monday"].year, item[1]["monday"].month),
        ):
            columns_of_month = [(col, week["monday"]) for col, week in weeks]
            first, day = columns_of_month[0]
            cell = self.cell(
                ws, row=1, column=first, value=local_date_format(day, fmt="M Y")
            )
            cell.font = Font(bold=True)
            if len(columns_of_month) == 1:
                single_weeks.add(get_column_letter(first))
                continue
            ws.merge_cells(
                start_row=1,
                end_row=1,
                start_column=first,
                end_column=columns_of_month[-1][0],
            )

        # Write headers
        for col, header in enumerate(headers, 1):
            cell = self.cell(ws, row=2, column=col, value=header)
            cell.font = Font(bold=True)
            cell.alignment = Alignment(horizontal="center")

        def work_row(row, work_data):
            work_info = work_data["work"]
            offer_info = work_info["offer"] or {}

            # Determine status
            if work_info["is_provisional"]:
                status = _("Provisional")
            elif offer_info.get("is_accepted"):
                status = _("Accepted")
            elif offer_info.get("is_declined"):
                status = _("Declined")
            else:
                status = _("Open")

            # Get service type info
            service_type_id = work_info.get("service_type_id")
            service_type_info = service_types.get(service_type_id, {})
            service_type_title = service_type_info.get("title", "")
            # The milestone's color wins, like in the planning; default blue
            service_type_color = work_info.get("color") or service_type_info.get(
                "color", "#3498db"
            )

            # Remove # from color if present, colors may have three digits
            service_type_color = service_type_color.removeprefix("#")
            if len(service_type_color) == 3:
                service_type_color = "".join(c * 2 for c in service_type_color)

            # Write basic info
            write(
                row,
                {
                    "type": _("Planned Work"),
                    "title": work_info["title"],
                    "responsible": work_info["user"],
                    "service_type": service_type_title,
                    "hours": hours(work_info["planned_hours"]),
                    "start": work_info["date_from"],
                    "end": work_info["date_until"],
                    "status": status,
                },
            )

            # Add colored bars for planned work weeks
            for col_idx, week_hours in enumerate(work_data["hours_per_week"]):
                col = week_start_col + col_idx
                if week_hours:
                    cell = self.cell(
                        ws,
                        row=row,
                        column=col,
                        value=None if customer else hours(week_hours),
                    )
                    # Create colored background based on service type
                    cell.fill = PatternFill(
                        start_color=service_type_color,
                        end_color=service_type_color,
                        fill_type="solid",
                    )
                    cell.alignment = Alignment(horizontal="center")
                    cell.font = Font(
                        color="FFFFFF"
                        if self._is_dark_color(service_type_color)
                        else "000000"
                    )

        def external_row(row, ext_work):
            # Write basic info
            write(
                row,
                {
                    "type": _("External Work"),
                    "title": ext_work["title"],
                    "responsible": ext_work["provided_by"],
                    "start": ext_work["date_from"],
                    "end": ext_work["date_until"],
                    "status": _("External"),
                },
            )

            # Add external work markers
            for col_idx, week_flag in enumerate(ext_work["by_week"]):
                col = week_start_col + col_idx
                if week_flag:
                    cell = self.cell(ws, row=row, column=col, value="●")
                    cell.fill = PatternFill(
                        start_color="808080",
                        end_color="808080",
                        fill_type="solid",
                    )  # Gray
                    cell.alignment = Alignment(horizontal="center")
                    cell.font = Font(color="FFFFFF")

        def definite(work_data):
            work, offer = work_data["work"], work_data["work"]["offer"]
            return not work["is_provisional"] and (not offer or offer["is_accepted"])

        # Process project data
        current_row = 3

        for project_data in planning_data["projects_offers"]:
            project_info = project_data["project"]

            # Add milestones first, each followed by its work
            for milestone in project_info.get("milestones") or []:
                # Write basic info
                write(
                    current_row,
                    {
                        "type": _("Milestone"),
                        "title": milestone["title"],
                        "hours": hours(milestone["hours"])
                        if milestone["hours"]
                        else "",
                        "start": milestone["phase_starts_on"]
                        or milestone["date_value"],
                        "end": milestone["date_value"],
                        "status": _("Milestone"),
                    },
                )

                # Add milestone markers (diamonds) in week columns
                for col_idx, week_flag in enumerate(milestone["graphical_weeks"]):
                    col = week_start_col + col_idx
                    if week_flag:
                        cell = self.cell(ws, row=current_row, column=col, value="◆")
                        cell.fill = PatternFill(
                            start_color="FFA500",
                            end_color="FFA500",
                            fill_type="solid",
                        )  # Orange
                        cell.alignment = Alignment(horizontal="center")

                current_row += 1

                for work_data in milestone["work_list"]:
                    if customer and not definite(work_data):
                        continue
                    work_row(current_row, work_data)
                    current_row += 1
                for ext_work in milestone["external_work"]:
                    external_row(current_row, ext_work)
                    current_row += 1

            # Add planned work, not for customers: work outside of milestones
            # is internal
            for offer_data in () if customer else project_data.get("offers") or []:
                for work_data in offer_data["work_list"]:
                    work_row(current_row, work_data)
                    current_row += 1

            # Add external work, not for customers outside of milestones either
            for ext_work in () if customer else project_data.get("external_work") or []:
                external_row(current_row, ext_work)
                current_row += 1

        # Auto-adjust column widths
        for column in ws.columns:
            max_length = 0
            column_letter = get_column_letter(column[0].column)
            # Not the months which span several weeks
            merged = column_letter not in single_weeks
            for cell in column[merged:]:
                try:
                    max_length = max(max_length, len(str(cell.value)))
                except Exception:  # noqa: BLE001, S110
                    pass
            adjusted_width = min(max_length + 2, 50)
            ws.column_dimensions[column_letter].width = adjusted_width

        # Add summary sheet
        self._add_summary_sheet(planning_data, customer=customer)

        # Add milestone details sheet
        self._add_milestone_details_sheet(planning_data, customer=customer)

        # Add capacity analysis sheet, it has the people's names
        if not customer:
            self._add_capacity_analysis_sheet(planning_data)
        return True

    def _add_summary_sheet(self, planning_data, *, customer):
        """Add a summary sheet with project overview"""
        ws = self.workbook.create_sheet(_("Summary"))

        # Calculate summary data
        total_planned_hours = sum(
            project_data["project"]["planned_hours"]
            for project_data in planning_data["projects_offers"]
        )

        total_milestones = sum(
            len(project_data["project"].get("milestones") or [])
            for project_data in planning_data["projects_offers"]
        )

        total_external_work = sum(
            (0 if customer else len(project_data.get("external_work") or []))
            + sum(
                len(milestone["external_work"])
                for milestone in project_data["project"].get("milestones") or []
            )
            for project_data in planning_data["projects_offers"]
        )

        # Write summary data
        row = 1

        # Project info
        if planning_data["projects_offers"]:
            proj = planning_data["projects_offers"][0]["project"]
            self.cell(ws, row=row, column=1, value=_("Project")).font = Font(bold=True)
            self.cell(ws, row=row, column=2, value=proj["title"])
            row += 1

            if not customer:
                self.cell(ws, row=row, column=1, value=_("Status")).font = Font(
                    bold=True
                )
                self.cell(
                    ws,
                    row=row,
                    column=2,
                    value=_("Closed") if proj["is_closed"] else _("Open"),
                )
                row += 1
            row += 1

        # Totals
        if not customer:
            self.cell(
                ws, row=row, column=1, value=_("Total Planned Hours")
            ).font = Font(bold=True)
            self.cell(ws, row=row, column=2, value=hours(total_planned_hours))
            row += 1

        self.cell(ws, row=row, column=1, value=_("Total Milestones")).font = Font(
            bold=True
        )
        self.cell(ws, row=row, column=2, value=total_milestones)
        row += 1

        self.cell(
            ws, row=row, column=1, value=_("Total External Work Items")
        ).font = Font(bold=True)
        self.cell(ws, row=row, column=2, value=total_external_work)

        # Auto-adjust column widths
        ws.column_dimensions["A"].width = 30
        ws.column_dimensions["B"].width = 20

    def _add_milestone_details_sheet(self, planning_data, *, customer):
        """Add milestone details sheet if milestones exist"""
        milestones_exist = any(
            project_data["project"].get("milestones")
            for project_data in planning_data["projects_offers"]
        )

        if not milestones_exist:
            return

        ws = self.workbook.create_sheet(_("Milestone Details"))

        # Headers
        headers = [_("Title"), _("Date"), _("Estimated Hours"), _("Phase Duration")]
        if customer:
            headers.remove(_("Estimated Hours"))
        for col, header in enumerate(headers, 1):
            cell = self.cell(ws, row=1, column=col, value=header)
            cell.font = Font(bold=True)

        # Data
        row = 2
        for project_data in planning_data["projects_offers"]:
            milestones = project_data["project"].get("milestones")
            if milestones:
                for milestone in milestones:
                    values = [
                        milestone["title"],
                        milestone["dow"],
                        hours(milestone["hours"]) if milestone["hours"] else "",
                        milestone.get("range", ""),
                    ]
                    if customer:
                        del values[2]
                    for col, value in enumerate(values, 1):
                        self.cell(ws, row=row, column=col, value=value)
                    row += 1

        # Auto-adjust column widths
        for col in range(1, 5):
            ws.column_dimensions[get_column_letter(col)].width = 20

    def _add_capacity_analysis_sheet(self, planning_data):
        """Add capacity analysis sheet if capacity data exists"""
        if not planning_data.get("capacity"):
            return

        ws = self.workbook.create_sheet(_("Capacity Analysis"))

        # Headers
        headers = [_("User")] + [
            _("CW%(week)s") % {"week": w["week"]} for w in planning_data["weeks"]
        ]
        for col, header in enumerate(headers, 1):
            cell = self.cell(ws, row=1, column=col, value=header)
            cell.font = Font(bold=True)

        # Total capacity row
        row = 2
        self.cell(ws, row=row, column=1, value=_("Total Capacity")).font = Font(
            bold=True
        )
        for col, capacity in enumerate(planning_data["capacity"]["total"], 2):
            self.cell(ws, row=row, column=col, value=hours(capacity))
        row += 1

        # Individual user capacity
        for user_data in planning_data["capacity"]["by_user"]:
            self.cell(ws, row=row, column=1, value=user_data["user"]["name"])
            for col, capacity in enumerate(user_data["capacity"], 2):
                self.cell(ws, row=row, column=col, value=hours(capacity))
            row += 1

        # Auto-adjust column widths
        ws.column_dimensions["A"].width = 25
