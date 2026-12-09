"""Tests of the bundled scripts, on anonymised fixtures shaped like real exports.

Run: python3 tests/test_scripts.py -v
"""
import importlib.util
import json
import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "plugins/quanti-sgtm-server-to-server/skills/quanti-sgtm-server-to-server/scripts"
FIXTURES = ROOT / "tests/fixtures"


def load(name):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


audit = load("audit_gtm_export")
snippet = load("check_snippet")
runbook = load("build_runbook")


def export(name):
    return json.loads((FIXTURES / name).read_text())


OLD_HOST = ["oldhost.io"]


class AuditWebExport(unittest.TestCase):
    def setUp(self):
        self.out = audit.summarise(export("web-export.json"), OLD_HOST)

    def test_kind(self):
        self.assertEqual(self.out["kind"], "web")

    def test_server_url_read_through_google_tag_settings_variable(self):
        # Real exports put server_container_url in a "Google tag settings" variable (gtcs),
        # referenced by the tag, itself pointing at a constant variable.
        self.assertEqual(self.out["server_container_urls"], ["https://gtm.example.com"])
        routes = {r["tag"]: r for r in self.out["google_tags_routing"]}
        self.assertEqual(routes["Google Analytics G-ABC123"]["tag_id"], "G-ABC123")
        self.assertEqual(routes["Google Analytics G-ABC123"]["server_container_url"], ["https://gtm.example.com"])

    def test_client_side_pixels_and_ads(self):
        self.assertEqual(self.out["client_side_pixels"], {"Meta pixel": 1})
        self.assertEqual(self.out["google_ads_tags_in_browser"], ["Ads - purchase"])
        self.assertEqual(self.out["paused_tags"], ["Meta pixel"])

    def test_web_template_calling_old_host_cdn(self):
        dep = self.out["old_host_dependencies"]
        self.assertEqual([d["template"] for d in dep], ["Data Tag"])
        self.assertEqual(dep[0]["calls_old_host"], ["cdn.oldhost.io"])
        self.assertEqual(dep[0]["used_by"], 0)
        self.assertNotIn("developer.mozilla.org", dep[0]["calls_hosts"])

    def test_without_old_host_domain_nothing_is_flagged(self):
        out = audit.summarise(export("web-export.json"))
        self.assertEqual(out["old_host_dependencies"], [])
        self.assertIn("cdn.oldhost.io", out["custom_templates"][0]["calls_hosts"])


class AuditServerExport(unittest.TestCase):
    def setUp(self):
        self.out = audit.summarise(export("server-export.json"), OLD_HOST)

    def test_kind_urls_and_clients(self):
        self.assertEqual(self.out["kind"], "server")
        self.assertEqual(self.out["server_container_urls_setting"], ["https://gtm.example.com"])
        clients = {c["name"]: c for c in self.out["clients"]}
        self.assertEqual(clients["GA4"]["settings"]["cookieManagement"], "server")
        self.assertEqual(clients["GTM-WEB1234"]["custom_paths"],
                         [{"container_id": "GTM-WEB1234", "path": "/aB3xYz9"}])
        self.assertEqual(clients["Data Client - provider"]["type"], "Template: Data Client")

    def test_only_old_host_calls_are_dependencies(self):
        # Published by the old host in the gallery, but calling HubSpot only: not a dependency.
        templates = {t["template"]: t for t in self.out["custom_templates"]}
        self.assertEqual(templates["HubSpot"]["published_by"], "oldhost-labs")
        self.assertEqual(templates["HubSpot"]["calls_old_host"], [])
        self.assertEqual(templates["Data Client"]["published_by"], "OldHost")
        self.assertEqual([d["template"] for d in self.out["old_host_dependencies"]],
                         ["Store lookup (provider store)"])
        self.assertEqual(templates["HubSpot"]["used_by"], 1)

    def test_request_headers(self):
        heads = {h["header"]: h for h in self.out["request_headers_read"]}
        # Variable, getRequestHeader call and template permission are all seen.
        self.assertEqual(heads["x-geo-country"]["read_by"], ["variable: Visitor country"])
        self.assertIn("template: Bot score", heads["x-bot-score"]["read_by"])
        self.assertIn("cf-ipcountry", heads)
        # Standard headers are listed, not flagged.
        self.assertTrue(heads["user-agent"]["standard"])
        self.assertTrue(heads["x-forwarded-for"]["standard"])
        flagged = {h["header"] for h in self.out["non_standard_headers"]}
        self.assertEqual(flagged, {"x-geo-country", "x-bot-score", "cf-ipcountry"})

    def test_active_and_paused(self):
        self.assertEqual(self.out["active_tags"], ["GA4 - page_view"])
        self.assertEqual(self.out["paused_tags"], ["HubSpot page views"])

    def test_secrets_never_printed(self):
        self.assertNotIn("SECRET-TOKEN", json.dumps(self.out))


