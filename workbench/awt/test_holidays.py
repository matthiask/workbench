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
