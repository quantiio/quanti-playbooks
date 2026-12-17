"""Tests of the provisional sheets of the ads aggregation generator: platforms with no sheet
shipped, whose mapping is written with the user and stored with the tables.

Run: python3 tests/test_aggregation_provisional.py -v

The fixture is invented. The shapes it covers were checked read-only on real staging data
(2026-12-03): columns with a campaign residual (totals equal to the campaign report, spend
and purchases), a platform without ad level, and parent IDs found through chained lookups
(totals equal to the IDs of the report row).
"""
import copy
import importlib.util
import json
import pathlib
import re
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
SKILL = ROOT / "plugins/quanti-ads-aggregation/skills/quanti-ads-aggregation"
FIXTURES = ROOT / "tests/fixtures"

sys.path.insert(0, str(SKILL / "scripts"))
spec = importlib.util.spec_from_file_location("generate", SKILL / "scripts/generate.py")
gen = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gen)

SHIPPED = gen.load_sheets(str(SKILL / "connectors"))
MANIFEST = json.loads((FIXTURES / "aggregation-provisional-manifest.json").read_text())
CREATE_TABLE = re.compile(r"\bCREATE\s+(?:OR\s+REPLACE\s+)?TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?([\w.]+)", re.I)


def procedure(manifest=MANIFEST):
    return gen.procedure(manifest, SHIPPED)


def with_sheet(sku, change, manifest=MANIFEST):
    m = copy.deepcopy(manifest)
    change(m["sheets"][sku])
    return m


def block(sql, sku, ds, part):
    return sql.split(f"-- {sku} · {ds} · {part}")[1].split("EXCEPTION WHEN ERROR")[0]


def read_back(manifest):
    """What rebuild_query returns once the procedure has run, sheets included: one JSON text
    per connector, as llm_agg_manifest stores it."""
    m = gen.canonical(manifest)
    sheets = gen.all_sheets(m, SHIPPED)
    connectors = sorted({s["connector"] for s in m["sources"]})
    purchase = [r for r in gen.purchase_rules(m, sheets, connectors) if r["origin"] == "manifest"]
    keep = ("connector", "match_kind", "match_value", "valid_from", "valid_to", "label")
    return json.loads(json.dumps({
        "sources": [{"connector": s["connector"], "dataset": s["dataset"],
                     "connector_account_id": s.get("connector_account_id"),
                     "added_on": s["added_on"], "tables": s.get("tables") or []}
                    for s in sorted(m["sources"], key=lambda s: (s["connector"], s["dataset"]))],
        "sheets": [{"connector": k, "sheet": gen.sheet_json(v)} for k, v in sorted(m["sheets"].items())],
        "rules": {"purchase": [{k: r.get(k) for k in keep} for r in purchase],
                  "brand_country": []},
    }))


class StoredWithTheTables(unittest.TestCase):
    """A provisional sheet lives in llm_agg_manifest: without it, the tables in place could
    not be regenerated in a later conversation."""

    def test_round_trip_gives_the_same_procedure(self):
        self.assertEqual(procedure(), procedure(read_back(MANIFEST)))

    def test_sheet_is_written_whole_and_shipped_sheets_are_not(self):
        rows = procedure().split("CREATE OR REPLACE TABLE quanti_agg.llm_agg_manifest AS")[1].split("]);")[0]
        version = SHIPPED["googleads"]["sheet_version"]
        self.assertIn(f"('googleads', 'prod_google_ads', 'google-ads-1', {version}, 'draft'", rows)
        self.assertRegex(rows, r"\('googleads'[^\n]*, NULL\)")
        # stored as given in the manifest, keys sorted: the defaults are not added
        self.assertRegex(rows, r"\('tiktok'[^\n]*'provisional'[^\n]*, '\{\"conversions\"")
        self.assertNotRegex(rows, r"\('tiktok'[^\n]*\"campaign_residual\"")

    def test_rebuild_query_reads_the_sheets_back(self):
        self.assertIn("ANY_VALUE(sheet) AS sheet", gen.rebuild_query())
        self.assertNotIn("sheet", gen.rebuild_query(with_sheets=False).replace("sheet_", ""))

    def test_sheet_order_and_text_form_do_not_matter(self):
        m = copy.deepcopy(MANIFEST)
        m["sheets"] = {k: json.dumps(v) for k, v in reversed(list(m["sheets"].items()))}
        self.assertEqual(procedure(), procedure(m))


