import unittest

from app.selection import SelectOption, choose_option


class ChooseOptionTests(unittest.TestCase):
    def test_verified_identifier_never_falls_back_to_another_site_or_equipment(self):
        self.assertIsNone(choose_option([SelectOption("12", "Cecilia")], preferred_id="34", labels=["Cecilia"]))

    def test_prefers_exact_identifier(self) -> None:
        choice = choose_option(
            [SelectOption("12", "Luke"), SelectOption("34", "Cecilia")],
            preferred_id="34",
            labels=["Luke"],
        )
        self.assertEqual(choice, SelectOption("34", "Cecilia"))

    def test_selects_only_available_option(self) -> None:
        choice = choose_option(
            [SelectOption("", "none"), SelectOption("12", "MicroObservatory")],
            preferred_id=None,
            labels=[],
        )
        self.assertEqual(choice, SelectOption("12", "MicroObservatory"))

    def test_matches_telescope_name(self) -> None:
        choice = choose_option(
            [SelectOption("12", "MicroObservatory (Cecilia)"), SelectOption("34", "Luke")],
            preferred_id=None,
            labels=["Cecilia"],
        )
        self.assertEqual(choice, SelectOption("12", "MicroObservatory (Cecilia)"))

    def test_rejects_ambiguous_matches(self) -> None:
        choice = choose_option(
            [SelectOption("12", "MicroObservatory North"), SelectOption("34", "MicroObservatory South")],
            preferred_id=None,
            labels=["MicroObservatory"],
        )
        self.assertIsNone(choice)


if __name__ == "__main__":
    unittest.main()
