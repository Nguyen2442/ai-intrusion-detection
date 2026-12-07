"""Unit tests for RoI validation, coordinate conversion, and Shapely evaluation."""

import pytest

from intrusion.domain import AnchorStrategy, CoordMode, RoiConfig, RoiShape
from intrusion.geometry import CompiledRoi, normalize_points, resolve_points_px


def test_rectangle_two_point_expansion_and_normalization() -> None:
    roi = RoiConfig(
        id="zone_rect",
        name="Rect Zone",
        shape=RoiShape.RECTANGLE,
        coord_mode=CoordMode.NORMALIZED,
        points=[(0.8, 0.7), (0.2, 0.3)],  # reversed corners should auto-sort
    )
    assert roi.points == [(0.2, 0.3), (0.8, 0.3), (0.8, 0.7), (0.2, 0.7)]

    pts_px = resolve_points_px(roi, 1000, 500)
    assert pts_px == [(200.0, 150.0), (800.0, 150.0), (800.0, 350.0), (200.0, 350.0)]
    back = normalize_points(pts_px, 1000, 500)
    assert back == [(0.2, 0.3), (0.8, 0.3), (0.8, 0.7), (0.2, 0.7)]


def test_polygon_validation_rejects_under_3_points() -> None:
    with pytest.raises(ValueError):
        RoiConfig(
            id="bad_poly",
            name="Bad",
            shape=RoiShape.POLYGON,
            points=[(0.1, 0.1), (0.5, 0.5)],
        )


def test_bottom_center_vs_center_strategies() -> None:
    roi = RoiConfig(
        id="floor_zone",
        name="Floor Zone",
        shape=RoiShape.RECTANGLE,
        coord_mode=CoordMode.PIXEL,
        points=[(200, 300), (400, 400)],
        anchor_strategy=AnchorStrategy.BOTTOM_CENTER,
        boundary_margin_px=0.0,
    )
    compiled = CompiledRoi(roi, 1000, 500)
    # Person tall bbox: head is above zone (y1=100), feet are inside zone (y2=350)
    tall_person = (280.0, 100.0, 320.0, 350.0)
    assert compiled.evaluate(tall_person, already_inside=False).is_inside is True

    roi_center = roi.model_copy(update={"anchor_strategy": AnchorStrategy.CENTER})
    compiled_center = CompiledRoi(roi_center, 1000, 500)
    # Center is (300, 225) which is above y=300
    assert compiled_center.evaluate(tall_person, already_inside=False).is_inside is False


def test_bbox_overlap_handles_large_lying_person_or_truck() -> None:
    roi = RoiConfig(
        id="center_box",
        name="Center",
        shape=RoiShape.RECTANGLE,
        coord_mode=CoordMode.PIXEL,
        points=[(300, 200), (600, 400)],
        anchor_strategy=AnchorStrategy.BBOX_OVERLAP,
        min_overlap_ratio=0.30,
        exit_overlap_ratio=0.10,
        boundary_margin_px=0.0,
    )
    compiled = CompiledRoi(roi, 1000, 500)
    # Wide lying bbox overlapping 50% of its area inside the zone
    wide_bbox = (450.0, 250.0, 750.0, 350.0)
    res = compiled.evaluate(wide_bbox, already_inside=False)
    assert res.ioa == pytest.approx(0.5, abs=1e-3)
    assert res.is_inside is True

    # Small graze (10% overlap) should NOT trigger entry, though would stay if already inside
    graze_bbox = (570.0, 250.0, 870.0, 350.0)
    assert compiled.evaluate(graze_bbox, already_inside=False).is_inside is False
    assert compiled.evaluate(graze_bbox, already_inside=True).is_inside is True


def test_boundary_spatial_hysteresis_prevents_flicker() -> None:
    roi = RoiConfig(
        id="gate",
        name="Gate",
        shape=RoiShape.POLYGON,
        coord_mode=CoordMode.PIXEL,
        points=[(200, 200), (400, 200), (400, 400), (200, 400)],
        anchor_strategy=AnchorStrategy.BOTTOM_CENTER,
        boundary_margin_px=15.0,
    )
    compiled = CompiledRoi(roi, 800, 600)
    # Step 5px outside the right boundary (x=405)
    near_edge_bbox = (385.0, 220.0, 425.0, 300.0)  # bottom center at (405, 300)
    assert compiled.evaluate(near_edge_bbox, already_inside=False).is_inside is False
    # Because already_inside=True uses 15px outer margin, it remains inside without flickering
    assert compiled.evaluate(near_edge_bbox, already_inside=True).is_inside is True

    # Step 25px outside the boundary (x=425) -> genuinely exited
    far_outside_bbox = (405.0, 220.0, 445.0, 300.0)  # bottom center at (425, 300)
    assert compiled.evaluate(far_outside_bbox, already_inside=True).is_inside is False


def test_concave_polygon_support() -> None:
    # L-shaped concave polygon
    roi = RoiConfig(
        id="l_shape",
        name="L-Shape",
        shape=RoiShape.POLYGON,
        coord_mode=CoordMode.PIXEL,
        points=[(100, 100), (300, 100), (300, 200), (200, 200), (200, 300), (100, 300)],
        anchor_strategy=AnchorStrategy.BOTTOM_CENTER,
        boundary_margin_px=0.0,
    )
    compiled = CompiledRoi(roi, 500, 500)
    assert compiled.evaluate((130, 150, 170, 250), already_inside=False).is_inside is True
    # Hollow cutout at (250, 250) must be outside
    assert compiled.evaluate((230, 150, 270, 250), already_inside=False).is_inside is False
