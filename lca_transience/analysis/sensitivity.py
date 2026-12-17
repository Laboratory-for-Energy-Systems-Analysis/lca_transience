"""Read-only matrix sensitivities on explicitly pinned Pathways packages.

No Brightway project, inventory builder or background model is opened here.
Factors use each method's declared catalogue; changed matrices are copies.
Private inventories, prices, volumes and filesystem settings are runtime inputs.
"""
from pathlib import Path
import io
import json
import zipfile
import numpy as np
import pandas as pd
import yaml
from scipy import sparse
from scipy.sparse.linalg import splu
import hashlib
import re
import gc


def sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()
from dataclasses import dataclass

IDENTITY = ["name", "reference product", "unit", "location"]
RTOL, ATOL = 1e-6, 1e-7
LINEAR_BACKWARD_TOL = 1e-10
MAX_LINEAR_REFINEMENTS = 2
MAX_ROW_BALANCE_SWEEPS = 32


def _require_close(actual, expected, label):
    if not np.all(np.isfinite(actual)) or not np.all(np.isfinite(expected)) or not np.allclose(
            actual, expected, rtol=RTOL, atol=ATOL):
        raise ValueError(f"{label} does not reconcile; stop interpretation and inspect inputs/signs.")

def _require_linear_solution(matrix, solution, rhs, label):
    """Check each equation relative to its own arithmetic scale.

    Componentwise backward error is |M x - b| / (|M| |x| + |b|).
    Unlike an absolute test on M x and b, this handles cancellation and mixed
    activity units without allowing a large row/method to mask another row.
    This checks the linear solve, not the accuracy of final impact scores.
    """
    x, b = np.asarray(solution, dtype=float), np.asarray(rhs, dtype=float)
    if x.ndim == 1:
        x = x[:, None]
    if b.ndim == 1:
        b = b[:, None]
    if x.ndim != 2 or b.ndim != 2 or x.shape[1] != b.shape[1] or matrix.shape != (b.shape[0], x.shape[0]):
        raise ValueError(f"{label}: incompatible linear-system dimensions.")
    if not np.isfinite(x).all() or not np.isfinite(b).all():
        raise ValueError(f"{label}: non-finite solution or right-hand side.")
    residual = np.abs(matrix @ x - b)
    scale = abs(matrix) @ np.abs(x) + np.abs(b)
    if not np.isfinite(residual).all() or not np.isfinite(scale).all():
        raise ValueError(f"{label}: non-finite residual or arithmetic scale.")
    error = np.divide(residual, scale, out=np.zeros_like(residual), where=scale != 0)
    error[(scale == 0) & (residual != 0)] = np.inf
    maximum = error.max(axis=0)
    if (maximum > LINEAR_BACKWARD_TOL).any():
        raise ValueError(f"{label} failed the scaled linear-solve check: maximum backward error "
                         f"{maximum.max():.3g} exceeds {LINEAR_BACKWARD_TOL:.1g}. "
                         "Stop interpretation; scores were not accepted.")
    return [{"check": label, "rhs_column": i, "max_absolute_residual": float(residual[:, i].max()),
             "max_componentwise_backward_error": float(value),
             "tolerance": LINEAR_BACKWARD_TOL, "passed": True}
            for i, value in enumerate(maximum)]

def _reachable_unknowns(matrix, rhs):
    """Unknowns unreachable from nonzero RHS entries are exactly zero.

    For M x = b, x_i can depend on x_j when M[i,j] is nonzero, so traverse
    columns to rows. Keep every reachable value, however small; this is not a
    magnitude cutoff. Invertibility gives zero on the remaining homogeneous
    block. This also preserves valid cycles reachable from the demand.
    """
    b = np.asarray(rhs)
    if b.ndim == 1:
        b = b[:, None]
    graph = matrix.T.tocsr(copy=True)
    graph.eliminate_zeros()
    active = np.zeros(b.shape, dtype=bool)
    for column in range(b.shape[1]):
        queue = np.flatnonzero(b[:, column]).tolist()
        active[queue, column] = True
        for node in queue:
            neighbours = graph.indices[graph.indptr[node]:graph.indptr[node + 1]]
            new = neighbours[~active[neighbours, column]]
            active[new, column] = True
            queue.extend(new.tolist())
    return active

def _solve_refined(lu, matrix, rhs, label, *, trans="N"):
    """Enforce structural zeros and refine residuals without weakening checks."""
    b = np.asarray(rhs, dtype=float)
    vector = b.ndim == 1
    if vector:
        b = b[:, None]
    if b.ndim != 2 or not np.isfinite(b).all():
        raise ValueError(f"{label}: invalid right-hand side.")
    active = _reachable_unknowns(matrix, b)
    candidate = np.asarray(lu.solve(b, trans=trans))
    for step in range(MAX_LINEAR_REFINEMENTS + 1):
        if not np.isfinite(candidate).all():
            raise ValueError(f"{label}: non-finite solution.")
        candidate[~active] = 0.0
        try:
            checks = _require_linear_solution(matrix, candidate, b, label)
        except ValueError as error:
            if step == MAX_LINEAR_REFINEMENTS:
                last_error = error
                break
            candidate += lu.solve(b - matrix @ candidate, trans=trans)
        else:
            for item in checks:
                item["refinement_steps"] = step
                item["row_balance_sweeps"] = 0
                item["structural_zero_count"] = int((~active[:, item["rhs_column"]]).sum())
            return (candidate[:, 0] if vector else candidate), checks
    # LU correction can leave relative errors on tiny, connected supply rows.
    # Correct only failed equations using their actual diagonal. Recheck the
    # entire system after each sweep, preserving small real flows and cycles.
    diagonal = np.asarray(matrix.diagonal())[:, None]
    for sweep in range(1, MAX_ROW_BALANCE_SWEEPS + 1):
        residual = b - matrix @ candidate
        scale = abs(matrix) @ abs(candidate) + abs(b)
        relative = np.divide(abs(residual), scale, out=np.zeros_like(residual), where=scale != 0)
        eligible = (relative > LINEAR_BACKWARD_TOL) & (diagonal != 0) & active
        if not eligible.any():
            raise last_error
        correction = np.divide(residual, diagonal, out=np.zeros_like(residual), where=diagonal != 0)
        candidate += np.where(eligible, correction, 0)
        candidate[~active] = 0
        if not np.isfinite(candidate).all():
            raise ValueError(f"{label}: non-finite row correction.")
        try:
            checks = _require_linear_solution(matrix, candidate, b, label)
        except ValueError as error:
            last_error = error
        else:
            for item in checks:
                item["refinement_steps"] = MAX_LINEAR_REFINEMENTS
                item["row_balance_sweeps"] = sweep
                item["structural_zero_count"] = int((~active[:, item["rhs_column"]]).sum())
            return (candidate[:, 0] if vector else candidate), checks
    raise last_error

