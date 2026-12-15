"""Tests of the custom attribution generator, on an invented manifest.

Run: python3 tests/test_attribution_generator.py -v

What BigQuery itself accepts was checked in staging on invented rows (the paths query and
the preview, read-only); these tests pin what must never regress.
"""
import copy
import importlib.util
import json
import pathlib
import re
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
SKILL = ROOT / "plugins/quanti-custom-attribution/skills/quanti-custom-attribution"
FIXTURES = ROOT / "tests/fixtures"

# Loaded under their own names: another plugin's generator also has a `contract` module.
sys.path.insert(0, str(SKILL / "scripts"))
sys.modules.pop("contract", None)
spec = importlib.util.spec_from_file_location("attribution_generate", SKILL / "scripts/generate.py")
gen = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gen)
C = gen.C
sys.path.remove(str(SKILL / "scripts"))
sys.modules.pop("contract", None)

SHEETS = gen.load_sheets(str(SKILL / "sources"))
MANIFEST = json.loads((FIXTURES / "attribution-manifest.json").read_text())
PERIOD = ("2026-11-24", "2026-11-30")

# Same rules as the server (apps/query validator/procedure_body.go).
ALLOWED_FIRST = {"DECLARE", "SELECT", "WITH", "SET", "CREATE", "MERGE", "INSERT", "UPDATE", "DELETE"}
CONTROL = [r"^BEGIN\b", r"^END\s+IF\b", r"^END\b", r"^EXCEPTION\s+WHEN\s+ERROR\s+THEN\b", r"^ELSE\b",
           r"^(?:IF|ELSEIF)\b.*?\bTHEN\b"]
CREATE_TABLE = re.compile(r"^CREATE\s+(?:OR\s+REPLACE\s+)?(TEMP\s+)?TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?([\w.]+)", re.I)
WRITE = re.compile(r"^(?:MERGE|UPDATE|INSERT\s+INTO|DELETE\s+FROM)\s+([\w.]+)", re.I)


def procedure(manifest=MANIFEST):
    return gen.procedure(manifest, SHEETS)


def changed(**fields):
    m = copy.deepcopy(MANIFEST)
    m.update(fields)
    return m


def strip_strings(sql):
    """Comments removed, strings emptied: what the server splits into statements."""
    out, i = [], 0
    while i < len(sql):
        if sql.startswith("--", i):
            i = sql.find("\n", i) if "\n" in sql[i:] else len(sql)
        elif sql[i] == "'":
            j = i + 1
            while j < len(sql) and sql[j] != "'":
                j += 2 if sql[j] == "\\" else 1
            out.append("''")
            i = j + 1
        else:
            out.append(sql[i])
            i += 1
    return "".join(out)


def statements(sql):
    body = strip_strings(sql)
    body = re.sub(r"(?is)^\s*CREATE\s+OR\s+REPLACE\s+PROCEDURE\s+[^(]*\(\)\s*BEGIN\b", "", body)
    body = re.sub(r"(?is)\bEND\s*$", "", body)
    out = []
    for stmt in body.split(";"):
        s, again = stmt.strip(), True
        while again:
            again = False
            for pattern in CONTROL:
                m = re.match(pattern, s, re.I | re.S)
                if m:
                    s, again = s[m.end():].strip(), True
        if s:
            out.append(s)
    return out


class Determinism(unittest.TestCase):
    def test_same_input_same_sql(self):
        self.assertEqual(procedure(), procedure())

    def test_order_of_models_and_types_does_not_matter(self):
        m = changed(models=list(reversed(MANIFEST["models"])), conversion_types=["purchase", "purchase"])
        self.assertEqual(procedure(), procedure(m))

    def test_order_of_channel_rules_matters(self):
        m = changed(channels=list(reversed(MANIFEST["channels"])))
        self.assertNotEqual(procedure(), procedure(m))

    def test_manifest_read_back_gives_the_same_sql(self):
        # What --rebuild-query returns is the JSON the procedure wrote in the manifest table.
        stored = gen.manifest_json(gen.canonical(MANIFEST))
        self.assertIn(gen.lit(stored), procedure())
        self.assertEqual(procedure(), procedure(stored))
        self.assertEqual(procedure(), procedure(json.loads(stored)))

    def test_fingerprint_follows_the_paths_not_the_report(self):
        m, sheet = gen.prepare(MANIFEST, SHEETS)
        base = gen.fingerprint(m, sheet)
        level, _ = gen.prepare(changed(report_level=["channel"]), SHEETS)
        self.assertEqual(base, gen.fingerprint(level, sheet))
        window, _ = gen.prepare(changed(lookback_days=120), SHEETS)
        self.assertNotEqual(base, gen.fingerprint(window, sheet))


