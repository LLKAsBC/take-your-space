# SPDX-License-Identifier: GPL-3.0-or-later
"""Baking, Alembic export, and pre-decimated proxy collider utilities for Take Your Space (Blender 5.0+)."""

from __future__ import annotations

import json
import os
import uuid
from contextlib import contextmanager
from dataclasses import dataclass

import bpy
import numpy as np
from bpy.types import Object, Scene
from mathutils import Matrix

from ..properties import TakeYourSpaceSettings
from .priority_engine import BAKED, OWNER, SOLID, owned_mod

SHAPEKEY_PREFIX = "TYS_Frame_"
PROXY_PREFIX = "TYS_Proxy_"


@dataclass
class BakeReport:
    baked_objects: int = 0
    total_frames: int = 0
    total_shapekeys: int = 0
    export_path: str = ""
    warnings: list[str] = None

    def __post_init__(self):
        if self.warnings is None:
            self.warnings = []


def resolve_frame_range(scene: Scene, settings: TakeYourSpaceSettings) -> tuple[int, int, int]:
    if settings.bake_use_scene_range:
        f_start = int(scene.frame_start)
        f_end = int(scene.frame_end)
    else:
        f_start = int(settings.bake_frame_start) if settings.bake_frame_start > 0 else int(scene.frame_start)
        f_end = int(settings.bake_frame_end) if settings.bake_frame_end > 0 else int(scene.frame_end)
    if f_end < f_start:
        raise ValueError("结束帧早于起始帧")
    step = max(1, int(settings.bake_frame_step))
    return f_start, f_end, step


def compute_armature_inverse_3x3(obj: Object, depsgraph) -> list[Matrix] | None:
    """Compute per-vertex inverse 3x3 linear skinning matrices for the first active Armature modifier."""
    arm_mod = None
    for m in obj.modifiers:
        if m.type == "ARMATURE" and m.object is not None and m.show_viewport:
            arm_mod = m
            break
    if arm_mod is None:
        return None

    arm_obj = arm_mod.object.evaluated_get(depsgraph)
    obj_eval = obj.evaluated_get(depsgraph)

    arm_to_obj = obj_eval.matrix_world.inverted() @ arm_obj.matrix_world
    obj_to_arm = arm_to_obj.inverted()

    vg_to_mat: dict[int, Matrix] = {}
    pose_bones = arm_obj.pose.bones
    for vg in obj.vertex_groups:
        pb = pose_bones.get(vg.name)
        if pb is None or pb.bone is None or not pb.bone.use_deform:
            continue
        m_arm = pb.matrix @ pb.bone.matrix_local.inverted()
        m_obj_3x3 = (arm_to_obj @ m_arm @ obj_to_arm).to_3x3()
        vg_to_mat[vg.index] = m_obj_3x3

    if not vg_to_mat:
        return None

    ident = Matrix.Identity(3)
    inv_mats: list[Matrix] = []
    for v in obj.data.vertices:
        w_sum = 0.0
        acc = Matrix(((0.0, 0.0, 0.0), (0.0, 0.0, 0.0), (0.0, 0.0, 0.0)))
        for g in v.groups:
            bm = vg_to_mat.get(g.group)
            if bm is not None and g.weight > 0.0:
                w_sum += g.weight
                acc = acc + (bm * g.weight)
        if w_sum > 1e-6:
            m_blend = acc * (1.0 / w_sum)
            det = m_blend.determinant()
            if abs(det) > 1e-6:
                inv_mats.append(m_blend.inverted())
            else:
                raise ValueError(f"{obj.name} 骨骼矩阵不可逆，请改用 Alembic")
        else:
            inv_mats.append(ident)
    return inv_mats


def _curves(sk):
    """Yield `(fcurves_collection, fcurve)` for a ShapeKey's active Blender 5.x layered Action slot."""
    ad = sk.animation_data
    if not ad or not ad.action or ad.action_slot is None:
        return
    slot_handle = ad.action_slot.handle
    for layer in ad.action.layers:
        for strip in layer.strips:
            for bag in strip.channelbags:
                if bag.slot_handle == slot_handle:
                    for fc in bag.fcurves:
                        yield bag.fcurves, fc


def _coords(mesh):
    a = np.empty(len(mesh.vertices) * 3, dtype=np.float32)
    mesh.vertices.foreach_get("co", a)
    return a.reshape((-1, 3))


