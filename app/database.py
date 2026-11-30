import logging
import threading
import time
from contextlib import contextmanager

from sqlalchemy import inspect, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import DBAPIError, OperationalError, ProgrammingError
from sqlmodel import Session, SQLModel, create_engine

from app.config import get_settings

logger = logging.getLogger(__name__)

_schema_lock = threading.Lock()


def sqlalchemy_uri(uri: str) -> str:
    """Accept Render's postgres:// URLs in the sync SQLAlchemy engine."""
    if uri.startswith("postgres://"):
        return "postgresql+psycopg2://" + uri[len("postgres://") :]
    if uri.startswith("postgresql://"):
        return "postgresql+psycopg2://" + uri[len("postgresql://") :]
    return uri


engine = create_engine(
    sqlalchemy_uri(get_settings().database_uri),
    echo=False,
    pool_size=get_settings().db_pool_size,
    max_overflow=get_settings().db_additional_overflow,
    pool_timeout=get_settings().db_pool_timeout,
    pool_recycle=get_settings().db_pool_recycle,
)


def create_db_and_tables() -> None:
    # Ensure model modules are imported so tables are registered on metadata.
    import app.models  # noqa: F401

    SQLModel.metadata.create_all(engine)
    _ensure_ta_profile_columns(engine)
    _ensure_allocation_foundation(engine)


def _ensure_ta_profile_columns(database_engine: Engine) -> None:
    with database_engine.begin() as connection:
        inspector = inspect(connection)
        if "tas" not in inspector.get_table_names():
            return

        columns = {column["name"] for column in inspector.get_columns("tas")}
        migrations = {
            "hourly_rate": "NUMERIC(8, 2) NOT NULL DEFAULT 0.00",
            "performance_rating": "FLOAT NOT NULL DEFAULT 0.0",
            "weekly_hour_limit": "INTEGER NOT NULL DEFAULT 20",
        }
        for name, definition in migrations.items():
            if name not in columns:
                connection.execute(
                    text(f"ALTER TABLE tas ADD COLUMN {name} {definition}")
                )
                logger.info("Added missing tas.%s column", name)

        if "assignments" in inspector.get_table_names():
            assignment_columns = {
                column["name"] for column in inspector.get_columns("assignments")
            }
            for name, definition in {
                "start_week": "INTEGER NOT NULL DEFAULT 1",
                "end_week": "INTEGER NOT NULL DEFAULT 1",
            }.items():
                if name not in assignment_columns:
                    connection.execute(
                        text(f"ALTER TABLE assignments ADD COLUMN {name} {definition}")
                    )
                    logger.info("Added missing assignments.%s column", name)

        if "department" in inspector.get_table_names():
            department_columns = {
                column["name"] for column in inspector.get_columns("department")
            }
            if "round_robin_cursor" not in department_columns:
                connection.execute(
                    text(
                        "ALTER TABLE department ADD COLUMN "
                        "round_robin_cursor INTEGER NOT NULL DEFAULT 0"
                    )
                )
                logger.info("Added missing department.round_robin_cursor column")


