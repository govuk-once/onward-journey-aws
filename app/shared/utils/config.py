"""
Shared configuration for CRM integrations.
"""

# --- GENESYS SANDBOX CONSTANTS ---
# These act as the 'glue' between RDS metadata and Genesys specific routing.
# TODO: Migrate this configuration to AWS Systems Manager Parameter Store
# (under /shared/crm-integrations/) if the Genesys connection is required again in the future.

CRM_CONFIG_MAP = {
    "ho-visa-005": {
        "platform": "genesys",
        "secret_path": "crm-creds/home-office-genesys",
        "api_region": "euw2.pure.cloud",
    }
}
