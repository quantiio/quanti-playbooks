#!/usr/bin/env python3
"""SQL of the weekly (or monthly) performance report. Same parameters, same output.

    python3 weekly.py sql unmapped params.json --start 2026-12-14 [--period week|month]
    python3 weekly.py sql preview  params.json --start 2026-12-14 [--period week|month]
    python3 weekly.py sql coverage params.json --start 2026-12-14 [--period week|month] [--built]
    python3 weekly.py sql report   params.json --start 2026-12-14 [--period week|month]
    python3 weekly.py create params.json --out out/
        out/procedure.sql   for create_aggregation_view
        out/outputs.json    its `outputs` argument
    python3 weekly.py rebuild-query
        a read-only SELECT: the parameters of the report in place

A period starts on a Monday (week) or on the 1st (month). It is compared with the period
before and with the same period one year before (52 weeks before for a week).

params.json (built with the user at the `channels` step):

    {
      "ga4_sources": [                          # one per GA4 table, or per property of a table
        {"label": "site_fr", "dataset": "prod_ga4", "table": "session_acquisition_report",
         "accounts": ["123456789"],             # values of _quanti_ad_account; [] = all
         "columns": {"date": "date", "source_medium": "session_source_medium",
                     "campaign": "session_campaign_name", "sessions": "sessions",
                     "conversions": "ecommerce_purchases", "revenue": "purchase_revenue"},
         "date_type": "DATE", "partition_column": "_quanti_date", "partition_type": "DATE"}
      ],
      "history_start": "2024-01-01",
      "spend_column": "spend",                  # or "spend_converted"
      "channels": [                             # first match wins, in this order
        {"name": "Google Ads - Brand",
         "ads":  {"connector": "googleads", "account_ids": [], "campaign_regex": "(?i)brand"},
         "site": {"source_medium_regex": "^google / cpc$", "campaign_regex": "(?i)brand",
                  "sources": []}},                # labels of ga4_sources; [] = all
        {"name": "SEO", "site": {"source_medium_regex": "/ organic$"}}
      ],
      "thresholds": {"stable_band": 0.10, "min_spend": 50, "min_sessions": 100,
                     "value_ratio_low": 0.5, "value_ratio_high": 2.0}
    }

The SQL is never edited by hand: change the parameters and regenerate.
"""
import argparse
import calendar
import datetime as dt
import json
import os
import re
import sys

GENERATOR_VERSION = "0.1.0"
DATASET = "quanti_agg"
PROCEDURE = f"{DATASET}.llm_weekly"
CHANNELS = f"{DATASET}.llm_weekly_channels"
MANIFEST = f"{DATASET}.llm_weekly_manifest"
ADS_REPORT = f"{DATASET}.llm_agg_ads_report"
UNMAPPED = "Unmapped"
TOTAL = "Total"

IDENT = re.compile(r"^[A-Za-z0-9_]+$")
CONNECTOR = re.compile(r"^[A-Za-z0-9_-]+$")
SAFE_LITERAL = re.compile(r"^[^'\n\r]*$")
# BigQuery regexes are RE2: no lookaround, no backreference.
NOT_RE2 = re.compile(r"\(\?[=!<]|\\[1-9]")
PARTITION_TYPES = ("DATE", "DATETIME", "TIMESTAMP")
SPEND_COLUMNS = {"spend": "platform_purchase_value", "spend_converted": "platform_purchase_value_converted"}
ACCOUNT_COLUMN = "_quanti_ad_account"  # set by Quanti on every table: the account of the row
GA4_COLUMNS = ("date", "source_medium", "campaign", "sessions", "conversions", "revenue")
DEFAULT_THRESHOLDS = {"stable_band": 0.10, "min_spend": 50, "min_sessions": 100,
                      "value_ratio_low": 0.5, "value_ratio_high": 2.0}
VERDICTS = ("check", "low volume", "no comparison", "up", "down", "stable")

