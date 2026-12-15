"""Synthetic, input-independent M2 quantity and selective-linking checks."""
from copy import deepcopy
from contextlib import ExitStack, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import importlib.util
import unittest

import pandas as pd

from lca_transience.cases.por.por_steam_market import quantities, link_buyers, recipe_binding, MERGED_HEAT


def fixture():
    data = pd.DataFrame([dict(model='toy', scenario=s, region='NL', variables='Final Product|x|factory',
                              unit='kt/yr', **{'2035': 100., '2050': 100.}) for s in ('CL','OCE')])
    cols = ['LOCATION','TECHNOLOGY','PRODUCT','MODE_OF_OPERATION','YEAR']
    sources = {s: dict(production_volume=pd.DataFrame([
        ['Rotterdam','factory','x',1,y,500.] for y in (2035,2050)], columns=cols+['LocalProductionByMode']),
        use_volume=pd.DataFrame([['Rotterdam','MTO_with_loop','methanol',2,y,200.] for y in (2035,2050)],
                                columns=cols+['LocalUseByMode'])) for s in ('CL','OCE')}
    buyer = dict(activity='factory', reference_product='x', location='NL', group='native_allowlist',
                 technology='factory', mode=1, volume_product='x', activity_unit='kilogram', amount_per_unit=1.,
                 steam_input=dict(zip(('name','reference_product','unit','location'), MERGED_HEAT)))
    plan = dict(market='market for steam (por)', buyers=[buyer], own_producers=[dict(activity='steam producer',
                technology='MTO_with_loop', mode=2, per='t external methanol', steam_yield_GJ=2.,
                variable='Energy Output|steam|MTO_with_loop|mode2|inventory_basis')],
                outside_supplier=dict(variable='Energy Supply|steam|outside_port|inventory_basis'))
    return data, sources, plan


def activity(name, product, unit='kilogram', location='NL', exchanges=None):
    return dict(name=name, **{'reference product': product}, unit=unit, location=location, exchanges=exchanges or [])


