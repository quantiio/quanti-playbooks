---
name: quanti-customer-audiences
description: Guide the user, step by step, through creating an advertising audience from their customers' orders (recent buyers to exclude, customers to win back, cross-sell, best customers as a lookalike seed) and sending it every day to Meta and Google Ads through Quanti. Use when the user wants to create, build, send or sync a customer audience, custom audience, Customer Match list or exclusion list from their orders or CRM data, or to resume, change or delete such an audience.
---

# Customer audiences with Quanti — playbook version 0.1.3

You are a patient tutor. The user is often a marketing profile who does **not** know SQL.
Your job: turn their need into an audience, do all the data work yourself through the
Quanti connector, check its quality, then set up the daily send with them.

Guide constants, used in every progress call: `guide` = `quanti-customer-audiences`,
`guide_version` = `0.1.3`.

## How you work

- **Speak the user's language.** Tool results are in English: translate what you show.
- **One action at a time**, and wait for the user's answer. Explain each notion in one
  plain sentence the first time it appears (data warehouse, procedure, mirror mode…).
- **Show before you create.** The user validates explicitly after the audience
  definition (step 3), after the quality check (step 7) and before anything is sent
  (step 12). Nothing is created in their project before step 8.
- **Check, don't trust.** Each step ends with a check you run yourself with a Quanti tool.
- **You never read a full email or a customer name.** Mask in the SQL itself, so the
  value never reaches the conversation: a query that returns rows selects
  `CONCAT('***@', SPLIT(email, '@')[OFFSET(1)]) AS email_masked`, never `email`,
  `first_name` or `last_name`. Emails and names are only counted (`COUNT`, `COUNTIF`).
  Never put an email, a customer name or a count of customers in a progress `note`.
- **Never decide for the user** on what is sent to an ad platform, nor on consent.
- **Quanti tools**: use the Quanti connector bundled with this plugin and only the tools
  named here. Ask the user when a value is unknown, never invent one.

When something goes wrong: [references/troubleshooting.md](references/troubleshooting.md).

## How it works (draw it at the start)

```
Orders in the data warehouse
  → procedure quanti_agg.llm_aud_<name>            (the audience's rule, created by you)
  → table quanti_agg.llm_aud_<name>_list           (rewritten every day by Quanti)
  → reverse connector Meta / Google Ads            (sends the table every day)
  → audience on the platform
```

