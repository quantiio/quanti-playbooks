# Quanti — orders seen by GA4

Claude compares, order by order, the orders of your back office (Shopify, PrestaShop or
your own orders table) with the transactions GA4 measured. You learn which share of your
orders GA4 saw each day, which days broke, and what the orders GA4 missed have in common
(payment method, country, status). Read only: nothing is created in your data warehouse.
You do not need to know SQL.

## What you need

- A Quanti project whose data warehouse is **BigQuery**.
- The **GA4** connector with a report by **transaction id** and day.
- Your **orders** in the warehouse, one row per order: a Shopify or PrestaShop connector,
  or your own table.
- Knowing which order statuses are real, paid orders, and the time zone of your GA4
  property.

## Use it

Install the plugin, connect the bundled Quanti connector from the plugin's *Connectors*
tab, then tell Claude: "GA4 does not see all my orders". Claude finds the identifier that
links both sides, checks the sources, then gives the reconciliation: count about twenty
minutes. At the end, Claude can save a daily check you run in one sentence.

## What it runs, sends and creates

- **On your computer / in Claude**: a script shipped with the plugin
  (`scripts/reconcile.py`, run with Claude's code execution) writes the SQL from the
  tables, columns and thresholds you agree on. Nothing is sent anywhere else.
- **In Quanti / your data warehouse**: read-only queries, run with your own Quanti account.
  Nothing is created or changed. After your yes only, a saved analysis (the daily check) is
  stored in your Quanti account, for you or your project's team as you choose.
- **To third parties**: nothing.
- **Your progress is saved in your Quanti account**: the steps and their status, no figure
  or order from your data.

Results show counts and shares, never a list of your orders or customers.

## Support

Quanti documentation: https://docs.quanti.io — or contact Quanti support from the Quanti
app.
