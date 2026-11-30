from decimal import Decimal

import jwt
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import inspect, text
from sqlmodel import Session, SQLModel, create_engine, select

from app.config import get_settings
from app.database import (
    _ensure_allocation_foundation,
    _ensure_ta_profile_columns,
    get_session,
)
from app.main import app
from app.models.assignment import Assignment
from app.models.course import Course
from app.models.department import Department
from app.models.semester import Semester
from app.models.ta import Ta
from app.models.user import User
from app.repositories.user import UserRepository
from app.seed import SEEDED_TA_ACCOUNTS, _ensure_seeded_ta_users
from app.services import allocations
from app.services.auth_service import AuthService
from app.services.user_service import UserService
from app.utilities.security import verify_password


def test_save_password(test_session):
    repository = UserRepository(test_session)
    service = AuthService(repository)

    created = service.register_user("alice", "alice@example.com", "secret")
    saved = repository.get_by_username("alice")

    assert saved is not None
    assert created.id == saved.id
    assert saved.username == "alice"
    assert saved.email == "alice@example.com"
    assert saved.role == "regular_user"
    assert saved.password != "secret"
    assert verify_password("secret", saved.password)


def test_login(test_session):
    repository = UserRepository(test_session)
    service = AuthService(repository)
    service.register_user("alice", "alice@example.com", "secret")

    token = service.authenticate_user("alice", "secret")
    settings = get_settings()
    payload = jwt.decode(
        token,
        settings.secret_key,
        algorithms=[settings.jwt_algorithm],
    )

    assert payload["sub"] == str(repository.get_by_username("alice").id)
    assert payload["role"] == "regular_user"


def test_register_user(test_session):
    repository = UserRepository(test_session)
    auth_service = AuthService(repository)
    auth_service.register_user("alice", "alice@example.com", "secret")

    users = UserService(repository).get_all_users()

    assert len(users) == 1
    assert users[0].username == "alice"
    assert users[0].email == "alice@example.com"


def test_ta_registration_creates_ta_record(test_session):
    def override_session():
        yield test_session

    app.dependency_overrides[get_session] = override_session
    try:
        response = TestClient(app).post(
            "/register",
            data={
                "username": "taylor",
                "name": "Taylor TA",
                "email": "taylor@example.com",
                "password": "secret",
                "role": "ta",
            },
            follow_redirects=False,
        )
    finally:
        app.dependency_overrides.pop(get_session, None)

    assert response.status_code == 303
    user = test_session.exec(select(User).where(User.username == "taylor")).one()
    ta = test_session.exec(select(Ta).where(Ta.email == "taylor@example.com")).one()
    assert user.role == "ta"
    assert ta.name == "Taylor TA"
    assert ta.hourly_rate == Decimal("0.00")
    assert ta.performance_rating == 0.0


def test_public_registration_cannot_create_admin(test_session):
    def override_session():
        yield test_session

    app.dependency_overrides[get_session] = override_session
    try:
        response = TestClient(app).post(
            "/register",
            data={
                "username": "self-admin",
                "name": "Self Admin",
                "email": "self-admin@example.com",
                "password": "secret",
                "role": "admin",
            },
            follow_redirects=True,
        )
    finally:
        app.dependency_overrides.pop(get_session, None)

    assert response.status_code == 200
    assert "Public registration only allows regular users or TAs" in response.text
    assert test_session.exec(
        select(User).where(User.username == "self-admin")
    ).first() is None


def test_seeded_ta_user_provisioning_is_additive_and_idempotent(test_session):
    for _, name, email, _ in SEEDED_TA_ACCOUNTS:
        test_session.add(Ta(name=name, email=email))
    test_session.add(
        User(
            username="alex",
            email="alex@example.com",
            password="existing-password-hash",
            role="ta",
        )
    )
    test_session.commit()

    _ensure_seeded_ta_users(test_session)
    test_session.commit()
    _ensure_seeded_ta_users(test_session)
    test_session.commit()

    users = test_session.exec(select(User).order_by(User.username)).all()
    by_username = {user.username: user for user in users}
    assert set(by_username) == {"alex", "blair", "casey"}
    assert by_username["alex"].password == "existing-password-hash"
    assert by_username["blair"].role == "ta"
    assert by_username["casey"].role == "ta"


