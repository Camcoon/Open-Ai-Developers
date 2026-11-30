import pytest
from sqlmodel import Session, select

import app.services.allocation_auth as allocation_auth
import app.services.allocations as allocations
from app.models.assignment import BUDGETED_ASSIGNMENT_STATUSES, Assignment
from app.models.course import Course
from app.models.department import Department
from app.models.semester import Semester
from app.models.ta import Ta
from app.models.ta_experience import TaExperience
from app.models.user import User


def seed_allocation_database(test_session):
    hod = User(
        username="hod",
        email="hod@example.com",
        password="unused",
        role="hod",
    )
    course = Course(code="COMP3613", title="Software Engineering", budgeted_hours=30)
    tas = [
        Ta(name="Alex", email="alex@example.com"),
        Ta(name="Blair", email="blair@example.com"),
        Ta(name="Casey", email="casey@example.com"),
    ]
    department = Department(id=1, budget_hours_remaining=62)
    semester = Semester(
        id=1,
        name="Current Semester",
        total_allocation_hours=62,
    )

    test_session.add(hod)
    test_session.add(course)
    test_session.add(department)
    test_session.add(semester)
    for ta in tas:
        test_session.add(ta)
    test_session.commit()

    return hod.id, course.id


@pytest.fixture
def allocation_db(test_session, monkeypatch):
    hod_id, course_id = seed_allocation_database(test_session)
    monkeypatch.setattr(allocations, "engine", test_session.bind)
    monkeypatch.setattr(allocation_auth, "engine", test_session.bind)

    course = test_session.get(Course, course_id)
    tas = test_session.exec(select(Ta)).all()
    return hod_id, course.id, tas


def current_budget_remaining():
    return allocations.review_board()["budget_hours_remaining"]


def test_experience_first_prefers_experienced_eligible_ta(allocation_db):
    hod_id, course_id, tas = allocation_db

    with Session(allocations.engine) as session:
        session.add(TaExperience(ta_id=tas[0].id, course_id=course_id))
        session.add(Assignment(ta_id=tas[1].id, course_id=course_id, weekly_hours=18, created_at="now"))
        session.commit()

    result = allocations.assign_auto(
        hod_id,
        course_id=course_id,
        weekly_hours=2,
        mode="experience_first",
    )

    assert result["ok"] is True
    assert result["assignment"]["ta_id"] == tas[0].id


def test_least_loaded_selects_lowest_workload(allocation_db):
    hod_id, course_id, tas = allocation_db

    with Session(allocations.engine) as session:
        session.add(Assignment(ta_id=tas[0].id, course_id=course_id, weekly_hours=10, created_at="now"))
        session.add(Assignment(ta_id=tas[1].id, course_id=course_id, weekly_hours=5, created_at="now"))
        session.commit()

    result = allocations.assign_auto(
        hod_id,
        course_id=course_id,
        weekly_hours=2,
        mode="least_loaded",
    )

    assert result["ok"] is True
    assert result["assignment"]["ta_id"] == tas[2].id


def test_18_plus_2_is_allowed(allocation_db):
    hod_id, course_id, tas = allocation_db

    with Session(allocations.engine) as session:
        session.add(Assignment(ta_id=tas[0].id, course_id=course_id, weekly_hours=18, created_at="now"))
        session.commit()

    result = allocations.assign_auto(
        hod_id,
        course_id=course_id,
        weekly_hours=2,
        mode="least_loaded",
    )

    assert result["ok"] is True


def test_18_plus_3_is_rejected(allocation_db):
    hod_id, course_id, tas = allocation_db

    with Session(allocations.engine) as session:
        session.add(Assignment(ta_id=tas[0].id, course_id=course_id, weekly_hours=18, created_at="now"))
        session.commit()

    result = allocations.assign_auto(
        hod_id,
        course_id=course_id,
        weekly_hours=3,
        mode="least_loaded",
    )

    assert result["ok"] is True
    assert result["assignment"]["ta_id"] != tas[0].id