# Columns of the tables the procedure writes: (name, type, description, is_metric).
CHANNEL_COLUMNS = [
    ("date", "DATE", "Day", False),
    ("channel", "STRING", "Channel, from the channel rules of llm_weekly_manifest; Unmapped when no rule matches", False),
    ("currency", "STRING", "Currency of the ad account (ad rows only)", False),
    ("spend", "FLOAT64", "Spend, in the ad account's currency", True),
    ("spend_converted", "FLOAT64", "Spend in the reporting currency of the ad tables, when they convert", True),
    ("clicks", "FLOAT64", "Clicks reported by the ad platforms", True),
    ("impressions", "FLOAT64", "Impressions reported by the ad platforms", True),
    ("platform_purchases", "FLOAT64", "Purchases declared by the ad platforms, under their own attribution", True),
    ("platform_purchase_value", "FLOAT64", "Value of the purchases declared by the ad platforms", True),
    ("platform_purchase_value_converted", "FLOAT64", "Same value in the reporting currency of the ad tables", True),
    ("sessions", "FLOAT64", "Sessions measured by GA4", True),
    ("ga4_conversions", "FLOAT64", "GA4 conversions: the metric chosen in the parameters (purchases, or every key event)", True),
    ("ga4_revenue", "FLOAT64", "Revenue measured by GA4: the metric chosen in the parameters", True),
]
MANIFEST_COLUMNS = [
    ("generator_version", "STRING", "Version of the generator that wrote the procedure", False),
    ("params_json", "STRING", "Parameters of the report (sources, channel rules, thresholds), as JSON", False),
    ("built_at", "TIMESTAMP", "Time of the last run", False),
]


class ParamError(ValueError):
    pass


def _q(s):
    return "'" + str(s) + "'"


def _num(x):
    x = float(x)
    return str(int(x)) if x == int(x) else repr(x)


def _regex(value, where):
    if value is None or value == "":
        return None
    value = str(value)
    if not SAFE_LITERAL.match(value) or value.endswith("\\"):
        raise ParamError(f"{where}: a regex cannot contain a quote, a line break or end with a backslash")
    if NOT_RE2.search(value):
        raise ParamError(f"{where}: lookarounds and backreferences are not supported by BigQuery")
    try:
        re.compile(value)
    except re.error as e:
        raise ParamError(f"{where}: invalid regex ({e})") from None
    return value


def _literals(values, where):
    out = []
    for v in values or []:
        if not str(v) or not SAFE_LITERAL.match(str(v)):
            raise ParamError(f"{where}: invalid value {v!r}")
        out.append(str(v))
    return sorted(set(out))


# #region load_params
def load_params(raw):
    """Validate and return the canonical parameters: same meaning, same dict."""
    if not isinstance(raw, dict):
        raise ParamError("params must be a JSON object")
    p = {"ga4_sources": _load_sources(raw.get("ga4_sources") or [])}
    try:
        p["history_start"] = dt.date.fromisoformat(str(raw.get("history_start"))).isoformat()
    except ValueError:
        raise ParamError("history_start must be a date YYYY-MM-DD") from None
    p["spend_column"] = raw.get("spend_column") or "spend"
    if p["spend_column"] not in SPEND_COLUMNS:
        raise ParamError("spend_column must be 'spend' or 'spend_converted'")
    labels = {s["label"] for s in p["ga4_sources"]}
    names = set()
    p["channels"] = []
    for i, ch in enumerate(raw.get("channels") or []):
        out = _load_channel(ch, f"channels[{i}]", labels)
        if out["name"] in names:
            raise ParamError(f"channels[{i}]: channel {out['name']!r} is listed twice")
        names.add(out["name"])
        p["channels"].append(out)
    p["thresholds"] = _load_thresholds(raw.get("thresholds") or {})
    return p


def _load_sources(sources):
    if not sources:
        raise ParamError("ga4_sources: at least one GA4 table is required")
    out, labels = [], set()
    for i, s in enumerate(sources):
        where = f"ga4_sources[{i}]"
        cols = s.get("columns") or {}
        src = {
            "label": str(s.get("label") or ""),
            "dataset": str(s.get("dataset") or ""),
            "table": str(s.get("table") or ""),
            "accounts": _literals(s.get("accounts"), f"{where}.accounts"),
            "columns": {k: str(cols.get(k) or "") for k in GA4_COLUMNS},
            "date_type": s.get("date_type"),
            "partition_column": str(s.get("partition_column") or ""),
            "partition_type": s.get("partition_type"),
        }
        for k in ("label", "dataset", "table", "partition_column"):
            if not IDENT.match(src[k]):
                raise ParamError(f"{where}.{k} must be a name (letters, digits, _)")
        for k, v in src["columns"].items():
            if not IDENT.match(v):
                raise ParamError(f"{where}.columns.{k} is required: the column name in that table, "
                                 "read with get_table_schema")
        for k in ("date_type", "partition_type"):
            if src[k] not in PARTITION_TYPES:
                raise ParamError(f"{where}.{k} must be DATE, DATETIME or TIMESTAMP: read it "
                                 "with get_table_schema, never assume it")
        if src["label"] in labels:
            raise ParamError(f"{where}: label {src['label']} is used twice")
        labels.add(src["label"])
        out.append(src)
    return sorted(out, key=lambda s: s["label"])


