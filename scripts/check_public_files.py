"""Check the Git index, including force-added files. Never print file contents."""
import json
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PRIVATE = re.compile(
    r"(?i)^(?:inventories/.*\.xls[xm]?|.*\.(?:gzip|parquet|log|npz|sqlite|zip)|"
    r"figs/.*\.(?:csv|xlsx|json)|(?:results|pathways_temp|pathways)/.*|"
    r"(?:.*/)?(?:private_keys\.py|[AB]_matrix(?:_index)?\.csv|por_pv_ma\.json|"
    r"missing_classifications\.csv|ecoinvent_312_classification_catalog\.json|"
    r"por_classification_references\.json)|inventories/por_private_inputs.*|"
    r"inventory_sources\.local\.json|(?:private_inputs|prepared_port_inputs)/.*)$"
)


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT)


def main():
    blocked = []
    for name in git("ls-files", "-z").decode().split("\0"):
        if PRIVATE.match(name):
            blocked.append(name)
        elif name.endswith(".ipynb"):
            doc = json.loads(git("show", ":" + name))
            if "widgets" in doc.get("metadata", {}) or any(
                cell.get("outputs") or cell.get("execution_count") is not None
                for cell in doc["cells"]
            ):
                blocked.append(name)
    if blocked:
        raise SystemExit("Review private files or clear notebook outputs:\n" + "\n".join(blocked))
    print("No known restricted paths or saved notebook outputs in the index.")


if __name__ == "__main__":
    main()
