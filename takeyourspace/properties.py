# SPDX-License-Identifier: GPL-3.0-or-later
"""Data models and scene properties for Take Your Space (Blender 5.0+)."""

from __future__ import annotations

import bpy
from bpy.props import (
    BoolProperty,
    CollectionProperty,
    EnumProperty,
    FloatProperty,
    IntProperty,
    PointerProperty,
    StringProperty,
)
from bpy.types import Object, PropertyGroup

ROLE_ITEMS = [
    ("BODY", "人体 (Body)", "角色身体/皮肤，默认作为高硬度支撑体或碰撞体"),
    ("CLOTH", "衣物 (Cloth)", "裙子、上衣等衣物，受压时优先变薄/让位防穿模"),
    ("PROP", "道具/刚体 (Prop)", "硬质饰品、武器或环境实体"),
]

CLOTH_MESH_TYPE_ITEMS = [
    ("AUTO", "自动兼容", "根据是否有实体化修改器与所选挤压算法自动处理"),
    ("SINGLE_LAYER", "单层 / Solidify", "薄片按内外方向处理，动态压薄由下方联动开关控制"),
    ("THICK_SHELL", "双面实体厚网格", "自带内外表面；射线夹心算法下严格保持层序间距防闪烁"),
    ("PLEATED", "多褶皱强化", "将位移平滑次数至少设为 3，过渡更自然"),
]

SOLVER_MODE_ITEMS = [
    (
        "PRIORITY",
        "优先级单向模式",
        "轻量原位修改器，无代理源对象，按硬度高低单向影响（高硬度挤压低硬度）",
    ),
    (
        "CENTRAL_MUTUAL",
        "中央双向互压模式",
        "耦合双向求解器，按柔顺度 (1-硬度) 比例同时相互形变（支持皮肤与硬衣按比例退让）",
    ),
]

CONTACT_ALGORITHM_ITEMS = [
    (
        "RAY_SANDWICH",
        "射线夹心压薄（防细手翻背 / 厚壳保序）",
        "存在内侧身体支撑时，先从内侧向外发射射线做严格单调夹心压缩，防止细手指穿过裙子/袖子反推到手背，并保持双面厚壳层间距离防闪烁",
    ),
    (
        "SURFACE_PROJECTION",
        "表面近距投影（快速平滑 / 开放曲面）",
        "纯逐物体世界空间最近面投影与 C1 柔和过渡，适合大曲面按压、单层贴合与追求更高视口帧率的场景",
    ),
]

SUBCUTANEOUS_PRESET_ITEMS = [
    ("NONE", "自定义深度", "直接使用下方设置的最大允许修正位移"),
    ("SUBCUTANEOUS_BONE", "贴皮下骨骼 (2mm)", "胫骨前侧/肋骨/锁骨/手背等薄软组织区域"),
    ("CENTER_BONE", "肌肉中心骨骼 (12mm)", "大腿/上臂等肌肉包裹骨骼区域"),
    ("UPPER_MUSCLE", "肌肉上端/厚软组织 (25mm)", "臀部/胸部/小腿肚等较厚软组织区域"),
]

REGION_PRESET_ITEMS = [
    ("SUBCUTANEOUS_BONE", "贴皮下骨骼 (2mm)", "如肋骨、胫骨前侧、锁骨、手背——几乎不可压缩"),
    ("CENTER_BONE", "肌肉中心骨骼 (12mm)", "如大腿、上臂——中等软组织压缩厚度"),
    ("UPPER_MUSCLE", "肌肉上端/厚软组织 (25mm)", "如臀部、胸部、小腿肚——较深软组织压缩厚度"),
    ("CUSTOM", "自定义深度", "手动输入该区域的最大允许修正位移"),
]

OVERFLOW_RETURN_MODE_ITEMS = [
    (
        "STRICT_PAYBACK",
        "严格溢出抵消",
        "按帧记录持续向内推进的溢出距离，仅当反向动作撤回超过溢出距离脱离接触面时才恢复同步",
    ),
    (
        "IMMEDIATE_REVERSE",
        "即时反向退回",
        "正向推进遇到交叉倾向立即停止并记录溢出距离；一旦检测到反向撤离动作，立刻响应退回并逐步清零溢出记录",
    ),
]

