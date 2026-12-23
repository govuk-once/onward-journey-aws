import pytest
import json
import asyncio
import logging
from unittest.mock import patch, MagicMock, ANY

from botocore.exceptions import ClientError
from langchain_core.messages import AIMessageChunk, ToolMessage

from app.agentcore.orchestrator.orchestrator import (
    check_connection,
    orchestrator_entrypoint,
)

# Unwrap decorator to test the raw async generator
entry_func = getattr(orchestrator_entrypoint, "__wrapped__", orchestrator_entrypoint)


def make_chunk(text: str, msg_id: str = "msg-chunk-1"):
    """Helper to simulate LangGraph streaming chunk objects."""
    chunk = MagicMock()
    chunk.id = msg_id
    chunk.tool_call_chunks = []
    chunk.content = [{"type": "text", "text": text}]
    return chunk, {"langgraph_node": "chatbot"}


class TestCheckConnection:
    def test_logs_success_when_port_is_open(self, caplog):
        with (
            patch("socket.create_connection") as mock_socket,
            caplog.at_level(logging.INFO, logger="bedrock_agentcore.app"),
        ):
            check_connection("fake-host.com", 443, thread_id="t-100", actor_id="a-200")

            mock_socket.assert_called_once_with(("fake-host.com", 443), timeout=2)
            assert "✅ Connection to fake-host.com successful" in caplog.text
            assert "thread_id=t-100" in caplog.text
            assert "actor_id=a-200" in caplog.text

    def test_logs_error_without_raising_when_timed_out(self, caplog):
        with (
            patch("socket.create_connection", side_effect=TimeoutError("Timed out")),
            caplog.at_level(logging.ERROR, logger="bedrock_agentcore.app"),
        ):
            check_connection("fake-host.com", 443, thread_id="t-100", actor_id="a-200")

            assert "❌ Connection to fake-host.com failed" in caplog.text
            assert "thread_id=t-100" in caplog.text
            assert "actor_id=a-200" in caplog.text


class TestOrchestratorValidation:
    @pytest.mark.asyncio
    async def test_returns_error_when_message_payload_is_missing(self, caplog):
        event = {"body": json.dumps({"thread_id": "t-123", "actor_id": "a-456"})}

        with caplog.at_level(logging.INFO, logger="bedrock_agentcore.app"):
            results = [json.loads(chunk) async for chunk in entry_func(event)]

        assert len(results) == 1
        assert results[0].get("error") == "No 'message' found in request payload"

        records = [r for r in caplog.records if r.name == "bedrock_agentcore.app"]
        assert len(records) >= 2
        for record in records:
            assert "thread_id=t-123" in record.getMessage()
            assert "actor_id=a-456" in record.getMessage()


