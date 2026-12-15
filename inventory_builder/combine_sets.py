"""Combine the energy and economic sets of one inventory version into one workbook for the shared (SharePoint) master (author, 12 Nov 2026).
Usage: python combine_sets.py <inventory version folder>
Takes lci_itom-rebuild-energy_merged.xlsx (reference activities + energy set) and appends the economic-set activities that are not in it.
Activities with the same name in both sets must have identical exchanges (checked); comments may differ (version stamp).
Writes lci_itom-rebuild-energy-economic_merged.xlsx in the same folder. Derived from unpublished ITOM data: do not commit, push or upload except to the project SharePoint.
AI-drafted 12 Nov 2026."""
import sys, openpyxl
from pathlib import Path
F = Path(sys.argv[1])
def blocks(path):
    ws = openpyxl.load_workbook(path).active
    rows = [list(r) for r in ws.iter_rows(values_only=True)]
    lst, cur, head = [], None, rows[0]
    for r in rows[1:]:
        if r[0] == "Activity":
            cur = [r]; lst.append(cur)
        elif cur is not None and any(v is not None for v in r):
            cur.append(r)
        else:
            cur = None
    out = {}
    for blk in lst:  # key = (name, reference product, location): the reference workbook reuses some names
        m = {row[0]: row[1] for row in blk if row[0] in ("reference product", "location") and row[5] is None}
        k = (blk[0][1], m.get("reference product"), m.get("location"))
        assert k not in out, ("duplicate", k); out[k] = blk
    return head, out
def exch(b):
    return [tuple(x for i, x in enumerate(r[:12]) if i != 9) for r in b if r[5] in ("production", "technosphere", "biosphere")]
head, en = blocks(F / "lci_itom-rebuild-energy_merged.xlsx")
_, ec = blocks(F / "lci_itom-rebuild-economic_merged.xlsx")
added, same = [], 0
for n, b in ec.items():
    if n in en:
        assert exch(en[n]) == exch(b), ("same name, different exchanges", n)
        same += 1
    else:
        en[n] = b; added.append(n)
wb = openpyxl.Workbook(); ws = wb.active; ws.title = "Sheet1"
for c, v in enumerate(head): ws.cell(row=1, column=c + 1, value=v)
r = 3
for b in en.values():
    for row in b:
        for c, v in enumerate(row): ws.cell(row=r, column=c + 1, value=v)
        r += 1
    r += 1
out = F / "lci_itom-rebuild-energy-economic_merged.xlsx"
wb.save(out)
# consistency: every exchange to an activity of this workbook matches its unit, reference product and location
units = {k: next(row[1] for row in b if row[0] == "unit" and row[5] is None) for k, b in en.items()}
names = {k[0] for k in en}
bad = [(k[0], r[0]) for k, b in en.items() for r in b if r[5] == "technosphere" and r[0] in names
       and not any(kk[0] == r[0] and kk[2] == r[2] and (not r[11] or kk[1] == r[11]) and units[kk] == r[3] for kk in en)]
print(f"wrote {out}: {len(en)} activities ({same} shared, identical; {len(added)} economic added); inconsistent internal links: {len(bad)}", bad[:5])
