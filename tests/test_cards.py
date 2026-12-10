import unittest

import app


class CardShapeTests(unittest.TestCase):
    def test_chart_can_carry_unit_and_source(self):
        card = app.Card(
            type="bars",
            title="Headset share",
            labels=["Quest 3", "Quest 2", "Quest 3S"],
            values=[30, 26, 11],
            unit="%",
            source="Steam Hardware Survey, September 2026",
        )

        self.assertEqual(card.unit, "%")
        self.assertEqual(card.source, "Steam Hardware Survey, September 2026")
        self.assertEqual(len(card.labels), len(card.values))

    def test_unit_and_source_are_optional(self):
        card = app.Card(type="text", body="A short note.")

        self.assertIsNone(card.unit)
        self.assertIsNone(card.source)


if __name__ == "__main__":
    unittest.main()
