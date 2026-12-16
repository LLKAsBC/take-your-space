# SPDX-License-Identifier: GPL-3.0-or-later
"""3D Viewport N-Panel UI for Take Your Space v1.2 (Blender 5.0+)."""

from __future__ import annotations

import bpy
from bpy.types import Panel, UIList

from ..properties import (
    TakeYourSpaceBoneRegion,
    TakeYourSpaceIgnorePair,
    TakeYourSpaceItem,
    TakeYourSpaceSettings,
)


class TYS_UL_Items(UIList):
    """List view of registered Body/Cloth/Prop objects."""

    def draw_item(
        self, _context, layout, _data, item: TakeYourSpaceItem, _icon, _active_data, _active_propname, _index
    ):
        if self.layout_type in {"DEFAULT", "COMPACT"}:
            row = layout.row(align=True)
            row.prop(item, "enabled", text="")
            obj_name = item.obj.name if item.obj else "<未指定物体>"
            role_icon = {
                "BODY": "ARMATURE_DATA",
                "CLOTH": "MOD_CLOTH",
                "PROP": "MESH_CUBE",
            }.get(item.role, "OBJECT_DATA")
            row.label(text=obj_name, icon=role_icon)
            sub = row.row(align=True)
            sub.scale_x = 0.65
            sub.label(text=item.character_id or "-")
            sub.label(text=f"硬:{item.stiffness:.2f}")
        elif self.layout_type == "GRID":
            layout.alignment = "CENTER"
            layout.label(text=item.obj.name if item.obj else "-")


class TYS_UL_BoneRegions(UIList):
    """List view of anatomical subcutaneous bone depth preset regions on a Body mesh."""

    def draw_item(
        self,
        _context,
        layout,
        _data,
        item: TakeYourSpaceBoneRegion,
        _icon,
        _active_data,
        _active_propname,
        _index,
    ):
        row = layout.row(align=True)
        row.prop(item, "enabled", text="")
        row.label(text=item.vgroup or "<未选顶点组>", icon="BONE_DATA")
        row.label(text=f"{item.max_depth * item.id_data.unit_settings.scale_length * 1000:.1f}mm")


class TYS_UL_IgnorePairs(UIList):
    """List view of object/character pair whitelist rules."""

    def draw_item(
        self,
        _context,
        layout,
        _data,
        item: TakeYourSpaceIgnorePair,
        _icon,
        _active_data,
        _active_propname,
        _index,
    ):
        row = layout.row(align=True)
        row.prop(item, "enabled", text="")
        if item.mode == "CHARACTER":
            row.label(text=f"[角色] {item.char_a} <-> {item.char_b}", icon="COMMUNITY")
        else:
            na = item.obj_a.name if item.obj_a else "?"
            nb = item.obj_b.name if item.obj_b else "?"
            row.label(text=f"[物体] {na} <-> {nb}", icon="OBJECT_DATA")


class TYS_PT_MainPanel(Panel):
    bl_label = "Take Your Space · 接触挤压防穿模"
    bl_idname = "TYS_PT_MainPanel"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Take Your Space"

    def draw(self, context):
        layout = self.layout
        settings: TakeYourSpaceSettings = context.scene.takeyourspace

        box = layout.box()
        box.label(text="求解模式与挤压算法", icon="SETTINGS")
        box.prop(settings, "solver_mode", text="模式")
        box.prop(settings, "contact_algorithm", text="算法")

        if settings.contact_algorithm == "RAY_SANDWICH":
            box.label(text="射线夹心：防薄手掌/细手指翻背，双面厚壳保序", icon="INFO")
        else:
            box.label(text="表面投影：大曲面按压更平滑，视口耗时更低", icon="INFO")

        if settings.solver_mode == "PRIORITY":
            box.prop(settings, "fast_preview")
            if settings.fast_preview:
                box.label(text="快速预览仅修正一次，渲染前请关闭并重建", icon="ERROR")
        else:
            box.label(text="双向耦合模式：按柔顺度比例同时互压（实验性）", icon="INFO")

        row = box.row(align=True)
        row.prop(settings, "enable_self_character")
        row.prop(settings, "enable_body_to_body")
        box.prop(settings, "solver_iterations")

        col = layout.column(align=True)
        col.scale_y = 1.25
        col.operator("takeyourspace.build_pipeline", icon="PLAY")
        sub = col.row(align=True)
        sub.operator("takeyourspace.clear_pipeline", text="一键清理", icon="TRASH")
        col.operator("takeyourspace.check_frame", icon="VIEWZOOM")

        if settings.last_check:
            for msg in settings.last_check.split(" · "):
                layout.label(text=msg)
        layout.label(text="修改参数或修改器顺序后请重新构建")
        layout.label(text=f"状态：{settings.last_build_summary}", icon="INFO")