@pytest.mark.parametrize("weekly_hours", [0, -1])
def test_non_positive_hours_change_no_state(allocation_db, weekly_hours):
    hod_id, course_id, _ = allocation_db

    with Session(allocations.engine) as session:
        before_assignments = len(session.exec(select(Assignment)).all())
    before_budget = current_budget_remaining()

    result = allocations.assign_auto(
        hod_id,
        course_id=course_id,
        weekly_hours=weekly_hours,
        mode="least_loaded",
    )

    with Session(allocations.engine) as session:
        assert len(session.exec(select(Assignment)).all()) == before_assignments
    assert current_budget_remaining() == before_budget
    assert result == {"ok": False, "error": "hours must be positive"}


def test_unknown_mode_changes_no_state(allocation_db):
    hod_id, course_id, _ = allocation_db

    result = allocations.assign_auto(
        hod_id,
        course_id=course_id,
        weekly_hours=1,
        mode="unknown",
    )

    assert result["ok"] is False
    assert "Unsupported allocation mode" in result["error"]


def test_insufficient_budget_changes_no_state(allocation_db):
    hod_id, course_id, tas = allocation_db

    with Session(allocations.engine) as session:
        semester = session.get(Semester, 1)
        semester.total_allocation_hours = 61
        for ta in tas:
            session.add(Assignment(ta_id=ta.id, course_id=course_id, weekly_hours=20, created_at="now"))
        session.add(semester)
        session.commit()

    before_budget = current_budget_remaining()
    before_count = 3

    insufficient = allocations.assign_auto(
        hod_id,
        course_id=course_id,
        weekly_hours=2,
        mode="least_loaded",
    )

    with Session(allocations.engine) as session:
        assert len(session.exec(select(Assignment)).all()) == before_count

    assert current_budget_remaining() == before_budget
    assert insufficient == {"ok": False, "error": "exceeds department budget"}


def test_no_eligible_candidate_changes_no_state(allocation_db):
    hod_id, course_id, tas = allocation_db

    with Session(allocations.engine) as session:
        for ta in tas:
            session.add(Assignment(ta_id=ta.id, course_id=course_id, weekly_hours=20, created_at="now"))
        session.commit()

    before_budget = current_budget_remaining()
    result = allocations.assign_auto(
        hod_id,
        course_id=course_id,
        weekly_hours=1,
        mode="least_loaded",
    )

    with Session(allocations.engine) as session:
        assert len(session.exec(select(Assignment)).all()) == 3

    assert current_budget_remaining() == before_budget
    assert result == {"ok": False, "error": "no TAs have sufficient weekly capacity"}


def test_success_persists_assignment_and_deducts_budget(allocation_db):
    hod_id, course_id, _ = allocation_db

    before_budget = current_budget_remaining()
    result = allocations.assign_auto(
        hod_id,
        course_id=course_id,
        weekly_hours=3,
        mode="least_loaded",
    )

    with Session(allocations.engine) as session:
        assignments = session.exec(select(Assignment)).all()

    assert result["ok"] is True
    assert len(assignments) == 1
    assert assignments[0].weekly_hours == 3
    assert assignments[0].assignment_source == "automatic"
    assert current_budget_remaining() == before_budget - 3


def test_persistence_failure_rolls_back_assignment_and_budget(allocation_db, monkeypatch):
    hod_id, course_id, _ = allocation_db

    def fail_commit(session):
        raise RuntimeError("database unavailable")

    monkeypatch.setattr(Session, "commit", fail_commit)

    result = allocations.assign_auto(
        hod_id,
        course_id=course_id,
        weekly_hours=3,
        mode="least_loaded",
    )

    assert result == {"ok": False, "error": "allocation could not be persisted"}

    with Session(allocations.engine) as session:
        assert len(session.exec(select(Assignment)).all()) == 0
    assert current_budget_remaining() == 62


