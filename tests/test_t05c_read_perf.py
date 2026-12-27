"""T05c-P2 measurements and invariants over a real pinned loopback TLS connection."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import hashlib
import json
from math import ceil
from pathlib import Path
import re
from statistics import median
from threading import Event
from time import perf_counter

import pytest

from pyteck.respecth.workspace_client import WorkspaceClient, _PinnedHTTPS
from pyteck.respecth.workspace_entry import apply_config, write
from pyteck.respecth.models import digest
from pyteck.respecth.workspace_protocol import MAX_BODY, Request, WorkspaceError, decode
from pyteck.respecth.workspace_service import WorkspaceService
from tests.test_t05c_business import config, root  # noqa: F401


class MeasuredClient(WorkspaceClient):
    def _decode_response(self, response):
        self.response_bytes = int(response.headers["Content-Length"])
        return super()._decode_response(response)


def generation(draft):
    return {name: draft[name] for name in ("scope_version", "edit_seq", "draft_ref")}


@pytest.fixture
def large_config(config):
    xml = Path(config["datasets"][0])
    points = "".join(f"<dataPoint><T_column>{700+i/10}</T_column><obs0>0.1</obs0>"
                     "<obs1>0.001</obs1></dataPoint>" for i in range(10_000))
    xml.write_text(re.sub(r"<dataPoint>.*</dataPoint>", points, xml.read_text(encoding="utf-8"),
                          flags=re.S), encoding="utf-8")
    config.update(schema_version=2, selector={
        "datasets": [{"path": str(xml), "sha256": hashlib.sha256(xml.read_bytes()).hexdigest(),
                      "groups": {"dg1": list(range(0, 10_000, 2))}}],
        "mechanisms": ["m"],
    })
    return config


def walk(client, identity, version, *, viewport=False):
    pending = ["root"]
    rows = []
    requests = 0
    while pending:
        parent, cursor = pending.pop(), None
        while True:
            result = client.call("scope.page", **identity, payload={
                "scope_version": version, "parent_id": parent, "cursor": cursor,
                "limit": 32 if viewport and requests == 3 else 256,
            })
            requests += 1
            for node in result["items"]:
                if node["row"]:
                    rows.append(node["row"]["point_index"])
                if node["child_count"]:
                    pending.append(node["id"])
            cursor = result["next_cursor"]
            if cursor is None or viewport:
                break
    assert rows == list(range(32 if viewport else 10_000))
    assert requests == (4 if viewport else 43)


def evidence(name, samples, requests):
    ranked = sorted(samples)
    data = {"path": name, "requests": requests, "samples_ms": samples,
            "p50_ms": median(samples), "p95_ms": ranked[ceil(.95 * len(ranked)) - 1]}
    print("T05CP2 " + json.dumps(data), flush=True)
    return data


def durable_hashes(service):
    state = service.identity.state_dir
    return {name: hashlib.sha256((state / name).read_bytes()).hexdigest()
            for name in ("transactions.sqlite3", "events.jsonl")}


def _close(client):
    if hasattr(client, "close"):
        client.close()


def _measure(root, name, requests, action):
    samples = []
    for _ in range(7):
        # Restart to sample cold projections and make the rate limit independent of
        # the previous measurement. Startup and verification are outside the timer.
        with WorkspaceService(root) as service:
            control = WorkspaceClient(root)
            before = control.snapshot()
            _close(control)
            hashes = durable_hashes(service)
            client = MeasuredClient(root)
            start = perf_counter()
            action(client)
            samples.append((perf_counter() - start) * 1000)
            _close(client)
            assert control.snapshot() == before
            assert durable_hashes(service) == hashes
            _close(control)
    return evidence(name, samples, requests)


def test_real_tls_10k_fail_first_and_latency(root, large_config, monkeypatch):
    handshakes = []
    connect = _PinnedHTTPS.connect

    def count_connect(connection):
        handshakes.append(None)
        return connect(connection)

    monkeypatch.setattr(_PinnedHTTPS, "connect", count_connect)
    identity = {"project_id": None, "simulation_id": "perf"}
    with WorkspaceService(root):
        client = WorkspaceClient(root)
        draft = apply_config(client, large_config, **identity)
        _close(client)

    def compact(client):
        if not hasattr(client, "scope_summary"):
            client.call("scope.summary", **identity, payload=generation(draft))
        start_connections = len(handshakes)
        summary = client.scope_summary(**identity, **generation(draft))
        assert 0 < client.response_bytes < MAX_BODY
        page = client.call("scope.page", **identity, payload={
            "scope_version": summary["scope_version"], "parent_id": summary["first_parent_id"], "limit": 32,
        })
        assert len(handshakes) - start_connections == 1
        assert summary["selection_state"] == "known" and summary["next_cursor"] is None
        assert [(node["kind"], node["total"], node["selected"]) for node in summary["nodes"]] == [
            ("root", 10_000, 5_000), ("xml", 10_000, 5_000),
            ("dataGroup", 10_000, 5_000), ("physical", 10_000, 5_000),
        ]
        assert [row["row"]["point_index"] for row in page["items"]] == list(range(32))
        assert summary["viewport_selected_ids"] == [row["id"] for row in page["items"][::2]]

    for viewport, name, requests in [(False, "all_pages", 43), (True, "legacy_viewport", 4)]:
        def legacy(client):
            start_connections = len(handshakes)
            walk(client, identity, draft["scope_version"], viewport=viewport)
            assert len(handshakes) - start_connections == (1 if hasattr(client, "scope_summary") else requests)

        _measure(root, name, requests, legacy)
    assert _measure(root, "summary_and_viewport", 2, compact)["p50_ms"] < 90


def test_read_snapshot_isolated_and_immediately_visible(root, config):
    identity = {"project_id": None, "simulation_id": "visible"}
    with WorkspaceService(root) as service:
        client = WorkspaceClient(root)
        journal = service.journal
        historical = apply_config(client, config, **identity)
        old = journal.snapshot()
        with pytest.raises(TypeError, match="read-only"):
            old["state"]["simulations"].clear()
        prior = next(iter(old["state"]["simulations"].values()))
        with pytest.raises(TypeError, match="read-only"):
            prior["scope"]["root"][0]["property_ids"].append("changed")
        unknown = client.scope_summary(**identity, **generation(historical))
        assert unknown["selection_state"] == "unknown"
        assert unknown["viewport_selected_ids"] is None
        assert all(node["selected"] is None for node in unknown["nodes"])

        entered, release = Event(), Event()

        def suspended_read(_, state):
            entered.set()
            assert release.wait(15)
            return next(iter(state["simulations"].values()))["scope_version"]

        empty = deepcopy(config)
        empty.update(schema_version=2, selector={"datasets": [], "mechanisms": []})
        with ThreadPoolExecutor() as workers:
            in_flight = workers.submit(journal.read, None, suspended_read)
            assert entered.wait(15)
            try:
                fresh = workers.submit(apply_config, WorkspaceClient(root), empty, **identity).result(15)
                newest = client.scope_summary(**identity, **generation(fresh))
                assert newest["selection_state"] == "known"
                assert newest["viewport_selected_ids"] == []
                assert all(node["selected"] == 0 for node in newest["nodes"])
                assert client.draft_selection_page(**identity, **generation(fresh))["rows"] == []
                for method, mapping in [
                    ("scope.summary", generation(historical)),
                    ("scope.page", {"scope_version": historical["scope_version"]}),
                    ("draft.selection.page", generation(historical)),
                ]:
                    with pytest.raises(WorkspaceError, match="409 SnapshotRequired"):
                        client.call(method, **identity, payload=mapping)
            finally:
                release.set()
            assert in_flight.result(15) == historical["scope_version"]
        current = journal.snapshot()
        assert current["last_event_seq"] == old["last_event_seq"] + 1

        def rollback(_, txn):
            txn.state["simulations"].clear()
            raise WorkspaceError("PlanStale")

        request = Request("test.rollback", {"idempotency_key": "rollback"})
        assert journal.commit("test", request, rollback)[0] == 409
        queries = []
        journal._db.set_trace_callback(queries.append)
        try:
            assert journal.snapshot() == current
            assert journal.read(None, lambda _, state: state) is current["state"]
            assert queries == []
        finally:
            journal._db.set_trace_callback(None)
    with WorkspaceService(root) as service:
        assert service.journal.snapshot() == current


def test_summary_covers_wide_tree_with_bounded_generation_bound_frames(root):
    count = 2500
    identity = {"project_id": None, "simulation_id": "wide"}
    sha256 = "a" * 64
    dataset = sha256[:16] + "-wide"
    group = digest((dataset, "group"))
    binding = {"scope_version": "b" * 64, "draft_ref": "c" * 64, "edit_seq": 0}
    scope = {"root": [
        {"id": dataset, "kind": "xml", "label": "Wide"},
        {"id": "empty", "kind": "xml", "label": "Empty"},
    ], dataset: [{"id": group, "kind": "dataGroup", "label": "Group"}], group: []}
    for index in range(count):
        physical = digest([group, index])
        scope[group].append({"id": physical, "kind": "physical", "label": "x" * 360})
        scope[physical] = [{"id": f"leaf:{index}", "row": {
            "input_id": dataset, "sha256": sha256, "group_id": "group", "point_index": index,
        }}]
    draft = [{"datasets": ["input.xml", "empty.xml"], "selector": {
        "datasets": [{"path": "input.xml", "sha256": sha256, "groups": {"group": [0, count - 1]}}],
        "mechanisms": [],
    }}]
    sim_key = digest([None, identity["simulation_id"]])

    def register(_, txn):
        txn.state["simulations"] = {sim_key: {
            **identity, **binding, "scope": scope, "planner": {"draft": draft},
            "logical_revision": None, "revision": 0,
        }}
        return {}

    params = dict.fromkeys(("project_id", "simulation_id", "plan_id", "run_id", "attempt_id"))
    with WorkspaceService(root) as service:
        service.journal.commit("test", Request("test.seed", {**params, "idempotency_key": "wide"}), register)
        client = MeasuredClient(root)
        first = client.scope_summary(**identity, **binding)
        assert 0 < client.response_bytes < MAX_BODY
        assert first["node_count"] == count + 4
        assert first["nodes"][0]["total"] == count and first["nodes"][0]["selected"] == 2
        assert first["viewport_selected_ids"] == ["leaf:0"]
        assert first["next_cursor"] is not None
        nodes, cursor = first["nodes"], first["next_cursor"]
        with pytest.raises(WorkspaceError, match="409 SnapshotRequired"):
            client.scope_summary(**identity, **binding, cursor="0" * 64 + ".1")
        while cursor:
            part = client.scope_summary(**identity, **binding, cursor=cursor)
            assert 0 < client.response_bytes < MAX_BODY
            assert part["node_count"] == count + 4
            nodes.extend(part["nodes"])
            cursor = part["next_cursor"]
        assert len({node["id"] for node in nodes}) == len(nodes) == count + 4
        assert [(node["total"], node["selected"]) for node in nodes if node["kind"] == "xml"] == [
            (count, 2), (0, 0),
        ]
        assert sum(node["selected"] for node in nodes if node["kind"] == "physical") == 2


def test_rpc_keepalive_cap_refusals_rotation_idle_and_stop(root):
    from pyteck.respecth.workspace_client import _client_tls, _rpc_headers
    from pyteck.respecth.workspace_service import Method, _RPC_MAX_REQUESTS

    with WorkspaceService(root) as service:
        client = WorkspaceClient(root)
        snapshot = client.snapshot()
        socket = client._idle_rpc[2].sock
        for _ in range(_RPC_MAX_REQUESTS - 2):
            assert client.snapshot() == snapshot and client._idle_rpc[2].sock is socket
        assert client.snapshot() == snapshot and client._idle_rpc is None
        assert client.snapshot() == snapshot and client._idle_rpc[2].sock is not socket

        info, token = client._credentials()
        request = {"jsonrpc": "2.0", "id": "bad"}
        for status, code, headers, body in [
            (401, "Unauthorized", {"Authorization": "Bearer invalid"}, b"{}"),
            (403, "Forbidden", {"Origin": "https://example.invalid"}, b"{}"),
            (400, "InvalidRequest", {}, json.dumps(request).encode("ascii")),
        ]:
            connection = _PinnedHTTPS(f"127.0.0.1:{info['port']}", pin=info["cert_pin"],
                                      timeout=5, context=_client_tls())
            try:
                connection.request("POST", "/v1/rpc", body, {
                    **_rpc_headers(info, token), "Content-Type": "application/json", **headers,
                })
                with connection.getresponse() as response:
                    assert response.status == status
                    assert response.headers["Connection"] == "close"
                    assert decode(response.read())["error"]["message"] == code
                assert connection.sock is None
            finally:
                connection.close()
        with pytest.raises(WorkspaceError, match="423 WorkspaceLocked"):
            WorkspaceService(root)
        assert client.snapshot() == snapshot

        def locked(*_):
            raise WorkspaceError("WorkspaceLocked")

        socket = client._idle_rpc[2].sock
        service.methods["test.locked"] = Method(locked)
        with pytest.raises(WorkspaceError, match="423 WorkspaceLocked"):
            client.call("test.locked")
        assert client._idle_rpc[2].sock is socket
        service.rotate_tls()
        assert socket.recv(1) == b""
        assert client.snapshot()["last_event_seq"] == snapshot["last_event_seq"] + 1
        assert client._credentials()[0]["cert_pin"] != info["cert_pin"]
        socket = client._idle_rpc[2].sock
        assert socket.recv(1) == b""  # Server idle timeout without a client-initiated close.
        assert client.snapshot()["last_event_seq"] == snapshot["last_event_seq"] + 1
        assert write(client, "workspace.stop_idle") == {"accepted": True}
        assert service.stop_requested.wait(1) and client._idle_rpc is None
        observer = WorkspaceClient(root)
        observer.snapshot()
        socket = observer._idle_rpc[2].sock
        service.close()
        assert socket.recv(1) == b""

