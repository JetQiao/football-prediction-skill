import tempfile
import unittest
from pathlib import Path

from football_prediction.providers.football_data import FootballDataProvider


class FootballDataTests(unittest.TestCase):
    def test_recent_data_prefers_market_average_over_stale_pinnacle(self):
        row = {"AvgCH": "2.0", "AvgCD": "3.4", "AvgCA": "3.8", "PSCH": "1.8", "PSCD": "3.5", "PSCA": "4.2"}
        odds = FootballDataProvider._odds(row, "2026-01-01")
        self.assertEqual(odds[:3], (2.0, 3.4, 3.8))
        self.assertEqual(odds[3], "AvgC")

    def test_read_many_builds_profile_and_prefers_duplicate_with_odds(self):
        header = "Div,Date,Time,HomeTeam,AwayTeam,FTHG,FTAG,FTR,AvgCH,AvgCD,AvgCA\n"
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            first = root / "E0_2425.csv"
            second = root / "E0_2526.csv"
            first.write_text(
                header
                + "E0,10/08/2024,15:00,Alpha,Beta,2,1,H,,,\n"
                + "E0,11/08/2024,15:00,Gamma,Delta,0,0,D,2.1,3.2,3.7\n",
                encoding="utf-8",
            )
            second.write_text(
                header
                + "E0,10/08/2024,15:00,Alpha,Beta,2,1,H,1.9,3.4,4.1\n"
                + "E0,10/08/2025,15:00,Beta,Alpha,1,3,A,2.5,3.3,2.8\n",
                encoding="utf-8",
            )

            dataset = FootballDataProvider().read_many((first, second))

        self.assertEqual(len(dataset.matches), 3)
        self.assertEqual(dataset.profile.raw_rows, 4)
        self.assertEqual(dataset.profile.duplicates_removed, 1)
        self.assertEqual(dataset.profile.divisions, ("E0",))
        self.assertEqual(dataset.profile.odds_rows, 3)
        duplicate = next(row for row in dataset.matches if row.home == "Alpha")
        self.assertEqual(duplicate.home_odds, 1.9)

    def test_read_many_rejects_conflicting_duplicate_results(self):
        header = "Div,Date,HomeTeam,AwayTeam,FTHG,FTAG,FTR\n"
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            first = root / "first.csv"
            second = root / "second.csv"
            first.write_text(
                header + "E0,10/08/2024,Alpha,Beta,2,1,H\n",
                encoding="utf-8",
            )
            second.write_text(
                header + "E0,10/08/2024,Alpha,Beta,0,1,A\n",
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "冲突赛果"):
                FootballDataProvider().read_many((first, second))


if __name__ == "__main__":
    unittest.main()
