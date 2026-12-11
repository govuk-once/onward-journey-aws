# Onward Journey: Infrastructure Overview

This directory contains the terraform code to deploy an instance of the onwards journey application and supporting services.

## The "Shared Foundation, Isolated Stack" Model

We utilise a model where foundational, account-level infrastructure is **shared** across the account, while application resources are **isolated** per developer environment.

- **How:** A single, persistent **Shared Foundation** (`infrastructure/shared`) is provisioned once in the `default` workspace—covering the Shared VPC, centralised Slack alerting, and account-level CloudWatch log retention. Individual developer resources (`infrastructure/services`: Orchestrators, Databases, etc.) are then deployed into this foundation using dedicated Terraform workspaces.
- **Why:** This approach avoids hitting AWS VPC limits, prevents workspaces from colliding on account-level singletons, and reduces deployment times by reusing heavy networking infrastructure. It ensures a consistent baseline across the team while maintaining security and data isolation for each developer.

---

## Architecture & Deployment

### 1. The Shared VPC & Subnets

To simplify connectivity and manage quotas, the networking layer is **shared and persistent**.

- **Shared Resources:** `main-vpc`, `app-pvt-2a/b` (Private), and `dmz-pub-2a` (Public).
- **VPC Endpoints:** We provision interface and gateway endpoints for **Bedrock**, **Secrets Manager**, and **S3**. This allows the isolated stack to communicate with AWS services securely without leaving the private network.
- **⚠️ Deployment Instructions:**
Because the network belongs to everyone, you must use the dedicated VPC configuration to prevent your local workspace from overwriting the shared state. When initialising the VPC layer, you must combine your environment config with the vpc config:
`terraform init -backend-config=../environments/<your-env>.config -backend-config=shared.config`
- **Protection:** These resources use the `prevent_destroy = true` lifecycle guardrail to prevent accidental network disruption.
- **⚠️ Tear Down Warning:** If you must destroy the VPC, you must first manually comment out the `prevent_destroy` lines in `infrastructure/shared/shared.tf`. **Do not do this unless you are certain no other developer is using the network.**

### 2. Environment Isolation

We use the `var.environment` variable (set in your `local.auto.tfvars`) to prefix resources. This ensures that your work does not conflict with others.

- **Unique Resources:** IAM Roles, Security Groups, RDS Instances, and Bedrock AgentCore modules.
- **Naming Convention:** `[initials]-[resource-name]` (e.g. `ab-orchestrator-sg`).

### 3. Managed Agent Capabilities (AgentCore)

We leverage Amazon Bedrock’s managed "AgentCore" to handle the complexities of the agentic loop:

- **`agent_chat_context`**: This is the managed memory store. It can persist the history handed over from GOV.UK chat and will maintain the ongoing conversation state during the Onward Journey.
- **`tool_interface`**: A standardised gateway using the Model Context Protocol (MCP) that allows the Orchestrator to securely query tools (like the Department Contacts database). **Note:** Inbound traffic is secured via AWS_IAM (SigV4) authentication.

**⚠️ Naming Note:** Due to inconsistent AWS validation rules, Memory resources use underscores (e.g. `agent_chat_context`) while Gateway resources use hyphens (e.g. `tool-interface`).

**Crucial:** Bedrock appends a 10-character unique hash to Memory IDs (e.g. `-yq9yRQ5h7z`). If you need to manually import a memory resource into your state, you must use the full ID found in the AWS Console.

### 4. Database & Secrets Management

The **Government Department Contacts Store** (RDS PostgreSQL 17.6) is our primary knowledge base. It is enhanced with the `pgvector` extension to support semantic search.

- **The "Empty Secret" Workflow:** To maintain security, we do not store the database password in code or state. Consequently, the initial Terraform deployment for an environment will partially fail as it tries to read a secret version that doesn't exist yet.
- **Accessing the DB:** You must manually set your password in **AWS Secrets Manager** after your first deployment.
- **Secret Name:** Look for `${var.environment}-dept-contacts-db-password` in the AWS Console.
- **Connectivity:** Access is strictly controlled via the `${var.environment}-rds-metadata-sg`. It only accepts inbound traffic from the orchestrator, seeder or KB sync pipeline on port 5432.

### 5. Data Ingestion & Database Initialisation

We use a configuration-driven pipeline to manage the database schema and the ingestion of mock datasets.

- **Mock Data Seeding (`rds_seeder`):** Managed via `infrastructure/services/seed_config.yaml`. This is used to wipe and repopulate mock CSV datasets (like department contacts) for PoC testing.
  - **CSV to RDS:** To seed data, add a CSV into `mock_data/` and reference it in the `source_file` field of your table entry in the YAML. CSV headers are strictly validated against the configured `columns` and `embedding_source_cols` before any database changes occur.
  - **Reset Logic:** The seeder is **destructive**. It uses `DROP TABLE ... CASCADE` to ensure the table state exactly matches the CSV file.