def test_legacy_ta_table_is_migrated_with_default_profile_fields():
    legacy_engine = create_engine("sqlite://")
    try:
        with legacy_engine.begin() as connection:
            connection.execute(
                text(
                    "CREATE TABLE tas "
                    "(id INTEGER PRIMARY KEY, name TEXT NOT NULL, "
                    "email TEXT NOT NULL UNIQUE)"
                )
            )
            connection.execute(
                text(
                    "INSERT INTO tas (id, name, email) "
                    "VALUES (1, 'Legacy TA', 'legacy@example.com')"
                )
            )

        _ensure_ta_profile_columns(legacy_engine)
        _ensure_allocation_foundation(legacy_engine)

        columns = {
            column["name"] for column in inspect(legacy_engine).get_columns("tas")
        }
        assert {
            "hourly_rate",
            "performance_rating",
            "availability_status",
        } <= columns
        with Session(legacy_engine) as session:
            ta = session.get(Ta, 1)
        assert ta.hourly_rate == Decimal("0.00")
        assert ta.performance_rating == 0.0
        assert ta.availability_status == "available"
        assert ta.weekly_hour_limit == 20
    finally:
        legacy_engine.dispose()


def test_legacy_allocation_schema_gets_foundation_defaults_and_budget():
    legacy_engine = create_engine("sqlite://")
    try:
        with legacy_engine.begin() as connection:
            connection.execute(
                text(
                    "CREATE TABLE tas "
                    "(id INTEGER PRIMARY KEY, name TEXT NOT NULL, "
                    "email TEXT NOT NULL UNIQUE)"
                )
            )
            connection.execute(
                text(
                    "INSERT INTO tas (id, name, email) "
                    "VALUES (1, 'Legacy TA', 'legacy@example.com')"
                )
            )
            connection.execute(
                text(
                    "CREATE TABLE assignments "
                    "(id INTEGER PRIMARY KEY, ta_id INTEGER NOT NULL, "
                    "course_id INTEGER NOT NULL, weekly_hours INTEGER NOT NULL, "
                    "created_at VARCHAR NOT NULL)"
                )
            )
            connection.execute(
                text(
                    "INSERT INTO assignments "
                    "(id, ta_id, course_id, weekly_hours, created_at) "
                    "VALUES (1, 1, 10, 5, '2026-01-01T00:00:00+00:00')"
                )
            )
            connection.execute(
                text(
                    "CREATE TABLE department "
                    "(id INTEGER PRIMARY KEY, budget_hours_remaining INTEGER NOT NULL)"
                )
            )
            connection.execute(
                text(
                    "INSERT INTO department (id, budget_hours_remaining) "
                    "VALUES (1, 15)"
                )
            )

        SQLModel.metadata.create_all(legacy_engine)
        _ensure_ta_profile_columns(legacy_engine)
        _ensure_allocation_foundation(legacy_engine)
        _ensure_ta_profile_columns(legacy_engine)
        _ensure_allocation_foundation(legacy_engine)

        with Session(legacy_engine) as session:
            ta = session.get(Ta, 1)
            assignment = session.get(Assignment, 1)
            semester = session.get(Semester, 1)
            department = session.get(Department, 1)

        assert ta is not None
        assert ta.availability_status == "available"
        assert assignment is not None
        assert assignment.semester_id == 1
        assert assignment.assignment_source == "manual"
        assert assignment.status == "confirmed"
        assert assignment.is_locked is False
        assert assignment.cancelled_at is None
        assert assignment.cancelled_by is None
        assert assignment.cancellation_reason is None
        assert assignment.start_week == 1
        assert assignment.end_week == 1
        assert semester is not None
        assert semester.name == "Current Semester"
        assert semester.total_allocation_hours == 20
        assert semester.is_active is True
        assert department is not None
        assert department.budget_hours_remaining == 15
        assert "allocation_audit_events" in inspect(legacy_engine).get_table_names()
    finally:
        legacy_engine.dispose()


