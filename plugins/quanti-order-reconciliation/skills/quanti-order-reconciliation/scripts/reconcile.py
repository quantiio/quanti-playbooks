#!/usr/bin/env python3
"""SQL of the order reconciliation: the orders of the back office against the transactions
measured by GA4, order by order. Read only. Same parameters, same output.

    python3 reconcile.py sql match    params.json --start 2026-11-16 --end 2026-12-15 --candidates id_order,reference
    python3 reconcile.py sql coverage params.json --start ... --end ...
    python3 reconcile.py sql daily    params.json --start ... --end ...
    python3 reconcile.py sql missing  params.json --start ... --end ...
    python3 reconcile.py sql amounts  params.json --start ... --end ...
    python3 reconcile.py sql daily    params.json --last 30      # relative: the saved daily check

Days are order days, in the time zone of the GA4 property. An order is matched when its
identifier appears in GA4 within a few days around the window (a purchase near midnight,
a late hit): the identifiers are compared, never the days.

params.json (written with the user at the `ids` step):

    {
      "timezone": "Europe/Paris",                 # time zone of the GA4 property
      "analytics": {
        "dataset": "ga4", "table": "transactions_report",
        "accounts": ["123456789"],                # values of _quanti_ad_account; [] = all
        "columns": {"date": "date", "transaction_id": "transaction_id",
                    "revenue": "purchase_revenue"},   # revenue: "" when the table has none
        "date_type": "DATE", "partition_column": "_quanti_date", "partition_type": "DATE"
      },
      "orders": {
        "dataset": "shop", "table": "orders",
        "columns": {"order_id": "id", "created_at": "created_at", "amount": "total"},  # amount: "" = none
        "created_type": "TIMESTAMP",              # DATETIME needs datetime_zone
        "datetime_zone": "",                      # zone a DATETIME is written in
        "partition_column": "_quanti_date", "partition_type": "DATE",   # "" = not partitioned
        "valid": {"column": "status", "values": ["paid"]},             # null = every order counts
        "breakdowns": ["payment_method", "country"]                    # 3 at most
      },
      "thresholds": {"low_coverage_ratio": 0.8, "min_orders": 10, "over_ratio": 1.5,
                     "amount_tolerance": 0.02}
    }

The SQL is never edited by hand: change the parameters and regenerate.
"""
import argparse
import datetime as dt
import json
import re
import sys

GENERATOR_VERSION = "0.1.0"
ACCOUNT_COLUMN = "_quanti_ad_account"  # set by Quanti on every table: the account of the row
IDENT = re.compile(r"^[A-Za-z0-9_]+$")
SAFE_LITERAL = re.compile(r"^[^'\n\r\\]*$")
TIMEZONE = re.compile(r"^(UTC|[A-Za-z_]+(/[A-Za-z0-9_+-]+){1,2})$")
TYPES = ("DATE", "DATETIME", "TIMESTAMP")
MARGIN_DAYS = 3        # days of GA4 read around the window to find an order's transaction
MAX_DAYS = 366
MAX_BREAKDOWNS = 3
GA4_PLACEHOLDERS = ("", "(not set)", "(not provided)")
DEFAULT_THRESHOLDS = {"low_coverage_ratio": 0.8, "min_orders": 10, "over_ratio": 1.5,
                      "amount_tolerance": 0.02}
VERDICTS = ("no data", "no orders", "no ga4", "low volume", "low coverage", "ok")
AMOUNT_VERDICTS = ("same", "ga4 lower", "ga4 higher")


class ParamError(ValueError):
    pass


def _q(s):
    return "'" + str(s) + "'"


def _num(x):
    x = float(x)
    return str(int(x)) if x == int(x) else repr(x)


def _ident(value, where, required=True):
    value = str(value or "")
    if not value and not required:
        return ""
    if not IDENT.match(value):
        raise ParamError(f"{where} must be a column or table name (letters, digits, _), "
                         "read with get_table_schema")
    return value


def _type(value, where):
    if value not in TYPES:
        raise ParamError(f"{where} must be DATE, DATETIME or TIMESTAMP: read it with "
                         "get_table_schema, never assume it")
    return value


