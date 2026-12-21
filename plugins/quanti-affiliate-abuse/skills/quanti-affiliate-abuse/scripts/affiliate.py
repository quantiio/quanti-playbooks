#!/usr/bin/env python3
"""SQL and CSV of the affiliate abuse investigation. Same parameters, same output.

    python3 affiliate.py sql <query> params.json [--device ID] [--status pending|approved|all]
    python3 affiliate.py csv rows.json out.csv

Queries: coverage, detect, top-devices, statuses, network-sample, match, quantify-month,
quantify-publisher, device, export, monitor.

params.json (built with the user at the `params` step):

    {
      "source": "tag" | "ga4",
      "tracking_dataset": "tag_web",              # or analytics_<property_id>
      "tag_time_type": "DATETIME",                # tag only, required: type of raw_hits.datetime
      "affiliate_dataset": "prod_kwanko",         # table `transactions`; null = detection only
      "start": "2026-01-01", "end": "2026-11-30",
      "max_value": 0, "min_orders": 3,
      "min_user_ids": 3,                          # null when the site sends no user_id
      "affiliate_sources": ["kwanko"],            # ga4 only, required
      "internal_sources_regex": "crm-|\\\\.local$",  # ga4 only, optional
      "statuses": {"approved": "approved", "pending": "pending_approval", "rejected": "rejected"},
      "order_key_regex": null                     # e.g. "[0-9]+": keep only that part of both ids
    }

The SQL is never edited by hand: change the parameters and regenerate.
"""
import argparse
import csv
import datetime as dt
import json
import re
import sys

IDENT = re.compile(r"^[A-Za-z0-9_]+$")
SAFE_LITERAL = re.compile(r"^[^'\\\n]*$")
DEVICE = re.compile(r"^[A-Za-z0-9._:-]+$")

CSV_COLUMNS = [
    "mois", "date_heure_commande", "order_id", "statut_reseau", "commission_eur", "editeur",
    "website_id", "methode_promo", "dernier_clic_affilie", "cookie_tronque", "user_id",
    "valeur_commande",
]


class ParamError(ValueError):
    pass


# #region load_params
def load_params(raw):
    p = dict(raw)
    if p.get("source") not in ("tag", "ga4"):
        raise ParamError("source must be 'tag' or 'ga4'")
    for key in ("tracking_dataset",):
        if not IDENT.match(str(p.get(key) or "")):
            raise ParamError(f"{key} must be a dataset name (letters, digits, _)")
    if p.get("affiliate_dataset") is not None and not IDENT.match(str(p["affiliate_dataset"])):
        raise ParamError("affiliate_dataset must be a dataset name or null")
    for key in ("start", "end"):
        try:
            p[key] = dt.date.fromisoformat(str(p.get(key)))
        except ValueError:
            raise ParamError(f"{key} must be a date YYYY-MM-DD") from None
    if p["start"] > p["end"]:
        raise ParamError("start is after end")
    try:
        p["max_value"] = float(p.get("max_value", 0))
        p["min_orders"] = int(p.get("min_orders", 3))
        p["min_user_ids"] = None if p.get("min_user_ids") is None else int(p["min_user_ids"])
    except (TypeError, ValueError):
        raise ParamError("max_value, min_orders and min_user_ids must be numbers") from None
    if p["min_orders"] < 2 or (p["min_user_ids"] is not None and p["min_user_ids"] < 2):
        raise ParamError("min_orders and min_user_ids must be 2 or more")
    if p["source"] == "tag":
        if p.get("tag_time_type") not in ("TIMESTAMP", "DATETIME"):
            raise ParamError("tag_time_type must be 'TIMESTAMP' or 'DATETIME': read the type of "
                             "raw_hits.datetime with get_table_schema, never assume it")
    if p["source"] == "ga4":
        sources = p.get("affiliate_sources") or []
        if not sources:
            raise ParamError("affiliate_sources is required with the GA4 export")
        for s in sources:
            if not SAFE_LITERAL.match(str(s)) or not s:
                raise ParamError(f"invalid affiliate source: {s!r}")
        p["affiliate_sources"] = sorted(set(sources))
    regex = p.get("internal_sources_regex") or None
    if regex is not None:
        if not SAFE_LITERAL.match(regex):
            raise ParamError("internal_sources_regex cannot contain a quote or a backslash-newline")
        re.compile(regex)
    p["internal_sources_regex"] = regex
    key_regex = p.get("order_key_regex") or None
    if key_regex is not None:
        if not SAFE_LITERAL.match(key_regex):
            raise ParamError("order_key_regex cannot contain a quote")
        re.compile(key_regex)
    p["order_key_regex"] = key_regex
    st = {"approved": "approved", "pending": "pending_approval", "rejected": "rejected"}
    st.update(p.get("statuses") or {})
    for k, v in st.items():
        if not SAFE_LITERAL.match(str(v)) or not v:
            raise ParamError(f"invalid status value for {k}")
    p["statuses"] = st
    return p
