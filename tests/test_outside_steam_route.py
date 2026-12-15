import unittest
from lca_transience.cases.por.por_steam_market import outside_input_from_blocks

class OutsideRouteTests(unittest.TestCase):
    def fixture(self,location='NL',name='declared steam'):
        plan=dict(outside_supplier={'name':'outside'},market='port steam')
        block=dict(name='outside',**{'reference product':'steam (por)'},unit='megajoule',location='NL',exchanges=[dict(name=name,**{'reference product':'heat'},unit='megajoule',location=location,amount=1,type='technosphere')])
        return plan,[block]
    def test_domestic_and_foreign_routes_remain_explicit(self):
        for loc in ['NL','RER']:
            p,b=self.fixture(loc);self.assertEqual(outside_input_from_blocks(p,b)['location'],loc)
    def test_self_link_and_market_loop_rejected(self):
        for name in ['outside','port steam']:
            with self.assertRaises(ValueError):outside_input_from_blocks(*self.fixture(name=name))
    def test_unit_amount_and_duplicates_rejected(self):
        for field,value in [('unit','kilogram'),('amount',2)]:
            p,b=self.fixture();b[0]['exchanges'][0][field]=value
            with self.assertRaises(ValueError):outside_input_from_blocks(p,b)
        p,b=self.fixture()
        with self.assertRaises(ValueError):outside_input_from_blocks(p,b+b)