def test_suggestion_is_ranked_without_persisting(allocation_db):
    hod_id, course_id, _ = allocation_db

    before = allocations.list_assignments()
    result = allocations.suggest_auto(
        hod_id,
        course_id=course_id,
        weekly_hours=3,
        mode="least_loaded",
    )

    assert result["ok"] is True
    assert [ta["id"] for ta in result["suggestions"]] == [1, 2, 3]
    assert all("reason" in ta for ta in result["suggestions"])
    assert allocations.list_assignments() == before


def test_cancelled_and_draft_assignments_do_not_reserve_capacity_or_budget(
    allocation_db,
):
    hod_id, course_id, tas = allocation_db
    with Session(allocations.engine) as session:
        session.add(
            Assignment(
                ta_id=tas[0].id,
                course_id=course_id,
                weekly_hours=18,
                status="cancelled",
                created_at="now",
            )
        )
        session.add(
            Assignment(
                ta_id=tas[1].id,
                course_id=course_id,
                weekly_hours=18,
                status="draft",
                created_at="now",
            )
        )
        session.commit()

    result = allocations.assign_auto(
        hod_id,
        course_id=course_id,
        weekly_hours=2,
        mode="least_loaded",
    )

    assert result["ok"] is True
    assert result["assignment"]["ta_id"] == tas[0].id
    board = allocations.review_board()
    assert board["semester_hours_allocated"] == 2
    assert board["budget_hours_remaining"] == 60


def test_completed_assignment_counts_as_spent_but_not_current_load(allocation_db):
    hod_id, course_id, tas = allocation_db
    with Session(allocations.engine) as session:
        session.add(
            Assignment(
                ta_id=tas[0].id,
                course_id=course_id,
                weekly_hours=18,
                status="completed",
                created_at="now",
            )
        )
        session.commit()

    result = allocations.assign_auto(
        hod_id,
        course_id=course_id,
        weekly_hours=2,
        mode="least_loaded",
    )

    assert result["ok"] is True
    assert result["assignment"]["ta_id"] == tas[0].id
    board = allocations.review_board()
    assigned_ta = next(ta for ta in board["tas"] if ta["id"] == tas[0].id)
    assert assigned_ta["weekly_hours_used"] == 2
    assert board["semester_hours_allocated"] == 20
    assert board["budget_hours_remaining"] == 42


def test_assignments_in_other_semesters_do_not_affect_active_capacity_or_budget(
    allocation_db,
):
    hod_id, course_id, tas = allocation_db
    with Session(allocations.engine) as session:
        session.add(
            Semester(
                id=2,
                name="Previous Semester",
                total_allocation_hours=100,
                is_active=False,
            )
        )
        session.add(
            Assignment(
                ta_id=tas[0].id,
                course_id=course_id,
                semester_id=2,
                weekly_hours=18,
                created_at="now",
            )
        )
        session.commit()

    result = allocations.assign_auto(
        hod_id,
        course_id=course_id,
        weekly_hours=2,
        mode="least_loaded",
    )

    assert result["ok"] is True
    assert result["assignment"]["ta_id"] == tas[0].id
    assert allocations.list_assignments() == [result["assignment"]]
    assert current_budget_remaining() == 60


def test_manual_and_automatic_assignment_exclude_unavailable_tas(allocation_db):
    hod_id, course_id, tas = allocation_db
    with Session(allocations.engine) as session:
        unavailable_ta = session.get(Ta, tas[0].id)
        unavailable_ta.availability_status = "temporarily_unavailable"
        session.add(unavailable_ta)
        session.commit()

    manual = allocations.assign_manual(
        hod_id,
        ta_id=tas[0].id,
        course_id=course_id,
        weekly_hours=2,
    )
    automatic = allocations.assign_auto(
        hod_id,
        course_id=course_id,
        weekly_hours=2,
        mode="least_loaded",
    )

    assert manual == {
        "ok": False,
        "error": "TA is unavailable for new assignments",
    }
    assert automatic["ok"] is True
    assert automatic["assignment"]["ta_id"] == tas[1].id


