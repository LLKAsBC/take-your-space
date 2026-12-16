# SPDX-License-Identifier: GPL-3.0-or-later
"""Geometry Nodes compiler for Take Your Space (Blender 5.0+).

Supports two user-selectable contact compression algorithms inside a unified,
token-owned, world-space, per-collider node architecture:
  - RAY_SANDWICH: Raycast from inner body support toward cloth against each outer
    collider with strictly monotonic compression `u * d / sqrt(u^2 + d^2)` (prevents
    thin hands/fingers from flipping cloth to the back of the hand and preserves
    positive layer spacing on thick double-sided shells), followed by surface
    projection fallback and inner support guard.
  - SURFACE_PROJECTION: Fast, smooth per-object world-space nearest-surface
    projection with C1 contact transition and bounded backface cone.
"""

from __future__ import annotations

from collections import deque

import bpy

from .bone_depth import depth_field
from .whitelist import compute_mutual_yield_alpha

OWNER = "_takeyourspace_build"
COMPRESS_ATTR_NAME = "tys_compress_factor"
ORIGIN = ".tys_reference"
MID = ".tys_part"
PIN_OVERLAP = ".tys_pin_overlap"
TARGET_GROUP_PREFIX = "TYS_Target_"


class Graph:
    def __init__(self, name, token):
        self.tree = tree = bpy.data.node_groups.new(name, "GeometryNodeTree")
        tree[OWNER] = token
        for direction in ("INPUT", "OUTPUT"):
            tree.interface.new_socket(name="Geometry", in_out=direction, socket_type="NodeSocketGeometry")
        self.start = self.new("NodeGroupInput").outputs["Geometry"]
        self.end = self.new("NodeGroupOutput")
        self.pos = self.new("GeometryNodeInputPosition").outputs[0]

    def new(self, kind, **attrs):
        n = self.tree.nodes.new(kind)
        for k, v in attrs.items():
            setattr(n, k, v)
        return n

    def wire(self, n, idx, value):
        socket = n.inputs[idx]
        if isinstance(value, bpy.types.NodeSocket):
            self.tree.links.new(value, socket)
        else:
            socket.default_value = value

    def op(self, kind, inputs, out=0, **attrs):
        n = self.new(kind, **attrs)
        for k, v in inputs.items():
            self.wire(n, k, v)
        return n.outputs[out]

    def end_graph(self, geo):
        self.wire(self.end, 0, geo)
        # Order nodes topologically for clean inspection in Geometry Nodes editor.
        levels = {n: 0 for n in self.tree.nodes}
        incoming = {n: 0 for n in levels}
        edges = {n: [] for n in levels}
        for link in self.tree.links:
            incoming[link.to_node] += 1
            edges[link.from_node].append(link.to_node)
        todo = deque(n for n in levels if incoming[n] == 0)
        while todo:
            n = todo.popleft()
            for dest in edges[n]:
                levels[dest] = max(levels[dest], levels[n] + 1)
                incoming[dest] -= 1
                if incoming[dest] == 0:
                    todo.append(dest)
        rows = {}
        for n, i in levels.items():
            n.location = (i * 225, -rows.get(i, 0) * 370)
            rows[i] = rows.get(i, 0) + 1
        return self.tree

    def math(self, op, a, b=None):
        args = {0: a}
        if b is not None:
            args[1] = b
        return self.op("ShaderNodeMath", args, operation=op)

    def clamp(self, val, lo=0.0, hi=1.0):
        return self.op("ShaderNodeClamp", {"Value": val, "Min": lo, "Max": hi})

    def vec(self, op, a, b=None):
        args = {0: a}
        if b is not None:
            args["Scale" if op == "SCALE" else 1] = b
        return self.op(
            "ShaderNodeVectorMath",
            args,
            1 if op in ("DOT_PRODUCT", "LENGTH", "DISTANCE") else 0,
            operation=op,
        )

    def compare(self, op, a, b, dtype="FLOAT"):
        n = self.new("FunctionNodeCompare", data_type=dtype, operation=op)
        cast = int if dtype == "INT" else float
        for name, v in (("A", a), ("B", b)):
            idx = next(i for i, s in enumerate(n.inputs) if s.name == name and s.enabled)
            self.wire(n, idx, v if isinstance(v, bpy.types.NodeSocket) else cast(v))
        return n.outputs[0]

    def both(self, a, b):
        return self.op("FunctionNodeBooleanMath", {0: a, 1: b}, operation="AND")

    def either(self, a, b):
        return self.op("FunctionNodeBooleanMath", {0: a, 1: b}, operation="OR")

    def invert(self, a):
        return self.op("FunctionNodeBooleanMath", {0: a}, operation="NOT")

    def choose(self, condition, no, yes, kind="FLOAT"):
        return self.op("GeometryNodeSwitch", {"Switch": condition, "False": no, "True": yes}, input_type=kind)

    def attr(self, name, kind="FLOAT"):
        return self.op("GeometryNodeInputNamedAttribute", {"Name": name}, data_type=kind)

    def store(self, geo, name, value, kind="FLOAT"):
        return self.op(
            "GeometryNodeStoreNamedAttribute",
            {"Geometry": geo, "Name": name, "Value": value},
            domain="POINT",
            data_type=kind,
        )

    def remove(self, geo, name):
        return self.op("GeometryNodeRemoveAttribute", {"Geometry": geo, "Name": name})

    def setpos(self, geo, pos, selection=True):
        return self.op("GeometryNodeSetPosition", {"Geometry": geo, "Selection": selection, "Position": pos})

    def transform(self, geo, matrix):
        point = self.op("FunctionNodeTransformPoint", {"Vector": self.pos, "Transform": matrix})
        return self.setpos(geo, point)

    def relative(self, obj):
        return self.op("GeometryNodeObjectInfo", {"Object": obj}, "Geometry", transform_space="RELATIVE")

    def join(self, parts):
        if len(parts) == 1:
            return parts[0]
        n = self.new("GeometryNodeJoinGeometry")
        for part in parts:
            self.wire(n, 0, part)
        return n.outputs[0]

    def split(self, geo, name):
        sel = self.compare("GREATER_THAN", self.attr(name), 0.25)
        n = self.new("GeometryNodeSeparateGeometry", domain="FACE")
        self.wire(n, 0, geo)
        self.wire(n, 1, sel)
        return n.outputs["Inverted"], n.outputs["Selection"]

    def nearest(self, geo):
        n = self.new("GeometryNodeProximity", target_element="FACES")
        self.wire(n, "Geometry", geo)
        self.wire(n, "Sample Position", self.pos)
        return n.outputs

    def face_normal_at(self, surface):
        normal = self.new("GeometryNodeInputNormal").outputs["Normal"]
        face = self.op(
            "GeometryNodeFieldOnDomain", {"Value": normal}, data_type="FLOAT_VECTOR", domain="FACE"
        )
        return self.op(
            "GeometryNodeSampleNearestSurface",
            {"Mesh": surface, "Value": face, "Sample Position": self.pos},
            data_type="FLOAT_VECTOR",
        )

    def _effective_share(self, share, full):
        if full is True or share == 1.0:
            return 1.0
        if isinstance(full, bpy.types.NodeSocket):
            return self.choose(full, share, 1.0)
        return share

    def project(self, geo, surface, margin, limit, share=1.0, soft=0.0, reverse=False, full=False, gate=None):
        """One-sided point/face projection with a bounded backface cone for open meshes."""
        p = self.nearest(surface)
        d = p["Distance"]
        n = self.face_normal_at(surface)
        if reverse:
            n = self.vec("SCALE", n, -1.0)
        offset = self.vec("SUBTRACT", self.pos, p["Position"])
        dot = self.vec("DOT_PRODUCT", offset, n)
        inside = self.compare("LESS_THAN", dot, 0.0)
        signed = self.choose(inside, d, self.math("MULTIPLY", d, -1.0))
        valid = self.both(p["Is Valid"], self.compare("LESS_THAN", signed, margin + soft))
        valid = self.both(valid, self.compare("LESS_THAN", d, max(limit, margin + soft + 1e-6)))
        back = self.compare("LESS_THAN", dot, self.math("MULTIPLY", d, -0.35))
        front = self.compare("GREATER_EQUAL", dot, 0.0)
        valid = self.both(valid, self.either(back, front))
        if gate is not None:
            valid = self.both(valid, gate)
        direction = self.choose(
            self.compare("GREATER_THAN", dot, 1e-7), n, self.vec("NORMALIZE", offset), "VECTOR"
        )
        gap = margin
        if soft > 0:
            t = self.math("MAXIMUM", 0.0, self.math("SUBTRACT", signed, margin - soft))
            gap = self.math("ADD", margin, self.math("MULTIPLY", self.math("MULTIPLY", t, t), 0.25 / soft))
        goal = self.vec("ADD", p["Position"], self.vec("SCALE", direction, gap))
        eff = self._effective_share(share, full)
        if eff != 1.0:
            goal = self.vec("ADD", self.pos, self.vec("SCALE", self.vec("SUBTRACT", goal, self.pos), eff))
        return self.setpos(geo, goal, valid)

    def ray_sandwich(
        self,
        geo,
        inner_surface,
        outer_surface,
        margin_in,
        margin_out,
        thick_pad,
        *,
        monotonic=True,
        share=1.0,
        full=False,
    ):
        """
        Cast a ray from inner body support toward each cloth vertex against `outer_surface`.
        Guarantees thin hands/fingers compress cloth underneath the palm (never flipping to
        the back of the hand) and preserves strict layer order on thick double-sided shells.
        Returns `(updated_geo, pin_overlap_bool_socket)`.
        """
        pin = self.nearest(inner_surface)
        n_in = self.face_normal_at(inner_surface)
        v_from_in = self.vec("SUBTRACT", self.pos, pin["Position"])
        dot_in = self.vec("DOT_PRODUCT", v_from_in, n_in)
        l_in = pin["Distance"]

        use_vdiff = self.both(
            self.compare("GREATER_THAN", l_in, 1e-5),
            self.compare("GREATER_THAN", dot_in, 1e-5),
        )
        ray_dir = self.choose(use_vdiff, n_in, self.vec("NORMALIZE", v_from_in), "VECTOR")
        is_in_inside = self.compare("LESS_THAN", dot_in, 0.0)
        l_eff = self.choose(is_in_inside, l_in, 0.0)

        ray_eps = 0.0005
        ray_start = self.vec("ADD", pin["Position"], self.vec("SCALE", ray_dir, ray_eps))
        pad_eff = max(float(thick_pad), 0.0)
        ray_len = self.math("ADD", l_eff, margin_out + pad_eff)

        rc = self.new("GeometryNodeRaycast")
        self.wire(rc, "Target Geometry", outer_surface)
        self.wire(rc, "Source Position", ray_start)
        self.wire(rc, "Ray Direction", ray_dir)
        self.wire(rc, "Ray Length", ray_len)

        is_hit = rc.outputs["Is Hit"]
        hit_dot = self.vec("DOT_PRODUCT", ray_dir, rc.outputs["Hit Normal"])
        pin_overlap = self.both(is_hit, self.compare("GREATER_THAN", hit_dot, 0.0))

        g_hit_raw = self.math("ADD", rc.outputs["Hit Distance"], ray_eps)
        g_gap = self.choose(pin_overlap, g_hit_raw, 0.0)

        g_avail = self.math("MAXIMUM", margin_in + 0.0002, self.math("SUBTRACT", g_gap, margin_out))

        if monotonic:
            d_head = self.math("MAXIMUM", 0.0002, self.math("SUBTRACT", g_avail, margin_in))
            u_orig = self.math("MAXIMUM", 0.0, self.math("SUBTRACT", l_eff, margin_in))
            u_sq = self.math("MULTIPLY", u_orig, u_orig)
            d_sq = self.math("MULTIPLY", d_head, d_head)
            denom = self.math("SQRT", self.math("ADD", self.math("ADD", u_sq, d_sq), 1e-12))
            l_sq = self.math("ADD", margin_in, self.math("DIVIDE", self.math("MULTIPLY", u_orig, d_head), denom))

            if pad_eff > 1e-6:
                fade_raw = self.clamp(self.math("DIVIDE", self.math("SUBTRACT", ray_len, g_gap), pad_eff), 0.0, 1.0)
                fade = self.math(
                    "MULTIPLY",
                    self.math("MULTIPLY", fade_raw, fade_raw),
                    self.math("SUBTRACT", 3.0, self.math("MULTIPLY", 2.0, fade_raw)),
                )
                one_minus = self.math("SUBTRACT", 1.0, fade)
                l_blended = self.math(
                    "ADD",
                    self.math("MULTIPLY", l_eff, one_minus),
                    self.math("MULTIPLY", l_sq, fade),
                )
                l_full = self.math("MINIMUM", l_eff, l_blended)
            else:
                l_full = self.math("MINIMUM", l_eff, l_sq)
        else:
            l_full = self.math("MINIMUM", l_eff, g_avail)

        eff = self._effective_share(share, full)
        if eff != 1.0:
            l_target = self.math("ADD", l_eff, self.math("MULTIPLY", self.math("SUBTRACT", l_full, l_eff), eff))
        else:
            l_target = l_full

        goal = self.vec("ADD", pin["Position"], self.vec("SCALE", ray_dir, l_target))
        active = self.both(pin["Is Valid"], is_hit)
        geo = self.setpos(geo, goal, active)
        return geo, self.both(pin["Is Valid"], pin_overlap)


