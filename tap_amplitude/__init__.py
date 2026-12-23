import json
import os
import time
from typing import Any, Dict, Iterator, List, Optional

import requests
import singer
from singer import metadata, metrics

from tap_amplitude import nango

session = requests.Session()
logger = singer.get_logger()

DEFAULT_BASE_URL: str = "https://experiment.amplitude.com"
EXPERIMENTS_STREAM: str = "experiments"
FLAGS_STREAM: str = "flags"
# Path of each stream's list endpoint. The response holds the rows under the
# stream's own name.
ENDPOINT_PATHS: Dict[str, str] = {
    EXPERIMENTS_STREAM: "/api/1/experiments",
    FLAGS_STREAM: "/api/1/flags",
}
KEY_PROPERTIES: Dict[str, List[str]] = {
    EXPERIMENTS_STREAM: ["id"],
    FLAGS_STREAM: ["id"],
}
PAGE_SIZE: int = 1000
REQUEST_TIMEOUT_SECONDS: int = 60
MAX_REQUEST_ATTEMPTS: int = 6
MAX_RETRY_WAIT_SECONDS: int = 120


class AmplitudeException(Exception):
    pass


class BadCredentialsException(AmplitudeException):
    pass


@singer.utils.handle_top_exception(logger)
def main() -> None:
    args = singer.utils.parse_args([])

    # The catalog is static, so discovery needs no API key.
    if args.discover:
        do_discover()
        return

    if nango.uses_nango(args.config):
        args.config["api_key"] = nango.nango_api_key(args.config)

    if args.properties:
        catalog = args.properties
    elif args.catalog:
        catalog = args.catalog.to_dict()
    else:
        catalog = select_all_streams(get_catalog())
    do_sync(args.config, catalog)


def do_discover() -> None:
    print(json.dumps(get_catalog(), indent=2))


def do_sync(config: Dict[str, Any], catalog: Dict[str, Any]) -> None:
    api_key: str = clean_api_key(config.get("api_key"))
    base_url: str = (config.get("base_url") or DEFAULT_BASE_URL).rstrip("/")
    selected_stream_ids: List[str] = get_selected_streams(catalog)

    for stream in catalog["streams"]:
        stream_id: str = stream["tap_stream_id"]
        if stream_id not in selected_stream_ids or stream_id not in ENDPOINT_PATHS:
            continue
        singer.write_schema(stream_id, stream["schema"], stream["key_properties"])
        sync_stream(stream_id, stream["schema"], stream["metadata"], base_url, api_key)

    # The API has no updated-since filter, so every run is a full pull and
    # there is nothing to bookmark.
    singer.write_state({})


def clean_api_key(value: Optional[str]) -> str:
    # requests repeats the whole header value, key included, when it rejects
    # one with stray whitespace, so check the key here first.
    api_key: str = (value or "").strip()
    if not api_key:
        raise BadCredentialsException("No Amplitude Management API key provided.")
    if not api_key.isascii() or not api_key.isprintable() or " " in api_key:
        raise BadCredentialsException(
            "The Amplitude Management API key contains characters a key cannot have."
        )
    return api_key


def sync_stream(
    stream_name: str,
    schema: Dict[str, Any],
    mdata: List[Dict[str, Any]],
    base_url: str,
    api_key: str,
) -> None:
    metadata_map = metadata.to_map(mdata)
    api_fields = {api_field(column) for column in schema["properties"]}
    unloaded_fields: set = set()
    with metrics.record_counter(
        stream_name
    ) as counter, singer.Transformer() as transformer:
        for item in iter_items(stream_name, base_url, api_key):
            if item.get("id") in (None, ""):
                logger.warning("Skipping a record of %s without an id", stream_name)
                continue
            unloaded_fields.update(item.keys() - api_fields)
            extraction_time = singer.utils.now()
            record = build_record(item, schema)
            record["inserted_at"] = singer.utils.strftime(extraction_time)
            # The transformer turns a null boolean into false, so keep nulls out of it.
            nulls = {column: None for column, value in record.items() if value is None}
            values = {
                column: value for column, value in record.items() if value is not None
            }
            transformed = transformer.transform(values, schema, metadata=metadata_map)
            singer.write_record(
                stream_name, {**nulls, **transformed}, time_extracted=extraction_time
            )
            counter.increment()
    if unloaded_fields:
        # Names only. Amplitude does not document every field it returns.
        logger.info(
            "Fields of %s returned but not loaded: %s",
            stream_name,
            ", ".join(sorted(unloaded_fields)),
        )


def build_record(item: Dict[str, Any], schema: Dict[str, Any]) -> Dict[str, Any]:
    # Map an API object to the schema's columns. A field the API leaves out is null.
    record: Dict[str, Any] = {}
    for column in schema["properties"]:
        value = item.get(api_field(column))
        if column == "deployments":
            value = deployment_ids(value)
        if isinstance(value, (dict, list)):
            value = json.dumps(value)
        record[column] = value
    return record


def api_field(column: str) -> str:
    # rolled_out_variant -> rolledOutVariant
    first, *rest = column.split("_")
    return first + "".join(word.capitalize() for word in rest)


def deployment_ids(deployments: Any) -> Any:
    # Documented as a list of ids. Amplitude's deployment objects carry the
    # deployment key, so if it ever returns those here, keep only their ids.
    if not isinstance(deployments, list):
        return None
    return [
        deployment.get("id") if isinstance(deployment, dict) else deployment
        for deployment in deployments
    ]


