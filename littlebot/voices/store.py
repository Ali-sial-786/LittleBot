"""Voiceprints of the people on Who's who, in LittleBot's database (never a recording).

The people themselves are the face recognition's (``littlebot.vision.faces.PeopleStore``, table
``face_people``): one list of the family, with a name and a role each. This adds ``voice_samples``: per
sample, the voiceprint's numbers (512 float32 for the usual model, 2 KB, and 192 of the second one), which models
made them, whether it came from the dashboard's recording or was learned in a chat, how many seconds of talking are
behind it, and when. The table only accepts numbers of at most 2 KB, far too small to hold sound. Deleting a person
deletes their voiceprints too (``ON DELETE CASCADE``); deleted rows are overwritten on disk (``secure_delete``, set by
PeopleStore).

What the second model made of a voice (littlebot/voices/likeness.py) stands in columns of its own: a voiceprint from
before there was one still counts, and a LittleBot that doesn't know of it reads the first half as ever.
"""

from __future__ import annotations

import dataclasses
import datetime as _dt
import threading
from typing import Any

import numpy as np

from littlebot.vision.faces import PeopleStore
from littlebot.voices.engine import unit
from littlebot.voices.likeness import halves, side_by_side

RECORDED = "dashboard"  # a sample from the dashboard's "Record voice"
LEARNED = "chat"  # a sample learned during a voice chat
MAX_RECORDED = 8  # per person: two recordings; the oldest goes first
MAX_LEARNED = 8  # per person, learned in chats; the oldest goes first (recordings are never pushed out by these)
USUAL_S = {RECORDED: 3.0, LEARNED: 2.0}  # talking behind a voiceprint from before that was written down

_SCHEMA = """
-- a voiceprint per sample (at most 512 float32 numbers), never a recording
CREATE TABLE IF NOT EXISTS voice_samples (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    person_id INTEGER NOT NULL REFERENCES face_people(id) ON DELETE CASCADE,
    features BLOB NOT NULL CHECK (length(features) BETWEEN 256 AND 2048 AND length(features) % 4 = 0),
    model TEXT NOT NULL,
    source TEXT NOT NULL CHECK (source IN ('dashboard', 'chat')),
    taken_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS voice_samples_person ON voice_samples (person_id, id);
"""


@dataclasses.dataclass(frozen=True, eq=False)
class Voice:
    """Someone LittleBot may recognise by voice: the average of their voiceprints (unit length, never shown or sent),
    of ``samples`` voiceprints with ``seconds`` of talking behind them."""

    id: int
    name: str
    role: str
    centre: np.ndarray = dataclasses.field(repr=False)
    samples: int = 1
    seconds: float = 3.0

    @property
    def label(self) -> str:
        return f"{self.name} ({self.role})" if self.role else self.name


def _utc_now() -> str:
    return _dt.datetime.now(_dt.UTC).replace(microsecond=0).isoformat()


def _average(samples: list[tuple[np.ndarray, np.ndarray | None, float]]) -> np.ndarray:
    """One voiceprint of several (the first model's half, the second's or None, seconds of talking behind it): both
    models' as soon as one of them has it."""
    first = unit(sum(v * np.float32(s) for v, _, s in samples))
    more = [(v, s) for _, v, s in samples if v is not None]
    if not more or len({v.size for v, _ in more}) > 1:
        return first
    return side_by_side(first, unit(sum(v * np.float32(s) for v, s in more)))