PRESET_DEPTH_MAP = {
    "SUBCUTANEOUS_BONE": 0.002,
    "CENTER_BONE": 0.012,
    "UPPER_MUSCLE": 0.025,
}


def _poll_mesh_object(_self, obj: Object) -> bool:
    return obj is not None and obj.type == "MESH"


def _on_role_update(self, _context) -> None:
    """Apply sensible stiffness defaults when switching an item's role."""
    scale = self.id_data.unit_settings.scale_length
    self.bone_depth_preset = "NONE"
    if self.role == "BODY":
        self.stiffness = 1.0
        self.max_compress_depth = 0.015 / scale
    elif self.role == "CLOTH":
        self.stiffness = 0.15
        self.max_compress_depth = 0.12 / scale
    elif self.role == "PROP":
        self.stiffness = 1.0
        self.max_compress_depth = 0.005 / scale


def _on_preset_update(self, _context) -> None:
    depth = PRESET_DEPTH_MAP.get(self.bone_depth_preset)
    if depth is not None:
        self.max_compress_depth = depth / self.id_data.unit_settings.scale_length


def _on_region_preset_update(self, _context) -> None:
    depth = PRESET_DEPTH_MAP.get(self.preset)
    if depth is not None:
        self.max_depth = depth / self.id_data.unit_settings.scale_length


class TakeYourSpaceBoneRegion(PropertyGroup):
    """Per-region subcutaneous bone depth rule bound to a Vertex Group on a Body mesh."""

    vgroup: StringProperty(
        name="部位顶点组",
        description="绑定到该解剖深度预设的骨骼/区域顶点组（例如 Ribs、Thigh.L、Arm.R）",
        default="",
    )
    preset: EnumProperty(
        name="骨骼位置预设",
        items=REGION_PRESET_ITEMS,
        default="CENTER_BONE",
        update=_on_region_preset_update,
    )
    max_depth: FloatProperty(
        name="极限压缩深度",
        description="该部位允许的最大向内挤压深度（到达皮下骨骼即停止，按场景单位）",
        default=0.012,
        min=0.0,
        max=200.0,
        precision=4,
        subtype="DISTANCE",
    )
    enabled: BoolProperty(name="启用区域", default=True)


