import json
import os
import shutil
import tempfile
import time
import unittest
from collections import deque
from unittest.mock import patch

import app
import quota_guard
import webdev_tools

HTML = """<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>Demo Site</title><link rel="stylesheet" href="styles.css"></head>
<body><h1>Demo</h1><script src="app.js"></script></body>
</html>"""
CSS = ":root{--bg:#000;--fg:#fff}body{background:var(--bg);color:var(--fg);line-height:1.6}"
JS = "document.body.dataset.ready='1';"
WEBSITE_TEXT = f"```html\n{HTML}\n```\n```css\n{CSS}\n```\n```js\n{JS}\n```"

COMPONENT_TEXT = (
    "```html\n<profile-card><h2>Ada</h2><slot></slot></profile-card>\n```\n"
    "```css\n:host{display:block;padding:var(--space-4,1rem);color:var(--fg,#fff)}\n```"
)
TOKENS_TEXT = (
    "```css\n:root{--bg:#0b0f14;--fg:#e8eef5;--accent:#6fb3ff;--card:#111a24;"
    "--border:#2a3b4d;--radius:12px}\n```\n"
    "```css\n:root{--font-base:system-ui;--text-xs:.75rem;--space-0:0;--space-4:1rem}\n```"
)
PATTERN_TEXT = (
    '```html\n<div class="pattern"><button aria-expanded="false">Open</button>'
    "<div hidden>Panel</div></div>\n```\n"
    "```css\n.pattern{display:grid;gap:var(--space-2,.5rem)}\n```"
)
SITEMAP = {
    "pages": [
        {"route": "/", "title": "Home", "sections": ["hero", "cta"], "parent": None},
        {"route": "/about", "title": "About", "sections": ["team"], "parent": "/"},
    ],
    "navigation": [{"path": "/", "label": "Home"}, {"path": "/about", "label": "About"}],
    "notes": "Two pages.",
}
SITEMAP_TEXT = json.dumps(SITEMAP)


class WebDevBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="rose-webdev-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.registry = os.path.join(self.tmp, "websites.json")
        self.sites = os.path.join(self.tmp, "sites")
        self.env = patch.dict(os.environ, {
            "WEBDEV_API_KEY": "test-key",
            "ROSE_WEBDEV_PLAN": "0",
            "ROSE_WEBDEV_USE_MAIN_KEY": "0",
        })
        self.env.start()
        self.addCleanup(self.env.stop)
        for target, value in (
                ("REGISTRY", self.registry),
                ("SITES_DIR", self.sites),
                ("_generation_times", deque()),
                ("MAX_GENERATIONS_PER_HOUR", 10),
                ("MAX_SITES", 50),
                ("note", lambda message: None),
        ):
            patcher = patch.object(webdev_tools, target, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def build(self, kind="website", description="A tiny demo site", name="Demo",
              generator=None):
        return webdev_tools.build(kind, description, name=name,
                                  generator=generator or (lambda prompt: WEBSITE_TEXT))


class TestHelpers(WebDevBase):
    def test_split_fenced_blocks(self):
        blocks = webdev_tools.split_blocks(WEBSITE_TEXT, 3)
        self.assertEqual(len(blocks), 3)
        self.assertIn("<!doctype html>", blocks[0])
        self.assertIn("background", blocks[1])
        self.assertIn("dataset", blocks[2])

    def test_split_dash_separated_blocks(self):
        text = "```html\n<p>hi</p>\n```\n---\n```css\np{color:red}\n```"
        blocks = webdev_tools.split_blocks(text, 2)
        self.assertEqual(blocks[0].strip(), "<p>hi</p>")
        self.assertEqual(blocks[1].strip(), "p{color:red}")

    def test_split_missing_blocks_is_input_error(self):
        with self.assertRaises(webdev_tools.WebDevInputError):
            webdev_tools.split_blocks("just prose", 3)

    def test_parse_json_tolerates_fences_and_prose(self):
        text = "Here you go:\n```json\n" + SITEMAP_TEXT + "\n```"
        self.assertEqual(webdev_tools._parse_json_object(text)["pages"][1]["route"],
                         "/about")

    def test_parse_json_rejects_garbage(self):
        with self.assertRaises(webdev_tools.WebDevInputError):
            webdev_tools._parse_json_object("not json at all")

    def test_slug_and_title(self):
        record = self.build(name="My Fancy Site!!")
        self.assertEqual(record["slug"], "my-fancy-site")
        self.assertEqual(record["title"], "My Fancy Site!!")

    def test_html_title_is_used_when_name_is_blank(self):
        record = self.build(name="")
        self.assertEqual(record["title"], "Demo Site")

    def test_status_reports_dedicated_key(self):
        info = webdev_tools.status()
        self.assertTrue(info["configured"])
        self.assertEqual(info["key_mode"], "dedicated")

    def test_status_reports_missing_key(self):
        with patch.dict(os.environ, {"WEBDEV_API_KEY": "", "GEMINI_API_KEY": ""}):
            info = webdev_tools.status()
        self.assertFalse(info["configured"])
        self.assertEqual(info["key_mode"], "missing")

    def test_shared_key_mode_is_opt_in(self):
        with patch.dict(os.environ, {
                "WEBDEV_API_KEY": "",
                "GEMINI_API_KEY": "main-key",
                "ROSE_WEBDEV_USE_MAIN_KEY": "1"}):
            self.assertEqual(webdev_tools.key_mode(), "shared")

    def test_tools_are_documented(self):
        self.assertGreaterEqual(len(webdev_tools.TOOLS), 8)
        for tool in webdev_tools.TOOLS:
            self.assertTrue(callable(tool))
            self.assertTrue((tool.__doc__ or "").strip(), tool.__name__)


class TestBuilds(WebDevBase):
    def test_build_website_writes_files_and_record(self):
        record = self.build()
        folder = os.path.join(self.sites, record["slug"])
        self.assertEqual(sorted(name for name in os.listdir(folder)
                                if name != "site.json"),
                         ["app.js", "index.html", "styles.css"])
        self.assertEqual(record["kind"], "website")
        self.assertEqual(record["entry"], "index.html")
        self.assertEqual(record["preview"], f"/webdev/site/{record['slug']}/")
        self.assertTrue(record["files"])
        with open(os.path.join(folder, "site.json"), encoding="utf-8") as handle:
            on_disk = json.load(handle)
        self.assertEqual(on_disk["slug"], record["slug"])

    def test_build_website_without_js_still_serves_linked_app_js(self):
        text = f"```html\n{HTML}\n```\n```css\n{CSS}\n```"
        record = self.build(generator=lambda prompt: text)
        names = [item["name"] for item in record["files"]]
        self.assertIn("app.js", names)

    def test_build_website_without_js_link_skips_app_js(self):
        html = HTML.replace('<script src="app.js"></script>', "")
        text = f"```html\n{html}\n```\n```css\n{CSS}\n```"
        record = self.build(generator=lambda prompt: text)
        names = [item["name"] for item in record["files"]]
        self.assertNotIn("app.js", names)

    def test_build_rejects_incomplete_html(self):
        text = "```html\n<p>nope</p>\n```\n```css\np{color:red}\n```\n```js\n\n```"
        with self.assertRaises(webdev_tools.WebDevInputError):
            self.build(generator=lambda prompt: text)

    def test_build_rejects_oversized_output(self):
        huge = "x" * (webdev_tools.MAX_FILE_BYTES + 10)
        text = f"```html\n{HTML}\n```\n```css\n{huge}\n```\n```js\n\n```"
        with self.assertRaises(webdev_tools.WebDevInputError):
            self.build(generator=lambda prompt: text)

    def test_component_build_creates_preview(self):
        record = self.build("components", "A profile card", "Profile card",
                            lambda prompt: COMPONENT_TEXT)
        names = [item["name"] for item in record["files"]]
        self.assertEqual(record["entry"], "preview.html")
        self.assertIn("component.html", names)
        self.assertIn("component.css", names)
        self.assertIn("preview.html", names)

    def test_component_preview_scopes_host_styles(self):
        record = self.build("components", "A profile card", "Profile card",
                            lambda prompt: COMPONENT_TEXT)
        with open(os.path.join(self.sites, record["slug"], "preview.html"),
                  encoding="utf-8") as handle:
            preview = handle.read()
        self.assertNotIn(":host", preview)
        self.assertIn("profile-card{display:block", preview.replace(" ", ""))
        self.assertNotIn('<link rel="stylesheet" href="component.css">', preview)

    def test_design_system_build(self):
        record = self.build("design-system", "Dark tokens", "Tokens",
                            lambda prompt: TOKENS_TEXT)
        names = [item["name"] for item in record["files"]]
        self.assertIn("tokens.css", names)
        self.assertIn("typography.css", names)

    def test_pattern_build(self):
        record = self.build("pattern", "An accordion", "Accordion",
                            lambda prompt: PATTERN_TEXT)
        names = [item["name"] for item in record["files"]]
        self.assertIn("pattern.html", names)
        self.assertIn("pattern.css", names)

    def test_sitemap_build_keeps_plan(self):
        record = self.build("sitemap", "Two pages", "Map",
                            lambda prompt: SITEMAP_TEXT)
        self.assertEqual(record["plan"]["pages"][1]["route"], "/about")
        names = [item["name"] for item in record["files"]]
        self.assertIn("sitemap.json", names)

    def test_unknown_kind_is_rejected(self):
        with self.assertRaises(webdev_tools.WebDevInputError):
            self.build("banana")

    def test_description_is_trimmed_and_required(self):
        record = self.build(description="  A   demo   site  ")
        self.assertEqual(record["description"], "A demo site")
        with self.assertRaises(webdev_tools.WebDevInputError):
            self.build(description="   ")

    def test_rate_limit(self):
        with patch.object(webdev_tools, "MAX_GENERATIONS_PER_HOUR", 1):
            self.build()
            with self.assertRaises(webdev_tools.WebDevRateLimitError):
                self.build()

    def test_storage_limit(self):
        with patch.object(webdev_tools, "MAX_SITES", 1):
            self.build()
            with self.assertRaises(webdev_tools.WebDevRateLimitError):
                self.build()

    def test_duplicate_names_get_unique_slugs(self):
        first = self.build(name="Same")
        second = self.build(name="Same")
        self.assertNotEqual(first["slug"], second["slug"])
        self.assertEqual(second["slug"], "same-2")


class TestReviseAndDelete(WebDevBase):
    def test_revise_rewrites_files_and_updates_record(self):
        record = self.build()
        changed = WEBSITE_TEXT.replace("--bg:#000", "--bg:#123456")
        prompts = []
        revised = webdev_tools.revise(
            record["slug"], "make it blue",
            generator=lambda prompt: (prompts.append(prompt), changed)[1])
        self.assertEqual(revised["slug"], record["slug"])
        self.assertTrue(any("make it blue" in prompt for prompt in prompts),
                        "the revision request must reach the model")
        with open(os.path.join(self.sites, record["slug"], "styles.css"),
                  encoding="utf-8") as handle:
            self.assertIn("#123456", handle.read())
        self.assertEqual(len(webdev_tools.list_site_records()), 1)

    def test_revise_by_title(self):
        record = self.build(name="Findable Site")
        match = webdev_tools._match_site("findable")
        self.assertEqual(match["slug"], record["slug"])

    def test_revise_unknown_slug(self):
        with self.assertRaises(webdev_tools.WebDevNotFoundError):
            webdev_tools.revise("nope-nope", "change")

    def test_delete_removes_folder_and_record(self):
        record = self.build()
        folder = os.path.join(self.sites, record["slug"])
        self.assertTrue(os.path.isdir(folder))
        webdev_tools.delete_record(record["slug"])
        self.assertFalse(os.path.isdir(folder))
        self.assertEqual(webdev_tools.list_site_records(), [])
        with self.assertRaises(webdev_tools.WebDevNotFoundError):
            webdev_tools.delete_record(record["slug"])

    def test_site_zip_contains_project_files(self):
        record = self.build()
        import io
        import zipfile
        with zipfile.ZipFile(io.BytesIO(webdev_tools.site_zip_bytes(record["slug"]))) as archive:
            names = set(archive.namelist())
        self.assertIn("index.html", names)
        self.assertIn("styles.css", names)
        self.assertIn("app.js", names)


class TestPreviewPaths(WebDevBase):
    def test_preview_path_blocks_traversal(self):
        record = self.build()
        self.assertIsNotNone(webdev_tools.site_file_path(record["slug"], "index.html"))
        for bad in ("../secret", "../../etc/passwd", "/etc/passwd", ".hidden",
                    "nested/../../x", "index.html\\x"):
            self.assertIsNone(webdev_tools.site_file_path(record["slug"], bad), bad)

    def test_preview_path_blocks_bad_slugs(self):
        self.build()
        for slug in ("../app", "UPPER", "a" * 61, "", "with space"):
            self.assertIsNone(webdev_tools.site_file_path(slug, "index.html"), slug)

    def test_unknown_file(self):
        record = self.build()
        self.assertIsNone(webdev_tools.site_file_path(record["slug"], "missing.html"))


class TestRoutes(WebDevBase):
    def client(self, remote="127.0.0.1"):
        client = app.app.test_client()
        client.environ_base["REMOTE_ADDR"] = remote
        return client

    def test_status_and_list(self):
        self.build()
        response = self.client().get("/webdev/status")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.get_json()["configured"])
        response = self.client().get("/webdev/sites")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.get_json()["sites"]), 1)

    def test_generate_is_local_only(self):
        response = self.client("203.0.113.7").post(
            "/webdev/generate", json={"type": "website", "description": "A site"})
        self.assertEqual(response.status_code, 403)

    def test_generate_route_builds_site(self):
        with patch.object(webdev_tools, "_model_text", return_value=WEBSITE_TEXT):
            response = self.client().post("/webdev/generate", json={
                "type": "website", "description": "A tiny demo site", "name": "Demo"})
        self.assertEqual(response.status_code, 201)
        site = response.get_json()["site"]
        self.assertEqual(site["kind"], "website")
        self.assertTrue(os.path.isdir(os.path.join(self.sites, site["slug"])))

    def test_generate_route_maps_input_errors(self):
        response = self.client().post("/webdev/generate", json={
            "type": "website", "description": ""})
        self.assertEqual(response.status_code, 400)

    def test_generate_route_maps_rate_limit(self):
        with patch.object(webdev_tools, "_reserve_generation",
                          side_effect=webdev_tools.WebDevRateLimitError("slow down")):
            response = self.client().post("/webdev/generate", json={
                "type": "website", "description": "A site"})
        self.assertEqual(response.status_code, 429)
        self.assertIn("slow down", response.get_json()["error"])

    def test_preview_serves_html_with_sandbox_csp(self):
        record = self.build()
        response = self.client().get(f"/webdev/site/{record['slug']}/")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"<!doctype html>", response.data.lower())
        policy = response.headers["Content-Security-Policy"]
        self.assertIn("sandbox", policy)
        self.assertIn("default-src 'none'", policy)
        self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")

    def test_preview_serves_css(self):
        record = self.build()
        response = self.client().get(f"/webdev/site/{record['slug']}/styles.css")
        self.assertEqual(response.status_code, 200)
        self.assertIn("text/css", response.headers["Content-Type"])
        self.assertEqual(response.headers["Content-Type"].count("charset"), 1)

    def test_preview_blocks_traversal(self):
        record = self.build()
        response = self.client().get(f"/webdev/site/{record['slug']}/../site.json")
        self.assertEqual(response.status_code, 404)

    def test_revise_route(self):
        record = self.build()
        changed = WEBSITE_TEXT.replace("--bg:#000", "--bg:#222222")
        with patch.object(webdev_tools, "_model_text", return_value=changed):
            response = self.client().post(
                f"/webdev/sites/{record['slug']}/revise", json={"change": "darker"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["site"]["slug"], record["slug"])

    def test_delete_route(self):
        record = self.build()
        response = self.client().delete(f"/webdev/sites/{record['slug']}")
        self.assertEqual(response.status_code, 200)
        self.assertFalse(os.path.isdir(os.path.join(self.sites, record["slug"])))

    def test_public_record_uses_preview_origin(self):
        record = self.build()
        with patch.object(webdev_tools, "PREVIEW_ORIGIN", "http://127.0.0.1:8766"):
            shown = webdev_tools.public_record(record)
        self.assertEqual(shown["preview"],
                         f"http://127.0.0.1:8766/{record['slug']}/")

    def test_isolated_preview_app_serves_site(self):
        record = self.build()
        client = app.preview_app.test_client()
        response = client.get(f"/{record['slug']}/")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"<!doctype html>", response.data.lower())
        policy = response.headers["Content-Security-Policy"]
        self.assertNotIn("sandbox", policy)
        self.assertIn("frame-ancestors", policy)
        self.assertIn("connect-src 'none'", policy)
        self.assertEqual(response.headers["Referrer-Policy"], "no-referrer")

    def test_isolated_preview_blocks_traversal(self):
        record = self.build()
        client = app.preview_app.test_client()
        response = client.get(f"/{record['slug']}/../site.json")
        self.assertEqual(response.status_code, 404)

    def test_status_reports_preview_origin(self):
        with patch.object(webdev_tools, "PREVIEW_ORIGIN", "http://127.0.0.1:8766"):
            info = webdev_tools.status()
        self.assertEqual(info["preview_origin"], "http://127.0.0.1:8766")

    def test_download_route(self):
        record = self.build()
        response = self.client().get(f"/webdev/sites/{record['slug']}/download")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, "application/zip")
        self.assertIn(record["slug"] + ".zip", response.headers["Content-Disposition"])