class TYS_PT_ObjectsPanel(Panel):
    bl_label = "角色与物体登记（人体 / 衣物）"
    bl_idname = "TYS_PT_ObjectsPanel"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Take Your Space"
    bl_parent_id = "TYS_PT_MainPanel"

    def draw(self, context):
        layout = self.layout
        settings: TakeYourSpaceSettings = context.scene.takeyourspace

        add_row = layout.row(align=True)
        op_body = add_row.operator("takeyourspace.add_selected", text="+ 人体", icon="ARMATURE_DATA")
        op_body.role = "BODY"
        op_cloth = add_row.operator("takeyourspace.add_selected", text="+ 衣物", icon="MOD_CLOTH")
        op_cloth.role = "CLOTH"
        op_prop = add_row.operator("takeyourspace.add_selected", text="+ 道具", icon="MESH_CUBE")
        op_prop.role = "PROP"

        row = layout.row()
        row.template_list("TYS_UL_Items", "", settings, "items", settings, "active_item_index", rows=4)
        col = row.column(align=True)
        col.operator("takeyourspace.remove_item", text="", icon="REMOVE")

        idx = settings.active_item_index
        if 0 <= idx < len(settings.items):
            item = settings.items[idx]
            box = layout.box()
            box.label(text="选中物体参数", icon="PREFERENCES")
            box.prop(item, "obj")
            r1 = box.row(align=True)
            r1.prop(item, "character_id")
            r1.prop(item, "role", text="")
            box.prop(item, "stiffness", slider=True)
            box.prop(item, "cloth_mesh_type")

            pr_row = box.row(align=True)
            pr_row.prop(item, "collider_proxy", text="低模代理")
            pr_row.operator("takeyourspace.create_proxy", text="", icon="MOD_DECIM")

            if item.role == "BODY":
                box.prop(item, "bone_depth_preset")
                if item.obj is not None:
                    box.prop_search(item, "outer_limb_vgroup", item.obj, "vertex_groups")
                else:
                    box.prop(item, "outer_limb_vgroup")

            box.separator()
            box.label(text="局部白名单（豁免区域）", icon="LOCKED")
            if item.obj is not None:
                box.prop_search(item, "whitelist_vgroup", item.obj, "vertex_groups", text="白名单组")
            else:
                box.prop(item, "whitelist_vgroup", text="白名单组")

            box.separator()
            box.label(text="挤压与防穿模微调", icon="MOD_DISPLACE")
            c = box.column(align=True)
            c.prop(item, "margin_outer")
            c.prop(item, "margin_inner")
            c.prop(item, "contact_range")
            c.prop(item, "thickness_pad")
            c.prop(item, "max_compress_depth")
            c.prop(item, "min_thickness_ratio", slider=True)
            c.prop(item, "smooth_iterations")
            if item.role == "CLOTH":
                c.prop(item, "auto_link_solidify")

            if item.role == "BODY":
                rbox = box.box()
                rbox.label(text="分部位皮下骨骼深度预设（肋骨/手臂/大腿）", icon="BONE_DATA")
                rlist = rbox.row()
                rlist.template_list(
                    "TYS_UL_BoneRegions",
                    "",
                    item,
                    "bone_regions",
                    item,
                    "active_region_index",
                    rows=3,
                )
                rcol = rlist.column(align=True)
                rcol.operator("takeyourspace.add_bone_region", text="", icon="ADD")
                rcol.operator("takeyourspace.remove_bone_region", text="", icon="REMOVE")

                r_idx = item.active_region_index
                if 0 <= r_idx < len(item.bone_regions):
                    reg = item.bone_regions[r_idx]
                    if item.obj is not None:
                        rbox.prop_search(reg, "vgroup", item.obj, "vertex_groups", text="部位组")
                    else:
                        rbox.prop(reg, "vgroup", text="部位组")
                    rbox.prop(reg, "preset")
                    rbox.prop(reg, "max_depth")
                rbox.operator("takeyourspace.build_depth_map", icon="GROUP_VERTEX")