class MatrixCase:
    """One deterministic scenario; factorization happens only on an explicit solve."""
    def __init__(self, A, B, activities, biosphere, factors, methods=(), *,
                 raw_A=None, package_sha256=None, mapping=None):
        self.A, self.B = sparse.csc_matrix(A), sparse.csc_matrix(B)
        self.activities, self.biosphere = activities, biosphere
        self.Q, self.methods = np.asarray(factors, dtype=float), tuple(methods)
        self.raw_A = raw_A
        self._column_rows = raw_A.groupby("activity", sort=False).indices if raw_A is not None else {}
        self._tier_cache = {}
        self.package_sha256, self.mapping = package_sha256, mapping or {}
        n = self.A.shape[0]
        if self.A.shape != (n, n) or self.B.shape != (len(biosphere), n) or self.Q.shape != (len(methods), len(biosphere)):
            raise ValueError("Inconsistent matrix dimensions.")
        if set(activities) != set(range(n)) or set(biosphere) != set(range(len(biosphere))):
            raise ValueError("Matrix indices must be complete and contiguous.")
        if not all(np.isfinite(a).all() for a in (self.A.data, self.B.data, self.Q)):
            raise ValueError("Non-finite matrix data.")
        self._lu = self._scores = None
        self.solver_checks = []
        self._verified_supplies = {}

    def resolve(self, identity):
        matches = [index for index, entry in self.activities.items() if entry == tuple(identity)]
        if len(matches) != 1:
            raise ValueError(f"Expected one matrix activity: {identity}; found {len(matches)}")
        return matches[0]

    def solve_scores(self):
        if self._scores is None:
            if self._lu is None:
                self._lu = splu(self.A)
            self._direct = np.asarray((self.B.T @ self.Q.T).T)
            # One adjoint solve per method gives scores for every supplier.
            candidate, checks = _solve_refined(
                self._lu, self.A.T, self._direct.T, "Adjoint solution", trans="T")
            for item in checks:
                item["method"] = self.methods[item["rhs_column"]]
            self.solver_checks.extend(checks)
            # A failed check must not leave scores that a retry silently accepts.
            self._scores = candidate.T
        return self._scores

    def inputs(self, index):
        if self.raw_A is None:
            column = self.A.getcol(index).tocoo()
            production = float(self.A[index, index])
            entries = [(int(i), -float(v)) for i, v in zip(column.row, column.data) if i != index]
        else:
            column = self.raw_A.iloc[self._column_rows.get(index, [])]
            output = column["product"].eq(index) & ~column["flip"]
            production = float(column.loc[output, "value"].sum())
            entries = [(int(row.product), float(row.value) * (1 if row.flip else -1))
                       for row in column.loc[~output].itertuples()]
        # Waste treatment can have a negative reference coefficient. Keep its
        # sign in both supplier and direct terms; abs() would reverse burdens.
        if not np.isfinite(production) or production == 0:
            raise ValueError(f"Missing nonzero reference production in {self.activities[index]}.")
        return production, entries

    def first_tier(self, index):
        if index in self._tier_cache:
            return self._tier_cache[index].copy()
        scores = self.solve_scores()
        production, entries = self.inputs(index)
        rows = []
        for m, method in enumerate(self.methods):
            rows.append({"method": method, "kind": "direct biosphere", "supplier_index": None,
                         "supplier": "Direct biosphere exchanges", "reference_product": None,
                         "unit": None, "location": None, "amount": None,
                         "contribution": self._direct[m, index] / production})
            for supplier, amount in entries:
                name, product, unit, location = self.activities[supplier]
                rows.append({"method": method, "kind": "supplier", "supplier_index": supplier,
                             "supplier": name, "reference_product": product, "unit": unit,
                             "location": location, "amount": amount / production,
                             "contribution": amount / production * scores[m, supplier]})
        table = pd.DataFrame(rows)
        actual = table.groupby("method")["contribution"].sum().reindex(self.methods).to_numpy()
        _require_close(actual, scores[:, index], "Immediate inputs plus direct biosphere")
        self._tier_cache[index] = table
        return table

    def contributions(self, demand):
        self.solve_scores()
        demand = np.asarray(demand, dtype=float)
        if demand.shape != (self.A.shape[0],) or not np.isfinite(demand).all():
            raise ValueError("Invalid functional demand.")
        nonzero = np.flatnonzero(demand)
        key = tuple(zip(nonzero.tolist(), demand[nonzero].tolist()))
        if key not in self._verified_supplies:
            supply, checks = _solve_refined(self._lu, self.A, demand, "Supply solution")
            self.solver_checks.extend(checks)
            if len(self._verified_supplies) >= 32:
                self._verified_supplies.pop(next(iter(self._verified_supplies)))
            self._verified_supplies[key] = supply
        supply = self._verified_supplies[key]
        physical = np.asarray(self.B @ supply)
        impacts = self.Q * physical[None, :]
        processes = self._direct * supply[None, :]
        total = self._scores @ demand
        _require_close(impacts.sum(axis=1), total, "Elementary-flow contributions")
        _require_close(processes.sum(axis=1), total, "Process contributions")
        return physical, impacts, processes, total

def _indices(archive, path, *, biosphere=False):
    frame = pd.read_csv(io.BytesIO(archive.read(path)), sep=";", keep_default_na=False)
    fields = ["name", "compartment", "subcompartment", "unit"] if biosphere else IDENTITY
    if frame["index"].duplicated().any() or frame.duplicated(fields).any():
        raise ValueError("Duplicate matrix-index identity or index.")
    return {int(row["index"]): tuple(str(row[f]).strip() for f in fields) for _, row in frame.iterrows()}

def _matrix_csv(archive, path, *, technosphere):
    columns = ["index of activity", "index of product", "value", "flip"] if technosphere else [
        "index of activity", "index of biosphere flow", "value"]
    table = pd.read_csv(io.BytesIO(archive.read(path)), sep=";", usecols=columns)
    rename = {columns[0]: "activity", columns[1]: "product" if technosphere else "flow"}
    table = table.rename(columns=rename)
    for field in ("activity", "product" if technosphere else "flow"):
        values = table[field].to_numpy()
        if not np.isfinite(values).all() or (values < 0).any() or not np.equal(values, values.astype(np.int64)).all():
            raise ValueError("Invalid matrix coordinates.")
        table[field] = values.astype(np.int64)
    if technosphere:
        if not table["flip"].isin([0, 1]).all():
            raise ValueError("Invalid technosphere flip flag.")
        table["flip"] = table["flip"].astype(bool)
    return table


