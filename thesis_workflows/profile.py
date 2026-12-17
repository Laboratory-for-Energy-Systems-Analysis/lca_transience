"""External machine settings and guarded output locations; no import side effects."""
from dataclasses import dataclass
from pathlib import Path
import json
import os
import sys


def canonical(value):
    return Path(value).expanduser().resolve()


def contains(parent, child):
    return canonical(child).is_relative_to(canonical(parent))


@dataclass(frozen=True)
class RuntimeProfile:
    data: dict

    @classmethod
    def load(cls, path=None):
        selected = path or os.environ.get("THESIS_RUNTIME_PROFILE")
        if not selected:
            raise ValueError("Set THESIS_RUNTIME_PROFILE to an external runtime JSON file.")
        source = canonical(selected)
        result = cls(json.loads(source.read_text(encoding="utf-8")))
        result.validate()
        if contains(result.path("repository"), source):
            raise ValueError("The runtime profile must be outside the repository.")
        return result

    def path(self, key):
        return canonical(self.data[key])

    def validate(self):
        paths = ("repository", "private_inputs", "reference_workbook", "brightway_root",
                 "cache_root", "scratch_root", "package_root", "inventory_root", "run_root",
                 "results_root", "premise_key_file")
        missing = set(paths + ("project_name", "scenario_inputs", "methods", "products")) - self.data.keys()
        if missing:
            raise ValueError(f"Missing runtime settings: {sorted(missing)}")
        if set(self.data["scenario_inputs"]) != {"CL", "OCE"}:
            raise ValueError("The runtime profile requires both CL and OCE workbooks.")
        if not self.data["project_name"] or self.data["project_name"] == "por":
            raise ValueError("Select a dedicated new research project, not por.")
        for key in paths:
            if not Path(self.data[key]).expanduser().is_absolute():
                raise ValueError(f"Runtime path must be absolute: {key}")
        for key in ("brightway_root", "cache_root", "scratch_root", "package_root", "inventory_root", "run_root"):
            path = self.path(key)
            if "Dropbox" in path.parts or contains(self.path("repository"), path):
                raise ValueError(f"Heavy runtime storage must be external: {key}")
        if "Dropbox" in self.path("premise_key_file").parts:
            raise ValueError("The credential module must remain outside Dropbox.")
        for key in ("private_inputs", "reference_workbook", "premise_key_file"):
            if not self.path(key).exists():
                raise FileNotFoundError(f"Missing runtime input: {key}")
        for root in self.data.get("history_roots", []):
            for key in ("brightway_root", "cache_root", "scratch_root", "package_root", "inventory_root", "run_root", "results_root"):
                if contains(root, self.path(key)):
                    raise ValueError("Outputs must not be inside a read-only history root.")
        if len(set(self.data["methods"])) != len(self.data["methods"]) or not self.data["methods"]:
            raise ValueError("Select explicit, unique LCIA methods.")
        return self

    def writable(self, path):
        value = canonical(path)
        if contains(self.path("private_inputs"), value):
            raise ValueError("Private source inputs are read-only.")
        if any(contains(root, value) for root in self.data.get("history_roots", [])):
            raise ValueError("Historical inputs and results are read-only.")
        allowed = ("scratch_root", "package_root", "inventory_root", "run_root", "results_root")
        if not any(contains(self.path(key), value) for key in allowed):
            raise ValueError("Output is outside the declared runtime roots.")
        return value

    def activate(self, scratch):
        """Call in an isolated worker before importing premise or Brightway."""
        if any(name.split(".")[0] in {"premise", "pathways", "bw2data"} for name in sys.modules):
            raise RuntimeError("Activate the research runtime before importing model libraries.")
        scratch = self.writable(scratch)
        scratch.mkdir(parents=True, exist_ok=False)
        for key in ("brightway_root", "cache_root", "package_root", "inventory_root", "run_root", "results_root"):
            self.path(key).mkdir(parents=True, exist_ok=True)
        if not (self.path("brightway_root") / "projects.db").exists():
            raise ValueError("The new Brightway root must already contain the prepared project.")
        os.environ["BRIGHTWAY2_DIR"] = str(self.path("brightway_root"))
        os.environ["POR_PRIVATE_INPUTS"] = str(self.path("private_inputs"))
        os.environ["MPLCONFIGDIR"] = str(self.path("cache_root") / "matplotlib")
        os.environ["NUMBA_CACHE_DIR"] = str(self.path("cache_root") / "numba")
        sys.dont_write_bytecode = True
        settings = {"USER_DATA_BASE_DIR": str(self.path("cache_root")),
                    "DIR_CACHED_DB": str(self.path("cache_root") / "cache"),
                    "USER_LOGS_DIR": str(scratch / "logs"), "STATS_DIR": str(scratch / "stats")}
        (scratch / "variables.yaml").write_text(json.dumps(settings), encoding="utf-8")
        os.chdir(scratch)
        return scratch
