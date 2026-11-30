"""Manual and auto TA course assignment."""

from __future__ import annotations

import csv
import io
import json
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import or_
from sqlalchemy.exc import SQLAlchemyError
from sqlmodel import Session, select

from app.database import engine
from app.models.assignment import (
    ACTIVE_ASSIGNMENT_STATUSES,
    ASSIGNMENT_STATUSES,
    BUDGETED_ASSIGNMENT_STATUSES,
    EDITABLE_ASSIGNMENT_STATUSES,
    RESETTABLE_ASSIGNMENT_STATUSES,
    Assignment,
)
from app.models.audit_event import AuditEvent
from app.models.course import Course
from app.models.department import Department
from app.models.semester import Semester
from app.models.ta import TA_AVAILABILITY_STATUSES, Ta
from app.models.ta_experience import TaExperience
from app.models.user import User
from app.services.allocation_auth import get_user
from app.services.capacity_guard import CapacityGuard
from app.services.constants import WEEKLY_HOUR_CAP
from app.services.strategies import get_strategy


# recently edited
def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _record_audit(
    session: Session,
    *,
    actor_id: int | None,
    event_type: str,
    entity_type: str,
    entity_id: int | None,
    semester_id: int | None,
    previous_values: dict[str, Any] | None = None,
    new_values: dict[str, Any] | None = None,
    reason: str | None = None,
) -> None:
    session.add(
        AuditEvent(
            occurred_at=_now(),
            actor_id=actor_id,
            event_type=event_type,
            entity_type=entity_type,
            entity_id=entity_id,
            semester_id=semester_id,
            reason=reason,
            previous_values_json=(
                json.dumps(previous_values, sort_keys=True)
                if previous_values is not None
                else None
            ),
            new_values_json=(
                json.dumps(new_values, sort_keys=True)
                if new_values is not None
                else None
            ),
        )
    )


def _assignment_audit_values(row: Assignment) -> dict[str, Any]:
    return {
        "ta_id": row.ta_id,
        "course_id": row.course_id,
        "weekly_hours": row.weekly_hours,
        "start_week": row.start_week,
        "end_week": row.end_week,
        "status": row.status,
        "assignment_source": row.assignment_source,
        "is_locked": row.is_locked,
    }


def list_tas() -> list[dict[str, Any]]:
    with Session(engine) as session:
        rows = session.exec(select(Ta).order_by(Ta.id)).all()
        return [r.model_dump() for r in rows]


def list_courses() -> list[dict[str, Any]]:
    with Session(engine) as session:
        rows = session.exec(select(Course).order_by(Course.id)).all()
        return [r.model_dump() for r in rows]


def list_assignments(semester_id: int | None = None) -> list[dict[str, Any]]:
    with Session(engine) as session:
        semester = _selected_semester(session, semester_id)
        if semester is None or semester.id is None:
            raise RuntimeError("semester not found")
        rows = session.exec(
            select(Assignment)
            .where(Assignment.semester_id == semester.id)
            .order_by(Assignment.id)
        ).all()
        return [_assignment_dict(r) for r in rows]


def _assignment_dict(row: Assignment) -> dict[str, Any]:
    data = row.model_dump()
    data["total_hours"] = row.weekly_hours * (row.end_week - row.start_week + 1)
    return data


def _load_by_ta(
    session: Session,
    *,
    semester_id: int,
    start_week: int = 1,
    end_week: int = 1,
) -> dict[int, int]:
    assignments = session.exec(
        select(Assignment).where(
            Assignment.semester_id == semester_id,
            Assignment.status.in_(ACTIVE_ASSIGNMENT_STATUSES),
        )
    ).all()
    load: dict[int, int] = {}
    for assignment in assignments:
        if assignment.start_week <= end_week and assignment.end_week >= start_week:
            load[assignment.ta_id] = load.get(assignment.ta_id, 0) + assignment.weekly_hours
    return load


def _active_semester(session: Session) -> Semester | None:
    semesters = session.exec(
        select(Semester).where(Semester.is_active).order_by(Semester.id)
    ).all()
    if len(semesters) > 1:
        raise RuntimeError("multiple active semesters are configured")
    return semesters[0] if semesters else None


def _selected_semester(
    session: Session,
    semester_id: int | None,
) -> Semester | None:
    return (
        _active_semester(session)
        if semester_id is None
        else session.get(Semester, semester_id)
    )


def list_semesters() -> list[dict[str, Any]]:
    with Session(engine) as session:
        rows = session.exec(select(Semester).order_by(Semester.id.desc())).all()
        return [row.model_dump() for row in rows]


def _semester_hours_allocated(session: Session, semester_id: int) -> int:
    assignments = session.exec(
        select(Assignment).where(
            Assignment.semester_id == semester_id,
            Assignment.status.in_(BUDGETED_ASSIGNMENT_STATUSES),
        )
    ).all()
    return sum(
        assignment.weekly_hours
        * (assignment.end_week - assignment.start_week + 1)
        for assignment in assignments
    )


def _experience_set(session: Session) -> set[tuple[int, int]]:
    rows = session.exec(select(TaExperience.ta_id, TaExperience.course_id)).all()
    return {(ta_id, course_id) for ta_id, course_id in rows}


def _budget_remaining(session: Session, semester: Semester) -> int:
    if semester.id is None:
        raise RuntimeError("active semester has no ID")
    return semester.total_allocation_hours - _semester_hours_allocated(
        session,
        semester.id,
    )


def _semester_usage(total_hours: int, allocated_hours: int) -> dict[str, Any]:
    utilization = (
        round(allocated_hours / total_hours * 100)
        if total_hours > 0
        else 100 if allocated_hours > 0 else 0
    )
    warning = (
        "exhausted"
        if utilization >= 100
        else "high"
        if utilization >= 90
        else "approaching"
        if utilization >= 75
        else None
    )
    return {
        "semester_utilization_percent": utilization,
        "semester_warning": warning,
    }


def _workload_state(used_hours: int, weekly_limit: int) -> dict[str, Any]:
    utilization = (
        round(used_hours / weekly_limit * 100)
        if weekly_limit > 0
        else 100
    )
    state = (
        "over"
        if used_hours > weekly_limit
        else "full"
        if used_hours == weekly_limit
        else "near"
        if utilization >= 75
        else "available"
    )
    return {
        "workload_utilization_percent": utilization,
        "workload_state": state,
    }


# recently edited
def _request_validation_error(
    hours: int,
    budget_remaining: int | None,
    *,
    start_week: int = 1,
    end_week: int = 1,
) -> str | None:
    try:
        if start_week < 1 or end_week < start_week:
            raise ValueError("invalid assignment week range")
        total_hours = hours * (end_week - start_week + 1)
        CapacityGuard.validate_request(
            hours=total_hours,
            budget_remaining=(
                total_hours if budget_remaining is None else budget_remaining
            ),
        )
        if hours <= 0:
            raise ValueError("hours must be positive")
    except ValueError as exc:
        return str(exc)
    return None


