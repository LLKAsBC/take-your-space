# SPDX-License-Identifier: GPL-3.0-or-later
"""Blender Operators for Take Your Space v1.2 (Blender 5.0+)."""

from __future__ import annotations

import bpy
from bpy.props import EnumProperty, FloatProperty, StringProperty
from bpy.types import Object, Operator

from .core.baker import (
    bake_to_shape_keys,
    clear_bake,
    create_lowpoly_proxy_for_item,
    export_alembic_cache,
)
from .core.bone_depth import regions
from .core.diagnostics import inspect_frame
from .core.overflow_clamp import bake_overflow_contact_stop
from .core.priority_engine import (
    BAKED,
    clear_all_takeyourspace,
    rebuild_active_pipeline,
)
from .properties import ROLE_ITEMS, TakeYourSpaceSettings


def _guard(fn):
    def execute(self, context):
        try:
            return fn(self, context)
        except (RuntimeError, ValueError, OSError, TypeError, KeyError) as error:
            self.report({"WARNING"}, str(error))
            return {"CANCELLED"}

    return execute


def _infer_character_id(obj: Object, fallback: str = "Char_A") -> str:
    """Infer character group name from an object's Armature modifier or parent Armature."""
    for mod in obj.modifiers:
        if mod.type == "ARMATURE" and mod.object is not None:
            return mod.object.name
    if obj.parent is not None and obj.parent.type == "ARMATURE":
        return obj.parent.name
    return fallback


class TYS_OT_AddSelectedObjects(Operator):
    """将当前选中的网格物体登记到防穿模列表（自动识别所属骨架分组）"""

    bl_idname = "takeyourspace.add_selected"
    bl_label = "添加选中物体"
    bl_options = {"REGISTER", "UNDO"}

    role: EnumProperty(name="角色类型", items=ROLE_ITEMS, default="CLOTH")
    character_id: StringProperty(name="默认角色分组", default="Char_A")

    @_guard
    def execute(self, context):
        settings: TakeYourSpaceSettings = context.scene.takeyourspace
        existing_objs = {it.obj for it in settings.items if it.obj is not None}

        added = 0
        for obj in context.selected_objects:
            if obj.type != "MESH" or obj in existing_objs:
                continue
            item = settings.items.add()
            item.obj = obj
            item.role = self.role
            item.character_id = _infer_character_id(obj, self.character_id)
            scale = context.scene.unit_settings.scale_length
            item.margin_outer = 0.002 / scale
            item.margin_inner = 0.001 / scale
            item.thickness_pad = 0.025 / scale
            item.contact_range = 0.15 / scale
            existing_objs.add(obj)
            added += 1

        if added > 0:
            settings.active_item_index = len(settings.items) - 1
            self.report({"INFO"}, f"已添加 {added} 个物体（类型：{self.role}）")
        else:
            self.report({"WARNING"}, "未添加新物体：请先选中尚未登记的网格（Mesh）物体")
        return {"FINISHED"}


class TYS_OT_RemoveActiveItem(Operator):
    """从登记列表中移除当前选中的物体"""

    bl_idname = "takeyourspace.remove_item"
    bl_label = "移除当前条目"
    bl_options = {"REGISTER", "UNDO"}

    @_guard
    def execute(self, context):
        settings: TakeYourSpaceSettings = context.scene.takeyourspace
        idx = settings.active_item_index
        if 0 <= idx < len(settings.items):
            if settings.items[idx].obj and settings.items[idx].obj.get(BAKED):
                raise ValueError("请先清除该物体的插件烘焙")
            settings.items.remove(idx)
            settings.active_item_index = max(0, min(idx, len(settings.items) - 1))
        return {"FINISHED"}


class TYS_OT_CreateProxyCollider(Operator):
    """为当前选中条目在静止网格上减面生成低模碰撞代理（保留骨架权重）"""

    bl_idname = "takeyourspace.create_proxy"
    bl_label = "生成低模代理"
    bl_options = {"REGISTER", "UNDO"}

    decimate_ratio: FloatProperty(name="减面比例", default=0.25, min=0.05, max=1.0)

    @_guard
    def execute(self, context):
        settings: TakeYourSpaceSettings = context.scene.takeyourspace
        idx = settings.active_item_index
        if not (0 <= idx < len(settings.items)):
            self.report({"WARNING"}, "请先在列表中选中一个物体条目")
            return {"CANCELLED"}
        item = settings.items[idx]
        proxy = create_lowpoly_proxy_for_item(context.scene, item, decimate_ratio=self.decimate_ratio)
        if proxy is None:
            self.report({"WARNING"}, "目标物体无效，无法创建低模代理")
            return {"CANCELLED"}
        self.report({"INFO"}, f"已创建并绑定低模碰撞代理：{proxy.name}（请重新点击构建管线生效）")
        return {"FINISHED"}


