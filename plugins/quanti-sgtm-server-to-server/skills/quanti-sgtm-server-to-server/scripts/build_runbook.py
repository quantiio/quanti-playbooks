"""Write the migration runbook: the document the user forwards to their team.

Standard library only. Reads one JSON file of facts, prints Markdown on stdout.
Usage: python3 build_runbook.py <facts.json>

Every value comes from the facts file (Quanti tool results, the inventory, the user's
answers). A value not known yet is printed as "to be confirmed": the runbook is written
early and generated again as values arrive. Facts (all optional except route and domain):

{
  "route": "same_address" | "new_address",
  "site": "www.client.com",
  "zone": "client.com",
  "current_domain": "sstrk.client.com",          # today's collection address
  "quanti_domain": "k7p2.client.com",            # route B only (route A: current_domain)
  "records_before": [{"type": "CNAME", "name": "sstrk", "value": "..."}],
  "switch_records": [{"type": "A", "name": "sstrk", "value": "..."}],
  "txt_record": {"name": "_acme-challenge.sstrk", "value": "...", "deadline": "2026-12-11"},
  "inherited_paths": [{"path": "/abc.js", "serves": "/gtm.js"}],   # [] = checked, none
                                                  # absent = not checked yet
  "web_container": "GTM-WEB", "server_container_current": "GTM-OLD",
  "server_container_new": "GTM-NEW",
  "switch_window": "Tuesday 10 December, 10:00",
  "new_ttl": 300,
  "people": {"dns": "...", "gtm": "...", "developer": "...", "tests": "..."}
}

The text is in English: translate it for the user, never the values in backticks.
"""
import json
import sys

TBC = "_to be confirmed_"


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
# #endregion


# #region summary
def summary(facts):
    route = facts["route"]
    current = val(facts, "current_domain")
    target = current if route == "same_address" else val(facts, "quanti_domain")
    out = ["## Summary", ""]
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
    rows = [("DNS records", "dns"), ("Tag Manager (publish)", "gtm"), ("Tests", "tests")]
    if facts["route"] == "new_address":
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
    out += ["### 2. Prepare the address (DNS)", "",
            f"Owner: {who(facts, 'dns')}. Add this record in the zone {code(val(facts, 'zone'))}, "
            "and **change nothing else**:", "",
            records_table([{"type": "TXT", "name": txt.get("name", TBC), "value": txt.get("value", TBC), "ttl": 60}])
            if txt else TBC + "\n",
            f"Add it before {txt.get('deadline', TBC)}. Quanti confirms when the address is ready to switch.", "",
            "⚠️ Do **not** change the A/AAAA records of the address at this stage.", ""]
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
    out += ["### 6. Switch (DNS)", "",
            f"Owner: {who(facts, 'dns')}, during the switch window. Replace the A/AAAA records of the address "
            "with these (remove any CNAME on that name):", "",
            records_table(facts.get("switch_records"), ttl),
            "Quanti detects the switch within 5 minutes.", ""]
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


# #region build
def build(facts):
    if facts.get("route") not in ("same_address", "new_address"):
        raise ValueError("route must be same_address or new_address")
    site = val(facts, "site", val(facts, "zone"))
    out = [f"# Server-side GTM migration to Quanti — {site}", ""]
    out += summary(facts) + people(facts)
    out += steps_same_address(facts) if facts["route"] == "same_address" else steps_new_address(facts)
    return "\n".join(out).rstrip() + "\n"


def main():
    if len(sys.argv) != 2:
        print("usage: build_runbook.py <facts.json>", file=sys.stderr)
        sys.exit(2)
    try:
        with open(sys.argv[1], encoding="utf-8") as f:
            sys.stdout.write(build(json.load(f)))
    except (OSError, ValueError) as err:
        print(f"error: {err}", file=sys.stderr)
        sys.exit(1)
# #endregion


if __name__ == "__main__":
    main()
