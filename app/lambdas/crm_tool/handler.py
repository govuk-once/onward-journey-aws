"""
CRM Tool Lambda.

Acts as a backend tool service for CRM operations, interfacing with external
CRM platforms (such as Content Guru Storm for DVLA) via the ProviderFactory.
Facilitates human-in-the-loop transitions and ingests ongoing user messages during
active adviser sessions.

Supported Methods:
- check_chat_availability: Queries whether human advisers are online and accepting chats.
- connect_to_live_chat: Initiates a CRM chat session and transitions DynamoDB state to
  HUMAN_CHAT when signalled by the provider.
- forward_user_message_to_crm: Ingests active user messages during an established human session.
"""

import logging
import os
import time
from typing import Any, Dict, Optional, Tuple

import boto3
from botocore.exceptions import ClientError
from integrations.factory import Capability, ProviderFactory
from integrations.tooling import log_metric
from utils.log_sanitiser import create_audit_json

logger = logging.getLogger()
logger.setLevel(os.getenv("LOG_LEVEL", "INFO"))

SUPPORTED_METHODS = {
    "forward_user_message_to_crm",
    "check_chat_availability",
    "connect_to_live_chat",
}

SENSITIVE_AUDIT_FIELDS: Tuple[str, ...] = ("message", "summary", "reason")

# 14 days in seconds (14 * 86,400 = 1,209,600s) for session retention
SESSION_TTL_SECONDS = 14 * 86_400

DYNAMODB_RESOURCE = boto3.resource("dynamodb")
TABLE_CACHE: Optional[Any] = None


def get_sessions_table() -> Any:
    """Retrieve the DynamoDB sessions Table resource with in-memory caching."""
    global TABLE_CACHE
    if TABLE_CACHE is None:
        table_name = os.environ.get("SESSIONS_TABLE_NAME")
        if not table_name:
            logger.error("Missing required environment variable: SESSIONS_TABLE_NAME")
            raise RuntimeError(
                "Missing required environment variable: SESSIONS_TABLE_NAME"
            )
        TABLE_CACHE = DYNAMODB_RESOURCE.Table(table_name)
    return TABLE_CACHE


def _transition_state_to_human_chat(
    session_id: str,
    live_chat_identifier: str,
    crm_chat_id: Optional[str] = None,
) -> None:
    """
    Atomically updates an existing DynamoDB session record to HUMAN_CHAT,
    refreshes its rolling TTL and updated_at timestamp, and persists routing
    identifiers when provided by the CRM provider.
    """
    table = get_sessions_table()
    now_epoch = int(time.time())
    new_ttl = now_epoch + SESSION_TTL_SECONDS

    updates: Dict[str, Any] = {
        "state": "HUMAN_CHAT",
        "live_chat_identifier": live_chat_identifier,
        "updated_at": now_epoch,
        "ttl": new_ttl,
    }
    if crm_chat_id is not None:
        updates["crm_chat_id"] = crm_chat_id

    expr_names: Dict[str, str] = {}
    expr_values: Dict[str, Any] = {}
    set_clauses: list[str] = []

    for idx, (attr_name, value) in enumerate(updates.items()):
        name_key = f"#attr_{idx}"
        val_key = f":val_{idx}"
        expr_names[name_key] = attr_name
        expr_values[val_key] = value
        set_clauses.append(f"{name_key} = {val_key}")

    try:
        table.update_item(
            Key={"session_id": session_id},
            UpdateExpression="SET " + ", ".join(set_clauses),
            ConditionExpression="attribute_exists(session_id)",
            ExpressionAttributeNames=expr_names,
            ExpressionAttributeValues=expr_values,
        )
        logger.info(
            "Transitioned session_id=%s to HUMAN_CHAT (live_chat_identifier=%s, crm_chat_id=%s)",
            session_id,
            live_chat_identifier,
            crm_chat_id,
        )
    except ClientError as exc:
        logger.error(
            "Failed to transition session_id=%s to HUMAN_CHAT: %s",
            session_id,
            exc,
            exc_info=True,
        )
        raise


