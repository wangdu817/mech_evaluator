from contextlib import closing
import json
import os
from pathlib import Path
import shutil
import socket
import ssl
import subprocess
import sys
from threading import Event, Thread
from urllib.error import URLError

import pytest

from pyteck.respecth import workspace_identity, workspace_service
from pyteck.respecth.plan_service import PlanConflict
from pyteck.respecth.workspace_client import CertificateMismatch, WorkspaceClient
from pyteck.respecth.workspace_protocol import (
    IDENTITY_FIELDS, WorkspaceError, WorkspaceLocked, decode, encode,
)
from pyteck.respecth.workspace_service import Method, WorkspaceService


@pytest.fixture
def root(tmp_path, monkeypatch):
    # Full suite uses a local short basetemp. No existing profile or workspace is used.
    monkeypatch.setattr(workspace_identity, "_platform_base", lambda: tmp_path)
    path = workspace_identity.active_workspace_parent() / "active"
    path.mkdir()
    return path


def _write(request, txn):
    p = request.params
    draft = txn.state.get("draft")
    if draft is not None and draft["plan_id"] != p["plan_id"]:
        raise PlanConflict("PlanStale", [{"field": "plan_id", "actual": p["plan_id"]}])
    if draft is not None and draft["revision"] != p["expected_revision"]:
        raise PlanConflict("RevisionConflict", [{"field": "expected_revision", "actual": p["expected_revision"]}])
    txn.state["draft"] = {"plan_id": p["plan_id"], "revision": p["payload"]["revision"]}
    txn.emit("DraftWritten", phase="save")
    return txn.state["draft"]


def _call(client, key, *, plan="plan-a", expected=None, revision=1):
    return client.call("draft.save", idempotency_key=key, plan_id=plan,
                       expected_revision=expected, payload={"revision": revision})


_METHODS = {"draft.save": Method(_write, mutating=True)}


def test_restart_replays_original_receipt_and_repairs_projection(root):
    with WorkspaceService(root, methods=_METHODS) as first:
        client = WorkspaceClient(root)
        old = first.discovery.copy()
        ticket = first.identity.credential(first.instance_id)
        token = first.token
        assert ticket.is_file()
        assert token not in first.identity.discovery.read_text()
        original = _call(client, "one")
        second = _call(client, "two", expected=1, revision=2)
        assert client.snapshot()["last_event_seq"] == 2
        with _stream(client, 0) as stream:
            assert next(stream)["seq"] == 1
        log = first.journal.path
    assert not ticket.exists()
    assert not client.identity.discovery.exists()
    committed_bytes = log.read_bytes()
    with log.open("ab") as interrupted:
        interrupted.write(b'{"seq":3')
    with WorkspaceService(root, methods=_METHODS) as current:
        assert current.workspace_id == old["workspace_id"]
        assert current.instance_id != old["instance_id"]
        assert current.token != token
        assert current.discovery["cert_pin"] != old["cert_pin"]
        assert log.read_bytes() == committed_bytes
        assert _call(client, "one") == original
        with pytest.raises(WorkspaceError, match="409 IdempotencyConflict"):
            _call(client, "one", revision=8)
        with pytest.raises(WorkspaceError, match="409 PlanStale"):
            _call(client, "stale", plan="plan-b", expected=2)
        with pytest.raises(WorkspaceError, match="409 RevisionConflict"):
            _call(client, "version", expected=1)
        assert client.snapshot() == {"workspace_id": current.workspace_id, "state": {"draft": second},
                                     "last_event_seq": 2}
        with _stream(client, 1) as stream:
            assert next(stream)["seq"] == 2
            assert _call(client, "three", expected=2, revision=3)["revision"] == 3
            assert next(stream)["seq"] == 3
        expected = client.snapshot()
        snapshots = []

        def apply_snapshot(snapshot):
            snapshots.append(snapshot)
            _call(client, "four", expected=3, revision=4)

        log.write_bytes(b"")
        with _stream(client, 3, apply_snapshot) as stream:
            assert next(stream)["seq"] == 4
        assert snapshots == [expected]
        assert [row["seq"] for row in map(json.loads, log.read_bytes().splitlines())] == [1, 2, 3, 4]
        assert _raw(current, token=token)[0] == 401


