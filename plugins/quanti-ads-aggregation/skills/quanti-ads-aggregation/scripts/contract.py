"""Output contract: the tables the procedure writes, identical for every project.

One definition serves the CREATE TABLE statements and the `outputs` given to
create_aggregation_view, so the DDL and the semantic layer cannot diverge.
"""

DATASET = "quanti_agg"
PROCEDURE = "llm_agg_ads"

# (name, type, description, is_metric)
_ENTITY = [
    ("connector", "STRING", "Quanti connector SKU (googleads, meta...)", False),
    ("source_dataset", "STRING", "Dataset of the Quanti connector account the row comes from", False),
    ("level", "STRING", "Finest level the platform reports (ad, or adgroup / campaign for a platform without ads); campaign also for the part of a campaign no ad row carries (Performance Max...)", False),
    ("account_id", "STRING", "Ad account ID on the platform", False),
    ("campaign_id", "STRING", "Campaign ID on the platform", False),
    ("adgroup_id", "STRING", "Ad group / ad set ID on the platform, empty on a campaign row", False),
    ("ad_id", "STRING", "Ad ID on the platform, empty on a campaign row", False),
    ("entity_key", "STRING", "Join key: connector|account|campaign|adgroup|ad", False),
]

TABLES = {
    "llm_agg_ads_stats": {
        "partition": "date",
        "cluster": ["connector", "account_id"],
        "description": "Spend, clicks and impressions per day and ad, every ad platform in one format.",
        "columns": [("date", "DATE", "Day of delivery, in the ad account's time zone", False)]
        + _ENTITY
        + [
            ("spend", "NUMERIC", "Spend in the account currency (never micros)", True),
            ("currency", "STRING", "Account currency (ISO 4217)", False),
            ("clicks", "INT64", "Clicks", True),
            ("impressions", "INT64", "Impressions", True),
            ("loaded_at", "TIMESTAMP", "Last time the row was written", False),
        ],
    },
    "llm_agg_ads_conversions": {
        "partition": "date",
        "cluster": ["connector", "account_id"],
        "description": "Conversions per day, ad and conversion action, every ad platform in one format.",
        "columns": [("date", "DATE", "Day the platform attributes the conversion to", False)]
        + _ENTITY
        + [
            ("conversion_id", "STRING", "Conversion action ID on the platform", False),
            ("conversion_name", "STRING", "Conversion action name", False),
            ("conversion_category", "STRING", "Conversion action category, when the platform gives one", False),
            ("conversions", "FLOAT64", "Number of conversions", True),
            ("conversions_value", "FLOAT64", "Value of the conversions, account currency", True),
            ("is_purchase", "BOOL", "True when the action counts as a purchase on that date (purchase rule)", False),
            ("loaded_at", "TIMESTAMP", "Last time the row was written", False),
        ],
    },
    "llm_agg_ads_dim": {
        "partition": None,
        "cluster": ["connector"],
        "description": "One row per ad or campaign entity, with its latest known names.",
        "columns": [("entity_key", "STRING", "Join key: connector|account|campaign|adgroup|ad", False)]
        + [c for c in _ENTITY if c[0] != "entity_key"]
        + [
            ("account_name", "STRING", "Latest known account name", False),
            ("campaign_name", "STRING", "Latest known campaign name", False),
            ("adgroup_name", "STRING", "Latest known ad group / ad set name", False),
            ("ad_name", "STRING", "Latest known ad name", False),
            ("currency", "STRING", "Account currency", False),
            ("brand", "STRING", "Brand of the account today (brand and country rule)", False),
            ("country", "STRING", "Country of the account today (brand and country rule)", False),
            ("last_seen", "DATE", "Last day with data", False),
            ("loaded_at", "TIMESTAMP", "Last time the row was written", False),
        ],
    },
    "llm_agg_ads_report": {
        "partition": "date",
        "cluster": ["connector"],
        "description": "Ready-to-plug report table: names, spend, clicks, impressions and purchases per day and ad.",
        "columns": [
            ("date", "DATE", "Day", False),
            ("connector", "STRING", "Quanti connector SKU", False),
            ("level", "STRING", "ad (or the finest level of the platform), or campaign for the part no ad row carries", False),
            ("account_id", "STRING", "Ad account ID", False),
            ("account_name", "STRING", "Account name", False),
            ("campaign_id", "STRING", "Campaign ID", False),
            ("campaign_name", "STRING", "Campaign name", False),
            ("adgroup_id", "STRING", "Ad group / ad set ID", False),
            ("adgroup_name", "STRING", "Ad group / ad set name", False),
            ("ad_id", "STRING", "Ad ID", False),
            ("ad_name", "STRING", "Ad name", False),
            ("brand", "STRING", "Brand of the account on that date", False),
            ("country", "STRING", "Country of the account on that date", False),
            ("currency", "STRING", "Account currency", False),
            ("spend", "NUMERIC", "Spend, account currency", True),
            ("clicks", "INT64", "Clicks", True),
            ("impressions", "INT64", "Impressions", True),
            ("purchases", "FLOAT64", "Purchases (purchase rule)", True),
            ("purchase_value", "FLOAT64", "Purchase value, account currency", True),
            ("reporting_currency", "STRING", "Currency of the converted amounts; empty when the conversion is off", False),
            ("spend_converted", "NUMERIC", "Spend in reporting_currency, at the ECB rate of the day (or the last one before, 7 days at most); empty when no rate", True),
            ("purchase_value_converted", "FLOAT64", "Purchase value in reporting_currency, same rate as spend_converted", True),
        ],
    },
    "llm_agg_manifest": {
        "partition": None,
        "cluster": [],
        "description": "What the procedure includes: one row per connector account, with its mapping sheet version; the exchange-rates account too when amounts are converted.",
        "columns": [
            ("connector", "STRING", "Quanti connector SKU", False),
            ("source_dataset", "STRING", "Dataset of the connector account", False),
            ("connector_account_id", "STRING", "Quanti connector account ID", False),
            ("sheet_version", "INT64", "Version of the mapping sheet used", False),
            ("sheet_status", "STRING", "certified, draft, or provisional (written with the user, checked by the preview only); conversion for the exchange-rates account", False),
            ("generator_version", "STRING", "Version of the generator that wrote the procedure", False),
            ("added_on", "DATE", "Day the connector account was added", False),
            ("tables", "ARRAY<STRING>", "Tables found for this connector account at setup; empty when not checked", False),
            ("sheet", "STRING", "The provisional mapping sheet, as JSON; empty for a sheet shipped with the plugin; the target currency for the exchange-rates account", False),
        ],
    },
    "llm_agg_rules": {
        "partition": None,
        "cluster": [],
        "description": "Business rules in force, each with its validity period and a plain-language label.",
        "columns": [
            ("rule_type", "STRING", "purchase or brand_country", False),
            ("connector", "STRING", "Connector the rule applies to", False),
            ("match_kind", "STRING", "purchase rule: conversion_id or category", False),
            ("match_value", "STRING", "purchase rule: the conversion action ID or category", False),
            ("account_id", "STRING", "brand_country rule: the ad account", False),
            ("brand", "STRING", "brand_country rule: brand", False),
            ("country", "STRING", "brand_country rule: country", False),
            ("valid_from", "DATE", "First day the rule applies", False),
            ("valid_to", "DATE", "Last day the rule applies (9999-12-31 when open)", False),
            ("label", "STRING", "The rule in plain language", False),
            ("origin", "STRING", "manifest: chosen with the user; sheet: the platform's default", False),
        ],
    },
    "llm_agg_quality": {
        "partition": "run_date",
        "cluster": ["connector"],
        "description": "Daily checks per connector account: freshness, missing days, reconciliation, errors.",
        "columns": [
            ("run_date", "DATE", "Day of the run", False),
            ("checked_at", "TIMESTAMP", "Time of the check", False),
            ("connector", "STRING", "Quanti connector SKU", False),
            ("source_dataset", "STRING", "Dataset of the connector account", False),
            ("check_name", "STRING", "freshness, missing_days, reconciliation_spend, source_empty, block_error, fx_missing", False),
            ("value", "FLOAT64", "Measured value", False),
            ("reference", "FLOAT64", "Expected value", False),
            ("status", "STRING", "ok, missing or inconsistent", False),
            ("message", "STRING", "What happened, in plain language", False),
        ],
    },
}

# Written by CREATE TABLE IF NOT EXISTS (kept across runs, filled by MERGE);
# the others are rebuilt on every run.
INCREMENTAL = ["llm_agg_ads_stats", "llm_agg_ads_conversions", "llm_agg_ads_dim", "llm_agg_quality"]
REBUILT = ["llm_agg_rules", "llm_agg_manifest", "llm_agg_ads_report"]


def outputs() -> list:
    """`outputs` argument of create_aggregation_view."""
    return [
        {
            "table": name,
            "columns": [
                {"name": n, "type": t, "description": d, "is_metric": m}
                for n, t, d, m in TABLES[name]["columns"]
            ],
        }
        for name in INCREMENTAL + REBUILT
    ]
