/**
 * PURPOSE: Network Security and Traffic Control.
 * This file defines the firewall rules for the Orchestration Layer and its
 * private connectivity to AWS services. All rules should follow the principle of
 * least privilege, restricting traffic to specific security group IDs.
 */

# ============= DATA LOOKUPS =======================================================
# Fetch the shared endpoints security group (execute-api, logs, sts) created in vpc.tf
data "aws_security_group" "shared_endpoints" {
  vpc_id = local.vpc_id
  name   = "shared-endpoints-sg"
}

# Fetch the official AWS-managed S3 prefix list (Gateway Endpoint)
data "aws_prefix_list" "s3" {
  name = "com.amazonaws.${var.aws_region}.s3"
}

# Fetch the official AWS-managed DynamoDB prefix list (Gateway Endpoint)
data "aws_prefix_list" "dynamodb" {
  name = "com.amazonaws.${var.aws_region}.dynamodb"
}

# ============= SECURITY GROUPS ===================================================
# ORCHESTRATOR SECURITY GROUP
# Controls traffic for the Orchestration layer.
resource "aws_security_group" "orchestrator" {
  name        = "${var.environment}-orchestrator-sg"
  description = "Security group for the Orchestration Layer for environment: ${var.environment}"
  vpc_id      = local.vpc_id

  tags = {
    Name      = "${var.environment}-orchestrator-sg"
    Component = "orchestrator"
  }
}

# VPC ENDPOINTS SECURITY GROUP
# Provides a secure ingress point for the Orchestrator and RDS Seeder to reach all AWS Services.
resource "aws_security_group" "vpc_endpoints" {
  name        = "${var.environment}-vpc-endpoints-sg"
  description = "Private interface for the Orchestrator to reach Bedrock and Secrets Manager"
  vpc_id      = local.vpc_id

  tags = {
    Name      = "${var.environment}-vpc-endpoints-sg"
    Component = "vpc-endpoints"
  }
}

# SECRETS MANAGER SECURITY GROUP
# Provides a secure ingress point for authorised Lambdas to access the Secrets Manager VPC endpoint
resource "aws_security_group" "secrets_manager" {
  name        = "${var.environment}-secrets-manager-sg-v2"
  description = "Private interface for authorised services to reach Secrets Manager"
  vpc_id      = local.vpc_id

  lifecycle {
    create_before_destroy = true
  }

  tags = {
    Name      = "${var.environment}-secrets-manager-sg"
    Component = "vpc-endpoints"
  }
}

# BEDROCK SECURITY GROUP
# Provides a secure ingress point for RDS Tool to access the Bedrock VPC endpoint only
resource "aws_security_group" "bedrock" {
  name        = "${var.environment}-bedrock-sg"
  description = "Private interface for the RDS Tool to reach Bedrock"
  vpc_id      = local.vpc_id

  tags = {
    Name      = "${var.environment}-bedrock-sg"
    Component = "vpc-endpoints"
  }
}

# RDS METADATA STORE SECURITY GROUP
# Firewall for the RDS instance hosting department contact metadata.
resource "aws_security_group" "rds_metadata" {
  name        = "${var.environment}-rds-metadata-sg-v2"
  description = "Allows authorized data services to query the Department Contacts database"
  vpc_id      = local.vpc_id

  tags = {
    Name      = "${var.environment}-rds-metadata-sg-v2"
    Component = "dept-contacts-db"
  }
}

# RDS SEEDER SECURITY GROUP
# Group for the RDS Seeder Lambda (MCP Server).
resource "aws_security_group" "rds_seeder_sg" {
  name        = "${var.environment}-rds-seeder-sg"
  description = "Allows Data Services to reach RDS and AWS Services"
  vpc_id      = local.vpc_id

  tags = {
    Name      = "${var.environment}-rds-seeder-sg"
    Component = "dept-contacts-db"
  }
}

# RDS TOOL SECURITY GROUP
# Group for the RDS Tool Lambda (MCP Server).
resource "aws_security_group" "rds_tool_sg" {
  name        = "${var.environment}-rds-tool-sg"
  description = "Allows RDS Tool to reach RDS and AWS Services"
  vpc_id      = local.vpc_id

  tags = {
    Name      = "${var.environment}-rds-tool-sg"
    Component = "dept-contacts-db"
  }
}

