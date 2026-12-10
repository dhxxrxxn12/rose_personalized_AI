import os
import shutil
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import telegram_bridge
import telegram_tools


class FakeTelegramDownload:
    headers = {}

    def __init__(self, content=b"image-bytes"):
        self.content = content

    def raise_for_status(self):
        pass

    def iter_content(self, chunk_size):
        yield self.content

    def close(self):
        pass


class ChunkedTelegramDownload(FakeTelegramDownload):
    def __init__(self, chunks):
        self.chunks = chunks

    def iter_content(self, chunk_size):
        yield from self.chunks


def voice_update(owner_id=12345, duration=12, file_size=100):
    return {"message": {
        "chat": {"id": owner_id, "type": "private"},
        "from": {"id": owner_id},
        "voice": {
            "file_id": "voice-id",
            "file_size": file_size,
            "duration": duration,
            "mime_type": "audio/ogg",
        },
        "date": 1000,
    }}


class TelegramOwnerPushTests(unittest.TestCase):
    def test_pushes_only_to_configured_owner_id(self):
        response = type("Response", (), {
            "status_code": 200,
            "json": lambda self: {"ok": True},
        })()
        with patch.dict(os.environ, {
            "TELEGRAM_BOT_TOKEN": "test-token",
            "TELEGRAM_OWNER_ID": "12345",
            "TELEGRAM_CHAT_ID": "67890",
        }, clear=True), \
                patch.object(telegram_tools, "_started", None), \
                patch.object(telegram_bridge.requests, "post", return_value=response) as post:
            self.assertTrue(telegram_bridge.send_to_owner("Reminder"))

        self.assertEqual(post.call_count, 1)
        self.assertEqual(post.call_args.kwargs["json"]["chat_id"], 12345)

    def test_push_is_disabled_without_an_owner(self):
        with patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": "test-token"}, clear=True), \
                patch.object(telegram_tools, "_started", None), \
                patch.object(telegram_bridge.requests, "post") as post:
            self.assertFalse(telegram_bridge.send_to_owner("Reminder"))
        post.assert_not_called()

    def test_non_owner_messages_and_commands_are_ignored(self):
        bridge = telegram_tools.Bridge("token", owner_id=12345, log=lambda _: None)
        update = {"message": {
            "chat": {"id": 67890, "type": "private"},
            "from": {"id": 67890},
            "photo": [{"file_id": "private-photo", "file_size": 10}],
            "date": 1,
        }}
        with patch.object(bridge, "send") as send, \
                patch.object(bridge, "ask_vision") as vision:
            bridge.handle(update)
        send.assert_not_called()
        vision.assert_not_called()

    def test_owner_photo_downloads_and_calls_tool_free_gemini(self):
        import app

        class FakeModels:
            def __init__(self):
                self.kwargs = None

            def generate_content(self, **kwargs):
                self.kwargs = kwargs
                return SimpleNamespace(text="A red bicycle.")

        models = FakeModels()
        bridge = telegram_tools.Bridge(
            "token", owner_id=12345, clock=lambda: 1000, log=lambda _: None)
        update = {"message": {
            "chat": {"id": 12345, "type": "private"},
            "from": {"id": 12345},
            "photo": [{"file_id": "photo-id", "file_size": 10}],
            "caption": "What is this?",
            "date": 1000,
        }}
        with tempfile.TemporaryDirectory() as temp_dir, \
                patch.object(telegram_tools.tempfile, "tempdir", temp_dir), \
                patch.object(bridge, "_api", side_effect=[
                    (200, {"ok": True, "result": {"file_path": "photos/photo.jpg", "file_size": 10}}),
                    (200, {"ok": True}),
                ]), \
                patch.object(telegram_tools.requests, "get",
                             return_value=FakeTelegramDownload()), \
                patch.object(bridge, "_resize_image",
                             side_effect=lambda source, dest: shutil.copyfile(source, dest)), \
                patch.object(app, "client", SimpleNamespace(models=models)), \
                patch.object(app.guard, "usable", return_value=True), \
                patch.object(app.guard, "wait_seconds", return_value=0), \
                patch.object(app.guard, "record"), \
                patch.object(bridge, "send") as send:
            bridge.handle(update)
            self.assertEqual(os.listdir(temp_dir), [])

        send.assert_called_once_with(12345, "A red bicycle.")
        self.assertEqual(models.kwargs["contents"][0], "What is this?")
        image_part = models.kwargs["contents"][1]
        self.assertEqual(image_part.inline_data.mime_type, "image/jpeg")
        self.assertEqual(image_part.inline_data.data, b"image-bytes")
        self.assertFalse(models.kwargs["config"].tools)

    def test_oversized_photo_is_rejected_before_download(self):
        bridge = telegram_tools.Bridge("token", owner_id=12345, log=lambda _: None)
        update = {"message": {
            "chat": {"id": 12345, "type": "private"},
            "from": {"id": 12345},
            "photo": [{"file_id": "large-photo", "file_size": 10 * 1024 * 1024 + 1}],
            "date": bridge.clock(),
        }}
        with patch.object(bridge, "_api") as api, patch.object(bridge, "send") as send:
            bridge.handle(update)
        api.assert_not_called()
        send.assert_called_once_with(12345, "That image is too large. The limit is 10 MB.")

    def test_download_size_limit_is_enforced_without_telegram_file_size(self):
        bridge = telegram_tools.Bridge("token", owner_id=12345, log=lambda _: None)
        update = {"message": {
            "chat": {"id": 12345, "type": "private"},
            "from": {"id": 12345},
            "photo": [{"file_id": "photo-id", "file_size": 1}],
            "date": bridge.clock(),
        }}
        with tempfile.TemporaryDirectory() as temp_dir, \
                patch.object(telegram_tools.tempfile, "tempdir", temp_dir), \
                patch.object(bridge, "_api", return_value=(
                    200, {"ok": True, "result": {"file_path": "photos/photo.jpg"}})), \
                patch.object(telegram_tools.requests, "get", return_value=ChunkedTelegramDownload(
                    [b"x" * (10 * 1024 * 1024), b"x"])), \
                patch.object(bridge, "ask_vision") as vision, \
                patch.object(bridge, "send") as send:
            bridge.handle(update)
            self.assertEqual(os.listdir(temp_dir), [])

        vision.assert_not_called()
        send.assert_called_once_with(12345, "That image is too large. The limit is 10 MB.")

    def test_image_document_uses_default_caption(self):
        bridge = telegram_tools.Bridge("token", owner_id=12345, log=lambda _: None)
        update = {"message": {
            "chat": {"id": 12345, "type": "private"},
            "from": {"id": 12345},
            "document": {
                "file_id": "webp-id", "file_name": "photo.webp",
                "mime_type": "image/webp", "file_size": 10,
            },
            "date": bridge.clock(),
        }}
        with tempfile.TemporaryDirectory() as temp_dir, \
                patch.object(telegram_tools.tempfile, "tempdir", temp_dir), \
                patch.object(bridge, "_api", return_value=(
                    200, {"ok": True, "result": {"file_path": "documents/photo.webp"}})), \
                patch.object(telegram_tools.requests, "get",
                             return_value=FakeTelegramDownload()), \
                patch.object(bridge, "_resize_image",
                             side_effect=lambda source, dest: shutil.copyfile(source, dest)), \
                patch.object(bridge, "ask_vision", return_value="Description") as vision, \
                patch.object(bridge, "send"):
            bridge.handle(update)

        vision.assert_called_once()
        self.assertEqual(vision.call_args.args[1], "Describe this and help me with it")

    def test_temporary_files_are_removed_when_gemini_fails(self):
        bridge = telegram_tools.Bridge("token", owner_id=12345, log=lambda _: None)
        update = {"message": {
            "chat": {"id": 12345, "type": "private"},
            "from": {"id": 12345},
            "photo": [{"file_id": "photo-id", "file_size": 10}],
            "date": bridge.clock(),
        }}
        with tempfile.TemporaryDirectory() as temp_dir, \
                patch.object(telegram_tools.tempfile, "tempdir", temp_dir), \
                patch.object(bridge, "_api", return_value=(
                    200, {"ok": True, "result": {"file_path": "photos/photo.jpg", "file_size": 10}})), \
                patch.object(telegram_tools.requests, "get",
                             return_value=FakeTelegramDownload()), \
                patch.object(bridge, "_resize_image",
                             side_effect=lambda source, dest: shutil.copyfile(source, dest)), \
                patch.object(bridge, "ask_vision", side_effect=RuntimeError("Gemini failed")), \
                patch.object(bridge, "send") as send:
            bridge.handle(update)
            self.assertEqual(os.listdir(temp_dir), [])

        send.assert_called_once_with(
            12345, "I couldn't process that image. Please try again.")

    def test_photo_hourly_rate_limit(self):
        bridge = telegram_tools.Bridge(
            "token", owner_id=12345, clock=lambda: 1000, log=lambda _: None,
            photos_per_hour=1)
        update = {"message": {
            "chat": {"id": 12345, "type": "private"},
            "from": {"id": 12345},
            "photo": [{"file_id": "photo-id", "file_size": 10}],
            "date": 1000,
        }}
        with tempfile.TemporaryDirectory() as temp_dir, \
                patch.object(telegram_tools.tempfile, "tempdir", temp_dir), \
                patch.object(bridge, "_api", return_value=(
                    200, {"ok": True, "result": {"file_path": "photos/photo.jpg", "file_size": 10}})), \
                patch.object(telegram_tools.requests, "get",
                             return_value=FakeTelegramDownload()), \
                patch.object(bridge, "_resize_image",
                             side_effect=lambda source, dest: shutil.copyfile(source, dest)), \
                patch.object(bridge, "ask_vision", return_value="Description"), \
                patch.object(bridge, "send") as send:
            bridge.handle(update)
            bridge.handle(update)

        self.assertEqual(send.call_count, 2)
        send.assert_called_with(12345, "Photo limit reached. Try again later.")

    def test_owner_voice_note_is_transcribed_and_sent_through_text_pipeline(self):
        bridge = telegram_tools.Bridge(
            "token", owner_id=12345, clock=lambda: 1000, log=lambda _: None)
        with tempfile.TemporaryDirectory() as temp_dir, \
                patch.object(telegram_tools.tempfile, "tempdir", temp_dir), \
                patch.object(bridge, "_api", side_effect=[
                    (200, {"ok": True, "result": {"file_path": "voice/file.oga"}}),
                    (200, {"ok": True}),
                    (200, {"ok": True}),
                ]), \
                patch.object(telegram_tools.requests, "get",
                             return_value=FakeTelegramDownload(b"ogg-audio")) as download, \
                patch.object(bridge, "transcribe_audio", return_value="What is the weather?") as transcribe, \
                patch.object(bridge, "ask_rose", return_value="It is sunny.") as ask, \
                patch.object(bridge, "send") as send:
            bridge.handle(voice_update())
            self.assertEqual(os.listdir(temp_dir), [])

        self.assertIn("/file/bot", download.call_args.args[0])
        transcribe.assert_called_once_with(transcribe.call_args.args[0], "audio/ogg")
        ask.assert_called_once_with("What is the weather?")
        send.assert_called_once_with(12345, "Heard: What is the weather?\nIt is sunny.")

    def test_audio_file_document_is_supported(self):
        bridge = telegram_tools.Bridge(
            "token", owner_id=12345, clock=lambda: 1000, log=lambda _: None)
        update = {"message": {
            "chat": {"id": 12345, "type": "private"},
            "from": {"id": 12345},
            "document": {
                "file_id": "audio-id",
                "file_name": "recording.mp3",
                "mime_type": "audio/mpeg",
                "file_size": 100,
                "duration": 12,
            },
            "date": 1000,
        }}
        with patch.object(bridge, "_api", return_value=(
                200, {"ok": True, "result": {"file_path": "audio/recording.mp3"}})), \
                patch.object(telegram_tools.requests, "get",
                             return_value=FakeTelegramDownload(b"mp3-audio")), \
                patch.object(bridge, "transcribe_audio", return_value="Describe the recording.") as transcribe, \
                patch.object(bridge, "ask_rose", return_value="Transcript received."), \
                patch.object(bridge, "send"):
            bridge.handle(update)
        self.assertEqual(transcribe.call_args.args[1], "audio/mpeg")

    def test_non_owner_voice_note_is_ignored(self):
        bridge = telegram_tools.Bridge("token", owner_id=12345, log=lambda _: None)
        update = voice_update(owner_id=67890)
        with patch.object(bridge, "send") as send, \
                patch.object(bridge, "transcribe_audio") as transcribe, \
                patch.object(telegram_tools.requests, "get") as download:
            bridge.handle(update)
        send.assert_not_called()
        transcribe.assert_not_called()
        download.assert_not_called()

    def test_over_length_voice_note_is_rejected_before_download(self):
        bridge = telegram_tools.Bridge("token", owner_id=12345, clock=lambda: 1000)
        with patch.object(bridge, "_api") as api, patch.object(bridge, "send") as send:
            bridge.handle(voice_update(duration=61))
        api.assert_not_called()
        send.assert_called_once_with(12345, "That audio is too long. The limit is 60 seconds.")

    def test_temporary_audio_file_is_removed_when_transcription_fails(self):
        bridge = telegram_tools.Bridge(
            "token", owner_id=12345, clock=lambda: 1000, log=lambda _: None)
        with tempfile.TemporaryDirectory() as temp_dir, \
                patch.object(telegram_tools.tempfile, "tempdir", temp_dir), \
                patch.object(bridge, "_api", side_effect=[
                    (200, {"ok": True, "result": {"file_path": "voice/file.oga"}}),
                    (200, {"ok": True}),
                ]), \
                patch.object(telegram_tools.requests, "get",
                             return_value=FakeTelegramDownload(b"ogg-audio")), \
                patch.object(bridge, "transcribe_audio", side_effect=RuntimeError("Gemini failed")), \
                patch.object(bridge, "send") as send:
            bridge.handle(voice_update())
            self.assertEqual(os.listdir(temp_dir), [])

        send.assert_called_once_with(
            12345, "I couldn't process that audio. Please try again.")

    def test_voice_hourly_rate_limit(self):
        bridge = telegram_tools.Bridge(
            "token", owner_id=12345, clock=lambda: 1000, log=lambda _: None,
            voices_per_hour=1)
        with patch.object(bridge, "_api", return_value=(
                200, {"ok": True, "result": {"file_path": "voice/file.oga"}})), \
                patch.object(telegram_tools.requests, "get",
                             return_value=FakeTelegramDownload(b"ogg-audio")), \
                patch.object(bridge, "transcribe_audio", return_value="Hello") as transcribe, \
                patch.object(bridge, "ask_rose", return_value="Hi"), \
                patch.object(bridge, "send") as send:
            bridge.handle(voice_update())
            bridge.handle(voice_update())
        transcribe.assert_called_once()
        send.assert_called_with(12345, "Voice limit reached. Try again later.")

    def test_transcribed_text_keeps_telegram_tool_filter(self):
        import app
        import quota_guard

        transcript = "Read my email and send it to Alex."
        bridge = telegram_tools.Bridge(
            "token", owner_id=12345, clock=lambda: 1000, log=lambda _: None)
        with patch.object(bridge, "transcribe_audio", return_value=transcript), \
                patch.object(bridge, "ask_rose") as ask, \
                patch.object(bridge, "_api", return_value=(
                    200, {"ok": True, "result": {"file_path": "voice/file.oga"}})), \
                patch.object(telegram_tools.requests, "get",
                             return_value=FakeTelegramDownload(b"ogg-audio")), \
                patch.object(bridge, "send") as send:
            bridge.handle(voice_update())

        selected = quota_guard.select_tools(
            app._tools_for_source("telegram"), transcript)
        selected_names = {tool.__name__ for tool in selected}
        self.assertTrue(selected_names.isdisjoint(app._TELEGRAM_BLOCKED_TOOLS))
        ask.assert_not_called()
        self.assertTrue(send.call_args.args[1].startswith(f"Heard: {transcript}\n"))

    def test_gemini_audio_transcription_is_tool_free_and_does_not_change_history(self):
        import app

        class FakeModels:
            def generate_content(self, **kwargs):
                self.kwargs = kwargs
                return SimpleNamespace(text="Turn on the lights.")

        models = FakeModels()
        history_before = list(app.history)
        with tempfile.NamedTemporaryFile() as audio_file, \
                patch.object(app, "client", SimpleNamespace(models=models)), \
                patch.object(app.guard, "usable", return_value=True), \
                patch.object(app.guard, "wait_seconds", return_value=0), \
                patch.object(app.guard, "record"):
            audio_file.write(b"ogg-audio")
            audio_file.flush()
            transcript = app.transcribe_telegram_audio(audio_file.name, "audio/ogg")

        self.assertEqual(transcript, "Turn on the lights.")
        self.assertEqual(app.history, history_before)
        self.assertEqual(models.kwargs["contents"][1].inline_data.mime_type, "audio/ogg")
        self.assertEqual(models.kwargs["contents"][1].inline_data.data, b"ogg-audio")
        self.assertFalse(models.kwargs["config"].tools)