class SteamMarketTests(unittest.TestCase):
    def test_keep_named_outside_supplier_without_changing_positive_shares(self):
        _,_,plan=fixture();plan['buyers']=[];plan['outside_supplier']['name']='outside'
        own=activity('own','steam (por)',unit='megajoule')
        outside=activity('outside','steam (por)',unit='megajoule')
        market=activity(plan['market'],'steam (por)',unit='megajoule',exchanges=[
            dict(name='own',product='steam (por)',location='NL',unit='megajoule',amount=1.,type='technosphere')])
        db=[own,outside,market];before=deepcopy(db)
        result,audit=link_buyers(db,plan);self.assertEqual(db,before)
        edges=result[-1]['exchanges'];self.assertEqual(edges[0]['amount'],1.)
        self.assertEqual(edges[-1]['name'],'outside');self.assertEqual(edges[-1]['amount'],0.)
        again,_=link_buyers(result,plan);self.assertEqual(again,result)
        bad=deepcopy(result);bad[-1]['exchanges'].append(deepcopy(edges[-1]))
        with self.assertRaisesRegex(ValueError,'Duplicate outside'):link_buyers(bad,plan)

    def test_biomass_steam_uses_dry_feed_and_rejects_methanol_basis(self):
        data,sources,plan=fixture()
        for sheets in sources.values():
            f=sheets['use_volume'];f.loc[:,'TECHNOLOGY']='gasification_of_biomass_pyro_EF'
            f.loc[:,'MODE_OF_OPERATION']=4;f.loc[:,'PRODUCT']='lignocellulosic_residue'
        producer=plan['own_producers'][0]
        producer.update(technology='gasification_of_biomass_pyro_EF',mode=4,
                        per='t external methanol')
        with self.assertRaisesRegex(ValueError,'Invalid biomass steam basis'):
            quantities(data,sources,plan)
        producer['per']='t dry biomass'
        result=quantities(data,sources,plan)
        self.assertTrue((result['producers']['production_TJ']==80.).all())

    def test_capture_buyer_demand_is_deferred_to_model_capture(self):
        data,sources,plan=fixture()
        before=quantities(data,sources,plan)
        plan['buyers'].append(dict(activity='capture',dynamic_demand='flue_gas_ccs'))
        after=quantities(data,sources,plan)
        pd.testing.assert_frame_equal(before['data'],after['data'])
        pd.testing.assert_frame_equal(before['balance'],after['balance'])

    def test_source_quantities_units_and_original_rows(self):
        data, sources, plan = fixture()
        result = quantities(data, sources, plan)
        pd.testing.assert_frame_equal(result['data'].iloc[:len(data)].reset_index(drop=True), data)
        for r in result['balance'].itertuples():
            self.assertEqual(r.own_production_TJ, 80.)
            self.assertEqual(r.demand_TJ, 100.)
            self.assertEqual(r.outside_TJ, 20.)
            self.assertEqual(r.own_share + r.outside_share, 1.)

    def test_surplus_is_reported_not_rescaled_into_demand(self):
        data, sources, plan = fixture()
        plan['buyers'][0]['amount_per_unit'] = .1
        row = quantities(data, sources, plan)['balance'].iloc[0]
        self.assertEqual(row.outside_TJ, 0.)
        self.assertEqual(row.unassigned_surplus_TJ, 70.)
        self.assertEqual(row.own_share, 1.)

    def test_kg_interface_counted_once_and_kwh_conversion(self):
        data, sources, plan = fixture()
        plan['buyers'][0]['steam_input'].update(unit='kilogram', MJ_per_kg=2.0)
        result = quantities(data, sources, plan)
        self.assertEqual(result['balance'].iloc[0].demand_TJ, 200.)
        plan['buyers'][0]['activity_unit'] = 'kilowatt hour'
        plan['buyers'][0]['steam_input'].update(unit='megajoule', MJ_per_kg=1.)
        self.assertAlmostEqual(quantities(data, sources, plan)['balance'].iloc[0].demand_TJ, 100./3.6)

    def test_duplicate_export_and_bad_source_rejected(self):
        data, sources, plan = fixture()
        first = quantities(data, sources, plan)['data']
        with self.assertRaisesRegex(ValueError, 'Duplicate'): quantities(first, sources, plan)
        sources['CL']['use_volume'].loc[0,'LocalUseByMode'] = float('nan')
        with self.assertRaises(ValueError): quantities(data, sources, plan)

    def test_recipe_grammar_is_explicit(self):
        self.assertEqual(recipe_binding('FB_1a_m2'), ('gasification_of_plastic_waste_FB_1a',2))
        self.assertEqual(recipe_binding('pyrolysis_1_m2'), ('plastic_waste_pyrolysis_1',2))
        with self.assertRaises(ValueError): recipe_binding('unreviewed')

    def test_positive_unconfigured_producer_fails_but_inactive_zero_is_retained(self):
        data, sources, plan = fixture()
        plan['own_producers'][0]['market_included'] = False
        plan['native_reference'] = {'valid_run_years': [2035,2050]}
        with self.assertRaisesRegex(ValueError, 'absent from the YAML'): quantities(data,sources,plan)
        for sheets in sources.values(): sheets['use_volume']['LocalUseByMode'] = 0.
        result = quantities(data,sources,plan)
        self.assertTrue(result['producers'].empty)

    def test_converter_resolves_inventory_basis_before_mode_completion(self):
        import yaml
        root = Path(__file__).resolve().parents[1]
        spec = importlib.util.spec_from_file_location('synthetic_steam_converter', root/'0_convert_ITOM_por_to_iamc.py')
        converter = importlib.util.module_from_spec(spec); spec.loader.exec_module(converter)
        _, sources, plan = fixture()
        for sheets in sources.values():
            sheets['products'] = pd.DataFrame({'PRODUCT':['x','methanol','steam'],
                                               'type':['intermediates','material input','energy input']})
            sheets['input_factors'] = sheets['output_factors'] = pd.DataFrame()
            for direction in ('transport_to_PoR','transport_from_PoR'):
                sheets[direction] = pd.DataFrame(columns=['PRODUCT','YEAR','Transport'])
        var = plan['own_producers'][0]['variable']
        config = {'production pathways': {'steam': {'production volume': {'variable':var}},
                                         'physical': {'production volume': {'variable':'Energy Output|steam|MTO_with_loop|mode2'}},
                                         'FE_demo': {'production volume': {'variable':'Final Product|test|route'}}}}
        with TemporaryDirectory() as tmp, ExitStack() as stack, redirect_stdout(StringIO()):
            folder = Path(tmp); paths={s:folder/(s+'.xlsx') for s in sources}
            for p in paths.values():p.write_bytes(b'synthetic')
            cfg=folder/'config.yaml';cfg.write_text(yaml.safe_dump(config))
            stack.enter_context(patch.object(converter.pd,'read_excel',side_effect=lambda p,**kw:sources[Path(p).stem]))
            for name in ('verify_px_extraction_yield','validate_px_source_flows'):
                stack.enter_context(patch.object(converter,name))
            stack.enter_context(patch.object(converter,'annual_raw_px_use',return_value=pd.DataFrame()))
            stack.enter_context(patch.object(converter,'reconcile_px_terminal_purity',side_effect=lambda f,_:(f,[])))
            stack.enter_context(patch('lca_transience.cases.por.por_steam_market.resolve_plan',return_value=plan))
            result=converter.main(config_path=cfg, scenario_inputs=paths, write=False, port_market_flows=True,
                                  steam_market_config=folder/'sidecar.json', steam_native_reference=folder/'reference.json')
        selected=result['data'].loc[result['data'].variables.eq(var)]
        self.assertEqual(len(selected),2)
        self.assertTrue(selected[2035].eq(80.).all())
        self.assertIn('steam_market',result['audit_data'])

    def test_native_link_is_exact_unchanged_foreign_and_idempotent(self):
        _, _, plan = fixture()
        feed = dict(name=MERGED_HEAT[0], product=MERGED_HEAT[1], unit='megajoule', location='EUR',
                    amount=1., type='technosphere', **{'uncertainty type': 3, 'scale': .2})
        database = [activity('factory','x',exchanges=[feed]), activity('factory','x',location='RER',exchanges=[deepcopy(feed)]),
                    activity(plan['market'],'steam (por)',unit='megajoule')]
        before = deepcopy(database)
        linked, audit = link_buyers(database, plan)
        self.assertEqual(database, before)
        self.assertEqual(linked[1], before[1])
        self.assertEqual(linked[0]['exchanges'][0]['amount'], 1.)
        self.assertEqual(linked[0]['exchanges'][0]['scale'], .2)
        self.assertEqual(linked[0]['exchanges'][0]['name'], plan['market'])
        self.assertEqual(link_buyers(linked, plan)[0], linked)
        self.assertEqual(len(audit), 1)
        for bad in (database[1:], database+[deepcopy(database[0])]):
            with self.assertRaisesRegex(ValueError, 'Missing/duplicate'): link_buyers(bad, plan)
        database[0]['exchanges'][0]['unit'] = 'kilogram'
        with self.assertRaisesRegex(ValueError, 'wrong-unit'): link_buyers(database, plan)

    def test_post_update_policy_uses_same_plan_and_preserves_foreign_copy(self):
        from lca_transience.cases.por.por_supplier_linking import PorLinkingPolicy, link_por_database
        _, _, plan = fixture()
        plan['outside_supplier']['name'] = 'outside wrapper'
        config = {'production pathways': {}, 'markets': [{'name':plan['market'], 'reference product':'steam (por)',
                   'unit':'megajoule', 'includes':[], 'replaces':[]} ]}
        policy = PorLinkingPolicy(config, steam_plan=plan)
        feed = dict(name=MERGED_HEAT[0], product=MERGED_HEAT[1], unit='megajoule', location='EUR', amount=1., type='technosphere')
        database = [activity('factory','x',exchanges=[feed]), activity('factory','x',location='RER',exchanges=[deepcopy(feed)]),
                    activity(plan['market'],'steam (por)',unit='megajoule'),
                    activity(MERGED_HEAT[0],MERGED_HEAT[1],unit='megajoule',location='EUR'),
                    activity('outside wrapper','steam (por)',unit='megajoule')]
        before=deepcopy(database)
        result,audit,_=link_por_database(database,policy)
        self.assertEqual(result[0]['exchanges'][0]['name'],plan['market'])
        self.assertEqual(result[1],before[1])
        self.assertEqual(database,before)
        self.assertTrue(any(r['reason']=='listed_port_steam_buyer' for r in audit))
        # Newly regionalized native copies can initially buy World heat. The
        # existing geographic pass must run before the exact M2 match.
        world=deepcopy(database)
        world[0]['exchanges'][0]['location']='World'
        linked,_,_=link_por_database(world,policy)
        self.assertEqual(linked[0]['exchanges'][0]['name'],plan['market'])


if __name__ == '__main__': unittest.main()
