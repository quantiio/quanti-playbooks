# Create attribution tables

Each heading is a step; the slug in backticks is the `step` value for progress calls.
Count about an hour with the user, plus a check the day after.

## 1. Kickoff — `kickoff`

Say in two sentences what they get: for each conversion, the sessions that led to it, and
one table that says how many conversions each channel gets under each model they choose,
updated every day. Draw the diagram of SKILL.md. Check the prerequisites, and stop if one
is missing:

- A Quanti project on **BigQuery**. `create_aggregation_view` does not exist on
  Snowflake: say so plainly and stop.
- The **Quanti tag** (connector *Tag analytics*) on the site, sending conversions with a
  conversion identifier. Another analytics source: not covered by this version, say so.
- Someone who knows **which conversions to attribute**, over how many days a visit may
  count, and how sources are grouped into channels.

Say it now, in one sentence, and wait for a yes: the tables link the sessions of every
visitor, **whatever consent they gave**, and keep visitor and user identifiers; there is
no consent filter in this version.

## 2. Project — `project`

`list_projects`; if several, ask which one. `get_project_context`: warehouse type,
connectors. Then `list_aggregation_views`:

- `quanti_agg.llm_attr_<name>` objects are sets already in place. Show them. The user
  wants to change one: [update.md](update.md). A new set needs a new name (step 6).
- 20 objects already → stop: one must be unregistered first. A set costs one place,
  whatever the number of tables.

## 3. Source — `source`

From `get_project_context`, find the connector account of SKU `webhook-tag-analytics`
and its **dataset** (from the connector account, never guessed). Several tag accounts:
ask which site; one set reads one account. None: stop, the tag is not installed.

Check its two tables with `get_table_schema` (`raw_sessions`, `raw_hits`). The tag is not
always in the semantic layer: if `get_schema_context` or `get_table_schema` return
nothing, check each table with `execute_query` and `dry_run: true` instead:

```sql
SELECT session_id, visitor_id, user_id, datetime, s_source, s_medium, s_campaign, s_content, s_keyword
FROM <dataset>.raw_sessions WHERE datetime >= TIMESTAMP('<7 days ago>')
```

```sql
SELECT conversion_id, visitor_id, user_id, datetime, conversion_value, conversion_type
FROM <dataset>.raw_hits WHERE _quanti_date >= '<7 days ago>'
```

A dry run that passes proves the table and its columns exist; nothing is read or billed.

- `raw_sessions` missing: sessions are not built for this tag. Status `blocked`; point
  the user to Quanti support. Do not rebuild sessions yourself.
- A column missing: stop, give the error as is and point the user to Quanti support.

**Type of `datetime`.** Read the type of the `datetime` column in both tables: it is a
`TIMESTAMP` on current tag accounts and a `DATETIME` on older ones. The generator needs
to know, or every query fails on a type error.

- `TIMESTAMP` in both: nothing to add.
- `DATETIME` in both: add `"datetime_type": "DATETIME"` to `source` in the manifest.
- With the dry runs instead of a schema: the first query above failing with
  `No matching signature for operator >=` naming `DATETIME` and `TIMESTAMP` means
  `DATETIME`. Confirm with the same dry run, `DATETIME('<7 days ago>')` in place of
  `TIMESTAMP(…)`, and check `raw_hits` the same way (`AND datetime >= DATETIME(…)`).
- The two tables differ, or another type: stop, say what you found and point the user to
  Quanti support.

This is not a question for the user and nothing they need to hear about.

Start `manifest.json` (format at the top of `scripts/generate.py`): `source` (`sheet`
`webhook-tag-analytics`, `dataset`, `connector_account_id`, and `datetime_type` when it is
`DATETIME`), `created_on` = today. Fill
the other fields with the defaults of steps 4 to 6 so the generator accepts it; they are
replaced as the user answers.

## 4. Conversions, models and windows — `models`

**Which conversions.** List the conversion types of the last 90 days:

```
python3 ${CLAUDE_SKILL_DIR}/scripts/generate.py manifest.json --out out/ --types <90 days ago> <yesterday>
```

Run `out/types.sql` with `execute_query`. One row per type: `conversions`,
`conversion_value`, `repeated_events` (events ignored because their identifier was
already seen). Ask which types to attribute; `conversion_types: []` keeps them all. A
type that looks like a test: ask, do not decide. No row at all: the tag sends no
conversion identifier; stop and say so.

**Which models.** Explain the five models with the table of SKILL.md and one example of
the user's own (a customer who came three times). Ask which ones they want.

**Which windows.** For each of `post_click`, `first_click` and `assisted`, ask over how
many days — **the user chooses N**; offer 30 when they have no view. Several windows of
one model are fine (30 and 90 days). Never pick a window for them.

**How long a path is.** `lookback_days` is the number of days of sessions kept before a
conversion: by default the longest window, and never less. Only last-click models chosen:
ask, offer 30. Say what it changes: a longer path finds older sessions for
`last_click_non_direct`, and costs more to compute.

**Since when.** Ask from which date they want their conversions: offer 12 months before
today, **12 months at most** (the generator refuses more). `history_start` is that date.
The tag may have been installed later than that: the tables simply start with its data.

## 5. Direct and channels — `channels`

**Direct.** A session is direct when the tag found no source: `source` is `(direct)`.
That is the default (`direct_default` of the sheet): show it, keep it unless the user
wants more (their own domain as a referrer, a payment page…). It matters for
`last_click_non_direct` only.

**Channels.** Ask how they group sources: their existing grouping first (the one of their
reports). They have none: offer a short one — paid search, paid social, email, organic
search, referral, direct, other — as a proposal to correct, not a standard. Write one rule
per channel, in order: the first rule that matches wins, the rest goes to
`default_channel`.

Then check the rules on the last 7 days:

```
python3 ${CLAUDE_SKILL_DIR}/scripts/generate.py manifest.json --out out/ --channels <7 days ago> <yesterday>
```

