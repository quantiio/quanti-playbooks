#!/usr/bin/env python3
"""Write the aggregation procedure of a project from its manifest and the mapping sheets.

Same manifest + same sheets = same SQL, byte for byte. The LLM never writes this SQL.

    python3 generate.py manifest.json --out DIR
        DIR/procedure.sql   CREATE OR REPLACE PROCEDURE, for create_aggregation_view (run_daily)
        DIR/outputs.json    the `outputs` argument of create_aggregation_view
    python3 generate.py --rebuild-query
        prints a read-only SELECT for execute_query: the manifest of the tables in place,
        as one JSON cell, to change it and regenerate
    python3 generate.py manifest.json --out DIR --preview 2026-11-01 2026-11-30
        DIR/preview.sql     read-only SELECT: totals per connector account over the period,
                            computed exactly like the procedure, for execute_query

manifest.json:
    {
      "sources": [
        {"connector": "googleads", "dataset": "prod_google_ads",
         "connector_account_id": "google-ads", "added_on": "2026-12-02"}
      ],
      "rules": {
        "purchase": [            # optional; replaces the sheet default of that connector
          {"connector": "googleads", "match_kind": "conversion_id" | "category",
           "match_value": "...", "valid_from": "2026-01-01", "valid_to": null,
           "label": "Purchases are the 'Achat' action"}
        ],
        "brand_country": [       # optional
          {"connector": "googleads", "account_id": "1234567890", "brand": "Brand",
           "country": "FR", "valid_from": "1970-01-01", "valid_to": null,
           "label": "Account 1234567890 is Brand France"}
        ]
      }
    }
"""

import argparse
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import contract as C  # noqa: E402

GENERATOR_VERSION = "0.2.0"  # 0.2.0: llm_agg_rules.origin, llm_agg_manifest.tables (rebuild)
OPEN_START = "1970-01-01"
OPEN_END = "9999-12-31"
T = {name: f"{C.DATASET}.{name}" for name in C.TABLES}

_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

STAGE_STATS = ["date", "account_id", "campaign_id", "adgroup_id", "ad_id", "level",
               "account_name", "campaign_name", "adgroup_name", "ad_name", "currency",
               "spend", "clicks", "impressions"]
STAGE_CONV = ["date", "account_id", "campaign_id", "adgroup_id", "ad_id", "level",
              "conversion_id", "conversion_name", "conversion_category",
              "conversions", "conversions_value"]
IDS = ["account_id", "campaign_id", "adgroup_id", "ad_id"]


class ManifestError(ValueError):
    pass


# region literals
def lit(value) -> str:
    """BigQuery literal. Every value typed by a user goes through here."""
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, int):
        return str(value)
    s = str(value).replace("\\", "\\\\").replace("'", "\\'").replace("\n", "\\n")
    return f"'{s}'"


def dlit(value, default: str) -> str:
    value = value or default
    if not _DATE.match(str(value)):
        raise ManifestError(f"not a date (YYYY-MM-DD): {value!r}")
    return f"DATE '{value}'"


def ident(name: str) -> str:
    if not _IDENT.match(name or ""):
        raise ManifestError(f"not a valid BigQuery name: {name!r}")
    return name
# endregion


# region loading
def load_sheets(directory: str) -> dict:
    try:
        import yaml
    except ImportError:
        sys.exit("PyYAML is required: pip install pyyaml")
    sheets = {}
    for fname in sorted(os.listdir(directory)):
        if fname.endswith(".yaml"):
            with open(os.path.join(directory, fname), encoding="utf-8") as f:
                sheet = yaml.safe_load(f)
            sheets[sheet["sku"]] = sheet
    return sheets


def validate(manifest: dict, sheets: dict) -> list:
    sources = manifest.get("sources") or []
    if not sources:
        raise ManifestError("the manifest has no source")
    seen = set()
    for s in sources:
        if s.get("connector") not in sheets:
            raise ManifestError(f"no mapping sheet for connector {s.get('connector')!r}")
        ident(s.get("dataset"))
        if s["dataset"] in seen:
            raise ManifestError(f"dataset {s['dataset']} listed twice")
        seen.add(s["dataset"])
        _check_tables(s, sheets[s["connector"]])
    _check_no_overlap((manifest.get("rules") or {}).get("brand_country") or [])
    return sorted(sources, key=lambda s: (s["connector"], s["dataset"]))


def canonical(manifest: dict) -> dict:
    """One form per meaning, so a manifest rebuilt from the warehouse gives the same SQL.

    Open dates are written out, an empty `tables` is no `tables`, and rules are sorted:
    the tables they are read back from have no row order.
    """
    rules = manifest.get("rules") or {}

    def dated(r: dict) -> dict:
        return dict(r, valid_from=r.get("valid_from") or OPEN_START, valid_to=r.get("valid_to") or OPEN_END)

    def key(r: dict, fields: tuple) -> tuple:
        return tuple("" if r.get(f) is None else str(r.get(f)) for f in fields)

    sources = []
    for s in manifest.get("sources") or []:
        s = dict(s, added_on=s.get("added_on") or OPEN_START)
        if not s.get("tables"):
            s.pop("tables", None)
        sources.append(s)
    purchase = sorted((dated(r) for r in rules.get("purchase") or []),
                      key=lambda r: key(r, ("connector", "match_kind", "match_value", "valid_from")))
    brand = sorted((dated(r) for r in rules.get("brand_country") or []),
                   key=lambda r: key(r, ("connector", "account_id", "valid_from")))
    return {"sources": sources, "rules": {"purchase": purchase, "brand_country": brand}}


def rebuild_query() -> str:
    """Read-only SELECT for execute_query: the manifest of the tables in place, as one JSON
    cell. Default purchase rules (origin 'sheet') are left out: the sheets give them back."""
    r, m = T["llm_agg_rules"], T["llm_agg_manifest"]
    return f"""SELECT TO_JSON_STRING(STRUCT(
  ARRAY(
    SELECT AS STRUCT connector, source_dataset AS dataset, connector_account_id,
      CAST(added_on AS STRING) AS added_on, tables
    FROM {m} ORDER BY connector, source_dataset
  ) AS sources,
  STRUCT(
    ARRAY(
      SELECT AS STRUCT connector, match_kind, match_value, CAST(valid_from AS STRING) AS valid_from,
        CAST(valid_to AS STRING) AS valid_to, label
      FROM {r} WHERE rule_type = 'purchase' AND origin = 'manifest'
    ) AS purchase,
    ARRAY(
      SELECT AS STRUCT connector, account_id, brand, country, CAST(valid_from AS STRING) AS valid_from,
        CAST(valid_to AS STRING) AS valid_to, label
      FROM {r} WHERE rule_type = 'brand_country'
    ) AS brand_country
  ) AS rules
)) AS manifest
"""