@pytest.mark.asyncio
@patch("app.agentcore.orchestrator.orchestrator.check_connection")
class TestWebSocketStreaming:
    @pytest.fixture
    def ws_event(self):
        return {
            "body": json.dumps({
                "message": "Hello",
                "thread_id": "thread-ws-001",
                "actor_id": "actor-ws-branch",
                "connection_id": "conn-xyz",
                "domain_name": "api.aws.com",
                "stage": "dev",
            })
        }

    @patch("app.agentcore.orchestrator.orchestrator.graph_app.astream")
    @patch("boto3.client")
    async def test_dispatches_chunks_and_done_signal_to_api_gateway(
        self, mock_boto, mock_astream, _mock_conn, ws_event
    ):
        mock_apigw = MagicMock()
        mock_boto.return_value = mock_apigw

        async def fake_stream(*_, **__):
            yield make_chunk("chunk1 ", msg_id="m-1")
            yield make_chunk("chunk2", msg_id="m-2")

        mock_astream.side_effect = fake_stream

        async for _ in entry_func(ws_event):
            pass

        mock_boto.assert_called_once_with(
            "apigatewaymanagementapi",
            endpoint_url="https://api.aws.com/dev",
            region_name="eu-west-2",
            config=ANY,
        )

        assert mock_apigw.post_to_connection.call_count == 3
        payloads = [
            json.loads(call.kwargs["Data"])
            for call in mock_apigw.post_to_connection.call_args_list
        ]
        assert payloads == [
            {"type": "chunk", "text": "chunk1 "},
            {"type": "chunk", "text": "chunk2"},
            {"type": "done"},
        ]

    @patch("app.agentcore.orchestrator.orchestrator.graph_app.astream")
    @patch("boto3.client")
    async def test_aborts_llm_stream_on_client_disconnect(
        self, mock_boto, mock_astream, _mock_conn, ws_event, caplog
    ):
        mock_apigw = MagicMock()
        mock_boto.return_value = mock_apigw
        mock_apigw.post_to_connection.side_effect = ClientError(
            {"Error": {"Code": "GoneException"}}, "PostToConnection"
        )

        stream_iterations = 0

        async def infinite_stream(*_, **__):
            nonlocal stream_iterations
            while True:
                stream_iterations += 1
                yield make_chunk("spam", msg_id=f"m-{stream_iterations}")
                await asyncio.sleep(0.01)
                if stream_iterations > 50:
                    raise TimeoutError("Stream failed to abort early")

        mock_astream.side_effect = infinite_stream

        with caplog.at_level(logging.INFO, logger="bedrock_agentcore.app"):
            async for _ in entry_func(ws_event):
                pass

        assert stream_iterations < 50
        assert mock_apigw.post_to_connection.call_count == 1
        assert "GoneException" in caplog.text
        assert "thread_id=thread-ws-001" in caplog.text
        assert "actor_id=actor-ws-branch" in caplog.text

    @patch("app.agentcore.orchestrator.orchestrator.graph_app.astream")
    @patch("boto3.client")
    async def test_logs_and_continues_on_non_fatal_push_error(
        self, mock_boto, mock_astream, _mock_conn, ws_event, caplog
    ):
        mock_apigw = MagicMock()
        mock_boto.return_value = mock_apigw
        mock_apigw.post_to_connection.side_effect = [
            Exception("Temporary network blip"),
            None,
            None,
        ]

        async def fake_stream(*_, **__):
            yield make_chunk("chunk1", msg_id="m-1")
            yield make_chunk("chunk2", msg_id="m-2")

        mock_astream.side_effect = fake_stream

        with caplog.at_level(logging.ERROR, logger="bedrock_agentcore.app"):
            async for _ in entry_func(ws_event):
                pass

        assert mock_apigw.post_to_connection.call_count == 3
        assert (
            "Error pushing to WebSocket | thread_id=thread-ws-001 | actor_id=actor-ws-branch | error=Temporary network blip"
            in caplog.text
        )

    @patch("app.agentcore.orchestrator.orchestrator.graph_app.astream")
    async def test_falls_back_to_yielding_chunks_when_websocket_metadata_absent(
        self, mock_astream, _mock_conn
    ):
        console_event = {"body": json.dumps({"message": "Hello"})}

        async def fake_stream(*_, **__):
            yield make_chunk("console_chunk")

        mock_astream.side_effect = fake_stream

        results = [json.loads(chunk) async for chunk in entry_func(console_event)]

        assert results == [
            {"type": "chunk", "text": "console_chunk"},
            {"type": "done"},
        ]


