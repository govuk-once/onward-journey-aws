import json
import logging
import os
import time
import uuid
from typing import Any, Dict, List, Optional

import requests
from integrations.base import BaseCrmProvider
from utils.genesys_parser import parse_genesys_blocks

logger = logging.getLogger()
logger.setLevel(os.getenv("LOG_LEVEL", "INFO"))


class GenesysProvider(BaseCrmProvider):
    """
    Unified Genesys Cloud Provider.
    Handles Auth, Knowledge Base (KB), and Live Chat capabilities.
    """

    # --- AUTH & CORE ---

    def _refresh_oauth_token(self) -> str:
        """Authenticate with Genesys Cloud and cache the bearer token."""
        if self._token and time.time() < (self._token_expiry - 60):
            return self._token

        logger.info("🔐 Refreshing Genesys OAuth Token for %s...", self.identifier)
        auth_url = self.get_auth_url()
        resp = requests.post(
            auth_url,
            data={"grant_type": "client_credentials"},
            auth=(self.creds["client_id"], self.creds["client_secret"]),
            timeout=10,
        )
        resp.raise_for_status()

        data = resp.json()
        self._token = data["access_token"]
        self._token_expiry = time.time() + data["expires_in"]
        return self._token

    def get_api_url(self, path: str) -> str:
        region = self.config["api_region"]
        if not path.startswith("/"):
            path = f"/{path}"
        return f"https://api.{region}{path}"

    def get_auth_url(self) -> str:
        region = self.config["api_region"]
        return f"https://login.{region}/oauth/token"

    def get_standard_headers(self) -> Dict[str, str]:
        token = self._refresh_oauth_token()
        return {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}

    # --- KB CAPABILITIES ---

    def fetch_remote_modified_date(self) -> Optional[str]:
        headers = self.get_standard_headers()
        external_kb_id = self.creds.get("external_kb_id")
        url = self.get_api_url(f"/api/v2/knowledge/knowledgebases/{external_kb_id}")

        resp = requests.get(url, headers=headers, timeout=10)
        resp.raise_for_status()
        return resp.json().get("dateModified")

    def fetch_articles(self) -> List[Dict[str, Any]]:
        headers = self.get_standard_headers()
        external_kb_id = self.creds.get("external_kb_id")
        articles = []

        url = self.get_api_url(
            f"/api/v2/knowledge/knowledgebases/{external_kb_id}/documents"
        )

        while url:
            resp = requests.get(url, headers=headers, timeout=10)
            resp.raise_for_status()
            data = resp.json()

            for doc in data.get("entities", []):
                var_url = self.get_api_url(
                    f"/api/v2/knowledge/knowledgebases/{external_kb_id}/documents/{doc['id']}/variations"
                )
                var_resp = requests.get(var_url, headers=headers, timeout=10)
                var_data = var_resp.json()

                if var_data.get("entities"):
                    raw_text = parse_genesys_blocks(
                        var_data["entities"][0].get("body", {}).get("blocks", [])
                    )
                    articles.append(
                        {
                            "title": doc["title"],
                            "content": raw_text,
                            "kb_identifier": self.identifier,
                            "external_id": doc["id"],
                            "external_url": f"https://genesys.cloud/kb/{external_kb_id}/article/{doc['id']}",
                        }
                    )

            next_uri = data.get("nextUri")
            url = self.get_api_url(next_uri) if next_uri else None

        return articles

    # --- LIVE CHAT CAPABILITIES ---

    def fetch_adviser_availability(self) -> str:
        """
        Performs a three-stage check to verify if a human adviser is available in Genesys.
        """
        headers = self.get_standard_headers()
        q_id = self.creds.get("queue_id")

        if not q_id:
            return "Live chat is currently unavailable (missing configuration)."

        # --- PHASE 1: MEMBERSHIP CHECK ---
        # We query the Routing API to see if the department is staffed.
        # If 'joinedMemberCount' is 0, the queue is functionally 'Offline'.
        conf_url = self.get_api_url(f"/api/v2/routing/queues/{q_id}")
        conf = requests.get(conf_url, headers=headers, timeout=5).json()
        if conf.get("joinedMemberCount", 0) == 0:
            return "Live chat is currently unavailable."

        # --- PHASE 2: CHANNEL & PRESENCE CHECK ---
        # We filter for specific Routing Statuses (Qualifiers) to ensure the service is active.
        # We strictly only count IDLE (waiting) and INTERACTING (working) statuses.
        query_url = self.get_api_url("/api/v2/analytics/queues/observations/query")
        query_payload = {
            "filter": {
                "type": "and",
                "predicates": [
                    {"dimension": "queueId", "value": q_id},
                    {"dimension": "mediaType", "value": "message"},
                ],
            },
            "metrics": ["oOnQueueUsers"],
        }
        obs_resp = requests.post(
            query_url, headers=headers, json=query_payload, timeout=5
        )
        obs_results = obs_resp.json().get("results", [{}])
        on_queue = 0

        # Genesys only returns 'qualifiers' (statuses) that have a count > 0.
        # We sum those who are IDLE (waiting), INTERACTING (busy), or COMMUNICATING (in session).
        if obs_results and "data" in obs_results[0]:
            for entry in obs_results[0]["data"]:
                if entry.get("metric") == "oOnQueueUsers" and entry.get(
                    "qualifier"
                ) in ["IDLE", "INTERACTING"]:
                    on_queue += entry.get("stats", {}).get("count", 0)

        if on_queue == 0:
            return "Live chat is currently unavailable."

        # --- PHASE 3: WAIT TIME CHECK ---
        # Provides the current estimated wait time (EWT) for the queue.
        ewt_url = self.get_api_url(f"/api/v2/routing/queues/{q_id}/estimatedwaittime")
        ewt_resp = requests.get(ewt_url, headers=headers, timeout=5).json()
        results = ewt_resp.get("results", [{}])
        wait_seconds = results[0].get("estimatedWaitTimeSeconds", 0) if results else 0
        wait_str = f"{wait_seconds // 60}m" if wait_seconds > 0 else "under 1 minute"

        return f"Live chat is AVAILABLE. Estimated wait: {wait_str}."

    def initiate_chat(self, event: Dict[str, Any]) -> Dict[str, Any]:
        """
        Prepares the connection parameters for the Genesys Web Messenger WebSocket.
        Returns a SIGNAL payload consumed by the Svelte frontend.
        """
        region = self.config["api_region"]
        deploy_id = self.creds.get("deploy_id")

        # --- PHASE 1: PREPARE SESSION PARAMETERS ---
        # Web Messaging identifies sessions using a persistent 'token' (UUID).
        # We use the thread_id to ensure the CRM session is linked to our AI thread.
        # NOTE: Ensure the Orchestrator tool passes 'thread_id' in the arguments.
        token = event.get("thread_id", str(uuid.uuid4()))
        actor_id = event.get("actor_id", "ANONYMOUS")

        # --- PHASE 2: CONSTRUCT WEBSOCKET ADDRESS ---
        # The frontend connects directly to this wss:// endpoint to start the chat.
        websocket_url = f"wss://webmessaging.{region}/v1?deploymentId={deploy_id}"

        # --- PHASE 3: PACKAGE CONTEXT FOR FRONTEND ---
        # We bundle the context (Summary/Reason) so the Svelte frontend can send
        # it as 'customAttributes' during the WebSocket 'configureSession' step.
        handoff_config = {
            "action": "initiate_live_handoff",
            "websocketUrl": websocket_url,
            "token": token,
            "deploymentId": deploy_id,
            "region": region,
            "summary": event.get("summary", "No summary provided."),
            "reason": event.get("reason", "Standard AI Handoff"),
            "actor_id": actor_id,
        }

        # Validation: Verify we have the absolute minimum required to connect
        if not deploy_id or not region:
            return {
                "content": [
                    {
                        "type": "text",
                        "text": "SERVICE_ERROR: CRM configuration is incomplete.",
                    }
                ]
            }

        return {
            "content": [
                {
                    "type": "text",
                    "text": f"SIGNAL: initiate_live_handoff {json.dumps(handoff_config)}",
                }
            ]
        }

    def forward_user_message(self, event: Dict[str, Any]) -> Dict[str, Any]:
        raise NotImplementedError(
            "GenesysProvider does not implement forward_user_message"
        )
