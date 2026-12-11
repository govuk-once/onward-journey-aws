import csv
from pathlib import Path

import pytest
import yaml

from app.lambdas.rds_seeder.handler import validate_csv_headers

SERVICES_DIR = Path(__file__).resolve().parents[4] / "infrastructure" / "services"


@pytest.fixture
def mock_table() -> dict:
    return {
        "name": "mock_contacts",
        "columns": {"service": "TEXT", "info": "TEXT"},
        "embedding_source_cols": ["service"],
    }


def test_seed_config_columns_match_csv_headers():
    config = yaml.safe_load((SERVICES_DIR / "seed_config.yaml").read_text())

    for table in config["tables"]:
        csv_path = SERVICES_DIR / "mock_data" / table["source_file"]
        assert csv_path.exists(), f"Missing CSV file: {csv_path}"

        with csv_path.open(encoding="utf-8-sig") as f:
            fieldnames = csv.DictReader(f).fieldnames

        validate_csv_headers(fieldnames, table, table["source_file"])


class TestValidateCsvHeaders:

    @pytest.mark.parametrize(
        "disabled_value",
        [None, [], "", "   ", "null", "NULL", "none", "None"],
    )
    def test_disabled_embedding_source_cols_returns_empty_list(
        self, mock_table, disabled_value
    ):
        mock_table["embedding_source_cols"] = disabled_value

        result = validate_csv_headers(["service", "info"], mock_table, "mock.csv")
        assert result == []

    def test_omitted_embedding_source_cols_returns_empty_list(self, mock_table):
        del mock_table["embedding_source_cols"]

        result = validate_csv_headers(["service", "info"], mock_table, "mock.csv")
        assert result == []

    @pytest.mark.parametrize("non_list_value", ["service", 123, {"col": "service"}])
    def test_raises_when_embedding_source_cols_is_not_a_list(
        self, mock_table, non_list_value
    ):
        mock_table["embedding_source_cols"] = non_list_value

        with pytest.raises(ValueError, match="expected a list of column names"):
            validate_csv_headers(["service", "info"], mock_table, "mock.csv")

    @pytest.mark.parametrize(
        "bad_entry",
        ["", "   ", " service", "service ", "null", "NULL", "none", "None", None, 42],
    )
    def test_raises_on_malformed_or_padded_embedding_col_entry(
        self, mock_table, bad_entry
    ):
        mock_table["embedding_source_cols"] = ["service", bad_entry]

        with pytest.raises(
            ValueError, match="invalid entries in 'embedding_source_cols'"
        ):
            validate_csv_headers(["service", "info"], mock_table, "mock.csv")

    def test_raises_when_embedding_col_not_in_table_columns(self, mock_table):
        mock_table["embedding_source_cols"] = ["service", "undeclared_col"]

        with pytest.raises(ValueError, match="not declared in 'columns'"):
            validate_csv_headers(
                ["service", "info", "undeclared_col"], mock_table, "mock.csv"
            )

    def test_raises_when_required_column_missing_from_csv(self, mock_table):
        with pytest.raises(ValueError, match="missing columns.*info"):
            validate_csv_headers(["service"], mock_table, "mock.csv")