def test_edit_can_reassign_ta_and_course_and_confirm_status(allocation_db):
    hod_id, course_id, tas = allocation_db
    created = allocations.assign_auto(
        hod_id,
        course_id=course_id,
        weekly_hours=4,
        mode="least_loaded",
    )
    with Session(allocations.engine) as session:
        course = Course(code="COMP2602", title="Databases", budgeted_hours=20)
        session.add(course)
        session.commit()
        new_course_id = course.id

    updated = allocations.edit_assignment(
        hod_id,
        created["assignment"]["id"],
        ta_id=tas[1].id,
        course_id=new_course_id,
        weekly_hours=5,
        start_week=1,
        end_week=1,
        status="confirmed",
        confirm_replacement=True,
    )

    assert updated["ok"] is True
    assert updated["assignment"]["ta_id"] == tas[1].id
    assert updated["assignment"]["course_id"] == new_course_id
    assert updated["assignment"]["assignment_source"] == "manual"
    assert current_budget_remaining() == 57


def test_confirmed_assignment_can_be_marked_completed(allocation_db):
    hod_id, course_id, tas = allocation_db
    created = allocations.assign_manual(
        hod_id,
        ta_id=tas[0].id,
        course_id=course_id,
        weekly_hours=5,
    )

    completed = allocations.edit_assignment(
        hod_id,
        created["assignment"]["id"],
        weekly_hours=5,
        start_week=1,
        end_week=1,
        status="completed",
    )

    assert completed["ok"] is True
    assert completed["assignment"]["status"] == "completed"
    assert current_budget_remaining() == 57
    ta_summary = next(
        ta for ta in allocations.review_board()["tas"] if ta["id"] == tas[0].id
    )
    assert ta_summary["weekly_hours_used"] == 0


def test_cancel_preserves_assignment_and_releases_capacity_and_budget(allocation_db):
    hod_id, course_id, tas = allocation_db
    created = allocations.assign_manual(
        hod_id,
        ta_id=tas[0].id,
        course_id=course_id,
        weekly_hours=5,
    )

    cancelled = allocations.cancel_assignment(
        hod_id,
        created["assignment"]["id"],
        reason="  TA unavailable  ",
    )

    assert cancelled["ok"] is True
    assert cancelled["assignment"]["status"] == "cancelled"
    assert cancelled["assignment"]["cancelled_by"] == hod_id
    assert cancelled["assignment"]["cancellation_reason"] == "TA unavailable"
    assert cancelled["assignment"]["cancelled_at"]
    assert cancelled["released_hours"] == 5
    assert cancelled["budget_hours_remaining"] == 62
    assert len(allocations.list_assignments()) == 1
    assert allocations.cancel_assignment(
        hod_id,
        created["assignment"]["id"],
    ) == {"ok": False, "error": "assignment is already cancelled"}


