"""Port validator coverage using synthetic source workbooks only."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
import pandas as pd
import yaml
from test_por_market_variables import fixture
from lca_transience.cases.por.por_market_variables import extend_port_market_variables
from lca_transience.cases.por.por_input_validation import check_scenario_variables, sha256


class PortScenarioValidation(unittest.TestCase):
    def setUp(self):
        self.tmp=TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name);old,sources=fixture()
        self.data=extend_port_market_variables(old,sources)['data']
        paths={}
        for scenario,sheets in sources.items():
            p=self.root/(scenario+'.xlsx')
            with pd.ExcelWriter(p,engine='openpyxl') as writer:
                for name,frame in sheets.items():frame.to_excel(writer,sheet_name=name,index=False)
            paths[scenario]=str(p.resolve())
        self.audit={'source_sha256':{p:sha256(p) for p in paths.values()},
                    'port_market_flows':{'source_files_by_scenario':paths}}
        self.derived='Material Input|hydrogen|hydrogen_separation_membrane|from|retrofit_MTA_with_loop|mode1'
        self.steam='Energy Output|steam|MTO_with_loop|mode1'
        self.config=self.root/'config.yaml';self.config.write_text(yaml.safe_dump({'production pathways':{
            'steam':{'production volume':{'variable':self.steam}},
            'heat':{'production volume':{'variable':'Energy Output|HT_heat|MTO_with_loop|mode1'}},
            'hydrogen':{'production volume':{'variable':self.derived}}}}))

    def validate(self,data=None,audit=None):
        return check_scenario_variables(self.config,self.data if data is None else data,
                                        converter_audit=self.audit if audit is None else audit)

    def test_TJ_energy_and_derived_rows_pass_without_derived_aggregate(self):
        self.assertFalse(self.data.variables.eq(self.derived.rsplit('|',1)[0]).any())
        self.assertEqual(self.validate()['rows'],len(self.data))

    def test_wrong_material_and_energy_units_rejected(self):
        for variable,unit in [(self.steam,'kt/yr'),(self.derived,'TJ/yr'),(self.steam,'megajoule')]:
            f=self.data.copy();f.loc[f.variables.eq(variable),'unit']=unit
            with self.subTest(variable=variable,unit=unit),self.assertRaisesRegex(ValueError,'annual units'):
                self.validate(f)

    def test_ordinary_energy_modes_still_require_aggregate_and_sum(self):
        base=self.steam.rsplit('|',1)[0]
        for missing in (False,True):
            f=self.data.copy()
            if missing:f=f.loc[~f.variables.eq(base)]
            else:f.loc[f.variables.eq(base),2035]+=1
            with self.subTest(missing=missing),self.assertRaisesRegex(ValueError,'do not reconcile|differs'):
                self.validate(f)

    def test_bad_derived_quantity_rejected(self):
        f=self.data.copy();f.loc[f.variables.eq(self.derived),2035]+=1
        with self.assertRaisesRegex(ValueError,'differs|proportional'):self.validate(f)

    def test_missing_unmapped_derived_and_producer_rows_rejected(self):
        for variable in ['Material Use|cracker_H2|hydrogen_separation_membrane|from|retrofit_MTA_with_loop|mode2',
                         'Intermediate Product_by_product|cracker_H2|retrofit_MTA_with_loop|mode2']:
            f=self.data.loc[~self.data.variables.eq(variable)]
            with self.subTest(variable=variable),self.assertRaisesRegex(ValueError,'Missing/extra|source rows'):
                self.validate(f)

    def test_source_audit_and_fingerprints_required(self):
        with self.assertRaisesRegex(ValueError,'source audit'):self.validate(audit={})
        p=Path(self.audit['port_market_flows']['source_files_by_scenario']['CL']);p.write_bytes(b'changed source')
        with self.assertRaisesRegex(ValueError,'fingerprint mismatch'):self.validate()

    def test_duplicate_different_unit_does_not_evade_coordinate_check(self):
        row=self.data.loc[self.data.variables.eq(self.derived)].iloc[[0]].copy();row['unit']='TJ/yr'
        f=pd.concat([self.data,row],ignore_index=True)
        with self.assertRaisesRegex(ValueError,'duplicate scenario'):self.validate(f)