class TakeYourSpaceItem(PropertyGroup):
    """A registered mesh participating in Take Your Space deformation/collision."""

    obj: PointerProperty(
        name="目标物体",
        description="参与防穿模计算的网格物体",
        type=Object,
        poll=_poll_mesh_object,
    )
    collider_proxy: PointerProperty(
        name="低模碰撞代理",
        description="可选：指定低模代理网格供其他物体做碰撞查询，查询精度与耗时取决于代理网格",
        type=Object,
        poll=_poll_mesh_object,
    )
    character_id: StringProperty(
        name="角色分组",
        description="相同名称代表属于同一个角色（例如 Char_A、Char_B）",
        default="Char_A",
    )
    role: EnumProperty(
        name="类型",
        description="区分人体、衣物或硬质道具",
        items=ROLE_ITEMS,
        default="CLOTH",
        update=_on_role_update,
    )
    enabled: BoolProperty(
        name="启用",
        description="关闭后该物体等效进入全局白名单，不参与任何计算",
        default=True,
    )
    stiffness: FloatProperty(
        name="硬度",
        description=(
            "0.0 = 极柔软，1.0 = 绝对刚体。"
            "优先级模式下高硬度单向压低硬度；"
            "中央双向模式下按柔顺度 (1-硬度) 比例共同退让"
        ),
        default=0.15,
        min=0.0,
        max=1.0,
        subtype="FACTOR",
    )
    cloth_mesh_type: EnumProperty(
        name="网格形态",
        description="衣物或网格结构特征，自动调整平滑与压缩策略",
        items=CLOTH_MESH_TYPE_ITEMS,
        default="AUTO",
    )
    margin_outer: FloatProperty(
        name="外侧间隙",
        description="与外侧按压物（如角色B身体或手）之间保留的最小安全距离（场景单位）",
        default=0.002,
        min=0.0,
        max=50.0,
        precision=4,
        subtype="DISTANCE",
    )
    margin_inner: FloatProperty(
        name="内侧间隙",
        description="与内侧支撑身体（如自己大腿）之间保留的最小安全距离（场景单位）",
        default=0.001,
        min=0.0,
        max=50.0,
        precision=4,
        subtype="DISTANCE",
    )
    contact_range: FloatProperty(
        name="背面检测距离",
        description="忽略距离超过此值的背面，防止开放网格远距离误吸附",
        default=0.15,
        min=0.0001,
        max=1000.0,
        precision=4,
        subtype="DISTANCE",
    )
    thickness_pad: FloatProperty(
        name="夹心过渡厚度",
        description="夹心压缩的平滑过渡带宽度（射线夹心建议接近衣物厚度或褶皱高度，0 表示硬接触）",
        default=0.025,
        min=0.0,
        max=250.0,
        precision=4,
        subtype="DISTANCE",
    )
    max_compress_depth: FloatProperty(
        name="最大修正位移",
        description="未分配皮下骨骼区域时的单点最大允许压陷深度（场景单位）",
        default=0.12,
        min=0.0,
        max=1000.0,
        precision=4,
        subtype="DISTANCE",
    )
    min_thickness_ratio: FloatProperty(
        name="最小保留厚度比",
        description="压到最薄时保留的 Solidify 厚度比例（防止压到 0 导致面片穿插闪烁）",
        default=0.15,
        min=0.01,
        max=1.0,
        subtype="FACTOR",
    )
    smooth_iterations: IntProperty(
        name="边缘松弛次数",
        description="受压区域周边平滑迭代次数（褶皱衣物建议 2~5）",
        default=2,
        min=0,
        max=12,
    )
    whitelist_vgroup: StringProperty(
        name="局部白名单顶点组",
        description="指定顶点组内权重为 1.0 的顶点完全豁免，不受插件任何形变影响",
        default="",
    )
    outer_limb_vgroup: StringProperty(
        name="单人外压部位组",
        description=(
            "仅人体需要（单人手压裙子/袖子用）：指定属于外侧主动按压的肢体顶点组（如手/前臂），"
            "节点内部将无损拆分该部位作为外侧挤压体，其余身体作为内侧支撑体"
        ),
        default="",
    )
    auto_link_solidify: BoolProperty(
        name="自动联动 Solidify 压薄",
        description="自动把压缩系数属性 tys_compress_factor 绑定到该衣物后续的 Solidify 修改器",
        default=True,
    )
    bone_depth_preset: EnumProperty(
        name="整体压缩深度预设",
        description="快速填充最大修正位移",
        items=SUBCUTANEOUS_PRESET_ITEMS,
        default="NONE",
        update=_on_preset_update,
    )
    bone_regions: CollectionProperty(type=TakeYourSpaceBoneRegion)
    active_region_index: IntProperty(name="当前皮下骨骼区域", default=0)


class TakeYourSpaceIgnorePair(PropertyGroup):
    """Explicit pair whitelist rule: object/character pair that ignores each other."""

    mode: EnumProperty(
        name="白名单类型",
        items=[
            ("CHARACTER", "角色对豁免", "两个指定角色之间完全不发生相互影响"),
            ("OBJECT", "物体对豁免", "两个指定物体之间完全不发生相互影响"),
        ],
        default="OBJECT",
    )
    char_a: StringProperty(name="角色 A", default="Char_A")
    char_b: StringProperty(name="角色 B", default="Char_B")
    obj_a: PointerProperty(name="物体 A", type=Object, poll=_poll_mesh_object)
    obj_b: PointerProperty(name="物体 B", type=Object, poll=_poll_mesh_object)
    enabled: BoolProperty(name="启用规则", default=True)


