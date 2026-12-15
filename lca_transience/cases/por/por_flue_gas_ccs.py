"""Checksummed port flue-gas capture after carbon-origin adaptation.

Capture quantities use the model's annual activity volumes, not the ITOM CO2
pool or selected-product LCA demands. Only the declared CL years are changed.
"""
from copy import deepcopy
from functools import wraps
from pathlib import Path
from uuid import uuid4
import hashlib
import json
import math

from lca_transience.cases.por.por_steam_market import key, inventory_blocks, recipe_binding, balance_with_capture, retain_outside_exchange

MARKER = '_por_flue_gas_ccs'
YEARS = (2035, 2040, 2045, 2050)
CO2 = ('Carbon dioxide, fossil', 'Carbon dioxide, non-fossil')
ALL_DIRECT_FLOW = 'all direct CO2 labels, captured in proportion (decision 7 Dec)'
PRODUCTS = {'high-temperature heat, co-product (por)': 'HT_heat', 'cracker hydrogen (por)': 'cracker_H2',
    'methane (por)': 'methane', 'electricity, co-product (por)': 'electricity',
    'pyrolysis oil, hydrogenated (por)': 'pyl_oil', 'steam (por)': 'steam',
    'syngas, CO component (por)': 'syngas_CO', 'syngas, H2 component (por)': 'syngas_H2',
    'toluene, liquid': 'raw_toluene', 'benzene': 'raw_benzene', 'p-xylene': 'raw_para_xylene',
    'ethylene oxide': 'ethylene_oxide', 'cracker heavy by-products (por)': 'cracker_HFO'}

def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()

def enabled(case, year, switch=True):
    return bool(switch and case == 'CL' and int(year) in YEARS)

def _factor(unit, activity_unit):
    pairs = {('kt/yr','kilogram'):1e6, ('kt/year','kilogram'):1e6,
        ('Mt/year','kilogram'):1e9, ('kg/year','kilogram'):1.,
        ('TJ/yr','megajoule'):1e6, ('TJ/year','megajoule'):1e6,
        ('TJ/yr','kilowatt hour'):1e6/3.6}
    if (unit,activity_unit) not in pairs:
        raise ValueError(f'Unsupported CCS activity volume units: {unit} -> {activity_unit}')
    return pairs[unit,activity_unit]

