import os
from contextlib import asynccontextmanager
from datetime import date, datetime, timezone

from fastapi import Depends, FastAPI, HTTPException, Query
from pydantic import BaseModel
from sqlmodel import Session, select

from .apikeys import generate_api_key, hash_key, prefix_for
from .auth import Principal, require_admin, require_principal, require_scope
from .db import create_db_and_tables, engine, get_session
from .models import ApiKey, Attendance, Employee, LeaveBalance, LeaveRequest, LeaveType
from .seed import seed


def _seed_legacy_bearer_shim(session: Session) -> None:
    # ponytail: migration shim — keep the running agent/MCP working through the
    # cutover. If MCP_BEARER is set and no managed key hashes to it, mint one whose
    # plaintext == MCP_BEARER (read,write). Remove once MCP_BEARER is a real key.
    raw = os.getenv("MCP_BEARER", "")
    if not raw:
        return
    hashed = hash_key(raw)
    if session.exec(select(ApiKey).where(ApiKey.hashed_secret == hashed)).first():
        return
    prefix = prefix_for(raw)
    if session.exec(select(ApiKey).where(ApiKey.prefix == prefix)).first():
        return
    session.add(
        ApiKey(
            name="legacy-mcp-bearer",
            prefix=prefix,
            hashed_secret=hashed,
            scopes="read,write",
        )
    )
    session.commit()


@asynccontextmanager
async def lifespan(app: FastAPI):
    create_db_and_tables()
    with Session(engine) as session:
        seed(session)
        _seed_legacy_bearer_shim(session)
    yield


app = FastAPI(title="HR API", lifespan=lifespan)


# ---- request bodies ----
class EmployeeIn(BaseModel):
    name: str
    email: str
    department: str
    role: str
    manager_id: int | None = None
    annual_quota: float = 14


class LeaveIn(BaseModel):
    employee_id: int
    leave_type: str  # matches LeaveType.name (or a substring like "annual"/"特休")
    start_date: date
    end_date: date
    reason: str | None = None


class ApproverIn(BaseModel):
    approver_id: int


class EmployeeRef(BaseModel):
    employee_id: int


class ApiKeyIn(BaseModel):
    name: str
    scopes: list[str] | str = "read"


def _key_metadata(k: ApiKey) -> dict:
    return {
        "id": k.id,
        "name": k.name,
        "prefix": k.prefix,
        "scopes": k.scopes,
        "created_at": k.created_at,
        "last_used_at": k.last_used_at,
        "revoked": k.revoked,
    }


# ---- helpers ----
def _resolve_leave_type(session: Session, name: str) -> LeaveType:
    types = session.exec(select(LeaveType)).all()
    q = name.lower()
    # exact (case-insensitive) match wins
    for t in types:
        if t.name.lower() == q:
            return t
    # otherwise accept a substring match only if it is unambiguous
    matches = [t for t in types if q in t.name.lower()]
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        raise HTTPException(400, f"ambiguous leave_type: {name}")
    raise HTTPException(404, f"unknown leave_type: {name}")


# ---- health ----
@app.get("/healthz")
def healthz():
    return {"status": "ok"}


# ---- API-key management (admin-only) ----
@app.get("/api-keys", dependencies=[Depends(require_admin)])
def list_api_keys(session: Session = Depends(get_session)):
    # never expose hashed_secret
    return [_key_metadata(k) for k in session.exec(select(ApiKey)).all()]


@app.post("/api-keys", dependencies=[Depends(require_admin)])
def create_api_key(body: ApiKeyIn, session: Session = Depends(get_session)):
    if isinstance(body.scopes, list):
        scopes = ",".join(s.strip() for s in body.scopes if s.strip())
    else:
        scopes = ",".join(s.strip() for s in body.scopes.split(",") if s.strip())
    scopes = scopes or "read"
    full, prefix, hashed = generate_api_key()
    key = ApiKey(name=body.name, prefix=prefix, hashed_secret=hashed, scopes=scopes)
    session.add(key)
    session.commit()
    session.refresh(key)
    # plaintext is returned ONLY here, once.
    return {**_key_metadata(key), "key": full}


