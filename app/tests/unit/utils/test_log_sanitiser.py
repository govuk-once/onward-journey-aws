import json
import pytest

from app.shared.utils.log_sanitiser import create_audit_json


class TestCreateAuditJson:
    def test_scrubs_single_sensitive_field_and_records_length(self):
        secret_query = "My NI number is AB123456C"
        event = {
            "query": secret_query,
            "kb_identifier": "hmrc-tax",
        }

        raw_json = create_audit_json(event, scrub_fields=("query",))

        assert secret_query not in raw_json
        assert json.loads(raw_json) == {
            "kb_identifier": "hmrc-tax",
            "query_length": 25,
        }

    def test_scrubs_multiple_sensitive_fields_preserving_only_present_ones(self):
        secret_message = "Need help renewing licence for John Doe"
        secret_summary = "User lost photocard at 10 Downing St"
        event = {
            "method": "connect_to_live_chat",
            "thread_id": "t-123",
            "message": secret_message,
            "summary": secret_summary,
        }
        scrub_fields = ("message", "summary", "reason")

        raw_json = create_audit_json(event, scrub_fields=scrub_fields)

        assert secret_message not in raw_json
        assert secret_summary not in raw_json
        assert json.loads(raw_json) == {
            "method": "connect_to_live_chat",
            "thread_id": "t-123",
            "message_length": len(secret_message),
            "summary_length": len(secret_summary),
        }

    def test_handles_none_and_empty_string_values_safely(self):
        event = {
            "query": None,
            "message": "",
            "kb_identifier": "dvla",
        }

        raw_json = create_audit_json(event, scrub_fields=("query", "message"))

        assert json.loads(raw_json) == {
            "kb_identifier": "dvla",
            "query_length": 0,
            "message_length": 0,
        }

    def test_coerces_non_string_sensitive_values_without_raising(self):
        secret_number = 987654321
        event = {"query": secret_number, "flag": True}

        raw_json = create_audit_json(event, scrub_fields=("query", "flag"))

        assert str(secret_number) not in raw_json
        assert json.loads(raw_json) == {
            "query_length": 9,
            "flag_length": 4,
        }

    def test_does_not_mutate_original_event_dict(self):
        secret_query = "secret PII text"
        event = {"query": secret_query, "kb_identifier": "hmpo"}

        create_audit_json(event, scrub_fields=("query",))

        assert event == {"query": secret_query, "kb_identifier": "hmpo"}

    def test_raises_type_error_when_scrub_fields_is_bare_string(self):
        event = {"query": "secret PII text"}

        with pytest.raises(TypeError, match="scrub_fields must be a sequence"):
            create_audit_json(event, scrub_fields="query")  # type: ignore[arg-type]

    def test_payload_without_sensitive_fields_omits_all_length_fields(self):
        event = {
            "method": "check_chat_availability",
            "thread_id": "t-123",
            "live_chat_identifier": "ho-visa-005",
        }

        raw_json = create_audit_json(
            event, scrub_fields=("message", "summary", "reason")
        )

        assert json.loads(raw_json) == event
