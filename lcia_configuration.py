"""One LCIA release for calculation, units, provenance and matrix diagnostics.

Importing this module does not import Pathways or open a Brightway project.
Inventory versions are independent of the selected characterisation release.
"""
from dataclasses import dataclass
from contextlib import contextmanager
from functools import wraps
from hashlib import sha256
from importlib import metadata
import json
from pathlib import Path
from threading import RLock

_NATIVE_CATALOGUE_LOCK = RLock()


def validate_version(version):
    if version not in ("3.11", "3.12"):
        raise ValueError(f"Unsupported LCIA ecoinvent version: {version!r}; select '3.11' or '3.12'.")
    return version


def recorded_version(record):
    """Preserve old results; never reinterpret a recorded 3.11 run as 3.12."""
    candidates = [section.get("lcia_ecoinvent_version") for section in (
        record, record.get("settings", {}), record.get("background", {}),
        record.get("result_metadata", {}))]
    versions = {validate_version(value) for value in candidates if value is not None}
    if len(versions) > 1:
        raise ValueError("Conflicting LCIA versions in settings, run or result metadata.")
    if not versions:
        raise ValueError("LCIA version is not recorded; supply the original result manifest.")
    return versions.pop()


def context_version(context):
    record = context.get("record", context)
    try:
        return recorded_version(record)
    except ValueError:
        # Historical contexts predate embedded result metadata.
        if any(s.get("lcia_ecoinvent_version") is not None for s in (
                record, record.get("settings", {}), record.get("background", {}),
                record.get("result_metadata", {}))):
            raise
        path = context.get("result_path") or (context.get("result_base", "") + ".gzip")
        manifest = Path(str(path) + ".manifest.json")
        if manifest.is_file():
            return recorded_version(json.loads(manifest.read_text()))
        raise ValueError("LCIA version is not recorded; supply the original result manifest.")


@dataclass(frozen=True)
class LciaCatalogue:
    version: str
    path: Path
    entries: dict
    digest: str

    @classmethod
    def load(cls, version=None):
        if version is None:
            from config import LCIA_ECOINVENT_VERSION
            version = LCIA_ECOINVENT_VERSION
        validate_version(version)
        relative = f"pathways/data/lcia_ei{version.replace('.', '')}.json"
        path = Path(metadata.distribution("pathways").locate_file(relative))
        payload = path.read_bytes()
        entries = {" - ".join(item["name"]): item for item in json.loads(payload)}
        return cls(version, path, entries, sha256(payload).hexdigest())

    def require_methods(self, methods):
        missing = set(methods) - self.entries.keys()
        if missing:
            raise ValueError(f"LCIA {self.version} methods unavailable: {sorted(missing)}")
        return self

    def units(self, methods):
        self.require_methods(methods)
        return {method: self.entries[method]["unit"] for method in methods}

    def provenance(self):
        return {"lcia_ecoinvent_version": self.version,
                "lcia_catalogue_path": str(self.path),
                "lcia_catalogue_sha256": self.digest}

    def check_provenance(self, record):
        if recorded_version(record) != self.version:
            raise ValueError("LCIA catalogue version does not match the recorded calculation.")
        for section in (record, record.get("background", {}), record.get("result_metadata", {})):
            expected = section.get("lcia_catalogue_sha256")
            if expected is not None and expected != self.digest:
                raise ValueError("LCIA catalogue fingerprint changed since calculation.")
        for name, item in record.get("environment_fingerprints", {}).items():
            if name == f"pathways/data/{self.path.name}" and item["sha256"] != self.digest:
                raise ValueError("LCIA catalogue fingerprint changed since run preparation.")
        return self


def validate_supplementary(methods):
    if not isinstance(methods, dict):
        raise ValueError("Supplementary LCIA methods must map exact method names to catalogue versions.")
    for method, version in methods.items():
        if not isinstance(method, str) or not method.strip():
            raise ValueError("Supplementary LCIA method names must be nonempty strings.")
        validate_version(version)
    return dict(methods)


def recorded_supplementary(record):
    """An old record without this setting uses only its recorded main catalogue."""
    candidates = [validate_supplementary(section["lcia_supplementary_methods"])
                  for section in (record, record.get("settings", {}),
                                  record.get("background", {}), record.get("result_metadata", {}))
                  if "lcia_supplementary_methods" in section]
    if candidates and any(value != candidates[0] for value in candidates[1:]):
        raise ValueError("Conflicting supplementary LCIA method declarations in the run/result.")
    return candidates[0] if candidates else {}


