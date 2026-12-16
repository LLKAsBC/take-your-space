# SPDX-License-Identifier: GPL-3.0-or-later
"""Take Your Space — Blender 5.x multi-character & single-character contact compression add-on."""

from __future__ import annotations

from . import operators, properties
from .ui import panels


def register() -> None:
    properties.register()
    operators.register()
    panels.register()


def unregister() -> None:
    panels.unregister()
    operators.unregister()
    properties.unregister()