def _literals(values, where):
    out = []
    for v in values or []:
        if not str(v) or not SAFE_LITERAL.match(str(v)):
            raise ParamError(f"{where}: invalid value {v!r}")
        out.append(str(v))
    return sorted(set(out))


def _zone(value, where):
    value = str(value or "")
    if not TIMEZONE.match(value):
        raise ParamError(f"{where} must be a time zone such as Europe/Paris or UTC")
    return value


# #region load_params
def load_params(raw):
    """Validate and return the canonical parameters: same meaning, same dict."""
    if not isinstance(raw, dict):
        raise ParamError("params must be a JSON object")
    return {
        "timezone": _zone(raw.get("timezone"), "timezone"),
        "analytics": _load_analytics(raw.get("analytics") or {}),
        "orders": _load_orders(raw.get("orders") or {}),
        "thresholds": _load_thresholds(raw.get("thresholds") or {}),
    }


def _load_analytics(a):
    w = "analytics"
    cols = a.get("columns") or {}
    return {
        "dataset": _ident(a.get("dataset"), f"{w}.dataset"),
        "table": _ident(a.get("table"), f"{w}.table"),
        "accounts": _literals(a.get("accounts"), f"{w}.accounts"),
        "columns": {"date": _ident(cols.get("date"), f"{w}.columns.date"),
                    "transaction_id": _ident(cols.get("transaction_id"), f"{w}.columns.transaction_id"),
                    "revenue": _ident(cols.get("revenue"), f"{w}.columns.revenue", required=False)},
        "date_type": _type(a.get("date_type"), f"{w}.date_type"),
        "partition_column": _ident(a.get("partition_column"), f"{w}.partition_column"),
        "partition_type": _type(a.get("partition_type"), f"{w}.partition_type"),
    }


def _load_orders(o):
    w = "orders"
    cols = o.get("columns") or {}
    out = {
        "dataset": _ident(o.get("dataset"), f"{w}.dataset"),
        "table": _ident(o.get("table"), f"{w}.table"),
        "columns": {"order_id": _ident(cols.get("order_id"), f"{w}.columns.order_id", required=False),
                    "created_at": _ident(cols.get("created_at"), f"{w}.columns.created_at"),
                    "amount": _ident(cols.get("amount"), f"{w}.columns.amount", required=False)},
        "created_type": _type(o.get("created_type"), f"{w}.created_type"),
        "datetime_zone": "",
        "partition_column": _ident(o.get("partition_column"), f"{w}.partition_column", required=False),
        "partition_type": None,
        "valid": None,
        "breakdowns": [],
    }
    if out["created_type"] == "DATETIME":
        out["datetime_zone"] = _zone(o.get("datetime_zone"), f"{w}.datetime_zone (the zone the "
                                     "DATETIME is written in: ask the user or the shop settings)")
    if out["partition_column"]:
        out["partition_type"] = _type(o.get("partition_type"), f"{w}.partition_type")
    valid = o.get("valid")
    if valid:
        values = _literals(valid.get("values"), f"{w}.valid.values")
        if not values:
            raise ParamError(f"{w}.valid.values: at least one value, or valid: null")
        out["valid"] = {"column": _ident(valid.get("column"), f"{w}.valid.column"), "values": values}
    bds = [_ident(b, f"{w}.breakdowns") for b in (o.get("breakdowns") or [])]
    if len(bds) > MAX_BREAKDOWNS or len(set(bds)) != len(bds):
        raise ParamError(f"{w}.breakdowns: {MAX_BREAKDOWNS} different columns at most")
    out["breakdowns"] = bds
    return out


