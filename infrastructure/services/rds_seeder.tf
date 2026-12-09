## DATABASE SEEDING & TOOL ACCESS REGISTRY
# Reads table definitions from seed_config.yaml to:
# 1. Create and seed every uncommented table from its CSV in mock_data/ (rds_seeder
#    only vectorises tables that define `columns.embedding` and `embedding_source_cols`).
# 2. Build the per-table column allowlist passed to rds_tool via SEARCHABLE_TABLE_COLUMNS.

locals {
  seed_config = yamldecode(file("${path.module}/seed_config.yaml"))

  # Maps each active table to its source CSV: { "dept_contacts_v5" = "mock_rag_data_v5.csv" }
  # Falls back to {} if all tables in seed_config.yaml are commented out.
  table_source_files = try(
    {
      for table in local.seed_config.tables : table.name => table.source_file
    },
    {}
  )

  # Maps each vectorised table exposed to rds_tool to its allowed SELECT columns:
  # { "dept_contacts_v5" = ["department", "service_name", ...] }
  # Excludes plain-text tables and tables that omit `tool_access.rds_tool`.
  searchable_table_columns = try(
    {
      for table in local.seed_config.tables :
      table.name => table.tool_access.rds_tool
      if can(table.columns.embedding) && try(length(table.embedding_source_cols), 0) > 0 && try(length(table.tool_access.rds_tool), 0) > 0
    },
    {}
  )
}

## RE-SEEDING LOGIC
# Invokes the rds_seeder Lambda per active table during `terraform apply`
# whenever that table's CSV file or seed_config.yaml changes.
resource "terraform_data" "rds_sync_trigger" {
  for_each = local.table_source_files

  input = {
    table_name = each.key
    file_name  = each.value
  }

  triggers_replace = [
    filemd5("${path.module}/mock_data/${each.value}"),
    filemd5("${path.module}/seed_config.yaml")
  ]

  # Synchronous invocation (5-minute read timeout); writes the Lambda response to response_<table_name>.json
  provisioner "local-exec" {
    command = "aws lambda invoke --function-name ${aws_lambda_function.rds_seeder.function_name} --cli-binary-format raw-in-base64-out --payload '${jsonencode(self.input)}' --region ${var.aws_region} --cli-read-timeout 300 response_${each.key}.json"
  }

  # Wait until RDS, the uploaded S3 CSV objects, and the seeder Lambda exist before invoking
  depends_on = [
    aws_db_instance.dept_contacts_metadata,
    aws_s3_object.mock_data_upload,
    aws_lambda_function.rds_seeder
  ]
}
