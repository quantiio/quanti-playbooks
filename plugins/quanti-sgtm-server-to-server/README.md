# Quanti — move your server-side GTM to Quanti

Claude guides you, step by step, through moving an existing server-side Google Tag
Manager setup — hosted by another provider or by yourself — to a server hosted by Quanti,
on a subdomain of your site. Two routes: keep the address your site already uses (only its
DNS records change, and Quanti is ready before they do), or move to a new address with
every event tested first. Your server container is copied as is into a new one; your
current host keeps running until the end, as your way back.

## What you need

- Tag Manager access to the WEB container and the current SERVER container, with the
  right to publish, and the right to create a container.
- GA4 (Editor), Google Ads and Meta Events Manager (read).
- Someone who can add DNS records on your site's domain.
- New address route only: the developer who will replace the GTM snippet of your site on
  the switch day.
- A way to place a test order.
- A Quanti project with a server-side tagging seat available.

## Use it

Install the plugin, connect the bundled Quanti connector from the plugin's *Connectors*
tab, then tell Claude: "I want to move my server-side GTM to Quanti". From the start, Claude
gives you a migration page to share with your team: the steps, ticked as they are checked,
and the runbook. It takes an inventory of your current setup, measures a reference, helps
you choose the route, creates the Quanti server with you, copies your server container
into a new one, adds the Quanti tag that writes your events to your data warehouse, guides
the switch and watches your data for at least 72 hours.

Count two to three hours of work over about a week. In Claude Desktop or Cowork, Claude
can use its built-in browser (you sign in yourself); on claude.ai, it works from your
screenshots and files. You can stop at any time and resume in a new conversation.

## What it sends, and where

- **Your files stay in the conversation.** Container exports and page sources are read by
  scripts bundled with the plugin; secrets they may contain (API tokens) are never shown.
- **The migration page** is written by a bundled script from the values of your migration
  (progress, domains, DNS records, container IDs, switch window, the people you name) and
  given to you as an artifact in the conversation. It holds no secret and is sent nowhere.
- **Claude never publishes, never changes DNS, never edits your site.** It tells you what
  to do; you or your developer do it.
- **The Quanti connector** creates your server and the webhook of the Quanti tag in your
  Quanti project, prepares your address for the switch (the TXT record you add proves the
  domain is yours and lets Quanti issue its certificate), saves the loading paths your site
  uses, reads a page of your site to find them when you ask, and reads your data warehouse
  for the checks, with your own account.
- **Your progress is saved in your Quanti account**: the steps, their status, and short
  notes on why a step was blocked. No domain, container ID or personal data in the notes.

## Support

Quanti documentation: https://docs.quanti.io/server-side-tagging — or contact Quanti
support from the Quanti app.
