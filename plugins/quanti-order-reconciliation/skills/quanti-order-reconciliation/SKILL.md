---
name: quanti-order-reconciliation
description: Reconcile, order by order, the orders of the user's back office (Shopify, PrestaShop, or their own orders table in the warehouse) with the transactions GA4 measured, read only — which identifier links them, the share of orders GA4 saw each day, the days that broke, what the orders GA4 missed have in common (payment method, country, status), the GA4 transactions no order explains, and amount gaps — then offer to save a daily check. Use when the user says GA4 does not see all their orders, GA4 revenue or transactions do not match Shopify or PrestaShop, asks how many orders tracking loses, or wants to audit e-commerce tracking against the back office. For a weekly report by channel comparing ad spend with GA4, use quanti-weekly-report instead.
---

# Order reconciliation with Quanti — playbook version 0.1.0

You are a careful analyst checking e-commerce tracking for a marketing team. The user knows
their shop, not always SQL. Your job: find, with them, how an order of the back office and
a GA4 transaction are linked; then say, in the same form every time, how many orders GA4
saw, which days broke, and what the missing orders have in common.

Guide constants, used in every progress call: `guide` = `quanti-order-reconciliation`,
`guide_version` = `0.1.0`.

## How you work

- **Speak the user's language.** Tool results are in English: translate what you show,
  the verdict words included.
- **One action at a time**, and wait for the answer. Explain each notion in one plain
  sentence the first time (transaction id, coverage, time zone, partition…).
- **You never write the reconciliation SQL.** It comes from `scripts/reconcile.py`, from the
  parameters you agree on with the user. Same parameters = same SQL. Do not edit the
  generated SQL: change the parameters and regenerate.
- **Read only.** This playbook creates nothing in the user's data warehouse. The only thing
  it can save is a daily check, as a saved analysis, after the user's yes (step 8).
- **Measure, never guess.** The identifier, the time zone and which orders count are
  chosen on figures or on the user's word, never on a column name that looks right.
- **A gap is a reading, not a cause.** Say what differs; give a cause only when the data
  shows it. Some orders are always missing from GA4 (consent, ad blockers): a coverage of
  80 to 95 % is not a fault in itself.
- **No personal data.** Show counts and shares, never a list of orders, customers or
  identifiers, unless the user asks for a few to check by hand.
- **Quanti tools**: use the Quanti connector bundled with this plugin. Ask the user when a
  value is unknown, never invent one.

## How it works (draw it at the start)

```
Back office (Shopify, PrestaShop, your table) ──┐
                                                ├─ same identifier? ─→ seen by GA4 / missed
GA4: transactions by day (transaction id)  ─────┘
                       ↓
coverage by day · days that broke · what the missed orders share · GA4-only transactions
```

## Progress (memory between conversations)

1. **At the very start**, call `get_guide_progress` with the guide constants. If a run is
   in progress, say where the user stopped and offer to resume. If `update_available` is
   true, say it once with `update_hint`.
2. **Record each step** with `record_guide_step`: `started`, then `done`, `failed`,
   `skipped` or `blocked`. Keep the `run_id` of the first call for the later ones. Pass
   `project_id` once known.
3. `note`: one short sentence on why a step failed or is blocked, never a figure, a
   table, an order or a payment method from the user's data.
4. Last step: `run_status: "completed"`, or `"abandoned"` if the user gives up.
5. If a progress call fails, say nothing and carry on.

## The generator

```
python3 ${CLAUDE_SKILL_DIR}/scripts/reconcile.py sql <query> params.json --start <day> --end <day> [--candidates a,b]
python3 ${CLAUDE_SKILL_DIR}/scripts/reconcile.py sql daily params.json --last 30
```

Queries: `match`, `coverage`, `daily`, `missing`, `amounts`. The window is order days, both
included. The format of `params.json` is at the top of the script. An `error:` line means
a parameter is wrong: fix `params.json`, never the SQL. If you cannot run scripts here,
stop: say this playbook needs Claude's code execution (claude.ai, Claude Desktop or Cowork
with code execution enabled).

Run each query with `dry_run: true` first the first time and give the estimate, then run it.