class Logic(unittest.TestCase):
    def test_first_click_is_the_first_session_inside_the_window(self):
        # Decision of 2026-12-09: never "the first session of the path, if it is in the
        # window", which leaves a conversion with an older first session unattributed.
        sql = procedure()
        self.assertIn("path_index = IFNULL(MIN(IF(age_seconds <= 2592000, path_index, NULL)) OVER w, max_index)"
                      " AS is_first_click_30d", sql)
        self.assertIn("age_seconds <= 7776000, path_index, NULL)) OVER w, max_index) AS is_first_click_90d", sql)

    def test_last_non_direct_falls_back_to_the_last_session(self):
        self.assertIn("IFNULL(MAX(IF(NOT is_direct, path_index, NULL)) OVER w, max_index)"
                      " AS is_last_click_non_direct", procedure())

    def test_the_user_chooses_the_windows(self):
        m = changed(models=[{"model": "first_click", "window_days": 7}, {"model": "post_click", "window_days": 45}],
                    lookback_days=45)
        sql = procedure(m)
        self.assertIn(f"age_seconds <= {7 * 86400}", sql)
        self.assertIn("AS is_post_click_45d", sql)
        self.assertNotIn("is_last_click", sql)

    def test_one_conversion_per_identifier(self):
        sql = procedure()
        self.assertIn("QUALIFY ROW_NUMBER() OVER (PARTITION BY e.conversion_id ORDER BY e.conversion_at, e.visitor_id) = 1", sql)
        # An identifier already attributed before the window is not attributed again.
        self.assertIn("conversion_date < v_from", sql)

    def test_the_path_is_bounded(self):
        sql = procedure(changed(lookback_days=120))
        self.assertIn("TIMESTAMP_SUB(c.conversion_at, INTERVAL 120 DAY)", sql)
        self.assertIn("TIMESTAMP(DATE_SUB(v_from, INTERVAL 120 DAY))", sql)

    def test_recompute_window_is_seven_days(self):
        self.assertIn("DATE_SUB(CURRENT_DATE(), INTERVAL 7 DAY)", procedure())

    def test_report_marks_models_that_do_not_add_up(self):
        sql = procedure()
        self.assertIn("STRUCT('post_click' AS model, CAST(30 AS INT64) AS window_days, FALSE AS is_additive", sql)
        self.assertIn("STRUCT('assisted' AS model, CAST(30 AS INT64) AS window_days, FALSE AS is_additive", sql)
        self.assertIn("STRUCT('first_click' AS model, CAST(30 AS INT64) AS window_days, TRUE AS is_additive", sql)
        self.assertIn("STRUCT('last_click' AS model, CAST(NULL AS INT64) AS window_days, TRUE AS is_additive", sql)

    def test_a_placeholder_is_not_an_identifier(self):
        # A site that sends a user identifier it does not have stores the text "undefined":
        # kept, it links the sessions of every such visitor to each of their conversions.
        absent = "IN ('', 'undefined', 'null'), NULL, "
        sql = procedure()
        for col in ("h.conversion_id", "h.visitor_id", "h.user_id", "x.session_id", "x.visitor_id", "x.user_id"):
            self.assertIn(f"IF(LOWER(TRIM(CAST({col} AS STRING))) {absent}TRIM(CAST({col} AS STRING)))", sql)
        # A conversion or a session without identifier is left out, placeholder included.
        self.assertIn(f"AND IF(LOWER(TRIM(CAST(h.conversion_id AS STRING))) {absent}"
                      "TRIM(CAST(h.conversion_id AS STRING))) IS NOT NULL", sql)
        self.assertIn(f"AND IF(LOWER(TRIM(CAST(x.session_id AS STRING))) {absent}"
                      "TRIM(CAST(x.session_id AS STRING))) IS NOT NULL", sql)
        self.assertNotIn("NULLIF(TRIM(", sql)
        self.assertIn("or reads undefined or null, counts as missing", sql)

    def test_no_consent_filter(self):
        self.assertNotIn("consent", procedure().replace("whatever the visitor\\'s consent", ""))