def load_case(package, scenario, year, methods, *, selection=None, expected_hash=None, inventory_prefix=None):
    """Read exact package coordinates and independently assemble A, B and Q."""
    from lca_transience.core.lcia_configuration import LciaSelection
    package = Path(package)
    digest = sha256(package)
    if expected_hash is not None and digest != expected_hash:
        raise ValueError("Package checksum mismatch.")
    selection = selection or LciaSelection.load()
    selection.require_methods(methods)
    # Keep backwards compatibility while allowing explicit other IAM prefixes.
    prefix = inventory_prefix or f"inventories/remind/SSP2-PkBudg1000-fc_nz-{scenario}/{year}/"
    with zipfile.ZipFile(package) as archive:
        activities = _indices(archive, prefix + "A_matrix_index.csv")
        biosphere = _indices(archive, prefix + "B_matrix_index.csv", biosphere=True)
        a = _matrix_csv(archive, prefix + "A_matrix.csv", technosphere=True)
        b = _matrix_csv(archive, prefix + "B_matrix.csv", technosphere=False)
        mapping = yaml.safe_load(archive.read("mapping/mapping.yaml"))
    n, k = len(activities), len(biosphere)
    A = sparse.coo_matrix((a.value.to_numpy() * np.where(a.flip, -1, 1),
                           (a["product"], a.activity)), shape=(n, n)).tocsc()
    B = sparse.coo_matrix((b.value, (b.flow, b.activity)), shape=(k, n)).tocsc()
    flow_keys = [biosphere[i][:3] for i in range(k)]
    if len(set(flow_keys)) != len(flow_keys):
        raise ValueError("Ambiguous biosphere names/compartments.")
    Q = np.zeros((len(methods), k))
    for m, method in enumerate(methods):
        factors = {(entry["name"], entry["categories"][0],
                    entry["categories"][1] if len(entry["categories"]) > 1 else "unspecified"):
                   float(entry["amount"]) for entry in selection.entries[method]["exchanges"]}
        for i, identity in biosphere.items():
            Q[m, i] = factors.get(identity[:3], 0.0)
    case = MatrixCase(A, B, activities, biosphere, Q, methods=methods, raw_A=a,
                      mapping=mapping, package_sha256=digest)
    case.lcia_provenance = selection.provenance()
    return case


def product_indices(case, variables):
    result = {}
    for variable in variables:
        entries = case.mapping.get(variable, {}).get("dataset", [])
        if len(entries) != 1 or entries[0]["unit"] != "kilogram":
            raise ValueError("Require one explicit kg activity for each product.")
        item = entries[0]
        result[variable] = case.resolve((item["name"], item["reference product"], item["unit"], "NL"))
    return result


def reconcile(case, native, variables, *, tolerance=1e-5):
    """Reconcile 1 kg scores and supplies, including zero-volume product roots."""
    observed = case.solve_scores()
    rows = []
    for variable, index in product_indices(case, variables).items():
        demand = np.zeros(case.A.shape[0]); demand[index] = 1
        _, _, _, total = case.contributions(demand)
        _require_close(total, observed[:, index], "Product contribution total")
        for m, method in enumerate(case.methods):
            expected = float(native.loc[(variable, method)])
            relative = abs(total[m]-expected) / max(abs(expected), 1e-30)
            rows.append(dict(variable=variable, impact_category=method,
                             native=expected, independent=float(total[m]),
                             relative_difference=relative, passed=bool(relative <= tolerance)))
    table = pd.DataFrame(rows)
    if not table.passed.all():
        raise ValueError(f"Native/matrix reconciliation failed: {table.relative_difference.max():.6g}")
    return table


@dataclass(frozen=True)
class Change:
    matrix: str
    row: int
    column: int
    before: float
    after: float
    reason: str


def override(case, changes):
    """Apply only declared A/B coordinates to copies, never to saved packages."""
    A, B = case.A.tolil(copy=True), case.B.tolil(copy=True)
    seen = set()
    for change in changes:
        key = (change.matrix, change.row, change.column)
        if key in seen or change.matrix not in {"A", "B"} or not change.reason.strip():
            raise ValueError("Each changed coordinate needs one explicit reason.")
        seen.add(key)
        matrix = A if change.matrix == "A" else B
        if change.row < 0 or change.column < 0 or change.row >= matrix.shape[0] or change.column >= matrix.shape[1]:
            raise ValueError("Override coordinate is outside the matrix.")
        if not np.isfinite([change.before, change.after]).all() or matrix[change.row, change.column] != change.before:
            raise ValueError("Override baseline coefficient does not match.")
        matrix[change.row, change.column] = change.after
    return MatrixCase(A.tocsc(), B.tocsc(), case.activities.copy(), case.biosphere.copy(),
                      case.Q.copy(), methods=case.methods, mapping=case.mapping.copy(),
                      package_sha256=case.package_sha256)



EF_CLIMATE = "EF v3.1 - climate change - global warming potential (GWP100)"
IPCC_BIOGENIC = "IPCC 2021 (incl. biogenic CO2) - climate change: total (incl. biogenic CO2, incl. SLCFs) - global warming potential (GWP100)"
COMBINED_LITHIUM = "RELICS Lithium + 0.0373 × RELICS Spodumene"
FINISHED_SCREENS = ("outside_steam_RER", "HT_heat_weight_zero",
                    "port_pyrolysis_oil_to_gasoil_cracker",
                    "hydrogen_topup_RER_low_pressure", "capture_off")


def unique_activity(case, predicate):
    matches = [i for i, value in case.activities.items() if predicate(value)]
    if len(matches) != 1:
        raise ValueError(f"Expected one activity; found {len(matches)}")
    return matches[0]


def replace_supplier(case, buyer, old_supplier, new_suppliers, *, reason):
    """Keep the signed dose, replacing one supplier with explicit unit shares."""
    if not new_suppliers or not all(np.isfinite(v) and v >= 0 for v in new_suppliers.values()):
        raise ValueError("Supplier shares must be finite and nonnegative")
    if not np.isclose(sum(new_suppliers.values()), 1., rtol=1e-12, atol=1e-15):
        raise ValueError("Supplier shares must sum to one")
    old = float(case.A[old_supplier, buyer])
    if old >= 0 or old_supplier in new_suppliers:
        raise ValueError("Expected a consumed, distinct old supplier")
    changes = [Change("A", old_supplier, buyer, old, 0., reason)]
    changes += [Change("A", supplier, buyer, float(case.A[supplier, buyer]),
                       float(case.A[supplier, buyer]) + old * share, reason)
                for supplier, share in new_suppliers.items() if share]
    return changes


