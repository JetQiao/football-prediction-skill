"""自包含模型训练诊断报告。"""

from __future__ import annotations

import json
from importlib.resources import files
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape

from ..modeling.registry import ModelBundle


def _resource_text(relative: str) -> str:
    return files("football_prediction.reporting").joinpath(relative).read_text(encoding="utf-8")


def render_training_report(bundle: ModelBundle) -> str:
    template_dir = files("football_prediction.reporting").joinpath("templates")
    environment = Environment(
        loader=FileSystemLoader(str(template_dir)),
        autoescape=select_autoescape(("html",)),
        trim_blocks=True,
        lstrip_blocks=True,
    )
    environment.filters["metric"] = (
        lambda value: f"{float(value):.4f}" if value is not None else "—"
    )
    environment.filters["pct"] = (
        lambda value: f"{float(value):.1%}" if value is not None else "—"
    )
    metadata = bundle.metadata
    validation = metadata.validation
    gate = validation.get("gate", {})
    dataset = validation.get("dataset", {})
    payload = json.dumps(
        bundle.to_dict(),
        ensure_ascii=False,
        separators=(",", ":"),
    ).replace("<", "\\u003c")
    return environment.get_template("training.html").render(
        metadata=metadata,
        validation=validation,
        gate=gate,
        dataset=dataset,
        payload=payload,
        styles=_resource_text("static/training.css"),
    )


def write_training_report(bundle: ModelBundle, path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render_training_report(bundle), encoding="utf-8")
    return path