def _load_channel(ch, where, labels):
    name = str(ch.get("name") or "")
    if not name or not SAFE_LITERAL.match(name):
        raise ParamError(f"{where}.name is required, without quote")
    if name in (UNMAPPED, TOTAL):
        raise ParamError(f"{where}.name cannot be {UNMAPPED} or {TOTAL}")
    ads, site = ch.get("ads"), ch.get("site")
    if not ads and not site:
        raise ParamError(f"{where}: a channel needs an 'ads' rule, a 'site' rule, or both")
    out = {"name": name}
    if ads:
        connector = str(ads.get("connector") or "")
        if not CONNECTOR.match(connector):
            raise ParamError(f"{where}.ads.connector is required (e.g. googleads)")
        out["ads"] = {"connector": connector,
                      "account_ids": _literals(ads.get("account_ids"), f"{where}.ads.account_ids"),
                      "campaign_regex": _regex(ads.get("campaign_regex"), f"{where}.ads.campaign_regex")}
    if site:
        sm = _regex(site.get("source_medium_regex"), f"{where}.site.source_medium_regex")
        if sm is None:
            raise ParamError(f"{where}.site.source_medium_regex is required")
        listed = _literals(site.get("sources"), f"{where}.site.sources")
        unknown = [d for d in listed if d not in labels]
        if unknown:
            raise ParamError(f"{where}.site.sources: {unknown[0]} is not a label of ga4_sources")
        out["site"] = {"source_medium_regex": sm,
                       "campaign_regex": _regex(site.get("campaign_regex"), f"{where}.site.campaign_regex"),
                       "sources": listed}
    return out


def _load_thresholds(given):
    th = dict(DEFAULT_THRESHOLDS)
    th.update(given)
    try:
        th = {k: float(th[k]) for k in DEFAULT_THRESHOLDS}
    except (TypeError, ValueError):
        raise ParamError("thresholds must be numbers") from None
    if not 0 < th["stable_band"] < 1:
        raise ParamError("thresholds.stable_band must be between 0 and 1 (0.10 = 10 %)")
    if th["min_spend"] < 0 or th["min_sessions"] < 0:
        raise ParamError("thresholds.min_spend and min_sessions cannot be negative")
    if not 0 < th["value_ratio_low"] < 1 < th["value_ratio_high"]:
        raise ParamError("thresholds: value_ratio_low must be below 1 and value_ratio_high above 1")
    return th
# #endregion


# #region periods
def periods(period, start):
    """[(label, first day, last day)] for the period, the one before and one year before."""
    try:
        s = dt.date.fromisoformat(str(start))
    except ValueError:
        raise ParamError("--start must be a date YYYY-MM-DD") from None
    if period == "week":
        if s.weekday() != 0:
            raise ParamError("--start must be a Monday for a week")
        one = dt.timedelta(days=6)
        prev = s - dt.timedelta(days=7)
        ly = s - dt.timedelta(days=364)  # 52 weeks: same weekdays
        return [("current", s, s + one), ("previous", prev, prev + one), ("last_year", ly, ly + one)]
    if period == "month":
        if s.day != 1:
            raise ParamError("--start must be the 1st of a month")

        def last(d):
            return d.replace(day=calendar.monthrange(d.year, d.month)[1])
        prev = (s - dt.timedelta(days=1)).replace(day=1)
        ly = s.replace(year=s.year - 1)
        return [("current", s, last(s)), ("previous", prev, last(prev)), ("last_year", ly, last(ly))]
    raise ParamError("--period must be week or month")
# #endregion


def _date(d):
    return f"DATE {_q(d.isoformat() if isinstance(d, dt.date) else d)}"


