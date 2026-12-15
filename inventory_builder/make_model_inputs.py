"""Build a new private model-input folder and its source/checksum manifest.

Usage: python inventory_builder/make_model_inputs.py <inventory version> <private output root> [--ref <reference workbook>] [--yaml <reference YAML>]
Default variants: itom-rebuild-energy and itom-rebuild-economic.
Writes <out root>/<inventory version>/: per variant lci_<variant>_standalone.xlsx, lci_<variant>_merged.xlsx, config_<variant>.yaml,
yaml_changes_<variant>.txt, export_check_<variant>.csv; plus README.txt and manifest.json (read by the model notebook; never edit by hand).
Generated files contain private inventory data and must not be committed.
"""
import sys, json, hashlib, subprocess, re, shutil, os
from pathlib import Path
from datetime import datetime
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from mapping import PRIVATE_ROOT


def reference_paths(options, repo_root):
    """Resolve defaults and explicit overrides before changing child-process cwd."""
    defaults = {"--ref": repo_root / "inventories/lci-itom_por.xlsx",
                "--yaml": repo_root / "configuration_file/config_itom_por.yaml"}
    return {name: str(Path(options.get(name, default)).expanduser().resolve(strict=True))
            for name, default in defaults.items()}


def copy_steam_reference(private_root, output):
    """Start a new version folder with an unchanged verified steam reference."""
    source = private_root / "inventories/reference_inputs/steam_native_reference.json"
    if not source.is_file():
        raise FileNotFoundError("Missing native-steam reference: " + str(source))
    before = hashlib.sha256(source.read_bytes()).hexdigest()
    output.mkdir(parents=True, exist_ok=False)
    target = output / "steam_native_reference.json"
    shutil.copyfile(source, target)
    if hashlib.sha256(target.read_bytes()).hexdigest() != before or hashlib.sha256(source.read_bytes()).hexdigest() != before:
        raise ValueError("Native-steam reference changed during the build; prepare a fresh build.")
    return target


opt = {a: sys.argv[i + 2] for i, a in enumerate(sys.argv[1:]) if a.startswith("--")}
args = [a for a in sys.argv[1:] if not a.startswith("--") and a not in opt.values()]
opt.update(reference_paths(opt, HERE.parent))
INV, ROOT = args[0], Path(args[1]).expanduser().resolve()
assert re.fullmatch(r"inv\d{4}-\d{2}-\d{2}[a-z]?", INV), "inventory version: invYYYY-MM-DD with at most one lowercase suffix letter"
OUT = ROOT / INV
assert not OUT.exists(), f"{OUT} exists: completed versions are never overwritten (use a/b suffix)"
native_steam = copy_steam_reference(PRIVATE_ROOT, OUT)

LOOP_DIR = Path(opt["--loop-dir"]).expanduser().resolve() if "--loop-dir" in opt else PRIVATE_ROOT / "inventories/loop_results"  # --loop-dir: test builds only
LOOP = {"itom2026": LOOP_DIR / "loop_results_current.xlsx", "greenfeed": LOOP_DIR / "loop_results_greenfeed.xlsx"}
# 7 Nov (supervisor 6 Nov; author D1-D13): no credits; steam, HT heat and electricity are co-products; two allocation sets (energy, economic)
REB = "ITOM rebuild inventories: stage-based MTO, MTA and methanol synthesis; FB gasification, pyrolysis and cracker-HFO gasifier as suppliers of the PoR syngas pool (three component markets)."
VARIANTS = {  # variant: (data version, allocation, extra export options, description)
    "itom-rebuild-mass": ("itom2026", "mass", [], REB + " Earlier allocation method (mass for MTO/MTA, energy for syngas producers) with steam, heat and electricity credits."),
    "itom-rebuild-energy": ("itom2026", "energy", [], REB + " Energy allocation."),
    "itom-rebuild-economic": ("itom2026", "economic", [], REB + " Economic allocation (2025 prices)."),
    "partial-mtomta": ("itom2026", "energy", [], "Decomposition step: our MTO, MTA and methanol-synthesis blocks only; syngas from the commodity proxies "
                                                 "(no PoR syngas pool; the waste-conversion blocks are in the workbook but unused). Energy allocation."),
    "sens-greenfeed": ("greenfeed", "energy", [], "Sensitivity: as the ITOM rebuild (energy allocation), with the older ITOM data version (scenario factors; = public data, Zenodo 15773104)."),
    "decomp-m2-steam-only": ("itom2026", "energy", ["--pretreatment", "off"], REB + " Decomposition of M2 (17 Nov): all-port steam market, WITHOUT shredding and waste transport. Energy allocation."),
    "decomp-m2-pretreatment-only": ("itom2026", "energy", ["--steam-market", "own"], REB + " Decomposition of M2 (17 Nov): shredding and waste transport, steam market for our activities only (as inv2026-11-11e/12). Energy allocation."),
    "decomp-m3-only": ("itom2026", "energy", ["--toluene-h2", "free"], REB + " Decomposition (19 Nov): M3 inventory upgrades, toluene-extraction hydrogen burden-free as before. Energy allocation."),
    "decomp-toluene-h2-only": ("itom2026", "energy", ["--m3", "off"], REB + " Decomposition (19 Nov): toluene-extraction hydrogen from the generic market, without the M3 upgrades. Energy allocation."),
    "sens-outside-steam-rer": ("itom2026", "energy", ["--outside-steam", "rer"], REB + " Sensitivity (18 Nov): outside steam supplier of the port steam market = ecoinvent RER 'market for heat, from steam, in chemical industry' (as inv2026-11-17a). Energy allocation."),
    "sens-ht-heat-zero": ("itom2026", "energy", ["--ht-heat-weight", "zero"], REB + " Sensitivity (20 Nov): high-temperature heat co-products get zero allocation weight; the burden stays with the other outputs. Energy allocation."),
    "sens-liquid-o2": ("itom2026", "energy", ["--o2", "liquid"], "Sensitivity: as the ITOM rebuild (energy allocation), with the liquid-oxygen market instead of on-site gaseous oxygen."),
}

