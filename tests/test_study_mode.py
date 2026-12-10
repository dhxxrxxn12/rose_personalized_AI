import hashlib
import json
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import fitz

from study_mode import StudyError, StudyLibrary, compute_analysis, format_analysis_report


class StudyLibraryTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.data_path = os.path.join(self.temp_dir.name, "study_data.json")
        self.library = StudyLibrary(self.data_path, vision_page=lambda _image, _page: "OCR text")

    def tearDown(self):
        self.temp_dir.cleanup()

    def _upload(self, filename, content):
        path = os.path.join(self.temp_dir.name, filename)
        with open(path, "wb") as handle:
            handle.write(content)
        return self.library.ingest_upload(path, filename)

    def test_course_crud_and_tagging_wait_for_oldest_upload(self):
        course = self.library.create_course("Operating Systems")
        self.assertEqual(course["name"], "Operating Systems")
        self._upload("syllabus.txt", b"Unit I: Processes and scheduling")
        self._upload("paper.txt", b"Question from the final examination.")

        first = self.library.tag_next("syllabus")
        second = self.library.tag_next("past_paper", "2024", "final")

        self.assertEqual(first["filename"], "syllabus.txt")
        self.assertEqual(first["kind"], "syllabus")
        self.assertEqual(second["filename"], "paper.txt")
        self.assertEqual((second["year"], second["exam_type"]), (2024, "final"))
        self.assertEqual(self.library.list_courses()[0]["pending_tags"], 0)
        self.assertEqual(self.library.delete_course("Operating Systems"), "Operating Systems")

    def test_scanned_pdf_uses_bounded_page_vision_and_stores_only_text(self):
        course = self.library.create_course("Networks")
        source = os.path.join(self.temp_dir.name, "scan.pdf")
        document = fitz.open()
        document.new_page()
        document.save(source)
        document.close()
        seen_pages = []
        self.library.vision_page = lambda image, page: (
            seen_pages.append((image, page)) or "Scanned syllabus content"
        )

        material = self.library.ingest_upload(source, "scan.pdf")
        self.assertEqual(material["vision_pages_used"], 1)
        self.assertEqual(material["vision_pages_skipped"], 0)
        self.assertEqual([page for _image, page in seen_pages], [1])
        self.assertTrue(seen_pages[0][0].startswith(b"\x89PNG"))
        self.assertEqual(material["chunks"][0]["text"], "Scanned syllabus content")
        self.assertEqual(material["chunks"][0]["source_file"], "scan.pdf")
        self.assertEqual(material["chunks"][0]["page"], 1)

        with open(self.data_path, encoding="utf-8") as handle:
            saved = json.load(handle)
        stored_material = saved["courses"][course["id"]]["materials"][0]
        self.assertIn("chunks", stored_material)
        self.assertNotIn("pdf_bytes", stored_material)
        self.assertEqual(os.stat(self.data_path).st_mode & 0o777, 0o600)

    def test_text_pdf_is_extracted_with_pypdf(self):
        self.library.create_course("Networks")
        source = os.path.join(self.temp_dir.name, "text.pdf")
        document = fitz.open()
        page = document.new_page()
        page.insert_text((72, 72), "Routing protocols and network design.")
        document.save(source)
        document.close()

        material = self.library.ingest_upload(source, "text.pdf")
        self.assertIn("Routing protocols", material["chunks"][0]["text"])
        self.assertEqual(material["vision_pages_used"], 0)

    def test_file_size_page_and_course_file_limits_are_enforced(self):
        self.library = StudyLibrary(
            self.data_path, max_file_bytes=3, max_pages=1, max_files=1
        )
        self.library.create_course("Limits")
        path = os.path.join(self.temp_dir.name, "large.txt")
        with open(path, "wb") as handle:
            handle.write(b"more than three bytes")
        with self.assertRaisesRegex(StudyError, "too large"):
            self.library.ingest_upload(path, "large.txt")

        with open(path, "wb") as handle:
            handle.write(b"ok")
        self.library.ingest_upload(path, "first.txt")
        with self.assertRaisesRegex(StudyError, "file limit"):
            self.library.ingest_upload(path, "second.txt")

    def test_pdf_page_limit_is_enforced(self):
        self.library = StudyLibrary(self.data_path, max_pages=1)
        self.library.create_course("Limits")
        path = os.path.join(self.temp_dir.name, "two-pages.pdf")
        document = fitz.open()
        document.new_page()
        document.new_page()
        document.save(path)
        document.close()
        with self.assertRaisesRegex(StudyError, "limit is 1"):
            self.library.ingest_upload(path, "two-pages.pdf")

    def test_past_paper_frequency_marks_and_tiers_are_computed_from_classified_questions(self):
        def fake_generate(prompt):
            if "Extract assessable topics" in prompt:
                return json.dumps({
                    "units": [
                        {"unit": "Unit I", "topics": [
                            {"name": "Routing", "page": 1, "source_file": "syllabus.txt"},
                            {"name": " routing ", "page": 1, "source_file": "syllabus.txt"},
                        ]},
                        {"unit": "Unit II", "topics": [
                            {"name": "Security", "page": 1, "source_file": "syllabus.txt"},
                            {"name": "Cryptography", "page": 1, "source_file": "syllabus.txt"},
                        ]},
                    ]
                })
            if "Paper year: 2022" in prompt:
                questions = [{
                    "text": "Explain security controls",
                    "marks": 16,
                    "part": "Section B",
                    "page": 1,
                    "topic_id": hashlib.sha256(b"2\x00security").hexdigest()[:16],
                    "year": 1999,
                }]
            elif "Paper year: 2023" in prompt:
                questions = [{
                    "text": "Explain routing",
                    "marks": 8,
                    "part": "Part A",
                    "page": 1,
                    "topic_id": hashlib.sha256(b"1\x00routing").hexdigest()[:16],
                    "year": 1900,
                }]
            else:
                questions = [{
                    "text": "Compare routing protocols",
                    "marks": 8,
                    "part": "Part B",
                    "page": 1,
                    "topic_id": hashlib.sha256(b"1\x00routing").hexdigest()[:16],
                    "year": 1900,
                }]
            return json.dumps({"questions": questions, "frequency": 999})

        self.library = StudyLibrary(self.data_path, generate_text=fake_generate)
        self.library.create_course("Computer Networks")
        self._upload("syllabus.txt", b"Unit I Routing. Unit II Security and Cryptography.")
        self.library.tag_next("syllabus")
        for year in (2022, 2023, 2024):
            self._upload(f"paper-{year}.txt", f"Question from {year}".encode())
            self.library.tag_next("past_paper", year, "final")

        report = self.library.analyze("Computer Networks")
        with open(self.data_path, encoding="utf-8") as handle:
            saved = json.load(handle)
        course = saved["courses"]["computer networks"]
        topics = course["syllabus_topics"]
        analysis = compute_analysis(
            topics,
            [
                {
                    "id": item["id"],
                    "filename": item["filename"],
                    "year": item["year"],
                    "questions": item["questions"],
                }
                for item in course["materials"]
                if item["kind"] == "past_paper"
            ],
        )
        routing = next(item for item in analysis["topics"] if item["topic"].lower() == "routing")
        security = next(item for item in analysis["topics"] if item["topic"].lower() == "security")
        cryptography = next(
            item for item in analysis["topics"] if item["topic"].lower() == "cryptography"
        )

        self.assertEqual(len(topics), 3)
        self.assertEqual(routing["frequency"], 2)
        self.assertEqual(routing["papers_appeared"], 2)
        self.assertEqual(routing["years"], [2023, 2024])
        self.assertEqual(routing["total_marks"], 16)
        self.assertEqual(routing["tier"], 1)
        self.assertEqual(security["years"], [2022])
        self.assertEqual(security["tier"], 3)
        self.assertEqual(cryptography["frequency"], 0)
        self.assertEqual(cryptography["tier"], 3)
        self.assertEqual(analysis["paper_count"], 3)
        self.assertEqual(
            {item["unit"]: item["marks"] for item in analysis["unit_marks"]},
            {"Unit I": 16, "Unit II": 16},
        )
        self.assertIn("2023, 2024", report)
        self.assertNotIn("999", report)
        self.assertNotIn("1900", report)

    def test_analysis_warns_when_too_few_papers_are_available(self):
        analysis = compute_analysis(
            [{"id": "topic", "unit": "Unit 1", "name": "Topic", "source_refs": [
                {"file": "syllabus.pdf", "page": 2},
            ]}],
            [{
                "id": "paper", "filename": "paper.pdf", "year": 2024,
                "questions": [],
            }],
        )
        report = format_analysis_report("Course", analysis)
        self.assertIn("Warning:", report)
        self.assertIn("syllabus.pdf p.2", report)

    def test_study_gemini_generation_is_important_tool_free_and_quota_accounted(self):
        import app

        class FakeModels:
            def __init__(self):
                self.calls = []

            def generate_content(self, **kwargs):
                self.calls.append(kwargs)
                return SimpleNamespace(
                    text="OCR result" if isinstance(kwargs["contents"], list) else '{"units":[]}'
                )

        models = FakeModels()
        with patch.object(app, "client", SimpleNamespace(models=models)), \
                patch.object(app.guard, "usable", return_value=True) as usable, \
                patch.object(app.guard, "wait_seconds", return_value=0), \
                patch.object(app.guard, "record") as record:
            response = app._study_generate_text("extract topics")
            transcription = app._study_vision_page(b"\x89PNG-image", 1)

        self.assertEqual(response, '{"units":[]}')
        self.assertEqual(transcription, "OCR result")
        self.assertTrue(all(call.kwargs["important"] for call in usable.call_args_list))
        self.assertEqual(record.call_count, 2)
        self.assertEqual(models.calls[0]["contents"], "extract topics")
        self.assertTrue(all(not call["config"].tools for call in models.calls))


if __name__ == "__main__":
    unittest.main(verbosity=2)