def execute_crm_method(
    method: str, thread_id: str, chat_id: Optional[str], event: Dict[str, Any]
) -> Any:
    """Routes the validated method to the appropriate CRM provider action."""
    # Reject unsupported methods immediately before provider resolution
    if method not in SUPPORTED_METHODS:
        logger.error("Unknown method: %s", method)
        return {"error": f"METHOD_ERROR: {method} not supported."}

    if not chat_id:
        logger.error(
            "Missing 'live_chat_identifier' for method=%s, thread_id=%s",
            method,
            thread_id,
        )
        return {
            "error": "VALIDATION_ERROR: Missing required 'live_chat_identifier' parameter."
        }

    # Resolve provider adapter via ProviderFactory for live chat orchestration
    provider = ProviderFactory.get_provider(chat_id, Capability.CHAT_AVAILABILITY)

    # Phase 1a: Pre-handoff availability check invoked by AgentCore orchestrator
    if method == "check_chat_availability":
        return provider.fetch_adviser_availability()

    # Phase 1b: Initial live chat session creation invoked by AgentCore orchestrator
    if method == "connect_to_live_chat":
        result = provider.initiate_chat(event)
        should_transition = bool(
            isinstance(result, dict) and result.get("transition_to_human_chat") is True
        )

        if should_transition:
            session_id = event.get("session_id") or thread_id
            live_chat_identifier = result.get("live_chat_identifier") or chat_id
            crm_chat_id = result.get("crm_chat_id")
            _transition_state_to_human_chat(
                session_id=session_id,
                live_chat_identifier=live_chat_identifier,
                crm_chat_id=crm_chat_id,
            )
            log_metric("LiveHandoffInitiated", {"Target": chat_id, "Trace": thread_id})
        else:
            logger.info(
                "Provider '%s' did not trigger HUMAN_CHAT transition (status=%s)",
                chat_id,
                result.get("status") if isinstance(result, dict) else None,
            )

        return result

    # Phase 2: User message forwarding during an active human session (AI bypass)
    if method == "forward_user_message_to_crm":
        logger.info(
            "Forwarding active user message to CRM for thread_id: %s", thread_id
        )
        return provider.forward_user_message(event)

    logger.error("Method registered in SUPPORTED_METHODS but unhandled: %s", method)
    return {
        "error": f"NOT_IMPLEMENTED: Handler for method '{method}' is not implemented."
    }


def lambda_handler(event: Dict[str, Any], context: Any) -> Any:
    """
    Entry point for CRM operations, routing requests to provider integrations.

    Serves two distinct architectural callers:
    1. AgentCore Orchestrator (Synchronous JSON-RPC):
       Executes pre-handoff availability checks ('check_chat_availability') and
       session initialisation ('connect_to_live_chat').
    2. WebSocket Client Router (AI Bypass):
       Ingests ongoing user chat messages ('forward_user_message_to_crm')
       whilst the session is in 'HUMAN_CHAT' state.

    Args:
        event: The Lambda invocation payload containing:
            - method (str, required): The target action ('check_chat_availability',
              'connect_to_live_chat', or 'forward_user_message_to_crm').
            - thread_id (str, required): Conversation thread identifier used for tracing.
            - live_chat_identifier (str, required for provider operations): Target service
              provider key (e.g. 'dvla-storm') resolved via ProviderFactory.
            - session_id (str, optional): Explicit DynamoDB session PK; falls back to
              thread_id when omitted.
            - message (str, required for forwarding): Outbound user message text.
            - crm_chat_id (str, optional): External conversation identifier from CRM provider.
            - actor_id (str, optional): Authenticated user identifier for audit tracing.
            - summary (str, optional): Conversation summary passed during handoff.
            - reason (str, optional): Handoff reason passed during handoff.
        context: AWS Lambda execution context.

    Returns:
        Any: Provider operation result (dict or JSON string) or error payload dict.
    """
    method = event.get("method")
    thread_id = event.get("thread_id")
    chat_id = event.get("live_chat_identifier")

    audit_json = create_audit_json(event, scrub_fields=SENSITIVE_AUDIT_FIELDS)
    # Fail fast and loudly if mandatory invocation parameters are missing
    for required_field in ["method", "thread_id"]:
        if not event.get(required_field):
            logger.error(
                "Missing mandatory '%s' parameter in event: %s",
                required_field,
                audit_json,
            )
            return {
                "error": f"VALIDATION_ERROR: Missing required '{required_field}' parameter."
            }

    # Record sanitised audit trace without leaking user message content
    logger.info("CRM TOOL CALL | ThreadId: %s | Event: %s", thread_id, audit_json)

    try:
        return execute_crm_method(method, thread_id, chat_id, event)
    except Exception as e:
        logger.error("CRM TOOL TOP-LEVEL FAILURE: %s", e, exc_info=True)
        return {"error": "SERVICE_ERROR: Internal Tool Error."}