def inputs(g, item, plan, geometry, participants=()):
    """Keep contacts separate so a nearby innocent surface cannot hide a penetrating one."""
    inner, limbs, outer = plan
    limb_objs = {s.obj for s in limbs}
    ins = []
    outs = []
    for support in inner:
        surface = geometry[support.obj]
        if support.obj in limb_objs:
            surface, arm = g.split(surface, support.outer_limb_vgroup.strip())
            outs.append((arm, 1.0, False))
        shares = support.obj in participants and item.stiffness >= max(0.25, support.stiffness * 0.5)
        weight = compute_mutual_yield_alpha(item.stiffness, support.stiffness) if shares else 1.0
        ins.append((surface, weight, False))
    for other, alpha in outer:
        reverse = (
            item.role == "BODY"
            and other.role == "CLOTH"
            and item.character_id.strip() == other.character_id.strip()
            and other.cloth_mesh_type != "THICK_SHELL"
            and (
                other.obj in participants
                or not any(m.type == "SOLIDIFY" and m.show_viewport for m in other.obj.modifiers)
            )
        )
        outs.append((geometry[other.obj], alpha, reverse))
    return ins, outs


def project_all(g, geo, item, surfaces, solid, *, first, algorithm="RAY_SANDWICH", full=False):
    ins, outs = surfaces
    tin, tout = solid
    m_out = item.margin_outer + tout * item.min_thickness_ratio
    m_in = item.margin_inner + tin * item.min_thickness_ratio

    use_ray = algorithm == "RAY_SANDWICH" and bool(ins) and bool(outs)
    had_pin_attr = False

    if use_ray:
        inner_union = g.join([s for s, _, _ in ins])
        use_monotonic = item.cloth_mesh_type == "THICK_SHELL" or item.thickness_pad > 1e-6
        pin_any = None
        for surface, share, reverse in outs:
            if reverse:
                continue
            geo, pin_ov = g.ray_sandwich(
                geo,
                inner_union,
                surface,
                m_in,
                m_out,
                item.thickness_pad,
                monotonic=use_monotonic,
                share=share,
                full=full,
            )
            pin_any = pin_ov if pin_any is None else g.either(pin_any, pin_ov)
        if pin_any is not None:
            geo = g.store(geo, PIN_OVERLAP, pin_any, "BOOLEAN")
            had_pin_attr = True

    # Surface projection pass:
    # - In SURFACE_PROJECTION mode: primary solver for all outer & inner surfaces.
    # - In RAY_SANDWICH mode: handles loose hems outside inner rays, non-inner targets (e.g., skin),
    #   and inner support guard, while suppressing negative-gap flip on pinched points.
    gate_not_pin = g.invert(g.attr(PIN_OVERLAP, "BOOLEAN")) if had_pin_attr else None
    outer_soft = 0.0 if use_ray else (item.thickness_pad * 0.5 if first and ins else 0.0)

    for surface, share, reverse in outs:
        geo = g.project(
            geo,
            surface,
            m_out,
            item.contact_range,
            share,
            outer_soft,
            reverse,
            full=full,
            gate=gate_not_pin,
        )

    for surface, share, reverse in ins:
        geo = g.project(
            geo,
            surface,
            m_in,
            item.contact_range,
            share,
            0.0,
            reverse,
            full=full,
        )

    if had_pin_attr:
        geo = g.remove(geo, PIN_OVERLAP)
    return geo


