"""Output contract: the tables one attribution set writes.

One definition serves the CREATE TABLE statements and the `outputs` given to
create_aggregation_view, so the DDL and the semantic layer cannot diverge. The flag
columns of the paths table and the level columns of the report depend on the manifest
(models and windows chosen by the user), so every function here takes the manifest.
"""

DATASET = "quanti_agg"
PREFIX = "llm_attr_"
SUFFIXES = ["paths", "report", "rules", "manifest", "quality"]

# model: (takes a window, additive across channels, what the flag means)
MODELS = {
    "last_click": (False, True, "the last session before the conversion"),
    "last_click_non_direct": (False, True, "the last session that is not direct; the last session when all are direct"),
    "post_click": (True, False, "every session within {n} days of the conversion"),
    "first_click": (True, True, "the first session within {n} days of the conversion"),
    "assisted": (True, False, "a session within {n} days of the conversion that is not the last one"),
}
MODEL_ORDER = list(MODELS)

# Columns a session carries, in the order the report can be broken down by.
LEVELS = ["channel", "source", "medium", "campaign", "content", "keyword"]
_LEVEL_DOC = {
    "channel": "Channel of the session, from the channel rules",
    "source": "Traffic source of the session",
    "medium": "Traffic medium of the session",
    "campaign": "Campaign of the session",
    "content": "Ad content of the session",
    "keyword": "Keyword of the session",
}


def procedure(name: str) -> str:
    return f"{PREFIX}{name}"


def table(name: str, suffix: str) -> str:
    return f"{PREFIX}{name}_{suffix}"


def model_key(m: dict) -> str:
    """last_click, post_click_30d... One key per model and window."""
    return f"{m['model']}_{int(m['window_days'])}d" if MODELS[m["model"]][0] else m["model"]


def flag(m: dict) -> str:
    return "is_" + model_key(m)


def model_doc(m: dict) -> str:
    return MODELS[m["model"]][2].format(n=m.get("window_days"))