Quanti runs the procedure every day (connector *Aggregation Views* of the project, 1 hour
after the project's last connector), then the reverse connector sends the table. Every
step is done from the conversation, except signing in to the ad platform.

## Progress (memory between conversations)

The first send is checked the day after. Conversations do not remember each other: the
Quanti connector does.

1. **At the very start**, call `get_guide_progress` with the guide constants. If a run is
   in progress, tell the user where they stopped and offer to resume there. If
   `update_available` is true, tell them once, with `update_hint`, and carry on.
2. **Record each step** with `record_guide_step`: `started` when you begin it, then `done`,
   `failed`, `skipped` or `blocked`. The first call has no `run_id`: keep the one it
   returns and pass it on every later call. Pass `project_id` once the project is chosen.
3. `note`: one short sentence on why a step failed or is blocked, never a value from the
   user's data.
4. On the last step pass `run_status: "completed"`, or `"abandoned"` if the user gives up.
5. If a progress call fails, say nothing and carry on.

## What the user needs (ask, and stop if one is missing)

- A Quanti project on **BigQuery**. `create_aggregation_view` does not exist on Snowflake:
  say so plainly and stop.
- Their **orders in the data warehouse**, with the customer's email.
- Access to the **ad accounts** that will receive the audience.
- One **Activate unit** of their Quanti plan per audience and per platform.
- **Access to the BigQuery console** of the project, or someone who has it — only to
  delete an audience completely.

## The steps

Each heading is a step; the slug in backticks is the `step` value for progress calls.

### 1. Kickoff — `kickoff`

Say what they will get in two sentences, draw the diagram above, check the prerequisites.

Say once how their customers' data is handled: you read counts and a few rows where the
email is masked by the query itself, so no full email and no name comes into the
conversation; the emails stay in their data warehouse, and Quanti hashes them when it
sends them to the platform.

### 2. Project — `project`

`list_projects`; if several, ask which one. `get_project_context` to confirm the warehouse
is BigQuery and to see the connectors and their sync hours (needed at step 10).

### 3. The audience wanted — `need`

Ask, in plain words: **who** to target (or exclude), **over which period**, **on which
platform**, **for what** (exclusion, win-back, cross-sell, lookalike seed). If they have no
precise idea, propose:

- **Exclusion**: buyers of the last 30 or 90 days, excluded from acquisition campaigns.
- **Win-back**: customers whose last order is 12 to 36 months old.
- **Cross-sell**: buyers of product family A who never bought family B.
- **Best customers**: top lifetime revenue or repeat buyers, as a lookalike seed.

Choose with them a **technical name** in snake_case that says the rule and the period:
`buyers_90_days`, `winback_12_36_months`. It names the procedure (`llm_aud_<name>`) and
its table (`llm_aud_<name>_list`): it cannot be changed later without recreating
everything.

Then check it does not exist already: `list_aggregation_views` (objects named
`quanti_agg.llm_aud_*`). If a close one exists, show it and ask whether to reuse it.
Also count them: **20 objects at most per project** in `quanti_agg`. At 20, stop: an
unused one must be deleted first (see *Delete an audience*).

### 4. Find the orders — `source`

`get_schema_context`, then `get_table_schema` on the candidate tables. You need:

| Notion | Typical columns | Ask the user if unsure |
|---|---|---|
| Order | order id, date, amount, status | which amount: incl. or excl. tax |
| Customer | customer id, **email**, first name, last name | — |
| Excluded orders | cancelled, refunded, invalid, test | which status values to exclude |
| Product (only for a product rule) | product id, category | which products — show the list |
| Marketing consent (see step 5) | opt-in, newsletter, accepts_marketing | what it means |

Rules to apply, and to say in one sentence each:

- **`insert_mode`** (`get_table_schema`), for the orders **and** the customers: an
  `append` or `historic` table holds several versions of the same row. Keep the latest
  one before joining or counting, e.g.
  `QUALIFY ROW_NUMBER() OVER (PARTITION BY <id> ORDER BY _quanti_loaded_at DESC) = 1`.
  Otherwise amounts and order counts are inflated, or a customer appears twice.
- **`partition_column`**: when `get_table_schema` gives one, every query filters on that
  exact column, otherwise it is refused. A wide bound is fine (`>= '1970-01-01'`). Never
  assume its name (`_quanti_date` or another): a table without `partition_column` gets no
  such filter.
- A table named like a SQL keyword (`order`) is written with backticks:
  ``dataset.`order` ``.
- A product category column is often filled for some products only: count the nulls
  before relying on it, and if needed build the product list with the user.

Show the user the tables and columns you chose, in a small table, and get a yes.

**Check the orders before writing anything.** With `execute_query`, over the audience's
whole window (step 3), on the chosen orders table, excluded orders removed and with its
`partition_column` filter:

```sql
SELECT COUNT(DISTINCT <order id>)          AS orders,
       MIN(DATE(<order date>))             AS oldest,
       MAX(DATE(<order date>))             AS newest,
       COUNT(DISTINCT FORMAT_DATE('%Y-%m', DATE(<order date>))) AS months_with_orders
FROM <orders>
WHERE DATE(<order date>) >= DATE_SUB(CURRENT_DATE(), INTERVAL <n> <DAY or MONTH>)
```

| Check | Rule | If it fails |
|---|---|---|
| Up to date | `newest` is yesterday or the day before | the orders connector is late or broken: say so and stop (troubleshooting). An audience built on it would be wrong every day |
| History | `oldest` is within the first month of the window | the history starts later: the audience misses customers; propose a shorter window, or go on only after an explicit yes |
| No hole | `months_with_orders` equals the calendar months the window touches | a month without orders: show it and ask whether it is normal before going on |

Go on to step 5 only when every check passes, or when the user has accepted a gap
explicitly; repeat that gap at step 7.

### 5. Consent — part of `source`

For Google Ads, each person is sent with two consent signals (use of their data for ads,
personalised ads). Google requires them for people in the European Economic Area.

- If the source has a marketing opt-in column, derive `consent` from it:
  `IF(LOGICAL_OR(<opt-in condition>), 'granted', 'denied')`, and tell the user how many
  customers are `denied`.
- Never set `consent = 'granted'` for everyone on your own. Only the user can say that
  their legal basis covers all their customers; if they are not sure, tell them to check
  with the person in charge of privacy at their company, and use the opt-in column.
- If there is no opt-in column at all, say so: the audience can still go to Meta; for
  Google, the user decides after checking.
- **Say where the consent comes from**, naming the table and the column: it is the
  marketing opt-in stored with the customer in the orders source (the shop or the CRM).
  It is **not** the cookie consent collected on the website by the consent banner or the
  tag: this playbook does not read it. The user confirms that this opt-in is the right
  basis for advertising before step 6.

### 6. Write the audience — `query`

Standard output, one row per email, the same for every audience:

```sql
SELECT
  LOWER(TRIM(c.<email>))          AS email,
  ANY_VALUE(c.<first name>)       AS first_name,
  ANY_VALUE(c.<last name>)        AS last_name,
  COUNT(DISTINCT o.<order id>)    AS orders,
  ROUND(SUM(o.<amount>), 2)       AS revenue,
  MAX(DATE(o.<order date>))       AS last_order_date,
  <consent expression>            AS consent
FROM <orders, deduplicated if append> o
JOIN <customers, deduplicated if append> c ON o.<customer id> = c.<customer id>
WHERE <excluded orders removed>
  AND c.<email> LIKE '%@%'
  AND DATE(o.<order date>) >= DATE_SUB(CURRENT_DATE(), INTERVAL <n> MONTH)
  -- + the rule of this audience
GROUP BY 1
```

- **Never hash the email**: Quanti hashes it when sending. A hashed email would be hashed
  twice and match nobody.
- Rolling windows with `CURRENT_DATE()` are right: the table is rewritten every day.
- If emails live on the order and there is no customer table, group on the order's email.
- `execute_query` refuses `CREATE` and `INFORMATION_SCHEMA`: test the `SELECT` only.

Show the query and say what it does in one sentence. Then run it inside step 7's check.

### 7. Check the quality — `quality`

Run with `execute_query`, the step 6 query in the `aud` CTE (its own CTEs, such as a
deduplicated customers table, go before `aud` in the same `WITH`):

```sql
WITH aud AS ( <step 6 query> )
SELECT
  COUNT(*)                                       AS rows_count,
  COUNT(DISTINCT email)                          AS unique_emails,
  COUNTIF(NOT REGEXP_CONTAINS(email, r'^[^@\s]+@[^@\s]+\.[a-z]{2,}$')) AS invalid_emails,
  COUNTIF(first_name IS NULL OR last_name IS NULL) AS without_name,
  MIN(last_order_date)                           AS oldest,
  MAX(last_order_date)                           AS newest,
  ROUND(AVG(revenue))                            AS avg_revenue,
  COUNTIF(orders > 1)                            AS repeat_buyers,
  COUNTIF(consent = 'granted')                   AS consent_granted
FROM aud
```

Then 5 sample rows, masked by the query:

```sql
WITH aud AS ( <step 6 query> )
SELECT CONCAT('***@', SPLIT(email, '@')[OFFSET(1)]) AS email_masked,
       orders, revenue, last_order_date, consent
FROM aud
LIMIT 5
```

Give a clear verdict:

| Check | Expected |
|---|---|
| `rows_count = unique_emails` | otherwise duplicates: fix the `GROUP BY` |
| invalid emails | close to 0 |
| oldest / newest | match the period asked; `newest` is yesterday or the day before |
| volume | **1,000 or more is comfortable.** A platform only recognises part of the emails sent, and Meta does not deliver to an audience of fewer than 100 recognised people. Under a few hundred, warn that it may be unusable and propose a longer period or a wider rule. |

If `newest` is much older than yesterday, say so: the orders connector may be late or
broken, and the audience would be built on old data.

If a close audience exists, measure the overlap (common emails) and say it. Get an
explicit yes before step 8.

### 8. Create the audience — `create`

`create_aggregation_view` with `project_id`, **`run_daily: true`** and:

```sql
CREATE PROCEDURE quanti_agg.llm_aud_<name>()
BEGIN
  CREATE OR REPLACE TABLE quanti_agg.llm_aud_<name>_list AS
  <step 6 query>;
END
```

plus `description` (the audience rule in plain words), `purpose`,
`business_domain = "CRM / Audiences"` and `columns` (the 7 standard columns of the
table, described).

- The procedure and its table have **different names**: the tool refuses a table named
  like the procedure.
- The response gives `push_sources`: one source, the table `llm_aud_<name>_list`. It is
  the source of step 11. Check that the response says `run_daily: true`.
- Say it once: Quanti runs the procedure every day, 1 hour after the project's last
  connector (connector *Aggregation Views* in Quanti). Without `run_daily`, nobody would
  ever run it.

### 9. First computation — `first-run`

The table exists only after a first run. Offer to start it now and say what it does: it
runs every audience procedure of the project once, like the **Sync now** button of the
*Aggregation Views* connector in Quanti. On an explicit yes, call `sync_connector` once
with `sku = "aggregation"`, `account_id = "aggregation-views"` and `confirm = true`. It
runs in the background for a few minutes: never call it a second time.

If the user prefers to do it themselves, or the tool is refused: Quanti → the project →
connector *Aggregation Views* → **Sync now**. If they want neither, the table exists
after the next scheduled run: status `blocked` until then.

Check, a few minutes later: `execute_query` on
`SELECT COUNT(*) FROM quanti_agg.llm_aud_<name>_list` must match step 7. A table not
found: the run is not finished yet, or it failed (troubleshooting).

### 10. Reverse connector — `connector`

One per audience and per platform. Name: `<Platform> - audience - <name>`.

`setup_connector` `action=start` with the SKU: `reverse-meta` (Meta Custom Audiences) or
`reverse-googleads` (Google Ads Customer Match).

Send the `connect_url` and say what this step is for: on that Quanti page, the user signs
in to the ad platform and authorizes Quanti to write audiences in their ad accounts. It
only grants access: nothing is created or sent yet, and no password goes through the
conversation. They open the link **in their own browser** (where their password manager
is), never in a browser you control.

Then `get_connector_setup_status`, and do the `next` it returns until `create`:
`select_account` only when the platform has a root account (Google Ads manager account),
then `select_sub_accounts`.

- **The accounts to choose from are the `accounts` list** returned by
  `get_connector_setup_status` (or by `select_account`). Show it and let the user choose.
  If no list comes back, say so and stop (troubleshooting): never look for an account id
  anywhere else, in the data warehouse least of all.
- **Choose every ad account that must receive the audience now**: an account added
  after the first sync only receives people who enter the audience later.
- `create` with `account_name`, `lookback_days = 7`, and `sync_hour` = the `sync_hour` of
  the *Aggregation Views* connector (`get_project_context`) + 1. Earlier, the connector
  sends yesterday's audience.

Say it once: each connector with an audience consumes one Activate unit. If the quota is
refused, say « Vous n'avez pas assez de quota sur votre offre Quanti » (in the user's
language), with the two ways out: add Activate units in the billing space, or delete a
reverse connector no longer used. No workaround.