class TYS_PT_WhitelistPanel(Panel):
    bl_label = "白名单规则（角色对 / 物体对豁免）"
    bl_idname = "TYS_PT_WhitelistPanel"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Take Your Space"
    bl_parent_id = "TYS_PT_MainPanel"
    bl_options = {"DEFAULT_CLOSED"}

    def draw(self, context):
        layout = self.layout
        settings: TakeYourSpaceSettings = context.scene.takeyourspace

        row = layout.row()
        row.template_list(
            "TYS_UL_IgnorePairs",
            "",
            settings,
            "ignore_pairs",
            settings,
            "active_ignore_index",
            rows=3,
        )
        col = row.column(align=True)
        col.operator("takeyourspace.add_ignore_pair", text="", icon="ADD")
        col.operator("takeyourspace.remove_ignore_pair", text="", icon="REMOVE")

        idx = settings.active_ignore_index
        if 0 <= idx < len(settings.ignore_pairs):
            pair = settings.ignore_pairs[idx]
            box = layout.box()
            box.prop(pair, "mode", expand=True)
            if pair.mode == "CHARACTER":
                box.prop(pair, "char_a")
                box.prop(pair, "char_b")
            else:
                box.prop(pair, "obj_a")
                box.prop(pair, "obj_b")


class TYS_PT_OutputPanel(Panel):
    bl_label = "实时预览、烘焙导出与防交叉停止"
    bl_idname = "TYS_PT_OutputPanel"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Take Your Space"
    bl_parent_id = "TYS_PT_MainPanel"
    bl_options = {"DEFAULT_CLOSED"}

    def draw(self, context):
        layout = self.layout
        settings: TakeYourSpaceSettings = context.scene.takeyourspace

        live_box = layout.box()
        live_box.label(text="1. 预览与渲染", icon="CHECKMARK")
        live_box.label(text="构建管线后即可直接拖帧预览或按 F12 渲染")

        bake_box = layout.box()
        bake_box.label(text="2. 一键烘焙形态键 / 导出 Alembic", icon="EXPORT")
        bake_box.prop(settings, "bake_use_scene_range")
        if not settings.bake_use_scene_range:
            rr = bake_box.row(align=True)
            rr.prop(settings, "bake_frame_start")
            rr.prop(settings, "bake_frame_end")
        bake_box.prop(settings, "bake_frame_step")
        bake_box.prop(settings, "bake_only_selected")
        bake_box.prop(settings, "bake_disable_live_modifier")

        count = sum(
            len(it.obj.data.vertices)
            for it in settings.items
            if it.obj and it.enabled and (not settings.bake_only_selected or it.obj.select_get())
        )
        frames = (
            context.scene.frame_end - context.scene.frame_start
            if settings.bake_use_scene_range
            else (settings.bake_frame_end or context.scene.frame_end)
            - (settings.bake_frame_start or context.scene.frame_start)
        )
        keys = max(1, 1 + (frames + settings.bake_frame_step - 1) // settings.bake_frame_step)
        bake_box.label(text=f"全部候选坐标约 {count * keys * 12 / 1048576:.1f} MiB，另需缓存")
        bake_box.label(text="形态键不保存动态厚度，复杂修改器栈请导出 ABC")
        bake_box.operator("takeyourspace.bake_shapekeys", icon="SHAPEKEY_DATA")
        bake_box.separator()
        bake_box.prop(settings, "alembic_filepath", text="路径")
        bake_box.operator("takeyourspace.export_alembic", icon="FILE_CACHE")

        stop_box = layout.box()
        stop_box.label(text="3. 防交叉停止 + 溢出距离记忆（按帧烘焙）", icon="SNAP_FACE")
        stop_box.label(text="实验性：按帧离散采样，不能拦截所有高速穿越")
        stop_box.prop(settings, "overflow_return_mode", text="回归模式")
        stop_box.prop(settings, "overflow_margin")
        if settings.overflow_return_mode == "IMMEDIATE_REVERSE":
            stop_box.prop(settings, "overflow_release_blend", slider=True)
        stop_box.operator("takeyourspace.bake_overflow_stop", icon="MOD_PHYSICS")

        layout.operator("takeyourspace.clear_baked_shapekeys", icon="TRASH")


CLASSES = (
    TYS_UL_Items,
    TYS_UL_BoneRegions,
    TYS_UL_IgnorePairs,
    TYS_PT_MainPanel,
    TYS_PT_ObjectsPanel,
    TYS_PT_WhitelistPanel,
    TYS_PT_OutputPanel,
)


def register() -> None:
    for cls in CLASSES:
        bpy.utils.register_class(cls)


def unregister() -> None:
    for cls in reversed(CLASSES):
        bpy.utils.unregister_class(cls)