class CheckSnippet(unittest.TestCase):
    def test_custom_loader_from_host(self):
        out = snippet.analyse((FIXTURES / "snippet-custom-loader.html").read_text())
        self.assertTrue(out["uses_custom_path_from_host"])
        self.assertEqual(out["hosts"], ["gtm.example.com"])  # the CDN script is not a loader
        self.assertEqual(out["loaders"][0]["kind"], "first_party_custom_path")

    def test_custom_path_declared_by_server_container(self):
        paths = snippet.server_paths(FIXTURES / "server-export.json")
        out = snippet.analyse((FIXTURES / "snippet-container-path.html").read_text(), paths)
        self.assertEqual(out["loaders"][0]["kind"], "served_by_server_container")
        self.assertFalse(out["uses_custom_path_from_host"])

    def test_same_path_without_server_export_is_flagged(self):
        out = snippet.analyse((FIXTURES / "snippet-container-path.html").read_text())
        self.assertEqual(out["loaders"][0]["kind"], "first_party_custom_path")

    def test_google_default(self):
        out = snippet.analyse((FIXTURES / "snippet-google-default.html").read_text())
        self.assertFalse(out["uses_custom_path_from_host"])
        self.assertEqual(out["loaders"][0]["kind"], "google_default")
        self.assertEqual(out["container_ids_in_page"], ["GTM-WEB1234"])

    def test_nothing_found(self):
        out = snippet.analyse("<html><script src='https://cdn.example.com/a.js'></script></html>")
        self.assertEqual(out["loaders"], [])
        self.assertIsNotNone(out["note"])


