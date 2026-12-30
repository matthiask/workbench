import datetime as dt
from typing import Annotated

from django.core.exceptions import ValidationError
from ninja import Field
from pydantic import AfterValidator, model_validator
from pydantic_core import PydanticCustomError

from workbench.tools.api import InputSchema, Number
from workbench.tools.validation import validate_date


def _planning_date(value):
    """Typing errors like the year 206, like in the web interface's forms"""
    try:
        validate_date(value)
    except ValidationError as exc:
        raise PydanticCustomError(exc.code, exc.messages[0]) from exc
    return value


PlanningDate = Annotated[dt.date, AfterValidator(_planning_date)]


class MilestoneIn(InputSchema):
    id: int | None = Field(
        default=None,
        description="ID of an existing milestone of the project to update,"
        " leave out for new milestones.",
    )
    key: str | None = Field(
        default=None,
        min_length=1,
        description="Identifies a new milestone inside this import. Planned work"
        " references it in its milestone field.",
    )
    # Required for new milestones, see below
    title: str = Field(
        default=None,
        min_length=1,
        max_length=200,
        description="Existing milestones keep it if left out.",
    )
    date: PlanningDate = Field(
        default=None, description="Existing milestones keep it if left out."
    )
    phase_starts_on: PlanningDate | None = Field(
        default=None, description="Existing milestones keep it if left out."
    )
    estimated_total_hours: Number = Field(
        default=0, ge=0, description="Existing milestones keep it if left out."
    )
    color: str = Field(
        default="",
        description="Color of its planned work, one of #e03131 (red), #f76707"
        " (orange), #fcc419 (yellow), #37b24d (green), #1098ad (cyan), #3b5bdb"
        " (blue), #7048e8 (violet) and #d6336c (pink); empty for the color of"
        " the service type. Existing milestones keep it if left out.",
    )

    @model_validator(mode="after")
    def new_milestone_is_complete(self):
        if self.id is None and (
            missing := [
                field
                for field in ["title", "date"]
                if field not in self.model_fields_set
            ]
        ):
            raise ValueError(f"New milestones require {', '.join(missing)}.")
        return self


class PlannedWorkIn(InputSchema):
    id: int | None = Field(
        default=None,
        description="ID of existing planned work of the project to update,"
        " leave out for new work. Fields left out keep their values.",
    )
    # Required for new work, see below
    title: str | None = Field(default=None, min_length=1, max_length=200)
    user: str | None = Field(
        default=None, description="Short name of the person doing the work."
    )
    service_type: str | None = Field(
        default=None, description="Title of the primary service type."
    )
    offer: str | None = Field(
        default=None, description="Code of the offer this work belongs to."
    )
    milestone: str | int | None = Field(
        default=None,
        description="Key of a milestone in this import or ID of an existing milestone.",
    )
    weeks: list[PlanningDate] | None = Field(
        default=None,
        min_length=1,
        description="Mondays of the weeks during which the work is done. Weeks"
        " do not have to be consecutive.",
    )
    planned_hours: Number | None = Field(
        default=None, ge=0.1, description="Total hours over all weeks."
    )
    hours_per_week: Number | None = Field(
        default=None,
        ge=0.1,
        description="Hours per week instead of the total: the total follows"
        " the weeks. Give either planned_hours or hours_per_week (the total"
        " as output may be sent back with it); null for work with hours per"
        " week requires planned_hours.",
    )
    is_provisional: bool = Field(
        default=True,
        description="Provisional work hasn't been confirmed with the person"
        " doing the work yet.",
    )
    notes: str = ""

    @model_validator(mode="after")
    def new_work_is_complete(self):
        """Updates only need the changed fields, new work needs everything"""
        if self.id is None and (
            missing := [
                field
                for field in REQUIRED
                if getattr(self, field) is None
                and not (field == "planned_hours" and self.hours_per_week is not None)
            ]
        ):
            raise ValueError(f"New planned work requires {', '.join(missing)}.")
        return self


REQUIRED = ["title", "user", "service_type", "weeks", "planned_hours"]


class PlanningImport(InputSchema):
    milestones: list[MilestoneIn] = []
    planned_work: list[PlannedWorkIn] = []
    delete_milestones: list[int] = Field(
        default=[], description="IDs of milestones of the project to delete."
    )
    delete_planned_work: list[int] = Field(
        default=[], description="IDs of planned work of the project to delete."
    )


class PlannedWorkPatch(InputSchema):
    """Changes of single planned work, fields left out keep their values"""

    title: str | None = Field(default=None, min_length=1, max_length=200)
    user: str | None = None
    service_type: str | None = None
    offer: str | None = Field(
        default=None, description="Offer code, null removes the offer."
    )
    milestone: int | None = Field(
        default=None, description="Milestone ID, null removes the milestone."
    )
    weeks: list[PlanningDate] | None = Field(default=None, min_length=1)
    planned_hours: Number | None = Field(
        default=None, ge=0.1, description="Total hours, the hours per week go."
    )
    hours_per_week: Number | None = Field(
        default=None,
        ge=0.1,
        description="Hours per week instead of the total: the total follows"
        " the weeks; null requires planned_hours.",
    )
    is_provisional: bool | None = None
    notes: str | None = None


def planning_import_schema(*, users, service_types, offers):
    """JSON schema of a planning import which only allows the given values"""
    schema = PlanningImport.model_json_schema()
    work = schema["$defs"]["PlannedWorkIn"]
    properties = work["properties"]
    properties["user"]["anyOf"][0]["enum"] = users
    properties["service_type"]["anyOf"][0]["enum"] = service_types
    properties["offer"]["anyOf"][0]["enum"] = offers
    # Tell LLMs which fields new work needs
    work["description"] = "New planned work (without id) requires: " + ", ".join(
        REQUIRED
    )
    return schema