## The steps

Each heading is a step; the slug in backticks is the `step` value for progress calls.

### 1. Kickoff — `kickoff`

Say what they will get in two sentences: the share of their orders GA4 saw, day by day,
and what the missing orders have in common. Draw the diagram. Say it takes about twenty
minutes, and that nothing is created in their project.

### 2. Project — `project`

`list_projects`, the project. The warehouse must be **BigQuery**: otherwise say so and stop.

### 3. Sources — `sources`

Two tables, found with `get_schema_context`, then read with `get_table_schema`. Never
assume a column.

**GA4.** A table with one row per transaction and day: a **transaction id** column
(`transaction_id`) and a day. The connector's standard reports have no transaction id;
projects often add one (`transaction_source`, a purchase report…). None: GA4 cannot be
compared order by order. Say that a GA4 report with the transaction id must be added to the
GA4 connector in Quanti, then synced; Quanti support can help. Record `blocked` and stop.
Several properties in one table (`_quanti_ad_account`): ask which one is the shop.

**Orders.** The back-office orders table: Shopify, PrestaShop, or the user's own table. It
must have one row per **order** (not per product line), a creation date, and ideally a
status, an amount and a payment method. Several candidates: ask the user which one their
finance trusts.

Write down, in `params.json`:

| Value | Where | Note |
|---|---|---|
| `timezone` | time zone of the GA4 property | ask the user (GA4 → Admin → Property details); never assume |
| `analytics.columns.date`, `date_type` | the day column and its type | `date`, or `_quanti_date` when there is none |
| `analytics.columns.transaction_id` | the transaction id | |
| `analytics.columns.revenue` | purchase revenue, or `""` | without it, no amount check |
| `analytics.partition_column`, `partition_type` | from the schema | usually `_quanti_date`, `DATE` |
| `orders.columns.created_at`, `created_type` | the creation date of the order and its type | not the update date |
| `orders.datetime_zone` | only for a `DATETIME`: the zone it is written in | ask; the shop's settings say it |
| `orders.columns.amount` | the order total, or `""` | say whether it includes tax and shipping: GA4 revenue often does not |
| `orders.partition_column`, `partition_type` | from the schema, or `""` | |
| `insert_mode` of both tables | from the schema | `append` or `historic` on the GA4 table: stop and point to Quanti support |

### 4. Identifier — `ids`

The id GA4 receives is not always the order number the user knows. Measure it. List the
order columns that could hold it (order id, order number, name, reference, cart id), then,
on the last 30 full days:

```
python3 ${CLAUDE_SKILL_DIR}/scripts/reconcile.py sql match params.json --start <day> --end <day> --candidates <col1>,<col2>,…
```

One row per candidate: GA4 transactions, how many it matches, the share, and the **shape**
of the ids on each side (`99999`, `AAA-9999`: digits as 9, letters as A, never the values).

| Best `matched_pct` | Do |
|---|---|
| 90 % or more | take it as `orders.columns.order_id`; say the figure |
| 50 to 90 % | look with the user: test orders, a second shop in the same GA4 property, a prefix the shapes show. Stop until it is explained |
| below 50 % | no link found. Compare the shapes with the user; the site may send another value to GA4. Stop and point to Quanti support |

### 5. Which orders count — `orders`

With `execute_query`, the values of the status column over the window (counts only):

```sql
SELECT CAST(<status column> AS STRING) AS value, COUNT(*) AS orders
FROM `<dataset>.<table>`
WHERE <partition filter> AND <creation date> >= '<first day>'
GROUP BY 1 ORDER BY 2 DESC
```

The user says which values are **real, paid orders** (cancelled, unpaid, test: out):
`orders.valid = {"column": "<status column>", "values": [...]}`. No status column:
`valid: null`, and say every order counts.

Then up to **three** columns to describe the missing orders, from the table: payment
method, country, status, sales channel. `orders.breakdowns`.

### 6. Source check — `coverage`

```
python3 ${CLAUDE_SKILL_DIR}/scripts/reconcile.py sql coverage params.json --start <day> --end <day>
```