- **Database Initialisation (`rds_init`):** Managed via `infrastructure/services/kb_config.yaml`. This ensures that the database environment is correctly provisioned:
  - **Extensions:** Installs `pgvector`.
  - **Users:** Idempotently creates the `rds_readonly_dept_contacts` SQL user used by the Search Tool.
  - **Security:** Enables AWS IAM token authentication for the `rds_readonly_dept_contacts` user.
  - **Tables:** Ensures tables used for KB syncs exist without risking data loss. It uses `CREATE TABLE IF NOT EXISTS`.
- **Flexible Primary Keys:** By default, tables are created with a `SERIAL PRIMARY KEY` called `id`. However, you can define your own natural primary key (e.g., `kb_identifier`) in the column list to ensure idempotency and prevent duplicates.
- **Automatic Vectorisation:** Vectorisation is driven by `embedding_source_cols`. When non-empty `embedding_source_cols` are configured (and reference valid declared columns and CSV headers), `rds_seeder` automatically adds an `embedding VECTOR(1024)` column and calls Amazon Bedrock Titan v2 to generate embeddings from those source columns. Tables with omitted, empty, or null/none `embedding_source_cols` remain plain text without calling Bedrock.
- **Automatic Triggers:** Terraform monitors YAML configs, Lambda code, and mock CSV files. Any change will automatically trigger the appropriate Lambda (`rds_seeder` for mock data, `rds_init` for RDS infra and user sync).

### 6. Managing the Read-Only User

The `rds_tool` Lambda is strictly restricted to read-only access using a dedicated SQL user called `rds_readonly_dept_contacts`.

This uses AWS IAM Database Authentication. The Lambda does not use a static password or access Secrets Manager for database connectivity. Instead, it generates a short-lived AWS IAM token at runtime to authenticate. Local permissions within PostgreSQL are restricted to SELECT operations only, ensuring a zero-leak state configuration.

### 7. Knowledge Base ETL Sync Pipeline (Step Functions)

In addition to the static seeder, we have a dynamic **Knowledge Base Sync Pipeline** designed to fetch and vectorise articles from remote CRM platforms (e.g., Genesys Cloud) on a schedule.

- **Orchestration:** Managed via an AWS Step Function (`kb-sync-machine`).
- **Workflow Steps:**
  1.  **CheckKBMeta:** Polls the remote CRM to get the `dateModified` of the target Knowledge Base.
  2.  **CheckSyncMeta:** Compares the remote timestamp with the `last_modified` date stored in the local `sync_kb_metadata` table.
  3.  **Choice (IsSyncRequired):** If the dates match, the execution ends. If they differ, the sync proceeds.
  4.  **FetchArticles:** Downloads all articles from the remote CRM.
  5.  **ProcessAndEmbedArticles (Map State):** Iterates through each article in parallel, calling Bedrock Titan v2 to generate embeddings and upserting the results into the `knowledge_base_articles` table.
- **Scheduling:** EventBridge rules are dynamically created based on the `active_pipelines` configuration in the Terraform locals.
- **Observability:** Logs for each step are available in CloudWatch under `/aws/lambda/[initials]-kb-sync-*` and the Step Function execution history.

### 8. Frontend Tester Branches & Credentials

The Amplify frontend automatically scales the number of isolated branches based on your environment. Each branch has a distinct URL and login credentials.
`ux` workspace is set to deploy to 10 branches - it can be edited to deploy the number required for testing (if more or less than 10 branches are required).
All others deploy 2 branches so developers can check that the multibranch feature works while implementing changes.
- **Dynamic credential generation:** Basic Auth credentials and WebSocket tokens are generated dynamically via Terraform `random` providers.
- **Finding Credentials:** To retrieve the plain-text usernames and passwords for each branch, view the `${var.environment}/frontend/tester-credentials` secret in AWS Secrets Manager. URLs can be found in the Amplify section of AWS Console.
- **Rotating Credentials:** The Amplify branch resource uses `lifecycle { ignore_changes = [basic_auth_credentials] }` to prevent a perpetual Terraform diff caused by the AWS API not returning credentials. To rotate a password, you must force a replacement of the specific branch (e.g., `terraform apply -replace='aws_amplify_branch.testers["1"]'`).

### 9. Content Guru Storm Webhook Registration & Token Management