class TestToolErrors(WebDevBase):
    def test_generate_returns_message_instead_of_raising(self):
        messages = []
        with patch.object(webdev_tools, "note", messages.append), \
                patch.object(webdev_tools, "_build_website",
                             side_effect=webdev_tools.WebDevConfigError("no key")):
            result = webdev_tools.generate_website("A site")
        self.assertEqual(result, "no key")
        self.assertTrue(messages and "no key" in messages[0])

    def test_revise_and_delete_return_messages(self):
        with patch.object(webdev_tools, "_match_site",
                          side_effect=webdev_tools.WebDevNotFoundError("missing")):
            self.assertEqual(webdev_tools.revise_website("nope", "change"), "missing")
            self.assertEqual(webdev_tools.delete_website("nope"), "missing")

    def test_list_websites_empty_message(self):
        self.assertIn("empty", webdev_tools.list_websites().lower())


class TestToolRouting(unittest.TestCase):
    def names(self, text):
        return {tool.__name__ for tool in quota_guard.select_tools(app.TOOLS, text)}

    def test_website_request_offers_web_tools(self):
        names = self.names("build me a portfolio website")
        self.assertIn("generate_website", names)
        self.assertIn("revise_website", names)
        self.assertIn("list_websites", names)

    def test_component_and_sitemap_requests_offer_web_tools(self):
        self.assertIn("generate_component_library",
                      self.names("create a component library"))
        self.assertIn("create_sitemap", self.names("make a sitemap"))

    def test_design_system_and_pattern_requests(self):
        self.assertIn("generate_design_system",
                      self.names("build a design system"))
        self.assertIn("generate_ui_pattern",
                      self.names("make an accordion ui pattern"))

    def test_plain_chat_does_not_offer_web_tools(self):
        names = self.names("hello, how are you today")
        self.assertNotIn("generate_website", names)
        self.assertNotIn("delete_website", names)


if __name__ == "__main__":
    unittest.main()
