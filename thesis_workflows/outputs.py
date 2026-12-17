"""Small research reports/catalogues; external packages are never copied here."""
from pathlib import Path
from .records import safe_name, stamp, sha256, write_json


def publish(profile, task, tables, *, checks, findings=(), mode="data"):
    if mode not in {"none", "data", "report"}:
        raise ValueError("Select none, data or report.")
    if not checks or not all(check.get("passed") is True for check in checks):
        raise ValueError("Analysis export requires passed verification checks.")
    destination = profile.writable(profile.path("results_root")/(safe_name(task)+"_"+stamp()))
    destination.mkdir(parents=True, exist_ok=False)
    artifacts = {}
    if mode != "none":
        for name, table in tables.items():
            path = destination/(safe_name(name)+".csv")
            table.to_csv(path, index=False);artifacts[path.name] = sha256(path)
    if mode == "report":
        report = destination/"report.md"
        report.write_text("# "+task+"\n\n"+"\n\n".join(findings)+"\n")
        artifacts[report.name] = sha256(report)
    write_json(destination/"analysis.json", dict(task=task, checks=checks, mode=mode,
               status="preview" if mode=="none" else "completed", artifacts=artifacts))
    catalogue = profile.path("results_root")/"INDEX.md"
    entries = sorted(profile.path("results_root").glob("*/analysis.json"))
    catalogue.write_text("# Research analyses\n\n"+"\n".join(
        f"- [{path.parent.name}]({path.parent.name}/analysis.json)" for path in entries)+"\n")
    return destination
