import json
import tempfile
import unittest
from pathlib import Path

from research.build_fin_exhibits import build_all


ROOT = Path(__file__).resolve().parents[1]
SOURCE_DIR = ROOT / "research" / "financial-statements"


class FinancialExhibitContractTests(unittest.TestCase):
    def test_pl_exhibits_are_current_period_waterfalls(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            output_dir = Path(temp_dir) / "api"
            build_all(SOURCE_DIR, output_dir, strict=True)

            for doc_id in ("anthropic-424b4-2026", "anthropic-s1-2026"):
                with self.subTest(doc_id=doc_id):
                    document = json.loads((output_dir / f"{doc_id}.json").read_text(encoding="utf-8"))
                    pl = document["statements"]["PL"]
                    exhibit = document["exhibits"]["exhibit1"]
                    self.assertEqual(exhibit["status"], "ok")
                    self.assertEqual(pl["rows"][0]["role"], "revenue")

                    revenue = next(row for row in pl["rows"] if row["role"] == "revenue")
                    components = [row for row in pl["rows"] if row["role"] == "component"]
                    profit = next(row for row in pl["rows"] if row["role"] == "profit")
                    bars = exhibit["bars"]

                    self.assertEqual(bars[0]["key"], "opening")
                    self.assertEqual(bars[0]["delta"], revenue["current"])
                    self.assertEqual([bar["delta"] for bar in bars[1:1 + len(components)]], [row["current"] for row in components])
                    self.assertEqual(bars[-1]["key"], "closing")
                    self.assertEqual(bars[-1]["delta"], profit["current"])
                    self.assertEqual(exhibit["difference"], profit["current"] - revenue["current"] - sum(row["current"] for row in components))

    def test_financial_statement_tables_have_five_to_seven_data_rows(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            output_dir = Path(temp_dir) / "api"
            build_all(SOURCE_DIR, output_dir, strict=True)
            for doc_id in ("anthropic-424b4-2026", "anthropic-s1-2026"):
                document = json.loads((output_dir / f"{doc_id}.json").read_text(encoding="utf-8"))
                for statement in document["statements"].values():
                    self.assertGreaterEqual(len(statement["rows"]), 5)
                    self.assertLessEqual(len(statement["rows"]), 7)


if __name__ == "__main__":
    unittest.main()