def columns(manifest: dict) -> dict:
    """{suffix: [(name, type, description, is_metric)]} for this manifest."""
    flags = [(flag(m), "BOOL", f"True when the session is {model_doc(m)}", False) for m in manifest["models"]]
    return {
        "paths": [
            ("conversion_date", "DATE", "Day of the conversion (UTC)", False),
            ("conversion_id", "STRING", "Order or conversion identifier: one conversion per identifier", False),
            ("conversion_at", "TIMESTAMP", "Time of the conversion", False),
            ("conversion_type", "STRING", "Conversion type sent by the source", False),
            ("conversion_value", "NUMERIC", "Value of the conversion, repeated on every session of its path: never sum it across rows of one conversion", False),
            ("visitor_id", "STRING", "Visitor identifier of the conversion", False),
            ("user_id", "STRING", "Logged-in user identifier of the conversion, when there is one", False),
            ("session_id", "STRING", "Session that contributed to the conversion", False),
            ("session_at", "TIMESTAMP", "Start of the session", False),
            ("matched_by", "STRING", "How the session was linked to the conversion: visitor or user", False),
            ("source", "STRING", _LEVEL_DOC["source"], False),
            ("medium", "STRING", _LEVEL_DOC["medium"], False),
            ("campaign", "STRING", _LEVEL_DOC["campaign"], False),
            ("content", "STRING", _LEVEL_DOC["content"], False),
            ("keyword", "STRING", _LEVEL_DOC["keyword"], False),
            ("channel", "STRING", _LEVEL_DOC["channel"], False),
            ("is_direct", "BOOL", "True when the session is direct (direct rule)", False),
            ("path_index", "INT64", "Rank of the session in the path, 1 = the oldest", False),
            ("max_index", "INT64", "Number of sessions in the path; the session where path_index = max_index is the last one", False),
            ("lookback_window", "INT64", "Whole days between the session and the conversion", False),
        ] + flags + [("loaded_at", "TIMESTAMP", "Last time the row was written", False)],
        "report": [
            ("conversion_date", "DATE", "Day of the conversion (UTC)", False),
            ("model", "STRING", "Attribution model: " + ", ".join(MODEL_ORDER), False),
            ("window_days", "INT64", "Window of the model in days; empty for a model without window", False),
            ("is_additive", "BOOL", "False when one conversion counts in several rows of the model (post_click, assisted): never sum such rows across channels, count conversions in the paths table instead", False),
        ] + [(lv, "STRING", _LEVEL_DOC[lv], False) for lv in manifest["report_level"]] + [
            ("conversions", "INT64", "Conversions attributed to the row by the model", True),
            ("conversion_value", "NUMERIC", "Value of those conversions", True),
        ],
        "rules": [
            ("rule_type", "STRING", "source, history, lookback, conversion_type, conversion, identity, model, direct, channel, default_channel or report_level", False),
            ("position", "INT64", "Order of the rule within its type; channel rules apply in this order, first match wins", False),
            ("name", "STRING", "Model key, channel name or parameter name", False),
            ("detail", "STRING", "The rule as JSON", False),
            ("label", "STRING", "The rule in plain language", False),
        ],
        "manifest": [
            ("name", "STRING", "Name of the attribution set", False),
            ("generator_version", "STRING", "Version of the generator that wrote the procedure", False),
            ("sheet", "STRING", "Mapping sheet of the source", False),
            ("sheet_version", "INT64", "Version of the mapping sheet", False),
            ("sheet_status", "STRING", "certified or draft", False),
            ("source_dataset", "STRING", "Dataset of the source connector account", False),
            ("connector_account_id", "STRING", "Quanti connector account ID of the source", False),
            ("created_on", "DATE", "Day the set was created", False),
            ("history_start", "DATE", "First day of conversions in the tables", False),
            ("manifest", "STRING", "Every choice made with the user, as JSON: read back to change the set", False),
            ("fingerprint", "STRING", "Hash of the choices the paths depend on", False),
            ("applied_fingerprint", "STRING", "Fingerprint the paths table was last computed with; different from fingerprint until the next run", False),
            ("applied_at", "TIMESTAMP", "Last successful run", False),
        ],
        "quality": [
            ("run_date", "DATE", "Day of the run", False),
            ("checked_at", "TIMESTAMP", "Time of the check", False),
            ("check_name", "STRING", "run, freshness, conversions_without_session, duplicate_events, source_empty or block_error", False),
            ("value", "FLOAT64", "Measured value", False),
            ("reference", "FLOAT64", "Value it compares to", False),
            ("status", "STRING", "ok, info, missing or inconsistent", False),
            ("message", "STRING", "What happened, in plain language", False),
        ],
    }


PARTITION = {"paths": "conversion_date", "report": "conversion_date", "quality": "run_date"}
CLUSTER = {"paths": ["conversion_id"], "report": ["model"]}
DESCRIPTION = {
    "paths": "One row per conversion and contributing session, with its rank in the path and one flag per attribution model.",
    "report": "Conversions and value per day, model, window and level. The table to query.",
    "rules": "Every choice the attribution relies on, in plain language.",
    "manifest": "The attribution set: its source and the choices to regenerate it.",
    "quality": "Daily checks: freshness of the source, conversions without session, repeated conversion events, errors.",
}


GRAIN = {
    "paths": "One row per conversion and contributing session",
    "report": "One row per day of conversion, model, window and report level",
    "rules": "One row per rule",
    "manifest": "One row: the set",
    "quality": "One row per check and day of run",
}
WRITTEN = {
    "paths": "Conversions of the last 7 days recomputed at each run; the whole history after a change of rules",
    "report": "Rebuilt from the paths table at each run",
    "rules": "Rewritten at each run",
    "manifest": "Rewritten at each run",
    "quality": "One set of rows added per day of run",
}


def outputs(manifest: dict) -> list:
    """`outputs` argument of create_aggregation_view."""
    cols = columns(manifest)
    return [
        {
            "table": table(manifest["name"], suffix),
            "columns": [{"name": n, "type": t, "description": d, "is_metric": m} for n, t, d, m in cols[suffix]],
        }
        for suffix in SUFFIXES
    ]
