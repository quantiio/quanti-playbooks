"""Write the migration page: where the migration stands, then the runbook.

Standard library only. Reads one JSON file of facts, prints a self-contained HTML page
(default) or Markdown on stdout.
Usage: python3 build_runbook.py <facts.json> [--format html|md]

The page is made at the kickoff and generated again at the end of every step. It is read
by whoever runs the migration (the client, their agency...) and by the people they share it
with: it never assumes Quanti runs it.

Every value comes from the facts file (Quanti tool results, the inventory, the user's
answers). A value not known yet is printed as "to be confirmed". Facts (all optional):

{
  "route": "same_address" | "new_address",        # absent = not chosen yet
  "progress": {"kickoff": "done",                 # from record_guide_step / get_guide_progress
               "audit": {"status": "blocked", "note": "Waiting for the SERVER export"}},
  "todo": ["Export the WEB container", {"text": "Find the DNS contact", "done": true}],
                                                  # actions of the current step, in the
                                                  # user's language
  "updated": "2026-12-06",
  "platforms": ["GA4", "Google Ads", "Meta"],     # where the server sends today (diagram)
  "site": "www.client.com",
  "zone": "client.com",
  "current_domain": "sstrk.client.com",          # today's collection address
  "quanti_domain": "k7p2.client.com",            # route B only (route A: current_domain)
  "records_before": [{"type": "CNAME", "name": "sstrk", "value": "..."}],
  "switch_records": [{"type": "A", "name": "sstrk", "value": "..."}],
  "txt_record": {"name": "_acme-challenge.sstrk", "value": "...", "deadline": "2026-12-11"},
  "extra_domains": [{"domain": "sstrk.client.be", "zone": "client.be",   # the OTHER
                     "records_before": [...], "txt_record": {...},       # collection
                     "switch_records": [...]}],                          # subdomains, one
                                                  # entry each, same fields as above;
                                                  # values copied from the tool results
                                                  # with site_domain = that subdomain
  "inherited_paths": [{"path": "/abc.js", "serves": "/gtm.js"}],   # [] = checked, none
                                                  # absent = not checked yet
  "web_container": "GTM-WEB", "server_container_current": "GTM-OLD",
  "server_container_new": "GTM-NEW",
  "switch_window": "Tuesday 10 December, 10:00",
  "new_ttl": 300,
  "people": {"lead": "...", "dns": "...", "gtm": "...", "developer": "...", "tests": "..."}
}

The text is in English: translate it for the user, never the values in backticks / <code>.
"""
import datetime
import html
import json
import re
import sys

TBC = "_to be confirmed_"

# (slug, title, owner role). Slugs are the `step` values of the progress calls.
COMMON_STEPS = [
    ("kickoff", "Kickoff and prerequisites", "lead"),
    ("project", "Quanti project", "lead"),
    ("audit", "Inventory of today's setup", "lead"),
    ("baseline", "Reference measurement and switch window", "lead"),
    ("route", "Choose the route", "lead"),
]
ROUTE_STEPS = {
    "same_address": [
        ("create-server", "Create the Quanti server", "lead"),
        ("inherited-paths", "Keep the website's loading paths", "lead"),
        ("prepare-domain", "Prepare the address (TXT record)", "dns"),
        ("replicate", "Copy the server container", "gtm"),
        ("quanti-tag", "Add the Tag QUANTI:", "gtm"),
        ("pre-switch-check", "Before the switch", "lead"),
        ("switch", "Switch (DNS records)", "dns"),
        ("data-check", "Check and observe (72 hours at least)", "tests"),
        ("decommission", "Finish and cancel the current host", "lead"),
    ],
    "new_address": [
        ("create-server", "Create the Quanti server (new address)", "dns"),
        ("replicate", "Copy the server container", "gtm"),
        ("quanti-tag", "Add the Tag QUANTI:", "gtm"),
        ("preview-test", "Test every event in Preview", "tests"),
        ("snippet-test", "Publish the server and test the snippet", "gtm"),
        ("switch", "Switch (snippet, then WEB container)", "developer"),
        ("data-check", "Check and observe (72 hours at least)", "tests"),
        ("decommission", "Cancel the current host", "lead"),
    ],
    None: [
        ("create-server", "Create the Quanti server", "lead"),
        ("replicate", "Copy the server container", "gtm"),
        ("quanti-tag", "Add the Tag QUANTI:", "gtm"),
        ("switch", "Switch", "dns"),
        ("data-check", "Check and observe (72 hours at least)", "tests"),
        ("decommission", "Cancel the current host", "lead"),
    ],
}
PHASES = [
    ("Prepare", {"kickoff", "project", "audit", "baseline", "route"}),
    ("Build", {"create-server", "inherited-paths", "prepare-domain", "replicate", "quanti-tag",
               "pre-switch-check", "preview-test", "snippet-test"}),
    ("Switch", {"switch"}),
    ("Observe and finish", {"data-check", "decommission"}),
]
FINISHED = ("done", "skipped")
ROLE_LABEL = {"lead": "Migration lead", "dns": "DNS", "gtm": "Tag Manager",
              "developer": "Developer", "tests": "Tests"}


