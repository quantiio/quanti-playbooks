#!/usr/bin/env python3
"""Write the aggregation procedure of a project from its manifest and the mapping sheets.

Same manifest + same sheets = same SQL, byte for byte. The LLM never writes this SQL.

    python3 generate.py manifest.json --out DIR
        DIR/procedure.sql   CREATE OR REPLACE PROCEDURE, for create_aggregation_view (run_daily)
        DIR/outputs.json    the `outputs` argument of create_aggregation_view
    python3 generate.py --rebuild-query
        prints a read-only SELECT for execute_query: the manifest of the tables in place,
        as one JSON cell, to change it and regenerate
    python3 generate.py --rebuild-query --without-sheets
        the same, for tables built by generator 0.2.0 (no `sheet` column yet)
    python3 generate.py manifest.json --out DIR --preview 2026-11-01 2026-11-30
        DIR/preview.sql     read-only SELECT: totals per connector account over the period,
                            computed exactly like the procedure, for execute_query
    python3 generate.py manifest.json --out DIR --actions 2026-09-01 2026-11-30
        DIR/actions.sql     read-only SELECT: every conversion action per connector account,
                            with its totals and whether the purchase rule counts it

manifest.json:
    {
      "sources": [
        {"connector": "googleads", "dataset": "prod_google_ads",
         "connector_account_id": "google-ads", "added_on": "2026-12-02"}
      ],
      "sheets": {                # optional: provisional sheets, for connectors with no sheet
        "pinterest": { ...same format as connectors/*.yaml, status "provisional"... }
      },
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
      },
      "currency_conversion": {   # optional: amounts also in one currency (exchange-rates)
        "dataset": "exchange_rates", "connector_account_id": "exchange-rates",
        "to": "EUR", "added_on": "2026-12-18"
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

GENERATOR_VERSION = "0.4.0"  # 0.4.0: unions of reports, optional currency conversion
LEVELS = ["account", "campaign", "adgroup", "ad"]
OPEN_START = "1970-01-01"
OPEN_END = "9999-12-31"
FX_SKU = "exchange-rates"              # Quanti connector of the ECB daily rates
FX_TABLE = "exchange_rates_daily"
FX_MAX_GAP_DAYS = 7                    # weekends and TARGET holidays have no rate: last one, 7 days at most
_CURRENCY = re.compile(r"^[A-Z]{3}$")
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
    if not isinstance(name, str) or not _IDENT.match(name):
        raise ManifestError(f"not a valid BigQuery name: {name!r}")
    return name
# endregion


# region loading
def load_sheets(directory: str) -> dict:
    """The sheets shipped with the plugin (draft or certified), checked like any other."""
    try:
        import yaml
    except ImportError:
        sys.exit("PyYAML is required: pip install pyyaml")
    sheets = {}
    for fname in sorted(os.listdir(directory)):
        if fname.endswith(".yaml"):
            with open(os.path.join(directory, fname), encoding="utf-8") as f:
                sheet = check_sheet(yaml.safe_load(f), "file")
            sheets[sheet["sku"]] = sheet
    return sheets


def all_sheets(manifest: dict, shipped: dict) -> dict:
    """Shipped sheets plus the provisional sheets of the manifest (already canonical)."""
    merged = dict(shipped)
    used = {s.get("connector") for s in manifest.get("sources") or []}
    for sku, sheet in sorted((manifest.get("sheets") or {}).items()):
        if sku in shipped:
            raise ManifestError(f"a sheet is shipped for {sku!r}: use it, remove the provisional one")
        if sku not in used:
            raise ManifestError(f"provisional sheet {sku!r} is used by no source: remove it")
        sheet = check_sheet(sheet, "manifest")
        if sheet["sku"] != sku:
            raise ManifestError(f"provisional sheet {sku!r} says sku {sheet['sku']!r}")
        merged[sku] = sheet
    return merged


def validate(manifest: dict, sheets: dict) -> list:
    sources = manifest.get("sources") or []
    if not sources:
        raise ManifestError("the manifest has no source")
    seen = set()
    for s in sources:
        if s.get("connector") not in sheets:
            raise ManifestError(f"no mapping sheet for connector {s.get('connector')!r}: "
                                "write a provisional sheet (parcours/provisional-sheet.md)")
        ident(s.get("dataset"))
        if s["dataset"] in seen:
            raise ManifestError(f"dataset {s['dataset']} listed twice")
        seen.add(s["dataset"])
        _check_tables(s, sheets[s["connector"]])
    _check_conversion(manifest.get("currency_conversion"), seen)
    rules = manifest.get("rules") or {}
    _check_no_overlap(rules.get("brand_country") or [])
    _check_purchase_rules(rules.get("purchase") or [], sheets)
    return sorted(sources, key=lambda s: (s["connector"], s["dataset"]))


def _check_conversion(conv, datasets: set) -> None:
    """Optional: amounts also converted to one currency with the exchange-rates connector.
    Proposed to the user, never required: without it, totals are per currency."""
    if conv is None:
        return
    if not isinstance(conv, dict):
        raise ManifestError("currency_conversion must be {dataset, to}")
    ident(conv.get("dataset"))
    if conv["dataset"] in datasets:
        raise ManifestError(f"currency_conversion.dataset {conv['dataset']} is an ad source, not the exchange-rates one")
    if not isinstance(conv.get("to"), str) or not _CURRENCY.match(conv["to"]):
        raise ManifestError("currency_conversion.to must be an ISO 4217 code (EUR, USD...): "
                            "the base currency of the exchange-rates connector")


def _check_purchase_rules(rules: list, sheets: dict) -> None:
    """A rule that can match nothing would silently give zero purchases."""
    for r in rules:
        cv = sheets.get(r.get("connector"), {}).get("conversions", {})
        if cv.get("shape") == "none":
            raise ManifestError(f"{r.get('connector')}: the sheet reads no conversion, a purchase rule cannot apply")
        if r.get("match_kind") == "category" and not _category_column(cv):
            raise ManifestError(f"{r.get('connector')}: no conversion category on this platform, "
                                "use match_kind conversion_id")
        if r.get("match_kind") == "conversion_id" and cv.get("shape") == "columns":
            ids = [a["id"] for a in cv["actions"]]
            if r.get("match_value") not in ids:
                raise ManifestError(f"{r['connector']}: {r.get('match_value')!r} is not an action of the sheet "
                                    f"({', '.join(ids)})")
# endregion


# region sheet checks
_SKU = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
_STATUSES = ("draft", "certified", "provisional")
_SHAPES = ("rows", "child_rows", "columns", "none")


def finest(sheet: dict) -> str:
    """Finest level the platform reports: the `level` of its rows in the tables."""
    h = sheet["hierarchy"]
    return "ad" if "ad" in h else "adgroup" if "adgroup" in h else "campaign"


class _Checker:
    """Field checks of one sheet, each error naming the field at fault."""

    def __init__(self, sku):
        self.at = f"sheet {sku!r}: "

    def need(self, cond, msg: str) -> None:
        if not cond:
            raise ManifestError(self.at + msg)

    def name(self, value, path: str) -> None:
        try:
            ident(value)
        except ManifestError as e:
            raise ManifestError(f"{self.at}{path}: {e}") from None

    def col(self, obj, key: str, path: str) -> None:
        self.need(isinstance(obj, dict) and isinstance(obj.get(key), str), f"{path}.{key} is required")
        self.name(obj[key], f"{path}.{key}")

    def cols(self, obj, key: str, path: str) -> None:
        self.need(isinstance(obj, dict) and isinstance(obj.get(key), list) and obj[key],
                  f"{path}.{key} must be a non-empty list")
        for value in obj[key]:
            self.name(value, f"{path}.{key}")

    def divisor(self, obj: dict, path: str) -> None:
        div = obj.get("divide_by")
        self.need(div is None or (type(div) is int and div > 0), f"{path}.divide_by must be a positive integer")


def check_sheet(sheet, origin: str) -> dict:
    """Refuse a sheet the generator cannot turn into sound SQL, naming the field at fault.

    Every name of a sheet ends up in the SQL: each one goes through ident(). A provisional
    sheet is written in the conversation, so this is the only guard between it and the SQL.
    Returns a copy with the optional parts filled in.
    """
    if not isinstance(sheet, dict):
        raise ManifestError("a sheet must be an object")
    sheet = json.loads(json.dumps(sheet))
    c = _Checker(sheet.get("sku"))
    c.need(isinstance(sheet.get("sku"), str) and _SKU.match(sheet["sku"]),
           "sku must be lowercase letters, digits, - or _")
    c.need(sheet.get("status") in _STATUSES, f"status must be one of {', '.join(_STATUSES)}")
    c.need((sheet["status"] == "provisional") == (origin == "manifest"),
           "status provisional is for a sheet written in the manifest, and only for it")
    c.need(type(sheet.get("sheet_version")) is int, "sheet_version must be an integer")
    for k in ("date_column", "partition_column", "dedup_order"):
        c.col(sheet.get("source"), k, "source")
    _check_hierarchy(c, sheet)
    _check_stats(c, sheet)
    _check_lookups(c, sheet)
    _check_conversions(c, sheet)
    _check_unions(c, sheet)
    w = sheet.get("recompute_window_days") or {}
    for k in ("stats", "conversions"):
        c.need(type(w.get(k)) is int and 1 <= w[k] <= 400, f"recompute_window_days.{k} must be 1 to 400")
    return sheet


def _check_hierarchy(c: _Checker, sheet: dict) -> None:
    h = sheet.get("hierarchy")
    c.need(isinstance(h, dict) and "account" in h and "campaign" in h,
           "hierarchy.account and hierarchy.campaign are required")
    for lv, spec in h.items():
        c.need(lv in LEVELS, f"hierarchy.{lv}: levels are {', '.join(LEVELS)}")
        c.col(spec, "id", f"hierarchy.{lv}")
        if "name" in spec:
            c.col(spec, "name", f"hierarchy.{lv}")


def _check_stats(c: _Checker, sheet: dict) -> None:
    st = sheet.get("stats") or {}
    c.col(st, "table", "stats")
    c.cols(st, "grain", "stats")
    m = st.get("metrics") or {}
    for k in ("spend", "clicks", "impressions"):
        c.col(m.get(k), "column", f"stats.metrics.{k}")
        c.divisor(m[k], f"stats.metrics.{k}")

    cur = sheet.get("currency") or {}
    c.col(cur, "column", "currency")
    if "table" in cur:
        c.col(cur, "table", "currency")
        c.col(cur, "latest_by", "currency")
        j = cur.get("join")
        c.need(isinstance(j, dict) and len(j) == 1,
               "currency.join must be {<column of the currency table>: <account id column>}")
        (key, target), = j.items()
        c.name(key, "currency.join")
        c.need(target == sheet["hierarchy"]["account"]["id"], "currency.join must point at hierarchy.account.id")

    if sheet.get("campaign_stats") is not None:
        c.col(sheet["campaign_stats"], "table", "campaign_stats")
        c.cols(sheet["campaign_stats"], "grain", "campaign_stats")
    res = sheet.setdefault("campaign_residual", {"enabled": False})
    c.need(isinstance(res, dict) and isinstance(res.get("enabled"), bool),
           "campaign_residual.enabled must be true or false")
    if res["enabled"]:
        c.need(sheet.get("campaign_stats") is not None and finest(sheet) != "campaign",
               "campaign_residual needs campaign_stats and a level below campaign")


def _check_lookups(c: _Checker, sheet: dict) -> None:
    lookups = sheet.setdefault("lookups", {})
    c.need(isinstance(lookups, dict), "lookups must be {<table>: [lookup, ...]}")
    for table, lks in lookups.items():
        c.name(table, "lookups")
        c.need(isinstance(lks, list) and lks, f"lookups.{table} must be a non-empty list")
        aliases = set()
        for i, lk in enumerate(lks):
            p = f"lookups.{table}[{i}]"
            for k in ("table", "on", "key", "latest_by"):
                c.col(lk, k, p)
            c.need(isinstance(lk.get("columns"), dict) and lk["columns"], f"{p}.columns must be {{alias: column}}")
            c.need(lk["key"] not in lk["columns"], f"{p}.key cannot be one of its own columns")
            for alias, src in lk["columns"].items():
                c.name(alias, f"{p}.columns")
                c.name(src, f"{p}.columns.{alias}")
                c.need(not alias.startswith("_quanti"), f"{p}.columns: alias {alias} is reserved")
                c.need(alias not in aliases, f"{p}.columns: alias {alias} given twice")
                aliases.add(alias)
            c.need(isinstance(lk.setdefault("partitioned", False), bool), f"{p}.partitioned must be true or false")


def _check_conversions(c: _Checker, sheet: dict) -> None:
    cv = sheet.get("conversions")
    c.need(isinstance(cv, dict) and cv.get("shape") in _SHAPES,
           f"conversions.shape must be one of {', '.join(_SHAPES)}")
    pd = cv.setdefault("purchase_default", [])
    if cv.get("residual"):
        c.col(cv["residual"], "table", "conversions.residual")
        c.cols(cv["residual"], "grain", "conversions.residual")
        c.need(cv["shape"] in ("rows", "columns") and finest(sheet) != "campaign",
               "conversions.residual needs the rows or columns shape and a level below campaign")
    if cv["shape"] == "rows":
        c.col(cv, "table", "conversions")
        c.cols(cv, "grain", "conversions")
        for k in ("conversion_id", "conversion_name", "conversions", "conversions_value"):
            c.col(cv, k, "conversions")
        if isinstance(pd, dict):
            c.col(pd, "category_column", "conversions.purchase_default")
            c.need(isinstance(pd.get("category_values"), list),
                   "conversions.purchase_default.category_values must be a list")
            return
    elif cv["shape"] == "child_rows":
        c.col(cv.get("parent"), "table", "conversions.parent")
        c.cols(cv["parent"], "grain", "conversions.parent")
        for part in ("counts", "values"):
            for k in ("table", "action_column", "value_column"):
                c.col(cv.get(part), k, f"conversions.{part}")
    elif cv["shape"] == "columns":
        _check_actions(c, cv)
    c.need(isinstance(pd, list) and all(isinstance(v, str) and v for v in pd),
           "conversions.purchase_default must be a list of action ids")
    c.need(cv["shape"] != "none" or not pd, "conversions.purchase_default must be empty when no conversion is read")


def _check_actions(c: _Checker, cv: dict) -> None:
    if "table" in cv:
        c.col(cv, "table", "conversions")
        c.cols(cv, "grain", "conversions")
    acts = cv.get("actions")
    c.need(isinstance(acts, list) and acts, "conversions.actions must be a non-empty list")
    ids = set()
    for i, a in enumerate(acts):
        p = f"conversions.actions[{i}]"
        c.need(isinstance(a, dict) and isinstance(a.get("id"), str) and a["id"], f"{p}.id is required")
        c.need(a["id"] not in ids, f"{p}.id {a['id']} given twice")
        ids.add(a["id"])
        c.col(a, "count", p)
        if a.get("value") is not None:
            c.col(a["value"], "column", f"{p}.value")
            c.divisor(a["value"], f"{p}.value")
    pd = cv["purchase_default"]
    c.need(isinstance(pd, list) and set(pd) <= ids, "conversions.purchase_default must list action ids of the sheet")


UNION_PART = "source_table"  # column every part of a union carries: the name of its report


def _check_unions(c: _Checker, sheet: dict) -> None:
    """A union is a report table made of several reports of the same dataset (Amazon Ads:
    one campaign report per ad product). Each part renames its columns to common names;
    the sheet then uses the union's name like any table."""
    unions = sheet.setdefault("unions", {})
    c.need(isinstance(unions, dict), "unions must be {<name>: [part, ...]}")
    if not unions:
        return
    src = sheet["source"]
    reserved = {UNION_PART, src["partition_column"], src["dedup_order"]}
    parts_tables = {p.get("table") for parts in unions.values() if isinstance(parts, list)
                    for p in parts if isinstance(p, dict)}
    for name, parts in unions.items():
        c.name(name, "unions")
        c.need(name not in reserved and name not in parts_tables,
               f"unions.{name}: the name of a union cannot be a column or one of its reports")
        c.need(isinstance(parts, list) and len(parts) >= 2, f"unions.{name} needs two reports or more")
        common = None
        for i, p in enumerate(parts):
            at = f"unions.{name}[{i}]"
            c.col(p, "table", at)
            cols = p.get("columns")
            c.need(isinstance(cols, dict) and cols, f"{at}.columns must be {{common name: column of the report}}")
            for k, v in cols.items():
                c.name(k, f"{at}.columns")
                c.name(v, f"{at}.columns.{k}")
                c.need(k not in reserved, f"{at}.columns: {k} is added by the generator, do not map it")
            c.need(common is None or set(cols) == common,
                   f"{at}.columns must map the same common names as the first report")
            common = set(cols)
        _check_union_names(c, sheet, name, common | reserved)
    used = [sheet["currency"].get("table")] + [lk["table"] for lks in sheet["lookups"].values() for lk in lks]
    cv = sheet["conversions"]
    if cv["shape"] == "child_rows":
        used += [cv["counts"]["table"], cv["values"]["table"]]
    for t in used:
        c.need(t not in unions, f"{t} is a union: a union is a report, not a currency, lookup or child table")


