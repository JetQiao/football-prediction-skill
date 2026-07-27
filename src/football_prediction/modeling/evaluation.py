"""模型晋级协议：完整性、点估计与按比赛日配对自助法证据。"""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import asdict, dataclass
from typing import Sequence

import numpy as np

from ..backtest.metrics import BacktestObservation
from ..domain import BacktestSummary, Outcome, Probability3
from .odds import remove_vig


@dataclass(frozen=True)
class GateCheck:
    key: str
    label: str
    passed: bool
    actual: str
    required: str
    reason: str


@dataclass(frozen=True)
class PromotionGateReport:
    passed: bool
    checks: tuple[GateCheck, ...]
    bootstrap: dict[str, dict[str, float]]

    def to_dict(self) -> dict:
        return asdict(self)


def evaluate_promotion_gate(
    summary: BacktestSummary,
    *,
    observations: Sequence[BacktestObservation] = (),
    dates: Sequence[str] = (),
) -> PromotionGateReport:
    checks: list[GateCheck] = []

    def add(
        key: str,
        label: str,
        passed: bool,
        actual: str,
        required: str,
        reason: str,
    ) -> None:
        checks.append(GateCheck(key, label, passed, actual, required, reason))

    add(
        "validation_samples",
        "样本外验证",
        summary.matches >= 90,
        f"{summary.matches} 场",
        "至少 90 场",
        "验证样本过少时，概率指标和校准误差不稳定",
    )
    required_market = max(60, math.ceil(summary.matches * 0.8))
    add(
        "market_coverage",
        "市场基线覆盖",
        summary.baseline_matches >= required_market,
        f"{summary.baseline_matches}/{summary.matches}",
        f"至少 {required_market} 场",
        "必须在绝大多数验证比赛上与同一市场基线配对比较",
    )

    baselines_ready = all(
        value is not None
        for value in (summary.baseline_brier, summary.baseline_log_loss, summary.baseline_rps)
    )
    add(
        "market_baseline",
        "市场基线",
        baselines_ready,
        "完整" if baselines_ready else "缺失",
        "Brier / Log-loss / RPS 均可计算",
        "没有市场基线时禁止声明模型已验证",
    )
    if baselines_ready:
        assert summary.baseline_brier is not None
        assert summary.baseline_log_loss is not None
        assert summary.baseline_rps is not None
        add(
            "brier",
            "Brier",
            summary.brier <= summary.baseline_brier * 0.995,
            f"{summary.brier:.4f} / {summary.baseline_brier:.4f}",
            "至少优于基线 0.5%",
            "完整概率分布必须实质优于市场",
        )
        add(
            "log_loss",
            "Log-loss",
            summary.log_loss <= summary.baseline_log_loss * 1.002,
            f"{summary.log_loss:.4f} / {summary.baseline_log_loss:.4f}",
            "不得差于基线 0.2%",
            "避免模型在错误结果上过度自信",
        )
        add(
            "rps",
            "RPS",
            summary.rps <= summary.baseline_rps * 1.002,
            f"{summary.rps:.4f} / {summary.baseline_rps:.4f}",
            "不得差于基线 0.2%",
            "保持胜平负有序概率质量",
        )
    else:
        for key, label, actual, reason in (
            ("brier", "Brier", summary.brier, "无法与市场 Brier 比较"),
            ("log_loss", "Log-loss", summary.log_loss, "无法与市场 Log-loss 比较"),
            ("rps", "RPS", summary.rps, "无法与市场 RPS 比较"),
        ):
            add(key, label, False, f"{actual:.4f} / —", "需要市场基线", reason)
    add(
        "ece",
        "ECE",
        summary.ece <= 0.03,
        f"{summary.ece:.4f}",
        "≤ 0.0300",
        "概率置信度必须与真实频率一致",
    )

    bootstrap = (
        paired_bootstrap(observations, dates)
        if observations and len(observations) == len(dates)
        else {}
    )
    if bootstrap and summary.baseline_matches >= 90:
        brier_probability = bootstrap["brier"]["probability_better"]
        add(
            "brier_stability",
            "Brier 稳定性",
            brier_probability >= 0.8,
            f"{brier_probability:.1%}",
            "按比赛日重采样后优于市场概率 ≥ 80%",
            "防止单一赛段的偶然波动触发晋级",
        )

    return PromotionGateReport(
        passed=all(check.passed for check in checks),
        checks=tuple(checks),
        bootstrap=bootstrap,
    )


def paired_bootstrap(
    observations: Sequence[BacktestObservation],
    dates: Sequence[str],
    *,
    samples: int = 1000,
    seed: int = 202607,
) -> dict[str, dict[str, float]]:
    """按比赛日成组重采样，保留同日比赛的相关性。"""

    grouped: dict[str, list[tuple[float, float, float]]] = defaultdict(list)
    for row, match_date in zip(observations, dates, strict=True):
        if row.offered_odds is None:
            continue
        baseline = remove_vig(row.offered_odds, method=row.devig_method)
        grouped[match_date].append(
            (
                _brier(row.probabilities, row.actual) - _brier(baseline, row.actual),
                _log_loss(row.probabilities, row.actual) - _log_loss(baseline, row.actual),
                _rps(row.probabilities, row.actual) - _rps(baseline, row.actual),
            )
        )
    blocks = tuple(grouped.values())
    if len(blocks) < 10:
        return {}
    rng = np.random.default_rng(seed)
    values = np.empty((samples, 3), dtype=float)
    for index in range(samples):
        selected = rng.integers(0, len(blocks), size=len(blocks))
        rows = [loss for block_index in selected for loss in blocks[block_index]]
        values[index] = np.asarray(rows, dtype=float).mean(axis=0)
    result: dict[str, dict[str, float]] = {}
    for metric_index, metric in enumerate(("brier", "log_loss", "rps")):
        column = values[:, metric_index]
        result[metric] = {
            "mean_delta": float(column.mean()),
            "low_90": float(np.quantile(column, 0.05)),
            "high_90": float(np.quantile(column, 0.95)),
            "probability_better": float(np.mean(column < 0)),
        }
    return result


def _actual_vector(actual: Outcome) -> tuple[float, float, float]:
    return tuple(1.0 if outcome == actual else 0.0 for outcome in Outcome)


def _brier(probabilities: Probability3, actual: Outcome) -> float:
    return sum(
        (probability - observed) ** 2
        for probability, observed in zip(
            probabilities.vector(),
            _actual_vector(actual),
            strict=True,
        )
    ) / 3


def _log_loss(probabilities: Probability3, actual: Outcome) -> float:
    return -math.log(max(1e-12, probabilities.get(actual)))


def _rps(probabilities: Probability3, actual: Outcome) -> float:
    predicted = probabilities.vector()
    observed = _actual_vector(actual)
    return (
        (predicted[0] - observed[0]) ** 2
        + (predicted[0] + predicted[1] - observed[0] - observed[1]) ** 2
    ) / 2
