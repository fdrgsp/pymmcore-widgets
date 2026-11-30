from __future__ import annotations

import time
from pathlib import Path
from typing import TYPE_CHECKING, cast
from unittest.mock import Mock, patch

import pytest
import useq
from pymmcore_plus.core import SequencedEvent
from qtpy.QtCore import QEvent, QObject, QPoint, QRect, Qt
from qtpy.QtGui import QColor, QContextMenuEvent, QPalette, QResizeEvent
from qtpy.QtWidgets import QApplication, QDialog, QMessageBox, QWidget

from pymmcore_widgets import GridPlanWidget, HCSWizard, ZPlanWidget
from pymmcore_widgets._models._core_functions import block_core
from pymmcore_widgets._util import NO_PIXEL_SIZE, get_next_available_path
from pymmcore_widgets.mda import CollapsibleMDAWidget, MDAWidget
from pymmcore_widgets.mda._channel_properties import (
    CHANNEL_PROPERTIES_KEY,
    ChannelPropertiesSequence,
)
from pymmcore_widgets.mda._core_channels import CoreConnectedChannelTable
from pymmcore_widgets.mda._core_grid import CoreConnectedGridPlanWidget
from pymmcore_widgets.mda._core_mda import AF_NO_AXIS, PAUSE_UNAVAILABLE_HW_SEQUENCED
from pymmcore_widgets.mda._core_positions import (
    AF_UNAVAILABLE,
    HCS_LOCKED_TOOLTIP,
    CoreConnectedPositionTable,
)
from pymmcore_widgets.mda._core_z import (
    SET_CENTER_TOOLTIP,
    SET_REFERENCE_TOOLTIP,
    CoreConnectedZPlanWidget,
    _suggested_step_from_name,
)
from pymmcore_widgets.mda._save_widget import OME_TIFF, OME_ZARR, WRITERS
from pymmcore_widgets.mda._xy_bounds import CoreXYBoundsControl
from pymmcore_widgets.useq_widgets._grid import Mode
from pymmcore_widgets.useq_widgets._mda_sequence import (
    AF_AXIS_TOOLTIP,
    AF_DISABLED_TOOLTIP,
    AF_PER_POS_SOFTWARE_TOOLTIP,
    PYMMCW_METADATA_KEY,
    TOP_BOTTOM_AF_TOOLTIP,
    AutofocusAxis,
    KeepShutterOpen,
    MDASequenceWidget,
    QFileDialog,
)
from pymmcore_widgets.useq_widgets._positions import AF_PER_POS_TOOLTIP, _MDAPopup
from tests._utils import click_cell, right_press

if TYPE_CHECKING:
    from collections.abc import Callable

    from pymmcore_plus import CMMCorePlus
    from pytestqt.qtbot import QtBot

    from pymmcore_widgets._channel_settings import ChannelSettings
    from pymmcore_widgets.mda._core_tabs import CoreMDATabs


TEST_CONFIG = str(Path(__file__).parent / "test_config.cfg")
MDA = useq.MDASequence(
    time_plan=useq.TIntervalLoops(interval=0.01, loops=2),
    stage_positions=[(0, 1, 2), useq.Position(x=42, y=0, z=3)],
    channels=[{"config": "DAPI", "exposure": 1}],
    z_plan=useq.ZRangeAround(range=1, step=0.3),
    grid_plan=useq.GridRowsColumns(rows=2, columns=1),
    axis_order="tpgzc",
    keep_shutter_open_across=("z",),
)

SAVE_META = {
    "save_dir": "dir",
    "save_name": "name.ome.tiff",
    "format": "ome-tiff",
    "should_save": True,
}


def test_core_connected_mda_wdg(qtbot: QtBot):
    wdg = MDAWidget()
    core = wdg._mmc
    qtbot.addWidget(wdg)
    wdg.show()

    wdg.setValue(MDA)
    new_grid = MDA.grid_plan.replace(fov_width=512, fov_height=512)
    assert wdg.value().replace(metadata={}) == MDA.replace(grid_plan=new_grid)

    with qtbot.waitSignal(wdg._mmc.mda.events.sequenceFinished):
        wdg.control_btns.run_btn.click()

    assert wdg.control_btns.pause_btn.text() == "Pause"
    core.mda.events.sequencePauseToggled.emit(True)
    assert wdg.control_btns.pause_btn.text() == "Resume"
    core.mda.events.sequencePauseToggled.emit(False)
    assert wdg.control_btns.pause_btn.text() == "Pause"
    wdg.control_btns._disconnect()
    wdg._disconnect()


def test_pause_disabled_for_hardware_sequenced_event(qtbot: QtBot) -> None:
    """Pause is only offered while the currently-executing event is not sequenced.

    ``_MDAControlButtons`` tracks this live from ``eventStarted`` (see
    ``_on_event_started``) rather than pre-scanning the sequence, so this test
    drives it directly with synthetic events instead of running a real
    (potentially huge) MDASequence through the engine.
    """
    wdg = MDAWidget()
    core = wdg._mmc
    qtbot.addWidget(wdg)
    control_btns = wdg.control_btns

    control_btns._on_mda_started()
    assert control_btns.pause_btn.isEnabled()
    assert not control_btns.pause_btn.toolTip()

    plain_event = useq.MDAEvent(index={"p": 0})
    core.mda.events.eventStarted.emit(plain_event)
    assert control_btns.pause_btn.isEnabled()
    assert not control_btns.pause_btn.toolTip()

    sequenced_event = SequencedEvent(
        events=(plain_event, plain_event),
        x_sequence=(0.0, 1.0),
        y_sequence=(0.0, 1.0),
    )
    core.mda.events.eventStarted.emit(sequenced_event)
    assert not control_btns.pause_btn.isEnabled()
    assert control_btns.pause_btn.toolTip() == PAUSE_UNAVAILABLE_HW_SEQUENCED

    # a later plain event (mixed acquisition) re-enables pause
    core.mda.events.eventStarted.emit(plain_event)
    assert control_btns.pause_btn.isEnabled()
    assert not control_btns.pause_btn.toolTip()

    # the next run always starts back in the enabled state
    control_btns._on_mda_finished()
    control_btns._on_mda_started()
    assert control_btns.pause_btn.isEnabled()
    assert not control_btns.pause_btn.toolTip()

    control_btns._disconnect()
    wdg._disconnect()


def test_core_connected_position_wdg(qtbot: QtBot, qapp) -> None:
    wdg = MDAWidget()
    qtbot.addWidget(wdg)
    wdg.show()

    pos_table = wdg.stage_positions
    assert isinstance(pos_table, CoreConnectedPositionTable)
    wdg.setValue(MDA)
    assert pos_table.table().rowCount() == 2

    p0 = pos_table.value()[0]
    assert p0.x == MDA.stage_positions[0].x
    assert p0.y == MDA.stage_positions[0].y
    assert p0.z == MDA.stage_positions[0].z

    wdg._mmc.setXYPosition(11, 22)
    wdg._mmc.setZPosition(33)
    wdg._mmc.waitForSystem()
    table = pos_table.table()
    click_cell(qtbot, table, 0, table.indexOf(pos_table._xy_btn_col), button=0)
    click_cell(qtbot, table, 0, table.indexOf(pos_table._z_btn_col), button=0)

    p0 = pos_table.value()[0]
    assert round(p0.x) == 11
    assert round(p0.y) == 22
    assert round(p0.z) == 33

    wdg._mmc.waitForSystem()
    pos_table.move_to_selection.setChecked(True)
    pos_table.table().selectRow(0)
    pos_table._on_selection_change()


def test_position_table_copy_z_and_af_to_all(qtbot: QtBot) -> None:
    pos = CoreConnectedPositionTable(3)
    qtbot.addWidget(pos)
    pos.af_per_position.setChecked(True)
    table = pos.table()
    table.setRowData(1, {pos.Z.key: 33, pos.AF.key: 7})

    def _column(key: str) -> list[float]:
        return [table.rowData(row)[key] for row in range(table.rowCount())]

    for btn_col, key in ((pos._z_btn_col, pos.Z.key), (pos._af_btn_col, pos.AF.key)):
        menu = table._context_menu(table.model().index(1, table.indexOf(btn_col)))
        assert menu is not None
        changed = Mock()
        pos.valueChanged.connect(changed)
        menu.actions()[0].trigger()
        changed.assert_called_once()
        pos.valueChanged.disconnect(changed)
        assert _column(key) == [table.rowData(1)[key]] * 3
    # a column without context actions has no menu
    assert table._context_menu(table.model().index(1, table.indexOf(pos.X))) is None


def _assert_position_wdg_state(
    stage: str, pos_table: CoreConnectedPositionTable, is_hidden: bool
) -> None:
    """Assert the correct widget state for the given stage."""
    if stage == "XY":
        # both x and y columns should be hidden if XY device is not loaded/selected
        x_col = pos_table.table().indexOf(pos_table.X)
        y_col = pos_table.table().indexOf(pos_table.Y)
        x_hidden = pos_table.table().isColumnHidden(x_col)
        y_hidden = pos_table.table().isColumnHidden(y_col)
        assert x_hidden == is_hidden
        assert y_hidden == is_hidden
        # the set position button should be hidden if XY device is not loaded/selected
        xy_btn_col = pos_table.table().indexOf(pos_table._xy_btn_col)
        xy_btn_hidden = pos_table.table().isColumnHidden(xy_btn_col)
        assert xy_btn_hidden == is_hidden
        # values() should return None for x and y if XY device is not loaded/selected
        if is_hidden:
            xy = [(v.x, v.y) for v in pos_table.value()]
            assert all(x is None and y is None for x, y in xy)

    elif stage == "Z":
        # the set position button should be hidden
        z_btn_col = pos_table.table().indexOf(pos_table._z_btn_col)
        assert pos_table.table().isColumnHidden(z_btn_col)
        # values() should return None for z
        if is_hidden:
            z = [v.z for v in pos_table.value()]
            assert all(z is None for z in z)
        # the include z checkbox should be unchecked
        assert not pos_table.include_z.isChecked()
        # the include z checkbox should be disabled if Z device is not loaded/selected
        assert pos_table.include_z.isEnabled() == (not is_hidden)
        # tooltip should should change if Z device is not loaded/selected
        tooltip = "Focus device unavailable." if is_hidden else ""
        assert pos_table.include_z.toolTip() == tooltip


@pytest.mark.parametrize("stage", ["XY", "Z"])
def test_core_connected_position_wdg_cfg_loaded(
    stage: str, qtbot: QtBot, global_mmcore: CMMCorePlus
) -> None:
    # stage device is not loaded, the respective columns should be hidden and
    # values() should return None. This behavior should change
    # when a new cfg stage device is loaded.
    mmc = global_mmcore
    mmc.unloadDevice(stage)

    wdg = MDAWidget()
    qtbot.addWidget(wdg)
    wdg.show()

    pos_table = wdg.stage_positions
    assert isinstance(pos_table, CoreConnectedPositionTable)

    wdg.setValue(MDA)

    # stage is not loaded
    _assert_position_wdg_state(stage, pos_table, is_hidden=True)

    with qtbot.waitSignal(mmc.events.systemConfigurationLoaded):
        mmc.loadSystemConfiguration(TEST_CONFIG)

    # stage is loaded (systemConfigurationLoaded is triggered)
    _assert_position_wdg_state(stage, pos_table, is_hidden=False)


@pytest.mark.parametrize("stage", ["XY", "Z"])
def test_core_connected_position_wdg_property_changed(
    stage: str, qtbot: QtBot, global_mmcore: CMMCorePlus
) -> None:
    # if stage device are loaded but not set as default device, their respective columns
    # should be hidden and values() should return None. This behavior should change when
    # stage device is set as default device.
    mmc = global_mmcore

    wdg = MDAWidget()
    qtbot.addWidget(wdg)
    wdg.show()

    pos_table = wdg.stage_positions
    assert isinstance(pos_table, CoreConnectedPositionTable)

    wdg.setValue(MDA)

    with qtbot.waitSignal(mmc.events.propertyChanged):
        if stage == "XY":
            mmc.setProperty("Core", "XYStage", "")
        elif stage == "Z":
            mmc.setProperty("Core", "Focus", "")
        mmc.waitForSystem()

    # stage is not set as default device
    _assert_position_wdg_state(stage, pos_table, is_hidden=True)

    with qtbot.waitSignal(mmc.events.propertyChanged):
        if stage == "XY":
            mmc.setProperty("Core", "XYStage", "XY")
        elif stage == "Z":
            mmc.setProperty("Core", "Focus", "Z")

    # stage is set as default device (propertyChanged is triggered)
    _assert_position_wdg_state(stage, pos_table, is_hidden=False)


@pytest.fixture
def mock_getAutoFocusOffset(global_mmcore: CMMCorePlus):
    # core.getAutoFocusOffset() with the demo Autofocus device does not do
    # anything, so we need to mock it
    def _getAutoFocusOffset():
        return 10

    with patch.object(global_mmcore, "getAutoFocusOffset", _getAutoFocusOffset):
        yield


@pytest.mark.parametrize("cls", [MDASequenceWidget, MDAWidget, CollapsibleMDAWidget])
def test_mda_starts_empty_with_every_axis_off(
    qtbot: QtBot, cls: type[MDASequenceWidget]
) -> None:
    """Nothing is set up in advance: the user turns on the axes they want."""
    wdg = cls()
    qtbot.addWidget(wdg)
    for table in (wdg.stage_positions, wdg.channels, wdg.time_plan):
        assert table.table().rowCount() == 0
    for axis in (
        wdg.channels,
        wdg.stage_positions,
        wdg.grid_plan,
        wdg.z_plan,
        wdg.time_plan,
    ):
        assert not wdg.tab_wdg.isChecked(axis)


def test_position_table_grid_button_fills_its_column(
    qtbot: QtBot, global_mmcore: CMMCorePlus
) -> None:
    """The Grid button fills its column, which fits the "Grid" header."""
    wdg = CoreConnectedPositionTable(mmcore=global_mmcore)
    qtbot.addWidget(wdg)
    wdg.resize(900, 400)
    wdg.show()
    plan = useq.MDASequence(grid_plan=useq.GridRowsColumns(rows=2, columns=2))
    wdg.setValue(
        [useq.Position(x=1, y=2, z=3), useq.Position(x=1, y=2, z=3, sequence=plan)]
    )
    QApplication.processEvents()

    table = wdg.table()
    header = table.horizontalHeader()
    seq_col = table.indexOf(wdg.SEQ)
    arrow_col = table.indexOf(wdg._xy_btn_col)
    delegate = wdg.delegate()

    def _cell(row: int) -> QRect:
        return table.visualRect(table.model().index(row, seq_col))

    def _buttons(row: int) -> list[QRect]:
        index = table.model().index(row, seq_col)
        return [rect for rect, _ in delegate.buttons(index, _cell(row))]

    (no_plan,) = _buttons(0)
    with_plan, clear = _buttons(1)
    assert no_plan.size() == with_plan.size()
    assert (
        no_plan.height() == table.visualRect(table.model().index(0, arrow_col)).height()
    )
    # the clear button fits next to it, rather than being cut off by the cell
    assert clear.right() <= _cell(1).right()

    # without a plan on any row, the button fills the cell, as wide as the header
    click_cell(qtbot, table, 1, seq_col, button=1)
    assert wdg.value()[1].sequence is None
    width = table.columnWidth(seq_col)
    assert width >= header.sectionSizeHint(seq_col)
    assert _buttons(0) == [_cell(0)]

    # setting a plan widens the column, and removing that row narrows it again
    table.setRowData(1, {wdg.SEQ.key: plan})
    assert table.columnWidth(seq_col) > width
    table.removeRow(1)
    assert table.columnWidth(seq_col) == width

    # a header minimum section size wider than the button (Qt widens the column
    # to it) still leaves no space beside the button
    header.setMinimumSectionSize(width + 40)
    table.setRowData(0, {wdg.SEQ.key: None})
    assert table.columnWidth(seq_col) == width + 40
    assert _buttons(0) == [_cell(0)]


def test_position_table_arrows_follow_the_palette(
    qtbot: QtBot, global_mmcore: CMMCorePlus
) -> None:
    wdg = CoreConnectedPositionTable(1, mmcore=global_mmcore)
    qtbot.addWidget(wdg)
    table = wdg.table()
    template = table.buttonTemplate()
    palette = template.palette()
    palette.setColor(QPalette.ColorRole.ButtonText, QColor("white"))
    template.setPalette(palette)

    index = table.model().index(0, table.indexOf(wdg._xy_btn_col))
    ((_, icon),) = wdg.delegate().buttons(index, table.visualRect(index))
    image = icon.pixmap(16, 16).toImage()
    pixels = (image.pixelColor(x, y) for x in range(16) for y in range(16))
    assert {c.name() for c in pixels if c.alpha() == 255} == {"#ffffff"}


def test_core_position_table_add_position(
    qtbot: QtBot, mock_getAutoFocusOffset: None
) -> None:
    wdg = MDAWidget()
    qtbot.addWidget(wdg)
    wdg.show()

    wdg.tab_wdg.setChecked(wdg.stage_positions, True)
    pos_table = wdg.stage_positions
    assert isinstance(pos_table, CoreConnectedPositionTable)

    wdg._mmc.setXYPosition(11, 22)
    wdg._mmc.setZPosition(33)
    wdg._mmc.waitForSystem()

    wdg.stage_positions.af_per_position.setChecked(True)

    # the table starts empty
    assert pos_table.table().rowCount() == 0

    # test when autofocus is not engaged and af_per_position is checked
    with patch.object(
        QMessageBox, "warning", return_value=QMessageBox.StandardButton.Ok
    ):
        with qtbot.waitSignals([pos_table.valueChanged], order="strict", timeout=1000):
            pos_table.act_add_row.trigger()

    # a new position has NOT been added
    assert pos_table.table().rowCount() == 0

    # test when autofocus is engaged and af_per_position is checked
    with patch.object(wdg._mmc, "isContinuousFocusLocked", return_value=True):
        with qtbot.waitSignals([pos_table.valueChanged], order="strict", timeout=1000):
            pos_table.act_add_row.trigger()

    val = pos_table.value()[-1]
    assert round(val.x, 1) == 11
    assert round(val.y, 1) == 22
    assert round(val.z, 1) == 33
    # setting it to to 10 because the mock_getAutoFocusOffset() returns 10
    assert val.sequence.autofocus_plan.autofocus_motor_offset == 10

    # a new position has been added
    assert pos_table.table().rowCount() == 1


def test_core_connected_relative_z_plan(qtbot: QtBot):
    wdg = MDAWidget()
    qtbot.addWidget(wdg)
    wdg.show()

    wdg._mmc.setXYPosition(11, 22)
    wdg._mmc.setZPosition(33)
    wdg._mmc.waitForSystem()

    MDA = useq.MDASequence(
        channels=[{"config": "DAPI", "exposure": 1}],
        z_plan=useq.ZRangeAround(range=1, step=0.3),
        axis_order="pzc",
    )
    wdg.setValue(MDA)

    val = wdg.value().stage_positions[-1]
    assert round(val.x, 1) == 11
    assert round(val.y, 1) == 22
    assert round(val.z, 1) == 33
    assert not val.sequence


