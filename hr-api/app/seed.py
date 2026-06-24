from datetime import date

from sqlmodel import Session, select

from .models import Employee, LeaveBalance, LeaveType

LEAVE_TYPES = [
    ("特休/annual", 14),
    ("病假/sick", 30),
    ("事假/personal", 14),
]

EMPLOYEES = [
    ("王小明", "wang.xiaoming@example.com", "工程部", "資深工程師", None),
    ("陳怡君", "chen.yijun@example.com", "人資部", "人資經理", None),
    ("林志豪", "lin.zhihao@example.com", "工程部", "軟體工程師", 1),
    ("張美玲", "zhang.meiling@example.com", "業務部", "業務專員", 2),
]


def seed(session: Session) -> None:
    """Idempotent seed: only runs when the employee table is empty."""
    if session.exec(select(Employee)).first():
        return

    types = [LeaveType(name=n, default_quota=q) for n, q in LEAVE_TYPES]
    session.add_all(types)
    session.commit()
    for t in types:
        session.refresh(t)

    emps = [
        Employee(name=n, email=e, department=d, role=r, manager_id=m)
        for n, e, d, r, m in EMPLOYEES
    ]
    session.add_all(emps)
    session.commit()
    for em in emps:
        session.refresh(em)

    year = date.today().year
    for em in emps:
        for t in types:
            session.add(
                LeaveBalance(
                    employee_id=em.id,
                    leave_type_id=t.id,
                    year=year,
                    used_days=0,
                    quota=t.default_quota,
                )
            )
    session.commit()
