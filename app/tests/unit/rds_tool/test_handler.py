import json
from unittest.mock import MagicMock, patch

import pytest

from app.lambdas.rds_tool.handler import (
    _load_searchable_table_columns,
    lambda_handler,
)


def _make_gateway_context(tool_name: str) -> MagicMock:
    context = MagicMock()
    context.client_context.custom = {"bedrockAgentCoreToolName": tool_name}
    return context


@pytest.fixture
def mock_bedrock():
    with patch("app.lambdas.rds_tool.handler.get_bedrock_client") as mock_get_client:
        mock_body = MagicMock()
        mock_body.read.return_value = '{"embedding": [0.1, 0.2, 0.3]}'

        mock_get_client.return_value.invoke_model.return_value = {"body": mock_body}
        yield mock_get_client.return_value


@pytest.fixture
def mock_db_conn():
    with patch("app.lambdas.rds_tool.handler.get_db_connection") as mock_get_conn:
        conn = MagicMock()
        mock_get_conn.return_value = conn
        yield conn


class TestAuditLogPIISanitisation:

    def test_lambda_handler_logs_query_length_without_raw_query_text(
        self, mock_bedrock, mock_db_conn, caplog
    ):
        mock_db_conn.run.return_value = []
        secret_query = "My name is Jane Doe and my NI number is QQ123456C"
        event = {
            "query": secret_query,
            "kb_identifier": "hmrc-tax",
        }
        context = _make_gateway_context("ab-rds-search-tool___query_knowledge_base")

        with caplog.at_level("INFO"):
            lambda_handler(event, context)

        assert "Jane Doe" not in caplog.text
        assert "QQ123456C" not in caplog.text
        assert f'"query_length": {len(secret_query)}' in caplog.text
        assert '"kb_identifier": "hmrc-tax"' in caplog.text


class TestRDSToolRouting:

    def test_query_department_database_returns_formatted_contacts_and_closes_db(
        self, mock_bedrock, mock_db_conn
    ):
        table_cols = {
            "mock_contacts": (
                "service",
                "phone_number",
                "live_chat_identifier",
                "knowledge_base_identifier",
                "info",
            )
        }
        mock_db_conn.run.return_value = [
            (
                "HMRC Self Assessment",
                "0300 200 3310",
                "hmrc-chat",
                "hmrc-kb",
                "Tax help",
                0.12,
            )
        ]
        event = {"query": "help with self assessment tax return"}
        context = _make_gateway_context(
            "ab-rds-search-tool___query_department_database"
        )

        with patch("app.lambdas.rds_tool.handler.SEARCHABLE_TABLE_COLUMNS", table_cols):
            result = lambda_handler(event, context)

        sql_query = mock_db_conn.run.call_args.args[0]
        assert (
            "SELECT service, phone_number, live_chat_identifier, knowledge_base_identifier, info,"
            in sql_query
        )
        assert "FROM mock_contacts" in sql_query
        assert result == [
            {
                "service": "HMRC Self Assessment",
                "phone_number": "0300 200 3310",
                "live_chat_identifier": "hmrc-chat",
                "knowledge_base_identifier": "hmrc-kb",
                "info": "Tax help",
            }
        ]
        mock_db_conn.close.assert_called_once()

    def test_query_department_database_ranks_across_multiple_tables_and_caps_at_three(
        self, mock_bedrock, mock_db_conn
    ):
        table_cols = {
            "table_a": ("service",),
            "table_b": ("service",),
        }
        mock_db_conn.run.side_effect = [
            [("Service A1", 0.40), ("Service A2", 0.10), ("Service A3", 0.50)],
            [("Service B1", 0.20), ("Service B2", 0.30)],
        ]
        event = {"query": "driver licensing"}
        context = _make_gateway_context(
            "ab-rds-search-tool___query_department_database"
        )

        with patch("app.lambdas.rds_tool.handler.SEARCHABLE_TABLE_COLUMNS", table_cols):
            result = lambda_handler(event, context)

        assert result == [
            {"service": "Service A2"},
            {"service": "Service B1"},
            {"service": "Service B2"},
        ]
        mock_db_conn.close.assert_called_once()

    def test_query_department_database_raises_when_no_tables_configured_and_closes_db(
        self, mock_bedrock, mock_db_conn
    ):
        event = {"query": "help with tax"}
        context = _make_gateway_context(
            "ab-rds-search-tool___query_department_database"
        )

        with patch("app.lambdas.rds_tool.handler.SEARCHABLE_TABLE_COLUMNS", {}):
            with pytest.raises(RuntimeError, match="No searchable tables configured"):
                lambda_handler(event, context)

        mock_db_conn.close.assert_called_once()

    def test_query_knowledge_base_returns_formatted_articles_and_closes_db(
        self, mock_bedrock, mock_db_conn
    ):
        mock_db_conn.run.return_value = [
            ("Renew driving licence", "How to renew online...", "https://gov.uk/renew")
        ]
        event = {"query": "renew photocard", "kb_identifier": "dvla-kb"}
        context = _make_gateway_context("ab-rds-search-tool___query_knowledge_base")

        result = lambda_handler(event, context)

        assert result == [
            {
                "title": "Renew driving licence",
                "content": "How to renew online...",
                "url": "https://gov.uk/renew",
            }
        ]
        mock_db_conn.close.assert_called_once()

    def test_query_knowledge_base_without_kb_identifier_returns_error_and_closes_db(
        self, mock_bedrock, mock_db_conn
    ):
        event = {"query": "renew photocard"}
        context = _make_gateway_context("ab-rds-search-tool___query_knowledge_base")

        result = lambda_handler(event, context)

        assert result == {"error": "kb_identifier is required"}
        mock_db_conn.run.assert_not_called()
        mock_db_conn.close.assert_called_once()


