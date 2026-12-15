"""Explicit rebuilt-block origins and existing pool tracing; synthetic public data."""
from copy import deepcopy
import unittest
import yaml
from lca_transience.cases.por import por_carbon_emissions as a


def ds(name, product, unit='kilogram', exchanges=()):
 return dict(name=name, **{'reference product':product},unit=unit,location='NL',exchanges=list(exchanges))
def feed(d,q):return dict(name=d['name'],product=d['reference product'],unit=d['unit'],location=d['location'],type='technosphere',amount=q)
def co2(q=2.,name='Carbon dioxide, fossil',categories=('air',)):
 return dict(name=name,amount=q,type='biosphere',unit='kilogram',categories=categories,input=('bio','original'))
def fixture(share=.25,allocation='energy'):
 p=yaml.safe_load(a.POLICY.read_text());tail=f'{allocation} allocation (por)'
 fossil=ds('cracker heavy by-products, naphtha cracker default, ITOM-based, '+tail,'cracker heavy by-products (por)',exchanges=[co2()])
 ft=ds('cracker heavy by-products, naphtha cracker retrofit, mode 2, ITOM-based, '+tail,'cracker heavy by-products (por)',exchanges=[co2(),co2(-3.,'Carbon dioxide, in air',('natural resource','in air'))])
 market=ds('market for cracker heavy by-products (por)','cracker heavy by-products (por)',exchanges=[feed(fossil,1-share),feed(ft,share)])
 gas=ds('syngas CO component, from cracker HFO gasification, mode 1, stage-based, '+tail,'syngas, CO component (por)',exchanges=[feed(market,.7),co2(4.)])
 bio=ds('syngas CO component, from biomass gasification, mode 4, ITOM-based, '+tail,'syngas, CO component (por)',exchanges=[co2(5.,'Carbon dioxide, non-fossil'),co2(-6.,'Carbon dioxide, in air',('natural resource','in air'))])
 syngas=ds('market for syngas, CO component (por)','syngas, CO component (por)',exchanges=[feed(gas,.8),feed(bio,.2)])
 declared={d['name'] for d in [fossil,ft,gas,bio]}
 spec=dict(policy=p,declared=declared,active=declared,case='CL',year=2050,signature='test',source_sha256={},expected_methanol={},expected_carbon_markets={market['name']:dict(product=market['reference product'],providers={fossil['name']:1-share,ft['name']:share}),syngas['name']:dict(product=syngas['reference product'],providers={gas['name']:.8,bio['name']:.2})})
 return [fossil,ft,market,gas,bio,syngas],spec

def plan(db,spec):return a.plan_carbon_emissions(db,lambda d:d,spec,{('Carbon dioxide, non-fossil','air','unspecified','kilogram'):'nf'})
class RebuiltOrigins(unittest.TestCase):
 def test_both_sets_explicit_labels_uptake_and_idempotence(self):
  for al in ['energy','economic']:
   db,s=fixture(allocation=al);before=deepcopy(db);changes,r=plan(db,s)
   self.assertEqual(db,before);self.assertEqual(len(changes),2)
   ft=changes[a._key(db[1])];gas=changes[a._key(db[3])]
   self.assertEqual(sum(e['amount'] for e in ft['exchanges'] if e['name']=='Carbon dioxide, non-fossil'),2.)
   self.assertIn(before[1]['exchanges'][1],ft['exchanges'])
   self.assertNotIn(a._key(db[0]),changes);self.assertNotIn(a._key(db[4]),changes)
   self.assertAlmostEqual(sum(e['amount'] for e in gas['exchanges'] if e['name']=='Carbon dioxide, non-fossil'),1.)
   updated=[changes.get(a._key(d),d) for d in db];again,_=plan(updated,s);self.assertEqual(again,{})
 def test_pool_shares_and_biomass_pass_downstream_without_double_uptake(self):
  for share in [.1,.8]:
   db,s=fixture(share);supply=a.CarbonSupply(db,lambda d:d,s['policy']);x=supply.origins(db[-1]);self.assertAlmostEqual(x[1],.2);self.assertAlmostEqual(x[2],.8*share);self.assertAlmostEqual(x[0],.8*(1-share))
 def test_all_product_units_and_explicit_fossil_families(self):
  db,s=fixture()
  for frag in ['naphtha cracker retrofit, mode 1, ITOM-based','gasoil cracker retrofit, ITOM-based']:
   for unit in ['kilogram','megajoule','kilowatt hour']:
    d=ds('utility, '+frag+', energy allocation (por)','utility',unit,[co2()]);db.append(d);s['declared'].add(d['name']);s['active'].add(d['name'])
  changes,r=plan(db,s)
  for row in r['activities']:
   if row['process'] in ['CRK_naphtha_default','CRK_naphtha_retrofit_m1','CRK_gasoil_retrofit']:self.assertEqual(row['fossil_label_CO2'],row['total_CO2'])
 def test_foreign_names_not_matched_and_invalid_biomass_not_masked(self):
  db,s=fixture();foreign=deepcopy(db[1]);foreign['location']='DE';self.assertIsNone(a._process_rule(foreign,s['policy'])[1])
  db[4]['exchanges'].append(co2(.1))
  with self.assertRaisesRegex(ValueError,'no-change rule'):plan(db,s)
 def test_bad_pool_shares_fail(self):
  db,s=fixture();db[2]['exchanges'][0]['amount']=.5
  with self.assertRaisesRegex(ValueError,'does not sum'):plan(db,s)
