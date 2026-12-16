# SPDX-License-Identifier: GPL-3.0-or-later
"""Preflight, atomic compile, and token-scoped cleanup for Take Your Space (Blender 5.0+)."""

import uuid
from dataclasses import dataclass, field

import bpy

from .bone_depth import regions
from .gn_builder import COMPRESS_ATTR_NAME, MID, ORIGIN, OWNER, PIN_OVERLAP, build_target
from .mutual_engine import build_mutual
from .whitelist import resolve_mutual_colliders, resolve_priority_colliders

MODIFIER_NAME = "Take Your Space"
SOLID = "_tys_solidify"
BAKED = "_tys_baked"
POST = {"SOLIDIFY", "SUBSURF", "BEVEL", "WEIGHTED_NORMAL"}


@dataclass
class BuildReport:
    active_deformers: int = 0
    linked_solidify: int = 0
    warnings: list = field(default_factory=list)


def owned_mod(obj, token=None):
    return next(
        (
            m
            for m in obj.modifiers
            if m.type == "NODES"
            and m.node_group
            and m.node_group.get(OWNER)
            and (token is None or m.node_group.get(OWNER) == token)
        ),
        None,
    )


def _release_link(obj):
    state = obj.get(SOLID)
    if not state:
        return
    for m in obj.modifiers:
        if (
            m.type == "SOLIDIFY"
            and m.vertex_group == COMPRESS_ATTR_NAME
            and (m.name == state["name"] or not obj.modifiers.get(state["name"]))
        ):
            m.vertex_group = ""
            m.thickness_vertex_group = state["factor"]
            m.invert_vertex_group = state["invert"]
            break
    vg = obj.vertex_groups.get(COMPRESS_ATTR_NAME)
    if vg and not any(getattr(m, "vertex_group", "") == COMPRESS_ATTR_NAME for m in obj.modifiers):
        obj.vertex_groups.remove(vg)
    del obj[SOLID]


def _link(obj, sol):
    obj[SOLID] = {
        "name": sol.name,
        "factor": float(sol.thickness_vertex_group),
        "invert": int(sol.invert_vertex_group),
    }
    vg = obj.vertex_groups.new(name=COMPRESS_ATTR_NAME)
    vg.add(range(len(obj.data.vertices)), 1.0, "REPLACE")
    sol.vertex_group = vg.name
    sol.invert_vertex_group = False
    sol.thickness_vertex_group = 0.0


def _discard(scene, token):
    if not token:
        return
    for obj in list(scene.objects):
        if obj.get(OWNER) != token or len(obj.users_scene) > 1:
            continue
        mesh = obj.data
        bpy.data.objects.remove(obj, do_unlink=True)
        if mesh and mesh.users == 0 and mesh.get(OWNER) == token:
            bpy.data.meshes.remove(mesh)
    for tree in list(bpy.data.node_groups):
        if tree.get(OWNER) == token and tree.users == 0:
            bpy.data.node_groups.remove(tree)


def _check_scene(scene):
    if bpy.context.mode != "OBJECT":
        raise ValueError("请先切换到物体模式")
    token = scene.takeyourspace.build_token
    if token and any(s != scene and s.takeyourspace.build_token == token for s in bpy.data.scenes):
        raise ValueError("多个场景共用同一构建，请先在原工程副本中处理")
    if token and any(
        len(o.users_scene) > 1 and (owned_mod(o, token) or o.get(OWNER) == token) for o in scene.objects
    ):
        raise ValueError("已构建的物体跨场景共享，请先解除跨场景共享")
    return token


def clear_all_takeyourspace(scene):
    token = _check_scene(scene)
    if not token:
        return 0
    removed = 0
    for obj in list(scene.objects):
        if obj.get(OWNER) == token:
            continue
        m = owned_mod(obj, token)
        if m:
            obj.modifiers.remove(m)
            removed += 1
        if obj.get(SOLID) and obj[SOLID].get("token") == token:
            _release_link(obj)
    _discard(scene, token)
    scene.takeyourspace.build_token = ""
    scene.takeyourspace.last_check = ""
    scene.takeyourspace.last_build_summary = f"已移除 {removed} 个修改器"
    return removed