`infrastructure/scripts/register_storm_webhook.py` manages the inbound Content Guru Storm Web Chat webhook subscription (`POST`, `GET`, and `DELETE /api/v1/webhooks`) and its URL query-parameter token in AWS Secrets Manager. It resolves the target API Gateway endpoint and AWS Secrets Manager secret names directly from Terraform outputs.

> **Important:** Do not manually edit the inbound webhook URL token in the AWS Secrets Manager console. Always use `--rotate-token-and-replace-webhook` or `--rotate-token-only` so token format, staging, and cleanup remain consistent.

### 10. Account-Level CloudWatch Log Retention (AgentCore)

Bedrock AgentCore automatically provisions its own runtime log groups (`/aws/bedrock-agentcore/runtimes/<runtime-id>-DEFAULT`) with **Never Expire** retention by default. Rather than trying to pre-create or manage AWS-generated log group names inside each developer workspace, we enforce a single account-level CloudWatch Logs `RETENTION_POLICY` (`agentcore-runtime-default-retention`) in `infrastructure/shared/cloudwatch_retention.tf` (`default` workspace). Keeping this in the shared layer covers all existing and future runtime log groups automatically while preventing developer workspaces in `infrastructure/services` from colliding on the account-level singleton.

- **Policy Settings:** `30` days (`RETROACTIVE`) in `eu-west-2` for prefix `/aws/bedrock-agentcore/runtimes/` (other log groups such as `/aws/lambda/*` are unaffected; AWS propagation takes up to 24 hours).
- **Implementation:** Because our pinned `hashicorp/aws` provider (`6.69.1`) predates native `RETENTION_POLICY` support, the policy is managed via two `terraform_data` resources (separating destroy-only lifecycle from in-place config updates) paired with a Terraform `check` block for live drift detection.
- **Prerequisites:** Requires `jq` and an AWS CLI v2 release supporting `--policy-type RETENTION_POLICY`.
- **Expected Plan Warning:** During `terraform plan` on a fresh account (before initial `apply`) or when planning a retention config change, `check.agentcore_runtime_retention_drift_check` will emit a non-blocking warning because the live AWS policy does not yet match HCL. This clears automatically after `terraform apply`.
- **Reconciling Out-of-Band Drift:** If the `check` block warns of drift on an existing account, run:
  ```bash
  cd infrastructure/shared
  terraform apply -replace=terraform_data.agentcore_runtime_retention_config

#### Prerequisites

- AWS credentials configured for the target account (`AWS_PROFILE` or `AWS_REGION`).
- Terraform initialised in `infrastructure/shared` and `infrastructure/services`.
- `uv` installed (dependencies are declared inline via PEP 723 and resolved automatically).

#### Usage

Run all commands from the repository root (`onward-journey-aws`). An explicit action flag is required:

```bash
# Preview resolved configuration and masked webhook URI without modifying Secrets Manager or calling Storm
uv run infrastructure/scripts/register_storm_webhook.py -e <environment> --dry-run

# Register the webhook for the target workspace using the current token (or omit -e to use the active Terraform workspace)
uv run infrastructure/scripts/register_storm_webhook.py -e <environment> --register-webhook

# Inspect the currently registered webhook URL (token redacted)
uv run infrastructure/scripts/register_storm_webhook.py --get-webhook

# Replace an existing webhook subscription using the current token (prompts for 'yes' confirmation)
uv run infrastructure/scripts/register_storm_webhook.py -e <environment> --replace-webhook

# Delete the active webhook subscription without replacing it (prompts for 'yes' confirmation)
uv run infrastructure/scripts/register_storm_webhook.py --delete-webhook

# Rotate the token in Secrets Manager with zero-downtime staging and replace the Storm webhook (prompts for 'yes' confirmation)
uv run infrastructure/scripts/register_storm_webhook.py -e <environment> --rotate-token-and-replace-webhook

# Emergency revocation: immediately replace the token in Secrets Manager without calling Storm (prompts for 'yes' confirmation)
uv run infrastructure/scripts/register_storm_webhook.py -e <environment> --rotate-token-only
```

#### Running Unit Tests

```bash
uv run pytest infrastructure/scripts/tests/test_register_storm_webhook.py
```

---

## Troubleshooting & Maintenance

### If the Seeder or Init Fails

If your tables or data aren't appearing in RDS after an apply, check the following:

1.  **CloudWatch Logs:**
    Look for "Connection Timeout" or Bedrock "Access Denied" errors:
-   Mock Data: `/aws/lambda/[initials]-rds-seeder`
-   RDS Infrastructure: `/aws/lambda/[initials]-rds-init`
2.  **VPC Routing:** Ensure the S3 Gateway Endpoint is associated with the private route table in the VPC layer.
3.  **Secrets Format:** Ensure the DB password in Secrets Manager is saved as a **Plaintext** string, not a JSON key-pair.

### Manual Refresh

To force-rebuild a mock table or re-run the RDS initialisation:

```bash
# Force-rebuild a mock table:
terraform apply -replace='terraform_data.rds_sync_trigger["mock_rag_data_<version>.csv"]'