# recently edited
def _ta_capacity(
    ta_id: int,
    load_by_ta: dict[int, int],
    weekly_hour_limit: int = WEEKLY_HOUR_CAP,
) -> tuple[int, int]:
    used = load_by_ta.get(ta_id, 0)
    return used, weekly_hour_limit - used


# recently edited
def _persist_assignment(
    session: Session,
    *,
    ta_id: int,
    course_id: int,
    weekly_hours: int,
    start_week: int,
    end_week: int,
    semester_id: int,
    actor_id: int,
    assignment_source: str = "manual",
    audit_event_type: str | None = None,
    audit_details: dict[str, Any] | None = None,
) -> Assignment:
    current_load = _load_by_ta(
        session,
        semester_id=semester_id,
        start_week=start_week,
        end_week=end_week,
    ).get(ta_id, 0)
    ta = session.get(Ta, ta_id)
    if ta is None:
        raise ValueError("TA not found")
    CapacityGuard.validate_ta(
        current_load=current_load,
        hours=weekly_hours,
        weekly_limit=ta.weekly_hour_limit,
    )

    row = Assignment(
        ta_id=ta_id,
        course_id=course_id,
        semester_id=semester_id,
        assignment_source=assignment_source,
        weekly_hours=weekly_hours,
        start_week=start_week,
        end_week=end_week,
        status="confirmed",
        created_at=_now(),
    )
    session.add(row)
    try:
        session.flush()
        _record_audit(
            session,
            actor_id=actor_id,
            event_type=audit_event_type
            or (
                "assignment.automatically_created"
                if assignment_source == "automatic"
                else "assignment.created"
            ),
            entity_type="assignment",
            entity_id=row.id,
            semester_id=semester_id,
            new_values={
                **_assignment_audit_values(row),
                **(audit_details or {}),
            },
        )
        session.commit()
        session.refresh(row)
    except (SQLAlchemyError, RuntimeError):
        session.rollback()
        raise
    return row


def ta_remaining_hours(ta_id: int) -> int:
    with Session(engine) as session:
        semester = _active_semester(session)
        if semester is None or semester.id is None:
            raise RuntimeError("active semester not found")
        ta = session.get(Ta, ta_id)
        used = _peak_weekly_load(
            session,
            semester_id=semester.id,
            ta_id=ta_id,
        )
        _, remaining = _ta_capacity(
            ta_id,
            {ta_id: used},
            ta.weekly_hour_limit if ta is not None else WEEKLY_HOUR_CAP,
        )
    return remaining


def personal_dashboard(email: str, fallback_name: str) -> dict[str, Any]:
    with Session(engine) as session:
        ta = session.exec(select(Ta).where(Ta.email == email)).first()
        if ta is None:
            return {
                "display_name": fallback_name,
                "assigned_courses": [],
                "prior_experience_courses": [],
                "weekly_hours_remaining": WEEKLY_HOUR_CAP,
                "weekly_hour_limit": WEEKLY_HOUR_CAP,
            }

        semester = _active_semester(session)
        if semester is None or semester.id is None:
            raise RuntimeError("active semester not found")
        rows = session.exec(
            select(Assignment, Course)
            .join(Course, Assignment.course_id == Course.id)
            .where(
                Assignment.ta_id == ta.id,
                Assignment.semester_id == semester.id,
                Assignment.status.in_(ACTIVE_ASSIGNMENT_STATUSES),
            )
            .order_by(Course.code, Assignment.id)
        ).all()
        course_hours: dict[str, dict[str, Any]] = {}
        for assignment, course in rows:
            item = course_hours.setdefault(
                course.code,
                {
                    "code": course.code,
                    "title": course.title,
                    "weekly_hours": 0,
                },
            )
            item["weekly_hours"] += assignment.weekly_hours

        experience_course_ids = {
            course_id for ta_id, course_id in _experience_set(session) if ta_id == ta.id
        }
        experience_courses = (
            session.exec(
                select(Course)
                .where(Course.id.in_(experience_course_ids))
                .order_by(Course.code)
            ).all()
            if experience_course_ids
            else []
        )
        current_peak = _peak_weekly_load(
            session,
            semester_id=semester.id,
            ta_id=ta.id,
        )
        _, remaining = _ta_capacity(
            ta.id,
            {ta.id: current_peak},
            ta.weekly_hour_limit,
        )
        return {
            "display_name": ta.name,
            "assigned_courses": list(course_hours.values()),
            "prior_experience_courses": [
                {"code": course.code, "title": course.title}
                for course in experience_courses
            ],
            "weekly_hours_remaining": remaining,
            "weekly_hour_limit": ta.weekly_hour_limit,
        }