def iter_items(
    stream_name: str, base_url: str, api_key: str
) -> Iterator[Dict[str, Any]]:
    params: Dict[str, Any] = {"limit": PAGE_SIZE, "includeArchived": "true"}
    seen_cursors: set = set()

    while True:
        page: Dict[str, Any] = request_page(stream_name, base_url, api_key, params)
        items = page.get(stream_name) if isinstance(page, dict) else None
        if not isinstance(items, list):
            # Without this check a changed response would load as "no rows".
            raise AmplitudeException(
                f"Amplitude's response for {stream_name} has no '{stream_name}' list."
            )
        yield from items

        # The docs do not say what the last page's cursor looks like, and call
        # it an offset, so an empty page also ends the pull.
        cursor = page.get("nextCursor")
        if not items or not cursor:
            return
        if cursor in seen_cursors:
            raise AmplitudeException(
                f"Amplitude returned the same {stream_name} cursor twice."
            )
        seen_cursors.add(cursor)
        params = {**params, "cursor": cursor}


def request_page(
    stream_name: str, base_url: str, api_key: str, params: Dict[str, Any]
) -> Dict[str, Any]:
    # Retry connection failures, rate limits and server errors; fail fast on
    # any other error status.
    for attempt in range(1, MAX_REQUEST_ATTEMPTS + 1):
        response: Optional[requests.Response] = None
        try:
            with metrics.http_request_timer(stream_name) as timer:
                response = session.get(
                    url=f"{base_url}{ENDPOINT_PATHS[stream_name]}",
                    headers={
                        "Authorization": f"Bearer {api_key}",
                        "Accept": "application/json",
                    },
                    params=params,
                    timeout=REQUEST_TIMEOUT_SECONDS,
                )
                timer.tags[metrics.Tag.http_status_code] = response.status_code
        except (requests.ConnectionError, requests.Timeout) as error:
            if attempt == MAX_REQUEST_ATTEMPTS:
                raise
            problem = type(error).__name__
        else:
            retryable = response.status_code == 429 or response.status_code >= 500
            if not retryable or attempt == MAX_REQUEST_ATTEMPTS:
                break
            problem = str(response.status_code)

        wait_seconds: float = retry_wait_seconds(response, attempt)
        logger.warning(
            "Amplitude request for %s failed with %s (attempt %s/%s), retrying in %ss",
            stream_name,
            problem,
            attempt,
            MAX_REQUEST_ATTEMPTS,
            wait_seconds,
        )
        time.sleep(wait_seconds)

    if response.status_code == 401:
        raise BadCredentialsException(
            f"Amplitude returned 401 for {stream_name}: the Management API key is "
            "invalid or revoked."
        )
    if response.status_code == 403:
        raise BadCredentialsException(
            f"Amplitude returned 403 for {stream_name}: the Management API key does "
            "not have access."
        )
    response.raise_for_status()
    return response.json()


def retry_wait_seconds(response: Optional[requests.Response], attempt: int) -> float:
    # Honour Retry-After when it is a number of seconds, else back off exponentially.
    try:
        wait_seconds: float = float(response.headers["Retry-After"])
    except (AttributeError, KeyError, ValueError):
        wait_seconds = 2**attempt
    return max(0.0, min(wait_seconds, MAX_RETRY_WAIT_SECONDS))


def get_selected_streams(catalog: Dict[str, Any]) -> List[str]:
    return [
        stream["tap_stream_id"]
        for stream in catalog["streams"]
        if stream["schema"].get("selected")
        or any(
            entry["metadata"].get("selected")
            for entry in stream["metadata"]
            if not entry["breadcrumb"]
        )
    ]


def select_all_streams(catalog: Dict[str, Any]) -> Dict[str, Any]:
    for stream in catalog["streams"]:
        stream["schema"]["selected"] = True
    return catalog


def get_catalog() -> Dict[str, Any]:
    # Build Singer catalog entries from the local schemas.
    return {
        "streams": [
            {
                "stream": stream_name,
                "tap_stream_id": stream_name,
                "schema": schema,
                "metadata": metadata.to_list(populate_metadata(stream_name, schema)),
                "key_properties": KEY_PROPERTIES[stream_name],
            }
            for stream_name, schema in load_schemas().items()
        ]
    }


def load_schemas() -> Dict[str, Dict[str, Any]]:
    schemas: Dict[str, Dict[str, Any]] = {}
    for stream_name in ENDPOINT_PATHS:
        path = os.path.join(
            os.path.dirname(os.path.realpath(__file__)),
            "schemas",
            f"{stream_name}.json",
        )
        with open(path, encoding="utf-8") as file:
            schemas[stream_name] = json.load(file)
    return schemas


def populate_metadata(stream_name: str, schema: Dict[str, Any]) -> Dict[str, Any]:
    # Mark key properties as automatic and all others as available for Singer discovery.
    mdata = metadata.new()
    mdata = metadata.write(
        mdata, (), "table-key-properties", KEY_PROPERTIES[stream_name]
    )
    for field_name in schema["properties"]:
        inclusion = (
            "automatic" if field_name in KEY_PROPERTIES[stream_name] else "available"
        )
        mdata = metadata.write(
            mdata, ("properties", field_name), "inclusion", inclusion
        )
    return mdata


if __name__ == "__main__":
    main()
