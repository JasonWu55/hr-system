import os
from pathlib import Path

from sqlmodel import Session, SQLModel, create_engine

DB_PATH = os.getenv("HR_DB_PATH", "./data/hr.db")
Path(DB_PATH).parent.mkdir(parents=True, exist_ok=True)

engine = create_engine(
    f"sqlite:///{DB_PATH}", connect_args={"check_same_thread": False}
)


def create_db_and_tables() -> None:
    SQLModel.metadata.create_all(engine)


def get_session():
    with Session(engine) as session:
        yield session