def _eval(obj, count):
    ev = obj.evaluated_get(bpy.context.evaluated_depsgraph_get())
    if len(ev.data.vertices) != count:
        raise ValueError(f"{obj.name} 顶点数量变化，请改用 Alembic")
    return _coords(ev.data)


def _mesh_users(obj):
    return [o for o in bpy.data.objects if o.data == obj.data and not o.get(OWNER)]


def validate_targets(scene, targets):
    if bpy.context.mode != "OBJECT":
        raise ValueError("请切换到物体模式")
    for o in targets:
        if o.get(BAKED):
            raise ValueError(f"{o.name} 已有插件烘焙，请先清除插件烘焙")
        if len(_mesh_users(o)) > 1 or not o.data.is_editable or len(o.users_scene) > 1:
            raise ValueError(f"{o.name} 的数据为共享或只读，请先转为单用户")
        if o.name not in bpy.context.view_layer.objects:
            raise ValueError(f"{o.name} 不在当前视图层")
        sk = o.data.shape_keys
        if sk and (not sk.use_relative or o.show_only_shape_key):
            raise ValueError(f"{o.name} 请使用相对形态键并关闭独显")
        if sk and sk.animation_data and sk.animation_data.action and sk.animation_data.action.users > 1:
            raise ValueError(f"{o.name} 形态键动作被共享，请先转为单用户")
        active = owned_mod(o, scene.takeyourspace.build_token)
        arms = 0
        for m in o.modifiers:
            if m == active:
                break
            if not m.show_viewport:
                continue
            if m.type == "ARMATURE":
                arms += 1
                if (
                    arms > 1
                    or m.use_deform_preserve_volume
                    or m.use_bone_envelopes
                    or not m.use_vertex_groups
                    or m.vertex_group
                    or m.use_multi_modifier
                    or (m.object and any(b.use_deform and b.bbone_segments > 1 for b in m.object.data.bones))
                ):
                    raise ValueError(f"{o.name} 需要普通线性蒙皮，复杂骨架请使用 Alembic")
            elif m.type in {"SUBSURF", "SOLIDIFY", "BEVEL", "WEIGHTED_NORMAL"} and not active:
                break
            else:
                raise ValueError(f"{o.name} 前置 {m.name} 无法安全逆算，请改用 Alembic")


@contextmanager
def sampling(scene, targets, live):
    """Create a reversible modifier & timeline sampling window."""
    frame, sub = scene.frame_current, scene.frame_subframe
    states = []
    try:
        for o in targets:
            active = owned_mod(o, scene.takeyourspace.build_token)
            after = False
            for m in o.modifiers:
                if m == active:
                    states.append((m, m.show_viewport))
                    m.show_viewport = live
                    after = True
                elif after or (not active and m.type in {"SUBSURF", "SOLIDIFY", "BEVEL", "WEIGHTED_NORMAL"}):
                    states.append((m, m.show_viewport))
                    m.show_viewport = False
                    after = True
        yield
    finally:
        for m, enabled in states:
            m.show_viewport = enabled
        scene.frame_set(frame, subframe=sub)


def rest_coordinates(o, basis, delta, deps):
    inverse = compute_armature_inverse_3x3(o, deps)
    if inverse is not None:
        delta = np.einsum("nij,nj->ni", np.asarray(inverse, dtype=np.float32), delta)
    return np.ascontiguousarray(basis + delta, dtype=np.float32)


def basis_coords(o):
    sk = o.data.shape_keys
    if not sk:
        return _coords(o.data)
    arr = np.empty(len(o.data.vertices) * 3, dtype=np.float32)
    sk.reference_key.data.foreach_get("co", arr)
    return arr.reshape((-1, 3))


def clear_bake(o):
    if not o.get(BAKED):
        return 0
    info = json.loads(o[BAKED])
    if len(_mesh_users(o)) > 1:
        raise ValueError(f"{o.name} 已改为共享网格，请解除共享后清理")
    sk = o.data.shape_keys
    removed = 0
    if sk:
        keys = [k for k in sk.key_blocks if k.name in info["names"] and k != sk.reference_key]
        paths = {k.path_from_id("value") for k in keys}
        for curves, fc in list(_curves(sk)):
            if fc.data_path in paths:
                curves.remove(fc)
        for key in keys:
            o.shape_key_remove(key)
            removed += 1
        if info["new_basis"] and len(sk.key_blocks) == 1 and sk.reference_key.name == "Basis":
            o.shape_key_clear()
    m = owned_mod(o, info["token"])
    if m:
        m.show_viewport = info["viewport"]
        m.show_render = info["render"]
    o.active_shape_key_index = info["index"] if o.data.shape_keys else 0
    del o[BAKED]
    return removed


