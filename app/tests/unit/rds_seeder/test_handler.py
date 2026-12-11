import csv
from pathlib import Path
import yaml

SERVICES_DIR = Path(__file__).resolve().parents[4] / "infrastructure" / "services"


def test_seed_config_columns_match_csv_headers():
    config = yaml.safe_load((SERVICES_DIR / "seed_config.yaml").read_text())

    for table in config["tables"]:
        csv_path = SERVICES_DIR / "mock_data" / table["source_file"]
        assert csv_path.exists(), f"Missing CSV file: {csv_path}"

        with csv_path.open(encoding="utf-8-sig") as f:
            csv_headers = set(csv.DictReader(f).fieldnames or [])

        expected_cols = {c for c in table["columns"] if c != "embedding"}
        embed_cols = set(table.get("embedding_source_cols", []))
        missing = sorted((expected_cols | embed_cols) - csv_headers)

        assert not missing, (
            f"Table '{table['name']}' expects columns {missing} "
            f"not found in {table['source_file']} headers {sorted(csv_headers)}"
        )