def resolve_plan(sidecar, configuration, steam_audit, data, sources):
    """Bind each supplied emitter to exact identities and annual model volumes."""
    import yaml
    sidecar, configuration = Path(sidecar), Path(configuration)
    raw = json.loads(sidecar.read_text())
    manifest_path = sidecar.parent/'manifest.json'
    manifest = json.loads(manifest_path.read_text())
    if raw['inventory_version'] != manifest['inventory_version'] or raw['capture_rate'] != .9:
        raise ValueError('Unsupported CCS version or capture rate')
    workbook = sidecar.parent/manifest['variants'][raw['variant']]['workbook_merged']
    for path in (sidecar,configuration,workbook):
        if digest(path) != manifest['checksums'].get(path.name):
            raise ValueError(f'CCS source checksum mismatch: {path.name}')
    config = yaml.safe_load(configuration.read_text())
    blocks = inventory_blocks(workbook)
    capture = [b for b in blocks if key(b) == key(raw['capture_activity'])]
    if len(capture) != 1 or capture[0]['unit'] != 'kilogram':
        raise ValueError('Missing/duplicate kg capture activity')
    steam = deepcopy(steam_audit['plan'])
    steam['placeholder'].setdefault('location','NL')
    feeds = [e for e in capture[0]['exchanges'] if e.get('type') == 'technosphere'
             and key(e) == key(steam['placeholder'])]
    if len(feeds) != 1 or feeds[0]['unit'] != 'megajoule' or feeds[0]['amount'] != raw['capture_steam_MJ_per_kg']:
        raise ValueError('Capture steam coefficient/unit differs from sidecar')
    plan = deepcopy(raw)
    plan.update(schema_version=1, steam_plan=steam, steam_balance=steam_audit['balance'], volumes=[])
    paths = config['production pathways']
    lookup = {}
    for scenario,sheets in sources.items():
        for r in sheets['production_volume'].itertuples():
            if r.LOCATION not in ('Rotterdam','NL'):continue
            amount = float(r.LocalProductionByMode)/5
            if not math.isfinite(amount) or amount < 0:raise ValueError('Invalid model volume')
            k = (scenario,int(r.YEAR),r.TECHNOLOGY,int(r.MODE_OF_OPERATION),r.PRODUCT)
            lookup[k] = lookup.get(k,0.) + amount
    seen = set()
    for index,e in enumerate(plan['emitters']):
        pair = (e['activity'],e['location'])
        if pair in seen or pair[1] != 'NL':raise ValueError('Duplicate/foreign CCS emitter')
        seen.add(pair)
        candidates = [b for b in blocks if (b['name'],b.get('location')) == pair]
        aliases = [p for p in paths.values() if p['ecoinvent alias']['name'] == pair[0]]
        if candidates:
            if len(candidates) != 1:raise ValueError('Ambiguous workbook emitter')
            identity = key(candidates[0])
        else:
            native = [p['ecoinvent alias'] for p in aliases]
            native += [p for p in config.get('regionalize',{}).get('datasets',[]) if p['name'] == pair[0]]
            products = {p['reference product'] for p in native}
            if len(products) != 1:raise ValueError(f'Missing/ambiguous native emitter: {pair}')
            identity = (pair[0],next(iter(products)),'kilogram','NL')
        if e.get('reference_product') and e['reference_product'] != identity[1]:
            raise ValueError('Emitter reference product differs from workbook')
        if e.get('flow') is not None and e['flow'] not in (*CO2, ALL_DIRECT_FLOW):
            raise ValueError(f"Unsupported CCS flow for {pair[0]}: {e['flow']}")
        e['identity'] = identity
        e['class'] = ('our blocks' if e.get('recipe') else 'cracker ethylene copies' if pair[0].startswith('unsaturated hydrocarbons production,')
            else 'ethylene oxide' if e.get('rule') else 'ITOM-based blocks')
        if len(aliases) > 1:raise ValueError(f'Ambiguous production variable: {pair}')
        # New recipe identities define physical modes even when a YAML alias
        # still has an aggregate variable. Do not apply its total to mode 1.
        exact_recipe = e.get('recipe', '').startswith(('CRK_', 'BIO_')) and identity[2] == 'kilogram'
        use_configured = bool(aliases) and not exact_recipe
        if use_configured:
            variable = aliases[0]['production volume']['variable']
            binding = dict(kind='configured model pathway',variable=variable)
        else:
            if e.get('recipe') == 'MESYN':tech,mode = 'methanol_synthesis_from_syngas',1
            elif e.get('recipe'):tech,mode = recipe_binding(e['recipe'])
            else:tech,mode = e['itom_technology'],1
            product = PRODUCTS.get(identity[1],identity[1])
            if e.get('recipe', '').startswith('CRK_') and product == 'butadiene':
                product = 'cracker_butadiene'
            binding = dict(kind='annualized model production',technology=tech,mode=mode,product=product,
                absent_mode_year='zero, consistent with converter complete-absent policy')
        e['volume_binding'] = binding
        for scenario in sorted(sources):
            for column in [c for c in data if str(c).isdigit()]:
                year = int(column)
                if use_configured:
                    rows = data.loc[data.scenario.eq(scenario)&data.region.eq('NL')&data.variables.eq(variable)]
                    if len(rows) != 1:raise ValueError(f'Missing model volume: {variable}')
                    row = rows.iloc[0];volume = float(row[column])*_factor(row['unit'],identity[2])
                else:
                    amount = lookup.get((scenario,year,tech,mode,product),0.)
                    unit = 'TJ/yr' if identity[2] in ('megajoule','kilowatt hour') else 'kt/yr'
                    volume = amount*_factor(unit,identity[2])
                if not math.isfinite(volume) or volume < 0:raise ValueError('Invalid CCS model volume')
                plan['volumes'].append(dict(scenario=scenario,year=year,emitter=index,activity_volume=volume,unit=identity[2]+'/year'))
    plan['source_sha256'] = {str(p):digest(p) for p in (sidecar,manifest_path,configuration,workbook)}
    return plan

