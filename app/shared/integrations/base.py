from abc import ABC, abstractmethod
import json
import logging
import os
from typing import Any, Dict

from utils.aws import get_secrets_client

secrets_client = get_secrets_client()
ENV_PREFIX = os.environ.get("ENV_PREFIX")

logger = logging.getLogger()
logger.setLevel(os.getenv("LOG_LEVEL", "INFO"))


class BaseCrmProvider(ABC):
    def __init__(self, identifier: str, config: Dict[str, Any]):
        """
        Initialises the CRM Provider with basic configuration and credentials.

        Args:
            identifier: The unique identifier for this CRM instance.
            config: Configuration dictionary from Parameter Store or CRM_CONFIG_MAP.
        """
        self.identifier = identifier
        self.config = config
        self.creds = self._load_dynamic_secrets()
        self._token = None
        self._token_expiry = 0

    def _resolve_secret_id(self) -> str:
        """Resolve Secrets Manager secret ID for both shared/ and legacy env-prefixed paths."""
        if "secret_id" in self.config:
            return self.config["secret_id"]

        secret_path = self.config["secret_path"]
        if secret_path.startswith(("shared/", "arn:")):
            return secret_path
        return f"{ENV_PREFIX}/{secret_path}"

    def _load_dynamic_secrets(self) -> Dict[str, Any]:
        """Retrieve and cache the raw secret data from AWS Secrets Manager."""
        full_secret_name = self._resolve_secret_id()
        platform = self.config.get("platform", "unknown").capitalize()
        logger.info(
            "Fetching %s Secrets from AWS Secrets Manager for: %s",
            platform,
            self.identifier,
        )
        response = secrets_client.get_secret_value(SecretId=full_secret_name)
        return json.loads(response["SecretString"])

    @abstractmethod
    def fetch_adviser_availability(self) -> str:
        pass

    @abstractmethod
    def initiate_chat(self, event: Dict[str, Any]) -> Dict[str, Any]:
        """
        Initiate a handoff/session with the target CRM platform.

        Implementations should return a dict containing an explicit
        `transition_to_human_chat` boolean flag indicating whether the session
        state should move to `HUMAN_CHAT`, along with a `status` string and
        any provider-specific session/routing fields (such as `crm_chat_id` or
        `live_chat_identifier`).
        """
        pass

    @abstractmethod
    def forward_user_message(self, event: Dict[str, Any]) -> Dict[str, Any]:
        pass

    def end_chat(self, crm_chat_id: str) -> Dict[str, Any]:
        raise NotImplementedError(
            f"{self.__class__.__name__} does not implement end_chat"
        )