Run `out/channels.sql`. Show sessions per channel, then the largest `source` / `medium`
pairs of the default channel: each one is a question to the user ("`newsletter` /
`email` is in Other: which channel?"). Repeat until the default channel only holds what
they call other. Values are compared decoded, trimmed and lowercased.

## 6. Name and report level — `naming`

- **Name** of the set: lowercase letters, digits and `_`, 30 characters at most; offer
  `main`. It must not be one of the sets found at step 2. Tables will be
  `quanti_agg.llm_attr_<name>_*`. A name cannot be changed afterwards.
- **Report level**: which columns break the report down, among `channel`, `source`,
  `medium`, `campaign`, `content`, `keyword`. Offer `channel`, `source`, `medium`,
  `campaign`. A finer level makes a larger table, nothing else.

## 7. The plan page — `plan`

Before any number, the user sees what will be built. Follow [plan.md](plan.md): generate
`out/plan.json`, make the artifact from it — the diagram, how a conversion is attributed
with their models, their choices in plain words, and the model of each of the 5 tables,
column by column — and get an explicit yes. A change sends you back to the step it
belongs to; the same artifact is updated.

## 8. Preview — `preview`

Generate the preview over the last 7 full days:

```
python3 ${CLAUDE_SKILL_DIR}/scripts/generate.py manifest.json --out out/ --preview <7 days ago> <yesterday>
```

**First with `dry_run: true`**: show the volume read. Say what it means: a daily run reads
about that much; the first run reads the whole history once (from `history_start`, plus
the path length). Above the 10 GiB limit of `execute_query`, or a query that times out:
preview 2 days instead; do not raise the limit without the user's agreement.

Then run `out/preview.sql` (read-only, nothing is created). It returns:

| Row | Read it as |
|---|---|
| `check` / `conversions` | Conversions of the period, one per identifier |
| `check` / `conversions_without_session` | Conversions no session of the same visitor or user precedes: in no model |
| `check` / `repeated_events_ignored` | Events of an identifier already counted |
| `model` / … | Per model and window: `conversions` attributed, their `conversion_value`, and `sessions` that carry them |

Say what to expect, and check it yourself:

- `last_click`, `last_click_non_direct` and every `first_click` have the **same**
  `conversions`: conversions minus conversions without session. A difference is a bug:
  stop and report it to Quanti support.
- `post_click` has the same conversions or fewer, and more `sessions` than conversions.
- `assisted` counts the conversions that had at least one earlier session in the window.
- `post_click` `sessions` divided by its `conversions` is the average length of a path: a
  few sessions. Hundreds or more: one identifier is shared by many visitors (a test
  account, a placeholder the site sends in place of a user identifier). Do not create
  the set: find the value with the user, and point them to Quanti support.
- `conversions` should be close to the orders of the period in the user's back office,
  for the types kept. A large gap, or many conversions without session: look for the
  cause with the user (conversions sent from a server, a tag missing on some pages)
  before going further.

Get an explicit yes on these numbers.

## 9. Create — `create`

```
python3 ${CLAUDE_SKILL_DIR}/scripts/generate.py manifest.json --out out/
```

`create_aggregation_view` with:

- `project_id`, **`run_daily: true`**;
- `sql` = the content of `out/procedure.sql`, **exactly as the file is** — copy it, do
  not retype, shorten or reformat any part;
- `outputs` = the content of `out/outputs.json`; `columns` = `[]`;
- `description`: the source, the models and windows, in one sentence; `purpose`:
  "Attribution by conversion path, several models"; `business_domain`: "performance".

Check the response: `run_daily` is true and `push_sources` lists the 5 tables. A refusal:

- `aggregation SQL failed` with a permission or access error: the warehouse is the
  client's own and Quanti's account cannot create in it. Stop, give the user the error
  as is and point them to Quanti support. Do not try another SQL.
- `query validation failed`: the generated SQL was changed on the way. Generate again
  and copy the file as is.

## 10. First run — `first-run`

The tables are written by the first run. Offer to start it now; on a yes, call
`sync_connector` with `sku` `aggregation`, `account_id` `aggregation-views` and
`confirm: true`. Once, never again to check: ask the user to tell you when Quanti shows it
finished (the whole history is read once: longer than a daily run).

- `ALREADY RUNNING`: a run is in progress; wait for it, do not call it again.
- The tool is missing or refused: ask the user to open Quanti → project → connector
  *Aggregation Views* → **Sync now** instead.

Then read the checks (query in SKILL.md). Expect a `run` row saying the whole history was
computed. A `block_error` row: its `message` is the cause. No row at all: the run has not
happened or has failed; ask the user what Quanti shows on the connector.

## 11. Check the numbers — `check`

Over the period of step 8:

```sql
SELECT model, window_days, SUM(conversions) AS conversions, SUM(conversion_value) AS conversion_value
FROM quanti_agg.llm_attr_<name>_report
WHERE conversion_date BETWEEN '<first day>' AND '<last day>' AND is_additive
GROUP BY model, window_days ORDER BY model, window_days
```

It must match the preview for those models. A small gap on the last two days is expected
(sessions of the tag settle for 2 days); a larger one: compare per day before concluding.
Models that are not additive are checked in the paths table, one flag at a time (query in
SKILL.md). Then explain the checks of step 10 in plain words.

## 12. Close — `close`

Tell the user:

- **What to query**: `quanti_agg.llm_attr_<name>_report`, always one model and one window
  at a time. Offer to save a first analysis with `save_use_case` (conversions per channel,
  last click against first click).
- **When it updates**: every day, 1 hour after the project's last connector. The
  conversions of the last 7 days are recomputed.
- **What to watch**: `…_quality`. They can ask you "are my attribution tables OK?" in any
  conversation.
- **What can change later**: models, windows, channels, the direct rule, in any
  conversation ("add a 90-day first click to my attribution tables").

Close the run (`run_status: "completed"`).