# 10 Nov (author): version thread V0 -> V1 (mass) -> V2 (energy, economic); other variants only on request: --variants a,b,c
SEL = opt.get("--variants", "itom-rebuild-energy,itom-rebuild-economic").split(",")  # 12 Nov: mass set dropped
assert all(v in VARIANTS for v in SEL), SEL
VARIANTS = {v: VARIANTS[v] for v in SEL}

def sha(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()

for var, (data, alloc, xo, _) in VARIANTS.items():
    cmd = [sys.executable, str(HERE / "export_blocks.py"), str(LOOP[data]), data, str(OUT),
           "--ref", opt["--ref"], "--yaml", opt["--yaml"], "--inv", INV, "--variant", var, "--alloc", alloc] + xo
    r = subprocess.run(cmd, cwd=HERE, capture_output=True, text=True,
                       env={**os.environ, "POR_PRIVATE_INPUTS": str(PRIVATE_ROOT)})
    print(f"--- {var}: exit {r.returncode}")
    if r.returncode:
        print(r.stdout[-2000:], r.stderr[-3000:])
        sys.exit(1)

files = sorted(p.name for p in OUT.iterdir() if p.is_file())
manifest = {
    "inventory_version": INV,
    "built": datetime.now(ZoneInfo("Europe/Zurich")).strftime("%Y-%m-%d %H:%M %Z"),
    "status": "AI-built from the author-verified stage workbooks (3 Nov 2026); generated files, do not edit by hand",
    "stamp_format": "Build <inventory version> · data <data version> · variant <experiment> · <allocation> allocation",
    "variants": {var: {"data": data, "allocation": alloc, "description": desc,
                       "workbook_merged": f"lci_{var}_merged.xlsx", "workbook_standalone": f"lci_{var}_standalone.xlsx",
                       "yaml": f"config_{var}.yaml"} for var, (data, alloc, xo, desc) in VARIANTS.items()},
    "reference_workbook_sha256": sha(opt["--ref"]),
    "reference_yaml_sha256": sha(opt["--yaml"]),
    "native_steam_reference": native_steam.name,
    "checksums": {f: sha(OUT / f) for f in files},
    "sources": {
        "reference_workbook": opt["--ref"], "reference_yaml": opt["--yaml"], "reference_origin": "lca_transience repository (reference inventories)",
        "loop_results": {k: {"file": v.name, "sha256": sha(v)} for k, v in LOOP.items()},
        "lca_additions": {"file": "inventories/source/lca_additions.xlsx", "sha256": sha(PRIVATE_ROOT / "inventories/source/lca_additions.xlsx")},
        "scripts": {s: (sha(HERE / s) if (HERE / s).exists() else "private (not in the public repository)") for s in ("build_templates.py", "solve_loop.py", "export_blocks.py", "mapping.py", "alloc_data.py", "make_model_inputs.py")},
        "itom_citation": "ITOM data cited only as Zenodo 15773104 and 15342220",
    },
    "confidentiality": "Derived from unpublished ITOM data: do not commit, push or upload.",
}
(OUT / "manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")

(OUT / "README.txt").write_text(f"""Model inputs {INV} for lca_transience (thesis, stage-based ITOM inventories). Built {manifest['built']}.
Derived from unpublished ITOM data: do NOT commit, push or upload.

manifest.json lists the variants, their data version, file names and SHA-256 checksums; the model notebook reads it (do not edit by hand).
Per variant <v>:
  lci_<v>_merged.xlsx      reference lci-itom_por.xlsx (saved values) + our activities: the import source
  lci_<v>_standalone.xlsx  our activities only (provenance, diagnostics)
  config_<v>.yaml          reference config_itom_por.yaml with our blocks swapped in (MTA ethylene split by mode)
  yaml_changes_<v>.txt     all YAML changes against the reference file; export_check_<v>.csv: our per-kg exchanges next to the reference blocks
  steam_market_<v>.json    port steam market: listed buyers (relinking and shares), own steam producers with yields, outside supplier (17 Nov)
Every own activity comment and each YAML starts with: {manifest['stamp_format']}.
The reference blocks in the merged workbook carry no stamp; reference_workbook_sha256 in the manifest identifies the reference workbook used for the merge.

Variants:
""" + "".join(f"  {v} ({d}, {a} allocation): {t}\n" for v, (d, a, x, t) in VARIANTS.items()), encoding="utf-8")
print("wrote", OUT, len(files) + 2, "files")