def _stream(client, cursor, apply_snapshot=None):
    return closing(client.events(cursor) if apply_snapshot is None
                   else client.subscribe(apply_snapshot, last_event_seq=cursor))


def _rpc(service):
    return {"jsonrpc": "2.0", "id": "request", "method": "workspace.snapshot",
            "params": {**dict.fromkeys(IDENTITY_FIELDS), "expected_revision": None,
                       "protocol_version": 1, "workspace_id": service.workspace_id,
                       "instance_id": service.instance_id, "request_id": "request",
                       "idempotency_key": None, "payload": {}}}


def _raw(service, *, token=True, extra=(), host=None, path="/v1/rpc", method="POST",
         content="application/json", body=True, workspace_id=None):
    port = service.discovery["port"]
    headers = [("Host", host or f"127.0.0.1:{port}"),
               ("X-Workspace-ID", workspace_id or service.workspace_id),
               ("X-Instance-ID", service.instance_id)]
    if token is not None:
        headers.append(("Authorization", f"Bearer {service.token if token is True else token}"))
    if body is True:
        body = encode(_rpc(service))
    if body is None:
        body = b""
    else:
        headers.extend([("Content-Length", str(len(body))), ("Content-Type", content)])
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    head = "".join(f"{key}: {value}\r\n" for key, value in [*headers, *extra])
    with socket.create_connection(("127.0.0.1", port), timeout=4) as plain:
        with context.wrap_socket(plain, server_hostname="127.0.0.1") as link:
            link.sendall(f"{method} {path} HTTP/1.1\r\n{head}\r\n".encode("ascii") + body)
            with link.makefile("rb") as stream:
                status = int(stream.readline().split()[1])
                while stream.readline() not in (b"\r\n", b""):
                    pass
                reply = stream.read()
    return status, decode(reply)


@pytest.mark.parametrize("kind, status", [
    ("host", 403), ("duplicated host", 403), ("origin", 403), ("null origin", 403),
    ("missing auth", 401), ("cookie", 403), ("foreign header", 403),
    ("foreign body", 403), ("old instance", 403), ("form", 400), ("batch", 400),
    ("notification", 400), ("duplicate JSON", 400), ("GET write", 403),
])
def test_rejected_http_inputs(root, kind, status):
    with WorkspaceService(root) as service:
        rpc = _rpc(service)
        candidates = {
            "host": {"host": "evil.test"},
            "duplicated host": {"extra": [("Host", f"127.0.0.1:{service.discovery['port']}")]},
            "origin": {"extra": [("Origin", "https://evil.test")]},
            "null origin": {"extra": [("Origin", "null")]},
            "missing auth": {"token": None},
            "cookie": {"extra": [("Cookie", "session=x")]},
            "foreign header": {"workspace_id": "foreign"},
            "foreign body": {"body": encode({**rpc, "params": {**rpc["params"], "workspace_id": "foreign"}})},
            "old instance": {"body": encode({**rpc, "params": {**rpc["params"], "instance_id": "old"}})},
            "form": {"content": "application/x-www-form-urlencoded", "body": b"action=write"},
            "batch": {"body": encode([rpc])},
            "notification": {"body": encode({k: v for k, v in rpc.items() if k != "id"})},
            "duplicate JSON": {"body": b'{"id":"a","id":"b"}'},
            "GET write": {"method": "GET", "body": None},
        }
        actual, response = _raw(service, **candidates[kind])
        assert actual == status
        assert type(response["error"]["code"]) is int


def test_envelope_requires_each_field(root):
    with WorkspaceService(root) as service:
        rpc = _rpc(service)
        for field in rpc["params"]:
            params = {k: v for k, v in rpc["params"].items() if k != field}
            assert _raw(service, body=encode({**rpc, "params": params}))[0] == 400


