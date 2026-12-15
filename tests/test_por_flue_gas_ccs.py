"""Capture tests with invented coefficients; no source inventories or run records."""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from lca_transience.cases.por import por_flue_gas_ccs as ccs
from lca_transience.cases.por.por_steam_market import key

def activity(name,product,unit='kilogram',exchanges=()):
    return dict(name=name,**{'reference product':product},unit=unit,location='NL',
                database='toy',code=name,exchanges=list(exchanges))
def feed(ds,amount):
    return dict(name=ds['name'],product=ds['reference product'],unit=ds['unit'],location='NL',
                type='technosphere',amount=amount,input=('toy',ds['code']))
def fixture():
    fossil=dict(name=ccs.CO2[0],amount=6.,unit='kilogram',type='biosphere',categories=('air',),input=('bio','fossil'))
    bio=dict(name=ccs.CO2[1],amount=4.,unit='kilogram',type='biosphere',categories=('air',),input=('bio','bio'))
    emitter=activity('emitter','chemical',exchanges=[fossil,bio])
    outside=activity('outside','steam (por)','megajoule')
    own=activity('own','steam (por)','megajoule')
    placeholder=activity('placeholder','steam (por)','megajoule')
    market=activity('market','steam (por)','megajoule',[feed(own,.25),feed(outside,.75)])
    capture=activity('capture','captured CO2',exchanges=[feed(placeholder,8.0)])
    plan=dict(capture_rate=.9,capture_activity=capture,capture_steam_MJ_per_kg=8.0,
        emitters=[dict(identity=key(emitter),eligible_CO2_kg_per_unit=5.,**{'class':'our blocks'})],
        steam_plan=dict(market='market',placeholder=placeholder,outside_supplier=dict(name='outside')),
        steam_balance=[dict(scenario='CL',year=y,demand_TJ=400.,own_production_TJ=100.,outside_TJ=300.) for y in ccs.YEARS],
        volumes=[dict(scenario='CL',year=y,emitter=0,activity_volume=1e6) for y in ccs.YEARS])
    return [emitter,outside,own,placeholder,market,capture],plan

def apply(db,plan,case='CL',year=2035,switch=True):
    return ccs.plan_capture(db,lambda d:d,plan,case,year,switch=switch)