# #region helpers
def val(facts, key, default=TBC):
    v = facts.get(key)
    return default if v in (None, "", [], {}) else v


def code(v):
    return TBC if v == TBC else f"`{v}`"


def records_table(records, ttl=None):
    if not records:
        return TBC + "\n"
    lines = ["| Type | Name | Value | TTL |", "|---|---|---|---|"]
    for r in records:
        t = r.get("ttl", ttl if ttl is not None else "")
        lines.append(f"| {r.get('type', '')} | `{r.get('name', '')}` | `{r.get('value', '')}` | {t} |")
    return "\n".join(lines) + "\n"


def who(facts, role):
    return facts.get("people", {}).get(role) or TBC


def extras(facts):
    """Les AUTRES sous-domaines de collecte (un site par pays ou marque)."""
    return [d for d in facts.get("extra_domains") or [] if isinstance(d, dict)]


def txt_table(txt):
    if not txt:
        return TBC + "\n"
    return records_table([{"type": "TXT", "name": txt.get("name", TBC), "value": txt.get("value", TBC), "ttl": 60}])
# #endregion


# #region summary
def summary(facts):
    route = facts.get("route")
    current = val(facts, "current_domain")
    target = current if route == "same_address" else val(facts, "quanti_domain")
    out = ["## Summary", ""]
    if route is None:
        out += [f"The server-side Google Tag Manager moves to Quanti. Today's collection address is "
                f"{code(current)}. The route (same address, or a new one) is chosen after the inventory; "
                "the records and the switch steps appear here then.", "",
                "The current host keeps running until the end: it is the way back.", ""]
        return out
    if route == "same_address":
        out.append(f"The server-side Google Tag Manager moves to Quanti **on the same address**, {code(current)}. "
                   "Nothing changes on the website or in the WEB container: only the DNS records of that "
                   "address change, at the switch. Quanti answers on it with a valid certificate before the "
                   "switch, so no visitor is cut off, whatever their DNS cache.")
    else:
        out.append(f"The server-side Google Tag Manager moves to Quanti **on a new address**, {code(target)}, "
                   f"next to today's {code(current)}. Every event is tested before any visitor moves; at the "
                   "switch, the website loads a new snippet, then the WEB container sends its hits to the new "
                   "address.")
    out += ["", "| | Before | After |", "|---|---|---|",
            f"| Collection address | {code(current)} | {code(target)} |",
            *[f"| Collection address | {code(d.get('domain', TBC))} | "
              + (f"{code(d.get('domain', TBC))} |" if route == "same_address" else f"{code(d.get('new_domain', TBC))} |")
              for d in extras(facts)],
            f"| SERVER container | {code(val(facts, 'server_container_current'))} | "
            f"{code(val(facts, 'server_container_new'))} (copy) |",
            f"| WEB container | {code(val(facts, 'web_container'))} | "
            + ("unchanged |" if route == "same_address" else "server address changed |"),
            "| Website snippet | today's | " + ("unchanged |" if route == "same_address" else "new, given by Quanti |"),
            "| Data warehouse | — | every event (Tag QUANTI:) |",
            "", f"**Switch window:** {val(facts, 'switch_window')}", ""]
    return out
