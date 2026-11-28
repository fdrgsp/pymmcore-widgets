from __future__ import annotations

from typing import Literal

from pymmcore_plus import CMMCorePlus
from qtpy.QtCore import QSize, Qt
from qtpy.QtWidgets import QHBoxLayout, QSizePolicy, QToolButton, QWidget
from superqt.iconify import QIconifyIcon

from pymmcore_widgets.useq_widgets._z import (
    ROW_FIRST_BOUND,
    ROW_SECOND_BOUND,
    Mode,
    ZPlanWidget,
)

from ._xy_bounds import ICONS_GO

ICON_SIZE = 16
ICONS_MARK = {
    "top": "mingcute:arrow-to-up-fill",
    "bottom": "mingcute:arrow-to-down-fill",
}


def _tool_button(glyph: str, tooltip: str) -> QToolButton:
    button = QToolButton()
    button.setIcon(QIconifyIcon(glyph))
    button.setIconSize(QSize(ICON_SIZE, ICON_SIZE))
    button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    button.setToolTip(tooltip)
    # the Mark and Move buttons share the width of the column
    button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
    # lay it out by its real size: some styles (e.g. macOS) report a smaller one
    button.setAttribute(Qt.WidgetAttribute.WA_LayoutUsesWidgetRect)
    return button


class MarkVisit(QWidget):
    """A Mark and a Move button for the top or the bottom of a Z stack."""

    def __init__(self, mark_top: bool = True, parent: QWidget | None = None):
        super().__init__(parent)
        side = "top" if mark_top else "bottom"
        self.mark = _tool_button(ICONS_MARK[side], f"Mark {side}.")
        self.visit = _tool_button(ICONS_GO[side], f"Move to {side}.")

        layout = QHBoxLayout(self)
        layout.setSpacing(5)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.mark)
        layout.addWidget(self.visit)


class CoreConnectedZPlanWidget(ZPlanWidget):
    """[ZPlanWidget](../ZPlanWidget#) connected to a Micro-Manager core instance.

    Parameters
    ----------
    mmcore : CMMCorePlus | None
        Optional [`CMMCorePlus`][pymmcore_plus.CMMCorePlus] micromanager core.
        By default, None. If not specified, the widget will use the active
        (or create a new)
        [`CMMCorePlus.instance`][pymmcore_plus.core._mmcore_plus.CMMCorePlus.instance].
    parent : QWidget | None
        Optional parent widget, by default None.
    """

    def __init__(
        self, mmcore: CMMCorePlus | None = None, parent: QWidget | None = None
    ) -> None:
        self.bottom_btn = MarkVisit(mark_top=False)
        self.top_btn = MarkVisit(mark_top=True)

        super().__init__(parent)
        self._mmc = mmcore or CMMCorePlus.instance()

        self.bottom_btn.mark.clicked.connect(self._mark_bottom)
        self.top_btn.mark.clicked.connect(self._mark_top)
        self.bottom_btn.visit.clicked.connect(self._visit_bottom)
        self.top_btn.visit.clicked.connect(self._visit_top)

        # beside the Top and Bottom fields
        self._grid_layout.addWidget(self.top_btn, ROW_FIRST_BOUND, 2)
        self._grid_layout.addWidget(self.bottom_btn, ROW_SECOND_BOUND, 2)
        self.setMode(self._mode)

    def setMode(
        self,
        mode: Mode | Literal["top_bottom", "range_around", "above_below"],
    ) -> None:
        absolute = Mode(mode) is Mode.TOP_BOTTOM
        self.bottom_btn.setVisible(absolute)
        self.top_btn.setVisible(absolute)
        super().setMode(mode)

    def _sync_visual_height(self) -> None:
        # the bound rows are as tall as the buttons, in every mode
        height = max(self.top_btn.sizeHint().height(), self.top.sizeHint().height())
        for row in (ROW_FIRST_BOUND, ROW_SECOND_BOUND):
            self._grid_layout.setRowMinimumHeight(row, height)
        super()._sync_visual_height()

    def _mark_bottom(self) -> None:
        self.bottom.setValue(self._mmc.getZPosition())

    def _mark_top(self) -> None:
        self.top.setValue(self._mmc.getZPosition())

    def _visit_bottom(self) -> None:
        self._mmc.setZPosition(self.bottom.value())

    def _visit_top(self) -> None:
        self._mmc.setZPosition(self.top.value())
