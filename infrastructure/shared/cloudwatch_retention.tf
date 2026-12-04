locals {
  agentcore_retention = {
    region             = "eu-west-2"
    policy_name        = "agentcore-runtime-default-retention"
    retention_in_days  = 30 # AWS minimum for account-level RETENTION_POLICY is 30
    enforcement_mode   = "RETROACTIVE"
    selection_criteria = "LogGroupNamePrefix=\"/aws/bedrock-agentcore/runtimes/\""
  }
}

# Drift Detection: Query live AWS state after apply/plan via a check-scoped data source
# Compares live selectionCriteria, retentionInDays, and enforcementMode against desired values.
# Returns {"in_sync": "true"} ONLY when the policy exists in AWS and matches HCL exactly.
check "agentcore_runtime_retention_drift_check" {
  data "external" "agentcore_runtime_retention_drift" {
    program = [
      "bash", "-c", <<-EOT
        set -euo pipefail
        if ! aws logs put-account-policy help 2>&1 | grep -q "RETENTION_POLICY"; then
          echo "ERROR: AWS CLI ($(aws --version 2>&1)) is too old for RETENTION_POLICY. Upgrade AWS CLI v2." >&2
          exit 1
        fi

        REGION="$1"
        NAME="$2"
        WANT_DAYS="$3"
        WANT_MODE="$4"
        WANT_CRITERIA="$5"

        # Query live policy; if CLI fails or policy doesn't exist, treat as out-of-sync
        RAW=$(aws logs describe-account-policies \
          --region "$REGION" \
          --policy-type RETENTION_POLICY \
          --policy-name "$NAME" \
          --query 'accountPolicies[0].[selectionCriteria, policyDocument]' \
          --output text 2>/dev/null || echo "MISSING")

        if [ -z "$RAW" ] || [ "$RAW" = "None" ] || [ "$RAW" = "MISSING" ]; then
          printf '{"in_sync":"false"}\n'
          exit 0
        fi

        LIVE_CRITERIA=$(printf '%s' "$RAW" | cut -f1)
        LIVE_DOC=$(printf '%s' "$RAW" | cut -f2-)

        # Normalize whitespace in policyDocument so JSON formatting differences don't cause false drift
        COMPACT_DOC=$(printf '%s' "$LIVE_DOC" | tr -d '[:space:]')
        EXPECTED_DOC_A="{\"retentionInDays\":$${WANT_DAYS},\"enforcementMode\":\"$${WANT_MODE}\"}"
        EXPECTED_DOC_B="{\"enforcementMode\":\"$${WANT_MODE}\",\"retentionInDays\":$${WANT_DAYS}}"

        if [ "$LIVE_CRITERIA" = "$WANT_CRITERIA" ] && { [ "$COMPACT_DOC" = "$EXPECTED_DOC_A" ] || [ "$COMPACT_DOC" = "$EXPECTED_DOC_B" ]; }; then
          printf '{"in_sync":"true"}\n'
        else
          printf '{"in_sync":"false"}\n'
        fi
      EOT
      , "--",
      local.agentcore_retention.region,
      local.agentcore_retention.policy_name,
      tostring(local.agentcore_retention.retention_in_days),
      local.agentcore_retention.enforcement_mode,
      local.agentcore_retention.selection_criteria,
    ]
  }

  assert {
    condition     = data.external.agentcore_runtime_retention_drift.result.in_sync == "true"
    error_message = "CloudWatch account retention policy '${local.agentcore_retention.policy_name}' in ${local.agentcore_retention.region} is missing or has drifted from Terraform configuration."
  }
}

# 2. Identity & Teardown Lifecycle ONLY
# Only replaced if `region` or `policy_name` changes, or on `terraform destroy`.
# Never runs during in-place updates to `retention_in_days` or `selection_criteria`.
resource "terraform_data" "agentcore_runtime_retention_lifecycle" {
  input = {
    region      = local.agentcore_retention.region
    policy_name = local.agentcore_retention.policy_name
  }

  triggers_replace = [
    local.agentcore_retention.region,
    local.agentcore_retention.policy_name,
  ]

  provisioner "local-exec" {
    when    = destroy
    command = <<-EOT
      aws logs delete-account-policy \
        --region "${self.input.region}" \
        --policy-name "${self.input.policy_name}" \
        --policy-type RETENTION_POLICY 2>/dev/null || true
    EOT
  }
}

# 3. Create & In-Place Update
# Runs `put-account-policy` on initial creation and any config change.
# Has NO destroy provisioner, so replacements cleanly overwrite the policy in place.
resource "terraform_data" "agentcore_runtime_retention_config" {
  depends_on = [terraform_data.agentcore_runtime_retention_lifecycle]

  triggers_replace = [
    terraform_data.agentcore_runtime_retention_lifecycle.id,
    local.agentcore_retention.retention_in_days,
    local.agentcore_retention.enforcement_mode,
    local.agentcore_retention.selection_criteria,
  ]

  provisioner "local-exec" {
    command = <<-EOT
      aws logs put-account-policy \
        --region "${local.agentcore_retention.region}" \
        --policy-name "${local.agentcore_retention.policy_name}" \
        --policy-type RETENTION_POLICY \
        --scope ALL \
        --selection-criteria '${local.agentcore_retention.selection_criteria}' \
        --policy-document '{"retentionInDays": ${local.agentcore_retention.retention_in_days}, "enforcementMode": "${local.agentcore_retention.enforcement_mode}"}'
    EOT
  }
}
