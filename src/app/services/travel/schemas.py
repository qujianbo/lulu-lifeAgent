"""Structured itinerary models shared by generation, validation and rendering."""

from datetime import date
from typing import Literal

from pydantic import BaseModel, Field, field_validator

Pace = Literal["relaxed", "standard", "packed"]
ItemKind = Literal["sight", "meal", "transit", "rest", "activity", "checkin"]

PACE_LABELS: dict[str, str] = {
    "relaxed": "轻松",
    "standard": "标准",
    "packed": "紧凑",
}
WEEKDAYS = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]


class PlanItem(BaseModel):
    time: str = Field(description="开始时间 HH:MM")
    end_time: str | None = Field(default=None, description="结束时间 HH:MM")
    title: str = Field(min_length=1, max_length=120)
    area: str = Field(default="", max_length=40)
    kind: ItemKind = "sight"
    detail: str = Field(default="", max_length=400)
    duration_min: int | None = Field(default=None, ge=5, le=720)
    cost_cny: int | None = Field(default=None, ge=0, le=1_000_000)
    booking: str | None = Field(default=None, max_length=200)
    verify: list[str] = Field(default_factory=list, max_length=8)

    @field_validator("time", "end_time")
    @classmethod
    def normalize_clock(cls, value: str | None) -> str | None:
        if value is None:
            return None
        text = value.strip().replace("：", ":")
        try:
            hour_text, minute_text = text.split(":", 1)
            return f"{int(hour_text):02d}:{int(minute_text):02d}"
        except (ValueError, AttributeError):
            return value


class DayPlan(BaseModel):
    date: date
    weekday: str = ""
    theme: str = Field(default="", max_length=80)
    areas: list[str] = Field(default_factory=list, max_length=4)
    items: list[PlanItem] = Field(default_factory=list, max_length=8)
    notes: str = Field(default="", max_length=400)
    weather: str | None = Field(default=None, max_length=120)


class TravelPlan(BaseModel):
    title: str = Field(min_length=1, max_length=120)
    destination: str = Field(min_length=1, max_length=80)
    origin: str | None = Field(default=None, max_length=80)
    start_date: date
    end_date: date
    travelers: int = Field(default=1, ge=1, le=20)
    budget_cny: int | None = Field(default=None, ge=0, le=10_000_000)
    pace: Pace = "standard"
    days: list[DayPlan] = Field(default_factory=list, max_length=10)
    budget_breakdown: dict[str, int] = Field(default_factory=dict)
    packing: list[str] = Field(default_factory=list, max_length=20)
    booking_checklist: list[str] = Field(default_factory=list, max_length=20)
    verify_list: list[str] = Field(default_factory=list, max_length=20)
    assumptions: list[str] = Field(default_factory=list, max_length=10)


class TravelConstraints(BaseModel):
    """Normalized request passed to the sub-agent."""

    destination: str
    origin: str | None = None
    start_date: date
    days: int
    travelers: int = 1
    budget_cny: int | None = None
    interests: list[str] = Field(default_factory=list)
    pace: Pace = "standard"


class TravelResult(BaseModel):
    status: Literal["created", "updated", "needs_clarification", "failed"]
    message: str
    rendered: str = ""
    summary: str = ""
    plan_id: str = ""
    warnings: list[str] = Field(default_factory=list)
    progress_summary: dict = Field(default_factory=dict)
    llm_metrics: dict[str, int | float] = Field(default_factory=dict)