# recently edited
def allocation_management_data(
    *,
    semester_id: int | None = None,
    search_query: str = "",
    status_filter: str = "",
    sort_by: str = "id",
) -> dict[str, Any]:
    with Session(engine) as session:
        tas = [ta.model_dump() for ta in session.exec(select(Ta).order_by(Ta.id)).all()]
        courses = [
            course.model_dump()
            for course in session.exec(select(Course).order_by(Course.id)).all()
        ]
        department = session.get(Department, 1)
        if department is None:
            raise RuntimeError("department not found")
        active_semester = _active_semester(session)
        semester = _selected_semester(session, semester_id)
        if semester is None or semester.id is None:
            raise RuntimeError("semester not found")
        assignments = session.exec(
            select(Assignment)
            .where(Assignment.semester_id == semester.id)
            .order_by(Assignment.id)
        ).all()

        experience = _experience_set(session)
        load = {
            ta["id"]: _peak_weekly_load(
                session,
                semester_id=semester.id,
                ta_id=ta["id"],
            )
            for ta in tas
        }
        ta_names = {ta["id"]: ta["name"] for ta in tas}
        course_codes = {course["id"]: course["code"] for course in courses}
        normalized_query = search_query.strip().casefold()
        assignments = [
            row
            for row in assignments
            if (not status_filter or row.status == status_filter)
            and (
                not normalized_query
                or normalized_query
                in " ".join(
                    (
                        ta_names.get(row.ta_id, ""),
                        course_codes.get(row.course_id, ""),
                        str(row.weekly_hours),
                        row.status,
                    )
                ).casefold()
            )
        ]
        sort_keys = {
            "id": lambda row: row.id or 0,
            "ta": lambda row: ta_names.get(row.ta_id, "").casefold(),
            "course": lambda row: course_codes.get(row.course_id, "").casefold(),
            "weekly_hours": lambda row: row.weekly_hours,
            "status": lambda row: row.status,
        }
        assignments.sort(key=sort_keys.get(sort_by, sort_keys["id"]))
        replacement_candidates: dict[int, list[dict[str, Any]]] = {}
        for assignment in assignments:
            if (
                assignment.id is None
                or assignment.status != "confirmed"
                or assignment.is_locked
            ):
                continue
            interval_load = _load_by_ta(
                session,
                semester_id=semester.id,
                start_week=assignment.start_week,
                end_week=assignment.end_week,
            )
            eligible = CapacityGuard.eligible_candidates(
                tas,
                interval_load,
                assignment.weekly_hours,
            )
            eligible = [
                candidate
                for candidate in eligible
                if candidate["id"] != assignment.ta_id
            ]
            ranked = get_strategy("combined").rank(
                eligible,
                course_id=assignment.course_id,
                experience_pairs=experience,
                load_by_ta=interval_load,
            )
            replacement_candidates[assignment.id] = [
                {
                    **candidate,
                    "rank_position": rank,
                    "weekly_hours_used": interval_load.get(candidate["id"], 0),
                    "weekly_hours_remaining": (
                        candidate["weekly_hour_limit"]
                        - interval_load.get(candidate["id"], 0)
                    ),
                    "prior_experience": (
                        candidate["id"],
                        assignment.course_id,
                    )
                    in experience,
                }
                for rank, candidate in enumerate(ranked, start=1)
            ]
        ta_rows = []
        for ta in tas:
            used, remaining = _ta_capacity(
                ta["id"],
                load,
                ta["weekly_hour_limit"],
            )
            workload = _workload_state(used, ta["weekly_hour_limit"])
            prior_experience_courses = [
                course for course in courses if (ta["id"], course["id"]) in experience
            ]
            ta_rows.append(
                {
                    **ta,
                    "weekly_hours_used": used,
                    "weekly_hours_remaining": remaining,
                    **workload,
                    "prior_experience_courses": prior_experience_courses,
                }
            )

        allocated_hours = _semester_hours_allocated(session, semester.id)
        audit_events = list_audit_events(
            limit=30,
            semester_id=semester.id,
        )
        return {
            "tas": ta_rows,
            "courses": courses,
            "assignments": [_assignment_dict(row) for row in assignments],
            "replacement_candidates": replacement_candidates,
            "semesters": [
                row.model_dump()
                for row in session.exec(
                    select(Semester).order_by(Semester.id.desc())
                ).all()
            ],
            "selected_semester_id": semester.id,
            "is_active_semester": (
                active_semester is not None
                and active_semester.id == semester.id
            ),
            "search_query": search_query,
            "status_filter": status_filter,
            "sort_by": sort_by,
            "audit_events": audit_events,
            "semester_name": semester.name,
            "semester_total_hours": semester.total_allocation_hours,
            "semester_hours_allocated": allocated_hours,
            "budget_hours_remaining": _budget_remaining(session, semester),
            **_semester_usage(semester.total_allocation_hours, allocated_hours),
            "weekly_hour_cap": WEEKLY_HOUR_CAP,
            "editable_assignment_statuses": EDITABLE_ASSIGNMENT_STATUSES,
            "ta_availability_statuses": TA_AVAILABILITY_STATUSES,
        }


# recently edited
def highlight_candidates(course_id: int) -> list[dict[str, Any]]:
    """Soft preference view — experienced flagged for HOD."""
    with Session(engine) as session:
        course = session.get(Course, course_id)
        if course is None:
            return []
        semester = _active_semester(session)
        if semester is None or semester.id is None:
            raise RuntimeError("active semester not found")
        exp = _experience_set(session)
        tas = [t.model_dump() for t in session.exec(select(Ta).order_by(Ta.id)).all()]
        load = {
            ta["id"]: _peak_weekly_load(
                session,
                semester_id=semester.id,
                ta_id=ta["id"],
            )
            for ta in tas
        }
    out = []
    for t in tas:
        used, remaining = _ta_capacity(
            t["id"],
            load,
            t["weekly_hour_limit"],
        )
        out.append(
            {
                **t,
                "prior_experience": (t["id"], course_id) in exp,
                "weekly_hours_used": used,
                "weekly_hours_remaining": remaining,
            }
        )
    return out


# recently edited
def assign_manual(
    hod_id: int,
    *,
    ta_id: int,
    course_id: int,
    weekly_hours: int,
    start_week: int = 1,
    end_week: int = 1,
) -> dict[str, Any]:
    user = get_user(hod_id)
    if not user or user["role"] not in {"hod", "admin"}:
        return {"ok": False, "error": "hod or admin only"}

    with Session(engine) as session:
        ta = session.get(Ta, ta_id)
        course = session.get(Course, course_id)
        if not ta or not course:
            return {"ok": False, "error": "ta or course not found"}

        department = session.get(Department, 1)
        if department is None:
            return {"ok": False, "error": "department not found"}
        semester = _active_semester(session)
        if semester is None or semester.id is None:
            return {"ok": False, "error": "active semester not found"}
        if ta.availability_status != "available":
            return {"ok": False, "error": "TA is unavailable for new assignments"}

        request_error = _request_validation_error(
            weekly_hours,
            _budget_remaining(session, semester),
            start_week=start_week,
            end_week=end_week,
        )
        if request_error:
            return {"ok": False, "error": request_error}

        try:
            row = _persist_assignment(
                session,
                ta_id=ta_id,
                course_id=course_id,
                weekly_hours=weekly_hours,
                start_week=start_week,
                end_week=end_week,
                semester_id=semester.id,
                actor_id=hod_id,
            )
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        except (SQLAlchemyError, RuntimeError):
            return {"ok": False, "error": "allocation could not be persisted"}
        assignment = _assignment_dict(row)

    return {
        "ok": True,
        "assignment": assignment,
        "over_cap": False,
        "over_budget": False,
    }


