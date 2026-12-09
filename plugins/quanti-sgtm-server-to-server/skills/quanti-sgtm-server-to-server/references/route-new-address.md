# Route B — new address

Read this file once the user has chosen the **new address** route (step 5 of SKILL.md).
The Quanti server runs on a NEW subdomain next to the current one; at the switch, the site
loads a new snippet and the WEB container sends hits to the new address. Every event is
tested in Preview before any visitor moves.

Steps are numbered B1 to B8; the slug in backticks is the `step` value for progress calls.
"Step 3" and "step 4" are the common steps of SKILL.md (inventory, reference measurement).

### B1. Create the Quanti server — `create-server`

1. **Where the server lives — explain before any tool call.** Users stumble on "DNS
   zone". Never ask "what is your DNS zone?": ask for their site's address and derive the
   zone yourself (drop `https://`, `www.` and any path: `https://www.yoursite.com/fr` →
   `yoursite.com`). Draw this diagram, labels translated:
   ```
   yoursite.com      ← your domain
   ├── www           ← the site
   ├── <current>     ← today's server
   └── k7p2  ★       ← Quanti server
   ```
   Under it: "your domain is the *DNS zone*, managed where it was bought or at its DNS host
   (OVH, Cloudflare, Gandi…); ★ is where the two records go; nothing else changes".
   Then why a subdomain **of their site**, in one sentence and this diagram:
   ```
   Browser on www.yoursite.com
     │
     ├─▶ k7p2.yoursite.com
     │   ✅ same site: rarely blocked
     │
     └─▶ a third-party domain
         ⛔ known tracker: blocked
   ```
   Say it reduces blocking, never that it makes collection immune.
2. `inspect_sgtm_server` `action: "check_domain"` with the `zone` and a **new** subdomain,
   different from the current host's. Suggest a neutral name (e.g. `k7p2`): avoid `gtm`,
   `sgtm`, `tagging`, `analytics`, `tracking`, `collect`, names filter lists already
   know; never `www`. `already_resolves_to` must be empty. `quota.can_create` false: a
   Track seat is needed (`blocked`).
3. The server runs a **new SERVER container**, filled at B2. Two ways to get it, the
   user chooses: in Quanti's form (next item), *Connect Google Tag Manager* → *Create a
   new server container*, created when they click *Create server*; or by hand in Tag
   Manager (target platform *Server*, e.g. "<site>, server, Quanti"), copying its
   *Container config* (Manually provision tagging server; not the `GTM-XXXXXXX` ID).
4. `inspect_sgtm_server` `action: "start"` (name, zone, subdomain, region: `fr-par` unless
   most visitors are far from Paris: `nl-ams`, `pl-waw`). Send the user the `create_url`,
   to open in their own browser, and walk them through `user_steps`: the *Container
   config* is filled there, never here.
   ⚠️ If they connected Google, the form offers to prepare their WEB containers: on this
   route, **tick none**. It would only change the Google tag, while step 3 may have found
   the server address elsewhere too (constants, custom HTML), and the WEB change belongs
   to B4, tested before the switch. A workspace prepared there, published by mistake,
   would send the traffic to a server not replicated yet.
5. `inspect_sgtm_server` `action: "list"` to find the server; record `sgtm_server_id`.
6. `inspect_sgtm_server` `action: "status"` gives `dns_to_create`: an **A** and an
   **AAAA**, never a CNAME, both required. Give them exactly, with their `notes`, to
   whoever manages the DNS (`blocked` while waiting), as a short message they can forward:
   the zone, the two records (type, name, value, TTL 60) and "add, do not replace
   anything": the site and today's server keep their own records. Then
   `setup_sgtm_server` `action: "check_dns"`; fix what it reports.
7. Poll `status` every minute or two while `issuing_certificate` or `starting` (up to 15
   minutes on first start). `active` → next step. `error` → troubleshooting.