def _load_thresholds(given):
    th = dict(DEFAULT_THRESHOLDS)
    th.update(given)
    try:
        th = {k: float(th[k]) for k in DEFAULT_THRESHOLDS}
    except (TypeError, ValueError):
        raise ParamError("thresholds must be numbers") from None
    if not 0 < th["low_coverage_ratio"] < 1:
        raise ParamError("thresholds.low_coverage_ratio must be between 0 and 1")
    if th["min_orders"] < 1:
        raise ParamError("thresholds.min_orders must be at least 1")
    if th["over_ratio"] <= 1:
        raise ParamError("thresholds.over_ratio must be above 1 (1.5 = half again the overall rate)")
    if not 0 <= th["amount_tolerance"] < 1:
        raise ParamError("thresholds.amount_tolerance must be between 0 and 1")
    return th
# #endregion


# #region window
class Window:
    """First and last order day, as SQL DATE expressions: fixed dates, or days before today
    in the property's time zone (the saved daily check)."""

    def __init__(self, first, last):
        self.first, self.last = first, last

    def shifted(self, before, after):
        return Window(_sub(self.first, before), _sub(self.last, -after))


def _sub(expr, days):
    if days == 0:
        return expr
    fn = "DATE_SUB" if days > 0 else "DATE_ADD"
    return f"{fn}({expr}, INTERVAL {abs(days)} DAY)"


def window(p, start=None, end=None, last=None):
    if last is not None:
        if start or end:
            raise ParamError("give --last, or --start and --end, not both")
        if not 1 <= int(last) <= MAX_DAYS:
            raise ParamError(f"--last must be between 1 and {MAX_DAYS}")
        today = f"CURRENT_DATE({_q(p['timezone'])})"
        return Window(_sub(today, int(last)), _sub(today, 1))
    try:
        a, b = dt.date.fromisoformat(str(start)), dt.date.fromisoformat(str(end))
    except ValueError:
        raise ParamError("--start and --end must be dates YYYY-MM-DD") from None
    if b < a or (b - a).days + 1 > MAX_DAYS:
        raise ParamError(f"--end must follow --start, {MAX_DAYS} days at most")
    return Window(f"DATE {_q(a.isoformat())}", f"DATE {_q(b.isoformat())}")
# #endregion


# #region sources
def _table(src):
    """Quoted: a table may be named after a reserved word (PrestaShop's `order`)."""
    return f"`{src['dataset']}.{src['table']}`"


def _norm_id(expr):
    """Identifiers compared as text, trimmed, without the '#' Shopify puts in front."""
    return f"REGEXP_REPLACE(TRIM(CAST({expr} AS STRING)), r'^#', '')"


def _partition(col, typ, w, upper=True):
    """Partition filter typed like the column (BigQuery refuses DATE against TIMESTAMP, and a
    function around the column loses the pruning)."""
    cond = f"{col} >= {typ}({w.first})"
    if upper:
        cond += f" AND {col} < {typ}({_sub(w.last, -1)})"
    return cond


def ga4_rows(p, w):
    """One row per GA4 transaction id: first day seen, revenue summed. Read a few days
    around the window."""
    a = p["analytics"]
    c = a["columns"]
    g = w.shifted(MARGIN_DAYS, MARGIN_DAYS)
    day = c["date"] if a["date_type"] == "DATE" else f"DATE({c['date']})"
    revenue = f"SUM(CAST({c['revenue']} AS FLOAT64))" if c["revenue"] else "CAST(NULL AS FLOAT64)"
    accounts = ""
    if a["accounts"]:
        accounts = f"\n    AND {ACCOUNT_COLUMN} IN ({', '.join(_q(x) for x in a['accounts'])})"
    excluded = ", ".join(_q(x) for x in GA4_PLACEHOLDERS)
    return f"""  SELECT {_norm_id(c['transaction_id'])} AS id, MIN({day}) AS ga4_day,
    {revenue} AS ga4_revenue
  FROM {_table(a)}
  WHERE {_partition(a['partition_column'], a['partition_type'], g)}
    AND {day} BETWEEN {g.first} AND {g.last}
    AND IFNULL(TRIM(CAST({c['transaction_id']} AS STRING)), '') NOT IN ({excluded}){accounts}
  GROUP BY 1"""


def order_day(p):
    o = p["orders"]
    col, tz = o["columns"]["created_at"], _q(p["timezone"])
    if o["created_type"] == "DATE":
        return col
    if o["created_type"] == "TIMESTAMP":
        return f"DATE({col}, {tz})"
    return f"DATE(TIMESTAMP({col}, {_q(o['datetime_zone'])}), {tz})"


