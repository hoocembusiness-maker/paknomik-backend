from django.core.exceptions import ValidationError
from django.test import TestCase

from user.models import ScoreConfig


class ScoreConfigTests(TestCase):
    def test_default_weight_profiles_total_100_and_respect_bounds(self):
        config = ScoreConfig()

        config.full_clean()

        for weights in (config.launch_weights, config.maturity_weights):
            self.assertEqual(sum(weights.values()), 100)
            self.assertTrue(all(5 <= weight <= 35 for weight in weights.values()))

    def test_configuration_versions_increment_and_keep_history(self):
        first = ScoreConfig.objects.create()
        second = ScoreConfig.objects.create(mode=ScoreConfig.Mode.SHADOW)

        self.assertEqual((first.version, second.version), (1, 2))
        self.assertEqual(ScoreConfig.objects.count(), 2)

    def test_missing_maturity_threshold_is_allowed_for_launch_profile(self):
        config = ScoreConfig(maturity_threshold_orders_90d=None)

        config.full_clean()

    def test_invalid_weights_are_rejected(self):
        config = ScoreConfig(
            launch_weights={
                "catalog": 36,
                "responsivity": 20,
                "commercial": 20,
                "profile": 15,
                "presence": 9,
            }
        )

        with self.assertRaises(ValidationError):
            config.full_clean()

    def test_catalog_field_weights_must_total_100(self):
        config = ScoreConfig(catalog_field_weights={"name": 100})

        with self.assertRaises(ValidationError):
            config.full_clean()