def scale_allocated_columns(case, multipliers):
    """Scale all off-diagonal inputs and emissions; keep reference outputs."""
    factors = np.ones(case.A.shape[0])
    for column, factor in multipliers.items():
        if not np.isfinite(factor) or factor < 0 or not np.isclose(case.A[column, column], 1):
            raise ValueError("Require nonnegative factors and unit reference output")
        factors[column] = factor
    a = case.A.tolil(copy=True)
    for column in np.flatnonzero(factors != 1):
        for row, value in zip(case.A.getcol(column).indices, case.A.getcol(column).data):
            if row != column:
                a[row, column] = value * factors[column]
    b = (case.B @ sparse.diags(factors)).tocsc()
    return a, b, factors


def ht_heat_multipliers(case, allocation):
    """Use full producer membership, not only export-check comparison rows."""
    required = {"recipe", "product", "activity", "share of the burden"}
    if not required.issubset(allocation):
        raise ValueError("Allocation table lacks required columns")
    allocation = allocation.drop_duplicates(["recipe", "product", "activity"])
    multipliers, audit = {}, []
    for recipe, group in allocation.groupby("recipe"):
        heat = float(group.loc[group["product"].eq("HT_heat"), "share of the burden"].sum())
        if heat == 0:
            continue
        if not 0 < heat < 1 or group["share of the burden"].sum() > 1 + 1e-9:
            raise ValueError("Invalid allocation shares")
        anchor = next((str(x) for x in group.activity
                       if not str(x).startswith(("steam,", "high-temperature heat,", "electricity,"))), None)
        if anchor is None:
            raise ValueError("Missing producer anchor")
        suffix = anchor.split(", ", 1)[1]
        members = [i for i, v in case.activities.items() if v[3] == "NL" and v[0].endswith(suffix)]
        if not set(group.activity).issubset({case.activities[i][0] for i in members}):
            raise ValueError("Incomplete producer group in the package")
        for i in members:
            if i in multipliers:
                raise ValueError("A producer belongs to multiple allocation groups")
            factor = 0. if case.activities[i][1] == "high-temperature heat, co-product (por)" else 1 / (1 - heat)
            multipliers[i] = factor
            audit.append(dict(recipe=recipe, activity=case.activities[i][0], coefficient_multiplier=factor))
    return multipliers, audit


def rebalance_capture_steam(case, a, factors, audit, plan):
    """Preserve the existing annual steam/capture accounting and duty."""
    market = case.resolve((plan["steam_plan"]["market"], "steam (por)", "megajoule", "NL"))
    captured = sum(row["captured_kg_year"] * factors[case.resolve(row["activity"])]
                   for row in audit["activities"])
    own = audit["own_steam_TJ"]
    total = max(own, audit["base_steam_balance"]["demand_TJ"]
                + captured * plan["capture_steam_MJ_per_kg"] / 1e6)
    old_total = own + audit["base_steam_balance"]["outside_TJ"]
    if total <= 0:
        raise ValueError("Capture steam balance needs positive annual supply")
    for row in audit["steam_shares"]:
        supplier = case.resolve(row["supplier"])
        outside = "from outside the port" in row["supplier"][0]
        a[supplier, market] = -(max(total - own, 0) / total if outside else row["before"] * old_total / total)
    if not np.isclose(-sum(a[i, market] for i in case.A.getcol(market).indices if i != market), 1, rtol=1e-7):
        raise ValueError("Capture steam market shares do not sum to one")


def capture_off_matrices(case, audit, plan):
    activity = plan["capture_activity"]
    capture = case.resolve((activity["name"], activity["reference_product"], activity["unit"], activity["location"]))
    market = case.resolve((plan["steam_plan"]["market"], "steam (por)", "megajoule", "NL"))
    a, b = case.A.tolil(copy=True), case.B.tolil(copy=True)
    for row in audit["activities"]:
        j = case.resolve(row["activity"])
        if not np.isclose(-case.A[capture, j], row["captured_CO2"], rtol=1e-7, atol=1e-12):
            raise ValueError("Capture audit does not describe this package")
        a[capture, j] = 0
        for label, key in [("Carbon dioxide, fossil", "fossil"), ("Carbon dioxide, non-fossil", "nonfossil")]:
            before, after = row[key + "_before"], row[key + "_after"]
            if before and not after:
                raise ValueError("Cannot restore compartment shares from a zero post-capture flow")
            if after:
                for flow, identity in case.biosphere.items():
                    if identity[0] == label and identity[1] == "air":
                        b[flow, j] = case.B[flow, j] * before / after
    for row in audit["steam_shares"]:
        a[case.resolve(row["supplier"]), market] = -row["before"]
    return a, b


def read_itom_production(path):
    """Read source rows only; no edits or cached values are filled in."""
    import openpyxl
    book = openpyxl.load_workbook(path, data_only=True, read_only=True)
    rows = book["production_volume"].iter_rows(values_only=True)
    header = next(rows)
    frame = pd.DataFrame([dict(zip(header, row)) for row in rows])
    book.close()
    return frame


def pyrolysis_supplier_pool(case, production, year, *, allocation="economic",
                            location="Rotterdam", period_years=5., kt_to_kg=1e6):
    """Annual production-weighted pool; quantities stay private runtime data."""
    if period_years <= 0 or kt_to_kg <= 0:
        raise ValueError("Invalid source-unit conversion")
    required = {"LOCATION", "PRODUCT", "TECHNOLOGY", "MODE_OF_OPERATION", "YEAR", "LocalProductionByMode"}
    if not required.issubset(production):
        raise ValueError("ITOM production table lacks required columns")
    suppliers = [i for i, value in case.activities.items()
                 if value[0].startswith("pyrolysis oil, hydrogenated, from plastic waste pyrolysis")
                 and value[3] == "NL" and f"{allocation} allocation" in value[0]]
    if not suppliers:
        raise ValueError("No hydrogenated pyrolysis-oil suppliers")
    weights, audit = {}, []
    for i in suppliers:
        name = case.activities[i][0]
        match = re.search(r"plastic waste pyrolysis (.+?)(?:, mode ([0-9]+))?, stage-based", name)
        if not match or case.activities[i][2] != "kilogram":
            raise ValueError("Ambiguous pyrolysis supplier identity")
        code, mode = match[1], int(match[2] or 1)
        mask = (production.LOCATION.eq(location) & production.PRODUCT.eq("pyl_oil")
                & production.TECHNOLOGY.eq("plastic_waste_pyrolysis_" + code)
                & production.MODE_OF_OPERATION.eq(mode) & production.YEAR.eq(year))
        volume = sum(float(value) for value in production.loc[mask, "LocalProductionByMode"].fillna(0)) / period_years * kt_to_kg
        if volume < 0:
            raise ValueError("A production-weighted supplier cannot have negative production")
        weights[i] = volume
        audit.append(dict(supplier_index=i, supplier=name, annual_kg=volume))
    total = sum(weights.values())
    if total <= 0:
        raise ValueError("No positive production for the pyrolysis-oil pool")
    return {i: value / total for i, value in weights.items()}, audit


