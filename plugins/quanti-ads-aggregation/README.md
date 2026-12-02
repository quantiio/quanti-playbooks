# Quanti — ad platform aggregation tables

Claude builds, in your data warehouse, one set of tables for all your ad platforms:
spend, clicks, impressions and purchases per day and ad, in the same columns for Google
Ads and Meta, with your brand and country rules. Quanti updates them every day and
checks them: a platform that is late or a day that did not sync is reported, not hidden.

## What you need

- A Quanti project whose data warehouse is **BigQuery**, with Google Ads and/or Meta
  connector accounts.
- To know which conversion action counts as a purchase in your ad accounts, and which
  brand and country each account is for, if you report that way.

## Use it

Install the plugin, connect the bundled Quanti connector from the plugin's *Connectors*
tab, then tell Claude: "I want one table for all my ad platforms". Claude finds your
connector accounts, agrees the purchase rule with you, shows you the totals for last
month before anything is created, then creates the tables. Count about an hour. Claude
needs code execution enabled: it runs the generator that writes the SQL.

## What it creates, and where

- **In your data warehouse**: one procedure and seven tables in the `quanti_agg` dataset,
  all named `llm_agg_*`. The procedure only reads your connector tables and only writes
  these tables. It uses one of the 20 aggregation views of your project.
- **The SQL is not written by the AI**: a generator writes it from your choices, the same
  way every time. Your data stays in your data warehouse; Claude reads totals to check them.
- **Your progress is saved in your Quanti account**: the steps you went through and their
  status. No figure from your data is stored in it.

## Support

Quanti documentation: https://docs.quanti.io — or contact Quanti support from the Quanti
app.