# #endregion


# #region people
def people(facts):
    rows = [("Runs the migration", "lead"), ("DNS records", "dns"), ("Tag Manager (publish)", "gtm"),
            ("Tests", "tests")]
    if facts.get("route") == "new_address":
        rows.insert(2, ("Website snippet", "developer"))
    out = ["## Who does what", "", "| Task | Person |", "|---|---|"]
    out += [f"| {label} | {who(facts, role)} |" for label, role in rows]
    return out + [""]
# #endregion


# #region same_address
def steps_same_address(facts):
    txt = facts.get("txt_record") or {}
    paths = facts.get("inherited_paths")  # None = pas encore vérifié, [] = aucun
    ttl = facts.get("new_ttl", 300)
    out = ["## Steps", ""]
    out += ["### 1. Before: keep the current records", "",
            "Write down today's records of the address. They are the rollback.", "",
            records_table(facts.get("records_before"))]
    for d in extras(facts):
        out += [f"{code(d.get('domain', TBC))}:", "", records_table(d.get("records_before"))]
    out += ["### 2. Prepare the address (DNS)", "",
            f"Owner: {who(facts, 'dns')}. Add this record in the zone {code(val(facts, 'zone'))}, "
            "and **change nothing else**:", "",
            txt_table(txt),
            f"Add it before {txt.get('deadline', TBC)}. Quanti confirms when the address is ready to switch.", ""]
    for d in extras(facts):
        dt = d.get("txt_record") or {}
        out += [f"{code(d.get('domain', TBC))}: in the zone {code(d.get('zone', TBC))}, before "
                f"{dt.get('deadline', TBC)}. Each address becomes ready on its own.", "", txt_table(dt)]
    out += ["⚠️ Do **not** change the A/AAAA records of " + ("any of these addresses" if extras(facts) else "the address")
            + " at this stage.", ""]
    out += ["### 3. Keep the website's loading paths", ""]
    if paths is None:
        out += [TBC, ""]
    elif paths:
        out += ["Quanti answers on these paths of the current snippet, so the website does not change:", "",
                "| Path | Serves |", "|---|---|"]
        out += [f"| `{p.get('path', '')}` | `{p.get('serves', '')}` |" for p in paths]
        out.append("")
    else:
        out += ["Nothing to keep: the website loads GTM from a standard path.", ""]
    out += ["### 4. Copy the server container", "",
            f"Owner: {who(facts, 'gtm')}. Import today's SERVER container export into the new one "
            f"({code(val(facts, 'server_container_new'))}), add the Tag QUANTI:, set *Server container URLs* "
            f"to `https://{val(facts, 'current_domain', '…')}`, then publish the new container. "
            "No visitor reaches it before the switch, but Quanti's server cannot start until it is "
            "published.", ""]
    out += ["### 5. Before the switch", "",
            "Switch only once Quanti confirms the address is ready **and** its server answers. "
            "If Quanti says the server does not answer, the new container is not published yet: "
            "switching then would lose every hit.", ""]
    if paths:
        out += ["The loading paths of step 3 must also answer on Quanti's server before the switch "
                "(confirmed by Quanti support): otherwise the website loses every tag at the switch.", ""]
    out += ["### 6. Switch (DNS)", "",
            f"Owner: {who(facts, 'dns')}, during the switch window. Replace the A/AAAA records of the address "
            "with these (remove any CNAME on that name):", "",
            records_table(facts.get("switch_records"), ttl),
            "Quanti detects the switch within 5 minutes.", ""]
    if extras(facts):
        out += ["The other addresses switch **one at a time**, each once the previous one is checked, "
                "starting with the smallest site:", ""]
        for d in extras(facts):
            out += [f"{code(d.get('domain', TBC))}, in the zone {code(d.get('zone', TBC))}:", "",
                    records_table(d.get("switch_records"), ttl)]
    out += ["### 7. Check and observe", "",
            f"Owner: {who(facts, 'tests')}. Once the switch is visible, test the journey down to a test order "
            "in Tag Manager Preview, then compare the data each day for at least 72 hours with the same weekday "
            "of the 4 previous weeks.", "",
            "About 48 hours after the switch, Quanti replaces its temporary certificate; the TXT record can then be deleted.", ""]
    out += ["### 8. Cancel the current host", "",
            "Only once the observation is fine and the current host receives no steady traffic.", ""]
    out += ["## Rollback", "",
            "| Symptom | Undo |", "|---|---|",
            "| Tags or data wrong after the switch | Put back the records of step 1. Visitors return to the "
            f"current host as their DNS updates (up to {ttl} s); Quanti keeps answering until then. |",
            "| Before the switch | Nothing to undo: visitors never left the current host. |",
            "", "The rollback works as long as the current host runs and its server container is unchanged "
            "since the export.", ""]
    return out
