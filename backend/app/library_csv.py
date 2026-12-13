"""Spreadsheet interchange for the supported label fields."""
from __future__ import annotations

import csv
import io
import json
import re
from collections.abc import Iterator

from pydantic import ValidationError

from .models import Label

MAX_CSV_BYTES = 2 * 1024 * 1024
MAX_CSV_ROWS = 1000
MAX_CSV_COLUMNS = 64
FORMAT_HEADER = "Cullenect CSV version"
FORMAT_VERSION = "1"

FIELDS = {
    "Text": ("text1", "text"),
    "Second text": ("text2", "text"),
    "Library name": ("name",),
    "Width (U)": ("width_u",),
    "Quantity": ("qty",),
    "Surface": ("surface",),
    "Colour": ("text_color",),
    "Fastener visible": ("fastener", "show"),
    "Fastener head": ("fastener", "head"),
    "Fastener driver": ("fastener", "driver"),
    "Fastener shaft": ("fastener", "shaft"),
    "Fastener threads": ("fastener", "threads"),
    "Hardware": ("hardware",),
    "Tags": ("tags",),
}
TEXT_FIELDS = ("Text", "Second text", "Library name")
FIELD_NAMES = {path: name for name, path in FIELDS.items()}


class CsvError(ValueError):
    """An invalid CSV file or mapping."""


def _needs_text_prefix(value: str) -> bool:
    clean = value.lstrip()
    return (
        value.startswith(("'", "\t", "\r", "\n"))
        or clean.startswith(("=", "+", "-", "@", "＝", "＋", "－", "＠"))
        or re.match(r"0[0-9]", clean) is not None
    )


def _export_value(field: str, value):
    if field == "Tags":
        return json.dumps(value, ensure_ascii=False)
    if field in TEXT_FIELDS and _needs_text_prefix(value):
        return "'" + value
    return value


class _ExportBuffer(io.StringIO):
    def __init__(self):
        super().__init__(newline="")
        self.byte_count = 0

    def write(self, text: str) -> int:
        try:
            self.byte_count += len(text.encode("utf-8"))
        except UnicodeEncodeError as exc:
            raise CsvError("A label contains text CSV cannot encode. Use a JSON backup.") from exc
        if self.byte_count > MAX_CSV_BYTES:
            raise CsvError("CSV export exceeds 2 MiB. Use a JSON backup for the full library.")
        return super().write(text)


def export_labels(labels: list[Label]) -> str:
    if len(labels) > MAX_CSV_ROWS:
        raise CsvError(f"CSV supports up to {MAX_CSV_ROWS} labels per file. Use a JSON backup for the full library.")
    buffer = _ExportBuffer()
    buffer.write("\ufeff")
    writer = csv.writer(buffer)
    writer.writerow([*FIELDS, FORMAT_HEADER])
    cell_limit = csv.field_size_limit()
    for label in labels:
        data = label.model_dump()
        values = []
        for field, path in FIELDS.items():
            value = data[path[0]]
            if len(path) == 2:
                value = value[path[1]]
            value = _export_value(field, value)
            if isinstance(value, str) and (len(value) > cell_limit or "\0" in value):
                raise CsvError(f"A label's {field} exceeds CSV cell limits. Use a JSON backup.")
            values.append(value)
        writer.writerow([*values, FORMAT_VERSION])
    return buffer.getvalue()


def _limit_columns(lines: Iterator[str]) -> Iterator[str]:
    """Reject wide records before csv.reader allocates their field lists."""
    state = "start"
    columns = 1
    for line_number, line in enumerate(lines, start=1):
        for char in line:
            if state == "quoted":
                if char == '"':
                    state = "closing_quote"
            elif char == ",":
                columns += 1
                if columns > MAX_CSV_COLUMNS:
                    raise CsvError(f"CSV supports up to {MAX_CSV_COLUMNS} columns (line {line_number}).")
                state = "start"
            elif char in "\r\n":
                columns = 1
                state = "start"
            elif char == '"' and state in ("start", "closing_quote"):
                state = "quoted"
            else:
                state = "unquoted"
        yield line


