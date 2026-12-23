import json
import logging
import os
from enum import Enum, auto
from functools import lru_cache
from typing import Any, Dict

from botocore.exceptions import ClientError
from integrations.base import BaseCrmProvider
from integrations.providers.content_guru import ContentGuruProvider
from integrations.providers.genesys import GenesysProvider
from utils.aws import get_ssm_client
from utils.config import CRM_CONFIG_MAP

logger = logging.getLogger(__name__)

CRM_INTEGRATION_PARAMETER_PREFIX = os.environ.get(
    "CRM_INTEGRATION_PARAMETER_PREFIX", "/shared/crm-integrations"
).rstrip("/")


class Capability(Enum):
    CHAT_AVAILABILITY = auto()
    KB_SYNC_META = auto()
    KB_FETCH = auto()


@lru_cache(maxsize=32)
def _fetch_ssm_config(identifier: str) -> Dict[str, Any]:
    """Fetch and parse CRM integration config from SSM Parameter Store."""
    ssm_client = get_ssm_client()
    param_name = f"{CRM_INTEGRATION_PARAMETER_PREFIX}/{identifier}"
    try:
        response = ssm_client.get_parameter(
            Name=param_name,
            WithDecryption=True,
        )
        config = json.loads(response["Parameter"]["Value"])
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") == "ParameterNotFound":
            raise ValueError(
                f"No configuration found for identifier: {identifier}"
            ) from exc
        raise
    except json.JSONDecodeError as exc:
        raise ValueError(
            f"Invalid JSON configuration in Parameter Store for identifier: {identifier}"
        ) from exc

    if not isinstance(config, dict):
        raise ValueError(
            f"Expected JSON object in Parameter Store for identifier: {identifier}"
        )
    return config


class ProviderFactory:
    @staticmethod
    def get_provider(identifier: str, capability: Capability) -> BaseCrmProvider:
        """
        Factory method to get an initialised provider instance for a specific capability.
        """
        if not identifier:
            raise ValueError("CRM identifier is required")

        config = CRM_CONFIG_MAP.get(identifier) or _fetch_ssm_config(identifier)
        platform = (config.get("platform") or "").strip().lower()

        if platform == "genesys":
            return GenesysProvider(identifier, config)
        if platform in {"content_guru", "content_guru_storm"}:
            return ContentGuruProvider(identifier, config)

        raise ValueError(
            f"Unsupported platform '{platform}' for identifier: {identifier}"
        )