#recently edited
@pytest.fixture
def manual_assignment_client(db_session, monkeypatch):
    monkeypatch.setattr(allocations, "engine", db_session.get_bind())
    monkeypatch.setattr(
        allocations,
        "get_user",
        lambda user_id: {"id": user_id, "role": "hod"},
    )
    return TestClient(app)


def _seed_manual_assignment_data(db_session, *, budget: int, current_load: int = 0):
    ta = Ta(name="Test TA", email="test-ta@example.com")
    course = Course(code="TEST1000", title="Test course", budgeted_hours=20)
    department = Department(id=1, budget_hours_remaining=budget)
    semester = Semester(
        id=1,
        name="Current Semester",
        total_allocation_hours=budget + current_load,
    )
    db_session.add(ta)
    db_session.add(course)
    db_session.add(department)
    db_session.add(semester)
    db_session.flush()

    if current_load:
        db_session.add(
            Assignment(
                ta_id=ta.id,
                course_id=course.id,
                weekly_hours=current_load,
                created_at="2026-01-01T00:00:00+00:00",
            )
        )
    db_session.commit()
    return ta, course


def test_manual_assignment_succeeds(manual_assignment_client, db_session):
    ta, course = _seed_manual_assignment_data(db_session, budget=10)

    response = manual_assignment_client.post(
        "/api/assignments/manual",
        headers={"X-User-Id": "42"},
        json={"ta_id": ta.id, "course_id": course.id, "weekly_hours": 5},
    )

    assert response.status_code == 200
    assert response.json()["assignment"]["ta_id"] == ta.id
    assert len(db_session.exec(select(Assignment)).all()) == 1
    assert allocations.review_board()["budget_hours_remaining"] == 5


def test_manual_assignment_rejects_unavailable_ta(
    manual_assignment_client,
    db_session,
):
    ta, course = _seed_manual_assignment_data(db_session, budget=10)
    ta.availability_status = "on_leave"
    db_session.add(ta)
    db_session.commit()

    response = manual_assignment_client.post(
        "/api/assignments/manual",
        headers={"X-User-Id": "42"},
        json={"ta_id": ta.id, "course_id": course.id, "weekly_hours": 5},
    )

    assert response.status_code == 400
    assert response.json()["detail"] == "TA is unavailable for new assignments"
    assert db_session.exec(select(Assignment)).all() == []
    assert allocations.review_board()["budget_hours_remaining"] == 10


def test_assignment_edit_api_can_change_ta_and_course(
    manual_assignment_client,
    db_session,
):
    ta, course = _seed_manual_assignment_data(db_session, budget=10)
    new_ta = Ta(name="Second TA", email="second-ta@example.com")
    new_course = Course(code="TEST2000", title="Second course", budgeted_hours=20)
    db_session.add(new_ta)
    db_session.add(new_course)
    db_session.commit()
    created = allocations.assign_manual(
        42,
        ta_id=ta.id,
        course_id=course.id,
        weekly_hours=5,
    )

    missing_confirmation = manual_assignment_client.patch(
        f"/api/assignments/{created['assignment']['id']}",
        headers={"X-User-Id": "42"},
        json={
            "ta_id": new_ta.id,
            "course_id": new_course.id,
            "weekly_hours": 4,
            "start_week": 1,
            "end_week": 1,
        },
    )
    assert missing_confirmation.status_code == 409
    assert allocations.list_assignments()[0]["ta_id"] == ta.id
    response = manual_assignment_client.patch(
        f"/api/assignments/{created['assignment']['id']}",
        headers={"X-User-Id": "42"},
        json={
            "ta_id": new_ta.id,
            "course_id": new_course.id,
            "weekly_hours": 4,
            "start_week": 1,
            "end_week": 1,
            "confirm_replacement": True,
        },
    )

    assert response.status_code == 200
    assert response.json()["assignment"]["ta_id"] == new_ta.id
    assert response.json()["assignment"]["course_id"] == new_course.id
    assert allocations.review_board()["budget_hours_remaining"] == 6