def order_rows(p, w, id_expr=None, margin=0):
    """Orders created in the window (plus margin), with their day in the property's time
    zone. The partition filter has no upper bound: a row is loaded or updated after the
    order is created, never before."""
    o = p["orders"]
    rw = w.shifted(margin, margin)
    where = [f"{order_day(p)} BETWEEN {rw.first} AND {rw.last}"]
    if o["partition_column"]:
        where.insert(0, _partition(o["partition_column"], o["partition_type"], rw.shifted(1, 0), upper=False))
    valid = "TRUE"
    if o["valid"]:
        values = ", ".join(_q(v) for v in o["valid"]["values"])
        valid = f"IFNULL(CAST({o['valid']['column']} AS STRING), '') IN ({values})"
    extra = ""
    if o["columns"]["amount"]:
        extra += f", CAST({o['columns']['amount']} AS FLOAT64) AS amount"
    for i, b in enumerate(o["breakdowns"]):
        extra += f", IFNULL(CAST({b} AS STRING), '(empty)') AS b{i}"
    ident = id_expr or _norm_id(o["columns"]["order_id"])
    return f"""  SELECT {ident} AS id, {order_day(p)} AS day, {valid} AS valid{extra}
  FROM {_table(o)}
  WHERE {' AND '.join(where)}"""


def _need_order_id(p):
    if not p["orders"]["columns"]["order_id"]:
        raise ParamError("orders.columns.order_id is required: choose it with the `match` query")
# #endregion


# #region queries
def q_match(p, w, candidates=None, **_):
    """For each candidate column of the orders, how many GA4 transaction ids it matches. The
    identifier is chosen on these figures, never guessed."""
    cands = [_ident(c, "--candidates") for c in (candidates or [])]
    if not cands:
        raise ParamError("--candidates: the order columns that could hold the id GA4 receives")
    o = p["orders"]
    unions = "\n  UNION ALL\n".join(
        f"  SELECT {_q(c)} AS candidate, {_norm_id(c)} AS id FROM {_table(o)} t\n"
        f"  WHERE {order_day(p)} BETWEEN {w.shifted(MARGIN_DAYS, MARGIN_DAYS).first} "
        f"AND {w.shifted(MARGIN_DAYS, MARGIN_DAYS).last}"
        + (f"\n    AND {_partition(o['partition_column'], o['partition_type'], w.shifted(MARGIN_DAYS + 1, 0), upper=False)}"
           if o["partition_column"] else "")
        for c in cands)
    return f"""WITH ga4 AS (
{ga4_rows(p, w)}
),
g AS (SELECT id FROM ga4 WHERE ga4_day BETWEEN {w.first} AND {w.last}),
cand AS (
{unions}
),
tot AS (SELECT COUNT(*) AS n, ARRAY_AGG(DISTINCT {_shape('id')} IGNORE NULLS ORDER BY {_shape('id')} LIMIT 3) AS shapes FROM g)
SELECT c.candidate, ANY_VALUE(tot.n) AS ga4_transactions, COUNT(DISTINCT g.id) AS matched,
  ROUND(100 * SAFE_DIVIDE(COUNT(DISTINCT g.id), ANY_VALUE(tot.n)), 1) AS matched_pct,
  ARRAY_TO_STRING(ANY_VALUE(tot.shapes), ' ') AS ga4_id_shapes,
  ARRAY_TO_STRING(ARRAY_AGG(DISTINCT {_shape('c.id')} IGNORE NULLS ORDER BY {_shape('c.id')} LIMIT 3), ' ') AS candidate_shapes
FROM (SELECT DISTINCT candidate, id FROM cand) c
CROSS JOIN tot
LEFT JOIN g ON g.id = c.id
GROUP BY c.candidate
ORDER BY matched DESC, c.candidate"""


def _shape(expr):
    """The form of an identifier without its value: digits become 9, letters A."""
    return f"REGEXP_REPLACE(REGEXP_REPLACE({expr}, r'[0-9]', '9'), r'[A-Za-z]', 'A')"