def smooth_steps(item):
    return max(item.smooth_iterations, 3 if item.cloth_mesh_type == "PLEATED" else 0)


def relax(g, geo, item, orig, selection=True):
    count = smooth_steps(item)
    if not count:
        return geo
    delta = g.vec("SUBTRACT", g.pos, orig)
    blurred = g.op(
        "GeometryNodeBlurAttribute",
        {"Value": delta, "Iterations": count, "Weight": 0.65},
        data_type="FLOAT_VECTOR",
    )
    return g.setpos(geo, g.vec("ADD", orig, blurred), selection)


def active_mask(g, item):
    if not item.whitelist_vgroup.strip():
        return 1.0
    return g.math("SUBTRACT", 1.0, g.attr(item.whitelist_vgroup.strip()))


def constrain(g, geo, item, orig):
    delta = g.vec("SUBTRACT", g.pos, orig)
    length = g.vec("LENGTH", delta)
    depth = depth_field(g, item)
    ratio = g.math("MINIMUM", 1.0, g.math("DIVIDE", depth, g.math("MAXIMUM", length, 1e-9)))
    if item.whitelist_vgroup.strip():
        ratio = g.math("MULTIPLY", ratio, active_mask(g, item))
    return g.setpos(geo, g.vec("ADD", orig, g.vec("SCALE", delta, ratio)))