def _pre_count(obj):
    mods = [m for m in obj.modifiers if not (m.type == "NODES" and m.node_group and m.node_group.get(OWNER))]
    last = max((i for i, m in enumerate(mods) if m.type in {"CLOTH", "ARMATURE", "SOFT_BODY"}), default=-1)
    return next((i for i, m in enumerate(mods) if i > last and m.type in POST), len(mods))


def _preflight(scene, report, old):
    s = scene.takeyourspace
    mutual = s.solver_mode == "CENTRAL_MUTUAL"
    resolver = resolve_mutual_colliders if mutual else resolve_priority_colliders
    items = [it for it in s.items if it.enabled and it.obj]
    if len({it.obj for it in items}) != len(items):
        raise ValueError("同一物体重复登记，请移除重复条目")
    objs = {it.obj for it in items}
    for it in items:
        obj = it.obj
        proxy = it.collider_proxy
        if proxy and owned_mod(proxy):
            raise ValueError(f"{obj.name} 的低模代理有活动求解器，请使用独立代理")
        if proxy in objs:
            raise ValueError(f"{obj.name} 的低模代理不能同时作为登记物体")
        for ob in (obj, proxy):
            if ob is None:
                continue
            if ob.type != "MESH" or ob.name not in scene.objects or ob.get(OWNER):
                raise ValueError(f"{ob.name} 不是当前场景的有效网格")
            if ob.matrix_world.to_3x3().determinant() <= 0:
                raise ValueError(f"{ob.name} 缩放为零或镜像，请先应用缩放并检查法线")
            if not ob.data.polygons:
                raise ValueError(f"{ob.name} 缺少网格面")
            if ob.get(BAKED):
                raise ValueError(f"{ob.name} 已烘焙，请先清除插件烘焙")
            if owned_mod(ob) and not owned_mod(ob, old or "-"):
                raise ValueError(f"{ob.name} 已经参与其他构建")
        if it.whitelist_vgroup.strip() and not obj.vertex_groups.get(it.whitelist_vgroup.strip()):
            raise ValueError(f"{obj.name} 找不到白名单顶点组")
        if it.outer_limb_vgroup.strip() and not (proxy or obj).vertex_groups.get(
            it.outer_limb_vgroup.strip()
        ):
            raise ValueError(f"{obj.name} 或代理缺少外压部位组")
        if any(not obj.vertex_groups.get(k) for k in regions(it)):
            raise ValueError(f"{obj.name} 缺少区域顶点组")
    plans = {}
    solids = {}
    links = {}
    pre = {}
    for it in items:
        obj = it.obj
        plan = resolver(it, s)
        if not (plan[0] or plan[2]):
            continue
        if not obj.is_editable or len(obj.users_scene) > 1:
            raise ValueError(f"{obj.name} 为只读或跨场景共享，无法独立安装修改器")
        if any(obj.data.attributes.get(k) for k in (ORIGIN, MID, PIN_OVERLAP)):
            raise ValueError(f"{obj.name} 存在插件保留属性，请先改名")
        pre[obj] = _pre_count(obj)
        mods = [m for m in obj.modifiers if m != owned_mod(obj)]
        if mutual and any(
            m.type in {"CLOTH", "SOFT_BODY", "FLUID", "DYNAMIC_PAINT"} for m in mods[: pre[obj]]
        ):
            raise ValueError(f"{obj.name} 有模拟缓存，双向回读可能错位，请改用单向模式")
        sol = next((m for m in mods[pre[obj] :] if m.type == "SOLIDIFY"), None)
        solids[obj] = (0.0, 0.0)
        if sol and it.auto_link_solidify and it.role == "CLOTH" and abs(sol.thickness) > 1e-8:
            oldlink = obj.get(SOLID)
            already = oldlink and oldlink.get("token") == old and sol.vertex_group == COMPRESS_ATTR_NAME
            scale = obj.matrix_world.to_scale()
            real_users = sum(1 for o in bpy.data.objects if o.data == obj.data and not o.get(OWNER))
            if (
                (
                    not already
                    and (
                        sol.vertex_group
                        or COMPRESS_ATTR_NAME in obj.vertex_groups
                        or COMPRESS_ATTR_NAME in obj.data.attributes
                        or oldlink
                    )
                )
                or max(scale) - min(scale) > 1e-5
                or real_users > 1
                or not obj.data.is_editable
            ):
                report.warnings.append(f"{obj.name} 保留原有权重、共享网格或非均匀缩放，跳过自动压薄")
            else:
                amount = sol.thickness * scale.x
                a = amount * (sol.offset - 1) * 0.5
                b = amount * (sol.offset + 1) * 0.5
                solids[obj] = (-min(a, b), max(a, b))
                links[obj] = sol
        plans[obj] = (it, plan)
    return plans, pre, solids, links


