# Quanti — affiliate commission audit

Claude helps you check whether part of your affiliate commissions pays for sales that
look abusive: the same device creating many free orders, each under a new customer
account, right after a click on a cashback site. Claude finds those devices in your site
tracking, matches them with your affiliate network's transactions, tells you what was
approved and what can still be refused, and gives you the list as a CSV file.
You do not need to know SQL.

## What you need

- A Quanti project whose data warehouse is **BigQuery**.
- Your site tracking in it: the **Quanti tag**, or the **GA4 raw export** to BigQuery.
- Your affiliate network's transactions through a Quanti connector (**Kwanko** today).
  Without it, Claude can still find the suspect devices, without the amounts.
- Knowing which devices are yours (stores, support desk, call centre), to exclude them.

## Use it

Install the plugin, connect the bundled Quanti connector from the plugin's *Connectors*
tab, then tell Claude: "I want to audit my affiliate commissions". Claude finds your
sources, agrees the rules with you, shows each query and its cost before running it,
then gives you the figures and the export. Count about an hour. You can stop at any time
and resume in a new conversation.

## What it runs, sends and creates

- **On your computer / in Claude**: a script shipped with the plugin
  (`scripts/affiliate.py`, run with Claude's code execution) writes the SQL queries from
  the parameters you agree on, and turns query results into a CSV file. Nothing is sent
  anywhere else.
- **In your data warehouse**: read-only queries, run with your own Quanti account, each
  shown to you first, with a cost estimate for any query over more than a month. Only if
  you ask for the daily check, Quanti creates the procedure
  `quanti_agg.llm_ctrl_affiliate_abuse` and its table
  `quanti_agg.llm_ctrl_affiliate_abuse_list`, rewritten every day.
- **To third parties**: nothing. Claude never refuses or claims a sale at the network:
  you do it with the export.
- **Your progress is saved in your Quanti account**: the steps and their status, no
  figure, id or publisher name from your data.

The audit never concludes that a sale is fraudulent: it lists suspect sales for you and
your network to review.

## Support

Quanti documentation: https://docs.quanti.io — or contact Quanti support from the Quanti
app.
