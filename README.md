# bilanc-tap-amplitude

A [Singer](https://www.singer.io/) tap for extracting experiments and feature flags from Amplitude's [Experiment Management API](https://amplitude.com/docs/apis/experiment/experiment-management-api).

## Streams

| Stream | Endpoint | Key |
| --- | --- | --- |
| `experiments` | `GET /api/1/experiments` | `id` |
| `flags` | `GET /api/1/flags` | `id` |

The API has no updated-since filter, so every run pulls everything, archived items included, and saves no bookmark. An experiment deleted in Amplitude stops being returned; the tap does not report the deletion.

Columns are the API's fields in snake case. `variants`, `deployments`, `tags` and `links` are JSON strings, and a field the API leaves out is null. `links` is on experiments only: what people attached to the experiment, such as its ticket, pull request or spec. `deployments` holds deployment ids only, never deployment keys.

## Configuration

Create a `config.json` file:

```json
{
  "api_key": "your_management_api_key",
  "start_date": "2026-01-01T00:00:00Z"
}
```

- `api_key` (required unless using Nango): a Management API key, created in Amplitude Experiment's Management API section by a Manager or Admin. A project's analytics API key or a deployment key does not work.
- `nango_secret_key` and `nango_connection_id` (optional): read the API key from a Nango connection instead of `api_key`. `nango_provider_config_key` defaults to `amplitude-experiment`.
- `base_url` (optional): defaults to `https://experiment.amplitude.com`. Use `https://experiment.eu.amplitude.com` for projects in Amplitude's EU data center.
- `start_date` (optional): accepted for consistency with the other taps, and ignored, because every run is a full pull.

## Usage

```bash
# Install locally
pip install -e ".[dev]"

# Discovery mode (needs no valid API key)
tap-amplitude --config config.json --discover > catalog.json

# Sync every stream
tap-amplitude --config config.json

# Sync the streams marked "selected": true in the catalog
tap-amplitude --config config.json --catalog catalog.json

# Tests
python -m pytest
```