8. **Several sites** (step 3 listed their subdomains): one new subdomain per site, in its
   own domain. For each other one, `setup_sgtm_server` `action: "add_domain"` (`zone`,
   `subdomain`), then its A/AAAA records and `check_domain_dns` (`site_domain`), as above.
   These names are new: adding their records cuts nothing.

Rollback: delete the server in Quanti. The current host has not been touched.

### B2. Replicate the server container — `replicate`

1. Open the **new** SERVER container → Admin → **Import container**: the current server
   export, a new workspace (e.g. "Import from current host"), option **Overwrite** (the
   container is empty).
   ⚠️ Before validating, check the container ID shown at the top of Tag Manager. An
   Overwrite import into the current host's container would erase production.
2. Redo what an import does not copy: Admin → Container settings → *Server container
   URLs*: the new server address (`https://` + new subdomain). This is what opens Preview
   on the new server. And the users' access to the container.
3. Compare the imported workspace with the inventory of step 3: same number of clients,
   tags, triggers, variables. Keep the GA4 settings identical, cookies included. Adapt
   only what depends on the current host (an old address written in a variable, a
   host-specific template).
4. **Do not publish yet.**

Rollback: delete the import workspace.

### B3. Add the Tag QUANTI: — `quanti-tag`

It writes every event received by the server into the client's data warehouse. It is what
makes the three-point check possible.
1. Create the webhook included in the server: `setup_connector` with sku
   `webhook-tag-analytics` and `sgtm_server_id` = the server id. Never reuse another Tag
   analytics webhook of the project: `inspect_sgtm_server` `status` → `consent_tag` names
   the right one (`included_webhook_account_id`). Give the user its URL.
2. Download the Quanti server tag template from the Quanti app: the webhook's page →
   *Server-side* tab, or directly https://app.quanti.io/quanti_tag_template_server_side.tpl.
   Not the file attached to the documentation's "Tag setup" page: it is an older version.
   Import it in the new SERVER container: Templates → Tag Templates → New → ⋮ → Import.
3. Tags → New → the Quanti template:
   - **Quanti webhook URL**: the webhook URL. The account is read from it; there is no
     separate ID field.
   - **Visitor ID**: keep the default (cookie generated by the template) unless the user
     has a reason. It needs the server on a subdomain of the site, which is the case.
   - **Consent**: keep *Retrieve Consent Mode values* checked.
   - **Allowed domains**: the site's domains, so test environments do not write.
   - **Conversions**: `purchase` is sent by default with `transaction_id` and `value`.
     Add the other conversion events of the inventory if the user wants them.
   The template reads GA4 events only: it works with the GA4 client of the container.
4. Trigger: the **same trigger as the imported GA4 tag**. The GA4 client of an imported
   container is not always named "GA4": copy the trigger, do not retype it.
5. Save in the import workspace, **without publishing**.

### B4. Test the new server in Preview — `preview-test`

1. In the **WEB** container (each WEB container, with several sites: its own new
   subdomain), create a workspace "Switch to Quanti". Replace the current
   server address with the new one **everywhere step 3 found it**. Do not publish: this
   workspace serves the Preview now and the switch later.
   ⚠️ A Submit here would send all the traffic to the new server before the test is over.
2. Build the test table from the inventory: one event per line, its expected parameters,
   the page or action that fires it. *Open point*: Quanti has no standard event list per
   kind of site yet; derive it from the inventory.
3. Open Preview on the SERVER container (from Tag Manager, never an old link), then on the
   WEB container (the "Switch to Quanti" workspace) on the site.
4. Play the journey one event at a time, down to the test order (yourself in your
   browser, or the user). After each event, check three places:
   - **WEB Preview**: the Google tag and the event's tag fire;
   - **SERVER Preview**: the request is claimed by the GA4 client; the tags fire as before
     and the Tag QUANTI: succeeds;
   - **Data warehouse**: the hit is in `raw_hits`. Find the table with
     `get_schema_context`, show the query, then `execute_query`. *Open point*: a hit may
     appear only once its session is closed (up to 30 minutes after the last hit); if it
     is not there yet, record `blocked` and come back, do not conclude it failed.
