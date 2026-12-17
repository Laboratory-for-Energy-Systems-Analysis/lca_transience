"""Read old records without opening their projects or publishing into history."""
from pathlib import Path
import json
import pandas as pd

from .records import sha256, safe_name, verify_files


def read_history(profile, run_id):
    safe_name(run_id)
    for root in profile.data.get("history_roots", []):
        for relative in ("results/_internal/runs", "results/runs"):
            path = Path(root)/relative/run_id/"run.json"
            if path.is_file():
                record = json.loads(path.read_text())
                verify_files(record.get("frozen_sha256", {}))
                package = Path(record["paths"]["package"])
                if sha256(package) != record["package_sha256"]:
                    raise ValueError("Historical package changed.")
                return record
    raise FileNotFoundError("Historical run not found in declared read-only roots.")


def read_reference(profile):
    """Preserve actual recorded LCIA release, including hypothetical unit roots."""
    from lca_transience.core.lcia_configuration import LciaSelection
    reference = profile.data["reference_result"]
    metadata = json.loads(Path(reference["metadata"]).read_text())
    catalogue = LciaSelection.load()
    catalogue.check_provenance(metadata)
    if sha256(reference["package"]) != metadata["datapackage_sha256"]:
        raise ValueError("Reference package fingerprint mismatch.")
    table = pd.read_csv(reference["table"])
    table["variable"] = "EXT - 1 - " + table["product"]
    table["impact_category"] = table["method"]
    table["value"] = table["native_per_kg"].fillna(table["independent_per_kg"])
    table["basis"] = table["native_per_kg"].notna().map({True: "native per kg", False: "verified hypothetical per kg"})
    scope = metadata["scope"]
    if len(scope["year"]) != 1 or len(scope["scenario"]) != 1:
        raise ValueError("A flat reference table needs one explicitly recorded case.")
    table["year"], table["scenario"] = scope["year"][0], scope["scenario"][0]
    return table, metadata
