# SPDX-License-Identifier: GPL-3.0-or-later
"""Coupled Jacobi mutual solver in world space, using pre-contact sources for active parts."""

import bpy

from .gn_builder import (
    COMPRESS_ATTR_NAME,
    MID,
    ORIGIN,
    OWNER,
    TARGET_GROUP_PREFIX,
    Graph,
    constrain,
    inputs,
    project_all,
    relax,
    thickness,
)


def _source(scene, obj, token, pre):
    src = obj.copy()
    src.name = "TYS_Src_" + obj.name
    src[OWNER] = token
    scene.collection.objects.link(src)
    for m in list(src.modifiers)[pre:]:
        src.modifiers.remove(m)
    src.constraints.clear()
    src.parent = None
    c = src.constraints.new("COPY_TRANSFORMS")
    c.target = obj
    src.hide_render = True
    src.hide_set(True)
    return src


def _readback(obj, solver, mid, token, link):
    g = Graph(TARGET_GROUP_PREFIX + obj.name, token)
    part = g.compare("EQUAL", g.attr(MID, "INT"), mid, "INT")
    stream = g.op("GeometryNodeSeparateGeometry", {0: g.relative(solver), 1: part}, domain="POINT")

    def count(geo):
        return g.op("GeometryNodeAttributeDomainSize", {0: geo}, "Point Count", component="MESH")

    valid = g.compare("EQUAL", count(stream), count(g.start), "INT")
    index = g.new("GeometryNodeInputIndex").outputs[0]

    def sample(field, kind):
        return g.op(
            "GeometryNodeSampleIndex",
            {"Geometry": stream, "Value": field, "Index": index},
            data_type=kind,
            domain="POINT",
        )

    geo = g.setpos(g.start, sample(g.pos, "FLOAT_VECTOR"), valid)
    if link:
        cf = sample(g.attr(COMPRESS_ATTR_NAME), "FLOAT")
        geo = g.store(geo, COMPRESS_ATTR_NAME, g.choose(valid, 1.0, cf))
    return g.end_graph(geo)


def build_mutual(scene, plans, solids, token, pre, algorithm="RAY_SANDWICH"):
    solver = bpy.data.objects.new("TYS_CentralSolver", bpy.data.meshes.new("TYS_CentralSolver_Mesh"))
    solver[OWNER] = token
    solver.data[OWNER] = token
    scene.collection.objects.link(solver)
    solver.hide_render = True
    solver.hide_set(True)
    g = Graph("TYS_CentralSolver_Tree", token)
    rin = g.new("GeometryNodeRepeatInput")
    rout = g.new("GeometryNodeRepeatOutput")
    rin.pair_with_output(rout)
    for idx in range(1, len(plans)):
        rout.repeat_items.new("GEOMETRY", f"Part_{idx}")
    steps = scene.takeyourspace.solver_iterations + 3
    g.wire(rin, "Iterations", steps)
    not_last = g.compare("LESS_THAN", rin.outputs["Iteration"], steps - 1, "INT")
    is_last = g.invert(not_last)
    live = {}
    final = {}
    for i, (obj, (_it, plan)) in enumerate(plans.items()):
        src = _source(scene, obj, token, pre[obj])
        geo = g.store(g.relative(src), ORIGIN, g.pos, "FLOAT_VECTOR")
        g.wire(rin, i + 1, geo)
        live[obj] = rin.outputs[i + 1]
        final[obj] = rout.outputs[i]
        for s in [*plan[0], *(x for x, _ in plan[2])]:
            if s.obj not in plans and s.obj not in live:
                live[s.obj] = final[s.obj] = g.relative(s.collider_proxy or s.obj)
    for i, (obj, (item, plan)) in enumerate(plans.items()):
        orig = g.attr(ORIGIN, "FLOAT_VECTOR")
        surfaces = inputs(g, item, plan, live, plans)
        # Weighted compliance on iterations 0..steps-2; full residual cleanup on final step so
        # bone-depth-clamped or whitelisted obstacles force the softer partner to absorb remainder.
        geo = project_all(g, live[obj], item, surfaces, solids[obj], first=False, algorithm=algorithm, full=is_last)
        geo = relax(g, geo, item, orig, not_last)
        g.wire(rout, i, constrain(g, geo, item, orig))
    outputs = []
    wrappers = {}
    for i, (obj, (item, plan)) in enumerate(plans.items()):
        geo = g.remove(final[obj], ORIGIN)
        if any(solids[obj]):
            geo = thickness(g, geo, item, inputs(g, item, plan, final, plans), solids[obj])
        outputs.append(g.store(geo, MID, i, "INT"))
        wrappers[obj] = _readback(obj, solver, i, token, any(solids[obj]))
    solver.modifiers.new("TYS_CentralMutualSolver", "NODES").node_group = g.end_graph(g.join(outputs))
    return wrappers
