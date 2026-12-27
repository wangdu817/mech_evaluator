"""Single-writer workspace service with a pinned loopback TLS transport."""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from functools import partial
import hmac
from http.server import BaseHTTPRequestHandler, HTTPServer
import os
from pathlib import Path
import re
import secrets
from socket import IPPROTO_TCP, SHUT_RDWR, TCP_NODELAY
from socketserver import ThreadingMixIn
import ssl
from threading import BoundedSemaphore, Event, Lock, Thread
import time
from urllib.parse import urlsplit
import uuid

import psutil

from .atomic_io import atomic_json
from .workspace_events import WorkspaceJournal
from .workspace_identity import identify
from .workspace_locks import acquire, workspace_lock
from .workspace_protocol import (
    EVENTS_PATH, MAX_BODY, PROTOCOL_VERSION, RPC_PATH, Request, WorkspaceError, decode, frame,
)

_CONNECTION_TIMEOUT = 5
_RPC_IDLE_TIMEOUT = 2
_RPC_MAX_REQUESTS = 64
_MAX_CONNECTIONS = 16
_MAX_STREAMS = 8
_CERT_DAYS = 30
_ROTATE_DAYS = 29


@dataclass(frozen=True)
class Method:
    """Read handlers receive immutable state; write handlers receive a detached Transaction."""
    handler: object
    mutating: bool = False


def _tls(directory):
    from ipaddress import IPv4Address

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    cert = directory / "certificate.pem"
    key = directory / "private.pem"
    now = datetime.now(timezone.utc)
    address = IPv4Address("127.0.0.1")
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, str(address))])
    private = ec.generate_private_key(ec.SECP256R1())
    certificate = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
                   .public_key(private.public_key()).serial_number(x509.random_serial_number())
                   .not_valid_before(now - timedelta(minutes=5))
                   .not_valid_after(now + timedelta(days=_CERT_DAYS))
                   .add_extension(x509.SubjectAlternativeName([x509.IPAddress(address)]), critical=False)
                   .sign(private, hashes.SHA256()))
    try:
        key.write_bytes(private.private_bytes(serialization.Encoding.PEM,
                                             serialization.PrivateFormat.PKCS8,
                                             serialization.NoEncryption()))
        cert.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(cert, key)
    finally:
        key.unlink(missing_ok=True)
        cert.unlink(missing_ok=True)
    return context, certificate.fingerprint(hashes.SHA256()).hex()


class _Server(ThreadingMixIn, HTTPServer):
    allow_reuse_address = False
    request_queue_size = _MAX_CONNECTIONS

    def __init__(self, service, tls):
        self.service = service
        self.tls = tls
        self.connections = BoundedSemaphore(_MAX_CONNECTIONS)
        self.streams = BoundedSemaphore(_MAX_STREAMS)
        self._tls_lock = Lock()
        self._rpc_sockets = set()
        self._rate_lock = Lock()
        self._tokens = 128
        self._updated = time.monotonic()
        super().__init__(("127.0.0.1", 0), _Handler)

    def server_bind(self):
        if os.name == "nt":
            import socket
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    def admit(self):
        with self._rate_lock:
            now = time.monotonic()
            self._tokens = min(128, self._tokens + (now - self._updated) * 64)
            self._updated = now
            if self._tokens < 1:
                return False
            self._tokens -= 1
            return True

    def process_request(self, request, address):
        if not self.connections.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, address)
        except BaseException:
            self.connections.release()
            raise

    def process_request_thread(self, request, address):
        try:
            request.settimeout(_CONNECTION_TIMEOUT)
            with self._tls_lock:
                context = self.tls
            with context.wrap_socket(request, server_side=True) as secured:
                try:
                    self.finish_request(secured, address)
                finally:
                    with self._tls_lock:
                        self._rpc_sockets.discard(secured)
                    # Send close_notify before the raw socket closes. A rejected
                    # request may still have unread bytes on the TLS connection.
                    secured.settimeout(.25)
                    try:
                        secured.unwrap().close()
                    except OSError:
                        pass
        except (OSError, ValueError):
            pass
        finally:
            self.shutdown_request(request)
            self.connections.release()

    def handle_error(self, request, client_address):
        # Never serialize a request, its headers, or exception text to logs.
        pass

    def register_rpc(self, connection):
        with self._tls_lock:
            if connection.context is not self.tls or self.service._shutdown.is_set():
                raise WorkspaceError("ServiceUnavailable", phase="transport", retryable=True)
            self._rpc_sockets.add(connection)

    def _close_rpc(self):
        for connection in self._rpc_sockets:
            try:
                connection.shutdown(SHUT_RDWR)
            except OSError:
                pass
        self._rpc_sockets.clear()

    def retire_rpc(self):
        with self._tls_lock:
            self._close_rpc()

    def replace_tls(self, context, publish):
        with self._tls_lock:
            publish()
            self.tls = context
            self._close_rpc()


