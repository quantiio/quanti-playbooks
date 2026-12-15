#!/usr/bin/env python3
"""Write the attribution procedure of a project from its manifest and the source sheet.

Same manifest + same sheet = same SQL, byte for byte. The LLM never writes this SQL.

    python3 generate.py manifest.json --out DIR
        DIR/procedure.sql   CREATE OR REPLACE PROCEDURE, for create_aggregation_view (run_daily)
        DIR/outputs.json    the `outputs` argument of create_aggregation_view
    python3 generate.py manifest.json --out DIR --preview 2026-11-01 2026-11-07
        DIR/preview.sql     read-only SELECT for execute_query: conversions, conversions
                            without session, repeated events, and the totals of each model
                            over the period, computed exactly like the procedure
    python3 generate.py manifest.json --out DIR --channels 2026-11-01 2026-11-07
        DIR/channels.sql    read-only SELECT for execute_query: sessions per channel, source
                            and medium over the period, to check the channel rules
    python3 generate.py manifest.json --out DIR --types 2026-09-01 2026-11-30
        DIR/types.sql       read-only SELECT for execute_query: every conversion type of the
                            source over the period, and whether the manifest counts it
    python3 generate.py manifest.json --out DIR --plan
        DIR/plan.json       what the set will be, as facts: source, procedure, choices in
                            plain words, models, and the columns of each table. No SQL
    python3 generate.py --rebuild-query NAME
        prints a read-only SELECT for execute_query: the manifest of the set in place, as
        one JSON cell, to change it and regenerate

manifest.json:
    {
      "name": "main",                      # tables quanti_agg.llm_attr_main_*
      "created_on": "2026-12-09",          # day the set is created; never changed afterwards
      "history_start": "2025-12-09",       # first day of conversions; 12 months before created_on at most
      "lookback_days": 90,                 # length of a path; at least the longest window
      "source": {"sheet": "webhook-tag-analytics", "dataset": "my_tag_dataset",
                 "connector_account_id": "my-tag-account"},
                                           # + "datetime_type": "DATETIME" in source when the
                                           # `datetime` column of the two tables is a DATETIME
                                           # (older tag accounts); left out = TIMESTAMP
      "conversion_types": ["purchase"],    # [] = every conversion type
      "models": [                          # windows are chosen by the user
        {"model": "last_click"},
        {"model": "last_click_non_direct"},
        {"model": "post_click", "window_days": 30},
        {"model": "first_click", "window_days": 30},
        {"model": "assisted", "window_days": 30}
      ],
      "direct_rule": [                     # a session is direct when every condition is true
        {"field": "source", "op": "in", "values": ["(direct)"]}
      ],
      "channels": [                        # in order, first match wins
        {"channel": "Paid search", "when": [{"field": "medium", "op": "in", "values": ["cpc", "ppc"]}]}
      ],
      "default_channel": "Other",
      "report_level": ["channel", "source", "medium", "campaign"]
    }

A condition compares one field of the session (source, medium, campaign, content, keyword),
decoded, trimmed and lowercased, with `values`: op `in` (equals one of them), `starts_with`
or `contains` (one of them). Several conditions of one rule must all be true.
"""

import argparse
import datetime
import hashlib
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import contract as C  # noqa: E402

GENERATOR_VERSION = "0.1.1"
RECOMPUTE_DAYS = 7        # sessions of the tag settle within 2 days; 7 covers a late source
MAX_HISTORY_MONTHS = 12
MAX_DAYS = 365
FIELDS = ["source", "medium", "campaign", "content", "keyword"]
OPS = ("in", "starts_with", "contains")
# Type of the source's `datetime` columns. BigQuery never compares one with the other:
# bounds are written in the column's own type, values are read as TIMESTAMP (UTC).
TIME_TYPES = ("TIMESTAMP", "DATETIME")
# What a page sends for an identifier it does not have: JavaScript's absent values, as text.
# Kept as an identifier, it is shared by every visitor who has none, and links the
# sessions of strangers to each conversion that carries it.
PLACEHOLDER_IDS = ("undefined", "null")

_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_NAME = re.compile(r"^[a-z][a-z0-9_]{0,29}$")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_SKU = re.compile(r"^[a-z0-9][a-z0-9_-]*$")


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
    s = str(value).replace("\\", "\\\\").replace("'", "\\'").replace("\n", "\\n").replace("\r", "\\r")
    return f"'{s}'"


def dlit(value) -> str:
    return f"DATE '{_date(value, 'date')}'"


def ident(name) -> str:
    if not isinstance(name, str) or not _IDENT.match(name):
        raise ManifestError(f"not a valid BigQuery name: {name!r}")
    return name


def _date(value, field: str) -> str:
    if not isinstance(value, str) or not _DATE.match(value):
        raise ManifestError(f"{field} must be a date (YYYY-MM-DD): {value!r}")
    try:
        datetime.date.fromisoformat(value)
    except ValueError:
        raise ManifestError(f"{field} is not a real date: {value!r}") from None
    return value
# endregion


# region sheet
def load_sheets(directory: str) -> dict:
    try:
        import yaml
    except ImportError:
        sys.exit("PyYAML is required: pip install pyyaml")
    sheets = {}
    for fname in sorted(os.listdir(directory)):
        if fname.endswith(".yaml"):
            with open(os.path.join(directory, fname), encoding="utf-8") as f:
                sheet = check_sheet(yaml.safe_load(f))
            sheets[sheet["sku"]] = sheet
    return sheets


_SESSION_COLS = {"session_id": True, "visitor_id": True, "user_id": False, "datetime": True,
                 "source": True, "medium": True, "campaign": False, "content": False, "keyword": False}
_CONVERSION_COLS = {"conversion_id": True, "visitor_id": True, "user_id": False, "datetime": True,
                    "value": False, "type": False}