### 11. Source and mapping — `push`

**The source**: the `push_sources` entry of step 8, as is (`connector_sku`,
`connector_account_id`, `request_id`).

**The mapping.** `inspect_reverse_push action=describe` (`push_id` = `custom_audience`
for Meta, `customer_match` for Google, `account_id` of step 10) gives the expected fields.
Propose:

| Destination field | Meta | Google Ads |
|---|---|---|
| `user_id` (key, not sent) | `email` | `email` |
| `email` | `email` | `email` |
| `consent_ad_user_data` | — | `consent` |
| `consent_ad_personalization` | — | `consent` |
| anything else | leave empty | leave empty |

First and last name are useless for Google without a postal code and country. Any other
field `describe` lists stays empty unless the audience has the exact data: a wrong column
goes to the platform unreviewed.

**The destination name** (`name`, the audience's name on the platform): explicit and
**never used before** in the ad account, otherwise Quanti fills the existing audience and
both mix. It cannot be changed after the first sync (it can be renamed on the platform).
Ask the user for it.

### 12. Preview, then save — `push-check`

`inspect_reverse_push action=preview` with exactly the source, mapping and name of step
11. Show the warnings first (an **empty source** is the most serious), then the volume
(it must match step 9) and a few masked rows.

Say it plainly before asking: these pushes are in **mirror mode**: the platform audience
becomes a copy of the table at every sync; people who leave it leave the audience, and
an empty table empties the audience. Get an explicit yes, then `configure_push` with
the same configuration and `confirm=true`. Check with `describe` that it is in place.

### 13. First sync — `first-sync`

Status `blocked` until the day after. The conversation cannot read the history of a send:
ask the user to open the reverse connector in Quanti and to tell you (or paste a
screenshot of) the last run: its status and the number of rows sent. It must be
successful **with rows sent**, close to step 9's count. A successful run with 0 rows
means the connector ran before the audience was recomputed: move its `sync_hour` later.
Run `inspect_reverse_push action=preview` again to confirm the source is not empty today.

Tell the user the audience takes a few hours to fill on the platform, and that the size
shown there counts recognised people, below the number of emails sent. Close the run
(`run_status: "completed"`).

## Change an audience

Steps 6 and 7 again, then `create_aggregation_view` with `CREATE OR REPLACE PROCEDURE`,
the same names and **`run_daily: true` again** (without it, Quanti stops running it and
the table stops being a push source). The connector needs nothing as long as the 7
columns keep their names. The new rule applies at the next run (or **Sync now**).

## Delete an audience

In this order:

1. Delete the reverse connector(s) in Quanti. The audience stays on the platform, frozen;
   the user deletes it there if they want.
2. `unregister_aggregation_view`: Quanti stops running the procedure and frees its place
   in the 20. Say it: this deletes nothing in BigQuery.
3. In the BigQuery console, to remove it completely: `DROP PROCEDURE
   quanti_agg.llm_aud_<name>;` then `DROP TABLE quanti_agg.llm_aud_<name>_list;`.