5. **Compare with the current host, tag by tag**: open the current server container's
   Preview from the published WEB container, in another session. Same tags, same status,
   same parameters. These test hits are real hits sent to the platforms, from the new
   server instead of the old one: they are not counted twice.
6. Keep the table: one KO blocks the next step. Fix, then replay the event.

Rollback: close Preview. Nothing was published; the traffic never left the current host.

### B5. Publish the server and test the snippet — `snippet-test`

1. Publish the **new SERVER container** with a version name (e.g. "v1: copy of current
   server + Tag QUANTI:"). No visitor calls it yet: no risk. The WEB container stays as is.
2. Get the snippet: `setup_sgtm_server` `action: "snippet"` with the **WEB** container ID
   (never the server one: the tool refuses it; a wrong container leaves the site with no
   tag at all) and `site_domain` if the server has several domains.
3. Test it in a browser only: Chrome → DevTools → Network → right click on the current
   `gtm.js` (from googletagmanager.com or the current host's loader) → *Block request URL*
   → reload → Console → paste the code of the first block without the `<script>` tags.
   `gtm.js` must come from the new subdomain, status 200. Hits still go to the current
   host: expected, the published WEB container has not changed.
4. Remove the blocking (*Network request blocking*). If the test failed, send nothing to
   the developer: check the WEB container ID first.

### B6. Switch — `switch`

Redraw the kickoff diagram with the real values (domain, both subdomains, platforms the
inventory found) and say what changes for visitors: nothing visible. Both actions in the
agreed window, one after the other, with a footprint check between them.
1. **The developer deploys the snippet**, untouched: first block high in `<head>`, second
   right after `<body>`, replacing the current snippet (Google's or the current host's).
   ⚠️ Never edit its URLs by hand: the paths are specific to this server and container; a
   variation answers 404.
   Check right away (browser or `check_snippet.py` on the new page source): `gtm.js` comes
   from the new subdomain, and hits still go to the current host, without error.
2. **The user publishes the "Switch to Quanti" workspace** of the WEB container, with a
   version name. Check the footprint again: hits go to the new subdomain, status 200, and
   no call to the old subdomain remains.

If it fails, undo **only** the change at fault:
- No tag fires at all (`gtm.js` in error): the script. The developer puts the previous
  snippet back. Going back to the old server address would change nothing.
- `gtm.js` loads but hits fail, or the new server's tags error: publish the previous WEB
  container version. Hits go back to the current host; the new script can stay.
This rollback is safe as long as the current host runs and its container has not changed
since the export. *Open point*: whether cookies set by the server stay readable after a
back-and-forth between the two subdomains is not confirmed; avoid going back and forth.

### B7. Production check and observation — `data-check`

1. Without Preview, replay the journey down to the test order: the events reach the
   platforms' real-time reports and `raw_hits`.
2. Record `blocked` (no note) and tell the user to come back each day. For **at least 72
   hours**, compare each day with the **same weekday of the 4 previous weeks** from step
   4, for sessions, each key event, Google Ads conversions and Meta events:
   - within the lowest and highest of those 4 weeks → normal, say so;
   - outside that range, or an event that stopped → not normal: publish the previous WEB
     container version while you look, then troubleshooting.
   Show the user the table you compared.
3. In the current host's console, requests must drop near zero. A small remainder for a
   few days comes from cached pages. A steady flow means a place still writes the old
   address: back to step 3's list.

### B8. Cancel the current host — `decommission`

Only once step B7 is fine and the current host receives no steady flow. Until then it is
the only rollback: do not cancel early. *Open point*: Quanti has not set a minimum
observation time beyond the 72 hours; if in doubt, wait a full week and check with Quanti.
Then: the client cancels the current host, removes its DNS records, and the old server
container can be archived (it stays in their Google account).
Record `done` with `run_status: "completed"`. Sum up briefly: what moved, what was checked,
what to watch in the coming days. Improvements (moving Google Ads or Meta to the server,
renaming the dataLayer) come now, one at a time, not before.
