"""Shapely-backed Region of Interest (RoI) geometry compiler and evaluator."""

from __future__ import annotations

from dataclasses import dataclass

import shapely
from shapely import Point, Polygon
from shapely.prepared import PreparedGeometry, prep

from intrusion.domain.enums import AnchorStrategy, CoordMode
from intrusion.domain.models import RoiConfig


@dataclass(frozen=True, slots=True)
class RoiEvaluation:
    """Outcome of testing one object bounding box against a compiled RoI."""

    is_inside: bool
    ioa: float  # Intersection area divided by bounding-box area
    anchor_xy: tuple[float, float]


def resolve_points_px(
    roi: RoiConfig,
    frame_width: int,
    frame_height: int,
) -> list[tuple[float, float]]:
    """Convert RoI vertices into absolute pixel coordinates for a given frame size."""
    if frame_width <= 0 or frame_height <= 0:
        raise ValueError(f"Frame dimensions must be positive, got {frame_width}x{frame_height}")

    if roi.coord_mode == CoordMode.NORMALIZED:
        return [(x * frame_width, y * frame_height) for x, y in roi.points]
    return [(float(x), float(y)) for x, y in roi.points]


def normalize_points(
    points_px: list[tuple[float, float]],
    frame_width: int,
    frame_height: int,
) -> list[tuple[float, float]]:
    """Convert pixel coordinates into clamped [0.0, 1.0] normalized coordinates."""
    if frame_width <= 0 or frame_height <= 0:
        raise ValueError(f"Frame dimensions must be positive, got {frame_width}x{frame_height}")
    return [
        (
            max(0.0, min(1.0, x / frame_width)),
            max(0.0, min(1.0, y / frame_height)),
        )
        for x, y in points_px
    ]


class CompiledRoi:
    """Pre-compiled Shapely polygon for fast per-frame intrusion geometry checks."""

    def __init__(self, config: RoiConfig, frame_width: int, frame_height: int) -> None:
        self.config = config
        self.frame_width = frame_width
        self.frame_height = frame_height

        pts = resolve_points_px(config, frame_width, frame_height)
        polygon = Polygon(pts)
        if not polygon.is_valid:
            fixed = polygon.buffer(0)
            if isinstance(fixed, Polygon):
                polygon = fixed
            elif hasattr(fixed, "geoms") and len(fixed.geoms) > 0:
                polygon = max(fixed.geoms, key=lambda g: g.area)

        if polygon.is_empty or polygon.area <= 1.0:
            raise ValueError(f"RoI '{config.id}' degenerates to zero area at {frame_width}x{frame_height}")

        self.polygon_px: Polygon = polygon
        self.prepared_polygon: PreparedGeometry = prep(polygon)
        self.vertices_px: list[tuple[int, int]] = [(round(x), round(y)) for x, y in pts]

        if config.boundary_margin_px > 0:
            outer = polygon.buffer(config.boundary_margin_px)
            self.outer_polygon_px = outer
            self.prepared_outer: PreparedGeometry = prep(outer)
        else:
            self.outer_polygon_px = polygon
            self.prepared_outer = self.prepared_polygon

        self._minx, self._miny, self._maxx, self._maxy = self.outer_polygon_px.bounds
        self._allowed_classes = frozenset(config.allowed_classes)

    def accepts_class(self, class_name: str) -> bool:
        """Return True if the RoI monitors this object class."""
        return class_name in self._allowed_classes

    def evaluate(self, bbox_xyxy: tuple[float, float, float, float], *, already_inside: bool = False) -> RoiEvaluation:
        """Evaluate whether a bounding box is inside this RoI using spatial hysteresis."""
        x1, y1, x2, y2 = bbox_xyxy
        cx = (x1 + x2) * 0.5
        cy = (y1 + y2) * 0.5
        bc_x = cx
        bc_y = y2

        strategy = self.config.anchor_strategy
        primary_anchor = (cx, cy) if strategy == AnchorStrategy.CENTER else (bc_x, bc_y)

        # Fast axis-aligned bounding-box reject against outer hysteresis envelope
        if x2 < self._minx or x1 > self._maxx or y2 < self._miny or y1 > self._maxy:
            return RoiEvaluation(is_inside=False, ioa=0.0, anchor_xy=primary_anchor)

        bbox_w = max(0.0, x2 - x1)
        bbox_h = max(0.0, y2 - y1)
        bbox_area = bbox_w * bbox_h
        if bbox_area <= 0.0:
            return RoiEvaluation(is_inside=False, ioa=0.0, anchor_xy=primary_anchor)

        prep_poly = self.prepared_outer if already_inside else self.prepared_polygon

        bottom_pt = Point(bc_x, bc_y)
        center_pt = Point(cx, cy)

        ioa = 0.0
        needs_ioa = strategy in (AnchorStrategy.BBOX_OVERLAP, AnchorStrategy.HYBRID)

        if strategy == AnchorStrategy.BOTTOM_CENTER:
            inside = bool(prep_poly.covers(bottom_pt))
            return RoiEvaluation(is_inside=inside, ioa=0.0, anchor_xy=bottom_pt.coords[0])

        if strategy == AnchorStrategy.CENTER:
            inside = bool(prep_poly.covers(center_pt))
            return RoiEvaluation(is_inside=inside, ioa=0.0, anchor_xy=center_pt.coords[0])

        if needs_ioa:
            # Check inner polygon for IoA so overlap ratio retains consistent geometric meaning
            obj_box = shapely.box(x1, y1, x2, y2)
            if self.prepared_polygon.intersects(obj_box):
                inter_area = self.polygon_px.intersection(obj_box).area
                ioa = min(1.0, max(0.0, inter_area / bbox_area))

        overlap_threshold = (
            self.config.exit_overlap_ratio if already_inside else self.config.min_overlap_ratio
        )

        if strategy == AnchorStrategy.BBOX_OVERLAP:
            inside = ioa >= overlap_threshold
            return RoiEvaluation(is_inside=inside, ioa=ioa, anchor_xy=primary_anchor)

        # HYBRID: bottom-center OR center inside zone OR sufficient bounding-box overlap
        inside = (
            bool(prep_poly.covers(bottom_pt))
            or bool(prep_poly.covers(center_pt))
            or ioa >= overlap_threshold
        )
        return RoiEvaluation(is_inside=inside, ioa=ioa, anchor_xy=primary_anchor)