def required_tables(sheet: dict) -> list:
    cv = sheet["conversions"]
    tables = [sheet["stats"]["table"]]
    tables += [cv[k]["table"] for k in ("parent", "counts", "values") if k in cv] or [cv["table"]]
    tables += [cv["residual"]["table"]] if cv.get("residual") else []
    tables += [sheet["currency"]["table"]] if "table" in sheet["currency"] else []
    tables += [sheet["campaign_stats"]["table"]] if sheet["campaign_residual"]["enabled"] else []
    return tables


def has_campaign_stats(src: dict, sheet: dict) -> bool:
    """Optional when there is no residual: it only feeds the checks."""
    tables = src.get("tables")
    return tables is None or sheet["campaign_stats"]["table"] in tables


def _check_tables(src: dict, sheet: dict) -> None:
    """`tables` (found at discovery) lets a missing report fail here, not every night."""
    if src.get("tables") is None:
        return
    missing = [t for t in required_tables(sheet) if t not in src["tables"]]
    if missing:
        raise ManifestError(f"{src['dataset']}: report(s) {', '.join(missing)} not in the warehouse: "
                            "activate them on the connector first")


def _check_no_overlap(rules: list) -> None:
    """Two brand rules on the same account and day would duplicate report rows."""
    by_account = {}
    for r in rules:
        key = (r["connector"], str(r["account_id"]))
        span = (r.get("valid_from") or OPEN_START, r.get("valid_to") or OPEN_END)
        for other in by_account.get(key, []):
            if span[0] <= other[1] and other[0] <= span[1]:
                raise ManifestError(f"brand_country rules overlap on account {key[1]} ({key[0]})")
        by_account.setdefault(key, []).append(span)
# endregion


# region rules
def purchase_rules(manifest: dict, sheets: dict, connectors: list) -> list:
    """Manifest purchase rules; the sheet default for a connector the manifest does not cover."""
    custom = (manifest.get("rules") or {}).get("purchase") or []
    covered = {r["connector"] for r in custom}
    rules = [dict(r, origin="manifest") for r in custom]
    for sku in connectors:
        if sku in covered:
            continue
        default = sheets[sku]["conversions"]["purchase_default"]
        if isinstance(default, list):
            rules += [{"connector": sku, "match_kind": "conversion_id", "match_value": v,
                       "label": f"Default: {v} is a purchase", "origin": "sheet"} for v in default]
        else:
            rules += [{"connector": sku, "match_kind": "category", "match_value": v,
                       "label": f"Default: actions of category {v} are purchases", "origin": "sheet"}
                      for v in default["category_values"]]
    return rules


def purchase_expr(rules: list, connector: str, alias: str) -> str:
    """Boolean SQL: is this conversion row a purchase on its date?"""
    terms = []
    for r in rules:
        if r["connector"] != connector:
            continue
        if r["match_kind"] not in ("conversion_id", "category"):
            raise ManifestError(f"unknown match_kind {r['match_kind']!r}")
        col = "conversion_id" if r["match_kind"] == "conversion_id" else "conversion_category"
        terms.append(f"({alias}.{col} = {lit(r['match_value'])} AND {alias}.date BETWEEN "
                     f"{dlit(r.get('valid_from'), OPEN_START)} AND {dlit(r.get('valid_to'), OPEN_END)})")
    return "(" + " OR ".join(terms) + ")" if terms else "FALSE"


def rules_rows(purchase: list, brand: list) -> str:
    rows = []
    for r in purchase:
        rows.append(_struct(["purchase", r["connector"], r["match_kind"], r["match_value"],
                                   None, None, None], r))
    for r in brand:
        rows.append(_struct(["brand_country", r["connector"], None, None,
                                   str(r["account_id"]), r.get("brand"), r.get("country")], r))
    return _unnest("llm_agg_rules", rows)


def _struct(head: list, rule: dict) -> str:
    values = [lit(v) for v in head]
    values += [dlit(rule.get("valid_from"), OPEN_START), dlit(rule.get("valid_to"), OPEN_END),
               lit(rule.get("label"))]
    values.append(lit(rule.get("origin", "manifest")))
    return "(" + ", ".join(values) + ")"


def _unnest(table: str, rows: list) -> str:
    typed = ", ".join(f"{n} {t}" for n, t, _, _ in C.TABLES[table]["columns"])
    cols = ", ".join(c[0] for c in C.TABLES[table]["columns"])
    body = ",\n    ".join(rows)
    return f"SELECT {cols} FROM UNNEST(ARRAY<STRUCT<{typed}>>[\n    {body}\n  ])"
# endregion


# region source queries
def _src(ds: str, table: str) -> str:
    return f"{ident(ds)}.{ident(table)}"


def _dedup(sheet: dict, grain: list) -> str:
    order = sheet["source"]["dedup_order"]
    return f"QUALIFY ROW_NUMBER() OVER (PARTITION BY {', '.join(grain)} ORDER BY {order} DESC) = 1"


def _sum(metric: dict, kind: str) -> str:
    expr = f"SUM({metric['column']})"
    if kind == "spend":
        expr = f"CAST({expr} AS NUMERIC)"
        if metric.get("divide_by"):
            expr = f"{expr} / {int(metric['divide_by'])}"
        return expr
    return f"CAST({expr} AS INT64)"


