"""Runs the tap as a process against a local server that imitates Amplitude."""

import json
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import pytest

import tap_amplitude

API_KEY = "not-a-real-key"

EXPERIMENT = {
    "id": 101,
    "projectId": 900001,
    "deployments": ["501", "502"],
    "key": "new-checkout",
    "name": "New checkout",
    "decision": "rollout",
    "decisionReason": "Conversion went up",
    "description": "Try the one-page checkout",
    "enabled": True,
    "evaluationMode": "remote",
    "deliveryMethod": "feature",
    "bucketingSalt": "salt",
    "variants": [{"key": "control"}, {"key": "treatment", "payload": {"color": "red"}}],
    "tags": ["checkout", "q1"],
    "links": [{"title": "Ticket", "url": "https://example.com/browse/ABC-1"}],
    "rolledOutVariant": "treatment",
    "rolloutPercentage": 50,
    "state": "running",
    "startDate": "2026-02-01",
    "endDate": "2026-03-01T10:26:00.996Z",
    "experimentType": "a-b-test",
    "createdBy": "ava@example.com",
    "lastModifiedBy": "ben@example.com",
    "createdAt": "2026-01-15T15:29:47.940Z",
    "lastModifiedAt": "2026-02-02T09:00:00.000Z",
    "deleted": False,
}
ARCHIVED_EXPERIMENT = {"id": "102", "key": "old-banner", "state": "completed"}
SPARSE_EXPERIMENT = {"id": "103", "variants": None, "startDate": None, "tags": []}
FLAG = {
    "id": "201",
    "projectId": "900001",
    "key": "dark-mode",
    "enabled": False,
    "rolloutPercentage": 0,
    "variants": [{"key": "on"}],
    "deployments": [{"id": "501", "label": "web", "key": "deployment-key"}],
    "createdAt": "2026-01-10T00:00:00.000Z",
}


class FakeAmplitude(BaseHTTPRequestHandler):
    def do_GET(self):
        url = urlsplit(self.path)
        query = {name: values[0] for name, values in parse_qs(url.query).items()}
        self.server.requests.append((url.path, query))
        if self.headers["Authorization"] != f"Bearer {API_KEY}":
            return self.reply(401, {"error": self.headers["Authorization"]})
        if url.path == "/api/1/experiments":
            if "cursor" not in query:
                return self.reply(
                    200, {"experiments": [EXPERIMENT], "nextCursor": "p2"}
                )
            rows = [SPARSE_EXPERIMENT, {"name": "no id"}]
            if query.get("includeArchived") == "true":
                rows.append(ARCHIVED_EXPERIMENT)
            return self.reply(200, {"experiments": rows, "nextCursor": None})
        if url.path == "/api/1/flags":
            return self.reply(200, {"flags": [FLAG]})
        return self.reply(404, {})

    def reply(self, status_code, payload):
        body = json.dumps(payload).encode()
        self.send_response(status_code)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture
def amplitude():
    server = ThreadingHTTPServer(("127.0.0.1", 0), FakeAmplitude)
    server.requests = []
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


def run_tap(tmp_path, *arguments, **config):
    config_path = tmp_path / "config.json"
    config_path.write_text(json.dumps(config))
    command = [sys.executable, "-c", "import tap_amplitude; tap_amplitude.main()"]
    return subprocess.run(
        [*command, "--config", str(config_path), *arguments],
        capture_output=True,
        text=True,
        timeout=60,
    )


def sync(tmp_path, server, *arguments, **config):
    config = {
        "api_key": API_KEY,
        "start_date": "2026-01-01T00:00:00Z",
        "base_url": f"http://127.0.0.1:{server.server_port}/",
        **config,
    }
    return run_tap(tmp_path, *arguments, **config)


def messages_of(result):
    assert result.returncode == 0, result.stderr
    return [json.loads(line) for line in result.stdout.splitlines()]


def rows_of(messages, stream):
    return {
        message["record"]["id"]: message["record"]
        for message in messages
        if message["type"] == "RECORD" and message["stream"] == stream
    }


