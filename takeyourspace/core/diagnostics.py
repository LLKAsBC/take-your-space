# SPDX-License-Identifier: GPL-3.0-or-later
"""Read-only diagnostic of evaluated meshes at the current frame."""

from dataclasses import dataclass

import bpy

from .overflow_clamp import _nearest, _world_tree
from .whitelist import resolve_mutual_colliders, resolve_priority_colliders


@dataclass
class Diagnostic:
    targets: int = 0
    checked: int = 0
    inside: int = 0
    deepest_mm: float = 0.0
    object_name: str = ""

    def summary(self):
        suffix = f" · {self.object_name} 最深约 {self.deepest_mm:.2f} mm" if self.inside else ""
        return f"疑似穿入 {self.inside} / {self.checked} 点{suffix}"


def inspect_frame(scene):
    """Inspect final evaluated surfaces (including Solidify), ignoring low-poly proxies."""
    s = scene.takeyourspace
    resolver = resolve_priority_colliders if s.solver_mode == "PRIORITY" else resolve_mutual_colliders
    deps = bpy.context.evaluated_depsgraph_get()
    cache = {}
    result = Diagnostic()
    scale = 1000 * scene.unit_settings.scale_length
    for it in s.items:
        obj = it.obj
        if not it.enabled or obj is None:
            continue
        inner, _, outer = resolver(it, s)
        trees = []
        for other in [*inner, *(c for c, _ in outer)]:
            source = other.obj
            if source not in cache:
                cache[source] = _world_tree(source, deps)
            flip = (
                it.role == "BODY"
                and other.role == "CLOTH"
                and it.character_id.strip() == other.character_id.strip()
                and other.cloth_mesh_type != "THICK_SHELL"
                and not any(m.type == "SOLIDIFY" and m.show_viewport for m in source.modifiers)
            )
            trees.append((cache[source], -1.0 if flip else 1.0))
        if not trees:
            continue
        ev = obj.evaluated_get(deps)
        result.targets += 1
        for v in ev.data.vertices:
            point = ev.matrix_world @ v.co
            result.checked += 1
            hit = _nearest(point, trees, 0.0, it.contact_range)
            if hit:
                depth = (hit[0] - point).length * scale
                if depth <= 0.001:
                    continue
                result.inside += 1
                if depth > result.deepest_mm:
                    result.deepest_mm = depth
                    result.object_name = obj.name
    if not result.checked:
        raise ValueError("没有可检查的顶点，请检查角色、硬度与白名单")
    return result