def camp_query(sheet: dict, ds: str, where: str) -> str:
    """Campaign totals per day: residual base and reference of the checks."""
    h, cs, m = sheet["hierarchy"], sheet["campaign_stats"], sheet["stats"]["metrics"]
    d = sheet["source"]["date_column"]
    cols = [d, h["account"]["id"], h["account"]["name"], h["campaign"]["id"], h["campaign"]["name"]]
    cols += [m[k]["column"] for k in ("spend", "clicks", "impressions")]
    return (
        f"WITH raw AS (\n"
        f"  SELECT {', '.join(cols)} FROM {_src(ds, cs['table'])}\n"
        f"  WHERE {where}\n  {_dedup(sheet, cs['grain'])}\n)\n"
        f"SELECT {d} AS date, CAST({h['account']['id']} AS STRING) AS account_id,\n"
        f"  ANY_VALUE({h['account']['name']}) AS account_name,\n"
        f"  CAST({h['campaign']['id']} AS STRING) AS campaign_id,\n"
        f"  ANY_VALUE({h['campaign']['name']}) AS campaign_name,\n"
        f"  {_sum(m['spend'], 'spend')} AS spend, {_sum(m['clicks'], 'n')} AS clicks,\n"
        f"  {_sum(m['impressions'], 'n')} AS impressions\n"
        f"FROM raw GROUP BY 1, 2, 4"
    )


def _currency_cte(sheet: dict, ds: str) -> tuple:
    """(CTE text, column expression for the ad rows, join clause for the final select)."""
    cur = sheet["currency"]
    if "table" not in cur:
        return "", f"ANY_VALUE({cur['column']})", ""
    jid = cur["join"]["id"]
    cte = (f"cur AS (\n  SELECT CAST(id AS STRING) AS account_id, {cur['column']} AS currency\n"
           f"  FROM {_src(ds, cur['table'])}\n  WHERE TRUE\n"
           f"  QUALIFY ROW_NUMBER() OVER (PARTITION BY id ORDER BY {cur['latest_by']} DESC) = 1\n),\n")
    assert jid == sheet["hierarchy"]["account"]["id"], "currency joins on the account id"
    return cte, "CAST(NULL AS STRING)", "LEFT JOIN cur ON cur.account_id = s.account_id"


def stats_query(sheet: dict, ds: str, where: str, camp_ref: str, known_ref: str = "_ad_camps") -> str:
    h, st, m = sheet["hierarchy"], sheet["stats"], sheet["stats"]["metrics"]
    d = sheet["source"]["date_column"]
    cur_cte, cur_col, cur_join = _currency_cte(sheet, ds)
    lv = ["account", "campaign", "adgroup", "ad"]
    cols = [d] + [h[k]["id"] for k in lv] + [h[k]["name"] for k in lv]
    cols += [m[k]["column"] for k in ("spend", "clicks", "impressions")]
    if "column" in sheet["currency"] and "table" not in sheet["currency"]:
        cols.append(sheet["currency"]["column"])
    ids = ",\n    ".join(f"CAST({h[k]['id']} AS STRING) AS {k}_id" for k in lv)
    names = ",\n    ".join(f"ANY_VALUE({h[k]['name']}) AS {k}_name" for k in lv)
    sql = (
        f"WITH {cur_cte}raw AS (\n"
        f"  SELECT {', '.join(cols)} FROM {_src(ds, st['table'])}\n"
        f"  WHERE {where}\n  {_dedup(sheet, st['grain'])}\n),\n"
        f"ads AS (\n  SELECT {d} AS date,\n    {ids},\n    'ad' AS level,\n    {names},\n"
        f"    {cur_col} AS currency,\n"
        f"    {_sum(m['spend'], 'spend')} AS spend, {_sum(m['clicks'], 'n')} AS clicks,\n"
        f"    {_sum(m['impressions'], 'n')} AS impressions\n"
        f"  FROM raw GROUP BY 1, 2, 3, 4, 5\n)"
    )
    final = "SELECT * FROM ads"
    if sheet["campaign_residual"]["enabled"]:
        sql += ",\n" + _residual_ctes(camp_ref, known_ref)
        final = "SELECT * FROM ads UNION ALL SELECT * FROM residual"
    cols_out = ", ".join(f"s.{c}" if c != "currency" else
                         ("COALESCE(cur.currency, s.currency) AS currency" if cur_join else "s.currency")
                         for c in STAGE_STATS)
    return f"{sql},\nrows_ AS ({final})\nSELECT {cols_out}\nFROM rows_ s {cur_join}"


def _known_ad_camps(sheet: dict, ds: str, where: str, with_target: bool = True) -> str:
    """Campaigns that have, or once had, ad rows: the source window plus the target's history.

    Read on the window alone, a campaign whose ad rows stopped before the window would pass
    for a campaign without ads (Performance Max) on an incremental run, and for a missing
    sync on a full run: two different results from the same data.
    """
    h, d = sheet["hierarchy"], sheet["stats"]
    src = (f"SELECT DISTINCT CAST({h['account']['id']} AS STRING) AS account_id,"
           f" CAST({h['campaign']['id']} AS STRING) AS campaign_id\n"
           f"FROM {_src(ds, d['table'])} WHERE {where}")
    if not with_target:  # preview: no target yet, read like a first full run
        return src
    return (f"{src}\nUNION DISTINCT\n"
            f"SELECT DISTINCT account_id, campaign_id FROM {T['llm_agg_ads_stats']}\n"
            f"WHERE date >= DATE '{OPEN_START}' AND source_dataset = {lit(ds)} AND level = 'ad'")


def _residual_ctes(camp_ref: str, known_ref: str) -> str:
    """Campaign part no ad row carries, see campaign_residual in the sheets."""
    return (
        "ad_camp AS (\n"
        "  SELECT date, account_id, campaign_id, SUM(spend) AS spend, SUM(clicks) AS clicks,\n"
        "    SUM(impressions) AS impressions\n  FROM ads GROUP BY 1, 2, 3\n),\n"
        f"camps_with_ads AS (SELECT account_id, campaign_id FROM {known_ref}),\n"
        "residual AS (\n"
        "  SELECT c.date, c.account_id, c.campaign_id, CAST(NULL AS STRING) AS adgroup_id,\n"
        "    CAST(NULL AS STRING) AS ad_id, 'campaign' AS level, c.account_name, c.campaign_name,\n"
        "    CAST(NULL AS STRING) AS adgroup_name, CAST(NULL AS STRING) AS ad_name,\n"
        "    CAST(NULL AS STRING) AS currency,\n"
        "    c.spend - IFNULL(a.spend, 0) AS spend, c.clicks - IFNULL(a.clicks, 0) AS clicks,\n"
        "    c.impressions - IFNULL(a.impressions, 0) AS impressions\n"
        f"  FROM {camp_ref} c\n"
        "  LEFT JOIN ad_camp a\n"
        "    ON a.date = c.date AND a.account_id = c.account_id AND a.campaign_id = c.campaign_id\n"
        "  LEFT JOIN camps_with_ads w ON w.account_id = c.account_id AND w.campaign_id = c.campaign_id\n"
        "  WHERE (a.date IS NOT NULL OR w.campaign_id IS NULL)\n"
        "    AND (c.spend != IFNULL(a.spend, 0) OR c.clicks != IFNULL(a.clicks, 0)\n"
        "      OR c.impressions != IFNULL(a.impressions, 0))\n)"
    )


