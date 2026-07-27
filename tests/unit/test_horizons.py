import unittest

from football_prediction.modeling.horizons import ForecastHorizon, infer_forecast_horizon
from football_prediction.modeling.training import rolling_oof_predictions
from football_prediction.providers.football_data import HistoricalMatch


class ForecastHorizonTests(unittest.TestCase):
    def test_infers_nearest_standard_forecast_horizon(self):
        kickoff = "2026-08-10T20:00:00+08:00"
        cases = (
            ("2026-08-09T00:00:00+08:00", ForecastHorizon.T24H),
            ("2026-08-10T12:00:00+08:00", ForecastHorizon.T6H),
            ("2026-08-10T18:30:00+08:00", ForecastHorizon.T90M),
            ("2026-08-10T19:40:00+08:00", ForecastHorizon.CLOSING),
        )
        for as_of, expected in cases:
            with self.subTest(as_of=as_of):
                self.assertEqual(
                    infer_forecast_horizon(as_of, kickoff, business_date="2026-08-10"),
                    expected,
                )

    def test_non_closing_training_never_uses_closing_odds(self):
        matches = [
            HistoricalMatch(
                date=f"2026-01-{index // 5 + 1:02d}",
                home="A",
                away="B",
                home_goals=1,
                away_goals=0,
                result="H",
                home_odds=2.0,
                draw_odds=3.2,
                away_odds=4.0,
                odds_source="AvgC",
            )
            for index in range(125)
        ]
        rows = rolling_oof_predictions(
            matches,
            min_train=120,
            refit_every=100,
            forecast_horizon=ForecastHorizon.T24H,
        )
        self.assertTrue(rows)
        self.assertTrue(all(row.benchmark_odds is None for row in rows))


if __name__ == "__main__":
    unittest.main()
