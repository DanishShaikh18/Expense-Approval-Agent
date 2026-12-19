import sqlite3
from pathlib import Path

from sqlalchemy import URL, Connection, Engine, create_engine, event

from backend.core.config import Settings


def database(path: Path | None = None) -> Engine:
    path = path or Settings().data_dir / "expenses.sqlite"
    path.parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(URL.create("sqlite", database=str(path)), connect_args={"timeout": 10})

    @event.listens_for(engine, "connect")
    def enable_constraints(db: sqlite3.Connection, _: object) -> None:
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA recursive_triggers=ON")
        db.isolation_level = None

    @event.listens_for(engine, "begin")
    def begin(connection: Connection) -> None:
        mode = " IMMEDIATE" if connection.get_execution_options().get("immediate") else ""
        connection.exec_driver_sql("BEGIN" + mode)

    return engine