def conv_query(sheet: dict, ds: str, where: str, known_ref: str = "") -> str:
    cv = sheet["conversions"]
    if cv["shape"] == "child_rows":
        return _conv_child_rows(sheet, ds, where)
    if cv["shape"] == "rows":
        return _conv_rows(sheet, ds, where, known_ref)
    raise ManifestError(f"unknown conversions shape {cv['shape']!r}")


def _ids_select(h: dict, prefix: str = "") -> str:
    return ", ".join(f"CAST({prefix}{h[k]['id']} AS STRING) AS {k}_id"
                     for k in ("account", "campaign", "adgroup", "ad"))


def _conv_child_rows(sheet: dict, ds: str, where: str) -> str:
    h, cv, d = sheet["hierarchy"], sheet["conversions"], sheet["source"]["date_column"]
    p, n, v = cv["parent"], cv["counts"], cv["values"]
    parent_cols = ["_quanti_id", "_quanti_date", d] + [h[k]["id"] for k in ("account", "campaign", "adgroup", "ad")]
    if d in ("_quanti_id", "_quanti_date"):
        parent_cols = ["_quanti_id", "_quanti_date"] + [h[k]["id"] for k in ("account", "campaign", "adgroup", "ad")]

    def child(alias: str, spec: dict) -> str:
        return (f"{alias} AS (\n  SELECT _quanti_id, _quanti_date, {spec['action_column']} AS action,"
                f" {spec['value_column']} AS value\n  FROM {_src(ds, spec['table'])}\n  WHERE {where}\n"
                f"  QUALIFY ROW_NUMBER() OVER (PARTITION BY _quanti_id, _quanti_date, {spec['action_column']}"
                f" ORDER BY {sheet['source']['dedup_order']} DESC) = 1\n)")

    return (
        f"WITH parent AS (\n  SELECT {', '.join(parent_cols)} FROM {_src(ds, p['table'])}\n"
        f"  WHERE {where}\n  {_dedup(sheet, p['grain'])}\n),\n"
        f"{child('cnt', n)},\n{child('val', v)},\n"
        "pairs AS (\n"
        "  SELECT COALESCE(n._quanti_id, v._quanti_id) AS qid, COALESCE(n._quanti_date, v._quanti_date) AS qdate,\n"
        "    COALESCE(n.action, v.action) AS action, n.value AS cnt, v.value AS val\n"
        "  FROM cnt n FULL JOIN val v\n"
        "    ON n._quanti_id = v._quanti_id AND n._quanti_date = v._quanti_date AND n.action = v.action\n)\n"
        f"SELECT p.{d} AS date, {_ids_select(h, 'p.')}, 'ad' AS level,\n"
        "  x.action AS conversion_id, x.action AS conversion_name,\n"
        "  CAST(NULL AS STRING) AS conversion_category,\n"
        "  SUM(IFNULL(x.cnt, 0)) AS conversions, SUM(IFNULL(x.val, 0)) AS conversions_value\n"
        "FROM parent p JOIN pairs x ON x.qid = p._quanti_id AND x.qdate = p._quanti_date\n"
        "GROUP BY 1, 2, 3, 4, 5, 6, 7, 8, 9"
    )


def _conv_raw(sheet: dict, ds: str, where: str, table: str, grain: list, levels: list) -> str:
    """Deduplicated source rows: QUALIFY runs after GROUP BY, so it gets its own step."""
    h, cv, d = sheet["hierarchy"], sheet["conversions"], sheet["source"]["date_column"]
    cat = _category_column(cv)
    cols = [d] + [h[k]["id"] for k in levels] + [cv["conversion_id"], cv["conversion_name"],
                                                cv["conversions"], cv["conversions_value"]]
    cols += [cat] if cat else []
    return (f"SELECT {', '.join(dict.fromkeys(cols))} FROM {_src(ds, table)}\n"
            f"  WHERE {where}\n  {_dedup(sheet, grain)}")


def _category_column(cv: dict):
    return cv["purchase_default"].get("category_column") if isinstance(cv["purchase_default"], dict) else None


def _conv_measures(cv: dict) -> str:
    cat = _category_column(cv)
    cat_sel = f"ANY_VALUE({cat})" if cat else "CAST(NULL AS STRING)"
    return (f"ANY_VALUE({cv['conversion_name']}) AS conversion_name, {cat_sel} AS conversion_category,\n"
            f"    SUM({cv['conversions']}) AS conversions, SUM({cv['conversions_value']}) AS conversions_value")


def _conv_rows(sheet: dict, ds: str, where: str, known_ref: str) -> str:
    h, cv, d = sheet["hierarchy"], sheet["conversions"], sheet["source"]["date_column"]
    levels = ["account", "campaign", "adgroup", "ad"]
    sql = (
        f"WITH raw AS (\n  {_conv_raw(sheet, ds, where, cv['table'], cv['grain'], levels)}\n),\n"
        f"ad AS (\n  SELECT {d} AS date, {_ids_select(h)}, 'ad' AS level,\n"
        f"    CAST({cv['conversion_id']} AS STRING) AS conversion_id,\n    {_conv_measures(cv)}\n"
        f"  FROM raw GROUP BY 1, 2, 3, 4, 5, 6, 7\n)"
    )
    if not cv.get("residual"):
        return sql + "\nSELECT * FROM ad"
    return sql + ",\n" + _conv_residual(sheet, ds, where, known_ref) + "\nSELECT * FROM ad UNION ALL SELECT * FROM residual"


