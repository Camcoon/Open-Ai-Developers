"""TA allocations scenario JSON API (OpenAPI /docs)."""

from __future__ import annotations

from typing import Any, Literal

import jwt
from fastapi import APIRouter, Header, HTTPException, Request, Response
from jwt.exceptions import InvalidTokenError
from pydantic import BaseModel, Field

from app.config import get_settings
from app.services import allocation_auth as auth
from app.services import allocations
from app.services.constants import WEEKLY_HOUR_CAP
from app.services.strategies import MODES
from app.utilities.security import create_access_token

router = APIRouter(tags=["ta-allocations"])


class LoginBody(BaseModel):
    email: str
    password: str


class ManualAssignBody(BaseModel):
    ta_id: int
    course_id: int
    weekly_hours: int
    start_week: int = 1
    end_week: int = 1


class AutoAssignBody(BaseModel):
    course_id: int
    weekly_hours: int
    mode: str = Field(description=" | ".join(MODES))
    start_week: int = 1
    end_week: int = 1
    selected_ta_id: int | None = None


class SuggestionBody(AutoAssignBody):
    pass


class EditAssignmentBody(BaseModel):
    weekly_hours: int
    start_week: int = 1
    end_week: int = 1
    ta_id: int | None = None
    course_id: int | None = None
    status: Literal["draft", "confirmed", "completed"] | None = None
    confirm_replacement: bool = False


class ReplaceAssignmentBody(BaseModel):
    replacement_ta_id: int
    confirmed: bool


class EndAssignmentBody(BaseModel):
    end_week: int


class CancelAssignmentBody(BaseModel):
    reason: str | None = Field(default=None, max_length=500)
    confirmed: bool


class ResetAssignmentsBody(BaseModel):
    scope: Literal["semester", "course", "ta", "automatic", "drafts"]
    target_id: int | None = None
    reason: str | None = Field(default=None, max_length=500)
    confirmed: bool


class SemesterBudgetBody(BaseModel):
    total_hours: int = Field(ge=0)
    confirm_overcommit: bool = False
    reason: str | None = Field(default=None, max_length=500)


class CreateSemesterBody(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    total_hours: int = Field(ge=0)


class ActivateSemesterBody(BaseModel):
    confirmed: bool


class TaAvailabilityBody(BaseModel):
    availability_status: Literal[
        "available",
        "unavailable",
        "temporarily_unavailable",
        "on_leave",
        "inactive",
    ]


class TaWorkloadLimitBody(BaseModel):
    weekly_hour_limit: int = Field(ge=1, le=WEEKLY_HOUR_CAP)
    confirm_over_limit: bool = False
    reason: str | None = Field(default=None, max_length=500)


class AssignmentLockBody(BaseModel):
    locked: bool
    confirmed: bool = False


def _actor_id(request: Request, x_user_id: str | None) -> int:
    authorization = request.headers.get("Authorization", "")
    token = authorization.removeprefix("Bearer ").strip()
    if token:
        try:
            payload = jwt.decode(
                token,
                get_settings().secret_key,
                algorithms=[get_settings().jwt_algorithm],
            )
            return int(payload["sub"])
        except (InvalidTokenError, KeyError, TypeError, ValueError) as exc:
            raise HTTPException(status_code=401, detail="invalid bearer token") from exc
    if not x_user_id:
        raise HTTPException(status_code=401, detail="Bearer token required")
    try:
        return int(x_user_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="X-User-Id must be int") from exc


@router.post("/auth/login")
def login(body: LoginBody) -> dict[str, Any]:
    user = auth.login(body.email, body.password)
    if not user:
        raise HTTPException(status_code=401, detail="invalid credentials")
    token = create_access_token({"sub": str(user["id"]), "role": user["role"]})
    return {"user": user, "access_token": token, "token_type": "bearer"}


@router.get("/tas")
def tas() -> dict[str, Any]:
    return {"tas": allocations.list_tas()}


@router.get("/courses")
def courses() -> dict[str, Any]:
    return {"courses": allocations.list_courses()}


@router.get("/courses/{course_id}/candidates")
def candidates(course_id: int) -> dict[str, Any]:
    return {"candidates": allocations.highlight_candidates(course_id)}


@router.get("/assignments")
def assignments(semester_id: int | None = None) -> dict[str, Any]:
    return {"assignments": allocations.list_assignments(semester_id)}


@router.patch("/assignments/{assignment_id}")
def edit(
    request: Request,
    assignment_id: int,
    body: EditAssignmentBody,
    x_user_id: str | None = Header(default=None),
) -> dict[str, Any]:
    result = allocations.edit_assignment(
        _actor_id(request, x_user_id),
        assignment_id,
        weekly_hours=body.weekly_hours,
        start_week=body.start_week,
        end_week=body.end_week,
        ta_id=body.ta_id,
        course_id=body.course_id,
        status=body.status,
        confirm_replacement=body.confirm_replacement,
    )
    if result.get("requires_confirmation"):
        raise HTTPException(status_code=409, detail=result)
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("error"))
    return result