def commit(scene, data, prefix, disable):
    """Commit complete baked frame series; roll back on error."""
    started = []
    frame, sub = scene.frame_current, scene.frame_subframe
    total = 0
    try:
        for o, series in data.items():
            m = owned_mod(o, scene.takeyourspace.build_token)
            info = dict(
                new_basis=o.data.shape_keys is None,
                token=scene.takeyourspace.build_token,
                viewport=bool(m and m.show_viewport),
                render=bool(m and m.show_render),
                index=o.active_shape_key_index,
                names=[],
            )
            started.append(o)
            o[BAKED] = json.dumps(info)
            if info["new_basis"]:
                o.shape_key_add(name="Basis", from_mix=False)
            sk = o.data.shape_keys
            paths = set()
            frames = sorted(series)
            short = uuid.uuid4().hex[:10]
            for i, f in enumerate(frames):
                k = o.shape_key_add(name=f"{prefix}{short}_{f:04d}", from_mix=False)
                info["names"].append(k.name)
                o[BAKED] = json.dumps(info)
                k.data.foreach_set("co", series[f].ravel())
                paths.add(k.path_from_id("value"))
                prev = frames[i - 1] if i else f - 1
                nxt = frames[i + 1] if i + 1 < len(frames) else f + 1
                for fr, val in ((prev, 0.0), (f, 1.0), (nxt, 0.0)):
                    k.value = val
                    if not k.keyframe_insert(data_path="value", frame=fr):
                        raise RuntimeError("无法写入形态键动画")
                k.value = 0.0
                total += 1
            for _, fc in _curves(sk):
                if fc.data_path in paths:
                    for kp in fc.keyframe_points:
                        kp.interpolation = "LINEAR"
            o.active_shape_key_index = info["index"]
            if disable and m:
                m.show_viewport = m.show_render = False
    except Exception:
        for o in reversed(started):
            clear_bake(o)
        raise
    finally:
        scene.frame_set(frame, subframe=sub)
    return total


def targets_for(scene, objects=None):
    s = scene.takeyourspace
    selected = (
        set(objects)
        if objects is not None
        else (set(bpy.context.selected_objects) if s.bake_only_selected else None)
    )
    return [
        it.obj
        for it in s.items
        if it.enabled and it.obj and it.obj.type == "MESH" and (selected is None or it.obj in selected)
    ]


def bake_to_shape_keys(
    scene, objects=None, frame_start=None, frame_end=None, frame_step=None, disable_live_modifier=None
):
    s = scene.takeyourspace
    fs, fe, step = resolve_frame_range(scene, s)
    fs = fs if frame_start is None else frame_start
    fe = fe if frame_end is None else frame_end
    if fe < fs:
        raise ValueError("结束帧早于起始帧")
    frames = list(range(fs, fe + 1, max(1, frame_step or step)))
    if frames[-1] != fe:
        frames.append(fe)
    mods = {o: owned_mod(o, s.build_token) for o in targets_for(scene, objects)}
    targets = [o for o, m in mods.items() if m]
    if not targets:
        raise ValueError("找不到已构建的目标")
    validate_targets(scene, targets)
    basis = {o: basis_coords(o) for o in targets}
    data = {o: {} for o in targets}
    with sampling(scene, targets, True):
        for f in frames:
            scene.frame_set(f)
            after = {o: _eval(o, len(basis[o])) for o in targets}
            for o in targets:
                mods[o].show_viewport = False
            deps = bpy.context.evaluated_depsgraph_get()
            for o in targets:
                delta = after[o] - _eval(o, len(basis[o]))
                data[o][f] = rest_coordinates(o, basis[o], delta, deps)
            for o in targets:
                mods[o].show_viewport = True
    disable = s.bake_disable_live_modifier if disable_live_modifier is None else disable_live_modifier
    count = commit(scene, data, SHAPEKEY_PREFIX, disable)
    report = BakeReport(len(targets), len(frames), count)
    if any(o.get(SOLID) for o in targets):
        report.warnings.append("形态键只保存位移，动态压薄请用 Alembic")
    return report