def _check_union_names(c: _Checker, sheet: dict, name: str, known: set) -> None:
    """Every column the sheet reads from a union must be one of its common names."""
    aliases = {a for lk in sheet["lookups"].get(name, []) for a in lk["columns"]}
    known = known | aliases
    h, d = sheet["hierarchy"], sheet["source"]["date_column"]
    reads = {}
    if sheet["stats"]["table"] == name:
        reads["stats"] = [d] + _read_cols(h, names=True) + sheet["stats"]["grain"] + [
            sheet["stats"]["metrics"][k]["column"] for k in ("spend", "clicks", "impressions")]
        if "table" not in sheet["currency"]:
            reads["stats"].append(sheet["currency"]["column"])
    cv = sheet["conversions"]
    if cv["shape"] == "columns" and cv.get("table", sheet["stats"]["table"]) == name:
        reads["conversions"] = [d] + _read_cols(h) + cv.get("grain", sheet["stats"]["grain"]) + [
            col for a in cv["actions"] for col in [a["count"]] + ([a["value"]["column"]] if a.get("value") else [])]
    for part, cols in reads.items():
        missing = sorted(set(cols) - known)
        c.need(not missing, f"{part} reads {', '.join(missing)}, not a common name of union {name}")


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
    out = {"sources": sources, "sheets": _canonical_sheets(manifest.get("sheets")),
           "rules": {"purchase": purchase, "brand_country": brand}}
    conv = manifest.get("currency_conversion")
    if isinstance(conv, dict):  # read back from the warehouse, an absent conversion is NULL
        out["currency_conversion"] = {k: v for k, v in dict(conv, added_on=conv.get("added_on") or OPEN_START).items()
                                      if v is not None}
    elif conv is not None:
        out["currency_conversion"] = conv  # refused by validate
    return out


