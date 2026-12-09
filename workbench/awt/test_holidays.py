import datetime as dt

from django.test import SimpleTestCase

from workbench.awt.holidays import get_zurich_holidays


class HolidaysTest(SimpleTestCase):
    def test_sechselaeuten(self):
        """Sechseläuten is the third Monday of April, a week later on Easter
        Monday and a week earlier in Holy Week"""

        def sechselaeuten(year):
            [day] = [
                day
                for day, (name, _) in get_zurich_holidays(year).items()
                if name == "Sechseläuten"
            ]
            return day

        self.assertEqual(sechselaeuten(2026), dt.date(2026, 4, 20))
        self.assertEqual(sechselaeuten(2025), dt.date(2025, 4, 28))
        self.assertEqual(sechselaeuten(2011), dt.date(2011, 4, 11))
        self.assertEqual(sechselaeuten(2019), dt.date(2019, 4, 8))
        self.assertEqual(sechselaeuten(2030), dt.date(2030, 4, 8))

    def test_knabenschiessen(self):
        """Knabenschiessen is the Monday after the second Sunday of September,
        also when September starts on a Sunday"""

        def knabenschiessen(year):
            [day] = [
                day
                for day, (name, _) in get_zurich_holidays(year).items()
                if name == "Knabenschiessen"
            ]
            return day

        self.assertEqual(knabenschiessen(2023), dt.date(2023, 9, 11))
        self.assertEqual(knabenschiessen(2025), dt.date(2025, 9, 15))
        self.assertEqual(knabenschiessen(2024), dt.date(2024, 9, 9))
        self.assertEqual(knabenschiessen(2030), dt.date(2030, 9, 9))
