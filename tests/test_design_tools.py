import io
import json
import logging
import os
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import Mock, patch
from xml.etree import ElementTree

import app
import design_tools
import knowledge_tools
import telegram_tools


def valid_design(title="Desk sensor", component_name="Temperature sensor"):
    return {
        "title": title,
        "summary": "A simple indoor temperature monitor.",
        "how_it_works": "A sensor sends readings to a display.",
        "assumptions": ["Indoor use."],
        "components": [{
            "name": component_name,
            "qty": 2,
            "specs": "Digital temperature sensor",
            "purpose": "Measures room temperature",
            "alternative": "A compatible sensor module",
            "kind": "sensor",
        }],
        "build_steps": ["Connect the sensor to the controller."],
        "test_checklist": ["Compare readings with a reference thermometer."],
        "risks": ["Incorrect wiring can damage components."],
        "safety_notes": ["Disconnect power before wiring."],
        "connections": [],
        "spoken_summary": (
            "This is a practical desk sensor design. "
            "Its key part is the temperature sensor; disconnect power before wiring."
        ),
        "highlights": [
            "Temperature sensor",
            "Safety warning: disconnect power before wiring.",
        ],
    }


def valid_drawing(component_name="Temperature sensor"):
    return {
        "views": {
            "exterior": [
                {"type": "rect", "x": 100, "y": 100, "width": 500, "height": 400,
                 "stroke": "solid", "fill": "hatch"},
                {"type": "line", "x1": 100, "y1": 300, "x2": 600, "y2": 300,
                 "stroke": "dash-dot"},
                {"type": "polyline", "points": [[150, 200], [300, 250], [450, 200]],
                 "stroke": "dashed"},
                {"type": "polygon", "points": [[300, 300], [400, 300], [350, 400]],
                 "stroke": "solid", "fill": "hatch"},
            ],
            "cutaway": [
                {"type": "circle", "cx": 500, "cy": 500, "r": 250,
                 "stroke": "dashed", "fill": "none"},
                {"type": "ellipse", "cx": 500, "cy": 500, "rx": 150, "ry": 80,
                 "stroke": "solid"},
            ],
        },
        "callouts": [
            {"component": component_name, "view": "exterior", "anchor": {"x": 150, "y": 150}},
            {"component": component_name, "view": "cutaway", "anchor": {"x": 500, "y": 500}},
        ],
    }


def telegram_update(user_id, text):
    return {"message": {
        "chat": {"id": user_id, "type": "private"},
        "from": {"id": user_id},
        "date": int(time.time()),
        "text": text,
    }}


class DesignAssistantTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store_patch = patch.object(
            design_tools, "STORE", os.path.join(self.temp.name, "designs.json"))
        self.store_patch.start()
        self.addCleanup(self.store_patch.stop)
        self.price_wait_patch = patch.object(
            design_tools._price_search_limiter, "call", side_effect=lambda operation: operation())
        self.price_wait_mock = self.price_wait_patch.start()
        self.addCleanup(self.price_wait_patch.stop)
        self.addCleanup(self.temp.cleanup)
        app._set_active_design_id(None)
        self.addCleanup(app._set_active_design_id, None)
        self.now = datetime(2026, 12, 9, 8, 0, tzinfo=design_tools.IST)

    def deliver(self, summary, path, filename):
        self.deliveries.append((summary, path, filename, os.path.exists(path)))

    def setUp_deliveries(self):
        self.deliveries = []

    def test_owner_only_command_is_handled_without_model_routing(self):
        bridge = telegram_tools.Bridge("token", owner_id=12345, log=lambda _msg: None)
        with patch.object(bridge, "send") as send, \
                patch.object(bridge, "ask_rose") as ask, \
                patch.object(design_tools, "handle_command") as handle:
            bridge.handle(telegram_update(67890, "/design make a room sensor"))
            handle.assert_not_called()
            send.assert_not_called()
            bridge.handle(telegram_update(12345, "/design list"))

        handle.assert_called_once()
        ask.assert_not_called()

    def test_blocked_sensitive_requests_stay_blocked_and_tool_set_is_unchanged(self):
        import app as app_module

        bridge = telegram_tools.Bridge("token", owner_id=12345, log=lambda _msg: None)
        with patch.object(bridge, "send") as send, \
                patch.object(design_tools, "handle_command") as handle:
            bridge.handle(telegram_update(12345, "/design make an email sender"))
        send.assert_called_once()
        self.assertIn("email", send.call_args.args[1])
        handle.assert_not_called()
        names = {tool.__name__ for tool in app_module._tools_for_source("telegram")}
        self.assertTrue(names.isdisjoint(app_module._TELEGRAM_BLOCKED_TOOLS))
        self.assertIn("morning_briefing", app_module._TELEGRAM_BLOCKED_TOOLS)

    def test_schema_validation_retries_once_and_reports_repeated_invalid_output(self):
        calls = []

        def generate(prompt):
            calls.append(prompt)
            return "not json"

        stream = io.StringIO()
        with redirect_stdout(stream), self.assertRaisesRegex(
                design_tools.DesignError, "invalid design output"):
            design_tools._generate("make a sensor", generator=generate)

        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0], "make a sensor")
        self.assertIn("previous JSON did not satisfy the schema", calls[1])
        self.assertIn("failure_category=invalid_output", stream.getvalue())
        result = design_tools._generate(
            "make a sensor", generator=lambda _prompt: json.dumps(valid_design()))
        self.assertEqual(result["title"], "Desk sensor")

    def test_schema_rejects_extra_keys_and_wrong_component_quantity(self):
        invalid = valid_design()
        invalid["extra"] = True
        with self.assertRaises(design_tools.DesignError):
            design_tools.validate_design(json.dumps(invalid))
        invalid = valid_design()
        invalid["components"][0]["qty"] = True
        with self.assertRaises(design_tools.DesignError):
            design_tools.validate_design(json.dumps(invalid))
        invalid = valid_design()
        invalid["summary"] = "<svg><script>alert(1)</script></svg>"
        with self.assertRaisesRegex(design_tools.DesignError, "must not contain"):
            design_tools.validate_design(json.dumps(invalid))
        self.assertIn("Never output SVG, HTML, markup", design_tools.SYSTEM_INSTRUCTION)

    def test_drawing_validation_rejects_bad_geometry_and_unlisted_callouts(self):
        drawing = valid_drawing()
        design = valid_design()
        design["drawing"] = drawing
        self.assertEqual(
            design_tools.validate_design(json.dumps(design))["drawing"], drawing)

        invalid = json.loads(json.dumps(drawing))
        invalid["callouts"][0]["component"] = "Unlisted part"
        with self.assertRaisesRegex(design_tools.DesignError, "match a component"):
            design_tools.validate_drawing(invalid, design["components"])

        for field_value in (1001, -1, float("nan"), "100"):
            with self.subTest(field_value=field_value):
                invalid = json.loads(json.dumps(drawing))
                invalid["views"]["exterior"][0]["x"] = field_value
                with self.assertRaises(design_tools.DesignError):
                    design_tools.validate_drawing(invalid, design["components"])

        invalid = json.loads(json.dumps(drawing))
        invalid["views"]["exterior"][0]["stroke"] = "url(https://example.test)"
        with self.assertRaises(design_tools.DesignError):
            design_tools.validate_drawing(invalid, design["components"])

        invalid = json.loads(json.dumps(drawing))
        invalid["views"]["exterior"][0]["x"] = 900
        invalid["views"]["exterior"][0]["width"] = 200
        with self.assertRaises(design_tools.DesignError):
            design_tools.validate_drawing(invalid, design["components"])

        invalid = json.loads(json.dumps(drawing))
        invalid["callouts"][0]["anchor"] = {"x": 950, "y": 950}
        with self.assertRaisesRegex(design_tools.DesignError, "anchor"):
            design_tools.validate_drawing(invalid, design["components"])

    def test_drawing_primitive_limits_and_invalid_output_fallback(self):
        design = valid_design()
        drawing = valid_drawing()
        drawing["views"]["exterior"] = (
            drawing["views"]["exterior"][:1]
            * (design_tools.MAX_DRAWING_PRIMITIVES_PER_VIEW + 1))
        with self.assertRaisesRegex(design_tools.DesignError, "number of primitives"):
            design_tools.validate_drawing(drawing, design["components"])

        prompts = []

        def invalid_response(prompt):
            prompts.append(prompt)
            return '{"model_text":"PRIVATE_MODEL_OUTPUT_9281","views":{},"callouts":[]}'

        output = io.StringIO()
        with redirect_stdout(output), self.assertRaisesRegex(
                design_tools.DesignError, "existing block diagram remains available"):
            design_tools.generate_drawing(design, generator=invalid_response)
        self.assertEqual(len(prompts), 2)
        self.assertIn("prior JSON failed validation", prompts[1])
        self.assertNotIn("PRIVATE_MODEL_OUTPUT_9281", output.getvalue())
        self.assertIn("<svg", design_tools.render_diagram_svg(design))

        components = []
        callouts = []
        for index in range(11):
            name = f"Part {index}"
            components.append({
                "name": name, "qty": 1, "specs": "Part", "purpose": "Part",
                "alternative": "Part", "kind": "generic",
            })
            for view in ("exterior", "cutaway"):
                callouts.append({
                    "component": name, "view": view,
                    "anchor": {"x": 150, "y": 150} if view == "exterior"
                    else {"x": 500, "y": 500},
                })
        with self.assertRaisesRegex(design_tools.DesignError, "number of callouts"):
            design_tools.validate_drawing(valid_drawing() | {"callouts": callouts}, components)

    def test_drawing_svg_escapes_text_numbers_parts_and_separates_labels(self):
        components = []
        callouts = []
        for index in range(10):
            name = ("Sensor <module> & cable" if index == 0
                    else f"Component {index} with a deliberately long part label")
            components.append({
                "name": name, "qty": 1, "specs": "Part",
                "purpose": "Part", "alternative": "Part", "kind": "generic",
            })
            callouts.append({
                "component": name, "view": "exterior",
                "anchor": {"x": 150, "y": 150},
            })
        callouts.append({
            "component": components[0]["name"], "view": "cutaway",
            "anchor": {"x": 500, "y": 500},
        })
        drawing = valid_drawing()
        drawing["callouts"] = callouts
        design = {"title": "Drawing <test> & kit", "components": components,
                  "drawing": drawing}

        svg = design_tools.render_drawing_svg(design, view="both", theme="light")
        root = ElementTree.fromstring(svg)
        namespace = {"svg": "http://www.w3.org/2000/svg"}
        text = [node.text for node in root.findall(".//svg:text", namespace)]
        self.assertIn("Illustrative, not to scale", text)
        self.assertIn("1", text)
        self.assertIn("10", text)
        self.assertIn("Sensor <module> &", text)
        self.assertIn("cable", text)
        self.assertIn("&lt;test&gt; &amp; kit", svg)
        self.assertNotIn("<module>", svg)
        self.assertNotIn("<script", svg.lower())

        layout_root = ElementTree.fromstring(
            design_tools.render_drawing_svg(design, view="exterior", theme="light"))
        left_label_rows = [
            float(node.attrib["y"])
            for node in layout_root.findall(".//svg:text", namespace)
            if node.attrib.get("x") == "51" and float(node.attrib["y"]) <= 600
        ]
        first_rows = [value for value in left_label_rows if (value - 126) % 53 == 0]
        self.assertEqual(len(first_rows), 5)
        self.assertTrue(all(right - left >= 39 for left, right in zip(first_rows, first_rows[1:])))

    def test_drawing_generation_is_tool_free_and_quota_guarded(self):
        response = SimpleNamespace(text=json.dumps(valid_drawing()))
        models = SimpleNamespace(generate_content=Mock(return_value=response))
        recorded = []
        fake_guard = SimpleNamespace(
            usable=lambda *_args, **_kwargs: True,
            pick_model=lambda **_kwargs: app.MODEL,
            wait_seconds=lambda _model: 0,
            record=lambda model: recorded.append(model),
        )
        design = valid_design()
        design["description"] = "PRIVATE_DRAWING_DESCRIPTION_1183"
        with patch.object(app, "client", SimpleNamespace(models=models)), \
                patch.object(app, "guard", fake_guard):
            result = design_tools.generate_drawing(design)

        self.assertEqual(result, valid_drawing())
        call = models.generate_content.call_args.kwargs
        self.assertEqual(call["config"].tools, [])
        self.assertIn("exterior", call["contents"])
        self.assertNotIn("PRIVATE_DRAWING_DESCRIPTION_1183", call["contents"])
        self.assertEqual(recorded, [app.MODEL])
        revision_prompt = design_tools._design_prompt(
            "change the casing", existing=valid_design() | {"drawing": valid_drawing()})
        self.assertNotIn('"drawing"', revision_prompt)

    def test_component_kinds_fall_back_and_missing_connection_targets_are_dropped(self):
        design = valid_design()
        design["components"][0]["kind"] = "unrecognized_kind"
        design["components"].append({
            "name": "Controller", "qty": 1, "specs": "Control board",
            "purpose": "Reads the sensor", "alternative": "Compatible controller",
            "kind": "controller",
        })
        design["connections"] = [
            {"from": "Temperature sensor", "to": "Controller", "label": "5V"},
            {"from": "Temperature sensor", "to": "Missing part", "label": "data"},
        ]

        normalized = design_tools.validate_design(json.dumps(design))

        self.assertEqual(normalized["components"][0]["kind"], "generic")
        self.assertEqual(normalized["connections"], [design["connections"][0]])

    def test_invalid_connection_shape_retries_once(self):
        invalid = valid_design()
        invalid["connections"] = [{
            "from": "Temperature sensor", "to": "Temperature sensor",
        }]
        calls = []
        responses = [json.dumps(invalid), json.dumps(valid_design())]

        def generate(prompt):
            calls.append(prompt)
            return responses.pop(0)

        result = design_tools._generate("make a sensor", generator=generate)

        self.assertEqual(result["title"], "Desk sensor")
        self.assertEqual(len(calls), 2)
        self.assertIn("previous JSON did not satisfy the schema", calls[1])

    def test_exact_fake_total_component_and_placeholder_tokens_retry_without_leaking(self):
        bad = valid_design()
        bad["summary"] += " TODO"
        bad["how_it_works"] += " SAFETY_WARNING: verify this."
        bad["build_steps"] = ["N/A: connect the sensor."]
        bad["safety_notes"] = ["SAFETY_WARNING: Disconnect power before wiring."]
        bad["spoken_summary"] = "TODO"
        bad["highlights"] = ["SAFETY_WARNING: review this."]
        bad["components"].append({
            "name": "COST_RANGE",
            "qty": 1,
            "specs": "Estimated total project materials COST_RANGE: $15 to $30",
            "purpose": "Total project materials estimate",
            "alternative": "N/A",
            "kind": "generic",
        })
        calls = []
        responses = [json.dumps(bad), json.dumps(valid_design())]

        def generate(prompt):
            calls.append(prompt)
            return responses.pop(0)

        with self.assertRaises(design_tools.DesignError):
            design_tools.validate_design(json.dumps(bad))
        clean = design_tools._generate("make a sensor", generator=generate)
        self.assertEqual(len(calls), 2)
        self.assertEqual(len(clean["components"]), 1)
        self.assertEqual(clean["safety_notes"], valid_design()["safety_notes"])
        self.assertNotIn("TODO", json.dumps(clean))
        self.assertNotIn("SAFETY_WARNING", json.dumps(clean))
        self.assertNotIn("N/A", json.dumps(clean))
        self.assertNotIn("COST_RANGE", json.dumps(clean))

    def test_currency_totals_in_model_component_text_are_rejected(self):
        bad = valid_design()
        bad["components"][0]["specs"] = "Estimated total project materials: $15 to $30"
        with self.assertRaisesRegex(design_tools.DesignError, "physical parts"):
            design_tools.validate_design(json.dumps(bad))
        bad["components"][0]["specs"] = "USB temperature sensor with a price of $15"
        with self.assertRaisesRegex(design_tools.DesignError, "prices or links"):
            design_tools.validate_design(json.dumps(bad))

    def test_spoken_summary_validation_rejects_urls_markdown_and_overlong_briefs(self):
        invalid = valid_design()
        invalid["spoken_summary"] = (
            "This design includes a temperature sensor. "
            "Please review safety at https://example.test."
        )
        with self.assertRaises(design_tools.DesignError):
            design_tools.validate_design(json.dumps(invalid))
        invalid["spoken_summary"] = (
            "This is a desk sensor design. "
            "**Please review safety.**"
        )
        with self.assertRaises(design_tools.DesignError):
            design_tools.validate_design(json.dumps(invalid))
        invalid["spoken_summary"] = (
            "Certainly, boss, this is a practical design. "
            "Its key parts are the temperature sensor. "
            "Please review safety. Additional detail. And more detail."
        )
        with self.assertRaises(design_tools.DesignError):
            design_tools.validate_design(json.dumps(invalid))
        invalid["spoken_summary"] = (
            "Certainly, boss, this is a practical desk sensor design. "
            "Its key parts are the temperature sensor and controller, with many additional component "
            "and construction details included for context that make the summary much too long. "
            "Please have a qualified person review safety before building during a detailed technical review."
        )
        with self.assertRaises(design_tools.DesignError):
            design_tools.validate_design(json.dumps(invalid))

    def test_missing_spoken_fields_fall_back_to_code_summary_and_highlights(self):
        missing = valid_design()
        missing.pop("spoken_summary")
        missing.pop("highlights")
        design = design_tools._design_call(
            "A simple desk organizer",
            generator=lambda _prompt: json.dumps(missing),
            search=lambda *_: [], fetch=lambda _url: None, today="2026-12-09")

        spoken = design["spoken_summary"]
        self.assertIn("estimated component cost is price not found", spoken)
        self.assertIn("follow the safety notes", spoken)
        self.assertEqual(len([s for s in spoken.split(". ") if s.strip()]), 3)
        self.assertLessEqual(len(spoken.split()), 45)
        self.assertNotRegex(spoken, r"https?://|www\.|[*_`#>\[\]]")
        self.assertTrue(any("Temperature sensor" in item for item in design["highlights"]))
        self.assertTrue(any("Cost range:" in item for item in design["highlights"]))
        self.assertTrue(any("Safety" in item for item in design["highlights"]))

    def test_overlong_spoken_summary_falls_back_to_a_brief(self):
        long_design = valid_design()
        long_design["spoken_summary"] = (
            "Certainly, boss, this is a practical desk sensor design. "
            "Its key parts are the temperature sensor and controller, with extra details about "
            "the readings, display, mounting, power connections, calibration, handling, storage, "
            "testing, troubleshooting, replacement, performance, installation, maintenance, "
            "environmental conditions, and other construction requirements that go far beyond "
            "the brief and make this spoken explanation unsuitable for a short response. "
            "Please disconnect power before wiring."
        )
        calls = []

        def generate(_prompt):
            calls.append(True)
            return json.dumps(long_design)

        design = design_tools._design_call(
            "A simple desk sensor", generator=generate,
            search=lambda *_: [], fetch=lambda _url: None, today="2026-12-09")
        spoken = design["spoken_summary"]
        self.assertEqual(len(calls), 2)
        self.assertLessEqual(len(spoken.split()), 45)
        self.assertIn("price not found", spoken)
        self.assertEqual(len([s for s in spoken.split(". ") if s.strip()]), 3)

        expensive = valid_design(title="Arc reactor prop")
        expensive["price_totals"] = {
            "low": 6_000_000_000, "high": 12_000_000_000,
            "priced_components": 1, "unpriced_components": 0,
            "unavailable_components": 0,
        }
        design_tools._finalize_design_brief(expensive, fictional=True, hazardous=True)
        self.assertLessEqual(len(expensive["spoken_summary"].split()), 45)

    def test_fictional_devices_are_labeled_as_nonfunctional_props(self):
        record = design_tools.create_design_record(
            "Make an arc reactor for a costume",
            generator=lambda _prompt: json.dumps(valid_design(title="Arc reactor")),
            search=lambda *_: [], fetch=lambda _url: None, now=self.now)
        design = record["design"]
        for field in ("summary", "how_it_works", "spoken_summary"):
            self.assertIn("nonfunctional prop or replica, not a working power source",
                          design[field])
        self.assertTrue(any("nonfunctional prop or replica" in note
                            for note in design["safety_notes"]))

    def test_design_trigger_is_keyword_gated_and_runs_before_fast_commands(self):
        matches = {
            "design an arc reactor prop": "arc reactor prop",
            "design an arc reactor prop and explain why it matters":
                "arc reactor prop and explain why it matters",
            "design a solar phone charger": "solar phone charger",
            "create a model of a wind turbine": "a wind turbine",
            "design me a room monitor": "a room monitor",
            "create a model of a costume arc reactor": "a costume arc reactor",
            "/design a desk organizer": "a desk organizer",
        }
        for message, expected in matches.items():
            with self.subTest(message=message):
                self.assertEqual(app._design_request_description(message), expected)
        for message in (
            "what is design thinking",
            "search for design ideas",
            "How do I design a database?",
            "Search for desk temperature sensors",
            "What is a model of climate trends?",
            "Search for a design of a desk sensor",
        ):
            with self.subTest(message=message):
                self.assertIsNone(app._design_request_description(message))

        design = valid_design()
        record = {"id": "1234abcd", "created": "now", "updated": "now",
                  "description": "A desk sensor", "design": design}
        with patch.object(design_tools, "create_design_record", return_value=record) as create, \
                patch.object(app, "_tools_for_source") as select_tools, \
                patch.object(app.router, "fast_command") as fast, \
                patch.object(app, "new_gemini_chat") as gemini, \
                patch.object(app, "_after_turn"):
            payload = app._process_message("design a desk sensor", "design-trigger-test")
        create.assert_called_once_with("desk sensor")
        select_tools.assert_not_called()
        fast.assert_not_called()
        gemini.assert_not_called()
        self.assertEqual(payload["reply"], design["spoken_summary"])
        self.assertNotIn(design_tools.create_design_record, app.TOOLS)

        with patch.object(design_tools, "create_design_record") as create, \
                patch.object(app.router, "fast_command", return_value="existing Telegram route"), \
                patch.object(app, "_after_turn"):
            telegram = app._process_message(
                "/design a desk sensor", "telegram-design-test", source="telegram")
        create.assert_not_called()
        self.assertEqual(telegram["reply"], "existing Telegram route")

    def test_design_trigger_precedes_chat_research_guard(self):
        client = app.app.test_client()
        with patch.object(app, "_process_message", return_value={"reply": "design result"}) as process:
            response = client.post("/chat", json={"message": "Design a research station"})
        self.assertEqual(response.status_code, 200)
        process.assert_called_once()

        response = client.post("/chat", json={"message": "Research a space station"})
        self.assertEqual(response.status_code, 400)

    def test_exact_design_requests_take_the_real_chat_and_stream_paths(self):
        requests = (
            "design an arc reactor prop",
            "design an arc reactor prop and explain why it matters",
            "design a solar phone charger",
            "create a model of a wind turbine",
        )
        design = valid_design(title="Arc reactor prop")
        record = {"id": "1234abcd", "created": "now", "updated": "now",
                  "description": "arc reactor prop", "design": design}
        client = app.app.test_client()
        with patch.object(design_tools, "create_design_record", return_value=record) as create, \
                patch.object(app, "_tools_for_source") as select_tools, \
                patch.object(app, "_is_research_request") as research, \
                patch.object(app.router, "fast_command") as fast, \
                patch.object(app, "_groq_primary_allowed") as groq, \
                patch.object(app, "new_gemini_chat") as gemini:
            for path in ("/chat", "/chat_stream"):
                for message in requests:
                    response = client.post(path, json={"message": message}, buffered=True)
                    self.assertEqual(response.status_code, 200, (path, message))
                    if path == "/chat":
                        payload = response.get_json()
                    else:
                        events = [json.loads(line) for line in
                                  response.data.decode().splitlines() if line]
                        self.assertEqual(len(events), 1)
                        payload = events[0]
                    self.assertTrue(payload.get("design"), (path, message))
                    self.assertEqual(payload["reply"], design["spoken_summary"])
        self.assertEqual(create.call_count, len(requests) * 2)
        select_tools.assert_not_called()
        research.assert_not_called()
        fast.assert_not_called()
        groq.assert_not_called()
        gemini.assert_not_called()

    def test_design_followups_use_saved_cost_and_part_counts(self):
        design = valid_design()
        design["components"][0]["price"] = {
            "status": "found", "low": 100, "high": 150, "currency": "INR",
            "sources": [],
        }
        design["price_totals"] = design_tools.price_totals(design["components"])
        record = {"id": "1234abcd", "design": design}
        app._set_active_design_id(record["id"])
        client = app.app.test_client()
        with patch.object(design_tools, "get_design", return_value=record), \
                patch.object(design_tools, "create_design_record") as create, \
                patch.object(app, "_design_followup_gemini") as gemini, \
                patch.object(app, "_tools_for_source") as select_tools, \
                patch.object(app, "_groq_primary_allowed") as groq_allowed, \
                patch.object(app, "_groq_turn") as groq:
            private_question = "How much does private-design-followup-6042 cost?"
            with patch("builtins.print") as logged:
                response = client.post(
                    "/chat_stream", json={"message": private_question}, buffered=True)
            log_text = "\n".join(
                " ".join(str(arg) for arg in call.args)
                for call in logged.call_args_list)
            events = [json.loads(line) for line in response.data.decode().splitlines() if line]
            self.assertEqual(len(events), 1)
            cost = events[0]
            self.assertTrue(cost["done"])
            parts = app._process_message("How many parts?", "design-parts")
        self.assertIn("₹200 to ₹300 INR", cost["reply"])
        self.assertIn("2 parts across 1 component type", parts["reply"])
        self.assertIn("Temperature sensor × 2", parts["reply"])
        self.assertTrue(cost["design_followup"])
        self.assertTrue(parts["design_followup"])
        self.assertNotIn(private_question, log_text)
        self.assertNotIn(cost["reply"], log_text)
        gemini.assert_not_called()
        create.assert_not_called()
        groq_allowed.assert_not_called()
        select_tools.assert_not_called()
        groq.assert_not_called()
        self.assertNotIn(design_tools.create_design_record, app.TOOLS)

    def test_design_time_followup_uses_gemini_not_cost_fallback(self):
        record = {"id": "1234abcd", "design": valid_design()}
        app._set_active_design_id(record["id"])
        self.assertEqual(app._design_followup_topic("How much time will it take?"), {"time"})
        with patch.object(design_tools, "get_design", return_value=record), \
                patch.object(app, "_design_followup_gemini",
                             return_value="A build duration is not specified.") as answer:
            payload = app._process_message("How much time will it take?", "design-time")
        self.assertEqual(payload["reply"], "A build duration is not specified.")
        answer.assert_called_once_with("How much time will it take?", record["design"])

    def test_design_followup_gemini_is_tool_free_quota_guarded_and_design_only(self):
        design = valid_design()
        response = SimpleNamespace(text="The sensor measures room temperature.")
        models = SimpleNamespace(generate_content=Mock(return_value=response))
        recorded = []
        fake_guard = SimpleNamespace(
            usable=lambda *_args, **_kwargs: True,
            pick_model=lambda **_kwargs: app.MODEL,
            wait_seconds=lambda _model: 0,
            record=lambda model: recorded.append(model),
        )
        with patch.object(app, "client", SimpleNamespace(models=models)), \
                patch.object(app, "guard", fake_guard):
            answer = app._design_followup_gemini(
                "Why is the temperature sensor useful?", design)
        self.assertEqual(answer, response.text)
        call = models.generate_content.call_args.kwargs
        self.assertEqual(call["config"].tools, [])
        self.assertIn(json.dumps(design, ensure_ascii=False, separators=(",", ":")),
                      call["contents"])
        self.assertNotIn("conversation history", call["contents"].lower())
        self.assertEqual(recorded, [app.MODEL])

    def test_web_design_chat_does_not_log_description_or_spoken_summary(self):
        secret_description = "web-private-design-description-62481"
        spoken = valid_design()["spoken_summary"]
        record = {"id": "1234abcd", "created": "now", "updated": "now",
                  "description": secret_description, "design": valid_design()}
        with patch.object(design_tools, "create_design_record", return_value=record), \
                patch.object(app, "_after_turn"), patch("builtins.print") as logged:
            response = app.app.test_client().post(
                "/chat_stream", json={"message": "design a " + secret_description},
                buffered=True)
        self.assertEqual(response.status_code, 200)
        log_text = "\n".join(" ".join(str(arg) for arg in call.args)
                             for call in logged.call_args_list)
        self.assertNotIn(secret_description, log_text)
        self.assertNotIn(spoken, log_text)
        messages = [json.loads(line) for line in response.data.decode().splitlines() if line]
        self.assertTrue(messages[-1]["done"])
        self.assertEqual(messages[-1]["design"]["design"]["spoken_summary"], spoken)

    def test_tool_free_gemini_generation_is_quota_guarded(self):
        response = SimpleNamespace(text=json.dumps(valid_design()))
        models = SimpleNamespace(generate_content=Mock(return_value=response))
        recorded = []
        fake_guard = SimpleNamespace(
            usable=lambda *_args, **_kwargs: True,
            pick_model=lambda **_kwargs: app.MODEL,
            wait_seconds=lambda _model: 0,
            record=lambda model: recorded.append(model),
        )
        with patch.object(app, "client", SimpleNamespace(models=models)), \
                patch.object(app, "guard", fake_guard):
            result = design_tools._generate("Create a room sensor")

        self.assertEqual(result["title"], "Desk sensor")
        kwargs = models.generate_content.call_args.kwargs
        self.assertEqual(kwargs["config"].tools, [])
        self.assertEqual(recorded, [app.MODEL])

    def test_price_ranges_line_totals_and_grand_total_are_computed_in_code(self):
        design = valid_design()
        design["components"][0]["price"] = {
            "status": "found", "low": 100, "high": 150, "currency": "INR",
            "sources": [{"url": "https://shop.example/item", "date": "2026-12-09",
                         "low": 100, "high": 150}],
        }

        totals = design_tools.price_totals(design["components"])

        self.assertEqual(design["components"][0]["line_total"],
                         {"low": 200, "high": 300, "currency": "INR"})
        self.assertEqual(totals, {
            "low": 200, "high": 300, "currency": "INR",
            "priced_components": 1, "unpriced_components": 0,
            "unavailable_components": 0,
        })

    def test_components_and_price_searches_are_capped(self):
        design = valid_design()
        design["components"] = [
            {
                "name": f"Part {index}", "qty": 1, "specs": "Safe physical component",
                "purpose": "Supports the project", "alternative": "Compatible part",
            }
            for index in range(1, design_tools.MAX_COMPONENTS + 1)
        ]
        with patch.object(design_tools, "_research_price", return_value="price not found") as search:
            design_tools.add_prices(design)

        self.assertEqual(len(design["components"]), 10)
        self.assertEqual(search.call_count, design_tools.MAX_PRICE_LOOKUPS_PER_DESIGN)
        self.assertTrue(all(
            item["price"] == "price not found"
            for item in design["components"][design_tools.MAX_PRICE_LOOKUPS_PER_DESIGN:]
        ))

        too_many = valid_design()
        too_many["components"] = design["components"] + [dict(design["components"][0])]
        with self.assertRaises(design_tools.DesignError):
            design_tools.validate_design(json.dumps(too_many))

    def test_price_search_limiter_spaces_calls_and_enforces_eight_per_minute(self):
        current = [0.0]
        starts = []

        def fake_sleep(seconds):
            current[0] += seconds

        limiter = design_tools._PriceSearchLimiter(
            clock=lambda: current[0], sleep=fake_sleep)
        for _ in range(16):
            limiter.call(lambda: starts.append(current[0]))

        self.assertTrue(all(
            right - left >= 60 / design_tools.PRICE_SEARCHES_PER_MINUTE
            for left, right in zip(starts, starts[1:])
        ))
        self.assertTrue(all(
            sum(start <= current_start < start + 60 for current_start in starts)
            <= design_tools.PRICE_SEARCHES_PER_MINUTE
            for start in starts
        ))

    def test_price_research_failure_does_not_discard_saved_design(self):
        failed_search = Mock(side_effect=RuntimeError("429 too many requests"))
        design = valid_design()
        design["components"].append({
            "name": "Controller", "qty": 1, "specs": "Safe control board",
            "purpose": "Reads the sensor", "alternative": "Compatible controller",
            "kind": "controller",
        })

        stream = io.StringIO()
        with redirect_stdout(stream):
            record = design_tools.create_design_record(
                "A safe desk sensor", generator=lambda _prompt: json.dumps(design),
                search=failed_search, now=self.now)

        self.assertIsNotNone(design_tools.get_design(record["id"]))
        self.assertEqual(failed_search.call_count, 1)
        self.assertTrue(all(
            item["price"] == "price not found"
            for item in record["design"]["components"]))
        self.assertEqual(record["design"]["price_totals"]["priced_components"], 0)
        self.assertIn("failure_category=rate_limited", stream.getvalue())
        self.assertNotIn("429 too many requests", stream.getvalue())
        shown = app.app.test_client().get(f"/design/{record['id']}")
        self.assertEqual(shown.status_code, 200)
        self.assertTrue(all(
            item["price"] == "price not found"
            for item in shown.get_json()["design"]["design"]["components"]))

    def test_generation_failures_are_reported_in_plain_words(self):
        failures = (
            (
                app.GeminiRequestError(
                    "I've used up today's Gemini allowance. It comes back at 9:30 PM.",
                    "gemini-test", {"kind": "daily"}),
                "daily quota is used up",
            ),
            (
                app.GeminiRequestError(
                    "Gemini is rate-limited.", "gemini-test",
                    {"kind": "minute", "retry_after": 42}),
                "Try again in about 42 seconds",
            ),
            (RuntimeError("private SDK detail"), "Gemini is unavailable right now"),
        )
        for error, expected in failures:
            with self.subTest(expected=expected):
                def fail(_prompt, failure=error):
                    raise failure

                stream = io.StringIO()
                with redirect_stdout(stream), self.assertRaises(
                        design_tools.DesignError) as raised:
                    design_tools.create_design_record(
                        "A safe desk sensor", generator=fail, now=self.now)
                self.assertIn(expected, str(raised.exception))
                self.assertNotIn("RuntimeError", str(raised.exception))
                self.assertNotIn("GeminiRequestError", str(raised.exception))
                self.assertNotIn("private SDK detail", stream.getvalue())
                category = (
                    "daily_quota" if "daily quota" in expected
                    else "per_minute_limit" if "seconds" in expected
                    else "unavailable"
                )
                self.assertIn(f"failure_category={category}", stream.getvalue())

    def test_generation_wrapper_does_not_retry_rate_limited_requests(self):
        failed = []
        requests = []

        def generate(*_args, **_kwargs):
            requests.append(True)
            failed.append(True)
            raise RuntimeError("429")

        def wait_seconds(_model):
            return 45 if failed else 0

        models = SimpleNamespace(generate_content=generate)
        fake_guard = SimpleNamespace(
            usable=lambda *_args, **_kwargs: True,
            pick_model=lambda **_kwargs: app.MODEL,
            wait_seconds=wait_seconds,
            record=lambda _model: None,
            handle_error=lambda *_args: {"kind": "minute", "retry_after": 45},
        )
        with patch.object(app, "client", SimpleNamespace(models=models)), \
                patch.object(app, "guard", fake_guard):
            with self.assertRaises(app.GeminiRequestError) as raised:
                design_tools._generate("make a sensor")

        self.assertEqual(len(requests), 1)
        self.assertEqual(raised.exception.info["kind"], "minute")
        self.assertEqual(raised.exception.info["retry_after"], 45)

    def test_generation_wrapper_does_not_try_another_model_after_daily_quota(self):
        requests = []
        exhausted = []

        def generate(*_args, **_kwargs):
            requests.append(True)
            exhausted.append(True)
            raise RuntimeError("daily quota")

        fake_guard = SimpleNamespace(
            usable=lambda *_args, **_kwargs: True,
            pick_model=lambda **_kwargs: None if exhausted else app.MODEL,
            wait_seconds=lambda _model: 0,
            record=lambda _model: None,
            handle_error=lambda *_args: {"kind": "daily", "retry_after": None},
            status=lambda: {"resets": "9:30 PM"},
        )
        with patch.object(app, "client", SimpleNamespace(
                models=SimpleNamespace(generate_content=generate))), \
                patch.object(app, "guard", fake_guard):
            with self.assertRaises(app.GeminiRequestError) as raised:
                design_tools._generate("make a sensor")

        self.assertEqual(len(requests), 1)
        self.assertEqual(raised.exception.info["kind"], "daily")

    def test_mocked_search_price_not_found_and_sourced_current_price(self):
        component = valid_design()["components"][0]
        self.assertEqual(
            design_tools._price_values("₹ 1,299; INR 1,20,000; Rs. 499.00"),
            [1299, 120000, 499],
        )
        search = Mock(return_value=["https://shop.example/sensor"])
        fetch = Mock(return_value=(
            "https://shop.example/sensor", "Sensor",
            "Digital sensor price ₹1,299, current offer INR 1,499"))

        price = design_tools._research_price(
            component, search=search, fetch=fetch, today="2026-12-09")

        self.assertEqual(price["low"], 1299)
        self.assertEqual(price["high"], 1499)
        self.assertEqual(price["sources"][0]["url"], "https://shop.example/sensor")
        self.assertEqual(price["sources"][0]["date"], "2026-12-09")
        search.assert_called()
        self.assertEqual(
            design_tools._research_price(component, search=lambda *_: [], fetch=fetch),
            "price not found")

        def failed_search(*_args):
            raise RuntimeError("offline")

        self.assertEqual(
            design_tools._research_price(component, search=failed_search, fetch=fetch),
            "price lookup unavailable")

    def test_price_lookup_logs_counts_only_and_classifies_currency_and_failures(self):
        component = {
            "name": "private-query-marker-8421",
            "specs": "generic sensor",
            "qty": 1,
        }
        source_url = "https://shop.example.in/private-path"
        stream = io.StringIO()
        with redirect_stdout(stream):
            found = design_tools._research_price(
                component,
                search=lambda *_: [source_url],
                fetch=lambda _url: (source_url, "Sensor", "Current price ₹ 1,299"),
                today="2026-12-09",
            )
        self.assertEqual(found["low"], 1299)
        self.assertEqual(found["sources"][0]["url"], source_url)
        self.assertEqual(found["sources"][0]["date"], "2026-12-09")
        log_text = stream.getvalue()
        self.assertIn("searches=3", log_text)
        self.assertIn("indian_inr_pages=1", log_text)
        self.assertNotIn("private-query-marker-8421", log_text)
        self.assertNotIn(source_url, log_text)
        self.assertNotIn("1299", log_text)

        stream = io.StringIO()
        with redirect_stdout(stream):
            foreign = design_tools._research_price(
                component, search=lambda *_: ["https://shop.example/widget"],
                fetch=lambda _url: (
                    "https://shop.example/widget", "Widget", "Current price $15 to $30"),
            )
        self.assertEqual(foreign, "price not found")
        self.assertIn("foreign_price_pages=1", stream.getvalue())
        self.assertIn("parse_misses=1", stream.getvalue())

        for error, field in ((RuntimeError("access blocked"), "blocked"),
                             (RuntimeError("429 rate limit"), "rate_limited")):
            stream = io.StringIO()

            def failed_search(*_args, failure=error):
                raise failure

            with redirect_stdout(stream):
                result = design_tools._research_price(
                    component, search=failed_search, fetch=lambda _url: None)
            self.assertEqual(result, "price lookup unavailable")
            self.assertIn(f"{field}=1", stream.getvalue())

    def test_indian_inr_sources_are_preferred_over_other_sources(self):
        sources = [
            "https://shop.example/widget",
            "https://parts.example.in/widget",
        ]
        price = design_tools._research_price(
            {"name": "sensor", "specs": "module"},
            search=lambda *_: sources,
            fetch=lambda url: (url, "Sensor", "Price ₹100"),
            today="2026-12-09",
        )
        self.assertEqual(price["sources"][0]["url"], sources[1])

    def test_svg_diagram_uses_validated_parts_quantities_and_escaped_text(self):
        design = valid_design(title="Desk <sensor> & kit")
        design["components"][0]["name"] = "Sensor <module> & cable"
        design["components"][0]["specs"] = "I2C < 3.3V & shielded"
        design["components"].append({
            "name": "Controller", "qty": 3, "specs": "Low-power control board",
            "purpose": "Reads the sensor", "alternative": "Compatible controller",
            "kind": "controller",
        })
        design["connections"] = [{
            "from": "Sensor <module> & cable", "to": "Controller", "label": "5V & data",
        }]

        svg = design_tools.render_diagram_svg(design)
        root = ElementTree.fromstring(svg)
        namespace = {"svg": "http://www.w3.org/2000/svg"}
        groups = root.findall(".//svg:g[@data-part-index]", namespace)
        self.assertEqual([group.attrib["data-part-index"] for group in groups], ["1", "2"])
        self.assertEqual(
            [group.find("svg:title", namespace).text for group in groups],
            [
                "Part 1: Sensor <module> & cable; quantity 2; kind: sensor",
                "Part 2: Controller; quantity 3; kind: controller",
            ],
        )
        self.assertIn("Qty: 2", [node.text for node in root.findall(".//svg:text", namespace)])
        self.assertIn("not to scale", root.find("svg:desc", namespace).text.lower())
        self.assertIn("NUMBERED PARTS LEGEND", [node.text for node in root.findall(".//svg:text", namespace)])
        self.assertIn("5V &amp; data", svg)
        self.assertIn('marker-end="url(#arrow)"', svg)
        self.assertNotIn("A sensor sends readings", svg)
        self.assertIn("&lt;sensor&gt; &amp; kit", svg)
        self.assertIn("&lt;module&gt; &amp; cable", svg)
        self.assertNotIn("<module>", svg)

        invalid = valid_design()
        invalid["components"][0]["qty"] = 0
        with self.assertRaises(design_tools.DesignError):
            design_tools.render_diagram_svg(invalid)

    def test_schematic_layout_does_not_overlap_three_eight_or_twelve_parts(self):
        for count in (3, 8, 12):
            with self.subTest(count=count):
                positions = design_tools._diagram_layout([{}] * count, y=100, start_x=20)
                for left, right in zip(positions, positions[1:]):
                    self.assertLessEqual(
                        left["x"] + left["width"], right["x"])
                    self.assertEqual(left["y"], right["y"])

    def test_every_fixed_component_kind_has_a_code_defined_svg_icon(self):
        for kind in design_tools.COMPONENT_KINDS:
            with self.subTest(kind=kind):
                svg = (
                    '<svg xmlns="http://www.w3.org/2000/svg">'
                    + design_tools._diagram_icon(kind, 50, 50) + "</svg>"
                )
                ElementTree.fromstring(svg)

    def test_possible_missing_part_warnings_never_add_parts(self):
        design = valid_design()
        design["summary"] = (
            "A battery powers a motor through a fuse and charge controller.")

        self.assertEqual(
            design_tools.possible_missing_parts(design),
            ["battery", "motor", "fuse", "charge controller"])
        self.assertEqual(len(design["components"]), 1)

        design["components"] = [
            {"name": "Battery pack", "kind": "battery"},
            {"name": "Drive motor", "kind": "motor"},
            {"name": "Fuse", "kind": "generic"},
            {"name": "Charge controller", "kind": "controller"},
        ]
        self.assertEqual(design_tools.possible_missing_parts(design), [])

    def test_ddg_challenge_is_reported_as_blocked_without_logging_query(self):
        response = SimpleNamespace(
            status_code=202,
            text="captcha anomaly: unusual traffic",
            raise_for_status=lambda: None,
        )
        query_marker = "private-query-marker-8421"
        stream = io.StringIO()
        with patch.object(knowledge_tools.requests, "post", return_value=response), \
                redirect_stdout(stream):
            result = design_tools._research_price({
                "name": query_marker, "specs": "generic component", "qty": 1,
            })

        self.assertEqual(result, "price lookup unavailable")
        self.assertIn("blocked=1", stream.getvalue())
        self.assertNotIn(query_marker, stream.getvalue())

    def test_safety_note_is_added_for_battery_motor_and_heat(self):
        for description in ("mains power", "lithium batteries", "motors", "heat"):
            with self.subTest(description=description):
                design = valid_design()
                design_tools._add_safety_note(design, description)
                self.assertTrue(any("teacher or qualified person" in note
                                    for note in design["safety_notes"]))
        ordinary = valid_design()
        design_tools._add_safety_note(ordinary, "A paper desk organizer")
        self.assertFalse(any("teacher or qualified person" in note
                             for note in ordinary["safety_notes"]))

    def test_design_description_is_not_logged_and_temp_file_is_removed(self):
        description = "private-description-97231"
        bridge_logs = []
        bridge = telegram_tools.Bridge(
            "token", owner_id=12345, log=bridge_logs.append)
        self.setUp_deliveries()

        def generate(_prompt):
            return json.dumps(valid_design())

        with patch.object(design_tools, "handle_command", wraps=design_tools.handle_command) as handle, \
                patch.object(design_tools, "_generate",
                             side_effect=RuntimeError(description)):
            bridge.handle(telegram_update(12345, "/design " + description))

        self.assertNotIn(description, " ".join(bridge_logs))
        self.assertNotIn(description, " ".join(bridge_logs))

    def test_create_uses_mocked_gemini_and_search_and_cleans_temp_markdown(self):
        self.setUp_deliveries()
        search = Mock(return_value=["https://shop.example/sensor"])
        fetch = Mock(return_value=(
            "https://shop.example/sensor", "Sensor", "Current price ₹300"))
        generator = Mock(return_value=json.dumps(valid_design()))
        result = design_tools._create_or_revise(
            "Make a safe desk temperature sensor", self.deliver,
            generator=generator, search=search, fetch=fetch, now=self.now)

        self.assertEqual(result, "")
        generator.assert_called_once()
        self.assertIn("Owner request", generator.call_args.args[0])
        self.assertEqual(len(self.deliveries), 1)
        summary, path, filename, existed = self.deliveries[0]
        self.assertIn("Design", summary)
        self.assertRegex(filename, r"^design-[0-9a-f]{8}\.md$")
        self.assertTrue(existed)
        self.assertFalse(os.path.exists(path))
        with open(design_tools.STORE, encoding="utf-8") as store_file:
            saved = json.load(store_file)
        record = saved["designs"][0]
        self.assertIn("₹600–₹600", design_tools.render_markdown(record))
        self.assertNotIn(design_tools.COST_RANGE_TOKEN, record["design"]["spoken_summary"])
        self.assertIn("₹600–₹600 INR", record["design"]["spoken_summary"])
        self.assertNotRegex(
            record["design"]["spoken_summary"], r"https?://|www\.|[*_`#>\[\]]")
        self.assertLessEqual(len(record["design"]["spoken_summary"].split()), 45)
        self.assertEqual(saved["requests"], [self.now.timestamp()])

    def test_list_show_revise_and_delete_saved_design(self):
        self.setUp_deliveries()
        created = design_tools._create_or_revise(
            "Make a desk sensor", self.deliver,
            generator=lambda _prompt: json.dumps(valid_design()),
            search=lambda *_: [], fetch=lambda _url: None, now=self.now)
        self.assertEqual(created, "")
        with open(design_tools.STORE, encoding="utf-8") as store_file:
            design_id = json.load(store_file)["designs"][0]["id"]

        self.assertIn(design_id, design_tools.handle_command("/design list", self.deliver))
        revised_prompts = []
        design_tools.handle_command(
            "/design revise add a humidity sensor", self.deliver,
            generator=lambda prompt: revised_prompts.append(prompt) or json.dumps(
                valid_design(title="Desk climate sensor")),
            search=lambda *_: [], fetch=lambda _url: None,
            now=self.now.replace(minute=1))
        self.assertIn('"title": "Desk sensor"', revised_prompts[0])
        self.assertIn("add a humidity sensor", revised_prompts[0])
        self.assertTrue(any("Desk climate sensor" in item[0]
                            for item in self.deliveries))

        self.deliveries.clear()
        self.assertEqual(
            design_tools.handle_command(f"/design show {design_id}", self.deliver),
            "")
        self.assertTrue(self.deliveries[0][3])
        self.assertIn(
            "Deleted",
            design_tools.handle_command(f"/design delete {design_id}", self.deliver))
        self.assertIn("No saved designs", design_tools.handle_command("/design list", self.deliver))

    def test_rate_limit_and_description_limit(self):
        self.setUp_deliveries()
        self.assertIn(
            "limited", design_tools._create_or_revise(
                "x" * (design_tools.MAX_DESCRIPTION_CHARS + 1), self.deliver,
                now=self.now))
        with patch.object(design_tools, "MAX_DESIGNS_PER_HOUR", 1):
            first = design_tools._create_or_revise(
                "A safe desk organizer", self.deliver,
                generator=lambda _prompt: json.dumps(valid_design()),
                search=lambda *_: [], fetch=lambda _url: None, now=self.now)
            second = design_tools._create_or_revise(
                "Another safe desk organizer", self.deliver, now=self.now)
        self.assertEqual(first, "")
        self.assertIn("limit reached", second)
        with patch.object(design_tools, "MAX_DESIGNS", 0):
            full = design_tools._create_or_revise(
                "Another design", self.deliver, now=self.now)
        self.assertIn("Storage is full", full)

    def test_disallowed_design_requests_are_refused(self):
        self.assertIn(
            "can't help",
            design_tools._create_or_revise(
                "Design a weapon", self.deliver, now=self.now))

    def test_web_endpoints_create_list_show_revise_download_and_delete(self):
        client = app.app.test_client()
        generated = Mock(return_value=valid_design())
        with patch.object(design_tools, "_generate", generated), \
                patch.object(design_tools, "_research_price", return_value="price not found"):
            created = client.post(
                "/design/create", json={"description": "A desk temperature sensor"})
            self.assertEqual(created.status_code, 201)
            design_id = created.get_json()["design"]["id"]
            generated.assert_called_once()
            self.assertIn("A desk temperature sensor", generated.call_args.args[0])

            listing = client.get("/design/list")
            self.assertEqual(listing.status_code, 200)
            self.assertEqual(listing.get_json()["designs"][0]["id"], design_id)

            shown = client.get(f"/design/{design_id}")
            self.assertEqual(shown.status_code, 200)
            self.assertEqual(shown.get_json()["design"]["design"]["title"], "Desk sensor")

            revised = client.post(
                "/design/revise", json={"id": design_id, "change": "Add a humidity sensor"})
            self.assertEqual(revised.status_code, 200)
            self.assertEqual(generated.call_count, 2)

            download = client.get(f"/design/{design_id}/download")
            self.assertEqual(download.status_code, 200)
            self.assertIn("# Desk sensor", download.get_data(as_text=True))
            self.assertIn("attachment;", download.headers["Content-Disposition"])

            deleted = client.delete(f"/design/{design_id}")
            self.assertEqual(deleted.status_code, 200)
            self.assertEqual(client.get(f"/design/{design_id}").status_code, 404)

    def test_web_endpoints_validate_inputs_and_enforce_existing_limits(self):
        client = app.app.test_client()
        self.assertEqual(client.post("/design/create", json={}).status_code, 400)
        self.assertEqual(client.post(
            "/design/create",
            json={"description": "x" * (design_tools.MAX_DESCRIPTION_CHARS + 1)}).status_code, 400)
        self.assertEqual(client.post(
            "/design/revise", json={"id": "bad-id", "change": "A safe change"}).status_code, 400)

        with patch.object(design_tools, "MAX_DESIGNS_PER_HOUR", 0):
            limited = client.post("/design/create", json={"description": "A desk organizer"})
        self.assertEqual(limited.status_code, 429)
        with patch.object(design_tools, "MAX_DESIGNS", 0):
            full = client.post("/design/create", json={"description": "A desk organizer"})
        self.assertEqual(full.status_code, 409)

    def test_web_endpoints_reject_non_loopback_and_safely_return_model_text(self):
        client = app.app.test_client()
        remote = client.get(
            "/design/list", environ_base={"REMOTE_ADDR": "203.0.113.7"})
        self.assertEqual(remote.status_code, 403)

        unsafe_design = valid_design(title="<img src=x onerror=alert(1)>")
        unsafe_design["summary"] = (
            "<script>alert(1)</script> The battery drives a motor.")
        unsafe_design["components"][0]["name"] = "<svg onload=alert(1)>"
        researched = {
            "status": "found", "low": 10, "high": 12, "currency": "INR",
            "sources": [
                {"url": "javascript:alert(1)", "date": "2026-12-09", "low": 10, "high": 12},
                {"url": "https://shop.example/item", "date": "2026-12-09",
                 "low": 10, "high": 12},
            ],
        }
        with patch.object(design_tools, "_generate", return_value=unsafe_design), \
                patch.object(design_tools, "_research_price", return_value=researched):
            response = client.post(
                "/design/create",
                json={"description": "A lithium battery enclosure"})
        self.assertEqual(response.status_code, 201)
        payload = response.get_json()["design"]
        self.assertTrue(payload["safety_review_required"])
        self.assertEqual(payload["possible_missing_parts"], ["battery", "motor"])
        self.assertEqual(payload["design"]["title"], unsafe_design["title"])
        sources = payload["design"]["components"][0]["price"]["sources"]
        self.assertEqual([source["url"] for source in sources], ["https://shop.example/item"])
        design_id = payload["id"]
        diagram = client.get(f"/design/{design_id}/diagram")
        self.assertEqual(diagram.status_code, 200)
        self.assertEqual(diagram.mimetype, "image/svg+xml")
        svg = diagram.get_data(as_text=True)
        self.assertIn("&lt;img", svg)
        self.assertIn("&lt;svg", svg)
        self.assertNotIn("<img src=x", svg)
        downloaded_svg = client.get(f"/design/{design_id}/diagram.svg")
        self.assertEqual(downloaded_svg.status_code, 200)
        self.assertIn("attachment;", downloaded_svg.headers["Content-Disposition"])
        remote_diagram = client.get(
            f"/design/{design_id}/diagram", environ_base={"REMOTE_ADDR": "203.0.113.7"})
        self.assertEqual(remote_diagram.status_code, 403)

        with open(os.path.join(app.HERE, "index.html"), encoding="utf-8") as html_file:
            html = html_file.read()
        renderer = html[html.index("function designRender"):html.index("async function designShow")]
        self.assertNotIn("innerHTML", renderer)
        story_renderer = html[
            html.index("function showDesignCards"):html.index("function afterReply")]
        self.assertNotIn("innerHTML", story_renderer)
        self.assertIn("e.textContent=text", html)
        self.assertIn("new URL(raw)", html)
        self.assertIn("['http:','https:'].includes(url.protocol)", html)
        self.assertIn("link.rel='noopener noreferrer'", html)
        self.assertIn("Safety review required:", story_renderer)
        self.assertIn("@keyframes designOrbCard", html)
        self.assertIn("state==='muted'||reduced", story_renderer)
        self.assertIn("speak(spoken,false,index=>", story_renderer)
        self.assertIn("if(speaking)interruptSpeech()", html)
        self.assertIn("function designDiagramElements(record)", html)
        self.assertIn("for(const [index,component] of (design.components||[]).entries())", renderer)
        self.assertIn("h('td','',String(index+1))", renderer)
        self.assertIn("diagram-legend-number", html)
        self.assertIn("role=\"dialog\" aria-modal=\"true\"", html)
        self.assertIn("id=\"diagramZoomIn\"", html)
        self.assertIn("id=\"diagramZoomOut\"", html)
        self.assertIn("id=\"diagramFit\"", html)
        self.assertIn("id=\"diagramReset\"", html)
        self.assertIn("id=\"diagramDownloadPng\"", html)
        self.assertIn("id=\"diagramPrint\"", html)
        self.assertIn("id=\"diagramTheme\"", html)
        self.assertIn("data-drawing-view=\"exterior\"", html)
        self.assertIn("data-drawing-view=\"cutaway\"", html)
        self.assertIn("data-drawing-view=\"both\"", html)
        self.assertIn("function diagramImageUrl(record,view,theme)", html)
        self.assertIn("record.design?.drawing?'Redraw':'Generate drawing'", html)
        self.assertIn("@keyframes drawingOverlayOrbIn", html)
        self.assertIn("pointermove", html)
        self.assertIn("diagramPointerEnd", html)
        self.assertIn("Concept art, not to scale.", html)
        self.assertIn("Possible missing part: '+part", renderer)
        self.assertIn("diagram-preview{animation:none;transform:none}", html)
        self.assertIn("diagram.append(designDiagramElements(record))", story_renderer)
        self.assertIn(
            "view.append(h('h3','','Labeled parts diagram'),designDiagramElements(record))",
            renderer)
        self.assertIn("@media(prefers-reduced-motion:reduce)", html)

    def test_drawing_endpoint_is_local_limited_and_persists_validated_data(self):
        record = design_tools.create_design_record(
            "Private drawing description 39218",
            generator=lambda _prompt: json.dumps(valid_design()),
            search=lambda *_args: [],
            fetch=lambda _url: None,
            now=self.now,
        )
        client = app.app.test_client()
        with patch.object(design_tools, "generate_drawing", return_value=valid_drawing()) as generate, \
                patch("builtins.print") as logged:
            for _ in range(design_tools.MAX_DRAWINGS_PER_HOUR):
                response = client.post(f"/design/{record['id']}/drawing")
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.get_json()["design"]["design"]["drawing"], valid_drawing())
            limited = client.post(f"/design/{record['id']}/drawing")
            drawing = client.get(
                f"/design/{record['id']}/drawing.svg?view=both&theme=light")
            remote = client.post(
                f"/design/{record['id']}/drawing",
                environ_base={"REMOTE_ADDR": "203.0.113.7"})

        self.assertEqual(generate.call_count, design_tools.MAX_DRAWINGS_PER_HOUR)
        self.assertEqual(limited.status_code, 429)
        self.assertEqual(drawing.status_code, 200)
        self.assertIn("Illustrative, not to scale", drawing.get_data(as_text=True))
        self.assertIn("attachment;", drawing.headers["Content-Disposition"])
        self.assertEqual(remote.status_code, 403)
        log_text = "\n".join(
            " ".join(str(arg) for arg in call.args)
            for call in logged.call_args_list)
        self.assertNotIn("Private drawing description 39218", log_text)
        with open(design_tools.STORE, encoding="utf-8") as store_file:
            stored = json.load(store_file)
        self.assertEqual(len(stored["drawing_requests"]), design_tools.MAX_DRAWINGS_PER_HOUR)
        self.assertNotIn("Private drawing description 39218", json.dumps(stored["drawing_requests"]))

    def test_concept_image_endpoint_is_quota_guarded_local_and_limited(self):
        design_id = "a1b2c3d4"
        private_description = "concept-image-private-description-5519"
        record = {
            "id": design_id,
            "title": "Desk sensor",
            "created": "2026-12-09",
            "updated": "2026-12-09",
            "description": private_description,
            "design": valid_design(),
        }
        response_data = SimpleNamespace(inline_data=SimpleNamespace(
            data=b"image-bytes", mime_type="image/png"))
        gemini_response = SimpleNamespace(parts=[response_data])
        routed_models = Mock()
        routed_models.return_value.generate_content.return_value = gemini_response
        client = app.app.test_client()
        stream = io.StringIO()

        with patch.object(design_tools, "get_design", return_value=record), \
                patch.object(design_tools, "_now", return_value=self.now), \
                patch.object(app, "client", SimpleNamespace(models=object())), \
                patch.object(app, "_GeminiModels", routed_models), \
                redirect_stdout(stream):
            for _ in range(design_tools.MAX_CONCEPT_IMAGES_PER_HOUR):
                result = client.post(f"/design/{design_id}/concept-image")
                self.assertEqual(result.status_code, 200)
                self.assertEqual(result.mimetype, "image/png")
                self.assertEqual(result.data, b"image-bytes")
            limited = client.post(f"/design/{design_id}/concept-image")
            remote = client.post(
                f"/design/{design_id}/concept-image",
                environ_base={"REMOTE_ADDR": "203.0.113.7"})

        self.assertEqual(limited.status_code, 429)
        self.assertEqual(remote.status_code, 403)
        self.assertEqual(routed_models.call_count, design_tools.MAX_CONCEPT_IMAGES_PER_HOUR)
        self.assertTrue(all(
            call.kwargs["important"] is False
            and call.args[1]["tools"] is False
            for call in routed_models.call_args_list))
        generation_call = routed_models.return_value.generate_content.call_args
        self.assertEqual(generation_call.kwargs["config"].tools, [])
        self.assertEqual(
            generation_call.kwargs["config"].response_modalities,
            [app.types.Modality.IMAGE])
        self.assertNotIn(private_description, generation_call.kwargs["contents"])
        self.assertNotIn(private_description, stream.getvalue())
        with open(design_tools.STORE, encoding="utf-8") as state_file:
            state = json.load(state_file)
        self.assertEqual(len(state["concept_requests"]), 3)
        self.assertNotIn(private_description, json.dumps(state))

    def test_concept_image_endpoint_degrades_when_model_returns_no_image(self):
        record = {
            "id": "a1b2c3d4",
            "title": "Desk sensor",
            "design": valid_design(),
        }
        routed_models = Mock()
        routed_models.return_value.generate_content.return_value = SimpleNamespace(
            parts=[SimpleNamespace(text="Image output is unavailable.")])
        with patch.object(design_tools, "get_design", return_value=record), \
                patch.object(app, "client", SimpleNamespace(models=object())), \
                patch.object(app, "_GeminiModels", routed_models):
            response = app.app.test_client().post(
                "/design/a1b2c3d4/concept-image")

        self.assertEqual(response.status_code, 503)
        self.assertIn("not available", response.get_json()["error"].lower())

    def test_web_create_does_not_log_the_description(self):
        private_description = "web-private-design-description-83517"
        stream = io.StringIO()
        handler = logging.StreamHandler(stream)
        app.app.logger.addHandler(handler)
        try:
            with redirect_stdout(stream), redirect_stderr(stream), \
                    patch.object(design_tools, "_generate", return_value=valid_design()), \
                    patch.object(design_tools, "_research_price", return_value="price not found"):
                response = app.app.test_client().post(
                    "/design/create", json={"description": private_description})
        finally:
            app.app.logger.removeHandler(handler)
        self.assertEqual(response.status_code, 201)
        self.assertNotIn(private_description, stream.getvalue())


if __name__ == "__main__":
    unittest.main(verbosity=2)