def test_cancel_and_reset_api_preserve_records_and_release_hours(
    manual_assignment_client,
    db_session,
):
    ta, course = _seed_manual_assignment_data(db_session, budget=10)
    first = allocations.assign_manual(
        42,
        ta_id=ta.id,
        course_id=course.id,
        weekly_hours=3,
    )
    unconfirmed_cancel = manual_assignment_client.post(
        f"/api/assignments/{first['assignment']['id']}/cancel",
        headers={"X-User-Id": "42"},
        json={"reason": "No longer required", "confirmed": False},
    )
    assert unconfirmed_cancel.status_code == 400
    assert allocations.list_assignments()[0]["status"] == "confirmed"

    cancelled = manual_assignment_client.post(
        f"/api/assignments/{first['assignment']['id']}/cancel",
        headers={"X-User-Id": "42"},
        json={"reason": "No longer required", "confirmed": True},
    )
    second = allocations.assign_manual(
        42,
        ta_id=ta.id,
        course_id=course.id,
        weekly_hours=4,
    )

    unconfirmed_reset = manual_assignment_client.post(
        "/api/assignments/reset",
        headers={"X-User-Id": "42"},
        json={"scope": "semester", "confirmed": False},
    )
    assert unconfirmed_reset.status_code == 400
    assert allocations.list_assignments()[-1]["status"] == "confirmed"

    reset = manual_assignment_client.post(
        "/api/assignments/reset",
        headers={"X-User-Id": "42"},
        json={"scope": "semester", "reason": "Start over", "confirmed": True},
    )

    assert cancelled.status_code == 200
    assert cancelled.json()["assignment"]["status"] == "cancelled"
    assert reset.status_code == 200
    assert reset.json()["reset_count"] == 1
    assert reset.json()["assignment_ids"] == [second["assignment"]["id"]]
    saved = db_session.exec(select(Assignment).order_by(Assignment.id)).all()
    assert len(saved) == 2
    assert all(assignment.status == "cancelled" for assignment in saved)
    assert allocations.review_board()["budget_hours_remaining"] == 10


def test_budget_api_requires_confirmation_before_overcommit(
    manual_assignment_client,
    db_session,
):
    ta, course = _seed_manual_assignment_data(db_session, budget=10)
    allocations.assign_manual(
        42,
        ta_id=ta.id,
        course_id=course.id,
        weekly_hours=5,
    )

    warning = manual_assignment_client.patch(
        "/api/semester/budget",
        headers={"X-User-Id": "42"},
        json={"total_hours": 4},
    )
    confirmed = manual_assignment_client.patch(
        "/api/semester/budget",
        headers={"X-User-Id": "42"},
        json={"total_hours": 4, "confirm_overcommit": True},
    )

    assert warning.status_code == 409
    assert warning.json()["detail"]["requires_confirmation"] is True
    assert confirmed.status_code == 200
    assert confirmed.json()["budget_hours_remaining"] == -1
    assert len(db_session.exec(select(Assignment)).all()) == 1