# #region channel rules
def ads_case(p, alias="r"):
    """Channel of an ad row of llm_agg_ads_report: the first matching rule."""
    lines = ["CASE"]
    for ch in p["channels"]:
        a = ch.get("ads")
        if not a:
            continue
        conds = [f"{alias}.connector = {_q(a['connector'])}"]
        if a["account_ids"]:
            conds.append(f"{alias}.account_id IN ({', '.join(_q(x) for x in a['account_ids'])})")
        if a["campaign_regex"]:
            conds.append(f"REGEXP_CONTAINS(IFNULL({alias}.campaign_name, ''), r'{a['campaign_regex']}')")
        lines.append(f"    WHEN {' AND '.join(conds)} THEN {_q(ch['name'])}")
    return _close_case(lines)


def _close_case(lines):
    # A CASE without WHEN is refused by BigQuery: no rule yet = every row unmapped.
    if len(lines) == 1:
        return _q(UNMAPPED)
    lines.append(f"    ELSE {_q(UNMAPPED)} END")
    return "\n".join(lines)


def site_case(p, alias="g"):
    """Channel of a GA4 row (source / medium, campaign): the first matching rule."""
    lines = ["CASE"]
    for ch in p["channels"]:
        s = ch.get("site")
        if not s:
            continue
        conds = [f"REGEXP_CONTAINS(IFNULL({alias}.source_medium, ''), r'{s['source_medium_regex']}')"]
        if s["campaign_regex"]:
            conds.append(f"REGEXP_CONTAINS(IFNULL({alias}.campaign, ''), r'{s['campaign_regex']}')")
        if s["sources"]:
            conds.append(f"{alias}.ga4_source IN ({', '.join(_q(x) for x in s['sources'])})")
        lines.append(f"    WHEN {' AND '.join(conds)} THEN {_q(ch['name'])}")
    return _close_case(lines)
# #endregion


# #region sources
def ga4_union(p, first, last=None):
    """Every GA4 source, one shape, with the columns named in the parameters. The partition
    filter has the type of the partition column (it varies by table): BigQuery refuses to
    compare DATE with TIMESTAMP, and a function around the column would lose the pruning.
    The exact days are filtered on the date column."""
    parts = []
    for s in p["ga4_sources"]:
        c = s["columns"]
        t, pc = s["partition_type"], s["partition_column"]
        day = c["date"] if s["date_type"] == "DATE" else f"DATE({c['date']})"
        where = [f"{pc} >= {t}({_q(first.isoformat())})"]
        days = f"{day} >= {_date(first)}"
        if last is not None:
            nxt = (last + dt.timedelta(days=1)).isoformat()
            where.append(f"{pc} < {t}({_q(nxt)})")
            days = f"{day} BETWEEN {_date(first)} AND {_date(last)}"
        accounts = ""
        if s["accounts"]:
            accounts = f"\n    AND {ACCOUNT_COLUMN} IN ({', '.join(_q(a) for a in s['accounts'])})"
        parts.append(f"""  SELECT {_q(s['label'])} AS ga4_source, {day} AS date,
    {c['source_medium']} AS source_medium, {c['campaign']} AS campaign,
    CAST({c['sessions']} AS FLOAT64) AS sessions, CAST({c['conversions']} AS FLOAT64) AS conversions,
    CAST({c['revenue']} AS FLOAT64) AS revenue
  FROM {s['dataset']}.{s['table']}
  WHERE {' AND '.join(where)}
    AND {days}{accounts}""")
    return "\n  UNION ALL\n".join(parts)


def _ads_where(first, last=None):
    if last is None:
        return f"r.date >= {_date(first)}"
    return f"r.date BETWEEN {_date(first)} AND {_date(last)}"
# #endregion