# RDS INIT SECURITY GROUP
# Group for the RDS Init Lambda (MCP Server).
resource "aws_security_group" "rds_init_sg" {
  name        = "${var.environment}-rds-init-sg"
  description = "Allows RDS Init to reach RDS and AWS Services"
  vpc_id      = local.vpc_id

  tags = {
    Name      = "${var.environment}-rds-init-sg"
    Component = "dept-contacts-db"
  }
}

# KB SYNC SECURITY GROUP
# Group for the Knowledge Base synchronisation pipeline.
resource "aws_security_group" "kb_sync_sg" {
  name        = "${var.environment}-kb-sync-sg"
  description = "Security group for KB Sync Lambdas to access RDS and Bedrock"
  vpc_id      = local.vpc_id

  tags = {
    Name      = "${var.environment}-kb-sync-sg"
    Component = "kb-sync"
  }
}

# CLIENT WEBSOCKET ROUTER SECURITY GROUP
# Group for the client WebSocket router Lambda.
resource "aws_security_group" "client_ws_router" {
  name        = "${var.environment}-client-ws-router-sg"
  description = "Security group for the Client WebSocket Router Lambda"
  vpc_id      = local.vpc_id

  tags = {
    Name      = "${var.environment}-client-ws-router-sg"
    Component = "websocket-client"
  }
}

# CLIENT WEBSOCKET AUTHORISER SECURITY GROUP
# Group for the client WebSocket token authoriser Lambda.
resource "aws_security_group" "client_ws_authorizer" {
  name        = "${var.environment}-client-ws-authorizer-sg"
  description = "Security group for the Client WebSocket token authoriser Lambda"
  vpc_id      = local.vpc_id

  tags = {
    Name      = "${var.environment}-client-ws-authorizer-sg"
    Component = "websocket-client"
  }
}

# CRM TOOL SECURITY GROUP
# Group for the CRM Tool Lambda to reach external CRM APIs and internal VPC endpoints.
resource "aws_security_group" "crm_tool_sg" {
  name        = "${var.environment}-crm-tool-sg"
  description = "Allows CRM Tool to reach external CRM APIs and internal VPC endpoints"
  vpc_id      = local.vpc_id

  tags = {
    Name      = "${var.environment}-crm-tool-sg"
    Component = "crm-tool"
  }
}

# CRM WEBHOOK ROUTER SECURITY GROUP
# Group for the CRM Webhook Router Lambda to reach DynamoDB and external WebSocket management APIs.
resource "aws_security_group" "crm_wh_router_sg" {
  name        = "${var.environment}-crm-wh-router-sg"
  description = "Allows CRM Webhook Router to reach DynamoDB and external WebSocket management APIs"
  vpc_id      = local.vpc_id

  tags = {
    Name      = "${var.environment}-crm-wh-router-sg"
    Component = "crm-integration"
  }
}

# CRM WEBHOOK TOKEN AUTHORIZER SECURITY GROUP
# Group for the CRM webhook token authoriser Lambda.
resource "aws_security_group" "crm_wh_token_authorizer" {
  name        = "${var.environment}-crm-wh-token-authorizer-sg"
  description = "Security group for CRM webhook token authoriser Lambda"
  vpc_id      = local.vpc_id

  tags = {
    Name      = "${var.environment}-crm-wh-token-authorizer-sg"
    Component = "crm-integration"
  }
}

# CRM WEBHOOK VALIDATOR (CONTENT GURU STORM) SECURITY GROUP
# Restricts inbound webhook validation to Secrets Manager and Lambda VPC endpoints with no internet egress.
resource "aws_security_group" "crm_wh_validator_cgstorm_sg" {
  name        = "${var.environment}-crm-wh-validator-cgstorm-sg"
  description = "Allows Content Guru Storm webhook validator to reach Secrets Manager and Lambda endpoints"
  vpc_id      = local.vpc_id

  tags = {
    Name      = "${var.environment}-crm-wh-validator-cgstorm-sg"
    Component = "crm-integration"
  }
}

# ============ INGRESS RULES ======================================================

# Ingress rule allowing HTTPS traffic from the Orchestrator to VPC Endpoints.
resource "aws_vpc_security_group_ingress_rule" "allow_orchestrator_to_endpoints" {
  description                  = "HTTPS from Orchestrator"
  from_port                    = 443
  to_port                      = 443
  ip_protocol                  = "tcp"
  security_group_id            = aws_security_group.vpc_endpoints.id
  referenced_security_group_id = aws_security_group.orchestrator.id
}

