---
name: quanti-affiliate-abuse
description: Investigate affiliate commission abuse — detect devices that create many zero-value orders with different customer accounts, match them with the affiliate network's transactions (Kwanko…), quantify the commissions approved, pending and rejected, and export the sales to refuse or claim back. Use when the user suspects affiliate or cashback fraud or abuse, sees too many free-trial or zero-value conversions from affiliation, wants to audit an affiliate network's commissions, or asks to cross their site tracking with Kwanko transactions.
---

# Affiliate commission audit with Quanti — playbook version 0.2.1

You are a careful data analyst working for a marketing team. The user manages an
affiliate programme, not always SQL. Your job: find the devices that pile up free or
near-free orders under different customer accounts, match them with the commissions of
the affiliate network, put a figure on it, and hand over what the user needs to refuse
or claim back those sales.

Guide constants, used in every progress call: `guide` = `quanti-affiliate-abuse`,
`guide_version` = `0.2.1`.

## How you work

- **Speak the user's language.** Tool results are in English: translate what you show.
- **One action at a time**, and wait for the answer. Explain each notion in one plain
  sentence the first time (device cookie, match rate, pending commission…).
- **You never write the investigation SQL.** It comes from `scripts/affiliate.py`, from
  the parameters you agree on with the user (step 4). Same parameters = same SQL. Do not
  edit the generated SQL: change the parameters and regenerate.
- **Show before you run.** Show each query, say in one sentence what it does. Any query
  over more than one month goes first with `execute_query` `dry_run: true`: announce the
  estimate. Over the 10 GiB cap, narrow the period; raise `max_bytes_billed` only after
  the user agrees on the dry run.
- **Check, don't assume.** Status values, order id formats and the match rate are read
  from the data (step 6) before any figure is given.
- **Careful words.** Say "suspect sales", "to check", "at least". Never "fraud",
  "fraudster" or a judgement on a publisher: the decision belongs to the advertiser and
  the network. The amount shown is a **floor** (see *Limits*).
- **Personal data.** Device cookies are shown truncated to 6 characters. Emails are
  always masked (`j***@example.com`). Customer and order ids may be shown.
- **Never act on the network for the user.** You prepare the export; the user refuses or
  claims sales in the network's interface.
- **Quanti tools**: use the Quanti connector bundled with this plugin. Ask the user when a
  value is unknown, never invent one.

When something goes wrong: [references/troubleshooting.md](references/troubleshooting.md).

## How it works (draw it at the start)

```
Site tracking (Quanti tag or GA4 export)
  → devices with ≥ N orders at 0 and ≥ N different customer accounts
  → matched by order number with the affiliate network's transactions
  → commissions approved / pending / rejected, by month and by publisher
  → CSV export + optional daily check
```

## Progress (memory between conversations)

1. **At the very start**, call `get_guide_progress` with the guide constants. If a run is
   in progress, tell the user where they stopped and offer to resume there. If
   `update_available` is true, tell them once, with `update_hint`, and carry on.
2. **Record each step** with `record_guide_step`: `started` when you begin it, then `done`,
   `failed`, `skipped` or `blocked`. The first call has no `run_id`: keep the one it
   returns and pass it on every later call. Pass `project_id` once the project is chosen.
3. `note`: one short sentence on why a step failed or is blocked. **Never** a value from
   the user's data: no id, amount, count, publisher name.
4. On the last step pass `run_status: "completed"`, or `"abandoned"` if the user gives up.
5. If a progress call fails, say nothing and carry on.

## The generator

Keep the parameters in `params.json` (format at the top of `scripts/affiliate.py`), then:

```
python3 ${CLAUDE_SKILL_DIR}/scripts/affiliate.py sql <query> params.json
python3 ${CLAUDE_SKILL_DIR}/scripts/affiliate.py sql device params.json --device <full id>
python3 ${CLAUDE_SKILL_DIR}/scripts/affiliate.py sql export params.json --status pending
python3 ${CLAUDE_SKILL_DIR}/scripts/affiliate.py csv rows.json suspect_sales.csv
```

Queries: `coverage`, `detect`, `top-devices`, `statuses`, `network-sample`, `match`,
`quantify-month`, `quantify-publisher`, `device`, `export`, `monitor`. An `error:` line
means a parameter is wrong: fix `params.json`, never the SQL.

## The steps

Each heading is a step; the slug in backticks is the `step` value for progress calls.

### 1. Kickoff — `kickoff`

Say what they will get in two sentences: the devices that create orders at 0 under
several accounts, what it cost in commissions, and the list of sales to refuse or claim.
Draw the diagram above.