def test_proxy_and_redirect_never_receive_business_traffic(root, monkeypatch, capsys):
    received = []
    stop = Event()
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    listener.settimeout(.1)
    port = listener.getsockname()[1]

    def count_connections():
        while not stop.is_set():
            try:
                with listener.accept()[0] as connection:
                    connection.settimeout(.2)
                    received.append(connection.recv(4096))
            except TimeoutError:
                continue

    thread = Thread(target=count_connections)
    thread.start()
    try:
        for key in ("https_proxy", "http_proxy", "all_proxy"):
            monkeypatch.setenv(key, f"http://127.0.0.1:{port}")
        monkeypatch.setenv("no_proxy", "")
        with WorkspaceService(root, methods=_METHODS) as service:
            token = service.token
            client = WorkspaceClient(root, timeout=2)
            assert client.snapshot()["last_event_seq"] == 0
            _call(client, "one")
            with _stream(client, 0) as stream:
                assert next(stream)["seq"] == 1

            def redirect(self):
                self._authenticate()
                self._body()
                self.send_response(302)
                self.send_header("Location", f"http://127.0.0.1:{port}/target")
                self.end_headers()

            monkeypatch.setattr(workspace_service._Handler, "do_POST", redirect)
            with pytest.raises(ConnectionError, match="redirect was refused"):
                client.snapshot()
    finally:
        stop.set()
        thread.join(timeout=3)
        listener.close()
    assert received == []
    output = capsys.readouterr()
    assert token not in output.out + output.err
    for filename in ("events.jsonl", "transactions.sqlite3"):
        assert token.encode() not in (service.identity.state_dir / filename).read_bytes()
    print("proxy/redirect business requests: 0")
    print("Bearer occurrences in stdout/stderr, journal and event projection: 0")


def test_pin_mismatch_sends_zero_http_bytes_to_replacement_listener(root):
    with WorkspaceService(root) as service:
        old = service.discovery.copy()
        token = service.token
        client = WorkspaceClient(root)
    alternate = root / "replacement"
    alternate.mkdir()
    tls, new_pin = workspace_service._tls(alternate)
    assert new_pin != old["cert_pin"]
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", old["port"]))
        listener.listen()
        listener.settimeout(5)
        taken = []

        def receive():
            with listener.accept()[0] as raw:
                raw.settimeout(5)
                try:
                    with tls.wrap_socket(raw, server_side=True) as link:
                        taken.append(link.recv(4096))
                except (ConnectionAbortedError, ConnectionResetError, ssl.SSLEOFError):
                    # The client can close before the server sends TLS 1.3 tickets.
                    taken.append(b"")

        thread = Thread(target=receive)
        thread.start()
        try:
            with pytest.raises(URLError) as caught:
                with client._open("/v1/rpc", old, token, body=b"{}"):
                    pytest.fail("Unpinned replacement received a command")
            assert isinstance(caught.value.reason, CertificateMismatch)
        finally:
            thread.join(timeout=6)
    assert taken == [b""]
    print("HTTP bytes sent to replacement listener on the previous port: 0")


def test_two_workspaces_reject_each_others_credentials(root):
    other = root.with_name("other")
    other.mkdir()
    with WorkspaceService(root, methods=_METHODS) as first, WorkspaceService(other) as other_service:
        first_client = WorkspaceClient(root)
        second_client = WorkspaceClient(other)
        assert _raw(other_service, token=first.token)[0] == 401
        assert _raw(other_service, workspace_id=first.workspace_id)[0] == 403
        _call(first_client, "one")
        assert first_client.snapshot()["last_event_seq"] == 1
        assert second_client.snapshot()["last_event_seq"] == 0