# #endregion


def _q(s):
    return "'" + str(s) + "'"


def _num(x):
    return repr(float(x)) if x != int(x) else str(int(x))


def _key(expr, p):
    """The join key of an order id, the same on both sides."""
    if p["order_key_regex"]:
        return f"REGEXP_EXTRACT(CAST({expr} AS STRING), r'{p['order_key_regex']}')"
    return f"CAST({expr} AS STRING)"


def _tag_period(p, start, end):
    """Fixed period on raw_hits, end day included. The bounds have the type of the column
    (TIMESTAMP or DATETIME, it varies by project): BigQuery refuses to compare the two, and
    a function around the column would lose the partition pruning."""
    t = p["tag_time_type"]
    nxt = (end + dt.timedelta(days=1)).isoformat()
    return f"datetime >= {t}({_q(start.isoformat())}) AND datetime < {t}({_q(nxt)})"


def _ga4_suffix(start, end):
    """Fixed period on the daily tables of the GA4 export."""
    return (f"_TABLE_SUFFIX BETWEEN {_q(start.strftime('%Y%m%d'))} "
            f"AND {_q(end.strftime('%Y%m%d'))}")


# #region detect_body
def detect_body(p, start=None, end=None, rolling_days=None):
    """SELECT returning one row per suspect order: order_ref, device, user_id, ts, d, val, src, ua.

    rolling_days replaces the fixed period (daily monitor)."""
    user_rule = ""
    if p["min_user_ids"] is not None:
        user_rule = f"\n     AND COUNT(DISTINCT user_id) >= {p['min_user_ids']}"
    if p["source"] == "tag":
        if rolling_days:
            period = (f"datetime >= {p['tag_time_type']}(DATE_SUB(CURRENT_DATE(), "
                      f"INTERVAL {rolling_days} DAY))")
        else:
            period = _tag_period(p, start, end)
        return f"""WITH conv AS (
  SELECT visitor_id, user_id, conversion_id, datetime, user_agent,
    IFNULL(SAFE_CAST(conversion_value AS FLOAT64), 0) AS val
  FROM {p['tracking_dataset']}.raw_hits
  WHERE conversion_id IS NOT NULL AND conversion_id NOT IN ('', 'undefined')
    AND NOT STARTS_WITH(IFNULL(conversion_type, ''), 'test_')
    AND {period}
),
suspect_devices AS (
  SELECT visitor_id
  FROM conv
  GROUP BY 1
  HAVING COUNT(DISTINCT IF(val <= {_num(p['max_value'])}, conversion_id, NULL)) >= {p['min_orders']}{user_rule}
)
SELECT c.conversion_id AS order_ref, ANY_VALUE(c.visitor_id) AS device,
  ANY_VALUE(c.user_id) AS user_id, MIN(c.datetime) AS ts, DATE(MIN(c.datetime)) AS d,
  MAX(c.val) AS val, CAST(NULL AS STRING) AS src, ANY_VALUE(SUBSTR(c.user_agent, 1, 80)) AS ua
FROM conv c
JOIN suspect_devices USING (visitor_id)
WHERE c.val <= {_num(p['max_value'])}
GROUP BY c.conversion_id"""
    # GA4 export
    if rolling_days:
        suffix = (f"_TABLE_SUFFIX >= FORMAT_DATE('%Y%m%d', DATE_SUB(CURRENT_DATE(), "
                  f"INTERVAL {rolling_days} DAY))")
    else:
        suffix = _ga4_suffix(start, end)
    sources = ", ".join(_q(s) for s in p["affiliate_sources"])
    internal = ""
    if p["internal_sources_regex"]:
        internal = (f"\n     AND NOT LOGICAL_OR(REGEXP_CONTAINS(IFNULL(src, ''), "
                    f"r'{p['internal_sources_regex']}'))")
    return f"""WITH p AS (
  SELECT user_pseudo_id, user_id, event_timestamp,
    ecommerce.transaction_id AS order_ref,
    IFNULL(ecommerce.purchase_revenue, 0) AS val,
    session_traffic_source_last_click.manual_campaign.source AS src
  FROM `{p['tracking_dataset']}.events_*`
  WHERE {suffix}
    AND event_name = 'purchase'
    AND user_pseudo_id IS NOT NULL
    AND ecommerce.transaction_id IS NOT NULL
),
suspect_devices AS (
  SELECT user_pseudo_id
  FROM p
  GROUP BY 1
  HAVING COUNT(DISTINCT IF(val <= {_num(p['max_value'])}, order_ref, NULL)) >= {p['min_orders']}{user_rule}
     AND LOGICAL_OR(src IN ({sources})){internal}
)
SELECT p.order_ref, ANY_VALUE(p.user_pseudo_id) AS device, ANY_VALUE(p.user_id) AS user_id,
  TIMESTAMP_MICROS(MIN(p.event_timestamp)) AS ts,
  DATE(TIMESTAMP_MICROS(MIN(p.event_timestamp))) AS d,
  MAX(p.val) AS val, ANY_VALUE(p.src) AS src, CAST(NULL AS STRING) AS ua
FROM p
JOIN suspect_devices USING (user_pseudo_id)
WHERE p.val <= {_num(p['max_value'])}
GROUP BY p.order_ref"""
# #endregion