def _read_csv(text: str, *, keep_rows: bool = True) -> tuple[list[str], list[tuple[int, list[str]]]]:
    try:
        size = len(text.encode("utf-8"))
    except UnicodeEncodeError as exc:
        raise CsvError("CSV contains text that is not valid UTF-8.") from exc
    if size > MAX_CSV_BYTES:
        raise CsvError("CSV files can be up to 2 MiB. Split this file into smaller batches.")
    if "\0" in text:
        raise CsvError("CSV contains a NUL byte. Save it as UTF-8 CSV.")
    lines = io.StringIO(text.removeprefix("\ufeff"), newline="")
    reader = csv.reader(_limit_columns(lines), strict=True)
    try:
        headers = next(reader, [])
        if not any(header.strip() for header in headers):
            raise CsvError("CSV needs a header row.")
        rows = []
        count = 0
        line = reader.line_num + 1
        for row in reader:
            if row:
                count += 1
                if count > MAX_CSV_ROWS:
                    raise CsvError(f"CSV supports up to {MAX_CSV_ROWS} data rows. Split the file into smaller batches.")
                if len(row) != len(headers):
                    raise CsvError(f"CSV line {line} has {len(row)} columns, expected {len(headers)}.")
                if keep_rows:
                    rows.append((line, row))
            line = reader.line_num + 1
    except csv.Error as exc:
        raise CsvError(f"Malformed CSV near line {reader.line_num}: {exc}.") from exc
    if not count:
        raise CsvError("CSV has no data rows.")
    return headers, rows


def inspect_columns(text: str) -> tuple[list[str], dict[str, int]]:
    headers, _ = _read_csv(text, keep_rows=False)
    normalized = [header.strip().casefold() for header in headers]
    mapping = {
        field: normalized.index(field.casefold())
        for field in FIELDS
        if normalized.count(field.casefold()) == 1
    }
    return headers, mapping


def _tags(value: str, line: int) -> list[str]:
    if not value.startswith("["):
        return [tag.strip() for tag in value.split(";") if tag.strip()]
    try:
        tags = json.loads(value)
    except (ValueError, RecursionError) as exc:
        raise CsvError(f"CSV line {line}, Tags needs a valid JSON list of text values.") from exc
    if not isinstance(tags, list) or any(not isinstance(tag, str) for tag in tags):
        raise CsvError(f"CSV line {line}, Tags needs a JSON list of text values.")
    return tags


def build_labels(text: str, mapping: dict[str, int]) -> list[Label]:
    headers, rows = _read_csv(text)
    if not any(field in mapping for field in TEXT_FIELDS):
        raise CsvError("Map Text, Second text or Library name before previewing.")
    for field, index in mapping.items():
        if field not in FIELDS:
            raise CsvError(f"Unknown label field {field!r}.")
        if not 0 <= index < len(headers) or headers[index] == FORMAT_HEADER:
            raise CsvError(f"Column for {field} is outside the header or reserved.")
    if headers.count(FORMAT_HEADER) > 1:
        raise CsvError("CSV has more than one Cullenect CSV version column.")
    version_index = headers.index(FORMAT_HEADER) if FORMAT_HEADER in headers else None

    defaults = Label()
    labels = []
    for line, row in rows:
        if version_index is not None and row[version_index] != FORMAT_VERSION:
            raise CsvError(f"Unsupported Cullenect CSV version on line {line}.")
        values = defaults.model_dump()
        for field, index in mapping.items():
            value = row[index]
            if field in TEXT_FIELDS:
                if version_index is not None and value.startswith("'") and _needs_text_prefix(value[1:]):
                    value = value[1:]
            else:
                value = value.strip()
                if not value:
                    continue
            target = values
            path = FIELDS[field]
            if len(path) == 2:
                target = values[path[0]]
            target[path[-1]] = _tags(value, line) if field == "Tags" else value

        if "Library name" not in mapping:
            values["name"] = (values["text1"]["text"] or values["text2"]["text"])[:200]
        if "Fastener visible" not in mapping and any(
            FIELDS[field][0] == "fastener" and row[index].strip() for field, index in mapping.items()
        ):
            values["fastener"]["show"] = True
        try:
            labels.append(Label.model_validate(values))
        except ValidationError as exc:
            first = exc.errors()[0]
            field = FIELD_NAMES.get(first["loc"], ".".join(map(str, first["loc"])))
            raise CsvError(f"CSV line {line}, {field}: {first['msg']}.") from exc
    return labels