def test_position_table_connected_popup(qtbot: QtBot):
    wdg = MDAWidget()
    qtbot.addWidget(wdg)
    wdg.show()

    wdg.setValue(MDA)

    pos_table = wdg.stage_positions
    assert isinstance(pos_table, CoreConnectedPositionTable)
    table = pos_table.table()
    click_cell(qtbot, table, 0, table.indexOf(pos_table.SEQ), button=0)
    popup = table.findChild(_MDAPopup)
    mda = popup.mda_tabs
    assert isinstance(mda.z_plan, CoreConnectedZPlanWidget)
    assert isinstance(mda.grid_plan, CoreConnectedGridPlanWidget)
    with qtbot.waitSignal(wdg.valueChanged):
        popup.accept()


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Plan Apo 60X NA 1.40", 1.4),
        ("Plan Fluor 20X NA=0.75", 0.75),
        ("Plan 40X 0.95 NA", 0.95),
        ("Plan 10X", None),
        ("Plan 20X NA unavailable", None),
    ],
)
def test_suggested_step_from_objective_name(name: str, expected: float | None) -> None:
    assert _suggested_step_from_name(name) == expected


def test_z_suggestion_updates_with_objective(
    global_mmcore: CMMCorePlus, qtbot: QtBot
) -> None:
    with patch.object(
        global_mmcore, "getStateLabel", return_value="Plan Apo 40X NA 0.75"
    ):
        wdg = CoreConnectedZPlanWidget(global_mmcore)
        qtbot.addWidget(wdg)
        assert wdg.suggestedStep() == 0.75
        assert not wdg._use_suggested_btn.isHidden()
        assert wdg.bottom_btn.mark.width() == wdg.top_btn.mark.width()
        assert wdg.bottom_btn.visit.width() == wdg.top_btn.visit.width()
        assert (
            wdg.bottom_btn.mark.mapTo(wdg, QPoint()).x()
            == wdg.top_btn.mark.mapTo(wdg, QPoint()).x()
        )
        assert (
            wdg.bottom_btn.visit.mapTo(wdg, QPoint()).x()
            == wdg.top_btn.visit.mapTo(wdg, QPoint()).x()
        )

        wdg.show()
        mode_heights = []
        separator_positions = []
        for mode in wdg.Mode:
            wdg.setMode(mode)
            mode_heights.append(wdg.minimumSizeHint().height())
            separator_positions.append(wdg._bounds_separator.mapTo(wdg, QPoint()).y())
        assert len(set(mode_heights)) == 1
        assert len(set(separator_positions)) == 1

        wdg.setMode(wdg.Mode.TOP_BOTTOM)
        assert wdg.top.mapTo(wdg, QPoint()).y() < wdg.bottom.mapTo(wdg, QPoint()).y()

    with patch.object(global_mmcore, "getStateLabel", return_value="Plan Apo 40X"):
        global_mmcore.events.propertyChanged.emit("Objective", "Label", "Plan Apo 40X")
        assert wdg.suggestedStep() is None
        assert wdg._use_suggested_btn.isHidden()


