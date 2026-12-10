import io
import json
import os
import re
import shutil
import tempfile
import threading
import unittest
import zipfile
from collections import deque
from unittest.mock import patch

from PIL import Image, ImageDraw

import ads_tools
import app
import quota_guard

PLAN = {
    "product": "Ember Mug",
    "brand": "Ember",
    "headline": "Warmth that stays with you",
    "subheadline": "A precision mug for slow mornings.",
    "benefits": ["Holds heat for hours", "Ceramic feel", "One-touch control"],
    "cta": "Shop Ember",
    "website": "https://ember.com/",
    "phone": "+1 555 0100",
    "palette": {"bg": "#0b0f14", "bg2": "#1a2430", "accent": "#e8a957",
                "text": "#ffffff", "muted": "#9fb0c2"},
    "image_focus": {"x": 0.52, "y": 0.48},
    "scenes": [
        {"kind": "hook", "title": "Warmth that stays with you",
         "caption": "Meet the mug that keeps up.", "seconds": 2.8},
        {"kind": "product", "title": "Ember Mug",
         "caption": "Precision heat, all morning.", "seconds": 3.6},
        {"kind": "benefits", "title": "Why Ember",
         "caption": "Little things, done right.", "seconds": 3.6},
        {"kind": "cta", "title": "Start your morning",
         "caption": "Shop Ember", "seconds": 2.8},
    ],
    "voiceover": "Warmth that stays with you. Meet Ember.",
    "music_mood": "warm minimal electronic",
    "social_caption": "Slow mornings, solved.",
    "hashtags": ["#ember", "ember", "#coffee"],
}
PLAN_TEXT = "```json\n" + json.dumps(PLAN) + "\n```"


def photo_bytes(size=(900, 1100), colour="#1b2430"):
    image = Image.new("RGB", size, colour)
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((120, 220, size[0] - 120, size[1] - 220),
                           radius=55, fill="#c8873c")
    draw.ellipse((320, 380, 580, 640), fill="#1b2430")
    buffer = io.BytesIO()
    image.save(buffer, "JPEG", quality=88)
    return buffer.getvalue()


class AdsBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="rose-ads-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.registry = os.path.join(self.tmp, "ads.json")
        self.ads_dir = os.path.join(self.tmp, "ads")
        self.env = patch.dict(os.environ, {
            "ADS_API_KEY": "test-key",
            "ROSE_ADS_USE_MAIN_KEY": "0",
            "ROSE_ADS_MODEL": "gemini-test",
        })
        self.env.start()
        self.addCleanup(self.env.stop)
        for target, value in (
                ("REGISTRY", self.registry),
                ("ADS_DIR", self.ads_dir),
                ("UPLOADS_DIR", os.path.join(self.ads_dir, ".uploads")),
                ("UPLOADS_REGISTRY", os.path.join(self.ads_dir, "uploads.json")),
                ("_generation_times", deque()),
                ("MAX_GENERATIONS_PER_HOUR", 10),
                ("MAX_ADS", 50),
                ("PREVIEW_ORIGIN", ""),
                ("note", lambda message: None),
        ):
            patcher = patch.object(ads_tools, target, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def upload(self, name="product.jpg", data=None):
        return ads_tools.store_upload(name, data if data is not None else photo_bytes())

    def build(self, description="A warm smart mug product ad", name="Ember Mug",
              style="premium", ratio="9:16", generator=None):
        upload = self.upload()
        return ads_tools.build(upload["id"], description, name=name, style=style,
                               ratio=ratio,
                               generator=generator or (lambda prompt: PLAN_TEXT))


class TestHelpers(AdsBase):
    def test_description_is_trimmed_and_required(self):
        self.assertEqual(ads_tools._clean_description("  a   warm   ad \n"), "a warm ad")
        with self.assertRaises(ads_tools.AdsInputError):
            ads_tools._clean_description("   ")
        with self.assertRaises(ads_tools.AdsInputError):
            ads_tools._clean_description(None)

    def test_description_length_is_capped(self):
        with self.assertRaises(ads_tools.AdsInputError):
            ads_tools._clean_description("x" * (ads_tools.MAX_DESCRIPTION_CHARS + 1))

    def test_style_and_ratio(self):
        self.assertEqual(ads_tools._clean_style("BOLD"), "bold")
        self.assertEqual(ads_tools._clean_style("REEL"), "reel")
        self.assertEqual(ads_tools._clean_ratio("1:1"), "1:1")
        with self.assertRaises(ads_tools.AdsInputError):
            ads_tools._clean_style("corporate")
        with self.assertRaises(ads_tools.AdsInputError):
            ads_tools._clean_ratio("4:3")

    def test_parse_json_tolerates_fences_and_prose(self):
        parsed = ads_tools._parse_json_object("Here you go:\n" + PLAN_TEXT)
        self.assertEqual(parsed["product"], "Ember Mug")

    def test_parse_json_rejects_garbage(self):
        with self.assertRaises(ads_tools.AdsInputError):
            ads_tools._parse_json_object("not json")

    def test_normalise_plan_fills_and_sanitises(self):
        plan = ads_tools._normalise_plan({
            "product": "Candle",
            "headline": "  A   softer   evening  ",
            "palette": {"accent": "red", "bg": "#111111"},
            "image_focus": {"x": 4, "y": -2},
            "benefits": ["One", "Two", "Three", "Four", "Five"],
            "website": "https://example.com/",
            "hashtags": ["#one", "two words", "###"],
            "scenes": [{"kind": "cta", "seconds": 99, "title": "<Candle>"}],
        }, "a candle ad", "Candle Co")
        self.assertEqual(plan["product"], "Candle")
        self.assertEqual(plan["headline"], "A softer evening")
        self.assertEqual(plan["brand"], "")
        self.assertEqual(plan["palette"]["accent"], "#f59e0b")
        self.assertEqual(plan["image_focus"], {"x": 0.95, "y": 0.05})
        self.assertEqual(len(plan["benefits"]), 4)
        self.assertEqual(plan["website"], "example.com")
        self.assertEqual(plan["handle"], "")
        self.assertEqual(len(plan["captions"]), 6)
        self.assertTrue(all(len(item["line1"]) <= 22 and len(item["line2"]) <= 22
                            and 1.2 <= item["seconds"] <= 2.2
                            for item in plan["captions"]))
        self.assertEqual(len(plan["cards"]), 3)
        self.assertEqual([scene["kind"] for scene in plan["scenes"]],
                         list(ads_tools.SCENE_KINDS))
        self.assertEqual(plan["scenes"][-1]["seconds"], 5.2)
        self.assertGreaterEqual(len(plan["hashtags"]), 2)

    def test_normalise_plan_clamps_caption_and_benefit_cards(self):
        plan = ads_tools._normalise_plan({
            "product": "Bottle",
            "benefits": ["Keeps drinks cold all day", "Easy to carry", "Steel build"],
            "captions": [
                {"line1": "A VERY LONG CAPTION LINE THAT SHOULD BE SHORTENED",
                 "line2": "COLD ALL DAY", "seconds": 9}
            ],
            "cards": ["Keeps drinks cold", "An invented guarantee"],
            "handle": "@example",
        }, "A bottle ad")
        self.assertLessEqual(len(plan["captions"]), 10)
        self.assertEqual(len(plan["captions"]), 6)
        self.assertLessEqual(len(plan["captions"][0]["line1"]), 22)
        self.assertEqual(plan["captions"][0]["seconds"], 2.2)
        self.assertEqual(plan["cards"],
                         ["Keeps drinks cold", "Easy to carry", "Steel build"])
        self.assertEqual(plan["handle"], "@example")

    def test_status_reports_dedicated_key(self):
        info = ads_tools.status()
        self.assertTrue(info["configured"])
        self.assertEqual(info["key_mode"], "dedicated")
        self.assertEqual(info["model"], "gemini-test")

    def test_status_reports_missing_key(self):
        with patch.dict(os.environ, {"ADS_API_KEY": "", "GEMINI_API_KEY": ""}):
            info = ads_tools.status()
        self.assertFalse(info["configured"])
        self.assertEqual(info["key_mode"], "missing")

    def test_shared_key_mode_is_opt_in(self):
        with patch.dict(os.environ, {"ADS_API_KEY": "", "GEMINI_API_KEY": "main",
                                     "ROSE_ADS_USE_MAIN_KEY": "1"}):
            self.assertEqual(ads_tools.key_mode(), "shared")
        with patch.dict(os.environ, {"ADS_API_KEY": "", "GEMINI_API_KEY": "main",
                                     "ROSE_ADS_USE_MAIN_KEY": "0"}):
            self.assertEqual(ads_tools.key_mode(), "missing")

    def test_tools_are_documented(self):
        self.assertGreaterEqual(len(ads_tools.TOOLS), 4)
        for tool in ads_tools.TOOLS:
            self.assertTrue(callable(tool))
            self.assertTrue((tool.__doc__ or "").strip(), tool.__name__)

    def test_ad_style_and_ratio_from_text(self):
        self.assertEqual(app._ads_style_and_ratio("a bold 16:9 commercial"),
                         ("bold", "16:9"))
        self.assertEqual(app._ads_style_and_ratio("minimal square reel"),
                         ("minimal", "1:1"))
        self.assertEqual(app._ads_style_and_ratio("luxury tiktok ad"),
                         ("luxury", "9:16"))
        self.assertEqual(app._ads_style_and_ratio("make a reel ad"),
                         ("reel", "9:16"))
        self.assertEqual(app._ads_style_and_ratio("make an ad"), ("premium", "9:16"))


class TestUploads(AdsBase):
    def test_store_upload_normalises_and_records(self):
        entry = self.upload()
        self.assertRegex(entry["id"], r"^[a-f0-9]{12}$")
        self.assertEqual(entry["width"], 900)
        self.assertEqual(entry["height"], 1100)
        self.assertEqual(entry["name"], "product.jpg")
        path = ads_tools._upload_path(entry["id"])
        self.assertTrue(os.path.isfile(path))
        image = Image.open(path)
        self.assertEqual(image.format, "JPEG")
        self.assertEqual(image.mode, "RGB")
        self.assertIsNotNone(ads_tools.upload_info(entry["id"]))
        self.assertEqual(ads_tools.latest_upload()["id"], entry["id"])
        shown = ads_tools.public_upload(entry)
        self.assertEqual(shown["preview"], f"/ads/uploads/{entry['id']}")

    def test_latest_upload_uses_file_modification_time(self):
        first = self.upload(name="first.jpg")
        second = self.upload(name="second.jpg")
        os.utime(ads_tools._upload_path(first["id"]), (200, 200))
        os.utime(ads_tools._upload_path(second["id"]), (100, 100))
        self.assertEqual(ads_tools.latest_upload()["id"], first["id"])

    def test_large_photo_is_downscaled(self):
        entry = self.upload(data=photo_bytes(size=(2600, 2600)))
        self.assertLessEqual(max(entry["width"], entry["height"]), 1800)

    def test_store_upload_rejects_non_image(self):
        with self.assertRaises(ads_tools.AdsInputError):
            self.upload(data=b"not an image")

    def test_store_upload_rejects_oversize(self):
        with self.assertRaises(ads_tools.AdsInputError):
            self.upload(data=b"x" * (ads_tools.MAX_UPLOAD_BYTES + 1))

    def test_store_upload_rejects_empty(self):
        with self.assertRaises(ads_tools.AdsInputError):
            self.upload(data=b"")

    def test_read_upload_unknown(self):
        with self.assertRaises(ads_tools.AdsNotFoundError):
            ads_tools.read_upload("0" * 12)
        with self.assertRaises(ads_tools.AdsNotFoundError):
            ads_tools.read_upload("../etc/passwd")

    def test_filename_is_sanitised(self):
        entry = self.upload(name="../../bad\x00 name.jpg")
        self.assertEqual(entry["name"], "bad name.jpg")


class TestBuilds(AdsBase):
    def test_build_writes_files_and_record(self):
        record = self.build()
        folder = os.path.join(self.ads_dir, record["slug"])
        self.assertEqual(sorted(os.listdir(folder)),
                         ["ad.html", "ad.js", "ad.json", "caption.txt", "product.jpg"])
        self.assertEqual(record["kind"], "ad")
        self.assertEqual(record["entry"], "ad.html")
        self.assertEqual(record["ratio"], "9:16")
        self.assertEqual(record["style"], "premium")
        self.assertAlmostEqual(record["duration"], 12.8)
        self.assertEqual(record["preview"], f"/ads/site/{record['slug']}/")
        self.assertTrue(record["files"])
        with open(os.path.join(folder, "ad.json"), encoding="utf-8") as handle:
            on_disk = json.load(handle)
        self.assertEqual(on_disk["slug"], record["slug"])
        self.assertTrue(os.path.isfile(os.path.join(folder, "product.jpg")))

    def test_build_embeds_plan_and_photo_in_player(self):
        record = self.build()
        with open(os.path.join(self.ads_dir, record["slug"], "ad.js"),
                  encoding="utf-8") as handle:
            script = handle.read()
        self.assertIn("Warmth that stays with you", script)
        self.assertIn("data:image/jpeg;base64,", script)
        self.assertIn("const W = 1080", script)
        self.assertIn("const H = 1920", script)
        self.assertNotIn("__PLAN__", script)
        self.assertNotIn("__PRODUCT_SRC__", script)

    def test_template_placeholders_inside_plan_are_not_replaced(self):
        script = ads_tools._ad_js(
            {"slug": "placeholder-test", "headline": "__WIDTH__"},
            "9:16", b"image")
        self.assertIn('"headline": "__WIDTH__"', script)
        self.assertIn("const W = 1080", script)

    def test_reel_build_includes_reel_plan_fields(self):
        record = self.build(style="reel")
        self.assertEqual(record["style"], "reel")
        self.assertEqual(record["plan"]["style"], "reel")
        self.assertEqual(len(record["plan"]["captions"]), 6)
        self.assertGreaterEqual(len(record["plan"]["cards"]), 2)

    def test_ad_html_escapes_copy(self):
        plan = dict(PLAN)
        plan["social_caption"] = "<script>alert(1)</script>"
        plan["benefits"] = ["<b>bold</b>"]
        record = self.build(generator=lambda prompt: json.dumps(plan))
        with open(os.path.join(self.ads_dir, record["slug"], "ad.html"),
                  encoding="utf-8") as handle:
            html = handle.read()
        self.assertNotIn("<script>alert(1)</script>", html)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", html)
        self.assertIn("&lt;b&gt;bold&lt;/b&gt;", html)

    def test_caption_file_has_copy_and_metadata(self):
        record = self.build()
        with open(os.path.join(self.ads_dir, record["slug"], "caption.txt"),
                  encoding="utf-8") as handle:
            caption = handle.read()
        self.assertIn(record["caption"], caption)
        self.assertIn("#ember", caption)
        self.assertIn("Voiceover:", caption)
        self.assertIn("12.8s · 9:16 · premium", caption)

    def test_duplicate_names_get_unique_slugs(self):
        upload = self.upload()
        first = ads_tools.build(upload["id"], "one", name="Same",
                                generator=lambda prompt: PLAN_TEXT)
        second = ads_tools.build(upload["id"], "two", name="Same",
                                 generator=lambda prompt: PLAN_TEXT)
        self.assertEqual(first["slug"], "same")
        self.assertEqual(second["slug"], "same-2")

    def test_simultaneous_builds_get_unique_slugs(self):
        upload = self.upload()
        barrier = threading.Barrier(2)
        records = []
        errors = []

        def generate(prompt):
            barrier.wait(timeout=5)
            return PLAN_TEXT

        def build():
            try:
                records.append(ads_tools.build(
                    upload["id"], "a product ad", name="Same",
                    generator=generate))
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=build) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)

        self.assertFalse(any(thread.is_alive() for thread in threads))
        self.assertEqual(errors, [])
        self.assertEqual(sorted(record["slug"] for record in records),
                         ["same", "same-2"])

    def test_missing_upload_is_reported(self):
        with self.assertRaises(ads_tools.AdsNotFoundError):
            ads_tools.build("0" * 12, "a product ad")

    def test_rate_limit(self):
        upload = self.upload()
        with patch.object(ads_tools, "MAX_GENERATIONS_PER_HOUR", 1):
            ads_tools.build(upload["id"], "one", generator=lambda prompt: PLAN_TEXT)
            with self.assertRaises(ads_tools.AdsRateLimitError):
                ads_tools.build(upload["id"], "two", generator=lambda prompt: PLAN_TEXT)

    def test_storage_limit(self):
        upload = self.upload()
        with patch.object(ads_tools, "MAX_ADS", 1):
            ads_tools.build(upload["id"], "one", generator=lambda prompt: PLAN_TEXT)
            with self.assertRaises(ads_tools.AdsRateLimitError):
                ads_tools.build(upload["id"], "two", generator=lambda prompt: PLAN_TEXT)

    def test_model_failure_is_friendly(self):
        upload = self.upload()

        def fail(prompt):
            raise ads_tools.AdsError("The ad agent could not reach its model.")

        with self.assertRaises(ads_tools.AdsError):
            ads_tools.build(upload["id"], "a product ad", generator=fail)
        self.assertEqual(len(ads_tools._generation_times), 0)