@pytest.mark.asyncio
class TestOrchestratorAuditLogging:
    @patch("app.agentcore.orchestrator.orchestrator.graph_app.astream")
    async def test_all_info_lifecycle_and_tool_logs_include_trace_ids_without_pii(
        self, mock_astream, caplog
    ):
        pii_user_message = "My name is Jane Doe, NI QQ123456C, phone 07700900123"
        pii_tool_output = "Record for Jane Doe QQ123456C"
        pii_ai_reply = "Hello Jane Doe, regarding QQ123456C please call 0300 200 3300."

        tool_call_chunk = AIMessageChunk(
            content="",
            id="msg-tool-call-1",
            tool_call_chunks=[
                {
                    "name": "query_department_database",
                    "args": "{}",
                    "id": "tc-1",
                    "index": 0,
                }
            ],
        )
        tool_result_msg = ToolMessage(
            content=pii_tool_output,
            name="query_department_database",
            tool_call_id="tc-1",
            id="msg-tool-res-1",
        )
        ai_text_chunk = AIMessageChunk(
            content=pii_ai_reply,
            id="msg-ai-final-1",
        )

        async def fake_stream(*_, **__):
            yield (tool_call_chunk, {"langgraph_node": "chatbot"})
            yield (tool_result_msg, {"langgraph_node": "execute_tools"})
            yield (ai_text_chunk, {"langgraph_node": "chatbot"})

        mock_astream.side_effect = fake_stream

        event = {
            "body": json.dumps({
                "message": pii_user_message,
                "thread_id": "thread-session-777",
                "actor_id": "actor-amplify-pr-42",
            })
        }

        with (
            patch("socket.create_connection"),
            caplog.at_level(logging.INFO, logger="bedrock_agentcore.app"),
        ):
            frames = [json.loads(frame) async for frame in entry_func(event)]

        assert any(f.get("type") == "chunk" for f in frames)
        assert frames[-1] == {"type": "done"}

        records = [r for r in caplog.records if r.name == "bedrock_agentcore.app"]
        assert len(records) >= 6

        # Every emitted INFO log line (including check_connection) must carry both IDs
        for record in records:
            msg = record.getMessage()
            assert "thread_id=thread-session-777" in msg, f"Missing thread_id in: {msg}"
            assert "actor_id=actor-amplify-pr-42" in msg, f"Missing actor_id in: {msg}"

        full_log_text = "\n".join(r.getMessage() for r in records)
        assert "Received event" in full_log_text
        assert "🛠️ TOOL CALL: query_department_database" in full_log_text
        assert f"📥 TOOL RESULT: tool=query_department_database | length={len(pii_tool_output)}" in full_log_text
        assert f"🤖 FINAL AI RESPONSE length={len(pii_ai_reply)}" in full_log_text
        assert "Execution finished successfully" in full_log_text

        # Zero PII leaked at INFO level
        assert "Jane Doe" not in full_log_text
        assert "QQ123456C" not in full_log_text
        assert "07700900123" not in full_log_text

    @patch("app.agentcore.orchestrator.orchestrator.check_connection")
    @patch("app.agentcore.orchestrator.orchestrator.graph_app.astream")
    async def test_debug_logs_include_trace_ids(
        self, mock_astream, _mock_conn, caplog
    ):
        tool_result_msg = ToolMessage(
            content="Department contact details for DVLA",
            name="query_department_database",
            tool_call_id="tc-1",
            id="msg-tool-res-1",
        )
        ai_text_chunk = AIMessageChunk(
            content="Call DVLA on 0300 790 6801.",
            id="msg-ai-1",
        )

        async def fake_stream(*_, **__):
            yield (tool_result_msg, {"langgraph_node": "execute_tools"})
            yield (ai_text_chunk, {"langgraph_node": "chatbot"})

        mock_astream.side_effect = fake_stream

        event = {
            "body": json.dumps({
                "message": "DVLA phone number",
                "thread_id": "thread-dbg-1",
                "actor_id": "actor-dbg-2",
            })
        }

        with caplog.at_level(logging.DEBUG, logger="bedrock_agentcore.app"):
            async for _ in entry_func(event):
                pass

        debug_records = [
            r
            for r in caplog.records
            if r.name == "bedrock_agentcore.app" and r.levelno == logging.DEBUG
        ]
        assert len(debug_records) == 2

        debug_messages = [r.getMessage() for r in debug_records]
        for msg in debug_messages:
            assert "thread_id=thread-dbg-1" in msg
            assert "actor_id=actor-dbg-2" in msg

        assert any("📥 TOOL RESULT preview: tool=query_department_database" in m for m in debug_messages)
        assert any("🤖 FINAL AI RESPONSE text=Call DVLA on 0300 790 6801." in m for m in debug_messages)

    @patch("app.agentcore.orchestrator.orchestrator.check_connection")
    @patch("app.agentcore.orchestrator.orchestrator.graph_app.astream")
    async def test_logs_trace_ids_without_pii_and_reraises_on_stream_failure(
        self, mock_astream, _mock_conn, caplog
    ):
        async def failing_stream(*_, **__):
            raise RuntimeError("Upstream failure echoing PII QQ123456C")
            yield  # pragma: no cover - marks function as an async generator

        mock_astream.side_effect = failing_stream

        event = {
            "body": json.dumps({
                "message": "Help",
                "thread_id": "thread-crash-500",
                "actor_id": "actor-amplify-err",
            })
        }

        with (
            caplog.at_level(logging.ERROR, logger="bedrock_agentcore.app"),
            pytest.raises(RuntimeError),
        ):
            async for _ in entry_func(event):
                pass

        assert (
            "Orchestrator execution failed | thread_id=thread-crash-500 | actor_id=actor-amplify-err | error=RuntimeError"
            in caplog.text
        )
        assert "QQ123456C" not in caplog.text