@router.post("/assignments/{assignment_id}/replace-ta")
def replace_assignment_ta(
    request: Request,
    assignment_id: int,
    body: ReplaceAssignmentBody,
    x_user_id: str | None = Header(default=None),
) -> dict[str, Any]:
    result = allocations.replace_assignment_ta(
        _actor_id(request, x_user_id),
        assignment_id,
        body.replacement_ta_id,
        confirmed=body.confirmed,
    )
    if result.get("requires_confirmation"):
        raise HTTPException(status_code=409, detail=result)
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("error"))
    return result


@router.post("/assignments/{assignment_id}/cancel")
def cancel(
    request: Request,
    assignment_id: int,
    body: CancelAssignmentBody,
    x_user_id: str | None = Header(default=None),
) -> dict[str, Any]:
    if not body.confirmed:
        raise HTTPException(status_code=400, detail="confirmation is required")
    result = allocations.cancel_assignment(
        _actor_id(request, x_user_id),
        assignment_id,
        reason=body.reason,
    )
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("error"))
    return result


@router.post("/assignments/reset")
def reset(
    request: Request,
    body: ResetAssignmentsBody,
    x_user_id: str | None = Header(default=None),
) -> dict[str, Any]:
    if not body.confirmed:
        raise HTTPException(status_code=400, detail="confirmation is required")
    result = allocations.reset_assignments(
        _actor_id(request, x_user_id),
        scope=body.scope,
        target_id=body.target_id,
        reason=body.reason,
    )
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("error"))
    return result


@router.patch("/semester/budget")
def update_semester_budget(
    request: Request,
    body: SemesterBudgetBody,
    x_user_id: str | None = Header(default=None),
) -> dict[str, Any]:
    result = allocations.set_semester_budget(
        _actor_id(request, x_user_id),
        body.total_hours,
        confirm_overcommit=body.confirm_overcommit,
        reason=body.reason,
    )
    if result.get("requires_confirmation"):
        raise HTTPException(status_code=409, detail=result)
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("error"))
    return result


@router.get("/semesters")
def semesters() -> dict[str, Any]:
    return {"semesters": allocations.list_semesters()}


@router.post("/semesters")
def create_semester(
    request: Request,
    body: CreateSemesterBody,
    x_user_id: str | None = Header(default=None),
) -> dict[str, Any]:
    result = allocations.create_semester(
        _actor_id(request, x_user_id),
        name=body.name,
        total_hours=body.total_hours,
    )
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("error"))
    return result


@router.patch("/semesters/{semester_id}/activate")
def activate_semester(
    request: Request,
    semester_id: int,
    body: ActivateSemesterBody,
    x_user_id: str | None = Header(default=None),
) -> dict[str, Any]:
    result = allocations.activate_semester(
        _actor_id(request, x_user_id),
        semester_id,
        confirmed=body.confirmed,
    )
    if result.get("requires_confirmation"):
        raise HTTPException(status_code=409, detail=result)
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("error"))
    return result


@router.patch("/tas/{ta_id}/availability")
def update_ta_availability(
    request: Request,
    ta_id: int,
    body: TaAvailabilityBody,
    x_user_id: str | None = Header(default=None),
) -> dict[str, Any]:
    result = allocations.set_ta_availability(
        _actor_id(request, x_user_id),
        ta_id,
        body.availability_status,
    )
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("error"))
    return result