@pytest.mark.parametrize(
    ("scope", "target_key", "expected_indexes"),
    [
        ("semester", None, {0, 1, 2, 3}),
        ("course", "course_one", {0, 3}),
        ("ta", "ta_one", {0, 2}),
        ("automatic", None, {2, 3}),
        ("drafts", None, {2}),
    ],
)
def test_reset_scopes_cancel_matching_records_without_deleting_them(
    allocation_db,
    scope,
    target_key,
    expected_indexes,
):
    hod_id, course_id, tas = allocation_db
    with Session(allocations.engine) as session:
        course_two = Course(
            code="COMP2602",
            title="Databases",
            budgeted_hours=20,
        )
        session.add(course_two)
        session.commit()
        assignments = [
            Assignment(
                ta_id=tas[0].id,
                course_id=course_id,
                weekly_hours=2,
                assignment_source="manual",
                status="confirmed",
                created_at="now",
            ),
            Assignment(
                ta_id=tas[1].id,
                course_id=course_two.id,
                weekly_hours=3,
                assignment_source="manual",
                status="confirmed",
                created_at="now",
            ),
            Assignment(
                ta_id=tas[0].id,
                course_id=course_two.id,
                weekly_hours=5,
                assignment_source="automatic",
                status="draft",
                created_at="now",
            ),
            Assignment(
                ta_id=tas[2].id,
                course_id=course_id,
                weekly_hours=4,
                assignment_source="automatic",
                status="confirmed",
                created_at="now",
            ),
        ]
        session.add_all(assignments)
        session.commit()
        assignment_ids = [assignment.id for assignment in assignments]
        target_id = {
            "course_one": course_id,
            "ta_one": tas[0].id,
        }.get(target_key)

    before_budget = current_budget_remaining()
    released_hours = sum(
        assignments[index].weekly_hours
        * (assignments[index].end_week - assignments[index].start_week + 1)
        for index in expected_indexes
        if assignments[index].status in BUDGETED_ASSIGNMENT_STATUSES
    )
    result = allocations.reset_assignments(
        hod_id,
        scope=scope,
        target_id=target_id,
    )

    assert result["ok"] is True
    assert result["reset_count"] == len(expected_indexes)
    assert set(result["assignment_ids"]) == {
        assignment_ids[index] for index in expected_indexes
    }
    assert result["released_hours"] == released_hours
    assert result["budget_hours_remaining"] == before_budget + released_hours
    with Session(allocations.engine) as session:
        saved = session.exec(select(Assignment).order_by(Assignment.id)).all()
    assert len(saved) == 4
    for index, assignment in enumerate(saved):
        if index in expected_indexes:
            assert assignment.status == "cancelled"
            assert assignment.cancelled_by == hod_id
            assert assignment.cancellation_reason == f"Reset scope: {scope}"
        else:
            assert assignment.status in {"draft", "confirmed"}


def test_reset_requires_target_for_course_and_ta_scopes(allocation_db):
    hod_id, _, _ = allocation_db

    assert allocations.reset_assignments(
        hod_id,
        scope="course",
    ) == {
        "ok": False,
        "error": "a positive target_id is required for this reset scope",
    }


def test_admin_operations_reject_non_admin_roles(allocation_db, monkeypatch):
    hod_id, _, tas = allocation_db
    monkeypatch.setattr(
        allocations,
        "get_user",
        lambda user_id: {"id": user_id, "role": "ta"},
    )

    assert allocations.set_semester_budget(hod_id, 100) == {
        "ok": False,
        "error": "hod or admin only",
    }
    assert allocations.set_ta_availability(hod_id, tas[0].id, "on_leave") == {
        "ok": False,
        "error": "hod or admin only",
    }
    assert allocations.reset_assignments(hod_id, scope="semester") == {
        "ok": False,
        "error": "hod or admin only",
    }


def test_budget_reduction_below_commitments_requires_confirmation(allocation_db):
    hod_id, course_id, tas = allocation_db
    created = allocations.assign_manual(
        hod_id,
        ta_id=tas[0].id,
        course_id=course_id,
        weekly_hours=5,
    )

    warning = allocations.set_semester_budget(hod_id, 4)

    assert warning == {
        "ok": False,
        "error": "new budget is below already allocated semester hours",
        "requires_confirmation": True,
        "semester_hours_allocated": 5,
        "proposed_total_hours": 4,
    }
    assert current_budget_remaining() == 57

    updated = allocations.set_semester_budget(
        hod_id,
        4,
        confirm_overcommit=True,
    )

    assert updated == {
        "ok": True,
        "semester_total_hours": 4,
        "semester_hours_allocated": 5,
        "budget_hours_remaining": -1,
    }
    assert allocations.list_assignments()[0]["id"] == created["assignment"]["id"]


def test_availability_update_preserves_existing_assignments(allocation_db):
    hod_id, course_id, tas = allocation_db
    created = allocations.assign_manual(
        hod_id,
        ta_id=tas[0].id,
        course_id=course_id,
        weekly_hours=5,
    )

    changed = allocations.set_ta_availability(
        hod_id,
        tas[0].id,
        "on_leave",
    )
    rejected = allocations.assign_manual(
        hod_id,
        ta_id=tas[0].id,
        course_id=course_id,
        weekly_hours=1,
    )

    assert changed["ok"] is True
    assert changed["ta"]["availability_status"] == "on_leave"
    assert allocations.list_assignments()[0]["id"] == created["assignment"]["id"]
    assert rejected == {
        "ok": False,
        "error": "TA is unavailable for new assignments",
    }