class _Handler(BaseHTTPRequestHandler):
    server_version = "PyTeCK-L2"
    sys_version = ""
    protocol_version = "HTTP/1.1"
    _rpc_requests = 0

    def handle_one_request(self):
        self.connection.settimeout(_RPC_IDLE_TIMEOUT if self._rpc_requests else _CONNECTION_TIMEOUT)
        super().handle_one_request()

    def handle_expect_100(self):
        error = WorkspaceError("Forbidden", phase="transport")
        self._send(error.status, error.response())
        return False

    def log_message(self, *args):
        pass

    def send_error(self, code, message=None, explain=None):
        # The stock handler can reflect raw request target or method text.
        error = WorkspaceError("Forbidden" if code == 501 else "InvalidRequest")
        self._send(error.status, error.response())

    def _headers(self, status, kind, length=None):
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Cache-Control", "no-store")
        keep = (not self.close_connection and self.request_version == "HTTP/1.1"
                and 0 < self._rpc_requests < _RPC_MAX_REQUESTS
                and length is not None and status in {200, 404, 409, 422, 423}
                and [value.lower() for value in self.headers.get_all("Connection", [])] in ([], ["keep-alive"])
                and self.connection.context is self.server.tls
                and not self.server.service._shutdown.is_set())
        self.close_connection = not keep
        self.send_header("Connection", "keep-alive" if keep else "close")
        if length is not None:
            self.send_header("Content-Length", str(length))
        self.end_headers()

    def _send(self, status, data):
        try:
            body = frame(data)
        except WorkspaceError as error:
            status, body = error.status, frame(error.response(data.get("id")))
        self._headers(status, "application/json", len(body))
        self.wfile.write(body)

    def _authenticate(self):
        service = self.server.service
        headers = self.headers
        if (self.client_address[0] != "127.0.0.1"
                or headers.get_all("Host") != [f"127.0.0.1:{self.server.server_port}"]
                or "Origin" in headers or "Cookie" in headers or "Transfer-Encoding" in headers
                or "Expect" in headers or headers.defects):
            raise WorkspaceError("Forbidden", phase="transport")
        if self.requestline.split()[1] != self.path:
            raise WorkspaceError("Forbidden", phase="transport")
        auth = headers.get_all("Authorization", [])
        if len(auth) != 1 or not hmac.compare_digest(
            auth[0].encode("latin-1"), b"Bearer " + service.token.encode("ascii")
        ):
            raise WorkspaceError("Unauthorized", phase="transport")
        if (headers.get_all("X-Workspace-ID") != [service.workspace_id]
                or headers.get_all("X-Instance-ID") != [service.instance_id]):
            raise WorkspaceError("Forbidden", phase="transport")
        if not self.server.admit():
            raise WorkspaceError("Busy", phase="transport", retryable=True)

    def _body(self):
        content = self.headers.get_all("Content-Type", [])
        lengths = self.headers.get_all("Content-Length", [])
        if (len(content) != 1 or content[0].lower() not in
                {"application/json", "application/json; charset=utf-8"}
                or len(lengths) != 1 or not re.fullmatch(r"[0-9]{1,7}", lengths[0])
                or not 0 < int(lengths[0]) <= MAX_BODY):
            raise WorkspaceError("InvalidRequest", phase="transport")
        size = int(lengths[0])
        raw = self.rfile.read(size)
        if len(raw) != size:
            raise WorkspaceError("InvalidRequest", phase="transport")
        try:
            return decode(raw)
        except (ValueError, RecursionError) as error:
            raise WorkspaceError("ParseError", phase="transport") from error

    def do_POST(self):
        request_id = None
        try:
            self._authenticate()
            if self.path != RPC_PATH:
                raise WorkspaceError("Forbidden", phase="transport")
            self.server.register_rpc(self.connection)
            if not self._rpc_requests:
                self.connection.setsockopt(IPPROTO_TCP, TCP_NODELAY, 1)
            self.connection.settimeout(_CONNECTION_TIMEOUT)
            request = Request.parse(self._body())
            request_id = request.id
            self._rpc_requests += 1
            status, receipt = self.server.service.dispatch(request)
        except WorkspaceError as error:
            self._send(error.status, error.response(request_id))
        except Exception:
            error = WorkspaceError("InternalError")
            self._send(error.status, error.response(request_id))
        else:
            service = self.server.service
            stopping = (status == 200 and request.method == "workspace.stop_idle"
                        and service.business is not None
                        and service.journal.read(request, lambda _, state: state.get("stopping", False)))
            if stopping:
                self.close_connection = True
            try:
                self._send(status, {"jsonrpc": "2.0", "id": request_id, **receipt})
            finally:
                if stopping:
                    service.stop_requested.set()

    def _event_cursor(self):
        if self.headers.get_all("Content-Length", []) not in ([], ["0"]):
            raise WorkspaceError("InvalidRequest", phase="events")
        target = urlsplit(self.path)
        if target.path != EVENTS_PATH or target.netloc or target.scheme or target.fragment:
            raise WorkspaceError("Forbidden", phase="transport")
        query = re.fullmatch(r"last_event_seq=([0-9]{1,19})", target.query)
        headers = self.headers.get_all("Last-Event-ID", [])
        if ((target.query and query is None) or len(headers) > 1
                or (headers and not re.fullmatch(r"[0-9]{1,19}", headers[0]))):
            raise WorkspaceError("InvalidRequest", phase="events")
        if query and headers and int(query[1]) != int(headers[0]):
            raise WorkspaceError("InvalidRequest", phase="events")
        if not query and not headers:
            raise WorkspaceError("SnapshotRequired", phase="events", retryable=True)
        return int(query[1] if query else headers[0])

    def do_GET(self):
        self.close_connection = True
        journal = self.server.service.journal
        try:
            self._authenticate()
            if self._rpc_requests:
                raise WorkspaceError("Forbidden", phase="transport")
            cursor = self._event_cursor()
            journal.check_cursor(cursor)
            if not self.server.streams.acquire(blocking=False):
                raise WorkspaceError("Busy", phase="events", retryable=True)
        except WorkspaceError as error:
            self._send(error.status, error.response())
            return
        except ValueError:
            self._send(400, WorkspaceError("InvalidRequest", phase="events").response())
            return
        try:
            self._headers(200, "text/event-stream")
            context = self.connection.context
            while context is self.server.tls:
                rows = journal.events_after(cursor, wait=1)
                if not rows:
                    self.wfile.write(b": heartbeat\n\n")
                for seq, body in rows:
                    self.wfile.write(f"id: {seq}\nevent: workspace\ndata: ".encode("ascii") + body + b"\n\n")
                    cursor = seq
        except WorkspaceError as error:
            if error.code == "SnapshotRequired":
                self.wfile.write(b"event: snapshot-required\ndata: {}\n\n")
        finally:
            self.server.streams.release()


