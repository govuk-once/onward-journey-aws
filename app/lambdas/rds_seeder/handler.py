"""
RDS Data Seeder Lambda.

This Lambda handles the ingestion of CSV datasets from S3 into RDS PostgreSQL
tables. It dynamically creates tables based on a YAML configuration and, for
tables that define `embedding_source_cols`, adds a pgvector `embedding` column
populated via Amazon Bedrock Titan v2 for RAG capabilities.
"""

import csv
import io
import json
import logging
import os
import boto3

from utils.db import get_db_connection
from utils.aws import get_bedrock_client

logger = logging.getLogger()
logger.setLevel(os.getenv("LOG_LEVEL", "INFO"))


def get_embedding(bedrock_client, text):
    """
    Invokes the Amazon Titan Text Embeddings v2 model via Bedrock.
    Returns a 1024-dimension numerical vector for the provided text.
    """
    body = json.dumps({"inputText": text, "dimensions": 1024, "normalize": True})

    response = bedrock_client.invoke_model(
        body=body,
        modelId="amazon.titan-embed-text-v2:0",
        contentType="application/json",
        accept="application/json",
    )
    return json.loads(response.get("body").read())["embedding"]


def get_embedding_source_cols(table_conf: dict) -> list[str]:
    """
    Validates and returns `embedding_source_cols` without mutating names.

    Returns `[]` when vectorisation is disabled (omitted, None, `[]`, or scalar
    blank/"null"/"none"). Raises `ValueError` if malformed or referencing unknown
    schema columns.
    """
    table_name = table_conf["name"]
    defined_cols = set(table_conf["columns"].keys())
    raw = table_conf.get("embedding_source_cols")

    # 1. Disabled states
    if raw is None or raw == []:
        return []
    if isinstance(raw, str) and raw.strip().lower() in {"", "null", "none"}:
        return []

    # 2. Must be a list (catches `embedding_source_cols: "service"` missing `-`)
    if not isinstance(raw, list):
        raise ValueError(
            f"Table '{table_name}' has invalid 'embedding_source_cols': "
            f"expected a list of column names, got {type(raw).__name__} ({raw!r})."
        )

    # 3. Validate each item strictly without mutating it
    invalid_entries = [
        col
        for col in raw
        if not isinstance(col, str)
        or col != col.strip()
        or col.lower() in {"", "null", "none"}
    ]
    if invalid_entries:
        raise ValueError(
            f"Table '{table_name}' has invalid entries in 'embedding_source_cols': "
            f"{invalid_entries}. Each entry must be a clean, non-empty column name."
        )

    unknown_cols = [col for col in raw if col not in defined_cols]
    if unknown_cols:
        raise ValueError(
            f"Table '{table_name}' lists 'embedding_source_cols' not declared in "
            f"'columns': {unknown_cols}."
        )

    return raw


def validate_csv_headers(
    fieldnames: list[str] | None,
    table_conf: dict,
    target_file: str,
) -> list[str]:
    """
    Validates schema config and CSV headers before any DB connection is opened.
    Returns the validated list of `embedding_source_cols`.
    """
    embed_cols = get_embedding_source_cols(table_conf)
    csv_headers = set(fieldnames or [])
    expected_cols = set(table_conf["columns"].keys())

    missing_cols = sorted(expected_cols - csv_headers)
    if missing_cols:
        raise ValueError(
            f"CSV '{target_file}' is missing columns required by "
            f"seed_config.yaml for table '{table_conf['name']}': {missing_cols}"
        )

    return embed_cols


