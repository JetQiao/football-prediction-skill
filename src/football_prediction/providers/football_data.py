"""football-data.co.uk 历史数据读取器。"""

from __future__ import annotations

import csv
import io
import urllib.error
import urllib.request
from collections import Counter
from dataclasses import asdict, dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Iterable

from .base import USER_AGENT, ProviderError


@dataclass(frozen=True)
class HistoricalMatch:
    date: str
    home: str
    away: str
    home_goals: int
    away_goals: int
    result: str
    home_odds: float | None = None
    draw_odds: float | None = None
    away_odds: float | None = None
    odds_source: str | None = None
    division: str = ""
    kickoff_time: str = ""
    source_file: str = ""


@dataclass(frozen=True)
class HistoricalDatasetProfile:
    """训练数据的可审计画像，禁止在模型层静默吞掉数据问题。"""

    files: tuple[str, ...]
    rows: int
    raw_rows: int
    duplicates_removed: int
    date_from: str
    date_until: str
    seasons: tuple[str, ...]
    divisions: tuple[str, ...]
    teams: int
    odds_rows: int
    odds_coverage: float
    odds_sources: tuple[dict[str, str | int], ...]
    warnings: tuple[str, ...] = ()

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class HistoricalDataset:
    matches: tuple[HistoricalMatch, ...]
    profile: HistoricalDatasetProfile


class FootballDataProvider:
    def __init__(self, timeout: float = 30) -> None:
        self.timeout = timeout

    def download(self, url: str, target: Path) -> Path:
        request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                content = response.read()
        except (urllib.error.URLError, TimeoutError) as exc:
            raise ProviderError(f"football-data.co.uk 下载失败：{exc}") from exc
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
        return target

    def read(self, path: Path) -> list[HistoricalMatch]:
        content = path.read_bytes().decode("utf-8-sig", errors="replace")
        return [
            replace(row, source_file=str(path))
            for row in self.parse(content)
        ]

    def read_many(self, paths: Iterable[Path]) -> HistoricalDataset:
        """合并同一联赛的多赛季 CSV，并按比赛身份去重。"""

        resolved = tuple(dict.fromkeys(Path(path).expanduser().resolve() for path in paths))
        if not resolved:
            raise ValueError("至少需要一个 football-data.co.uk CSV 文件")

        raw: list[HistoricalMatch] = []
        for path in resolved:
            if not path.is_file():
                raise ValueError(f"历史 CSV 不存在：{path}")
            raw.extend(self.read(path))
        if not raw:
            raise ValueError("历史 CSV 中没有可用的已完赛比赛")

        deduplicated: dict[tuple[str, str, str], HistoricalMatch] = {}
        conflicts: list[str] = []
        for row in raw:
            key = (row.date, row.home.casefold(), row.away.casefold())
            current = deduplicated.get(key)
            if current is None:
                deduplicated[key] = row
                continue
            if (current.home_goals, current.away_goals) != (row.home_goals, row.away_goals):
                conflicts.append(f"{row.date} {row.home} vs {row.away}")
                continue
            # 重复行优先保留带完整赔率的数据。
            if current.home_odds is None and row.home_odds is not None:
                deduplicated[key] = row
        if conflicts:
            sample = "、".join(conflicts[:3])
            raise ValueError(f"合并数据存在冲突赛果：{sample}")

        matches = tuple(sorted(deduplicated.values(), key=lambda row: (row.date, row.home, row.away)))
        divisions = tuple(sorted({row.division for row in matches if row.division}))
        odds_sources = Counter(row.odds_source or "missing" for row in matches)
        odds_rows = sum(
            row.home_odds is not None
            and row.draw_odds is not None
            and row.away_odds is not None
            for row in matches
        )
        warnings: list[str] = []
        if len(divisions) > 1:
            warnings.append(f"检测到多个联赛代码：{', '.join(divisions)}")
        if len(matches) < 760:
            warnings.append(f"仅有 {len(matches)} 场，稳健训练建议至少两个完整赛季")
        odds_coverage = odds_rows / len(matches)
        if odds_coverage < 0.8:
            warnings.append(f"胜平负赔率覆盖率仅 {odds_coverage:.1%}，无法可靠比较市场基线")
        seasons = tuple(sorted({_season_label(row.date) for row in matches}))
        if len(seasons) < 3:
            warnings.append(f"仅覆盖 {len(seasons)} 个赛季，跨赛季稳定性证据不足")

        profile = HistoricalDatasetProfile(
            files=tuple(str(path) for path in resolved),
            rows=len(matches),
            raw_rows=len(raw),
            duplicates_removed=len(raw) - len(matches),
            date_from=matches[0].date,
            date_until=matches[-1].date,
            seasons=seasons,
            divisions=divisions,
            teams=len({row.home for row in matches} | {row.away for row in matches}),
            odds_rows=odds_rows,
            odds_coverage=odds_coverage,
            odds_sources=tuple(
                {"source": source, "matches": count}
                for source, count in sorted(odds_sources.items())
            ),
            warnings=tuple(warnings),
        )
        return HistoricalDataset(matches, profile)

    @staticmethod
    def parse(content: str) -> list[HistoricalMatch]:
        result: list[HistoricalMatch] = []
        for row in csv.DictReader(io.StringIO(content)):
            if not row.get("HomeTeam") or row.get("FTHG") in (None, ""):
                continue
            day = FootballDataProvider._date(row.get("Date", ""))
            odds = FootballDataProvider._odds(row, day)
            result.append(
                HistoricalMatch(
                    date=day,
                    home=row["HomeTeam"],
                    away=row["AwayTeam"],
                    home_goals=int(row["FTHG"]),
                    away_goals=int(row["FTAG"]),
                    result=row.get("FTR")
                    or (
                        "H"
                        if int(row["FTHG"]) > int(row["FTAG"])
                        else "A"
                        if int(row["FTHG"]) < int(row["FTAG"])
                        else "D"
                    ),
                    home_odds=odds[0],
                    draw_odds=odds[1],
                    away_odds=odds[2],
                    odds_source=odds[3],
                    division=(row.get("Div") or "").strip(),
                    kickoff_time=(row.get("Time") or "").strip(),
                )
            )
        return result

    @staticmethod
    def _date(value: str) -> str:
        for pattern in ("%d/%m/%Y", "%d/%m/%y", "%Y-%m-%d"):
            try:
                return datetime.strptime(value, pattern).date().isoformat()
            except ValueError:
                continue
        return value

    @staticmethod
    def _odds(row: dict[str, str], match_date: str) -> tuple[float | None, float | None, float | None, str | None]:
        # 2025-07 后 football-data.co.uk 明确提示 Pinnacle 数据可能系统性滞后，
        # 因此新数据优先市场平均收盘；早期数据仍优先 Pinnacle 收盘。
        recent = bool(match_date and match_date >= "2025-07-01")
        prefixes = ("AvgC", "MaxC", "PSC", "B365C", "PS", "B365") if recent else ("PSC", "AvgC", "B365C", "PS", "B365")
        for prefix in prefixes:
            keys = (f"{prefix}H", f"{prefix}D", f"{prefix}A")
            if all(row.get(key) not in (None, "") for key in keys):
                values = tuple(float(row[key]) for key in keys)
                return values[0], values[1], values[2], prefix
        return None, None, None, None


def _season_label(value: str) -> str:
    day = datetime.fromisoformat(value).date()
    start = day.year if day.month >= 7 else day.year - 1
    return f"{start}/{str(start + 1)[-2:]}"
