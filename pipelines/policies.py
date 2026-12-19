"""Ingest immutable policy versions and build local normalized BGE indexes."""

import hashlib
import json
import re
import unicodedata
from pathlib import Path
from typing import Any
from urllib.request import urlopen

import numpy as np
import onnxruntime as ort  # type: ignore[import-untyped]
import sqlalchemy as sa
from langchain_core.documents import Document

from backend.core.config import Settings
from backend.database import schema
from backend.database.engine import database
from backend.domain.policy import Policy, load

REV = "5c38ec7c405ec4b44b94cc5a9bb96e735b38267a"
FILES = {
    "tokenizer.json": "d241a60d5e8f04cc1b2b3e9ef7a4921b27bf526d9f6050ab90f9267a1f9e5c66",
    "onnx/model.onnx": "828e1496d7fabb79cfa4dcd84fa38625c0d3d21da474a00f08db0f559940cf35",
}
PREFIX = "Represent this sentence for searching relevant passages: "


def setup(folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    for name, digest in FILES.items():
        path = folder / Path(name).name
        if path.exists():
            data = path.read_bytes()
        else:
            with urlopen(
                f"https://huggingface.co/BAAI/bge-small-en-v1.5/resolve/{REV}/{name}", timeout=180
            ) as response:
                data = response.read()
        if hashlib.sha256(data).hexdigest() != digest:
            raise ValueError(f"Incorrect checksum for {name}")
        if not path.exists():
            path.write_bytes(data)


def tokenize(text: str, vocab: dict[str, int]) -> list[int]:
    """Uncased English BERT WordPiece with longest-prefix matching."""
    text = "".join(
        c for c in unicodedata.normalize("NFD", text.lower()) if unicodedata.category(c) != "Mn"
    )
    ids = [vocab["[CLS]"]]
    for word in re.findall(r"[^\W_]+|[^\w\s]|_", text):
        pieces = []
        start = 0
        while start < len(word):
            for end in range(len(word), start, -1):
                part = ("" if start == 0 else "##") + word[start:end]
                if part in vocab:
                    pieces.append(vocab[part])
                    start = end
                    break
            else:
                pieces = [vocab["[UNK]"]]
                break
        ids.extend(pieces)
    return ids[:511] + [vocab["[SEP]"]]


class Encoder:
    def __init__(self, folder: Path) -> None:
        self.vocab = json.loads((folder / "tokenizer.json").read_text(encoding="utf8"))["model"][
            "vocab"
        ]
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 2
        self.session = ort.InferenceSession(
            str(folder / "model.onnx"), sess_options=opts, providers=["CPUExecutionProvider"]
        )

    def encode(self, texts: list[str]) -> np.ndarray[Any, Any]:
        tokens = [tokenize(t, self.vocab) for t in texts]
        ids = np.zeros((len(tokens), max(map(len, tokens))), dtype=np.int64)
        for i, x in enumerate(tokens):
            ids[i, : len(x)] = x
        output = self.session.run(
            None,
            {
                "input_ids": ids,
                "attention_mask": (ids != 0).astype(np.int64),
                "token_type_ids": np.zeros_like(ids),
            },
        )[0]
        vectors = np.asarray(output[:, 0, :], dtype=np.float32)
        vectors /= np.linalg.norm(vectors, axis=1, keepdims=True)
        return vectors


def sections(policy: Policy) -> list[Document]:
    return [
        Document(
            page_content=f"{r.title}. {r.body()}",
            metadata={
                "source": policy.cite(r),
                "version": policy.version,
                "rule": r.id,
                "category": r.category,
                "start": policy.start.isoformat(),
                "end": policy.end.isoformat(),
            },
        )
        for r in policy.rules
    ]


def fingerprint(policy: Policy) -> str:
    return hashlib.sha256((REV + policy.model_dump_json()).encode()).hexdigest()


def ingest(engine: sa.Engine, policies: tuple[Policy, ...]) -> None:
    if not policies:
        raise ValueError("No policy documents")
    table = schema.policies
    with engine.begin() as conn:
        for p in policies:
            old = conn.scalar(sa.select(table.c.document).where(table.c.id == p.version))
            if old is None:
                conn.execute(
                    table.insert(),
                    dict(id=p.version, effective_from=p.start, document=p.model_dump_json()),
                )
            elif old != p.model_dump_json():
                raise ValueError("Publish edited rules under a new version")


def build(root: Path) -> None:
    folder = root / "bge"
    setup(folder)
    encoder = Encoder(folder)
    policies = load()
    db = database(root / "expenses.sqlite")
    try:
        ingest(db, policies)
    finally:
        db.dispose()
    for p in policies:
        vectors = encoder.encode([s.page_content for s in sections(p)])
        np.save(folder / f"{fingerprint(p)}.npy", vectors)
        print(p.version, vectors.shape)


if __name__ == "__main__":
    build(Settings().data_dir)
