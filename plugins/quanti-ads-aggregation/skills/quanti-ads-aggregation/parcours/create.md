# Create the aggregation tables

Each heading is a step; the slug in backticks is the `step` value for progress calls.
Count about an hour with the user, plus a check the day after.

## 1. Kickoff — `kickoff`

Say in two sentences what they get: one table with every ad platform in the same
columns, updated every day, and checks that say when a platform is late. Draw the
diagram of SKILL.md. Check the prerequisites, and stop if one is missing:

- A Quanti project on **BigQuery**. `create_aggregation_view` does not exist on
  Snowflake: say so plainly and stop.
- At least one **Google Ads or Meta connector account** in that project, synced.
- Someone who knows **which conversion action is a purchase** in each ad account, and
  which brand and country each account is for (if they report by brand or country).

## 2. Project — `project`

`list_projects`; if several, ask which one. `get_project_context`: warehouse type,
connectors, sync hours. Then `list_aggregation_views`:

- `quanti_agg.llm_agg_ads` exists → the tables are already there. Do not create a second
  set: offer to query them or read their checks (SKILL.md), and close this run.
- 20 objects already → stop: one must be unregistered first. This one costs one place,
  whatever the number of tables.

## 3. Sources — `sources`

List, with the user, the connector accounts to include. Only SKUs with a sheet in
`connectors/` are supported (`googleads`, `meta`); say which others are not yet.

For each account, find its **dataset** with `get_schema_context`, from the connector
account, never guessed from the SKU (two Google Ads accounts have two datasets). Then check
its tables with `get_table_schema`. The sheet says which tables are needed:

| Connector | Needed | Optional |
|---|---|---|
| `googleads` | `ad_stats`, `campaign_stats`, `ad_conv`, `campaign_conv`, `account_history` | — |
| `meta` | `ad_stats`, `ad_conv`, `ad_conv_actions`, `ad_conv_action_values` | `campaign_stats` (feeds the checks) |

A needed table missing: the report is not activated on that connector account.
`list_connector_reports` gives its name; the user activates it in Quanti and waits for a
sync. Status `blocked` until then. Do not build around a missing report.

Record, per account: `connector` (the SKU), `dataset`, `connector_account_id`, `added_on`
(today), and `tables` (the tables found).

## 4. Purchase rule — `purchase`

Explain in one sentence: platforms report the same purchase under several actions, and
summing them multiplies purchases. One rule per platform says which ones count.

**Google Ads.** Default: actions of category `PURCHASE`, counted with `conversions`
(primary actions only). Show what that means on their data:

```sql
SELECT conversion_action_category AS category, conversion_action_name AS action,
  ROUND(SUM(conversions), 1) AS conversions, ROUND(SUM(conversions_value)) AS value
FROM <dataset>.ad_conv
WHERE _quanti_date >= DATE_SUB(CURRENT_DATE(), INTERVAL 90 DAY)
GROUP BY 1, 2 HAVING SUM(conversions) > 0 ORDER BY 1, 3 DESC
```

**Meta.** Default: `omni_purchase`. Show the purchase family side by side:

```sql
SELECT a.action_type, ROUND(SUM(a.value)) AS conversions
FROM <dataset>.ad_conv_actions a
WHERE a._quanti_date >= DATE_SUB(CURRENT_DATE(), INTERVAL 90 DAY)
  AND REGEXP_CONTAINS(a.action_type, r'purchase')
GROUP BY 1 ORDER BY 2 DESC
```

Identical totals across `purchase`, `omni_purchase`, `offsite_conversion.fb_pixel_purchase`
are the same purchases counted several times: that is expected, the rule keeps one.

Ask the user to confirm the default or name the action(s) that are purchases. A custom
rule goes in the manifest (`rules.purchase`, `match_kind` `conversion_id` or `category`,
`valid_from` if it only applies from a date) and **replaces** the default of that
platform. Never decide it for them.

## 5. Brand and country — `brand-country`

Optional: ask whether they report by brand or country. If yes, list the accounts (their
id and name, from `ad_stats` of each dataset, with the column names of the sheet's
`hierarchy.account`) and ask, for each one, its brand
and country. One rule per account, with `valid_from` / `valid_to` when an account changed
brand. The generator refuses two rules overlapping on the same account and dates.
An account without a rule has an empty brand and country: say so, it is not an error.

