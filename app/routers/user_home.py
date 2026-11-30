from typing import Any

from fastapi import Form, HTTPException, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse

from app.dependencies.auth import AuthDep
from app.models.user import User
from app.services import allocations
from app.utilities.flash import flash

from . import router, templates


def _allocation_admin_id(user: User) -> int:
    if user.role not in {"hod", "admin"}:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="HOD or admin only",
        )
    if user.id is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User identity is missing",
        )
    return user.id


def _management_page(
    request: Request,
    user: User,
    *,
    semester_id: int | None = None,
    search_query: str = "",
    status_filter: str = "",
    sort_by: str = "id",
    **extra_context: Any,
) -> HTMLResponse:
    return templates.TemplateResponse(
        request=request,
        name="manage_allocations.html",
        context={
            "user": user,
            **allocations.allocation_management_data(
                semester_id=semester_id,
                search_query=search_query,
                status_filter=status_filter,
                sort_by=sort_by,
            ),
            **extra_context,
        },
    )


@router.get("/app", response_class=HTMLResponse)
async def user_home_view(request: Request, user: AuthDep):
    if user.role not in {"hod", "admin", "deputy"}:
        return templates.TemplateResponse(
            request=request,
            name="app.html",
            context={
                "user": user,
                "personal_dashboard": allocations.personal_dashboard(
                    email=str(user.email),
                    fallback_name=user.username,
                ),
            },
        )

    return templates.TemplateResponse(
        request=request,
        name="app.html",
        context={
            "user": user,
            **allocations.review_board(),
            "show_details": False,
        },
    )


@router.get(
    "/allocations",
    response_class=HTMLResponse,
    name="manage_allocations_view",
)
async def manage_allocations_view(
    request: Request,
    user: AuthDep,
    semester_id: int | None = None,
    search_query: str = "",
    status_filter: str = "",
    sort_by: str = "id",
):
    _allocation_admin_id(user)
    return _management_page(
        request,
        user,
        semester_id=semester_id,
        search_query=search_query,
        status_filter=status_filter,
        sort_by=sort_by,
    )


@router.post("/allocations/manual", name="create_manual_assignment")
async def create_manual_assignment(
    request: Request,
    user: AuthDep,
    ta_id: int = Form(...),
    course_id: int = Form(...),
    weekly_hours: int = Form(...),
    start_week: int = Form(1),
    end_week: int = Form(1),
):
    actor_id = _allocation_admin_id(user)
    result = allocations.assign_manual(
        actor_id,
        ta_id=ta_id,
        course_id=course_id,
        weekly_hours=weekly_hours,
        start_week=start_week,
        end_week=end_week,
    )
    if result["ok"]:
        flash(request, "Assignment created successfully.")
    else:
        flash(request, result["error"], "danger")

    return RedirectResponse(
        url=request.url_for("manage_allocations_view"),
        status_code=status.HTTP_303_SEE_OTHER,
    )


@router.post("/allocations/auto/suggest", name="suggest_automatic_assignment")
async def suggest_automatic_assignment(
    request: Request,
    user: AuthDep,
    course_id: int = Form(...),
    weekly_hours: int = Form(...),
    mode: str = Form(...),
    start_week: int = Form(1),
    end_week: int = Form(1),
):
    actor_id = _allocation_admin_id(user)

    result = allocations.suggest_auto(
        actor_id,
        course_id=course_id,
        weekly_hours=weekly_hours,
        mode=mode,
        start_week=start_week,
        end_week=end_week,
    )
    if not result["ok"]:
        flash(request, result["error"], "danger")
        recommendations = None
    else:
        recommendations = result

    return _management_page(
        request,
        user,
        recommendations=recommendations,
        selected_course_id=course_id,
        selected_weekly_hours=weekly_hours,
        selected_mode=mode,
        selected_start_week=start_week,
        selected_end_week=end_week,
    )


@router.post("/allocations/auto", name="create_automatic_assignment")
async def create_automatic_assignment(
    request: Request,
    user: AuthDep,
    course_id: int = Form(...),
    weekly_hours: int = Form(...),
    mode: str = Form(...),
    start_week: int = Form(1),
    end_week: int = Form(1),
    selected_ta_id: int | None = Form(default=None),
):
    actor_id = _allocation_admin_id(user)
    result = allocations.assign_auto(
        actor_id,
        course_id=course_id,
        weekly_hours=weekly_hours,
        mode=mode,
        start_week=start_week,
        end_week=end_week,
        selected_ta_id=selected_ta_id,
    )
    if result["ok"]:
        flash(request, "Automatic allocation created successfully.")
    else:
        flash(request, result["error"], "danger")

    return RedirectResponse(
        url=request.url_for("manage_allocations_view"),
        status_code=status.HTTP_303_SEE_OTHER,
    )