# Allow Tooling & Seeder to reach RDS
resource "aws_vpc_security_group_ingress_rule" "allow_rds_seeder_to_rds" {
  description                  = "PostgreSQL from RDS Seeder"
  from_port                    = 5432
  to_port                      = 5432
  ip_protocol                  = "tcp"
  security_group_id            = aws_security_group.rds_metadata.id
  referenced_security_group_id = aws_security_group.rds_seeder_sg.id
}

resource "aws_vpc_security_group_ingress_rule" "allow_rds_tool_to_rds" {
  description                  = "PostgreSQL from RDS Tool"
  from_port                    = 5432
  to_port                      = 5432
  ip_protocol                  = "tcp"
  security_group_id            = aws_security_group.rds_metadata.id
  referenced_security_group_id = aws_security_group.rds_tool_sg.id
}

resource "aws_vpc_security_group_ingress_rule" "allow_rds_init_to_rds" {
  description                  = "PostgreSQL from RDS Init"
  from_port                    = 5432
  to_port                      = 5432
  ip_protocol                  = "tcp"
  security_group_id            = aws_security_group.rds_metadata.id
  referenced_security_group_id = aws_security_group.rds_init_sg.id
}

resource "aws_vpc_security_group_ingress_rule" "allow_kb_sync_to_rds" {
  description                  = "PostgreSQL from KB Sync Pipeline"
  from_port                    = 5432
  to_port                      = 5432
  ip_protocol                  = "tcp"
  security_group_id            = aws_security_group.rds_metadata.id
  referenced_security_group_id = aws_security_group.kb_sync_sg.id
}

# ----- Ingress rules allowing authorised data services to reach AWS service endpoints. -----

resource "aws_vpc_security_group_ingress_rule" "allow_rds_seeder_to_endpoints" {
  description                  = "Allow RDS seeder to reach Bedrock/SecretsManager endpoints"
  from_port                    = 443
  to_port                      = 443
  ip_protocol                  = "tcp"
  security_group_id            = aws_security_group.vpc_endpoints.id
  referenced_security_group_id = aws_security_group.rds_seeder_sg.id
}

resource "aws_vpc_security_group_ingress_rule" "allow_rds_tool_to_bedrock" {
  description                  = "Allow RDS query tool to reach Bedrock endpoint"
  from_port                    = 443
  to_port                      = 443
  ip_protocol                  = "tcp"
  security_group_id            = aws_security_group.bedrock.id
  referenced_security_group_id = aws_security_group.rds_tool_sg.id
}

resource "aws_vpc_security_group_ingress_rule" "allow_rds_init_to_secrets_manager" {
  description                  = "Allow RDS init tool to reach SecretsManager endpoint"
  from_port                    = 443
  to_port                      = 443
  ip_protocol                  = "tcp"
  security_group_id            = aws_security_group.secrets_manager.id
  referenced_security_group_id = aws_security_group.rds_init_sg.id
}

resource "aws_vpc_security_group_ingress_rule" "allow_kb_sync_to_endpoints" {
  description                  = "Allow KB sync pipeline to reach Bedrock/SecretsManager endpoints"
  from_port                    = 443
  to_port                      = 443
  ip_protocol                  = "tcp"
  security_group_id            = aws_security_group.vpc_endpoints.id
  referenced_security_group_id = aws_security_group.kb_sync_sg.id
}

resource "aws_vpc_security_group_ingress_rule" "allow_crm_wh_token_authorizer_to_secrets_manager" {
  description                  = "Allow CRM webhook token authorizer to reach SecretsManager endpoint"
  from_port                    = 443
  to_port                      = 443
  ip_protocol                  = "tcp"
  security_group_id            = aws_security_group.secrets_manager.id
  referenced_security_group_id = aws_security_group.crm_wh_token_authorizer.id
}

resource "aws_vpc_security_group_ingress_rule" "allow_client_authorizer_to_secrets_manager" {
  description                  = "Allow Client WebSocket authorizer to reach SecretsManager endpoint"
  from_port                    = 443
  to_port                      = 443
  ip_protocol                  = "tcp"
  security_group_id            = aws_security_group.secrets_manager.id
  referenced_security_group_id = aws_security_group.client_ws_authorizer.id
}

resource "aws_vpc_security_group_ingress_rule" "allow_client_router_to_endpoints" {
  description                  = "Allow Client Router to reach Bedrock AgentCore endpoint"
  from_port                    = 443
  to_port                      = 443
  ip_protocol                  = "tcp"
  security_group_id            = aws_security_group.vpc_endpoints.id
  referenced_security_group_id = aws_security_group.client_ws_router.id
}