@app.post("/api-keys/{key_id}/revoke", dependencies=[Depends(require_admin)])
def revoke_api_key(key_id: int, session: Session = Depends(get_session)):
    key = session.get(ApiKey, key_id)
    if not key:
        raise HTTPException(404, "api key not found")
    key.revoked = True
    session.add(key)
    session.commit()
    session.refresh(key)
    return _key_metadata(key)


@app.get("/apikeys/validate")
def validate_api_key(principal: Principal = Depends(require_principal)):
    # For hr-mcp: validates the presented bearer/x-api-key (admin token OR managed key).
    client_id = "admin" if principal.is_admin else principal.name
    return {"client_id": client_id, "scopes": sorted(principal.scopes)}


# ---- employees ----
@app.get("/employees", dependencies=[Depends(require_principal)])
def list_employees(session: Session = Depends(get_session)):
    return session.exec(select(Employee)).all()


@app.get("/employees/{employee_id}", dependencies=[Depends(require_principal)])
def get_employee(employee_id: int, session: Session = Depends(get_session)):
    emp = session.get(Employee, employee_id)
    if not emp:
        raise HTTPException(404, "employee not found")
    return emp


@app.post("/employees", dependencies=[Depends(require_scope("write"))])
def create_employee(body: EmployeeIn, session: Session = Depends(get_session)):
    emp = Employee.model_validate(body.model_dump())
    session.add(emp)
    session.commit()
    session.refresh(emp)
    # give the new employee a balance row per leave type for the current year
    year = date.today().year
    for t in session.exec(select(LeaveType)).all():
        session.add(
            LeaveBalance(
                employee_id=emp.id,
                leave_type_id=t.id,
                year=year,
                used_days=0,
                quota=t.default_quota,
            )
        )
    session.commit()
    session.refresh(emp)  # commit above expired emp's attributes; reload before return
    return emp


@app.get(
    "/employees/{employee_id}/leave-balance",
    dependencies=[Depends(require_principal)],
)
def leave_balance(employee_id: int, session: Session = Depends(get_session)):
    if not session.get(Employee, employee_id):
        raise HTTPException(404, "employee not found")
    year = date.today().year
    rows = session.exec(
        select(LeaveBalance, LeaveType)
        .join(LeaveType, LeaveBalance.leave_type_id == LeaveType.id)
        .where(LeaveBalance.employee_id == employee_id, LeaveBalance.year == year)
    ).all()
    return [
        {
            "leave_type": lt.name,
            "quota": bal.quota,
            "used": bal.used_days,
            "remaining": bal.quota - bal.used_days,
        }
        for bal, lt in rows
    ]


# ---- leave ----
@app.post("/leave", dependencies=[Depends(require_scope("write"))])
def apply_leave(body: LeaveIn, session: Session = Depends(get_session)):
    if not session.get(Employee, body.employee_id):
        raise HTTPException(404, "employee not found")
    if body.end_date < body.start_date:
        raise HTTPException(400, "end_date before start_date")

    lt = _resolve_leave_type(session, body.leave_type)
    days = (body.end_date - body.start_date).days + 1  # inclusive

    year = date.today().year
    bal = session.exec(
        select(LeaveBalance).where(
            LeaveBalance.employee_id == body.employee_id,
            LeaveBalance.leave_type_id == lt.id,
            LeaveBalance.year == year,
        )
    ).first()
    if not bal:
        raise HTTPException(400, "no leave balance for this type/year")
    remaining = bal.quota - bal.used_days
    if days > remaining:
        raise HTTPException(
            400, f"insufficient balance: requested {days}, remaining {remaining}"
        )

    req = LeaveRequest(
        employee_id=body.employee_id,
        leave_type_id=lt.id,
        start_date=body.start_date,
        end_date=body.end_date,
        days=days,
        reason=body.reason,
        status="pending",
    )
    session.add(req)
    session.commit()
    session.refresh(req)
    return req