def export_alembic_cache(scene, filepath=None, objects=None, frame_start=None, frame_end=None):
    if not bpy.app.build_options.alembic:
        raise ValueError("此 Blender 构建未启用 Alembic")
    settings = scene.takeyourspace
    fs, fe, _ = resolve_frame_range(scene, settings)
    fs = fs if frame_start is None else frame_start
    fe = fe if frame_end is None else frame_end
    raw = (filepath or settings.alembic_filepath).strip()
    if not raw or (raw.startswith("//") and not bpy.data.filepath):
        raise ValueError("请保存工程或指定绝对路径")
    path = bpy.path.abspath(raw)
    if not path.lower().endswith(".abc"):
        path += ".abc"
    if not os.path.isabs(path) or not os.path.isdir(os.path.dirname(path)):
        raise ValueError("请选择存在的导出目录")
    if os.path.exists(path):
        raise ValueError("目标文件已存在，请更换文件名")
    targets = targets_for(scene, objects)
    layer = bpy.context.view_layer
    if not targets or any(not o.visible_get() or o.hide_select for o in targets):
        raise ValueError("请确保导出对象可见且可选")
    selected = set(bpy.context.selected_objects)
    active = layer.objects.active
    frame, sub = scene.frame_current, scene.frame_subframe
    try:
        for o in selected:
            o.select_set(False)
        for o in targets:
            o.select_set(True)
        layer.objects.active = targets[0]
        result = bpy.ops.wm.alembic_export(
            filepath=path,
            start=fs,
            end=fe,
            selected=True,
            uvs=True,
            normals=True,
            apply_subdiv=False,
            evaluation_mode="VIEWPORT",
            init_scene_frame_range=False,
            as_background_job=False,
        )
        if "FINISHED" not in result or not os.path.isfile(path) or not os.path.getsize(path):
            raise RuntimeError("导出失败，未写出有效文件")
    finally:
        for o in targets:
            o.select_set(False)
        for o in selected:
            o.select_set(True)
        layer.objects.active = active
        scene.frame_set(frame, subframe=sub)
    return BakeReport(len(targets), fe - fs + 1, export_path=path)


def create_lowpoly_proxy_for_item(scene, item, decimate_ratio=0.25):
    """Decimate once in rest space while preserving armature weights on the proxy mesh."""
    src = item.obj
    if not src or src.type != "MESH" or bpy.context.mode != "OBJECT":
        raise ValueError("请在物体模式选择网格")
    if item.collider_proxy:
        raise ValueError("已有代理，若需替换请先解除绑定并检查旧代理的用途")
    if src.data.shape_keys:
        raise ValueError("自动减面无法同步形态键，请指定手工代理")
    proxy = src.copy()
    proxy.data = src.data.copy()
    for key in (OWNER, SOLID, BAKED):
        if key in proxy:
            del proxy[key]
    proxy.name = PROXY_PREFIX + src.name
    scene.collection.objects.link(proxy)
    try:
        proxy.animation_data_clear()
        proxy.parent = None
        proxy.constraints.clear()
        for m in list(proxy.modifiers):
            if m.type != "ARMATURE":
                proxy.modifiers.remove(m)
        dec = proxy.modifiers.new("TYS_Decimate", "DECIMATE")
        dec.ratio = decimate_ratio
        arms = [(m.name, m.show_viewport) for m in proxy.modifiers if m.type == "ARMATURE"]
        for name, _ in arms:
            proxy.modifiers[name].show_viewport = False
        deps = bpy.context.evaluated_depsgraph_get()
        reduced = bpy.data.meshes.new_from_object(
            proxy.evaluated_get(deps), preserve_all_data_layers=True, depsgraph=deps
        )
        old = proxy.data
        proxy.modifiers.remove(dec)
        proxy.data = reduced
        if old.users == 0:
            bpy.data.meshes.remove(old)
        for name, enabled in arms:
            proxy.modifiers[name].show_viewport = enabled
        if not reduced.polygons:
            raise ValueError("代理减面后无有效面")
        proxy.constraints.new("COPY_TRANSFORMS").target = src
        proxy.hide_render = True
        proxy.hide_set(True)
        item.collider_proxy = proxy
        return proxy
    except Exception:
        mesh = proxy.data
        bpy.data.objects.remove(proxy, do_unlink=True)
        if not mesh.users:
            bpy.data.meshes.remove(mesh)
        raise