class DatetimeSource(unittest.TestCase):
    """Older tag accounts store `datetime` as a DATETIME (seen in production on two projects,
    2026-12-15). BigQuery refuses to compare a DATETIME with a TIMESTAMP."""

    DT = changed(source=dict(MANIFEST["source"], datetime_type="DATETIME"))

    def test_timestamp_is_the_default_and_changes_nothing(self):
        explicit = changed(source=dict(MANIFEST["source"], datetime_type="TIMESTAMP"))
        self.assertEqual(procedure(), procedure(explicit))
        self.assertNotIn("datetime_type", gen.canonical(explicit)["source"])
        m, sheet = gen.prepare(MANIFEST, SHEETS)
        self.assertEqual(gen.fingerprint(m, sheet), gen.fingerprint(gen.canonical(explicit), sheet))

    def test_bounds_are_written_in_the_column_type(self):
        sql = gen.preview(self.DT, SHEETS, *PERIOD)
        self.assertIn("h.datetime >= DATETIME(DATE '2026-11-24')", sql)
        self.assertIn("h.datetime < DATETIME(DATE_ADD(DATE '2026-11-30', INTERVAL 1 DAY))", sql)
        self.assertIn("x.datetime >= DATETIME(DATE_SUB(DATE '2026-11-24', INTERVAL 90 DAY))", sql)
        # The DATE partition of the hits does not depend on it.
        self.assertIn("h._quanti_date <= DATE_ADD(DATE '2026-11-30', INTERVAL 1 DAY)", sql)

    def test_no_source_column_meets_a_timestamp_bound(self):
        for sql in (procedure(self.DT), gen.preview(self.DT, SHEETS, *PERIOD),
                    gen.channels(self.DT, SHEETS, *PERIOD), gen.types(self.DT, SHEETS, *PERIOD)):
            self.assertNotRegex(sql, r"\b[hx]\.datetime\s*[<>]=?\s*TIMESTAMP\(")

    def test_values_are_read_as_timestamps(self):
        # Downstream (TIMESTAMP_SUB, TIMESTAMP_DIFF, the TIMESTAMP columns of the paths
        # table) is the same for both types.
        sql = procedure(self.DT)
        self.assertIn("TIMESTAMP(h.datetime) AS conversion_at", sql)
        self.assertIn("TIMESTAMP(x.datetime) AS session_at", sql)
        self.assertEqual(C.outputs(gen.canonical(self.DT)), C.outputs(gen.canonical(MANIFEST)))

    def test_it_is_kept_when_read_back_and_changes_the_fingerprint(self):
        stored = gen.manifest_json(gen.canonical(self.DT))
        self.assertIn('"datetime_type":"DATETIME"', stored)
        self.assertEqual(procedure(self.DT), procedure(stored))
        (m, sheet), (dt, _) = gen.prepare(MANIFEST, SHEETS), gen.prepare(self.DT, SHEETS)
        self.assertNotEqual(gen.fingerprint(m, sheet), gen.fingerprint(dt, sheet))

    def test_refusals(self):
        for bad in ("DATE", "datetime", "", None):
            with self.assertRaises(gen.ManifestError) as ctx:
                procedure(changed(source=dict(MANIFEST["source"], datetime_type=bad)))
            self.assertIn("source.datetime_type", str(ctx.exception))
        with self.assertRaises(gen.ManifestError):
            procedure(changed(source=dict(MANIFEST["source"], timezone="Europe/Paris")))


