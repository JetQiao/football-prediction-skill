"""多分类温度校准；训练时仅允许使用预测时点之前的数据。"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

import numpy as np
from scipy.optimize import minimize, minimize_scalar

from ..domain import Outcome, Probability3


@dataclass(frozen=True)
class TemperatureCalibrator:
    """自动选择的多分类校准器。

    保留原类名以兼容 v0.5 模型；v0.6 可在恒等、温度和带偏置温度缩放中
    使用内部时间留出自动选择。
    """

    temperature: float = 1.0
    trained_until: str | None = None
    method: str = "temperature"
    biases: tuple[float, float, float] = (0.0, 0.0, 0.0)
    validation_log_loss: float | None = None

    def transform(self, probabilities: Probability3) -> Probability3:
        if self.method == "identity":
            return probabilities
        logits = (
            np.log(np.clip(np.asarray(probabilities.vector()), 1e-12, 1))
            / self.temperature
            + np.asarray(self.biases)
        )
        logits -= np.max(logits)
        values = np.exp(logits)
        return Probability3.normalized(values / values.sum())

    @classmethod
    def fit(
        cls,
        probabilities: Sequence[Probability3],
        outcomes: Sequence[Outcome],
        *,
        trained_until: str | None = None,
        method: str = "temperature",
    ) -> "TemperatureCalibrator":
        if len(probabilities) != len(outcomes) or len(probabilities) < 30:
            raise ValueError("温度校准至少需要 30 条概率与彩果")
        matrix = np.asarray([row.vector() for row in probabilities], dtype=float)
        labels = np.asarray([{Outcome.HOME: 0, Outcome.DRAW: 1, Outcome.AWAY: 2}[row] for row in outcomes])

        if method == "identity":
            return cls(1.0, trained_until, method="identity")

        def loss(temperature: float) -> float:
            return _log_loss(matrix, labels, temperature=temperature)

        if method == "temperature_bias":
            def biased_loss(params: np.ndarray) -> float:
                temperature = float(np.exp(params[0]))
                raw_biases = params[1:4]
                biases = raw_biases - raw_biases.mean()
                # 小样本校准必须收缩，避免把某一阶段赛果偏差固化到生产。
                penalty = 0.015 * float(np.sum(biases**2))
                return _log_loss(matrix, labels, temperature=temperature, biases=biases) + penalty

            result = minimize(
                biased_loss,
                np.asarray([0.0, 0.0, 0.0, 0.0]),
                method="L-BFGS-B",
                bounds=(
                    (float(np.log(0.35)), float(np.log(3.0))),
                    (-0.5, 0.5),
                    (-0.5, 0.5),
                    (-0.5, 0.5),
                ),
            )
            if not result.success:
                raise RuntimeError(f"带偏置温度校准失败：{result.message}")
            biases = np.asarray(result.x[1:4])
            biases -= biases.mean()
            return cls(
                float(np.exp(result.x[0])),
                trained_until,
                method=method,
                biases=tuple(float(value) for value in biases),
            )
        if method != "temperature":
            raise ValueError(f"未知校准方法：{method}")

        result = minimize_scalar(loss, bounds=(0.35, 3.0), method="bounded")
        return cls(float(result.x), trained_until, method=method)

    @classmethod
    def fit_best(
        cls,
        probabilities: Sequence[Probability3],
        outcomes: Sequence[Outcome],
        *,
        trained_until: str | None = None,
    ) -> "TemperatureCalibrator":
        """用内部时间留出选择校准器，再用全部输入重拟合选中方法。"""

        if len(probabilities) != len(outcomes) or len(probabilities) < 30:
            raise ValueError("校准器选择至少需要 30 条概率与彩果")
        if len(probabilities) < 60:
            return cls.fit(probabilities, outcomes, trained_until=trained_until)

        split = max(30, int(len(probabilities) * 0.75))
        train_probabilities = probabilities[:split]
        train_outcomes = outcomes[:split]
        validation_probabilities = probabilities[split:]
        validation_outcomes = outcomes[split:]
        methods = ["identity", "temperature"]
        if len(probabilities) >= 120:
            methods.append("temperature_bias")

        scores: list[tuple[float, int, str]] = []
        for complexity, method in enumerate(methods):
            calibrator = cls.fit(
                train_probabilities,
                train_outcomes,
                trained_until=trained_until,
                method=method,
            )
            score = _probability_log_loss(
                [calibrator.transform(row) for row in validation_probabilities],
                validation_outcomes,
            )
            scores.append((score, complexity, method))
        best_score = min(row[0] for row in scores)
        # 近似持平时选择更简单的方法，减少校准漂移。
        selected = min(
            (row for row in scores if row[0] <= best_score + 0.001),
            key=lambda row: row[1],
        )
        fitted = cls.fit(
            probabilities,
            outcomes,
            trained_until=trained_until,
            method=selected[2],
        )
        return cls(
            fitted.temperature,
            fitted.trained_until,
            fitted.method,
            fitted.biases,
            selected[0],
        )

    def save(self, path: Path) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(
                {
                    "temperature": self.temperature,
                    "trained_until": self.trained_until,
                    "method": self.method,
                    "biases": self.biases,
                    "validation_log_loss": self.validation_log_loss,
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        return path

    @classmethod
    def load(cls, path: Path) -> "TemperatureCalibrator":
        payload = json.loads(path.read_text(encoding="utf-8"))
        return cls(
            float(payload["temperature"]),
            payload.get("trained_until"),
            payload.get("method", "temperature"),
            tuple(float(value) for value in payload.get("biases", (0.0, 0.0, 0.0))),
            payload.get("validation_log_loss"),
        )


def _log_loss(
    matrix: np.ndarray,
    labels: np.ndarray,
    *,
    temperature: float,
    biases: np.ndarray | None = None,
) -> float:
    logits = np.log(np.clip(matrix, 1e-12, 1)) / temperature
    if biases is not None:
        logits += biases
    logits -= logits.max(axis=1, keepdims=True)
    calibrated = np.exp(logits)
    calibrated /= calibrated.sum(axis=1, keepdims=True)
    return float(-np.log(np.clip(calibrated[np.arange(len(labels)), labels], 1e-12, 1)).mean())


def _probability_log_loss(
    probabilities: Sequence[Probability3],
    outcomes: Sequence[Outcome],
) -> float:
    return float(
        -np.mean(
            [
                np.log(max(1e-12, probability.get(outcome)))
                for probability, outcome in zip(probabilities, outcomes, strict=True)
            ]
        )
    )