# #endregion


# #region new_address
def steps_new_address(facts):
    new = val(facts, "quanti_domain")
    out = ["## Steps", ""]
    out += ["### 1. DNS of the new address", "",
            f"Owner: {who(facts, 'dns')}. Add these records in the zone {code(val(facts, 'zone'))}; "
            "do not replace anything:", "",
            records_table(facts.get("switch_records"), 60)]
    for d in extras(facts):
        out += [f"{code(d.get('new_domain', TBC))}, in the zone {code(d.get('zone', TBC))}:", "",
                records_table(d.get("switch_records"), 60)]
    out += ["### 2. Copy the server container and test", "",
            f"Owner: {who(facts, 'gtm')}. Import today's SERVER container into the new one, add the Tag "
            f"QUANTI:, set *Server container URLs* to `https://{new}`, test every event in Preview through a "
            "\"Switch to Quanti\" workspace of the WEB container, then publish the new SERVER container only.", ""]
    out += ["### 3. Switch, in two moves", "",
            f"1. {who(facts, 'developer')} deploys the new website snippet given by Quanti, untouched.",
            f"2. {who(facts, 'gtm')} publishes the \"Switch to Quanti\" workspace of the WEB container.",
            "", "Check the website's network calls between the two moves.", ""]
    out += ["### 4. Check and observe", "",
            "Test the journey down to a test order, then compare the data each day for at least 72 hours "
            "with the same weekday of the 4 previous weeks.", ""]
    out += ["### 5. Cancel the current host", "",
            "Only once the observation is fine and the current host receives no steady traffic.", ""]
    out += ["## Rollback", "", "| Symptom | Undo |", "|---|---|",
            "| No tag fires at all after the snippet change | Put the previous snippet back. |",
            "| Tags load but hits fail | Publish the previous WEB container version. |", ""]
    return out
# #endregion


# #region progress
def step_list(facts):
    return COMMON_STEPS + ROUTE_STEPS[facts.get("route")]


def step_state(facts, slug):
    """(status, note) of a step: done, skipped, started, failed, blocked or todo."""
    p = (facts.get("progress") or {}).get(slug)
    if isinstance(p, dict):
        return p.get("status") or "todo", p.get("note") or ""
    return p or "todo", ""


def current_step(facts):
    """The step being worked on: the last one started/blocked/failed, else the first not finished."""
    steps = step_list(facts)
    for slug, _, _ in reversed(steps):
        if step_state(facts, slug)[0] in ("started", "blocked", "failed"):
            return slug
    for slug, _, _ in steps:
        if step_state(facts, slug)[0] not in FINISHED:
            return slug
    return None


