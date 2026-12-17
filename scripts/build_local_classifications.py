"""Generate local classification files from a trusted Brightway 3.12 cut-off project."""
import argparse
import json
import pickle
import sqlite3
from collections import defaultdict
from datetime import date
from pathlib import Path

import yaml

CONFIG = Path(__file__).resolve().parents[1] / "configuration_file"
FIELDS = ("name", "reference product", "unit")
SYSTEMS = ("CPC", "ISIC rev.4 ecoinvent")
DATABASE = "ecoinvent-3.12-cutoff"


def catalogue(activities):
    groups = defaultdict(list)
    for activity in activities:
        groups[tuple(activity[k] for k in FIELDS)].append((activity["location"], activity.get("classifications") or ()))
    datasets, ambiguities = [], []
    for identity, rows in sorted(groups.items()):
        record = dict(zip(FIELDS, identity))
        agreed, conflicts, counts = {}, {}, {}
        for system in SYSTEMS:
            values = [v for _, pairs in rows for k, v in pairs
                      if k == system and v and v.strip()]
            if len(set(values)) == 1:
                agreed[system] = values[0]
                counts[system] = len(values)
            elif values:
                conflicts[system] = sorted(set(values))
        if conflicts:
            ambiguities.append(dict(record, ambiguous_systems=conflicts))
        if agreed:
            datasets.append(dict(record, classifications=agreed,
                                 source_locations=sorted({location for location, _ in rows}),
                                 source_dataset_count=len(rows),
                                 classification_source_record_counts=counts))
    return datasets, ambiguities


def build(db, output):
    # Brightway stores pickled activity metadata. Only open your own trusted database.
    connection = sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        cursor = connection.execute('SELECT data FROM activitydataset WHERE "database" = ?', (DATABASE,))
        datasets, conflicts = catalogue(pickle.loads(data) for data, in cursor)
    finally:
        connection.close()
    if not datasets:
        raise ValueError(f"No classifications found for {DATABASE} in {db}")
    rules = yaml.safe_load((CONFIG / "por_classifications.yaml").read_text(encoding="utf-8"))
    wanted = {(ref["name"], ref["ref_product"], ref["unit"])
              for rule in rules["rules"] if (ref := rule.get("reference"))}
    # Preserve the original 14 reviewed PoR references. Ammonia uses the full catalogue.
    selected = [d for d in datasets if d["name"] != "market for ammonia, anhydrous, liquid"
                and tuple(d[k] for k in FIELDS) in wanted]
    output.mkdir(parents=True, exist_ok=True)
    for name, rows in [("ecoinvent_312_classification_catalog", datasets),
                       ("por_classification_references", selected)]:
        content = dict(schema_version=1, source_inventory_version="3.12",
                       source_catalog_name=DATABASE, verification_date=date.today().isoformat(),
                       datasets=rows)
        if rows is datasets:
            content["ambiguities"] = conflicts
        path = output / (name + ".json")
        temp = path.with_suffix(".json.tmp")
        temp.write_text(json.dumps(content, ensure_ascii=False), encoding="utf-8")
        temp.replace(path)
        print(f"{path.name}  {len(rows)} identities")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-db", required=True, type=Path,
                        help="Trusted Brightway project lci/databases.db")
    parser.add_argument("--output", type=Path, default=CONFIG)
    args = parser.parse_args()
    build(args.project_db, args.output)