@router.patch("/tas/{ta_id}/workload-limit")
def update_ta_workload_limit(
    request: Request,
    ta_id: int,
    body: TaWorkloadLimitBody,
    x_user_id: str | None = Header(default=None),
) -> dict[str, Any]:
    result = allocations.set_ta_workload_limit(
        _actor_id(request, x_user_id),
        ta_id,
        body.weekly_hour_limit,
        confirm_over_limit=body.confirm_over_limit,
        reason=body.reason,
    )
    if result.get("requires_confirmation"):
        raise HTTPException(status_code=409, detail=result)
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("error"))
    return result


@router.patch("/assignments/{assignment_id}/lock")
def update_assignment_lock(
    request: Request,
    assignment_id: int,
    body: AssignmentLockBody,
    x_user_id: str | None = Header(default=None),
) -> dict[str, Any]:
    result = allocations.set_assignment_lock(
        _actor_id(request, x_user_id),
        assignment_id,
        locked=body.locked,
        confirm_unlock=body.confirmed,
    )
    if result.get("requires_confirmation"):
        raise HTTPException(status_code=409, detail=result)
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("error"))
    return result


@router.post("/assignments/{assignment_id}/end")
def end(
    request: Request,
    assignment_id: int,
    body: EndAssignmentBody,
    x_user_id: str | None = Header(default=None),
) -> dict[str, Any]:
    result = allocations.end_assignment(
        _actor_id(request, x_user_id),
        assignment_id,
        body.end_week,
    )
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("error"))
    return result


@router.get("/review")
def review(semester_id: int | None = None) -> dict[str, Any]:
    return allocations.review_board(semester_id)


@router.get("/audit")
def audit(
    request: Request,
    x_user_id: str | None = Header(default=None),
    semester_id: int | None = None,
    event_type: str | None = None,
    limit: int = 100,
) -> dict[str, Any]:
    actor = allocations.get_user(_actor_id(request, x_user_id))
    if not actor or actor["role"] not in {"hod", "admin"}:
        raise HTTPException(status_code=403, detail="HOD or admin only")
    try:
        events = allocations.list_audit_events(
            limit=limit,
            semester_id=semester_id,
            event_type=event_type,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"events": events}


@router.post("/assignments/manual")
def manual(
    request: Request,
    body: ManualAssignBody,
    x_user_id: str | None = Header(default=None),
) -> dict[str, Any]:
    result = allocations.assign_manual(
        _actor_id(request, x_user_id),
        ta_id=body.ta_id,
        course_id=body.course_id,
        weekly_hours=body.weekly_hours,
        start_week=body.start_week,
        end_week=body.end_week,
    )
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("error"))
    return result


@router.post("/assignments/auto")
def auto(
    request: Request,
    body: AutoAssignBody,
    x_user_id: str | None = Header(default=None),
) -> dict[str, Any]:
    result = allocations.assign_auto(
        _actor_id(request, x_user_id),
        course_id=body.course_id,
        weekly_hours=body.weekly_hours,
        mode=body.mode,
        start_week=body.start_week,
        end_week=body.end_week,
        selected_ta_id=body.selected_ta_id,
    )
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("error"))
    return result


@router.post("/assignments/suggest")
def suggest(
    request: Request,
    body: SuggestionBody,
    x_user_id: str | None = Header(default=None),
) -> dict[str, Any]:
    result = allocations.suggest_auto(
        _actor_id(request, x_user_id),
        course_id=body.course_id,
        weekly_hours=body.weekly_hours,
        mode=body.mode,
        start_week=body.start_week,
        end_week=body.end_week,
    )
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("error"))
    return result


@router.get("/assignments/export.csv")
def export_assignments(
    semester_id: int | None = None,
    search_query: str = "",
    status_filter: str = "",
) -> Response:
    return Response(
        content=allocations.assignments_csv(
            semester_id=semester_id,
            search_query=search_query,
            status_filter=status_filter,
        ),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=assignments.csv"},
    )