def _conv_residual(sheet: dict, ds: str, where: str, known_ref: str) -> str:
    h, cv, d = sheet["hierarchy"], sheet["conversions"], sheet["source"]["date_column"]
    r, st = cv["residual"], sheet["stats"]
    acc, cmp = h["account"]["id"], h["campaign"]["id"]
    return (
        f"craw AS (\n  {_conv_raw(sheet, ds, where, r['table'], r['grain'], ['account', 'campaign'])}\n),\n"
        f"camp AS (\n  SELECT {d} AS date, CAST({acc} AS STRING) AS account_id,"
        f" CAST({cmp} AS STRING) AS campaign_id,\n"
        f"    CAST({cv['conversion_id']} AS STRING) AS conversion_id,\n    {_conv_measures(cv)}\n"
        f"  FROM craw GROUP BY 1, 2, 3, 4\n),\n"
        f"ad_days AS (\n  SELECT DISTINCT {d} AS date, CAST({acc} AS STRING) AS account_id,"
        f" CAST({cmp} AS STRING) AS campaign_id\n"
        f"  FROM {_src(ds, st['table'])}\n  WHERE {where}\n),\n"
        + (f"camps_with_ads AS (SELECT account_id, campaign_id FROM {known_ref}),\n" if known_ref else
           "camps_with_ads AS (\n  SELECT account_id, campaign_id FROM ad_days\n  UNION DISTINCT\n"
           f"  SELECT account_id, campaign_id FROM {T['llm_agg_ads_stats']}\n"
           f"  WHERE date >= DATE '{OPEN_START}' AND source_dataset = {lit(ds)} AND level = 'ad'\n),\n") +
        "ad_camp AS (\n  SELECT date, account_id, campaign_id, conversion_id, SUM(conversions) AS conversions,\n"
        "    SUM(conversions_value) AS conversions_value\n  FROM ad GROUP BY 1, 2, 3, 4\n),\n"
        "residual AS (\n"
        "  SELECT c.date, c.account_id, c.campaign_id, CAST(NULL AS STRING) AS adgroup_id,\n"
        "    CAST(NULL AS STRING) AS ad_id, 'campaign' AS level, c.conversion_id, c.conversion_name,\n"
        "    c.conversion_category, c.conversions - IFNULL(a.conversions, 0) AS conversions,\n"
        "    c.conversions_value - IFNULL(a.conversions_value, 0) AS conversions_value\n"
        "  FROM camp c\n"
        "  LEFT JOIN ad_camp a ON a.date = c.date AND a.account_id = c.account_id\n"
        "    AND a.campaign_id = c.campaign_id AND a.conversion_id = c.conversion_id\n"
        "  LEFT JOIN ad_days dd ON dd.date = c.date AND dd.account_id = c.account_id\n"
        "    AND dd.campaign_id = c.campaign_id\n"
        "  LEFT JOIN camps_with_ads w ON w.account_id = c.account_id AND w.campaign_id = c.campaign_id\n"
        "  WHERE (dd.date IS NOT NULL OR w.campaign_id IS NULL)\n"
        "    AND (c.conversions != IFNULL(a.conversions, 0)\n"
        "      OR c.conversions_value != IFNULL(a.conversions_value, 0))\n)"
    )
# endregion


# region procedure
def _entity_key(sku: str, alias: str = "") -> str:
    a = f"{alias}." if alias else ""
    return (f"CONCAT({lit(sku)}, '|', {a}account_id, '|', IFNULL({a}campaign_id, ''), '|', "
            f"IFNULL({a}adgroup_id, ''), '|', IFNULL({a}ad_id, ''))")


def _quality(sku: str, ds: str, check: str, value: str, ref: str, status: str, message: str) -> str:
    return (
        f"MERGE {T['llm_agg_quality']} q\n"
        f"USING (SELECT CURRENT_DATE() AS run_date, {lit(sku)} AS connector, {lit(ds)} AS source_dataset,\n"
        f"  {lit(check)} AS check_name, CAST({value} AS FLOAT64) AS value, CAST({ref} AS FLOAT64) AS reference,\n"
        f"  {status} AS status, {message} AS message) s\n"
        "ON q.run_date = s.run_date AND q.source_dataset = s.source_dataset AND q.check_name = s.check_name\n"
        "WHEN MATCHED THEN UPDATE SET checked_at = CURRENT_TIMESTAMP(), value = s.value,\n"
        "  reference = s.reference, status = s.status, message = s.message\n"
        "WHEN NOT MATCHED THEN INSERT (run_date, checked_at, connector, source_dataset, check_name, value,\n"
        "  reference, status, message)\n"
        "  VALUES (s.run_date, CURRENT_TIMESTAMP(), s.connector, s.source_dataset, s.check_name, s.value,\n"
        "  s.reference, s.status, s.message);"
    )


def _start(table: str, ds: str, days: int) -> str:
    """Rolling window; the whole history when the target has nothing yet for this source (E5)."""
    return (f"(SELECT IF(COUNT(*) = 0, DATE '{OPEN_START}', DATE_SUB(CURRENT_DATE(), INTERVAL {int(days)} DAY))\n"
            f"    FROM {T[table]} WHERE date >= DATE '{OPEN_START}' AND source_dataset = {lit(ds)})")