class TestReviseDelete(AdsBase):
    def test_revise_rewrites_plan_and_keeps_photo(self):
        record = self.build()
        revised = dict(PLAN)
        revised["headline"] = "A brand new hook"
        revised["social_caption"] = "Fresh caption."
        changed = ads_tools.revise(record["slug"], "make the hook punchier",
                                   generator=lambda prompt: json.dumps(revised))
        self.assertEqual(changed["slug"], record["slug"])
        self.assertEqual(changed["plan"]["headline"], "A brand new hook")
        self.assertEqual(changed["caption"], "Fresh caption.")
        self.assertTrue(os.path.isfile(
            os.path.join(self.ads_dir, record["slug"], "ad.html")))
        with open(os.path.join(self.ads_dir, record["slug"], "ad.js"),
                  encoding="utf-8") as handle:
            self.assertIn("A brand new hook", handle.read())

    def test_revise_unknown_slug(self):
        with self.assertRaises(ads_tools.AdsNotFoundError):
            ads_tools.revise("missing", "change it")

    def test_delete_removes_folder_record_and_upload(self):
        record = self.build()
        upload_id = record["upload_id"]
        self.assertTrue(ads_tools.delete_record(record["slug"]))
        self.assertFalse(os.path.isdir(os.path.join(self.ads_dir, record["slug"])))
        self.assertIsNone(ads_tools.find_ad(record["slug"]))
        self.assertIsNone(ads_tools.upload_info(upload_id))
        self.assertFalse(os.path.isfile(ads_tools._upload_path(upload_id)))

    def test_delete_unknown_slug(self):
        with self.assertRaises(ads_tools.AdsNotFoundError):
            ads_tools.delete_record("missing")

    def test_match_ad_by_slug_and_title(self):
        record = self.build(name="Ember Mug")
        self.assertEqual(ads_tools._match_ad(record["slug"])["slug"], record["slug"])
        self.assertEqual(ads_tools._match_ad("ember mug")["slug"], record["slug"])
        with self.assertRaises(ads_tools.AdsNotFoundError):
            ads_tools._match_ad("nothing")

    def test_zip_contains_project_files(self):
        record = self.build()
        payload = ads_tools.ad_zip_bytes(record["slug"])
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            self.assertEqual(sorted(archive.namelist()),
                             ["ad.html", "ad.js", "ad.json", "caption.txt",
                              "product.jpg"])

    def test_list_records_are_newest_first(self):
        import time
        upload = self.upload()
        first = ads_tools.build(upload["id"], "one", name="One",
                                generator=lambda prompt: PLAN_TEXT)
        time.sleep(1.05)
        second = ads_tools.build(upload["id"], "two", name="Two",
                                 generator=lambda prompt: PLAN_TEXT)
        listed = ads_tools.list_ad_records()
        self.assertEqual([item["slug"] for item in listed],
                         [second["slug"], first["slug"]])


