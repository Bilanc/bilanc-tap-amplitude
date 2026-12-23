from unittest import mock

import pytest
import requests

import tap_amplitude

BASE_URL = "https://experiment.amplitude.com"
API_KEY = "not-a-real-key"


def response(status_code, payload=None, headers=None):
    fake = requests.Response()
    fake.status_code = status_code
    fake.headers.update(headers or {})
    fake.url = f"{BASE_URL}/api/1/experiments?limit=1000"
    fake.json = lambda: payload
    return fake


@pytest.fixture
def mock_get():
    with mock.patch.object(tap_amplitude.session, "get") as patched:
        yield patched


@pytest.fixture(autouse=True)
def mock_sleep():
    with mock.patch("tap_amplitude.time.sleep") as patched:
        yield patched


def request_page():
    return tap_amplitude.request_page("experiments", BASE_URL, API_KEY, {"limit": 1000})


def iter_experiments():
    return list(tap_amplitude.iter_items("experiments", BASE_URL, API_KEY))


def test_pages_are_followed_until_there_is_no_cursor(mock_get):
    mock_get.side_effect = [
        response(200, {"experiments": [{"id": "1"}], "nextCursor": "c1"}),
        response(200, {"experiments": [{"id": "2"}], "nextCursor": "c2"}),
        response(200, {"experiments": [{"id": "3"}]}),
    ]

    assert [item["id"] for item in iter_experiments()] == ["1", "2", "3"]
    params = [call.kwargs["params"] for call in mock_get.call_args_list]
    assert params == [
        {"limit": 1000, "includeArchived": "true"},
        {"limit": 1000, "includeArchived": "true", "cursor": "c1"},
        {"limit": 1000, "includeArchived": "true", "cursor": "c2"},
    ]


@pytest.mark.parametrize("last_cursor", [None, ""])
def test_null_or_blank_cursor_ends_the_pull(mock_get, last_cursor):
    mock_get.return_value = response(
        200, {"experiments": [{"id": "1"}], "nextCursor": last_cursor}
    )

    assert len(iter_experiments()) == 1
    assert mock_get.call_count == 1


def test_empty_page_ends_the_pull_even_with_a_cursor(mock_get):
    mock_get.return_value = response(200, {"experiments": [], "nextCursor": "c1"})

    assert iter_experiments() == []
    assert mock_get.call_count == 1


def test_repeated_cursor_fails_instead_of_looping(mock_get):
    mock_get.return_value = response(
        200, {"experiments": [{"id": "1"}], "nextCursor": "c1"}
    )

    with pytest.raises(
        tap_amplitude.AmplitudeException, match="same experiments cursor"
    ):
        iter_experiments()


@pytest.mark.parametrize("payload", [{}, {"error": "nope"}, {"experiments": None}, []])
def test_response_without_the_list_fails(mock_get, payload):
    mock_get.return_value = response(200, payload)

    with pytest.raises(tap_amplitude.AmplitudeException, match="no 'experiments' list"):
        iter_experiments()


def test_key_is_sent_as_a_bearer_token(mock_get):
    mock_get.return_value = response(200, {"experiments": []})

    request_page()

    kwargs = mock_get.call_args.kwargs
    assert kwargs["url"] == f"{BASE_URL}/api/1/experiments"
    assert kwargs["headers"]["Authorization"] == f"Bearer {API_KEY}"


@pytest.mark.parametrize("status_code", [429, 500, 503])
def test_rate_limits_and_server_errors_are_retried(mock_get, mock_sleep, status_code):
    mock_get.side_effect = [response(status_code), response(200, {"experiments": []})]

    assert request_page() == {"experiments": []}
    mock_sleep.assert_called_once_with(2)


@pytest.mark.parametrize("error", [requests.ConnectionError, requests.Timeout])
def test_connection_failures_are_retried(mock_get, mock_sleep, error):
    mock_get.side_effect = [error("down"), response(200, {"experiments": []})]

    assert request_page() == {"experiments": []}
    mock_sleep.assert_called_once_with(2)


def test_connection_failure_raises_after_max_attempts(mock_get):
    mock_get.side_effect = requests.ConnectionError("down")

    with pytest.raises(requests.ConnectionError):
        request_page()
    assert mock_get.call_count == tap_amplitude.MAX_REQUEST_ATTEMPTS


@pytest.mark.parametrize("header,wait", [("7", 7.0), ("9999", 120), ("soon", 2)])
def test_retry_after_header_sets_the_wait(mock_get, mock_sleep, header, wait):
    mock_get.side_effect = [
        response(429, headers={"Retry-After": header}),
        response(200, {"experiments": []}),
    ]

    request_page()

    mock_sleep.assert_called_once_with(wait)


def test_rate_limit_raises_after_max_attempts(mock_get, mock_sleep):
    mock_get.return_value = response(429)

    with pytest.raises(requests.HTTPError):
        request_page()
    assert mock_get.call_count == tap_amplitude.MAX_REQUEST_ATTEMPTS
    assert mock_sleep.call_count == tap_amplitude.MAX_REQUEST_ATTEMPTS - 1


@pytest.mark.parametrize("status_code", [401, 403])
def test_rejected_key_fails_at_once_without_printing_it(
    mock_get, mock_sleep, status_code
):
    mock_get.return_value = response(status_code)

    with pytest.raises(tap_amplitude.BadCredentialsException) as raised:
        request_page()

    assert str(status_code) in str(raised.value)
    assert API_KEY not in str(raised.value)
    assert mock_get.call_count == 1
    mock_sleep.assert_not_called()


def test_other_client_errors_are_not_retried(mock_get):
    mock_get.return_value = response(400)

    with pytest.raises(requests.HTTPError) as raised:
        request_page()
    assert API_KEY not in str(raised.value)
    assert mock_get.call_count == 1


def test_key_is_trimmed():
    assert tap_amplitude.clean_api_key(f" {API_KEY}\n") == API_KEY


@pytest.mark.parametrize("value", [None, "", "  "])
def test_missing_key_fails(value):
    with pytest.raises(tap_amplitude.BadCredentialsException, match="No Amplitude"):
        tap_amplitude.clean_api_key(value)


@pytest.mark.parametrize("value", ["not a-key", "not\na-key", "not\u2019a-key"])
def test_malformed_key_fails_without_printing_it(value):
    with pytest.raises(tap_amplitude.BadCredentialsException) as raised:
        tap_amplitude.clean_api_key(value)
    assert value not in str(raised.value)
