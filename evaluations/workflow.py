"""Exercise local API and durable review on an isolated seeded database."""

import argparse
import base64
import json
import secrets
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient

from backend.api import create_app
from backend.core.config import Settings
from backend.database.engine import database
from backend.domain.policy import REQUIRED, RISKS, load
from pipelines.generation.history import seed_database
from pipelines.policies import ingest


def smoke(mode: str) -> None:
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        if mode != "replay":
            (root / "tessdata").mkdir()
            shutil.copy(Settings().data_dir / "tessdata" / "eng.traineddata", root / "tessdata")
        cfg = Settings(data_dir=root, mode="live" if mode in ("vision", "text") else "replay")
        db = database(root / "expenses.sqlite")
        try:
            with db.connect() as conn:
                command.upgrade(Config("alembic.ini", attributes={"connection": conn}), "head")
            seed_database(db)
            ingest(db, load())
        finally:
            db.dispose()
        employee, reviewer = secrets.token_urlsafe(), secrets.token_urlsafe()
        keys = {"EMP002": employee, "EMP001": reviewer}
        image = Path("data/fixtures/ocr/R019-clean.png").read_bytes()
        body = dict(
            claim_id="demo",
            expense_date="2026-04-08",
            amount_minor=33349,
            currency="USD",
            category="airfare",
            image_base64=base64.b64encode(image).decode(),
            mode=mode,
        )
        with TestClient(create_app(cfg, keys=keys)) as client:
            result = (
                client.post("/claims", headers={"Authorization": "Bearer " + employee}, json=body)
                .raise_for_status()
                .json()
            )
            assert result["status"] == "review"
            assert result["evidence"]["total_minor"] == 33349, result["evidence"]["quality_flags"]
        with TestClient(create_app(cfg, keys=keys)) as client:
            client.headers.update({"Authorization": "Bearer " + reviewer})
            item = client.get("/claims/demo").raise_for_status().json()
            if mode == "replay":
                facts = item["facts"]
                facts["checks"] = {k: k in REQUIRED for k in REQUIRED | RISKS}
                correction = dict(
                    justification="Checked synthetic itinerary",
                    revision=0,
                    facts=facts,
                    evidence=item["evidence"],
                )
                item = (
                    client.post("/claims/demo/corrections", json=correction)
                    .raise_for_status()
                    .json()
                )
            action = "approve" if mode == "replay" else "reject"
            final = client.post(
                "/claims/demo/review",
                json=dict(
                    action=action,
                    revision=item["revision"],
                    justification="Synthetic demo decision",
                ),
            )
            final.raise_for_status()
            trace = client.get("/claims/demo/trace").raise_for_status().json()
            assert trace["status"] == ("approved" if action == "approve" else "rejected")
            print(json.dumps(dict(mode=mode, status=trace["status"], nodes=trace["nodes"])))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=["replay", "ocr", "text", "vision"], default="replay")
    smoke(parser.parse_args().mode)
