# SPDX-License-Identifier: GPL-3.0-or-later
"""Whitelist and collision-pair filtering rules for Take Your Space (Priority & Mutual modes)."""

from __future__ import annotations

from collections.abc import Iterable

from ..properties import TakeYourSpaceIgnorePair, TakeYourSpaceItem, TakeYourSpaceSettings


def is_pair_whitelisted(
    item_a: TakeYourSpaceItem,
    item_b: TakeYourSpaceItem,
    ignore_pairs: Iterable[TakeYourSpaceIgnorePair],
) -> bool:
    """Return True if item_a and item_b must ignore each other under active whitelist rules."""
    if not item_a.enabled or not item_b.enabled:
        return True
    if item_a.obj is None or item_b.obj is None:
        return True

    char_a = item_a.character_id.strip()
    char_b = item_b.character_id.strip()

    for rule in ignore_pairs:
        if not rule.enabled:
            continue
        if rule.mode == "CHARACTER":
            ra = rule.char_a.strip()
            rb = rule.char_b.strip()
            if not ra or not rb:
                continue
            if (char_a == ra and char_b == rb) or (char_a == rb and char_b == ra):
                return True
        elif rule.mode == "OBJECT":
            if rule.obj_a is None or rule.obj_b is None:
                continue
            if (item_a.obj == rule.obj_a and item_b.obj == rule.obj_b) or (
                item_a.obj == rule.obj_b and item_b.obj == rule.obj_a
            ):
                return True
    return False


def compute_mutual_yield_alpha(stiffness_target: float, stiffness_collider: float) -> float:
    """
    Compute the compliance yield fraction alpha in [0.0, 1.0] taken by `target`
    when contacting `collider` in CENTRAL_MUTUAL mode:
      w_t = 1 - k_t, w_c = 1 - k_c
      alpha = w_t / (w_t + w_c)
    """
    w_t = max(0.0, 1.0 - float(stiffness_target))
    w_c = max(0.0, 1.0 - float(stiffness_collider))
    if w_t <= 1e-5:
        return 0.0
    denom = w_t + w_c
    if denom <= 1e-6:
        return 0.0
    return max(0.0, min(1.0, w_t / denom))


def resolve_priority_colliders(
    target: TakeYourSpaceItem,
    settings: TakeYourSpaceSettings,
) -> tuple[list[TakeYourSpaceItem], list[TakeYourSpaceItem], list[tuple[TakeYourSpaceItem, float]]]:
    """Resolve strictly cycle-free collider inputs for `target` in PRIORITY mode."""
    inner_supports: list[TakeYourSpaceItem] = []
    self_outer_limbs: list[TakeYourSpaceItem] = []
    outer_colliders: list[tuple[TakeYourSpaceItem, float]] = []

    if not target.enabled or target.obj is None:
        return inner_supports, self_outer_limbs, outer_colliders

    t_char = target.character_id.strip()
    t_stiff = float(target.stiffness)

    for other in settings.items:
        if other.obj is None or other.obj == target.obj:
            continue
        if is_pair_whitelisted(target, other, settings.ignore_pairs):
            continue

        o_char = other.character_id.strip()
        o_stiff = float(other.stiffness)
        same_char = bool(t_char and o_char and t_char == o_char)

        strictly_harder = o_stiff > (t_stiff + 1e-4)

        if same_char:
            if target.role == "CLOTH" and other.role == "BODY" and strictly_harder:
                inner_supports.append(other)
                if settings.enable_self_character and other.outer_limb_vgroup.strip():
                    self_outer_limbs.append(other)
            elif strictly_harder:
                outer_colliders.append((other, 1.0))
            continue

        if not strictly_harder:
            continue

        if target.role == "BODY" and other.role == "BODY" and not settings.enable_body_to_body:
            continue

        outer_colliders.append((other, 1.0))

    return inner_supports, self_outer_limbs, outer_colliders


def resolve_mutual_colliders(
    target: TakeYourSpaceItem,
    settings: TakeYourSpaceSettings,
) -> tuple[list[TakeYourSpaceItem], list[TakeYourSpaceItem], list[tuple[TakeYourSpaceItem, float]]]:
    """Resolve bidirectional weighted collider inputs for `target` in CENTRAL_MUTUAL mode."""
    inner_supports: list[TakeYourSpaceItem] = []
    self_outer_limbs: list[TakeYourSpaceItem] = []
    outer_colliders: list[tuple[TakeYourSpaceItem, float]] = []

    if not target.enabled or target.obj is None:
        return inner_supports, self_outer_limbs, outer_colliders

    t_char = target.character_id.strip()
    t_stiff = float(target.stiffness)
    if t_stiff >= 0.9999:
        return inner_supports, self_outer_limbs, outer_colliders

    for other in settings.items:
        if other.obj is None or other.obj == target.obj:
            continue
        if is_pair_whitelisted(target, other, settings.ignore_pairs):
            continue

        o_char = other.character_id.strip()
        o_stiff = float(other.stiffness)
        same_char = bool(t_char and o_char and t_char == o_char)

        alpha = compute_mutual_yield_alpha(t_stiff, o_stiff)
        if alpha <= 1e-5:
            continue

        if same_char:
            if target.role == "CLOTH" and other.role == "BODY":
                inner_supports.append(other)
                if settings.enable_self_character and other.outer_limb_vgroup.strip():
                    self_outer_limbs.append(other)
            elif target.role == "BODY" and other.role == "CLOTH":
                if o_stiff >= max(0.25, t_stiff * 0.5):
                    outer_colliders.append((other, alpha))
            else:
                outer_colliders.append((other, alpha))
            continue

        if target.role == "BODY" and other.role == "BODY" and not settings.enable_body_to_body:
            continue

        outer_colliders.append((other, alpha))

    return inner_supports, self_outer_limbs, outer_colliders