def check_sheet(sheet) -> dict:
    """Refuse a sheet the generator cannot turn into sound SQL. Every name of a sheet ends
    up in the SQL: each one goes through ident()."""
    if not isinstance(sheet, dict):
        raise ManifestError("a sheet must be an object")
    sheet = json.loads(json.dumps(sheet))
    at = f"sheet {sheet.get('sku')!r}: "

    def need(cond, msg):
        if not cond:
            raise ManifestError(at + msg)

    need(isinstance(sheet.get("sku"), str) and _SKU.match(sheet["sku"]), "sku must be lowercase letters, digits, - or _")
    need(sheet.get("status") in ("draft", "certified"), "status must be draft or certified")
    need(type(sheet.get("sheet_version")) is int, "sheet_version must be an integer")
    for part, cols in (("sessions", _SESSION_COLS), ("conversions", _CONVERSION_COLS)):
        spec = sheet.get(part)
        need(isinstance(spec, dict), f"{part} is required")
        for value, path in ((spec.get("table"), f"{part}.table"),
                            ((spec.get("partition") or {}).get("column"), f"{part}.partition.column")):
            need(isinstance(value, str) and _IDENT.match(value), f"{path} must be a BigQuery name")
        p = spec["partition"]
        need(p.get("type") in ("DATE",) + TIME_TYPES, f"{part}.partition.type must be DATE, TIMESTAMP or DATETIME")
        margin = p.setdefault("margin_days", 0)
        need(type(margin) is int and 0 <= margin <= 7, f"{part}.partition.margin_days must be 0 to 7")
        mapped = spec.get("columns")
        need(isinstance(mapped, dict), f"{part}.columns is required")
        need(set(mapped) <= set(cols), f"{part}.columns: roles are {', '.join(cols)}")
        for role, required in cols.items():
            need(role in mapped or not required, f"{part}.columns.{role} is required")
            if role in mapped:
                need(isinstance(mapped[role], str) and _IDENT.match(mapped[role]),
                     f"{part}.columns.{role} must be a BigQuery name")
    sheet["direct_default"] = _conditions(sheet.get("direct_default") or [], at + "direct_default")
    return sheet
# endregion


# region manifest
def _text(value, field: str, max_len: int = 200) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > max_len:
        raise ManifestError(f"{field} must be a text of 1 to {max_len} characters")
    return value.strip()


def _conditions(raw, field: str) -> list:
    if not isinstance(raw, list) or len(raw) > 10:
        raise ManifestError(f"{field} must be a list of 10 conditions at most")
    out = []
    for i, c in enumerate(raw):
        at = f"{field}[{i}]"
        if not isinstance(c, dict) or set(c) != {"field", "op", "values"}:
            raise ManifestError(f"{at} must be {{field, op, values}}")
        if c["field"] not in FIELDS:
            raise ManifestError(f"{at}.field must be one of {', '.join(FIELDS)}")
        if c["op"] not in OPS:
            raise ManifestError(f"{at}.op must be one of {', '.join(OPS)}")
        values = c["values"]
        if not isinstance(values, list) or not values or len(values) > 100:
            raise ManifestError(f"{at}.values must be a list of 1 to 100 texts")
        for v in values:
            if not isinstance(v, str) or len(v) > 200 or (c["op"] != "in" and not v.strip()):
                raise ManifestError(f"{at}.values: {v!r} is not a usable text")
        # Compared lowercased and trimmed, any of them: one form per meaning.
        out.append({"field": c["field"], "op": c["op"], "values": sorted({v.strip().lower() for v in values})})
    return out


def _months_back(day: datetime.date, months: int) -> datetime.date:
    total = day.year * 12 + (day.month - 1) - months
    year, month = divmod(total, 12)
    for d in (day.day, 30, 29, 28):
        try:
            return datetime.date(year, month + 1, d)
        except ValueError:
            continue
    raise ManifestError("history_start cannot be computed")


def canonical(manifest) -> dict:
    """Check the manifest and give it one form per meaning, so a manifest read back from
    the warehouse gives the same SQL. Raises ManifestError naming the field at fault."""
    if isinstance(manifest, str):
        try:
            manifest = json.loads(manifest)
        except ValueError:
            raise ManifestError("the manifest is not valid JSON") from None
    if not isinstance(manifest, dict):
        raise ManifestError("the manifest must be an object")
    known = {"name", "created_on", "history_start", "lookback_days", "source", "conversion_types",
             "models", "direct_rule", "channels", "default_channel", "report_level"}
    extra = sorted(set(manifest) - known)
    if extra:
        raise ManifestError(f"unknown field(s): {', '.join(extra)}")

    name = manifest.get("name")
    if not isinstance(name, str) or not _NAME.match(name):
        raise ManifestError("name must be 1 to 30 lowercase letters, digits or _, starting with a letter")

    created = datetime.date.fromisoformat(_date(manifest.get("created_on"), "created_on"))
    start = datetime.date.fromisoformat(_date(manifest.get("history_start"), "history_start"))
    if start > created:
        raise ManifestError("history_start cannot be after created_on")
    if start < _months_back(created, MAX_HISTORY_MONTHS):
        raise ManifestError(f"history_start cannot be more than {MAX_HISTORY_MONTHS} months before created_on")

    models = _models(manifest.get("models"))
    lookback = manifest.get("lookback_days")
    longest = max([m["window_days"] for m in models if "window_days" in m] or [1])
    if type(lookback) is not int or not longest <= lookback <= MAX_DAYS:
        raise ManifestError(f"lookback_days must be an integer from {longest} (the longest window) to {MAX_DAYS}")

    src = manifest.get("source")
    required = {"sheet", "dataset", "connector_account_id"}
    if not isinstance(src, dict) or not required <= set(src) <= required | {"datetime_type"}:
        raise ManifestError("source must be {sheet, dataset, connector_account_id}, and datetime_type if needed")
    try:
        ident(src["dataset"])
    except ManifestError as e:
        raise ManifestError(f"source.dataset: {e}") from None
    source = {"sheet": _text(src["sheet"], "source.sheet", 64), "dataset": src["dataset"],
              "connector_account_id": _text(src["connector_account_id"], "source.connector_account_id")}
    time_type = src.get("datetime_type", "TIMESTAMP")
    if time_type not in TIME_TYPES:
        raise ManifestError(f"source.datetime_type must be one of {', '.join(TIME_TYPES)}")
    # One form per meaning: TIMESTAMP is the default and is never written, so a set created
    # before this field existed keeps its fingerprint.
    if time_type != "TIMESTAMP":
        source["datetime_type"] = time_type

    types = manifest.get("conversion_types")
    if not isinstance(types, list) or len(types) > 50:
        raise ManifestError("conversion_types must be a list ([] = every type)")
    types = sorted({_text(t, "conversion_types[]") for t in types})

    direct = _conditions(manifest.get("direct_rule"), "direct_rule")
    if not direct:
        raise ManifestError("direct_rule needs at least one condition")

    raw_channels = manifest.get("channels")
    if not isinstance(raw_channels, list) or len(raw_channels) > 50:
        raise ManifestError("channels must be a list of 50 rules at most")
    channels = []
    for i, ch in enumerate(raw_channels):
        if not isinstance(ch, dict) or set(ch) != {"channel", "when"}:
            raise ManifestError(f"channels[{i}] must be {{channel, when}}")
        when = _conditions(ch["when"], f"channels[{i}].when")
        if not when:
            raise ManifestError(f"channels[{i}].when needs at least one condition (the rest goes to default_channel)")
        channels.append({"channel": _text(ch["channel"], f"channels[{i}].channel", 100), "when": when})

    levels = manifest.get("report_level")
    if not isinstance(levels, list) or not levels or not set(levels) <= set(C.LEVELS) or len(set(levels)) != len(levels):
        raise ManifestError(f"report_level must be a non-empty list among {', '.join(C.LEVELS)}")

    return {
        "name": name, "created_on": created.isoformat(), "history_start": start.isoformat(),
        "lookback_days": lookback, "source": source, "conversion_types": types, "models": models,
        "direct_rule": direct, "channels": channels,
        "default_channel": _text(manifest.get("default_channel"), "default_channel", 100),
        "report_level": [lv for lv in C.LEVELS if lv in levels],
    }