# recently edited
def assign_auto(
    hod_id: int,
    *,
    course_id: int,
    weekly_hours: int,
    mode: str,
    start_week: int = 1,
    end_week: int = 1,
    selected_ta_id: int | None = None,
) -> dict[str, Any]:
    user = get_user(hod_id)
    if not user or user["role"] not in {"hod", "admin"}:
        return {"ok": False, "error": "hod or admin only"}

    if weekly_hours <= 0:
        return {"ok": False, "error": "hours must be positive"}

    try:
        strategy = get_strategy(mode)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}

    with Session(engine) as session:
        course_row = session.get(Course, course_id)
        if course_row is None:
            return {"ok": False, "error": "course not found"}
        department = session.get(Department, 1)
        if department is None:
            return {"ok": False, "error": "department not found"}
        semester = _active_semester(session)
        if semester is None or semester.id is None:
            return {"ok": False, "error": "active semester not found"}
        budget = _budget_remaining(session, semester)

        request_error = _request_validation_error(
            weekly_hours,
            budget,
            start_week=start_week,
            end_week=end_week,
        )
        if request_error:
            return {"ok": False, "error": request_error}

        tas = [t.model_dump() for t in session.exec(select(Ta).order_by(Ta.id)).all()]
        experience = _experience_set(session)
        load = _load_by_ta(
            session,
            semester_id=semester.id,
            start_week=start_week,
            end_week=end_week,
        )
        eligible_tas = CapacityGuard.eligible_candidates(
            tas=tas,
            load_by_ta=load,
            hours=weekly_hours,
        )
        if not eligible_tas:
            return {"ok": False, "error": "no TAs have sufficient weekly capacity"}

        ranked_tas = strategy.rank(
            eligible_tas,
            course_id=course_id,
            experience_pairs=experience,
            load_by_ta=load,
        )
        if not ranked_tas:
            return {"ok": False, "error": "no eligible TAs"}

        next_cursor = None
        next_ranked_tas = ranked_tas
        if mode == "round_robin":
            cursor = int(department.round_robin_cursor) % len(ranked_tas)
            next_ranked_tas = ranked_tas[cursor:] + ranked_tas[:cursor]
            next_cursor = cursor + 1
        selected_ta = (
            next(
                (ta for ta in next_ranked_tas if ta["id"] == selected_ta_id),
                None,
            )
            if selected_ta_id is not None
            else next_ranked_tas[0]
        )
        if selected_ta is None:
            return {
                "ok": False,
                "error": "selected TA is not eligible for this assignment",
            }

        ta_id = int(selected_ta["id"])
        current_load = load.get(ta_id, 0)
        rank_position = next_ranked_tas.index(selected_ta) + 1
        manual_override = rank_position > 1
        try:
            row = _persist_assignment(
                session,
                ta_id=ta_id,
                course_id=course_id,
                weekly_hours=weekly_hours,
                start_week=start_week,
                end_week=end_week,
                semester_id=semester.id,
                actor_id=hod_id,
                assignment_source="automatic",
                audit_event_type=(
                    "assignment.manual_ranking_override"
                    if manual_override
                    else None
                ),
                audit_details={
                    "mode": mode,
                    "rank_position": rank_position,
                    "manual_override": manual_override,
                    "ranked_ta_ids": [int(ta["id"]) for ta in next_ranked_tas],
                },
            )
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        except (SQLAlchemyError, RuntimeError):
            return {"ok": False, "error": "allocation could not be persisted"}
        assignment = _assignment_dict(row)

    if next_cursor is not None:
        with Session(engine) as session:
            department = session.get(Department, 1)
            if department is not None:
                department.round_robin_cursor = next_cursor
                session.add(department)
                session.commit()

    pick = {
        "ok": True,
        "ta_id": ta_id,
        "mode": mode,
        "reason": (
            "prior course experience"
            if (ta_id, course_id) in experience
            else "eligible candidate"
        ),
        "projected_load": current_load + weekly_hours,
        "cap": int(selected_ta["weekly_hour_limit"]),
        "explanation": (
            f"{selected_ta.get('name', 'TA')} ranked {rank_position} for "
            f"{selected_ta['weekly_hour_limit']}-hour weekly capacity"
            + (
                " and relevant course experience"
                if (ta_id, course_id) in experience
                else f" with {current_load} hours already assigned"
            )
        ),
        "rank_position": rank_position,
        "manual_override": manual_override,
    }
    if next_cursor is not None:
        pick["next_cursor"] = next_cursor

    return {
        "ok": True,
        "assignment": assignment,
        "auto": pick,
        "over_cap": False,
        "over_budget": False,
    }


def suggest_auto(
    hod_id: int,
    *,
    course_id: int,
    weekly_hours: int,
    mode: str,
    start_week: int = 1,
    end_week: int = 1,
) -> dict[str, Any]:
    """Return ranked eligible candidates without changing database state."""
    user = get_user(hod_id)
    if not user or user["role"] not in {"hod", "admin"}:
        return {"ok": False, "error": "hod or admin only"}
    try:
        strategy = get_strategy(mode)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}

    with Session(engine) as session:
        course = session.get(Course, course_id)
        department = session.get(Department, 1)
        if course is None:
            return {"ok": False, "error": "course not found"}
        if department is None:
            return {"ok": False, "error": "department not found"}
        semester = _active_semester(session)
        if semester is None or semester.id is None:
            return {"ok": False, "error": "active semester not found"}
        error = _request_validation_error(
            weekly_hours,
            _budget_remaining(session, semester),
            start_week=start_week,
            end_week=end_week,
        )
        if error:
            return {"ok": False, "error": error}
        tas = [t.model_dump() for t in session.exec(select(Ta).order_by(Ta.id)).all()]
        load = _load_by_ta(
            session,
            semester_id=semester.id,
            start_week=start_week,
            end_week=end_week,
        )
        eligible = CapacityGuard.eligible_candidates(tas, load, weekly_hours)
        ranked = strategy.rank(
            eligible,
            course_id=course_id,
            experience_pairs=_experience_set(session),
            load_by_ta=load,
        )
        if mode == "round_robin" and ranked:
            cursor = int(department.round_robin_cursor) % len(ranked)
            ranked = ranked[cursor:] + ranked[:cursor]
        if not ranked:
            return {"ok": False, "error": "no TAs have sufficient weekly capacity"}
        experienced = _experience_set(session)
        existing_assignments = [
            _assignment_dict(row)
            for row in session.exec(
                select(Assignment).where(
                    Assignment.semester_id == semester.id,
                    Assignment.course_id == course_id,
                    Assignment.status.in_(ACTIVE_ASSIGNMENT_STATUSES),
                )
            ).all()
        ]
        suggestions = [
            {
                **ta,
                "reason": (
                    "prior course experience"
                    if (ta["id"], course_id) in experienced
                    else {
                        "least_loaded": "lowest eligible weekly workload",
                        "balanced": "lowest relative weekly workload",
                        "availability_first": "greatest remaining weekly capacity",
                        "combined": "combined experience and workload score",
                    }.get(mode, "next eligible candidate")
                ),
                "weekly_hours_used": load.get(ta["id"], 0),
                "weekly_hours_remaining": (
                    ta["weekly_hour_limit"] - load.get(ta["id"], 0)
                ),
                "rank_position": rank_position,
            }
            for rank_position, ta in enumerate(ranked, start=1)
        ]
    return {
        "ok": True,
        "mode": mode,
        "course_id": course_id,
        "weekly_hours": weekly_hours,
        "start_week": start_week,
        "end_week": end_week,
        "suggestions": suggestions,
        "existing_assignments": existing_assignments,
    }


