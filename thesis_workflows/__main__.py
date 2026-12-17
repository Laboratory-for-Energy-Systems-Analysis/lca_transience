"""Small CLI; every expensive action is explicit."""
import argparse
import json
from pathlib import Path
from .profile import RuntimeProfile
from .inputs import Selection
from .runner import execute, build_inventory


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", required=True)
    commands = parser.add_subparsers(dest="command", required=True)
    build = commands.add_parser("build-inventory");build.add_argument("version")
    run = commands.add_parser("run")
    run.add_argument("tag");run.add_argument("--manifest", required=True)
    run.add_argument("--route", choices=["runner", "notebook"], default="runner")
    run.add_argument("--variant", default="itom-rebuild-economic")
    run.add_argument("--scenario", choices=["CL", "OCE"], default="CL")
    run.add_argument("--year", type=int, default=2050)
    args = parser.parse_args()
    if args.command == "build-inventory":
        result = build_inventory(args.profile, args.version)
    else:
        selected = Selection(tag=args.tag, manifest=args.manifest, variant=args.variant,
                             scenarios=(args.scenario,), years=(args.year,))
        result = execute(args.profile, selected, route=args.route)
    print(json.dumps(dict(run_id=result["run_id"], status=result["status"], paths=result["paths"]), indent=2))


if __name__ == "__main__":
    main()
