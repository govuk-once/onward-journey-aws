# Onward Journey (AWS Hosted)

## Summary
A prototype hosted on AWS for connecting users to further support after a chat session cannot produce a satisfactory answer.

This project uses a **Layered Infrastructure** model:
- **The Shared Foundation (`infrastructure/shared`):** Persistent, shared networking (VPC, Subnets, S3 Gateway, routing) and centralised alerting managed in the **`default`** Terraform workspace.
- **The Workspaces (`infrastructure/services`):** Isolated developer environments (Lambdas, RDS, Bedrock, Step Function ETL) managed via **dedicated developer workspaces**.

For detailed information on the infrastructure architecture, environment isolation, and database management, please refer to the [Infrastructure README](infrastructure/README.md).

## Getting started

### Pre-requisites
This project uses [mise-en-place](https://mise.jdx.dev/getting-started.html) to manage runtime versions.
1. Install `mise`.
2. Run `mise activate` from the root of this repo or [set up your shell to automatically activate mise on startup](https://mise.jdx.dev/getting-started.html#activate-mise).
3. Run `mise install`.
4. Install tools from the [laptop-configuration repo](https://github.com/govuk-once/laptop-configuration).
5. Ensure the GDS CLI is installed and configured; verify by running `gds aws once-onwardjourney-development-readonly -- echo "test"`.
6. Install pre-commit hooks: `pre-commit install`. This will run the hooks listed in `.pre-commit-config.yaml` before each commit.
7. Install Python dependencies from the repository root: `uv sync --all-extras`.

If you have issues with `mise`, ensure the activation hook is added to your shell config, i.e.:

`echo 'eval "$(mise activate zsh)"' >> ~/.zshrc`

or

`echo 'eval "$(mise activate bash)"' >> ~/.bashrc`

Then restart terminal and check everything has linked up correctly:

```
# Check if the terminal can find an expected tool
which uv

# Check the active version according to mise
mise current uv
```

## 1. Initial Configuration

Before deploying, you must create your environment configuration files.

**Note: Do not manually type the backend paths (bucket/key) into the CLI prompts.** Always use the configuration file to ensure environment isolation.

### Create your Backend Config
Copy the example config to create your target environment configuration. *Replace `environment_name` with something appropriate, e.g. your initials or 'dev':*
`cp infrastructure/environments/.example.config infrastructure/environments/<environment_name>.config`

Update `<environment_name>.config` with your AWS Account ID:
```hcl
region               = "eu-west-2"
bucket               = "govuk-once-onwardjourney-development-<AWS account ID>-tfstate"
use_lockfile         = true
encrypt              = true
```
*Note: You do not need to set `key` or `workspace_key_prefix` here. We use a layered architecture where specific component files (`shared.config`, `services.config`) automatically handle the state file paths for you to prevent accidental overwrites.*

### Create your Local Variables
You must set your environment name, account ID, and a placeholder for the SNS topic used for error alerting.

update `infrastructure/services/local.auto.tfvars` with the following:
```hcl
environment    = "<your initials>"
aws_account_id = "<AWS account ID>"
```


## 2. Deploying Infrastructure

We use the GDS CLI to assume roles on our development machines. To see a list of relevant roles, run `gds aws | grep onwardjourney`. You can use these roles by running e.g. `gds aws <role-name> -- terraform plan`, or start a new authenticated shell session with `gds aws <role-name> -- $SHELL`.

### Phase 1: The Shared Foundation
**Note:** You only need to run this phase if you are deploying to a **new AWS account** or have **changed the shared network, alerting, or AgentCore Runtime Cloudwatch log retention infrastructure**.

**CRITICAL:** This layer MUST be deployed using the **`default`** Terraform workspace.

```bash
cd infrastructure/shared

# 1. Initialise - combining your environment config with the specific shared config
terraform init -backend-config="../environments/<environment_name>.config" -backend-config="shared.config" -reconfigure

# 2. Workspace Check - Ensure you are in 'default'. An asterisk will be displayed next to the selected workspace.
terraform workspace list

# 3. Plan - To view what changes your terraform code will make to the 'default' shared infrastructure
terraform plan

# 4. Deploy to the 'default' workspace
terraform apply
```

**5. Set Slack Webhook in AWS Console (Fresh Deployments Only)**
After the first apply, populate the webhook secret created by the shared stack:
- Navigate to **AWS Console** -> **Secrets Manager**.
- Locate the Slack webhook secret (e.g. `shared-slack-alerts-webhook-url`).
- Set the secret value as a JSON object:
  ```json
  {
    "webhook_url": "https://hooks.slack.com/services/YOUR/SLACK/WEBHOOK"
  }
  ```

**6. Configure Shared CRM Parameters & Secrets**
Shared CRM queue routing and credentials are managed at the account level so new queues can be onboarded without per-workspace Terraform changes:

- **CRM Credentials (Secrets Manager):**
  - Navigate to **AWS Console** -> **Secrets Manager**.
  - Store shared department credentials under the `shared/crm-creds/*` prefix (e.g. `shared/crm-creds/<department>-<platform>`) as **key/value pairs** (for example: `account_id`, `api_key`, `api_secret`, `base_url`).
- **Queue Routing Config (Systems Manager Parameter Store):**
  - If onboarding a brand-new queue (`<live_chat_identifier>`) that does not yet have a parameter in Parameter Store, add its parameter definition to `infrastructure/shared/parameters.tf` and apply Terraform first.
  - Navigate to **AWS Console** -> **Systems Manager** -> **Parameter Store**.
  - Locate the parameter under `/shared/crm-integrations/<live_chat_identifier>`, select **Edit**, and paste the routing JSON into the **Value** field. Repeat for each queue.**Value** field. Repeat for each queue.
  - Example format (e.g. `/shared/crm-integrations/<department>-<service>-001`):
    ```json
    {
      "platform": "<crm_platform>",
      "queue_name": "<target_queue_name>",
      "secret_id": "shared/crm-creds/<department>-<platform>"
    }
    ```
  - *Note:* `secret_id` must match the secret name in Secrets Manager. The `crm_tool` Lambda resolves this dynamically at runtime.

#### Error Alerting in Slack
Error alerting is managed centrally within this layer:
- CloudWatch metric alarms (for Lambdas, NAT Gateways, and SQS queues) publish directly to an account-wide SNS topic (`slack_alerts`).
- A dedicated Slack Notifier Lambda (`app/lambdas/slack_notifier/handler.py`) consumes these notifications, dynamically resolves affected resources, extracts up to three recent error logs (strictly excluding warnings), and builds direct AWS Console deep links.
- Messages are dispatched to Slack via the incoming webhook URL stored securely in AWS Secrets Manager, with support for push notification previews and grouped alert diagnostics.

#### CloudWatch Log Retention (AgentCore Runtimes)
Enforces **30-day retention** across AWS-managed Bedrock AgentCore runtime log groups (`/aws/bedrock-agentcore/runtimes/*`), which default to Never Expire.
- **Note:** Requires `jq` and an AWS CLI v2 release supporting `RETENTION_POLICY`. A `Check block assertion failed` warning during the initial `terraform plan` on a fresh account is expected and clears after `terraform apply`.
- See [Account-Level CloudWatch Log Retention](infrastructure/README.md#10-account-level-cloudwatch-log-retention-agentcore) for implementation details and drift reconciliation.

### Phase 2: Your Developer Workspace (Services)
Most daily development happens here. This layer uses **individual developer workspaces** for isolation. Follow these steps for a complete deployment of the services infrastructure:

**1. Initialise and Select Workspace**
```bash
cd infrastructure/services

# Initialise - combining your environment config with the specific services config
terraform init -backend-config="../environments/<environment_name>.config" -backend-config="services.config" -reconfigure

# Select or Create your unique workspace. For development, replace <workspace_name> with your initials
terraform workspace select <workspace_name> || terraform workspace new <workspace_name>
```

**2. Validate**
- Run `terraform validate` to ensure your specific environment names meet Bedrock's regex requirements.

**3. First Deployment (Expected Failure)**
```bash
# View what changes your services terraform code will make
terraform plan

# Execute the first apply
terraform apply
```
> [!IMPORTANT]
> This first `services` apply will partially fail. It will create the Secret containers but will fail at the RDS creation step with a 'couldn't find resource' error. This is expected "Secure-by-Default" behaviour.

**4. Set Passwords in AWS Console**
- **Database Password:** Navigate to **AWS Console** -> **Secrets Manager**. Locate `${var.environment}-dept-contacts-db-password` and set the **plaintext** value. (Ensure no trailing newlines or spaces are included).
- **CRM Secrets:** Navigate to **Secrets Manager** and set the key values for `${var.environment}/crm-creds/*`.
- **Frontend Tester Credentials:** Located at `${var.environment}/frontend/tester-credentials` in **Secrets Manager**. Passwords for the Amplify branches are dynamically generated by Terraform. View this secret to retrieve a clean JSON dictionary of the Usernames and Passwords for all active test branches.
- **WebSocket Auth Tokens:** Located at `${var.environment}/websocket/auth-tokens`. Terraform automatically populates this JSON mapping of generated WebSocket tokens to backend `actor_ids`. While Amplify branches have these injected automatically during deployment, you can manually retrieve a token key from this dictionary to use in your local frontend `.env` or for local Postman connection queries.

**5. Final Deployment**
Run the apply again to provision the RDS instance and trigger the Seeder.
```bash
terraform apply
```

**6. Integration Testing**
Once the stack is green, follow the [Backend Integration Testing Guide](tests/README.md) to verify the deployment via the CLI.


## Testing

Python dependencies and test configuration live at the repository root (`pyproject.toml` and `uv.lock`).

### Unit Tests

Locations:
`app/tests/unit`
`infrastructure/scripts/tests`

Run all backend and infrastructure unit tests offline from the repository root:
```bash
uv run pytest
```

### Backend Integration & DeepEval Tests
Location: `app/tests/integration`

For these AWS-dependent integration and LLM judge tests (DeepEval), see the [App Testing Guide](app/README.md#testing).

### Post-Deployment Integration Tests
To verify a deployed stack via the CLI, see the [Backend Integration Testing Guide](tests/README.md).


## Troubleshooting

If you encounter issues with data seeding, Lambda builds, or VPC routing, please refer to the **[Troubleshooting & Maintenance](infrastructure/README.md#troubleshooting--maintenance)** section in the Infrastructure README for detailed recovery steps.