# #region channels_body
def channels_body(p, first, last=None):
    """Day × channel: ad rows and GA4 rows side by side, never joined (an ad row has a
    currency, a GA4 row has none). A channel is the same name on both sides."""
    return f"""WITH ads AS (
  SELECT r.date, {ads_case(p)} AS channel, r.currency,
    SUM(CAST(r.spend AS FLOAT64)) AS spend, SUM(CAST(r.spend_converted AS FLOAT64)) AS spend_converted,
    SUM(CAST(r.clicks AS FLOAT64)) AS clicks, SUM(CAST(r.impressions AS FLOAT64)) AS impressions,
    SUM(CAST(r.purchases AS FLOAT64)) AS platform_purchases,
    SUM(CAST(r.purchase_value AS FLOAT64)) AS platform_purchase_value,
    SUM(CAST(r.purchase_value_converted AS FLOAT64)) AS platform_purchase_value_converted
  FROM {ADS_REPORT} r
  WHERE {_ads_where(first, last)}
  GROUP BY 1, 2, 3
),
ga4 AS (
{ga4_union(p, first, last)}
),
site AS (
  SELECT g.date, {site_case(p)} AS channel,
    SUM(g.sessions) AS sessions, SUM(g.conversions) AS ga4_conversions, SUM(g.revenue) AS ga4_revenue
  FROM ga4 g
  GROUP BY 1, 2
)
SELECT date, channel, currency, spend, spend_converted, clicks, impressions, platform_purchases,
  platform_purchase_value, platform_purchase_value_converted,
  CAST(NULL AS FLOAT64) AS sessions, CAST(NULL AS FLOAT64) AS ga4_conversions,
  CAST(NULL AS FLOAT64) AS ga4_revenue
FROM ads
UNION ALL
SELECT date, channel, CAST(NULL AS STRING), CAST(NULL AS FLOAT64), CAST(NULL AS FLOAT64),
  CAST(NULL AS FLOAT64), CAST(NULL AS FLOAT64), CAST(NULL AS FLOAT64), CAST(NULL AS FLOAT64),
  CAST(NULL AS FLOAT64), sessions, ga4_conversions, ga4_revenue
FROM site"""
# #endregion


def _indent(text, n):
    pad = " " * n
    return "\n".join(pad + line if line else line for line in text.split("\n"))


def _periods_cte(ps):
    rows = [f"SELECT {_q(label)} AS period, {_date(a)} AS d1, {_date(b)} AS d2" for label, a, b in ps]
    return "periods AS (\n  " + "\n  UNION ALL ".join(rows) + "\n)"


# #region queries
def q_unmapped(p, ps, **_):
    """What no rule catches over the current period: GA4 source / medium and campaigns by
    sessions, ad campaigns by spend, 20 of each. With no channel yet, everything."""
    _, a, b = ps[0]
    return f"""WITH ga4 AS (
{ga4_union(p, a, b)}
),
site AS (
  SELECT 'site' AS side, g.ga4_source AS source, g.source_medium AS name, g.campaign AS campaign,
    SUM(g.sessions) AS volume, SUM(g.revenue) AS value
  FROM ga4 g
  WHERE {site_case(p)} = {_q(UNMAPPED)}
  GROUP BY 1, 2, 3, 4
  QUALIFY ROW_NUMBER() OVER (ORDER BY volume DESC, name, campaign) <= 20
),
ads AS (
  SELECT 'ads' AS side, r.connector AS source, ANY_VALUE(r.account_name) AS name, r.campaign_name AS campaign,
    SUM(CAST(r.{p['spend_column']} AS FLOAT64)) AS volume,
    SUM(CAST(r.{SPEND_COLUMNS[p['spend_column']].replace('platform_', '')} AS FLOAT64)) AS value
  FROM {ADS_REPORT} r
  WHERE {_ads_where(a, b)}
    AND {ads_case(p)} = {_q(UNMAPPED)}
  GROUP BY r.connector, r.account_id, r.campaign_name
  QUALIFY ROW_NUMBER() OVER (ORDER BY volume DESC, campaign) <= 20
)
SELECT * FROM site
UNION ALL
SELECT * FROM ads
ORDER BY side, volume DESC"""


def q_preview(p, ps, **_):
    """Channel totals over the current period, computed from the sources: nothing created."""
    _, a, b = ps[0]
    sc = p["spend_column"]
    return f"""WITH b AS (
{channels_body(p, a, b)}
)
SELECT channel,
  ROUND(SUM({sc}), 2) AS spend, COUNT(DISTINCT currency) AS currencies,
  ROUND(SUM(sessions)) AS sessions, ROUND(SUM(ga4_revenue), 2) AS ga4_revenue,
  ROUND(SUM({SPEND_COLUMNS[sc]}), 2) AS platform_purchase_value
FROM b
GROUP BY channel
ORDER BY channel = {_q(UNMAPPED)}, spend DESC, channel"""


