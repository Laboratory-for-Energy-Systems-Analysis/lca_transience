"""Semantic numeric comparison of generated inventory versions, not ZIP bytes."""
from pathlib import Path
import csv
import json
import math
import re


def compare_builds(before, after, *, relative_tolerance=1e-12, absolute_tolerance=1e-15):
    import openpyxl
    import yaml
    before, after = Path(before), Path(after)
    reports = []
    def canonical(value):
        return re.sub(r"inv\d{4}-\d{2}-\d{2}[a-z]?", "<version>", value) if isinstance(value, str) else value
    def number(value):
        return isinstance(value, (float, int)) and not isinstance(value, bool)
    def cell(value):
        try:
            return float(value)
        except (ValueError, TypeError):
            return value
    def workbook(path):
        book = openpyxl.load_workbook(path, read_only=True, data_only=False)
        result = {sheet.title: [list(row) for row in sheet.iter_rows(values_only=True)] for sheet in book}
        book.close()
        return result
    for path in sorted(after.iterdir()):
        if path.suffix not in {".csv", ".xlsx", ".yaml", ".json"} or path.name in {"manifest.json", "steam_native_reference.json"}:
            continue
        old = before / path.name
        if not old.is_file():
            raise FileNotFoundError(f"Missing reference inventory file: {path.name}")
        if path.suffix == ".xlsx":
            left, right = workbook(old), workbook(path)
        elif path.suffix == ".csv":
            def read(p):
                with p.open(newline="") as stream:
                    return [[cell(v) for v in row] for row in csv.reader(stream)]
            left, right = read(old), read(path)
        else:
            load = yaml.safe_load if path.suffix == ".yaml" else json.loads
            left, right = load(old.read_text()), load(path.read_text())
        report = dict(file=path.name, numeric_pairs=0, exact_numeric_differences=0,
                      material_numeric_differences=0, structural_differences=0,
                      text_differences=0, max_absolute_difference=0.0)
        def walk(a, b):
            if number(a) and number(b):
                report["numeric_pairs"] += 1
                if a != b:
                    report["exact_numeric_differences"] += 1
                    report["max_absolute_difference"] = max(report["max_absolute_difference"], abs(a-b))
                    if not math.isclose(a, b, rel_tol=relative_tolerance, abs_tol=absolute_tolerance):
                        report["material_numeric_differences"] += 1
            elif isinstance(a, dict) and isinstance(b, dict):
                report["structural_differences"] += len(a.keys() ^ b.keys())
                for key in a.keys() & b.keys():
                    walk(a[key], b[key])
            elif isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)):
                report["structural_differences"] += abs(len(a)-len(b))
                for x, y in zip(a, b):
                    walk(x, y)
            elif canonical(a) != canonical(b):
                report["text_differences"] += 1
        walk(left, right)
        reports.append(report)
    if not reports:
        raise ValueError("No inventory files compared.")
    return reports
