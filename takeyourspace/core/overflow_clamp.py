# SPDX-License-Identifier: GPL-3.0-or-later
"""Sequential discrete contact-stop & overflow-memory baker for Take Your Space."""

from dataclasses import dataclass, field

import bpy
import numpy as np
from mathutils.bvhtree import BVHTree

from .baker import (
    basis_coords,
    commit,
    resolve_frame_range,
    rest_coordinates,
    sampling,
    targets_for,
    validate_targets,
)
from .whitelist import resolve_mutual_colliders, resolve_priority_colliders

STOP_SHAPEKEY_PREFIX = "TYS_Stop_F"


@dataclass
class OverflowBakeReport:
    processed_objects: int = 0
    total_frames: int = 0
    stopped_vertex_frames: int = 0
    peak_overflow_m: float = 0.0
    warnings: list = field(default_factory=list)


def _world_tree(obj, deps):
    ev = obj.evaluated_get(deps)
    mesh = ev.data
    mw = ev.matrix_world
    if mw.to_3x3().determinant() <= 0 or not mesh.polygons:
        raise ValueError(f"{obj.name} 碰撞面为空或缩放无效")
    return BVHTree.FromPolygons(
        [mw @ v.co for v in mesh.vertices], [tuple(p.vertices) for p in mesh.polygons]
    )


def _nearest(point, trees, margin, limit):
    best = None
    worst = 0.0
    for tree, sign in trees:
        loc, norm, _idx, dist = tree.find_nearest(point, max(limit, margin + 1e-6))
        if loc is None:
            continue
        norm = norm * sign
        diff = point - loc
        dot = diff.dot(norm)
        if -dist * 0.35 <= dot < 0:
            continue
        pen = margin + dist if dot < 0 else margin - dist
        if pen > worst:
            normal = diff.normalized() if dot > 1e-7 else norm
            best = (loc + normal * margin, normal)
            worst = pen
    return best


def _weights(obj, name):
    group = obj.vertex_groups.get(name.strip()) if name.strip() else None
    if not group:
        return [0.0] * len(obj.data.vertices)
    return [next((g.weight for g in v.groups if g.group == group.index), 0.0) for v in obj.data.vertices]


def bake_overflow_contact_stop(
    scene,
    objects=None,
    frame_start=None,
    frame_end=None,
    return_mode=None,
    margin=None,
    release_blend=None,
    disable_live_modifier=None,
):
    s = scene.takeyourspace
    fs, fe, _ = resolve_frame_range(scene, s)
    fs = fs if frame_start is None else frame_start
    fe = fe if frame_end is None else frame_end
    if fs > fe:
        raise ValueError("结束帧早于起始帧")
    immediate = (return_mode or s.overflow_return_mode) == "IMMEDIATE_REVERSE"
    margin = s.overflow_margin if margin is None else margin
    release = s.overflow_release_blend if release_blend is None else release_blend
    disable = s.bake_disable_live_modifier if disable_live_modifier is None else disable_live_modifier
    selected = set(targets_for(scene, objects))
    resolver = resolve_priority_colliders if s.solver_mode == "PRIORITY" else resolve_mutual_colliders
    plans = {}
    for item in s.items:
        if not item.enabled or item.obj not in selected:
            continue
        inner, _, outer = resolver(item, s)
        contacts = []
        for c in [*inner, *(x for x, _ in outer)]:
            reverse = (
                item.role == "BODY"
                and c.role == "CLOTH"
                and item.character_id == c.character_id
                and c.cloth_mesh_type != "THICK_SHELL"
            )
            contacts.append((c.collider_proxy or c.obj, -1.0 if reverse else 1.0))
        if contacts:
            plans[item.obj] = (item, contacts)
    if not plans:
        raise ValueError("没有活动接触对，请检查选择集与硬度")
    validate_targets(scene, plans)
    report = OverflowBakeReport(len(plans), fe - fs + 1)
    basis = {o: basis_coords(o) for o in plans}
    weights = {o: _weights(o, item.whitelist_vgroup) for o, (item, _) in plans.items()}
    previous = {}
    data = {o: {} for o in plans}
    with sampling(scene, plans, False):
        for frame in range(fs, fe + 1):
            scene.frame_set(frame)
            deps = bpy.context.evaluated_depsgraph_get()
            cache = {}
            for obj, (item, colliders) in plans.items():
                for c, _ in colliders:
                    if c not in cache:
                        cache[c] = _world_tree(c, deps)
                trees = [(cache[c], sign) for c, sign in colliders]
                ev = obj.evaluated_get(deps)
                mw = ev.matrix_world.copy()
                inv = mw.to_3x3().inverted()
                if len(ev.data.vertices) != len(basis[obj]):
                    raise ValueError(f"{obj.name} 顶点数发生变化，已取消")
                delta = np.zeros_like(basis[obj])
                state = []
                for i, v in enumerate(ev.data.vertices):
                    raw = mw @ v.co
                    w = weights[obj][i]
                    if w >= 0.99999:
                        state.append((raw, raw, None))
                        continue
                    candidate = raw
                    normal = None
                    if immediate and obj in previous:
                        last, actual, normal = previous[obj][i]
                        dp = raw - last
                        if normal is not None and dp.dot(normal) > 1e-7:
                            extra = max(0.0, (actual - last).dot(normal) - release * dp.dot(normal))
                            if _nearest(raw, trees, margin, item.contact_range):
                                candidate = raw + normal * extra
                    hit = _nearest(candidate, trees, margin, item.contact_range)
                    if hit:
                        candidate, normal = hit
                        report.stopped_vertex_frames += 1
                    result = raw.lerp(candidate, 1.0 - w)
                    offset = result - raw
                    if offset.length < 1e-7:
                        normal = None
                    report.peak_overflow_m = max(
                        report.peak_overflow_m, offset.length * scene.unit_settings.scale_length
                    )
                    delta[i] = inv @ offset
                    state.append((raw, result, normal))
                previous[obj] = state
                data[obj][frame] = rest_coordinates(obj, basis[obj], delta, deps)
    commit(scene, data, STOP_SHAPEKEY_PREFIX, disable)
    return report