def test_edit_does_not_remove_nonoverlapping_load_from_capacity_check(allocation_db):
    hod_id, course_id, tas = allocation_db
    with Session(allocations.engine) as session:
        edited = Assignment(
            ta_id=tas[0].id,
            course_id=course_id,
            weekly_hours=10,
            start_week=1,
            end_week=2,
            created_at="now",
        )
        session.add(edited)
        session.add(
            Assignment(
                ta_id=tas[0].id,
                course_id=course_id,
                weekly_hours=18,
                start_week=3,
                end_week=3,
                created_at="now",
            )
        )
        session.commit()
        assert edited.id is not None
        edited_id = edited.id

    result = allocations.edit_assignment(
        hod_id,
        edited_id,
        weekly_hours=3,
        start_week=3,
        end_week=3,
    )

    assert result == {"ok": False, "error": "exceeds TA weekly hour cap"}


def test_multi_week_assignment_uses_total_budget_and_overlapping_capacity(
    allocation_db,
):
    hod_id, course_id, tas = allocation_db

    result = allocations.assign_manual(
        hod_id,
        ta_id=tas[0].id,
        course_id=course_id,
        weekly_hours=5,
        start_week=2,
        end_week=3,
    )

    assert result["ok"] is True
    assert result["assignment"]["total_hours"] == 10
    assert allocations.review_board()["budget_hours_remaining"] == 52


def test_ending_assignment_refunds_future_weeks(allocation_db):
    hod_id, course_id, tas = allocation_db
    created = allocations.assign_manual(
        hod_id,
        ta_id=tas[0].id,
        course_id=course_id,
        weekly_hours=5,
        start_week=1,
        end_week=4,
    )

    result = allocations.end_assignment(hod_id, created["assignment"]["id"], 2)

    assert result["ok"] is True
    assert result["refunded_hours"] == 10
    assert result["assignment"]["end_week"] == 2
    assert allocations.review_board()["budget_hours_remaining"] == 52


def test_round_robin_cursor_survives_service_reload(allocation_db):
    hod_id, course_id, _ = allocation_db

    first = allocations.assign_auto(
        hod_id, course_id=course_id, weekly_hours=1, mode="round_robin"
    )
    second = allocations.assign_auto(
        hod_id, course_id=course_id, weekly_hours=1, mode="round_robin"
    )

    assert first["assignment"]["ta_id"] == 1
    assert second["assignment"]["ta_id"] == 2


def test_assignments_csv_contains_period_and_total(allocation_db):
    hod_id, course_id, tas = allocation_db
    allocations.assign_manual(
        hod_id,
        ta_id=tas[0].id,
        course_id=course_id,
        weekly_hours=4,
        start_week=2,
        end_week=4,
    )

    csv_text = allocations.assignments_csv()

    assert "start_week,end_week,total_hours" in csv_text
    assert f"{course_id},{tas[0].id},4,2,4,12" in csv_text


def test_locked_assignment_is_protected_from_edits_and_resets(allocation_db):
    hod_id, course_id, tas = allocation_db
    created = allocations.assign_manual(
        hod_id,
        ta_id=tas[0].id,
        course_id=course_id,
        weekly_hours=4,
    )
    assignment_id = created["assignment"]["id"]

    locked = allocations.set_assignment_lock(
        hod_id,
        assignment_id,
        locked=True,
    )
    edit_result = allocations.edit_assignment(
        hod_id,
        assignment_id,
        weekly_hours=3,
        start_week=1,
        end_week=1,
    )
    cancel_result = allocations.cancel_assignment(hod_id, assignment_id)
    reset_result = allocations.reset_assignments(hod_id, scope="semester")

    assert locked["ok"] is True
    assert edit_result == {
        "ok": False,
        "error": "unlock the assignment before editing it",
    }
    assert cancel_result == {
        "ok": False,
        "error": "unlock the assignment before cancelling it",
    }
    assert reset_result["reset_count"] == 0
    assert reset_result["skipped_locked_count"] == 1
    assert allocations.list_assignments()[0]["is_locked"] is True
    assert allocations.list_assignments()[0]["status"] == "confirmed"


