from datetime import datetime, timezone
import json
import os
import functions_framework
from google.cloud import bigquery

_bq_client = None


def _get_bq_client():
    global _bq_client
    if _bq_client is None:
        _bq_client = bigquery.Client()
    return _bq_client


def _safe_float(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


@functions_framework.http
def log_location_request(request):
    raw_body = request.get_data(as_text=True).strip()
    if not raw_body:
        return ("Empty payload, nothing to load", 200)

    print(raw_body)
    table_ref = f"{os.environ['PROJECT_ID']}.{os.environ['BQ_DATASET']}.{os.environ['BQ_TABLE']}"
    ingested_at = datetime.now(timezone.utc).isoformat()
    rows_to_load = []

    decoder = json.JSONDecoder()
    idx = 0
    length = len(raw_body)

    while idx < length:
        # Skip whitespace/newlines between objects
        while idx < length and raw_body[idx].isspace():
            idx += 1
        if idx >= length:
            break

        try:
            record, end_idx = decoder.raw_decode(raw_body, idx)
            idx = end_idx
            if isinstance(record, dict):
                rows_to_load.append({
                    "timestamp": datetime.fromtimestamp(int(record.get("timestamp", ""))).strftime("%d-%m-%Y %H.%M"),
                    "ingested_at": ingested_at,
                    "latitude": _safe_float(record.get("latitude")),
                    "longitude": _safe_float(record.get("longitude")),
                    "accuracy": _safe_float(record.get("accuracy")),
                    "activity": str(record.get("activity", "")),
                })
        except json.JSONDecodeError as err:
            print(f"Skipping malformed JSON at char {idx}: {err}")
            break

    if not rows_to_load:
        return ("No valid JSON rows found in payload", 400)

    job_config = bigquery.LoadJobConfig(
        write_disposition=bigquery.WriteDisposition.WRITE_APPEND,
        source_format=bigquery.SourceFormat.NEWLINE_DELIMITED_JSON,
    )

    try:
        load_job = _get_bq_client().load_table_from_json(
            rows_to_load,
            table_ref,
            job_config=job_config,
        )
        load_job.result()
        print(f"Loaded {len(rows_to_load)} rows into {table_ref}")
        return (f"Loaded {len(rows_to_load)} rows", 200)
    except Exception as err:
        print(f"BigQuery load failed: {err}")
        return (f"BigQuery load failed: {err}", 500)