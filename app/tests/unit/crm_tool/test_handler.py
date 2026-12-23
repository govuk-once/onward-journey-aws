import json
from unittest.mock import MagicMock, patch

from botocore.exceptions import ClientError
import pytest

import app.lambdas.crm_tool.handler as crm_handler
from app.lambdas.crm_tool.handler import SESSION_TTL_SECONDS, lambda_handler

TEST_THREAD_ID = "thread-12345"
TEST_CHAT_ID = "dvla-storm"
TEST_TABLE_NAME = "test-sessions"


@pytest.fixture(autouse=True)
def reset_table_cache_and_env(monkeypatch):
    """Ensure TABLE_CACHE never leaks across unit tests."""
    crm_handler.TABLE_CACHE = None
    monkeypatch.setenv("SESSIONS_TABLE_NAME", TEST_TABLE_NAME)
    yield
    crm_handler.TABLE_CACHE = None


@pytest.fixture
def mock_sessions_table():
    with patch.object(crm_handler.DYNAMODB_RESOURCE, "Table") as mock_table_ctor:
        table = MagicMock()
        mock_table_ctor.return_value = table
        yield table


@pytest.fixture
def base_crm_event():
    return {
        "method": "forward_user_message_to_crm",
        "thread_id": TEST_THREAD_ID,
        "live_chat_identifier": TEST_CHAT_ID,
        "crm_chat_id": "storm-chat-123",
        "message": "Hi, I am Jane Doe. My NI number is QQ123456C. Can you help?",
        "actor_id": "tester-123",
    }


@pytest.fixture
def payload_guard():
    """
    Watches an event dictionary and asserts during fixture teardown
    that the payload was not mutated in place after guard.watch(event) was called.
    """
    state = {}

    class Guard:
        def watch(self, target: dict):
            state["target"] = target
            state["snapshot"] = target.copy()

    yield Guard()

    if "target" in state:
        assert (
            state["target"] == state["snapshot"]
        ), "Event dictionary was mutated in place"


@pytest.fixture
def mock_crm_adapter():
    with patch(
        "app.lambdas.crm_tool.handler.ProviderFactory.get_provider"
    ) as mock_factory:
        adapter_instance = MagicMock()
        mock_factory.return_value = adapter_instance
        yield adapter_instance


@pytest.fixture
def mock_log_metric():
    with patch("app.lambdas.crm_tool.handler.log_metric") as mock_log:
        yield mock_log


class TestAuditLogPIISanitisation:

    def test_lambda_handler_logs_sanitised_followup_message_without_free_text(
        self, base_crm_event, mock_crm_adapter, caplog
    ):
        mock_crm_adapter.forward_user_message.return_value = {
            "status": "sent",
            "message_id": "msg-001",
        }
        with caplog.at_level("INFO"):
            lambda_handler(base_crm_event, None)

        assert "Jane Doe" not in caplog.text
        assert "QQ123456C" not in caplog.text
        assert '"message_length": 59' in caplog.text
        assert "summary_length" not in caplog.text
        assert "reason_length" not in caplog.text

    def test_lambda_handler_logs_sanitised_handoff_lengths_without_free_text(
        self, mock_crm_adapter, mock_sessions_table, caplog
    ):
        mock_crm_adapter.initiate_chat.return_value = {
            "status": "connected",
            "transition_to_human_chat": True,
            "crm_chat_id": "crm-chat-999",
            "live_chat_identifier": "ho-visa-005",
        }
        event = {
            "method": "connect_to_live_chat",
            "thread_id": TEST_THREAD_ID,
            "live_chat_identifier": "ho-visa-005",
            "summary": "Sensitive user context summary",
            "reason": "Sensitive handoff reason",
        }

        with caplog.at_level("INFO"):
            lambda_handler(event, None)

        assert "Sensitive user context summary" not in caplog.text
        assert "Sensitive handoff reason" not in caplog.text
        assert '"summary_length": 30' in caplog.text
        assert '"reason_length": 24' in caplog.text
        assert "message_length" not in caplog.text


class TestMandatoryPayloadValidation:

    def test_missing_method_returns_validation_error(self, base_crm_event):
        del base_crm_event["method"]
        response = lambda_handler(base_crm_event, None)

        assert "error" in response
        assert "VALIDATION_ERROR" in response["error"]
        assert "method" in response["error"]

    def test_missing_thread_id_returns_validation_error(self, base_crm_event):
        del base_crm_event["thread_id"]
        response = lambda_handler(base_crm_event, None)

        assert "error" in response
        assert "VALIDATION_ERROR" in response["error"]
        assert "thread_id" in response["error"]

    def test_missing_live_chat_identifier_returns_validation_error(
        self, base_crm_event
    ):
        del base_crm_event["live_chat_identifier"]
        response = lambda_handler(base_crm_event, None)

        assert response == {
            "error": "VALIDATION_ERROR: Missing required 'live_chat_identifier' parameter."
        }


