"""MDAWidget with the axes in collapsible sections, instead of tabs."""

from __future__ import annotations

from html import escape
from pathlib import Path
from typing import TYPE_CHECKING, cast

from qtpy.QtCore import Qt, QTimer, Signal
from qtpy.QtWidgets import (
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QScrollArea,
    QSizePolicy,
    QTabBar,
    QTabWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)
from superqt.iconify import QIconifyIcon

from pymmcore_widgets.useq_widgets._axis_tabs import (
    MDA_ICONS,
    _CardFrame,
    _wrap_in_card,
)

from ._core_mda import CoreMDATabs, MDAWidget

if TYPE_CHECKING:
    import useq
    from pymmcore_plus import CMMCorePlus
    from qtpy.QtGui import QMouseEvent, QShowEvent

    from pymmcore_widgets.useq_widgets._mda_sequence import AutofocusAxis

    from ._save_widget import SaveGroupBox

GREEN = "#4caf50"
RED = "#ef5350"
_ICON_SIZE = 18


class _ClickableFrame(QFrame):
    """A frame emitting `clicked` on a left click, e.g. on a section's header."""

    clicked = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def mousePressEvent(self, a0: QMouseEvent | None) -> None:
        if a0 is not None and a0.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
            a0.accept()
        else:
            super().mousePressEvent(a0)


