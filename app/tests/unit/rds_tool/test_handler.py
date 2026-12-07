import io
import json
from unittest.mock import MagicMock, patch
import pytest

from app.lambdas.rds_tool.handler import lambda_handler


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
        context = _make_gateway_context("ep5-rds-search-tool___query_knowledge_base")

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
        mock_db_conn.run.return_value = [
            ("HMRC Self Assessment", "0300 200 3310", "hmrc-chat", "hmrc-kb", "Tax help")
        ]
        event = {"query": "help with self assessment tax return"}
        context = _make_gateway_context(
            "ep5-rds-search-tool___query_department_database"
        )

        result = lambda_handler(event, context)

        assert result == [
            {
                "service": "HMRC Self Assessment",
                "phone": "0300 200 3310",
                "live_chat_identifier": "hmrc-chat",
                "knowledge_base_identifier": "hmrc-kb",
                "info": "Tax help",
            }
        ]
        mock_db_conn.close.assert_called_once()

    def test_query_knowledge_base_returns_formatted_articles_and_closes_db(
        self, mock_bedrock, mock_db_conn
    ):
        mock_db_conn.run.return_value = [
            ("Renew driving licence", "How to renew online...", "https://gov.uk/renew")
        ]
        event = {"query": "renew photocard", "kb_identifier": "dvla-kb"}
        context = _make_gateway_context("ep5-rds-search-tool___query_knowledge_base")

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
        context = _make_gateway_context("ep5-rds-search-tool___query_knowledge_base")

        result = lambda_handler(event, context)

        assert result == {"error": "kb_identifier is required"}
        mock_db_conn.run.assert_not_called()
        mock_db_conn.close.assert_called_once()