def _air_co2(e):
    categories = e.get('categories') or ()
    if isinstance(categories,str):categories = tuple(categories.split('::'))
    categories = tuple(categories)
    return e.get('type') == 'biosphere' and e.get('name') in CO2 and categories[:1] == ('air',)

def plan_capture(identities, getter, plan, case, year, *, switch=True):
    """Pure, copy-on-write CO2 reduction, capture input and steam market update."""
    receipt = dict(case=case,year=int(year),enabled=enabled(case,year,switch),activities=[],
        source_sha256=plan.get('source_sha256',{}))
    if not receipt['enabled']:return {},receipt
    from lca_transience.suppliers.supplier_resolution import substitute_supplier
    bykey = {}
    for meta in identities:bykey.setdefault(key(meta),[]).append(meta)
    def get(identity):
        identity = tuple(identity)
        if len(bykey.get(identity,[])) != 1:raise ValueError(f'Missing/duplicate CCS activity: {identity}')
        ds = getter(bykey[identity][0])
        if MARKER in ds:raise ValueError(f'CCS already applied: {identity[0]}')
        return ds
    capturekey = key(plan['capture_activity']);capture = get(capturekey)
    steam_plan = plan['steam_plan']
    steamkey = (steam_plan['market'],'steam (por)','megajoule','NL')
    market = get(steamkey)
    rate = float(plan['capture_rate']);duty = float(plan['capture_steam_MJ_per_kg'])
    if not 0 <= rate <= 1 or not math.isfinite(duty) or duty <= 0:raise ValueError('Invalid capture parameters')
    volumes = {r['emitter']:r['activity_volume'] for r in plan['volumes'] if r['scenario'] == case and r['year'] == int(year)}
    if set(volumes) != set(range(len(plan['emitters']))):raise ValueError('Missing CCS model volumes')
    signature = hashlib.sha256(json.dumps(dict(plan=plan,case=case,year=int(year)),sort_keys=True).encode()).hexdigest()
    replacements = {};total_capture = 0.
    for i,e in enumerate(plan['emitters']):
        identity = tuple(e['identity']);ds = get(identity)
        rows = [r for r in ds['exchanges'] if _air_co2(r)]
        if not rows or any(r.get('unit') != 'kilogram' or not math.isfinite(float(r['amount'])) or r['amount'] < 0 for r in rows):
            raise ValueError(f'Invalid eligible direct CO2: {identity[0]}')
        total = sum(float(r['amount']) for r in rows)
        declared_flow = e.get('flow')
        all_direct = declared_flow == ALL_DIRECT_FLOW
        flow = None if all_direct else declared_flow
        if flow is not None and flow not in CO2:
            raise ValueError(f"Unsupported CCS flow for {identity[0]}: {flow}")
        selected = [r for r in rows if flow is None or r['name'] == flow]
        available = sum(float(r['amount']) for r in selected)
        # The 7 Dec decision supersedes the inventory's pre-adapter flue
        # coefficient. Capture all atmospheric CO2 after the origin adapter,
        # including any unavoidable CO2, and retain each label's proportion.
        eligible = available if all_direct or e['eligible_CO2_kg_per_unit'] is None else float(e['eligible_CO2_kg_per_unit'])
        if not math.isfinite(eligible) or eligible < 0 or eligible > available*(1+1e-7):
            raise ValueError(f'Eligible CO2 exceeds named direct flow: {identity[0]}: '
                             f'flow={flow or "all atmospheric CO2"}, eligible={eligible}, available={available}')
        captured = eligible*rate
        if any(r.get('type') == 'technosphere' and key(r) == capturekey for r in ds['exchanges']):
            raise ValueError('Unmarked existing capture input; refusing double application')
        factor = 1-captured/available if available else 1.
        changed = deepcopy(ds)
        for r in changed['exchanges']:
            if _air_co2(r) and (flow is None or r['name'] == flow):r['amount'] *= factor
        feed = dict(name=capturekey[0],product=capturekey[1],unit='kilogram',location='NL',type='technosphere',amount=captured)
        if capture.get('database') and capture.get('code') is not None:feed['input'] = (capture['database'],capture['code'])
        changed['exchanges'].append(feed)
        fossil = sum(float(r['amount']) for r in rows if r['name'] == CO2[0])
        nonfossil = total-fossil
        row = dict(activity=list(identity),emitter_class=e['class'],activity_volume=volumes[i],
            volume_binding=e.get('volume_binding'),total_direct_CO2=total,eligible_CO2=eligible,
            captured_CO2=captured,residual_eligible_CO2=eligible-captured,residual_direct_CO2=total-captured,
            selected_flow=ALL_DIRECT_FLOW if all_direct else flow or 'all atmospheric CO2 (legacy proportional split)',
            eligibility_rule='all direct CO2 after carbon-origin adapter' if all_direct else 'legacy eligible coefficient or native all-direct rule',
            inventory_flue_CO2_kg_per_unit=e.get('eligible_CO2_kg_per_unit'),
            selected_flow_available=available,
            fossil_before=fossil,nonfossil_before=nonfossil,
            fossil_after=fossil*(factor if flow is None or flow == CO2[0] else 1.),
            nonfossil_after=nonfossil*(factor if flow is None or flow == CO2[1] else 1.),
            captured_kg_year=captured*volumes[i],eligible_kg_year=eligible*volumes[i])
        if not math.isclose(row['captured_CO2']+row['residual_eligible_CO2'],eligible,rel_tol=1e-12,abs_tol=1e-15):
            raise ValueError('Capture mass balance failed')
        changed[MARKER] = dict(signature=signature,audit=row)
        replacements[identity] = changed;receipt['activities'].append(row)
        total_capture += row['captured_kg_year']
    # The physical annual steam basis is frozen by the converter, independent
    # of LCA selected-product demands. Additional demand uses the outside route.
    balances = [r for r in plan['steam_balance'] if r['scenario'] == case and int(r['year']) == int(year)]
    if len(balances) != 1:raise ValueError('Missing base steam balance')
    base = balances[0];capture_MJ = total_capture*duty
    balance = balance_with_capture(base['demand_TJ'], base['own_production_TJ'], capture_MJ/1e6)
    demand_TJ = balance['demand_with_capture_TJ']
    production_TJ = balance['own_production_TJ'];outside_TJ = balance['outside_TJ']
    total_TJ = balance['total_supply_TJ']
    old_total = production_TJ+base['outside_TJ']
    outside_name = steam_plan['outside_supplier']['name']
    outside_key = (outside_name, 'steam (por)', 'megajoule', 'NL')
    new_market, outside_added = retain_outside_exchange(deepcopy(market), get(outside_key))
    found_outside = 0
    shares = []
    for r in new_market['exchanges']:
        if r.get('type') != 'technosphere':continue
        if r.get('unit') != 'megajoule' or r['amount'] < 0:raise ValueError('Invalid steam supplier unit/sign')
        before = float(r['amount'])
        if r['name'] == outside_name:
            r['amount'] = outside_TJ/total_TJ;found_outside += 1
        else:r['amount'] = before*old_total/total_TJ
        shares.append(dict(supplier=list(key(r)),before=before,after=float(r['amount'])))
    if found_outside != 1 or not math.isclose(sum(r['after'] for r in shares),1.,rel_tol=1e-6,abs_tol=1e-8):
        raise ValueError('Capture steam shares do not reconcile')
    new_capture = deepcopy(capture)
    inputs = [(j,r) for j,r in enumerate(new_capture['exchanges']) if r.get('type') == 'technosphere'
              and key(r) in (key(steam_plan['placeholder']),steamkey)]
    if len(inputs) != 1 or inputs[0][1]['unit'] != 'megajoule' or not math.isclose(inputs[0][1]['amount'],duty,rel_tol=1e-12):
        raise ValueError('Capture steam input/unit does not reconcile')
    j,old = inputs[0];new_capture['exchanges'][j] = substitute_supplier(old,steamkey)
    if market.get('database') and market.get('code') is not None:new_capture['exchanges'][j]['input'] = (market['database'],market['code'])
    for ds in (new_market,new_capture):ds[MARKER] = dict(signature=signature)
    replacements[steamkey] = new_market;replacements[capturekey] = new_capture
    # This explicit feedback is productive: the steam needed to capture CO2
    # released by one MJ of port steam must be less than one MJ.
    steam_emissions = {tuple(r['activity']):r['captured_CO2'] for r in receipt['activities'] if r['activity'][2] == 'megajoule'}
    loop_gain = duty*sum(r['after']*steam_emissions.get(tuple(r['supplier']),0.) for r in shares)
    if loop_gain >= 1:raise ValueError('Nonproductive CCS/steam feedback')
    receipt.update(signature=signature,captured_kg_year=total_capture,capture_steam_TJ=capture_MJ/1e6,
        base_steam_balance=base,steam_demand_without_capture_TJ=base['demand_TJ'],
        new_steam_demand_TJ=demand_TJ,own_steam_TJ=production_TJ,
        outside_steam_share=balance['outside_share'],outside_supplier_added=outside_added,
        outside_steam_TJ=outside_TJ,surplus_steam_TJ=max(production_TJ-demand_TJ,0.),steam_shares=shares,
        direct_steam_capture_loop_gain=loop_gain,changed_activities=len(replacements))
    return replacements,receipt