def make_screen(case, label, *, scenario, year, allocation="economic",
                allocation_table=None, production=None, capture_audit=None, capture_plan=None):
    """Reproduce the five established, single-mechanism matrix screens."""
    changes, audit = [], []
    if label == "outside_steam_RER":
        buyer = unique_activity(case, lambda v: v[0] == "steam, from outside the port, chemical-industry steam (por)" and v[3] == "NL")
        supplier = unique_activity(case, lambda v: v[0] == "market for heat, from steam, in chemical industry" and v[3] == "RER" and v[2] == "megajoule")
        for i, value in zip(case.A.getcol(buyer).indices, case.A.getcol(buyer).data):
            if i != buyer:
                changes.append(Change("A", int(i), buyer, float(value), 0., label))
        changes.append(Change("A", supplier, buyer, float(case.A[supplier, buyer]), -1., label))
    elif label == "hydrogen_topup_RER_low_pressure":
        buyer = unique_activity(case, lambda v: v[0] == "syngas H2 component, from additional hydrogen (por)")
        supplier = unique_activity(case, lambda v: v[0] == "market for hydrogen, gaseous, low pressure" and v[3] == "RER")
        old = [(i, float(v)) for i, v in zip(case.A.getcol(buyer).indices, case.A.getcol(buyer).data) if i != buyer]
        if len(old) != 1 or case.activities[old[0][0]][2] != "kilogram":
            raise ValueError("Ambiguous top-up recipe")
        changes = replace_supplier(case, buyer, int(old[0][0]), {supplier: 1.}, reason=label)
    elif label == "port_pyrolysis_oil_to_gasoil_cracker":
        if production is None:
            raise ValueError("Private production rows are required")
        pool, audit = pyrolysis_supplier_pool(case, production, year, allocation=allocation)
        old = case.resolve(("treatment of waste mixed polyolefins, processed, hydrothermal treatment", "distillate gas oil", "kilogram", "GB"))
        buyers = [i for i, v in case.activities.items() if f"gasoil cracker retrofit, ITOM-based, {allocation} allocation (por)" in v[0] and v[3] == "NL"]
        if not buyers:
            raise ValueError("No gas-oil cracker blocks")
        volumes = {row["supplier_index"]: row["annual_kg"] for row in audit}
        total = sum(volumes.values())
        for buyer in buyers:
            dose = float(case.A[old, buyer])
            if dose >= 0:
                raise ValueError("The declared gas-oil feed is not consumed")
            changes.append(Change("A", old, buyer, dose, 0., label))
            for supplier, volume in volumes.items():
                if volume:
                    # Preserve the established arithmetic order for exact replay.
                    changes.append(Change("A", supplier, buyer, float(case.A[supplier, buyer]),
                                          float(case.A[supplier, buyer]) + dose * volume / total, label))
    elif label == "HT_heat_weight_zero":
        if allocation_table is None:
            raise ValueError("Private allocation table is required")
        multipliers, audit = ht_heat_multipliers(case, allocation_table)
        a, b, factors = scale_allocated_columns(case, multipliers)
        if scenario == "CL":
            if capture_audit is None or capture_plan is None:
                raise ValueError("CL capture/steam audits are required")
            rebalance_capture_steam(case, a, factors, capture_audit, capture_plan)
        return MatrixCase(a.tocsc(), b.tocsc(), case.activities, case.biosphere, case.Q,
                          methods=case.methods, mapping=case.mapping), audit
    elif label == "capture_off":
        if scenario != "CL":
            raise ValueError("Capture-off diagnostic applies to CL only")
        if capture_audit is None or capture_plan is None:
            raise ValueError("Capture/steam audits are required")
        a, b = capture_off_matrices(case, capture_audit, capture_plan)
        return MatrixCase(a.tocsc(), b.tocsc(), case.activities, case.biosphere, case.Q,
                          methods=case.methods, mapping=case.mapping), audit
    else:
        raise NotImplementedError("This sensitivity needs an approved, explicit matrix-change definition")
    return override(case, changes), [change.__dict__ for change in changes] + audit


def score_combined_lithium(case, variables, *, factor=.0373):
    """Contained-lithium extension, separate from the installed RELICS methods."""
    if not np.isfinite(factor) or factor < 0:
        raise ValueError("Contained-lithium factor must be finite and nonnegative")
    base = "RELICS - metals extraction - Lithium"
    if base not in case.methods:
        raise ValueError("Declared RELICS Lithium method is required")
    matches = [i for i, value in case.biosphere.items() if value[:3] == ("Spodumene", "natural resource", "in ground")]
    if len(matches) != 1 or case.biosphere[matches[0]][3] != "kilogram":
        raise ValueError("Require one kg Spodumene resource flow")
    case.solve_scores()
    q = case.Q[case.methods.index(base)].copy()
    from lca_transience.core.lcia_configuration import LciaCatalogue
    source_method = "RELICS - metals extraction - Spodumene"
    catalogue = LciaCatalogue.load("3.11").require_methods([source_method])
    entries = catalogue.entries[source_method]["exchanges"]
    if len(entries) != 1 or entries[0]["name"] != "Spodumene":
        raise ValueError("Review the declared Spodumene method mapping")
    q[matches[0]] += factor * float(entries[0]["amount"])
    direct = np.asarray(case.B.T @ q).ravel()
    scores, checks = _solve_refined(case._lu, case.A.T, direct, "Combined-lithium adjoint", trans="T")
    case.solver_checks.extend(checks)
    rows = []
    for variable, root in product_indices(case, variables).items():
        demand = np.zeros(case.A.shape[0]); demand[root] = 1
        inventory, _, _, _ = case.contributions(demand)
        _require_close(float(q @ inventory), float(scores[root]), "Combined-lithium primal/adjoint")
        rows.append(dict(variable=variable, impact_category=COMBINED_LITHIUM, value=float(scores[root])))
    return pd.DataFrame(rows)