@app.get("/leave", dependencies=[Depends(require_principal)])
def list_leave(
    employee_id: int | None = Query(default=None),
    status: str | None = Query(default=None),
    session: Session = Depends(get_session),
):
    stmt = select(LeaveRequest)
    if employee_id is not None:
        stmt = stmt.where(LeaveRequest.employee_id == employee_id)
    if status is not None:
        stmt = stmt.where(LeaveRequest.status == status)
    return session.exec(stmt).all()


@app.post(
    "/leave/{request_id}/approve",
    dependencies=[Depends(require_scope("write"))],
)
def approve_leave(
    request_id: int, body: ApproverIn, session: Session = Depends(get_session)
):
    req = session.get(LeaveRequest, request_id)
    if not req:
        raise HTTPException(404, "leave request not found")
    if req.status == "approved":
        return req  # idempotent: already approved, don't double-decrement
    if req.status == "rejected":
        raise HTTPException(409, "request already rejected")

    bal = session.exec(
        select(LeaveBalance).where(
            LeaveBalance.employee_id == req.employee_id,
            LeaveBalance.leave_type_id == req.leave_type_id,
            LeaveBalance.year == date.today().year,
        )
    ).first()
    if not bal:
        raise HTTPException(400, "no leave balance for this type/year")

    # re-check at approve time: multiple pending requests can each pass the
    # apply-time check (used_days only moves on approve), so guard here too.
    remaining = bal.quota - bal.used_days
    if req.days > remaining:
        raise HTTPException(
            400,
            f"insufficient balance to approve: requested {req.days}, remaining {remaining}",
        )

    # transactional: balance decrement + status flip commit together
    bal.used_days += req.days
    req.status = "approved"
    req.approver_id = body.approver_id
    session.add(bal)
    session.add(req)
    session.commit()
    session.refresh(req)
    return req


@app.post(
    "/leave/{request_id}/reject",
    dependencies=[Depends(require_scope("write"))],
)
def reject_leave(
    request_id: int, body: ApproverIn, session: Session = Depends(get_session)
):
    req = session.get(LeaveRequest, request_id)
    if not req:
        raise HTTPException(404, "leave request not found")
    if req.status == "approved":
        raise HTTPException(409, "request already approved")
    req.status = "rejected"
    req.approver_id = body.approver_id
    session.add(req)
    session.commit()
    session.refresh(req)
    return req


# ---- attendance ----
@app.post("/attendance/clock-in", dependencies=[Depends(require_scope("write"))])
def clock_in(body: EmployeeRef, session: Session = Depends(get_session)):
    if not session.get(Employee, body.employee_id):
        raise HTTPException(404, "employee not found")
    now = datetime.now(timezone.utc)
    rec = Attendance(employee_id=body.employee_id, clock_in=now, date=now.date())
    session.add(rec)
    session.commit()
    session.refresh(rec)
    return rec


@app.post("/attendance/clock-out", dependencies=[Depends(require_scope("write"))])
def clock_out(body: EmployeeRef, session: Session = Depends(get_session)):
    rec = session.exec(
        select(Attendance)
        .where(
            Attendance.employee_id == body.employee_id,
            Attendance.clock_out == None,  # noqa: E711
        )
        .order_by(Attendance.clock_in.desc())
    ).first()
    if not rec:
        raise HTTPException(404, "no open attendance record to clock out")
    rec.clock_out = datetime.now(timezone.utc)
    session.add(rec)
    session.commit()
    session.refresh(rec)
    return rec


@app.get("/attendance", dependencies=[Depends(require_principal)])
def list_attendance(
    employee_id: int = Query(...), session: Session = Depends(get_session)
):
    return session.exec(
        select(Attendance)
        .where(Attendance.employee_id == employee_id)
        .order_by(Attendance.clock_in.desc())
    ).all()