class WorkspaceService:
    """Use as a context manager or start/close explicitly in a dedicated process."""

    def __init__(self, root, *, methods=None, lock_timeout=0):
        identity = identify(root)
        self.identity = identity
        self.instance_id = uuid.uuid4().hex
        self.token = secrets.token_urlsafe(48)
        self.methods = dict(methods or {})
        self.stop_requested = Event()
        self._shutdown = Event()
        self._renewal = None
        self.business = None
        if "workspace.snapshot" in self.methods:
            raise ValueError("workspace.snapshot is a reserved method")
        identity.ensure_state_directory()
        self._guard = acquire(workspace_lock(identity.path), "exclusive", time.monotonic() + lock_timeout)
        self._server = self._thread = self.journal = self._secret_dir = None
        self._published = False
        try:
            self.workspace_id = identity.bind()
            identity.discovery.unlink(missing_ok=True)
            self._secret_dir = identity.prepare_runtime(self.instance_id)
            from .project_repository import replay_project_publication

            self.journal = WorkspaceJournal(identity.state_dir, self.workspace_id,
                                            publish_project=partial(replay_project_publication, identity.path))
            tls, pin = _tls(self._secret_dir)
            self._server = _Server(self, tls)
            self.discovery = {"protocol": PROTOCOL_VERSION, "workspace_id": self.workspace_id,
                              "instance_id": self.instance_id, "port": self._server.server_port,
                              "pid": os.getpid(), "process_start": psutil.Process().create_time(),
                              "cert_pin": pin}
            if methods is None:
                from .workspace_business import WorkspaceBusiness
                self.business = WorkspaceBusiness(self)
                self.methods = self.business.methods(Method)
            atomic_json(identity.credential(self.instance_id), {"token": self.token})
            thread = Thread(target=partial(self._server.serve_forever, poll_interval=.05))
            thread.start()
            self._thread = thread
            atomic_json(identity.discovery, self.discovery)
            self._published = True
            self._renewal = Thread(target=self._renew_tls, name="L2 TLS renewal", daemon=True)
            self._renewal.start()
        except BaseException:
            self.close()
            raise

    def rotate_tls(self):
        """Replace the pin and retire streams without stopping the business service."""
        context, pin = _tls(self._secret_dir)
        discovery = {**self.discovery, "cert_pin": pin}
        self._server.replace_tls(context, partial(atomic_json, self.identity.discovery, discovery))
        self.discovery = discovery
        if self.business is not None:
            self.business.tls_rotated()

    def _renew_tls(self):
        delay = _ROTATE_DAYS * 86400
        while not self._shutdown.wait(delay):
            try:
                self.rotate_tls()
            except (ValueError, OSError):
                delay = 60
            else:
                delay = _ROTATE_DAYS * 86400

    def dispatch(self, request):
        p = request.params
        if (p["workspace_id"] != self.workspace_id or p["instance_id"] != self.instance_id):
            raise WorkspaceError("Forbidden", phase="transport")
        if request.method == "workspace.snapshot":
            if p["idempotency_key"] is not None:
                raise WorkspaceError("InvalidRequest")
            if p["payload"] or any(p[name] is not None for name in
                    ("project_id", "simulation_id", "plan_id", "config_digest",
                     "run_id", "attempt_id", "expected_revision")):
                raise WorkspaceError("InvalidRequest")
            return 200, {"result": self.journal.snapshot(self.business.snapshot if self.business else None)}
        method = self.methods.get(request.method)
        if method is None:
            raise WorkspaceError("MethodNotFound")
        if method.mutating != (p["idempotency_key"] is not None):
            raise WorkspaceError("InvalidRequest")
        if method.mutating:
            status, receipt = self.journal.commit("local-user", request, partial(self._invoke, method))
            if self.business is not None and status == 200:
                self.business.after_commit(request, receipt["result"])
            return status, receipt
        return 200, {"result": self.journal.read(request, partial(self._invoke, method))}

    @staticmethod
    def _invoke(method, request, state):
        try:
            return method.handler(request, state)
        except WorkspaceError:
            raise
        except (KeyError, TypeError, AttributeError) as error:
            raise WorkspaceError("InvalidValue", phase=request.method.split(".")[0],
                                 field="payload", reason="Invalid payload structure") from error
        except OSError as error:
            from .workspace_protocol import public_data
            raise WorkspaceError("NotAvailable", phase=request.method.split(".")[0],
                                 field="resource", reason=public_data(str(error))) from error
        except ValueError as error:
            from .plan_service import PlanConflict
            from .scope_selector import SelectorMismatch
            from .workspace_protocol import public_data
            phase = request.method.split(".", 1)[0]
            if isinstance(error, PlanConflict):
                raise WorkspaceError(error.code, phase=phase,
                                     differences=public_data(error.differences)) from error
            if isinstance(error, SelectorMismatch):
                raise WorkspaceError("SelectorMismatch", phase=phase,
                                     field=error.details.get("field", "selector"),
                                     differences=[public_data(error.details)],
                                     reason=public_data(str(error))) from error
            reason = public_data(str(error))
            match = re.match(r"([A-Za-z_][A-Za-z0-9_.]+) (?:must|requires)", reason)
            raise WorkspaceError("InvalidValue", phase=phase, field=match[1] if match else "payload",
                                 reason=reason) from error

    def close(self):
        if self._guard is None:
            return
        try:
            self._shutdown.set()
            if self._server is not None:
                self._server.retire_rpc()
            if self._renewal is not None:
                self._renewal.join()
            if self.business is not None:
                self.business.close()
            if self.journal is not None:
                self.journal.stop()
            try:
                if self._published:
                    self.identity.discovery.unlink(missing_ok=True)
            finally:
                if self._thread is not None:
                    self._server.shutdown()
                    self._thread.join()
                if self._server is not None:
                    self._server.server_close()
                if self.journal is not None:
                    self.journal.close()
                if self._secret_dir is not None:
                    self.identity.credential(self.instance_id).unlink(missing_ok=True)
                    self._secret_dir.rmdir()
        finally:
            self.token = ""
            self._guard.close()
            self._guard = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def main(argv=None):
    import argparse
    import signal

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workspace", type=Path)
    args = parser.parse_args(argv)
    stop = Event()

    def stop_service(*_):
        stop.set()

    signal.signal(signal.SIGINT, stop_service)
    signal.signal(signal.SIGTERM, stop_service)
    try:
        with WorkspaceService(args.workspace) as service:
            while not service.stop_requested.wait(.2):
                if stop.is_set():
                    break
    except WorkspaceError as error:
        parser.exit(1, str(error) + "\n")


if __name__ == "__main__":
    main()
