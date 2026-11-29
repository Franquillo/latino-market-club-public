from __future__ import annotations

from typing import Any


def render_configuration_center(*args: Any, **kwargs: Any) -> Any:
    from .configuration_center import render_configuration_center as implementation
    return implementation(*args, **kwargs)


def render_research_lab(*args: Any, **kwargs: Any) -> Any:
    from .research_lab import render_research_lab as implementation
    return implementation(*args, **kwargs)


__all__ = ["render_configuration_center", "render_research_lab"]