def test_z_modes_keep_one_height_after_rescaling(
    qtbot: QtBot, global_mmcore: CMMCorePlus
) -> None:
    """Regression test: a zoom that resized the buttons made the modes' heights differ.

    An app zoom rescales the widgets' pixel sizes, as done here; the rows' heights
    and the reserved height used to stay as measured when the widget was built.
    """
    wdg = CoreConnectedZPlanWidget(global_mmcore)
    qtbot.addWidget(wdg)
    wdg.show()
    for buttons in (wdg.top_btn, wdg.bottom_btn):
        buttons.mark.setFixedSize(45, 40)
    for button in (wdg.top_btn.visit, wdg.bottom_btn.visit, wdg.center_btn):
        button.setMinimumHeight(40)
    controls = wdg._controls_widget
    controls.setMinimumHeight(controls.minimumHeight() * 3 // 2)
    qtbot.wait(10)

    heights = set()
    # Symmetric first: it is the shortest without the reserved height
    for mode in ("range_around", "above_below", "top_bottom", "range_around"):
        wdg.setMode(mode)
        qtbot.wait(10)
        heights.add(wdg.minimumSizeHint().height())
    assert len(heights) == 1


def test_z_mode_switch_does_not_show_a_half_switched_layout(
    qtbot: QtBot, global_mmcore: CMMCorePlus
) -> None:
    """Regression test: the Move buttons flickered between Asymmetric and Top & Bottom.

    The Mark buttons were shown, and laid out, in the old mode's arrangement.
    """
    wdg = CoreConnectedZPlanWidget(global_mmcore)
    qtbot.addWidget(wdg)
    wdg.setMode("above_below")
    wdg.show()
    qtbot.wait(10)
    sizes = []

    class Spy(QObject):
        def eventFilter(self, a0: QObject | None, a1: QEvent | None) -> bool:
            if isinstance(a1, QResizeEvent):
                sizes.append(a1.size())
            return False

    spy = Spy()
    wdg._move_buttons.installEventFilter(spy)
    wdg.setMode("top_bottom")
    qtbot.wait(10)
    assert set(sizes) <= {wdg._move_buttons.size()}


@pytest.mark.parametrize(
    ("mode", "targets"),
    [
        ("top_bottom", (32, 8, 20)),
        ("range_around", (112, 88, 100)),
        ("above_below", (108, 84, 96)),
    ],
)
def test_z_visit_bounds(
    global_mmcore: CMMCorePlus,
    qtbot: QtBot,
    mode: str,
    targets: tuple[float, float, float],
) -> None:
    wdg = CoreConnectedZPlanWidget(global_mmcore)
    qtbot.addWidget(wdg)
    wdg.show()
    wdg.top.setValue(32)
    wdg.bottom.setValue(8)
    wdg.range.setValue(24)
    wdg.above.setValue(8)
    wdg.below.setValue(16)
    wdg.setMode(mode)
    wdg.enable_moving(True)
    global_mmcore.setZPosition(100)
    global_mmcore.waitForSystem()

    if mode == "above_below":
        wdg.reference_btn.click()
        global_mmcore.waitForSystem()
        assert global_mmcore.getZPosition() == pytest.approx(100)

    # Visiting another bound must not shift the reference of a relative plan.
    for _ in range(2):
        for button, target in zip(
            (wdg.top_btn.visit, wdg.bottom_btn.visit, wdg.center_btn),
            targets,
            strict=False,
        ):
            qtbot.mouseClick(button, Qt.MouseButton.LeftButton)
            global_mmcore.waitForSystem()
            assert global_mmcore.getZPosition() == pytest.approx(target)
        if mode == "above_below":
            qtbot.mouseClick(wdg.reference_btn, Qt.MouseButton.LeftButton)
            global_mmcore.waitForSystem()
            assert global_mmcore.getZPosition() == pytest.approx(100)

    if mode != "top_bottom":
        # An external stage move establishes a fresh reference.
        global_mmcore.setZPosition(200)
        global_mmcore.waitForSystem()
        wdg.top_btn.visit.click()
        global_mmcore.waitForSystem()
        assert global_mmcore.getZPosition() == pytest.approx(targets[0] + 100)
        if mode == "above_below":
            wdg.reference_btn.click()
            global_mmcore.waitForSystem()
            assert global_mmcore.getZPosition() == pytest.approx(200)


def test_z_top_bottom_fields_are_disabled_until_enabled(
    qtbot: QtBot, global_mmcore: CMMCorePlus
) -> None:
    wdg = CoreConnectedZPlanWidget(global_mmcore)
    qtbot.addWidget(wdg)
    wdg.setMode("top_bottom")
    fields = (wdg.top, wdg.bottom)
    assert not any(field.isEnabled() for field in fields)
    assert all("Right-click to enable" in field.toolTip() for field in fields)
    # the fields of the other modes have no Mark buttons to set them
    assert wdg.range.isEnabled() and wdg.above.isEnabled() and wdg.below.isEnabled()

    # marking and loading a plan still set them
    global_mmcore.setZPosition(12)
    global_mmcore.waitForSystem()
    wdg.top_btn.mark.click()
    assert wdg.top.value() == pytest.approx(12, abs=0.1)
    wdg.setValue(useq.ZTopBottom(top=30, bottom=10, step=5))
    assert wdg.value() == useq.ZTopBottom(top=30, bottom=10, step=5)
    assert not any(field.isEnabled() for field in fields)

    # re-enabling the editor they are in does not enable them
    wdg.setEnabled(False)
    wdg.setEnabled(True)
    assert not any(field.isEnabled() for field in fields)

    # enabling is for both of them, and so is disabling
    wdg._edit_action.setChecked(True)
    assert all(field.isEnabled() for field in fields)
    assert all("Right-click to disable" in field.toolTip() for field in fields)
    wdg._edit_action.setChecked(False)
    assert not any(field.isEnabled() for field in fields)


def test_z_right_click_opens_the_editing_menu(
    qtbot: QtBot, global_mmcore: CMMCorePlus
) -> None:
    wdg = CoreConnectedZPlanWidget(global_mmcore)
    qtbot.addWidget(wdg)
    wdg.setMode("top_bottom")
    menu = wdg._edit_menu.exec = Mock()

    for field in (wdg.top, wdg.bottom):
        menu.reset_mock()
        QApplication.sendEvent(field.lineEdit(), right_press())
        qtbot.waitUntil(lambda: menu.called)

    # not while the whole editor is disabled, as when its section is unticked
    menu.reset_mock()
    wdg.setEnabled(False)
    QApplication.sendEvent(wdg.top.lineEdit(), right_press())
    qtbot.wait(20)
    menu.assert_not_called()


@pytest.mark.parametrize("mode", ["top_bottom", "range_around", "above_below"])
def test_z_moving_is_disabled_until_enabled(
    qtbot: QtBot, global_mmcore: CMMCorePlus, mode: str
) -> None:
    wdg = CoreConnectedZPlanWidget(global_mmcore)
    qtbot.addWidget(wdg)
    wdg.setMode(mode)
    buttons = (wdg.top_btn.visit, wdg.bottom_btn.visit, wdg.center_btn)
    if mode == "above_below":
        buttons += (wdg.reference_btn,)
    if mode != "top_bottom":
        buttons += (wdg.set_reference_btn,)
    assert not any(button.isEnabled() for button in buttons)
    assert all("Right-click to enable moving" in b.toolTip() for b in buttons)

    menu = wdg._move_menu.exec = Mock(side_effect=lambda *_: wdg.enable_moving(True))
    QApplication.sendEvent(wdg.center_btn, right_press())
    qtbot.waitUntil(lambda: menu.called)
    assert all(button.isEnabled() for button in buttons)
    assert all("Right-click to disable moving" in b.toolTip() for b in buttons)

    # not while the whole editor is disabled, as when its section is unticked
    wdg._move_action.setChecked(False)
    assert not any(button.isEnabled() for button in buttons)
    menu.reset_mock()
    wdg.setEnabled(False)
    QApplication.sendEvent(wdg.center_btn, right_press())
    qtbot.wait(20)
    menu.assert_not_called()


def test_z_plain_widget_top_bottom_stay_editable(qtbot: QtBot) -> None:
    """Without a core there is nothing to mark, so typing is the only way."""
    wdg = ZPlanWidget()
    qtbot.addWidget(wdg)
    wdg.setMode("top_bottom")
    assert wdg.top.isEnabled() and wdg.bottom.isEnabled()


def test_z_move_button_layout(qtbot: QtBot) -> None:
    wdg = CoreConnectedZPlanWidget()
    qtbot.addWidget(wdg)
    wdg.show()
    widths = set()

    for mode in wdg.Mode:
        wdg.setMode(mode)
        qtbot.wait(10)
        widths.add(wdg.sizeHint().width())
        top = wdg.top_btn.visit
        bottom = wdg.bottom_btn.visit
        center = wdg.center_btn
        set_reference = wdg.set_reference_btn
        assert all(button.isVisible() for button in (top, bottom, center))
        assert wdg.top_btn.mark.isVisible() == (mode is wdg.Mode.TOP_BOTTOM)
        assert wdg.bottom_btn.mark.isVisible() == (mode is wdg.Mode.TOP_BOTTOM)
        assert not center.icon().isNull()
        assert wdg.reference_btn.isVisible() == (mode is wdg.Mode.ABOVE_BELOW)
        assert set_reference.isVisible() == (mode is not wdg.Mode.TOP_BOTTOM)

        # move to top above move to bottom, then the full-height move to center
        top_pos, bottom_pos = top.mapTo(wdg, QPoint()), bottom.mapTo(wdg, QPoint())
        center_pos = center.mapTo(wdg, QPoint())
        assert top_pos.x() == bottom_pos.x() < center_pos.x()
        assert top_pos.y() < bottom_pos.y()
        assert center_pos.y() == top_pos.y()
        assert center.height() == bottom_pos.y() + bottom.height() - top_pos.y()
        if mode is wdg.Mode.RANGE_AROUND:
            # reset the center: full height, after move to center
            set_pos = set_reference.mapTo(wdg, QPoint())
            assert set_pos.y() == top_pos.y()
            assert set_pos.x() > center_pos.x()
            assert set_reference.height() == center.height()
            assert set_reference.toolTip().startswith(SET_CENTER_TOOLTIP)
            # the range field is centered on the buttons
            range_mid = wdg.range.mapTo(wdg, QPoint()).y() + wdg.range.height() / 2
            assert abs(range_mid - (top_pos.y() + center.height() / 2)) <= 1
        elif mode is wdg.Mode.ABOVE_BELOW:
            # return to the reference Z on top, reset it below
            reference_pos = wdg.reference_btn.mapTo(wdg, QPoint())
            assert reference_pos.y() == top_pos.y()
            assert reference_pos.x() > center_pos.x()
            assert set_reference.mapTo(wdg, QPoint()) == QPoint(
                reference_pos.x(), bottom_pos.y()
            )
            assert set_reference.toolTip().startswith(SET_REFERENCE_TOOLTIP)
            assert (
                wdg.above.mapTo(wdg, QPoint()).y() < wdg.below.mapTo(wdg, QPoint()).y()
            )
            assert center.height() >= (
                wdg.below.mapTo(wdg, QPoint()).y()
                + wdg.below.height()
                - wdg.above.mapTo(wdg, QPoint()).y()
            )
    assert len(widths) == 1


def test_core_position_table_checkboxes_toggled(qtbot: QtBot):
    wdg = MDAWidget()
    qtbot.addWidget(wdg)
    wdg.show()
    pos_table = wdg.stage_positions
    assert isinstance(pos_table, CoreConnectedPositionTable)

    wdg.setValue(MDA)

    z_btn_col = pos_table.table().indexOf(pos_table._z_btn_col)
    af_btn_col = pos_table.table().indexOf(pos_table._af_btn_col)

    pos_table.include_z.setChecked(False)
    pos_table.af_per_position.setChecked(False)

    assert pos_table.table().isColumnHidden(z_btn_col)
    assert pos_table.table().isColumnHidden(af_btn_col)

    pos_table.include_z.setChecked(True)
    pos_table.af_per_position.setChecked(True)

    assert not pos_table.table().isColumnHidden(z_btn_col)
    assert not pos_table.table().isColumnHidden(af_btn_col)


def test_core_position_table_disable_does_not_toggle_af(qtbot: QtBot):
    """Disabling the whole table (e.g. while an MDA runs) must not be mistaken
    for the "HAF Offset" checkbox itself losing its own
    enabled state -- that used to hide the AF column and emit valueChanged as
    a side effect, purely because the checkbox's *effective* isEnabled()
    follows its disabled ancestor.
    """
    wdg = MDAWidget()
    qtbot.addWidget(wdg)
    wdg.show()
    pos_table = wdg.stage_positions
    assert isinstance(pos_table, CoreConnectedPositionTable)

    wdg.setValue(MDA)
    af_btn_col = pos_table.table().indexOf(pos_table._af_btn_col)
    pos_table.af_per_position.setChecked(True)
    assert not pos_table.table().isColumnHidden(af_btn_col)

    with qtbot.assertNotEmitted(pos_table.valueChanged, wait=200):
        pos_table.setEnabled(False)
        pos_table.setEnabled(True)

    assert pos_table.af_per_position.isChecked()
    assert not pos_table.table().isColumnHidden(af_btn_col)


def test_core_mda_autofocus(qtbot: QtBot):
    wdg = MDAWidget()
    qtbot.addWidget(wdg)
    wdg.show()

    AF = useq.AxesBasedAF(autofocus_motor_offset=10, axes=("p",))
    POS = [
        useq.Position(x=0, y=0, z=0, sequence=useq.MDASequence(autofocus_plan=AF)),
        useq.Position(x=1, y=1, z=1, sequence=useq.MDASequence(autofocus_plan=AF)),
    ]
    MDA = useq.MDASequence(stage_positions=POS)
    wdg.setValue(MDA)

    assert wdg.value().autofocus_plan
    assert wdg.value().autofocus_plan.autofocus_motor_offset == 10
    assert not wdg.value().stage_positions[0].sequence
    assert not wdg.value().stage_positions[1].sequence

    AF1 = useq.AxesBasedAF(autofocus_motor_offset=15, axes=("p",))
    POS1 = [
        useq.Position(x=0, y=0, z=0, sequence=useq.MDASequence(autofocus_plan=AF)),
        useq.Position(x=1, y=1, z=1, sequence=useq.MDASequence(autofocus_plan=AF1)),
    ]
    MDA = MDA.replace(stage_positions=POS1)

    # here we need to mock the core isContinuousFocusLocked method because the Autofocus
    # demo device cannot be set as "Locked in Focus" and since af_per_position is
    # checked, we would trigger a warning dialog (dialog is tested in previous test)
    with patch.object(wdg._mmc, "isContinuousFocusLocked", return_value=True):
        wdg.setValue(MDA)
    assert not wdg.value().autofocus_plan
    assert (
        wdg.value().stage_positions[0].sequence.autofocus_plan.autofocus_motor_offset
        == 10
    )
    assert (
        wdg.value().stage_positions[1].sequence.autofocus_plan.autofocus_motor_offset
        == 15
    )

    POS2 = [
        useq.Position(x=0, y=0, z=0, sequence=useq.MDASequence(autofocus_plan=AF)),
        useq.Position(
            x=0,
            y=0,
            z=0,
            sequence=useq.MDASequence(
                autofocus_plan=AF,
                grid_plan=useq.GridRowsColumns(rows=2, columns=1),
            ),
        ),
    ]
    MDA = MDA.replace(stage_positions=POS2)

    with patch.object(wdg._mmc, "isContinuousFocusLocked", return_value=True):
        wdg.setValue(MDA)
    assert wdg.value().autofocus_plan
    assert wdg.value().autofocus_plan.autofocus_motor_offset == 10
    assert not wdg.value().stage_positions[0].sequence
    assert wdg.value().stage_positions[1].sequence


def test_af_axis_wdg(qtbot: QtBot):
    wdg = AutofocusAxis()
    qtbot.addWidget(wdg)
    wdg.show()

    assert not wdg.value()
    wdg.setValue(("p", "t", "g"))
    assert wdg.value() == ("p", "t", "g")


def test_keep_shutter_open_wdg(qtbot: QtBot):
    wdg = KeepShutterOpen()
    qtbot.addWidget(wdg)
    wdg.show()

    assert not wdg.value()
    wdg.setValue(("z", "t"))
    assert wdg.value() == ("z", "t")


def test_run_mda_af_warning(qtbot: QtBot):
    wdg = MDAWidget()
    qtbot.addWidget(wdg)
    wdg.show()

    MDA = useq.MDASequence(
        stage_positions=[useq.Position(x=0, y=0, z=0)],
        time_plan=useq.TIntervalLoops(interval=1, loops=2),
        autofocus_plan=useq.AxesBasedAF(axes=("p", "t")),
    )
    wdg.setValue(MDA)

    def _cancel(*args, **kwargs):
        return QMessageBox.StandardButton.Cancel

    with patch.object(QMessageBox, "warning", _cancel):
        wdg.control_btns.run_btn.click()

    assert not wdg._mmc.mda.is_running()

    def _ok(*args, **kwargs):
        return QMessageBox.StandardButton.Ok

    with patch.object(QMessageBox, "warning", _ok):
        with qtbot.waitSignal(wdg._mmc.mda.events.sequenceStarted):
            wdg.control_btns.run_btn.click()
        with qtbot.waitSignal(wdg._mmc.mda.events.sequenceFinished):
            assert wdg._mmc.mda.is_running()


def test_run_mda_af_engaged_but_unused(qtbot: QtBot):
    """AF engaged with no axis selected: offer to switch it off for the run."""
    wdg = MDAWidget()
    qtbot.addWidget(wdg)
    wdg.show()

    wdg.setValue(useq.MDASequence(stage_positions=[useq.Position(x=0, y=0, z=0)]))
    assert not wdg.af_axis.value()

    messages: list[str] = []

    def _capture(_self, _title, msg, *args, **kwargs):
        messages.append(msg)
        return QMessageBox.StandardButton.Cancel

    # the AF device is engaged, but no autofocus axis is selected
    with patch.object(wdg._mmc, "isContinuousFocusLocked", return_value=True):
        with patch.object(QMessageBox, "warning", _capture):
            wdg.control_btns.run_btn.click()

        # cancelling does not run, and leaves the autofocus alone
        assert not wdg._mmc.mda.is_running()
        assert not wdg._restore_af_after_run
        assert len(messages) == 1
        assert "no autofocus axis is selected" in messages[0]

        # accepting switches the autofocus off for the run, then restores it
        with patch.object(QMessageBox, "warning", return_value=QMessageBox.Ok):
            with patch.object(wdg._mmc, "enableContinuousFocus") as mock_af:
                with qtbot.waitSignal(wdg._mmc.mda.events.sequenceFinished):
                    wdg.control_btns.run_btn.click()
                qtbot.waitUntil(lambda: not wdg._restore_af_after_run)
                assert mock_af.call_args_list[0].args == (False,)
                assert mock_af.call_args_list[-1].args == (True,)

    # turning autofocus on and selecting an axis makes the dialog go away for good
    messages.clear()
    wdg.af_axis.setChecked(True)
    wdg.af_axis.use_af_p.setChecked(True)
    with patch.object(wdg._mmc, "isContinuousFocusLocked", return_value=True):
        with patch.object(QMessageBox, "warning", _capture):
            with qtbot.waitSignal(wdg._mmc.mda.events.sequenceFinished):
                wdg.control_btns.run_btn.click()
    assert not messages


@pytest.mark.parametrize("kind", ["hardware", "software"])
def test_run_mda_af_needs_an_axis(qtbot: QtBot, kind: str) -> None:
    """Autofocus checked on no axis would never run: say so instead of running."""
    wdg = MDAWidget()
    qtbot.addWidget(wdg)
    wdg.setValue(useq.MDASequence(stage_positions=[useq.Position(x=0, y=0, z=0)]))
    wdg.af_axis.setChecked(True)
    wdg.af_axis.setKind(kind)
    assert wdg.af_axis.kind() == kind and not wdg.af_axis.value()

    with patch.object(QMessageBox, "warning") as warning:
        with patch.object(wdg, "execute_mda") as execute:
            wdg.control_btns.run_btn.click()
    warning.assert_called_once()
    assert warning.call_args.args[2] == AF_NO_AXIS
    execute.assert_not_called()

    # with an axis, it runs
    wdg.af_axis.use_af_p.setChecked(True)
    with patch.object(QMessageBox, "warning", return_value=QMessageBox.Ok):
        with patch.object(wdg, "execute_mda") as execute:
            wdg.control_btns.run_btn.click()
    execute.assert_called_once()


def test_run_mda_keep_locked_needs_no_axis_nor_engaged_device(qtbot: QtBot) -> None:
    """Keeping the lock runs on no axis, and the acquisition engages the device."""
    wdg = MDAWidget()
    qtbot.addWidget(wdg)
    wdg.setValue(useq.MDASequence(stage_positions=[useq.Position(x=0, y=0, z=0)]))
    wdg.af_axis.setKind("hardware")
    wdg.af_axis.keep_locked.setChecked(True)

    with (
        patch.object(wdg._mmc, "isContinuousFocusLocked", return_value=False),
        patch.object(QMessageBox, "warning") as warning,
        patch.object(wdg, "execute_mda") as execute,
    ):
        wdg.control_btns.run_btn.click()
    warning.assert_not_called()
    execute.assert_called_once()


def test_run_mda_software_af_does_not_want_an_autofocus_device(qtbot: QtBot):
    """A software routine drives the focus stage itself, so the AF device is moot."""
    wdg = MDAWidget()
    qtbot.addWidget(wdg)
    wdg.show()

    wdg.setValue(useq.MDASequence(stage_positions=[useq.Position(x=0, y=0, z=0)]))
    wdg.af_axis.setChecked(True)
    wdg.af_axis.use_software.setChecked(True)
    wdg.af_axis.use_af_p.setChecked(True)
    assert wdg.af_axis.kind() == "software"

    messages: list[str] = []

    def _capture(_self, _title, msg, *args, **kwargs):
        messages.append(msg)
        return QMessageBox.StandardButton.Ok

    # the autofocus device is not engaged -- which is of no concern here
    with patch.object(wdg._mmc, "isContinuousFocusLocked", return_value=False):
        with patch.object(QMessageBox, "warning", _capture):
            with qtbot.waitSignal(wdg._mmc.mda.events.sequenceFinished):
                wdg.control_btns.run_btn.click()
    assert not messages

    # engaged, though, it would fight the routine for the focus drive, so the
    # offer to switch it off for the run still applies.
    with patch.object(wdg._mmc, "isContinuousFocusLocked", return_value=True):
        with patch.object(QMessageBox, "warning", _capture):
            with qtbot.waitSignal(wdg._mmc.mda.events.sequenceFinished):
                wdg.control_btns.run_btn.click()
    assert len(messages) == 1
    assert "autofocus" in messages[0].lower()


def test_af_per_position_is_for_hardware_autofocus_only(qtbot: QtBot):
    """A software routine has no offset motor, so per-position offsets are moot."""
    wdg = MDAWidget()
    qtbot.addWidget(wdg)
    wdg.show()

    pos = wdg.stage_positions
    af_col = pos.table().indexOf(pos.AF)
    af_btn_col = pos.table().indexOf(pos._af_btn_col)
    wdg.setValue(useq.MDASequence(stage_positions=[useq.Position(x=0, y=0, z=0)]))
    pos.af_per_position.setChecked(True)
    assert wdg.af_axis.kind() == "hardware"
    assert pos.af_per_position.isEnabled()
    assert not pos.table().isColumnHidden(af_col)
    assert not pos.table().isColumnHidden(af_btn_col)

    wdg.af_axis.use_software.setChecked(True)
    assert not pos.af_per_position.isEnabled()
    assert pos.af_per_position.isChecked()  # kept for when hardware comes back
    assert pos.af_per_position.toolTip() == AF_PER_POS_SOFTWARE_TOOLTIP
    assert pos.table().isColumnHidden(af_col)
    assert pos.table().isColumnHidden(af_btn_col)
    val = wdg.value()
    assert isinstance(val.autofocus_plan, useq.SoftwareAxesBasedAF)
    assert not val.stage_positions[0].sequence

    # a change of the autofocus device must not bring the offsets back
    wdg._mmc.setProperty("Core", "AutoFocus", "Autofocus")
    assert not pos.af_per_position.isEnabled()
    assert pos.table().isColumnHidden(af_col)

    wdg.af_axis.use_hardware.setChecked(True)
    assert pos.af_per_position.isEnabled()
    assert pos.af_per_position.toolTip() == AF_PER_POS_TOOLTIP
    assert not pos.table().isColumnHidden(af_col)
    assert not pos.table().isColumnHidden(af_btn_col)


def test_autofocus_section_is_left_disabled_during_a_run(qtbot: QtBot):
    """Every editor is disabled while acquiring; autofocus must not re-enable itself."""
    wdg = MDAWidget()
    qtbot.addWidget(wdg)

    wdg._update_autofocus_enablement()
    assert wdg.af_axis.isEnabled()

    with patch.object(wdg._mmc.mda, "is_running", return_value=True):
        wdg.af_axis.setEnabled(False)
        # a value change mid-run (ours or the engine's) must not undo that
        wdg._update_autofocus_enablement()
        assert not wdg.af_axis.isEnabled()

    wdg._update_autofocus_enablement()
    assert wdg.af_axis.isEnabled()


def test_a_software_routine_can_be_tried_out_from_its_settings(qtbot: QtBot):
    """Settings are guesswork until tried, so the dialog can run the routine."""
    wdg = MDAWidget()
    qtbot.addWidget(wdg)
    runner = wdg.af_axis._test_runner
    assert runner is not None  # the core-aware widget supplies the microscope

    wdg._mmc.setZPosition(10.0)
    result = runner(
        "oughtafocus",
        {"search_range_um": 20.0, "optimizer": "zstack", "tolerance_um": 4.0},
        lambda: False,
    )
    assert result.succeeded, result.message
    assert result.method == "oughtafocus"
    assert result.n_images > 1
    # the same path an acquisition takes: the drive is left at what it found
    assert wdg._mmc.getZPosition() == pytest.approx(result.z_after)


def test_a_routine_is_not_tried_out_during_an_acquisition(qtbot: QtBot):
    """It would fight the run for the stage, and spoil the data besides."""
    wdg = MDAWidget()
    qtbot.addWidget(wdg)
    runner = wdg.af_axis._test_runner
    assert runner is not None

    with patch.object(wdg._mmc.mda, "is_running", return_value=True):
        with pytest.raises(RuntimeError, match="acquisition is running"):
            runner("oughtafocus", {}, lambda: False)


def test_run_mda_af_engaged_with_absolute_z(qtbot: QtBot):
    """With an absolute z plan there is no axis to select, so say so instead."""
    wdg = MDAWidget()
    qtbot.addWidget(wdg)
    wdg.show()

    # an absolute (TOP_BOTTOM) z plan disables the af_axis widget entirely
    with patch.object(QMessageBox, "warning", return_value=QMessageBox.Ok):
        wdg.setValue(
            useq.MDASequence(
                stage_positions=[useq.Position(x=0, y=0, z=0)],
                z_plan=useq.ZTopBottom(top=1, bottom=-1, step=1),
            )
        )
    assert not wdg.af_axis.isEnabled()
    assert not wdg.af_axis.value()

    messages: list[str] = []

    def _capture(_self, _title, msg, *args, **kwargs):
        messages.append(msg)
        return QMessageBox.StandardButton.Cancel

    with patch.object(wdg._mmc, "isContinuousFocusLocked", return_value=True):
        with patch.object(QMessageBox, "warning", _capture):
            wdg.control_btns.run_btn.click()

    assert not wdg._mmc.mda.is_running()
    assert len(messages) == 1
    assert "cannot be used with a Z Plan with Absolute Z Positions" in messages[0]


def test_af_per_position_enabled_after_run(
    qtbot: QtBot, global_mmcore: CMMCorePlus
) -> None:
    """'HAF Offset' is enabled again after an MDA run.

    The MDA widget disables its tabs while an MDA runs. When the run ends, the
    checkbox, its checked state and the AF column must come back.
    """
    wdg = MDAWidget()
    qtbot.addWidget(wdg)
    wdg.setValue(useq.MDASequence(stage_positions=[(0, 0, 0)]))
    pos_table = wdg.stage_positions
    af = pos_table.af_per_position
    af.setChecked(True)
    af_col = pos_table.table().indexOf(pos_table.AF)
    assert af.isEnabled()
    assert not pos_table.table().isColumnHidden(af_col)

    with qtbot.waitSignal(global_mmcore.mda.events.sequenceFinished):
        wdg.execute_mda(None)

    qtbot.waitUntil(af.isEnabled, timeout=2000)
    assert af.isChecked()
    assert not pos_table.table().isColumnHidden(af_col)


def test_af_axes_kept_after_run_with_unchecked_positions(
    qtbot: QtBot, global_mmcore: CMMCorePlus
) -> None:
    """The AF axes stay in the sequence after a run with an unchecked Positions tab.

    The content of an unchecked tab must stay disabled after a run. Else 'HAF
    Offset' is active, and value() leaves out the AF axes.
    """
    wdg = MDAWidget()
    qtbot.addWidget(wdg)
    wdg.stage_positions.af_per_position.setChecked(True)
    wdg.tab_wdg.setChecked(wdg.stage_positions, False)
    wdg.af_axis.setValue(("t",))
    assert wdg.value().autofocus_plan.axes == ("t",)

    with qtbot.waitSignal(global_mmcore.mda.events.sequenceFinished):
        wdg.execute_mda(None)

    qtbot.waitUntil(wdg.save_info.isEnabled, timeout=2000)
    assert not wdg.stage_positions.isEnabled()
    assert wdg.value().autofocus_plan.axes == ("t",)
    # also if the content of the unchecked tab is enabled in another way
    wdg.stage_positions.setEnabled(True)
    assert wdg.value().autofocus_plan.axes == ("t",)


@pytest.mark.parametrize("widget_cls", [MDAWidget, CollapsibleMDAWidget])
def test_unchecked_tab_usable_after_run(
    qtbot: QtBot, global_mmcore: CMMCorePlus, widget_cls: type[MDAWidget]
) -> None:
    """A tab unchecked during a run can be checked and used after the run."""
    wdg = widget_cls()
    qtbot.addWidget(wdg)
    for editor in (wdg.grid_plan, wdg.z_plan):
        wdg.tab_wdg.setChecked(editor, False)

    wdg._enable_widgets(False)
    wdg._enable_widgets(True)

    for editor in (wdg.grid_plan, wdg.z_plan):
        assert not editor.isEnabled()
        wdg.tab_wdg.setChecked(editor, True)
        assert editor.isEnabled()


def test_af_stays_disabled_after_run_with_absolute_z(
    qtbot: QtBot, global_mmcore: CMMCorePlus
) -> None:
    """The autofocus stays disabled after a run with an absolute (TOP_BOTTOM) z plan."""
    mmc = global_mmcore
    wdg = MDAWidget()
    qtbot.addWidget(wdg)
    wdg.af_axis.setValue(("t",))
    with patch.object(QMessageBox, "warning", lambda *args, **kwargs: True):
        wdg.tab_wdg.setChecked(wdg.z_plan, True)
        wdg.z_plan.setMode(wdg.z_plan.Mode.TOP_BOTTOM)
    assert not wdg.af_axis.isEnabled()
    assert not wdg.value().autofocus_plan

    with qtbot.waitSignal(mmc.mda.events.sequenceFinished):
        wdg.execute_mda(None)

    qtbot.waitUntil(wdg.save_info.isEnabled, timeout=2000)
    assert not wdg.af_axis.isEnabled()
    assert not wdg.value().autofocus_plan


def test_af_per_position_stays_disabled_after_run_without_af_device(
    qtbot: QtBot, global_mmcore: CMMCorePlus
) -> None:
    """Per-position AF offsets stay disabled after a run with no autofocus device.

    (Software autofocus needs no device, so the autofocus section itself stays usable.)
    """
    mmc = global_mmcore
    wdg = MDAWidget()
    qtbot.addWidget(wdg)
    with qtbot.waitSignal(mmc.events.propertyChanged):
        mmc.setProperty("Core", "AutoFocus", "")
    assert not wdg.stage_positions.af_per_position.isEnabled()

    with qtbot.waitSignal(mmc.mda.events.sequenceFinished):
        wdg.execute_mda(None)

    qtbot.waitUntil(wdg.save_info.isEnabled, timeout=2000)
    assert not wdg.stage_positions.af_per_position.isEnabled()


def test_core_connected_channel_wdg(qtbot: QtBot):
    wdg = CoreConnectedChannelTable()
    qtbot.addWidget(wdg)
    wdg.show()

    # delete current channel group
    wdg._mmc.deleteConfigGroup("Channel")

    # "Channel" not in combo
    assert "Channel" not in [
        wdg._group_combo.itemText(i) for i in range(wdg._group_combo.count())
    ]

    # create new channel group called "Channels" (before it was "Channel")
    wdg._mmc.defineConfig("Channels", "DAPI", "Dichroic", "Label", "400DCLP")
    wdg._mmc.defineConfig("Channels", "FITC", "Dichroic", "Label", "Q505LP")

    assert "Channel" not in wdg._mmc.getAvailableConfigGroups()
    assert "Channels" in wdg._mmc.getAvailableConfigGroups()

    wdg._group_combo.setCurrentText("Channels")

    with qtbot.waitSignals([wdg.valueChanged], order="strict", timeout=1000):
        wdg.act_add_row.trigger()
        wdg.act_add_row.trigger()

    value = wdg.value()
    assert len(value) == 2
    assert value[0].group == "Channels"
    assert value[1].group == "Channels"


def test_enable_core_tab(qtbot: QtBot):
    wdg = MDAWidget()
    qtbot.addWidget(wdg)
    wdg.show()

    def wdgs_enabled(mda_tabs: CoreMDATabs) -> bool:
        return (
            mda_tabs.time_plan.isEnabled()
            and mda_tabs.stage_positions.isEnabled()
            and mda_tabs.z_plan.isEnabled()
            and mda_tabs.grid_plan.isEnabled()
            and mda_tabs.channels.isEnabled()
        )

    mda_tabs = cast("CoreMDATabs", wdg.tab_wdg)
    for t in range(mda_tabs.count()):
        mda_tabs.setChecked(t, True)
    mda_tabs._enable_tabs(False)

    mda_tabs._enable_tabs(True)
    # all tabs are enabled (you can switch between them)
    assert all(mda_tabs.tabBar().isTabEnabled(t) for t in range(mda_tabs.count()))
    # the tabs checkboxes are enabled
    assert all(cbox.isEnabled() for cbox in mda_tabs._cboxes)
    # the the tabs content is enabled
    assert wdgs_enabled(mda_tabs)

    mda_tabs._enable_tabs(False)

    # all tabs are still enabled (you can still switch between them)
    assert all(mda_tabs.tabBar().isTabEnabled(t) for t in range(mda_tabs.count()))
    # the tab checkboxes are disabled
    assert not any(cbox.isEnabled() for cbox in mda_tabs._cboxes)
    # the the tabs content is disabled
    assert not any(
        wdg.isEnabled()
        for wdg in (
            mda_tabs.time_plan,
            mda_tabs.stage_positions,
            mda_tabs.z_plan,
            mda_tabs.grid_plan,
            mda_tabs.channels,
        )
    )

    # the content of an unchecked tab stays disabled
    mda_tabs.setChecked(mda_tabs.time_plan, False)
    mda_tabs._enable_tabs(True)
    assert not mda_tabs.time_plan.isEnabled()
    assert mda_tabs.stage_positions.isEnabled()


def test_relative_z_with_no_include_z(global_mmcore: CMMCorePlus, qtbot: QtBot):
    wdg = MDAWidget()
    qtbot.addWidget(wdg)
    wdg.show()

    MDA = useq.MDASequence(
        channels=[{"config": "DAPI", "exposure": 1}],
        stage_positions=[(1, 2, 3), (4, 5, 6)],
        z_plan=useq.ZRangeAround(go_up=True, range=2.0, step=1.0),
    )
    wdg.setValue(MDA)

    wdg._mmc.setZPosition(30)
    wdg._mmc.waitForSystem()

    assert wdg.stage_positions.include_z.isChecked()
    assert wdg.value().stage_positions[0].z == 3
    assert wdg.value().stage_positions[1].z == 6

    wdg.stage_positions.include_z.setChecked(False)
    assert not wdg.stage_positions.include_z.isChecked()
    assert wdg.value().stage_positions[0].z == 30
    assert wdg.value().stage_positions[1].z == 30


def _plate_sequence(**kwargs: object) -> useq.MDASequence:
    plate = useq.WellPlatePlan(
        plate=96, a1_center_xy=(0, 0), selected_wells=([0], [0, 1])
    )
    return useq.MDASequence(
        channels=[{"config": "DAPI", "exposure": 1}], stage_positions=plate, **kwargs
    )


@pytest.mark.parametrize("include_z", [True, False])
def test_plate_relative_z_anchored_at_run(
    global_mmcore: CMMCorePlus, qtbot: QtBot, include_z: bool
) -> None:
    """A relative z plan of a plate plan is centered on the current z when run.

    The plate plan itself is kept (in value() and in the run sequence), and its
    positions have no z, so they never move the focus stage to z=0.
    """
    wdg = MDAWidget()
    qtbot.addWidget(wdg)
    wdg.setValue(_plate_sequence(z_plan=useq.ZRangeAround(range=2.0, step=1.0)))
    wdg.stage_positions.include_z.setChecked(include_z)
    global_mmcore.setZPosition(30)
    global_mmcore.waitForSystem()

    # value() (e.g. Save MDA Settings) keeps the plate plan and the relative z plan
    value = wdg.value()
    assert isinstance(value.stage_positions, useq.WellPlatePlan)
    assert isinstance(value.z_plan, useq.ZRangeAround)

    with patch.object(global_mmcore, "run_mda") as run_mda:
        wdg.execute_mda(None)
    seq = run_mda.call_args.args[0]
    assert isinstance(seq.stage_positions, useq.WellPlatePlan)
    assert isinstance(seq.z_plan, useq.ZTopBottom)
    assert {p.z for p in seq.stage_positions} == {None}
    assert sorted({e.z_pos for e in seq}) == [29, 30, 31]


def test_plate_shows_z_info_instead_of_include_z(
    global_mmcore: CMMCorePlus, qtbot: QtBot
) -> None:
    wdg = MDAWidget()
    qtbot.addWidget(wdg)
    wdg.show()
    pos = wdg.stage_positions
    # (isHidden: the positions tab may not be the current one)
    assert pos._hcs_z_info.isHidden()
    wdg.setValue(_plate_sequence())
    assert not pos._hcs_z_info.isHidden()
    assert "run time" in pos._hcs_z_info.text()
    assert pos.include_z.isHidden()
    # back to regular positions
    wdg.setValue(useq.MDASequence(stage_positions=[(0, 0, 0)]))
    assert pos._hcs_z_info.isHidden()
    assert not pos.include_z.isHidden()


def test_plate_without_z_plan_does_not_move_z(
    global_mmcore: CMMCorePlus, qtbot: QtBot
) -> None:
    wdg = MDAWidget()
    qtbot.addWidget(wdg)
    wdg.setValue(_plate_sequence())
    with patch.object(global_mmcore, "run_mda") as run_mda:
        wdg.execute_mda(None)
    seq = run_mda.call_args.args[0]
    assert isinstance(seq.stage_positions, useq.WellPlatePlan)
    assert seq.z_plan is None
    assert {e.z_pos for e in seq} == {None}


@pytest.mark.parametrize(
    "z_plan",
    [
        useq.ZRangeAround(range=4, step=1),
        useq.ZRangeAround(range=4.3, step=0.7, go_up=False),
        useq.ZAboveBelow(above=3, below=1.5, step=0.5),
        useq.ZRelativePositions(relative=[0, -2, 5]),
        useq.ZRelativePositions(relative=[1, 2], go_up=False),
    ],
)
@pytest.mark.parametrize("center", [0.0, 30.0, -1234.567])
def test_absolute_z_plan(z_plan: useq.ZPlan, center: float) -> None:
    from pymmcore_widgets.mda._core_mda import absolute_z_plan

    absolute = absolute_z_plan(z_plan, center)  # type: ignore[arg-type]
    assert not absolute.is_relative
    assert list(absolute) == pytest.approx([center + z for z in z_plan])
    if hasattr(z_plan, "step"):
        assert isinstance(absolute, useq.ZTopBottom)


def test_mda_no_pos_set(global_mmcore: CMMCorePlus, qtbot: QtBot):
    wdg = MDAWidget()
    qtbot.addWidget(wdg)
    wdg.show()

    global_mmcore.setXYPosition(10, 20)
    global_mmcore.setZPosition(30)

    MDA = useq.MDASequence(channels=[{"config": "DAPI", "exposure": 1}])
    wdg.setValue(MDA)
    wdg._mmc.waitForSystem()

    assert wdg.value().stage_positions
    assert round(wdg.value().stage_positions[0].x) == 10
    assert round(wdg.value().stage_positions[0].y) == 20
    assert round(wdg.value().stage_positions[0].z) == 30

    assert wdg.value().axis_order[0] == "p"


@pytest.mark.parametrize("ext", ["json", "yaml"])
def test_core_mda_wdg_load_save(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ext: str
) -> None:
    wdg = MDAWidget()
    qtbot.addWidget(wdg)
    wdg.show()

    dest = tmp_path / f"sequence.{ext}"
    # monkeypatch the dialog to load/save to our temp file
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a: (dest, None))
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a: (dest, None))

    # write the sequence to file and load the widget from it
    mda = MDA.replace(metadata={**MDA.metadata, PYMMCW_METADATA_KEY: SAVE_META})
    dest.write_text(mda.yaml() if ext == "yaml" else mda.model_dump_json())
    wdg.load()

    meta = wdg.value().metadata[PYMMCW_METADATA_KEY]
    assert meta["save_dir"] == SAVE_META["save_dir"]
    assert meta["save_name"] == SAVE_META["save_name"]
    assert meta["format"] == SAVE_META["format"]

    # save the widget to file and load it back
    dest.unlink()
    wdg.save()
    assert useq.MDASequence.from_file(dest).metadata[PYMMCW_METADATA_KEY] == meta