class TelegramCommandTests(unittest.TestCase):
    def test_slash_commands_route_to_research_or_normal_telegram_chat(self):
        bridge = telegram_tools.Bridge("token", owner_id=12345)
        with patch.object(bridge, "ask_research", return_value="research result") as research, \
                patch.object(bridge, "ask_rose", side_effect=lambda text: text) as ask:
            self.assertEqual(bridge._slash_command("/research VR headsets"), "research result")
            note = bridge._slash_command("/note save this summary")
            reminder = bridge._slash_command("/remind me in 20 minutes to stretch")

        research.assert_called_once_with("VR headsets")
        self.assertEqual(note, "Create a note titled Telegram note with this text: save this summary")
        self.assertEqual(reminder, "Remind me in 20 minutes to stretch")
        self.assertEqual(ask.call_count, 2)

    def test_note_and_reminder_commands_keep_the_telegram_tool_filter(self):
        import app
        import quota_guard

        bridge = telegram_tools.Bridge("token", owner_id=12345)
        blocked = app._TELEGRAM_BLOCKED_TOOLS
        for command in ("/note save a short note", "/remind me in 20 minutes to stretch"):
            with self.subTest(command=command), patch.object(
                    bridge, "ask_rose", side_effect=lambda text: text):
                mapped_text = bridge._slash_command(command)
                selected = quota_guard.select_tools(
                    app._tools_for_source("telegram"), mapped_text)
                names = {tool.__name__ for tool in selected}
                self.assertTrue(names.isdisjoint(blocked))

    def test_status_command_is_handled_without_model_routing(self):
        bridge = telegram_tools.Bridge("token", owner_id=12345)
        update = {"message": {
            "chat": {"id": 12345, "type": "private"},
            "from": {"id": 12345},
            "text": "/status",
            "date": bridge.clock(),
        }}
        with patch.object(bridge, "status_text", return_value="Rose is online."), \
                patch.object(bridge, "send") as send, \
                patch.object(bridge, "ask_rose") as ask, \
                patch.object(bridge, "_api"):
            bridge.handle(update)
        send.assert_called_once_with(12345, "Rose is online.")
        ask.assert_not_called()