def q_coverage(p, ps, built=False, **_):
    """One row per source and period: days with data, last day, currencies. Read before
    any figure."""
    first = min(a for _, a, _ in ps)
    last = max(b for _, _, b in ps)
    built_cte, built_sel = "", ""
    if built:
        built_cte = f""",
tbl AS (
  SELECT 'table' AS kind, 'llm_weekly_channels' AS source, date, CAST(NULL AS STRING) AS currency
  FROM {CHANNELS}
  WHERE date BETWEEN {_date(first)} AND {_date(last)}
)"""
        built_sel = "\n  UNION ALL SELECT * FROM tbl"
    return f"""WITH {_periods_cte(ps)},
ga4 AS (
{ga4_union(p, first, last)}
),
ads AS (
  SELECT 'ads' AS kind, r.connector AS source, r.date, r.currency
  FROM {ADS_REPORT} r
  WHERE {_ads_where(first, last)}
){built_cte},
src AS (
  SELECT * FROM ads
  UNION ALL SELECT 'site', g.ga4_source, g.date, CAST(NULL AS STRING) FROM ga4 g{built_sel}
),
sources AS (
  SELECT DISTINCT kind, source FROM src
  UNION DISTINCT SELECT 'site', ds FROM UNNEST([{', '.join(_q(s['label']) for s in p['ga4_sources'])}]) ds
)
SELECT x.kind, x.source, p.period, p.d1 AS first_day_expected, p.d2 AS last_day_expected,
  DATE_DIFF(p.d2, p.d1, DAY) + 1 AS period_days,
  COUNT(DISTINCT s.date) AS days_with_data, MAX(s.date) AS last_day,
  STRING_AGG(DISTINCT s.currency, ', ') AS currencies
FROM sources x
CROSS JOIN periods p
LEFT JOIN src s ON s.kind = x.kind AND s.source = x.source AND s.date BETWEEN p.d1 AND p.d2
GROUP BY x.kind, x.source, p.period, p.d1, p.d2
ORDER BY x.kind, x.source, p.d1 DESC"""


def _delta(a, b):
    return f"ROUND(100 * SAFE_DIVIDE({a} - {b}, {b}), 1)"


def q_report(p, ps, **_):
    """The deliverable: one row per channel and a total, current period against the period
    before and the year before, with a verdict from a closed list."""
    th = p["thresholds"]
    sc, pv = p["spend_column"], SPEND_COLUMNS[p["spend_column"]]
    metrics = {"spend": sc, "platform_value": pv, "sessions": "sessions",
               "ga4_conversions": "ga4_conversions", "ga4_revenue": "ga4_revenue"}
    sums = ",\n    ".join(f"SUM(c.{col}) AS {m}" for m, col in metrics.items())
    total_sums = ",\n    ".join(f"SUM({m}) AS {m}" for m in metrics)
    pivots = []
    for m in metrics:
        for label, suffix in (("current", ""), ("previous", "_prev"), ("last_year", "_ly")):
            pivots.append(f"MAX(IF(period = {_q(label)}, {m}, NULL)) AS {m}{suffix}")
    pivot = ",\n    ".join(pivots)
    # The trend follows GA4 revenue, or GA4 key events on a channel without revenue before.
    cur = "IF(IFNULL(ga4_revenue_prev, 0) > 0, ga4_revenue, ga4_conversions)"
    prev = "IF(IFNULL(ga4_revenue_prev, 0) > 0, ga4_revenue_prev, ga4_conversions_prev)"
    paid = f"channel != {_q(TOTAL)} AND IFNULL(spend, 0) >= {_num(th['min_spend'])}"
    ratio = "SAFE_DIVIDE(platform_value, ga4_revenue)"
    verdict = f"""CASE
    WHEN {paid} AND IFNULL(sessions, 0) = 0 THEN 'check'
    WHEN {paid} AND ga4_revenue > 0 AND platform_value > 0
      AND {ratio} NOT BETWEEN {_num(th['value_ratio_low'])} AND {_num(th['value_ratio_high'])} THEN 'check'
    WHEN IFNULL(spend, 0) < {_num(th['min_spend'])} AND IFNULL(sessions, 0) < {_num(th['min_sessions'])} THEN 'low volume'
    WHEN IFNULL(m_prev, 0) = 0 THEN 'no comparison'
    WHEN SAFE_DIVIDE(m_cur - m_prev, m_prev) > {_num(th['stable_band'])} THEN 'up'
    WHEN SAFE_DIVIDE(m_cur - m_prev, m_prev) < -{_num(th['stable_band'])} THEN 'down'
    ELSE 'stable' END"""
    first = min(a for _, a, _ in ps)
    last = max(b for _, _, b in ps)
    return f"""WITH {_periods_cte(ps)},
t AS (
  SELECT p.period, c.channel,
    {sums}
  FROM periods p
  JOIN {CHANNELS} c ON c.date BETWEEN p.d1 AND p.d2
  WHERE c.date BETWEEN {_date(first)} AND {_date(last)}
  GROUP BY 1, 2
),
tt AS (
  SELECT * FROM t
  UNION ALL
  SELECT period, {_q(TOTAL)},
    {total_sums}
  FROM t GROUP BY period
),
w AS (
  SELECT channel,
    {pivot}
  FROM tt GROUP BY channel
)
SELECT channel,
  ROUND(spend, 2) AS spend, {_delta('spend', 'spend_prev')} AS spend_vs_prev_pct,
  {_delta('spend', 'spend_ly')} AS spend_vs_last_year_pct,
  ROUND(sessions) AS sessions, {_delta('sessions', 'sessions_prev')} AS sessions_vs_prev_pct,
  ROUND(ga4_revenue, 2) AS ga4_revenue, {_delta('ga4_revenue', 'ga4_revenue_prev')} AS revenue_vs_prev_pct,
  {_delta('ga4_revenue', 'ga4_revenue_ly')} AS revenue_vs_last_year_pct,
  ROUND(ga4_conversions) AS ga4_conversions,
  ROUND(SAFE_DIVIDE(ga4_revenue, spend), 2) AS roas_ga4,
  ROUND(platform_value, 2) AS platform_purchase_value,
  ROUND(SAFE_DIVIDE(platform_value, spend), 2) AS roas_platform,
  {verdict} AS trend
FROM (SELECT *, {cur} AS m_cur, {prev} AS m_prev FROM w)
ORDER BY channel = {_q(TOTAL)}, channel = {_q(UNMAPPED)}, spend DESC, channel"""
# #endregion