# recently edited
def review_board(semester_id: int | None = None) -> dict[str, Any]:
    with Session(engine) as session:
        active_semester = _active_semester(session)
        semester = _selected_semester(session, semester_id)
        if semester is None or semester.id is None:
            raise RuntimeError("semester not found")
        courses = [c.model_dump() for c in session.exec(select(Course)).all()]
        assignment_rows = session.exec(
            select(Assignment)
            .where(Assignment.semester_id == semester.id)
            .order_by(Assignment.id)
        ).all()
        assignments = [_assignment_dict(a) for a in assignment_rows]
        tas = [t.model_dump() for t in session.exec(select(Ta)).all()]
        load = {
            ta["id"]: _peak_weekly_load(
                session,
                semester_id=semester.id,
                ta_id=ta["id"],
            )
            for ta in tas
        }
        allocated_hours = _semester_hours_allocated(session, semester.id)
        budget = semester.total_allocation_hours - allocated_hours
    ta_view = []
    for ta in tas:
        used, remaining = _ta_capacity(
            ta["id"],
            load,
            ta["weekly_hour_limit"],
        )
        ta_view.append(
            {
                **ta,
                "weekly_hours_used": used,
                "weekly_hours_remaining": remaining,
                **_workload_state(used, ta["weekly_hour_limit"]),
            }
        )
    course_totals: dict[int, dict[str, Any]] = {}
    ta_totals: dict[int, dict[str, Any]] = {}
    ta_names = {ta["id"]: ta["name"] for ta in ta_view}
    for assignment in assignments:
        if assignment["status"] not in BUDGETED_ASSIGNMENT_STATUSES:
            continue
        course = next((item for item in courses if item["id"] == assignment["course_id"]), None)
        course_name = course["code"] if course else str(assignment["course_id"])
        course_item = course_totals.setdefault(
            assignment["course_id"],
            {"course_id": assignment["course_id"], "course": course_name, "total_hours": 0},
        )
        course_item["total_hours"] += assignment["total_hours"]
        ta_item = ta_totals.setdefault(
            assignment["ta_id"],
            {
                "ta_id": assignment["ta_id"],
                "ta": ta_names.get(assignment["ta_id"], f"TA {assignment['ta_id']}"),
                "total_hours": 0,
            },
        )
        ta_item["total_hours"] += assignment["total_hours"]
    allocated_course_ids = {
        row["course_id"]
        for row in assignments
        if row["status"] in BUDGETED_ASSIGNMENT_STATUSES
    }
    active_assignment_count = sum(
        row["status"] == "confirmed" for row in assignments
    )
    completed_assignment_count = sum(
        row["status"] == "completed" for row in assignments
    )
    unassigned_course_count = sum(
        course["id"] not in allocated_course_ids for course in courses
    )
    course_completion_percent = (
        round((len(courses) - unassigned_course_count) / len(courses) * 100)
        if courses
        else 0
    )
    at_capacity_ta_count = sum(
        ta["weekly_hours_used"] >= ta["weekly_hour_limit"] for ta in ta_view
    )
    return {
        "courses": courses,
        "assignments": assignments,
        "tas": ta_view,
        "course_totals": list(course_totals.values()),
        "ta_totals": list(ta_totals.values()),
        "semester_total_hours": semester.total_allocation_hours,
        "semester_name": semester.name,
        "semester_id": semester.id,
        "is_active_semester": (
            active_semester is not None and active_semester.id == semester.id
        ),
        "semesters": list_semesters(),
        "semester_hours_allocated": allocated_hours,
        "budget_hours_remaining": budget,
        **_semester_usage(semester.total_allocation_hours, allocated_hours),
        "total_tas": len(ta_view),
        "total_courses": len(courses),
        "active_assignment_count": active_assignment_count,
        "completed_assignment_count": completed_assignment_count,
        "unassigned_course_count": unassigned_course_count,
        "course_completion_percent": course_completion_percent,
        "at_capacity_ta_count": at_capacity_ta_count,
        "weekly_hour_cap": WEEKLY_HOUR_CAP,
    }


def edit_assignment(
    hod_id: int,
    assignment_id: int,
    *,
    weekly_hours: int,
    start_week: int,
    end_week: int,
    ta_id: int | None = None,
    course_id: int | None = None,
    status: str | None = None,
    confirm_replacement: bool = False,
) -> dict[str, Any]:
    user = get_user(hod_id)
    if not user or user["role"] not in {"hod", "admin"}:
        return {"ok": False, "error": "hod or admin only"}
    with Session(engine) as session:
        row = session.get(Assignment, assignment_id)
        department = session.get(Department, 1)
        if row is None:
            return {"ok": False, "error": "assignment not found"}
        if department is None:
            return {"ok": False, "error": "department not found"}
        semester = _active_semester(session)
        if semester is None or semester.id is None:
            return {"ok": False, "error": "active semester not found"}
        if row.semester_id != semester.id:
            return {"ok": False, "error": "assignment is not in the active semester"}
        if row.is_locked:
            return {"ok": False, "error": "unlock the assignment before editing it"}
        if row.status not in EDITABLE_ASSIGNMENT_STATUSES:
            return {"ok": False, "error": "assignment status cannot be edited"}

        updated_status = row.status if status is None else status
        if updated_status not in ASSIGNMENT_STATUSES:
            return {"ok": False, "error": "invalid assignment status"}
        if updated_status == "cancelled":
            return {"ok": False, "error": "use cancellation to cancel an assignment"}
        if updated_status == "completed" and row.status != "confirmed":
            return {"ok": False, "error": "only confirmed assignments can be completed"}

        updated_ta_id = row.ta_id if ta_id is None else ta_id
        if updated_ta_id != row.ta_id and not confirm_replacement:
            return {
                "ok": False,
                "requires_confirmation": True,
                "error": "confirm replacing the assigned TA",
                "previous_ta_id": row.ta_id,
                "replacement_ta_id": updated_ta_id,
            }
        updated_course_id = row.course_id if course_id is None else course_id
        updated_ta = session.get(Ta, updated_ta_id)
        updated_course = session.get(Course, updated_course_id)
        if updated_ta is None or updated_course is None:
            return {"ok": False, "error": "ta or course not found"}

        old_cost = row.weekly_hours * (row.end_week - row.start_week + 1)
        available_budget = _budget_remaining(session, semester)
        if row.status in BUDGETED_ASSIGNMENT_STATUSES:
            available_budget += old_cost
        error = _request_validation_error(
            weekly_hours,
            (
                available_budget
                if updated_status in BUDGETED_ASSIGNMENT_STATUSES
                else None
            ),
            start_week=start_week,
            end_week=end_week,
        )
        if error:
            return {"ok": False, "error": error}

        if updated_status == "confirmed":
            if (
                updated_ta.availability_status != "available"
                and (row.status != "confirmed" or updated_ta_id != row.ta_id)
            ):
                return {
                    "ok": False,
                    "error": "TA is unavailable for new assignments",
                }
            load = _load_by_ta(
                session,
                semester_id=semester.id,
                start_week=start_week,
                end_week=end_week,
            )
            if (
                row.status in ACTIVE_ASSIGNMENT_STATUSES
                and updated_ta_id == row.ta_id
                and row.start_week <= end_week
                and row.end_week >= start_week
            ):
                load[updated_ta_id] = max(
                    0,
                    load.get(updated_ta_id, 0) - row.weekly_hours,
                )
            try:
                CapacityGuard.validate_ta(
                    load.get(updated_ta_id, 0),
                    weekly_hours,
                    updated_ta.weekly_hour_limit,
                )
            except ValueError as exc:
                return {"ok": False, "error": str(exc)}

        previous_values = _assignment_audit_values(row)
        row.ta_id = updated_ta_id
        row.course_id = updated_course_id
        row.weekly_hours = weekly_hours
        row.start_week = start_week
        row.end_week = end_week
        row.status = updated_status
        row.assignment_source = "manual"
        session.add(row)
        _record_audit(
            session,
            actor_id=hod_id,
            event_type=(
                "assignment.replaced"
                if updated_ta_id != previous_values["ta_id"]
                else "assignment.edited"
            ),
            entity_type="assignment",
            entity_id=row.id,
            semester_id=semester.id,
            previous_values=previous_values,
            new_values=_assignment_audit_values(row),
        )
        session.commit()
        session.refresh(row)
        return {
            "ok": True,
            "assignment": _assignment_dict(row),
            "budget_hours_remaining": _budget_remaining(session, semester),
        }


