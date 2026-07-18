import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from pubnl_extract.models import (
    DemandScope,
    PeakValue,
    RawNumber,
    TemplateFamily,
    to_json_dict,
)


class ModelContractTests(unittest.TestCase):
    def test_raw_dash_stays_auditable_null(self):
        value = RawNumber(raw="-", value=None, unit="MW")
        self.assertEqual(to_json_dict(value), {"raw": "-", "value": None, "unit": "MW"})

    def test_peak_keeps_demand_scope(self):
        peak = PeakValue(
            demand_mw=1362.0,
            time_local="17:55",
            scope=DemandScope.NLH_SYSTEM,
            source="printed",
        )
        payload = to_json_dict(peak)
        self.assertEqual(payload["scope"], "nlh_system")
        json.dumps(payload)

    def test_family_codes_are_stable(self):
        self.assertEqual(TemplateFamily.MODERN_EXPORTS_V3.value, "modern_exports_v3")


if __name__ == "__main__":
    unittest.main()
