"""Geometry of the center-out field: ring targets and the start zone."""

from __future__ import annotations

import math
import random

import pytest

from bci_mi_paradigm.paradigms.center_out.geometry import (
    Field,
    RingTarget,
    TargetBag,
)


def make_field(target_count: int = 8, **kwargs: float) -> Field:
    return Field.create(
        1280,
        800,
        target_count,
        ring_radius=kwargs.get("ring_radius", 0.6),
        target_radius=kwargs.get("target_radius", 0.09),
        start_radius=kwargs.get("start_radius", 0.12),
        angle_offset_deg=kwargs.get("angle_offset_deg", 0.0),
    )


def test_targets_sit_evenly_on_the_ring() -> None:
    field = make_field(8)
    assert field.ring_radius_px == pytest.approx(0.6 * 400)
    assert field.target_radius_px == pytest.approx(0.09 * 400)
    assert field.start_radius_px == pytest.approx(0.12 * 400)
    angles = [target.angle_deg for target in field.targets]
    assert angles == [0, 45, 90, 135, 180, 225, 270, 315]
    for target in field.targets:
        radius = math.hypot(*target.centre_px)
        assert radius == pytest.approx(field.ring_radius_px)
    assert field.targets[2].centre_px[1] == pytest.approx(field.ring_radius_px)


def test_ring_can_be_rotated() -> None:
    field = make_field(4, angle_offset_deg=30)
    assert [round(t.angle_deg, 1) for t in field.targets] == [30, 120, 210, 300]


def test_hit_testing_and_start_zone() -> None:
    field = make_field(4)
    for target in field.targets:
        assert field.target_at(*target.centre_px) == target
        edge_x = target.centre_px[0] + field.target_radius_px * 0.9
        assert field.target_at(edge_x, target.centre_px[1]) == target
    assert field.target_at(0.0, 0.0) is None
    assert field.target_at(field.window_w, 0.0) is None
    assert field.in_start(0.0, 0.0)
    assert field.in_start(field.start_radius_px * 0.9, 0.0)
    assert not field.in_start(field.start_radius_px * 1.1, 0.0)


def test_coordinate_helpers_follow_the_board_contract() -> None:
    field = make_field(4)
    assert field.norm_to_px(1.0, 1.0) == (640.0, 400.0)
    assert field.px_to_norm(640.0, 400.0) == (1.0, 1.0)
    assert field.clamp_norm(2.0, -2.0) == (1.0, -1.0)
    assert field.clamp_px(9999.0, -9999.0) == (640.0, -400.0)


def test_field_rejects_an_overlapping_ring() -> None:
    with pytest.raises(ValueError, match="outside the start zone"):
        Field.create(800, 600, 4, ring_radius=0.2, target_radius=0.09, start_radius=0.12)


@pytest.mark.parametrize(
    ("kwargs", "match"),
    [
        ({"window_w": 0}, "window size"),
        ({"target_count": 1}, "target_count"),
        ({"ring_radius": 0.0}, "ring_radius"),
        ({"target_radius": 0.0}, "target_radius"),
        ({"start_radius": 0.0}, "start_radius"),
        ({"target_count": 16, "target_radius": 0.3}, "overlap"),
    ],
)
def test_field_rejects_invalid_geometry(
    kwargs: dict[str, float], match: str
) -> None:
    base = {
        "window_w": 1280,
        "window_h": 800,
        "target_count": 8,
        "ring_radius": 0.6,
        "target_radius": 0.09,
        "start_radius": 0.12,
    }
    base.update(kwargs)
    window_w = int(base.pop("window_w"))
    window_h = int(base.pop("window_h"))
    with pytest.raises(ValueError, match=match):
        Field.create(window_w, window_h, int(base.pop("target_count")), **base)


def test_target_bag_covers_targets_without_immediate_repeats() -> None:
    bag = TargetBag(8, random.Random(3))
    drawn = [bag.next() for _ in range(8)]
    assert sorted(drawn) == list(range(8))
    assert all(a != b for a, b in zip(drawn, drawn[1:]))


def test_target_bag_avoids_the_requested_target_on_refill() -> None:
    bag = TargetBag(2, random.Random(1))
    for _ in range(20):
        first = bag.next()
        second = bag.next(avoid=first)
        assert second != first


def test_target_label_is_human_readable() -> None:
    assert RingTarget(0, 0.0, (0.0, 0.0)).label == "T1"
    assert RingTarget(11, 0.0, (0.0, 0.0)).label == "T12"
