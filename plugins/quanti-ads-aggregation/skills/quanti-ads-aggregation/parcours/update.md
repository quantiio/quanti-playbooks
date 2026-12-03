# Change the aggregation tables

For tables already in place (`quanti_agg.llm_agg_ads` exists): add a connector account,
change the purchase rule, add or change a brand and country rule. Each heading is a step;
the slug in backticks is the `step` value for progress calls.

Not covered: **removing a connector account**. Its rows stay in the tables and in the
report after it leaves the manifest; say so and stop.

## 1. Read what is in place — `read`

```
python3 ${CLAUDE_SKILL_DIR}/scripts/generate.py --rebuild-query
```

Run the printed query with `execute_query`. It returns one cell, `manifest`: a JSON
string. Write it **as is** to `manifest.json` (copy, do not retype). It holds the
connector accounts and the rules chosen with the user; the platforms' default purchase
rules are not in it, the generator adds them back.

An error on `origin` or `tables`: the tables were built by a generator older than 0.2.0.
Stop, and point the user to Quanti support.

Show the user the manifest as a short table: accounts, purchase rules, brand rules, and
get a yes that it is what they have today before changing anything.

## 2. The change — `change`

Apply only what the user asks, with the steps of [create.md](create.md):

| Change | How | What happens at the next run |
|---|---|---|
| Add a connector account | create.md step 3 for that account; `added_on` = today | Its whole history is read once, then the 30-day window |
| Purchase rule | create.md step 4. Ask **from when** it applies: with no `valid_from`, it rewrites every past purchase | `is_purchase` is recomputed on the whole history |
| Brand and country | create.md step 5. An account that changes brand: close the old rule (`valid_to`) and open a new one the day after; never edit the old one | The report is rebuilt with the rules of each date |

Never change a value the user did not ask about.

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