# #region procedure
def params_json(p):
    return json.dumps(p, sort_keys=True, separators=(",", ":"))


def procedure(p):
    """CREATE PROCEDURE for create_aggregation_view, run every day by Quanti: the parameters
    and the whole channel table since history_start, rewritten."""
    start = dt.date.fromisoformat(p["history_start"])
    return f"""CREATE OR REPLACE PROCEDURE {PROCEDURE}()
BEGIN
  -- Generated by quanti-weekly-report weekly.py {GENERATOR_VERSION}. Do not edit: regenerate.
  CREATE OR REPLACE TABLE {MANIFEST} AS
  SELECT {_q(GENERATOR_VERSION)} AS generator_version, r'{params_json(p)}' AS params_json,
    CURRENT_TIMESTAMP() AS built_at;

  CREATE OR REPLACE TABLE {CHANNELS}
  PARTITION BY date CLUSTER BY channel AS
{_indent(channels_body(p, start), 2)};
END
"""


def outputs():
    return [
        {"table": name.split(".")[1],
         "columns": [{"name": n, "type": t, "description": d, "is_metric": m} for n, t, d, m in cols]}
        for name, cols in ((CHANNELS, CHANNEL_COLUMNS), (MANIFEST, MANIFEST_COLUMNS))
    ]


def rebuild_query():
    return f"""SELECT generator_version, params_json, built_at
FROM {MANIFEST}"""
# #endregion


QUERIES = {"unmapped": q_unmapped, "preview": q_preview, "coverage": q_coverage, "report": q_report}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("sql")
    s.add_argument("query", choices=sorted(QUERIES))
    s.add_argument("params")
    s.add_argument("--start", required=True)
    s.add_argument("--period", default="week")
    s.add_argument("--built", action="store_true")
    c = sub.add_parser("create")
    c.add_argument("params")
    c.add_argument("--out", required=True)
    sub.add_parser("rebuild-query")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "rebuild-query":
            print(rebuild_query())
            return 0
        with open(a.params, encoding="utf-8") as f:
            p = load_params(json.load(f))
        if a.cmd == "sql":
            print(QUERIES[a.query](p, periods(a.period, a.start), built=a.built))
        else:
            os.makedirs(a.out, exist_ok=True)
            with open(os.path.join(a.out, "procedure.sql"), "w", encoding="utf-8") as f:
                f.write(procedure(p))
            with open(os.path.join(a.out, "outputs.json"), "w", encoding="utf-8") as f:
                f.write(json.dumps(outputs(), indent=2) + "\n")
            print(f"written: {a.out}/procedure.sql, {a.out}/outputs.json")
    except ParamError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