class TakeYourSpaceSettings(PropertyGroup):
    """Scene-level Take Your Space configuration."""

    build_token: StringProperty(options={"HIDDEN"})
    solver_mode: EnumProperty(
        name="求解模式",
        description="在轻量优先级单向模式与中央双向互压模式之间自由切换",
        items=SOLVER_MODE_ITEMS,
        default="PRIORITY",
    )
    contact_algorithm: EnumProperty(
        name="挤压算法",
        description="切换“射线夹心压薄”（防细手翻背与双面厚壳保序）或“表面近距投影”（快速平滑）",
        items=CONTACT_ALGORITHM_ITEMS,
        default="RAY_SANDWICH",
    )
    fast_preview: BoolProperty(
        name="快速预览（单向）",
        description="仅修正一次，跳过平滑与重复迭代。也会影响渲染，定稿前请关闭并重新构建",
        default=False,
    )
    solver_iterations: IntProperty(
        name="松弛迭代次数",
        description="松弛平滑轮数（外加 1 轮最终表面修正；默认 1 即可获得 2 轮解算，兼顾高速与平滑）",
        default=1,
        min=1,
        max=5,
    )
    enable_self_character: BoolProperty(
        name="启用单人同角色按压",
        description="允许同一角色的外压肢体组（如手部）按压自己的衣物",
        default=True,
    )
    enable_body_to_body: BoolProperty(
        name="启用人体间互压",
        description="允许不同角色的人体之间相互挤压（默认关闭，需要身体软肉互压时开启）",
        default=False,
    )
    items: CollectionProperty(type=TakeYourSpaceItem)
    active_item_index: IntProperty(name="当前选中条目", default=0)

    ignore_pairs: CollectionProperty(type=TakeYourSpaceIgnorePair)
    active_ignore_index: IntProperty(name="当前选中白名单规则", default=0)

    bake_frame_start: IntProperty(
        name="起始帧",
        description="烘焙或防交叉解算的起始帧（设为 0 则自动采用场景起始帧）",
        default=1,
        min=0,
    )
    bake_frame_end: IntProperty(
        name="结束帧",
        description="烘焙或防交叉解算的结束帧（设为 0 则自动采用场景结束帧）",
        default=250,
        min=0,
    )
    bake_frame_step: IntProperty(
        name="帧步长",
        description="每隔几帧采样一个形态键（1 = 逐帧精确烘焙）",
        default=1,
        min=1,
        max=10,
    )
    bake_use_scene_range: BoolProperty(
        name="使用场景时间轴范围",
        description="自动同步场景的 Frame Start / Frame End",
        default=True,
    )
    bake_disable_live_modifier: BoolProperty(
        name="烘焙后自动关闭实时修改器",
        description="防止形态键烘焙结果与实时 Take Your Space 修改器双重叠加",
        default=True,
    )
    bake_only_selected: BoolProperty(
        name="仅烘焙选中物体",
        description="勾选后仅烘焙当前选中的已登记物体；取消勾选则烘焙全部受压物体",
        default=False,
    )
    alembic_filepath: StringProperty(
        name="Alembic 导出路径",
        description="导出的 .abc 顶点缓存文件路径",
        default="//takeyourspace_cache.abc",
        subtype="FILE_PATH",
    )

    overflow_return_mode: EnumProperty(
        name="反向动作回归模式",
        description="独立按帧停止投影，不读取区域深度或最小厚度",
        items=OVERFLOW_RETURN_MODE_ITEMS,
        default="IMMEDIATE_REVERSE",
    )
    overflow_margin: FloatProperty(
        name="防交叉停止间隙",
        description="模型表面距离碰撞体小于该值时即判定接触并阻停继续穿入（场景单位）",
        default=0.0015,
        min=0.0,
        max=50.0,
        precision=4,
        subtype="DISTANCE",
    )
    overflow_release_blend: FloatProperty(
        name="反向恢复平滑度",
        description="仅即时反向模式：反向脱离后每帧吸收剩余溢出距离的比例（1.0=优先抵消溢出）",
        default=0.35,
        min=0.0,
        max=1.0,
        subtype="FACTOR",
    )

    last_check: StringProperty(name="最近帧检查", default="")
    last_build_summary: StringProperty(
        name="最近构建摘要",
        default="尚未构建管线",
    )


CLASSES = (
    TakeYourSpaceBoneRegion,
    TakeYourSpaceItem,
    TakeYourSpaceIgnorePair,
    TakeYourSpaceSettings,
)


def register() -> None:
    for cls in CLASSES:
        bpy.utils.register_class(cls)
    bpy.types.Scene.takeyourspace = PointerProperty(type=TakeYourSpaceSettings)


def unregister() -> None:
    if hasattr(bpy.types.Scene, "takeyourspace"):
        del bpy.types.Scene.takeyourspace
    for cls in reversed(CLASSES):
        bpy.utils.unregister_class(cls)