class WhoMayWriteASheet(unittest.TestCase):
    def test_a_shipped_sheet_cannot_be_replaced(self):
        m = copy.deepcopy(MANIFEST)
        m["sheets"]["googleads"] = dict(m["sheets"]["criteo"], sku="googleads")
        with self.assertRaisesRegex(gen.ManifestError, "a sheet is shipped for 'googleads'"):
            procedure(m)

    def test_a_manifest_sheet_is_provisional(self):
        m = with_sheet("criteo", lambda s: s.update(status="certified"))
        with self.assertRaisesRegex(gen.ManifestError, "provisional"):
            procedure(m)

    def test_a_shipped_sheet_is_never_provisional(self):
        sheet = dict(SHIPPED["meta"], status="provisional")
        with self.assertRaisesRegex(gen.ManifestError, "provisional"):
            gen.check_sheet(sheet, "file")

    def test_an_unused_sheet_is_refused(self):
        m = copy.deepcopy(MANIFEST)
        m["sources"] = [s for s in m["sources"] if s["connector"] != "tiktok"]
        with self.assertRaisesRegex(gen.ManifestError, "used by no source"):
            procedure(m)

    def test_the_key_and_the_sku_agree(self):
        m = with_sheet("criteo", lambda s: s.update(sku="other"))
        with self.assertRaisesRegex(gen.ManifestError, "says sku"):
            procedure(m)


class NamesCannotInjectSql(unittest.TestCase):
    """Every name of a provisional sheet ends up in the SQL."""

    def assert_refused(self, sku, change, field):
        m = with_sheet(sku, change)
        with self.assertRaisesRegex(gen.ManifestError, re.escape(field)):
            procedure(m)

    def test_metric_column(self):
        self.assert_refused("criteo", lambda s: s["stats"]["metrics"]["spend"].update(column="x) OR (1=1"),
                            "stats.metrics.spend.column")

    def test_grain(self):
        self.assert_refused("criteo", lambda s: s["stats"].update(grain=["day", "adset_id; DROP"]), "stats.grain")

    def test_lookup_column_and_alias(self):
        self.assert_refused("tiktok", lambda s: s["lookups"]["ad_daily_report"][0]["columns"].update(
            {"h_ad_name": "ad_name, (SELECT 1)"}), "columns.h_ad_name")
        self.assert_refused("tiktok", lambda s: s["lookups"]["ad_daily_report"][0]["columns"].update(
            {"_quanti_date": "ad_name"}), "reserved")

    def test_action_column(self):
        self.assert_refused("criteo", lambda s: s["conversions"]["actions"][0].update(count="1/0"),
                            "conversions.actions[0].count")

    def test_action_id_and_name_are_literals(self):
        sql = procedure(with_sheet("criteo", lambda s: s["conversions"]["actions"][1].update(
            id="it's", name="L'Atelier")))
        self.assertIn("STRUCT('it\\'s' AS id, 'L\\'Atelier' AS name", sql)

    def test_divisor_is_a_positive_integer(self):
        self.assert_refused("pinterest", lambda s: s["stats"]["metrics"]["spend"].update(divide_by="1e6"),
                            "divide_by")
        self.assert_refused("pinterest", lambda s: s["stats"]["metrics"]["spend"].update(divide_by=True),
                            "divide_by")


class OptionalLevels(unittest.TestCase):
    def setUp(self):
        self.sql = procedure()

    def test_rows_take_the_finest_level_of_the_platform(self):
        stats = block(self.sql, "criteo", "prod_criteo", "statistics")
        self.assertIn("'adgroup' AS level", stats)
        self.assertIn("CAST(NULL AS STRING) AS ad_id", stats)
        self.assertNotIn("'ad' AS level", stats)

    def test_no_residual_and_no_campaign_checks_without_a_lower_level(self):
        m = with_sheet("criteo", lambda s: s.update(campaign_stats={"table": "campaign_report", "grain": ["day"]},
                                                    campaign_residual={"enabled": True}))
        m = with_sheet("criteo", lambda s: s["hierarchy"].pop("adgroup"), m)
        with self.assertRaisesRegex(gen.ManifestError, "level below campaign"):
            procedure(m)

    def test_account_and_campaign_are_required(self):
        m = with_sheet("criteo", lambda s: s["hierarchy"].pop("campaign"))
        with self.assertRaisesRegex(gen.ManifestError, "hierarchy.account and hierarchy.campaign"):
            procedure(m)