class BuildRunbook(unittest.TestCase):
    FACTS = {
        "route": "same_address", "site": "www.example.com", "zone": "example.com",
        "current_domain": "trk.example.com",
        "records_before": [{"type": "CNAME", "name": "trk", "value": "edge.oldhost.io"}],
        "switch_records": [{"type": "A", "name": "trk", "value": "203.0.113.7"},
                           {"type": "AAAA", "name": "trk", "value": "2001:db8::7"}],
        "txt_record": {"name": "_acme-challenge.trk", "value": "tok-123", "deadline": "2026-12-11"},
        "inherited_paths": [{"path": "/abc123.js", "serves": "/gtm.js"}],
        "people": {"dns": "IT team"},
    }

    def test_same_address_carries_exact_values(self):
        out = runbook.build(self.FACTS)
        for want in ("`203.0.113.7`", "`2001:db8::7`", "`tok-123`", "`edge.oldhost.io`", "`/abc123.js`", "IT team"):
            self.assertIn(want, out)
        self.assertIn("Do **not** change the A/AAAA", out)
        self.assertNotIn("developer", out.lower().split("## steps")[0])  # no developer on this route

    def test_extra_domains_each_get_their_records(self):
        # Several sites: each address has its own TXT and switch records, in its own zone.
        facts = dict(self.FACTS)
        facts["extra_domains"] = [{"domain": "trk.example.be", "zone": "example.be",
                                   "records_before": [{"type": "CNAME", "name": "trk", "value": "be.oldhost.io"}],
                                   "txt_record": {"name": "_acme-challenge.trk", "value": "tok-be"},
                                   "switch_records": [{"type": "A", "name": "trk", "value": "203.0.113.9"}]}]
        out = runbook.build(facts)
        for want in ("`trk.example.be`", "`example.be`", "`tok-be`", "`be.oldhost.io`", "`203.0.113.9`", "one at a time"):
            self.assertIn(want, out)
        self.assertIn("any of these addresses", out)
        self.assertIn("`tok-123`", out)  # the first address is still there

    def test_unknown_values_are_marked(self):
        out = runbook.build({"route": "same_address", "current_domain": "trk.example.com"})
        self.assertIn("to be confirmed", out)

    def test_paths_unknown_vs_none(self):
        # Not checked yet must not read as "nothing to keep".
        unknown = runbook.build({"route": "same_address", "current_domain": "trk.example.com"})
        self.assertNotIn("Nothing to keep", unknown)
        none = runbook.build({"route": "same_address", "current_domain": "trk.example.com",
                              "inherited_paths": []})
        self.assertIn("Nothing to keep", none)

    def test_switch_waits_for_server(self):
        out = runbook.build(self.FACTS)
        self.assertIn("its server answers", out)
        self.assertIn("loading paths of step 3 must also answer", out)  # FACTS has one path
        self.assertLess(out.index("### 5. Before the switch"), out.index("### 6. Switch (DNS)"))

    def test_new_address(self):
        out = runbook.build({"route": "new_address", "quanti_domain": "k7p2.example.com",
                             "current_domain": "trk.example.com", "people": {"developer": "Dev"}})
        self.assertIn("`k7p2.example.com`", out)
        self.assertIn("Dev deploys the new website snippet", out)

    def test_route_invalid(self):
        with self.assertRaises(ValueError):
            runbook.build({"route": "sideways", "current_domain": "trk.example.com"})

    def test_kickoff_without_route(self):
        # The page is made at the kickoff, before the route exists.
        out = runbook.build({"current_domain": "trk.example.com", "progress": {"kickoff": "started"}})
        self.assertIn("## Where do we stand?", out)
        self.assertIn("Kickoff and prerequisites ← now", out)
        self.assertNotIn("### 6. Switch", out)

    def test_progress_checks_and_current_step(self):
        facts = dict(self.FACTS, progress={
            "kickoff": "done", "project": "done", "audit": "done", "baseline": "skipped",
            "route": "done", "create-server": "done", "inherited-paths": "done",
            "prepare-domain": {"status": "blocked", "note": "Waiting for the DNS person"}},
            todo=["Send the TXT record", {"text": "Find the DNS contact", "done": True}])
        out = runbook.build(facts)
        self.assertIn("7 of 14 steps done", out)
        self.assertIn("- [ ] Prepare the address (TXT record) (blocked: Waiting for the DNS person) ← now", out)
        self.assertIn("  - [x] Find the DNS contact", out)
        self.assertIn("- [x] Choose the route", out)

    def test_html_page(self):
        facts = dict(self.FACTS, progress={"kickoff": "done", "project": "started"},
                     todo=["<script>alert(1)</script>"], people={"lead": "Agency X"})
        page = runbook.build_html(facts)
        self.assertTrue(page.startswith("<!doctype html>"))
        self.assertIn("prefers-color-scheme:dark", page)
        self.assertIn("<code>203.0.113.7</code>", page)
        self.assertIn("Agency X", page)
        self.assertIn('class="st st-started now"', page)
        self.assertNotIn("<script>alert", page)  # user text is escaped
        self.assertIn("<h3>6. Switch (DNS)</h3>", page)
        self.assertLess(page.index("How it works"), page.index("Where do we stand?"))

    def test_diagram_follows_route(self):
        before = runbook.diagram_html({"current_domain": "trk.example.com", "platforms": ["GA4"]})
        self.assertIn("same address, or a new one", before)
        self.assertNotIn("Meta", before)
        same = runbook.diagram_html({"route": "same_address", "current_domain": "trk.example.com"})
        self.assertEqual(same.count("trk.example.com"), 2)  # before and after
        new = runbook.diagram_html({"route": "new_address", "current_domain": "trk.example.com",
                                    "quanti_domain": "k7p2.example.com"})
        self.assertIn("k7p2.example.com", new)
        self.assertIn("Your data warehouse ★", new)


if __name__ == "__main__":
    unittest.main()
