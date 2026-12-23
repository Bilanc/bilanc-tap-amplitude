from types import SimpleNamespace
from unittest import mock

import pytest

import tap_amplitude
from tap_amplitude import nango

NANGO_CONFIG = {
    "start_date": "2026-01-01T00:00:00Z",
    "nango_secret_key": "secret",
    "nango_connection_id": "conn-1",
}


class FakeResponse:
    def __init__(self, payload, status_code=200):
        self.payload = payload
        self.status_code = status_code
        self.ok = status_code < 400
        self.reason = ""

    def json(self):
        return self.payload


def api_key_connection(api_key="key-1"):
    return FakeResponse({"credentials": {"type": "API_KEY", "apiKey": api_key}})


@pytest.fixture
def mock_get():
    with mock.patch("tap_amplitude.nango.requests.get") as patched:
        yield patched


def test_api_key_is_read_from_the_connection(mock_get):
    mock_get.return_value = api_key_connection()

    assert nango.nango_api_key(NANGO_CONFIG) == "key-1"
    args, kwargs = mock_get.call_args
    assert args[0].endswith("/connection/conn-1")
    assert kwargs["params"] == {"provider_config_key": "amplitude-experiment"}
    assert kwargs["headers"]["Authorization"] == "Bearer secret"


def test_custom_provider_config_key(mock_get):
    mock_get.return_value = api_key_connection()

    nango.nango_api_key({**NANGO_CONFIG, "nango_provider_config_key": "other"})

    assert mock_get.call_args.kwargs["params"]["provider_config_key"] == "other"


def test_connection_without_api_key_fails(mock_get):
    mock_get.return_value = api_key_connection(api_key=None)

    with pytest.raises(nango.NangoError, match="has no API key"):
        nango.nango_api_key(NANGO_CONFIG)


def test_client_error_is_raised_without_retry(mock_get):
    mock_get.return_value = FakeResponse(
        {"error": {"code": "unknown_connection", "message": "gone"}}, 404
    )

    with pytest.raises(nango.NangoError, match="unknown_connection: gone"):
        nango.nango_api_key(NANGO_CONFIG)
    assert mock_get.call_count == 1


def run_main(config):
    args = SimpleNamespace(
        config=dict(config), discover=False, properties=None, catalog=None, state={}
    )
    with mock.patch.object(
        tap_amplitude.singer.utils, "parse_args", return_value=args
    ), mock.patch.object(tap_amplitude, "do_sync") as do_sync:
        tap_amplitude.main()
    return do_sync.call_args.args[0]


def test_main_syncs_with_the_nango_api_key(mock_get):
    mock_get.return_value = api_key_connection()

    assert run_main(NANGO_CONFIG)["api_key"] == "key-1"


def test_main_keeps_a_configured_api_key_without_nango(mock_get):
    config = run_main({"start_date": "2026-01-01T00:00:00Z", "api_key": "direct"})

    assert config["api_key"] == "direct"
    mock_get.assert_not_called()