def rebuild_active_pipeline(scene):
    old = _check_scene(scene)
    s = scene.takeyourspace
    report = BuildReport()
    bpy.context.view_layer.update()
    plans, pre, solids, links = _preflight(scene, report, old)
    token = uuid.uuid4().hex
    mutual = s.solver_mode == "CENTRAL_MUTUAL"
    algorithm = s.contact_algorithm
    coupled = mutual and any(
        any(c.obj in plans for c in [*p[0], *(it for it, _ in p[2])]) for _, p in plans.values()
    )
    previous = {
        o: owned_mod(o, old) for o in scene.objects if old and o.get(OWNER) != old and owned_mod(o, old)
    }
    created = []
    newlinks = []
    try:
        if coupled:
            trees = build_mutual(scene, plans, solids, token, pre, algorithm=algorithm)
        else:
            trees = {
                obj: build_target(
                    item,
                    p,
                    s.solver_iterations,
                    solids[obj],
                    token,
                    algorithm=algorithm,
                    fast=s.fast_preview and not mutual,
                )
                for obj, (item, p) in plans.items()
            }
        for obj, tree in trees.items():
            m = obj.modifiers.new(MODIFIER_NAME, "NODES")
            created.append((obj, m))
            m.show_viewport = m.show_render = False
            m.node_group = tree
            obj.modifiers.move(len(obj.modifiers) - 1, pre[obj])
            if obj in links and not obj.get(SOLID):
                newlinks.append(obj)
                _link(obj, links[obj])
    except Exception:
        for obj, m in created:
            obj.modifiers.remove(m)
        for obj in newlinks:
            _release_link(obj)
        _discard(scene, token)
        raise
    for obj, m in previous.items():
        obj.modifiers.remove(m)
    for obj in list(scene.objects):
        if obj.get(OWNER):
            continue
        if obj in links:
            obj[SOLID]["token"] = token
        elif old and obj.get(SOLID) and obj[SOLID].get("token") == old:
            _release_link(obj)
    for obj, m in created:
        if not obj.modifiers.get(MODIFIER_NAME):
            m.name = MODIFIER_NAME
        m.show_viewport = m.show_render = True
        obj.update_tag(refresh={"DATA"})
    _discard(scene, old)
    s.build_token = token if plans else ""
    s.last_check = ""
    report.active_deformers = len(plans)
    report.linked_solidify = len(links)
    algo_tag = "射线夹心" if algorithm == "RAY_SANDWICH" else "表面投影"
    s.last_build_summary = f"[{algo_tag}] 形变 {len(plans)} 个，压薄 {len(links)} 个"
    if s.fast_preview and not mutual:
        s.last_build_summary += " · 快速预览"
    if not plans:
        report.warnings.append("没有求解对象，请检查硬度、角色分组和白名单")
    return report