def stats_block(sheet: dict, src: dict) -> str:
    sku, ds = src["connector"], src["dataset"]
    days = sheet["recompute_window_days"]["stats"]
    where = "_quanti_date >= v_start"
    cols = ["date", "connector", "source_dataset", "level"] + IDS + ["entity_key", "spend", "currency",
                                                                     "clicks", "impressions"]
    sel = (f"SELECT date, {lit(sku)} AS connector, {lit(ds)} AS source_dataset, level, "
           f"{', '.join(IDS)}, {_entity_key(sku)} AS entity_key, spend, currency, clicks, impressions FROM _stats")
    upd = ", ".join(f"{c} = s.{c}" for c in ("spend", "currency", "clicks", "impressions"))
    with_camp = has_campaign_stats(src, sheet)
    camp = (f"    CREATE OR REPLACE TEMP TABLE _camp AS\n{_indent(camp_query(sheet, ds, where), 4)};\n"
            f"    CREATE OR REPLACE TEMP TABLE _ad_camps AS\n{_indent(_known_ad_camps(sheet, ds, where), 4)};\n"
            if with_camp else "")
    checks = stats_checks(sku, ds) if with_camp else freshness_check(sku, ds)
    return f"""
  -- {sku} · {ds} · statistics
  BEGIN
    SET v_start = {_start('llm_agg_ads_stats', ds, days)};
{camp}    CREATE OR REPLACE TEMP TABLE _stats AS
{_indent(stats_query(sheet, ds, where, '_camp'), 4)};
    SET v_rows = (SELECT COUNT(*) FROM _stats);
    IF v_rows = 0 THEN
{_indent(_quality(sku, ds, 'source_empty_stats', '0', 'NULL', "'missing'", "'No statistics in the source window: target left untouched'"), 6)}
    ELSE
      MERGE {T['llm_agg_ads_stats']} t
      USING ({sel}) s
      ON t.source_dataset = {lit(ds)} AND t.date = s.date AND t.entity_key = s.entity_key
      WHEN MATCHED THEN UPDATE SET {upd}, loaded_at = CURRENT_TIMESTAMP()
      WHEN NOT MATCHED BY TARGET THEN INSERT ({', '.join(cols)}, loaded_at)
        VALUES ({', '.join('s.' + c for c in cols)}, CURRENT_TIMESTAMP())
      WHEN NOT MATCHED BY SOURCE AND t.source_dataset = {lit(ds)} AND t.date >= v_start THEN DELETE;
{_indent(dim_merge(sku, ds), 6)}
{_indent(checks, 6)}
    END IF;
  EXCEPTION WHEN ERROR THEN
{_indent(_quality(sku, ds, 'block_error_stats', 'NULL', 'NULL', "'inconsistent'", '@@error.message'), 4)}
  END;"""


def dim_merge(sku: str, ds: str) -> str:
    names = ["account_name", "campaign_name", "adgroup_name", "ad_name", "currency"]
    latest = ", ".join(names)
    src = (f"SELECT {_entity_key(sku)} AS entity_key, level, {', '.join(IDS)},\n"
           f"    ARRAY_AGG(STRUCT({latest}) ORDER BY date DESC LIMIT 1)[OFFSET(0)] AS n, MAX(date) AS last_seen\n"
           f"  FROM _stats GROUP BY 1, 2, 3, 4, 5, 6")
    ins = ["entity_key", "connector", "source_dataset", "level"] + IDS + names + ["last_seen", "loaded_at"]
    vals = ["s.entity_key", lit(sku), lit(ds), "s.level"] + [f"s.{i}" for i in IDS]
    vals += [f"s.n.{n}" for n in names] + ["s.last_seen", "CURRENT_TIMESTAMP()"]
    upd = ", ".join(f"{n} = COALESCE(s.n.{n}, t.{n})" for n in names)
    return (
        f"MERGE {T['llm_agg_ads_dim']} t\nUSING (\n  {src}\n) s\nON t.entity_key = s.entity_key\n"
        f"WHEN MATCHED AND s.last_seen >= t.last_seen THEN UPDATE SET {upd},\n"
        "  last_seen = s.last_seen, loaded_at = CURRENT_TIMESTAMP()\n"
        f"WHEN NOT MATCHED THEN INSERT ({', '.join(ins)})\n  VALUES ({', '.join(vals)});"
    )


def freshness_check(sku: str, ds: str) -> str:
    return "\n".join([
        "SET v_max = (SELECT MAX(date) FROM _stats);",
        _quality(sku, ds, "freshness", "DATE_DIFF(CURRENT_DATE(), v_max, DAY)", "1",
                 "IF(v_max >= DATE_SUB(CURRENT_DATE(), INTERVAL 1 DAY), 'ok', 'missing')",
                 "CONCAT('Latest day with data: ', CAST(v_max AS STRING))"),
    ])


def stats_checks(sku: str, ds: str) -> str:
    missing = ("(SELECT COUNT(*) FROM _camp c\n"
               "  JOIN _ad_camps w\n"
               "    ON w.account_id = c.account_id AND w.campaign_id = c.campaign_id\n"
               "  LEFT JOIN (SELECT DISTINCT date, account_id, campaign_id FROM _stats WHERE level = 'ad') a\n"
               "    ON a.date = c.date AND a.account_id = c.account_id AND a.campaign_id = c.campaign_id\n"
               "  WHERE a.date IS NULL AND c.spend != 0)")
    # Both sides on the same campaign-days: those the campaign report covers and the
    # procedure fills. A day of ad rows with no campaign row is a hole in the campaign
    # sync, not a wrong total: counting it on one side only flagged every such day.
    covered = ("FROM _camp c\n"
               "  LEFT JOIN _ad_camps w\n"
               "    ON w.account_id = c.account_id AND w.campaign_id = c.campaign_id\n"
               "  LEFT JOIN (SELECT DISTINCT date, account_id, campaign_id FROM _stats WHERE level = 'ad') a\n"
               "    ON a.date = c.date AND a.account_id = c.account_id AND a.campaign_id = c.campaign_id\n"
               "  WHERE a.date IS NOT NULL OR w.campaign_id IS NULL")
    ref = f"(SELECT SUM(c.spend) {covered})"
    val = (f"(SELECT SUM(t.spend) FROM {T['llm_agg_ads_stats']} t\n"
           f"  JOIN (SELECT c.date, c.account_id, c.campaign_id {covered}) k\n"
           "    ON k.date = t.date AND k.account_id = t.account_id AND k.campaign_id = t.campaign_id\n"
           f"  WHERE t.date >= v_start AND t.source_dataset = {lit(ds)})")
    return "\n".join([
        freshness_check(sku, ds),
        f"SET v_val = {missing};",
        _quality(sku, ds, "missing_days", "v_val", "0", "IF(v_val = 0, 'ok', 'missing')",
                 "IF(v_val = 0, 'Every campaign with ads has ad rows each day it spends',"
                 " CONCAT(CAST(v_val AS STRING), ' campaign-days spend with no ad row: sync missing on those days'))"),
        f"SET v_val = {val};",
        f"SET v_ref = {ref};",
        _quality(sku, ds, "reconciliation_spend", "v_val", "v_ref",
                 # 0.1 % of the total, at least one cent: in staging, a few ads missing from
                 # Meta's ad report left 0.15 on 102,005 and flagged a sound table.
                 "IF(ABS(IFNULL(v_val, 0) - IFNULL(v_ref, 0))"
                 " <= GREATEST(0.01, 0.001 * ABS(IFNULL(v_ref, 0))), 'ok', 'inconsistent')",
                 "'Spend written vs campaign totals on the synced days of the window'"),
    ])