def _ensure_allocation_foundation(database_engine: Engine) -> None:
    with database_engine.begin() as connection:
        inspector = inspect(connection)
        table_names = set(inspector.get_table_names())

        if "tas" in table_names:
            ta_columns = {
                column["name"] for column in inspector.get_columns("tas")
            }
            if "availability_status" not in ta_columns:
                connection.execute(
                    text(
                        "ALTER TABLE tas ADD COLUMN availability_status "
                        "VARCHAR(32) NOT NULL DEFAULT 'available'"
                    )
                )
                logger.info("Added missing tas.availability_status column")

        if "assignments" in table_names:
            assignment_columns = {
                column["name"]
                for column in inspector.get_columns("assignments")
            }
            migrations = {
                "semester_id": "INTEGER NOT NULL DEFAULT 1",
                "assignment_source": "VARCHAR(20) NOT NULL DEFAULT 'manual'",
                "is_locked": "BOOLEAN NOT NULL DEFAULT FALSE",
                "status": "VARCHAR(20) NOT NULL DEFAULT 'confirmed'",
                "cancelled_at": "VARCHAR",
                "cancelled_by": "INTEGER",
                "cancellation_reason": "VARCHAR(500)",
            }
            for name, definition in migrations.items():
                if name not in assignment_columns:
                    connection.execute(
                        text(
                            f"ALTER TABLE assignments ADD COLUMN "
                            f"{name} {definition}"
                        )
                    )
                    logger.info("Added missing assignments.%s column", name)

            connection.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS ix_assignments_semester_id "
                    "ON assignments (semester_id)"
                )
            )
            connection.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS ix_assignments_status "
                    "ON assignments (status)"
                )
            )
            connection.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS ix_assignments_assignment_source "
                    "ON assignments (assignment_source)"
                )
            )
            connection.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS ix_assignments_is_locked "
                    "ON assignments (is_locked)"
                )
            )

        if "tas" in table_names:
            connection.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS ix_tas_availability_status "
                    "ON tas (availability_status)"
                )
            )

        if "semesters" not in table_names or "department" not in table_names:
            return

        department = connection.execute(
            text(
                "SELECT budget_hours_remaining FROM department WHERE id = 1"
            )
        ).first()
        if department is None:
            return

        existing_semester = connection.execute(
            text("SELECT id FROM semesters WHERE id = 1")
        ).first()
        if existing_semester is not None:
            return

        committed_hours = 0
        if "assignments" in table_names:
            committed_hours = int(
                connection.execute(
                    text(
                        "SELECT COALESCE(SUM(weekly_hours * "
                        "(end_week - start_week + 1)), 0) "
                        "FROM assignments "
                        "WHERE status IN ('confirmed', 'completed')"
                    )
                ).scalar_one()
            )

        total_hours = int(department[0]) + committed_hours
        connection.execute(
            text(
                "INSERT INTO semesters "
                "(id, name, total_allocation_hours, is_active) "
                "VALUES (1, 'Current Semester', :total_hours, TRUE)"
            ),
            {"total_hours": total_hours},
        )
        logger.info(
            "Created current semester with an inferred %s-hour budget",
            total_hours,
        )


def drop_all() -> None:
    SQLModel.metadata.drop_all(bind=engine)


def is_db_not_ready_error(exc: BaseException) -> bool:
    """True when Postgres is unreachable or the schema/tables are missing."""
    if isinstance(exc, OperationalError):
        return True
    if isinstance(exc, ProgrammingError):
        return True
    if isinstance(exc, DBAPIError) and getattr(exc, "connection_invalidated", False):
        return True

    text = str(exc).lower()
    markers = (
        "does not exist",
        "undefinedtable",
        "undefined table",
        "no such table",
        "relation ",
        "could not connect",
        "connection refused",
        "connection timed out",
        "server closed the connection",
        "the database system is starting up",
        "remaining connection slots",
        "too many connections",
        "ssl connection has been closed",
    )
    return any(m in text for m in markers)


def ensure_db_and_tables(
    *,
    retries: int = 8,
    delay_seconds: float = 2.0,
) -> None:
    """Create tables, retrying while the prod DB is still coming up."""
    last: BaseException | None = None
    for attempt in range(1, retries + 1):
        try:
            with _schema_lock:
                create_db_and_tables()
            if attempt > 1:
                logger.info("Database schema ready after %s attempt(s)", attempt)
            return
        except Exception as exc:
            last = exc
            if not is_db_not_ready_error(exc) or attempt >= retries:
                raise
            logger.warning(
                "Database not ready (attempt %s/%s): %s",
                attempt,
                retries,
                exc,
            )
            time.sleep(delay_seconds * attempt)
    if last is not None:
        raise last


def recover_if_uninitialized(exc: BaseException) -> bool:
    """If *exc* looks like a missing schema, create tables and return True."""
    if not is_db_not_ready_error(exc):
        return False
    logger.warning("Uninitialized database detected; creating tables: %s", exc)
    ensure_db_and_tables()
    return True


def _session_generator():
    with Session(engine) as session:
        try:
            yield session
        except Exception as e:
            logger.error(f"Database session error: {e}")
            raise
        finally:
            session.close()


def get_session():
    yield from _session_generator()


@contextmanager
def get_cli_session():
    yield from _session_generator()