class TelegramStudyModeTests(unittest.TestCase):
    def test_owner_upload_is_downloaded_tagged_and_removed_from_temp_storage(self):
        import app
        from study_mode import StudyLibrary

        with tempfile.TemporaryDirectory() as temp_dir:
            library = StudyLibrary(os.path.join(temp_dir, "study_data.json"))
            library.create_course("Networks")
            bridge = telegram_tools.Bridge(
                "token", owner_id=12345, clock=lambda: 1000, log=lambda _: None)
            update = {"message": {
                "chat": {"id": 12345, "type": "private"},
                "from": {"id": 12345},
                "document": {
                    "file_id": "syllabus-id",
                    "file_name": "syllabus.txt",
                    "mime_type": "text/plain",
                    "file_size": 14,
                },
                "date": 1000,
            }}
            with patch.object(telegram_tools.tempfile, "tempdir", temp_dir), \
                    patch.object(app, "study_library", library), \
                    patch.object(bridge, "_api", return_value=(
                        200, {"ok": True, "result": {"file_path": "docs/syllabus.txt"}})), \
                    patch.object(telegram_tools.requests, "get",
                                 return_value=FakeTelegramDownload(b"Unit I: routing")), \
                    patch.object(bridge, "send") as send:
                bridge.handle(update)
                self.assertFalse(any(
                    name.startswith("rose-study-upload-") for name in os.listdir(temp_dir)
                ))
                bridge.handle({
                    "message": {
                        "chat": {"id": 12345, "type": "private"},
                        "from": {"id": 12345},
                        "text": "/tag syllabus",
                        "date": 1000,
                    }
                })

            self.assertEqual(library.active_course()["materials"][0]["kind"], "syllabus")
            self.assertIn("/tag syllabus", send.call_args_list[0].args[1])
            self.assertIn("Tagged syllabus.txt as syllabus.", send.call_args_list[1].args[1])

    def test_non_owner_course_commands_and_documents_are_ignored(self):
        import app
        from study_mode import StudyLibrary

        with tempfile.TemporaryDirectory() as temp_dir:
            library = StudyLibrary(os.path.join(temp_dir, "study_data.json"))
            bridge = telegram_tools.Bridge("token", owner_id=12345, log=lambda _: None)
            command = {"message": {
                "chat": {"id": 67890, "type": "private"},
                "from": {"id": 67890},
                "text": "/course new Private",
                "date": bridge.clock(),
            }}
            document = {"message": {
                "chat": {"id": 67890, "type": "private"},
                "from": {"id": 67890},
                "document": {
                    "file_id": "secret", "file_name": "private.txt", "file_size": 10,
                },
                "date": bridge.clock(),
            }}
            with patch.object(app, "study_library", library), \
                    patch.object(bridge, "send") as send, \
                    patch.object(bridge, "_api") as api, \
                    patch.object(telegram_tools.requests, "get") as download:
                bridge.handle(command)
                bridge.handle(document)

            self.assertEqual(library.list_courses(), [])
            send.assert_not_called()
            api.assert_not_called()
            download.assert_not_called()

    def test_oversized_study_document_is_rejected_before_download(self):
        import app
        from study_mode import StudyLibrary

        with tempfile.TemporaryDirectory() as temp_dir:
            library = StudyLibrary(os.path.join(temp_dir, "study_data.json"))
            library.create_course("Networks")
            bridge = telegram_tools.Bridge("token", owner_id=12345, log=lambda _: None)
            update = {"message": {
                "chat": {"id": 12345, "type": "private"},
                "from": {"id": 12345},
                "document": {
                    "file_id": "large-pdf",
                    "file_name": "notes.pdf",
                    "file_size": 20 * 1024 * 1024 + 1,
                },
                "date": bridge.clock(),
            }}
            with patch.object(app, "study_library", library), \
                    patch.object(bridge, "_api") as api, \
                    patch.object(bridge, "send") as send:
                bridge.handle(update)
        api.assert_not_called()
        send.assert_called_once_with(12345, "That file is too large. The limit is 20 MB.")

    def test_study_upload_temp_file_is_removed_when_extraction_fails(self):
        import app
        from study_mode import StudyError, StudyLibrary

        logs = []
        with tempfile.TemporaryDirectory() as temp_dir:
            library = StudyLibrary(os.path.join(temp_dir, "study_data.json"))
            library.create_course("Networks")
            bridge = telegram_tools.Bridge(
                "token", owner_id=12345, clock=lambda: 1000, log=logs.append)
            update = {"message": {
                "chat": {"id": 12345, "type": "private"},
                "from": {"id": 12345},
                "document": {
                    "file_id": "bad-id", "file_name": "bad.txt", "file_size": 14,
                },
                "date": 1000,
            }}
            with patch.object(telegram_tools.tempfile, "tempdir", temp_dir), \
                    patch.object(app, "study_library", library), \
                    patch.object(bridge, "_api", return_value=(
                        200, {"ok": True, "result": {"file_path": "docs/bad.txt"}})), \
                    patch.object(telegram_tools.requests, "get",
                                 return_value=FakeTelegramDownload(b"private-content")), \
                    patch.object(library, "ingest_upload",
                                 side_effect=StudyError("Rejected upload.")), \
                    patch.object(bridge, "send") as send:
                bridge.handle(update)

            self.assertFalse(any(
                name.startswith("rose-study-upload-") for name in os.listdir(temp_dir)
            ))
        send.assert_called_once_with(12345, "Rejected upload.")
        self.assertFalse(any("private-content" in entry for entry in logs))

    def test_analyze_sends_a_temporary_markdown_document_and_cleans_it(self):
        import app
        from study_mode import StudyLibrary

        with tempfile.TemporaryDirectory() as temp_dir:
            library = StudyLibrary(os.path.join(temp_dir, "study_data.json"))
            library.create_course("Networks")
            bridge = telegram_tools.Bridge(
                "token", owner_id=12345, clock=lambda: 1000, log=lambda _: None)
            report_path = []
            with patch.object(telegram_tools.tempfile, "tempdir", temp_dir), \
                    patch.object(app, "study_library", library), \
                    patch.object(library, "analyze", return_value="# Report") as analyze, \
                    patch.object(bridge, "send_document", side_effect=lambda _chat, path, filename:
                                 report_path.append((path, filename))) as send_document:
                bridge.handle({"message": {
                    "chat": {"id": 12345, "type": "private"},
                    "from": {"id": 12345},
                    "text": "/analyze Networks",
                    "date": 1000,
                }})

            analyze.assert_called_once_with("Networks")
            send_document.assert_called_once()
            self.assertEqual(report_path[0][1], "exam-analysis-Networks.md")
            self.assertFalse(os.path.exists(report_path[0][0]))

    def test_study_commands_do_not_change_telegram_tool_restrictions(self):
        import app

        names = {tool.__name__ for tool in app._tools_for_source("telegram")}
        self.assertTrue(names.isdisjoint(app._TELEGRAM_BLOCKED_TOOLS))
        self.assertNotIn("find_files", names)
        self.assertNotIn("look_at_screen", names)


