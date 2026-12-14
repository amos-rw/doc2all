"""The threat model (docs/threat-model/threat-model.json) stays sound: every threat keeps a requirement in the report,
a design row and its tests, and the generated summary is up to date. Method: Usman and Niaz (2018)."""
from django.core.management import call_command
from django.test import SimpleTestCase

from core import threat_model as tm
from core.management.commands.check_threat_model import markdown


class ThreatModelTests(SimpleTestCase):
    def test_every_link_is_real(self):
        self.assertEqual(tm.problems(), [])

    def test_every_threat_is_handled_in_requirements_and_design(self):
        numbers = tm.coverage()
        self.assertEqual(numbers["requirements"]["percent"], 100.0)
        self.assertEqual(numbers["design"]["percent"], 100.0)

    def test_only_threats_waiting_for_later_steps_have_no_test(self):
        untested = [t for t in tm.load()["threats"] if not t["tests"]]
        self.assertTrue(all(t["status"] == "planned" and t.get("open") for t in untested), [t["id"] for t in untested])

    def test_the_summary_is_up_to_date(self):
        model = tm.load()
        written = (tm.MODEL.parent / "README.md").read_text(encoding="utf-8")
        self.assertEqual(written, markdown(model, tm.coverage(model)), "Run: python manage.py check_threat_model --write")

    def test_the_command_passes(self):
        call_command("check_threat_model", stdout=open("nul" if __import__("os").name == "nt" else "/dev/null", "w"))