def classify_changes(frame, *, minimum_reference_fraction=.05, exclude_zero_production=True):
    """Classify over supplied methods; retain excluded rows as an explicit table."""
    required = {"sensitivity", "scenario", "year", "variable", "impact_category", "before", "after", "hypothetical"}
    if not required.issubset(frame):
        raise ValueError("Comparison table lacks required columns")
    out = frame.copy()
    if not np.isfinite(out[["before", "after"]].to_numpy(dtype=float)).all():
        raise ValueError("Comparison values must be finite")
    keys = ["scenario", "year", "variable", "impact_category"]
    reference = out[keys + ["before"]].drop_duplicates()
    # Separate solves can differ within roundoff; require agreement rather than exact bytes.
    for _, group in reference.groupby(keys, dropna=False):
        if not np.allclose(group.before, group.before.iloc[0], rtol=1e-5, atol=1e-30):
            raise ValueError("Sensitivities do not share the same reference")
    reference = reference.drop_duplicates(keys)
    maximum = reference.assign(magnitude=reference.before.abs()).groupby(["scenario", "year", "impact_category"]).magnitude.max()
    out = out.join(maximum.rename("method_case_maximum"), on=["scenario", "year", "impact_category"])
    ef = reference[reference.impact_category.eq(EF_CLIMATE)].set_index(["scenario", "year", "variable"]).before
    out = out.join(ef.rename("EF_reference"), on=["scenario", "year", "variable"])
    ipcc = out.impact_category.eq(IPCC_BIOGENIC)
    if out.loc[ipcc, "EF_reference"].isna().any():
        raise ValueError("IPCC changes require the same-product EF climate reference")
    out["denominator"] = np.where(ipcc, out.EF_reference.abs(), out.before.abs())
    out["difference"] = out.after - out.before
    out["screen_percent"] = 100 * out.difference / out.denominator.replace(0, np.nan)
    out["eligible"] = (out.before.abs().ge(minimum_reference_fraction * out.method_case_maximum)
                       & out.denominator.gt(0))
    if exclude_zero_production:
        out["eligible"] &= ~out.hypothetical.astype(bool)
    out["low_robustness"] = out.impact_category.str.contains("toxicity", case=False, regex=False)
    size = out.screen_percent.abs()
    out["provisional_class"] = np.select([size.ge(5), size.ge(1)], [">=5%", "1–<5%"], default="<1%")
    maxima = out[out.eligible].sort_values("screen_percent", key=abs, ascending=False).drop_duplicates("sensitivity")
    return out, maxima, out[out.hypothetical.astype(bool)].copy()


def outlier_rows(reference, *, multiple=10):
    """Signed per-method/case median; IPCC is explicitly excluded."""
    table = reference[~reference.impact_category.eq(IPCC_BIOGENIC)].copy()
    table["median"] = table.groupby(["scenario", "year", "impact_category"]).value.transform("median")
    if table["median"].le(0).any():
        raise ValueError("Outlier ratio requires positive non-IPCC medians")
    table["ratio_to_median"] = table.value / table["median"]
    return table[table.ratio_to_median.gt(multiple)].copy()


def compare_recorded(actual, recorded, *, tolerance=1e-9):
    """Acceptance is per coordinate, including hypothetical products and all methods."""
    keys = ["sensitivity", "scenario", "year", "variable", "impact_category"]
    if actual.duplicated(keys).any() or recorded.duplicated(keys).any():
        raise ValueError("Duplicate acceptance coordinates")
    merged = actual.merge(recorded[keys + ["before", "after"]], on=keys, how="outer", suffixes=("", "_recorded"), indicator=True, validate="one_to_one")
    if not merged._merge.eq("both").all():
        raise ValueError("Acceptance coordinates do not match")
    merged["relative_difference_before"] = abs(merged.before - merged.before_recorded) / merged.before_recorded.abs().clip(lower=1e-30)
    merged["relative_difference_after"] = abs(merged.after - merged.after_recorded) / merged.after_recorded.abs().clip(lower=1e-30)
    merged["relative_difference"] = merged[["relative_difference_before", "relative_difference_after"]].max(axis=1)
    if not np.isfinite(merged.relative_difference).all() or merged.relative_difference.max() > tolerance:
        raise ValueError(f"Recorded-result reproduction exceeds {tolerance:g}: {merged.relative_difference.max():.6g}")
    return merged


