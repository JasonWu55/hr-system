from datetime import datetime, date, timezone

from sqlmodel import Field, SQLModel


class Employee(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    name: str
    email: str
    department: str
    role: str
    manager_id: int | None = Field(default=None, foreign_key="employee.id")
    annual_quota: float = 14


class LeaveType(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    name: str
    default_quota: float


class LeaveBalance(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    employee_id: int = Field(foreign_key="employee.id")
    leave_type_id: int = Field(foreign_key="leavetype.id")
    year: int
    used_days: float = 0
    quota: float = 0


class LeaveRequest(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    employee_id: int = Field(foreign_key="employee.id")
    leave_type_id: int = Field(foreign_key="leavetype.id")
    start_date: date
    end_date: date
    days: float
    reason: str | None = None
    status: str = "pending"  # pending | approved | rejected
    approver_id: int | None = Field(default=None, foreign_key="employee.id")
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class Attendance(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    employee_id: int = Field(foreign_key="employee.id")
    clock_in: datetime
    clock_out: datetime | None = None
    date: date


class ApiKey(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    name: str
    prefix: str = Field(index=True, unique=True)
    hashed_secret: str
    scopes: str = "read"  # CSV: "read" or "read,write"
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    last_used_at: datetime | None = None
    revoked: bool = Field(default=False)