def replace_assignment_ta(
    hod_id: int,
    assignment_id: int,
    replacement_ta_id: int,
    *,
    confirmed: bool = False,
) -> dict[str, Any]:
    if not confirmed:
        return {
            "ok": False,
            "requires_confirmation": True,
            "error": "confirm replacing the assigned TA",
        }
    with Session(engine) as session:
        row = session.get(Assignment, assignment_id)
        if row is None:
            return {"ok": False, "error": "assignment not found"}
    return edit_assignment(
        hod_id,
        assignment_id,
        weekly_hours=row.weekly_hours,
        start_week=row.start_week,
        end_week=row.end_week,
        ta_id=replacement_ta_id,
        course_id=row.course_id,
        confirm_replacement=True,
    )


def end_assignment(hod_id: int, assignment_id: int, end_week: int) -> dict[str, Any]:
    user = get_user(hod_id)
    if not user or user["role"] not in {"hod", "admin"}:
        return {"ok": False, "error": "hod or admin only"}
    with Session(engine) as session:
        row = session.get(Assignment, assignment_id)
        department = session.get(Department, 1)
        if row is None:
            return {"ok": False, "error": "assignment not found"}
        if department is None:
            return {"ok": False, "error": "department not found"}
        semester = _active_semester(session)
        if semester is None or semester.id is None:
            return {"ok": False, "error": "active semester not found"}
        if row.semester_id != semester.id:
            return {"ok": False, "error": "assignment is not in the active semester"}
        if row.is_locked:
            return {"ok": False, "error": "unlock the assignment before ending it"}
        if row.status not in ACTIVE_ASSIGNMENT_STATUSES:
            return {"ok": False, "error": "only active assignments can be ended"}
        if end_week < row.start_week or end_week > row.end_week:
            return {"ok": False, "error": "invalid assignment end week"}
        refund = row.weekly_hours * (row.end_week - end_week)
        previous_values = _assignment_audit_values(row)
        row.end_week = end_week
        session.add(row)
        _record_audit(
            session,
            actor_id=hod_id,
            event_type="assignment.ended",
            entity_type="assignment",
            entity_id=row.id,
            semester_id=semester.id,
            previous_values=previous_values,
            new_values=_assignment_audit_values(row),
        )
        session.commit()
        session.refresh(row)
        return {"ok": True, "assignment": _assignment_dict(row), "refunded_hours": refund}


def cancel_assignment(
    hod_id: int,
    assignment_id: int,
    *,
    reason: str | None = None,
) -> dict[str, Any]:
    user = get_user(hod_id)
    if not user or user["role"] not in {"hod", "admin"}:
        return {"ok": False, "error": "hod or admin only"}
    normalized_reason = reason.strip() if reason and reason.strip() else None
    if normalized_reason is not None and len(normalized_reason) > 500:
        return {"ok": False, "error": "cancellation reason must be 500 characters or fewer"}

    with Session(engine) as session:
        row = session.get(Assignment, assignment_id)
        if row is None:
            return {"ok": False, "error": "assignment not found"}
        semester = _active_semester(session)
        if semester is None or semester.id is None:
            return {"ok": False, "error": "active semester not found"}
        if row.semester_id != semester.id:
            return {"ok": False, "error": "assignment is not in the active semester"}
        if row.status == "cancelled":
            return {"ok": False, "error": "assignment is already cancelled"}
        if row.status not in RESETTABLE_ASSIGNMENT_STATUSES:
            return {"ok": False, "error": "only draft or confirmed assignments can be cancelled"}
        if row.is_locked:
            return {"ok": False, "error": "unlock the assignment before cancelling it"}

        released_hours = (
            row.weekly_hours * (row.end_week - row.start_week + 1)
            if row.status in BUDGETED_ASSIGNMENT_STATUSES
            else 0
        )
        previous_values = _assignment_audit_values(row)
        row.status = "cancelled"
        row.cancelled_at = _now()
        row.cancelled_by = hod_id
        row.cancellation_reason = normalized_reason
        session.add(row)
        _record_audit(
            session,
            actor_id=hod_id,
            event_type="assignment.cancelled",
            entity_type="assignment",
            entity_id=row.id,
            semester_id=semester.id,
            reason=normalized_reason,
            previous_values=previous_values,
            new_values=_assignment_audit_values(row),
        )
        try:
            session.commit()
        except SQLAlchemyError:
            session.rollback()
            return {"ok": False, "error": "assignment could not be cancelled"}
        session.refresh(row)
        return {
            "ok": True,
            "assignment": _assignment_dict(row),
            "released_hours": released_hours,
            "budget_hours_remaining": _budget_remaining(session, semester),
        }


def reset_assignments(
    hod_id: int,
    *,
    scope: str,
    target_id: int | None = None,
    reason: str | None = None,
) -> dict[str, Any]:
    user = get_user(hod_id)
    if not user or user["role"] not in {"hod", "admin"}:
        return {"ok": False, "error": "hod or admin only"}
    if scope not in {"semester", "course", "ta", "automatic", "drafts"}:
        return {"ok": False, "error": "invalid reset scope"}
    if scope in {"course", "ta"}:
        if target_id is None or target_id <= 0:
            return {"ok": False, "error": "a positive target_id is required for this reset scope"}
    elif target_id is not None:
        return {"ok": False, "error": "target_id is only valid for course or TA reset scopes"}

    normalized_reason = reason.strip() if reason and reason.strip() else None
    if normalized_reason is not None and len(normalized_reason) > 500:
        return {"ok": False, "error": "reset reason must be 500 characters or fewer"}

    with Session(engine) as session:
        semester = _active_semester(session)
        if semester is None or semester.id is None:
            return {"ok": False, "error": "active semester not found"}
        statement = select(Assignment).where(
            Assignment.semester_id == semester.id,
            Assignment.status.in_(RESETTABLE_ASSIGNMENT_STATUSES),
        )
        if scope == "course":
            statement = statement.where(Assignment.course_id == target_id)
        elif scope == "ta":
            statement = statement.where(Assignment.ta_id == target_id)
        elif scope == "automatic":
            statement = statement.where(Assignment.assignment_source == "automatic")
        elif scope == "drafts":
            statement = statement.where(Assignment.status == "draft")

        matching_rows = session.exec(statement.order_by(Assignment.id)).all()
        rows = [row for row in matching_rows if not row.is_locked]
        skipped_locked_count = len(matching_rows) - len(rows)
        released_hours = sum(
            row.weekly_hours * (row.end_week - row.start_week + 1)
            for row in rows
            if row.status in BUDGETED_ASSIGNMENT_STATUSES
        )
        cancellation_reason = normalized_reason or f"Reset scope: {scope}"
        for row in rows:
            previous_values = _assignment_audit_values(row)
            row.status = "cancelled"
            row.cancelled_at = _now()
            row.cancelled_by = hod_id
            row.cancellation_reason = cancellation_reason
            session.add(row)
            _record_audit(
                session,
                actor_id=hod_id,
                event_type="assignment.reset",
                entity_type="assignment",
                entity_id=row.id,
                semester_id=semester.id,
                reason=cancellation_reason,
                previous_values=previous_values,
                new_values=_assignment_audit_values(row),
            )
        try:
            session.commit()
        except SQLAlchemyError:
            session.rollback()
            return {"ok": False, "error": "assignments could not be reset"}
        return {
            "ok": True,
            "reset_count": len(rows),
            "skipped_locked_count": skipped_locked_count,
            "assignment_ids": [row.id for row in rows],
            "released_hours": released_hours,
            "budget_hours_remaining": _budget_remaining(session, semester),
        }


