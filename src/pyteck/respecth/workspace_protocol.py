"""Wire validation and stable JSON-RPC errors shared by the service and client."""
from dataclasses import dataclass
import hashlib
import json
import re

PROTOCOL_VERSION = 1
RPC_PATH = "/v1/rpc"
EVENTS_PATH = "/v1/events"
MAX_BODY = 1024 * 1024
IDENTITY_FIELDS = ("project_id", "simulation_id", "plan_id", "config_digest", "run_id", "attempt_id")
PARAM_FIELDS = frozenset((*IDENTITY_FIELDS, "protocol_version", "workspace_id", "instance_id",
                          "request_id", "idempotency_key", "expected_revision", "payload"))
_IDENTIFIER = re.compile(r"[A-Za-z0-9_.:-]{1,128}")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_CODES = {
    "InvalidRequest": (400, -32600), "ParseError": (400, -32700),
    "MethodNotFound": (404, -32601), "Unauthorized": (401, -32001),
    "Forbidden": (403, -32003), "PlanStale": (409, -32010),
    "RevisionConflict": (409, -32011), "IdempotencyConflict": (409, -32012),
    "AttemptStale": (409, -32013), "SnapshotRequired": (409, -32014),
    "WorkspaceLocked": (423, -32023), "Busy": (429, -32029),
    "PayloadTooLarge": (413, -32041), "WorkspaceActive": (423, -32024),
    "InvalidValue": (422, -32042), "SelectorMismatch": (422, -32043),
    "LegacyWriteDisabled": (423, -32025), "NotAvailable": (422, -32044),
    "InternalError": (500, -32603), "ServiceUnavailable": (503, -32053),
}


class WorkspaceError(ValueError):
    def __init__(self, code, *, differences=(), phase="service", retryable=False, **details):
        self.code = code
        self.status, self.rpc_code = _CODES[code]
        self.details = {"code": code, "phase": phase, "retryable": retryable,
                        "differences": list(differences), "field": None, **details}
        message = details.get("message")
        super().__init__(f"{self.status} {code}" + (f": {message}" if message else ""))

    def response(self, request_id=None):
        return {"jsonrpc": "2.0", "id": request_id,
                "error": {"code": self.rpc_code, "message": self.code, "data": self.details}}


class WorkspaceLocked(WorkspaceError):
    def __init__(self, message=None):
        super().__init__("WorkspaceLocked", phase="lock", retryable=True, message=message)


def encode(value):
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"),
                      allow_nan=False).encode("ascii")


def frame(value):
    body = encode(value)
    if len(body) > MAX_BODY:
        raise WorkspaceError("PayloadTooLarge", phase="transport")
    return body


def decode(data):
    def unique(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError("duplicate JSON member")
            result[key] = value
        return result

    value = json.loads(data.decode("utf-8"), object_pairs_hook=unique)
    # Reject NaN, Infinity, and float overflow during decoding.
    encode(value)
    return value


_ABSOLUTE = re.compile(r'(?i)(?:[a-z]:[/\\]|\\\\|(?<![\w/])/(?!/))[^"<>|\r\n]*')


def public_data(value):
    """Project JSON without runtime descriptors or host path fragments."""
    if isinstance(value, dict):
        return {public_data(key): public_data(item) for key, item in value.items()
                if key not in {"runtime", "backend_runtime", "_backend_runtime", "installation",
                               "adapter_sources", "history_path", "prepared_dir", "ansys_dir"}}
    if isinstance(value, (tuple, list)):
        return [public_data(item) for item in value]
    if isinstance(value, str):
        return _ABSOLUTE.sub("[local path]", value)
    if isinstance(value, float):
        from math import isfinite
        return value if isfinite(value) else None
    return value


def identifier(value):
    return isinstance(value, str) and _IDENTIFIER.fullmatch(value) is not None


@dataclass(frozen=True)
class Request:
    method: str
    params: dict

    @property
    def id(self):
        return self.params["request_id"]

    @property
    def digest(self):
        semantic = {k: v for k, v in self.params.items() if k not in
                    {"instance_id", "request_id", "idempotency_key"}}
        return hashlib.sha256(encode(semantic)).hexdigest()

    @classmethod
    def parse(cls, item):
        if (not isinstance(item, dict) or item.keys() != {"jsonrpc", "method", "id", "params"}
                or item["jsonrpc"] != "2.0" or not identifier(item["method"])):
            raise WorkspaceError("InvalidRequest")
        p = item["params"]
        if (not isinstance(p, dict) or p.keys() != PARAM_FIELDS
                or type(p["protocol_version"]) is not int or p["protocol_version"] != PROTOCOL_VERSION
                or not all(identifier(p[k]) for k in ("workspace_id", "instance_id", "request_id"))
                or item["id"] != p["request_id"] or not isinstance(p["payload"], dict)):
            raise WorkspaceError("InvalidRequest")
        for field in (*IDENTITY_FIELDS, "idempotency_key"):
            if p[field] is not None and not identifier(p[field]):
                raise WorkspaceError("InvalidRequest")
        if p["config_digest"] is not None and not _DIGEST.fullmatch(p["config_digest"]):
            raise WorkspaceError("InvalidRequest")
        revision = p["expected_revision"]
        if (revision is not None and not (type(revision) is int and revision >= 0)
                and not (isinstance(revision, str) and re.fullmatch(r"r[0-9]{6,}", revision))):
            raise WorkspaceError("InvalidRequest")
        return cls(item["method"], p)
