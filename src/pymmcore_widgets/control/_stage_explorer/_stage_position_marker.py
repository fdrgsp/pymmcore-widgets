from __future__ import annotations

import numpy as np
from vispy.color import Color
from vispy.scene import Compound, MatrixTransform, Node
from vispy.scene.visuals import Line, Markers, Rectangle

GREEN = "#33CC33"


class StagePositionMarker(Compound):
    """A vispy CompoundVisual for a stage-position marker (rect + symbol)."""

    def __init__(
        self,
        parent: Node,
        *,
        center: tuple[float, float] = (0, 0),
        rect_width: int = 50,
        rect_height: int = 50,
        rect_color: str = GREEN,
        rect_thickness: int = 2,
        show_rect: bool = True,
        marker_symbol: str = "++",
        marker_symbol_color: str = GREEN,
        marker_symbol_size: float = 10,
        marker_symbol_edge_width: float = 2,
        show_marker_symbol: bool = True,
    ) -> None:
        self._rect = Rectangle(
            center=center,
            width=rect_width,
            height=rect_height,
            border_width=rect_thickness,
            border_color=Color(rect_color),
            color=Color("transparent"),
        )

        self._marker = Markers(
            pos=np.array([center]),
            symbol=marker_symbol,
            face_color=Color(marker_symbol_color),
            edge_color=Color(marker_symbol_color),
            size=marker_symbol_size,
            edge_width=marker_symbol_edge_width,
            scaling="scene",
        )

        super().__init__([self._marker, self._rect])

        self.parent = parent
        self._rect.visible = show_rect
        self._marker.visible = show_marker_symbol
        self.set_gl_state(depth_test=False)
        # above the map tiles (negative orders) and the MDA position markers (0)
        self.order = 1

    def set_rect_visible(self, show: bool) -> None:
        """Toggle the rectangle border."""
        self._rect.visible = show

    def set_marker_visible(self, show: bool) -> None:
        """Toggle the center symbol."""
        self._marker.visible = show

    def apply_transform(self, mat: np.ndarray) -> None:
        """Apply a uniform transform to both sub-visuals."""
        # The matrix already includes pixel scaling, rotation, and translation.
        self.transform = MatrixTransform(matrix=mat)

    def set_rect_size(self, width: int | float, height: int | float) -> None:
        """Set the size of the rectangle."""
        self._rect.width = width
        self._rect.height = height
        self._rect.update()


class FovMarks:
    """Fields of view at stage XY, outlined or, when too small on screen, dotted.

    One Line and one Markers visual hold them all (one buffer, one draw call
    each). Dots are sized in screen pixels, so a whole plate stays readable
    zoomed out. In the scene only while attached with points to show: vispy's
    scene-bounds scan (camera.set_range) fails on an empty Markers, hidden or not.
    """

    def __init__(self, scene: Node, color: str, dot_size: float, order: float) -> None:
        self.xy = np.empty((0, 2), dtype=np.float32)
        self._scene = scene
        self._color = color
        self._dot_size = dot_size
        # Created in the scene and detached at once: a Markers visual that never
        # joined a scene made Qt segfault in a later canvas (seen in the test suite
        # with pymmcore-nano).
        self.dots = Markers(scaling="fixed", parent=scene)
        self.outlines = Line(connect="segments", color=color, width=2, parent=scene)
        self.outlines.visible = False  # see set_outlined
        for visual in self.visuals:
            visual.parent = None
            visual.set_gl_state(depth_test=False)
            visual.order = order

    @property
    def visuals(self) -> tuple[Markers, Line]:
        return self.dots, self.outlines

    def set_xy(self, xy: np.ndarray) -> None:
        """Set the (N, 2) stage XY (µm) of the FOVs; call `set_edges` next."""
        self.xy = xy
        if len(xy):  # vispy can't take an empty array
            self.dots.set_data(
                pos=xy,
                size=self._dot_size,
                face_color=self._color,
                edge_width=0,
                symbol="disc",
            )

    def set_edges(self, edges: np.ndarray) -> None:
        """Outline each FOV with `edges`: (8, 2) offsets, two per edge."""
        if len(self.xy):
            pos = self.xy[:, None] + edges.astype(np.float32)
            self.outlines.set_data(pos=pos.reshape(-1, 2))

    def attach(self, attached: bool) -> None:
        """Add to the scene (if there are FOVs) or remove from it."""
        parent = self._scene if attached and len(self.xy) else None
        for visual in self.visuals:
            visual.parent = parent

    def set_outlined(self, outlined: bool) -> None:
        """Draw the FOVs as outlines, or as dots."""
        if self.outlines.visible != outlined:
            self.outlines.visible = outlined
            self.dots.visible = not outlined
