# Troubleshooting — server-side GTM migration to Quanti

Start with the symptom the user describes. Always prefer a rollback to a fix under
pressure: the site must keep collecting while you look. The current host keeps running
until the very end: it is the rollback.

## Same address route: migration states (`check_migration`)

- **`txt_not_visible` for a long time**: compare the record with `full_name`. Some DNS
  editors add the zone themselves (`_acme-challenge.sstrk.client.com.client.com` is the
  classic double), some want the value without quotes. One TXT per name is enough; an old
  `_acme-challenge` value left by the current host does not block, as long as the new one
  is there too.
- **`failed`**: show `state_message`. `prepare_migration` again gives a new value (10
  minutes after the failure); the TXT record must be updated with it.
- **The TXT deadline passed** (7 days): `prepare_migration` again, new value.
- **`server_not_answering` while `ready`**: the address has its certificate, but the
  Quanti server does not answer (the load balancer sees no healthy server). The usual
  cause is a new SERVER container never published: Google refuses to serve it and the
  server cannot start. Publish it, wait about 5 minutes, `check_migration` again. Never
  switch the records meanwhile: every hit would fail.
- **`not_switched` after the DNS change**: the change is not public yet, or the name still
  has a CNAME next to the new records (a name cannot have both). Wait, then check again.
- **The user changed the A/AAAA records before `ready`**: visitors who see the change get
  no tag. Put the previous records back at once, then continue the preparation.
- **The site lost its tags right after the switch**: a loading path of the current host
  is not kept. Compare the page's loaders with `status` → `inherited_paths`, add the
  missing one with `set_inherited_paths` (served within 5 minutes), or roll back the DNS
  meanwhile.

## Rollback: which change to undo

On the same address route, there is one change: put back the DNS records saved in the
runbook. The rest of this section is for the new address route.

The script and the server address are two independent changes. The script decides where
`gtm.js` loads from; `server_container_url` decides where hits go. Undo the one at fault:
- **No tag fires at all**, `gtm.js` in error in the Network tab: the script. The developer
  puts the previous snippet back (or Google's standard one, which always works).
- **`gtm.js` loads but hits fail**, or the new server's tags error: publish the previous WEB
  container version (Versions → the one before → ⋯ → Publish). Hits go back to the current
  host; the new script can stay while you look.
Safe only while the current host runs and its server container is unchanged since the
export.

## Common traps

- **Cancelling the current host too early.** Until the observation is over it is the only
  rollback, and cached pages may call it for a few days.
- **Changing the current server container during the migration.** The copy becomes wrong:
  export again, or apply the change in both containers.
- **Importing into the wrong container.** An Overwrite import into the current host's
  container erases production. Check the container ID at the top of Tag Manager.
- **Publishing the test workspace by mistake.** In test, you run Preview; you never click
  Submit on the "Switch to Quanti" workspace before the switch.
- **A forgotten place holding the old address** (second Google tag, settings variable,
  constant, custom HTML): the traffic is split between the two servers. Step 3's list.
- **Improving while migrating** (cookie settings, a new platform, renaming the dataLayer):
  any gap becomes impossible to explain. Copy as is, switch, then improve.
- **Switching at the wrong time**: Friday, before a public holiday, a sales peak, or with
  the developer and the publisher not available together.

## DNS check fails (`check_dns`)

Fix in that order:
- **The zone does not resolve**: usually the wrong zone was typed (`www.yoursite.com`, a
  full URL, or a subdomain instead of the domain bought). Derive it again from the site's
  address. If it is right, the domain's name servers are not set at the registrar.
- **A CNAME is on the name**: remove it, then add the A and AAAA. A name cannot have a
  CNAME and other records at once.
- **The AAAA is missing**: both are required. Without it, visitors on IPv6 networks never
  reach the server, and nothing shows it.
- **Wrong name**: some DNS editors want `tag`, others `tag.client.com`. Compare with
  `full_name` in the records.
- **Records right but still pending**: propagation. Record `blocked`, come back later.
  Never delete and recreate the server for this.

## Server in `error`

Show `status_message`. About DNS: run `check_dns` (a certificate in error is requested
again, at most every 10 minutes). Otherwise: Quanti support. **Never suggest deleting and
recreating the server.**

## Status stays `starting`

Up to 15 minutes is normal on first start. Beyond, the server goes to `error`: see above.

## Preview shows nothing on the new server container

- Open Preview **from Tag Manager**, never from an old link: an old link sends the hits to
  a session nobody watches.
- The new server address must be in *Server container URLs* of the NEW container (step B2, or A4):
  an import does not copy it.
- `server_container_url` in the WEB workspace: `https://` + domain, no trailing slash, no
  path, and changed in **every** place step 3 found.

## Tags fire on the current host but not on the new server

- The request is not claimed by any client: compare the clients with the inventory. A
  request no client claims gets a `404` and is not forwarded.
- A template that depends on the current host (`old_host_dependencies`) does not work
  elsewhere: find what it did; the person who set up the container, or Quanti support.

## The Tag QUANTI: does not write

- It only reads events from the GA4 client: its trigger must be the imported GA4 tag's.
- *Allowed domains* excludes the domain you test on: add it, or empty the field.
- The webhook URL is another Tag analytics webhook of the project, not the one included
  in the server: `inspect_sgtm_server` `status` → `consent_tag`.
- The hit is just not visible yet: it may appear only once its session is closed (up to
  30 minutes). Wait before concluding.

## The site lost all its tags after the snippet change

- The snippet was generated with the **SERVER** container ID: the server answers `400`.
  Roll back the script, generate it again with the WEB container ID.
- The snippet's URLs were edited by hand: a variation answers `404`. Paste it as generated.
- Run `check_snippet.py` on the new page source to see what the page really loads.

## "A request to googletagmanager.com is still blocked"

Expected. GTM's own script calls `www.googletagmanager.com/td` directly; it is GTM
telemetry, not measurement. Blocking it loses no data and it is never a billable hit.

## "Is it immune to ad blockers now?"

No, and never promise it. The paths of their server are specific to it, so public filter
lists do not recognise them, but some requests stay blockable on their parameters alone.
Details: https://docs.quanti.io/server-side-tagging

## The data dropped after the switch (B7 or A7)

1. Publish the previous WEB container version if the drop is clear and ongoing.
2. Check the server container Preview: do GA4 requests arrive, do the tags fire?
3. Check that every place holding the server address was changed, and that the published
   WEB version is the right one.
4. Look at the current host's console: a steady flow there means a forgotten place.
5. Still unclear: Quanti support, with the switch time and the server's domain.
