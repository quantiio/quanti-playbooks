# Quanti — weekly performance report

Claude helps you get the same performance report every week or month: your ad spend next
to the sessions and revenue GA4 measured, grouped into your own channels (brand search,
Meta, SEO, email…), each channel against the period before and the same period last
year, with its ROAS and a trend. You agree the channels with Claude once; Quanti then keeps
the table up to date every day. You do not need to know SQL.

## What you need

- A Quanti project whose data warehouse is **BigQuery**.
- Your ad platform tables, built with the **quanti-ads-aggregation** playbook. Claude
  sends you there first if they do not exist yet.
- The **GA4** connector with a daily report by session source / medium and campaign, with
  sessions and revenue (the connector's *Daily Source Medium Campaign Report*, or your own).
- Knowing how your campaigns are tagged in GA4 (the source / medium of each platform) and
  how you group your channels.

## Use it

Install the plugin, connect the bundled Quanti connector from the plugin's *Connectors*
tab, then tell Claude: "I want my weekly report". The first time, Claude agrees the
channels with you, shows a preview of last week and creates the table: count about an
hour. After that, ask "my weekly report" or "my report for November" in any conversation.

## What it runs, sends and creates

- **On your computer / in Claude**: a script shipped with the plugin
  (`scripts/weekly.py`, run with Claude's code execution) writes the SQL from the channel
  rules and thresholds you agree on. Nothing is sent anywhere else.
- **In Quanti / your data warehouse**: read-only queries, run with your own Quanti
  account, each shown to you first. After your yes, Quanti creates the procedure
  `quanti_agg.llm_weekly`, run every day, which rewrites the tables
  `quanti_agg.llm_weekly_channels` (spend, sessions and GA4 revenue by day and channel)
  and `quanti_agg.llm_weekly_manifest` (your channel rules and thresholds). It reads your
  ad platform tables and your GA4 tables, and changes neither.
- **To third parties**: nothing.
- **Your progress is saved in your Quanti account**: the steps and their status, no
  figure, channel or campaign name from your data.

The report says what moved, not why: a cause is given only when a Quanti tool shows it.

## Support

Quanti documentation: https://docs.quanti.io — or contact Quanti support from the Quanti
app.