def test_event_query_and_consistent_initial_snapshot(root):
    with WorkspaceService(root, methods=_METHODS):
        client = WorkspaceClient(root)
        _call(client, "one")
        info, token = client._credentials()
        with client._open("/v1/events?last_event_seq=0", info, token) as stream:
            assert stream.readline() == b"id: 1\n"
        snapshots = []

        def apply(saved):
            snapshots.append(saved)
            _call(client, "two", expected=1, revision=2)

        with closing(client.subscribe(apply)) as stream:
            assert next(stream)["seq"] == 2
        assert snapshots[0]["last_event_seq"] == 1
        assert snapshots[0]["state"]["draft"]["revision"] == 1


def test_projection_failure_after_commit_remains_replayable(root, monkeypatch):
    with WorkspaceService(root, methods=_METHODS) as service:
        client = WorkspaceClient(root)
        original = Path.open

        def io_failure(path, mode="r", *args, **kwargs):
            if path == service.journal.path and mode == "ab":
                raise OSError("simulated interruption after journal commit")
            return original(path, mode, *args, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(Path, "open", io_failure)
            with pytest.raises(WorkspaceError, match="503 ServiceUnavailable"):
                _call(client, "one")
    with WorkspaceService(root, methods=_METHODS) as recovered:
        assert _call(client, "one") == {"plan_id": "plan-a", "revision": 1}
        assert WorkspaceClient(root).snapshot()["last_event_seq"] == 1
        assert decode(recovered.journal.path.read_bytes().splitlines()[0])["seq"] == 1


@pytest.mark.skipif(os.name != "nt", reason="Windows fixed-drive admission check")
def test_uncertified_or_remote_volume_is_rejected_before_service(root, monkeypatch):
    with monkeypatch.context() as patch:
        patch.setattr(workspace_identity, "_drive_type", lambda _volume: 4)
        with pytest.raises(ValueError, match="fixed local disk"):
            WorkspaceService(root)
    with monkeypatch.context() as patch:
        def non_ntfs(volume, name, name_size, serial, max_child, flags, fs, fs_size):
            fs.value = "exFAT"
            return True
        patch.setattr(workspace_identity, "_volume_info", non_ntfs)
        with pytest.raises(ValueError, match="certified NTFS"):
            WorkspaceService(root)


def test_physical_alias_nested_copy_and_second_process(root, tmp_path):
    alias = tmp_path / "alias"
    if os.name == "nt":
        subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", str(alias), str(root)],
                       check=True, capture_output=True)
    else:
        alias.symlink_to(root, target_is_directory=True)
    nested = root / "nested"
    nested.mkdir()
    with WorkspaceService(root) as service:
        assert WorkspaceClient(alias).snapshot()["workspace_id"] == service.workspace_id
        with pytest.raises(WorkspaceLocked):
            WorkspaceService(alias)
        code = """
import sys
from pathlib import Path
from pyteck.respecth import workspace_identity as identity
from pyteck.respecth.workspace_service import WorkspaceService
from pyteck.respecth.workspace_protocol import WorkspaceLocked
identity._platform_base = lambda: Path(sys.argv[1])
try:
    WorkspaceService(sys.argv[2])
except WorkspaceLocked as error:
    print(error)
else:
    raise SystemExit('second writer unexpectedly acquired workspace')
"""
        child = subprocess.run([sys.executable, "-B", "-c", code, str(tmp_path), str(alias)],
                               check=True, capture_output=True, text=True, timeout=20)
        assert child.stdout.strip() == "423 WorkspaceLocked"
        with pytest.raises(ValueError, match="direct child"):
            WorkspaceService(nested)
        copied = root.with_name("copied")
        shutil.copytree(root, copied)
        with pytest.raises(ValueError, match="copy or move"):
            WorkspaceService(copied)
        outside = tmp_path / "OneDrive-work"
        outside.mkdir()
        with pytest.raises(ValueError, match="archival"):
            WorkspaceService(outside)
        from pyteck.respecth.workspace_locks import run_lock
        assert run_lock(root, nested) == run_lock(root, alias / "nested")
    if os.name == "nt":
        alias.rmdir()
    else:
        alias.unlink()
