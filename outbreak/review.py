"""Build deterministic review queues and score human extraction annotations."""

import hashlib
import json
from collections import defaultdict, deque
from dataclasses import asdict

from .extract import extract
from .publish import write_atomic
from .store import LABELS, canonical_json

FIELDS = ("disease", "country", "admin1", "cases", "deaths", "unusual")


def sample_for_review(documents, output, size=300, *, include_labels=False):
    strata = defaultdict(list)
    for row in documents:
        if include_labels or row.source not in LABELS:
            strata[row.source, row.language].append(row)
    queues = [deque(sorted(group, key=lambda row: hashlib.sha256(f"review-v1:{row.id}".encode()).digest()))
              for _, group in sorted(strata.items())]
    sampled = []
    while queues and len(sampled) < size:
        for queue in queues:
            sampled.append(queue.popleft())
            if len(sampled) == size:
                break
        queues = [queue for queue in queues if queue]
    rows = ({"id": row.id, "url": row.url, "source": row.source, "language": row.language, "title": row.title,
             "snippet": row.snippet, "source_country": row.country, "source_admin1": row.admin1,
             "reviewer": None, "mentions": None} for row in sampled)
    write_atomic(output, b"".join(canonical_json(row) for row in rows))
    return {"requested": size, "sampled": len(sampled), "reviewed": 0}


def score_review(documents, annotations):
    indexed = {row.id: row for row in documents}
    counts = {field: [0, 0, 0] for field in ("pair", *FIELDS)}
    reviewed = set()
    for line in annotations.read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        if row["mentions"] is None:
            continue
        native_id = row["id"]
        if native_id in reviewed or native_id not in indexed or not row.get("reviewer"):
            raise ValueError(f"Unknown, duplicate or unattributed review row: {native_id}")
        reviewed.add(native_id)
        expected = row["mentions"]
        predicted = [asdict(item) for item in extract(indexed[native_id])]
        for field, values in counts.items():
            if field == "pair":
                true = {(item["disease"], item["country"]) for item in expected}
                actual = {(item["disease"], item["country"]) for item in predicted}
            elif field in {"disease", "country"}:
                true = {item[field] for item in expected}
                actual = {item[field] for item in predicted}
            else:
                true = {(item["disease"], item["country"], item.get(field)) for item in expected
                        if item.get(field) not in (None, "")}
                actual = {(item["disease"], item["country"], item.get(field)) for item in predicted
                          if item.get(field) not in (None, "")}
            values[0] += len(true & actual)
            values[1] += len(actual)
            values[2] += len(true)
    metrics = {}
    for field, (hits, predicted, expected) in counts.items():
        metrics[field] = {"precision": hits / predicted if predicted else None,
                          "recall": hits / expected if expected else None,
                          "f1": 2 * hits / (predicted + expected) if predicted + expected else None,
                          "expected": expected, "predicted": predicted}
    return {"reviewed": len(reviewed), "target": 300, "metrics": metrics}