resource "aws_vpc_security_group_ingress_rule" "allow_crm_tool_to_secrets_manager" {
  description                  = "Allow CRM Tool to reach SecretsManager endpoint"
  from_port                    = 443
  to_port                      = 443
  ip_protocol                  = "tcp"
  security_group_id            = aws_security_group.secrets_manager.id
  referenced_security_group_id = aws_security_group.crm_tool_sg.id
}

resource "aws_vpc_security_group_ingress_rule" "allow_crm_tool_to_vpc_endpoints" {
  description                  = "Allow CRM Tool to reach Parameter Store via shared VPC endpoints SG"
  from_port                    = 443
  to_port                      = 443
  ip_protocol                  = "tcp"
  security_group_id            = aws_security_group.vpc_endpoints.id
  referenced_security_group_id = aws_security_group.crm_tool_sg.id
}

resource "aws_vpc_security_group_ingress_rule" "allow_crm_wh_validator_cgstorm_to_secrets_manager" {
  description                  = "Allow Storm webhook validator to reach SecretsManager endpoint"
  from_port                    = 443
  to_port                      = 443
  ip_protocol                  = "tcp"
  security_group_id            = aws_security_group.secrets_manager.id
  referenced_security_group_id = aws_security_group.crm_wh_validator_cgstorm_sg.id
}

resource "aws_vpc_security_group_ingress_rule" "allow_crm_wh_validator_cgstorm_to_endpoints" {
  description                  = "Allow Storm webhook validator to reach Lambda VPC endpoint"
  from_port                    = 443
  to_port                      = 443
  ip_protocol                  = "tcp"
  security_group_id            = aws_security_group.vpc_endpoints.id
  referenced_security_group_id = aws_security_group.crm_wh_validator_cgstorm_sg.id
}

# ======================= EGRESS RULES (INTERNAL) ===========================================

resource "aws_vpc_security_group_egress_rule" "allow_rds_init_to_rds" {
  description                  = "Allow outbound traffic from RDS Init to RDS"
  security_group_id            = aws_security_group.rds_init_sg.id
  referenced_security_group_id = aws_security_group.rds_metadata.id
  ip_protocol                  = "tcp"
  from_port                    = 5432
  to_port                      = 5432
}

resource "aws_vpc_security_group_egress_rule" "allow_rds_seeder_to_rds" {
  description                  = "Allow outbound traffic from RDS Seeder to RDS"
  security_group_id            = aws_security_group.rds_seeder_sg.id
  referenced_security_group_id = aws_security_group.rds_metadata.id
  ip_protocol                  = "tcp"
  from_port                    = 5432
  to_port                      = 5432
}

resource "aws_vpc_security_group_egress_rule" "allow_rds_tool_to_rds" {
  description                  = "Allow outbound traffic from RDS Tool to RDS"
  security_group_id            = aws_security_group.rds_tool_sg.id
  referenced_security_group_id = aws_security_group.rds_metadata.id
  ip_protocol                  = "tcp"
  from_port                    = 5432
  to_port                      = 5432
}

resource "aws_vpc_security_group_egress_rule" "allow_rds_init_to_secrets_manager" {
  description                  = "Allow outbound traffic from RDS Init to Secrets Manager"
  security_group_id            = aws_security_group.rds_init_sg.id
  referenced_security_group_id = aws_security_group.secrets_manager.id
  ip_protocol                  = "tcp"
  from_port                    = 443
  to_port                      = 443
}

resource "aws_vpc_security_group_egress_rule" "allow_rds_seeder_to_vpc_endpoints" {
  description                  = "Allow outbound traffic from RDS Seeder to VPC endpoints"
  security_group_id            = aws_security_group.rds_seeder_sg.id
  referenced_security_group_id = aws_security_group.vpc_endpoints.id
  ip_protocol                  = "tcp"
  from_port                    = 443
  to_port                      = 443
}

resource "aws_vpc_security_group_egress_rule" "allow_rds_tool_to_bedrock" {
  description                  = "Allow outbound traffic from RDS Tool to Bedrock"
  security_group_id            = aws_security_group.rds_tool_sg.id
  referenced_security_group_id = aws_security_group.bedrock.id
  ip_protocol                  = "tcp"
  from_port                    = 443
  to_port                      = 443
}

# Allow orchestrator to VPC endpoints (Bedrock / SecretsManager)
resource "aws_vpc_security_group_egress_rule" "allow_orchestrator_to_vpc_endpoints" {
  description                  = "Allow outbound traffic from Orchestrator to VPC endpoints"
  security_group_id            = aws_security_group.orchestrator.id
  referenced_security_group_id = aws_security_group.vpc_endpoints.id
  ip_protocol                  = "tcp"
  from_port                    = 443
  to_port                      = 443
}