class VoiceStore:
    """Voiceprints per person (thread-safe: the DB locks). ``model``: the model file's name; samples another
    model made are ignored (they don't compare) until deleted. ``second``: the second model's, or ""; what another
    second model made of a sample is ignored too."""

    def __init__(self, db: Any, model: str, second: str = "") -> None:
        self.db = db
        self.people = PeopleStore(db)  # the family list (and secure_delete)
        db.executescript(_SCHEMA)
        have = {r["name"] for r in db.query("PRAGMA table_info(voice_samples)")}
        for column in ("speech_s REAL", "second BLOB", "second_model TEXT"):
            if column.split()[0] not in have:
                db.execute(f"ALTER TABLE voice_samples ADD COLUMN {column}")
        self.model, self.second = model, second
        self._lock = threading.Lock()
        self._version = 0
        self._cache: tuple[tuple[int, int, int], dict[int, tuple[np.ndarray, int, float]]] | None = None

    # -- reads
    def counts(self) -> dict[int, dict[str, Any]]:
        """Per person: how many voiceprints (recorded / learned) and the newest's date. Never the numbers."""
        rows = self.db.query("SELECT person_id, source, COUNT(*) AS n, MAX(taken_at) AS last FROM voice_samples "
                             "WHERE model = ? GROUP BY person_id, source", (self.model,))
        out: dict[int, dict[str, Any]] = {}
        for r in rows:
            c = out.setdefault(int(r["person_id"]), {"samples": 0, "recorded": 0, "learned": 0, "last_at": None})
            c["samples"] += int(r["n"])
            c["recorded" if r["source"] == RECORDED else "learned"] += int(r["n"])
            c["last_at"] = max(filter(None, (c["last_at"], r["last"])), default=None)
        return out

    def count(self, person_id: int) -> int:
        return int(self.counts().get(int(person_id), {}).get("samples", 0))

    def known(self) -> list[Voice]:
        """Everyone with at least one voiceprint, with their average: what was made of more talking counts more (the
        averages are cached until a change)."""
        row = self.db.query_one("SELECT COUNT(*) AS n, COALESCE(MAX(id), 0) AS m FROM voice_samples WHERE model = ?",
                                (self.model,))
        key = (self._version, int(row["n"]), int(row["m"])) if row else (self._version, 0, 0)
        cached = self._cache
        if cached is not None and cached[0] == key:
            centres = cached[1]
        else:
            grouped: dict[int, list[tuple[np.ndarray, np.ndarray | None, float]]] = {}
            for r in self.db.query("SELECT person_id, features, second, second_model, source, speech_s FROM "
                                   "voice_samples WHERE model = ? ORDER BY id", (self.model,)):
                try:
                    v = unit(np.frombuffer(r["features"], dtype="<f4"))
                    more = unit(np.frombuffer(r["second"], dtype="<f4")) \
                        if r["second"] and self.second and r["second_model"] == self.second else None
                except ValueError:
                    continue
                seconds = float(r["speech_s"] or USUAL_S.get(r["source"], 2.0))
                grouped.setdefault(int(r["person_id"]), []).append((v, more, seconds))
            centres = {pid: (_average(vs), len(vs), sum(s for _, _, s in vs))
                       for pid, vs in sorted(grouped.items()) if len({v.size for v, _, _ in vs}) == 1}
            self._cache = (key, centres)
        names = {int(r["id"]): r for r in self.db.query("SELECT id, name, role FROM face_people")}
        return [Voice(pid, names[pid]["name"], names[pid]["role"] or "", centre, n, seconds)
                for pid, (centre, n, seconds) in centres.items() if pid in names]

    def has_samples(self) -> bool:
        return self.db.query_one("SELECT 1 AS x FROM voice_samples WHERE model = ? LIMIT 1", (self.model,)) is not None

    # -- writes
    def add(self, person_id: int, features: Any, source: str, speech_s: float | None = None) -> int:
        """Keep one voiceprint for ``person_id`` (made of ``speech_s`` seconds of talking); how many they have now. Past
        the limit for its kind (MAX_RECORDED / MAX_LEARNED) the oldest of that kind goes."""
        if self.people.person(person_id) is None:
            raise KeyError("That person isn't on the list.")
        if source not in (RECORDED, LEARNED):
            raise ValueError("unknown voiceprint source")
        first, second = halves(unit(features))
        blob, more = first.astype("<f4").tobytes(), second.astype("<f4").tobytes() if second is not None else None
        limit = MAX_RECORDED if source == RECORDED else MAX_LEARNED
        with self._lock, self.db.transaction() as db:
            db.execute("INSERT INTO voice_samples (person_id, features, model, source, taken_at, speech_s, second, "
                       "second_model) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                       (int(person_id), blob, self.model, source, _utc_now(),
                        round(float(speech_s), 1) if speech_s else None, more, self.second if more else None))
            db.execute("DELETE FROM voice_samples WHERE person_id = ? AND source = ? AND id NOT IN (SELECT id FROM "
                       "voice_samples WHERE person_id = ? AND source = ? ORDER BY id DESC LIMIT ?)",
                       (int(person_id), source, int(person_id), source, limit))
            self._version += 1
        return self.count(person_id)

    def newest(self) -> int:
        """The id of the voiceprint that was kept last (anybody's): what comes now has a higher one."""
        row = self.db.query_one("SELECT COALESCE(MAX(id), 0) AS m FROM voice_samples")
        return int(row["m"]) if row else 0

    def forget(self, person_id: int, *, learned_after: int | None = None) -> int:
        """Delete every voiceprint of ``person_id`` (any model), or only what was learned in a chat after the one with that id
        (``newest``); how many."""
        only = "" if learned_after is None else " AND source = ? AND id > ?"
        with self._lock:
            cur = self.db.execute("DELETE FROM voice_samples WHERE person_id = ?" + only,
                                  (int(person_id), *(() if learned_after is None else (LEARNED, int(learned_after)))))
            self._version += 1
        self.people._flush()  # noqa: SLF001 - the same database file: push overwritten pages out of the WAL
        return cur.rowcount

    def forget_all(self) -> int:
        with self._lock:
            cur = self.db.execute("DELETE FROM voice_samples")
            self._version += 1
        self.people._flush()  # noqa: SLF001
        return cur.rowcount


__all__ = ["LEARNED", "MAX_LEARNED", "MAX_RECORDED", "RECORDED", "Voice", "VoiceStore"]