def _allow_sparse_append(store):
    """Keep native monotonic IDs when a reopened checkpoint has reserved gaps.

    Premise 2.5.5 checkpoints can retain a next ID beyond their last live row.
    Its columnar facade rejects that valid sparse append. Scope the workaround
    to the transaction's owned table; keep all source IDs and the allocator.
    """
    from premise.inventory_store import _ColumnarExchangeTable
    table = store._state.exchanges
    if not isinstance(table,_ColumnarExchangeTable):return
    largest = max(int(table._storage.exchange_ids[-1]) if table._storage.row_count else -1,
                  max(table._overrides,default=-1))
    next_id = store._state.next_exchange_id
    if next_id <= largest:raise ValueError('Native exchange allocator would reuse an existing ID')
    if next_id == largest+1:return
    class SparseAppendTable(_ColumnarExchangeTable):
        __slots__ = ()
        def __setitem__(self,exchange_id,payload):
            if exchange_id in self:
                super().__setitem__(exchange_id,payload)
                return
            last = max(int(self._storage.exchange_ids[-1]) if self._storage.row_count else -1,
                       max(self._overrides,default=-1))
            if not isinstance(exchange_id,int) or exchange_id <= last:
                raise ValueError('Sparse append must preserve monotonic native IDs')
            self._length += 1
            self._tombstones.discard(exchange_id)
            self._overrides[exchange_id] = payload
    replacement = SparseAppendTable(table._storage)
    replacement._overrides = table._overrides.copy()
    replacement._tombstones = table._tombstones.copy()
    replacement._length = table._length
    store._state.exchanges = replacement

