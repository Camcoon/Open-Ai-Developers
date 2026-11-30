from sqlmodel import Field, SQLModel


class AuditEvent(SQLModel, table=True):
    __tablename__ = "allocation_audit_events"

    id: int | None = Field(default=None, primary_key=True)
    occurred_at: str = Field(index=True)
    actor_id: int | None = Field(default=None, index=True)
    event_type: str = Field(index=True, max_length=80)
    entity_type: str = Field(max_length=40)
    entity_id: int | None = Field(default=None, index=True)
    semester_id: int | None = Field(default=None, index=True)
    reason: str | None = Field(default=None, max_length=500)
    previous_values_json: str | None = None
    new_values_json: str | None = None