class ServerRules(unittest.TestCase):
    def test_only_allowed_statements(self):
        for stmt in statements(procedure()):
            with self.subTest(stmt=stmt[:60]):
                self.assertIn(stmt.split()[0].upper(), ALLOWED_FIRST)
                self.assertNotRegex(stmt, r"(?i)^SET\s+@@")
                self.assertNotRegex(stmt, r"(?i)\b(DROP|TRUNCATE|ALTER|GRANT|EXECUTE\s+IMMEDIATE|LOOP|WHILE)\b")

    def test_writes_only_its_own_tables(self):
        own = {f"quanti_agg.{o['table']}" for o in C.outputs(gen.canonical(MANIFEST))}
        created = set()
        for stmt in statements(procedure()):
            m = CREATE_TABLE.match(stmt)
            if m and not m.group(1):
                created.add(m.group(2))
            if m and m.group(1):
                self.assertNotIn(".", m.group(2), "a temporary table has no dataset")
            w = WRITE.match(stmt)
            if w:
                self.assertIn(w.group(1), own)
        self.assertEqual(created, own, "every table of `outputs` is created, and nothing else")

    def test_outputs_follow_the_manifest(self):
        m = gen.canonical(MANIFEST)
        out = {o["table"]: [c["name"] for c in o["columns"]] for o in C.outputs(m)}
        self.assertEqual(sorted(out), sorted(f"llm_attr_main_{s}" for s in C.SUFFIXES))
        for flag in ("is_last_click", "is_first_click_30d", "is_first_click_90d", "is_assisted_30d"):
            self.assertIn(flag, out["llm_attr_main_paths"])
        self.assertEqual(out["llm_attr_main_report"][4:7], ["channel", "source", "medium"])
        for name in out:
            self.assertRegex(name, r"^llm_[A-Za-z0-9_]{1,1000}$")

    def test_a_typed_value_cannot_leave_its_string(self):
        evil = "x'; DROP TABLE quanti_agg.llm_attr_main_paths; --"
        m = changed(default_channel=evil)
        m["channels"][0]["channel"] = evil
        m["channels"][0]["when"][0]["values"] = [evil, "back\\slash'"]
        m["conversion_types"] = [evil]
        self.assertEqual(len(statements(procedure(m))), len(statements(procedure())))


class ReadOnlyQueries(unittest.TestCase):
    def test_they_only_read(self):
        for build in (gen.preview, gen.channels, gen.types):
            with self.subTest(query=build.__name__):
                sql = strip_strings(build(MANIFEST, SHEETS, *PERIOD))
                self.assertRegex(sql, r"^(WITH|SELECT)\b")
                self.assertNotIn(";", sql)
                self.assertNotRegex(sql, r"(?i)\b(CREATE|MERGE|INSERT|UPDATE|DELETE|DROP|CALL)\b")
                self.assertIn("LIMIT", sql)

    def test_preview_reads_the_period_and_the_path_before_it(self):
        sql = gen.preview(MANIFEST, SHEETS, *PERIOD)
        self.assertIn("h.datetime >= TIMESTAMP(DATE '2026-11-24')", sql)
        self.assertIn("x.datetime >= TIMESTAMP(DATE_SUB(DATE '2026-11-24', INTERVAL 90 DAY))", sql)
        self.assertIn("h._quanti_date <= DATE_ADD(DATE '2026-11-30', INTERVAL 1 DAY)", sql)

    def test_types_lists_every_type(self):
        sql = gen.types(MANIFEST, SHEETS, *PERIOD)
        self.assertNotIn("AND CAST(h.conversion_type AS STRING) IN", sql)
        self.assertIn("LOGICAL_OR(IFNULL(conversion_type IN ('purchase'), FALSE)) AS counted", sql)

    def test_rebuild_query(self):
        self.assertEqual(gen.rebuild_query("main"), "SELECT manifest FROM quanti_agg.llm_attr_main_manifest\n")
        with self.assertRaises(gen.ManifestError):
            gen.rebuild_query("main; DROP")

    def test_period(self):
        with self.assertRaises(gen.ManifestError):
            gen.preview(MANIFEST, SHEETS, "2026-11-30", "2026-11-24")
        with self.assertRaises(gen.ManifestError):
            gen.preview(MANIFEST, SHEETS, "2026-11-24", "yesterday")