class TestCRMMethodRouting:

    def test_forward_user_message_dispatches_to_provider_adapter(
        self, base_crm_event, mock_crm_adapter, payload_guard
    ):
        expected_response = {
            "status": "sent",
            "message_id": "msg-123",
            "timestamp": "2026-12-21T12:00:00Z",
        }
        base_crm_event["method"] = "forward_user_message_to_crm"
        mock_crm_adapter.forward_user_message.return_value = expected_response
        payload_guard.watch(base_crm_event)

        response = lambda_handler(base_crm_event, None)

        assert response == expected_response
        mock_crm_adapter.forward_user_message.assert_called_once_with(base_crm_event)
        mock_crm_adapter.fetch_adviser_availability.assert_not_called()

    def test_check_chat_availability_returns_json_string_when_advisers_online(
        self, base_crm_event, mock_crm_adapter, payload_guard
    ):
        expected_response = json.dumps(
            {"available": True, "queue_name": "DVLA_Queue", "mvp_stub": True}
        )
        base_crm_event["method"] = "check_chat_availability"
        mock_crm_adapter.fetch_adviser_availability.return_value = expected_response
        payload_guard.watch(base_crm_event)

        response = lambda_handler(base_crm_event, None)

        assert response == expected_response
        mock_crm_adapter.fetch_adviser_availability.assert_called_once()

    def test_check_chat_availability_returns_unavailable_when_queue_closed_or_full(
        self, base_crm_event, mock_crm_adapter, payload_guard
    ):
        expected_response = json.dumps(
            {"available": False, "reason": "outside_operating_hours"}
        )
        base_crm_event["method"] = "check_chat_availability"
        mock_crm_adapter.fetch_adviser_availability.return_value = expected_response
        payload_guard.watch(base_crm_event)

        response = lambda_handler(base_crm_event, None)

        assert response == expected_response
        mock_crm_adapter.fetch_adviser_availability.assert_called_once()

    @patch("app.lambdas.crm_tool.handler.time.time", return_value=1_700_000_000)
    def test_connect_to_live_chat_transitions_dynamodb_and_logs_metric(
        self,
        _mock_time,
        base_crm_event,
        mock_crm_adapter,
        mock_sessions_table,
        mock_log_metric,
        payload_guard,
    ):
        expected_response = {
            "status": "connected",
            "transition_to_human_chat": True,
            "crm_chat_id": "crm-chat-999",
            "live_chat_identifier": TEST_CHAT_ID,
        }
        base_crm_event["method"] = "connect_to_live_chat"
        mock_crm_adapter.initiate_chat.return_value = expected_response
        payload_guard.watch(base_crm_event)

        response = lambda_handler(base_crm_event, None)

        assert response == expected_response
        mock_crm_adapter.initiate_chat.assert_called_once_with(base_crm_event)
        mock_sessions_table.update_item.assert_called_once()

        update_kwargs = mock_sessions_table.update_item.call_args.kwargs
        assert update_kwargs["Key"] == {"session_id": TEST_THREAD_ID}
        assert update_kwargs["ConditionExpression"] == "attribute_exists(session_id)"

        # Resolve dynamic placeholder mapping to verify persisted attributes
        resolved_updates = {
            update_kwargs["ExpressionAttributeNames"][name_k]: update_kwargs[
                "ExpressionAttributeValues"
            ][f":val_{name_k.split('_')[-1]}"]
            for name_k in update_kwargs["ExpressionAttributeNames"]
        }
        assert resolved_updates == {
            "state": "HUMAN_CHAT",
            "live_chat_identifier": TEST_CHAT_ID,
            "updated_at": 1_700_000_000,
            "ttl": 1_700_000_000 + SESSION_TTL_SECONDS,
            "crm_chat_id": "crm-chat-999",
        }

        mock_log_metric.assert_called_once_with(
            "LiveHandoffInitiated", {"Target": TEST_CHAT_ID, "Trace": TEST_THREAD_ID}
        )

    def test_connect_to_live_chat_uses_explicit_session_id_and_omits_none_crm_chat_id(
        self,
        base_crm_event,
        mock_crm_adapter,
        mock_sessions_table,
        mock_log_metric,
    ):
        base_crm_event["method"] = "connect_to_live_chat"
        base_crm_event["session_id"] = "explicit-session-id"
        mock_crm_adapter.initiate_chat.return_value = {
            "status": "connected",
            "transition_to_human_chat": True,
        }

        response = lambda_handler(base_crm_event, None)

        assert response["transition_to_human_chat"] is True
        update_kwargs = mock_sessions_table.update_item.call_args.kwargs
        assert update_kwargs["Key"] == {"session_id": "explicit-session-id"}
        assert "crm_chat_id" not in update_kwargs["ExpressionAttributeNames"].values()
        mock_log_metric.assert_called_once()

    def test_connect_to_live_chat_skips_transition_and_metric_when_flag_false(
        self,
        base_crm_event,
        mock_crm_adapter,
        mock_sessions_table,
        mock_log_metric,
        payload_guard,
    ):
        expected_response = {
            "status": "rejected",
            "transition_to_human_chat": False,
            "error_code": "CRM_CAPACITY_EXCEEDED",
        }
        base_crm_event["method"] = "connect_to_live_chat"
        mock_crm_adapter.initiate_chat.return_value = expected_response
        payload_guard.watch(base_crm_event)

        response = lambda_handler(base_crm_event, None)

        assert response == expected_response
        mock_crm_adapter.initiate_chat.assert_called_once_with(base_crm_event)
        mock_sessions_table.update_item.assert_not_called()
        mock_log_metric.assert_not_called()

    def test_unsupported_method_returns_method_error(
        self, base_crm_event, mock_crm_adapter
    ):
        base_crm_event["method"] = "unknown_method_xyz"

        response = lambda_handler(base_crm_event, None)

        assert response == {"error": "METHOD_ERROR: unknown_method_xyz not supported."}