def test_ta_availability_api_blocks_new_assignment(
    manual_assignment_client,
    db_session,
):
    ta, course = _seed_manual_assignment_data(db_session, budget=10)
    changed = manual_assignment_client.patch(
        f"/api/tas/{ta.id}/availability",
        headers={"X-User-Id": "42"},
        json={"availability_status": "inactive"},
    )
    capacity_rejected = manual_assignment_client.post(
        "/api/assignments/manual",
        headers={"X-User-Id": "42"},
        json={"ta_id": ta.id, "course_id": course.id, "weekly_hours": 5},
    )

    assert changed.status_code == 200
    assert changed.json()["ta"]["availability_status"] == "inactive"
    assert capacity_rejected.status_code == 400
    assert capacity_rejected.json()["detail"] == "TA is unavailable for new assignments"
    assert db_session.exec(select(Assignment)).all() == []


def test_manual_assignment_rejects_ta_over_20_hours(
    manual_assignment_client, db_session
):
    ta, course = _seed_manual_assignment_data(
        db_session,
        budget=10,
        current_load=18,
    )

    response = manual_assignment_client.post(
        "/api/assignments/manual",
        headers={"X-User-Id": "42"},
        json={"ta_id": ta.id, "course_id": course.id, "weekly_hours": 3},
    )

    assert response.status_code == 400
    assert response.json()["detail"] == "exceeds TA weekly hour cap"
    assert len(db_session.exec(select(Assignment)).all()) == 1
    assert allocations.review_board()["budget_hours_remaining"] == 10


def test_manual_assignment_rejects_department_budget_exceeded(
    manual_assignment_client, db_session
):
    ta, course = _seed_manual_assignment_data(db_session, budget=4)

    response = manual_assignment_client.post(
        "/api/assignments/manual",
        headers={"X-User-Id": "42"},
        json={"ta_id": ta.id, "course_id": course.id, "weekly_hours": 5},
    )

    assert response.status_code == 400
    assert response.json()["detail"] == "exceeds department budget"
    assert db_session.exec(select(Assignment)).all() == []
    assert allocations.review_board()["budget_hours_remaining"] == 4


def test_assignment_lock_and_individual_limit_api(
    manual_assignment_client,
    db_session,
):
    ta, course = _seed_manual_assignment_data(db_session, budget=10)
    created = allocations.assign_manual(
        42,
        ta_id=ta.id,
        course_id=course.id,
        weekly_hours=4,
    )
    assignment_id = created["assignment"]["id"]
    locked = manual_assignment_client.patch(
        f"/api/assignments/{assignment_id}/lock",
        headers={"X-User-Id": "42"},
        json={"locked": True},
    )
    unconfirmed_unlock = manual_assignment_client.patch(
        f"/api/assignments/{assignment_id}/lock",
        headers={"X-User-Id": "42"},
        json={"locked": False},
    )
    lower_limit = manual_assignment_client.patch(
        f"/api/tas/{ta.id}/workload-limit",
        headers={"X-User-Id": "42"},
        json={"weekly_hour_limit": 3},
    )
    confirmed_limit = manual_assignment_client.patch(
        f"/api/tas/{ta.id}/workload-limit",
        headers={"X-User-Id": "42"},
        json={"weekly_hour_limit": 3, "confirm_over_limit": True},
    )
    audit = manual_assignment_client.get(
        "/api/audit",
        headers={"X-User-Id": "42"},
    )

    assert locked.status_code == 200
    assert locked.json()["assignment"]["is_locked"] is True
    assert unconfirmed_unlock.status_code == 409
    assert lower_limit.status_code == 409
    assert lower_limit.json()["detail"]["current_peak_weekly_load"] == 4
    assert confirmed_limit.status_code == 200
    assert confirmed_limit.json()["ta"]["weekly_hour_limit"] == 3
    assert audit.status_code == 200
    assert any(event["event_type"] == "assignment.locked" for event in audit.json()["events"])
    assert db_session.get(Assignment, assignment_id).is_locked is True


