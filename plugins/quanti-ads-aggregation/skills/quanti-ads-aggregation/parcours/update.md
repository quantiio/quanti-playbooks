# Change the aggregation tables

For tables already in place (`quanti_agg.llm_agg_ads` exists): add a connector account,
change the purchase rule, add or change a brand and country rule, correct a provisional
sheet. Each heading is a step; the slug in backticks is the `step` value for progress
calls.

Not covered: **removing a connector account**. Its rows stay in the tables and in the
report after it leaves the manifest; say so and stop.

## 1. Read what is in place — `read`

```
python3 ${CLAUDE_SKILL_DIR}/scripts/generate.py --rebuild-query
```

Run the printed query with `execute_query`. It returns one cell, `manifest`: a JSON
string. Write it **as is** to `manifest.json` (copy, do not retype). It holds the
connector accounts, the provisional sheets and the rules chosen with the user; the
platforms' default purchase rules are not in it, the generator adds them back.

An error on `sheet` (unrecognized name): the tables were built by generator 0.2.0, which
had no provisional sheets. Print the query again with `--rebuild-query --without-sheets`
and run that one. An error on `origin` or `tables`: older than 0.2.0; stop, and point the
user to Quanti support.

Show the user the manifest as a short table: accounts, platform (shipped or provisional
sheet), purchase rules, brand rules, and get a yes that it is what they have today before
changing anything.

## 2. The change — `change`

Apply only what the user asks, with the steps of [create.md](create.md):

| Change | How | What happens at the next run |
|---|---|---|
| Add a connector account | create.md step 3 for that account; `added_on` = today. A platform with no sheet yet: [provisional-sheet.md](provisional-sheet.md) | Its whole history is read once, then the 30-day window |
| Correct a provisional sheet | Change `sheets.<sku>` only where the user or the preview says, then [provisional-sheet.md](provisional-sheet.md) step 4 | Only the recompute window is rewritten: see below |
| Apply a corrected shipped sheet (the plugin was updated) | Nothing to change in the manifest: the generator reads the shipped sheet of this version. `sheet_version` in `llm_agg_manifest` lower than the one in `connectors/<sku>.yaml` = tables built on the old sheet | Only the recompute window is rewritten: see below |
| A platform with a provisional sheet now has a shipped one (`manifest error: a sheet is shipped for '<sku>'`) | Remove `sheets.<sku>` from the manifest: the shipped sheet applies. Run the preview and compare it with the old tables before creating | Rows change (IDs, grain, reports read): read the history again, see below |
| Convert amounts into one currency, change the currency, stop converting | create.md step 5, *Currencies*: add, change or remove `currency_conversion`. Proposed, never pushed | The report is rebuilt whole: every day converted at once, nothing to delete |
| Purchase rule | create.md step 4. Ask **from when** it applies: with no `valid_from`, it rewrites every past purchase | `is_purchase` is recomputed on the whole history |
| Brand and country | create.md step 5. An account that changes brand: close the old rule (`valid_to`) and open a new one the day after; never edit the old one | The report is rebuilt with the rules of each date |

Never change a value the user did not ask about.

**A corrected sheet, provisional or shipped, rewrites only the recompute window** (30 days, 90 for conversions):
older days keep what the old sheet wrote. When the correction changes what rows are
(levels, IDs, lookups, grain, residual turned on, a unit), the history of that platform
must be read again. Say so, and give the user these statements to run in the BigQuery
console, once, before the next run (Quanti's tools cannot delete):

```sql
DELETE FROM quanti_agg.llm_agg_ads_stats WHERE source_dataset = '<dataset>' AND date >= '1970-01-01';
DELETE FROM quanti_agg.llm_agg_ads_conversions WHERE source_dataset = '<dataset>' AND date >= '1970-01-01';
DELETE FROM quanti_agg.llm_agg_ads_dim WHERE source_dataset = '<dataset>';
```

The next run finds no row for that dataset and reads its whole history again, with the
new sheet. One block of three per dataset of that platform.

## 3. Preview — `preview`

create.md step 6, over the last full month. For a rule change, show the totals before
and after: generate the preview once from the manifest of step 1 and once from the new
one. The user says yes to the difference.

## 4. Replace — `replace`

create.md step 7. The generator writes `CREATE OR REPLACE PROCEDURE`: the procedure is
replaced, the tables and their history stay. **`run_daily: true` again**: without it,
Quanti stops running the procedure.

## 5. Run and check — `check`

create.md steps 8 and 9 (the run with `sync_connector` on a yes, the checks, the numbers). For an added account,
check its rows are in the report over the whole period it has data. For a rule change,
check the report's totals match the "after" of step 3. Close the run.