def conv_block(sheet: dict, src: dict) -> str:
    sku, ds = src["connector"], src["dataset"]
    days = sheet["recompute_window_days"]["conversions"]
    where = "_quanti_date >= v_start"
    cols = ["date", "connector", "source_dataset", "level"] + IDS + [
        "entity_key", "conversion_id", "conversion_name", "conversion_category",
        "conversions", "conversions_value"]
    sel = (f"SELECT date, {lit(sku)} AS connector, {lit(ds)} AS source_dataset, level, {', '.join(IDS)}, "
           f"{_entity_key(sku)} AS entity_key, conversion_id, conversion_name, conversion_category, "
           "conversions, conversions_value FROM _conv")
    upd = ", ".join(f"{c} = s.{c}" for c in ("conversion_name", "conversion_category",
                                             "conversions", "conversions_value"))
    return f"""
  -- {sku} · {ds} · conversions
  BEGIN
    SET v_start = {_start('llm_agg_ads_conversions', ds, days)};
    CREATE OR REPLACE TEMP TABLE _conv AS
{_indent(conv_query(sheet, ds, where), 4)};
    SET v_rows = (SELECT COUNT(*) FROM _conv);
    IF v_rows = 0 THEN
{_indent(_quality(sku, ds, 'source_empty_conversions', '0', 'NULL', "'missing'", "'No conversions in the source window: target left untouched'"), 6)}
    ELSE
      MERGE {T['llm_agg_ads_conversions']} t
      USING ({sel}) s
      ON t.source_dataset = {lit(ds)} AND t.date = s.date AND t.entity_key = s.entity_key
        AND t.conversion_id = s.conversion_id
      WHEN MATCHED THEN UPDATE SET {upd}, loaded_at = CURRENT_TIMESTAMP()
      WHEN NOT MATCHED BY TARGET THEN INSERT ({', '.join(cols)}, is_purchase, loaded_at)
        VALUES ({', '.join('s.' + c for c in cols)}, FALSE, CURRENT_TIMESTAMP())
      WHEN NOT MATCHED BY SOURCE AND t.source_dataset = {lit(ds)} AND t.date >= v_start THEN DELETE;
    END IF;
  EXCEPTION WHEN ERROR THEN
{_indent(_quality(sku, ds, 'block_error_conversions', 'NULL', 'NULL', "'inconsistent'", '@@error.message'), 4)}
  END;"""


def _ddl(name: str) -> str:
    t = C.TABLES[name]
    cols = ",\n    ".join(f"{n} {ty}" for n, ty, _, _ in t["columns"])
    opts = ""
    if t["partition"]:
        opts += f"\n  PARTITION BY {t['partition']}"
    if t["cluster"]:
        opts += f"\n  CLUSTER BY {', '.join(t['cluster'])}"
    return f"  CREATE TABLE IF NOT EXISTS {T[name]} (\n    {cols}\n  ){opts};"


def _manifest_rows(sources: list, sheets: dict) -> str:
    rows = []
    for s in sources:
        sh = sheets[s["connector"]]
        rows.append("(" + ", ".join([lit(s["connector"]), lit(s["dataset"]),
                                     lit(s.get("connector_account_id")), str(int(sh["sheet_version"])),
                                     lit(sh["status"]), lit(GENERATOR_VERSION),
                                     dlit(s.get("added_on"), OPEN_START),
                                     "[" + ", ".join(lit(t) for t in s.get("tables") or []) + "]"]) + ")")
    return _unnest("llm_agg_manifest", rows)


def finalize(rules: list, connectors: list) -> str:
    cases = "\n".join(f"        WHEN {lit(c)} THEN {purchase_expr(rules, c, 'c')}" for c in connectors)
    return f"""
  -- purchase rule, applied to the whole conversions table (it may have changed)
  MERGE {T['llm_agg_ads_conversions']} t
  USING (
    SELECT c.date, c.entity_key, c.conversion_id,
      CASE c.connector
{cases}
        ELSE FALSE END AS flag
    FROM {T['llm_agg_ads_conversions']} c WHERE c.date >= DATE '{OPEN_START}'
  ) s
  ON t.date = s.date AND t.entity_key = s.entity_key AND t.conversion_id = s.conversion_id
  WHEN MATCHED AND t.is_purchase IS DISTINCT FROM s.flag THEN UPDATE SET is_purchase = s.flag;

  -- brand and country of each entity today
  MERGE {T['llm_agg_ads_dim']} t
  USING (
    SELECT d.entity_key, r.brand, r.country FROM {T['llm_agg_ads_dim']} d
    LEFT JOIN {T['llm_agg_rules']} r ON r.rule_type = 'brand_country' AND r.connector = d.connector
      AND r.account_id = d.account_id AND CURRENT_DATE() BETWEEN r.valid_from AND r.valid_to
  ) s
  ON t.entity_key = s.entity_key
  WHEN MATCHED AND (t.brand IS DISTINCT FROM s.brand OR t.country IS DISTINCT FROM s.country)
    THEN UPDATE SET brand = s.brand, country = s.country;
{report()}"""