@router.post(
    "/allocations/assignments/{assignment_id}/edit",
    name="edit_assignment_view",
)
def edit_assignment_view(
    request: Request,
    user: AuthDep,
    assignment_id: int,
    ta_id: int = Form(...),
    course_id: int = Form(...),
    weekly_hours: int = Form(...),
    start_week: int = Form(...),
    end_week: int = Form(...),
    assignment_status: str = Form(...),
    confirm_replacement: bool = Form(default=False),
):
    actor_id = _allocation_admin_id(user)
    result = allocations.edit_assignment(
        actor_id,
        assignment_id,
        ta_id=ta_id,
        course_id=course_id,
        weekly_hours=weekly_hours,
        start_week=start_week,
        end_week=end_week,
        status=assignment_status,
        confirm_replacement=confirm_replacement,
    )
    if result.get("requires_confirmation"):
        flash(request, result["error"], "danger")
    elif result["ok"]:
        flash(request, "Assignment updated successfully.")
    else:
        flash(request, result["error"], "danger")
    return RedirectResponse(
        url=request.url_for("manage_allocations_view"),
        status_code=status.HTTP_303_SEE_OTHER,
    )


@router.post(
    "/allocations/assignments/{assignment_id}/replace-ta",
    name="replace_assignment_ta_view",
)
def replace_assignment_ta_view(
    request: Request,
    user: AuthDep,
    assignment_id: int,
    replacement_ta_id: int = Form(...),
    confirmed: bool = Form(default=False),
):
    actor_id = _allocation_admin_id(user)
    result = allocations.replace_assignment_ta(
        actor_id,
        assignment_id,
        replacement_ta_id,
        confirmed=confirmed,
    )
    if result.get("requires_confirmation"):
        flash(request, result["error"], "danger")
    elif result["ok"]:
        flash(request, "Teaching assistant replaced successfully.")
    else:
        flash(request, result["error"], "danger")
    return RedirectResponse(
        url=request.url_for("manage_allocations_view"),
        status_code=status.HTTP_303_SEE_OTHER,
    )


@router.post(
    "/allocations/assignments/{assignment_id}/cancel",
    name="cancel_assignment_view",
)
def cancel_assignment_view(
    request: Request,
    user: AuthDep,
    assignment_id: int,
    reason: str | None = Form(default=None),
):
    actor_id = _allocation_admin_id(user)
    result = allocations.cancel_assignment(
        actor_id,
        assignment_id,
        reason=reason,
    )
    if result["ok"]:
        flash(
            request,
            f"Assignment cancelled; {result['released_hours']} semester hours released.",
        )
    else:
        flash(request, result["error"], "danger")
    return RedirectResponse(
        url=request.url_for("manage_allocations_view"),
        status_code=status.HTTP_303_SEE_OTHER,
    )


@router.post(
    "/allocations/assignments/{assignment_id}/lock",
    name="update_assignment_lock_view",
)
def update_assignment_lock_view(
    request: Request,
    user: AuthDep,
    assignment_id: int,
    locked: bool = Form(...),
    confirmed: bool = Form(default=False),
):
    actor_id = _allocation_admin_id(user)
    result = allocations.set_assignment_lock(
        actor_id,
        assignment_id,
        locked=locked,
        confirm_unlock=confirmed,
    )
    if result.get("requires_confirmation"):
        flash(request, result["error"], "danger")
    elif result["ok"]:
        flash(request, "Assignment protection updated.")
    else:
        flash(request, result["error"], "danger")
    return RedirectResponse(
        url=request.url_for("manage_allocations_view"),
        status_code=status.HTTP_303_SEE_OTHER,
    )


@router.post("/allocations/reset", name="reset_assignments_view")
def reset_assignments_view(
    request: Request,
    user: AuthDep,
    scope: str = Form(...),
    target_id: int | None = Form(default=None),
    reason: str | None = Form(default=None),
):
    actor_id = _allocation_admin_id(user)
    result = allocations.reset_assignments(
        actor_id,
        scope=scope,
        target_id=target_id,
        reason=reason,
    )
    if result["ok"]:
        flash(
            request,
            f"Reset {result['reset_count']} assignments; "
            f"skipped {result['skipped_locked_count']} locked assignments; "
            f"{result['released_hours']} semester hours released.",
        )
    else:
        flash(request, result["error"], "danger")
    return RedirectResponse(
        url=request.url_for("manage_allocations_view"),
        status_code=status.HTTP_303_SEE_OTHER,
    )


