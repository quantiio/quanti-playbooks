# Quanti — custom attribution tables

Claude builds, in your data warehouse, attribution tables from the data of your Quanti
tag: each conversion with the sessions that led to it, and the conversions each channel
gets under the models you choose — last click, last non-direct click, first click,
post-click, assisted — with your own windows, your definition of direct traffic and your
channel grouping. Quanti updates them every day and checks them.

## What you need

- A Quanti project whose data warehouse is **BigQuery**, with the **Quanti tag**
  (connector *Tag analytics*) collecting sessions and conversions. Other analytics sources
  are not covered by this version.
- To know which conversions you want to attribute (purchases, leads…), over how many days
  a visit can count, and how you group sources into channels.

## Use it

Install the plugin, connect the bundled Quanti connector from the plugin's *Connectors*
tab, then tell Claude: "I want attribution tables". Claude checks your tag data, agrees
the models, windows and channels with you, then shows you a plan page — a diagram of what
will be built, your choices in plain words and the columns of each table — and the totals
of each model on a recent week. Only after your yes does it create the tables. Count
about an hour.
Claude needs code execution enabled: it runs the generator that writes the SQL.

## What it runs, sends and creates

- **In Claude (code execution)**: Claude runs `generate.py`, bundled with the plugin. It
  reads the choices you made (a small JSON file) and writes the SQL; it reads nothing else
  and sends nothing anywhere. The SQL is not written by the AI: same choices, same SQL.
  Claude also makes the plan page as an artifact in your conversation, from a file the
  generator writes; it holds your choices and the table columns, no figure from your data.
- **In your data warehouse**: one procedure and five tables in the `quanti_agg` dataset,
  all named `llm_attr_<name>_*`, where `<name>` is the name you choose. The procedure only
  reads the two tables of your Quanti tag and only writes these five tables, where it also
  keeps your choices so they can be changed later. It uses one of the 20 aggregation views
  of your project. With your agreement, Claude starts its first run once (the "Sync now"
  of the Aggregation Views connector); Quanti then runs it every day.
- **Personal data**: the paths table holds the visitor identifier and, when your tag sends
  one, the logged-in user identifier of each conversion, and links the sessions of the same
  visitor or user. **Every visitor is included, whatever consent they gave**: the tables
  have no consent filter. Decide who may read them with that in mind. Your data stays in
  your data warehouse; Claude reads totals to check them.
- **To third parties**: nothing.
- **Your progress is saved in your Quanti account**: the steps you went through and their
  status. No figure from your data is stored in it.

## Support

Quanti documentation: https://docs.quanti.io — or contact Quanti support from the Quanti
app.
