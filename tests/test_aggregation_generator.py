"""Tests of the ads aggregation generator, on an anonymised manifest.

Run: python3 tests/test_aggregation_generator.py -v

What BigQuery itself accepts was checked on real projects (preview run read-only, totals
equal to the sources); these tests pin what must never regress.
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

SHEETS = gen.load_sheets(str(SKILL / "connectors"))
MANIFEST = json.loads((FIXTURES / "aggregation-manifest.json").read_text())

# Same rules as mcp-public (apps/query parser + aggregation/daily.go)
CREATE_TABLE = re.compile(r"\bCREATE\s+(?:OR\s+REPLACE\s+)?TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?([\w.]+)", re.I)


def procedure(manifest=MANIFEST):
    return gen.procedure(manifest, SHEETS)


class Determinism(unittest.TestCase):
    def test_same_input_same_sql(self):
        self.assertEqual(procedure(), procedure())

    def test_source_order_does_not_matter(self):
        shuffled = copy.deepcopy(MANIFEST)
        shuffled["sources"].reverse()
        self.assertEqual(procedure(), procedure(shuffled))

    def test_rule_order_does_not_matter(self):
        shuffled = copy.deepcopy(MANIFEST)
        shuffled["rules"]["brand_country"].reverse()
        self.assertEqual(procedure(), procedure(shuffled))


def read_back(manifest):
    """What rebuild_query returns once the procedure has run: the rows the procedure writes
    in llm_agg_manifest and llm_agg_rules, in the shape TO_JSON_STRING gives them."""
    m = gen.canonical(manifest)
    connectors = sorted({s["connector"] for s in m["sources"]})
    purchase = [r for r in gen.purchase_rules(m, SHEETS, connectors) if r["origin"] == "manifest"]
    keep = ("connector", "match_kind", "match_value", "valid_from", "valid_to", "label")
    return json.loads(json.dumps({
        "sources": [{"connector": s["connector"], "dataset": s["dataset"],
                     "connector_account_id": s.get("connector_account_id"),
                     "added_on": s["added_on"], "tables": s.get("tables") or []}
                    for s in sorted(m["sources"], key=lambda s: (s["connector"], s["dataset"]))],
        "rules": {
            "purchase": [{k: r.get(k) for k in keep} for r in reversed(purchase)],
            "brand_country": [{"connector": r["connector"], "account_id": str(r["account_id"]),
                               "brand": r.get("brand"), "country": r.get("country"),
                               "valid_from": r["valid_from"], "valid_to": r["valid_to"],
                               "label": r.get("label")}
                              for r in reversed(m["rules"]["brand_country"])],
        },
    }))


class RebuildFromWarehouse(unittest.TestCase):
    """Adding an account or changing a rule starts from the manifest of the tables in place,
    read back with rebuild_query: it must give the same procedure, byte for byte."""

    def test_round_trip_gives_the_same_procedure(self):
        self.assertEqual(procedure(), procedure(read_back(MANIFEST)))

    def test_round_trip_keeps_a_custom_purchase_rule_and_drops_the_defaults(self):
        m = copy.deepcopy(MANIFEST)
        m["rules"]["purchase"] = [{"connector": "meta", "match_kind": "conversion_id",
                                   "match_value": "offsite_conversion.fb_pixel_purchase",
                                   "valid_from": "2026-01-01", "label": "Pixel purchases"}]
        back = read_back(m)
        self.assertEqual([r["match_value"] for r in back["rules"]["purchase"]],
                         ["offsite_conversion.fb_pixel_purchase"])
        self.assertEqual(procedure(m), procedure(back))

    def test_round_trip_keeps_the_tables_found(self):
        m = {"sources": [{"connector": "meta", "dataset": "prod_m",
                          "tables": ["ad_stats", "ad_conv", "ad_conv_actions", "ad_conv_action_values"]}]}
        self.assertEqual(procedure(m), procedure(read_back(m)))
        self.assertNotIn("prod_m.campaign_stats", procedure(read_back(m)))

    def test_origin_is_written_for_every_rule(self):
        rules = procedure().split("CREATE OR REPLACE TABLE quanti_agg.llm_agg_rules AS")[1].split("]);")[0]
        rows = [l for l in rules.splitlines() if l.strip().startswith("('")]
        self.assertTrue(rows)
        for row in rows:
            self.assertRegex(row, r", '(manifest|sheet)'\)")
        self.assertIn("'Default: omni_purchase is a purchase', 'sheet')", rules)

    def test_rebuild_query_reads_only_what_the_procedure_writes(self):
        q = gen.rebuild_query()
        self.assertNotRegex(q, r"\b(CREATE|MERGE|INSERT|UPDATE|DELETE)\b")
        self.assertIn("origin = 'manifest'", q)
        for col in ("tables", "added_on", "connector_account_id"):
            self.assertIn(col, q)


class AcceptedByMcpPublic(unittest.TestCase):
    """create_aggregation_view refuses the procedure otherwise, before touching BigQuery."""

    def setUp(self):
        self.sql = procedure()
        self.written = sorted({m.split(".")[-1] for m in CREATE_TABLE.findall(self.sql)})

    def test_create_or_replace_procedure_for_regeneration(self):
        self.assertTrue(self.sql.startswith("CREATE OR REPLACE PROCEDURE quanti_agg.llm_agg_ads()"))

    def test_every_written_table_is_quanti_agg_llm(self):
        for full in CREATE_TABLE.findall(self.sql):
            self.assertRegex(full, r"^quanti_agg\.llm_")
            self.assertNotEqual(full.split(".")[-1], "llm_agg_ads")

    def test_outputs_describe_exactly_the_written_tables(self):
        described = sorted(o["table"] for o in gen.C.outputs())
        self.assertEqual(described, self.written)

    def test_temp_tables_are_not_outputs(self):
        self.assertIn("CREATE OR REPLACE TEMP TABLE _stats", self.sql)
        self.assertNotIn("_stats", self.written)


class SourceReads(unittest.TestCase):
    def setUp(self):
        self.sql = procedure()

    def test_every_partitioned_read_filters_on_quanti_date(self):
        # account_history is a dimension table: not partitioned, read whole on purpose
        for m in re.finditer(r"FROM (prod_\w+)\.(\w+)\n\s*WHERE ([^\n]+)", self.sql):
            if m.group(2) != "account_history":
                self.assertIn("_quanti_date", m.group(3), m.group(0))

    def test_no_select_star_on_a_source(self):
        self.assertNotRegex(self.sql, r"SELECT \* FROM prod_")

    def test_google_spend_is_divided_from_micros(self):
        self.assertIn("CAST(SUM(cost_micros) AS NUMERIC) / 1000000 AS spend", self.sql)

    def test_google_uses_primary_conversions_never_all_conversions(self):
        self.assertNotIn("all_conversions", self.sql)

    def test_meta_conversions_join_child_tables(self):
        self.assertIn("prod_meta.ad_conv_actions", self.sql)
        self.assertIn("ON x.qid = p._quanti_id AND x.qdate = p._quanti_date", self.sql)


class Isolation(unittest.TestCase):
    def setUp(self):
        self.sql = procedure()

    def test_one_error_handler_per_block(self):
        blocks = 3 * 2  # three sources, statistics + conversions
        self.assertEqual(self.sql.count("EXCEPTION WHEN ERROR THEN"), blocks)

    def test_errors_are_written_not_swallowed(self):
        self.assertEqual(self.sql.count("@@error.message AS message"), 6)

    def test_empty_source_never_empties_the_target(self):
        self.assertEqual(self.sql.count("IF v_rows = 0 THEN"), 6)

    def test_delete_only_inside_the_window_of_its_own_source(self):
        for m in re.finditer(r"WHEN NOT MATCHED BY SOURCE AND ([^\n]+) THEN DELETE", self.sql):
            self.assertRegex(m.group(1), r"t\.source_dataset = '\w+' AND t\.date >= v_start")


class Idempotence(unittest.TestCase):
    """Found in staging 2026-12-02: a campaign whose ad rows stopped before the window got a
    full residual on the second (incremental) run, none on the first (full) run."""

    def setUp(self):
        self.sql = procedure()

    def test_campaigns_with_ads_come_from_the_target_history_too(self):
        for ds in ("prod_google_ads_fr", "prod_google_ads_it"):
            self.assertRegex(self.sql, r"CREATE OR REPLACE TEMP TABLE _ad_camps AS[^;]*UNION DISTINCT\s+"
                             r"SELECT DISTINCT account_id, campaign_id FROM quanti_agg\.llm_agg_ads_stats\s+"
                             rf"WHERE date >= DATE '1970-01-01' AND source_dataset = '{ds}' AND level = 'ad';")

    def test_conversion_residual_uses_the_target_history_too(self):
        block = self.sql.split("-- googleads · prod_google_ads_fr · conversions")[1].split("END;")[0]
        self.assertIn("source_dataset = 'prod_google_ads_fr' AND level = 'ad'", block)

    def test_reconciliation_tolerates_a_tenth_of_a_percent(self):
        self.assertIn("<= GREATEST(0.01, 0.001 * ABS(IFNULL(v_ref, 0)))", self.sql)

    def test_checks_use_the_same_campaigns_as_the_residual(self):
        self.assertNotIn("FROM _stats WHERE level = 'ad') w", self.sql)


class GoogleGrain(unittest.TestCase):
    """QV2-5571: a Google Ads experiment copies the ads of a campaign into another one, same
    ad_id, new ad_group_id. A grain without campaign and ad group dropped one of the rows
    (197 ad_stats rows in one month on a client project). The grain is the prebuild key."""

    def setUp(self):
        self.sql = procedure()

    def test_ad_stats_grain_is_the_prebuild_key(self):
        self.assertEqual(SHEETS["googleads"]["stats"]["grain"],
                         ["date", "customer_id", "campaign_id", "ad_group_id", "ad_id", "device", "ad_network_type"])
        self.assertIn("PARTITION BY date, customer_id, campaign_id, ad_group_id, ad_id, device, ad_network_type "
                      "ORDER BY _quanti_loaded_at DESC", self.sql)

    def test_ad_conv_grain_is_the_prebuild_key(self):
        self.assertEqual(SHEETS["googleads"]["conversions"]["grain"],
                         ["date", "customer_id", "campaign_id", "ad_group_id", "ad_id", "conversion_action"])
        self.assertIn("PARTITION BY date, customer_id, campaign_id, ad_group_id, ad_id, conversion_action "
                      "ORDER BY _quanti_loaded_at DESC", self.sql)

    def test_no_ad_grain_without_campaign(self):
        self.assertNotRegex(self.sql, r"PARTITION BY date, ad_id\b")

    def test_preview_collision_check_uses_the_same_grain(self):
        sql = gen.preview(MANIFEST, SHEETS, "2026-11-01", "2026-11-30")
        self.assertIn("STRUCT(date, customer_id, campaign_id, ad_group_id, ad_id, device, ad_network_type,"
                      " _quanti_loaded_at)", sql)


class Rules(unittest.TestCase):
    def test_user_text_is_escaped(self):
        self.assertIn("'L\\'Atelier'", procedure())

    def test_manifest_purchase_rule_replaces_the_default(self):
        m = copy.deepcopy(MANIFEST)
        m["rules"]["purchase"] = [{"connector": "meta", "match_kind": "conversion_id",
                                   "match_value": "offsite_conversion.fb_pixel_purchase",
                                   "valid_from": "2026-01-01", "label": "Pixel purchases"}]
        sql = procedure(m)
        self.assertNotIn("'omni_purchase'", sql)
        self.assertIn("'PURCHASE'", sql)  # googleads keeps its default

    def test_overlapping_brand_rules_are_refused(self):
        m = copy.deepcopy(MANIFEST)
        m["rules"]["brand_country"].append({"connector": "googleads", "account_id": "1111111111",
                                            "brand": "B", "country": "FR", "valid_from": "2026-06-01"})
        with self.assertRaises(gen.ManifestError):
            procedure(m)


class ManifestChecks(unittest.TestCase):
    def test_unknown_connector(self):
        m = {"sources": [{"connector": "tiktok", "dataset": "prod_tiktok"}]}
        with self.assertRaises(gen.ManifestError):
            procedure(m)

    def test_dataset_name_cannot_inject_sql(self):
        m = {"sources": [{"connector": "meta", "dataset": "x; DROP TABLE y"}]}
        with self.assertRaises(gen.ManifestError):
            procedure(m)

    def test_missing_required_report_is_refused(self):
        m = {"sources": [{"connector": "googleads", "dataset": "prod_g",
                          "tables": ["ad_stats", "ad_conv", "campaign_conv", "account_history"]}]}
        with self.assertRaisesRegex(gen.ManifestError, "campaign_stats"):
            procedure(m)

    def test_meta_without_campaign_stats_skips_its_checks(self):
        m = {"sources": [{"connector": "meta", "dataset": "prod_m",
                          "tables": ["ad_stats", "ad_conv", "ad_conv_actions", "ad_conv_action_values"]}]}
        sql = procedure(m)
        self.assertNotIn("prod_m.campaign_stats", sql)
        self.assertIn("'freshness'", sql)
        self.assertNotIn("'missing_days'", sql)


class Preview(unittest.TestCase):
    def test_preview_is_read_only(self):
        sql = gen.preview(MANIFEST, SHEETS, "2026-11-01", "2026-11-30")
        self.assertNotRegex(sql, r"\b(CREATE|MERGE|INSERT|UPDATE|DELETE)\b")
        self.assertEqual(sql.count("UNION ALL\nSELECT '"), 2)

    def test_preview_never_reads_the_target(self):
        sql = gen.preview(MANIFEST, SHEETS, "2026-11-01", "2026-11-30")
        self.assertNotIn("quanti_agg", sql)
        self.assertNotIn("_ad_camps", sql)


if __name__ == "__main__":
    unittest.main()