def q_coverage(p, w, **_):
    """One row per source: rows, distinct ids, days, first and last day. Read before any
    figure: an order table with more rows than ids is not one row per order."""
    _need_order_id(p)
    return f"""WITH ga4 AS (
{ga4_rows(p, w)}
),
ord AS (
{order_rows(p, w)}
)
SELECT 'ga4' AS source, CAST(NULL AS INT64) AS rows_read, COUNT(DISTINCT id) AS distinct_ids,
  COUNT(DISTINCT ga4_day) AS days_with_data, DATE_DIFF({w.last}, {w.first}, DAY) + 1 AS period_days,
  MIN(ga4_day) AS first_day, MAX(ga4_day) AS last_day, CAST(NULL AS INT64) AS valid_orders,
  COUNTIF(ga4_revenue IS NOT NULL) AS with_amount
FROM ga4 WHERE ga4_day BETWEEN {w.first} AND {w.last}
UNION ALL
SELECT 'orders', COUNT(*), COUNT(DISTINCT id), COUNT(DISTINCT day),
  DATE_DIFF({w.last}, {w.first}, DAY) + 1, MIN(day), MAX(day), COUNTIF(valid),
  {"COUNTIF(amount IS NOT NULL)" if p["orders"]["columns"]["amount"] else "CAST(NULL AS INT64)"}
FROM ord
ORDER BY source"""


def _matched_orders(p, w):
    return f"""ga4 AS (
{ga4_rows(p, w)}
),
ord AS (
{order_rows(p, w)}
),
o AS (
  SELECT o.*, g.id IS NOT NULL AS seen, g.ga4_revenue
  FROM (SELECT * FROM ord WHERE valid
        QUALIFY ROW_NUMBER() OVER (PARTITION BY id ORDER BY day) = 1) o
  LEFT JOIN ga4 g ON g.id = o.id
)"""


def q_daily(p, w, **_):
    """The deliverable by day: valid orders, seen by GA4, coverage, GA4 transactions that no
    order explains, and a verdict from a closed list."""
    _need_order_id(p)
    th = p["thresholds"]
    mn = _num(th["min_orders"])
    return f"""WITH {_matched_orders(p, w)},
all_ids AS (
{order_rows(p, w, margin=MARGIN_DAYS)}
),
days AS (
  SELECT day FROM UNNEST(GENERATE_DATE_ARRAY({w.first}, {w.last})) day
),
by_order AS (
  SELECT day, COUNT(*) AS valid_orders, COUNTIF(seen) AS seen_by_ga4 FROM o GROUP BY day
),
by_ga4 AS (
  SELECT g.ga4_day AS day, COUNT(*) AS ga4_only
  FROM ga4 g
  LEFT JOIN (SELECT DISTINCT id FROM all_ids) k ON k.id = g.id
  WHERE k.id IS NULL
  GROUP BY 1
),
d AS (
  SELECT x.day, IFNULL(a.valid_orders, 0) AS valid_orders, IFNULL(a.seen_by_ga4, 0) AS seen_by_ga4,
    IFNULL(b.ga4_only, 0) AS ga4_only
  FROM days x
  LEFT JOIN by_order a ON a.day = x.day
  LEFT JOIN by_ga4 b ON b.day = x.day
),
r AS (
  SELECT *, SAFE_DIVIDE(seen_by_ga4, valid_orders) AS coverage FROM d
),
m AS (
  SELECT APPROX_QUANTILES(coverage, 2)[OFFSET(1)] AS median_coverage
  FROM r WHERE valid_orders >= {mn}
)
SELECT r.day, r.valid_orders, r.seen_by_ga4, ROUND(100 * r.coverage, 1) AS coverage_pct,
  ROUND(100 * m.median_coverage, 1) AS median_coverage_pct, r.ga4_only,
  CASE
    WHEN r.valid_orders = 0 AND r.ga4_only = 0 THEN 'no data'
    WHEN r.valid_orders = 0 THEN 'no orders'
    WHEN r.valid_orders >= {mn} AND r.seen_by_ga4 = 0 THEN 'no ga4'
    WHEN r.valid_orders < {mn} THEN 'low volume'
    WHEN r.coverage < {_num(th['low_coverage_ratio'])} * m.median_coverage THEN 'low coverage'
    ELSE 'ok' END AS verdict
FROM r CROSS JOIN m
ORDER BY r.day"""