class TestPreviewPaths(AdsBase):
    def test_preview_path_blocks_traversal(self):
        record = self.build()
        self.assertIsNotNone(ads_tools.ad_file_path(record["slug"], "ad.html"))
        for bad in ("../secret", "../../etc/passwd", "/etc/passwd", ".hidden",
                    "nested/../../x", "ad.html\\x", "..\\ad.html"):
            self.assertIsNone(ads_tools.ad_file_path(record["slug"], bad), bad)

    def test_preview_path_blocks_bad_slugs(self):
        self.build()
        for slug in ("../app", "UPPER", "a" * 61, "", "with space"):
            self.assertIsNone(ads_tools.ad_file_path(slug, "ad.html"), slug)

    def test_unknown_file(self):
        record = self.build()
        self.assertIsNone(ads_tools.ad_file_path(record["slug"], "missing.html"))

    def test_mimetype(self):
        record = self.build()
        path = ads_tools.ad_file_path(record["slug"], "product.jpg")
        self.assertEqual(ads_tools.file_mimetype(path), "image/jpeg")


class TestRoutes(AdsBase):
    def client(self, remote="127.0.0.1"):
        client = app.app.test_client()
        client.environ_base["REMOTE_ADDR"] = remote
        return client

    def upload_via_route(self, data=None, name="product.jpg"):
        return self.client().post("/ads/upload", data={
            "photo": (io.BytesIO(data if data is not None else photo_bytes()), name),
        }, content_type="multipart/form-data")

    def test_status_and_list(self):
        self.build()
        response = self.client().get("/ads/status")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.get_json()["configured"])
        response = self.client().get("/ads/list")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.get_json()["ads"]), 1)

    def test_upload_is_local_only(self):
        response = self.client("203.0.113.7").post("/ads/upload", data={
            "photo": (io.BytesIO(photo_bytes()), "product.jpg"),
        }, content_type="multipart/form-data")
        self.assertEqual(response.status_code, 403)

    def test_upload_route_stores_photo(self):
        response = self.upload_via_route()
        self.assertEqual(response.status_code, 201)
        upload = response.get_json()["upload"]
        self.assertRegex(upload["id"], r"^[a-f0-9]{12}$")
        self.assertIsNotNone(ads_tools.upload_info(upload["id"]))

    def test_upload_route_rejects_non_image(self):
        response = self.upload_via_route(data=b"bad", name="notes.txt")
        self.assertEqual(response.status_code, 400)

    def test_upload_route_serves_image(self):
        upload = self.upload()
        response = self.client().get(f"/ads/uploads/{upload['id']}")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, "image/jpeg")
        self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")

    def test_generate_is_local_only(self):
        response = self.client("203.0.113.7").post(
            "/ads/generate", json={"description": "A product ad"})
        self.assertEqual(response.status_code, 403)

    def test_generate_route_builds_ad(self):
        upload = self.upload()
        with patch.object(ads_tools, "_model_json", return_value=PLAN_TEXT):
            response = self.client().post("/ads/generate", json={
                "upload_id": upload["id"], "description": "A warm mug ad",
                "name": "Ember Mug", "style": "bold", "ratio": "1:1"})
        self.assertEqual(response.status_code, 201)
        ad = response.get_json()["ad"]
        self.assertEqual(ad["style"], "bold")
        self.assertEqual(ad["ratio"], "1:1")
        self.assertTrue(os.path.isfile(os.path.join(self.ads_dir, ad["slug"], "ad.js")))

    def test_generate_route_maps_input_errors(self):
        response = self.client().post("/ads/generate", json={
            "upload_id": "0" * 12, "description": "A product ad"})
        self.assertEqual(response.status_code, 404)

    def test_generate_route_maps_rate_limit(self):
        upload = self.upload()
        with patch.object(ads_tools, "_make_plan",
                          side_effect=ads_tools.AdsRateLimitError("slow down")):
            response = self.client().post("/ads/generate", json={
                "upload_id": upload["id"], "description": "A product ad"})
        self.assertEqual(response.status_code, 429)
        self.assertIn("slow down", response.get_json()["error"])

    def test_ad_detail_route(self):
        record = self.build()
        response = self.client().get(f"/ads/{record['slug']}")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["ad"]["slug"], record["slug"])
        self.assertEqual(self.client().get("/ads/missing").status_code, 404)

    def test_revise_route(self):
        record = self.build()
        revised = dict(PLAN)
        revised["headline"] = "Revised hook"
        with patch.object(ads_tools, "_model_json",
                          return_value=json.dumps(revised)):
            response = self.client().post(
                f"/ads/{record['slug']}/revise", json={"change": "new hook"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["ad"]["plan"]["headline"],
                         "Revised hook")

    def test_delete_route(self):
        record = self.build()
        response = self.client().delete(f"/ads/{record['slug']}")
        self.assertEqual(response.status_code, 200)
        self.assertFalse(os.path.isdir(os.path.join(self.ads_dir, record["slug"])))

    def test_download_route(self):
        record = self.build()
        response = self.client().get(f"/ads/{record['slug']}/download")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, "application/zip")
        self.assertIn(record["slug"] + ".zip",
                      response.headers["Content-Disposition"])

    def test_poster_route(self):
        record = self.build()
        response = self.client().get(f"/ads/{record['slug']}/poster")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, "image/jpeg")
        self.assertEqual(self.client().get("/ads/missing/poster").status_code, 404)

    def test_preview_serves_html_with_sandbox_csp(self):
        record = self.build()
        response = self.client().get(f"/ads/site/{record['slug']}/")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"<!doctype html>", response.data.lower())
        policy = response.headers["Content-Security-Policy"]
        self.assertIn("sandbox", policy)
        self.assertIn("default-src 'none'", policy)
        self.assertIn("media-src 'self' blob: data:", policy)
        self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")

    def test_preview_serves_player_as_javascript(self):
        record = self.build()
        response = self.client().get(f"/ads/site/{record['slug']}/ad.js")
        self.assertEqual(response.status_code, 200)
        self.assertIn("javascript", response.headers["Content-Type"])
        self.assertNotIn("__PLAN__", response.get_data(as_text=True))

    def test_preview_blocks_traversal(self):
        record = self.build()
        response = self.client().get(f"/ads/site/{record['slug']}/../ads.json")
        self.assertEqual(response.status_code, 404)

    def test_isolated_preview_app_serves_ad(self):
        record = self.build()
        client = app.preview_app.test_client()
        response = client.get(f"/ads/{record['slug']}/")
        self.assertEqual(response.status_code, 200)
        policy = response.headers["Content-Security-Policy"]
        self.assertNotIn("sandbox", policy)
        self.assertIn("frame-ancestors", policy)
        self.assertIn("connect-src 'none'", policy)
        self.assertIn("media-src 'self' blob: data:", policy)
        self.assertEqual(response.headers["Referrer-Policy"], "no-referrer")
        self.assertEqual(client.get(f"/ads/{record['slug']}/ad.js").status_code, 200)

    def test_isolated_preview_blocks_traversal(self):
        record = self.build()
        client = app.preview_app.test_client()
        response = client.get(f"/ads/{record['slug']}/../ads.json")
        self.assertEqual(response.status_code, 404)

    def test_public_record_uses_preview_origin(self):
        record = self.build()
        with patch.object(ads_tools, "PREVIEW_ORIGIN", "http://127.0.0.1:8766"):
            shown = ads_tools.public_record(record)
        self.assertEqual(shown["preview"],
                         f"http://127.0.0.1:8766/ads/{record['slug']}/")

    def test_status_reports_preview_origin(self):
        with patch.object(ads_tools, "PREVIEW_ORIGIN", "http://127.0.0.1:8766"):
            info = ads_tools.status()
        self.assertEqual(info["preview_origin"], "http://127.0.0.1:8766")