# Re-run RDS infrastructure and user initialisation
terraform apply -replace='terraform_data.rds_init_trigger'
```

### Manual Knowledge Base Sync

The Knowledge Bases may require manual syncing after applying terraform - to check if this is the case, go to the `rds-tool` lambda in AWS console and run a test command for each `kb_identifier` (currently `ho-visa-005`), for example:

```
{
  "method": "query_knowledge_base",
  "arguments": {
    "query": "how do i track my personal travel document application?",
    "kb_identifier": "ho-visa-005"
  }
}
```
The query should be successful, but check the details - if the result content only displays an empty array or unexpected content, you will need to manually sync. Follow these steps:

1: Ensure tables are provisioned
  If the tables `sync_kb_metadata` or `knowledge_base_articles` are missing, run:
  ```bash
  terraform apply -replace='terraform_data.rds_init_trigger'
  ```

2: Manually run the sync pipeline
  Go to step functions in AWS console and select the `kb-sync-machine` prefixed with your initials. Click start execution and run the following for each `kb_identifier`, i.e.:
  ```
  {
    "kb_identifier": "ho-visa-005",
    "platform": "genesys",
    "sync_type": "scheduled"
  }
  ```

  Now go to `rds-tool` lambda and run a `query_knowledge_base` test for each `kb_identifier` - you should now see the correct information in the result content.

#### Frontend Tester Branches & Credentials
The Amplify frontend automatically scales the number of isolated branches based on your environment. Each branch has a distinct URL and login credentials.
`ux` workspace is set to deploy to 10 branches - it can be edited to deploy the number required for testing (if more or less than 10 branches are required).
All others deploy 2 branches so developers can check that the multibranch feature works while implementing changes.
- **Dynamic credential generation:** Basic Auth credentials and WebSocket tokens are generated dynamically via Terraform `random` providers.
- **Finding Credentials:** To retrieve the plain-text usernames and passwords for each branch, view the `${var.environment}/frontend/tester-credentials` secret in AWS Secrets Manager. URLs can be found in the Amplify section of AWS Console.
- **Rotating Credentials:** The Amplify branch resource uses `lifecycle { ignore_changes = [basic_auth_credentials] }` to prevent a perpetual Terraform diff caused by the AWS API not returning credentials. As a result, standard `terraform apply` runs will not update passwords. To rotate specific branches without destroying them or triggering a frontend rebuild, use `infrastructure/scripts/rotate_tester_passwords.py` from the repository root (the script runs a pre-flight drift check and aborts if there are unrelated pending Terraform changes):

  **Passing targets directly (recommended):**
  ```bash
  uv run python infrastructure/scripts/rotate_tester_passwords.py tester-1 tester-2
  ```

  **Using a local targets file:**
  Copy `infrastructure/scripts/password-rotation-targets.example.json` to `infrastructure/scripts/password-rotation-targets.json` (gitignored), list the target branches (e.g. `["tester-1", "tester-2"]`), and run:
  ```bash
  uv run python infrastructure/scripts/rotate_tester_passwords.py --targets-file infrastructure/scripts/password-rotation-targets.json
  ```

  **Recovering from a failed sync (without re-rotating passwords):**
  ```bash
  uv run python infrastructure/scripts/rotate_tester_passwords.py --sync-only tester-1 tester-2
  ```

- **Testing the Rotation Script:** Unit tests live in `infrastructure/scripts/tests/` and run locally from the repository root without AWS credentials or Terraform state:
  ```bash
  uv run pytest infrastructure/scripts/tests
  ```
---

#### Manual Build/Rebuild (Lambda Packaging)
If a Lambda build is unsuccessful or staging folders are corrupted, use the `taint` command.

```bash
# Force a rebuild of the RDS tools package
terraform taint null_resource.install_rds_tool_deps
```

Or to rebuild everything at once, you can run:

```bash
# Force a rebuild of all tool packages
terraform apply \
  -replace="null_resource.install_seeder_deps" \
  -replace="null_resource.install_rds_tool_deps" \
  -replace="null_resource.install_crm_tool_deps"
```

---

## Terraform Destroy

A guide to destroying infrastructure in a workspace is available [here](https://gdsgovukagents.atlassian.net/wiki/spaces/GAOJ/pages/153190436/Terraform+destroy+guide).
