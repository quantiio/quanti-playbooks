# Create the aggregation tables

Each heading is a step; the slug in backticks is the `step` value for progress calls.
Count about an hour with the user, plus a check the day after.

## 1. Kickoff — `kickoff`

Say in two sentences what they get: one table with every ad platform in the same
columns, updated every day, and checks that say when a platform is late. Draw the
diagram of SKILL.md. Check the prerequisites, and stop if one is missing:

- A Quanti project on **BigQuery**. `create_aggregation_view` does not exist on
  Snowflake: say so plainly and stop.
- At least one **ad platform connector account** in that project, synced.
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

The goal is **every ad platform of the project**. From `get_project_context`, list the
connector accounts of family (`sku_parent`) `advertiser`, and show them to the user as one
table: platform, account name, last sync. Ask which to include; by default, all.

Each SKU goes one of two ways:

- **A sheet is shipped** in `connectors/` (`googleads`, `meta`, `amazon-ads`): it is used as is.
- **No sheet**: write a provisional sheet with the user, following
  [provisional-sheet.md](provisional-sheet.md). It also tells how to recognise a connector
  of the family that is not an ad platform (no spend): leave that one out and say why.

Never leave a platform out silently: the totals of the tables would look complete and
not be.

For each account, find its **dataset** with `get_schema_context`, from the connector
account, never guessed from the SKU (two accounts of one platform have two datasets). Then
check its tables with `get_table_schema`. The sheet says which tables are needed
(`stats`, `conversions`, `campaign_stats`, lookups); for the shipped sheets:

| Connector | Needed | Optional |
|---|---|---|
| `googleads` | `ad_stats`, `campaign_stats`, `ad_conv`, `campaign_conv`, `account_history` | — |
| `meta` | `ad_stats`, `ad_conv`, `ad_conv_actions`, `ad_conv_action_values` | `campaign_stats` (feeds the checks) |
| `amazon-ads` | At least one of `sp_campaign_report`, `sb_campaign_report`, `sd_campaign_report`, `st_campaign_report` | The others: each one found is read. Ask the user which ad products the account runs (Sponsored Products, Brands, Display, TV): a product they run whose report is missing is spend missing |

A needed table missing: the report is not activated on that connector account.
`list_connector_reports` gives its name; the user activates it in Quanti and waits for a
sync. Status `blocked` until then. Do not build around a missing report.

Record, per account: `connector` (the SKU), `dataset`, `connector_account_id`, `added_on`
(today), and `tables` (the tables found).

## 4. Purchase rule — `purchase`

Explain in one sentence: platforms report the same purchase under several actions, and
summing them multiplies purchases. One rule per platform says which ones count.

Write `manifest.json` with the sources (and the provisional sheets), then list every
conversion action of every account over the last 90 days:

```
python3 ${CLAUDE_SKILL_DIR}/scripts/generate.py manifest.json --out out/ --actions <90 days ago> <yesterday>
```

Run `out/actions.sql` with `execute_query` (read-only). One row per account and action:
`conversions`, `conversions_value`, and `counted_as_purchase` under the rule in force.
Show it per platform, purchase-like actions first.

The defaults of the shipped sheets:

- **Google Ads**: actions of category `PURCHASE`, counted with `conversions` (primary
  actions only).
- **Meta**: `omni_purchase`. Identical totals across `purchase`, `omni_purchase`,
  `offsite_conversion.fb_pixel_purchase` are the same purchases counted several times:
  that is expected, the rule keeps one.
- **Amazon Ads**: `purchase_14d_click`, purchases within 14 days of a click, the only
  window every ad product reports. `purchase_14d_click_view` adds views (Brands, Display,
  TV); for Sponsored Products the two are equal.
- **A provisional sheet** has no default: no action counts until the user picks one.
  Several attribution windows of one sale (post-click, post-click + post-view) are the
  same purchases: keep one window.

Ask the user to confirm the default or name the action(s) that are purchases. A custom
rule goes in the manifest (`rules.purchase`, `match_kind` `conversion_id` or `category`,
`valid_from` if it only applies from a date) and **replaces** the default of that
platform. For a provisional sheet, `match_kind` is `conversion_id` and `match_value` an
action `id` of the sheet. Generate `--actions` again: `counted_as_purchase` must now be
true exactly on the chosen actions. Never decide it for them.

