# COMP 3613 TA Allocations (Phase 2 starter)

Flawed baseline **0.2.0** built on [uwidcit/faststart](https://github.com/uwidcit/faststart) (`96ccfce`).

FastStart provides the SSR shell, JWT cookie auth, SQLModel, `manage.py`, and Render/Docker wiring. The ta-allocations scenario adds domain models/services and a JSON API under `/api` (see `/docs`).

## Quick start

```text
python -m venv .venv
# Windows PowerShell: .\.venv\Scripts\Activate.ps1
# macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env   # Windows: Copy-Item .env.example .env
python manage.py init
python manage.py run
```

<!-- #recently edited -->
Open http://127.0.0.1:5000 — SSR auth shell; scenario JSON under `/api`. The OpenAPI docs at `/docs` and schema at `/openapi.json` require an admin login.

<!-- #recently edited -->
## Seeded accounts

| Username | Email | Password | Role |
| --- | --- | --- | --- |
| `hod` | `hod@example.com` | `hod-dev` | hod |
| `admin` | `admin@example.com` | `admin` | admin |
| `alex` | `alex@example.com` | `alex-dev` | ta |
| `blair` | `blair@example.com` | `blair-dev` | ta |
| `casey` | `casey@example.com` | `casey-dev` | ta |

These seeded credentials are for local development only; change them before using the app outside development. Sign in at `/login` as `admin` to view `/docs`. JSON login: `POST /api/auth/login` with `{"email","password"}`. Allocation endpoints identify the acting HOD with an `X-User-Id` header.

## Student brief

See [`ASSIGNMENT.md`](ASSIGNMENT.md) and [`docs/ACCEPTANCE.md`](docs/ACCEPTANCE.md).

## Allocation behavior

- The active semester's `total_allocation_hours` is the budget source. Remaining hours equal that total minus confirmed and completed assignment hours, calculated as weekly hours multiplied by the number of assigned weeks.
- Confirmed assignments count toward weekly TA capacity and semester hours. Completed assignments remain in semester hours but no longer count toward weekly capacity. Draft and cancelled assignments count toward neither.
- Reducing the semester budget below existing commitments requires explicit confirmation; existing assignments remain and the remaining balance can become negative. New allocations still cannot exceed the available budget or TA weekly cap.
- Each TA has a configurable weekly limit (1–20 hours, default 20). Limits below existing peak workload require confirmation; existing assignments are preserved, and new work remains blocked until there is capacity.
- Unavailable TAs are excluded from new manual and automatic allocations. Changing availability does not alter existing assignments.
- Cancellation and reset preserve records with cancellation time, actor, and reason. Editing an automatic assignment changes its source to manual.
- Confirmed assignments can be locked. Locked assignments continue to count toward capacity and semester hours, cannot be edited or cancelled, and are skipped by reset operations. Unlocking requires confirmation and does not change the assignment.
- Automatic allocation previews are per course and use the administrator-entered weekly hours and week range. They show ranked eligible TAs, existing course assignments, and support selecting an eligible override; confirmation creates a new assignment without replacing existing ones.
- Ranking options include experience-first, least-loaded, round-robin, balanced utilization, greatest remaining capacity, and a combined experience/workload score. Assignment decisions and overrides are recorded in administrative history.
- Administrators can create semesters and confirm activation of another semester. Allocation views and CSV reports can select a semester; historical assignments remain intact, while writes always target the active semester.
- The allocation management page includes search, status filtering, sorting, filtered CSV export, audit history, semester utilization warnings, and TA workload indicators. Semester warnings begin at 75%, 90%, and 100% utilization.

Existing databases receive additive schema updates at startup. Legacy assignments default to semester 1, manual source, and confirmed status; TAs default to available. If semester 1 does not yet exist, its initial total budget is inferred as the legacy department balance plus confirmed and completed assignment hours.

## Tests

```bash
python -m pytest tests -q
```