# #region network_body
def network_body(p, since):
    """One row per order of the network: latest version of each (transaction, publisher), then
    summed per order. A Kwanko transaction can credit several publishers: one row each."""
    st = p["statuses"]
    return f"""WITH latest AS (
  SELECT *
  FROM {p['affiliate_dataset']}.transactions
  WHERE _quanti_date >= {since}
  QUALIFY ROW_NUMBER() OVER (
    PARTITION BY kwanko_id, website_id ORDER BY _quanti_loaded_at DESC) = 1
)
SELECT {_key('order_id', p)} AS order_key,
  ANY_VALUE(CAST(order_id AS STRING)) AS order_id,
  ANY_VALUE(type) AS type,
  ANY_VALUE(state) AS state,
  MIN(completed_at) AS completed_at,
  ROUND(SUM(spending_value), 2) AS commission,
  STRING_AGG(DISTINCT website_name, ' | ') AS website_name,
  STRING_AGG(DISTINCT CAST(website_id AS STRING), ' | ') AS website_id,
  STRING_AGG(DISTINCT promotional_method, ' | ') AS promotional_method,
  ANY_VALUE(tracking_origin) AS tracking_origin,
  MAX(last_touchpoint_activated_at) AS last_click,
  COUNT(DISTINCT state) > 1 AS mixed_states
FROM latest
GROUP BY 1"""
# #endregion


def _since(p):
    """Partition bound of the network table: one month before the period."""
    first = p["start"].replace(day=1)
    return _q((first - dt.timedelta(days=1)).replace(day=1).isoformat())


def _with(name, body):
    """Wrap a body that may start with its own WITH as a named CTE."""
    return f"{name} AS (\n{body}\n)"


def _need_network(p):
    if not p.get("affiliate_dataset"):
        raise ParamError("no affiliate_dataset: this query needs the network's transactions")


# #region queries
def q_detect(p, **_):
    return detect_body(p, p["start"], p["end"])