def lambda_handler(event, context):
    """
    Orchestrates the database seeding process for a specific table.

    1. Retrieves table schema and source file info from the event and environment.
    2. Fetches the source CSV from S3 and validates its headers.
    3. Drops and recreates the target table to ensure a clean state.
    4. Iteratively generates embeddings (if `embedding_source_cols` is set) and inserts rows.
    5. Commits the transaction upon successful completion.

    Args:
        event (dict): The Lambda event object, expected to contain:
            - file_name (str): The name of the CSV file in S3.
            - table_name (str): The name of the target RDS table.
        context (LambdaContext): AWS Lambda context object.

    Returns:
        dict: A status report containing the success state and row count.
    """
    target_file = event.get("file_name")
    target_table = event.get("table_name")

    if not target_table or not target_file:
        raise Exception(
            "Missing mandatory 'table_name' or 'file_name' in event payload."
        )

    # Load the master configuration provided by Terraform as a JSON string
    db_config_raw = os.environ.get("DB_CONFIG")
    if not db_config_raw:
        raise Exception("DB_CONFIG environment variable is missing.")

    config = json.loads(db_config_raw)

    # Locate the specific table definition from our YAML configuration
    table_conf = next((t for t in config["tables"] if t["name"] == target_table), None)
    if not table_conf:
        raise Exception(f"Configuration for table '{target_table}' not found in YAML.")

    # 1. FETCH & VALIDATE SOURCE DATA (before touching RDS)
    logger.info(f"Fetching source data from S3: mock/{target_file}")
    s3 = boto3.client("s3")
    s3_res = s3.get_object(Bucket=os.environ["BUCKET_NAME"], Key=f"mock/{target_file}")

    # 'utf-8-sig' strips potential Byte Order Marks (BOM) from Excel CSV exports;
    # io.StringIO preserves quoted multi-line cell values during CSV parsing.
    csv_content = s3_res["Body"].read().decode("utf-8-sig")
    reader = csv.DictReader(io.StringIO(csv_content))
    embed_cols = validate_csv_headers(reader.fieldnames, table_conf, target_file)

    # Only connect to Bedrock and RDS once config and CSV headers pass validation
    has_embedding = bool(embed_cols)
    bedrock = get_bedrock_client() if has_embedding else None
    conn = get_db_connection()

    try:
        # Ensure pgvector extension is available in the database
        # This is performed outside the transaction to prevent parallel race conditions
        # (duplicate key errors) when multiple Lambdas trigger simultaneously.
        conn.run("CREATE EXTENSION IF NOT EXISTS vector;")

        # Wrap data ingestion in a transaction for atomicity
        conn.run("BEGIN")

        # 2. TABLE INITIALISATION
        # To ensure the database matches the latest YAML/CSV schema, we drop
        # the existing table and recreate it. This removes stale data and locks.
        columns = table_conf["columns"]
        data_cols = list(columns.keys())

        # Build column definitions; automatically add the vector column when vectorising
        col_parts = ["id SERIAL PRIMARY KEY"]
        col_parts.extend(f"{name} {dtype}" for name, dtype in columns.items())
        if has_embedding:
            col_parts.append("embedding VECTOR(1024)")

        col_definitions = ", ".join(col_parts)

        logger.info(f"Initialising/recreating table: {target_table}")
        conn.run(f"DROP TABLE IF EXISTS {target_table} CASCADE;")
        conn.run(f"CREATE TABLE {target_table} ({col_definitions});")

        # 3. DYNAMIC INGESTION & EMBEDDING
        rows_processed = 0
        insert_cols = [*data_cols, "embedding"] if has_embedding else data_cols
        insert_sql = (
            f"INSERT INTO {target_table} ({', '.join(insert_cols)}) "
            f"VALUES ({', '.join(f':{k}' for k in insert_cols)})"
        )

        logger.info(f"Starting ingestion for {target_table}...")
        for i, row in enumerate(reader):
            # Map CSV row data to the columns defined in the YAML - force blank strings to None for SQL NULL conversion
            params = {
                name: (row.get(name) if row.get(name) != "" else None)
                for name in data_cols
            }

            # Semantic Embedding Logic
            if has_embedding:
                text_to_embed = ". ".join(
                    f"{col}: {row.get(col, '')}" for col in embed_cols
                )
                try:
                    # Invoke Bedrock to generate a 1024-dimension vector
                    vector = get_embedding(bedrock, text_to_embed)
                    # pgvector explicitly requires square brackets [val1, val2, ...] -
                    # Do not pass the raw Python list, as standard Postgres arrays use {} and will crash
                    params["embedding"] = "[" + ",".join(map(str, vector)) + "]"
                except Exception as e:
                    logger.error(
                        f"ERROR: Failed to generate embedding for row {i} in {target_table}: {e}"
                    )
                    raise

            conn.run(insert_sql, **params)
            rows_processed += 1

            if rows_processed % 10 == 0:
                logger.info(f"Processed {rows_processed} rows for {target_table}...")

        # Commit all successfully processed rows
        conn.run("COMMIT")
        logger.info(
            f"Ingestion complete for {target_table}. Total rows processed: {rows_processed}"
        )
        return {
            "status": "success",
            "table": target_table,
            "rows_processed": rows_processed,
        }

    except Exception as e:
        # Roll back the transaction if any row or embedding call fails
        conn.run("ROLLBACK")
        logger.error(f"DATABASE ERROR: {str(e)}")
        raise e
    finally:
        conn.close()
