"""Single commit point for workspace state, command receipts and sequenced events."""
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
import os
import sqlite3
import tempfile
from pathlib import Path
from threading import Condition

from .atomic_io import replace_file
from .workspace_protocol import MAX_BODY, WorkspaceError, decode, encode, frame

_EVENT_LIMIT = 128
REPLAY_EVENTS = 2048
SSE_OVERHEAD = 64


def _read_only(*args, **kwargs):
    raise TypeError("Committed workspace state is read-only")


class _SnapshotDict(dict):
    # Preserve JSON encoding and existing read handlers' dict/list checks.
    __slots__ = ()
    __init__ = __setitem__ = __delitem__ = __ior__ = clear = pop = popitem = setdefault = update = _read_only

    def __deepcopy__(self, memo):
        return {key: deepcopy(value, memo) for key, value in self.items()}


class _SnapshotList(list):
    __slots__ = ()
    __init__ = __setitem__ = __delitem__ = __iadd__ = __imul__ = append = clear = extend = _read_only
    insert = pop = remove = reverse = sort = _read_only

    def __deepcopy__(self, memo):
        return [deepcopy(value, memo) for value in self]


def freeze_json(value):
    if isinstance(value, (_SnapshotDict, _SnapshotList)):
        return value
    if isinstance(value, dict):
        frozen = dict.__new__(_SnapshotDict)
        dict.__init__(frozen, ((key, freeze_json(item)) for key, item in value.items()))
        return frozen
    if isinstance(value, list):
        frozen = list.__new__(_SnapshotList)
        list.__init__(frozen, (freeze_json(item) for item in value))
        return frozen
    return value


@dataclass
class Transaction:
    """Detached state. Publish file generation pointers here after staging files."""
    state: dict
    events: list = field(default_factory=list)
    project_publications: dict = field(default_factory=dict)
    rollback_actions: list = field(default_factory=list)

    def publish_project(self, project_id, pointer):
        self.project_publications[project_id] = pointer

    def abort(self):
        for action in reversed(self.rollback_actions):
            action()

    def emit(self, code, *, phase, severity="info", reason=None, retryable=False,
             case_id=None, field=None, log_ref=None, task_id=None, slot_id=None,
             slot_generation=None, progress=None, result_generation=None, **identities):
        self.events.append({"code": code, "phase": phase, "severity": severity,
                            "reason": reason, "retryable": retryable, "case_id": case_id,
                            "field": field, "log_ref": log_ref, "task_id": task_id,
                            "slot_id": slot_id, "slot_generation": slot_generation,
                            "progress": progress, "result_generation": result_generation,
                            **identities})


