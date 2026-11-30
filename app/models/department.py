from sqlmodel import Field, SQLModel


class Department(SQLModel, table=True):
    """Legacy department budget and single-row allocation settings."""

    __tablename__ = "department"

    id: int = Field(default=1, primary_key=True)
    budget_hours_remaining: int
    round_robin_cursor: int = Field(default=0)
