"""Native workspace client with one reusable pinned RPC connection and separate SSE."""
from contextlib import contextmanager
from datetime import datetime, timezone
from ipaddress import IPv4Address
from functools import partial
import hashlib
import hmac
import http.client
import re
import ssl
from threading import Lock
import time
from urllib.error import HTTPError
from urllib.request import (
    HTTPSHandler, HTTPRedirectHandler, ProxyHandler, Request, build_opener,
)
import uuid

import psutil

from .workspace_protocol import identifier

from .workspace_identity import identify
from .workspace_protocol import (
    EVENTS_PATH, IDENTITY_FIELDS, MAX_BODY, PROTOCOL_VERSION, RPC_PATH,
    WorkspaceError, decode, frame,
)


class CertificateMismatch(ConnectionError):
    pass


class StaleDiscovery(ConnectionError):
    pass


class _PinnedHTTPS(http.client.HTTPSConnection):
    def __init__(self, host, *, pin, **kwargs):
        self.pin = pin
        if not re.fullmatch(r"127\.0\.0\.1:[0-9]{1,5}", host):
            raise ValueError("Client requires a numeric loopback endpoint")
        super().__init__(host, **kwargs)

    def connect(self):
        if self._tunnel_host is not None:
            raise ConnectionError("Proxy tunnels are disabled")
        super().connect()
        try:
            cert = self.sock.getpeercert(binary_form=True)
            if cert is None or not hmac.compare_digest(hashlib.sha256(cert).hexdigest(), self.pin):
                raise CertificateMismatch("Workspace TLS certificate fingerprint mismatch")
            from cryptography import x509

            leaf = x509.load_der_x509_certificate(cert)
            now = datetime.now(timezone.utc)
            names = leaf.extensions.get_extension_for_class(x509.SubjectAlternativeName)
            if (not leaf.not_valid_before_utc <= now < leaf.not_valid_after_utc
                    or IPv4Address("127.0.0.1") not in names.value.get_values_for_type(x509.IPAddress)):
                raise CertificateMismatch("Workspace TLS certificate is expired or lacks its loopback identity")
        except BaseException:
            self.close()
            raise


def _client_tls():
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE  # The per-instance DER pin is mandatory in connect().
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    return context


class _HTTPSHandler(HTTPSHandler):
    def __init__(self, pin):
        self.pin = pin
        super().__init__(context=_client_tls())

    def https_open(self, request):
        return self.do_open(partial(_PinnedHTTPS, pin=self.pin), request, context=self._context)


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_UNSET = object()
_RPC_REUSE_WINDOW = 1.5


def _rpc_headers(info, token):
    return {"Authorization": f"Bearer {token}", "X-Workspace-ID": info["workspace_id"],
            "X-Instance-ID": info["instance_id"]}