class Lookups(unittest.TestCase):
    def setUp(self):
        self.stats = block(procedure(), "tiktok", "prod_tiktok", "statistics")

    def test_a_lookup_can_key_on_a_column_an_earlier_one_brought(self):
        self.assertIn("l1 ON l1._key = CAST(l0.h_campaign_id AS STRING)", self.stats)
        self.assertIn("l0 ON l0._key = CAST(b.ad_id AS STRING)", self.stats)

    def test_each_lookup_keeps_the_latest_row_of_its_table(self):
        self.assertIn("QUALIFY ROW_NUMBER() OVER (PARTITION BY ad_id ORDER BY _quanti_loaded_at DESC) = 1",
                      self.stats)

    def test_partitioned_lookup_filters_on_the_partition(self):
        self.assertIn("FROM prod_tiktok.advertiser_history WHERE _quanti_date >= DATE '1970-01-01'", self.stats)
        self.assertIn("FROM prod_tiktok.ad_history WHERE TRUE", self.stats)

    def test_the_report_window_applies_inside_the_join(self):
        self.assertRegex(self.stats, r"FROM prod_tiktok\.ad_daily_report b\n(.|\n)*?\n\s+WHERE _quanti_date >= v_start\n\s+\)")

    def test_lookup_tables_are_required(self):
        m = copy.deepcopy(MANIFEST)
        for s in m["sources"]:
            if s["connector"] == "tiktok":
                s["tables"] = ["ad_daily_report", "ad_history", "campaign_history"]
        with self.assertRaisesRegex(gen.ManifestError, "advertiser_history"):
            procedure(m)


class ConversionColumns(unittest.TestCase):
    def setUp(self):
        self.sql = procedure()

    def test_each_declared_column_is_an_action(self):
        conv = block(self.sql, "criteo", "prod_criteo", "conversions")
        self.assertIn("STRUCT('sales_all_pc_30d' AS id, 'sales_all_pc_30d' AS name, "
                      "CAST(sales_all_pc_30d AS FLOAT64) AS n, CAST(revenue_generated_all_pc_30d AS FLOAT64) AS v)", conv)
        self.assertIn("HAVING SUM(IFNULL(a.n, 0)) != 0", conv)

    def test_value_divisor_applies(self):
        conv = block(self.sql, "pinterest", "prod_pinterest", "conversions")
        self.assertIn("CAST(total_checkout_value_in_micro_dollar AS FLOAT64) / 1000000 AS v", conv)

    def test_campaign_residual_of_conversions(self):
        conv = block(self.sql, "pinterest", "prod_pinterest", "conversions")
        self.assertIn("FROM craw, UNNEST([", conv)
        self.assertIn("SELECT * FROM ad UNION ALL SELECT * FROM residual", conv)
        self.assertIn("source_dataset = 'prod_pinterest' AND level = 'ad'", conv)

    def test_purchase_rule_must_name_a_declared_action(self):
        m = copy.deepcopy(MANIFEST)
        m["rules"]["purchase"][0]["match_value"] = "sales"
        with self.assertRaisesRegex(gen.ManifestError, "not an action of the sheet"):
            procedure(m)

    def test_no_category_on_columns(self):
        m = copy.deepcopy(MANIFEST)
        m["rules"]["purchase"][0].update(match_kind="category", match_value="PURCHASE")
        with self.assertRaisesRegex(gen.ManifestError, "no conversion category"):
            procedure(m)

    def test_no_default_means_no_purchase_until_the_user_picks(self):
        m = copy.deepcopy(MANIFEST)
        m["rules"]["purchase"] = []
        self.assertIn("WHEN 'criteo' THEN FALSE", procedure(m))