def q_top_devices(p, **_):
    return f"""WITH {_with('s', detect_body(p, p['start'], p['end']))}
SELECT SUBSTR(device, 1, 6) AS cookie_6, device,
  COUNT(*) AS orders, COUNT(DISTINCT user_id) AS user_ids,
  COUNT(DISTINCT d) AS active_days, MIN(d) AS first_day, MAX(d) AS last_day,
  STRING_AGG(DISTINCT src, ', ') AS sources, ANY_VALUE(ua) AS user_agent
FROM s
GROUP BY device
ORDER BY orders DESC
LIMIT 20"""


def q_coverage(p, **_):
    """One row per source over the period: is the data there, up to which day, with holes?
    Read before any figure: a source late or with missing days makes every amount wrong."""
    start, end = _q(p["start"].isoformat()), _q(p["end"].isoformat())
    period_days = (p["end"] - p["start"]).days + 1
    if p["source"] == "tag":
        tracking = f"""  SELECT DATE(datetime) AS d, conversion_id AS order_ref
  FROM {p['tracking_dataset']}.raw_hits
  WHERE conversion_id IS NOT NULL AND conversion_id NOT IN ('', 'undefined')
    AND {_tag_period(p, p['start'], p['end'])}"""
    else:
        tracking = f"""  SELECT DATE(TIMESTAMP_MICROS(event_timestamp)) AS d, ecommerce.transaction_id AS order_ref
  FROM `{p['tracking_dataset']}.events_*`
  WHERE {_ga4_suffix(p['start'], p['end'])}
    AND event_name = 'purchase' AND ecommerce.transaction_id IS NOT NULL"""
    ctes = [f"tracking AS (\n{tracking}\n)"]
    selects = [f"""SELECT 'tracking' AS source, COUNT(DISTINCT order_ref) AS orders,
  MIN(d) AS first_day, MAX(d) AS last_day, COUNT(DISTINCT d) AS days_with_data,
  {period_days} AS period_days
FROM tracking"""]
    if p.get("affiliate_dataset"):
        ctes.append(f"""network AS (
  SELECT DATE(completed_at) AS d, CAST(order_id AS STRING) AS order_ref
  FROM {p['affiliate_dataset']}.transactions
  WHERE _quanti_date >= {_since(p)}
    AND DATE(completed_at) BETWEEN {start} AND {end}
)""")
        selects.append(selects[0].replace("'tracking'", "'network'").replace("FROM tracking", "FROM network"))
    return "WITH " + ",\n".join(ctes) + "\n" + "\nUNION ALL\n".join(selects) + "\nORDER BY source DESC"


def q_statuses(p, **_):
    _need_network(p)
    return f"""SELECT type, state, COUNT(*) AS rows_count, ROUND(SUM(spending_value), 2) AS commission
FROM {p['affiliate_dataset']}.transactions
WHERE _quanti_date >= {_since(p)}
GROUP BY 1, 2
ORDER BY 3 DESC"""


def q_network_sample(p, **_):
    _need_network(p)
    return f"""SELECT order_id, type, state, completed_at
FROM {p['affiliate_dataset']}.transactions
WHERE _quanti_date >= {_since(p)}
ORDER BY completed_at DESC
LIMIT 10"""


def q_match(p, **_):
    _need_network(p)
    return f"""WITH {_with('s', detect_body(p, p['start'], p['end']))},
{_with('k', network_body(p, _since(p)))}
SELECT
  COUNT(DISTINCT s.order_ref) AS suspect_orders,
  COUNT(DISTINCT IF(k.order_key IS NOT NULL, s.order_ref, NULL)) AS found_in_network,
  ROUND(100 * SAFE_DIVIDE(COUNT(DISTINCT IF(k.order_key IS NOT NULL, s.order_ref, NULL)),
    COUNT(DISTINCT s.order_ref)), 1) AS match_pct,
  COUNTIF(k.mixed_states) AS orders_with_mixed_states,
  ARRAY_AGG(DISTINCT k.state IGNORE NULLS) AS states_seen,
  ARRAY_AGG(s.order_ref ORDER BY s.ts DESC LIMIT 10) AS sample_tracking_ids
FROM s LEFT JOIN k ON k.order_key = {_key('s.order_ref', p)}"""


