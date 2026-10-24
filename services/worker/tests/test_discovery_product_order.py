import unittest

from app.discovery.archive import expand_products, observation_time, recent_products


class ObservationOrderTests(unittest.TestCase):
    def test_special_sector_number_does_not_replace_later_observations(self):
        # Sector 1751's actual MAST date range is in January 2026.
        special = {'sequence_number': 1751, 't_min': 61055.256989421294, 't_max': 61062.48637756945}
        later = [{'sequence_number': sector, 't_min': 61070 + (sector - 100) * 27,
                  't_max': 61096 + (sector - 100) * 27} for sector in range(100, 109)]
        selected = recent_products(later + [special], 8)
        self.assertEqual([p['sequence_number'] for p in selected], list(range(101, 109)))
        # Special observations are still eligible when they really are recent.
        self.assertIn(special, recent_products([special, {'sequence_number': 8, 't_max': 58540}], 1))

    def test_explicit_special_reference_and_product_version_are_preserved(self):
        requested = {'sequence_number': 1751, 't_max': 61062, 'dataURL': 'requested-version'}
        available = [{'sequence_number': 1751, 't_max': 61062, 'dataURL': 'other-version'},
                     *({'sequence_number': sector, 't_max': 61070 + sector} for sector in range(100, 109))]
        selected, coverage = expand_products([requested], available)
        self.assertEqual([p['sequence_number'] for p in selected], [*range(101, 109), 1751])
        self.assertEqual(selected[-1], requested)
        self.assertEqual(coverage['omitted_sectors'], [100])
        self.assertEqual(coverage['undated_sectors'], [])

    def test_missing_dates_are_disclosed_with_deterministic_fallback(self):
        products = [{'sequence_number': sector} for sector in range(1, 5)]
        selected, coverage = expand_products([], products, 2)
        self.assertEqual([p['sequence_number'] for p in selected], [3, 4])
        self.assertEqual(coverage['undated_sectors'], [1, 2, 3, 4])
        dated = {'sequence_number': 1, 't_max': 60000}
        self.assertEqual(recent_products([dated, {'sequence_number': 1751}], 1), [dated])

    def test_invalid_end_date_uses_start_without_accepting_nonfinite_values(self):
        for value in (None, 'invalid', True, float('nan'), float('inf'), -1):
            self.assertEqual(observation_time({'t_max': value, 't_min': '61000.5'}), 61000.5)
        self.assertIsNone(observation_time({'t_min': False, 't_max': float('nan')}))
        for limit in (0, -1, True, 1.5):
            with self.assertRaises(ValueError):
                recent_products([], limit)


if __name__ == '__main__':
    unittest.main()
