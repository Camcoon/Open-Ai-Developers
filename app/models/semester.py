from sqlmodel import Field, SQLModel


class Semester(SQLModel, table=True):
    __tablename__ = "semesters"

    id: int | None = Field(default=None, primary_key=True)
    name: str = Field(unique=True, index=True, max_length=100)
    total_allocation_hours: int = Field(ge=0)
    is_active: bool = Field(default=True, index=True)
