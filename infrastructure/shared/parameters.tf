locals {
  crm_integration_parameter_prefix = "/shared/crm-integrations"

  crm_integration_parameter_containers = {
    "dvla-driver-001"  = "Content Guru Storm routing config for DVLA Driver Services (sandbox)"
    "dvla-vehicle-002" = "Content Guru Storm routing config for DVLA Vehicle Services (sandbox)"
  }
}

resource "aws_ssm_parameter" "crm_integration_parameter" {
  for_each = local.crm_integration_parameter_containers

  name        = "${local.crm_integration_parameter_prefix}/${each.key}"
  description = each.value
  type        = "SecureString"
  tier        = "Standard"
  value       = "REPLACE_IN_CONSOLE"

  lifecycle {
    ignore_changes = [value]
  }

  tags = {
    Component = "crm-integration"
  }
}
