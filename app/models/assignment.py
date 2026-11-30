from typing import Optional

from sqlmodel import Field, SQLModel

ACTIVE_ASSIGNMENT_STATUSES = ("confirmed",)
BUDGETED_ASSIGNMENT_STATUSES = ("confirmed", "completed")
EDITABLE_ASSIGNMENT_STATUSES = ("draft", "confirmed")
RESETTABLE_ASSIGNMENT_STATUSES = ("draft", "confirmed")
ASSIGNMENT_STATUSES = ("draft", "confirmed", "cancelled", "completed")


class Assignment(SQLModel, table=True):
    __tablename__ = "assignments"

    id: Optional[int] = Field(default=None, primary_key=True)
    ta_id: int = Field(index=True)
    course_id: int = Field(index=True)
    semester_id: int = Field(default=1, index=True)
    assignment_source: str = Field(default="manual", max_length=20, index=True)
    is_locked: bool = Field(default=False, index=True)
    weekly_hours: int
    start_week: int = Field(default=1, ge=1)
    end_week: int = Field(default=1, ge=1)
    status: str = Field(default="confirmed", max_length=20, index=True)
    cancelled_at: str | None = None
    cancelled_by: int | None = None
    cancellation_reason: str | None = Field(default=None, max_length=500)
    created_at: str
