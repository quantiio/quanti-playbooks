# Route A — same address

Read this file once the user has chosen the **same address** route (step 5 of SKILL.md).
The Quanti server takes over the collection subdomain the site already uses
(`<current>.yoursite.com`). Nothing changes on the site or in the WEB container: at the
switch, only the DNS records of that name change.

Steps are numbered A1 to A8; the slug in backticks is the `step` value for progress calls.
"Step 3" and "step 4" are the common steps of SKILL.md (inventory, reference measurement).

## Why it cuts nothing

Quanti plugs the name into its own servers, with a valid HTTPS certificate, **before** the
DNS records change. The user proves the name is theirs with a TXT record; the address
records are given only once Quanti is ready. From then on, a visitor reaches either the
current host or Quanti, depending on their DNS, and both answer.

```
BEFORE THE SWITCH
  Browser
     │
     ▼
  <current>.yoursite.com
  DNS → your current host
     (Quanti is ready, unused)

AFTER THE SWITCH
  Browser
     │
     ▼
  <current>.yoursite.com
  DNS → Quanti server
     ├─▶ GA4, Google Ads, Meta
     └─▶ your data warehouse ★
```

⚠️ **Never give the A/AAAA records of this name before `check_migration` returns
`switch_records`.** Changing them earlier sends visitors to a server that cannot answer
them yet: no tag at all, for as long as the DNS keeps the change. `inspect_sgtm_server`
`status` never gives them for this reason (`next: "migration"`).

## A1. Create the Quanti server — `create-server`

1. `inspect_sgtm_server` `action: "check_domain"` with the `zone` and the **current**
   subdomain. `already_resolves_to` shows the current host: expected here, say so.
   `quota.can_create` false: a Track seat is needed (`blocked`).
2. The server runs a **new SERVER container**, filled at A4 with a copy of today's. Never
   today's container itself: the copy is adapted without touching production. Two ways
   to get it, the user chooses:
   - **in Quanti's form** (next item): *Connect Google Tag Manager* → *Create a new
     server container*. Quanti creates it in their account when they click *Create
     server*; nothing to copy. Quanti never publishes in their account;
   - **by hand**: in Tag Manager, create it (target platform *Server*), e.g. "<site>,
     server, Quanti", and copy its *Container config* (Manually provision tagging
     server). It is not the `GTM-XXXXXXX` ID.
   Either way it is empty until A4: say so.
3. `inspect_sgtm_server` `action: "start"` with the current subdomain, `region` (`fr-par`
   unless most visitors are far from Paris: `nl-ams`, `pl-waw`) and **`migration: true`**.
   Send the user the `create_url`, to open in their own browser, and walk them through
   `user_steps`: the question "Is this subdomain already used by a server-side tagging
   server?" is pre-answered Yes; the *Container config* is filled there, never here.
   Under that answer, the form also offers the loading paths of A2: they can be filled
   there or later. If they connected Google, the form also lists their WEB containers:
   ticking them is optional on this route (they are only declared on the server, nothing
   is written in Tag Manager).
4. `inspect_sgtm_server` `action: "list"` to find the server; record `sgtm_server_id`.
   `status` says `pending_dns` with `next: "migration"`: normal, the server waits for A3.
5. **Other collection subdomains** (step 3 listed them): for each one,
   `setup_sgtm_server` `action: "add_domain"` (`zone`, `subdomain`). On a migrating
   server it gives **no** A/AAAA record, on purpose: each one is prepared at A3 like the
   first. `status` → `extra_domains` lists them.

Rollback: delete the server in Quanti. Nothing has changed for visitors.

## A2. Keep the site's loading paths — `inherited-paths`

The site keeps its snippet. If that snippet loads GTM from a path of the current host
(step 3: loaders of kind `first_party_custom_path`), Quanti must answer on that path too,
or the site loses all its tags at the switch.

1. Take the loaders of step 3, or call `inspect_sgtm_server` `action: "detect_paths"` with
   the site's home page and `server_id`. Kinds `google_default`,
   `first_party_standard_path` and `served_by_server_container` need nothing.
2. A custom path can be kept only if its URL ends with **`?id=`** followed by the container
   ID (`query_params` contains `id`). Otherwise the current host encodes the ID its own way,
   which Quanti does not read: this route does not fit, go back to step 5 and take route B.
3. At most **4** paths. More: route B.
4. Show the list to the user (path → `/gtm.js` for a script, `/ns.html` for the noscript
   iframe). On their yes, `setup_sgtm_server` `action: "set_inherited_paths"`. The server
   serves them within 5 minutes.

Skip with `skipped` when the site loads GTM from Google or a standard path.

## A3. Prepare the address — `prepare-domain`