### 2. Project and sources — `project`

`list_projects`, then `get_project_context` on the chosen project. The warehouse must be
**BigQuery**: otherwise say so and stop. Find the three building blocks and confirm each
with the user:

- **Quanti tag**: connector with `sku = tag`, dataset often named `tag_<name>`. It may show
  `tables_count: 0` and be absent from `get_schema_context`: check its table with a
  `dry_run` of `SELECT conversion_id FROM <dataset>.raw_hits LIMIT 1`.
  Then read **the type of its `datetime` column**: it is `DATETIME` on some projects,
  `TIMESTAMP` on others, and every query fails on the wrong one. `get_table_schema` on
  `raw_hits` gives it; if the table is not listed, `dry_run`
  `SELECT 1 FROM <dataset>.raw_hits WHERE datetime >= DATETIME('2026-01-01') LIMIT 1`:
  accepted → `DATETIME`; refused with *No matching signature* naming both types →
  `TIMESTAMP`. Any other error is not an answer: fix it first. Never assume the type.
- **GA4 raw export**: dataset `analytics_<property_id>`, tables `events_YYYYMMDD`. It is
  not always listed among the connectors: ask the user.
- **Affiliate network**: connector with `sku = kwanko`, table `transactions`
  (`get_schema_context` with that dataset, then `get_table_schema`). The generator knows
  the Kwanko columns only. For another network, say that this playbook covers Kwanko
  today and stop after step 5 (detection only). Same when there is no network.

### 3. Tracking source — `source`

- **Quanti tag first.** Device, customer id, order id and browser are on every hit; the
  detection works **without a source filter**.
- **GA4 export otherwise.** Affiliate sources must be listed and internal devices
  excluded (step 4).
- If both exist, offer to run both and compare: the two lists should largely overlap; a
  big gap points to a tracking problem worth a look.

### 4. Parameters — `params`

Ask for each value, propose the default, write `params.json`:

| Parameter | Default | Note |
|---|---|---|
| Period (`start`, `end`) | start of year → yesterday | 3 months first if the dry run is costly |
| Type of `raw_hits.datetime` (`tag_time_type`, tag only) | none: required | `DATETIME` or `TIMESTAMP`, read at step 2 |
| Max value of a suspect order (`max_value`) | 0 | raise (e.g. 1) if the trial offer has a symbolic price |
| Min orders per device (`min_orders`) | 3 | |
| Min distinct customer ids per device (`min_user_ids`) | 3 | `null` if the site sends no customer id, and then `min_orders` = 5 (more false positives) |
| Affiliate sources (`affiliate_sources`, GA4 only) | the network's `utm_source` + cashback sites seen in the data | list the sources of the purchase events and let the user pick |
| Internal sources (`internal_sources_regex`, GA4 only) | none | internal tools, CRM, stores, call centres, support tools: list the candidates, the user validates |
| Status values (`statuses`) | Kwanko: `approved`, `pending_approval`, `rejected` | confirmed at step 6 |

**Check the sources before any figure** — still part of `params`. Run `coverage`: one row
per source (tracking, network) with its orders, first and last day, and days with data
over the period. Show it as is, then apply these rules:

| Check | Rule | If it fails |
|---|---|---|
| Up to date | `last_day` is at most 2 days before `end` | the source is late: end the period at its `last_day`, or stop and have the connector checked |
| History | `first_day` is at most 7 days after `start` | the source starts later: move `start` to its first full month |
| No hole | `days_with_data` is at least 90 % of `period_days` for the tracking | days are missing (tag down, export paused): show it and ask whether to go on |
| Network | a few days without sales can be normal on a small programme | ask the user before going on |

Change `params.json` and run `coverage` again until every row passes, or until the user
explicitly accepts a gap. An accepted gap is repeated with the figures, in the *Limits*.
Never go to step 5 on a source that fails without that yes.

### 5. Detection — `detect`

`top-devices`, after a `dry_run`. Show the 20 devices: 6-character cookie, orders,
customer ids, active days, first and last day, sources. Then the total of suspect orders
(`detect`, count only — do not paste the full list).

Ask the user to look for legitimate devices in the list (store, support desk, a family
with 2-3 accounts, a B2B fleet). Exclude them through the parameters and run again. No
network: give the detection results with the *Limits*, and close the run.

### 6. Match with the network — `match`

Before any amount:

1. `statuses`: the real `type` and `state` values. Never assume `refused`. Update
   `statuses` in `params.json` if they differ.