def _models(raw) -> list:
    if not isinstance(raw, list) or not raw or len(raw) > 20:
        raise ManifestError("models must be a list of 1 to 20 models")
    out, seen = [], set()
    for i, m in enumerate(raw):
        at = f"models[{i}]"
        if not isinstance(m, dict) or m.get("model") not in C.MODELS:
            raise ManifestError(f"{at}.model must be one of {', '.join(C.MODEL_ORDER)}")
        windowed = C.MODELS[m["model"]][0]
        if set(m) != ({"model", "window_days"} if windowed else {"model"}):
            raise ManifestError(f"{at}: {m['model']} " + ("needs window_days" if windowed else "takes no window_days"))
        model = {"model": m["model"]}
        if windowed:
            if type(m["window_days"]) is not int or not 1 <= m["window_days"] <= MAX_DAYS:
                raise ManifestError(f"{at}.window_days must be an integer from 1 to {MAX_DAYS}")
            model["window_days"] = m["window_days"]
        key = C.model_key(model)
        if key in seen:
            raise ManifestError(f"{at}: {key} is listed twice")
        seen.add(key)
        out.append(model)
    return sorted(out, key=lambda m: (C.MODEL_ORDER.index(m["model"]), m.get("window_days", 0)))


def manifest_json(manifest: dict) -> str:
    return json.dumps(manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def fingerprint(manifest: dict, sheet: dict) -> str:
    """Hash of everything the paths table depends on. When it changes, the next run
    computes the whole history again; the report level is not part of it."""
    paths = {k: v for k, v in manifest.items() if k != "report_level"}
    basis = {"generator": GENERATOR_VERSION, "sheet": [sheet["sku"], sheet["sheet_version"]], "manifest": paths}
    return hashlib.sha256(manifest_json(basis).encode("utf-8")).hexdigest()[:32]


def prepare(manifest, sheets: dict) -> tuple:
    manifest = canonical(manifest)
    sku = manifest["source"]["sheet"]
    if sku not in sheets:
        raise ManifestError(f"source.sheet: no mapping sheet for {sku!r} ({', '.join(sorted(sheets)) or 'none'})")
    return manifest, sheets[sku]
# endregion


# region expressions
# URL-decoding without a function: runs of %XX become their UTF-8 text, + becomes a space.
_DECODE = ("IFNULL((SELECT STRING_AGG(IF(STARTS_WITH(_p, '%') AND LENGTH(_p) > 1, "
           "SAFE_CONVERT_BYTES_TO_STRING(FROM_HEX(REPLACE(_p, '%', ''))), _p), '' ORDER BY _o) "
           "FROM UNNEST(REGEXP_EXTRACT_ALL(REPLACE(<x>, '+', ' '), r'(?:%[0-9A-Fa-f]{2})+|[^%]+|%')) _p WITH OFFSET _o), <x>)")


def _decoded(expr: str) -> str:
    return "TRIM(" + _DECODE.replace("<x>", expr) + ")"


def _id(alias: str, cols: dict, role: str) -> str:
    """An identifier column as a trimmed text, NULL when empty, when it is a placeholder,
    or when the source has none."""
    if role not in cols:
        return "CAST(NULL AS STRING)"
    x = f"TRIM(CAST({alias}.{cols[role]} AS STRING))"
    absent = ", ".join(lit(v) for v in ("",) + PLACEHOLDER_IDS)
    return f"IF(LOWER({x}) IN ({absent}), NULL, {x})"


def _condition(c: dict, alias: str) -> str:
    x = f"LOWER(IFNULL({alias}.{c['field']}, ''))"
    values = [f"LOWER({lit(v)})" for v in c["values"]]
    if c["op"] == "in":
        return f"{x} IN ({', '.join(values)})"
    fn = "STARTS_WITH({x}, {v})" if c["op"] == "starts_with" else "STRPOS({x}, {v}) > 0"
    return "(" + " OR ".join(fn.format(x=x, v=v) for v in values) + ")"


def _rule(conditions: list, alias: str) -> str:
    return " AND ".join(_condition(c, alias) for c in conditions)


def _channel(manifest: dict, alias: str) -> str:
    whens = "".join(f"\n      WHEN {_rule(ch['when'], alias)} THEN {lit(ch['channel'])}" for ch in manifest["channels"])
    if not whens:
        return lit(manifest["default_channel"])
    return f"CASE{whens}\n      ELSE {lit(manifest['default_channel'])} END"


def _time_type(manifest: dict) -> str:
    return manifest["source"].get("datetime_type", "TIMESTAMP")


def _as_timestamp(col: str, time_type: str) -> str:
    """The column as a TIMESTAMP. A DATETIME of the tag is a UTC wall clock."""
    return col if time_type == "TIMESTAMP" else f"TIMESTAMP({col})"


def _time_bounds(col: str, time_type: str, lo: str, hi) -> str:
    """Days [lo, hi] on a time column, the column left bare so partitions are pruned."""
    out = f"{col} >= {time_type}({lo})"
    return out + (f" AND {col} < {time_type}(DATE_ADD({hi}, INTERVAL 1 DAY))" if hi else "")


def _bounds(spec: dict, alias: str, lo: str, hi, time_type: str) -> str:
    """Filter on the partition column for days [lo, hi]; `hi` None = no upper bound."""
    part = spec["partition"]
    col, margin = f"{alias}.{part['column']}", part["margin_days"]
    # Partitioned on the `datetime` column itself: its type is the source's, not the sheet's.
    ptype = time_type if part["column"] == spec["columns"]["datetime"] else part["type"]
    if ptype in TIME_TYPES:
        return _time_bounds(col, ptype, lo, hi)
    out = f"{col} >= DATE_SUB({lo}, INTERVAL {margin} DAY)"
    return out + (f" AND {col} <= DATE_ADD({hi}, INTERVAL {margin} DAY)" if hi else "")


def _model_structs(manifest: dict, alias: str) -> str:
    rows = [f"STRUCT({lit(m['model'])} AS model, CAST({lit(m.get('window_days'))} AS INT64) AS window_days, "
            f"{lit(C.MODELS[m['model']][1])} AS is_additive, {alias}.{C.flag(m)} AS hit)"
            for m in manifest["models"]]
    return "UNNEST([\n    " + ",\n    ".join(rows) + "\n  ])"
# endregion


# region queries
def conversions_query(manifest: dict, sheet: dict, lo: str, hi=None, known: str = "", table: str = "") -> str:
    """One row per conversion identifier whose first event is in days [lo, hi].

    `known`: the paths table; conversions it already holds before `lo` are left out, so an
    order confirmation page opened again weeks later does not become a second conversion.
    """
    spec = sheet["conversions"]
    cols = spec["columns"]
    table = table or f"{ident(manifest['source']['dataset'])}.{spec['table']}"
    time_type = _time_type(manifest)
    at = _as_timestamp(f"h.{cols['datetime']}", time_type)
    where = [_bounds(spec, "h", lo, hi, time_type)]
    where += _time_bounds(f"h.{cols['datetime']}", time_type, lo, hi).split(" AND ")
    where.append(f"{_id('h', cols, 'conversion_id')} IS NOT NULL")
    ctype = f"CAST(h.{cols['type']} AS STRING)" if "type" in cols else "CAST(NULL AS STRING)"
    if manifest["conversion_types"]:
        if "type" not in cols:
            raise ManifestError("conversion_types: this source has no conversion type, leave the list empty")
        where.append(f"{ctype} IN ({', '.join(lit(t) for t in manifest['conversion_types'])})")
    value = f"SAFE_CAST(h.{cols['value']} AS NUMERIC)" if "value" in cols else "CAST(NULL AS NUMERIC)"
    sql = (
        "SELECT e.conversion_id, e.visitor_id, e.user_id, e.conversion_at, e.conversion_value, e.conversion_type,\n"
        "  COUNT(*) OVER (PARTITION BY e.conversion_id) AS events\n"
        "FROM (\n"
        f"  SELECT {_id('h', cols, 'conversion_id')} AS conversion_id,\n"
        f"    {_id('h', cols, 'visitor_id')} AS visitor_id,\n"
        f"    {_id('h', cols, 'user_id')} AS user_id,\n"
        f"    {at} AS conversion_at, {value} AS conversion_value, {ctype} AS conversion_type\n"
        f"  FROM {table} h\n"
        "  WHERE " + "\n    AND ".join(where) + "\n"
        ") e\n"
        "WHERE TRUE\n"
        "QUALIFY ROW_NUMBER() OVER (PARTITION BY e.conversion_id ORDER BY e.conversion_at, e.visitor_id) = 1"
    )
    if not known:
        return sql
    return (
        f"SELECT c.*\nFROM (\n{_indent(sql, 2)}\n) c\n"
        f"LEFT JOIN (\n  SELECT DISTINCT conversion_id FROM {known}\n"
        f"  WHERE conversion_date >= {dlit(manifest['history_start'])} AND conversion_date < {lo}\n"
        ") k ON k.conversion_id = c.conversion_id\nWHERE k.conversion_id IS NULL"
    )


def sessions_query(manifest: dict, sheet: dict, lo: str, hi=None, table: str = "") -> str:
    """One row per session of days [lo, hi], with its decoded source, direct flag and channel."""
    spec = sheet["sessions"]
    cols = spec["columns"]
    table = table or f"{ident(manifest['source']['dataset'])}.{spec['table']}"
    time_type = _time_type(manifest)
    fields =",\n    ".join(
        (f"{_decoded(f'CAST(x.{cols[f]} AS STRING)')} AS {f}" if f in cols else f"CAST(NULL AS STRING) AS {f}")
        for f in FIELDS)
    return (
        f"SELECT b.*, {_rule(manifest['direct_rule'], 'b')} AS is_direct,\n"
        f"  {_channel(manifest, 'b')} AS channel\n"
        "FROM (\n"
        f"  SELECT {_id('x', cols, 'session_id')} AS session_id,\n"
        f"    {_id('x', cols, 'visitor_id')} AS visitor_id,\n"
        f"    {_id('x', cols, 'user_id')} AS user_id,\n"
        f"    {_as_timestamp('x.' + cols['datetime'], time_type)} AS session_at,\n"
        f"    {fields}\n"
        f"  FROM {table} x\n"
        f"  WHERE {_bounds(spec, 'x', lo, hi, time_type)}\n"
        f"    AND {_id('x', cols, 'session_id')} IS NOT NULL\n"
        f"  QUALIFY ROW_NUMBER() OVER (PARTITION BY x.{cols['session_id']} ORDER BY x.{cols['datetime']}) = 1\n"
        ") b"
    )


def _flag_expr(m: dict) -> str:
    """The session(s) a model keeps, on a row of the ranked path (window w = one conversion)."""
    within = f"age_seconds <= {int(m.get('window_days') or 0) * 86400}"
    return {
        "last_click": "path_index = max_index",
        "last_click_non_direct": "path_index = IFNULL(MAX(IF(NOT is_direct, path_index, NULL)) OVER w, max_index)",
        "post_click": within,
        # The first session inside the window; the last session when none is (it always is).
        "first_click": f"path_index = IFNULL(MIN(IF({within}, path_index, NULL)) OVER w, max_index)",
        "assisted": f"{within} AND path_index != max_index",
    }[m["model"]]


def paths_query(manifest: dict, sheet: dict, conversions: str, lo: str, hi=None, sessions_table: str = "") -> str:
    """Conversion × contributing session, ranked, with one flag per model.

    A session contributes when it belongs to the same visitor, or the same logged-in user,
    and started within `lookback_days` before the conversion. One hop only: no chaining.
    """
    days = int(manifest["lookback_days"])
    s_lo = f"DATE_SUB({lo}, INTERVAL {days} DAY)"
    near = (f"s.session_at <= c.conversion_at\n"
            f"      AND s.session_at >= TIMESTAMP_SUB(c.conversion_at, INTERVAL {days} DAY)")
    flags = "".join(f",\n  {_flag_expr(m)} AS {C.flag(m)}" for m in manifest["models"])
    return (
        f"WITH c AS (\n  SELECT * FROM {conversions}\n),\n"
        f"s AS (\n{_indent(sessions_query(manifest, sheet, s_lo, hi, sessions_table), 2)}\n),\n"
        "linked AS (\n"
        "  SELECT c.conversion_id, s.session_id\n"
        f"  FROM c JOIN s ON s.visitor_id = c.visitor_id\n    WHERE {near}\n"
        "  UNION DISTINCT\n"
        "  SELECT c.conversion_id, s.session_id\n"
        f"  FROM c JOIN s ON s.user_id = c.user_id\n    WHERE {near}\n"
        "),\n"
        "p AS (\n"
        "  SELECT c.conversion_id, c.conversion_at, c.conversion_type, c.conversion_value,\n"
        "    c.visitor_id, c.user_id, s.session_id, s.session_at,\n"
        "    IF(s.visitor_id = c.visitor_id, 'visitor', 'user') AS matched_by,\n"
        "    s.source, s.medium, s.campaign, s.content, s.keyword, s.channel, s.is_direct,\n"
        "    TIMESTAMP_DIFF(c.conversion_at, s.session_at, SECOND) AS age_seconds\n"
        "  FROM linked l\n"
        "  JOIN c ON c.conversion_id = l.conversion_id\n"
        "  JOIN s ON s.session_id = l.session_id\n"
        "),\n"
        "r AS (\n"
        "  SELECT p.*,\n"
        "    ROW_NUMBER() OVER (PARTITION BY conversion_id ORDER BY session_at, session_id) AS path_index,\n"
        "    COUNT(*) OVER (PARTITION BY conversion_id) AS max_index\n"
        "  FROM p\n"
        ")\n"
        "SELECT DATE(conversion_at) AS conversion_date, conversion_id, conversion_at, conversion_type,\n"
        "  conversion_value, visitor_id, user_id, session_id, session_at, matched_by,\n"
        "  source, medium, campaign, content, keyword, channel, is_direct,\n"
        "  path_index, max_index, DIV(age_seconds, 86400) AS lookback_window"
        f"{flags}\n"
        "FROM r\n"
        "WINDOW w AS (PARTITION BY conversion_id)"
    )


def report_query(manifest: dict, paths: str) -> str:
    """Conversions and value per day, model and level. A conversion counts once per row,
    even when several of its sessions fall in that row."""
    levels = manifest["report_level"]
    lv = "".join(f", p.{c}" for c in levels)
    out = "".join(f", {c}" for c in levels)
    return (
        "WITH x AS (\n"
        f"  SELECT p.conversion_date, m.model, m.window_days, m.is_additive{lv}, p.conversion_id,\n"
        "    ANY_VALUE(p.conversion_value) AS conversion_value\n"
        f"  FROM {paths} p, {_model_structs(manifest, 'p')} m\n"
        f"  WHERE p.conversion_date >= {dlit(manifest['history_start'])} AND m.hit\n"
        f"  GROUP BY p.conversion_date, m.model, m.window_days, m.is_additive{lv}, p.conversion_id\n"
        ")\n"
        f"SELECT conversion_date, model, window_days, is_additive{out},\n"
        "  COUNT(*) AS conversions, SUM(conversion_value) AS conversion_value\n"
        f"FROM x\nGROUP BY conversion_date, model, window_days, is_additive{out}"
    )
# endregion


# region procedure
def _ddl(manifest: dict, suffix: str) -> str:
    cols = ",\n    ".join(f"{n} {t}" for n, t, _, _ in C.columns(manifest)[suffix])
    return f"CREATE TABLE IF NOT EXISTS {_t(manifest, suffix)} (\n    {cols}\n  ){_layout(suffix)}"


def _layout(suffix: str) -> str:
    out = f"\n  PARTITION BY {C.PARTITION[suffix]}" if suffix in C.PARTITION else ""
    return out + (f"\n  CLUSTER BY {', '.join(C.CLUSTER[suffix])}" if suffix in C.CLUSTER else "")


def _t(manifest: dict, suffix: str) -> str:
    return f"{C.DATASET}.{C.table(manifest['name'], suffix)}"


def _unnest(manifest: dict, suffix: str, rows: list) -> str:
    cols = C.columns(manifest)[suffix]
    typed = ", ".join(f"{n} {t}" for n, t, _, _ in cols)
    names = ", ".join(c[0] for c in cols)
    return f"SELECT {names} FROM UNNEST(ARRAY<STRUCT<{typed}>>[\n    " + ",\n    ".join(rows) + "\n  ])"


def _words(conditions: list) -> str:
    verb = {"in": "is one of", "starts_with": "starts with one of", "contains": "contains one of"}
    return " and ".join(f"{c['field']} {verb[c['op']]} {', '.join(v or '(empty)' for v in c['values'])}"
                        for c in conditions)


def rules_rows(manifest: dict, sheet: dict) -> list:
    """(rule_type, position, name, detail, label): every choice, in plain language."""
    m = manifest
    types = m["conversion_types"]
    rows = [
        ("source", 1, m["source"]["sheet"], m["source"],
         f"Sessions and conversions come from {m['source']['sheet']}, dataset {m['source']['dataset']}"),
        ("history", 1, "history_start", m["history_start"], f"Conversions since {m['history_start']}"),
        ("lookback", 1, "lookback_days", m["lookback_days"],
         f"A path holds the sessions of the {m['lookback_days']} days before the conversion"),
        ("conversion_type", 1, "conversion_types", types,
         f"Only conversions of type {', '.join(types)} count" if types else "Every conversion type counts"),
        ("conversion", 1, "one_per_identifier", "first_event",
         "One conversion per conversion identifier: the first event counts, repeats are ignored"),
        ("identity", 1, "visitor_or_user", ["visitor_id", "user_id"],
         "A session belongs to a conversion's path when it has the same visitor identifier or the same "
         "logged-in user identifier, whatever the visitor's consent. An identifier that is empty, "
         f"or reads {' or '.join(PLACEHOLDER_IDS)}, counts as missing"),
    ]
    for i, mo in enumerate(m["models"], 1):
        rows.append(("model", i, C.model_key(mo), mo, f"{C.model_key(mo)}: {C.model_doc(mo)}"))
    rows.append(("direct", 1, "direct_rule", m["direct_rule"], f"A session is direct when {_words(m['direct_rule'])}"))
    for i, ch in enumerate(m["channels"], 1):
        rows.append(("channel", i, ch["channel"], ch["when"], f"Channel {ch['channel']}: {_words(ch['when'])}"))
    rows.append(("default_channel", len(m["channels"]) + 1, m["default_channel"], m["default_channel"],
                 f"Any other session is in channel {m['default_channel']}"))
    rows.append(("report_level", 1, "report_level", m["report_level"],
                 f"The report is broken down by {', '.join(m['report_level'])}"))
    return rows


def _rules_sql(manifest: dict, sheet: dict) -> str:
    rows = ["(" + ", ".join([lit(t), str(int(pos)), lit(name), lit(manifest_json(detail)), lit(label)]) + ")"
            for t, pos, name, detail, label in rules_rows(manifest, sheet)]
    return _unnest(manifest, "rules", rows)


def _quality(manifest: dict, check: str, value: str, ref: str, status: str, message: str) -> str:
    return (
        f"MERGE {_t(manifest, 'quality')} q\n"
        f"USING (SELECT CURRENT_DATE() AS run_date, {lit(check)} AS check_name,\n"
        f"  CAST({value} AS FLOAT64) AS value, CAST({ref} AS FLOAT64) AS reference,\n"
        f"  {status} AS status, {message} AS message) s\n"
        "ON q.run_date = s.run_date AND q.check_name = s.check_name\n"
        "WHEN MATCHED THEN UPDATE SET checked_at = CURRENT_TIMESTAMP(), value = s.value,\n"
        "  reference = s.reference, status = s.status, message = s.message\n"
        "WHEN NOT MATCHED THEN INSERT (run_date, checked_at, check_name, value, reference, status, message)\n"
        "  VALUES (s.run_date, CURRENT_TIMESTAMP(), s.check_name, s.value, s.reference, s.status, s.message);"
    )


def _manifest_merge(manifest: dict, sheet: dict, fp: str) -> str:
    """The set's single row. applied_* are kept: they say what the paths table holds."""
    values = {
        "name": lit(manifest["name"]), "generator_version": lit(GENERATOR_VERSION),
        "sheet": lit(sheet["sku"]), "sheet_version": str(int(sheet["sheet_version"])),
        "sheet_status": lit(sheet["status"]), "source_dataset": lit(manifest["source"]["dataset"]),
        "connector_account_id": lit(manifest["source"]["connector_account_id"]),
        "created_on": dlit(manifest["created_on"]), "history_start": dlit(manifest["history_start"]),
        "manifest": lit(manifest_json(manifest)), "fingerprint": lit(fp),
    }
    names = list(values)
    return (
        f"MERGE {_t(manifest, 'manifest')} t\n"
        "USING (SELECT " + ", ".join(f"{v} AS {n}" for n, v in values.items()) + ") s\n"
        "ON t.name = s.name\n"
        "WHEN MATCHED THEN UPDATE SET " + ", ".join(f"{n} = s.{n}" for n in names if n != "name") + "\n"
        f"WHEN NOT MATCHED THEN INSERT ({', '.join(names)}, applied_fingerprint, applied_at)\n"
        f"  VALUES ({', '.join('s.' + n for n in names)}, NULL, NULL);"
    )


def _checks(manifest: dict, sheet: dict) -> str:
    spec = sheet["sessions"]
    sessions = f"{ident(manifest['source']['dataset'])}.{spec['table']}"
    recent = _bounds(spec, "x", f"DATE_SUB(CURRENT_DATE(), INTERVAL {RECOMPUTE_DAYS} DAY)", None,
                     _time_type(manifest))
    return "\n".join([
        _quality(manifest, "run", "(SELECT COUNT(*) FROM _attr_paths)", "v_rows", "'ok'",
                 "CONCAT(IF(v_full, 'Whole history computed since ', 'Conversions recomputed since '),"
                 " CAST(v_from AS STRING))"),
        f"SET v_max = (SELECT MAX(DATE(x.{spec['columns']['datetime']})) FROM {sessions} x WHERE {recent});",
        _quality(manifest, "freshness", "DATE_DIFF(CURRENT_DATE(), v_max, DAY)", "1",
                 "IF(v_max >= DATE_SUB(CURRENT_DATE(), INTERVAL 1 DAY), 'ok', 'missing')",
                 "IFNULL(CONCAT('Latest day with sessions: ', CAST(v_max AS STRING)),"
                 f" 'No session in the last {RECOMPUTE_DAYS} days')"),
        "SET v_val = (SELECT COUNT(*) FROM _attr_conv c\n"
        "  WHERE NOT EXISTS (SELECT 1 FROM _attr_paths p WHERE p.conversion_id = c.conversion_id));",
        # 5 % is a starting threshold, not a measured one: a conversion sent from a server,
        # or with no visitor identifier, has no session to attach to.
        _quality(manifest, "conversions_without_session", "v_val", "v_rows",
                 "IF(v_val <= 0.05 * v_rows, 'ok', 'inconsistent')",
                 "CONCAT(CAST(CAST(v_val AS INT64) AS STRING), ' of ', CAST(v_rows AS STRING),"
                 " ' conversions have no session of the same visitor or user: no model counts them')"),
        "SET v_val = (SELECT SUM(events - 1) FROM _attr_conv);",
        _quality(manifest, "duplicate_events", "v_val", "v_rows", "IF(v_val = 0, 'ok', 'info')",
                 "CONCAT(CAST(CAST(v_val AS INT64) AS STRING),"
                 " ' repeated conversion events ignored: the first event of each identifier counts')"),
    ])


def procedure(manifest, sheets: dict) -> str:
    manifest, sheet = prepare(manifest, sheets)
    fp = fingerprint(manifest, sheet)
    paths, report = _t(manifest, "paths"), _t(manifest, "report")
    start = dlit(manifest["history_start"])
    cols = [c[0] for c in C.columns(manifest)["paths"] if c[0] != "loaded_at"]
    keys = ("conversion_id", "session_id")
    updates = ", ".join(f"{c} = s.{c}" for c in cols if c not in keys)
    select = f"SELECT {', '.join(cols)} FROM _attr_paths"
    empty = _quality(manifest, "source_empty", "0", "NULL", "'missing'",
                     "CONCAT('No conversion in the source since ', CAST(v_from AS STRING), ': tables left as they were')")
    error = _quality(manifest, "block_error", "NULL", "NULL", "'inconsistent'", "@@error.message")
    return f"""CREATE OR REPLACE PROCEDURE {C.DATASET}.{C.procedure(manifest['name'])}()
BEGIN
  -- Generated by quanti-custom-attribution generate.py {GENERATOR_VERSION}. Do not edit: regenerate.
  DECLARE v_from DATE;
  DECLARE v_max DATE;
  DECLARE v_full BOOL;
  DECLARE v_rows INT64;
  DECLARE v_val FLOAT64;
  {_ddl(manifest, 'quality')};
  {_ddl(manifest, 'manifest')};
  CREATE OR REPLACE TABLE {_t(manifest, 'rules')} AS
  {_rules_sql(manifest, sheet)};
{_indent(_manifest_merge(manifest, sheet, fp), 2)}

  BEGIN
    {_indent(_ddl(manifest, 'paths'), 2).lstrip()};
    -- The whole history when the choices changed since the last successful run, or when
    -- the paths table is empty; the last {RECOMPUTE_DAYS} days otherwise.
    SET v_full = IFNULL((SELECT MAX(applied_fingerprint) FROM {_t(manifest, 'manifest')}) != {lit(fp)}, TRUE)
      OR (SELECT COUNT(*) FROM {paths} WHERE conversion_date >= {start}) = 0;
    SET v_from = IF(v_full, {start},
      GREATEST({start}, DATE_SUB(CURRENT_DATE(), INTERVAL {RECOMPUTE_DAYS} DAY)));

    CREATE OR REPLACE TEMP TABLE _attr_conv AS
{_indent(conversions_query(manifest, sheet, 'v_from', None, paths), 4)};
    CREATE OR REPLACE TEMP TABLE _attr_paths AS
{_indent(paths_query(manifest, sheet, '_attr_conv', 'v_from'), 4)};
    SET v_rows = (SELECT COUNT(*) FROM _attr_conv);

    IF v_rows = 0 THEN
{_indent(empty, 6)}
    ELSE
      IF v_full THEN
        CREATE OR REPLACE TABLE {paths}{_indent(_layout('paths'), 6)} AS
        {select.replace(' FROM', ', CURRENT_TIMESTAMP() AS loaded_at FROM')};
      ELSE
        MERGE {paths} t
        USING ({select}) s
        ON t.conversion_id = s.conversion_id AND t.session_id = s.session_id AND t.conversion_date >= v_from
        WHEN MATCHED THEN UPDATE SET {updates}, loaded_at = CURRENT_TIMESTAMP()
        WHEN NOT MATCHED BY TARGET THEN INSERT ({', '.join(cols)}, loaded_at)
          VALUES ({', '.join('s.' + c for c in cols)}, CURRENT_TIMESTAMP())
        WHEN NOT MATCHED BY SOURCE AND t.conversion_date >= v_from THEN DELETE;
      END IF;

      CREATE OR REPLACE TABLE {report}{_indent(_layout('report'), 4)} AS
{_indent(report_query(manifest, paths), 6)};

      UPDATE {_t(manifest, 'manifest')}
      SET applied_fingerprint = {lit(fp)}, applied_at = CURRENT_TIMESTAMP() WHERE TRUE;
{_indent(_checks(manifest, sheet), 6)}
    END IF;
  EXCEPTION WHEN ERROR THEN
{_indent(error, 4)}
  END;
END
"""
# endregion


# region read-only queries
def preview(manifest, sheets: dict, start: str, end: str, tables: dict = None) -> str:
    """Read-only: what the procedure would count for the conversions of [start, end]."""
    manifest, sheet = prepare(manifest, sheets)
    lo, hi = _period(start, end)
    tables = tables or {}
    conv = conversions_query(manifest, sheet, lo, hi, table=tables.get("conversions", ""))
    paths = paths_query(manifest, sheet, "conv", lo, hi, tables.get("sessions", ""))
    null = "CAST(NULL AS INT64)"
    return (
        f"WITH conv AS (\n{_indent(conv, 2)}\n),\n"
        f"paths AS (\n{_indent(paths, 2)}\n)\n"
        f"SELECT 'check' AS section, 'conversions' AS item, {null} AS window_days,\n"
        f"  COUNT(*) AS conversions, SUM(conversion_value) AS conversion_value, {null} AS sessions\nFROM conv\n"
        "UNION ALL\n"
        f"SELECT 'check', 'conversions_without_session', {null}, COUNT(*), SUM(conversion_value), {null}\n"
        "FROM conv WHERE conversion_id NOT IN (SELECT conversion_id FROM paths)\n"
        "UNION ALL\n"
        f"SELECT 'check', 'repeated_events_ignored', {null}, IFNULL(SUM(events - 1), 0), CAST(NULL AS NUMERIC), {null}\n"
        "FROM conv\n"
        "UNION ALL\n"
        "SELECT 'model', model, window_days, COUNT(*), SUM(conversion_value), SUM(sessions)\n"
        "FROM (\n"
        "  SELECT m.model, m.window_days, p.conversion_id, ANY_VALUE(p.conversion_value) AS conversion_value,\n"
        "    COUNT(*) AS sessions\n"
        f"  FROM paths p, {_model_structs(manifest, 'p')} m\n"
        "  WHERE m.hit\n  GROUP BY m.model, m.window_days, p.conversion_id\n"
        ")\nGROUP BY model, window_days\n"
        "ORDER BY section, item, window_days\nLIMIT 100\n"
    )


def channels(manifest, sheets: dict, start: str, end: str, tables: dict = None) -> str:
    """Read-only: sessions of [start, end] per channel, source and medium."""
    manifest, sheet = prepare(manifest, sheets)
    lo, hi = _period(start, end)
    sessions = sessions_query(manifest, sheet, lo, hi, (tables or {}).get("sessions", ""))
    return (
        "SELECT channel, is_direct, source, medium, COUNT(*) AS sessions\n"
        f"FROM (\n{_indent(sessions, 2)}\n)\n"
        "GROUP BY channel, is_direct, source, medium\nORDER BY sessions DESC, channel, source, medium\nLIMIT 300\n"
    )


def types(manifest, sheets: dict, start: str, end: str, tables: dict = None) -> str:
    """Read-only: every conversion type of [start, end], whatever the manifest keeps, with
    its conversions and whether the manifest counts it. What the user picks types from."""
    manifest, sheet = prepare(manifest, sheets)
    lo, hi = _period(start, end)
    kept = manifest["conversion_types"]
    every = dict(manifest, conversion_types=[])
    conv = conversions_query(every, sheet, lo, hi, table=(tables or {}).get("conversions", ""))
    counted = (f"LOGICAL_OR(IFNULL(conversion_type IN ({', '.join(lit(t) for t in kept)}), FALSE))"
               if kept else "TRUE")
    return (
        "SELECT conversion_type, COUNT(*) AS conversions, SUM(conversion_value) AS conversion_value,\n"
        f"  SUM(events - 1) AS repeated_events, {counted} AS counted\n"
        f"FROM (\n{_indent(conv, 2)}\n)\n"
        "GROUP BY conversion_type\nORDER BY conversions DESC, conversion_type\nLIMIT 200\n"
    )


def plan(manifest, sheets: dict) -> dict:
    """What the set will be, as facts: source, procedure, choices in plain words, and the
    model of each table. The page shown to the user before the preview is drawn from this
    and from nothing else, so it cannot name a table or a column the procedure will not write."""
    manifest, sheet = prepare(manifest, sheets)
    dataset = manifest["source"]["dataset"]
    cols = C.columns(manifest)
    return {
        "name": manifest["name"],
        "generator_version": GENERATOR_VERSION,
        "source": {
            "connector": sheet["sku"],
            "sessions_table": f"{dataset}.{sheet['sessions']['table']}",
            "conversions_table": f"{dataset}.{sheet['conversions']['table']}",
        },
        "procedure": {
            "name": f"{C.DATASET}.{C.procedure(manifest['name'])}",
            "schedule": "Every day, run by Quanti (connector Aggregation Views), 1 hour after the project's last connector",
            "first_run": f"Reads the conversions since {manifest['history_start']} and the sessions of the "
                         f"{manifest['lookback_days']} days before them, once",
            "daily_run": f"Recomputes the conversions of the last {RECOMPUTE_DAYS} days",
            "after_a_change": "The whole history is computed again at the next run",
        },
        "choices": [{"rule_type": t, "name": name, "label": label}
                    for t, _, name, _, label in rules_rows(manifest, sheet)],
        "models": [{"key": C.model_key(m), "model": m["model"], "window_days": m.get("window_days"),
                    "column": C.flag(m), "keeps": C.model_doc(m), "is_additive": C.MODELS[m["model"]][1]}
                   for m in manifest["models"]],
        "tables": [{
            "table": f"{C.DATASET}.{C.table(manifest['name'], suffix)}",
            "role": C.DESCRIPTION[suffix],
            "grain": C.GRAIN[suffix],
            "written": C.WRITTEN[suffix],
            "partition": C.PARTITION.get(suffix),
            "to_query": suffix == "report",
            "columns": [{"name": n, "type": t, "description": d} for n, t, d, _ in cols[suffix]],
        } for suffix in C.SUFFIXES],
        "not_included": [
            "No consent filter: every visitor is included",
            "No analytics source other than the Quanti tag",
            "No spend, ROI, post-view, data-driven model or cross-device matching",
        ],
    }


def _period(start: str, end: str) -> tuple:
    lo, hi = dlit(start), dlit(end)
    if start > end:
        raise ManifestError("the period ends before it starts")
    return lo, hi


def rebuild_query(name: str) -> str:
    if not isinstance(name, str) or not _NAME.match(name):
        raise ManifestError("name must be 1 to 30 lowercase letters, digits or _, starting with a letter")
    return f"SELECT manifest FROM {C.DATASET}.{C.table(name, 'manifest')}\n"
# endregion


def _indent(text: str, n: int) -> str:
    pad = " " * n
    return "\n".join(pad + line if line else line for line in text.split("\n"))


def main() -> None:
    here = os.path.dirname(os.path.abspath(__file__))
    try:
        if sys.argv[1:2] == ["--rebuild-query"]:
            if len(sys.argv) != 3:
                sys.exit("usage: generate.py --rebuild-query NAME")
            sys.stdout.write(rebuild_query(sys.argv[2]))
            return
        ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
        ap.add_argument("manifest")
        ap.add_argument("--out", required=True)
        ap.add_argument("--sheets", default=os.path.join(here, "..", "sources"))
        mode = ap.add_mutually_exclusive_group()
        mode.add_argument("--preview", nargs=2, metavar=("START", "END"))
        mode.add_argument("--channels", nargs=2, metavar=("START", "END"))
        mode.add_argument("--types", nargs=2, metavar=("START", "END"))
        mode.add_argument("--plan", action="store_true")
        args = ap.parse_args()
        with open(args.manifest, encoding="utf-8") as f:
            manifest = json.load(f)
        sheets = load_sheets(args.sheets)
        if args.preview:
            files = {"preview.sql": preview(manifest, sheets, *args.preview)}
        elif args.channels:
            files = {"channels.sql": channels(manifest, sheets, *args.channels)}
        elif args.types:
            files = {"types.sql": types(manifest, sheets, *args.types)}
        elif args.plan:
            files = {"plan.json": json.dumps(plan(manifest, sheets), indent=2, ensure_ascii=False) + "\n"}
        else:
            files = {"procedure.sql": procedure(manifest, sheets),
                     "outputs.json": json.dumps(C.outputs(prepare(manifest, sheets)[0]), indent=2) + "\n"}
    except ManifestError as e:
        sys.exit(f"manifest error: {e}")
    os.makedirs(args.out, exist_ok=True)
    for name, content in files.items():
        path = os.path.join(args.out, name)
        with open(path, "w", encoding="utf-8") as f:
            f.write(content)
        print(path)


if __name__ == "__main__":
    main()