@router.post("/allocations/semester-budget", name="update_semester_budget_view")
def update_semester_budget_view(
    request: Request,
    user: AuthDep,
    total_hours: int = Form(...),
    confirm_overcommit: bool = Form(default=False),
    reason: str | None = Form(default=None),
):
    actor_id = _allocation_admin_id(user)
    result = allocations.set_semester_budget(
        actor_id,
        total_hours,
        confirm_overcommit=confirm_overcommit,
        reason=reason,
    )
    if result.get("requires_confirmation"):
        return _management_page(
            request,
            user,
            budget_confirmation=result,
            budget_hours_input=total_hours,
        )
    if result["ok"]:
        flash(request, "Semester allocation-hours budget updated.")
    else:
        flash(request, result["error"], "danger")
    return RedirectResponse(
        url=request.url_for("manage_allocations_view"),
        status_code=status.HTTP_303_SEE_OTHER,
    )


@router.post("/allocations/semesters", name="create_semester_view")
def create_semester_view(
    request: Request,
    user: AuthDep,
    name: str = Form(...),
    total_hours: int = Form(...),
):
    result = allocations.create_semester(
        _allocation_admin_id(user),
        name=name,
        total_hours=total_hours,
    )
    if result["ok"]:
        flash(request, "Semester created. Activate it when ready to manage allocations.")
    else:
        flash(request, result["error"], "danger")
    return RedirectResponse(
        url=request.url_for("manage_allocations_view"),
        status_code=status.HTTP_303_SEE_OTHER,
    )


@router.post(
    "/allocations/semesters/{semester_id}/activate",
    name="activate_semester_view",
)
def activate_semester_view(
    request: Request,
    user: AuthDep,
    semester_id: int,
    confirmed: bool = Form(default=False),
):
    result = allocations.activate_semester(
        _allocation_admin_id(user),
        semester_id,
        confirmed=confirmed,
    )
    if result.get("requires_confirmation"):
        flash(request, result["error"], "danger")
    elif result["ok"]:
        flash(request, "Active semester changed. Existing semester history was preserved.")
    else:
        flash(request, result["error"], "danger")
    return RedirectResponse(
        url=request.url_for("manage_allocations_view"),
        status_code=status.HTTP_303_SEE_OTHER,
    )


@router.post(
    "/allocations/tas/{ta_id}/availability",
    name="update_ta_availability_view",
)
def update_ta_availability_view(
    request: Request,
    user: AuthDep,
    ta_id: int,
    availability_status: str = Form(...),
):
    actor_id = _allocation_admin_id(user)
    result = allocations.set_ta_availability(
        actor_id,
        ta_id,
        availability_status,
    )
    if result["ok"]:
        flash(request, "TA availability updated.")
    else:
        flash(request, result["error"], "danger")
    return RedirectResponse(
        url=request.url_for("manage_allocations_view"),
        status_code=status.HTTP_303_SEE_OTHER,
    )


@router.post(
    "/allocations/tas/{ta_id}/workload-limit",
    name="update_ta_workload_limit_view",
)
def update_ta_workload_limit_view(
    request: Request,
    user: AuthDep,
    ta_id: int,
    weekly_hour_limit: int = Form(...),
    confirm_over_limit: bool = Form(default=False),
    reason: str | None = Form(default=None),
):
    actor_id = _allocation_admin_id(user)
    result = allocations.set_ta_workload_limit(
        actor_id,
        ta_id,
        weekly_hour_limit,
        confirm_over_limit=confirm_over_limit,
        reason=reason,
    )
    if result.get("requires_confirmation"):
        return _management_page(
            request,
            user,
            workload_limit_confirmation=result,
            workload_limit_ta_id=ta_id,
            workload_limit_input=weekly_hour_limit,
        )
    if result["ok"]:
        flash(request, "TA weekly workload limit updated.")
    else:
        flash(request, result["error"], "danger")
    return RedirectResponse(
        url=request.url_for("manage_allocations_view"),
        status_code=status.HTTP_303_SEE_OTHER,
    )