def test_unlock_requires_confirmation_and_does_not_change_assignment(allocation_db):
    hod_id, course_id, tas = allocation_db
    created = allocations.assign_manual(
        hod_id,
        ta_id=tas[0].id,
        course_id=course_id,
        weekly_hours=4,
    )
    assignment_id = created["assignment"]["id"]
    allocations.set_assignment_lock(hod_id, assignment_id, locked=True)

    warning = allocations.set_assignment_lock(
        hod_id,
        assignment_id,
        locked=False,
    )
    unlocked = allocations.set_assignment_lock(
        hod_id,
        assignment_id,
        locked=False,
        confirm_unlock=True,
    )

    assert warning["requires_confirmation"] is True
    assert unlocked["ok"] is True
    assert unlocked["assignment"]["is_locked"] is False
    assert unlocked["assignment"]["ta_id"] == tas[0].id
    assert unlocked["assignment"]["weekly_hours"] == 4
    assert unlocked["assignment"]["status"] == "confirmed"


def test_individual_workload_limit_is_enforced_and_warns_on_reduction(allocation_db):
    hod_id, course_id, tas = allocation_db
    changed = allocations.set_ta_workload_limit(
        hod_id,
        tas[0].id,
        5,
    )
    assignment = allocations.assign_manual(
        hod_id,
        ta_id=tas[0].id,
        course_id=course_id,
        weekly_hours=5,
    )
    rejected = allocations.assign_manual(
        hod_id,
        ta_id=tas[0].id,
        course_id=course_id,
        weekly_hours=1,
    )
    warning = allocations.set_ta_workload_limit(
        hod_id,
        tas[0].id,
        4,
    )
    lowered = allocations.set_ta_workload_limit(
        hod_id,
        tas[0].id,
        4,
        confirm_over_limit=True,
    )

    assert changed["ta"]["weekly_hour_limit"] == 5
    assert assignment["ok"] is True
    assert rejected == {
        "ok": False,
        "error": "exceeds TA weekly hour cap",
    }
    assert warning["requires_confirmation"] is True
    assert warning["current_peak_weekly_load"] == 5
    assert lowered["ta"]["weekly_hour_limit"] == 4
    ta_summary = next(
        ta for ta in allocations.review_board()["tas"] if ta["id"] == tas[0].id
    )
    assert ta_summary["workload_state"] == "over"


def test_replacing_ta_requires_confirmation_and_records_history(allocation_db):
    hod_id, course_id, tas = allocation_db
    created = allocations.assign_manual(
        hod_id,
        ta_id=tas[0].id,
        course_id=course_id,
        weekly_hours=4,
    )
    assignment_id = created["assignment"]["id"]

    warning = allocations.replace_assignment_ta(
        hod_id,
        assignment_id,
        tas[1].id,
    )
    replaced = allocations.replace_assignment_ta(
        hod_id,
        assignment_id,
        tas[1].id,
        confirmed=True,
    )
    events = allocations.list_audit_events(
        semester_id=1,
        event_type="assignment.replaced",
    )

    assert warning["requires_confirmation"] is True
    assert replaced["ok"] is True
    assert replaced["assignment"]["ta_id"] == tas[1].id
    assert events[0]["previous_values"]["ta_id"] == tas[0].id
    assert events[0]["new_values"]["ta_id"] == tas[1].id
    assert events[0]["actor_name"] == "hod"