def todo_items(facts):
    out = []
    for t in facts.get("todo") or []:
        if isinstance(t, dict):
            out.append((str(t.get("text", "")), bool(t.get("done"))))
        else:
            out.append((str(t), False))
    return out


def progress_md(facts):
    steps, cur = step_list(facts), current_step(facts)
    done = sum(1 for s, _, _ in steps if step_state(facts, s)[0] in FINISHED)
    out = ["## Where do we stand?", "", f"{done} of {len(steps)} steps done.", ""]
    for slug, title, role in steps:
        status, note = step_state(facts, slug)
        box = "x" if status in FINISHED else " "
        extra = f" ({status}{': ' + note if note else ''})" if status in ("blocked", "failed", "skipped") else ""
        mark = " ← now" if slug == cur else ""
        out.append(f"- [{box}] {title}{extra}{mark}")
        if slug == cur:
            out += [f"  - [{'x' if d else ' '}] {t}" for t, d in todo_items(facts)]
    if facts.get("route") is None:
        out += ["", "The steps after the route depend on it: they are listed once it is chosen."]
    return out + [""]
# #endregion


# #region build
def build(facts):
    """The page in Markdown: progress, then the runbook."""
    if facts.get("route") not in (None, "same_address", "new_address"):
        raise ValueError("route must be same_address, new_address or absent")
    site = val(facts, "site", val(facts, "zone"))
    out = [f"# Server-side GTM migration to Quanti: {site}", ""]
    out += progress_md(facts) + summary(facts) + people(facts)
    if facts.get("route") == "same_address":
        out += steps_same_address(facts)
    elif facts.get("route") == "new_address":
        out += steps_new_address(facts)
    return "\n".join(out).rstrip() + "\n"
# #endregion


# #region markdown_to_html
def inline(text):
    """Escape, then the few inline marks the runbook uses: `code`, **bold**, _italic_."""
    t = html.escape(text, quote=False)
    t = re.sub(r"`([^`]+)`", r"<code>\1</code>", t)
    t = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", t)
    t = re.sub(r"(?<![\w*])\*([^*]+)\*(?![\w*])", r"<em>\1</em>", t)
    return re.sub(r"(?<!\w)_([^_]+)_(?!\w)", r'<em class="tbc">\1</em>', t)


def md_to_html(md):
    """Markdown of the runbook part (headings, paragraphs, tables, lists) → HTML."""
    out, para, table, items = [], [], [], []

    def flush():
        if para:
            out.append(f"<p>{inline(' '.join(para))}</p>")
            para.clear()
        if table:
            head, *rows = [[c.strip() for c in r.strip().strip("|").split("|")] for r in table
                           if not re.match(r"^\|[-| ]+\|$", r.strip())]
            out.append('<div class="tw"><table><thead><tr>' + "".join(f"<th>{inline(c)}</th>" for c in head)
                       + "</tr></thead><tbody>"
                       + "".join("<tr>" + "".join(f"<td>{inline(c)}</td>" for c in r) + "</tr>" for r in rows)
                       + "</tbody></table></div>")
            table.clear()
        if items:
            out.append("<ol>" + "".join(f"<li>{inline(i)}</li>" for i in items) + "</ol>")
            items.clear()

    for line in md.splitlines():
        s = line.strip()
        if not s:
            flush()
        elif s.startswith("|"):
            if para or items:
                flush()
            table.append(s)
        elif m := re.match(r"^(#{2,3}) (.*)", s):
            flush()
            lvl = len(m.group(1))
            out.append(f"<h{lvl}>{inline(m.group(2))}</h{lvl}>")
        elif m := re.match(r"^\d+\. (.*)", s):
            if para or table:
                flush()
            items.append(m.group(1))
        else:
            if table or items:
                flush()
            para.append(s)
    flush()
    return "\n".join(out)
# #endregion


# #region progress_html
ICON = {"done": "✓", "skipped": "–", "started": "●", "blocked": "⏸", "failed": "!", "todo": ""}


