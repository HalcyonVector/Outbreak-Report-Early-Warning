"""Normalized metadata and source-coverage receipts."""

import json
import sqlite3
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

SIGNALS = frozenset({"gdelt", "reliefweb", "idsp", "africa_cdc", "cdc_han"})
LABELS = frozenset({"who", "ecdc"})


@dataclass(frozen=True)
class Document:
    source: str
    native_id: str
    published: date
    available: date
    url: str
    title: str
    snippet: str = ""
    publisher: str = ""
    language: str = "und"
    country: str = ""
    admin1: str = ""
    fetched_at: str = ""
    source_url: str = ""
    raw_sha256: str = ""
    license: str = "publisher terms"

    def __post_init__(self):
        if self.source not in SIGNALS | LABELS or not self.native_id or not self.title or not self.url:
            raise ValueError("Document requires a supported source, ID, title and URL")
        if self.available < self.published:
            raise ValueError("Availability cannot precede publication")

    @property
    def id(self) -> str:
        return f"{self.source}:{self.native_id}"

    @classmethod
    def from_dict(cls, row: dict):
        return cls(**{**row, "published": date.fromisoformat(row["published"]),
                      "available": date.fromisoformat(row["available"])})


def utc_now() -> datetime:
    return datetime.now(UTC)


def canonical_json(value) -> bytes:
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                       allow_nan=False, default=str) + "\n").encode("utf-8")


@contextmanager
def database(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=60)
    try:
        with db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS documents (
                    id TEXT PRIMARY KEY, source TEXT NOT NULL, published TEXT NOT NULL,
                    available TEXT NOT NULL, row TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS documents_available ON documents(source, available);
                CREATE TABLE IF NOT EXISTS collections (
                    id INTEGER PRIMARY KEY, source TEXT NOT NULL, start TEXT NOT NULL, end TEXT NOT NULL,
                    fetched_at TEXT NOT NULL, status TEXT NOT NULL, count INTEGER NOT NULL, detail TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS indicators (
                    country TEXT NOT NULL, year INTEGER NOT NULL, indicator TEXT NOT NULL,
                    available TEXT NOT NULL, value REAL NOT NULL, source_url TEXT NOT NULL,
                    PRIMARY KEY (country, year, indicator, available)
                );
                CREATE TABLE IF NOT EXISTS regions (country TEXT PRIMARY KEY, region TEXT NOT NULL);
            """)
            yield db
    finally:
        db.close()


def store_documents(db, documents) -> int:
    before = db.total_changes
    db.executemany("INSERT OR IGNORE INTO documents VALUES (?, ?, ?, ?, ?)", (
        (row.id, row.source, row.published.isoformat(), row.available.isoformat(),
         canonical_json(asdict(row)).decode()) for row in documents
    ))
    return db.total_changes - before


def documents(db) -> list[Document]:
    rows = db.execute("SELECT row FROM documents ORDER BY available, id")
    return [Document.from_dict(json.loads(row)) for (row,) in rows]


def record_collection(db, source, start, end, status, count, detail=""):
    db.execute("INSERT INTO collections (source,start,end,fetched_at,status,count,detail) VALUES (?,?,?,?,?,?,?)",
               (source, str(start), str(end), utc_now().isoformat(), status, count, detail))


def coverage(db, *, closed_labels=True) -> dict[str, list[tuple[date, date]]]:
    intervals = {}
    for source, start, end, fetched in db.execute(
        "SELECT DISTINCT source,start,end,fetched_at FROM collections WHERE status = 'ok' ORDER BY source,start,end"
    ):
        lower, upper = date.fromisoformat(start), date.fromisoformat(end)
        if closed_labels and source in LABELS:
            upper = min(upper, date.fromisoformat(fetched[:10]) - timedelta(days=1))
        if lower <= upper:
            period = (lower, upper)
            if period not in intervals.setdefault(source, []):
                intervals[source].append(period)
    return intervals