# Allow orchestrator to shared VPC endpoints (execute-api, logs, sts)
resource "aws_vpc_security_group_egress_rule" "allow_orchestrator_to_shared_endpoints" {
  description                  = "Allow outbound traffic from Orchestrator to shared VPC endpoints"
  security_group_id            = aws_security_group.orchestrator.id
  referenced_security_group_id = data.aws_security_group.shared_endpoints.id
  ip_protocol                  = "tcp"
  from_port                    = 443
  to_port                      = 443
}

# Allow KB Sync Lambdas to RDS
resource "aws_vpc_security_group_egress_rule" "allow_kb_sync_lambdas_to_RDS" {
  description                  = "Allow outbound traffic from KB Sync Lambdas to RDS"
  security_group_id            = aws_security_group.kb_sync_sg.id
  referenced_security_group_id = aws_security_group.rds_metadata.id
  ip_protocol                  = "tcp"
  from_port                    = 5432
  to_port                      = 5432
}

# Allow KB Sync Lambdas to Bedrock
resource "aws_vpc_security_group_egress_rule" "allow_kb_sync_lambdas_to_bedrock" {
  description                  = "Allow outbound traffic from KB Sync Lambdas to Bedrock"
  security_group_id            = aws_security_group.kb_sync_sg.id
  referenced_security_group_id = aws_security_group.bedrock.id
  ip_protocol                  = "tcp"
  from_port                    = 443
  to_port                      = 443
}

resource "aws_vpc_security_group_egress_rule" "allow_crm_wh_token_authorizer_to_secrets_manager" {
  description                  = "Allow outbound traffic from CRM webhook token authorizer to Secrets Manager"
  security_group_id            = aws_security_group.crm_wh_token_authorizer.id
  referenced_security_group_id = aws_security_group.secrets_manager.id
  ip_protocol                  = "tcp"
  from_port                    = 443
  to_port                      = 443
}

resource "aws_vpc_security_group_egress_rule" "allow_client_authorizer_to_secrets_manager" {
  description                  = "Allow outbound traffic from Client WebSocket authorizer to Secrets Manager"
  security_group_id            = aws_security_group.client_ws_authorizer.id
  referenced_security_group_id = aws_security_group.secrets_manager.id
  ip_protocol                  = "tcp"
  from_port                    = 443
  to_port                      = 443
}

resource "aws_vpc_security_group_egress_rule" "allow_client_router_to_vpc_endpoints" {
  description                  = "Allow outbound traffic from Client Router to VPC endpoints"
  security_group_id            = aws_security_group.client_ws_router.id
  referenced_security_group_id = aws_security_group.vpc_endpoints.id
  ip_protocol                  = "tcp"
  from_port                    = 443
  to_port                      = 443
}

resource "aws_vpc_security_group_egress_rule" "allow_crm_tool_to_secrets_manager" {
  description                  = "Allow outbound traffic from CRM Tool to Secrets Manager"
  security_group_id            = aws_security_group.crm_tool_sg.id
  referenced_security_group_id = aws_security_group.secrets_manager.id
  ip_protocol                  = "tcp"
  from_port                    = 443
  to_port                      = 443
}

resource "aws_vpc_security_group_egress_rule" "allow_crm_tool_to_vpc_endpoints" {
  description                  = "Allow outbound HTTPS traffic from CRM Tool to shared VPC endpoints SG (Parameter Store)"
  security_group_id            = aws_security_group.crm_tool_sg.id
  referenced_security_group_id = aws_security_group.vpc_endpoints.id
  ip_protocol                  = "tcp"
  from_port                    = 443
  to_port                      = 443
}

resource "aws_vpc_security_group_egress_rule" "allow_crm_wh_validator_cgstorm_to_secrets_manager" {
  description                  = "Allow outbound HTTPS traffic from Storm webhook validator to Secrets Manager"
  security_group_id            = aws_security_group.crm_wh_validator_cgstorm_sg.id
  referenced_security_group_id = aws_security_group.secrets_manager.id
  ip_protocol                  = "tcp"
  from_port                    = 443
  to_port                      = 443
}