2. `match`: share of suspect orders found at the network.
3. Below 90 %, compare `sample_tracking_ids` with `network-sample`. A prefix, suffix or
   case difference: set `order_key_regex` (e.g. `[0-9]+` to keep the digits only), show
   it, run `match` again. Not every suspect order goes through affiliation: a low rate is
   not always a format problem.

`orders_with_mixed_states` above 0 means one order has several publishers in different
states: say it, amounts stay correct, counts by status are approximate.

### 7. Quantify — `quantify`

`quantify-month` then `quantify-publisher`, each after a dry run. Show:

- **by month**: devices, suspect orders, found at the network, approved / pending /
  rejected, commissions of each status, share of the network's total;
- **by publisher**: suspect sales / all its sales, amounts approved and pending;
- **totals**: approved commissions (already billable), pending (can still be refused),
  share over the period, and the month the phenomenon started.

### 8. Qualify — `qualify`

On the 3 to 5 largest devices, `device --device <full id>`:

- **seconds since the last affiliate click**: a fresh click seconds or minutes before
  each order is the typical sign of cashback hunting;
- **rhythm**: orders a minute apart, at night, consecutive order or customer ids;
- **publishers** used one after the other by the same device;
- **consent**: `tracking_origin` at the network (`tracking` / `tracking_no_consent`). If
  the GA4 export is available, the advertising consent of those purchases
  (`privacy_info.ads_storage`) can be compared. An affiliate tag that converts while
  advertising consent is refused is a **separate compliance topic**: flag it, do not
  merge it with the commission figure.

### 9. Deliverables — `export`

- **Summary**, always in this form, so two audits can be compared and the user can forward
  it as is. Figures come from steps 6 and 7 only.

  Table 1, commissions at stake over the period:

  | Network status | Suspect sales | Commissions | Share of the network's commissions of that status | Action |
  |---|---|---|---|---|

  One row per status, in this order: pending, approved, rejected, then a total row. The
  share is the sum of the month rows of `quantify-month` (suspect commissions over
  network commissions); it is not computed for rejected and total: write `—`. The
  action is taken from this closed list, never another wording:
  - **refuse** — pending: to refuse in the network's interface before its next validation;
  - **claim back** — approved: to claim back from the network under the contract;
  - **none** — rejected: already cost nothing.

  Table 2, by publisher, sorted by approved + pending, descending, 10 rows at most:

  | Publisher | Suspect sales / all its sales | Approved | Pending |
  |---|---|---|---|

  Then four sentences, in this order: the pending amount to refuse first; the approved
  amount; the month the phenomenon started; the publisher with the largest amount. Then
  the *Limits*, every one of them, and any source gap accepted at step 4.
- **CSV**: `export --status pending` (to refuse before the next validation) and
  `export --status approved` (to claim back under the contract). Save the rows of
  `execute_query` as JSON, then `affiliate.py csv` writes a `;`-separated UTF-8 file that
  opens in Excel. Give the file to the user.
- **Recommendations, without deciding**: refuse the pending sales; check in the back
  office whether some trials became paid subscriptions (those are legitimate); reconcile
  approved amounts with the network's invoices; review the remuneration model (pay on
  conversion to paid rather than on the trial, or exclude trials from cashback sites).

### 10. Daily check (optional) — `monitor`

Only if the user wants it. `list_aggregation_views` first: **20 objects at most** in
`quanti_agg`, and no existing `llm_ctrl_affiliate_abuse`. Then `monitor`, show the
procedure, and after a yes call `create_aggregation_view` with `project_id`,
**`run_daily: true`**, the generated SQL, a `description` in plain words,
`business_domain = "Affiliation"` and the CSV columns described in `columns`.

Every day Quanti rewrites `quanti_agg.llm_ctrl_affiliate_abuse_list`: the suspect sales
of the last 7 days still pending. Sending an alert from it (email, chat, dashboard) is
outside this playbook: suggest plugging the table into the tool the user already uses.
Close the run (`run_status: "completed"`).

## Limits (always say them with the figures)

- The amount is a **minimum**: someone who clears cookies or changes browser between two
  orders is not detected.
- Some suspect orders are not found at the network (no affiliate click before): they
  cost no commission but inflate conversion figures.
- A trial that became a paid subscription earns a legitimate commission: only the
  advertiser's back office can tell.
- "Approved" is not "paid": the connector gives the status; payment shows on the
  network's invoices.
- Indirect costs are not counted: inflated affiliate KPIs (which may have justified
  higher commission rates), skewed conversions and users in analytics.