def _status_sums(st):
    return _q(st["approved"]), _q(st["pending"]), _q(st["rejected"])


def q_quantify_month(p, **_):
    _need_network(p)
    a, pe, r = _status_sums(p["statuses"])
    return f"""WITH {_with('s', detect_body(p, p['start'], p['end']))},
{_with('k', network_body(p, _since(p)))},
tot AS (
  SELECT FORMAT_DATETIME('%Y-%m', completed_at) AS month,
    COUNT(*) AS network_orders,
    ROUND(SUM(IF(state = {a}, commission, 0)), 2) AS network_approved,
    ROUND(SUM(IF(state = {pe}, commission, 0)), 2) AS network_pending
  FROM k
  WHERE DATE(completed_at) BETWEEN {_q(p['start'].isoformat())} AND {_q(p['end'].isoformat())}
  GROUP BY 1
),
sus AS (
  SELECT FORMAT_DATE('%Y-%m', s.d) AS month,
    COUNT(DISTINCT s.device) AS devices,
    COUNT(DISTINCT s.order_ref) AS suspect_orders,
    COUNTIF(k.order_key IS NOT NULL) AS found_in_network,
    COUNTIF(k.state = {a}) AS approved,
    COUNTIF(k.state = {pe}) AS pending,
    COUNTIF(k.state = {r}) AS rejected,
    ROUND(SUM(IF(k.state = {a}, k.commission, 0)), 2) AS commission_approved,
    ROUND(SUM(IF(k.state = {pe}, k.commission, 0)), 2) AS commission_pending,
    ROUND(SUM(IF(k.state = {r}, k.commission, 0)), 2) AS commission_rejected
  FROM s LEFT JOIN k ON k.order_key = {_key('s.order_ref', p)}
  GROUP BY 1
)
SELECT month, sus.* EXCEPT (month), tot.* EXCEPT (month),
  ROUND(100 * SAFE_DIVIDE(sus.commission_approved, tot.network_approved), 1) AS share_approved_pct,
  ROUND(100 * SAFE_DIVIDE(sus.commission_pending, tot.network_pending), 1) AS share_pending_pct
FROM tot FULL JOIN sus USING (month)
ORDER BY month"""


def q_quantify_publisher(p, **_):
    _need_network(p)
    a, pe, _r = _status_sums(p["statuses"])
    return f"""WITH {_with('s', detect_body(p, p['start'], p['end']))},
{_with('k', network_body(p, _since(p)))}
SELECT k.website_name, k.website_id, k.promotional_method,
  COUNT(*) AS network_orders,
  COUNTIF(s.order_ref IS NOT NULL) AS suspect_orders,
  ROUND(100 * SAFE_DIVIDE(COUNTIF(s.order_ref IS NOT NULL), COUNT(*)), 1) AS suspect_pct,
  ROUND(SUM(IF(s.order_ref IS NOT NULL AND k.state = {a}, k.commission, 0)), 2) AS suspect_approved,
  ROUND(SUM(IF(s.order_ref IS NOT NULL AND k.state = {pe}, k.commission, 0)), 2) AS suspect_pending
FROM k LEFT JOIN s ON k.order_key = {_key('s.order_ref', p)}
WHERE DATE(k.completed_at) BETWEEN {_q(p['start'].isoformat())} AND {_q(p['end'].isoformat())}
GROUP BY 1, 2, 3
HAVING suspect_orders > 0
ORDER BY suspect_approved + suspect_pending DESC"""


def q_device(p, device=None, **_):
    _need_network(p)
    if not device or not DEVICE.match(device):
        raise ParamError("--device is required (the full device id from top-devices)")
    return f"""WITH {_with('s', detect_body(p, p['start'], p['end']))},
{_with('k', network_body(p, _since(p)))}
SELECT s.ts AS tracking_time_utc, s.order_ref, s.user_id, s.val, s.src,
  k.completed_at, k.state, k.commission, k.website_name, k.promotional_method,
  k.tracking_origin, k.last_click,
  DATETIME_DIFF(k.completed_at, k.last_click, SECOND) AS seconds_since_click
FROM s LEFT JOIN k ON k.order_key = {_key('s.order_ref', p)}
WHERE s.device = {_q(device)}
ORDER BY s.ts"""