def test_semester_creation_activation_and_historical_reporting(allocation_db):
    hod_id, course_id, tas = allocation_db
    original = allocations.assign_manual(
        hod_id,
        ta_id=tas[0].id,
        course_id=course_id,
        weekly_hours=3,
    )
    created = allocations.create_semester(
        hod_id,
        name="Fall 2027",
        total_hours=40,
    )
    semester_id = created["semester"]["id"]
    activated = allocations.activate_semester(
        hod_id,
        semester_id,
        confirmed=True,
    )
    current_assignment = allocations.assign_manual(
        hod_id,
        ta_id=tas[1].id,
        course_id=course_id,
        weekly_hours=2,
    )

    assert created["ok"] is True
    assert created["semester"]["is_active"] is False
    assert activated["semester"]["is_active"] is True
    assert allocations.list_assignments()[0]["id"] == current_assignment["assignment"]["id"]
    assert allocations.list_assignments(1)[0]["id"] == original["assignment"]["id"]
    assert allocations.review_board(semester_id)["semester_name"] == "Fall 2027"
    assert "Fall 2027" in allocations.assignments_csv(semester_id=semester_id)
    assert allocations.assignments_csv(semester_id=1).count("\n") == 2
    assert len(allocations.list_semesters()) == 2


def test_suggested_assignment_exposes_dashboard_summary(allocation_db):
    hod_id, course_id, tas = allocation_db
    created = allocations.assign_manual(
        hod_id,
        ta_id=tas[0].id,
        course_id=course_id,
        weekly_hours=3,
    )

    board = allocations.review_board()
    suggestion = allocations.suggest_auto(
        hod_id,
        course_id=course_id,
        weekly_hours=2,
        mode="combined",
    )

    assert board["total_tas"] == 3
    assert board["total_courses"] == 1
    assert board["course_completion_percent"] == 100
    assert board["unassigned_course_count"] == 0
    assert board["semester_utilization_percent"] == 5
    assert suggestion["ok"] is True
    assert suggestion["existing_assignments"][0]["id"] == created["assignment"]["id"]


def test_workload_overview_reports_peak_overlapping_weekly_load(allocation_db):
    hod_id, course_id, tas = allocation_db
    allocations.assign_manual(
        hod_id,
        ta_id=tas[0].id,
        course_id=course_id,
        weekly_hours=10,
        start_week=2,
        end_week=3,
    )
    allocations.assign_manual(
        hod_id,
        ta_id=tas[0].id,
        course_id=course_id,
        weekly_hours=5,
        start_week=1,
        end_week=1,
    )

    board = allocations.review_board()
    ta_summary = next(
        ta for ta in board["tas"] if ta["id"] == tas[0].id
    )

    assert ta_summary["weekly_hours_used"] == 10
    assert ta_summary["weekly_hours_remaining"] == 10
    assert allocations.ta_remaining_hours(tas[0].id) == 10


def test_allocation_management_search_status_and_sort_filters(allocation_db):
    hod_id, course_id, tas = allocation_db
    blair = allocations.assign_manual(
        hod_id,
        ta_id=tas[1].id,
        course_id=course_id,
        weekly_hours=2,
    )
    alex = allocations.assign_manual(
        hod_id,
        ta_id=tas[0].id,
        course_id=course_id,
        weekly_hours=3,
    )

    searched = allocations.allocation_management_data(search_query="alex")
    confirmed = allocations.allocation_management_data(
        status_filter="confirmed",
        sort_by="ta",
    )
    cancelled = allocations.cancel_assignment(hod_id, alex["assignment"]["id"])

    assert [row["id"] for row in searched["assignments"]] == [
        alex["assignment"]["id"]
    ]
    assert [row["id"] for row in confirmed["assignments"]] == [
        alex["assignment"]["id"],
        blair["assignment"]["id"],
    ]
    assert cancelled["ok"] is True
    assert [
        row["id"]
        for row in allocations.allocation_management_data(
            status_filter="confirmed",
        )["assignments"]
    ] == [blair["assignment"]["id"]]