class WorkspaceJournal:
    """The SQLite journal is authoritative; events.jsonl is its durable projection."""

    def __init__(self, directory, workspace_id, *, publish_project=None):
        self._publish_project = publish_project
        self.workspace_id = workspace_id
        self.path = directory / "events.jsonl"
        self.changed = Condition()
        self.stopped = False
        self.broken = False
        self._db = sqlite3.connect(directory / "transactions.sqlite3", isolation_level=None,
                                   check_same_thread=False)
        try:
            self._db.executescript("""
                PRAGMA journal_mode=DELETE;
                PRAGMA synchronous=FULL;
                CREATE TABLE IF NOT EXISTS workspace (id INTEGER PRIMARY KEY CHECK(id=1), uuid TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS state (id INTEGER PRIMARY KEY CHECK(id=1), body BLOB NOT NULL);
                CREATE TABLE IF NOT EXISTS receipts (
                    principal TEXT NOT NULL, method TEXT NOT NULL, key TEXT NOT NULL,
                    digest TEXT NOT NULL, status INTEGER NOT NULL, body BLOB NOT NULL,
                    PRIMARY KEY (principal, method, key)
                );
                CREATE TABLE IF NOT EXISTS events (seq INTEGER PRIMARY KEY, body BLOB NOT NULL);
                CREATE TABLE IF NOT EXISTS project_publications (project_id TEXT PRIMARY KEY, pointer BLOB NOT NULL);
                INSERT OR IGNORE INTO state VALUES (1, X'7b7d');
            """)
            self._db.execute("INSERT OR IGNORE INTO workspace VALUES (1, ?)", (workspace_id,))
            if self._db.execute("SELECT uuid FROM workspace WHERE id=1").fetchone() != (workspace_id,):
                raise ValueError("Journal workspace ID does not match the local binding")
            self._replay_publications()
            self._repair_projection()
            with self.changed:
                self._committed = freeze_json(self._load_state())
                self._last_event_seq = self._db.execute("SELECT coalesce(max(seq), 0) FROM events").fetchone()[0]
        except BaseException:
            self._db.close()
            raise

    def stop(self):
        with self.changed:
            self.stopped = True
            self.changed.notify_all()

    def close(self):
        self.stop()
        with self.changed:
            self._db.close()

    def _replay_publications(self):
        for project_id, pointer in list(self._db.execute(
                "SELECT project_id, pointer FROM project_publications ORDER BY project_id")):
            if self._publish_project is None:
                raise ValueError("Project publication requires the workspace repository")
            self._publish_project(project_id, decode(pointer))
            self._db.execute("DELETE FROM project_publications WHERE project_id=?", (project_id,))

    def _repair_projection(self):
        length = 0
        descriptor, name = tempfile.mkstemp(prefix=".events-", suffix=".tmp", dir=self.path.parent)
        stage = Path(name)
        try:
            with os.fdopen(descriptor, "wb") as stream:
                for (body,) in self._db.execute("SELECT body FROM events ORDER BY seq"):
                    length += stream.write(body + b"\n")
                stream.flush()
                os.fsync(stream.fileno())
            replace_file(stage, self.path)
            self._length = length
        finally:
            stage.unlink(missing_ok=True)

    def _check_projection(self):
        try:
            size = self.path.stat().st_size
        except FileNotFoundError:
            size = -1
        if size != self._length:
            self._repair_projection()
            return False
        return True

    def _ready(self):
        if self.stopped or self.broken:
            raise WorkspaceError("ServiceUnavailable", retryable=True)

    def _load_state(self):
        return json.loads(self._db.execute("SELECT body FROM state WHERE id=1").fetchone()[0])

    def snapshot(self, project=None):
        with self.changed:
            self._ready()
            watermark = self._last_event_seq
            raw = self._committed
            state = project(raw, watermark) if project else raw
            return {"workspace_id": self.workspace_id, "state": state, "last_event_seq": watermark}

    def read(self, request, handler, *, locked=False):
        with self.changed:
            self._ready()
            snapshot = self._committed
            if locked:
                return handler(request, snapshot)
        return handler(request, snapshot)

    def commit(self, principal, request, handler):
        """Check the durable receipt before calling a new transaction handler."""
        with self.changed:
            self._ready()
            key = (principal, request.method, request.params["idempotency_key"])
            digest = request.digest
            previous = self._db.execute(
                "SELECT digest, status, body FROM receipts WHERE principal=? AND method=? AND key=?",
                key).fetchone()
            if previous:
                if digest != previous[0]:
                    raise WorkspaceError("IdempotencyConflict", phase="commit")
                return previous[1], decode(previous[2])

            txn = Transaction(deepcopy(self._committed))
            try:
                receipt = {"result": handler(request, txn)}
                status = 200
            except WorkspaceError as error:
                txn.abort()
                if error.code not in {"PlanStale", "RevisionConflict", "AttemptStale"}:
                    raise
                status = error.status
                receipt = {"error": error.response()["error"]}
            except BaseException:
                txn.abort()
                raise

            bodies = []
            began = False
            try:
                frame({"jsonrpc": "2.0", "id": "x" * 128, **receipt})
                self._db.execute("BEGIN IMMEDIATE")
                began = True
                if status == 200:
                    state_body = encode(txn.state)
                    # Normalize exactly as on restart and sever all transaction/receipt aliases.
                    committed = freeze_json(json.loads(state_body))
                    self._db.execute("UPDATE state SET body=? WHERE id=1", (state_body,))
                    self._db.executemany("INSERT INTO project_publications VALUES (?, ?)",
                                         [(key, encode(value)) for key, value in txn.project_publications.items()])
                    if not txn.events:
                        txn.emit(request.method, phase="commit")
                    watermark = self._last_event_seq
                    for offset, declared in enumerate(txn.events, 1):
                        seq = watermark + offset
                        event = {name: request.params[name] for name in
                                 ("project_id", "simulation_id", "plan_id", "run_id", "attempt_id")}
                        event.update(declared, seq=seq, workspace_id=self.workspace_id,
                                     timestamp_utc=datetime.now(timezone.utc).isoformat())
                        body = encode(event)
                        if len(body) > MAX_BODY - SSE_OVERHEAD:
                            raise WorkspaceError("PayloadTooLarge", phase="events")
                        self._db.execute("INSERT INTO events VALUES (?, ?)", (seq, body))
                        bodies.append(body)
                self._db.execute("INSERT INTO receipts VALUES (?, ?, ?, ?, ?, ?)",
                                 (*key, digest, status, encode(receipt)))
                self._db.execute("COMMIT")
                if status == 200:
                    self._committed = committed
                    self._last_event_seq = watermark + len(bodies)
            except BaseException:
                if self._db.in_transaction:
                    self._db.execute("ROLLBACK")
                    txn.abort()
                elif not began:
                    txn.abort()
                else:
                    self.broken = True
                raise
            try:
                self._replay_publications()
                if self._check_projection() and bodies:
                    with self.path.open("ab") as stream:
                        for body in bodies:
                            self._length += stream.write(body + b"\n")
                        stream.flush()
                        os.fsync(stream.fileno())
            except (OSError, ValueError, sqlite3.Error) as error:
                self.broken = True
                raise WorkspaceError("ServiceUnavailable", phase="projection", retryable=True) from error
            finally:
                self.changed.notify_all()
            return status, receipt

    def receipt(self, principal, method, key):
        with self.changed:
            self._ready()
            row = self._db.execute(
                "SELECT status, body FROM receipts WHERE principal=? AND method=? AND key=?",
                (principal, method, key)).fetchone()
            return {"status": row[0], "receipt": decode(row[1])} if row else None

    def append_event(self, code, *, phase, **fields):
        """Append dispatch telemetry independently of the immutable plan bodies."""
        with self.changed:
            self._ready()
            txn = Transaction({})
            txn.emit(code, phase=phase, **fields)
            declared = txn.events[0]
            seq = self._last_event_seq + 1
            event = dict.fromkeys(("project_id", "simulation_id", "plan_id", "run_id", "attempt_id"))
            event.update(declared, seq=seq, workspace_id=self.workspace_id,
                         timestamp_utc=datetime.now(timezone.utc).isoformat())
            body = encode(event)
            if len(body) > MAX_BODY - SSE_OVERHEAD:
                raise WorkspaceError("PayloadTooLarge", phase="events")
            self._db.execute("INSERT INTO events VALUES (?, ?)", (seq, body))
            self._last_event_seq = seq
            try:
                if self._check_projection():
                    with self.path.open("ab") as stream:
                        self._length += stream.write(body + b"\n")
                        stream.flush()
                        os.fsync(stream.fileno())
            except OSError as error:
                self.broken = True
                raise WorkspaceError("ServiceUnavailable", phase="projection", retryable=True) from error
            finally:
                self.changed.notify_all()

    def _check_cursor(self, cursor):
        watermark = self._last_event_seq
        if not self._check_projection() or not max(0, watermark - REPLAY_EVENTS) <= cursor <= watermark:
            raise WorkspaceError("SnapshotRequired", phase="events", retryable=True)

    def check_cursor(self, cursor):
        with self.changed:
            self._ready()
            self._check_cursor(cursor)

    def events_after(self, cursor, *, wait):
        with self.changed:
            self.changed.wait_for(
                lambda: self.stopped or self.broken or self._last_event_seq != cursor, timeout=wait)
            self._ready()
            self._check_cursor(cursor)
            rows = list(self._db.execute(
                "SELECT seq, body FROM events WHERE seq > ? ORDER BY seq LIMIT ?",
                (cursor, _EVENT_LIMIT)))
            if any(seq != cursor + index for index, (seq, _) in enumerate(rows, 1)):
                raise WorkspaceError("SnapshotRequired", phase="events", retryable=True)
            return rows
