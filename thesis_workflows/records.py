"""Immutable input/run provenance and a read-only historical reader."""
from pathlib import Path
from datetime import datetime, timezone
from importlib import metadata
from contextlib import contextmanager
import hashlib
import json
import re
import subprocess


def sha256(path):
    result = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            result.update(chunk)
    return result.hexdigest()


def stamp():
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")


def safe_name(value):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", value):
        raise ValueError("Use a filename-safe run or table name.")
    return value


def write_json(path, value, *, replace=False):
    path = Path(path)
    with path.open("w" if replace else "x", encoding="utf-8") as stream:
        json.dump(value, stream, indent=2, allow_nan=False, default=str)
        stream.write("\n")


def software():
    return {name: metadata.version(name) for name in
            ("premise", "pathways", "bw2data", "numpy", "scipy", "pandas")}


def new_record(profile, settings, *, route):
    run_id = safe_name(settings["tag"]) + "_" + stamp()
    directory = profile.writable(profile.path("run_root") / run_id)
    directory.mkdir(parents=True, exist_ok=False)
    commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=profile.path("repository"), text=True).strip()
    layer = profile.path("repository") / "thesis_workflows"
    files = {p.relative_to(layer).as_posix(): sha256(p) for p in layer.rglob("*")
             if p.is_file() and p.suffix in {".py", ".md"}}
    record = dict(schema_version=1, run_id=run_id, settings=settings, route=route,
                  code_commit=commit, local_layer_sha256=files, versions=software(),
                  status="prepared", paths={"directory": str(directory)}, stages={})
    write_json(directory / "run.json", record)
    return directory / "run.json"


def read_record(path):
    """Reading never updates a record, its catalogue or its caches."""
    return json.loads(Path(path).read_text(encoding="utf-8"))


def save_record(profile, path, record):
    path = profile.writable(path)
    if not path.is_relative_to(profile.path("run_root")):
        raise ValueError("Run records must belong to the new run root.")
    write_json(path, record, replace=True)


def verify_files(fingerprints):
    for filename, digest in fingerprints.items():
        if sha256(filename) != digest:
            raise ValueError(f"Frozen file changed: {Path(filename).name}")


def reopen(profile, record_path):
    """Reopen a completed owned run only after its retained artifacts verify."""
    record_path = Path(record_path).resolve()
    if not record_path.is_relative_to(profile.path("run_root")):
        raise ValueError("Use the read-only history reader for an archived run.")
    record = read_record(record_path)
    if record.get("status") != "completed":
        raise ValueError("Only completed runs can be reused.")
    verify_files(record.get("prepared_fingerprints", {}))
    required = {record["paths"]["package"]: record["package_sha256"],
                record["paths"]["table"]: record["result_table_sha256"]}
    metadata = record.get("result_metadata", {})
    if metadata.get("native_file"):
        required[metadata["native_file"]] = metadata["native_sha256"]
    verify_files(required)
    return record


def catalogue(profile):
    """Rebuild a small owned-run index without modifying any run record."""
    lines = ["# Research runs", "", "| Run | Status | Route | Variant | Cases | Years |", "|---|---|---|---|---|---|"]
    for path in sorted(profile.path("run_root").glob("*/run.json")):
        record = read_record(path); settings = record.get("settings", {})
        lines.append("| " + " | ".join(str(v) for v in (record["run_id"], record["status"], record["route"],
                     settings.get("variant", "inventory build"), ",".join(settings.get("scenarios", [])),
                     ",".join(map(str, settings.get("years", []))))) + " |")
    target = profile.writable(profile.path("results_root")/"RUNS.md")
    target.parent.mkdir(parents=True, exist_ok=True);target.write_text("\n".join(lines)+"\n")
    return target


@contextmanager
def stage(profile, path, name):
    record = read_record(path)
    if record["stages"].get(name, {}).get("status") == "completed":
        raise FileExistsError("Completed stages are immutable; create a new run.")
    record["stages"][name] = {"status": "running", "started": stamp()}
    save_record(profile, path, record)
    try:
        yield record
    except BaseException:
        record["status"] = "failed"
        record["stages"][name]["status"] = "failed"
        save_record(profile, path, record)
        raise
    else:
        record["stages"][name].update(status="completed", finished=stamp())
        save_record(profile, path, record)