With several subdomains, do this step for **each one**, passing `site_domain` (the
subdomain's full name) to `prepare_migration` and `check_migration`; without it, they
act on the first subdomain. Each subdomain has its own TXT record, in its own zone, and
becomes ready on its own.

1. `setup_sgtm_server` `action: "prepare_migration"`. Give the user `txt_record` as a short
   message they can forward to whoever manages the DNS: the zone, the record (type TXT,
   name, value, TTL 60) and "add this record, change nothing else". Say twice that the
   A/AAAA records **must not change yet**.
2. When they say it is done: `setup_sgtm_server` `action: "check_migration"`.
   - `txt_not_visible`: the record is not public yet. Check name and value against
     `full_name` (some editors want the full name, some add the quotes themselves), then
     wait a few minutes. Quanti also checks every 2 minutes on its own.
   - `issuing`: the certificate is being issued; check again in a minute.
   - `ready` with `switch_records`: Quanti already answers on this address with a valid
     certificate. Keep `switch_records`: they go in the runbook and are used at A6.
   - `ready` with `server_not_answering` (no `switch_records`): the certificate is in
     place but the Quanti server behind it does not answer, almost always because the new
     SERVER container has never been published. Switching now would fail every hit. Go on
     with A4 (publishing it is enough to make the server answer), then `check_migration`
     again.
   - `failed`: tell the user `state_message`, then `prepare_migration` again (possible 10
     minutes after the failure).
   Record `blocked` while waiting for the DNS person.
3. The TXT value is valid 7 days (`txt_deadline`). Past it: `prepare_migration` again.

## A4. Replicate the server container — `replicate`

As step B2 of [route-new-address.md](route-new-address.md), with one difference:
*Server container URLs* of the new container is the **same address** as today
(`https://<current>.yoursite.com`). Then add the Tag QUANTI: exactly as step B3 of that
file (`quanti-tag` is recorded as its own step).

If the site keeps a loading path (A2) or loads `/gtm.js` from this address, the new
container **must** have a client *Google Tag Manager: Web Container* allowing **every**
WEB container ID the server serves (step 3 says whether the export has one, and lists
the WEB containers). Missing: add it in the new container (Clients → New → *Google Tag
Manager: Web Container*, each WEB container ID in *Allowed container IDs*). One ID
forgotten: that site loses every tag at the switch. It is the one change allowed to the copy, because the current
host did this job outside the container; without it the loader answers 400 after the
switch and the site loses every tag.

Then **publish the new SERVER container** with a version name. No visitor reaches it
before A6: its address still points to the current host.

## A5. Before the switch — `pre-switch-check`

What can be checked now:
- `check_migration` says `ready` **and returns `switch_records`**. `server_not_answering`
  blocks the switch: publish the new SERVER container (A4), wait about 5 minutes, check
  again;
- the import matches the inventory (same clients, tags, triggers, variables);
- `status` → `consent_tag` names the webhook used by the Tag QUANTI:;
- the inherited paths (A2) are listed in `status` → `inherited_paths`;
- each inherited path answers on Quanti **before** the switch. Nobody can test it from a
  browser yet (the address still leads to the current host), and `check_migration` does
  not test it: ask the user to have Quanti support confirm that
  `https://<current>.yoursite.com/<path>?id=<WEB container ID>` returns the GTM script on
  the Quanti server. Without that confirmation, do not give the go for the switch.

*Open point*: on this route, Tag Manager Preview cannot be opened on the new server before
the switch, since the address still leads to the current host. The event-by-event test
happens right after the switch (A7). If the user needs that test before any visitor moves,
route B is the one that allows it: say so, never make up a workaround.

Agree on the **TTL** of the new records with the user: it is how long a rollback takes to
reach every visitor. 300 seconds during the observation is a good default; they can raise
it at the end.

## A6. Switch — `switch`

With several subdomains, switch them **one at a time**, each with its own
`switch_records` and `check_migration` (`site_domain`). Start with the smallest site:
a problem shows up on little traffic, and the others are still untouched.

In the agreed window, the DNS person replaces the A/AAAA records of the name with
`switch_records` (and removes any CNAME on that name), with the TTL agreed at A5. Nothing
else: no developer, no WEB container change.

Then `setup_sgtm_server` `action: "check_migration"`:
- `not_switched`: public DNS does not show the change yet. Wait and check again; Quanti
  also checks every 5 minutes.
- `switched`: Quanti now sees the address pointing to it.

Rollback: put back the records the runbook saved from before the switch. Visitors return
to the current host as their DNS updates (up to the TTL of the new records); until then
Quanti keeps answering them, so nothing is lost either way. Safe as long as the current
host runs and its server container has not changed since the export.

## A7. Check in production — `data-check`

1. As soon as the user's own computer sees the new address (it may take up to the TTL
   that was in place before the switch), open Preview on the **new** SERVER container
   (from Tag Manager) and the WEB container as usual. Play the journey down to the test
   order, one event at a time, with the three checks of step B4 of
   [route-new-address.md](route-new-address.md) (WEB Preview, SERVER Preview, `raw_hits`).
2. Then the observation of step B7 of that file: at least 72 hours, each day against the
   same weekday of the 4 previous weeks. Outside the range: roll back (A6) while you look.
3. In the current host's console, requests drop as visitors' DNS updates.

## A8. Finish and cancel the current host — `decommission`

1. About 48 hours after the switch, Quanti replaces the temporary certificate on its own.
   `check_migration` then says `done`: the user can delete the `_acme-challenge` TXT record.
2. Cancel the current host only after A7 is fine, as step B8 of
   [route-new-address.md](route-new-address.md) says. The site still loads GTM through the
   inherited paths, now served by Quanti: nothing to change on the site.
3. Record `done` with `run_status: "completed"`. Possible improvements, later and one at a
   time: replace the site's snippet with Quanti's (`setup_sgtm_server` `action: "snippet"`),
   then remove the inherited paths.
