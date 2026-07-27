"""自包含 HTML 报告。"""

from .renderer import render_report, write_report
from .tournament import write_tournament_report
from .training import render_training_report, write_training_report

__all__ = [
    "render_report",
    "render_training_report",
    "write_report",
    "write_training_report",
    "write_tournament_report",
]
