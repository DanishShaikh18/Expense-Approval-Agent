"""Loopback-only Playwright fixture. Never uses the persistent ledger or API keys."""

import os
import shutil
import socket
import subprocess
import time
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread

import uvicorn
from alembic import command
from alembic.config import Config

from backend.api import create_app
from backend.core.config import Settings
from backend.database.engine import database
from backend.domain.policy import load
from pipelines.generation.enterprise import image, seed
from pipelines.generation.history import seed_database
from pipelines.policies import ingest

if __name__ == "__main__":
    with TemporaryDirectory() as folder:
        root = Path(folder)
        (root / "tessdata").mkdir()
        shutil.copy(Settings().data_dir / "tessdata/eng.traineddata", root / "tessdata")
        db = database(root / "expenses.sqlite")
        with db.connect() as conn:
            command.upgrade(Config("alembic.ini", attributes={"connection": conn}), "head")
        seed_database(db)
        day = date(2026, 12, 18)
        receipt = root / "transport.png"
        receipt.write_bytes(image(seed(db, day)[0]))
        ingest(db, load())
        db.dispose()
        keys = {"EMP001": "m" * 40, "EMP002": "e" * 40, "EMP011": "n" * 40, "EMP031": "f" * 40}
        app = create_app(Settings(data_dir=root, mode="replay"), keys=keys, today=lambda: day)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
            thread = Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
            thread.start()
            try:
                for _ in range(300):
                    if server.started:
                        break
                    time.sleep(0.1)
                else:
                    raise RuntimeError("Test server failed to start")
                result = subprocess.run(
                    ["node", "node_modules/@playwright/test/cli.js", "test"],
                    cwd="frontend",
                    env={
                        **os.environ,
                        "TRANSPORT_IMAGE": str(receipt),
                        "TEST_PORT": str(sock.getsockname()[1]),
                    },
                )
                raise SystemExit(result.returncode)
            finally:
                server.should_exit = True
                thread.join(timeout=10)
