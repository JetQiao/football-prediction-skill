"""预测时点分桶；训练、注册和生产必须使用同一语义。"""

from __future__ import annotations

from datetime import datetime
from enum import Enum

from ..snapshots import parse_timestamp


class ForecastHorizon(str, Enum):
    T24H = "t24h"
    T6H = "t6h"
    T90M = "t90m"
    CLOSING = "closing"


def infer_forecast_horizon(
    as_of: str,
    kickoff_at: str,
    *,
    business_date: str,
) -> ForecastHorizon:
    """按离开赛时间最近的标准研究截点归类。"""

    cutoff = parse_timestamp(as_of, business_date=business_date)
    kickoff = parse_timestamp(kickoff_at, business_date=business_date)
    minutes = (kickoff - cutoff).total_seconds() / 60
    if minutes <= 0:
        raise ValueError("预测截点必须早于开赛时间")
    # 用相邻标准截点的中点分桶；小于 45 分钟视为收盘阶段。
    if minutes >= 15 * 60:
        return ForecastHorizon.T24H
    if minutes >= 225:
        return ForecastHorizon.T6H
    if minutes >= 45:
        return ForecastHorizon.T90M
    return ForecastHorizon.CLOSING


def horizon_label(value: ForecastHorizon | str) -> str:
    horizon = ForecastHorizon(value)
    return {
        ForecastHorizon.T24H: "开赛前24小时",
        ForecastHorizon.T6H: "开赛前6小时",
        ForecastHorizon.T90M: "开赛前90分钟",
        ForecastHorizon.CLOSING: "收盘市场",
    }[horizon]


def parse_iso_datetime(value: str) -> datetime:
    """测试与外部调用共用的严格 ISO 时间解析。"""

    return datetime.fromisoformat(value.replace("Z", "+00:00"))
