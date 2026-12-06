"""CSV, XLS and XLSX extraction with fuzzy header detection."""

from __future__ import annotations

import csv
import logging
from io import StringIO
from pathlib import Path

import pandas as pd

from app.core.exceptions import ExtractionError
from app.extractors.table_utils import (
    HeaderDetection,
    detect_header,
    extract_table_rows,
)
from app.extractors.types import ExtractorContext, RawExtraction, RawRow

logger = logging.getLogger(__name__)

_ENCODINGS = ("utf-8-sig", "utf-8", "cp1252", "latin-1")


def _table_from_dataframe(frame: pd.DataFrame) -> list[list[str]]:
    cleaned = frame.fillna("")
    return [[str(value).strip() for value in row] for row in cleaned.values.tolist()]


def _read_csv_tables(path: Path) -> list[tuple[str, list[list[str]]]]:
    raw = path.read_bytes()
    text: str | None = None
    for encoding in _ENCODINGS:
        try:
            text = raw.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        raise ExtractionError("CSV file encoding could not be determined")

    delimiter = ","
    try:
        sample = text[:65536]
        delimiter = csv.Sniffer().sniff(sample, delimiters=",;\t|").delimiter
    except csv.Error:
        delimiter = ","

    try:
        frame = pd.read_csv(
            StringIO(text),
            sep=delimiter,
            header=None,
            dtype=str,
            keep_default_na=False,
            engine="python",
            on_bad_lines="skip",
        )
    except Exception as exc:  # noqa: BLE001 - pandas raises several parser errors
        raise ExtractionError(f"Could not parse CSV file: {exc}") from exc

    if frame.empty:
        raise ExtractionError("CSV file contains no rows")
    return [(path.stem, _table_from_dataframe(frame))]


def _read_excel_tables(path: Path) -> list[tuple[str, list[list[str]]]]:
    try:
        sheets = pd.read_excel(
            path,
            sheet_name=None,
            header=None,
            dtype=str,
            keep_default_na=False,
        )
    except Exception as exc:  # noqa: BLE001 - xlrd/openpyxl raise several errors
        raise ExtractionError(f"Could not parse Excel file: {exc}") from exc
    if not sheets:
        raise ExtractionError("Excel file contains no sheets")
    tables: list[tuple[str, list[list[str]]]] = []
    for sheet_name, frame in sheets.items():
        if frame.empty:
            continue
        tables.append((str(sheet_name), _table_from_dataframe(frame)))
    if not tables:
        raise ExtractionError("Excel file contains no data")
    return tables


def _guess_vendor(table: list[list[str]], header: HeaderDetection, fallback: str) -> str | None:
    for row in table[: header.header_index]:
        values = [value for value in row if value]
        if len(values) == 1:
            candidate = values[0]
            if 2 <= len(candidate) <= 80 and not any(char.isdigit() for char in candidate):
                return candidate
    cleaned_fallback = fallback.replace("_", " ").strip()
    return cleaned_fallback or None


class CsvExcelExtractor:
    name = "csv_excel"

    def __init__(self, kind: str) -> None:
        self.kind = kind

    def extract(self, path: Path, context: ExtractorContext) -> RawExtraction:
        suffix = path.suffix.lower()
        tables = _read_excel_tables(path) if suffix in {".xls", ".xlsx"} else _read_csv_tables(path)

        all_rows: list[RawRow] = []
        metadata: dict[str, object] = {}
        warnings: list[str] = []
        line_no = 0

        for sheet_name, table in tables:
            header = detect_header(table)
            if header is None:
                warnings.append(f"sheet '{sheet_name}': no transaction header detected")
                continue
            result = extract_table_rows(table, header, start_line_no=line_no)
            if not result.rows:
                warnings.append(f"sheet '{sheet_name}': header found but no data rows")
                continue
            all_rows.extend(
                RawRow(
                    line_no=int(item["line_no"]),
                    values=dict(item["values"]),
                    raw=dict(item["raw"]),
                    confidence=float(item["confidence"]),
                )
                for item in result.rows
            )
            line_no = all_rows[-1].line_no + 1

            if "vendor" not in metadata:
                vendor = _guess_vendor(table, header, sheet_name)
                if vendor:
                    metadata["vendor"] = vendor
            if "document_total" not in metadata and result.summary_total:
                metadata["document_total"] = result.summary_total
            for row in result.rows:
                values = row["values"]
                if "document_date" not in metadata and values.get("date"):
                    metadata["document_date"] = values["date"]
                if "external_ref" not in metadata and values.get("external_ref"):
                    metadata["external_ref"] = values["external_ref"]

        if not all_rows:
            raise ExtractionError("No recognizable transaction rows were found in the spreadsheet")

        metadata["sheet_count"] = len(tables)
        return RawExtraction(
            extractor_name=self.name,
            kind=self.kind,
            rows=all_rows,
            metadata=metadata,
            text=None,
            warnings=warnings,
        )