def _export_select(p, s_body, status_filter, since):
    return f"""WITH {_with('s', s_body)},
{_with('k', network_body(p, since))}
SELECT FORMAT_DATE('%Y-%m', s.d) AS mois,
  CAST(k.completed_at AS STRING) AS date_heure_commande,
  k.order_id, k.state AS statut_reseau, k.commission AS commission_eur,
  k.website_name AS editeur, k.website_id, k.promotional_method AS methode_promo,
  CAST(k.last_click AS STRING) AS dernier_clic_affilie,
  SUBSTR(s.device, 1, 6) AS cookie_tronque, s.user_id, s.val AS valeur_commande
FROM s JOIN k ON k.order_key = {_key('s.order_ref', p)}{status_filter}
ORDER BY k.completed_at"""


def q_export(p, status="all", **_):
    _need_network(p)
    st = p["statuses"]
    filt = {"pending": f"\nWHERE k.state = {_q(st['pending'])}",
            "approved": f"\nWHERE k.state = {_q(st['approved'])}",
            "all": ""}.get(status)
    if filt is None:
        raise ParamError("--status must be pending, approved or all")
    return _export_select(p, detect_body(p, p["start"], p["end"]), filt, _since(p))


def q_monitor(p, **_):
    """Procedure for create_aggregation_view: last 7 days, still pending. The detection
    window is 30 days so a device that started earlier is still caught."""
    _need_network(p)
    body = _export_select(p, detect_body(p, rolling_days=30),
                          f"\nWHERE k.state = {_q(p['statuses']['pending'])}"
                          f"\n  AND s.d >= DATE_SUB(CURRENT_DATE(), INTERVAL 7 DAY)",
                          since="DATE_SUB(CURRENT_DATE(), INTERVAL 60 DAY)")
    return f"""CREATE OR REPLACE PROCEDURE quanti_agg.llm_ctrl_affiliate_abuse()
BEGIN
  CREATE OR REPLACE TABLE quanti_agg.llm_ctrl_affiliate_abuse_list AS
{body};
END"""
# #endregion


QUERIES = {
    "coverage": q_coverage, "detect": q_detect, "top-devices": q_top_devices, "statuses": q_statuses,
    "network-sample": q_network_sample, "match": q_match, "quantify-month": q_quantify_month,
    "quantify-publisher": q_quantify_publisher, "device": q_device, "export": q_export,
    "monitor": q_monitor,
}


# #region to_csv
def to_csv(rows, path):
    """CSV for Excel in French: `;`, UTF-8 with BOM, decimal comma, CSV_COLUMNS order."""
    if isinstance(rows, dict):
        rows = rows.get("rows") or rows.get("data") or []
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f, delimiter=";", quoting=csv.QUOTE_MINIMAL)
        w.writerow(CSV_COLUMNS)
        for row in rows:
            out = []
            for col in CSV_COLUMNS:
                v = row.get(col)
                if v is None:
                    out.append("")
                elif isinstance(v, float) or (col in ("commission_eur", "valeur_commande")
                                               and re.match(r"^-?\d+(\.\d+)?$", str(v))):
                    out.append(f"{float(v):.2f}".replace(".", ","))
                else:
                    out.append(str(v))
            w.writerow(out)
    return len(rows)
# #endregion


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("sql")
    s.add_argument("query", choices=sorted(QUERIES))
    s.add_argument("params")
    s.add_argument("--device")
    s.add_argument("--status", default="all")
    c = sub.add_parser("csv")
    c.add_argument("rows")
    c.add_argument("out")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "sql":
            with open(a.params, encoding="utf-8") as f:
                p = load_params(json.load(f))
            print(QUERIES[a.query](p, device=a.device, status=a.status))
        else:
            with open(a.rows, encoding="utf-8") as f:
                n = to_csv(json.load(f), a.out)
            print(f"{n} rows written to {a.out}")
    except ParamError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
