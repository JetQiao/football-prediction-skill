"""同日无泄漏的 OOF 训练、融合、校准与模型打包。"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Sequence

from ..backtest.metrics import BacktestObservation, evaluate
from ..domain import MarketRole, Outcome, Probability3, ThreeWayOdds
from ..providers.football_data import HistoricalDatasetProfile, HistoricalMatch
from .calibration import TemperatureCalibrator
from .dixon_coles import DixonColesEstimator, DixonColesModel
from .ensemble import LogPoolEnsemble
from .evaluation import PromotionGateReport, evaluate_promotion_gate
from .horizons import ForecastHorizon
from .odds import remove_vig, select_devig_method
from .registry import ModelBundle, ModelMetadata


@dataclass(frozen=True)
class OOFRow:
    date: str
    model_probability: Probability3
    actual: Outcome
    benchmark_odds: ThreeWayOdds | None


def _actual(row: HistoricalMatch) -> Outcome:
    if row.home_goals > row.away_goals:
        return Outcome.HOME
    if row.home_goals < row.away_goals:
        return Outcome.AWAY
    return Outcome.DRAW


def _benchmark_odds(
    row: HistoricalMatch,
    *,
    forecast_horizon: ForecastHorizon = ForecastHorizon.CLOSING,
) -> ThreeWayOdds | None:
    # football-data.co.uk 的历史赔率是收盘盘口，禁止伪装成更早预测时点。
    if forecast_horizon is not ForecastHorizon.CLOSING:
        return None
    if not (row.home_odds and row.draw_odds and row.away_odds):
        return None
    return ThreeWayOdds(
        row.home_odds,
        row.draw_odds,
        row.away_odds,
        f"football-data:{row.odds_source or 'unknown'}",
        row.date,
        MarketRole.BENCHMARK,
    )


def rolling_oof_predictions(
    matches: Sequence[HistoricalMatch],
    *,
    min_train: int = 120,
    window: int = 600,
    refit_every: int = 30,
    forecast_horizon: ForecastHorizon | str = ForecastHorizon.CLOSING,
) -> list[OOFRow]:
    """按比赛日整体留出，确保同一天赛果不会进入同日其他比赛的训练集。"""

    horizon = ForecastHorizon(forecast_horizon)
    ordered = sorted(matches, key=lambda row: (row.date, row.home, row.away))
    by_date: dict[str, list[HistoricalMatch]] = {}
    for row in ordered:
        by_date.setdefault(row.date, []).append(row)

    history: list[HistoricalMatch] = []
    model: DixonColesModel | None = None
    rows_since_refit = refit_every
    output: list[OOFRow] = []
    estimator = DixonColesEstimator()

    for match_date, day_rows in sorted(by_date.items()):
        if len(history) >= min_train:
            if model is None or rows_since_refit >= refit_every:
                model = estimator.fit(history[max(0, len(history) - window) :])
                rows_since_refit = 0
            for current in day_rows:
                output.append(
                    OOFRow(
                        date=match_date,
                        model_probability=model.predict(current.home, current.away).probabilities,
                        actual=_actual(current),
                        benchmark_odds=_benchmark_odds(current, forecast_horizon=horizon),
                    )
                )
        # 关键约束：整天预测完成后，才把当天赛果加入历史。
        history.extend(day_rows)
        rows_since_refit += len(day_rows)
    return output


def _fit_probability_stack(
    rows: Sequence[OOFRow],
    *,
    trained_until: str,
    devig_method: str,
) -> tuple[LogPoolEnsemble | None, TemperatureCalibrator | None]:
    market_rows = [row for row in rows if row.benchmark_odds]
    ensemble = None
    if len(market_rows) >= 30:
        ensemble = LogPoolEnsemble.fit(
            [row.model_probability for row in market_rows],
            [remove_vig(row.benchmark_odds, method=devig_method) for row in market_rows if row.benchmark_odds],
            [row.actual for row in market_rows],
            trained_until=trained_until,
        )
    probabilities = [
        ensemble.transform(
            row.model_probability,
            remove_vig(row.benchmark_odds, method=devig_method) if row.benchmark_odds else None,
        )
        if ensemble
        else row.model_probability
        for row in rows
    ]
    calibrator = (
        TemperatureCalibrator.fit_best(
            probabilities,
            [row.actual for row in rows],
            trained_until=trained_until,
        )
        if len(rows) >= 30
        else None
    )
    return ensemble, calibrator


def _stack_observations(
    rows: Sequence[OOFRow],
    *,
    devig_method: str,
    ensemble: LogPoolEnsemble | None,
    calibrator: TemperatureCalibrator | None,
) -> list[BacktestObservation]:
    observations: list[BacktestObservation] = []
    for row in rows:
        market = remove_vig(row.benchmark_odds, method=devig_method) if row.benchmark_odds else None
        probability = ensemble.transform(row.model_probability, market) if ensemble else row.model_probability
        if calibrator:
            probability = calibrator.transform(probability)
        observations.append(
            BacktestObservation(
                probabilities=probability,
                actual=row.actual,
                offered_odds=row.benchmark_odds,
                value_threshold=10.0,  # 训练验证只比较概率，不模拟同源价格的价值策略。
                devig_method=devig_method,
            )
        )
    return observations


def _evaluate_stack(
    rows: Sequence[OOFRow],
    *,
    devig_method: str,
    ensemble: LogPoolEnsemble | None,
    calibrator: TemperatureCalibrator | None,
):
    return evaluate(
        _stack_observations(
            rows,
            devig_method=devig_method,
            ensemble=ensemble,
            calibrator=calibrator,
        )
    )


def passes_promotion_gate(summary) -> bool:
    """统一模型晋级门槛，训练与历史回放不得各自放宽。"""

    return evaluate_promotion_gate(summary).passed


def _walk_forward_validation(
    rows: Sequence[OOFRow],
    *,
    max_folds: int = 3,
) -> tuple[Any, list[BacktestObservation], list[str], list[dict[str, Any]]]:
    """用多个连续时间窗验证融合与校准，禁止只挑最后一段结果。"""

    if len(rows) < 60:
        raise ValueError("多窗口验证至少需要 60 条 OOF 概率")
    initial_train = max(30, len(rows) // 2)
    remaining = len(rows) - initial_train
    fold_count = max(1, min(max_folds, remaining // 30 or 1))
    boundaries = [
        initial_train + round(remaining * index / fold_count)
        for index in range(fold_count + 1)
    ]
    all_observations: list[BacktestObservation] = []
    validation_dates: list[str] = []
    folds: list[dict[str, Any]] = []
    for fold_index in range(fold_count):
        start, end = boundaries[fold_index], boundaries[fold_index + 1]
        if end <= start:
            continue
        train_rows = rows[:start]
        validation_rows = rows[start:end]
        market_rows = [row for row in train_rows if row.benchmark_odds]
        if len(market_rows) >= 30:
            devig_method, _ = select_devig_method(
                [row.benchmark_odds for row in market_rows if row.benchmark_odds],
                [row.actual for row in market_rows],
            )
        else:
            devig_method = "multiplicative"
        ensemble, calibrator = _fit_probability_stack(
            train_rows,
            trained_until=train_rows[-1].date,
            devig_method=devig_method,
        )
        observations = _stack_observations(
            validation_rows,
            devig_method=devig_method,
            ensemble=ensemble,
            calibrator=calibrator,
        )
        summary = evaluate(observations)
        all_observations.extend(observations)
        validation_dates.extend(row.date for row in validation_rows)
        folds.append(
            {
                "fold": fold_index + 1,
                "train_until": train_rows[-1].date,
                "validation_from": validation_rows[0].date,
                "validation_until": validation_rows[-1].date,
                "matches": summary.matches,
                "brier": summary.brier,
                "baseline_brier": summary.baseline_brier,
                "log_loss": summary.log_loss,
                "baseline_log_loss": summary.baseline_log_loss,
                "rps": summary.rps,
                "baseline_rps": summary.baseline_rps,
                "ece": summary.ece,
                "market_matches": summary.baseline_matches,
                "devig_method": devig_method,
                "calibration_method": calibrator.method if calibrator else "none",
            }
        )
    return evaluate(all_observations), all_observations, validation_dates, folds


def train_model_bundle(
    matches: Sequence[HistoricalMatch],
    *,
    competition: str,
    aliases: Sequence[str] = (),
    until: str | None = None,
    min_train: int = 120,
    window: int = 600,
    refit_every: int = 30,
    version: str | None = None,
    forecast_horizon: ForecastHorizon | str = ForecastHorizon.CLOSING,
    dataset_profile: HistoricalDatasetProfile | None = None,
    validation_folds: int = 3,
) -> ModelBundle:
    horizon = ForecastHorizon(forecast_horizon)
    if until:
        selected = [row for row in matches if row.date <= until]
    else:
        selected = list(matches)
    if len(selected) < min_train + 30:
        raise ValueError(f"训练至少需要 {min_train + 30} 场比赛")

    trained_until = max(row.date for row in selected)
    oof = rolling_oof_predictions(
        selected,
        min_train=min_train,
        window=window,
        refit_every=refit_every,
        forecast_horizon=horizon,
    )
    if len(oof) < 60:
        raise ValueError("可用样本外预测不足 60 场，无法可靠训练融合与校准")

    final_market_rows = [row for row in oof if row.benchmark_odds]
    if len(final_market_rows) >= 30:
        devig_method, devig_scores = select_devig_method(
            [row.benchmark_odds for row in final_market_rows if row.benchmark_odds],
            [row.actual for row in final_market_rows],
        )
    else:
        devig_method, devig_scores = "multiplicative", {}

    validation, validation_observations, validation_dates, folds = _walk_forward_validation(
        oof,
        max_folds=validation_folds,
    )
    gate: PromotionGateReport = evaluate_promotion_gate(
        validation,
        observations=validation_observations,
        dates=validation_dates,
    )
    validated = gate.passed

    # 验证完成后用全部 OOF 概率重训生产融合器与校准器。
    final_ensemble, final_calibrator = _fit_probability_stack(
        oof,
        trained_until=trained_until,
        devig_method=devig_method,
    )
    final_model = DixonColesEstimator().fit(selected[-window:])

    if not version:
        digest = hashlib.sha256(
            f"{competition}|{horizon.value}|{trained_until}|{len(selected)}|{devig_method}".encode()
        ).hexdigest()[:8]
        version = f"{competition}-{horizon.value}-{trained_until}-{digest}"

    validation_payload = {
        "from": validation_dates[0],
        "until": validation_dates[-1],
        "matches": validation.matches,
        "market_matches": validation.baseline_matches,
        "brier": validation.brier,
        "baseline_brier": validation.baseline_brier,
        "log_loss": validation.log_loss,
        "baseline_log_loss": validation.baseline_log_loss,
        "rps": validation.rps,
        "baseline_rps": validation.baseline_rps,
        "ece": validation.ece,
        "calibration_slope": validation.calibration_slope,
        "calibration_intercept": validation.calibration_intercept,
        "market_weight": final_ensemble.market_weight if final_ensemble else 0.0,
        "gate_passed": validated,
        "gate": gate.to_dict(),
        "folds": folds,
        "devig_scores": {key: round(value, 8) for key, value in devig_scores.items()},
        "calibration_method": final_calibrator.method if final_calibrator else "none",
        "feature_contract": {
            "schema_version": "2.0",
            "required": ["date", "home", "away", "home_goals", "away_goals"],
            "optional": [
                "division",
                "kickoff_time",
                "closing_three_way_odds",
                "rest_days",
                "matches_last_14",
            ],
        },
        "reference_market_contract": (
            "football-data closing odds"
            if horizon is ForecastHorizon.CLOSING
            else "unavailable: closing odds excluded from non-closing horizon"
        ),
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
    }
    if dataset_profile:
        validation_payload["dataset"] = dataset_profile.to_dict()

    metadata = ModelMetadata(
        version=version,
        competition=competition,
        aliases=tuple(aliases),
        trained_until=trained_until,
        sample_size=len(selected),
        calibration_status="validated" if validated else "provisional",
        calibration_sample_size=len(oof),
        devig_method=devig_method,
        promoted=False,
        validation=validation_payload,
        forecast_horizon=horizon.value,
        model_family="hierarchical-dixon-coles+market-log-pool",
        feature_schema_version="2.0",
    )
    return ModelBundle(metadata, final_model, final_calibrator, final_ensemble)