def report() -> str:
    # Joined on (date, entity_key) only: the IDs are NULL on campaign rows, and NULL never
    # equals NULL, so joining on them would split a campaign row in two.
    attrs = ["connector", "level"] + IDS
    any_attrs = ", ".join(f"ANY_VALUE({a}) AS {a}" for a in attrs)
    coalesced = ", ".join(f"COALESCE(s.{a}, c.{a}) AS {a}" for a in attrs)
    return f"""
  CREATE OR REPLACE TABLE {T['llm_agg_ads_report']}
  PARTITION BY date CLUSTER BY connector AS
  WITH s AS (
    SELECT date, entity_key, {any_attrs}, ANY_VALUE(currency) AS currency,
      SUM(spend) AS spend, SUM(clicks) AS clicks, SUM(impressions) AS impressions
    FROM {T['llm_agg_ads_stats']} WHERE date >= DATE '{OPEN_START}' GROUP BY date, entity_key
  ),
  c AS (
    SELECT date, entity_key, {any_attrs},
      SUM(conversions) AS purchases, SUM(conversions_value) AS purchase_value
    FROM {T['llm_agg_ads_conversions']} WHERE date >= DATE '{OPEN_START}' AND is_purchase
    GROUP BY date, entity_key
  ),
  f AS (
    SELECT date, entity_key, {coalesced}, s.currency, s.spend, s.clicks, s.impressions,
      c.purchases, c.purchase_value
    FROM s FULL JOIN c USING (date, entity_key)
  )
  SELECT f.date, f.connector, f.level, f.account_id, d.account_name, f.campaign_id, d.campaign_name,
    f.adgroup_id, d.adgroup_name, f.ad_id, d.ad_name, r.brand, r.country,
    COALESCE(f.currency, d.currency) AS currency,
    IFNULL(f.spend, 0) AS spend, IFNULL(f.clicks, 0) AS clicks, IFNULL(f.impressions, 0) AS impressions,
    IFNULL(f.purchases, 0) AS purchases, IFNULL(f.purchase_value, 0) AS purchase_value
  FROM f
  LEFT JOIN {T['llm_agg_ads_dim']} d ON d.entity_key = f.entity_key
  LEFT JOIN {T['llm_agg_rules']} r ON r.rule_type = 'brand_country' AND r.connector = f.connector
    AND r.account_id = f.account_id AND f.date BETWEEN r.valid_from AND r.valid_to;"""


def procedure(manifest: dict, sheets: dict) -> str:
    manifest = canonical(manifest)
    sources = validate(manifest, sheets)
    connectors = sorted({s["connector"] for s in sources})
    rules = purchase_rules(manifest, sheets, connectors)
    brand = (manifest.get("rules") or {}).get("brand_country") or []
    parts = [
        f"CREATE OR REPLACE PROCEDURE {C.DATASET}.{C.PROCEDURE}()",
        "BEGIN",
        f"  -- Generated by quanti-ads-aggregation generate.py {GENERATOR_VERSION}. Do not edit: regenerate.",
        "  DECLARE v_start DATE;\n  DECLARE v_max DATE;\n  DECLARE v_rows INT64;\n"
        "  DECLARE v_val FLOAT64;\n  DECLARE v_ref FLOAT64;",
    ]
    parts += [_ddl(n) for n in C.INCREMENTAL]
    parts.append(f"  CREATE OR REPLACE TABLE {T['llm_agg_rules']} AS\n  {rules_rows(rules, brand)};")
    parts.append(f"  CREATE OR REPLACE TABLE {T['llm_agg_manifest']} AS\n  {_manifest_rows(sources, sheets)};")
    for s in sources:
        sheet = sheets[s["connector"]]
        parts.append(stats_block(sheet, s))
        parts.append(conv_block(sheet, s))
    parts.append(finalize(rules, connectors))
    parts.append("END")
    return "\n".join(parts) + "\n"
# endregion


# region preview
def preview(manifest: dict, sheets: dict, start: str, end: str) -> str:
    """Read-only totals per source over [start, end], computed like the procedure."""
    manifest = canonical(manifest)
    sources = validate(manifest, sheets)
    connectors = sorted({s["connector"] for s in sources})
    rules = purchase_rules(manifest, sheets, connectors)
    where = f"_quanti_date BETWEEN {dlit(start, start)} AND {dlit(end, end)}"
    selects = []
    for i, s in enumerate(sources):
        sheet, ds = sheets[s["connector"]], s["dataset"]
        camp = camp_query(sheet, ds, where) if has_campaign_stats(s, sheet) else \
            "SELECT CAST(NULL AS NUMERIC) AS spend"
        all_days = f"_quanti_date >= DATE '{OPEN_START}'"
        known = f"(\n{_known_ad_camps(sheet, ds, all_days, with_target=False)}\n)"
        stats = stats_query(sheet, ds, where, f"(\n{camp}\n)", known)
        conv = conv_query(sheet, ds, where, known)
        is_p = purchase_expr(rules, s["connector"], "c")
        selects.append(
            f"SELECT {lit(s['connector'])} AS connector, {lit(ds)} AS source_dataset,\n"
            "  st.spend, st.clicks, st.impressions, st.campaign_level_spend,\n"
            "  cp.spend AS campaign_spend_all_days, cv.purchases, cv.purchase_value\n"
            "FROM (SELECT SUM(spend) AS spend, SUM(clicks) AS clicks, SUM(impressions) AS impressions,\n"
            "    SUM(IF(level = 'campaign', spend, 0)) AS campaign_level_spend\n"
            f"  FROM (\n{stats}\n)) st\n"
            f"CROSS JOIN (SELECT SUM(spend) AS spend FROM (\n{camp}\n)) cp\n"
            f"CROSS JOIN (SELECT SUM(IF({is_p}, conversions, 0)) AS purchases,\n"
            f"    SUM(IF({is_p}, conversions_value, 0)) AS purchase_value\n"
            f"  FROM (\n{conv}\n) c) cv"
        )
    return "\nUNION ALL\n".join(selects) + "\n"
# endregion


def _indent(text: str, n: int) -> str:
    pad = " " * n
    return "\n".join(pad + line if line else line for line in text.split("\n"))


def main() -> None:
    here = os.path.dirname(os.path.abspath(__file__))
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    if sys.argv[1:] == ["--rebuild-query"]:
        sys.stdout.write(rebuild_query())
        return
    ap.add_argument("manifest")
    ap.add_argument("--out", required=True)
    ap.add_argument("--sheets", default=os.path.join(here, "..", "connectors"))
    ap.add_argument("--preview", nargs=2, metavar=("START", "END"))
    args = ap.parse_args()
    with open(args.manifest, encoding="utf-8") as f:
        manifest = json.load(f)
    sheets = load_sheets(args.sheets)
    os.makedirs(args.out, exist_ok=True)
    try:
        if args.preview:
            path = os.path.join(args.out, "preview.sql")
            with open(path, "w", encoding="utf-8") as f:
                f.write(preview(manifest, sheets, *args.preview))
            print(path)
            return
        sql = procedure(manifest, sheets)
    except ManifestError as e:
        sys.exit(f"manifest error: {e}")
    for name, content in (("procedure.sql", sql), ("outputs.json", json.dumps(C.outputs(), indent=2) + "\n")):
        with open(os.path.join(args.out, name), "w", encoding="utf-8") as f:
            f.write(content)
        print(os.path.join(args.out, name))


if __name__ == "__main__":
    main()