class ReferenceStudy:
    """Pinned packages plus private runtime inputs; at most one reference LU kept."""
    def __init__(self, index_path, *, allocation="economic", scenarios=("CL", "OCE"),
                 years=(2035, 2050), scenario_inputs=None, cases=None, output_dir=None):
        self.index_path = Path(index_path).expanduser().resolve(strict=True)
        self.index = json.loads(self.index_path.read_text())
        if self.index.get("status") in {"running", "failed"}:
            raise ValueError("Do not use an unfinished or failed reference index")
        self.references = [item for item in self.index["cases"]
                           if item["allocation"] == allocation and item["scenario"] in scenarios
                           and item["year"] in years
                           and (cases is None or [item["scenario"], item["year"]] in cases)]
        expected = {(scenario, year) for scenario in scenarios for year in years} if cases is None else {tuple(item) for item in cases}
        observed = [(item["scenario"], item["year"]) for item in self.references]
        if not self.references or set(observed) != expected or len(observed) != len(set(observed)):
            raise ValueError("Require exactly the explicitly selected reference cases")
        self.allocation, self.scenario_inputs = allocation, dict(scenario_inputs or {})
        self._cached = None
        self.results = []
        self.output_dir = Path(output_dir).expanduser().resolve() if output_dir else None
        if self.output_dir:
            self.output_dir.mkdir(parents=True, exist_ok=False)
        manifest = self.index.get("manifest")
        self.manifest_path = Path(manifest) if manifest else None
        if self.manifest_path and self.index.get("manifest_sha256") != sha256(self.manifest_path):
            raise ValueError("Pinned inventory manifest changed")

    def reference_table(self):
        frames = []
        for item in self.references:
            if sha256(item["table"]) != item["table_sha256"]:
                raise ValueError("Pinned reference table changed")
            frame = pd.read_csv(item["table"])
            frame["scenario"] = item["scenario"]
            frames.append(frame)
        return pd.concat(frames, ignore_index=True)

    def _load(self, item):
        identity = item["package_sha256"]
        cache_key = identity, item["scenario"], item["year"], item.get("inventory_prefix")
        if self._cached and self._cached[0] == cache_key:
            return self._cached[1:]
        self._cached = None
        gc.collect()
        from lca_transience.core.lcia_configuration import LciaSelection
        if item.get("record"):
            record = json.loads(Path(item["record"]).read_text())
        else:
            provenance_file = item.get("provenance_file")
            if not provenance_file or sha256(provenance_file) != item.get("provenance_sha256"):
                raise ValueError("Supply a pinned LCIA provenance file or completed run record")
            record = json.loads(Path(provenance_file).read_text())
            record = dict(record, status="completed", package_sha256=identity,
                          result_table_sha256=item["table_sha256"],
                          paths={"prepared": item.get("prepared_dir")},
                          result_metadata=dict(record, methods=item["methods"]))
        if record.get("status") != "completed" or record.get("package_sha256") != identity:
            raise ValueError("Reference run record is incomplete or inconsistent")
        if (sha256(item["table"]) != item["table_sha256"]
                or record.get("result_table_sha256") != item["table_sha256"]):
            raise ValueError("Pinned reference table changed or disagrees with its record")
        selection = LciaSelection.from_record(record)
        native = pd.read_csv(item["table"])
        if not native.year.eq(item["year"]).all() or not native.scenario.str.endswith(item["scenario"]).all():
            raise ValueError("Reference table does not match the selected case")
        methods = list(record["result_metadata"]["methods"])
        variables = list(dict.fromkeys(native.variable))
        prefix = item.get("inventory_prefix")
        if prefix is None:
            with zipfile.ZipFile(item["package"]) as z:
                candidates = [n.removesuffix("A_matrix_index.csv") for n in z.namelist()
                              if n.endswith(f"-{item['scenario']}/{item['year']}/A_matrix_index.csv")]
            if len(candidates) != 1:
                raise ValueError("Supply an explicit inventory_prefix for ambiguous package coordinates")
            prefix = candidates[0]
        case = load_case(item["package"], item["scenario"], item["year"], methods,
                         selection=selection, expected_hash=identity, inventory_prefix=prefix)
        reconcile(case, native.set_index(["variable", "impact_category"]).value, variables)
        baseline = pd.DataFrame([dict(variable=variable, impact_category=method,
                                     value=case.solve_scores()[m, root])
                     for variable, root in product_indices(case, variables).items()
                     for m, method in enumerate(case.methods)])
        baseline = pd.concat([baseline, score_combined_lithium(case, variables)], ignore_index=True)
        context = dict(scenario=item["scenario"], year=item["year"], allocation=self.allocation)
        prepared = record.get("paths", {}).get("prepared")
        prepared = Path(prepared) if prepared else None
        plan = prepared / "inputs/ccs_plan.json" if prepared else None
        audits = list((prepared / "audit/pathways/ccs").glob("*.json")) if prepared else []
        if len(audits) > 1:
            raise ValueError("Ambiguous capture audit")
        context.update(capture_plan=json.loads(plan.read_text()) if plan and plan.exists() else None,
                       capture_audit=json.loads(audits[0].read_text()) if audits else None)
        self._cached = cache_key, case, native, baseline, context
        return self._cached[1:]

    def _allocation_table(self):
        if self.manifest_path is None:
            raise ValueError("A pinned inventory manifest is needed for allocation changes")
        manifest = json.loads(self.manifest_path.read_text())
        name = f"export_check_itom-rebuild-{self.allocation}.csv"
        path = self.manifest_path.parent / name
        if manifest["checksums"].get(name) != sha256(path):
            raise ValueError("Pinned allocation table changed")
        return pd.read_csv(path)

    def run_section(self, label, *, enabled=False):
        if not enabled:
            return pd.DataFrame()
        if label not in FINISHED_SCREENS:
            raise NotImplementedError("Review and implement this sensitivity before enabling it")
        frames = []
        for item in self.references:
            if label == "capture_off" and item["scenario"] != "CL":
                continue
            case, native, baseline, context = self._load(item)
            inputs = dict(context)
            if label == "HT_heat_weight_zero":
                inputs["allocation_table"] = self._allocation_table()
            if label == "port_pyrolysis_oil_to_gasoil_cracker":
                if item["scenario"] not in self.scenario_inputs:
                    raise ValueError("Set POR_SCENARIO_INPUTS for the private production workbook")
                inputs["production"] = read_itom_production(self.scenario_inputs[item["scenario"]])
            changed, audit = make_screen(case, label, **inputs)
            changed.solve_scores()
            variables = list(dict.fromkeys(native.variable))
            rows = []
            for variable, root in product_indices(changed, variables).items():
                demand = np.zeros(changed.A.shape[0]); demand[root] = 1
                _, _, _, scores = changed.contributions(demand)
                rows += [dict(variable=variable, impact_category=method, after=scores[m])
                         for m, method in enumerate(changed.methods)]
            result = pd.concat([pd.DataFrame(rows), score_combined_lithium(changed, variables).rename(columns={"value": "after"})], ignore_index=True)
            result = result.merge(baseline.rename(columns={"value": "before"}),
                                  on=["variable", "impact_category"], validate="one_to_one")
            quantities = native[["variable", "hypothetical", "production_kg"]].drop_duplicates()
            if quantities.duplicated("variable").any():
                raise ValueError("Ambiguous product production quantities")
            result = result.merge(quantities, on="variable", validate="many_to_one")
            result["sensitivity"], result["scenario"], result["year"] = label, item["scenario"], item["year"]
            result["difference"] = result.after - result.before
            if not all(row["passed"] for row in changed.solver_checks):
                raise ValueError("Independent variant verification failed")
            if self.output_dir:
                prefix = f"{label}_{item['scenario']}_{item['year']}"
                result.to_csv(self.output_dir / (prefix + ".csv"), index=False, mode="x")
                (self.output_dir / (prefix + "_checks.json")).write_text(json.dumps(changed.solver_checks, indent=2))
                (self.output_dir / (prefix + "_changes.json")).write_text(json.dumps(audit, indent=2, default=float))
            frames.append(result)
            del changed
            gc.collect()
        result = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
        if not result.empty:
            self.results.append(result)
        return result


