# Write a provisional sheet

For an ad platform of the project that has no sheet in `connectors/`. You write its
mapping with the user, in the manifest (`sheets.<sku>`); the generator checks it and writes
the SQL, as for a shipped sheet. The preview against the platform's own interface is what
proves it right: a provisional sheet is never trusted before that.

Say it to the user in one sentence: "This plugin has no ready-made mapping for this
platform's tables yet: we will build it together, and check it against its interface
before anything is created."

## 1. Is it an ad platform?

A connector of family `advertiser` is not always one: some are search or consent tools.
It is an ad platform if one of its reports has **a spend per day** (cost, spend,
`advertiser_cost`…). If none has: say it is not an ad platform for these tables and leave
it out.

## 2. Find its reports

`list_connector_reports` with the SKU, then `get_schema_context` on the account's dataset,
then `get_table_schema` on each candidate. **Every column name of the sheet comes from
`get_table_schema`**, never from memory or from another platform.

Pick:

| Role | What to look for |
|---|---|
| `stats.table` | The daily report at the **finest level that has spend**: ad, else ad group / ad set, else campaign |
| `campaign_stats` | The daily campaign report, when there is one: it feeds the checks and the residual |
| lookups | History / dimension tables (`*_history`) holding what the report row lacks: parent IDs, names, currency |

Look at every report with spend, not only the first one: some platforms split their spend
over several reports with the same columns (one per ad product, per format). Reading one
of them misses the others; a union reads them all (below).

## 3. Write the sheet

```json
{
  "sku": "<the SKU>", "status": "provisional", "sheet_version": 1,
  "source": {"date_column": "<day of delivery>", "partition_column": "_quanti_date",
             "dedup_order": "_quanti_loaded_at"},
  "hierarchy": {
    "account":  {"id": "<column>", "name": "<column>"},
    "campaign": {"id": "<column>", "name": "<column>"},
    "adgroup":  {"id": "<column>", "name": "<column>"},
    "ad":       {"id": "<column>", "name": "<column>"}
  },
  "lookups": {
    "<report table>": [
      {"table": "<history table>", "on": "<its id column>", "key": "<column of the row>",
       "columns": {"<alias>": "<its column>"}, "latest_by": "_quanti_loaded_at"}
    ]
  },
  "currency": {"column": "<column or lookup alias>"},
  "stats": {"table": "<report>", "grain": ["<the unique_key of the report, whole>"],
            "metrics": {"spend": {"column": "<column>", "divide_by": 1000000},
                        "clicks": {"column": "<column>"}, "impressions": {"column": "<column>"}}},
  "campaign_stats": {"table": "<campaign report>", "grain": ["<date column>", "<campaign id>"]},
  "campaign_residual": {"enabled": false},
  "conversions": {
    "shape": "columns",
    "actions": [{"id": "<column>", "name": "<plain label>", "count": "<column>",
                 "value": {"column": "<column>", "divide_by": 1000000}}],
    "purchase_default": []
  },
  "recompute_window_days": {"stats": 30, "conversions": 30}
}
```

Rules, each one learned on real data:

- **Levels.** `account` and `campaign` are required; leave out `adgroup` or `ad` when the
  platform has none (rows then carry the finest level, e.g. `level = 'adgroup'`). A `name`
  is optional: leave it out rather than guess.
- **Lookups.** When the report row has only the finest ID (or no names, no currency), a
  lookup brings the latest row of a history table. A lookup can use, as `key`, an alias an
  earlier lookup of the same table brought: ad → its ad group → its campaign. An alias
  must not be a column of the report itself (choose `h_campaign_id`, not `campaign_id`).
  `"partitioned": true` only if `get_table_schema` gives the history table a
  `partition_column`. The campaign report needs its own lookups if it lacks the names the
  hierarchy uses.
- **Units.** A column in micros (`*_micros`, `*_micro_dollar`) gets `divide_by: 1000000`,
  for spend and for conversion values.
- **Grain.** The `unique_key` that `get_table_schema` gives for the report, whole, never a
  subset. Without one: date + **every ID of the hierarchy the row carries** (account,
  campaign, ad group, ad), plus every column the report is split by (device, network,
  category…). Never the finest ID alone: on some platforms one ad ID sits in several
  campaigns (a Google Ads experiment copies its ads, same ID), and deduplicating on it
  drops one of the rows. The preview tells you if a column is missing (`grain_collisions`).
- **Conversions.** `shape: columns`: each conversion column you declare becomes an action.
  Declare the purchase-like columns, one per attribution window if there are several.
  `purchase_default` stays `[]`: the user picks at step 4 of create.md. A platform without
  conversion columns: `{"shape": "none"}`.
- **Several reports, one spend.** When the spend is split over reports of the same
  level, declare a union and use its name as `stats.table`:
  `"unions": {"<name>": [{"table": "<report 1>", "columns": {"<common name>": "<its column>"}}, {"table": "<report 2>", "columns": {...}}]}`.
  Every report maps the same common names (date, IDs, names, currency, metrics,
  conversion columns); the sheet then reads only those. Each row carries `source_table`,
  the report it comes from: add it to the grain. The generator reads the reports the
  dataset has, at least one. A worked example: `connectors/amazon-ads.yaml`.
- **Residual.** Start with `campaign_residual.enabled: false`; the preview says whether it
  is needed (step 4 below).

Copy the sheet into the manifest under `sheets.<sku>`. One sheet per SKU, for every
account of that SKU.

## 4. Check it with the preview

The generator refuses a sheet it cannot use (`manifest error:` names the field). Then
create.md step 6 runs the preview. For a provisional sheet, read these columns first:

| Column | Must be | Otherwise |
|---|---|---|
| `grain_collisions` | 0 | The grain misses a split column: deduplication would drop real rows. Find it in the schema, add it |
| `rows_without_campaign` | 0 | A lookup finds nothing: wrong `on`/`key`, or the history table is not synced |
| `campaigns_without_ads_spend` | 0, or the residual on | Campaigns that never had an ad row (catalog, automated campaigns). Turn on `campaign_residual` and give `conversions.residual` the campaign report: without it, that spend and its purchases are missing |
| `spend` vs `campaign_spend_all_days` | Equal once the residual is on | A day the ad report did not sync, or a split the campaign report does not have |

Seen in staging: on one platform, campaigns without ad rows carried 28 % of the spend and
92 % of the purchases. The preview showed it; nothing else would have.

Then the user compares `spend`, `clicks`, `impressions` and, after step 4 of create.md,
`purchases` with the platform's interface for the same month. A gap you cannot explain:
stop. A provisional sheet is never created on a number the user has not recognised.

## 5. What to tell the user

- The tables show this platform as `sheet_status = 'provisional'` in `llm_agg_manifest`:
  mapped with them, checked by the preview, not certified by Quanti.
- The sheet is stored with the tables: any later conversation can read it back and change
  it (update.md).
