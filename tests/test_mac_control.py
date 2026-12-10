import os
import shutil
import tempfile
import time
import unittest
from unittest.mock import patch

import mac_tools


class FolderOrganizeTests(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="rose-mac-")
        self.addCleanup(lambda: shutil.rmtree(self.root, ignore_errors=True))
        self.desktop = os.path.join(self.root, "Desktop")
        self.downloads = os.path.join(self.root, "Downloads")
        os.makedirs(self.desktop)
        os.makedirs(self.downloads)
        self.patch = patch.dict(mac_tools.FOLDERS,
                                {"desktop": self.desktop, "downloads": self.downloads})
        self.patch.start()
        self.addCleanup(self.patch.stop)

    def make(self, folder, name, age=3600):
        path = os.path.join(folder, name)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("x")
        old = time.time() - age
        os.utime(path, (old, old))
        return path

    def test_categories(self):
        self.assertEqual(mac_tools._category_for("Screenshot 2026-01-01.png"), "Screenshots")
        self.assertEqual(mac_tools._category_for("photo.JPG"), "Images")
        self.assertEqual(mac_tools._category_for("movie.mp4"), "Videos")
        self.assertEqual(mac_tools._category_for("report.pdf"), "Documents")
        self.assertEqual(mac_tools._category_for("setup.dmg"), "Installers")
        self.assertEqual(mac_tools._category_for("notes.xyz"), "Other")

    def test_preview_does_not_move(self):
        self.make(self.desktop, "photo.jpg")
        self.make(self.desktop, "report.pdf")

        result = mac_tools.organize_folder("desktop", confirm=False)

        self.assertFalse(result["done"])
        self.assertEqual(result["total"], 2)
        self.assertTrue(os.path.exists(os.path.join(self.desktop, "photo.jpg")))
        self.assertFalse(os.path.isdir(os.path.join(self.desktop, "Images")))

    def test_confirm_moves_into_folders(self):
        self.make(self.desktop, "photo.jpg")
        self.make(self.desktop, "movie.mp4")

        result = mac_tools.organize_folder("desktop", confirm=True)

        self.assertTrue(result["done"])
        self.assertEqual(result["moved"], 2)
        self.assertTrue(os.path.exists(os.path.join(self.desktop, "Images", "photo.jpg")))
        self.assertTrue(os.path.exists(os.path.join(self.desktop, "Videos", "movie.mp4")))

    def test_never_overwrites(self):
        os.makedirs(os.path.join(self.desktop, "Images"))
        self.make(self.desktop, "photo.jpg")
        with open(os.path.join(self.desktop, "Images", "photo.jpg"), "w") as handle:
            handle.write("existing")

        mac_tools.organize_folder("desktop", confirm=True)

        with open(os.path.join(self.desktop, "Images", "photo.jpg"), encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "existing")
        self.assertTrue(os.path.exists(os.path.join(self.desktop, "Images", "photo 2.jpg")))

    def test_skips_hidden_folders_and_fresh_files(self):
        self.make(self.desktop, ".hidden.jpg")
        os.makedirs(os.path.join(self.desktop, "bundle.jpg"))
        self.make(self.desktop, "active.jpg", age=0)

        result = mac_tools.organize_folder("desktop", confirm=False)

        self.assertEqual(result["total"], 0)
        self.assertTrue(os.path.exists(os.path.join(self.desktop, ".hidden.jpg")))
        self.assertTrue(os.path.isdir(os.path.join(self.desktop, "bundle.jpg")))
        self.assertTrue(os.path.exists(os.path.join(self.desktop, "active.jpg")))

    def test_rejects_unknown_folder(self):
        result = mac_tools.organize_folder("../../etc", confirm=False)
        self.assertIn("error", result)

    def test_desktop_and_downloads_are_separate(self):
        self.make(self.desktop, "a.png")
        self.make(self.downloads, "b.zip")

        self.assertEqual(mac_tools.organize_folder("desktop", confirm=False)["total"], 1)
        self.assertEqual(mac_tools.organize_folder("downloads", confirm=False)["total"], 1)


class TrashPreviewTests(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="rose-trash-")
        self.addCleanup(lambda: shutil.rmtree(self.root, ignore_errors=True))
        self.desktop = os.path.join(self.root, "Desktop")
        os.makedirs(self.desktop)
        self.patch = patch.dict(mac_tools.FOLDERS, {"desktop": self.desktop,
                                                    "downloads": os.path.join(self.root, "Downloads")})
        self.patch.start()
        self.addCleanup(self.patch.stop)

    def make(self, rel, age=10 * 86400):
        path = os.path.join(self.desktop, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("x")
        old = time.time() - age
        os.utime(path, (old, old))
        return path

    def test_finds_screenshots_in_category_folder(self):
        self.make("Screenshot one.png")
        self.make("Screenshots/Screenshot two.png")
        found = mac_tools._files_for_trash(self.desktop, "screenshots")
        self.assertEqual(len(found), 2)

    def test_never_looks_inside_the_owners_own_folders(self):
        self.make("Project screenshots/important.png")
        found = mac_tools._files_for_trash(self.desktop, "screenshots")
        self.assertEqual(found, [])

    def test_category_filter_excludes_other_files(self):
        self.make("Screenshot one.png")
        self.make("report.pdf")
        found = mac_tools._files_for_trash(self.desktop, "screenshots")
        self.assertEqual([f["name"] for f in found], ["Screenshot one.png"])

    def test_age_filter(self):
        self.make("Screenshot old.png", age=40 * 86400)
        self.make("Screenshot new.png", age=1 * 86400)
        found = mac_tools._files_for_trash(self.desktop, "screenshots", 30)
        self.assertEqual([f["name"] for f in found], ["Screenshot old.png"])

    def test_fresh_files_are_skipped(self):
        self.make("Screenshot fresh.png", age=0)
        self.assertEqual(mac_tools._files_for_trash(self.desktop, "screenshots"), [])

    def test_preview_says_nothing_deleted(self):
        self.make("Screenshot one.png")
        text = mac_tools.trash_folder_files("desktop", "screenshots")
        self.assertIn("Nothing deleted yet", text)
        self.assertIn("confirm delete", text)
        self.assertTrue(os.path.exists(os.path.join(self.desktop, "Screenshot one.png")))

    def test_confirm_uses_trash_not_permanent_delete(self):
        self.make("Screenshot one.png")
        with patch.object(mac_tools, "_move_to_trash", return_value=(1, 0)) as moved:
            text = mac_tools.confirm_trash_folder_files("desktop", "screenshots")
        moved.assert_called_once()
        self.assertIn("Moved 1 screenshots", text)
        self.assertIn("Trash", text)

    def test_unknown_words_do_not_escape_folder(self):
        text = mac_tools.trash_folder_files("../../etc", "")
        self.assertIn("desktop or downloads", text)


class DownloadTests(unittest.TestCase):
    def test_safe_filename_strips_paths_and_query(self):
        self.assertEqual(mac_tools._safe_filename("/x/y/report%20one.pdf?token=secret"), "report_20one.pdf")
        self.assertEqual(mac_tools._safe_filename("../../etc/passwd"), "passwd")

    def test_rejects_non_http_links(self):
        self.assertIn("error", mac_tools.download_url("file:///etc/passwd"))
        self.assertIn("error", mac_tools.download_url("javascript:alert(1)"))


if __name__ == "__main__":
    unittest.main()