@dataclass(frozen=True)
class LciaSelection:
    """Main catalogue plus explicitly named methods from supplementary catalogues.

    Factors are never substituted by name similarity or another release. Native
    integration is instance-bound and restores the installed loader afterwards.
    No installed file, factor value or Brightway method is changed.
    """
    main: LciaCatalogue
    supplementary: dict
    catalogues: dict

    @classmethod
    def load(cls, version=None, supplementary_methods=None):
        if supplementary_methods is None:
            from config import LCIA_SUPPLEMENTARY_METHODS
            supplementary_methods = LCIA_SUPPLEMENTARY_METHODS
        supplementary = validate_supplementary(supplementary_methods)
        main = LciaCatalogue.load(version)
        catalogues = {main.version: main}
        for source in sorted(set(supplementary.values()) - catalogues.keys()):
            catalogues[source] = LciaCatalogue.load(source)
        selection = cls(main, supplementary, catalogues)
        selection.require_methods(supplementary)
        return selection

    @classmethod
    def from_record(cls, record):
        return cls.load(recorded_version(record), recorded_supplementary(record)).check_provenance(record)

    @classmethod
    def from_context(cls, context):
        record = context.get("record", context)
        if any(s.get("lcia_ecoinvent_version") is not None for s in (
                record, record.get("settings", {}), record.get("background", {}),
                record.get("result_metadata", {}))):
            return cls.from_record(record)
        path = context.get("result_path") or (context.get("result_base", "") + ".gzip")
        manifest = json.loads(Path(str(path) + ".manifest.json").read_text())
        return cls.from_record(manifest)

    @property
    def version(self):
        return self.main.version

    @property
    def path(self):
        return self.main.path

    @property
    def digest(self):
        """Legacy main-catalogue digest; use fingerprint for a combined selection."""
        return self.main.digest

    @property
    def entries(self):
        entries = dict(self.main.entries)
        for method, source in self.supplementary.items():
            entries[method] = self.catalogues[source].entries[method]
        return entries

    @property
    def fingerprint(self):
        value = {"main": self.version, "supplementary": self.supplementary,
                 "catalogues": {version: cat.digest for version, cat in self.catalogues.items()}}
        return sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()

    def require_methods(self, methods):
        for method in methods:
            source = self.supplementary.get(method, self.version)
            self.catalogues[source].require_methods([method])
        return self

    def units(self, methods):
        self.require_methods(methods)
        return {method: self.catalogues[self.supplementary.get(method, self.version)].entries[method]["unit"]
                for method in methods}

    def method_versions(self, methods):
        self.require_methods(methods)
        return {method: self.supplementary.get(method, self.version) for method in methods}

    def provenance(self):
        return {**self.main.provenance(), "lcia_supplementary_methods": dict(self.supplementary),
                "lcia_catalogues": {version: {"path": str(cat.path), "sha256": cat.digest}
                                    for version, cat in self.catalogues.items()},
                "lcia_selection_sha256": self.fingerprint}

    def check_provenance(self, record):
        self.main.check_provenance(record)
        if recorded_supplementary(record) != self.supplementary:
            raise ValueError("Supplementary LCIA declarations do not match this selection.")
        for section in (record, record.get("background", {}), record.get("result_metadata", {})):
            fingerprint = section.get("lcia_selection_sha256")
            if fingerprint is not None and fingerprint != self.fingerprint:
                raise ValueError("LCIA selection fingerprint changed since calculation.")
            for version, declared in section.get("lcia_catalogues", {}).items():
                if version not in self.catalogues or declared["sha256"] != self.catalogues[version].digest:
                    raise ValueError("LCIA catalogue fingerprint changed since calculation.")
        for version, cat in self.catalogues.items():
            declared = record.get("environment_fingerprints", {}).get(f"pathways/data/{cat.path.name}")
            if declared is not None and declared["sha256"] != cat.digest:
                raise ValueError("LCIA catalogue fingerprint changed since run preparation.")
        return self

    @contextmanager
    def pathways_catalogues(self):
        """Temporarily supply the declared entries to native Pathways LCIA code."""
        import pathways.lcia as native
        if not callable(getattr(native, "_load_lcia_data", None)):
            raise RuntimeError("Installed Pathways lacks the supported LCIA catalogue loader.")
        with _NATIVE_CATALOGUE_LOCK:
            original = native._load_lcia_data

            def load(version):
                if version != self.version:
                    raise ValueError("Native Pathways requested a different main LCIA release.")
                return list(self.entries.values())

            native._load_lcia_data = load
            try:
                yield
            finally:
                native._load_lcia_data = original

    def configure_pathways(self, pathways):
        """Bind this selection to one native instance; mixed LCIA runs serially."""
        if pathways.ei_version != self.version:
            raise ValueError("Pathways selected a different main LCIA catalogue.")
        original = pathways.calculate
        while getattr(original, "__por_lcia_selection__", False):
            original = original.__wrapped__

        @wraps(original)
        def calculate(*args, **kwargs):
            methods = kwargs.get("methods", args[0] if args else None)
            if methods:
                self.require_methods(methods)
            if len(self.catalogues) > 1:
                if kwargs.get("multiprocessing", True) or kwargs.get("postprocess_multiprocessing", False):
                    raise ValueError("Mixed LCIA catalogues require multiprocessing=False and postprocess_multiprocessing=False.")
                with self.pathways_catalogues():
                    return original(*args, **kwargs)
            return original(*args, **kwargs)

        calculate.__por_lcia_selection__ = True
        pathways.calculate = calculate
        pathways.lcia_methods = list(self.entries)
        pathways._por_lcia_selection = self
        return pathways