class TYS_OT_AddBoneRegion(Operator):
    """为当前人体添加一条分部位皮下骨骼深度预设规则"""

    bl_idname = "takeyourspace.add_bone_region"
    bl_label = "添加皮下骨骼区域"
    bl_options = {"REGISTER", "UNDO"}

    @_guard
    def execute(self, context):
        settings: TakeYourSpaceSettings = context.scene.takeyourspace
        idx = settings.active_item_index
        if not (0 <= idx < len(settings.items)):
            return {"CANCELLED"}
        item = settings.items[idx]
        reg = item.bone_regions.add()
        reg.preset = "CENTER_BONE"
        reg.max_depth = 0.012 / context.scene.unit_settings.scale_length
        item.active_region_index = len(item.bone_regions) - 1
        return {"FINISHED"}


class TYS_OT_RemoveBoneRegion(Operator):
    """删除当前选中的皮下骨骼深度区域规则"""

    bl_idname = "takeyourspace.remove_bone_region"
    bl_label = "删除皮下骨骼区域"
    bl_options = {"REGISTER", "UNDO"}

    @_guard
    def execute(self, context):
        settings: TakeYourSpaceSettings = context.scene.takeyourspace
        idx = settings.active_item_index
        if not (0 <= idx < len(settings.items)):
            return {"CANCELLED"}
        item = settings.items[idx]
        r_idx = item.active_region_index
        if 0 <= r_idx < len(item.bone_regions):
            item.bone_regions.remove(r_idx)
            item.active_region_index = max(0, min(r_idx, len(item.bone_regions) - 1))
        return {"FINISHED"}


class TYS_OT_BuildBoneDepthMap(Operator):
    """根据当前人体的皮下骨骼区域列表在几何节点中刷新局部压缩深度"""

    bl_idname = "takeyourspace.build_depth_map"
    bl_label = "更新局部深度限制"
    bl_options = {"REGISTER", "UNDO"}

    @_guard
    def execute(self, context):
        settings: TakeYourSpaceSettings = context.scene.takeyourspace
        idx = settings.active_item_index
        if not (0 <= idx < len(settings.items)):
            return {"CANCELLED"}
        item = settings.items[idx]
        if not item.obj:
            return {"CANCELLED"}
        count = len(regions(item))
        rebuild_active_pipeline(context.scene)
        self.report({"INFO"}, f"已刷新 {item.obj.name} 的深度限制（生效区域：{count} 个）")
        return {"FINISHED"}


class TYS_OT_AddIgnorePair(Operator):
    """添加一条角色对或物体对白名单豁免规则"""

    bl_idname = "takeyourspace.add_ignore_pair"
    bl_label = "添加白名单规则"
    bl_options = {"REGISTER", "UNDO"}

    @_guard
    def execute(self, context):
        settings: TakeYourSpaceSettings = context.scene.takeyourspace
        pair = settings.ignore_pairs.add()
        sel_meshes = [o for o in context.selected_objects if o.type == "MESH"]
        if len(sel_meshes) >= 2:
            pair.mode = "OBJECT"
            pair.obj_a = sel_meshes[0]
            pair.obj_b = sel_meshes[1]
        settings.active_ignore_index = len(settings.ignore_pairs) - 1
        return {"FINISHED"}


class TYS_OT_RemoveIgnorePair(Operator):
    """删除当前选中的白名单规则"""

    bl_idname = "takeyourspace.remove_ignore_pair"
    bl_label = "删除白名单规则"
    bl_options = {"REGISTER", "UNDO"}

    @_guard
    def execute(self, context):
        settings: TakeYourSpaceSettings = context.scene.takeyourspace
        idx = settings.active_ignore_index
        if 0 <= idx < len(settings.ignore_pairs):
            settings.ignore_pairs.remove(idx)
            settings.active_ignore_index = max(0, min(idx, len(settings.ignore_pairs) - 1))
        return {"FINISHED"}


class TYS_OT_CheckFrame(Operator):
    """检查当前帧最终网格的疑似穿入顶点（含实体化与白名单区域；按最近面估算，不检测边面相交）"""

    bl_idname = "takeyourspace.check_frame"
    bl_label = "检查当前帧穿入"
    bl_options = {"REGISTER"}

    @_guard
    def execute(self, context):
        scene = context.scene
        scene.takeyourspace.last_check = ""
        report = inspect_frame(scene)
        scene.takeyourspace.last_check = f"F{scene.frame_current}  {report.summary()}"
        self.report({"WARNING" if report.inside else "INFO"}, report.summary())
        return {"FINISHED"}


class TYS_OT_BuildPipeline(Operator):
    """按当前求解模式与挤压算法构建或更新 Take Your Space 防穿模管线"""

    bl_idname = "takeyourspace.build_pipeline"
    bl_label = "构建 / 更新防穿模管线"
    bl_options = {"REGISTER", "UNDO"}

    @_guard
    def execute(self, context):
        report = rebuild_active_pipeline(context.scene)
        for warning in report.warnings:
            self.report({"WARNING"}, warning)
        self.report({"INFO"}, context.scene.takeyourspace.last_build_summary)
        return {"FINISHED"}