def set_assignment_lock(
    hod_id: int,
    assignment_id: int,
    *,
    locked: bool,
    confirm_unlock: bool = False,
) -> dict[str, Any]:
    user = get_user(hod_id)
    if not user or user["role"] not in {"hod", "admin"}:
        return {"ok": False, "error": "hod or admin only"}

    with Session(engine) as session:
        row = session.get(Assignment, assignment_id)
        if row is None:
            return {"ok": False, "error": "assignment not found"}
        semester = _active_semester(session)
        if semester is None or semester.id is None:
            return {"ok": False, "error": "active semester not found"}
        if row.semester_id != semester.id:
            return {"ok": False, "error": "assignment is not in the active semester"}
        if row.status != "confirmed":
            return {"ok": False, "error": "only confirmed assignments can be locked"}
        if row.is_locked == locked:
            return {"ok": True, "assignment": _assignment_dict(row)}
        if row.is_locked and not locked and not confirm_unlock:
            return {
                "ok": False,
                "requires_confirmation": True,
                "error": "unlocking a protected assignment requires confirmation",
            }

        previous_values = _assignment_audit_values(row)
        row.is_locked = locked
        session.add(row)
        _record_audit(
            session,
            actor_id=hod_id,
            event_type="assignment.locked" if locked else "assignment.unlocked",
            entity_type="assignment",
            entity_id=row.id,
            semester_id=semester.id,
            previous_values=previous_values,
            new_values=_assignment_audit_values(row),
        )
        try:
            session.commit()
        except SQLAlchemyError:
            session.rollback()
            return {"ok": False, "error": "assignment lock could not be updated"}
        session.refresh(row)
        return {"ok": True, "assignment": _assignment_dict(row)}


def _peak_weekly_load(session: Session, *, semester_id: int, ta_id: int) -> int:
    assignments = session.exec(
        select(Assignment).where(
            Assignment.semester_id == semester_id,
            Assignment.ta_id == ta_id,
            Assignment.status.in_(ACTIVE_ASSIGNMENT_STATUSES),
        )
    ).all()
    changes: dict[int, int] = {}
    for row in assignments:
        changes[row.start_week] = changes.get(row.start_week, 0) + row.weekly_hours
        changes[row.end_week + 1] = changes.get(row.end_week + 1, 0) - row.weekly_hours
    current_load = 0
    peak_load = 0
    for week in sorted(changes):
        current_load += changes[week]
        peak_load = max(peak_load, current_load)
    return peak_load


def set_ta_workload_limit(
    hod_id: int,
    ta_id: int,
    weekly_hour_limit: int,
    *,
    confirm_over_limit: bool = False,
    reason: str | None = None,
) -> dict[str, Any]:
    user = get_user(hod_id)
    if not user or user["role"] not in {"hod", "admin"}:
        return {"ok": False, "error": "hod or admin only"}
    if weekly_hour_limit < 1 or weekly_hour_limit > WEEKLY_HOUR_CAP:
        return {
            "ok": False,
            "error": f"TA weekly hour limit must be between 1 and {WEEKLY_HOUR_CAP}",
        }
    normalized_reason = reason.strip() if reason and reason.strip() else None
    if normalized_reason is not None and len(normalized_reason) > 500:
        return {"ok": False, "error": "reason must be 500 characters or fewer"}

    with Session(engine) as session:
        ta = session.get(Ta, ta_id)
        if ta is None:
            return {"ok": False, "error": "TA not found"}
        semester = _active_semester(session)
        if semester is None or semester.id is None:
            return {"ok": False, "error": "active semester not found"}
        peak_load = _peak_weekly_load(
            session,
            semester_id=semester.id,
            ta_id=ta_id,
        )
        if weekly_hour_limit < peak_load and not confirm_over_limit:
            return {
                "ok": False,
                "requires_confirmation": True,
                "current_peak_weekly_load": peak_load,
                "proposed_weekly_hour_limit": weekly_hour_limit,
            }
        previous_limit = ta.weekly_hour_limit
        ta.weekly_hour_limit = weekly_hour_limit
        session.add(ta)
        _record_audit(
            session,
            actor_id=hod_id,
            event_type="ta.workload_limit_changed",
            entity_type="ta",
            entity_id=ta_id,
            semester_id=semester.id,
            reason=normalized_reason,
            previous_values={"weekly_hour_limit": previous_limit},
            new_values={"weekly_hour_limit": weekly_hour_limit},
        )
        try:
            session.commit()
        except SQLAlchemyError:
            session.rollback()
            return {"ok": False, "error": "TA workload limit could not be updated"}
        session.refresh(ta)
        return {
            "ok": True,
            "ta": ta.model_dump(),
            "current_peak_weekly_load": peak_load,
        }


def set_semester_budget(
    hod_id: int,
    total_hours: int,
    *,
    confirm_overcommit: bool = False,
    reason: str | None = None,
) -> dict[str, Any]:
    user = get_user(hod_id)
    if not user or user["role"] not in {"hod", "admin"}:
        return {"ok": False, "error": "hod or admin only"}
    if total_hours < 0:
        return {"ok": False, "error": "semester budget cannot be negative"}
    normalized_reason = reason.strip() if reason and reason.strip() else None
    if normalized_reason is not None and len(normalized_reason) > 500:
        return {"ok": False, "error": "reason must be 500 characters or fewer"}

    with Session(engine) as session:
        semester = _active_semester(session)
        if semester is None or semester.id is None:
            return {"ok": False, "error": "active semester not found"}
        allocated_hours = _semester_hours_allocated(session, semester.id)
        if total_hours < allocated_hours and not confirm_overcommit:
            return {
                "ok": False,
                "error": "new budget is below already allocated semester hours",
                "requires_confirmation": True,
                "semester_hours_allocated": allocated_hours,
                "proposed_total_hours": total_hours,
            }

        previous_total = semester.total_allocation_hours
        semester.total_allocation_hours = total_hours
        session.add(semester)
        if previous_total != total_hours:
            _record_audit(
                session,
                actor_id=hod_id,
                event_type="semester.budget_changed",
                entity_type="semester",
                entity_id=semester.id,
                semester_id=semester.id,
                reason=normalized_reason,
                previous_values={"total_allocation_hours": previous_total},
                new_values={"total_allocation_hours": total_hours},
            )
        try:
            session.commit()
        except SQLAlchemyError:
            session.rollback()
            return {"ok": False, "error": "semester budget could not be updated"}
        return {
            "ok": True,
            "semester_total_hours": total_hours,
            "semester_hours_allocated": allocated_hours,
            "budget_hours_remaining": total_hours - allocated_hours,
        }