def _patch_store(tx, source, activity_id, old, new):
    """Preserve native row IDs, then append only the new capture input.

    Replacing all rows after the carbon adapter can delete the highest live
    override IDs on a reopened columnar store. Its monotonically increasing
    allocator then encounters an ID gap. In-place patches avoid that native
    delete/reinsert edge case without rebuilding or renumbering the inventory.
    """
    exchange_ids = list(source.activity(activity_id).exchange_ids)
    before,after = old['exchanges'],new['exchanges']
    if len(exchange_ids) != len(before) or len(after) < len(before):
        raise ValueError('CCS writer only supports existing rows and appended capture inputs')
    for exchange_id,left,right in zip(exchange_ids,before,after):
        if left != right:
            tx.patch_exchange(exchange_id,right,delete_fields=set(left)-set(right),activity_id=activity_id)
    for row in after[len(before):]:tx.add_exchange(activity_id,row)
    tx.patch_activity(activity_id,{MARKER:new[MARKER]})

def apply_capture(builder, plan, *, report_dir, switch=True):
    """Certify native-store edits and publish all scenarios atomically."""
    from lca_transience.cases.por import por_supplier_linking as linking
    from lca_transience.integration.premise_compat import open_inventory_store,iter_activity_metadata
    from lca_transience.cases.por.por_carbon_emissions import MARKER as CARBON_MARKER
    directory = Path(report_dir);directory.mkdir(parents=True,exist_ok=True)
    pending = []
    registry = getattr(builder,'_validation_reports',None)
    saved = dict(registry) if isinstance(registry,dict) else None
    try:
        for scene in builder.scenarios:
            entries = [e for e in scene.get('external scenarios',[]) if getattr(e.get('data'),'descriptor',{}).get('name') == 'itom_por']
            if not entries:continue
            if len(entries) != 1:raise ValueError('Ambiguous CCS scenario')
            case,year = entries[0]['scenario'],int(scene['year'])
            if not enabled(case,year,switch):
                pending.append((scene,dict(scene),dict(case=case,year=year,enabled=False,changed_activities=0)))
                continue
            if MARKER in scene:raise ValueError('CCS already applied; recreate the builder')
            if CARBON_MARKER not in scene:raise ValueError('CCS requires the carbon-origin adapter first')
            working = dict(scene)
            native = linking._has_inventory_store(scene)
            if native:
                api = linking._inventory_store_api();source = open_inventory_store(scene,api)
                records = list(iter_activity_metadata(source));ids = {key(meta):aid for aid,meta in records}
                if len(ids) != len(records):raise ValueError('Ambiguous native CCS identities')
                identities = [meta for _,meta in records];cache = {}
                def getter(meta):
                    k = key(meta)
                    if k not in cache:cache[k] = source.activity(ids[k]).to_dict()
                    return cache[k]
            else:
                if scene.get('database') is None:raise ValueError('CCS needs the updated inventory; no reference fallback')
                identities = scene['database'];getter = lambda meta:meta
            replacements,receipt = plan_capture(identities,getter,plan,case,year,switch=switch)
            if native:
                validation = linking._inventory_validation_api()
                fingerprints,cycles = validation.inventory_baseline_snapshot(source)
                staged = source.fork(scenario_identity=source.scenario_identity)
                with staged.transaction('repo:por_flue_gas_ccs') as tx:
                    _allow_sparse_append(staged)
                    for k,ds in replacements.items():
                        _patch_store(tx,source,ids[k],source.activity(ids[k]).to_dict(),ds)
                for field in ('database','database filepath','database metadata filepath','_inventory_checkpoint','_inventory_export_handoff','_inventory_working_copy'):
                    working.pop(field,None)
                working['_inventory_store'] = staged
                targets = frozenset(ids[k] for k in replacements)
                # New graph edges are exclusively emitter->capture and capture
                # ->steam. Review only cycles containing that declared coupling.
                after = validation.inventory_cycle_signatures(staged)
                capture = key(plan['capture_activity'])
                steam = (plan['steam_plan']['market'],'steam (por)','megajoule','NL')
                graph_capture = (capture[0],capture[1],capture[3])
                graph_steam = (steam[0],steam[1],steam[3])
                new_cycles = after-cycles
                if any(not {graph_capture,graph_steam} <= set(cycle) for cycle in new_cycles):
                    raise ValueError('CCS introduced an unrelated technosphere cycle')
                intent = validation.ValidationIntent(transformation='repo_por_flue_gas_ccs',targeted=True,
                    affected_activity_ids=targets,expected_match_count=len(replacements),
                    baseline_fingerprints=fingerprints,baseline_cycles=frozenset(set(cycles)|set(new_cycles)))
                # Native targeted validation also evaluates the induced target
                # subgraph; its cycle signatures must match reviewed full SCCs.
                probe = validation.InventoryGraphValidator(staged,intent=intent,
                    version=str(builder.version),system_model=str(getattr(builder,'system_model','cutoff')),suppressions=()).validate()
                target_cycles = {frozenset(tuple(k) for k in issue.actual) for issue in probe.issues if issue.rule_id == 'GRAPH.NEW_FORBIDDEN_CYCLE'}
                if any(not any(cycle <= whole for whole in set(cycles)|set(new_cycles)) for cycle in target_cycles):
                    raise ValueError('Unreviewed targeted CCS cycle')
                from dataclasses import replace
                intent = replace(intent,baseline_cycles=frozenset(set(intent.baseline_cycles)|target_cycles))
                original = [getter(meta) if key(meta) in replacements else meta for meta in identities]
                linking._certify_linked_store(builder,working,staged,validation,intent,[aid for aid,_ in records],original,receipt)
                receipt['reviewed_capture_steam_cycles'] = len(new_cycles)
                persisted = scene.get('_inventory_checkpoint') is not None
                checkpoint = None
                if persisted:
                    if hasattr(staged,'_scenario_cache_compatibility'):staged._scenario_cache_compatibility = False
                    destination = directory/'inventory_stores'/f'ccs_{uuid4().hex}.inventory-store'
                    destination.parent.mkdir(parents=True,exist_ok=True)
                    checkpoint = staged.checkpoint(destination)
                    if checkpoint is None:raise ValueError('CCS inventory checkpoint was not saved')
                    working['_inventory_checkpoint'] = checkpoint
                if scene.get('mapping'):
                    hydrate = getattr(api,'_hydrate_scenario_mapping',None);compact = getattr(api,'_compact_scenario_mapping',None)
                    activities = getattr(getattr(staged,'_state',None),'activities',None)
                    if not callable(hydrate) or activities is None or (persisted and not callable(compact)):
                        raise ValueError('Cannot rebind CCS inventory mapping')
                    mapping = hydrate(scene['mapping'],activities)
                    working['mapping'] = compact(mapping,staged,checkpoint) if persisted else mapping
                if persisted:working.pop('_inventory_store',None)
            else:working['database'] = [replacements.get(key(ds),ds) for ds in identities]
            pending.append((scene,working,receipt))
        for source,h in plan.get('source_sha256',{}).items():
            if digest(source) != h:raise ValueError('CCS input changed during update')
        for _,working,receipt in pending:
            path = directory/f'ccs_{receipt["case"]}_{receipt["year"]}_{uuid4().hex}.json'
            receipt['report_path'] = str(path.resolve())
            path.write_text(json.dumps(receipt,indent=2,allow_nan=False)+'\n')
            working[MARKER] = receipt
        for scene,working,_ in pending:scene.clear();scene.update(working)
    except BaseException:
        if saved is not None:registry.clear();registry.update(saved)
        elif hasattr(builder,'_validation_reports'):del builder._validation_reports
        raise
    reports = [receipt for _,_,receipt in pending]
    for r in reports:
        if r['enabled']:print(f'Port flue-gas CCS: {r["case"]} {r["year"]}: {r["captured_kg_year"]/1e9:.6g} Mt captured; {r["capture_steam_TJ"]:.6g} TJ steam',flush=True)
    return reports

