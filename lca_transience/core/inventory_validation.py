"""Read-only format checks for Brightway Excel inventories before premise runs.

No Brightway project or credentials are needed. This checks workbook structure,
not provider availability, allocation, or the scientific validity of an LCI.
Comments, formulas, exchanges and the original workbook are never changed.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import math
from pathlib import Path

from openpyxl import load_workbook
from openpyxl.utils import get_column_letter


class InventoryValidationError(ValueError):
    """The saved workbook is not ready for inventory import."""


@dataclass
class InventoryReport:
    path: Path
    sha256: str
    activities: int = 0
    exchanges: int = 0
    issues: list[dict] = field(default_factory=list)

    def raise_if_invalid(self):
        errors = [issue for issue in self.issues if issue["severity"] == "error"]
        if errors:
            first = errors[0]
            raise InventoryValidationError(
                f"Inventory preflight failed: {len(errors)} error(s) in {self.path.name}. "
                f"First: {first['sheet']}!{first['cells']} ({first['activity']}): "
                f"{first['problem']} Correct the workbook, save it, and rerun "
                "the snapshot and preflight cells before creating a fresh builder."
            )
        return self


def _blank(value):
    return value is None or (isinstance(value, str) and not value.strip())


def _text(value):
    return value.strip() if isinstance(value, str) else value


def _finite_number(value):
    if isinstance(value, bool) or _blank(value):
        return False
    try:
        return math.isfinite(float(value))
    except (ValueError, TypeError, OverflowError):
        return False


def _cell_ranges(rows, column="B"):
    groups = []
    start = previous = rows[0]
    for row in rows[1:]:
        if row == previous + 1:
            previous = row
        else:
            groups.append(f"{column}{start}:{column}{previous}" if start != previous else f"{column}{start}")
            start = previous = row
    groups.append(f"{column}{start}:{column}{previous}" if start != previous else f"{column}{start}")
    return ", ".join(groups)


def _check_activity(sheet, rows, report, identities):
    """Rows are (Excel row number, cached cell values), never modified here."""
    start, first = rows[0]
    name = first[1] if len(first) > 1 else None
    label = name if isinstance(name, str) and name else f"activity at B{start}"
    report.activities += 1

    def issue(code, cells, problem, action, severity="error"):
        report.issues.append(dict(code=code, severity=severity, sheet=sheet, activity=label,
                                  cells=cells, problem=problem, action=action))

    if not isinstance(name, str) or not name:
        issue("activity_name", f"B{start}", "Missing text activity name.", "Enter the activity name beside Activity.")
    metadata, positions, pending = {}, {}, []
    previous_field = None

    def flush_unnamed():
        if not pending:
            return
        action = "Give this metadata a field name in column A; preserve its contents."
        if previous_field in ("comment", "source"):
            destination = f"B{positions[previous_field]}"
            action = (f"Combine the continuation text into {destination} ({previous_field}), "
                      "then clear the continuation cells. Do not discard text or merge cells.")
        issue("unnamed_metadata", _cell_ranges(pending),
              "Populated metadata rows have no text field name in column A.", action)
        pending.clear()

    for number, values in rows[1:]:
        key = values[0]
        if isinstance(key, str) and key.lower() in ("exchanges", "parameters"):
            break
        if not any(not _blank(value) for value in values):
            continue
        if not isinstance(key, str) or not key:
            pending.append(number)
            continue
        flush_unnamed()
        if key in metadata:
            issue("duplicate_metadata", f"A{number}", "Repeated metadata field name.",
                  f"Keep one {key} field per activity; the importer otherwise overwrites earlier content.")
        metadata[key] = values[1] if len(values) > 1 else None
        positions[key] = number
        previous_field = key
    flush_unnamed()

    for key in ("reference product", "unit", "location"):
        if not isinstance(metadata.get(key), str) or not metadata[key]:
            issue("required_metadata", f"B{positions.get(key, start)}", f"Missing text {key}.",
                  f"Provide a {key} row in the activity metadata.")
    identity = (name, *(metadata.get(key) for key in ("reference product", "unit", "location")))
    if all(isinstance(value, str) and value for value in identity):
        if identity in identities:
            issue("duplicate_activity", f"B{start}", "Duplicate activity identity.",
                  f"Review the matching block at {identities[identity]}; do not delete a recipe without review.")
        else:
            identities[identity] = f"{sheet}!B{start}"

    markers = [index for index, (_, values) in enumerate(rows)
               if isinstance(values[0], str) and values[0].lower() == "exchanges"]
    if len(markers) != 1:
        issue("exchanges_section", f"A{start}", "Expected one Exchanges section.",
              "Provide one Exchanges marker followed by column headings and exchange rows.")
        return
    remaining = [(number, values) for number, values in rows[markers[0] + 1:]
                 if any(not _blank(value) for value in values)]
    if not remaining:
        issue("exchange_headers", f"A{rows[markers[0]][0]}", "Missing exchange headings.",
              "Add name, amount, unit and type headings below Exchanges.")
        return
    header_number, headers = remaining[0]
    headers = list(headers)
    while headers and _blank(headers[-1]):
        headers.pop()
    if any(not isinstance(value, str) or not value for value in headers) or len(set(headers)) != len(headers):
        issue("exchange_headers", f"A{header_number}", "Blank, non-text or duplicate exchange heading.",
              "Use unique, nonempty text headings; remove only unused trailing columns.")
        return
    required = {"name", "amount", "unit", "type"}
    missing = sorted(required - set(headers))
    if missing:
        issue("exchange_headers", f"A{header_number}", f"Missing exchange headings: {', '.join(missing)}.",
              "Restore the required column headings, using their lowercase names.")
        return
    columns = {key: index for index, key in enumerate(headers)}
    for number, values in remaining[1:]:
        report.exchanges += 1
        row = dict(zip(headers, values))
        for key in ("name", "unit", "type"):
            if not isinstance(row.get(key), str) or not row[key]:
                issue("required_exchange", f"{get_column_letter(columns[key] + 1)}{number}",
                      f"Missing text exchange {key}.", "Complete the exchange without changing its intended identity.")
        if row.get("type") not in ("production", "technosphere", "biosphere", "substitution"):
            issue("exchange_type", f"{get_column_letter(columns['type'] + 1)}{number}",
                  "Unrecognised exchange type.", "Review the type expected by the inventory importer.")
        if not _finite_number(row.get("amount")):
            issue("exchange_amount", f"{get_column_letter(columns['amount'] + 1)}{number}",
                  "Exchange amount is missing, non-numeric or non-finite.",
                  "Enter a finite amount or save a calculated numeric formula result. Negative credits and zero are allowed.")
        if any(not _blank(value) for value in values[len(headers):]):
            cells = ", ".join(f"{get_column_letter(index + 1)}{number}"
                              for index, value in enumerate(values) if index >= len(headers) and not _blank(value))
            issue("unlabelled_exchange_data", cells,
                  "Brightway ignores data beyond the labelled exchange columns.",
                  "Review these notes/calculations to ensure no intended exchange field was misplaced.", "warning")


def check_inventory(path):
    """Return an InventoryReport without writing, importing LCIs or reading secrets.

    Both formula and cached-value views are read because Brightway imports saved
    values, not formula calculations. A formula with no saved result is flagged.
    Negative amounts and existing self-inputs are deliberately not rejected.
    """
    path = Path(path).expanduser().resolve()
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    report = InventoryReport(path, digest)
    identities, database_sections = {}, []
    formulas = load_workbook(path, read_only=True, data_only=False)
    try:
        cached = load_workbook(path, read_only=True, data_only=True)
        try:
            for sheet in formulas:
                values_sheet = cached[sheet.title]
                rows = []
                active_label = "workbook metadata"
                for number, (original, saved) in enumerate(zip(sheet.iter_rows(), values_sheet.iter_rows()), 1):
                    values = tuple(_text(cell.value) for cell in saved)
                    rows.append((number, values))
                if not rows:
                    continue
                first = rows[0][1][0]
                if isinstance(first, str) and first.lower() == "skip":
                    continue
                if not isinstance(first, str):
                    if any(any(not _blank(value) for value in values) for _, values in rows):
                        report.issues.append(dict(code="sheet_start", severity="error", sheet=sheet.title, activity=active_label, cells="A1",
                                                  problem="The first cell is empty or non-text; Brightway would ignore this sheet.",
                                                  action="Start the inventory sheet with Database or mark a non-inventory sheet skip."))
                    continue
                # Honour Brightway's optional first-row Cutoff marker.
                if first.lower() == "cutoff":
                    cutoff = rows[0][1][1] if len(rows[0][1]) > 1 else None
                    if not _finite_number(cutoff) or int(float(cutoff)) != float(cutoff) or float(cutoff) < 2:
                        raise InventoryValidationError(f"Invalid column cutoff at {sheet.title}!B1.")
                    rows = [(number, values[:int(float(cutoff))]) for number, values in rows]
                else:
                    cutoff = None
                for original, saved in zip(sheet.iter_rows(), values_sheet.iter_rows()):
                    if cutoff is not None:
                        original, saved = original[:int(float(cutoff))], saved[:int(float(cutoff))]
                    if original and isinstance(original[0].value, str) and original[0].value.strip().lower() == "activity":
                        active_label = str(saved[1].value) if len(saved) > 1 else "unnamed activity"
                    for cell, value in zip(original, saved):
                        if cell.data_type == "e" or value.data_type == "e" or (cell.data_type == "f" and value.value is None):
                            report.issues.append(dict(code="excel_value", severity="error", sheet=sheet.title, activity=active_label,
                                                      cells=cell.coordinate, problem="Excel error or formula without a saved result.",
                                                      action="Recalculate and save in Excel; correct errors before import."))
                boundaries = [index for index, (_, values) in enumerate(rows)
                              if isinstance(values[0], str) and values[0].lower() in ("activity", "database", "project parameters")]
                for ordinal, start in enumerate(boundaries):
                    number, values = rows[start]
                    marker = values[0].lower()
                    if marker == "database":
                        database_sections.append((sheet.title, number, values[1] if len(values) > 1 else None))
                    if marker == "activity":
                        end = boundaries[ordinal + 1] if ordinal + 1 < len(boundaries) else len(rows)
                        _check_activity(sheet.title, rows[start:end], report, identities)
        finally:
            cached.close()
    finally:
        formulas.close()
    if len(database_sections) != 1 or not isinstance(database_sections[0][2], str) or not database_sections[0][2]:
        report.issues.append(dict(code="database_section", severity="error", sheet="workbook", activity="workbook metadata", cells="A:B",
                                  problem="Expected one Database section with a text name.", action="Restore the Database header and its name."))
    if report.activities == 0:
        report.issues.append(dict(code="no_activities", severity="error", sheet="workbook", activity="workbook metadata", cells="A:B",
                                  problem="No activity blocks found.", action="Check the workbook and Activity markers."))
    if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
        raise InventoryValidationError("Workbook changed during validation; finish saving/syncing and retry.")
    return report
