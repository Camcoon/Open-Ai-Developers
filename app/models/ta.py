from decimal import Decimal

from sqlmodel import Field, SQLModel

TA_AVAILABILITY_STATUSES = (
    "available",
    "unavailable",
    "temporarily_unavailable",
    "on_leave",
    "inactive",
)


class Ta(SQLModel, table=True):
    __tablename__ = "tas"

    id: int | None = Field(default=None, primary_key=True)
    name: str
    email: str = Field(index=True, unique=True)
    hourly_rate: Decimal = Field(
        default=Decimal("0.00"),
        max_digits=8,
        decimal_places=2,
        ge=0,
    )
    performance_rating: float = Field(default=0.0, ge=0.0, le=5.0)
    availability_status: str = Field(
        default="available",
        max_length=32,
        index=True,
    )
    weekly_hour_limit: int = Field(default=20, ge=1, le=20)