def test_full_sync(tmp_path, amplitude):
    messages = messages_of(sync(tmp_path, amplitude))

    assert [(m["type"], m.get("stream")) for m in messages] == [
        ("SCHEMA", "experiments"),
        ("RECORD", "experiments"),
        ("RECORD", "experiments"),
        ("RECORD", "experiments"),
        ("SCHEMA", "flags"),
        ("RECORD", "flags"),
        ("STATE", None),
    ]
    schemas = {m["stream"]: m for m in messages if m["type"] == "SCHEMA"}
    for message in messages:
        if message["type"] == "RECORD":
            schema = schemas[message["stream"]]
            assert schema["key_properties"] == ["id"]
            assert message["record"].keys() == schema["schema"]["properties"].keys()
    assert amplitude.requests == [
        ("/api/1/experiments", {"limit": "1000", "includeArchived": "true"}),
        (
            "/api/1/experiments",
            {"limit": "1000", "includeArchived": "true", "cursor": "p2"},
        ),
        ("/api/1/flags", {"limit": "1000", "includeArchived": "true"}),
    ]


def test_experiment_columns(tmp_path, amplitude):
    experiments = rows_of(messages_of(sync(tmp_path, amplitude)), "experiments")

    record = dict(experiments["101"])
    assert record.pop("inserted_at")
    assert record == {
        "id": "101",
        "project_id": "900001",
        "key": "new-checkout",
        "name": "New checkout",
        "description": "Try the one-page checkout",
        "enabled": True,
        "evaluation_mode": "remote",
        "delivery_method": "feature",
        "state": "running",
        "decision": "rollout",
        "decision_reason": "Conversion went up",
        "experiment_type": "a-b-test",
        "start_date": "2026-02-01T00:00:00.000000Z",
        "end_date": "2026-03-01T10:26:00.996000Z",
        "variants": '[{"key": "control"}, {"key": "treatment", "payload": {"color": "red"}}]',
        "deployments": '["501", "502"]',
        "tags": '["checkout", "q1"]',
        "links": '[{"title": "Ticket", "url": "https://example.com/browse/ABC-1"}]',
        "rollout_percentage": 50.0,
        "rolled_out_variant": "treatment",
        "created_by": "ava@example.com",
        "last_modified_by": "ben@example.com",
        "created_at": "2026-01-15T15:29:47.940000Z",
        "last_modified_at": "2026-02-02T09:00:00.000000Z",
        "deleted": False,
    }


def test_archived_and_sparse_experiments_are_loaded(tmp_path, amplitude):
    experiments = rows_of(messages_of(sync(tmp_path, amplitude)), "experiments")

    assert experiments["102"]["key"] == "old-banner"
    sparse = {k: v for k, v in experiments["103"].items() if v is not None}
    assert sparse.keys() == {"id", "tags", "inserted_at"}
    assert sparse["tags"] == "[]"


def test_deployment_keys_are_never_loaded(tmp_path, amplitude):
    result = sync(tmp_path, amplitude)

    assert rows_of(messages_of(result), "flags")["201"]["deployments"] == '["501"]'
    assert "deployment-key" not in result.stdout + result.stderr


def test_fields_that_are_not_loaded_are_named_in_the_log(tmp_path, amplitude):
    result = sync(tmp_path, amplitude)

    assert (
        "Fields of experiments returned but not loaded: bucketingSalt" in result.stderr
    )


@pytest.mark.parametrize("flag", ["--properties", "--catalog"])
def test_only_selected_streams_are_synced(tmp_path, amplitude, flag):
    catalog = tap_amplitude.get_catalog()
    for stream in catalog["streams"]:
        stream["schema"]["selected"] = stream["tap_stream_id"] == "flags"
    catalog_path = tmp_path / "catalog.json"
    catalog_path.write_text(json.dumps(catalog))

    messages = messages_of(sync(tmp_path, amplitude, flag, str(catalog_path)))

    assert {m["stream"] for m in messages if "stream" in m} == {"flags"}


def test_rejected_key_is_never_printed(tmp_path, amplitude):
    result = sync(tmp_path, amplitude, api_key="some-other-key")

    assert result.returncode != 0
    assert "invalid or revoked" in result.stderr
    assert "some-other-key" not in result.stdout + result.stderr


def test_discover_needs_no_key(tmp_path):
    result = run_tap(tmp_path, "--discover")

    assert result.returncode == 0, result.stderr
    streams = json.loads(result.stdout)["streams"]
    assert [stream["tap_stream_id"] for stream in streams] == ["experiments", "flags"]
    assert all(stream["key_properties"] == ["id"] for stream in streams)