def q_missing(p, w, **_):
    """What the orders GA4 did not see have in common: for each breakdown column, each value's
    missing rate against the overall one. A value stands out when its rate is over_ratio times
    the overall rate, on at least min_orders orders (a rate on 3 orders says nothing)."""
    _need_order_id(p)
    bds = p["orders"]["breakdowns"]
    if not bds:
        raise ParamError("orders.breakdowns: at least one column to describe the missing orders")
    parts = "\n  UNION ALL\n".join(
        f"  SELECT {_q(b)} AS breakdown, b{i} AS value, COUNT(*) AS orders, COUNTIF(NOT seen) AS missing\n"
        f"  FROM o GROUP BY 2"
        for i, b in enumerate(bds))
    th = p["thresholds"]
    return f"""WITH {_matched_orders(p, w)},
t AS (SELECT COUNT(*) AS orders, COUNTIF(NOT seen) AS missing FROM o),
b AS (
{parts}
),
s AS (
  SELECT b.*, SAFE_DIVIDE(b.missing, b.orders) AS rate, SAFE_DIVIDE(t.missing, t.orders) AS overall_rate
  FROM b CROSS JOIN t
)
SELECT breakdown, value, orders, missing,
  ROUND(100 * rate, 1) AS missing_pct, ROUND(100 * overall_rate, 1) AS overall_missing_pct,
  orders >= {_num(th['min_orders'])} AND rate >= {_num(th['over_ratio'])} * overall_rate AND overall_rate > 0 AS stands_out
FROM s
QUALIFY ROW_NUMBER() OVER (PARTITION BY breakdown ORDER BY missing DESC, value) <= 10
ORDER BY breakdown, missing DESC, value"""


def q_amounts(p, w, **_):
    """For the orders GA4 saw: is the amount the same? Counts and totals by verdict."""
    _need_order_id(p)
    if not p["orders"]["columns"]["amount"] or not p["analytics"]["columns"]["revenue"]:
        raise ParamError("amounts needs orders.columns.amount and analytics.columns.revenue")
    tol = _num(p["thresholds"]["amount_tolerance"])
    return f"""WITH {_matched_orders(p, w)}
SELECT
  CASE
    WHEN ABS(SAFE_DIVIDE(ga4_revenue - amount, amount)) <= {tol} THEN 'same'
    WHEN ga4_revenue < amount THEN 'ga4 lower'
    ELSE 'ga4 higher' END AS verdict,
  COUNT(*) AS orders, ROUND(SUM(amount), 2) AS order_amount, ROUND(SUM(ga4_revenue), 2) AS ga4_revenue,
  ROUND(100 * SAFE_DIVIDE(SUM(ga4_revenue) - SUM(amount), SUM(amount)), 1) AS gap_pct
FROM o
WHERE seen AND amount IS NOT NULL AND amount != 0 AND ga4_revenue IS NOT NULL
GROUP BY 1
ORDER BY 1"""
# #endregion


QUERIES = {"match": q_match, "coverage": q_coverage, "daily": q_daily, "missing": q_missing,
           "amounts": q_amounts}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("sql")
    s.add_argument("query", choices=sorted(QUERIES))
    s.add_argument("params")
    s.add_argument("--start")
    s.add_argument("--end")
    s.add_argument("--last", type=int)
    s.add_argument("--candidates", default="")
    a = ap.parse_args(argv)
    try:
        with open(a.params, encoding="utf-8") as f:
            p = load_params(json.load(f))
        w = window(p, a.start, a.end, a.last)
        cands = [c.strip() for c in a.candidates.split(",") if c.strip()]
        print(QUERIES[a.query](p, w, candidates=cands))
    except ParamError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