class WorkspaceClient:
    def __init__(self, root, *, timeout=5):
        self.identity = identify(root)
        self.timeout = timeout
        self._rpc_lock = Lock()
        self._idle_rpc = None
        self._rpc_epoch = 0

    def __del__(self):
        idle = getattr(self, "_idle_rpc", None)
        if idle is not None:
            idle[2].close()

    def close(self):
        """Release the idle RPC socket. The client may be used again."""
        with self._rpc_lock:
            self._rpc_epoch += 1
            if self._idle_rpc is not None:
                self._idle_rpc[2].close()
                self._idle_rpc = None

    def _credentials(self):
        info = decode(self.identity.discovery.read_bytes())
        if (not isinstance(info, dict) or info.keys() !=
                {"protocol", "workspace_id", "instance_id", "port", "pid", "process_start", "cert_pin"}
                or type(info.get("protocol")) is not int or info["protocol"] != PROTOCOL_VERSION
                or type(info.get("port")) is not int
                or not 0 < info["port"] < 65536
                or not identifier(info.get("cert_pin"))
                or not re.fullmatch(r"[0-9a-f]{64}", info["cert_pin"])
                or not identifier(info.get("workspace_id"))
                or not re.fullmatch(r"[0-9a-f]{32}", info["workspace_id"])
                or not identifier(info.get("instance_id"))
                or not re.fullmatch(r"[0-9a-f]{32}", info["instance_id"])):
            raise ConnectionError("Invalid workspace discovery record")
        try:
            if (type(info["pid"]) is not int or info["pid"] <= 0
                    or psutil.Process(info["pid"]).create_time() != info["process_start"]):
                raise StaleDiscovery("Workspace discovery is stale")
        except psutil.NoSuchProcess as error:
            raise StaleDiscovery("Workspace discovery refers to a stopped process") from error
        except psutil.Error as error:
            raise ConnectionError("Workspace discovery PID cannot be verified") from error
        ticket = decode(self.identity.credential(info["instance_id"]).read_bytes())
        token = ticket.get("token") if isinstance(ticket, dict) else None
        if not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9_-]{64}", token):
            raise ConnectionError("Invalid workspace credential")
        return info, token

    @contextmanager
    def _open(self, path, info, token, *, body=None, last_id=None, expected_id=None):
        # An explicit empty ProxyHandler defeats environment and system proxies.
        opener = build_opener(ProxyHandler({}), _HTTPSHandler(info["cert_pin"]), _NoRedirect())
        headers = _rpc_headers(info, token)
        if body is not None:
            headers["Content-Type"] = "application/json"
        if last_id is not None:
            headers["Last-Event-ID"] = str(last_id)
        url = f"https://127.0.0.1:{info['port']}{path}"
        try:
            response = opener.open(Request(url, data=body, headers=headers), timeout=self.timeout)
        except HTTPError as error:
            with error:
                self._raise_error(error, error.code, expected_id)
        with response:
            yield response

    def _raise_error(self, response, status, expected_id):
        if 300 <= status < 400:
            raise ConnectionError("Workspace HTTP redirect was refused") from None
        if response.headers.get_content_type() == "application/json":
            self._raise_rpc_error(self._decode_response(response), status, expected_id)
        raise ConnectionError(f"Unexpected workspace HTTP status {status}") from None

    @staticmethod
    def _raise_rpc_error(result, status, expected_id):
        try:
            failure_data = result["error"]
            data = dict(failure_data["data"])
            code = data.pop("code")
            failure = WorkspaceError(code, **data)
            if (set(result) == {"jsonrpc", "id", "error"} and result["jsonrpc"] == "2.0"
                    and result["id"] in (expected_id, None) and failure.status == status
                    and failure_data["code"] == failure.rpc_code
                    and failure_data["message"] == failure.code):
                raise failure from None
        except (KeyError, TypeError) as invalid:
            raise ConnectionError("Malformed workspace error receipt") from invalid
        raise ConnectionError(f"Unexpected workspace HTTP status {status}") from None

    @staticmethod
    def _decode_response(response):
        body = response.read(MAX_BODY + 1)
        if len(body) > MAX_BODY:
            raise ConnectionError("Workspace response exceeds the JSON limit")
        return decode(body)

    def _call_rpc(self, connection, info, token, method, payload, idempotency_key, expected_revision, identities):
        request_id = uuid.uuid4().hex
        params = {name: identities.get(name) for name in IDENTITY_FIELDS}
        params.update(protocol_version=PROTOCOL_VERSION, workspace_id=info["workspace_id"],
                      instance_id=info["instance_id"], request_id=request_id,
                      idempotency_key=idempotency_key, expected_revision=expected_revision,
                      payload={} if payload is None else payload)
        body = frame({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params})
        connection.request("POST", RPC_PATH, body=body,
                           headers={**_rpc_headers(info, token), "Content-Type": "application/json"})
        with connection.getresponse() as response:
            if 300 <= response.status < 400:
                raise ConnectionError("Workspace HTTP redirect was refused")
            lengths = response.headers.get_all("Content-Length", [])
            if (len(lengths) != 1 or not re.fullmatch(r"[0-9]{1,7}", lengths[0])
                    or not 0 < int(lengths[0]) <= MAX_BODY or "Transfer-Encoding" in response.headers
                    or response.headers.defects or response.headers.get_content_type() != "application/json"):
                raise ConnectionError("Invalid workspace RPC response framing")
            msg = self._decode_response(response)
            if response.length != 0:
                raise ConnectionError("Incomplete workspace RPC response")
            if response.status != 200:
                self._raise_rpc_error(msg, response.status, request_id)
            if (not isinstance(msg, dict) or msg.keys() != {"jsonrpc", "id", "result"}
                    or msg.get("id") != request_id or msg.get("jsonrpc") != "2.0"):
                raise ConnectionError("Mismatched workspace RPC receipt")
            return msg["result"]

    def call(self, method, *, payload=None, idempotency_key=None, expected_revision=None, **identities):
        if set(identities) - set(IDENTITY_FIELDS):
            raise TypeError("Unknown workspace envelope field")
        for retry in (True, False):
            try:
                info, token = self._credentials()
            except BaseException:
                self.close()
                raise
            binding = (info, token)
            with self._rpc_lock:
                idle, self._idle_rpc = self._idle_rpc, None
                epoch = self._rpc_epoch
            connection = None
            if idle is not None:
                expires, bound, previous = idle
                if bound == binding and time.monotonic() < expires:
                    connection = previous
                else:
                    previous.close()
            reused = connection is not None
            if not reused:
                connection = _PinnedHTTPS(f"127.0.0.1:{info['port']}", pin=info["cert_pin"],
                                          timeout=self.timeout, context=_client_tls())
            reusable = False
            try:
                result = self._call_rpc(connection, info, token, method, payload, idempotency_key,
                                        expected_revision, identities)
                reusable = True
                return result
            except WorkspaceError as error:
                reusable = error.status in {404, 409, 422, 423}
                raise
            except (http.client.RemoteDisconnected, ConnectionResetError, BrokenPipeError, ssl.SSLEOFError):
                if not (retry and reused and idempotency_key is None):
                    raise
            finally:
                with self._rpc_lock:
                    if (reusable and connection.sock is not None and self._idle_rpc is None
                            and self._rpc_epoch == epoch):
                        self._idle_rpc = (time.monotonic() + _RPC_REUSE_WINDOW, binding, connection)
                    else:
                        connection.close()

    def snapshot(self):
        return self.call("workspace.snapshot")

    def scope_summary(self, project_id, simulation_id, *, scope_version, edit_seq, draft_ref, cursor=None):
        """Read exact tree counts and selection for the first 32 rows of the first physical group."""
        data = {"scope_version": scope_version, "edit_seq": edit_seq, "draft_ref": draft_ref, "cursor": cursor}
        return self.call("scope.summary", project_id=project_id, simulation_id=simulation_id, payload=data)

    def draft_selection_page(self, project_id, simulation_id, *, cursor=None, mechanism_cursor=None,
                             limit=256, edit_seq=_UNSET, draft_ref=_UNSET, scope_version=_UNSET,
                             project_revision=_UNSET):
        """Read registered RowRefs and mechanism IDs, with independent generation-bound cursors."""
        data = {"cursor": cursor, "mechanism_cursor": mechanism_cursor, "limit": limit}
        data.update({field: value for field, value in (
            ("edit_seq", edit_seq), ("draft_ref", draft_ref), ("scope_version", scope_version),
            ("project_revision", project_revision),
        ) if value is not _UNSET})
        return self.call("draft.selection.page", project_id=project_id, simulation_id=simulation_id, payload=data)

    def result_slice(self, result_id, generation, *, series_ids=None, window=None,
                     pixel_width=400, offset=0, plot_version=1, full_rows=False):
        data = {"result_id": result_id, "generation": generation, "pixel_width": pixel_width,
                "offset": offset, "plot_version": plot_version, "full_rows": full_rows}
        if series_ids is not None:
            data["series_ids"] = series_ids
        if window is not None:
            data["window"] = window
        return self.call("result.slice", payload=data)

    def open_project(self, project_id, *, view="simulations", cursor=None, limit=50):
        payload = {"view": view, "limit": limit}
        if cursor is not None:
            payload["cursor"] = cursor
        return self.call("project.open", project_id=project_id, payload=payload)

    def save_simulation(self, project_id, expected_revision, simulation, *,
                        simulation_id=None, simulation_revision=None, idempotency_key):
        return self.call("simulation.save", project_id=project_id, simulation_id=simulation_id,
                         expected_revision=expected_revision, idempotency_key=idempotency_key,
                         payload={"simulation": simulation, "simulation_revision": simulation_revision})

    def preflight_scratch(self, *, required_bytes=0, internal_path=None):
        payload = {"required_bytes": required_bytes}
        if internal_path is not None:
            payload["internal_path"] = internal_path
        return self.call("scratch.preflight", payload=payload)

    def events(self, last_event_seq):
        if type(last_event_seq) is not int or last_event_seq < 0:
            raise ValueError("Invalid event cursor")
        info, token = self._credentials()
        cursor = last_event_seq
        with self._open(EVENTS_PATH, info, token, last_id=cursor) as response:
            if response.headers.get_content_type() != "text/event-stream":
                raise ConnectionError("Expected workspace event stream")
            fields = {}
            size = 0
            while line := response.readline(MAX_BODY + 1):
                size += len(line)
                if size > MAX_BODY or not line.endswith(b"\n"):
                    raise WorkspaceError("SnapshotRequired", phase="events", retryable=True)
                if line == b"\n":
                    if fields.get(b"event") == b"snapshot-required":
                        raise WorkspaceError("SnapshotRequired", phase="events", retryable=True)
                    if fields:
                        try:
                            item = decode(fields[b"data"])
                            seq = int(fields[b"id"])
                        except (ValueError, KeyError) as error:
                            raise WorkspaceError("SnapshotRequired", phase="events", retryable=True) from error
                        if (fields.get(b"event") != b"workspace" or not isinstance(item, dict)
                                or type(item.get("seq")) is not int or item["seq"] != seq
                                or not 0 < seq <= cursor + 1 or item.get("workspace_id") != info["workspace_id"]):
                            raise WorkspaceError("SnapshotRequired", phase="events", retryable=True)
                        if seq > cursor:
                            cursor = seq
                            yield item
                    fields.clear()
                    size = 0
                elif not line.startswith(b":"):
                    key, separator, value = line.rstrip(b"\n").partition(b": ")
                    if not separator or key in fields or key not in {b"id", b"data", b"event"}:
                        raise WorkspaceError("SnapshotRequired", phase="events", retryable=True)
                    fields[key] = value
            if fields:
                raise WorkspaceError("SnapshotRequired", phase="events", retryable=True)

    def subscribe(self, apply_snapshot, *, last_event_seq=None):
        """Start with a consistent snapshot, or resume a caller's validated state."""
        if last_event_seq is None:
            snapshot = self.snapshot()
            apply_snapshot(snapshot)
            last_event_seq = snapshot["last_event_seq"]
        try:
            yield from self.events(last_event_seq)
        except WorkspaceError as error:
            if error.code != "SnapshotRequired":
                raise
            snapshot = self.snapshot()
            apply_snapshot(snapshot)
            yield from self.events(snapshot["last_event_seq"])