def test_mda_set_value_with_seq_metadata(qtbot: QtBot) -> None:
    """Test setting the value of the MDAWidget with a seq that has save metadata."""
    mda = MDAWidget()
    qtbot.addWidget(mda)

    mda.setValue(useq.MDASequence(metadata={PYMMCW_METADATA_KEY: SAVE_META}))
    assert mda.save_info.isChecked()
    assert mda.save_info.save_dir.text() == SAVE_META["save_dir"]
    assert mda.save_info.save_name.text() == SAVE_META["save_name"]
    assert mda.save_info._writer_combo.currentText() == SAVE_META["format"]


def test_mda_sequenceFinished_save_name(
    global_mmcore: CMMCorePlus,
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test that the save name is updated after the sequence is finished."""
    mda_wdg = MDAWidget(mmcore=global_mmcore)
    qtbot.addWidget(mda_wdg)

    # add a file to tempdir
    requested_file = tmp_path / "name.ome.tiff"

    mda_wdg.save_info.setValue(requested_file)
    assert mda_wdg.save_info.isChecked()
    assert mda_wdg.save_info.value()["save_name"] == "name.ome.tiff"

    requested_file.touch()  # mock the write
    mda_wdg._on_mda_finished(mda_wdg.value())

    # the save widget should now have a new name
    assert mda_wdg.save_info.value()["save_name"] == "name_001.ome.tiff"


@pytest.mark.parametrize("extension", [".ome.tiff", ".ome.tif", ".ome.zarr", ""])
def test_get_next_available_paths(extension: str, tmp_path: Path) -> None:
    # non existing paths returns the same path
    path = tmp_path / f"test{extension}"
    assert get_next_available_path(path) == path

    make: Callable = Path.mkdir if extension in {".ome.zarr", ""} else Path.touch

    # existing files add a counter to the path
    make(path)
    assert get_next_available_path(path) == tmp_path / f"test_001{extension}"

    # if a path with a counter exists, the next (maximum) counter is used
    make(tmp_path / f"test_004{extension}")
    assert get_next_available_path(path) == tmp_path / f"test_005{extension}"


def test_get_next_available_paths_special_cases(tmp_path: Path) -> None:
    base = tmp_path / "test.txt"
    assert get_next_available_path(base).name == base.name

    # only 3+ digit numbers are considered as counters
    (tmp_path / "test_04.txt").touch()
    assert get_next_available_path(base).name == base.name

    # if an existing thing with a higher number is there, the next number is used
    # (even if the requested path does not exist, but has a lower number)
    (tmp_path / "test_004.txt").touch()
    assert get_next_available_path(tmp_path / "test_003.txt").name == "test_005.txt"

    # if we explicitly ask for a higher number, we should get it
    assert get_next_available_path(tmp_path / "test_010.txt").name == "test_010.txt"

    # only 3+ digit numbers are considered as counters, so test_02 is a distinct stem
    # unrelated to test_004.txt — it should be returned as-is since it doesn't exist
    assert get_next_available_path(tmp_path / "test_02.txt").name == "test_02.txt"

    # we go to the next number of digits if need be
    (tmp_path / "test_999.txt").touch()
    assert get_next_available_path(base).name == "test_1000.txt"

    # more than 3 digits are used as is
    high = tmp_path / "test_12345.txt"
    high.touch()
    assert get_next_available_path(high).name == "test_12346.txt"


def test_available_path_ignores_other_stems(tmp_path: Path) -> None:
    (tmp_path / "sample_other_999.ome.tiff").touch()
    (tmp_path / "sample_other_999").mkdir()
    requested = tmp_path / "sample.ome.tiff"
    assert get_next_available_path(requested) == requested


def test_available_path_detects_zero_counter_directory(tmp_path: Path) -> None:
    (tmp_path / "sample_000").mkdir()
    assert get_next_available_path(tmp_path / "sample_000.ome.tiff") == (
        tmp_path / "sample_001.ome.tiff"
    )


def test_moving_channel_preserves_intensity(
    qtbot: QtBot, global_mmcore: CMMCorePlus
) -> None:
    wdg = CoreConnectedChannelTable(2, global_mmcore)
    qtbot.addWidget(wdg)
    settings = {
        "exposure": 25.0,
        "light_source": "Camera · TestProperty2",
        "intensity": 0.5,
    }
    wdg.setRowSettings(1, settings)
    other = wdg.rowSettings(0)
    wdg.table().selectRow(1)
    wdg.act_move_up.trigger()
    assert wdg.rowSettings(0) == settings
    assert wdg.rowSettings(1) == other


def test_core_mda_with_hcs_value(
    qtbot: QtBot, global_mmcore: CMMCorePlus, core_instance_mock: Mock
) -> None:
    wdg = MDAWidget(mmcore=global_mmcore)
    qtbot.addWidget(wdg)
    wdg.show()

    # uncheck all tabs
    for t in range(wdg.tab_wdg.count() + 1):
        wdg.tab_wdg.setChecked(t, False)

    assert wdg.stage_positions._hcs_wizard is None
    assert wdg.stage_positions._plate_plan is None

    pos = useq.WellPlatePlan(
        plate="96-well", a1_center_xy=(0, 0), selected_wells=((0, 1), (0, 1))
    )
    seq = useq.MDASequence(stage_positions=pos)

    mock = Mock()
    wdg.valueChanged.connect(mock)
    core_instance_mock.reset_mock()
    wdg.setValue(seq)
    mock.assert_called_once()
    core_instance_mock.assert_not_called()

    assert wdg.value().stage_positions == pos
    assert wdg.stage_positions.table().rowCount() == len(pos)

    assert isinstance(wdg.stage_positions._hcs_wizard, HCSWizard)
    assert wdg.stage_positions._plate_plan == pos


def test_core_mda_hcs_import_stops_live(
    qtbot: QtBot, global_mmcore: CMMCorePlus
) -> None:
    wdg = CoreConnectedPositionTable(mmcore=global_mmcore)
    qtbot.addWidget(wdg)
    global_mmcore.startContinuousSequenceAcquisition()
    plan = useq.WellPlatePlan(
        plate="96-well", a1_center_xy=(0, 0), selected_wells=((0,), (0,))
    )
    wdg._update_table_positions(plan)
    assert not global_mmcore.isSequenceRunning()
    assert wdg.value() == plan


def test_core_mda_run_disables_owned_dialogs(
    qtbot: QtBot, global_mmcore: CMMCorePlus
) -> None:
    wdg = MDAWidget(mmcore=global_mmcore)
    qtbot.addWidget(wdg)
    wizard = wdg.stage_positions._hcs
    nested = QDialog(wizard)
    wdg._on_mda_started()
    assert not wizard.isEnabled()
    assert not nested.isEnabled()
    wdg._on_mda_finished(useq.MDASequence())
    assert wizard.isEnabled()
    assert nested.isEnabled()


def test_core_mda_with_hcs_enable_disable(
    qtbot: QtBot, global_mmcore: CMMCorePlus
) -> None:
    wdg = MDAWidget()
    qtbot.addWidget(wdg)
    wdg.show()

    table = wdg.stage_positions.table()
    name_col = table.indexOf(wdg.stage_positions.NAME)
    xy_btn_col = table.indexOf(wdg.stage_positions._xy_btn_col)
    z_btn_col = table.indexOf(wdg.stage_positions._z_btn_col)
    z_col = table.indexOf(wdg.stage_positions.Z)
    sub_seq_btn_col = table.indexOf(wdg.stage_positions.SEQ)

    mda = useq.MDASequence(stage_positions=[(0, 0, 0), (1, 1, 1)])
    wdg.setValue(mda)

    model = table.model()
    tooltip = Qt.ItemDataRole.ToolTipRole
    # edit table btn is hidden
    assert wdg.stage_positions._edit_hcs_pos.isHidden()
    assert not model.index(0, name_col).data(tooltip)
    # all table visible
    assert not table.isColumnHidden(name_col)
    assert not table.isColumnHidden(xy_btn_col)
    assert not table.isColumnHidden(z_btn_col)
    assert not table.isColumnHidden(z_col)
    assert not table.isColumnHidden(sub_seq_btn_col)
    # name_col_checkbox can be checked
    for row in range(table.rowCount()):
        assert model.index(row, name_col).flags() & Qt.ItemFlag.ItemIsUserCheckable
    # all toolbar actions enabled
    assert all(action.isEnabled() for action in wdg.stage_positions.toolBar().actions())
    # include_z checkbox enabled
    assert wdg.stage_positions.include_z.isEnabled()
    # autofocus checkbox enabled
    assert wdg.stage_positions.af_per_position.isEnabled()

    mda = useq.MDASequence(
        stage_positions=useq.WellPlatePlan(
            plate="96-well",
            a1_center_xy=(0, 0),
            selected_wells=((0, 1), (0, 1)),
        )
    )
    wdg.setValue(mda)

    # edit table btn is visible
    assert not wdg.stage_positions._edit_hcs_pos.isHidden()
    assert model.index(0, name_col).data(tooltip) == HCS_LOCKED_TOOLTIP
    # all columns hidden but name
    assert not table.isColumnHidden(name_col)
    assert table.isColumnHidden(xy_btn_col)
    assert table.isColumnHidden(z_btn_col)
    assert table.isColumnHidden(z_col)
    assert table.isColumnHidden(sub_seq_btn_col)
    # name_col_checkbox cannot be checked, but the row can still be selected
    for row in range(table.rowCount()):
        flags = model.index(row, name_col).flags()
        assert not flags & Qt.ItemFlag.ItemIsUserCheckable
        assert flags & Qt.ItemFlag.ItemIsSelectable
    # all toolbar actions disabled but the move stage checkbox
    assert all(
        not action.isEnabled() for action in wdg.stage_positions.toolBar().actions()[1:]
    )
    # include_z checkbox disabled
    assert wdg.stage_positions.include_z.isHidden()
    # autofocus checkbox disabled
    assert wdg.stage_positions.af_per_position.isHidden()


def test_core_mda_hcs_import_is_fast_and_has_no_cell_widgets(
    qtbot: QtBot, global_mmcore: CMMCorePlus
) -> None:
    wdg = CoreConnectedPositionTable(mmcore=global_mmcore)
    qtbot.addWidget(wdg)
    wdg.show()
    plan = useq.WellPlatePlan(
        plate=useq.WellPlate.from_str("96-well"),
        a1_center_xy=(0, 0),
        selected_wells=(
            tuple(r for r in range(8) for _ in range(12)),
            tuple(c for _ in range(8) for c in range(12)),
        ),
        well_points_plan=useq.GridRowsColumns(
            rows=15, columns=7, fov_width=10, fov_height=10
        ),
    )
    assert len(plan) > 10_000
    assert wdg._hcs  # create the wizard: the import syncs it, but it is not timed

    start = time.perf_counter()
    wdg.setValue(plan)
    QApplication.processEvents()
    # generous: a widget per cell took seconds for a quarter of these positions
    assert time.perf_counter() - start < 2
    table = wdg.table()
    assert table.rowCount() == len(plan)
    assert not table.viewport().findChildren(QWidget)


def test_core_mda_hcs_double_click_asks_to_unlock(
    qtbot: QtBot, global_mmcore: CMMCorePlus, monkeypatch: pytest.MonkeyPatch
) -> None:
    wdg = CoreConnectedPositionTable(mmcore=global_mmcore)
    qtbot.addWidget(wdg)
    wdg.show()
    plan = useq.WellPlatePlan(
        plate="96-well", a1_center_xy=(0, 0), selected_wells=((0,), (0,))
    )
    wdg.setValue(plan)
    table = wdg.table()
    x = table.model().index(0, table.indexOf(wdg.X))
    assert not x.flags() & Qt.ItemFlag.ItemIsEditable

    monkeypatch.setattr(QMessageBox, "exec", lambda _: QMessageBox.StandardButton.Yes)
    # a double-click starts with a press, which QTest's mouseDClick leaves out
    click_cell(qtbot, table, 0, x.column())
    pos = table.visualRect(x).center()
    qtbot.mouseDClick(table.viewport(), Qt.MouseButton.LeftButton, pos=pos)
    assert wdg._plate_plan is None
    assert x.flags() & Qt.ItemFlag.ItemIsEditable


def test_core_position_table_moves_stage_only_from_name(
    qtbot: QtBot, global_mmcore: CMMCorePlus
) -> None:
    wdg = CoreConnectedPositionTable(mmcore=global_mmcore)
    qtbot.addWidget(wdg)
    wdg.resize(900, 400)
    wdg.show()
    wdg.setValue([useq.Position(x=100, y=200, z=1), useq.Position(x=300, y=400, z=2)])
    wdg.move_to_selection.setChecked(True)
    table = wdg.table()

    with patch.object(global_mmcore, "setXYPosition") as move:
        # a click on a coordinate edits it, and does not move the stage
        click_cell(qtbot, table, 1, table.indexOf(wdg.X))
        assert table.indexWidget(table.model().index(1, table.indexOf(wdg.X)))
        # nor does one on a button setting it from the stage
        click_cell(qtbot, table, 0, table.indexOf(wdg._z_btn_col), button=0)
        move.assert_not_called()
        # a click on a Name does
        click_cell(qtbot, table, 0, table.indexOf(wdg.NAME))
        move.assert_called_once_with(100, 200)


@pytest.mark.parametrize("ext", ["json", "yaml"])
def test_core_mda_with_hcs_load_save(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ext: str
) -> None:
    wdg = MDAWidget()
    qtbot.addWidget(wdg)
    wdg.show()

    dest = tmp_path / f"sequence.{ext}"
    # monkeypatch the dialog to load/save to our temp file
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a: (dest, None))
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a: (dest, None))

    # write the sequence to file and load the widget from it
    mda = MDA.replace(
        stage_positions=useq.WellPlatePlan(
            plate="96-well",
            a1_center_xy=(0, 0),
            selected_wells=((0, 0), (1, 1)),
            well_points_plan=useq.RelativePosition(fov_width=512.0, fov_height=512.0),
        )
    )
    dest.write_text(mda.yaml() if ext == "yaml" else mda.model_dump_json())
    wdg.load()

    pos = wdg.value().stage_positions

    # save the widget to file and load it back
    dest.unlink()
    wdg.save()
    assert useq.MDASequence.from_file(dest).stage_positions == pos


SEQ = useq.MDASequence(
    metadata={"pymmcore_widgets": {"version": "0.7.3.dev116+g74ab0881"}},
    axis_order=("p", "c"),
    stage_positions=(
        useq.AbsolutePosition(
            x=0.0,
            y=0.0,
            z=0.0,
            sequence=useq.MDASequence(
                autofocus_plan=useq.AxesBasedAF(autofocus_motor_offset=0.0, axes=("p",))
            ),
        ),
        useq.AbsolutePosition(
            x=0.0,
            y=0.0,
            z=0.0,
            sequence=useq.MDASequence(
                autofocus_plan=useq.AxesBasedAF(
                    autofocus_motor_offset=10.0, axes=("p",)
                )
            ),
        ),
    ),
    channels=(useq.Channel(config="DAPI", exposure=100.0),),
)


def test_core_mda_autofocus_set_value(
    qtbot: QtBot,
    global_mmcore: CMMCorePlus,
) -> None:
    mmc = global_mmcore
    mmc.unloadDevice("Autofocus")  # or mmc.setProperty("Core", "AutoFocus", "")

    wdg = MDAWidget()
    qtbot.addWidget(wdg)
    wdg.show()

    wdg.setValue(SEQ)

    # SEQ asks for hardware autofocus, which this microscope cannot do, so no plan
    # comes out of it -- not even a software one, since the kind is never switched
    # for the user
    assert not wdg.value().autofocus_plan
    assert not wdg.value().stage_positions[0].sequence
    assert not wdg.value().stage_positions[1].sequence
    assert not wdg.af_axis.use_hardware.isEnabled()
    assert wdg.af_axis.use_af_p.isChecked()
    assert wdg.af_axis.value() == ()
    # the section itself stays usable: a software routine needs no autofocus device
    assert wdg.af_axis.isEnabled()
    assert wdg.af_axis.use_software.isEnabled()
    assert wdg.af_axis.toolTip() == AF_AXIS_TOOLTIP
    # ... but a per-position offset is a hardware-autofocus feature
    assert not wdg.stage_positions.af_per_position.isEnabled()
    assert wdg.stage_positions.af_per_position.isChecked()
    assert wdg.stage_positions.af_per_position.toolTip() == AF_UNAVAILABLE
    af_btn_col = wdg.stage_positions.table().indexOf(wdg.stage_positions._af_btn_col)
    assert wdg.stage_positions.table().isColumnHidden(af_btn_col)


@pytest.mark.parametrize("trigger", ["zplan", "core"])
def test_core_mda_autofocus_and_z_plan(
    qtbot: QtBot, global_mmcore: CMMCorePlus, trigger: str
) -> None:
    mmc = global_mmcore
    wdg = MDAWidget()
    qtbot.addWidget(wdg)
    wdg.show()

    pos_table = wdg.stage_positions
    af_col = pos_table.table().indexOf(pos_table.AF)
    af_btn_col = pos_table.table().indexOf(pos_table._af_btn_col)

    wdg.setValue(SEQ)

    # no general autofocus plan since each pos has a sequence with autofocus plan
    assert not wdg.value().autofocus_plan
    assert wdg.value().stage_positions[0].sequence.autofocus_plan
    assert wdg.value().stage_positions[1].sequence.autofocus_plan

    # af_axis and af_per_position should be checked and enabled
    assert wdg.af_axis.value() == ("p",)
    assert wdg.af_axis.toolTip() == AF_AXIS_TOOLTIP
    assert pos_table.af_per_position.isEnabled()
    assert pos_table.af_per_position.isChecked()
    assert pos_table.af_per_position.toolTip() == AF_PER_POS_TOOLTIP
    # AF column should be visible
    assert not pos_table.table().isColumnHidden(af_col)
    assert not pos_table.table().isColumnHidden(af_btn_col)

    # trigger the z plan tab TopBottom mode
    if trigger == "zplan":
        # while autofocus is in use, the TopBottom (absolute Z) mode cannot be
        # selected...
        wdg.tab_wdg.setChecked(wdg.z_plan, True)
        assert wdg.z_plan.isModeBlocked(wdg.z_plan.Mode.TOP_BOTTOM)
        assert wdg.z_plan._btn_top_bot.toolTip() == TOP_BOTTOM_AF_TOOLTIP
        # ... but one set from code wins, and disables autofocus, without a message
        with patch.object(QMessageBox, "warning") as warning:
            wdg.z_plan.setValue(useq.ZTopBottom(top=10, bottom=0, step=1))
        warning.assert_not_called()

    # disable autofocus device
    elif trigger == "core":
        assert mmc.getAutoFocusDevice() == "Autofocus"
        with qtbot.waitSignal(mmc.events.propertyChanged):
            mmc.setProperty("Core", "AutoFocus", "")

    if trigger == "zplan":
        # an absolute z plan rules out autofocus of either kind: it would override
        # the focus position autofocus had just corrected
        assert not wdg.af_axis.isEnabled()
        assert wdg.af_axis.toolTip() == AF_DISABLED_TOOLTIP
        assert pos_table.af_per_position.toolTip() == AF_DISABLED_TOOLTIP
    else:
        # without an autofocus device the hardware kind is out, but a software
        # routine needs only a camera and a focus stage, so the section stays usable
        assert wdg.af_axis.isEnabled()
        assert not wdg.af_axis.use_hardware.isEnabled()
        assert wdg.af_axis.toolTip() == AF_AXIS_TOOLTIP
        assert pos_table.af_per_position.toolTip() == AF_UNAVAILABLE

    # either way, the selected mode cannot run, so no plan comes out
    assert wdg.af_axis.use_af_p.isChecked()
    assert not wdg.af_axis.value()
    # per-position offsets are a hardware-autofocus feature
    assert not pos_table.af_per_position.isEnabled()
    assert pos_table.af_per_position.isChecked()
    # AF column should be hidden
    assert pos_table.table().isColumnHidden(af_col)
    assert pos_table.table().isColumnHidden(af_btn_col)

    assert not wdg.value().autofocus_plan
    assert not wdg.value().stage_positions[0].sequence
    assert not wdg.value().stage_positions[1].sequence

    # uncheck the z plan tab
    if trigger == "zplan":
        wdg.tab_wdg.setChecked(wdg.z_plan, False)
    # re-enable autofocus device
    elif trigger == "core":
        with qtbot.waitSignal(mmc.events.propertyChanged):
            mmc.setProperty("Core", "AutoFocus", "Autofocus")

    # af_axis and af_per_position should be enabled
    assert wdg.af_axis.value() == ("p",)
    assert pos_table.af_per_position.isEnabled()
    assert pos_table.af_per_position.isChecked()
    assert wdg.value().replace(metadata={}) == SEQ.replace(metadata={})
    # AF column should be visible
    assert not pos_table.table().isColumnHidden(af_col)
    assert not pos_table.table().isColumnHidden(af_btn_col)

    if trigger == "core":
        with qtbot.waitSignal(mmc.events.propertyChanged):
            mmc.setProperty("Core", "AutoFocus", "")

        def _qmsgbox(*args, **kwargs):
            return True

        # switch the z plan to TopBottom (absolute Z) mode and check its tab
        with patch.object(QMessageBox, "warning", _qmsgbox):
            wdg.z_plan.setValue(useq.ZTopBottom(top=10, bottom=0, step=1))
            wdg.tab_wdg.setChecked(wdg.z_plan, True)
        # both kinds are out: the absolute z plan rules them out regardless of
        # which devices exist, so that is what the tooltip says
        assert not wdg.af_axis.isEnabled()
        assert wdg.af_axis.use_af_p.isChecked()
        assert not wdg.af_axis.value()
        assert wdg.af_axis.toolTip() == AF_DISABLED_TOOLTIP
        assert not pos_table.af_per_position.isEnabled()
        assert pos_table.af_per_position.isChecked()
        assert pos_table.af_per_position.toolTip() == AF_DISABLED_TOOLTIP

        # AF column should be hidden
        assert pos_table.table().isColumnHidden(af_col)
        assert pos_table.table().isColumnHidden(af_btn_col)

        # is autofocus is re-enabled, the autofocus options should still be disabled
        # since the absolute TopBottom z plan is active
        with qtbot.waitSignal(mmc.events.propertyChanged):
            mmc.setProperty("Core", "AutoFocus", "Autofocus")

        assert not wdg.af_axis.isEnabled()
        assert wdg.af_axis.use_af_p.isChecked()
        assert not wdg.af_axis.value()
        assert wdg.af_axis.toolTip() == AF_DISABLED_TOOLTIP
        assert not pos_table.af_per_position.isEnabled()
        assert pos_table.af_per_position.isChecked()
        assert pos_table.af_per_position.toolTip() == AF_DISABLED_TOOLTIP
        # AF column should be hidden
        assert pos_table.table().isColumnHidden(af_col)
        assert pos_table.table().isColumnHidden(af_btn_col)


def test_grid_plan_fov_update(
    qtbot: QtBot, global_mmcore: CMMCorePlus, second_camera: str
) -> None:
    mmc = global_mmcore
    wdg = MDAWidget()
    qtbot.addWidget(wdg)
    wdg.show()

    wdg.tab_wdg.setChecked(wdg.grid_plan, True)
    grid_plan = useq.GridRowsColumns(rows=2, columns=1)
    wdg.grid_plan.setValue(grid_plan)

    stack_heights = []
    widget_heights = []
    for mode in ("number", "area", "bounds"):
        wdg.grid_plan.setMode(mode)
        stack_heights.append(wdg.grid_plan._stack.sizeHint().height())
        widget_heights.append(wdg.grid_plan.sizeHint().height())
    assert len(set(stack_heights)) == 1
    assert len(set(widget_heights)) == 1
    assert wdg.grid_plan._core_xy_bounds.left.minimumWidth() == (
        wdg.grid_plan.row_col_wdg.rows.minimumWidth()
    )

    wdg.grid_plan.setMode("bounds")
    bounds = wdg.grid_plan._core_xy_bounds
    for field, value in zip(
        (bounds.left, bounds.top, bounds.right, bounds.bottom),
        (1.0, 2.0, 3.0, 4.0),
        strict=True,
    ):
        field.setValue(value)
    fields_right = bounds.bottom.mapTo(wdg.grid_plan, QPoint()).x() + (
        bounds.bottom.width()
    )
    buttons_left = bounds.mark_buttons["bottom"].mapTo(wdg.grid_plan, QPoint()).x()
    assert 0 <= buttons_left - fields_right <= 12
    labels = [label for label, *_ in bounds._compact_field_labels]

    # Edges: each row's Mark and Move, side by side, act on its edge
    assert bounds._edge_mode.isChecked()
    assert [label.text() for label in labels] == ["Top", "Bottom", "Left", "Right"]
    assert labels[0].toolTip() == "The top edge."
    fields_x = bounds.top.mapTo(bounds, QPoint()).x()
    for name in ("top", "bottom", "left", "right"):
        mark, visit = bounds.mark_buttons[name], bounds.visit_buttons[name]
        assert mark.isVisible() and visit.isVisible()
        assert mark.width() == visit.width() == 30
        assert mark.toolTip().startswith("Mark")
        assert visit.toolTip().startswith("Move to")
        assert mark.mapTo(bounds, QPoint()).x() < visit.mapTo(bounds, QPoint()).x()
    assert not bounds.mark_buttons["top_left"].isVisible()

    # Corners: each row is renamed after the corner its buttons now act on
    bounds._corner_mode.setChecked(True)
    assert [label.text() for label in labels] == [
        "Top L",
        "Bottom R",
        "Top R",
        "Bottom L",
    ]
    assert labels[0].toolTip() == "The top left corner."
    for name in ("top_left", "top_right", "bottom_left", "bottom_right"):
        assert bounds.mark_buttons[name].isVisible()
        assert bounds.visit_buttons[name].isVisible()
    assert not bounds.mark_buttons["top"].isVisible()
    # the fields and buttons stay put when switching
    assert bounds.top.mapTo(bounds, QPoint()).x() == fields_x
    bounds._edge_mode.setChecked(True)

    wdg.grid_plan.setMode("number")
    wdg.grid_plan.setMode("bounds")
    assert (bounds.left.value(), bounds.top.value()) == (1.0, 2.0)
    assert (bounds.right.value(), bounds.bottom.value()) == (3.0, 4.0)
    wdg.grid_plan.setMode("number")

    assert wdg.value().grid_plan.fov_height == 512
    assert wdg.value().grid_plan.fov_width == 512

    with qtbot.waitSignal(mmc.events.roiSet):
        mmc.setROI(0, 0, 100, 150)
    qtbot.waitUntil(lambda: wdg.value().grid_plan.fov_width == 100)
    assert wdg.value().grid_plan.fov_height == 150

    with qtbot.waitSignal(mmc.events.pixelSizeChanged):
        mmc.setPixelSizeConfig("Res20x")
    qtbot.waitUntil(lambda: wdg.value().grid_plan.fov_width == 50)
    assert wdg.value().grid_plan.fov_height == 75

    mmc.setProperty("Core", "Camera", second_camera)
    qtbot.waitUntil(lambda: wdg.value().grid_plan.fov_width == 128)
    assert wdg.value().grid_plan.fov_height == 64


def test_xy_bounds_mark_uses_outer_edge(
    qtbot: QtBot, global_mmcore: CMMCorePlus
) -> None:
    # GridFromEdges expects each bound to be the *outer* edge of the image at
    # that position (including the field of view), not the camera-center
    # stage position -- marking a bound must expand the span by one full FOV
    # (half on each end) once both ends of an axis are known.
    mmc = global_mmcore
    mmc.setROI(0, 0, 100, 200)  # fov_width=100um, fov_height=200um @ px=1.0

    wdg = CoreXYBoundsControl(core=mmc)
    qtbot.addWidget(wdg)

    device = mmc.getXYStageDevice()
    mmc.setXYPosition(device, 10.0, 20.0)
    mmc.waitForDevice(device)
    wdg.btn_top.click()
    wdg.btn_left.click()

    mmc.setXYPosition(device, 30.0, 40.0)
    mmc.waitForDevice(device)
    wdg.btn_bottom.click()
    wdg.btn_right.click()

    # top/bottom marked at Y=20 and Y=40 respectively: span expands from the
    # raw 20um to 20 + fov_height(200) = 220um, however that 220 splits
    # between the two fields.
    assert abs(wdg.top.value() - wdg.bottom.value()) == pytest.approx(220.0, abs=0.01)
    assert max(wdg.top.value(), wdg.bottom.value()) == pytest.approx(
        40.0 + 100.0, abs=0.01
    )
    assert min(wdg.top.value(), wdg.bottom.value()) == pytest.approx(
        20.0 - 100.0, abs=0.01
    )
    # left/right marked at X=10 and X=30 respectively: span expands from the
    # raw 20um to 20 + fov_width(100) = 120um.
    assert abs(wdg.left.value() - wdg.right.value()) == pytest.approx(120.0, abs=0.01)
    assert max(wdg.left.value(), wdg.right.value()) == pytest.approx(
        30.0 + 50.0, abs=0.01
    )
    assert min(wdg.left.value(), wdg.right.value()) == pytest.approx(
        10.0 - 50.0, abs=0.01
    )


def test_xy_bounds_mark_is_independent_of_stage_axis_orientation(
    qtbot: QtBot, global_mmcore: CMMCorePlus
) -> None:
    """The marked span expands correctly even if "top" ends up the smaller Y.

    Regression test: not every XY stage reports Y increasing toward the
    physical "top" -- some report the opposite (a Transpose/Mirror setting on
    the stage device). Marking must expand the region outward either way,
    rather than only working when "top" happens to be the numerically larger
    value -- which previously produced a *smaller* region than requested
    (each end shifted inward by half a FOV) when that assumption didn't hold.
    """
    mmc = global_mmcore
    mmc.setROI(0, 0, 100, 200)  # fov_width=100um, fov_height=200um @ px=1.0

    wdg = CoreXYBoundsControl(core=mmc)
    qtbot.addWidget(wdg)

    device = mmc.getXYStageDevice()
    # "Top" marked at a *smaller* raw Y than "bottom" -- the opposite of the
    # useq/Cartesian assumption that top = max(Y).
    mmc.setXYPosition(device, 10.0, 5.0)
    mmc.waitForDevice(device)
    wdg.btn_top.click()

    mmc.setXYPosition(device, 10.0, 105.0)
    mmc.waitForDevice(device)
    wdg.btn_bottom.click()

    raw_span = 105.0 - 5.0
    assert abs(wdg.top.value() - wdg.bottom.value()) == pytest.approx(
        raw_span + 200.0, abs=0.01
    )


def test_xy_bounds_mark_corners_expand_region(
    qtbot: QtBot, global_mmcore: CMMCorePlus
) -> None:
    """Marking two opposite corners in one click each still expands correctly."""
    mmc = global_mmcore
    mmc.setROI(0, 0, 100, 200)  # fov_width=100um, fov_height=200um @ px=1.0

    wdg = CoreXYBoundsControl(core=mmc)
    qtbot.addWidget(wdg)

    device = mmc.getXYStageDevice()
    mmc.setXYPosition(device, 10.0, 40.0)
    mmc.waitForDevice(device)
    wdg.btn_top_left.click()

    mmc.setXYPosition(device, 30.0, 20.0)
    mmc.waitForDevice(device)
    wdg.btn_bottom_right.click()

    assert abs(wdg.top.value() - wdg.bottom.value()) == pytest.approx(
        20.0 + 200.0, abs=0.01
    )
    assert abs(wdg.left.value() - wdg.right.value()) == pytest.approx(
        20.0 + 100.0, abs=0.01
    )


def test_xy_bounds_compact_mark_and_move_buttons(
    qtbot: QtBot, global_mmcore: CMMCorePlus
) -> None:
    """The compact layout's separate Mark and Move buttons mark and visit."""
    mmc = global_mmcore
    mmc.setROI(0, 0, 100, 200)  # fov_width=100um, fov_height=200um @ px=1.0

    wdg = CoreXYBoundsControl(core=mmc, compact_layout=True)
    qtbot.addWidget(wdg)
    wdg.enable_moving(True)
    wdg._corner_mode.setChecked(True)

    device = mmc.getXYStageDevice()
    mmc.setXYPosition(device, 10.0, 40.0)
    mmc.waitForDevice(device)
    wdg.mark_buttons["top_left"].click()

    mmc.setXYPosition(device, 30.0, 20.0)
    mmc.waitForDevice(device)
    wdg.mark_buttons["bottom_right"].click()

    assert abs(wdg.top.value() - wdg.bottom.value()) == pytest.approx(
        20.0 + 200.0, abs=0.01
    )
    assert abs(wdg.left.value() - wdg.right.value()) == pytest.approx(
        20.0 + 100.0, abs=0.01
    )

    # Move returns to the marked positions, one axis or both at once
    mmc.setXYPosition(device, 999.0, 999.0)
    mmc.waitForDevice(device)
    wdg.visit_buttons["top_left"].click()
    assert mmc.getXPosition(device) == pytest.approx(10.0, abs=0.01)
    assert mmc.getYPosition(device) == pytest.approx(40.0, abs=0.01)

    wdg._edge_mode.setChecked(True)
    wdg.visit_buttons["right"].click()
    assert mmc.getXPosition(device) == pytest.approx(30.0, abs=0.01)
    assert mmc.getYPosition(device) == pytest.approx(40.0, abs=0.01)

    # marking one edge leaves the other axis alone
    left = wdg.left.value()
    mmc.setXYPosition(device, 30.0, 100.0)
    mmc.waitForDevice(device)
    wdg.mark_buttons["top"].click()
    assert wdg.left.value() == left
    assert wdg.top.value() == pytest.approx(100.0 + 100.0, abs=0.01)


def test_xy_bounds_set_value_clears_raw_marks(
    qtbot: QtBot, global_mmcore: CMMCorePlus
) -> None:
    """Loading a saved plan must not anchor a later mark to a stale region."""
    mmc = global_mmcore
    mmc.setROI(0, 0, 100, 200)

    wdg = CoreXYBoundsControl(core=mmc)
    qtbot.addWidget(wdg)

    device = mmc.getXYStageDevice()
    mmc.setXYPosition(device, 0.0, 0.0)
    mmc.waitForDevice(device)
    wdg.btn_top.click()
    assert "top" in wdg._raw_marks

    wdg.setValue(useq.GridFromEdges(top=500, bottom=100, left=100, right=500))
    assert wdg._raw_marks == {}


def test_xy_bounds_visit_returns_to_marked_position(
    qtbot: QtBot, global_mmcore: CMMCorePlus
) -> None:
    """Move-to-corner must return to the raw marked position, not its outer edge.

    Regression test: _mark_axis pushes the *displayed* bound outward by half
    a FOV so GridFromEdges gets the correct outer edge (see
    test_xy_bounds_mark_uses_outer_edge) -- but _visit was feeding that
    outward-pushed edge value straight to setXYPosition instead of undoing
    the push, so "Move" to a marked corner overshot it by half a FOV.
    """
    mmc = global_mmcore
    mmc.setROI(0, 0, 100, 200)  # fov_width=100um, fov_height=200um @ px=1.0

    wdg = CoreXYBoundsControl(core=mmc)
    qtbot.addWidget(wdg)

    device = mmc.getXYStageDevice()
    mmc.setXYPosition(device, 10.0, 40.0)
    mmc.waitForDevice(device)
    wdg.btn_top_left.click()

    mmc.setXYPosition(device, 30.0, 20.0)
    mmc.waitForDevice(device)
    wdg.btn_bottom_right.click()

    # sanity check: the displayed bound is NOT the raw marked position (it's
    # pushed outward by half a FOV) -- otherwise "visit" landing there
    # wouldn't be distinguishable from landing at the marked position.
    assert wdg.top.value() != pytest.approx(40.0, abs=0.01)
    assert wdg.left.value() != pytest.approx(10.0, abs=0.01)

    wdg.go_middle.setChecked(True)
    mmc.setXYPosition(device, 999.0, 999.0)
    mmc.waitForDevice(device)
    wdg.btn_top_left.click()

    assert mmc.getXPosition(device) == pytest.approx(10.0, abs=0.01)
    assert mmc.getYPosition(device) == pytest.approx(40.0, abs=0.01)


def _xy_bounds_at(
    qtbot: QtBot, mmc: CMMCorePlus, x: float, y: float
) -> CoreXYBoundsControl:
    """A compact control, with a 100 x 200 um FOV and the stage at (x, y).

    Its Move buttons are enabled.
    """
    mmc.setROI(0, 0, 100, 200)  # fov_width=100um, fov_height=200um @ px=1.0
    wdg = CoreXYBoundsControl(core=mmc, compact_layout=True)
    qtbot.addWidget(wdg)
    wdg.enable_moving(True)
    device = mmc.getXYStageDevice()
    mmc.setXYPosition(device, x, y)
    mmc.waitForDevice(device)
    return wdg


def test_xy_bounds_fields_are_disabled_until_enabled(
    qtbot: QtBot, global_mmcore: CMMCorePlus
) -> None:
    wdg = _xy_bounds_at(qtbot, global_mmcore, 0, 0)
    fields = (wdg.top, wdg.bottom, wdg.left, wdg.right)
    assert not any(field.isEnabled() for field in fields)
    assert all("Right-click to enable" in field.toolTip() for field in fields)

    # marking and loading a plan still set them
    wdg.mark_buttons["top"].click()
    assert wdg.top.value() != 0
    wdg.setValue(useq.GridFromEdges(top=1, bottom=2, left=3, right=4))
    assert wdg.value() == {"top": 1, "bottom": 2, "left": 3, "right": 4}
    assert not any(field.isEnabled() for field in fields)

    # re-enabling the editor they are in does not enable them
    wdg.setEnabled(False)
    wdg.setEnabled(True)
    assert not any(field.isEnabled() for field in fields)

    # enabling is for all of them, and so is disabling
    wdg._edit_action.setChecked(True)
    assert all(field.isEnabled() for field in fields)
    assert all("Right-click to disable" in field.toolTip() for field in fields)
    wdg._edit_action.setChecked(False)
    assert not any(field.isEnabled() for field in fields)


def test_xy_bounds_right_click_opens_the_editing_menu(
    qtbot: QtBot, global_mmcore: CMMCorePlus
) -> None:
    wdg = _xy_bounds_at(qtbot, global_mmcore, 0, 0)
    fields = (wdg.top, wdg.bottom, wdg.left, wdg.right)
    menu = wdg._edit_menu.exec = Mock()

    # delivered to the line edit, the widget actually under the cursor.
    # Disabled, the context menu event never comes, only the press.
    for field in fields:
        menu.reset_mock()
        QApplication.sendEvent(field.lineEdit(), right_press())
        qtbot.waitUntil(lambda: menu.called)

    wdg.enable_editing(True)
    for field in fields:
        menu.reset_mock()
        QApplication.sendEvent(field.lineEdit(), right_press())
        qtbot.wait(20)
        menu.assert_not_called()
        point = QPoint(2, 2)
        QApplication.sendEvent(
            field.lineEdit(),
            QContextMenuEvent(QContextMenuEvent.Reason.Mouse, point, point),
        )
        qtbot.waitUntil(lambda: menu.called)


def test_xy_bounds_moving_is_disabled_until_enabled(
    qtbot: QtBot, global_mmcore: CMMCorePlus
) -> None:
    wdg = CoreXYBoundsControl(core=global_mmcore, compact_layout=True)
    qtbot.addWidget(wdg)
    buttons = wdg.visit_buttons.values()
    assert not any(button.isEnabled() for button in buttons)
    assert all("Right-click to enable moving" in b.toolTip() for b in buttons)

    menu = wdg._move_menu.exec = Mock(side_effect=lambda *_: wdg.enable_moving(True))
    QApplication.sendEvent(wdg.visit_buttons["top"], right_press())
    qtbot.waitUntil(lambda: menu.called)
    assert all(button.isEnabled() for button in buttons)
    assert all("Right-click to disable moving" in b.toolTip() for b in buttons)

    wdg._move_action.setChecked(False)
    assert not any(button.isEnabled() for button in buttons)


def test_xy_bounds_enabling_from_the_menu_does_not_reopen_it(
    qtbot: QtBot, global_mmcore: CMMCorePlus
) -> None:
    """Regression test: Qt follows the press with a context menu event.

    Were the menu to open during the press, enabling the field from it would let
    that event through, opening the menu again as soon as it closed.
    """
    wdg = _xy_bounds_at(qtbot, global_mmcore, 0, 0)
    menu = wdg._edit_menu.exec = Mock(side_effect=lambda *_: wdg.enable_editing(True))
    point = QPoint(2, 2)

    QApplication.sendEvent(wdg.top.lineEdit(), right_press())
    assert not menu.called
    QApplication.sendEvent(
        wdg.top.lineEdit(),
        QContextMenuEvent(QContextMenuEvent.Reason.Mouse, point, point),
    )
    qtbot.waitUntil(lambda: menu.called)
    qtbot.wait(20)

    menu.assert_called_once()
    assert wdg.top.isEnabled()


def test_xy_bounds_no_editing_menu_while_the_editor_is_disabled(
    qtbot: QtBot, global_mmcore: CMMCorePlus
) -> None:
    wdg = _xy_bounds_at(qtbot, global_mmcore, 0, 0)
    menu = wdg._edit_menu.exec = Mock()
    wdg.setEnabled(False)

    QApplication.sendEvent(wdg.top.lineEdit(), right_press())
    qtbot.wait(20)

    menu.assert_not_called()


def test_grid_plan_bounds_fields_are_disabled_only_when_connected(
    qtbot: QtBot, global_mmcore: CMMCorePlus
) -> None:
    """Without a core there is nothing to mark, so typing is the only way."""
    connected = CoreConnectedGridPlanWidget(mmcore=global_mmcore)
    plain = GridPlanWidget()
    qtbot.addWidget(connected)
    qtbot.addWidget(plain)
    assert not connected._core_xy_bounds.top.isEnabled()
    assert plain.bounds_wdg.top.isEnabled()


def test_xy_bounds_visit_follows_an_edited_bound(
    qtbot: QtBot, global_mmcore: CMMCorePlus
) -> None:
    """Regression test: a stale mark used to win over the value in the field."""
    mmc = global_mmcore
    wdg = _xy_bounds_at(qtbot, mmc, 10, 500)
    device = mmc.getXYStageDevice()
    wdg.mark_buttons["top"].click()
    wdg.top.setValue(3000)

    mmc.setXYPosition(device, 777.0, 0.0)
    mmc.waitForDevice(device)
    wdg.visit_buttons["top"].click()

    assert mmc.getXPosition(device) == pytest.approx(777, abs=0.02)
    assert mmc.getYPosition(device) == pytest.approx(3000 - 100, abs=0.02)


def test_xy_bounds_mark_keeps_an_edited_bound(
    qtbot: QtBot, global_mmcore: CMMCorePlus
) -> None:
    """Regression test: marking one end used to reset an edited other end."""
    mmc = global_mmcore
    wdg = _xy_bounds_at(qtbot, mmc, 0, 500)
    device = mmc.getXYStageDevice()
    wdg.mark_buttons["top"].click()
    wdg.top.setValue(3000)

    mmc.setXYPosition(device, 0.0, 0.0)
    mmc.waitForDevice(device)
    wdg.mark_buttons["bottom"].click()

    assert wdg.top.value() == 3000
    assert wdg.bottom.value() == pytest.approx(-100, abs=0.02)


def test_xy_bounds_marks_survive_marking_the_other_end(
    qtbot: QtBot, global_mmcore: CMMCorePlus
) -> None:
    """Both ends stay visitable at their marks, though marking moves both fields."""
    mmc = global_mmcore
    wdg = _xy_bounds_at(qtbot, mmc, 0, 500)
    device = mmc.getXYStageDevice()
    wdg.mark_buttons["top"].click()
    mmc.setXYPosition(device, 0.0, 700.0)
    mmc.waitForDevice(device)
    wdg.mark_buttons["bottom"].click()

    assert wdg._raw_marks == {
        "top": pytest.approx(500, abs=0.02),
        "bottom": pytest.approx(700, abs=0.02),
    }


@pytest.mark.parametrize(
    "plan, expected",
    [
        (
            useq.GridFromEdges(top=1000, bottom=0, left=0, right=1000),
            {"top": 900, "bottom": 100, "left": 50, "right": 950},
        ),
        # the top and bottom fields swapped, as marking on a flipped stage does
        (
            useq.GridFromEdges(top=0, bottom=1000, left=0, right=1000),
            {"top": 100, "bottom": 900, "left": 50, "right": 950},
        ),
        # no inside to tell
        (
            useq.GridFromEdges(top=300, bottom=300, left=40, right=40),
            {"top": 300, "bottom": 300, "left": 40, "right": 40},
        ),
    ],
)
def test_xy_bounds_visit_without_marks_stays_inside_the_bounds(
    qtbot: QtBot,
    global_mmcore: CMMCorePlus,
    plan: useq.GridFromEdges,
    expected: dict[str, float],
) -> None:
    mmc = global_mmcore
    wdg = _xy_bounds_at(qtbot, mmc, 777, 888)
    wdg.setValue(plan)
    device = mmc.getXYStageDevice()

    for name, position in expected.items():
        wdg.visit_buttons[name].click()
        get = mmc.getYPosition if name in ("top", "bottom") else mmc.getXPosition
        assert get(device) == pytest.approx(position, abs=0.02)


def test_xy_bounds_visit_lands_on_the_outermost_tiles(
    qtbot: QtBot, global_mmcore: CMMCorePlus
) -> None:
    """With bounds a whole number of tiles apart, Move shows the first/last tiles."""
    mmc = global_mmcore
    wdg = _xy_bounds_at(qtbot, mmc, 0, 0)
    plan = useq.GridFromEdges(
        top=1000, bottom=0, left=0, right=1000, fov_width=100, fov_height=200
    )
    wdg.setValue(plan)
    xs, ys = [p.x for p in plan], [p.y for p in plan]
    device = mmc.getXYStageDevice()

    wdg.visit_buttons["top_left"].click()
    assert mmc.getXPosition(device) == pytest.approx(min(xs), abs=0.02)
    assert mmc.getYPosition(device) == pytest.approx(max(ys), abs=0.02)
    wdg.visit_buttons["bottom_right"].click()
    assert mmc.getXPosition(device) == pytest.approx(max(xs), abs=0.02)
    assert mmc.getYPosition(device) == pytest.approx(min(ys), abs=0.02)


def test_grid_plan_bounds_buttons_stay_at_the_right_edge(
    qtbot: QtBot, global_mmcore: CMMCorePlus
) -> None:
    """The fields take the spare width, not a gap to the right of the buttons."""
    wdg = CoreConnectedGridPlanWidget(mmcore=global_mmcore)
    qtbot.addWidget(wdg)
    wdg.setMode("bounds")
    wdg.resize(1000, 400)
    wdg.show()
    qtbot.waitExposed(wdg)

    bounds = wdg._core_xy_bounds
    visit = bounds.visit_buttons["top"]
    margin = wdg.layout().contentsMargins().right()
    assert visit.mapTo(wdg, QPoint()).x() + visit.width() == wdg.width() - margin
    assert bounds.top.width() > bounds.top.minimumWidth()


def test_grid_plan_bounds_by_in_left_column(
    qtbot: QtBot, global_mmcore: CMMCorePlus
) -> None:
    wdg = CoreConnectedGridPlanWidget(mmcore=global_mmcore)
    qtbot.addWidget(wdg)
    wdg.show()
    bounds = wdg._core_xy_bounds
    bounds_by = bounds._bounds_by
    fields = {
        "number": wdg.row_col_wdg.rows,
        "area": wdg.width_height_wdg.area_width,
        "bounds": bounds.top,
    }

    # Edges/Corners sits in the left column, above the summary, shown only
    # in bounds mode but keeping its space, so the summary never moves
    assert wdg._common.isAncestorOf(bounds_by)
    assert not bounds.isAncestorOf(bounds_by)
    assert not bounds._bounds_by_label.isVisible()
    summary_y: set[int] = set()
    fields_pos: set[QPoint] = set()
    for mode, field in fields.items():
        wdg.setMode(mode)
        assert bounds_by.isVisible() == (mode == "bounds")
        assert (
            bounds_by.mapTo(wdg, QPoint()).y() < wdg._summary.mapTo(wdg, QPoint()).y()
        )
        summary_y.add(wdg._summary.mapTo(wdg, QPoint()).y())
        # every mode's first field sits at the same place, beside the overlap
        fields_pos.add(field.mapTo(wdg, QPoint()))
    assert len(summary_y) == 1
    assert len(fields_pos) == 1
    assert fields_pos.pop().y() == wdg.overlap.mapTo(wdg, QPoint()).y()

    # the radios still drive the bounds rows
    bounds._corner_mode.setChecked(True)
    assert bounds.mark_buttons["top_left"].isVisible()
    assert bounds.top.mapTo(wdg, QPoint()) == wdg.row_col_wdg.rows.mapTo(wdg, QPoint())
    bounds._edge_mode.setChecked(True)

    # each left row lines up with a bounds row: Overlap/Top, Order/Bottom,
    # Bounds by/Left, and the summary/Right
    def center_y(w: QWidget) -> float:
        return w.mapTo(wdg, QPoint()).y() + w.height() / 2

    left = (wdg.overlap, wdg.order, bounds_by, wdg._summary)
    right = (bounds.top, bounds.bottom, bounds.left, bounds.right)
    for left_wdg, right_wdg in zip(left, right, strict=True):
        assert abs(center_y(left_wdg) - center_y(right_wdg)) <= 1


def test_hcs_button_needs_the_camera_pixel_size(
    qtbot: QtBot, global_mmcore: CMMCorePlus, second_camera: str
) -> None:
    wdg = MDAWidget()
    qtbot.addWidget(wdg)
    wdg.tab_wdg.setChecked(wdg.stage_positions, True)
    button = wdg.stage_positions._hcs_button
    assert not button.isEnabled()
    assert "'Res10x'" in button.toolTip()

    for preset in global_mmcore.getAvailablePixelSizeConfigs():
        global_mmcore.definePixelSizeConfig(preset, "Core", "Camera", "Camera")
    qtbot.waitUntil(button.isEnabled)


def test_hcs_button_needs_a_pixel_size(
    qtbot: QtBot, global_mmcore: CMMCorePlus
) -> None:
    global_mmcore.defineConfig(
        "Objective", "no-px", "Objective", "Label", "Objective-2"
    )
    wdg = MDAWidget()
    qtbot.addWidget(wdg)
    wdg.tab_wdg.setChecked(wdg.stage_positions, True)
    button = wdg.stage_positions._hcs_button
    assert button.isEnabled()

    global_mmcore.setConfig("Objective", "no-px")
    qtbot.waitUntil(lambda: not button.isEnabled())
    assert button.toolTip() == NO_PIXEL_SIZE
    global_mmcore.setConfig("Objective", "10X")
    qtbot.waitUntil(button.isEnabled)


def test_grid_plan_subsequence_fov_update(
    qtbot: QtBot, global_mmcore: CMMCorePlus, second_camera: str
) -> None:
    mmc = global_mmcore
    wdg = MDAWidget()
    qtbot.addWidget(wdg)
    wdg.show()

    pos = useq.AbsolutePosition(
        x=0.0,
        y=0.0,
        z=0.0,
        sequence=useq.MDASequence(
            grid_plan=useq.GridRowsColumns(
                fov_width=512.0, fov_height=512.0, rows=3, columns=1
            ),
            channels=["FITC"],
            axis_order="tpcgz",
        ),
    )
    wdg.tab_wdg.setChecked(wdg.stage_positions, True)
    wdg.stage_positions.setValue([pos])

    sp = wdg.stage_positions
    assert sp.value()[0].sequence.grid_plan.fov_width == 512
    assert sp.value()[0].sequence.grid_plan.fov_height == 512

    with qtbot.waitSignal(mmc.events.roiSet):
        mmc.setROI(0, 0, 100, 150)

    qtbot.waitUntil(lambda: sp.value()[0].sequence.grid_plan.fov_width == 100)
    assert sp.value()[0].sequence.grid_plan.fov_height == 150
    # other subsequence fields must survive the FOV refresh (regression test)
    assert sp.value()[0].sequence.channels[0].config == "FITC"
    assert "".join(sp.value()[0].sequence.axis_order) == "tpcgz"

    with qtbot.waitSignal(mmc.events.pixelSizeChanged):
        mmc.setPixelSizeConfig("Res20x")
    qtbot.waitUntil(lambda: sp.value()[0].sequence.grid_plan.fov_width == 50)
    assert sp.value()[0].sequence.grid_plan.fov_height == 75
    assert sp.value()[0].sequence.channels[0].config == "FITC"
    assert "".join(sp.value()[0].sequence.axis_order) == "tpcgz"

    mmc.setProperty("Core", "Camera", second_camera)
    qtbot.waitUntil(lambda: sp.value()[0].sequence.grid_plan.fov_width == 128)
    assert sp.value()[0].sequence.grid_plan.fov_height == 64


def test_fov_refresh_preserves_unchecked_rows(
    qtbot: QtBot, global_mmcore: CMMCorePlus
) -> None:
    positions = CoreConnectedPositionTable(mmcore=global_mmcore)
    qtbot.addWidget(positions)
    sequence = useq.MDASequence(grid_plan=useq.GridRowsColumns(rows=2, columns=2))
    positions.setValue([useq.Position(z=z, sequence=sequence) for z in (10, 20)])
    table = positions.table()
    name = table.model().index(1, table.indexOf(positions.NAME))
    table.model().setData(name, Qt.CheckState.Unchecked, Qt.ItemDataRole.CheckStateRole)
    positions.include_z.setChecked(False)

    with qtbot.waitSignal(global_mmcore.events.roiSet):
        global_mmcore.setROI(0, 0, 100, 150)

    qtbot.waitUntil(
        lambda: (
            positions.value(exclude_unchecked=False)[0].sequence.grid_plan.fov_width
            == 100
        )
    )
    assert table.rowCount() == 2
    assert not table.model().isChecked(1)
    values = positions.value(exclude_unchecked=False, exclude_hidden_cols=False)
    assert [pos.z for pos in values] == [10, 20]
    assert [pos.sequence.grid_plan.fov_width for pos in values] == [100, 100]


def test_fov_refresh_ignores_zero_pixel_size(
    qtbot: QtBot, global_mmcore: CMMCorePlus
) -> None:
    positions = CoreConnectedPositionTable(mmcore=global_mmcore)
    qtbot.addWidget(positions)
    grid = useq.GridRowsColumns(rows=2, columns=2, fov_width=512, fov_height=512)
    positions.setValue([useq.Position(sequence=useq.MDASequence(grid_plan=grid))])
    value_changed = Mock()
    positions.valueChanged.connect(value_changed)

    # e.g. an objective without pixel size config
    with patch.object(global_mmcore, "getPixelSizeUm", return_value=0):
        global_mmcore.events.pixelSizeChanged.emit(0)
        qtbot.waitUntil(lambda: not positions._fov_observer._timer.isActive())

    assert positions.value()[0].sequence.grid_plan == grid
    value_changed.assert_not_called()


def test_sub_wdg_channel_tab(qtbot: QtBot, global_mmcore: CMMCorePlus) -> None:
    wdg = MDAWidget()
    qtbot.addWidget(wdg)
    wdg.show()

    poly1 = useq.GridFromPolygon(
        vertices=[(-400, 0), (1000, -500), (500, 1200), (0, 100)],
        fov_height=100,
        fov_width=100,
        overlap=(10, 10),
    )

    seq = useq.MDASequence(
        channels=(
            useq.Channel(config="DAPI", exposure=100),
            useq.Channel(config="FITC", exposure=100),
        ),
        stage_positions=(
            useq.AbsolutePosition(
                z=3,
                name="pos1",
                sequence=useq.MDASequence(grid_plan=poly1),
            ),
        ),
    )

    # Set the sequence to the widget
    wdg.setValue(seq)

    # Get the sequence button from the position table
    wdg.stage_positions.editSubSequence(0)
    # Find the popup dialog
    popup = wdg.stage_positions.table().findChild(_MDAPopup)
    assert popup is not None, "MDA popup dialog should be created"

    # Access the channel tab (should be CoreConnectedChannelTable)
    channels_tab = popup.mda_tabs.channels
    assert isinstance(channels_tab, CoreConnectedChannelTable), (
        "Channel tab should be CoreConnectedChannelTable"
    )

    # Get the current channel group from both the main widget and popup
    main_channel_group = wdg.channels._mmc.getChannelGroup()
    popup_channel_group = channels_tab._mmc.getChannelGroup()

    # Check that the combo box shows the correct channel group
    main_combo_text = wdg.channels._group_combo.currentText()
    popup_combo_text = channels_tab._group_combo.currentText()

    # Verify that the main widget is correctly synced
    if main_channel_group:
        assert main_combo_text == main_channel_group, (
            f"Main combo should show '{main_channel_group}' "
            f"but shows '{main_combo_text}'"
        )

    # Check if popup uses the same core instance or a different one
    is_same_core = wdg.channels._mmc is channels_tab._mmc

    # Verify that popup channel tab matches its core's channel group
    if popup_channel_group:
        assert popup_combo_text == popup_channel_group, (
            f"Popup combo should show '{popup_channel_group}' "
            f"but shows '{popup_combo_text}'"
        )

    # Since we're using the same core instance, both should show the same
    # channel group
    if is_same_core and main_channel_group:
        assert popup_combo_text == main_combo_text, (
            f"Same core instance should show same channel group: "
            f"main='{main_combo_text}', popup='{popup_combo_text}'"
        )

    # The main widget should always be correctly synced
    if main_channel_group and main_combo_text != main_channel_group:
        raise AssertionError(
            f"Main widget combo should show '{main_channel_group}' "
            f"but shows '{main_combo_text}'"
        )

    # Close the dialog
    popup.accept()


# ------------------- channel light source / intensity columns -------------------


# Labels the Light Source combo lists device properties under. Both belong to
# test_config.cfg's demo Camera: TestProperty2 is a Float limited to -200..200,
# Gain an Integer limited to -5..8.
LS_FLOAT = "Camera · TestProperty2"
LS_INT = "Camera · Gain"


def test_light_source_columns_visible_by_default(
    global_mmcore: CMMCorePlus, qtbot: QtBot
) -> None:
    """The extra columns are shown by default, regardless of what the config offers."""
    tbl = CoreConnectedChannelTable(mmcore=global_mmcore)
    qtbot.addWidget(tbl)

    # every writable numeric property with limits is offered, keyed "device · prop"
    assert tbl.lightSources()[LS_FLOAT] == [("Camera", "TestProperty2")]
    assert tbl.lightSources()[LS_INT] == [("Camera", "Gain")]

    table = tbl.table()
    ls_col = table.indexOf(tbl._light_source_column)
    int_col = table.indexOf(tbl.INTENSITY)
    assert tbl.lightSourceVisible()
    assert not table.isColumnHidden(ls_col)
    assert not table.isColumnHidden(int_col)

    tbl.setLightSourceVisible(False)
    assert not tbl.lightSourceVisible()
    assert table.isColumnHidden(ls_col)
    assert table.isColumnHidden(int_col)

    tbl.setLightSourceVisible(True)
    assert not table.isColumnHidden(ls_col)
    assert not table.isColumnHidden(int_col)


def test_show_light_source_checkbox_toggles_columns(
    global_mmcore: CMMCorePlus, qtbot: QtBot
) -> None:
    wdg = MDAWidget(mmcore=global_mmcore)
    qtbot.addWidget(wdg)
    table = wdg.channels.table()
    ls_col = table.indexOf(wdg.channels._light_source_column)
    int_col = table.indexOf(wdg.channels.INTENSITY)

    assert wdg.channels.show_light_source.isChecked()
    assert not table.isColumnHidden(ls_col)

    wdg.channels.show_light_source.setChecked(False)
    assert table.isColumnHidden(ls_col)
    assert table.isColumnHidden(int_col)

    wdg.channels.show_light_source.setChecked(True)
    assert not table.isColumnHidden(ls_col)
    assert not table.isColumnHidden(int_col)


def test_advanced_checkbox_toggles_columns(
    global_mmcore: CMMCorePlus, qtbot: QtBot
) -> None:
    wdg = MDAWidget(mmcore=global_mmcore)
    qtbot.addWidget(wdg)
    ch = wdg.channels
    table = ch.table()
    z_off_col = table.indexOf(ch.Z_OFFSET)
    do_stack_col = table.indexOf(ch.DO_STACK)

    # advanced columns are hidden by default
    assert not ch.advanced.isChecked()
    assert not ch.advancedVisible()
    assert table.isColumnHidden(z_off_col)
    assert table.isColumnHidden(do_stack_col)

    # turning it on shows Z Offset, but Do Stack still needs the Z-stack axis
    ch.advanced.setChecked(True)
    assert ch.advancedVisible()
    assert not table.isColumnHidden(z_off_col)
    assert table.isColumnHidden(do_stack_col)

    # activating the Z-stack axis reveals Do Stack too
    wdg.tab_wdg.setChecked(wdg.z_plan, True)
    assert not table.isColumnHidden(do_stack_col)

    # turning advanced off hides both again even while the Z-stack axis is active
    ch.advanced.setChecked(False)
    assert table.isColumnHidden(z_off_col)
    assert table.isColumnHidden(do_stack_col)


def test_show_light_source_acts_as_on_off_switch(
    global_mmcore: CMMCorePlus, qtbot: QtBot
) -> None:
    """Unchecking must stop the properties being applied, not just hide them."""
    wdg = MDAWidget(mmcore=global_mmcore)
    qtbot.addWidget(wdg)
    wdg.channels.show_light_source.setChecked(True)
    wdg.setValue(useq.MDASequence(channels=[{"config": "DAPI", "exposure": 50}]))

    table = wdg.channels.table()
    table.cellWidget(
        0, table.indexOf(wdg.channels._light_source_column)
    ).setCurrentText(LS_FLOAT)
    table.cellWidget(0, table.indexOf(wdg.channels.INTENSITY)).setValue(42)

    assert wdg.channels.channelProperties()
    seq = wdg.value()
    assert CHANNEL_PROPERTIES_KEY in seq.metadata[PYMMCW_METADATA_KEY]
    assert next(iter(seq)).properties == [
        useq.PropertyTuple("Camera", "TestProperty2", 42.0)
    ]

    # switch it off: no properties, and a plain MDASequence again
    wdg.channels.show_light_source.setChecked(False)

    assert wdg.channels.channelProperties() == []
    seq = wdg.value()
    assert CHANNEL_PROPERTIES_KEY not in seq.metadata[PYMMCW_METADATA_KEY]
    assert not isinstance(seq, ChannelPropertiesSequence)
    assert next(iter(seq)).properties is None

    # switching back on restores the previous selection
    wdg.channels.show_light_source.setChecked(True)
    assert wdg.channels.channelProperties() == [
        {
            "channel_index": 0,
            "config": "DAPI",
            "group": LS_FLOAT,
            "device": "Camera",
            "property": "TestProperty2",
            "value": 42.0,
        }
    ]


def test_light_source_choices_list_ranged_properties(
    global_mmcore: CMMCorePlus, qtbot: QtBot
) -> None:
    """Only writable numeric properties that have limits can be swept."""
    tbl = CoreConnectedChannelTable(mmcore=global_mmcore)
    qtbot.addWidget(tbl)
    tbl.setLightSourceVisible(True)
    tbl.setValue([useq.Channel(config="DAPI")])

    table = tbl.table()
    ls_col = table.indexOf(tbl._light_source_column)
    int_col = table.indexOf(tbl.INTENSITY)
    assert not table.isColumnHidden(ls_col)
    assert not table.isColumnHidden(int_col)

    combo = table.cellWidget(0, ls_col)
    items = [combo.itemText(i) for i in range(combo.count())]
    assert items[0] == ""  # "no light source" is always first
    assert LS_FLOAT in items
    assert LS_INT in items
    # numeric but unbounded -> nothing to range an intensity spin box with
    assert "Camera · Binning" not in items
    # not numeric -> cannot be a light source level
    assert "Camera · PixelType" not in items


def test_light_source_columns_positioned_after_exposure(
    global_mmcore: CMMCorePlus, qtbot: QtBot
) -> None:
    tbl = CoreConnectedChannelTable(mmcore=global_mmcore)
    qtbot.addWidget(tbl)
    table = tbl.table()

    def order() -> list[str]:
        return [table.columnInfo(c).key for c in range(table.columnCount())]

    expected = [
        "group",
        "config",
        "exposure",
        "light_source",
        "intensity",
        "acquire_every",
        "do_stack",
        "z_offset",
    ]
    assert order() == expected

    # the light source column is rebuilt whenever the config changes; that must
    # not shuffle it back to the end of the table
    global_mmcore.defineConfig("Light", "Level", "Camera", "TestProperty2", "0")
    assert order() == expected
    global_mmcore.deleteConfigGroup("Light")
    assert order() == expected
    tbl.refresh()
    assert order() == expected


def test_refresh_picks_up_changes_made_with_signals_blocked(
    global_mmcore: CMMCorePlus, qtbot: QtBot
) -> None:
    """Bulk core rewrites may suppress signals; refresh() re-scans."""
    tbl = CoreConnectedChannelTable(mmcore=global_mmcore)
    qtbot.addWidget(tbl)
    assert LS_FLOAT in tbl.lightSources()

    # this is exactly how a bulk rewrite suppresses core events
    with block_core(global_mmcore.events):
        global_mmcore.unloadDevice("Camera")

    # no signal was emitted, so the widget is still stale
    assert LS_FLOAT in tbl.lightSources()

    tbl.refresh()
    assert LS_FLOAT not in tbl.lightSources()


def test_channel_refresh_preserves_settings(
    global_mmcore: CMMCorePlus, qtbot: QtBot
) -> None:
    tbl = CoreConnectedChannelTable(mmcore=global_mmcore)
    qtbot.addWidget(tbl)
    tbl.setValue([useq.Channel(config="DAPI", exposure=25)])
    settings: ChannelSettings = {
        "exposure": 25.0,
        "light_source": LS_FLOAT,
        "intensity": 0.42,
    }
    tbl.setRowSettings(0, settings)

    tbl.refresh()
    assert tbl.rowSettings(0) == settings

    global_mmcore.defineConfig("Other", "Preset", "Camera", "TestProperty1", "0")
    assert tbl.rowSettings(0) == settings


def test_channel_properties(global_mmcore: CMMCorePlus, qtbot: QtBot) -> None:
    tbl = CoreConnectedChannelTable(mmcore=global_mmcore)
    qtbot.addWidget(tbl)
    tbl.setLightSourceVisible(True)
    tbl.setValue(
        [
            useq.Channel(config="DAPI", exposure=50),
            useq.Channel(config="FITC", exposure=30),
        ]
    )

    table = tbl.table()
    ls_col = table.indexOf(tbl._light_source_column)
    int_col = table.indexOf(tbl.INTENSITY)

    table.cellWidget(0, ls_col).setCurrentText(LS_FLOAT)
    table.cellWidget(0, int_col).setValue(150.5)
    table.cellWidget(1, ls_col).setCurrentText(LS_INT)
    table.cellWidget(1, int_col).setValue(7)

    # per-row range/decimals follow the underlying property's type and limits
    assert table.cellWidget(0, int_col).decimals() == 2
    assert table.cellWidget(0, int_col).minimum() == -200
    assert table.cellWidget(0, int_col).maximum() == 200
    assert table.cellWidget(1, int_col).decimals() == 0
    assert table.cellWidget(1, int_col).minimum() == -5
    assert table.cellWidget(1, int_col).maximum() == 8

    # extra columns must not leak into useq.Channel construction
    channels = tbl.value()
    assert channels == (
        useq.Channel(config="DAPI", exposure=50),
        useq.Channel(config="FITC", exposure=30),
    )

    props = tbl.channelProperties()
    assert props == [
        {
            "channel_index": 0,
            "config": "DAPI",
            "group": LS_FLOAT,
            "device": "Camera",
            "property": "TestProperty2",
            "value": 150.5,
        },
        {
            "channel_index": 1,
            "config": "FITC",
            "group": LS_INT,
            "device": "Camera",
            "property": "Gain",
            # Integer property -> cast to int
            "value": 7,
        },
    ]
    assert isinstance(props[1]["value"], int)


def test_mda_widget_value_returns_channel_properties_sequence(
    global_mmcore: CMMCorePlus, qtbot: QtBot
) -> None:
    wdg = MDAWidget(mmcore=global_mmcore)
    qtbot.addWidget(wdg)
    wdg.channels.show_light_source.setChecked(True)
    wdg.setValue(
        useq.MDASequence(
            channels=[
                {"config": "DAPI", "exposure": 50},
                {"config": "FITC", "exposure": 30},
            ]
        )
    )

    table = wdg.channels.table()
    ls_col = table.indexOf(wdg.channels._light_source_column)
    int_col = table.indexOf(wdg.channels.INTENSITY)
    table.cellWidget(0, ls_col).setCurrentText(LS_FLOAT)
    table.cellWidget(0, int_col).setValue(150)
    # FITC (row 1) keeps the default "no light source"

    seq = wdg.value()
    assert isinstance(seq, ChannelPropertiesSequence)
    assert isinstance(seq, useq.MDASequence)

    events = list(seq)
    dapi_events = [e for e in events if e.channel and e.channel.config == "DAPI"]
    fitc_events = [e for e in events if e.channel and e.channel.config == "FITC"]
    assert dapi_events and fitc_events
    for e in dapi_events:
        assert e.properties == [useq.PropertyTuple("Camera", "TestProperty2", 150.0)]
    for e in fitc_events:
        assert e.properties is None


def test_channel_properties_round_trip(
    global_mmcore: CMMCorePlus, qtbot: QtBot
) -> None:
    wdg = MDAWidget(mmcore=global_mmcore)
    qtbot.addWidget(wdg)
    wdg.channels.show_light_source.setChecked(True)
    wdg.setValue(
        useq.MDASequence(
            channels=[
                {"config": "DAPI", "exposure": 50},
                {"config": "FITC", "exposure": 30},
            ]
        )
    )
    table = wdg.channels.table()
    ls_col = table.indexOf(wdg.channels._light_source_column)
    int_col = table.indexOf(wdg.channels.INTENSITY)
    table.cellWidget(0, ls_col).setCurrentText(LS_FLOAT)
    table.cellWidget(0, int_col).setValue(42)

    seq = wdg.value()

    wdg2 = MDAWidget(mmcore=global_mmcore)
    qtbot.addWidget(wdg2)
    wdg2.setValue(seq)

    # loading a sequence that carries channel properties reveals the columns,
    # otherwise the restored values would be invisible
    assert wdg2.channels.show_light_source.isChecked()
    assert not wdg2.channels.table().isColumnHidden(
        wdg2.channels.table().indexOf(wdg2.channels.INTENSITY)
    )

    assert wdg2.channels.channelProperties() == wdg.channels.channelProperties()
    assert (
        wdg2.value().metadata[PYMMCW_METADATA_KEY][CHANNEL_PROPERTIES_KEY]
        == seq.metadata[PYMMCW_METADATA_KEY][CHANNEL_PROPERTIES_KEY]
    )


def test_channel_properties_restore_ignores_stale_group(
    global_mmcore: CMMCorePlus, qtbot: QtBot
) -> None:
    """`group` is display state; device/property is what identifies the entry.

    Sequences saved when `group` held a config group name must still restore.
    """
    wdg = MDAWidget(mmcore=global_mmcore)
    qtbot.addWidget(wdg)
    wdg.setValue(useq.MDASequence(channels=[{"config": "DAPI", "exposure": 50}]))
    wdg.channels.setChannelProperties(
        [
            {
                "channel_index": 0,
                "config": "DAPI",
                "group": "SomeRetiredConfigGroup",
                "device": "Camera",
                "property": "TestProperty2",
                "value": 42.0,
            }
        ]
    )

    # re-labelled to the current scheme, and still pointing at the same property
    assert wdg.channels.channelProperties() == [
        {
            "channel_index": 0,
            "config": "DAPI",
            "group": LS_FLOAT,
            "device": "Camera",
            "property": "TestProperty2",
            "value": 42.0,
        }
    ]


def test_group_light_source_single_preset_all_ranged(
    global_mmcore: CMMCorePlus, qtbot: QtBot
) -> None:
    """A config group with one preset whose every prop is a ranged numeric appears
    as a single light-source entry; intensity is broadcast to all its properties."""
    # Build a group with two ranged numeric props and exactly one preset.
    global_mmcore.defineConfig("FakeLIDA", "On", "Camera", "TestProperty2", "0")
    global_mmcore.defineConfig("FakeLIDA", "On", "Camera", "Gain", "0")
    tbl = CoreConnectedChannelTable(mmcore=global_mmcore)
    qtbot.addWidget(tbl)

    # The group must appear in the light sources with both (dev, prop) pairs.
    assert "FakeLIDA" in tbl.lightSources()
    assert set(tbl.lightSources()["FakeLIDA"]) == {
        ("Camera", "TestProperty2"),
        ("Camera", "Gain"),
    }

    # Spin-box range is the intersection of both properties' limits:
    # TestProperty2: -200..200 (Float), Gain: -5..8 (Integer)
    # intersection: max(-200, -5)=-5 .. min(200, 8)=8
    tbl.setValue([useq.Channel(config="DAPI")])
    table = tbl.table()
    ls_col = table.indexOf(tbl._light_source_column)
    int_col = table.indexOf(tbl.INTENSITY)
    table.cellWidget(0, ls_col).setCurrentText("FakeLIDA")
    spin = table.cellWidget(0, int_col)
    assert spin.minimum() == -5
    assert spin.maximum() == 8
    # Mixed Integer + Float -> decimals are shown (Float wins)
    assert spin.decimals() == 2

    # channelProperties emits one entry per underlying (device, property).
    spin.setValue(5)
    props = tbl.channelProperties()
    assert len(props) == 2
    assert all(p["channel_index"] == 0 for p in props)
    assert all(p["group"] == "FakeLIDA" for p in props)
    assert {(p["device"], p["property"]) for p in props} == {
        ("Camera", "TestProperty2"),
        ("Camera", "Gain"),
    }
    # TestProperty2 is Float -> stays float; Gain is Integer -> cast to int
    values_by_prop = {p["property"]: p["value"] for p in props}
    assert values_by_prop["TestProperty2"] == 5.0
    assert values_by_prop["Gain"] == 5
    assert isinstance(values_by_prop["Gain"], int)

    # A group with mixed (ranged + non-ranged) props must NOT appear.
    global_mmcore.defineConfig("MixedGroup", "On", "Camera", "TestProperty2", "0")
    global_mmcore.defineConfig("MixedGroup", "On", "Camera", "PixelType", "8bit")
    tbl.refresh()
    assert "MixedGroup" not in tbl.lightSources()

    # Clean up.
    global_mmcore.deleteConfigGroup("FakeLIDA")
    global_mmcore.deleteConfigGroup("MixedGroup")


def test_row_settings_round_trip(global_mmcore: CMMCorePlus, qtbot: QtBot) -> None:
    tbl = CoreConnectedChannelTable(rows=1, mmcore=global_mmcore)
    qtbot.addWidget(tbl)
    settings = {
        "exposure": 12.5,
        "light_source": LS_FLOAT,
        "intensity": 0.5,
    }
    tbl.setRowSettings(0, settings)  # type: ignore[arg-type]
    assert tbl.rowSettings(0) == settings

    # an unknown light source is left alone
    tbl.setRowSettings(
        0,
        {
            "exposure": 20,
            "light_source": "Nope · Nothing",
            "intensity": 1,
        },
    )
    assert tbl.rowSettings(0)["light_source"] == LS_FLOAT
    assert tbl.rowSettings(0)["exposure"] == 20


def test_group_combo_sets_the_channel_group(
    global_mmcore: CMMCorePlus, qtbot: QtBot
) -> None:
    tbl = CoreConnectedChannelTable(mmcore=global_mmcore)
    qtbot.addWidget(tbl)
    combo = tbl._group_combo
    assert tbl._group_label.text() == "Core Channel:"
    assert combo.currentText() == "Channel"

    combo.setCurrentText("Objective")
    assert global_mmcore.getChannelGroup() == "Channel"  # not until it is picked
    combo.activated.emit(combo.currentIndex())
    assert global_mmcore.getChannelGroup() == "Objective"
    assert combo.currentText() == "Objective"

    # restoring a sequence's group is not a pick
    tbl.setValue([useq.Channel(group="Channel", config="DAPI")])
    assert combo.currentText() == "Channel"
    assert global_mmcore.getChannelGroup() == "Objective"

    global_mmcore.setChannelGroup("Channel")
    assert combo.currentText() == "Channel"


def test_changing_group_clears_the_rows(
    global_mmcore: CMMCorePlus, qtbot: QtBot
) -> None:
    tbl = CoreConnectedChannelTable(mmcore=global_mmcore)
    qtbot.addWidget(tbl)
    combo = tbl._group_combo
    rows = [
        useq.Channel(group="Channel", config="DAPI"),
        useq.Channel(group="Channel", config="FITC"),
    ]

    def configs() -> list[str]:
        return [c.config for c in tbl.value()]

    # a user's pick clears them, rather than leaving the new group's first preset
    tbl.setValue(rows)
    combo.setCurrentText("Objective")
    combo.activated.emit(combo.currentIndex())
    assert configs() == []

    # so does a change on the core
    global_mmcore.setChannelGroup("Channel")
    tbl.setValue(rows)
    global_mmcore.setChannelGroup("Objective")
    assert configs() == []
    global_mmcore.setChannelGroup("Channel")

    # picking the group already shown does not
    tbl.setValue(rows)
    combo.activated.emit(combo.currentIndex())
    assert configs() == ["DAPI", "FITC"]

    # nor does restoring a sequence replace its rows with nothing
    tbl.setValue([useq.Channel(group="Objective", config="10X")])
    assert configs() == ["10X"]


def test_run_and_save_take_what_is_being_typed(
    global_mmcore: CMMCorePlus, qtbot: QtBot, tmp_path: Path
) -> None:
    """Without Enter: on macOS, clicking Run or Save leaves the editor its focus."""
    wdg = MDAWidget(mmcore=global_mmcore)
    qtbot.addWidget(wdg)
    wdg.show()
    wdg.activateWindow()
    qtbot.waitExposed(wdg)
    qtbot.wait(100)
    if not wdg.isActiveWindow():  # pragma: no cover
        pytest.skip("focus needs the window to be active, which CI cannot always do")
    wdg.setValue(
        useq.MDASequence(
            channels=[{"config": "DAPI", "exposure": 10}],
            time_plan={"interval": 1, "loops": 5},
        )
    )
    table = wdg.time_plan.table()

    def type_loops(text: str) -> None:
        spin = table.cellWidget(0, table.indexOf(wdg.time_plan.LOOPS))
        spin.setFocus()
        qtbot.keyClick(
            spin.lineEdit(), Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier
        )
        qtbot.keyClicks(spin.lineEdit(), text)

    # still the old value while typing: this is what would otherwise run
    type_loops("30")
    assert wdg.value().time_plan.loops == 5
    wdg.prepare_mda()
    assert wdg.value().time_plan.loops == 30

    type_loops("40")
    dest = tmp_path / "seq.yaml"
    wdg.save(dest)
    assert useq.MDASequence.from_file(dest).time_plan.loops == 40


def test_channel_columns_fill_width(global_mmcore: CMMCorePlus, qtbot: QtBot) -> None:
    tbl = CoreConnectedChannelTable(rows=1, mmcore=global_mmcore)
    qtbot.addWidget(tbl)
    tbl.resize(900, 300)
    tbl.show()
    qtbot.waitExposed(tbl)
    table = tbl.table()
    fitter = tbl._fitter

    def check() -> None:
        assert fitter.usedWidth() == table.viewport().width()

    qtbot.waitUntil(check)
    tbl.setAdvancedVisible(True)
    qtbot.waitUntil(check)
    header = table.horizontalHeader()
    exp_col = table.indexOf(tbl.EXPOSURE)
    assert header.sectionResizeMode(exp_col) == header.ResizeMode.Interactive
    header.resizeSection(exp_col, table.columnWidth(exp_col) - 20)
    check()


def test_grid_plan_bounds_edit_updates_summary(
    qtbot: QtBot, global_mmcore: CMMCorePlus
) -> None:
    wdg = CoreConnectedGridPlanWidget(mmcore=global_mmcore)
    qtbot.addWidget(wdg)
    wdg.setFovWidth(512)
    wdg.setFovHeight(512)
    wdg.overlap.setValue(0)
    wdg.setMode("bounds")
    assert wdg._summary.text().startswith("1 tile ")

    # the fields shown are the core bounds control's, not the base bounds_wdg's
    with qtbot.waitSignal(wdg.valueChanged):
        wdg._core_xy_bounds.right.setValue(1024)

    assert wdg._summary.text().startswith("2 tiles ")


def test_grid_plan_polygon_summary_is_tile_count_only(
    qtbot: QtBot, global_mmcore: CMMCorePlus
) -> None:
    wdg = CoreConnectedGridPlanWidget(mmcore=global_mmcore)
    qtbot.addWidget(wdg)
    plan = useq.GridFromPolygon(
        vertices=[(0, 0), (3000, 0), (3000, 2000)], fov_width=512, fov_height=512
    )
    wdg.setValue(plan)

    count = plan.num_positions()
    assert count > 1
    assert wdg._summary.text() == f"{count} tiles"


def test_grid_mode_pages_reserve_their_current_size_after_a_style_change(
    qtbot: QtBot, global_mmcore: CMMCorePlus
) -> None:
    """A style change must reach the bounds page while it is hidden.

    Its fields sit in a nested layout that keeps its cached size until shown, so
    the whole editor changed height on the first switch to Absolute Bounds.
    """
    wdg = CoreConnectedGridPlanWidget(mmcore=global_mmcore)
    qtbot.addWidget(wdg)
    wdg.show()
    assert wdg.mode() is not Mode.BOUNDS
    field = wdg._core_xy_bounds.top
    before = wdg._stack.sizeHint().height()

    field.setMinimumHeight(before)
    QApplication.sendEvent(wdg._stack, QEvent(QEvent.Type.StyleChange))
    assert wdg._stack.sizeHint().height() > before

    field.setMinimumHeight(0)
    QApplication.sendEvent(wdg._stack, QEvent(QEvent.Type.StyleChange))
    assert wdg._stack.sizeHint().height() == before


@pytest.mark.parametrize("writer", [OME_ZARR, OME_TIFF])
def test_save_name_counts_up_after_runs(
    writer: str, global_mmcore: CMMCorePlus, qtbot: QtBot, tmp_path: Path
) -> None:
    """A name without extension gets the writer's one, so the next run counts up.

    Otherwise pymmcore-plus writes OME-Zarr to a different name than the widget
    shows, and the next run does not find it.
    """
    mda_wdg = MDAWidget(mmcore=global_mmcore)
    qtbot.addWidget(mda_wdg)
    mda_wdg.setValue(useq.MDASequence(time_plan={"interval": 0, "loops": 2}))
    mda_wdg.save_info._writer_combo.setCurrentText(writer)
    mda_wdg.save_info.setValue(tmp_path / "exp")

    ext = WRITERS[writer][0]
    for expected in (f"exp{ext}", f"exp_001{ext}"):
        save_path = mda_wdg.prepare_mda()
        assert isinstance(save_path, Path)
        assert save_path.name == expected
        assert mda_wdg.save_info.value()["save_name"] == expected
        global_mmcore.mda.run(mda_wdg.value(), output=save_path)
        assert save_path.exists()
        if writer == OME_TIFF:
            import tifffile

            with tifffile.TiffFile(save_path) as tif:
                assert tif.is_ome
                assert len(tif.pages) == 2
        mda_wdg._on_mda_finished(mda_wdg.value())


@pytest.mark.parametrize("extension", [".ome.tiff", ".ome.tif"])
def test_get_next_available_paths_multi_position_ome_tiff(
    extension: str, tmp_path: Path
) -> None:
    """A multi-position OME-TIFF is a folder without the extension."""
    path = tmp_path / f"test{extension}"
    assert get_next_available_path(path) == path

    (tmp_path / "test").mkdir()
    assert get_next_available_path(path) == tmp_path / f"test_001{extension}"

    (tmp_path / "test_004").mkdir()
    assert get_next_available_path(path) == tmp_path / f"test_005{extension}"

    # folders of other names and plain files do not count
    (tmp_path / "other_009").mkdir()
    (tmp_path / "test_007").touch()
    assert get_next_available_path(path) == tmp_path / f"test_005{extension}"

    # only for OME-TIFF: OME-Zarr is never written without its extension
    zarr = tmp_path / "test.ome.zarr"
    assert get_next_available_path(zarr) == zarr


def test_get_next_available_paths_multi_position_ome_tiff_case(
    tmp_path: Path,
) -> None:
    """Folders count whatever their case (case-insensitive file systems)."""
    (tmp_path / "EXP").mkdir()
    (tmp_path / "EXP_001").mkdir()
    path = tmp_path / "exp.ome.tif"
    assert get_next_available_path(path) == tmp_path / "exp_002.ome.tif"


def test_save_name_counts_up_after_multi_position_ome_tiff_runs(
    global_mmcore: CMMCorePlus, qtbot: QtBot, tmp_path: Path
) -> None:
    """A multi-position OME-TIFF run is a folder; the next run counts up."""
    mda_wdg = MDAWidget(mmcore=global_mmcore)
    qtbot.addWidget(mda_wdg)
    mda_wdg.setValue(useq.MDASequence(stage_positions=[(0, 0, 0), (5, 5, 0)]))
    mda_wdg.save_info.setValue(tmp_path / "exp.ome.tif")

    for expected in ("exp", "exp_001"):
        save_path = mda_wdg.prepare_mda()
        assert isinstance(save_path, Path)
        assert save_path.name == f"{expected}.ome.tif"
        global_mmcore.mda.run(mda_wdg.value(), output=save_path)
        # ome-writers writes one file per position into a folder
        assert (tmp_path / expected).is_dir()
        mda_wdg._on_mda_finished(mda_wdg.value())