## 5. Brand and country — `brand-country`

Optional: ask whether they report by brand or country. If yes, list the accounts (their
id and name: the sheet's `hierarchy.account` columns in its `stats.table`, or in the
history table a lookup reads them from) and ask, for each one, its brand and country.
`account_id` in a rule is the platform's account ID as the tables write it. One rule per account, with `valid_from` / `valid_to` when an account changed
brand. The generator refuses two rules overlapping on the same account and dates.
An account without a rule has an empty brand and country: say so, it is not an error.

**Currencies (optional, proposed, never required).** Ask whether the accounts use more
than one currency. If not, skip. If they do, say: the tables keep each account's own
currency, and totals are given per currency. Then offer, once, a converted amount in one
currency, with the daily ECB rates of Quanti's *Exchange Rates* connector. It is a paid
connector the user installs in Quanti: say so before they decide. A no is a fine answer:
go on.

On a yes:

1. Ask the reporting currency (EUR, USD…).
2. Look for the connector already installed: a dataset holding `exchange_rates_daily`
   (`get_schema_context` with `exchange-rates`; the dataset may be a shared view, such as
   `insights_exchange_rates`). `get_table_schema` on it: `base_currency` must include the
   reporting currency, and every currency of the accounts must be there.
3. Not installed: only if the user chooses to, they add the connector in Quanti, with the
   reporting currency as base currency and every currency of the accounts. Status
   `blocked` until its dataset appears, or they go on without conversion: it can be
   turned on later (update.md).
4. Record `currency_conversion`: `dataset`, `connector_account_id` (when it is the
   project's own connector), `to` (the reporting currency), `added_on` (today).

## 6. Preview — `preview`

Complete `manifest.json` (format at the top of `scripts/generate.py`) and show it to the
user as a short table: accounts, platform (shipped or provisional sheet), purchase rule,
brand rules. Then generate the preview
over the last full month:

```
python3 ${CLAUDE_SKILL_DIR}/scripts/generate.py manifest.json --out out/ --preview <first day> <last day>
```

Run `out/preview.sql` with `execute_query` (read-only, nothing is created). It returns,
per connector account: `spend`, `clicks`, `impressions`, `campaign_level_spend` (the
residual), `campaign_spend_all_days`, `campaigns_without_ads_spend`, `purchases`,
`purchase_value`, and two checks of the mapping, `grain_collisions` and
`rows_without_campaign`, which must be 0. For a provisional sheet, read
[provisional-sheet.md](provisional-sheet.md) step 4 before showing anything.

Show it and ask the user to compare with the platform's own interface for the same month
and accounts. Say what to expect:

- `spend` equals the platform's spend, except on days the ad report did not sync.
  `campaign_spend_all_days` higher than `spend` points at those days.
- `campaign_level_spend` is the spend of campaigns without ads (Performance Max): often a
  large share on Google. Without it, totals would be short by that much.
- `campaigns_without_ads_spend` above 0 while `campaign_level_spend` is 0: that spend is
  missing from the tables. The sheet needs the campaign residual.
- `purchases` equals the platform's count for the chosen action(s), in the account's
  attribution setting.
- With a conversion, `currencies_without_rate` must be empty: a currency listed there is
  not selected in the exchange-rates connector, or its history is too short.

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

It must match the preview of step 6, per platform. With a conversion, add
`ROUND(SUM(spend_converted), 2)` and check that `fx_missing` is `ok`. A gap: compare per account, then per
day, before concluding. Then explain the checks of step 8 in plain words (SKILL.md), and
say which ones you expect to stay `missing` for a while (a known sync gap).

## 10. Close — `close`

Tell the user:

- **What to query**: `quanti_agg.llm_agg_ads_report`, one row per day and ad, the same
  columns for every platform. Amounts in the account's currency; with a conversion, also
  in the reporting currency (`spend_converted`). Offer to save a first analysis with `save_use_case`.
- **When it updates**: every day, 1 hour after the project's last connector. The last
  30 days are recomputed (90 for conversions), so late platform corrections land.
- **What to watch**: `llm_agg_quality`. They can ask you "are my ad tables OK?" in any
  conversation.
- **What can change later**: adding an account, a purchase or brand rule, in any
  conversation ("add my second Google Ads account to my ad tables").

Close the run (`run_status: "completed"`).