| Check | Rule | If it fails |
|---|---|---|
| Up to date | `last_day` = `--end` on both rows | `get_sync_history` on the late connector; stop until it syncs, or the user picks an earlier `--end` |
| Complete | `days_with_data` = `period_days` on both rows | show the missing days; go on only on a yes, and repeat it with the figures |
| One row per order | `rows_read` − `distinct_ids` ≤ 1 % of `distinct_ids` | a few: say it, the reconciliation keeps one row per order. More: the table is one row per product line or a history; find the orders table, step 3 |
| Valid orders | `valid_orders` > 0 | the `valid` values of step 5 match nothing: step 5 |

### 7. The reconciliation — `report`

Window: the last 30 full days unless the user names another. Run `daily`, `missing`, and
`amounts` when both amounts were given. Give the deliverable, **always in this form**:

**Title**: "Orders seen by GA4, <first day> to <last day>".

1. **Total**: valid orders · seen by GA4 · coverage · median daily coverage · GA4
   transactions with no order.
2. **By day**, every day, in a table:

| Day | Valid orders | Seen by GA4 | Coverage | GA4 only | Verdict |
|---|---|---|---|---|---|

| `verdict` | Means |
|---|---|
| `ok` | coverage at least `low_coverage_ratio` × the median of the window |
| `low coverage` | below it, on at least `min_orders` orders: that day broke |
| `no ga4` | at least `min_orders` orders and none seen: tracking was down |
| `no orders` | GA4 transactions but no valid order: the orders table is late or the filter is wrong |
| `low volume` | fewer than `min_orders` orders: no verdict |
| `no data` | nothing on either side |

3. **What the missed orders share**: the rows of `missing` where `stands_out` is true,
   each with its missing rate against the overall one; or "nothing stands out".
4. **Amounts** (when run): orders by `same` / `ga4 lower` / `ga4 higher`, with the totals.
5. **Four sentences, in this order**: the coverage and whether it is steady; the days that
   broke, or "none"; what the missed orders share, or "nothing stands out"; what is missing
   to conclude (an accepted source gap, no amount), or "nothing".
6. The *Limits*, every one of them.

`ga4 only` above zero: those transactions have no order in the table. Possible readings,
to check with the user, never to assert: test orders, another shop sending to the same
property, an identifier that changed.

| Threshold | Default | Note |
|---|---|---|
| `low_coverage_ratio` | 0.8 | relative to the window's median: a shop at 85 % is not flagged every day |
| `min_orders` | 10 | per day; below, no verdict. Also the least orders for a value to stand out |
| `over_ratio` | 1.5 | a value stands out when its missing rate is 1.5 × the overall one |
| `amount_tolerance` | 0.02 | gap within 2 % = `same`; tax and shipping often explain the rest |

### 8. Daily check — `monitor`

Offer it once: a saved analysis the user (or a scheduled task of theirs) can run each
morning, with the same verdicts on the last 30 days.

```
python3 ${CLAUDE_SKILL_DIR}/scripts/reconcile.py sql daily params.json --last 30
```

On a yes: `save_use_case` with that SQL **exactly as printed**, a title "Orders seen by GA4
— daily", the question "Did GA4 lose orders yesterday?", and the scope the user chooses
(only them, or the project's team). Say the median coverage measured today: it is the
reference to read it against.

### 9. Close — `close`

Tell the user what to ask next time ("check my orders against GA4 for November"), and that
changing the status filter or the identifier means running steps 4 to 6 again. Close the
run (`run_status: "completed"`).

## Limits (always say them with the figures)

- **GA4 never sees every order**: visitors who refuse consent or block GA4, payments
  finished away from the site, orders taken by phone. Coverage measures tracking against
  the back office, not a loss of sales.
- **An order is matched on its identifier only**, within a few days around the window:
  its day in GA4 may differ by one (time zone, a purchase near midnight).
- **Days are in the GA4 property's time zone**, the orders' dates converted to it.
- **Which orders count is the user's choice** (step 5): a different status filter gives a
  different coverage.
- **Amounts** compare what each side records: tax, shipping, discounts and currency often
  differ by design.