def attach_capture(builder, *, plan_path, report_dir, switch=True):
    if getattr(builder,'_por_flue_gas_ccs_attached',False):return False
    path = Path(plan_path);fingerprint = digest(path);plan = json.loads(path.read_text())
    original = builder.update
    @wraps(original)
    def update(*args,**kwargs):
        if digest(path) != fingerprint:raise ValueError('Frozen CCS plan changed')
        result = original(*args,**kwargs)
        builder.por_flue_gas_ccs_reports = apply_capture(builder,plan,report_dir=report_dir,switch=switch)
        return result
    builder.update = update;builder._por_flue_gas_ccs_attached = True
    for name in ('write_db_to_brightway','write_db_to_matrices'):
        export = getattr(builder,name,None)
        if not callable(export):continue
        def guard(function):
            @wraps(function)
            def checked(*args,**kwargs):
                if digest(path) != fingerprint:raise ValueError('Frozen CCS plan changed before export')
                for scene in builder.scenarios:
                    if any(getattr(e.get('data'),'descriptor',{}).get('name') == 'itom_por' for e in scene.get('external scenarios',[])) and MARKER not in scene:
                        raise ValueError('CCS preflight did not run before export')
                return function(*args,**kwargs)
            return checked
        setattr(builder,name,guard(export))
    return True