class CollapsibleAcquisitionSection(QWidget):
    """A section that expands and collapses, with a checkbox to use it or not.

    Its header shows a summary of its content while it is collapsed.
    """

    checkedChanged = Signal(bool)

    def __init__(
        self,
        title: str,
        *,
        checked: bool,
        icon: str | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._title = title
        self._expanded = False
        self._summary_text = ""

        self._header = _ClickableFrame()
        self._header.setMinimumHeight(28)
        self._header.clicked.connect(self.toggle)
        header_layout = QHBoxLayout(self._header)
        header_layout.setContentsMargins(4, 0, 4, 0)
        header_layout.setSpacing(4)

        self._disclosure = QToolButton()
        self._disclosure.setAutoRaise(True)
        self._disclosure.setFixedSize(22, 22)
        self._disclosure.clicked.connect(self.toggle)
        header_layout.addWidget(self._disclosure)

        self._checkbox = QCheckBox()
        self._checkbox.setChecked(checked)
        self._checkbox.setAccessibleName(f"Use {title} in the acquisition")
        self._checkbox.toggled.connect(self._on_checkbox_toggled)
        header_layout.addWidget(self._checkbox)

        if icon:
            icon_label = QLabel()
            icon_label.setPixmap(QIconifyIcon(icon).pixmap(_ICON_SIZE, _ICON_SIZE))
            header_layout.addWidget(icon_label)
        header_layout.addWidget(QLabel(title))
        # takes the spare width while the summary is hidden
        header_layout.addStretch()

        self._summary = QLabel()
        self._summary.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        # the summary's length varies: it is elided rather than widening the section
        self._summary.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        header_layout.addWidget(self._summary, 1)

        self._body = QWidget()
        self._body_layout = QVBoxLayout(self._body)
        self._body_layout.setContentsMargins(8, 4, 8, 8)

        card = _CardFrame()
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(0, 0, 0, 0)
        card_layout.setSpacing(0)
        card_layout.addWidget(self._header)
        card_layout.addWidget(self._body)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(card)

        self._update_disclosure()

    @property
    def title(self) -> str:
        """Return the section's title."""
        return self._title

    @property
    def expanded(self) -> bool:
        """Return whether the section's content is shown."""
        return self._expanded

    @property
    def checked(self) -> bool:
        """Return whether the section is used in the acquisition."""
        return bool(self._checkbox.isChecked())

    @property
    def checkbox(self) -> QCheckBox:
        """Return the checkbox saying whether the section is used."""
        return self._checkbox

    @property
    def summary(self) -> str:
        """Return the summary shown while collapsed, without its status dot."""
        return self._summary_text

    def set_content_widget(self, widget: QWidget) -> None:
        """Put `widget` in the section's body."""
        self._body_layout.addWidget(widget)

    def set_expanded(self, expanded: bool) -> None:
        """Expand or collapse the section, leaving whether it is used alone."""
        if expanded != self._expanded:
            self._expanded = expanded
            self._update_disclosure()

    def toggle(self) -> None:
        """Expand or collapse the section."""
        self.set_expanded(not self._expanded)

    def set_checked(self, checked: bool) -> None:
        """Set whether the section is used, leaving it expanded or collapsed."""
        self._checkbox.setChecked(checked)

    def set_summary(self, summary: str, *, status: bool | None = None) -> None:
        """Show `summary` while collapsed, after a green (on) or red (off) dot."""
        self._summary_text = summary
        if status is None:
            self._summary.setText(escape(summary))
        else:
            # rich text rather than a stylesheet, so a theme can't override it
            color = GREEN if status else RED
            dot = f'<span style="color: {color};">&#9679;</span>'
            self._summary.setText(f"{dot}&nbsp;{escape(summary)}")

    def _on_checkbox_toggled(self, checked: bool) -> None:
        if not checked:
            self.set_expanded(False)
        self.checkedChanged.emit(checked)

    def _update_disclosure(self) -> None:
        expanded = self._expanded
        self._disclosure.setArrowType(
            Qt.ArrowType.DownArrow if expanded else Qt.ArrowType.RightArrow
        )
        self._disclosure.setAccessibleName(
            f"{'Collapse' if expanded else 'Expand'} {self._title}"
        )
        self._body.setVisible(expanded)
        self._summary.setVisible(not expanded)


class CollapsibleCoreMDATabs(CoreMDATabs):
    """`CoreMDATabs` with the axes in collapsible sections, in a scroll area.

    Each axis keeps its tab index as an index (`indexOf`, `tabChecked`), so
    `MDAWidget` works with it unchanged.
    """

    # the row-based editors keep at least this many rows visible
    _MIN_TABLE_ROWS = 3

    def __init__(
        self, parent: QWidget | None = None, core: CMMCorePlus | None = None
    ) -> None:
        self._section_by_widget: dict[QWidget, CollapsibleAcquisitionSection] = {}
        self._index_by_widget: dict[QWidget, int] = {}
        self._editors_enabled = True
        super().__init__(parent, core)

        # a child timer, so that a pending run is gone with this widget
        self._min_heights_timer = QTimer(self)
        self._min_heights_timer.setSingleShot(True)
        self._min_heights_timer.setInterval(0)
        self._min_heights_timer.timeout.connect(self._apply_editor_min_heights)

        for widget, section in self._section_by_widget.items():
            section.checkedChanged.connect(
                lambda checked, w=widget: self._on_section_checked(w, checked)
            )
            widget.valueChanged.connect(
                lambda *_, w=widget: self._update_axis_summary(w)
            )
        self.refresh_summaries()
        self._apply_editor_min_heights()

    def _build_tabs(self) -> None:
        """Put each axis editor, unchecked, in a collapsible section."""
        content = QWidget()
        self._content_layout = QVBoxLayout(content)
        margin = self._PAGE_MARGIN
        self._content_layout.setContentsMargins(margin, margin, margin, margin)
        self._content_layout.setSpacing(4)

        for index, (title, attr) in enumerate(self._AXES):
            widget = cast("QWidget", getattr(self, attr))
            section = CollapsibleAcquisitionSection(
                title, checked=False, icon=MDA_ICONS[attr], parent=content
            )
            card = attr in ("grid_plan", "z_plan")
            section.set_content_widget(_wrap_in_card(widget) if card else widget)
            widget.setEnabled(False)
            self._section_by_widget[widget] = section
            self._index_by_widget[widget] = index
            self._content_layout.addWidget(section)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidget(content)
        QTabWidget.addTab(self, scroll, "")
        if tab_bar := self.tabBar():
            tab_bar.hide()
        self.setDocumentMode(True)

    def _add_section(
        self, widget: QWidget, title: str, icon_key: str, *, checked: bool
    ) -> CollapsibleAcquisitionSection:
        """Add a section after the axes and the others for `widget`."""
        section = CollapsibleAcquisitionSection(
            title, checked=checked, icon=MDA_ICONS[icon_key]
        )
        section.set_content_widget(_wrap_in_card(widget))
        self._content_layout.addWidget(section)
        return section

    def showEvent(self, a0: QShowEvent | None) -> None:
        # sizes are only reliable once shown, and once the layout is done
        super().showEvent(a0)
        self._apply_editor_min_heights()
        self._min_heights_timer.start()

    @property
    def sections(self) -> tuple[CollapsibleAcquisitionSection, ...]:
        """Return all sections, in order."""
        layout = self._content_layout
        items = (layout.itemAt(i) for i in range(layout.count()))
        return tuple(
            wdg
            for item in items
            if item is not None
            and isinstance(wdg := item.widget(), CollapsibleAcquisitionSection)
        )

    def section(self, key: str | int | QWidget) -> CollapsibleAcquisitionSection:
        """Return the section of an axis, by its key, index or editor."""
        if (widget := self._resolve_widget(key)) is None:
            raise ValueError(f"Unknown MDA axis: {key!r}")
        return self._section_by_widget[widget]

    def indexOf(self, widget: QWidget | None) -> int:
        """Return the index of the axis of `widget`, as its tab would have."""
        if widget in self._index_by_widget:
            return self._index_by_widget[widget]
        return int(QTabWidget.indexOf(self, widget))

    def isChecked(
        self,
        key: int | QWidget,
        position: QTabBar.ButtonPosition = QTabBar.ButtonPosition.LeftSide,
    ) -> bool | None:
        """Return whether an axis is used in the sequence."""
        if (widget := self._resolve_widget(key)) is None:
            return None
        return self._section_by_widget[widget].checked

    def setChecked(
        self,
        key: int | QWidget,
        checked: bool,
        position: QTabBar.ButtonPosition = QTabBar.ButtonPosition.LeftSide,
    ) -> None:
        """Set whether an axis is used in the sequence."""
        self.section(key).set_checked(checked)

    def setValue(self, value: useq.MDASequence) -> None:
        super().setValue(value)
        self.refresh_summaries()

    def add_autofocus(self, autofocus: AutofocusAxis) -> None:
        """Add the Autofocus section after the axes, its checkbox switching it.

        Like the Autofocus tab, its checkbox follows whether autofocus can be used.
        """
        self._autofocus = autofocus
        self._self_enabled.add(autofocus)
        self.autofocus_section = section = self._add_section(
            autofocus, "Autofocus", "autofocus", checked=autofocus.isChecked()
        )
        section.checkedChanged.connect(autofocus.setChecked)
        autofocus.setSwitch(section.set_checked)
        autofocus.availabilityChanged.connect(self._update_autofocus_availability)
        autofocus.valueChanged.connect(self._update_autofocus_summary)
        self._update_autofocus_availability()

    def add_saving(self, save_info: SaveGroupBox) -> None:
        """Add the Saving section after Autofocus, in step with `save_info`."""
        self._save_info = save_info
        save_info.setHeaderVisible(False)
        save_info.setFlat(True)
        self.saving_section = section = self._add_section(
            save_info, "Saving", "saving", checked=save_info.isChecked()
        )
        save_info.setEnabled(save_info.isChecked())
        section.checkedChanged.connect(save_info.setChecked)
        section.checkedChanged.connect(
            lambda checked: save_info.setEnabled(self._editors_enabled and checked)
        )
        save_info.toggled.connect(section.set_checked)
        save_info.valueChanged.connect(self._update_save_summary)
        self._content_layout.addStretch()
        self._update_save_summary()

    def refresh_summaries(self) -> None:
        """Update every section's summary from its editor."""
        for widget in self._section_by_widget:
            self._update_axis_summary(widget)
        if hasattr(self, "autofocus_section"):
            self._update_autofocus_summary()
        if hasattr(self, "saving_section"):
            self._update_save_summary()

    def _enable_tabs(self, enable: bool) -> None:
        """Enable or disable the editors, leaving the sections expandable."""
        self._editors_enabled = enable
        for section in self.sections:
            section.checkbox.setEnabled(enable)
        super()._enable_tabs(enable)

    def _apply_editor_min_heights(self) -> None:
        """Keep the tables usable; the scroll area takes what does not fit."""
        for widget in (self.channels, self.stage_positions, self.time_plan):
            table = widget.table()
            header = table.horizontalHeader()
            header_height = max(header.height(), header.sizeHint().height())
            row_height = table.verticalHeader().defaultSectionSize()
            table.setMinimumHeight(
                header_height
                + row_height * self._MIN_TABLE_ROWS
                + 2 * table.frameWidth()
            )

    def _resolve_widget(self, key: str | int | QWidget) -> QWidget | None:
        if isinstance(key, str):
            keys = {
                "c": self.channels,
                "p": self.stage_positions,
                "g": self.grid_plan,
                "z": self.z_plan,
                "t": self.time_plan,
            }
            return keys.get(key[:1].lower())
        if isinstance(key, int):
            return next((w for w, i in self._index_by_widget.items() if i == key), None)
        return key if key in self._section_by_widget else None

    def _on_section_checked(self, widget: QWidget, checked: bool) -> None:
        widget.setEnabled(self._editors_enabled and checked)
        self._update_axis_summary(widget)
        self.tabChecked.emit(self._index_by_widget[widget], checked)

    def _update_autofocus_availability(self) -> None:
        checkbox = self.autofocus_section.checkbox
        checkbox.setEnabled(self._autofocus.isEnabled())
        checkbox.setToolTip(self._autofocus.toolTip())
        # a run disables it, but it is used all the same
        if self._editors_enabled:
            self._update_autofocus_summary()

    def _update_axis_summary(self, widget: QWidget) -> None:
        section = self._section_by_widget[widget]
        if not section.checked:
            section.set_summary("Off", status=False)
        elif detail := self._axis_detail(widget):
            section.set_summary(f"On · {detail}", status=True)
        else:
            section.set_summary("On", status=True)

    def _axis_detail(self, widget: QWidget) -> str:
        if widget is self.channels:
            labels = [
                f"{ch.config} ({ch.exposure:g} ms)"
                if ch.exposure is not None
                else str(ch.config)
                for ch in self.channels.value()
            ]
            if not labels:
                return "No channels"
            head = " · ".join(labels[:2])
            return f"{head} · +{len(labels) - 2}" if len(labels) > 2 else head

        if widget is self.stage_positions:
            count = len(self.stage_positions.value())
            return f"{count} position{'s' if count != 1 else ''}"

        if widget is self.grid_plan:
            plan = self.grid_plan.value()
            rows, columns = getattr(plan, "rows", None), getattr(plan, "columns", None)
            if rows is not None and columns is not None:
                return f"{rows} x {columns}"
            return type(plan).__name__.removeprefix("Grid")

        if widget is self.z_plan:
            if (z_plan := self.z_plan.value()) is None:
                return ""
            name = type(z_plan).__name__.removeprefix("Z")
            return f"{name} · {z_plan.step:g} µm step"

        if widget is self.time_plan:
            time_plan = self.time_plan.value()
            interval = getattr(time_plan, "interval", None)
            loops = getattr(time_plan, "loops", None)
            if loops is not None and interval is not None:
                points = "point" if loops == 1 else "points"
                return f"{loops} {points} · {interval.total_seconds():g} s"
            return type(time_plan).__name__.removeprefix("T")

        return ""

    def _update_autofocus_summary(self) -> None:
        if not (self._autofocus.isEnabled() and self._autofocus.isChecked()):
            self.autofocus_section.set_summary("Off", status=False)
        else:
            axes = ", ".join(self._autofocus.value()) or "No axis"
            self.autofocus_section.set_summary(f"On · {axes}", status=True)

    def _update_save_summary(self) -> None:
        save = self._save_info
        if not save.isChecked():
            self.saving_section.set_summary("Off", status=False)
            return
        name = save.save_name.text() or "No file name"
        directory = save.save_dir.text()
        summary = f"{name} · {Path(directory).name}" if directory else name
        self.saving_section.set_summary(summary, status=True)


class CollapsibleMDAWidget(MDAWidget):
    """[`MDAWidget`][pymmcore_widgets.MDAWidget] with the axes in collapsible sections.

    It behaves like `MDAWidget`, but lays out the axes, Autofocus and Saving as a
    scrollable stack of sections that expand and collapse, each with a checkbox to
    use it, and a summary of its settings while collapsed.
    """

    def _create_tab_widget(self) -> CoreMDATabs:
        return CollapsibleCoreMDATabs(None, self._mmc)