def progress_html(facts):
    steps, cur = step_list(facts), current_step(facts)
    done = sum(1 for s, _, _ in steps if step_state(facts, s)[0] in FINISHED)
    pct = round(100 * done / len(steps))
    out = ['<section class="card"><h2>Where do we stand?</h2>',
           f'<div class="bar" role="progressbar" aria-valuenow="{pct}" aria-valuemin="0" aria-valuemax="100">'
           f'<span style="width:{pct}%"></span></div>',
           f'<p class="muted">{done} of {len(steps)} steps done</p>']
    for phase, slugs in PHASES:
        in_phase = [s for s in steps if s[0] in slugs]
        if not in_phase:
            continue
        out.append(f'<h3 class="phase">{html.escape(phase)}</h3><ul class="steps">')
        for slug, title, role in in_phase:
            status, note = step_state(facts, slug)
            if slug == cur and status == "todo":
                status = "started"
            cls = f"st st-{status}" + (" now" if slug == cur else "")
            out.append(f'<li class="{cls}"><span class="box" aria-hidden="true">{ICON.get(status, "")}</span>'
                       f'<div><div class="t">{html.escape(title)}'
                       f'<span class="who">{html.escape(ROLE_LABEL[role])}: {inline(who(facts, role))}</span></div>')
            if note and status in ("blocked", "failed", "skipped"):
                out.append(f'<div class="note">{html.escape(note)}</div>')
            if slug == cur and todo_items(facts):
                out.append('<ul class="todo">' + "".join(
                    f'<li class="{"ok" if d else ""}"><span class="box" aria-hidden="true">{"✓" if d else ""}</span>'
                    f"{html.escape(t)}</li>" for t, d in todo_items(facts)) + "</ul>")
            out.append("</div></li>")
        out.append("</ul>")
    if facts.get("route") is None:
        out.append('<p class="muted">The steps after the route depend on it: they are listed once it is chosen.</p>')
    return "\n".join(out) + "</section>"
# #endregion


# #region diagram
DEFAULT_PLATFORMS = ["GA4", "Google Ads", "Meta"]


def svg_text(x, y, text, cls="", size=None):
    """One centred line; long values (domains) shrink so they stay inside their box."""
    text = str(text)
    if size is None:
        size = 13 if len(text) <= 30 else max(9, round(13 * 30 / len(text)))
    return (f'<text x="{x}" y="{y}" text-anchor="middle" font-size="{size}" class="{cls}">'
            f"{html.escape(text)}</text>")


def svg_column(title, site, address, server, platforms, quanti, height):
    """One side of the before/after diagram, drawn top to bottom."""
    w, cx = 340, 170
    srv = "dg-box dg-q" if quanti else "dg-box"
    out = [f'<svg viewBox="0 0 {w} {height}" role="img" aria-label="{html.escape(title)}">',
           f'<text x="{cx}" y="18" text-anchor="middle" class="dg-title">{html.escape(title)}</text>',
           '<rect x="40" y="32" width="260" height="46" rx="8" class="dg-box"/>',
           svg_text(cx, 51, "Browser", "dg-muted", 12), svg_text(cx, 69, site, "dg-strong"),
           f'<line x1="{cx}" y1="78" x2="{cx}" y2="100" class="dg-line"/>',
           f'<path d="M{cx - 5} 94 L{cx} 101 L{cx + 5} 94" class="dg-head"/>',
           f'<rect x="40" y="102" width="260" height="56" rx="8" class="{srv}"/>',
           svg_text(cx, 125, address, "dg-mono"), svg_text(cx, 145, server, "dg-muted", 12)]
    last = 190 + (len(platforms) - 1) * 38
    out.append(f'<line x1="70" y1="158" x2="70" y2="{last}" class="dg-line"/>')
    for i, (name, new) in enumerate(platforms):
        y = 175 + i * 38
        out += [f'<line x1="70" y1="{y + 15}" x2="100" y2="{y + 15}" class="dg-line"/>',
                f'<rect x="100" y="{y}" width="200" height="30" rx="15" class="{"dg-new" if new else "dg-pill"}"/>',
                svg_text(200, y + 20, name + (" ★" if new else ""), "dg-strong" if new else "", 13)]
    return "".join(out) + "</svg>"


