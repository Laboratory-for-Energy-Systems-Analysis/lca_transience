"""Compatibility imports; reusable matrix code lives in the public analysis module."""
from lca_transience.analysis.sensitivity import (
    MatrixCase, Change, override, load_case, reconcile, product_indices,
    endpoint_decomposition, RTOL, ATOL, LINEAR_BACKWARD_TOL,
    MAX_LINEAR_REFINEMENTS, MAX_ROW_BALANCE_SWEEPS, IDENTITY,
    _require_close, _require_linear_solution, _reachable_unknowns, _solve_refined,
)
