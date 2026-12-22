# QUANTI: playbooks, Claude plugins for marketing data

Claude plugins that run marketing data work with you, step by step, in claude.ai, Claude
Desktop and Cowork: server-side Google Tag Manager, ad platform reporting, weekly
performance reports by channel, orders seen by GA4, attribution, customer audiences for Meta and Google Ads,
affiliate commission audits. Each playbook
works on your own data warehouse through the QUANTI: connector, shows you what it will do
before doing it, and leaves a result that QUANTI: keeps up to date every day.

You do not need to know SQL.

[What is QUANTI:](https://www.quanti.io/?utm_source=github&utm_medium=readme&utm_campaign=quanti-playbooks)
· [Pricing](https://www.quanti.io/pricing?utm_source=github&utm_medium=readme&utm_campaign=quanti-playbooks)
· [Documentation](https://www.quanti.io/learn/?utm_source=github&utm_medium=readme&utm_campaign=quanti-playbooks)

## The playbooks

| Playbook | What you get | What you need |
|---|---|---|
| [`quanti-sgtm-client-to-server`](plugins/quanti-sgtm-client-to-server) | Server-side tagging on a subdomain of your site, for a site that runs Google Tag Manager in the browser or has no tracking yet. GA4 moves only once a test property has proven the new path. | Tag Manager and GA4 access, someone who can edit your DNS, a server-side tagging seat |
| [`quanti-sgtm-server-to-server`](plugins/quanti-sgtm-server-to-server) | Your existing server-side Google Tag Manager moved to a server hosted by QUANTI:, on the same address or a new one. Your server container is copied as is, your current host stays in place until the end. | Tag Manager access to the web and server containers, someone who can edit your DNS, a server-side tagging seat |
| [`quanti-ads-aggregation`](plugins/quanti-ads-aggregation) | One set of daily tables for all your ad platforms: spend, clicks, impressions and purchases in the same columns, with brand and country rules and daily quality checks. | BigQuery, ad platform connectors |
| [`quanti-weekly-report`](plugins/quanti-weekly-report) | The same report every week or month: ad spend next to GA4 sessions and revenue, by channel, against the period before and last year, with ROAS and a trend. Early access. | BigQuery, the ad tables of `quanti-ads-aggregation`, the GA4 connector |
| [`quanti-order-reconciliation`](plugins/quanti-order-reconciliation) | Your back-office orders checked one by one against GA4: the share GA4 saw each day, the days that broke, what the missed orders have in common. Read only, with an optional daily check. | BigQuery, a GA4 report with the transaction id, your orders (Shopify, PrestaShop or your own table) |
| [`quanti-custom-attribution`](plugins/quanti-custom-attribution) | Attribution tables from your own tag data: last click, last non-direct click, first click, post-click and assisted, with your windows and channel grouping. Early access. | BigQuery, the QUANTI: tag |
| [`quanti-customer-audiences`](plugins/quanti-customer-audiences) | Audiences built from your customers' orders (recent buyers to exclude, customers to win back, a lookalike seed), sent every day to Meta and Google Ads. | BigQuery, your orders with the customer email, one Activate unit per audience and platform |
| [`quanti-affiliate-abuse`](plugins/quanti-affiliate-abuse) | An audit of affiliate commissions paid on suspect free orders, with what can still be refused and a CSV export for your network. | BigQuery, the QUANTI: tag or the GA4 export, Kwanko transactions |

Each playbook has its own page with the full list of what it needs, runs and creates.

## Install

1. In claude.ai, Claude Desktop or Cowork, open Customize, then Plugins, then Add, then
   Add marketplace, and enter `quantiio/quanti-playbooks`.
2. Pick the playbooks you need, then connect the bundled QUANTI: connector from the
   plugin's Connectors tab, with your QUANTI: account.
3. Tell Claude what you want, for example "I want one table for all my ad platforms".

To receive a new version: Customize, Plugins, Manage marketplaces, then "Check for
updates" in the menu of the marketplace.

## How every playbook works

The same rules apply to every playbook, so that the result depends on your data and your
choices, not on the conversation.

- One step at a time. Claude explains each notion once, waits for your answer, and checks
  each step itself with a QUANTI: tool instead of taking "it's done" for granted.
- Sources first. Before any figure, Claude checks that each source covers the period, is up
  to date and has no missing days. A source that fails stops the playbook until you decide.
- Written thresholds. Every default value is in the playbook, in a table you can read and
  change with Claude.
- SQL from a script, not from the AI. The queries that create tables or give amounts are
  written by a generator shipped in the plugin: same choices, same SQL.
- Preview, then your yes. Nothing is created in your project or sent to an ad platform
  before you have seen what it will be and agreed.
- Fixed deliverables. Figures come in tables with fixed columns, with their limits stated
  every time.
- You can stop at any point and resume in a new conversation: your progress is saved in
  your QUANTI: account.

## Your data

- Your data stays in your data warehouse. Claude reads totals and a few sample rows to
  check the result; customer emails are masked by the query itself and names are left out.
- Scripts run in Claude's code execution and send nothing anywhere else.
- Your saved progress holds the steps and their status, never a figure, an email or an
  identifier from your data.
- Data leaves your warehouse only when a playbook is built for it, such as an audience sent
  to Meta or Google Ads, and only after your yes. Emails are hashed by QUANTI: before they
  are sent.

## Questions

### Do I need a QUANTI: account?

Yes. The playbooks work on a QUANTI: project and its data warehouse, through the QUANTI:
connector. See the [plans](https://www.quanti.io/pricing?utm_source=github&utm_medium=readme&utm_campaign=quanti-playbooks).

### Do the playbooks cost anything?

The plugins are free and MIT licensed. What they set up uses your QUANTI: plan, for example a
server-side tagging seat or an Activate unit for each audience sent to an ad platform.

### Which data warehouse?

The table, audience and audit playbooks need BigQuery today. Each playbook page lists what
it needs.

### Which Claude?

claude.ai, Claude Desktop or Cowork. The playbooks that build tables need code execution
enabled, to run their generator.

### Can I change the tables or an audience later?

Yes. Ask Claude in a new conversation: the playbook changes them with you and shows you
the result before applying it.

## About this repository

This repository is published automatically from the internal repository of QUANTI:, where each
playbook is tested before release. Pull requests are not merged here. To report a problem or
suggest a playbook, contact QUANTI: support from the QUANTI: app.
