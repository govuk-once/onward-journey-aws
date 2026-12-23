"""Content Guru Storm Web Chat API provider."""

import json
import logging
import random
import time
from typing import Any, Dict, Optional
import urllib.error
import urllib.parse
import urllib.request

from integrations.base import BaseCrmProvider

logger = logging.getLogger(__name__)

MAX_ID_LENGTH = 64
MAX_ORIGINATION_NAME_LENGTH = 64
MAX_SUBJECT_LENGTH = 64
MAX_ADDITIONAL_DATA_LENGTH = 1024

DEFAULT_TIMEOUT_SECONDS = 5
DEFAULT_MAX_RETRIES = 2
DEFAULT_BASE_BACKOFF_SECONDS = 0.5
DEFAULT_MAX_BACKOFF_SECONDS = 3.0
RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}


class StormApiError(Exception):
    """Raised when a Content Guru Storm Web Chat API call fails."""

    def __init__(self, message: str, status_code: Optional[int] = None):
        super().__init__(message)
        self.status_code = status_code


class ContentGuruProvider(BaseCrmProvider):
    """CRM provider implementation for Content Guru Storm Web Chat API."""

    def __init__(
        self,
        identifier: str,
        config: Dict[str, Any],
        timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS,
        max_retries: int = DEFAULT_MAX_RETRIES,
        base_backoff_seconds: float = DEFAULT_BASE_BACKOFF_SECONDS,
        max_backoff_seconds: float = DEFAULT_MAX_BACKOFF_SECONDS,
    ):
        super().__init__(identifier, config)
        self.timeout_seconds = timeout_seconds
        self.max_retries = max_retries
        self.base_backoff_seconds = base_backoff_seconds
        self.max_backoff_seconds = max_backoff_seconds

        self.queue_id: str = config.get("queue_id") or config.get("queue_name") or ""
        self.account_id: str = self._require_cred("account_id")
        self.api_key: str = self._require_cred("api_key")
        self.api_secret: str = self._require_cred("api_secret")
        self.base_url: str = self._require_cred("base_url").rstrip("/")
        if not self.base_url.startswith("https://"):
            raise ValueError(
                f"Invalid 'base_url' for '{self.identifier}': must use https://"
            )

    def _require_cred(self, key: str) -> str:
        value = self.creds.get(key)
        if not isinstance(value, str) or not value.strip():
            raise ValueError(
                f"Missing or empty '{key}' in Secrets Manager secret for '{self.identifier}'"
            )
        return value.strip()

    def _build_headers(self) -> Dict[str, str]:
        return {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "apiKey": self.api_key,
            "apiSecret": self.api_secret,
            "User-Agent": self.account_id,
        }

    @staticmethod
    def _parse_json_or_empty(raw: str) -> Dict[str, Any]:
        stripped = raw.strip()
        if not stripped:
            return {}
        try:
            parsed = json.loads(stripped)
            return parsed if isinstance(parsed, dict) else {}
        except json.JSONDecodeError:
            return {}

    def _request(
        self,
        method: str,
        path: str,
        payload: Optional[Dict[str, Any]] = None,
    ) -> tuple[int, Dict[str, Any]]:
        """Execute an HTTP request against Storm with capped exponential backoff for 429/5XX."""
        url = f"{self.base_url}{path}"
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        headers = self._build_headers()

        for attempt in range(self.max_retries + 1):
            req = urllib.request.Request(
                url=url,
                data=data,
                method=method,
                headers=headers,
            )
            try:
                with urllib.request.urlopen(  # nosec B310
                    req, timeout=self.timeout_seconds
                ) as resp:
                    status_code = resp.getcode()
                    raw_body = resp.read().decode("utf-8")
                    return status_code, self._parse_json_or_empty(raw_body)
            except urllib.error.HTTPError as exc:
                status_code = exc.code
                raw_error = exc.read().decode("utf-8", errors="replace")

                if status_code in RETRYABLE_STATUS_CODES and attempt < self.max_retries:
                    delay = self._compute_backoff(
                        attempt, exc.headers.get("Retry-After")
                    )
                    logger.warning(
                        "Storm API %s %s returned HTTP %s (attempt %s/%s). Retrying in %.2fs.",
                        method,
                        url,
                        status_code,
                        attempt + 1,
                        self.max_retries,
                        delay,
                    )
                    time.sleep(delay)
                    continue

                if status_code in {404, 409}:
                    return status_code, self._parse_json_or_empty(raw_error)

                raise StormApiError(
                    f"Storm API {method} {url} failed with HTTP {status_code}: {raw_error}",
                    status_code=status_code,
                ) from exc
            except urllib.error.URLError as exc:
                if attempt < self.max_retries:
                    delay = self._compute_backoff(attempt)
                    logger.warning(
                        "Storm API %s %s network error (%s, attempt %s/%s). Retrying in %.2fs.",
                        method,
                        url,
                        exc.reason,
                        attempt + 1,
                        self.max_retries,
                        delay,
                    )
                    time.sleep(delay)
                    continue
                raise StormApiError(
                    f"Storm API {method} {url} network error: {exc.reason}"
                ) from exc

        raise StormApiError(f"Storm API {method} {url} exhausted retries")

    def _compute_backoff(
        self, attempt: int, retry_after: Optional[str] = None
    ) -> float:
        if retry_after:
            try:
                return min(max(0.0, float(retry_after)), self.max_backoff_seconds)
            except ValueError:
                pass
        jitter = random.uniform(0, 0.25)
        delay = (self.base_backoff_seconds * (2**attempt)) + jitter
        return min(delay, self.max_backoff_seconds)

    @staticmethod
    def _truncate(value: Optional[str], max_len: int) -> Optional[str]:
        if value is None:
            return None
        cleaned = str(value).strip()
        if not cleaned:
            return None
        return cleaned[:max_len]

    @staticmethod
    def _format_handoff_body(
        reason: Optional[str], summary: Optional[str]
    ) -> Optional[str]:
        parts = []
        if reason and str(reason).strip():
            parts.append(f"Reason: {str(reason).strip()}")
        if summary and str(summary).strip():
            parts.append(f"Summary: {str(summary).strip()}")
        return "\n".join(parts) if parts else None

    def fetch_adviser_availability(self) -> str:
        """
        MVP stub for queue adviser availability.

        Storm Flow API credentials are out of scope for the initial MVP; returns
        available by default unless explicitly disabled via Parameter Store config.
        """
        assume_available = self.config.get("assume_available", True)
        if not assume_available:
            return json.dumps(
                {
                    "available": False,
                    "queue_name": self.queue_id,
                    "reason": "Queue availability disabled by configuration.",
                }
            )
        return json.dumps(
            {
                "available": True,
                "queue_name": self.queue_id,
                "estimated_wait_seconds": None,
                "mvp_stub": True,
            }
        )

    def initiate_chat(self, event: Dict[str, Any]) -> Dict[str, Any]:
        """
        Create a new Storm Web Chat session via PUT /api/v1/chats.

        Passes `queue_id` (or `queue_name`) as `subject` and `reason` + `summary`
        in `additionalData`.
        """
        thread_id = self._truncate(event.get("thread_id"), MAX_ID_LENGTH)
        if not thread_id:
            raise ValueError("Missing 'thread_id' required to create Storm chat")

        if not self.queue_id:
            raise ValueError(
                f"Missing 'queue_id' (or 'queue_name') in config for '{self.identifier}'"
            )

        origination_name = (
            self._truncate(event.get("actor_id"), MAX_ORIGINATION_NAME_LENGTH)
            or "GOV.UK User"
        )
        subject = self._truncate(self.queue_id, MAX_SUBJECT_LENGTH)
        handoff_body = self._format_handoff_body(
            event.get("reason"), event.get("summary")
        )
        additional_data = self._truncate(handoff_body, MAX_ADDITIONAL_DATA_LENGTH)

        payload: Dict[str, Any] = {
            "id": thread_id,
            "originationName": origination_name,
            "subject": subject,
            "additionalData": additional_data,
        }

        status_code, body = self._request("PUT", "/api/v1/chats", payload=payload)

        if status_code == 409:
            crm_chat_id = body.get("chatId") or thread_id
            logger.warning(
                "Storm chat already exists for thread_id=%s (HTTP 409, chatId=%s)",
                thread_id,
                crm_chat_id,
            )
            return {
                "status": "already_exists",
                "transition_to_human_chat": True,
                "crm_chat_id": crm_chat_id,
                "live_chat_identifier": self.identifier,
            }

        crm_chat_id = body.get("chatId")
        if not crm_chat_id:
            raise StormApiError(
                f"Storm PUT /api/v1/chats succeeded ({status_code}) but returned no chatId",
                status_code=status_code,
            )

        return {
            "status": "connected",
            "transition_to_human_chat": True,
            "crm_chat_id": crm_chat_id,
            "live_chat_identifier": self.identifier,
        }

    def forward_user_message(self, event: Dict[str, Any]) -> Dict[str, Any]:
        """Forward an active user message to Storm via POST /api/v1/chats/{chatID}/messages."""
        crm_chat_id = event.get("crm_chat_id")
        message = event.get("message")
        if not crm_chat_id:
            raise ValueError("Missing 'crm_chat_id' required to forward message")
        if not isinstance(message, str) or not message.strip():
            raise ValueError("Missing 'message' required to forward message")

        origination_name = (
            self._truncate(event.get("actor_id"), MAX_ORIGINATION_NAME_LENGTH)
            or "GOV.UK User"
        )
        payload = {
            "originationName": origination_name,
            "messageParts": [{"type": "Text", "text": message}],
        }

        encoded_chat_id = urllib.parse.quote(str(crm_chat_id), safe="")
        status_code, body = self._request(
            "POST", f"/api/v1/chats/{encoded_chat_id}/messages", payload=payload
        )
        if status_code == 404:
            raise StormApiError(
                f"Storm chat '{crm_chat_id}' not found when forwarding message",
                status_code=404,
            )

        return {
            "status": "sent",
            "message_id": body.get("messageId"),
            "timestamp": body.get("timestamp"),
        }

    def end_chat(self, crm_chat_id: str) -> Dict[str, Any]:
        """End an active Storm chat via DELETE /api/v1/chats/{chatID}."""
        if not crm_chat_id:
            raise ValueError("Missing 'crm_chat_id' required to end chat")

        encoded_chat_id = urllib.parse.quote(str(crm_chat_id), safe="")
        status_code, _ = self._request("DELETE", f"/api/v1/chats/{encoded_chat_id}")
        if status_code == 404:
            logger.info("Storm chat '%s' already ended or not found (404)", crm_chat_id)
            return {"status": "not_found", "crm_chat_id": crm_chat_id}

        return {"status": "ended", "crm_chat_id": crm_chat_id}
