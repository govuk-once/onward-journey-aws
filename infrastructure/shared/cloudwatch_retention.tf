# TODO: Replace this workaround with native `aws_cloudwatch_log_account_policy` once
# `hashicorp/aws` is upgraded to a version supporting `policy_type = "RETENTION_POLICY"`
# (and `LogGroupNamePrefix` in `selection_criteria`).
#
# Zero-downtime migration steps:
# 1. Delete both `terraform_data` blocks and the `check` block, and replace them with
#    `removed` blocks so Terraform drops them from state WITHOUT running the destroy provisioner:
#      removed {
#        from = terraform_data.agentcore_runtime_retention_lifecycle
#        lifecycle { destroy = false }
#      }
#      removed {
#        from = terraform_data.agentcore_runtime_retention_config
#        lifecycle { destroy = false }
#      }
# 2. Define `resource "aws_cloudwatch_log_account_policy" "agentcore_runtime_retention"`
#    and import the existing AWS policy (`<policy_name>:<policy_type>`):
#      import {
#        to = aws_cloudwatch_log_account_policy.agentcore_runtime_retention
#        id = "agentcore-runtime-default-retention:RETENTION_POLICY"
#      }
# 3. After `terraform apply` succeeds (with zero policy recreation), delete the temporary
#    `removed`/`import` blocks and remove `hashicorp/external` if unused elsewhere.


locals {
  agentcore_retention = {
    region             = "eu-west-2"
    policy_name        = "agentcore-runtime-default-retention"
    retention_in_days  = 30 # Valid: 30..3653 enum values or "NEVER_EXPIRE"
    enforcement_mode   = "RETROACTIVE"
    selection_criteria = "LogGroupNamePrefix=\"/aws/bedrock-agentcore/runtimes/\""
  }

  agentcore_retention_doc = jsonencode({
    retentionInDays = local.agentcore_retention.retention_in_days
    enforcementMode = local.agentcore_retention.enforcement_mode
  })
}

# 1. Drift Detection: Post-apply & plan-time check against live AWS state
# Compares live selectionCriteria, retentionInDays, and enforcementMode against desired values.
# Returns {"in_sync": "true"} ONLY when the policy exists in AWS and matches managed HCL attributes.
check "agentcore_runtime_retention_drift_check" {
  data "external" "agentcore_runtime_retention_drift" {
    program = [
      "/usr/bin/env", "bash", "-c", <<-EOT
        set -euo pipefail
        export AWS_PAGER=""

        for cmd in aws jq; do
          if ! command -v "$cmd" >/dev/null 2>&1; then
            echo "ERROR: Required command '$cmd' not found in PATH." >&2
            exit 1
          fi
        done

        REGION="$1"
        NAME="$2"
        WANT_DOC="$3"
        WANT_CRITERIA="$4"

        if ! OUT=$(aws logs describe-account-policies \
          --region "$REGION" \
          --policy-type RETENTION_POLICY \
          --policy-name "$NAME" \
          --output json \
          --no-cli-pager 2>&1); then
          if printf '%s' "$OUT" | grep -Eq "Invalid choice.*RETENTION_POLICY|unknown options"; then
            echo "ERROR: AWS CLI ($(aws --version 2>&1)) is too old for RETENTION_POLICY. Upgrade AWS CLI v2." >&2
            exit 1
          elif printf '%s' "$OUT" | grep -q "ResourceNotFoundException"; then
            printf '{"in_sync":"false"}\n'
            exit 0
          fi
          echo "ERROR: describe-account-policies failed: $OUT" >&2
          exit 1
        fi

        # Normalize AWS's 'LogGroupNamePrefix = "..."' spacing and compare owned JSON fields
        jq -cn \
          --arg want_criteria "$WANT_CRITERIA" \
          --argjson want_doc "$WANT_DOC" \
          --argjson resp "$OUT" '
            def norm: gsub("\\s*=\\s*"; "=") | gsub("^\\s+|\\s+$"; "");
            ($resp.accountPolicies // []) as $policies |
            if ($policies | length) == 0 then
              { in_sync: "false" }
            else
              $policies[0] as $p |
              (($p.policyDocument // "{}") | fromjson) as $live_doc |
              (
                ((($p.selectionCriteria // "") | norm) == ($want_criteria | norm)) and
                ($live_doc.retentionInDays == $want_doc.retentionInDays) and
                (($live_doc.enforcementMode // "ALL_LOG_GROUPS") == ($want_doc.enforcementMode // "ALL_LOG_GROUPS"))
              ) as $ok |
              { in_sync: ($ok | tostring) }
            end
          '
      EOT
      , "--",
      local.agentcore_retention.region,
      local.agentcore_retention.policy_name,
      local.agentcore_retention_doc,
      local.agentcore_retention.selection_criteria,
    ]
  }

  assert {
    condition = data.external.agentcore_runtime_retention_drift.result.in_sync == "true"
    error_message = join(" ", [
      "CloudWatch account retention policy '${local.agentcore_retention.policy_name}' in ${local.agentcore_retention.region} is missing or has drifted.",
      "(Expected during 'terraform plan' before initial creation or when planning config changes.)",
      "To reconcile out-of-band drift, run: terraform apply -replace=terraform_data.agentcore_runtime_retention_config"
    ])
  }
}

# 2. Identity & Teardown Lifecycle ONLY
# Only replaced if region or policy_name changes, or on `terraform destroy`.
# Never runs during in-place updates to retention_in_days, enforcement_mode, or selection_criteria.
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
    when        = destroy
    interpreter = ["/usr/bin/env", "bash", "-c"]

    environment = {
      AWS_PAGER   = ""
      REGION      = self.input.region
      POLICY_NAME = self.input.policy_name
    }

    command = <<-EOT
      set -euo pipefail
      if ! ERR=$(aws logs delete-account-policy \
        --region "$REGION" \
        --policy-name "$POLICY_NAME" \
        --policy-type RETENTION_POLICY \
        --no-cli-pager 2>&1); then
        if printf '%s' "$ERR" | grep -q "ResourceNotFoundException"; then
          exit 0
        fi
        echo "ERROR: Failed to delete account retention policy '$POLICY_NAME': $ERR" >&2
        exit 1
      fi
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
    local.agentcore_retention_doc,
    local.agentcore_retention.selection_criteria,
  ]

  provisioner "local-exec" {
    interpreter = ["/usr/bin/env", "bash", "-c"]

    environment = {
      AWS_PAGER          = ""
      REGION             = local.agentcore_retention.region
      POLICY_NAME        = local.agentcore_retention.policy_name
      POLICY_DOC         = local.agentcore_retention_doc
      SELECTION_CRITERIA = local.agentcore_retention.selection_criteria
    }

    command = <<-EOT
      set -euo pipefail
      ARGS=(
        --region "$REGION"
        --policy-name "$POLICY_NAME"
        --policy-type RETENTION_POLICY
        --scope ALL
        --policy-document "$POLICY_DOC"
        --no-cli-pager
      )
      if [ -n "$SELECTION_CRITERIA" ]; then
        ARGS+=(--selection-criteria "$SELECTION_CRITERIA")
      fi

      aws logs put-account-policy "$${ARGS[@]}"
    EOT
  }
}