def create_semester(
    hod_id: int,
    *,
    name: str,
    total_hours: int,
) -> dict[str, Any]:
    user = get_user(hod_id)
    if not user or user["role"] not in {"hod", "admin"}:
        return {"ok": False, "error": "hod or admin only"}
    normalized_name = name.strip()
    if not normalized_name or len(normalized_name) > 100:
        return {
            "ok": False,
            "error": "semester name must be between 1 and 100 characters",
        }
    if total_hours < 0:
        return {"ok": False, "error": "semester budget cannot be negative"}

    with Session(engine) as session:
        semester = Semester(
            name=normalized_name,
            total_allocation_hours=total_hours,
            is_active=False,
        )
        session.add(semester)
        try:
            session.flush()
            _record_audit(
                session,
                actor_id=hod_id,
                event_type="semester.created",
                entity_type="semester",
                entity_id=semester.id,
                semester_id=semester.id,
                new_values={
                    "name": normalized_name,
                    "total_allocation_hours": total_hours,
                    "is_active": False,
                },
            )
            session.commit()
        except SQLAlchemyError as exc:
            session.rollback()
            if "unique" in str(exc).casefold():
                return {"ok": False, "error": "semester name already exists"}
            return {"ok": False, "error": "semester could not be created"}
        session.refresh(semester)
        return {"ok": True, "semester": semester.model_dump()}


def activate_semester(
    hod_id: int,
    semester_id: int,
    *,
    confirmed: bool = False,
) -> dict[str, Any]:
    user = get_user(hod_id)
    if not user or user["role"] not in {"hod", "admin"}:
        return {"ok": False, "error": "hod or admin only"}
    if not confirmed:
        return {
            "ok": False,
            "requires_confirmation": True,
            "error": "confirm switching the active semester",
        }

    with Session(engine) as session:
        semester = session.get(Semester, semester_id)
        if semester is None:
            return {"ok": False, "error": "semester not found"}
        previous = _active_semester(session)
        if previous is not None and previous.id == semester.id:
            return {"ok": True, "semester": semester.model_dump()}
        previous_id = previous.id if previous is not None else None
        if previous is not None:
            previous.is_active = False
            session.add(previous)
        semester.is_active = True
        session.add(semester)
        _record_audit(
            session,
            actor_id=hod_id,
            event_type="semester.activated",
            entity_type="semester",
            entity_id=semester.id,
            semester_id=semester.id,
            previous_values={"active_semester_id": previous_id},
            new_values={"active_semester_id": semester.id},
        )
        try:
            session.commit()
        except SQLAlchemyError:
            session.rollback()
            return {"ok": False, "error": "semester could not be activated"}
        session.refresh(semester)
        return {"ok": True, "semester": semester.model_dump()}


def set_ta_availability(
    hod_id: int,
    ta_id: int,
    availability_status: str,
) -> dict[str, Any]:
    user = get_user(hod_id)
    if not user or user["role"] not in {"hod", "admin"}:
        return {"ok": False, "error": "hod or admin only"}
    if availability_status not in TA_AVAILABILITY_STATUSES:
        return {"ok": False, "error": "invalid TA availability status"}

    with Session(engine) as session:
        ta = session.get(Ta, ta_id)
        if ta is None:
            return {"ok": False, "error": "TA not found"}
        previous_status = ta.availability_status
        ta.availability_status = availability_status
        session.add(ta)
        if previous_status != availability_status:
            _record_audit(
                session,
                actor_id=hod_id,
                event_type="ta.availability_changed",
                entity_type="ta",
                entity_id=ta_id,
                semester_id=None,
                previous_values={"availability_status": previous_status},
                new_values={"availability_status": availability_status},
            )
        try:
            session.commit()
        except SQLAlchemyError:
            session.rollback()
            return {"ok": False, "error": "TA availability could not be updated"}
        session.refresh(ta)
        return {"ok": True, "ta": ta.model_dump()}


def list_audit_events(
    *,
    limit: int = 100,
    semester_id: int | None = None,
    event_type: str | None = None,
) -> list[dict[str, Any]]:
    if limit < 1 or limit > 500:
        raise ValueError("audit event limit must be between 1 and 500")
    statement = select(AuditEvent)
    if semester_id is not None:
        statement = statement.where(
            or_(
                AuditEvent.semester_id == semester_id,
                AuditEvent.semester_id.is_(None),
            )
        )
    if event_type:
        statement = statement.where(AuditEvent.event_type == event_type)
    with Session(engine) as session:
        rows = session.exec(
            statement.order_by(AuditEvent.id.desc()).limit(limit)
        ).all()
        users = session.exec(select(User)).all()
        actor_names = {user.id: user.username for user in users}
        events = []
        for row in rows:
            data = row.model_dump()
            data["actor_name"] = actor_names.get(row.actor_id, "System")
            data["previous_values"] = (
                json.loads(row.previous_values_json)
                if row.previous_values_json is not None
                else None
            )
            data["new_values"] = (
                json.loads(row.new_values_json)
                if row.new_values_json is not None
                else None
            )
            events.append(data)
        return events


def assignments_csv(
    *,
    semester_id: int | None = None,
    search_query: str = "",
    status_filter: str = "",
) -> str:
    board = review_board(semester_id)
    ta_names = {ta["id"]: ta["name"] for ta in board["tas"]}
    course_map = {course["id"]: course for course in board["courses"]}
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(
        [
            "course_id",
            "ta_id",
            "weekly_hours",
            "start_week",
            "end_week",
            "total_hours",
            "semester",
            "course_code",
            "ta_name",
            "status",
            "locked",
        ]
    )
    normalized_query = search_query.strip().casefold()
    for assignment in board["assignments"]:
        course = course_map.get(assignment["course_id"], {})
        ta_name = ta_names.get(assignment["ta_id"], "")
        course_code = course.get("code", "")
        if status_filter and assignment["status"] != status_filter:
            continue
        if normalized_query and normalized_query not in " ".join(
            (
                ta_name,
                course_code,
                str(assignment["weekly_hours"]),
                assignment["status"],
            )
        ).casefold():
            continue
        writer.writerow(
            [
                assignment["course_id"],
                assignment["ta_id"],
                assignment["weekly_hours"],
                assignment["start_week"],
                assignment["end_week"],
                assignment["total_hours"],
                board["semester_name"],
                course_code,
                ta_name,
                assignment["status"],
                assignment["is_locked"],
            ]
        )
    return output.getvalue()