def diagram_html(facts):
    route = facts.get("route")
    site = val(facts, "site", "www.yoursite.com")
    current = val(facts, "current_domain", "<current>.yoursite.com")
    after = {"same_address": current, "new_address": val(facts, "quanti_domain", "<new>.yoursite.com")}.get(
        route, "same address, or a new one")
    names = facts.get("platforms") or DEFAULT_PLATFORMS
    before_p = [(n, False) for n in names]
    after_p = before_p + [("Your data warehouse", True)]
    height = 175 + len(after_p) * 38 + 4
    return ('<section class="card"><h2>How it works</h2><div class="dg">'
            + svg_column("BEFORE", site, current, "Server at your current host", before_p, False, height)
            + svg_column("AFTER", site, after, "Quanti server", after_p, True, height)
            + '</div><p class="muted">Same tags, copied as is. ★ New: every event is also written to your data '
              "warehouse. The current host keeps running until the end: it is the way back. One change at a "
              "time, each one can be undone.</p></section>")
# #endregion


# #region build_html
CSS = """
:root{--bg:#f9fafb;--card:#fff;--text:#030712;--muted:#6b7280;--line:#e5e7eb;--ok:#00c26d;
--okbg:#edfff7;--now:#ff340f;--nowbg:#fff2ed;--warn:#c70e07;--code:#f3f4f6}
@media (prefers-color-scheme:dark){:root:not([data-theme="light"]){--bg:#030712;--card:#111827;
--text:#f9fafb;--muted:#9ca3af;--line:#374151;--ok:#10ff9c;--okbg:#003720;--now:#ff5e37;
--nowbg:#450507;--warn:#ff9570;--code:#1f2937}}
:root[data-theme="dark"]{--bg:#030712;--card:#111827;--text:#f9fafb;--muted:#9ca3af;--line:#374151;
--ok:#10ff9c;--okbg:#003720;--now:#ff5e37;--nowbg:#450507;--warn:#ff9570;--code:#1f2937}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--text);font:15px/1.55 Inter,system-ui,-apple-system,
"Segoe UI",Arial,sans-serif}
main{max-width:860px;margin:0 auto;padding:24px 16px 64px}
header .eyebrow{font:12px/1 ui-monospace,"SF Mono",Menlo,monospace;letter-spacing:1.9px;
text-transform:uppercase;color:var(--muted)}
h1{font-size:26px;font-weight:500;margin:8px 0 4px}h2{font-size:20px;font-weight:500;margin:0 0 12px}
h3{font-size:16px;font-weight:500;margin:20px 0 8px}
.card{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:20px;margin-top:20px}
.muted{color:var(--muted);font-size:13px}
.bar{height:8px;background:var(--line);border-radius:8px;overflow:hidden}
.bar span{display:block;height:100%;background:var(--ok)}
.phase{font:12px/1 ui-monospace,"SF Mono",Menlo,monospace;letter-spacing:1.9px;text-transform:uppercase;
color:var(--muted);margin-top:22px}
ul.steps,ul.todo{list-style:none;margin:0;padding:0}
.steps>li{display:flex;gap:12px;padding:10px;border-radius:8px}
.steps>li.now{background:var(--nowbg)}
.box{flex:none;width:22px;height:22px;border:2px solid var(--line);border-radius:6px;display:grid;
place-items:center;font-size:13px;font-weight:700;margin-top:1px}
.st-done>.box,.todo li.ok .box{background:var(--ok);border-color:var(--ok);color:#030712}
.st-skipped>.box{color:var(--muted)}
.st-started>.box{border-color:var(--now);color:var(--now)}
.st-blocked>.box,.st-failed>.box{border-color:var(--warn);color:var(--warn)}
.st-done .t,.st-skipped .t{color:var(--muted)}
.t{font-weight:500}.who{display:block;font-weight:400;font-size:13px;color:var(--muted)}
.note{font-size:13px;color:var(--warn);margin-top:2px}
.todo{margin-top:8px!important}.todo li{display:flex;gap:10px;align-items:flex-start;padding:4px 0;
font-size:14px}.todo .box{width:18px;height:18px;font-size:11px}.todo li.ok{color:var(--muted);
text-decoration:line-through}
code{font:13px ui-monospace,"SF Mono",Menlo,monospace;background:var(--code);padding:1px 5px;
border-radius:4px;overflow-wrap:anywhere}
em.tbc{color:var(--muted)}
.tw{overflow-x:auto;margin:8px 0}table{border-collapse:collapse;width:100%;font-size:14px}
th,td{border-bottom:1px solid var(--line);padding:6px 8px;text-align:left;vertical-align:top}
th{font-weight:500;color:var(--muted)}
.dg{display:flex;flex-wrap:wrap;gap:12px;justify-content:center;margin:4px 0 8px}
.dg svg{flex:1 1 280px;max-width:380px;height:auto}
.dg text{fill:var(--text);font-family:Inter,system-ui,-apple-system,"Segoe UI",Arial,sans-serif}
.dg .dg-title{font:12px ui-monospace,"SF Mono",Menlo,monospace;letter-spacing:1.9px;fill:var(--muted)}
.dg .dg-muted{fill:var(--muted)}.dg .dg-strong{font-weight:500}
.dg .dg-mono{font-family:ui-monospace,"SF Mono",Menlo,monospace}
.dg-box,.dg-pill{fill:var(--card);stroke:var(--line);stroke-width:1.5}
.dg-q{stroke:var(--ok);stroke-width:2}.dg-new{fill:var(--okbg);stroke:var(--ok);stroke-width:1.5}
.dg-line{stroke:var(--muted);stroke-width:1.5}.dg-head{fill:none;stroke:var(--muted);stroke-width:1.5}
"""


