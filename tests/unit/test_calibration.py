import tempfile
import unittest
from pathlib import Path

from football_prediction.domain import Outcome, Probability3
from football_prediction.modeling.calibration import TemperatureCalibrator


class CalibrationTests(unittest.TestCase):
    def test_fit_best_selects_supported_method_and_round_trips(self):
        probabilities = [
            Probability3.normalized((0.58, 0.24, 0.18))
            if index % 3 == 0
            else Probability3.normalized((0.30, 0.42, 0.28))
            if index % 3 == 1
            else Probability3.normalized((0.23, 0.25, 0.52))
            for index in range(120)
        ]
        outcomes = [
            (Outcome.HOME, Outcome.DRAW, Outcome.AWAY)[index % 3]
            for index in range(120)
        ]
        calibrator = TemperatureCalibrator.fit_best(
            probabilities,
            outcomes,
            trained_until="2026-05-31",
        )

        self.assertIn(calibrator.method, {"identity", "temperature", "temperature_bias"})
        self.assertIsNotNone(calibrator.validation_log_loss)
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "calibrator.json"
            calibrator.save(path)
            loaded = TemperatureCalibrator.load(path)
        self.assertEqual(loaded.method, calibrator.method)
        self.assertEqual(loaded.biases, calibrator.biases)
        self.assertAlmostEqual(sum(loaded.transform(probabilities[0]).vector()), 1.0)


if __name__ == "__main__":
    unittest.main()