class TestInternalErrorObfuscation:

    def test_unhandled_exception_during_availability_check_returns_generic_service_error(
        self, base_crm_event, mock_crm_adapter
    ):
        base_crm_event["method"] = "check_chat_availability"
        mock_crm_adapter.fetch_adviser_availability.side_effect = ConnectionError(
            "CRM Gateway timeout"
        )

        response = lambda_handler(base_crm_event, None)

        assert response == {"error": "SERVICE_ERROR: Internal Tool Error."}

    def test_crm_handoff_exception_aborts_metric_and_returns_generic_service_error(
        self, base_crm_event, mock_crm_adapter, mock_sessions_table, mock_log_metric
    ):
        base_crm_event["method"] = "connect_to_live_chat"
        mock_crm_adapter.initiate_chat.side_effect = TimeoutError(
            "Socket connection dropped"
        )

        response = lambda_handler(base_crm_event, None)

        assert response == {"error": "SERVICE_ERROR: Internal Tool Error."}
        mock_sessions_table.update_item.assert_not_called()
        mock_log_metric.assert_not_called()

    def test_dynamodb_conditional_check_failure_aborts_metric_and_returns_service_error(
        self, base_crm_event, mock_crm_adapter, mock_sessions_table, mock_log_metric
    ):
        base_crm_event["method"] = "connect_to_live_chat"
        mock_crm_adapter.initiate_chat.return_value = {
            "status": "connected",
            "transition_to_human_chat": True,
            "crm_chat_id": "crm-chat-999",
        }
        mock_sessions_table.update_item.side_effect = ClientError(
            {
                "Error": {
                    "Code": "ConditionalCheckFailedException",
                    "Message": "The conditional request failed",
                }
            },
            "UpdateItem",
        )

        response = lambda_handler(base_crm_event, None)

        assert response == {"error": "SERVICE_ERROR: Internal Tool Error."}
        mock_log_metric.assert_not_called()

    def test_missing_sessions_table_env_var_returns_service_error_on_transition(
        self, base_crm_event, mock_crm_adapter, mock_log_metric, monkeypatch
    ):
        monkeypatch.delenv("SESSIONS_TABLE_NAME", raising=False)
        base_crm_event["method"] = "connect_to_live_chat"
        mock_crm_adapter.initiate_chat.return_value = {
            "status": "connected",
            "transition_to_human_chat": True,
            "crm_chat_id": "crm-chat-999",
        }

        response = lambda_handler(base_crm_event, None)

        assert response == {"error": "SERVICE_ERROR: Internal Tool Error."}
        mock_log_metric.assert_not_called()

    def test_unresolvable_provider_factory_returns_generic_service_error(
        self, base_crm_event
    ):
        base_crm_event["method"] = "check_chat_availability"
        with patch(
            "app.lambdas.crm_tool.handler.ProviderFactory.get_provider",
            side_effect=ValueError("Invalid provider identifier: unknown-crm"),
        ):
            response = lambda_handler(base_crm_event, None)

            assert response == {"error": "SERVICE_ERROR: Internal Tool Error."}