class TestChatFlow(AdsBase):
    def client(self):
        client = app.app.test_client()
        client.environ_base["REMOTE_ADDR"] = "127.0.0.1"
        return client

    def test_chat_with_photo_fast_paths_to_an_ad(self):
        upload = self.upload()
        with patch.object(ads_tools, "_model_json", return_value=PLAN_TEXT):
            response = self.client().post("/chat", json={
                "message": "make a bold 1:1 ad for this", "attachment_id": upload["id"]})
        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertIn("ad", payload)
        self.assertEqual(payload["ad"]["ratio"], "1:1")
        self.assertEqual(payload["ad"]["style"], "bold")
        self.assertIn("Ad Studio", payload["reply"])

    def test_chat_with_photo_without_intent_asks_for_a_brief(self):
        upload = self.upload()
        response = self.client().post("/chat", json={
            "message": "what do you think of this?", "attachment_id": upload["id"]})
        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertIn("ad_upload", payload)
        self.assertNotIn("ad", payload)
        self.assertIn("Tell me what kind of ad", payload["reply"])

    def test_chat_with_stale_attachment_is_friendly(self):
        response = self.client().post("/chat", json={
            "message": "make an ad", "attachment_id": "0" * 12})
        self.assertEqual(response.status_code, 200)
        self.assertIn("no longer available", response.get_json()["reply"])

    def test_chat_build_failure_is_friendly(self):
        upload = self.upload()
        with patch.object(ads_tools, "_make_plan",
                          side_effect=ads_tools.AdsConfigError("no key")):
            response = self.client().post("/chat", json={
                "message": "make an ad", "attachment_id": upload["id"]})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["reply"], "no key")