def build_html(facts):
    """The page as a self-contained HTML document: progress card, then the runbook card."""
    md = build(facts)
    site = val(facts, "site", val(facts, "zone"))
    runbook_md = md.split("## Summary", 1)[1]
    updated = facts.get("updated") or datetime.date.today().isoformat()
    route = {"same_address": "Same address", "new_address": "New address"}.get(facts.get("route"),
                                                                              "Route to be chosen")
    return ("<!doctype html><html><head><meta charset=\"utf-8\">"
            "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
            f"<title>sGTM migration plan</title><style>{CSS}</style></head><body><main>"
            f'<header><div class="eyebrow">Server-side GTM migration to Quanti · {html.escape(route)}</div>'
            f"<h1>{inline(str(site))}</h1>"
            f'<p class="muted">Updated {html.escape(str(updated))}. The current host keeps running until the '
            "end: it is the way back.</p></header>"
            + diagram_html(facts) + progress_html(facts)
            + '<section class="card">' + md_to_html("## Summary" + runbook_md) + "</section>"
            "</main></body></html>\n")


def main():
    args = sys.argv[1:]
    fmt = "html"
    if "--format" in args:
        i = args.index("--format")
        fmt = args[i + 1] if i + 1 < len(args) else ""
        del args[i:i + 2]
    if len(args) != 1 or fmt not in ("html", "md"):
        print("usage: build_runbook.py <facts.json> [--format html|md]", file=sys.stderr)
        sys.exit(2)
    try:
        with open(args[0], encoding="utf-8") as f:
            facts = json.load(f)
        sys.stdout.write(build_html(facts) if fmt == "html" else build(facts))
    except (OSError, ValueError) as err:
        print(f"error: {err}", file=sys.stderr)
        sys.exit(1)
# #endregion


if __name__ == "__main__":
    main()
