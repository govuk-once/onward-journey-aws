"""
RDS Tool Lambda.

This Lambda function acts as a semantic search tool for the GOV.UK Contact
Assistant. It processes queries forwarded by the AgentCore Gateway,
generates vector embeddings for the query text, and performs high-speed
vector similarity searches (using pgvector) against the RDS database.

Supported Methods:
    - query_department_database: Searches for general department contact
      details and service descriptions.
    - query_knowledge_base: Searches for specific policy and guidance
      articles within a department's knowledge base.
"""

import json
import logging
import os
import re
from typing import Tuple

from utils.aws import get_bedrock_client
from utils.db import get_db_connection
from utils.log_sanitiser import create_audit_json

logger = logging.getLogger()
logger.setLevel(os.getenv("LOG_LEVEL", "INFO"))

IDENTIFIER_PATTERN = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]*$")
SENSITIVE_AUDIT_FIELDS: Tuple[str, ...] = ("query",)


def _load_searchable_table_columns() -> dict[str, tuple[str, ...]]:
    """Loads validated {table_name: (allowed_cols...)} mappings from SEARCHABLE_TABLE_COLUMNS."""
    raw = os.environ.get("SEARCHABLE_TABLE_COLUMNS", "{}")
    parsed = json.loads(raw)
    if not isinstance(parsed, dict):
        raise ValueError("SEARCHABLE_TABLE_COLUMNS must be a JSON object")

    validated: dict[str, tuple[str, ...]] = {}
    for table_name, columns in parsed.items():
        table = str(table_name).strip()
        if not IDENTIFIER_PATTERN.match(table):
            raise ValueError(f"Invalid SQL table identifier: {table_name}")
        if not isinstance(columns, list) or not columns:
            raise ValueError(f"Table '{table}' must define at least one column")

        safe_cols = []
        for col in columns:
            col_name = str(col).strip()
            if not IDENTIFIER_PATTERN.match(col_name):
                raise ValueError(f"Invalid SQL column identifier: {col}")
            safe_cols.append(col_name)
        validated[table] = tuple(safe_cols)

    return validated


SEARCHABLE_TABLE_COLUMNS = _load_searchable_table_columns()


def lambda_handler(event, context):
    """
    Entry point for RDS search tool requests, routing to the appropriate search method.

    Args:
        event (dict): Tool arguments forwarded by the AgentCore MCP Gateway:
            - query (str): The natural language query to search for.
            - kb_identifier (str, optional): Department KB slug (required for KB searches).
            - thread_id (str, optional): Conversation thread identifier used for tracing.
            - actor_id (str, optional): Authenticated user/branch identifier for audit tracing.
        context (LambdaContext): AWS Lambda context containing `bedrockAgentCoreToolName`.

    Returns:
        list/dict: The raw search results (list of dicts) or an error dictionary.
            AgentCore Gateway will handle the JSON-RPC serialization.
    """
    thread_id = event.get("thread_id")
    actor_id = event.get("actor_id")

    audit_json = create_audit_json(event, scrub_fields=SENSITIVE_AUDIT_FIELDS)
    logger.info(
        "📥 GATEWAY EVENT: %s | thread_id=%s | actor_id=%s",
        audit_json,
        thread_id,
        actor_id,
    )

    # 1. Extract the Tool Name from the Gateway Context
    custom_context = {}
    if hasattr(context, "client_context") and context.client_context:
        custom_context = context.client_context.custom or {}

    full_method = custom_context.get("bedrockAgentCoreToolName", "")

    # Clean the prefix
    method = full_method.split("___")[-1] if "___" in full_method else full_method
    logger.info(
        "🔍 RESOLVED METHOD: %s | thread_id=%s | actor_id=%s",
        method,
        thread_id,
        actor_id,
    )

    # 2. Extract arguments
    query = event.get("query", "No query provided")
    kb_identifier = event.get("kb_identifier")

    # 3. Generate Vector Embedding using Amazon Titan v2
    # We use 1024 dimensions and normalisation to match our RDS pgvector settings
    bedrock = get_bedrock_client()
    embed_body = json.dumps({"inputText": query, "dimensions": 1024, "normalize": True})
    embed_resp = bedrock.invoke_model(
        modelId="amazon.titan-embed-text-v2:0",
        body=embed_body,
        contentType="application/json",
        accept="application/json",
    )
    embedding = json.loads(embed_resp["body"].read())["embedding"]

    # 4. Connect and Query RDS using pgvector similarity
    conn = get_db_connection()

    try:
        if "query_knowledge_base" in method:
            # KB Search: Filter by the specific department KB identifier
            if not kb_identifier:
                logger.error(
                    "❌ [ERROR] kb_identifier is required for %s | thread_id=%s | actor_id=%s",
                    method,
                    thread_id,
                    actor_id,
                )
                return {"error": "kb_identifier is required"}

            results = conn.run(
                """
                SELECT title, content, external_url
                FROM knowledge_base_articles
                WHERE kb_identifier = :kb_identifier
                ORDER BY embedding <=> :embed::vector LIMIT 3
                """,
                kb_identifier=kb_identifier,
                embed=str(embedding),
            )
            formatted_results = [
                {"title": r[0], "content": r[1], "url": r[2]} for r in results
            ]
        else:
            # Default to Contact Search across configured searchable tables
            if not SEARCHABLE_TABLE_COLUMNS:
                raise RuntimeError(
                    "No searchable tables configured in SEARCHABLE_TABLE_COLUMNS"
                )

            scored_results = []
            for table_name, allowed_cols in SEARCHABLE_TABLE_COLUMNS.items():
                cols_sql = ", ".join(allowed_cols)
                rows = conn.run(
                    f"""
                    SELECT {cols_sql}, (embedding <=> :embed::vector) AS distance
                    FROM {table_name}
                    ORDER BY distance ASC LIMIT 3
                    """,
                    embed=str(embedding),
                )
                dist_idx = len(allowed_cols)
                for r in rows:
                    item = {col: r[idx] for idx, col in enumerate(allowed_cols)}
                    scored_results.append((float(r[dist_idx]), item))

            scored_results.sort(key=lambda x: x[0])
            formatted_results = [item for _, item in scored_results[:3]]
    finally:
        conn.close()

    # 5. Return results
    return formatted_results