class TYS_OT_ClearPipeline(Operator):
    """移除当前构建创建的全部 Take Your Space 修改器、源克隆体与节点树（不误删用户同名数据）"""

    bl_idname = "takeyourspace.clear_pipeline"
    bl_label = "清理防穿模管线"
    bl_options = {"REGISTER", "UNDO"}

    @_guard
    def execute(self, context):
        removed = clear_all_takeyourspace(context.scene)
        self.report({"INFO"}, f"已清理 {removed} 个 Take Your Space 修改器及关联资源")
        return {"FINISHED"}


class TYS_OT_BakeShapeKeys(Operator):
    """将当前时间轴范围内的防穿模形变一键烘焙为逐帧形态键动画（支持普通线性蒙皮）"""

    bl_idname = "takeyourspace.bake_shapekeys"
    bl_label = "一键烘焙形态键 (Shape Keys)"
    bl_options = {"REGISTER", "UNDO"}

    @_guard
    def execute(self, context):
        report = bake_to_shape_keys(context.scene)
        for warning in report.warnings:
            self.report({"WARNING"}, warning)
        if report.baked_objects == 0:
            msg = "; ".join(report.warnings) if report.warnings else "没有可烘焙的物体"
            self.report({"WARNING"}, msg)
            return {"CANCELLED"}
        self.report(
            {"INFO"},
            f"形态键烘焙完成：{report.baked_objects} 个物体，共 {report.total_shapekeys} 个形态键（{report.total_frames} 帧）",
        )
        return {"FINISHED"}


class TYS_OT_ExportAlembic(Operator):
    """将防穿模动画一键导出为通用 Alembic (.abc) 顶点缓存文件"""

    bl_idname = "takeyourspace.export_alembic"
    bl_label = "一键导出 Alembic (.abc)"
    bl_options = {"REGISTER"}

    @_guard
    def execute(self, context):
        report = export_alembic_cache(context.scene)
        for warning in report.warnings:
            self.report({"WARNING"}, warning)
        if report.baked_objects == 0:
            msg = "; ".join(report.warnings) if report.warnings else "导出失败"
            self.report({"WARNING"}, msg)
            return {"CANCELLED"}
        self.report(
            {"INFO"},
            f"Alembic 导出成功：{report.baked_objects} 个物体（{report.total_frames} 帧）-> {report.export_path}",
        )
        return {"FINISHED"}


class TYS_OT_BakeOverflowStop(Operator):
    """运行防交叉停止与溢出距离记忆解算：遇交叉停止移动并记录溢出距离，反向动作按策略正常回归"""

    bl_idname = "takeyourspace.bake_overflow_stop"
    bl_label = "烘焙防交叉停止动画（溢出记忆）"
    bl_options = {"REGISTER", "UNDO"}

    @_guard
    def execute(self, context):
        report = bake_overflow_contact_stop(context.scene)
        if report.processed_objects == 0:
            msg = "; ".join(report.warnings) if report.warnings else "没有需要处理的物体"
            self.report({"WARNING"}, msg)
            return {"CANCELLED"}
        self.report(
            {"INFO"},
            f"防交叉停止烘焙完成：{report.processed_objects} 个物体 / {report.total_frames} 帧，"
            f"最大记录溢出距离 {report.peak_overflow_m * 1000:.2f} mm",
        )
        return {"FINISHED"}


class TYS_OT_ClearBakedShapeKeys(Operator):
    """清除所有已登记物体上由 Take Your Space 烘焙生成的形态键（不触碰用户原有形态键）"""

    bl_idname = "takeyourspace.clear_baked_shapekeys"
    bl_label = "清除已烘焙形态键"
    bl_options = {"REGISTER", "UNDO"}

    @_guard
    def execute(self, context):
        settings: TakeYourSpaceSettings = context.scene.takeyourspace
        count = 0
        for it in settings.items:
            if it.obj is not None and it.obj.type == "MESH":
                count += int(clear_bake(it.obj) > 0)
        self.report({"INFO"}, f"已清理 {count} 个物体上的 Take Your Space 烘焙形态键")
        return {"FINISHED"}


CLASSES = (
    TYS_OT_AddSelectedObjects,
    TYS_OT_RemoveActiveItem,
    TYS_OT_CreateProxyCollider,
    TYS_OT_AddBoneRegion,
    TYS_OT_RemoveBoneRegion,
    TYS_OT_BuildBoneDepthMap,
    TYS_OT_AddIgnorePair,
    TYS_OT_RemoveIgnorePair,
    TYS_OT_CheckFrame,
    TYS_OT_BuildPipeline,
    TYS_OT_ClearPipeline,
    TYS_OT_BakeShapeKeys,
    TYS_OT_ExportAlembic,
    TYS_OT_BakeOverflowStop,
    TYS_OT_ClearBakedShapeKeys,
)


def register() -> None:
    for cls in CLASSES:
        bpy.utils.register_class(cls)


def unregister() -> None:
    for cls in reversed(CLASSES):
        bpy.utils.unregister_class(cls)