class CaptureTests(unittest.TestCase):
    def test_scenario_year_gate_and_off_are_identical(self):
        db,plan=fixture();before=deepcopy(db)
        for case in ('CL','OCE'):
            for year in (2030,2035,2040,2045,2050,2055):
                for switch in (True,False):
                    changes,receipt=apply(db,plan,case,year,switch)
                    active=case=='CL' and year in ccs.YEARS and switch
                    self.assertEqual(bool(changes),active)
                    self.assertEqual(receipt['enabled'],active)
        self.assertEqual(db,before)

    def test_capture_residual_units_and_origin_split(self):
        db,plan=fixture();changes,r=apply(db,plan)
        e=changes[key(db[0])]['exchanges'];row=r['activities'][0]
        self.assertEqual(row['captured_CO2'],4.5)
        self.assertEqual(row['residual_eligible_CO2'],.5)
        self.assertEqual(row['total_direct_CO2']-row['residual_direct_CO2'],4.5)
        self.assertAlmostEqual(e[0]['amount']/e[1]['amount'],6/4)
        self.assertEqual(e[-1]['unit'],'kilogram')
        self.assertEqual(e[-1]['amount'],4.5)
        self.assertEqual(r['capture_steam_TJ'],36.0)
        self.assertAlmostEqual(r['outside_steam_TJ'],336.0)
        self.assertAlmostEqual(sum(s['after'] for s in r['steam_shares']),1.)
        self.assertEqual(changes[key(db[-1])]['exchanges'][0]['amount'],8.0)
        self.assertEqual(changes[key(db[-1])]['exchanges'][0]['name'],'market')

    def test_missing_zero_outside_edge_is_added_after_capture_demand(self):
        db,plan=fixture()
        db[-2]['exchanges']=[feed(db[2],1.)]
        for b in plan['steam_balance']:
            b.update(demand_TJ=95.,own_production_TJ=100.,outside_TJ=0.)
        changes,r=apply(db,plan)
        self.assertAlmostEqual(r['steam_demand_without_capture_TJ'],95.)
        self.assertAlmostEqual(r['new_steam_demand_TJ'],131.0)
        self.assertAlmostEqual(r['outside_steam_TJ'],31.0)
        outside=[e for e in changes[key(db[-2])]['exchanges'] if e.get('name')=='outside']
        self.assertEqual(len(outside),1)
        self.assertAlmostEqual(outside[0]['amount'],31.0/131.0)
        self.assertTrue(r['outside_supplier_added'])
        self.assertEqual(len(db[-2]['exchanges']),1)

    def test_outside_edge_retained_at_zero_when_capture_fits_in_surplus(self):
        db,plan=fixture();db[-2]['exchanges']=[feed(db[2],1.)]
        for b in plan['steam_balance']:
            b.update(demand_TJ=20.,own_production_TJ=100.,outside_TJ=0.)
        changes,r=apply(db,plan)
        outside=[e for e in changes[key(db[-2])]['exchanges'] if e.get('name')=='outside']
        self.assertEqual(len(outside),1);self.assertEqual(outside[0]['amount'],0.)
        self.assertEqual(r['outside_steam_TJ'],0.)
        self.assertAlmostEqual(sum(x['after'] for x in r['steam_shares']),1.)

    def test_all_direct_rule_and_compartments(self):
        db,plan=fixture();plan['emitters'][0]['eligible_CO2_kg_per_unit']=None
        db[0]['exchanges'][0]['categories']=['air']
        _,r=apply(db,plan)
        self.assertEqual(r['activities'][0]['captured_CO2'],9.)
        self.assertAlmostEqual(r['activities'][0]['residual_direct_CO2'],1.)

    def test_all_direct_decision_overrides_flue_coefficient_after_origin_split(self):
        db,plan=fixture()
        plan['emitters'][0].update(flow=ccs.ALL_DIRECT_FLOW,
                                  eligible_CO2_kg_per_unit=5.,label_in_inventory=ccs.CO2[0])
        uptake=dict(name='Carbon dioxide, in air',amount=12.,unit='kilogram',
                    type='biosphere',categories=('natural resource','in air'))
        db[0]['exchanges'].append(uptake)
        changes,receipt=apply(db,plan)
        rows=changes[key(db[0])]['exchanges'];audit=receipt['activities'][0]
        self.assertAlmostEqual(rows[0]['amount'],.6)
        self.assertAlmostEqual(rows[1]['amount'],.4)
        self.assertEqual(rows[2],uptake)
        self.assertAlmostEqual(rows[-1]['amount'],9.)
        self.assertEqual(audit['eligible_CO2'],10.)
        self.assertEqual(audit['inventory_flue_CO2_kg_per_unit'],5.)
        self.assertEqual(audit['selected_flow'],ccs.ALL_DIRECT_FLOW)

    def test_named_biogenic_flow_preserves_fossil_and_uptake(self):
        db,plan=fixture()
        plan['emitters'][0].update(flow=ccs.CO2[1],eligible_CO2_kg_per_unit=4.)
        uptake=dict(name='Carbon dioxide, in air',amount=12.,unit='kilogram',
                    type='biosphere',categories=('natural resource','in air'))
        db[0]['exchanges'].append(uptake)
        changes,receipt=apply(db,plan)
        rows=changes[key(db[0])]['exchanges']
        self.assertEqual(rows[0]['amount'],6.)
        self.assertAlmostEqual(rows[1]['amount'],.4)
        self.assertEqual(rows[2],uptake)
        self.assertAlmostEqual(rows[-1]['amount'],3.6)
        audit=receipt['activities'][0]
        self.assertEqual(audit['selected_flow'],ccs.CO2[1])
        self.assertEqual(audit['fossil_after'],6.)
        self.assertAlmostEqual(audit['nonfossil_after'],.4)
        self.assertEqual(db[0]['exchanges'][1]['amount'],4.)

    def test_named_flow_cannot_capture_from_other_origin(self):
        db,plan=fixture()
        plan['emitters'][0].update(flow=ccs.CO2[1],eligible_CO2_kg_per_unit=5.)
        with self.assertRaisesRegex(ValueError,'exceeds named direct flow'):
            apply(db,plan)
        plan['emitters'][0].update(flow='Carbon dioxide, in air')
        with self.assertRaisesRegex(ValueError,'Unsupported CCS flow'):
            apply(db,plan)

    def test_new_recipe_bindings_keep_physical_modes(self):
        expected={'CRK_naphtha_default':('naphtha_steam_cracker_default_default',1),
                  'CRK_naphtha_retrofit_m1':('retrofit_naphtha_cracker',1),
                  'CRK_naphtha_retrofit_m2':('retrofit_naphtha_cracker',2),
                  'CRK_gasoil_retrofit':('retrofit_gasoil_cracker',1),
                  'BIO_m1':('gasification_of_biomass_pyro_EF',1),
                  'BIO_m4':('gasification_of_biomass_pyro_EF',4)}
        for recipe,binding in expected.items():
            self.assertEqual(ccs.recipe_binding(recipe),binding)

    def test_double_application_is_rejected(self):
        db,plan=fixture();changes,_=apply(db,plan)
        transformed=[changes.get(key(d),d) for d in db]
        with self.assertRaisesRegex(ValueError,'already applied'):apply(transformed,plan)
        db[0]['exchanges'].append(feed(db[-1],4.5))
        with self.assertRaisesRegex(ValueError,'double application'):apply(db,plan)

    def test_invalid_eligible_units_and_missing_volumes_fail(self):
        for bad in ('eligible','unit','volume'):
            db,plan=fixture()
            if bad=='eligible':plan['emitters'][0]['eligible_CO2_kg_per_unit']=11.
            if bad=='unit':db[0]['exchanges'][0]['unit']='gram'
            if bad=='volume':plan['volumes']=[]
            with self.assertRaises(ValueError):apply(db,plan)
        self.assertEqual(ccs._factor('TJ/yr','megajoule'),1e6)
        self.assertAlmostEqual(ccs._factor('TJ/yr','kilowatt hour'),1e6/3.6)
        with self.assertRaises(ValueError):ccs._factor('kt/yr','megajoule')

    def test_native_store_retains_capture_and_source(self):
        from premise.inventory_store import create_inventory_store
        from lca_transience.cases.por.por_carbon_emissions import MARKER as CARBON_MARKER
        db,plan=fixture()
        db[2]['exchanges'].append(dict(db[0]['exchanges'][0],amount=.1))
        plan['emitters'].append(dict(identity=key(db[2]),eligible_CO2_kg_per_unit=.1,**{'class':'our blocks'}))
        plan['volumes'] += [dict(scenario='CL',year=y,emitter=1,activity_volume=1e8) for y in ccs.YEARS]
        for ds in db:
            ds['exchanges'].insert(0,dict(type='production',name=ds['name'],product=ds['reference product'],
                location='NL',unit=ds['unit'],amount=1))
        store=create_inventory_store(db,backend='compact',scenario_identity='ccs-test')
        package=SimpleNamespace(descriptor={'name':'itom_por'})
        scene={'_inventory_store':store,'applied functions':['external'],'year':2035,
               'external scenarios':[dict(scenario='CL',data=package)],CARBON_MARKER:{}}
        builder=SimpleNamespace(scenarios=[scene],version='3.12',system_model='cutoff',
            _validation_reports={},_scenario_identity=lambda s:'ccs-test',
            _validation_source_fingerprint=lambda:'source',_validation_iam_fingerprint=lambda s:'iam')
        with TemporaryDirectory() as tmp:
            reports=ccs.apply_capture(builder,plan,report_dir=Path(tmp))
            self.assertAlmostEqual(reports[0]['captured_kg_year'],13.5e6)
            first=list(store.iter_activity_ids())[0]
            self.assertEqual(store.activity(first).to_dict()['exchanges'][1]['amount'],6.)
            changed=scene['_inventory_store'].activity(first).to_dict()
            self.assertAlmostEqual(changed['exchanges'][1]['amount'],3.3)
            self.assertEqual(changed['exchanges'][-1]['name'],'capture')

    def test_second_transform_on_columnar_checkpoint_and_persistence(self):
        from premise.inventory_store import create_inventory_store
        from lca_transience.integration.premise_compat import open_inventory_store
        from lca_transience.cases.por import por_supplier_linking as links
        from lca_transience.cases.por.por_carbon_emissions import MARKER as CARBON_MARKER
        db,plan=fixture()
        for ds in db:
            ds['exchanges'].insert(0,dict(type='production',name=ds['name'],product=ds['reference product'],location='NL',unit=ds['unit'],amount=1))
        with TemporaryDirectory() as tmp:
            initial=create_inventory_store(db,backend='compact',scenario_identity='ccs-test')
            checkpoint=initial.checkpoint(Path(tmp)/'initial.inventory-store')
            opened=open_inventory_store({'_inventory_checkpoint':checkpoint},links._inventory_store_api())
            source=opened.fork(scenario_identity='ccs-test');first=list(source.iter_activity_ids())[0]
            with source.transaction('preceding-carbon-adapter') as tx:
                tx.patch_activity(first,{'exchanges':source.activity(first).to_dict()['exchanges']})
            # Invent a noncontiguous reserved-ID gap and preserve the counter.
            source._state.next_exchange_id += 17
            reserved_next = source._state.next_exchange_id
            package=SimpleNamespace(descriptor={'name':'itom_por'})
            def builder(scene):
                return SimpleNamespace(scenarios=[scene],version='3.12',system_model='cutoff',
                    _validation_reports={},_scenario_identity=lambda s:'ccs-test',
                    _validation_source_fingerprint=lambda:'source',_validation_iam_fingerprint=lambda s:'iam')
            scene=dict(_inventory_store=source,year=2035,**{CARBON_MARKER:{},'applied functions':['external'],
                'external scenarios':[dict(scenario='CL',data=package)]})
            ccs.apply_capture(builder(scene),plan,report_dir=Path(tmp)/'first')
            changed=scene['_inventory_store'].activity(first).to_dict()
            self.assertAlmostEqual(changed['exchanges'][1]['amount'],3.3)
            self.assertEqual(source.activity(first).to_dict()['exchanges'][1]['amount'],6.)
            self.assertEqual(source._state.next_exchange_id,reserved_next)
            self.assertIn(reserved_next,scene['_inventory_store'].activity(first).exchange_ids)
            gap_checkpoint=source.checkpoint(Path(tmp)/'reserved-gap.inventory-store')
            persisted=dict(_inventory_checkpoint=gap_checkpoint,year=2035,**{CARBON_MARKER:{},'applied functions':['external'],
                'external scenarios':[dict(scenario='CL',data=package)],'mapping':{'external':{'emitter':[db[0]]}}})
            ccs.apply_capture(builder(persisted),plan,report_dir=Path(tmp)/'persisted')
            self.assertNotIn('_inventory_store',persisted)
            self.assertNotEqual(persisted['_inventory_checkpoint'],checkpoint)
            reopened=open_inventory_store(persisted,links._inventory_store_api())
            self.assertAlmostEqual(reopened.activity(first).to_dict()['exchanges'][1]['amount'],3.3)

if __name__=='__main__':unittest.main()