class PlanPage(unittest.TestCase):
    """plan.json is all the plan page may say: it must describe exactly what is created."""

    def test_tables_and_columns_are_those_of_the_procedure(self):
        plan = gen.plan(MANIFEST, SHEETS)
        outputs = {f"quanti_agg.{o['table']}": [(c["name"], c["type"]) for c in o["columns"]]
                   for o in C.outputs(gen.canonical(MANIFEST))}
        self.assertEqual({t["table"]: [(c["name"], c["type"]) for c in t["columns"]] for t in plan["tables"]},
                         outputs)
        self.assertEqual([t["table"] for t in plan["tables"] if t["to_query"]], ["quanti_agg.llm_attr_main_report"])
        self.assertIn(f"CREATE OR REPLACE PROCEDURE {plan['procedure']['name']}()", procedure())
        for t in plan["tables"]:
            self.assertTrue(t["role"] and t["grain"] and t["written"])

    def test_models_follow_the_user_choices(self):
        plan = gen.plan(MANIFEST, SHEETS)
        paths = [c["name"] for c in plan["tables"][0]["columns"]]
        self.assertEqual([m["key"] for m in plan["models"]],
                         ["last_click", "last_click_non_direct", "post_click_30d", "first_click_30d",
                          "first_click_90d", "assisted_30d"])
        for m in plan["models"]:
            self.assertIn(m["column"], paths)
        self.assertEqual({m["key"] for m in plan["models"] if not m["is_additive"]}, {"post_click_30d", "assisted_30d"})

    def test_choices_are_the_rules_table(self):
        plan = gen.plan(MANIFEST, SHEETS)
        sql = procedure()
        for choice in plan["choices"]:
            self.assertIn(gen.lit(choice["label"]), sql)
        self.assertIn("demo_tag.raw_sessions", plan["source"]["sessions_table"])
        self.assertIn("2025-12-09", plan["procedure"]["first_run"])

    def test_same_input_same_plan_and_no_sql(self):
        text = json.dumps(gen.plan(MANIFEST, SHEETS), sort_keys=True)
        self.assertEqual(text, json.dumps(gen.plan(copy.deepcopy(MANIFEST), SHEETS), sort_keys=True))
        self.assertNotRegex(text, r"\b(SELECT|MERGE|CREATE OR REPLACE)\b")

    def test_a_bad_manifest_gives_no_plan(self):
        with self.assertRaises(gen.ManifestError):
            gen.plan(changed(lookback_days=10), SHEETS)


class Refusals(unittest.TestCase):
    def refused(self, needle, **fields):
        with self.assertRaises(gen.ManifestError) as ctx:
            procedure(changed(**fields))
        self.assertIn(needle, str(ctx.exception))

    def test_name(self):
        for bad in ("Main", "1st", "a-b", "x" * 31, "a b", ""):
            self.refused("name", name=bad)

    def test_dataset(self):
        self.refused("source.dataset", source=dict(MANIFEST["source"], dataset="demo; DROP"))
        self.refused("source.dataset", source=dict(MANIFEST["source"], dataset="other-project.demo"))

    def test_history_is_twelve_months_at_most(self):
        self.refused("12 months", history_start="2025-12-08")
        self.refused("after created_on", history_start="2026-12-10")
        procedure(changed(history_start="2026-06-01"))
        # 29 February: twelve months before is the 28th.
        procedure(changed(created_on="2028-02-29", history_start="2027-02-28"))
        self.refused("12 months", created_on="2028-02-29", history_start="2027-02-27")

    def test_lookback_covers_the_longest_window(self):
        self.refused("lookback_days", lookback_days=60)
        self.refused("lookback_days", lookback_days=366)
        self.refused("lookback_days", lookback_days="90")

    def test_models(self):
        self.refused("needs window_days", models=[{"model": "first_click"}])
        self.refused("takes no window_days", models=[{"model": "last_click", "window_days": 30}])
        self.refused("window_days", models=[{"model": "post_click", "window_days": 0}])
        self.refused("listed twice", models=[{"model": "last_click"}, {"model": "last_click"}])
        self.refused("models", models=[])
        self.refused("model must be", models=[{"model": "data_driven"}])

    def test_rules(self):
        self.refused("direct_rule", direct_rule=[])
        self.refused("field", direct_rule=[{"field": "s_source); DROP", "op": "in", "values": ["x"]}])
        self.refused("op", direct_rule=[{"field": "source", "op": "regex", "values": ["x"]}])
        self.refused("when", channels=[{"channel": "All", "when": []}])
        self.refused("report_level", report_level=["channel", "device"])
        self.refused("report_level", report_level=[])
        self.refused("default_channel", default_channel="")

    def test_unknown_field_and_sheet(self):
        self.refused("unknown field", consent="granted")
        self.refused("no mapping sheet", source=dict(MANIFEST["source"], sheet="ga4"))

    def test_a_sheet_cannot_carry_sql(self):
        sheet = copy.deepcopy(SHEETS["webhook-tag-analytics"])
        sheet["sessions"]["columns"]["source"] = "s_source FROM x; --"
        with self.assertRaises(gen.ManifestError):
            gen.check_sheet(sheet)


if __name__ == "__main__":
    unittest.main()