class TestSearchableTableColumnsValidation:

    def test_loads_valid_table_and_column_identifiers(self, monkeypatch):
        monkeypatch.setenv(
            "SEARCHABLE_TABLE_COLUMNS",
            json.dumps({"mock_contacts": ["service", "info"]}),
        )
        assert _load_searchable_table_columns() == {
            "mock_contacts": ("service", "info")
        }

    def test_rejects_empty_column_list(self, monkeypatch):
        monkeypatch.setenv(
            "SEARCHABLE_TABLE_COLUMNS", json.dumps({"mock_contacts": []})
        )
        with pytest.raises(ValueError, match="must define at least one column"):
            _load_searchable_table_columns()

    @pytest.mark.parametrize(
        "bad_table", ["dept; DROP TABLE users;--", "1starts_with_num"]
    )
    def test_rejects_invalid_table_identifier(self, monkeypatch, bad_table):
        monkeypatch.setenv(
            "SEARCHABLE_TABLE_COLUMNS", json.dumps({bad_table: ["service"]})
        )
        with pytest.raises(ValueError, match="Invalid SQL table identifier"):
            _load_searchable_table_columns()

    @pytest.mark.parametrize("bad_col", ["service; --", "col-with-hyphen"])
    def test_rejects_invalid_column_identifier(self, monkeypatch, bad_col):
        monkeypatch.setenv(
            "SEARCHABLE_TABLE_COLUMNS", json.dumps({"mock_contacts": [bad_col]})
        )
        with pytest.raises(ValueError, match="Invalid SQL column identifier"):
            _load_searchable_table_columns()

class TestAuditLogPIISanitisation:

    def test_lambda_handler_logs_query_length_without_raw_query_text(
        self, mock_bedrock, mock_db_conn, caplog
    ):
        mock_db_conn.run.return_value = []
        secret_query = "My name is Jane Doe and my NI number is QQ123456C"
        event = {
            "query": secret_query,
            "kb_identifier": "hmrc-tax",
            "thread_id": "thread-123",
            "actor_id": "actor-amplify-dev",
        }
        context = _make_gateway_context("ab-rds-search-tool___query_knowledge_base")

        with caplog.at_level("INFO"):
            lambda_handler(event, context)

        assert "Jane Doe" not in caplog.text
        assert "QQ123456C" not in caplog.text
        assert f'"query_length": {len(secret_query)}' in caplog.text
        assert '"kb_identifier": "hmrc-tax"' in caplog.text
        assert '"thread_id": "thread-123"' in caplog.text
        assert '"actor_id": "actor-amplify-dev"' in caplog.text

        # Verify every emitted RDS log record carries both identifiers
        rds_records = [r for r in caplog.records if "GATEWAY EVENT" in r.message or "RESOLVED METHOD" in r.message]
        assert len(rds_records) == 2
        for record in rds_records:
            assert "thread_id=thread-123" in record.message
            assert "actor_id=actor-amplify-dev" in record.message

    def test_missing_kb_identifier_error_log_includes_thread_and_actor_ids(
        self, mock_bedrock, mock_db_conn, caplog
    ):
        event = {
            "query": "renew photocard",
            "thread_id": "thread-err-456",
            "actor_id": "actor-branch-2",
        }
        context = _make_gateway_context("ab-rds-search-tool___query_knowledge_base")

        with caplog.at_level("INFO"):
            result = lambda_handler(event, context)

        assert result == {"error": "kb_identifier is required"}
        error_records = [r for r in caplog.records if r.levelname == "ERROR"]
        assert len(error_records) == 1
        assert "thread_id=thread-err-456" in error_records[0].message
        assert "actor_id=actor-branch-2" in error_records[0].message