class ResidualCurrency(unittest.TestCase):
    def test_campaign_rows_take_the_currency_of_the_account(self):
        stats = block(procedure(), "pinterest", "prod_pinterest", "statistics")
        self.assertIn("COALESCE(s.currency, MAX(s.currency) OVER (PARTITION BY s.account_id)) AS currency", stats)

    def test_no_window_without_residual(self):
        stats = block(procedure(), "criteo", "prod_criteo", "statistics")
        self.assertNotIn("OVER (PARTITION BY s.account_id)", stats)


class NoConversions(unittest.TestCase):
    def setUp(self):
        self.m = with_sheet("tiktok", lambda s: s.update(conversions={"shape": "none"}))
        self.m["rules"]["purchase"] = [r for r in self.m["rules"]["purchase"] if r["connector"] != "tiktok"]

    def test_no_conversions_block(self):
        sql = procedure(self.m)
        self.assertIn("-- tiktok · prod_tiktok · statistics", sql)
        self.assertNotIn("-- tiktok · prod_tiktok · conversions", sql)
        self.assertIn("WHEN 'tiktok' THEN FALSE", sql)

    def test_a_purchase_rule_is_refused(self):
        self.m["rules"]["purchase"].append({"connector": "tiktok", "match_kind": "conversion_id",
                                            "match_value": "purchase"})
        with self.assertRaisesRegex(gen.ManifestError, "reads no conversion"):
            procedure(self.m)

    def test_preview_reads_no_conversion(self):
        sql = gen.preview(self.m, SHIPPED, "2026-11-01", "2026-11-30")
        self.assertIn("FROM UNNEST([1]) WHERE FALSE", sql)


class StillAcceptedByMcpPublic(unittest.TestCase):
    def setUp(self):
        self.sql = procedure()

    def test_every_written_table_is_quanti_agg_llm(self):
        for full in CREATE_TABLE.findall(self.sql):
            self.assertRegex(full, r"^quanti_agg\.llm_")

    def test_outputs_describe_exactly_the_written_tables(self):
        written = sorted({m.split(".")[-1] for m in CREATE_TABLE.findall(self.sql)})
        self.assertEqual(sorted(o["table"] for o in gen.C.outputs()), written)

    def test_one_error_handler_per_block(self):
        self.assertEqual(self.sql.count("EXCEPTION WHEN ERROR THEN"), 4 * 2)


class ReadOnlyQueries(unittest.TestCase):
    def test_preview_and_actions_are_read_only(self):
        for build in (gen.preview, gen.actions):
            sql = build(MANIFEST, SHIPPED, "2026-11-01", "2026-11-30")
            self.assertNotRegex(sql, r"\b(CREATE|MERGE|INSERT|UPDATE|DELETE)\b")
            self.assertNotIn("quanti_agg", sql)

    def test_preview_checks_the_grain_and_the_lookups(self):
        sql = gen.preview(MANIFEST, SHIPPED, "2026-11-01", "2026-11-30")
        self.assertEqual(sql.count("AS grain_collisions"), 4)
        self.assertIn("COUNTIF(h_campaign_id IS NULL) AS rows_without_campaign", sql)

    def test_preview_finds_campaigns_that_never_had_ads(self):
        """Seen in staging: 28 % of one platform's spend on such campaigns, invisible
        unless the residual is on. The preview says it with the residual off."""
        m = with_sheet("pinterest", lambda s: s.update(campaign_residual={"enabled": False}))
        sql = gen.preview(m, SHIPPED, "2026-11-01", "2026-11-30")
        self.assertEqual(sql.count("AS campaigns_without_ads_spend"), 4)
        self.assertIn("SUM(IF(k.campaign_id IS NULL, c.spend, 0)) AS spend_without_ads", sql)

    def test_actions_lists_every_source_that_reads_conversions(self):
        sql = gen.actions(MANIFEST, SHIPPED, "2026-09-01", "2026-11-30")
        self.assertEqual(sql.count("AS counted_as_purchase"), 4)
        self.assertIn("LOGICAL_OR(((c.conversion_id = 'sales_all_pc_30d'", sql)


if __name__ == "__main__":
    unittest.main()