resource "aws_vpc_security_group_egress_rule" "allow_crm_wh_validator_cgstorm_to_vpc_endpoints" {
  description                  = "Allow outbound HTTPS traffic from Storm webhook validator to Lambda VPC endpoint"
  security_group_id            = aws_security_group.crm_wh_validator_cgstorm_sg.id
  referenced_security_group_id = aws_security_group.vpc_endpoints.id
  ip_protocol                  = "tcp"
  from_port                    = 443
  to_port                      = 443
}

# ----- Egress rules to AWS VPC Gateway Endpoints (S3 & DynamoDB via managed prefix lists) -----

# Allow RDS Seeder to reach S3 Gateway Endpoint
resource "aws_vpc_security_group_egress_rule" "rds_seeder_external_https" {
  description       = "Allow outbound HTTPS traffic from RDS Seeder to S3 Gateway Endpoint"
  security_group_id = aws_security_group.rds_seeder_sg.id
  ip_protocol       = "tcp"
  from_port         = 443
  to_port           = 443
  prefix_list_id    = data.aws_prefix_list.s3.id
}

# Allow Orchestrator to reach S3 to download code payload zip
resource "aws_vpc_security_group_egress_rule" "allow_orchestrator_to_s3" {
  description       = "Allow Orchestrator to fetch deployment artifact from S3"
  security_group_id = aws_security_group.orchestrator.id
  ip_protocol       = "tcp"
  from_port         = 443
  to_port           = 443
  prefix_list_id    = data.aws_prefix_list.s3.id
}

# Allow outbound traffic from Client Router to DynamoDB Gateway Endpoint
resource "aws_vpc_security_group_egress_rule" "allow_client_router_to_dynamodb" {
  description       = "Allow outbound HTTPS traffic from Client Router to DynamoDB Gateway Endpoint"
  security_group_id = aws_security_group.client_ws_router.id
  ip_protocol       = "tcp"
  from_port         = 443
  to_port           = 443
  prefix_list_id    = data.aws_prefix_list.dynamodb.id
}

# Allow outbound traffic from CRM Tool to DynamoDB Gateway Endpoint
resource "aws_vpc_security_group_egress_rule" "allow_crm_tool_to_dynamodb" {
  description       = "Allow outbound HTTPS traffic from CRM Tool to DynamoDB Gateway Endpoint"
  security_group_id = aws_security_group.crm_tool_sg.id
  ip_protocol       = "tcp"
  from_port         = 443
  to_port           = 443
  prefix_list_id    = data.aws_prefix_list.dynamodb.id
}

# Allow outbound traffic from CRM Webhook Router to DynamoDB Gateway Endpoint
resource "aws_vpc_security_group_egress_rule" "allow_crm_wh_router_to_dynamodb" {
  description       = "Allow outbound HTTPS traffic from CRM Webhook Router to DynamoDB Gateway Endpoint"
  security_group_id = aws_security_group.crm_wh_router_sg.id
  ip_protocol       = "tcp"
  from_port         = 443
  to_port           = 443
  prefix_list_id    = data.aws_prefix_list.dynamodb.id
}

# ========================= EGRESS RULES (EXTERNAL) ==================================

# Allow Orchestrator to reach public HTTPS endpoints (API Gateway) via NAT Gateway
resource "aws_vpc_security_group_egress_rule" "allow_orchestrator_to_internet_https" {
  description       = "Allow outbound HTTPS traffic to public internet via NAT Gateway"
  security_group_id = aws_security_group.orchestrator.id
  ip_protocol       = "tcp"
  from_port         = 443
  to_port           = 443
  cidr_ipv4         = "0.0.0.0/0"
}

# Allow CRM Tool to reach external CRM REST APIs via NAT Gateway
resource "aws_vpc_security_group_egress_rule" "allow_crm_tool_to_internet_https" {
  description       = "Allow outbound HTTPS traffic from crm_tool to public internet via NAT Gateway"
  security_group_id = aws_security_group.crm_tool_sg.id
  ip_protocol       = "tcp"
  from_port         = 443
  to_port           = 443
  cidr_ipv4         = "0.0.0.0/0"
}

# Allow CRM Webhook Router to reach WebSocket API Gateway management endpoint via NAT Gateway
resource "aws_vpc_security_group_egress_rule" "allow_crm_wh_router_to_internet_https" {
  description       = "Allow outbound HTTPS traffic from CRM Webhook Router to public internet via NAT Gateway"
  security_group_id = aws_security_group.crm_wh_router_sg.id
  ip_protocol       = "tcp"
  from_port         = 443
  to_port           = 443
  cidr_ipv4         = "0.0.0.0/0"
}