def test_semester_api_preserves_historical_allocation_and_exports(
    manual_assignment_client,
    db_session,
):
    ta, course = _seed_manual_assignment_data(db_session, budget=10)
    previous = allocations.assign_manual(
        42,
        ta_id=ta.id,
        course_id=course.id,
        weekly_hours=2,
    )
    created = manual_assignment_client.post(
        "/api/semesters",
        headers={"X-User-Id": "42"},
        json={"name": "Spring 2027", "total_hours": 20},
    )
    semester_id = created.json()["semester"]["id"]
    unconfirmed = manual_assignment_client.patch(
        f"/api/semesters/{semester_id}/activate",
        headers={"X-User-Id": "42"},
        json={"confirmed": False},
    )
    activated = manual_assignment_client.patch(
        f"/api/semesters/{semester_id}/activate",
        headers={"X-User-Id": "42"},
        json={"confirmed": True},
    )
    historical = manual_assignment_client.get("/api/assignments?semester_id=1")
    current = manual_assignment_client.get("/api/assignments")
    report = manual_assignment_client.get(
        "/api/assignments/export.csv?semester_id=1&status_filter=confirmed"
    )

    assert created.status_code == 200
    assert created.json()["semester"]["is_active"] is False
    assert unconfirmed.status_code == 409
    assert activated.status_code == 200
    assert historical.json()["assignments"][0]["id"] == previous["assignment"]["id"]
    assert current.json()["assignments"] == []
    assert "Current Semester" in report.text


def test_preview_and_selected_ta_override_are_recorded(
    manual_assignment_client,
    db_session,
):
    ta, course = _seed_manual_assignment_data(db_session, budget=10)
    second_ta = Ta(name="Second TA", email="second@example.com")
    db_session.add(second_ta)
    db_session.commit()
    preview = manual_assignment_client.post(
        "/api/assignments/suggest",
        headers={"X-User-Id": "42"},
        json={
            "course_id": course.id,
            "weekly_hours": 2,
            "mode": "experience_first",
        },
    )
    assignment = manual_assignment_client.post(
        "/api/assignments/auto",
        headers={"X-User-Id": "42"},
        json={
            "course_id": course.id,
            "weekly_hours": 2,
            "mode": "experience_first",
            "selected_ta_id": second_ta.id,
        },
    )

    assert preview.status_code == 200
    assert preview.json()["suggestions"][0]["id"] == ta.id
    assert preview.json()["existing_assignments"] == []
    assert assignment.status_code == 200
    assert assignment.json()["assignment"]["ta_id"] == second_ta.id
    assert assignment.json()["auto"]["manual_override"] is True
    assert any(
        event["event_type"] == "assignment.manual_ranking_override"
        for event in allocations.list_audit_events(semester_id=1)
    )


def test_ta_replacement_api_requires_confirmation_and_revalidates(
    manual_assignment_client,
    db_session,
):
    ta, course = _seed_manual_assignment_data(db_session, budget=10)
    replacement_ta = Ta(
        name="Replacement TA",
        email="replacement@example.com",
        weekly_hour_limit=3,
    )
    db_session.add(replacement_ta)
    db_session.commit()
    created = allocations.assign_manual(
        42,
        ta_id=ta.id,
        course_id=course.id,
        weekly_hours=4,
    )
    rejected = manual_assignment_client.post(
        f"/api/assignments/{created['assignment']['id']}/replace-ta",
        headers={"X-User-Id": "42"},
        json={"replacement_ta_id": replacement_ta.id, "confirmed": True},
    )
    unconfirmed = manual_assignment_client.post(
        f"/api/assignments/{created['assignment']['id']}/replace-ta",
        headers={"X-User-Id": "42"},
        json={"replacement_ta_id": replacement_ta.id, "confirmed": False},
    )

    assert rejected.status_code == 400
    assert rejected.json()["detail"] == "exceeds TA weekly hour cap"
    assert unconfirmed.status_code == 409
    assert allocations.list_assignments()[0]["ta_id"] == ta.id