class TestToolErrors(AdsBase):
    def test_create_returns_message_instead_of_raising(self):
        self.upload()
        messages = []
        with patch.object(ads_tools, "note", messages.append), \
                patch.object(ads_tools, "_build_ad",
                             side_effect=ads_tools.AdsConfigError("no key")):
            result = ads_tools.create_product_ad("A product ad")
        self.assertEqual(result, "no key")
        self.assertTrue(messages and "no key" in messages[0])

    def test_create_without_photo_asks_for_one(self):
        result = ads_tools.create_product_ad("A product ad")
        self.assertIn("upload a product photo", result.lower())

    def test_revise_and_delete_return_messages(self):
        with patch.object(ads_tools, "_match_ad",
                          side_effect=ads_tools.AdsNotFoundError("missing")):
            self.assertEqual(ads_tools.revise_product_ad("nope", "change"), "missing")
            self.assertEqual(ads_tools.delete_product_ad("nope"), "missing")

    def test_list_ads_empty_message(self):
        self.assertIn("empty", ads_tools.list_product_ads().lower())

    def test_list_ads_formats_records(self):
        self.build()
        text = ads_tools.list_product_ads()
        self.assertIn("Ember Mug", text)
        self.assertIn("12.8s", text)


class TestToolRouting(unittest.TestCase):
    def names(self, text):
        return {tool.__name__ for tool in quota_guard.select_tools(app.TOOLS, text)}

    def test_ad_request_offers_ad_tools(self):
        for text in ("make an ad", "create a product commercial",
                     "build a promo video", "make a tiktok reel"):
            names = self.names(text)
            self.assertIn("create_product_ad", names, text)
            self.assertIn("revise_product_ad", names, text)
            self.assertIn("list_product_ads", names, text)

    def test_plain_chat_does_not_offer_ad_tools(self):
        names = self.names("tell me a story about the sea")
        self.assertNotIn("create_product_ad", names)
        self.assertNotIn("revise_product_ad", names)

    def test_website_request_does_not_imply_ad_tools(self):
        names = self.names("build me a portfolio website")
        self.assertIn("generate_website", names)
        self.assertNotIn("create_product_ad", names)


if __name__ == "__main__":
    unittest.main()