## 6. Preview — `preview`

Write `manifest.json` (format at the top of `scripts/generate.py`) and show it to the
user as a short table: accounts, purchase rule, brand rules. Then generate the preview
over the last full month:

```
python3 ${CLAUDE_SKILL_DIR}/scripts/generate.py manifest.json --out out/ --preview <first day> <last day>
```

Run `out/preview.sql` with `execute_query` (read-only, nothing is created). It returns,
per connector account: `spend`, `clicks`, `impressions`, `campaign_level_spend` (the
residual), `campaign_spend_all_days`, `purchases`, `purchase_value`.

Show it and ask the user to compare with the platform's own interface for the same month
and accounts. Say what to expect:

- `spend` equals the platform's spend, except on days the ad report did not sync.
  `campaign_spend_all_days` higher than `spend` points at those days.
- `campaign_level_spend` is the spend of campaigns without ads (Performance Max): often a
  large share on Google. Without it, totals would be short by that much.
- `purchases` equals the platform's count for the chosen action(s), in the account's
  attribution setting.

A gap you cannot explain: stop and look for it with the user before going further. Get an
explicit yes.

## 7. Create — `create`

```
python3 ${CLAUDE_SKILL_DIR}/scripts/generate.py manifest.json --out out/
```

`create_aggregation_view` with:

- `project_id`, **`run_daily: true`**;
- `sql` = the content of `out/procedure.sql`, **exactly as the file is** — copy it, do
  not retype, shorten or reformat any part;
- `outputs` = the content of `out/outputs.json`; `columns` = `[]`;
- `description`: the platforms and accounts included, in one sentence; `purpose`:
  "Cross-platform ad reporting with data quality checks"; `business_domain`: "performance".

Check the response: `run_daily` is true and `push_sources` lists the 7 tables. A refusal:

- `aggregation SQL failed` with a permission or access error: the warehouse is the
  client's own and Quanti's account cannot create in it. Stop, give the user the error
  as is and point them to Quanti support. Do not try another SQL.
- `query validation failed`: the generated SQL was changed on the way. Generate again
  and copy the file as is.

## 8. First run — `first-run`

The tables are written by the first run. Offer to start it now; on a yes, call
`sync_connector` with `sku` `aggregation`, `account_id` `aggregation-views` and
`confirm: true`. Once, never again to check: ask the user to tell you when Quanti shows it
finished (a few minutes, longer the first time: the whole history is read once).

- `ALREADY RUNNING`: a run is in progress; wait for it, do not call it again.
- The tool is missing or refused: ask the user to open Quanti → project → connector
  *Aggregation Views* → **Sync now** instead.

Then read the checks (query in SKILL.md). Every connector account must have a
`freshness` row. A `block_error_*` row: its `message` is the cause; the other accounts
are fine. No row at all: the run has not happened or has failed; ask the user what
Quanti shows on the connector.

## 9. Check the numbers — `check`

Run on the report, over the month of step 6:

```sql
SELECT connector, currency, ROUND(SUM(spend), 2) AS spend,
  ROUND(SUM(purchases), 1) AS purchases, ROUND(SUM(purchase_value), 2) AS purchase_value
FROM quanti_agg.llm_agg_ads_report
WHERE date BETWEEN '<first day>' AND '<last day>'
GROUP BY 1, 2 ORDER BY 1, 2
```

It must match the preview of step 6, per platform. A gap: compare per account, then per
day, before concluding. Then explain the checks of step 8 in plain words (SKILL.md), and
say which ones you expect to stay `missing` for a while (a known sync gap).

## 10. Close — `close`

Tell the user:

- **What to query**: `quanti_agg.llm_agg_ads_report`, one row per day and ad, the same
  columns for every platform. Offer to save a first analysis with `save_use_case`.
- **When it updates**: every day, 1 hour after the project's last connector. The last
  30 days are recomputed (90 for conversions), so late platform corrections land.
- **What to watch**: `llm_agg_quality`. They can ask you "are my ad tables OK?" in any
  conversation.
- **What can change later**: adding an account, a purchase or brand rule, in any
  conversation ("add my second Google Ads account to my ad tables").

Close the run (`run_status: "completed"`).