def plot_changes(frame, *, method=EF_CLIMATE):
    """One inspectable figure per section; hypothetical cases are hatched."""
    import matplotlib.pyplot as plt
    if frame.empty:
        figure, axis = plt.subplots(figsize=(7, 2))
        axis.text(.5, .5, "Not run or no applicable case", ha="center", va="center")
        axis.axis("off")
        return figure
    data = frame[frame.impact_category.eq(method)].copy()
    if data.empty:
        raise ValueError("Requested figure method is absent")
    data["label"] = data.variable.str.split("FE_").str[-1] + " / " + data.scenario + " " + data.year.astype(str)
    denominator = data.before.abs()
    if method == IPCC_BIOGENIC:
        ef = frame[frame.impact_category.eq(EF_CLIMATE)].set_index(["scenario", "year", "variable"]).before
        data = data.join(ef.rename("EF_reference"), on=["scenario", "year", "variable"])
        if data.EF_reference.isna().any():
            raise ValueError("IPCC figure requires EF climate references")
        denominator = data.EF_reference.abs()
    data["percent"] = 100 * (data.after - data.before) / denominator.replace(0, np.nan)
    figure, axis = plt.subplots(figsize=(9, max(3, .22 * len(data))))
    bars = axis.barh(data.label, data.percent)
    for bar, hypothetical in zip(bars, data.hypothetical):
        if hypothetical:
            bar.set_hatch("///")
    axis.axvline(0, color="black", linewidth=.7)
    axis.set_xlabel("IPCC change / |EF climate reference| (%)" if method == IPCC_BIOGENIC else "Change relative to |reference| (%)")
    axis.set_title(method + (" — low robustness" if "toxicity" in method.lower() else ""))
    figure.tight_layout()
    return figure

def endpoint_decomposition(before, after, variable):
    """Exact endpoint identity, grouped by changed consumer column.

    delta = Q deltaB supply_before - scores_after deltaA supply_before.
    Missing activities are uncoupled unit-diagonal stubs with zero direct burden.
    No intermediate LCA state or new background is invented.
    """
    if before.methods != after.methods:
        raise ValueError("Endpoint methods must match.")
    before.solve_scores(); after.solve_scores()
    old_root = product_indices(before, [variable])[variable]
    new_root = product_indices(after, [variable])[variable]
    if before.activities[old_root] != after.activities[new_root]:
        raise ValueError("Endpoint root identities must match.")
    identities = sorted(set(before.activities.values()) | set(after.activities.values()))
    lookup = {identity: i for i, identity in enumerate(identities)}
    n = len(identities)
    def embed(case):
        perm = np.array([lookup[case.activities[i]] for i in range(case.A.shape[0])])
        raw = case.A.tocoo()
        A = sparse.coo_matrix((raw.data, (perm[raw.row], perm[raw.col])), shape=(n, n)).tocsc()
        absent = np.ones(n); absent[perm] = 0
        A += sparse.diags(absent)
        direct, scores = np.zeros((len(case.methods), n)), np.zeros((len(case.methods), n))
        direct[:, perm] = case._direct; scores[:, perm] = case._scores
        return A, direct, scores, perm
    old_A, old_direct, _, old_perm = embed(before)
    new_A, new_direct, new_scores, _ = embed(after)
    demand = np.zeros(before.A.shape[0]); demand[old_root] = 1
    supply, checks = _solve_refined(before._lu, before.A, demand, "Endpoint supply")
    before.solver_checks.extend(checks)
    embedded_supply = np.zeros(n); embedded_supply[old_perm] = supply
    per_column = ((new_direct-old_direct) - ((new_A-old_A).T @ new_scores.T).T) * embedded_supply
    expected = after._scores[:, new_root] - before._scores[:, old_root]
    _require_close(per_column.sum(axis=1), expected, "Endpoint decomposition")
    return pd.DataFrame([dict(activity=identities[i][0], reference_product=identities[i][1],
                              unit=identities[i][2], location=identities[i][3],
                              impact_category=method, difference=float(per_column[m, i]))
                         for i in range(n) if np.any(per_column[:, i])
                         for m, method in enumerate(before.methods)])

def compare_tables(before, after, *, value="value", tolerance=None):
    for key in ("scenario", "year"):
        if (key in before.columns) != (key in after.columns):
            raise ValueError("Comparison case labels must be present on both sides.")
    keys = [key for key in ("scenario", "year", "variable", "impact_category")
            if key in before.columns and key in after.columns]
    if not {"variable", "impact_category"} <= set(keys):
        raise ValueError("Comparison requires explicit product and method labels.")
    for table in (before, after):
        if table.duplicated(keys).any() or not np.isfinite(table[value]).all():
            raise ValueError("Comparison rows must be unique and finite.")
    if set(map(tuple, before[keys].to_numpy())) != set(map(tuple, after[keys].to_numpy())):
        raise ValueError("Comparison scopes differ.")
    result = before[keys+[value]].rename(columns={value: "before"}).merge(
        after[keys+[value]].rename(columns={value: "after"}), on=keys, validate="one_to_one")
    result["difference"] = result.after-result.before
    result["relative_difference"] = abs(result.difference)/np.maximum(abs(result.before), 1e-30)
    if tolerance is not None and (result.relative_difference > tolerance).any():
        raise ValueError(f"Comparison exceeds tolerance: {result.relative_difference.max():.6g}")
    return result


def grouped_contributions(case, demand, groups):
    """One group per activity; signed contributions reconcile exactly."""
    _, _, processes, total = case.contributions(demand)
    labels = [groups.get(case.activities[index], "unclassified") for index in range(case.A.shape[0])]
    frame = pd.DataFrame(processes.T, columns=case.methods)
    frame["group"] = labels
    result = frame.groupby("group", dropna=False)[list(case.methods)].sum()
    if not np.allclose(result.sum().to_numpy(), total, rtol=1e-6, atol=1e-7):
        raise ValueError("Grouped contributions do not reconcile.")
    return result


def direct_emissions(case, supply, selected, flow_names):
    """On-site coefficients times activity levels; no upstream double counting."""
    supply = np.asarray(supply)
    if supply.shape != (case.A.shape[0],) or not np.isfinite(supply).all():
        raise ValueError("Supply dimensions or values are invalid.")
    if len(set(selected)) != len(selected):
        raise ValueError("On-site activities must not be counted twice.")
    if any(index not in case.activities for index in selected):
        raise ValueError("On-site activity index is outside the matrix.")
    rows = []
    for index in selected:
        for flow, identity in case.biosphere.items():
            if identity[0] in flow_names and identity[1] == "air":
                rows.append(dict(activity=case.activities[index][0], location=case.activities[index][3],
                                 flow=identity[0], amount=float(case.B[flow,index]*supply[index])))
    return pd.DataFrame(rows)
