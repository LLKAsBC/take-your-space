# SPDX-License-Identifier: GPL-3.0-or-later
"""Construct the weighted subcutaneous bone depth field in Geometry Nodes without mutating source meshes."""


def regions(item):
    return {r.vgroup.strip(): r.max_depth for r in item.bone_regions if r.enabled and r.vgroup.strip()}


def depth_field(g, item):
    base = item.max_compress_depth
    rules = regions(item)
    if not rules:
        return base
    weights = total = 0.0
    for name, d in rules.items():
        w = g.attr(name)
        weights = g.math("ADD", weights, w)
        total = g.math("ADD", total, g.math("MULTIPLY", w, d))
    rest = g.math("MAXIMUM", 0.0, g.math("SUBTRACT", 1.0, weights))
    total = g.math("ADD", total, g.math("MULTIPLY", rest, base))
    return g.math("DIVIDE", total, g.math("MAXIMUM", 1.0, weights))