def _canonical_sheets(raw) -> dict:
    """{sku: sheet}. Read back from the warehouse, sheets come as [{connector, sheet: JSON text}]."""
    if not raw:
        return {}
    if isinstance(raw, list):
        raw = {r["connector"]: r["sheet"] for r in raw}
    out = {}
    for sku, sheet in raw.items():
        if isinstance(sheet, str):
            try:
                sheet = json.loads(sheet)
            except ValueError:
                raise ManifestError(f"provisional sheet {sku!r} is not valid JSON") from None
        out[sku] = sheet
    return out


def sheet_json(sheet: dict) -> str:
    """How a provisional sheet is stored in llm_agg_manifest: one text per meaning."""
    return json.dumps(sheet, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def rebuild_query(with_sheets: bool = True) -> str:
    """Read-only SELECT for execute_query: the manifest of the tables in place, as one JSON
    cell. Default purchase rules (origin 'sheet') are left out: the sheets give them back.
    Tables built by 0.2.0 have no `sheet` column: read them with with_sheets=False."""
    r, m = T["llm_agg_rules"], T["llm_agg_manifest"]
    fx = lit(FX_SKU)
    sheets = (f"""  ARRAY(
    SELECT AS STRUCT connector, ANY_VALUE(sheet) AS sheet
    FROM {m} WHERE sheet IS NOT NULL AND connector != {fx} GROUP BY connector ORDER BY connector
  ) AS sheets,
  (SELECT AS STRUCT source_dataset AS dataset, connector_account_id, CAST(added_on AS STRING) AS added_on,
     JSON_VALUE(sheet, '$.to') AS `to`
   FROM {m} WHERE connector = {fx} LIMIT 1) AS currency_conversion,
""" if with_sheets else "")
    return f"""SELECT TO_JSON_STRING(STRUCT(
  ARRAY(
    SELECT AS STRUCT connector, source_dataset AS dataset, connector_account_id,
      CAST(added_on AS STRING) AS added_on, tables
    FROM {m} WHERE connector != {fx} ORDER BY connector, source_dataset
  ) AS sources,
{sheets}  STRUCT(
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
    if cv["shape"] == "child_rows":
        tables += [cv[k]["table"] for k in ("parent", "counts", "values")]
    elif cv["shape"] in ("rows", "columns"):
        tables += [cv.get("table", sheet["stats"]["table"])]
    tables += [cv["residual"]["table"]] if cv.get("residual") else []
    tables += [sheet["currency"]["table"]] if "table" in sheet["currency"] else []
    tables += [sheet["campaign_stats"]["table"]] if sheet["campaign_residual"]["enabled"] else []
    tables += [lk["table"] for lks in sheet["lookups"].values() for lk in lks]
    # A union is not in the warehouse: its reports are, and at least one of them is enough.
    unions = sheet.get("unions") or {}
    return [t for t in dict.fromkeys(tables) if t not in unions]


def for_source(sheet: dict, src: dict) -> dict:
    """The sheet as it applies to one source: each union keeps the reports the dataset has.

    An account rarely runs every ad product (Amazon: Sponsored Products only is common):
    its missing reports are left out instead of blocking it. Without `tables` (not
    discovered), every report of the union is read.
    """
    unions = sheet.get("unions") or {}
    if not unions or src.get("tables") is None:
        return sheet
    kept = {name: [p for p in parts if p["table"] in src["tables"]] for name, parts in unions.items()}
    return dict(sheet, unions=kept)


def has_campaign_stats(src: dict, sheet: dict) -> bool:
    """Optional when there is no residual: it only feeds the checks. Pointless when the
    platform reports at campaign level: the checks would compare a table with itself."""
    if sheet.get("campaign_stats") is None or finest(sheet) == "campaign":
        return False
    tables = src.get("tables")
    return tables is None or sheet["campaign_stats"]["table"] in tables


def _check_tables(src: dict, sheet: dict) -> None:
    """`tables` (found at discovery) lets a missing report fail here, not every night."""
    if src.get("tables") is None:
        return
    missing = [t for t in required_tables(sheet) if t not in src["tables"]]
    for name, parts in (sheet.get("unions") or {}).items():
        if not any(p["table"] in src["tables"] for p in parts):
            missing.append(" or ".join(p["table"] for p in parts))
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


def _table(sheet: dict, ds: str, table: str, where: str) -> str:
    """A report: the table itself, or, for a union, its reports one under the other.

    Each part reads its own partitions (`where` inside), renames its columns to the common
    names (sorted: a sheet read back from the warehouse has sorted keys) and says which
    report it comes from in UNION_PART, which the grain can use.
    """
    parts = (sheet.get("unions") or {}).get(table)
    if not parts:
        return _src(ds, table)
    src = sheet["source"]
    auto = list(dict.fromkeys([src["partition_column"], src["dedup_order"]]))
    common = sorted(parts[0]["columns"])
    selects = []
    for p in parts:
        cols = [f"{lit(p['table'])} AS {UNION_PART}"] + auto + [f"{p['columns'][k]} AS {k}" for k in common]
        selects.append(f"  SELECT {', '.join(cols)}\n  FROM {_src(ds, p['table'])} WHERE {where}")
    return "(\n" + "\n  UNION ALL\n".join(selects) + "\n)"


def _from(sheet: dict, ds: str, table: str, where: str) -> str:
    """A source table, with the columns its lookups bring from dimension tables.

    Some platforms put only the finest ID on a report row (TikTok, LinkedIn): the parent
    IDs and the names live in history tables. A lookup joins the latest row of one of them;
    a later lookup can key on a column an earlier one brought. Without lookups: the table.
    """
    lks = sheet["lookups"].get(table)
    if not lks:
        return _table(sheet, ds, table, where)
    sel, joins, brought = ["b.*"], [], {}
    for i, lk in enumerate(lks):
        a = f"l{i}"
        key = brought.get(lk["key"], f"b.{lk['key']}")
        # Sorted: a sheet read back from the warehouse has its keys sorted (sheet_json),
        # and must give the same SQL as the one written in the conversation.
        aliases = sorted(lk["columns"])
        cols = ", ".join(f"{lk['columns'][alias]} AS {alias}" for alias in aliases)
        part = f"{sheet['source']['partition_column']} >= DATE '{OPEN_START}'" if lk["partitioned"] else "TRUE"
        joins.append(
            f"  LEFT JOIN (\n    SELECT CAST({lk['on']} AS STRING) AS _key, {cols}\n"
            f"    FROM {_src(ds, lk['table'])} WHERE {part}\n"
            f"    QUALIFY ROW_NUMBER() OVER (PARTITION BY {lk['on']} ORDER BY {lk['latest_by']} DESC) = 1\n"
            f"  ) {a} ON {a}._key = CAST({key} AS STRING)")
        for alias in aliases:
            sel.append(f"{a}.{alias}")
            brought[alias] = f"{a}.{alias}"
    return (f"(\n  SELECT {', '.join(sel)}\n  FROM {_table(sheet, ds, table, where)} b\n" + "\n".join(joins)
            + f"\n  WHERE {where}\n)")


def _id(h: dict, k: str, prefix: str = "") -> str:
    return f"CAST({prefix}{h[k]['id']} AS STRING)" if k in h else "CAST(NULL AS STRING)"


def _name(h: dict, k: str) -> str:
    return f"ANY_VALUE({h[k]['name']})" if k in h and h[k].get("name") else "CAST(NULL AS STRING)"


def _read_cols(h: dict, levels=LEVELS, names: bool = False) -> list:
    """Source columns of the levels the platform has."""
    cols = [h[k]["id"] for k in levels if k in h]
    return cols + ([h[k]["name"] for k in levels if k in h and h[k].get("name")] if names else [])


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
    cols = [d]
    for k in ("account", "campaign"):
        cols += [h[k]["id"]] + ([h[k]["name"]] if h[k].get("name") else [])
    cols += [m[k]["column"] for k in ("spend", "clicks", "impressions")]
    return (
        f"WITH raw AS (\n"
        f"  SELECT {', '.join(dict.fromkeys(cols))} FROM {_from(sheet, ds, cs['table'], where)}\n"
        f"  WHERE {where}\n  {_dedup(sheet, cs['grain'])}\n)\n"
        f"SELECT {d} AS date, CAST({h['account']['id']} AS STRING) AS account_id,\n"
        f"  {_name(h, 'account')} AS account_name,\n"
        f"  CAST({h['campaign']['id']} AS STRING) AS campaign_id,\n"
        f"  {_name(h, 'campaign')} AS campaign_name,\n"
        f"  {_sum(m['spend'], 'spend')} AS spend, {_sum(m['clicks'], 'n')} AS clicks,\n"
        f"  {_sum(m['impressions'], 'n')} AS impressions\n"
        f"FROM raw GROUP BY 1, 2, 4"
    )


def _currency_cte(sheet: dict, ds: str) -> tuple:
    """(CTE text, column expression for the ad rows, join clause for the final select)."""
    cur = sheet["currency"]
    if "table" not in cur:
        return "", f"ANY_VALUE({cur['column']})", ""
    (key, _), = cur["join"].items()  # {column of the currency table: account id}, checked
    cte = (f"cur AS (\n  SELECT CAST({key} AS STRING) AS account_id, {cur['column']} AS currency\n"
           f"  FROM {_src(ds, cur['table'])}\n  WHERE TRUE\n"
           f"  QUALIFY ROW_NUMBER() OVER (PARTITION BY {key} ORDER BY {cur['latest_by']} DESC) = 1\n),\n")
    return cte, "CAST(NULL AS STRING)", "LEFT JOIN cur ON cur.account_id = s.account_id"


def stats_query(sheet: dict, ds: str, where: str, camp_ref: str, known_ref: str = "_ad_camps") -> str:
    h, st, m = sheet["hierarchy"], sheet["stats"], sheet["stats"]["metrics"]
    d = sheet["source"]["date_column"]
    cur_cte, cur_col, cur_join = _currency_cte(sheet, ds)
    cols = [d] + _read_cols(h) + [h[k]["name"] for k in LEVELS if k in h and h[k].get("name")]
    cols += [m[k]["column"] for k in ("spend", "clicks", "impressions")]
    if "column" in sheet["currency"] and "table" not in sheet["currency"]:
        cols.append(sheet["currency"]["column"])
    ids = ",\n    ".join(f"{_id(h, k)} AS {k}_id" for k in LEVELS)
    names = ",\n    ".join(f"{_name(h, k)} AS {k}_name" for k in LEVELS)
    sql = (
        f"WITH {cur_cte}raw AS (\n"
        f"  SELECT {', '.join(dict.fromkeys(cols))} FROM {_from(sheet, ds, st['table'], where)}\n"
        f"  WHERE {where}\n  {_dedup(sheet, st['grain'])}\n),\n"
        f"ads AS (\n  SELECT {d} AS date,\n    {ids},\n    {lit(finest(sheet))} AS level,\n    {names},\n"
        f"    {cur_col} AS currency,\n"
        f"    {_sum(m['spend'], 'spend')} AS spend, {_sum(m['clicks'], 'n')} AS clicks,\n"
        f"    {_sum(m['impressions'], 'n')} AS impressions\n"
        f"  FROM raw GROUP BY 1, 2, 3, 4, 5\n)"
    )
    final = "SELECT * FROM ads"
    if sheet["campaign_residual"]["enabled"]:
        sql += ",\n" + _residual_ctes(camp_ref, known_ref)
        final = "SELECT * FROM ads UNION ALL SELECT * FROM residual"
    currency = "s.currency"
    if cur_join:
        currency = "COALESCE(cur.currency, s.currency) AS currency"
    elif sheet["campaign_residual"]["enabled"]:
        # Campaign rows have no currency column of their own: the account's ad rows give it.
        currency = "COALESCE(s.currency, MAX(s.currency) OVER (PARTITION BY s.account_id)) AS currency"
    cols_out = ", ".join(f"s.{c}" if c != "currency" else currency for c in STAGE_STATS)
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
           f"FROM {_from(sheet, ds, d['table'], where)} WHERE {where}")
    if not with_target:  # preview: no target yet, read like a first full run
        return src
    return (f"{src}\nUNION DISTINCT\n"
            f"SELECT DISTINCT account_id, campaign_id FROM {T['llm_agg_ads_stats']}\n"
            f"WHERE date >= DATE '{OPEN_START}' AND source_dataset = {lit(ds)} AND level = {lit(finest(sheet))}")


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
    if cv["shape"] == "columns":
        return _conv_columns(sheet, ds, where, known_ref)
    return _conv_none()


def _conv_none() -> str:
    """A platform whose conversions are not read: the same columns, no row."""
    types = {"date": "DATE", "conversions": "FLOAT64", "conversions_value": "FLOAT64"}
    cols = ", ".join(f"CAST(NULL AS {types.get(c, 'STRING')}) AS {c}" for c in STAGE_CONV)
    return f"SELECT {cols}\nFROM UNNEST([1]) WHERE FALSE"


def _actions(cv: dict) -> tuple:
    """(source columns, UNNEST of one struct per declared action) for the columns shape."""
    cols, structs = [], []
    for a in cv["actions"]:
        cols.append(a["count"])
        value = "CAST(NULL AS FLOAT64)"
        if a.get("value"):
            cols.append(a["value"]["column"])
            value = f"CAST({a['value']['column']} AS FLOAT64)"
            if a["value"].get("divide_by"):
                value += f" / {int(a['value']['divide_by'])}"
        structs.append(f"STRUCT({lit(a['id'])} AS id, {lit(a.get('name') or a['id'])} AS name,"
                       f" CAST({a['count']} AS FLOAT64) AS n, {value} AS v)")
    return cols, "UNNEST([\n    " + ",\n    ".join(structs) + "\n  ]) a"


_ACTION_MEASURES = ("a.id AS conversion_id, ANY_VALUE(a.name) AS conversion_name,"
                    " CAST(NULL AS STRING) AS conversion_category,\n"
                    "    SUM(IFNULL(a.n, 0)) AS conversions, SUM(a.v) AS conversions_value")


def _conv_columns(sheet: dict, ds: str, where: str, known_ref: str = "") -> str:
    """Conversions as columns of a report row (TikTok, Criteo, Pinterest, LinkedIn...): each
    declared column becomes a conversion action, so the purchase rule picks columns."""
    h, cv, d = sheet["hierarchy"], sheet["conversions"], sheet["source"]["date_column"]
    table = cv.get("table", sheet["stats"]["table"])
    grain = cv.get("grain", sheet["stats"]["grain"])
    acols, unnest = _actions(cv)
    cols = [d] + _read_cols(h) + acols
    ids = ", ".join(f"{_id(h, k)} AS {k}_id" for k in LEVELS)
    sql = (
        f"WITH raw AS (\n  SELECT {', '.join(dict.fromkeys(cols))} FROM {_from(sheet, ds, table, where)}\n"
        f"  WHERE {where}\n  {_dedup(sheet, grain)}\n),\n"
        f"ad AS (\n  SELECT {d} AS date, {ids}, {lit(finest(sheet))} AS level,\n    {_ACTION_MEASURES}\n"
        f"  FROM raw, {unnest}\n  GROUP BY 1, 2, 3, 4, 5, 6, 7\n"
        "  HAVING SUM(IFNULL(a.n, 0)) != 0 OR SUM(IFNULL(a.v, 0)) != 0\n)"
    )
    if not cv.get("residual"):
        return sql + "\nSELECT * FROM ad"
    r = cv["residual"]
    acc, cmp = h["account"]["id"], h["campaign"]["id"]
    camp = (
        f"craw AS (\n  SELECT {', '.join(dict.fromkeys([d, acc, cmp] + acols))}"
        f" FROM {_from(sheet, ds, r['table'], where)}\n"
        f"  WHERE {where}\n  {_dedup(sheet, r['grain'])}\n),\n"
        f"camp AS (\n  SELECT {d} AS date, CAST({acc} AS STRING) AS account_id, CAST({cmp} AS STRING) AS campaign_id,\n"
        f"    {_ACTION_MEASURES}\n  FROM craw, {unnest}\n  GROUP BY 1, 2, 3, 4\n),\n"
    )
    return (sql + ",\n" + _conv_residual(sheet, ds, where, known_ref, camp)
            + "\nSELECT * FROM ad UNION ALL SELECT * FROM residual")


def _ids_select(h: dict, prefix: str = "") -> str:
    return ", ".join(f"{_id(h, k, prefix)} AS {k}_id" for k in LEVELS)


def _conv_child_rows(sheet: dict, ds: str, where: str) -> str:
    h, cv, d = sheet["hierarchy"], sheet["conversions"], sheet["source"]["date_column"]
    p, n, v = cv["parent"], cv["counts"], cv["values"]
    parent_cols = ["_quanti_id", "_quanti_date", d] + _read_cols(h)
    if d in ("_quanti_id", "_quanti_date"):
        parent_cols = ["_quanti_id", "_quanti_date"] + _read_cols(h)

    def child(alias: str, spec: dict) -> str:
        return (f"{alias} AS (\n  SELECT _quanti_id, _quanti_date, {spec['action_column']} AS action,"
                f" {spec['value_column']} AS value\n  FROM {_src(ds, spec['table'])}\n  WHERE {where}\n"
                f"  QUALIFY ROW_NUMBER() OVER (PARTITION BY _quanti_id, _quanti_date, {spec['action_column']}"
                f" ORDER BY {sheet['source']['dedup_order']} DESC) = 1\n)")

    return (
        f"WITH parent AS (\n  SELECT {', '.join(dict.fromkeys(parent_cols))} FROM {_from(sheet, ds, p['table'], where)}\n"
        f"  WHERE {where}\n  {_dedup(sheet, p['grain'])}\n),\n"
        f"{child('cnt', n)},\n{child('val', v)},\n"
        "pairs AS (\n"
        "  SELECT COALESCE(n._quanti_id, v._quanti_id) AS qid, COALESCE(n._quanti_date, v._quanti_date) AS qdate,\n"
        "    COALESCE(n.action, v.action) AS action, n.value AS cnt, v.value AS val\n"
        "  FROM cnt n FULL JOIN val v\n"
        "    ON n._quanti_id = v._quanti_id AND n._quanti_date = v._quanti_date AND n.action = v.action\n)\n"
        f"SELECT p.{d} AS date, {_ids_select(h, 'p.')}, {lit(finest(sheet))} AS level,\n"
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
    cols = [d] + _read_cols(h, levels) + [cv["conversion_id"], cv["conversion_name"],
                                          cv["conversions"], cv["conversions_value"]]
    cols += [cat] if cat else []
    return (f"SELECT {', '.join(dict.fromkeys(cols))} FROM {_from(sheet, ds, table, where)}\n"
            f"  WHERE {where}\n  {_dedup(sheet, grain)}")


def _category_column(cv: dict):
    pd = cv.get("purchase_default")
    return pd.get("category_column") if isinstance(pd, dict) else None


def _conv_measures(cv: dict) -> str:
    cat = _category_column(cv)
    cat_sel = f"ANY_VALUE({cat})" if cat else "CAST(NULL AS STRING)"
    return (f"ANY_VALUE({cv['conversion_name']}) AS conversion_name, {cat_sel} AS conversion_category,\n"
            f"    SUM({cv['conversions']}) AS conversions, SUM({cv['conversions_value']}) AS conversions_value")


def _conv_rows(sheet: dict, ds: str, where: str, known_ref: str) -> str:
    h, cv, d = sheet["hierarchy"], sheet["conversions"], sheet["source"]["date_column"]
    sql = (
        f"WITH raw AS (\n  {_conv_raw(sheet, ds, where, cv['table'], cv['grain'], LEVELS)}\n),\n"
        f"ad AS (\n  SELECT {d} AS date, {_ids_select(h)}, {lit(finest(sheet))} AS level,\n"
        f"    CAST({cv['conversion_id']} AS STRING) AS conversion_id,\n    {_conv_measures(cv)}\n"
        f"  FROM raw GROUP BY 1, 2, 3, 4, 5, 6, 7\n)"
    )
    if not cv.get("residual"):
        return sql + "\nSELECT * FROM ad"
    return sql + ",\n" + _conv_residual(sheet, ds, where, known_ref) + "\nSELECT * FROM ad UNION ALL SELECT * FROM residual"


def _conv_residual(sheet: dict, ds: str, where: str, known_ref: str, camp: str = "") -> str:
    """Conversions of the campaign part no ad row carries. `camp` gives the campaign totals
    per day and action (craw + camp CTEs); by default, read from rows like Google's."""
    h, cv, d = sheet["hierarchy"], sheet["conversions"], sheet["source"]["date_column"]
    r, st = cv["residual"], sheet["stats"]
    acc, cmp = h["account"]["id"], h["campaign"]["id"]
    camp = camp or (
        f"craw AS (\n  {_conv_raw(sheet, ds, where, r['table'], r['grain'], ['account', 'campaign'])}\n),\n"
        f"camp AS (\n  SELECT {d} AS date, CAST({acc} AS STRING) AS account_id,"
        f" CAST({cmp} AS STRING) AS campaign_id,\n"
        f"    CAST({cv['conversion_id']} AS STRING) AS conversion_id,\n    {_conv_measures(cv)}\n"
        f"  FROM craw GROUP BY 1, 2, 3, 4\n),\n")
    return (
        camp +
        f"ad_days AS (\n  SELECT DISTINCT {d} AS date, CAST({acc} AS STRING) AS account_id,"
        f" CAST({cmp} AS STRING) AS campaign_id\n"
        f"  FROM {_from(sheet, ds, st['table'], where)}\n  WHERE {where}\n),\n"
        + (f"camps_with_ads AS (SELECT account_id, campaign_id FROM {known_ref}),\n" if known_ref else
           "camps_with_ads AS (\n  SELECT account_id, campaign_id FROM ad_days\n  UNION DISTINCT\n"
           f"  SELECT account_id, campaign_id FROM {T['llm_agg_ads_stats']}\n"
           f"  WHERE date >= DATE '{OPEN_START}' AND source_dataset = {lit(ds)} AND level = {lit(finest(sheet))}\n),\n") +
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
    checks = stats_checks(sku, ds, finest(sheet)) if with_camp else freshness_check(sku, ds)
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


def stats_checks(sku: str, ds: str, level: str = "ad") -> str:
    rows = f"(SELECT DISTINCT date, account_id, campaign_id FROM _stats WHERE level = {lit(level)}) a\n"
    missing = ("(SELECT COUNT(*) FROM _camp c\n"
               "  JOIN _ad_camps w\n"
               "    ON w.account_id = c.account_id AND w.campaign_id = c.campaign_id\n"
               f"  LEFT JOIN {rows}"
               "    ON a.date = c.date AND a.account_id = c.account_id AND a.campaign_id = c.campaign_id\n"
               "  WHERE a.date IS NULL AND c.spend != 0)")
    # Both sides on the same campaign-days: those the campaign report covers and the
    # procedure fills. A day of ad rows with no campaign row is a hole in the campaign
    # sync, not a wrong total: counting it on one side only flagged every such day.
    covered = ("FROM _camp c\n"
               "  LEFT JOIN _ad_camps w\n"
               "    ON w.account_id = c.account_id AND w.campaign_id = c.campaign_id\n"
               f"  LEFT JOIN {rows}"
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


def _manifest_rows(sources: list, sheets: dict, provisional: dict, conv) -> str:
    """One row per source. A provisional sheet is written whole, as given in the manifest:
    rebuild_query reads it back, so the tables in place can always be regenerated. The
    exchange-rates account, when amounts are converted, is one more row."""
    rows = []
    for s in sources:
        sh = sheets[s["connector"]]
        raw = provisional.get(s["connector"])
        rows.append("(" + ", ".join([lit(s["connector"]), lit(s["dataset"]),
                                     lit(s.get("connector_account_id")), str(int(sh["sheet_version"])),
                                     lit(sh["status"]), lit(GENERATOR_VERSION),
                                     dlit(s.get("added_on"), OPEN_START),
                                     "[" + ", ".join(lit(t) for t in s.get("tables") or []) + "]",
                                     lit(sheet_json(raw)) if raw is not None else "NULL"]) + ")")
    if conv:
        rows.append("(" + ", ".join([lit(FX_SKU), lit(conv["dataset"]), lit(conv.get("connector_account_id")),
                                     "0", lit("conversion"), lit(GENERATOR_VERSION),
                                     dlit(conv.get("added_on"), OPEN_START), f"[{lit(FX_TABLE)}]",
                                     lit(sheet_json({"to": conv["to"]}))]) + ")")
    return _unnest("llm_agg_manifest", rows)


def finalize(rules: list, connectors: list, conv=None) -> str:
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
{report(conv)}"""


def fx_rates(conv: dict, keys: str) -> str:
    """(date, currency, factor) for each (date, currency) of `keys`: amount × factor is the
    amount in conv['to']. The ECB publishes no rate on weekends and TARGET holidays: the
    last rate before, FX_MAX_GAP_DAYS at most; older than that, no factor (never 1)."""
    to = lit(conv["to"])
    return (f"SELECT k.date, k.currency, IF(k.currency = {to}, 1.0, r.inverse_rate) AS factor\n"
            f"  FROM ({keys}) k\n"
            f"  LEFT JOIN (SELECT date, quote_currency, inverse_rate FROM {ident(conv['dataset'])}.{FX_TABLE}\n"
            f"    WHERE date >= DATE '{OPEN_START}' AND base_currency = {to}) r\n"
            f"    ON r.quote_currency = k.currency\n"
            f"    AND r.date BETWEEN DATE_SUB(k.date, INTERVAL {FX_MAX_GAP_DAYS} DAY) AND k.date\n"
            f"  QUALIFY ROW_NUMBER() OVER (PARTITION BY k.date, k.currency ORDER BY r.date DESC) = 1")


def fx_block(conv) -> str:
    """The rate of every day and currency of the tables, in a temporary table. Isolated: a
    missing or broken exchange-rates table leaves the amounts unconverted, never the report
    unbuilt."""
    if not conv:
        return ""
    since = (f"(SELECT MIN(date) FROM (SELECT date FROM {T['llm_agg_ads_stats']} WHERE date >= DATE '{OPEN_START}'\n"
             f"      UNION ALL SELECT date FROM {T['llm_agg_ads_conversions']} WHERE date >= DATE '{OPEN_START}'))")
    keys = (f"SELECT day AS date, c.currency FROM UNNEST(GENERATE_DATE_ARRAY({since}, CURRENT_DATE())) day\n"
            f"    CROSS JOIN (SELECT DISTINCT currency FROM {T['llm_agg_ads_dim']} WHERE currency IS NOT NULL) c")
    empty = ("SELECT CAST(NULL AS DATE) AS date, CAST(NULL AS STRING) AS currency, CAST(NULL AS FLOAT64) AS factor\n"
             "    FROM UNNEST([1]) WHERE FALSE")
    error = _quality(FX_SKU, conv["dataset"], "block_error_fx", "NULL", "NULL", "'inconsistent'",
                     "@@error.message").replace("\n", "\n    ")
    return f"""
  -- exchange rates ({conv['to']}), optional: a failure leaves amounts unconverted
  BEGIN
    CREATE OR REPLACE TEMP TABLE _fx AS
    {fx_rates(conv, keys).replace(chr(10), chr(10) + "  ")};
  EXCEPTION WHEN ERROR THEN
    CREATE OR REPLACE TEMP TABLE _fx AS
    {empty};
    {error}
  END;
"""


def _converted(conv) -> tuple:
    """(the converted columns, the join)."""
    if not conv:
        return ("CAST(NULL AS STRING) AS reporting_currency, CAST(NULL AS NUMERIC) AS spend_converted,\n"
                "    CAST(NULL AS FLOAT64) AS purchase_value_converted", "")
    return (f"{lit(conv['to'])} AS reporting_currency, CAST(o.spend * x.factor AS NUMERIC) AS spend_converted,\n"
            "    o.purchase_value * x.factor AS purchase_value_converted",
            "\n  LEFT JOIN _fx x ON x.date = o.date AND x.currency = o.currency")


def fx_check(conv) -> str:
    """Amounts left unconverted: a currency not selected in the exchange-rates connector,
    or days its history does not cover."""
    if not conv:
        return ""
    miss = (f"FROM {T['llm_agg_ads_report']} WHERE date >= DATE '{OPEN_START}'\n"
            "    AND spend_converted IS NULL AND (spend != 0 OR purchase_value != 0)")
    return "\n  " + _quality(
        FX_SKU, conv["dataset"], "fx_missing", f"(SELECT COUNT(*) {miss})", "0",
        f"IF((SELECT COUNT(*) {miss}) = 0, 'ok', 'missing')",
        f"(SELECT IF(COUNT(*) = 0, 'Every amount converted to ' || {lit(conv['to'])},\n"
        "    CONCAT(CAST(COUNT(*) AS STRING), ' rows without a rate, currencies ',\n"
        "      STRING_AGG(DISTINCT IFNULL(currency, '?'), ', '), ', from ', CAST(MIN(date) AS STRING),\n"
        "      ' to ', CAST(MAX(date) AS STRING))) "
        f"{miss})").replace("\n", "\n  ")


def report(conv=None) -> str:
    # Joined on (date, entity_key) only: the IDs are NULL on campaign rows, and NULL never
    # equals NULL, so joining on them would split a campaign row in two.
    attrs = ["connector", "level"] + IDS
    any_attrs = ", ".join(f"ANY_VALUE({a}) AS {a}" for a in attrs)
    coalesced = ", ".join(f"COALESCE(s.{a}, c.{a}) AS {a}" for a in attrs)
    converted, join = _converted(conv)
    return f"""{fx_block(conv)}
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
  ),
  o AS (
  SELECT f.date, f.connector, f.level, f.account_id, d.account_name, f.campaign_id, d.campaign_name,
    f.adgroup_id, d.adgroup_name, f.ad_id, d.ad_name, r.brand, r.country,
    COALESCE(f.currency, d.currency) AS currency,
    IFNULL(f.spend, 0) AS spend, IFNULL(f.clicks, 0) AS clicks, IFNULL(f.impressions, 0) AS impressions,
    IFNULL(f.purchases, 0) AS purchases, IFNULL(f.purchase_value, 0) AS purchase_value
  FROM f
  LEFT JOIN {T['llm_agg_ads_dim']} d ON d.entity_key = f.entity_key
  LEFT JOIN {T['llm_agg_rules']} r ON r.rule_type = 'brand_country' AND r.connector = f.connector
    AND r.account_id = f.account_id AND f.date BETWEEN r.valid_from AND r.valid_to
  )
  SELECT o.*,
    {converted}
  FROM o{join};{fx_check(conv)}"""


def _prepare(manifest: dict, shipped: dict) -> tuple:
    """(canonical manifest, every sheet it uses, sorted sources, connectors, purchase rules)."""
    manifest = canonical(manifest)
    sheets = all_sheets(manifest, shipped)
    sources = validate(manifest, sheets)
    connectors = sorted({s["connector"] for s in sources})
    return manifest, sheets, sources, connectors, purchase_rules(manifest, sheets, connectors)


def procedure(manifest: dict, shipped: dict) -> str:
    manifest, sheets, sources, connectors, rules = _prepare(manifest, shipped)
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
    parts.append(f"  CREATE OR REPLACE TABLE {T['llm_agg_manifest']} AS\n"
                 f"  {_manifest_rows(sources, sheets, manifest['sheets'], manifest.get('currency_conversion'))};")
    for s in sources:
        sheet = for_source(sheets[s["connector"]], s)
        parts.append(stats_block(sheet, s))
        if sheet["conversions"]["shape"] != "none":
            parts.append(conv_block(sheet, s))
    parts.append(finalize(rules, connectors, manifest.get("currency_conversion")))
    parts.append("END")
    return "\n".join(parts) + "\n"
# endregion


# region preview
def _window(start: str, end: str) -> str:
    return f"_quanti_date BETWEEN {dlit(start, start)} AND {dlit(end, end)}"


def _preview_conv(sheet: dict, ds: str, where: str) -> str:
    """Conversions read like a first full run: no target yet, so the residual looks at the
    whole source history to know which campaigns have ads."""
    all_days = f"_quanti_date >= DATE '{OPEN_START}'"
    known = f"(\n{_known_ad_camps(sheet, ds, all_days, with_target=False)}\n)"
    return known, conv_query(sheet, ds, where, known)


def _grain_checks(sheet: dict, ds: str, where: str) -> str:
    """What a wrong sheet looks like in the source, before any table exists.

    grain_collisions: rows of one load sharing the declared grain with different metrics.
    The grain misses a dimension (a device, a category...): deduplication would drop real
    rows and spend would come out short. rows_without_campaign: a lookup that finds nothing.
    """
    st, h, m = sheet["stats"], sheet["hierarchy"], sheet["stats"]["metrics"]
    key = list(dict.fromkeys(st["grain"] + [sheet["source"]["dedup_order"]]))
    full = list(dict.fromkeys(key + [m[k]["column"] for k in ("spend", "clicks", "impressions")]))
    return (f"(SELECT COUNT(DISTINCT TO_JSON_STRING(STRUCT({', '.join(full)})))\n"
            f"    - COUNT(DISTINCT TO_JSON_STRING(STRUCT({', '.join(key)}))) AS grain_collisions,\n"
            f"    COUNTIF({h['campaign']['id']} IS NULL) AS rows_without_campaign\n"
            f"  FROM {_from(sheet, ds, st['table'], where)} WHERE {where})")


def _preview_fx(conv: dict, stats: str) -> str:
    """Currencies of the source with days the exchange-rates table gives no rate for:
    not selected in the connector, or its history does not reach back that far."""
    keys = f"SELECT DISTINCT date, currency FROM (\n{stats}\n) WHERE currency IS NOT NULL"
    return ("\nCROSS JOIN (SELECT STRING_AGG(DISTINCT currency, ', ' ORDER BY currency) AS currencies_without_rate\n"
            f"  FROM (\n  {fx_rates(conv, keys)}\n  ) WHERE factor IS NULL) fx")


def preview(manifest: dict, shipped: dict, start: str, end: str) -> str:
    """Read-only totals per source over [start, end], computed like the procedure."""
    manifest, sheets, sources, _, rules = _prepare(manifest, shipped)
    fx_conv = manifest.get("currency_conversion")
    where = _window(start, end)
    selects = []
    for s in sources:
        sheet, ds = for_source(sheets[s["connector"]], s), s["dataset"]
        camp = camp_query(sheet, ds, where) if has_campaign_stats(s, sheet) else \
            "SELECT CAST(NULL AS STRING) AS account_id, CAST(NULL AS STRING) AS campaign_id, CAST(NULL AS NUMERIC) AS spend"
        known, conv = _preview_conv(sheet, ds, where)
        stats = stats_query(sheet, ds, where, f"(\n{camp}\n)", known)
        is_p = purchase_expr(rules, s["connector"], "c")
        # campaigns_without_ads_spend: spend of campaigns that never had an ad row (Performance
        # Max, Pinterest catalog campaigns...). Not zero with the residual off = spend missing.
        selects.append(
            f"SELECT {lit(s['connector'])} AS connector, {lit(ds)} AS source_dataset,\n"
            "  st.spend, st.clicks, st.impressions, st.campaign_level_spend,\n"
            "  cp.spend AS campaign_spend_all_days, cp.spend_without_ads AS campaigns_without_ads_spend,\n"
            "  cv.purchases, cv.purchase_value, q.grain_collisions, q.rows_without_campaign"
            + (", fx.currencies_without_rate" if fx_conv else "") + "\n"
            "FROM (SELECT SUM(spend) AS spend, SUM(clicks) AS clicks, SUM(impressions) AS impressions,\n"
            "    SUM(IF(level = 'campaign', spend, 0)) AS campaign_level_spend\n"
            f"  FROM (\n{stats}\n)) st\n"
            "CROSS JOIN (SELECT SUM(c.spend) AS spend, SUM(IF(k.campaign_id IS NULL, c.spend, 0)) AS spend_without_ads\n"
            f"  FROM (\n{camp}\n) c\n  LEFT JOIN {known} k\n"
            "    ON k.account_id = c.account_id AND k.campaign_id = c.campaign_id) cp\n"
            f"CROSS JOIN (SELECT SUM(IF({is_p}, conversions, 0)) AS purchases,\n"
            f"    SUM(IF({is_p}, conversions_value, 0)) AS purchase_value\n"
            f"  FROM (\n{conv}\n) c) cv\n"
            f"CROSS JOIN {_grain_checks(sheet, ds, where)} q"
            + (_preview_fx(fx_conv, stats) if fx_conv else "")
        )
    return "\nUNION ALL\n".join(selects) + "\n"


def actions(manifest: dict, shipped: dict, start: str, end: str) -> str:
    """Read-only: every conversion action of every source over [start, end], with its totals
    and whether the purchase rule in force counts it. What the user picks purchases from."""
    _, sheets, sources, _, rules = _prepare(manifest, shipped)
    where = _window(start, end)
    selects = []
    for s in sources:
        sheet, ds = for_source(sheets[s["connector"]], s), s["dataset"]
        if sheet["conversions"]["shape"] == "none":
            continue
        _, conv = _preview_conv(sheet, ds, where)
        is_p = purchase_expr(rules, s["connector"], "c")
        selects.append(
            f"SELECT {lit(s['connector'])} AS connector, {lit(ds)} AS source_dataset, c.conversion_id,\n"
            "  ANY_VALUE(c.conversion_name) AS conversion_name,\n"
            "  ANY_VALUE(c.conversion_category) AS conversion_category,\n"
            "  ROUND(SUM(c.conversions), 1) AS conversions, ROUND(SUM(c.conversions_value), 2) AS conversions_value,\n"
            f"  LOGICAL_OR({is_p}) AS counted_as_purchase\n"
            f"FROM (\n{conv}\n) c\nGROUP BY c.conversion_id"
        )
    if not selects:
        raise ManifestError("no source of the manifest reads conversions")
    return "\nUNION ALL\n".join(selects) + "\n"
# endregion


def _indent(text: str, n: int) -> str:
    pad = " " * n
    return "\n".join(pad + line if line else line for line in text.split("\n"))


def main() -> None:
    here = os.path.dirname(os.path.abspath(__file__))
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    if sys.argv[1:2] == ["--rebuild-query"]:
        if sys.argv[2:] not in ([], ["--without-sheets"]):
            sys.exit("usage: generate.py --rebuild-query [--without-sheets]")
        sys.stdout.write(rebuild_query(with_sheets=sys.argv[2:] == []))
        return
    ap.add_argument("manifest")
    ap.add_argument("--out", required=True)
    ap.add_argument("--sheets", default=os.path.join(here, "..", "connectors"))
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--preview", nargs=2, metavar=("START", "END"))
    mode.add_argument("--actions", nargs=2, metavar=("START", "END"))
    args = ap.parse_args()
    with open(args.manifest, encoding="utf-8") as f:
        manifest = json.load(f)
    try:
        sheets = load_sheets(args.sheets)
        os.makedirs(args.out, exist_ok=True)
        for flag, name, build in (("preview", "preview.sql", preview), ("actions", "actions.sql", actions)):
            if getattr(args, flag):
                path = os.path.join(args.out, name)
                with open(path, "w", encoding="utf-8") as f:
                    f.write(build(manifest, sheets, *getattr(args, flag)))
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