class TelegramPushNotificationTests(unittest.TestCase):
    def test_research_completion_pushes_owner_notification(self):
        import app

        with patch.object(telegram_bridge, "send_to_owner") as send:
            app._research_finished("VR headsets", "summary", [])
        send.assert_called_once_with("Research finished: VR headsets")

    def test_reminder_and_timer_fires_keep_ui_alert_and_push_owner(self):
        import reminder_tools

        for message in ("Take the medicine", "Your pasta timer is up."):
            with self.subTest(message=message), \
                    patch.object(reminder_tools, "notify_now", return_value=True) as alert, \
                    patch.object(reminder_tools, "_push_owner") as push:
                reminder_tools._fire({"id": "test", "message": message}, late=False)
            alert.assert_called_once()
            push.assert_called_once()

    def test_headless_reminder_notification_skips_osascript(self):
        import reminder_tools

        with patch.dict(os.environ, {"ROSE_HEADLESS": "1"}), \
                patch.object(reminder_tools.subprocess, "run") as run:
            reminder_tools._notify("Timer finished")
        run.assert_not_called()


class TelegramGateTests(unittest.TestCase):
    """ROSE_TELEGRAM=off keeps the Mac free of the bridge and its pushes."""

    def test_off_switch_disables_even_with_a_token(self):
        with patch.dict(os.environ, {
            "ROSE_TELEGRAM": "off",
            "TELEGRAM_BOT_TOKEN": "test-token",
            "TELEGRAM_CHAT_ID": "67890",
        }, clear=True):
            self.assertFalse(telegram_tools.enabled())

    def test_missing_token_defaults_to_off(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertFalse(telegram_tools.enabled())

    def test_missing_token_startup_neither_starts_bridge_nor_pushes(self):
        with patch.dict(os.environ, {}, clear=True), \
                patch.object(telegram_tools, "_started", None), \
                patch.object(telegram_tools.threading, "Thread") as thread, \
                patch.object(telegram_bridge.requests, "post") as post:
            self.assertIsNone(telegram_bridge.start())
            self.assertFalse(telegram_bridge.send_to_owner("Startup check"))

        thread.assert_not_called()
        post.assert_not_called()

    def test_token_without_the_switch_stays_on(self):
        with patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": "test-token"}, clear=True):
            self.assertTrue(telegram_tools.enabled())

    def test_off_switch_stops_the_bridge_from_starting(self):
        with patch.dict(os.environ, {
            "ROSE_TELEGRAM": "off",
            "TELEGRAM_BOT_TOKEN": "test-token",
        }, clear=True), \
                patch.object(telegram_tools, "_started", None), \
                patch.object(telegram_tools, "Bridge") as bridge, \
                patch.object(telegram_tools.threading, "Thread") as thread:
            self.assertIsNone(telegram_tools.start())
        bridge.assert_not_called()
        thread.assert_not_called()

    def test_off_switch_blocks_owner_pushes(self):
        with patch.dict(os.environ, {
            "ROSE_TELEGRAM": "off",
            "TELEGRAM_BOT_TOKEN": "test-token",
            "TELEGRAM_OWNER_ID": "12345",
        }, clear=True), \
                patch.object(telegram_tools, "_started", None), \
                patch.object(telegram_bridge.requests, "post") as post:
            self.assertFalse(telegram_bridge.send_to_owner("Reminder"))
        post.assert_not_called()

    def test_off_switch_blocks_notify_telegram_channel(self):
        import notify

        with patch.dict(os.environ, {
            "ROSE_TELEGRAM": "off",
            "TELEGRAM_BOT_TOKEN": "test-token",
            "TELEGRAM_CHAT_ID": "67890",
        }, clear=True), \
                patch.object(notify.subprocess, "run"), \
                patch.object(notify.requests, "post") as post:
            sent = notify.notify("Rose", "Quiet please")

        self.assertNotIn("telegram", sent)
        post.assert_not_called()


class TelegramImageResizeTests(unittest.TestCase):
    def test_pillow_resizes_to_jpeg_without_sips(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            source = os.path.join(temp_dir, "source.png")
            destination = os.path.join(temp_dir, "resized.jpg")
            telegram_tools.Image.new("RGBA", (2400, 1200), (200, 30, 40, 128)).save(source)

            telegram_tools.Bridge._resize_image(source, destination)

            with telegram_tools.Image.open(destination) as image:
                self.assertEqual(image.format, "JPEG")
                self.assertEqual(image.size, (1600, 800))
                self.assertEqual(image.mode, "RGB")


if __name__ == "__main__":
    unittest.main(verbosity=2)