def thickness(g, geo, item, surfaces, solid):
    factor = 1.0
    for contacts, pad, margin in zip(surfaces, solid, (item.margin_inner, item.margin_outer)):
        if pad <= 1e-8:
            continue
        for surf, _, _ in contacts:
            p = g.nearest(surf)
            avail = g.math("SUBTRACT", p["Distance"], margin)
            f = g.math("DIVIDE", avail, pad)
            factor = g.math("MINIMUM", factor, g.choose(p["Is Valid"], 1.0, f))
    factor = g.math("MAXIMUM", factor, item.min_thickness_ratio)
    if item.whitelist_vgroup.strip():
        factor = g.math(
            "SUBTRACT", 1.0, g.math("MULTIPLY", active_mask(g, item), g.math("SUBTRACT", 1.0, factor))
        )
    return g.store(geo, COMPRESS_ATTR_NAME, factor)


def build_target(item, plan, iterations, solid, token, *, algorithm="RAY_SANDWICH", fast=False):
    g = Graph(TARGET_GROUP_PREFIX + item.obj.name, token)
    me = g.new("GeometryNodeSelfObject").outputs[0]
    matrix = g.op("GeometryNodeObjectInfo", {"Object": me}, "Transform", transform_space="ORIGINAL")
    inv = g.op("FunctionNodeInvertMatrix", {0: matrix})
    geo = g.transform(g.start, matrix)
    geometry = {
        x.obj: g.transform(g.relative(x.collider_proxy or x.obj), matrix)
        for x in [*plan[0], *(it for it, _ in plan[2])]
    }
    surfaces = inputs(g, item, plan, geometry)
    geo = g.store(geo, ORIGIN, g.pos, "FLOAT_VECTOR")
    orig = g.attr(ORIGIN, "FLOAT_VECTOR")
    geo = project_all(g, geo, item, surfaces, solid, first=True, algorithm=algorithm)
    if not fast and (smooth_steps(item) or sum(map(len, surfaces)) > 1):
        for _ in range(iterations):
            geo = relax(g, geo, item, orig)
            geo = project_all(g, geo, item, surfaces, solid, first=False, algorithm=algorithm)
    geo = constrain(g, geo, item, orig)
    if any(solid):
        geo = thickness(g, geo, item, surfaces, solid)
    geo = g.remove(geo, ORIGIN)
    return g.end_graph(g.transform(geo, inv))
