from __future__ import annotations

import enum
from datetime import timedelta
from typing import TYPE_CHECKING
from unittest.mock import Mock

import pint
import pytest
import useq
from qtpy.QtCore import QModelIndex, QPoint, QPointF, Qt, QTimer
from qtpy.QtGui import QColor, QFont, QPalette, QWheelEvent
from qtpy.QtWidgets import QApplication, QComboBox, QLabel, QWidget
from tests._utils import click_cell

import pymmcore_widgets
from pymmcore_widgets.useq_widgets import (
    PYMMCW_METADATA_KEY,
    ChannelTable,
    DataTableWidget,
    GridPlanWidget,
    MDASequenceWidget,
    PositionTable,
    TimePlanWidget,
    ZPlanWidget,
    _grid,
    _z,
)
from pymmcore_widgets.useq_widgets._column_info import (
    FloatColumn,
    QTimeLineEdit,
    TableDoubleSpinBox,
    TextColumn,
    parse_timedelta,
)
from pymmcore_widgets.useq_widgets._positions import QFileDialog, _MDAPopup

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from pytestqt.qtbot import QtBot


class MyEnum(enum.Enum):
    foo = "bar"
    baz = "qux"


@pytest.mark.parametrize("Wdg", [PositionTable, ChannelTable, TimePlanWidget])
def test_useq_table(qtbot: QtBot, Wdg: type[DataTableWidget]) -> None:
    wdg = Wdg()
    qtbot.addWidget(wdg)
    table = wdg.table()
    table.setRowCount(2)
    wdg.show()

    assert wdg.toolBar()  # public attr
    for col in Wdg.COLUMNS:
        assert table.indexOf(col) == table.indexOf(col.header_text()) >= 0
        assert list(wdg.value(exclude_unchecked=False))
        assert list(wdg.value(exclude_unchecked=True))

    assert table.indexOf("foo") == -1


def test_z_widget(qtbot: QtBot) -> None:
    wdg = ZPlanWidget()
    qtbot.addWidget(wdg)
    wdg.show()
    wdg.setMode("range_around")
    wdg.range.setValue(4)
    wdg.step.setValue(0.5)
    val = wdg.value()
    assert isinstance(val, useq.ZRangeAround)
    assert val.range == 4
    assert val.step == 0.5


def test_data_table(qtbot: QtBot) -> None:
    wdg = DataTableWidget()
    qtbot.addWidget(wdg)
    table = wdg.table()
    table.setRowCount(2)
    for col_meta in [
        TextColumn(key="foo", default="bar", is_row_selector=True),
        TextColumn(key="baz", default="qux"),
        FloatColumn(key="qux", default=42.0),
    ]:
        table.addColumn(col_meta, position=-1)

    table.setRowCount(4)
    assert list(wdg.value(exclude_unchecked=False))

    n_rows = table.rowCount()
    wdg.act_add_row.trigger()
    assert table.rowCount() == n_rows + 1
    table.selectRow(table.rowCount() - 1)
    wdg.act_remove_row.trigger()
    assert table.rowCount() == n_rows
    wdg.act_check_all.trigger()
    assert len(wdg.value()) == table.rowCount()
    wdg.act_check_none.trigger()
    assert len(wdg.value()) == 0  # requires a is_row_selector=True column
    wdg.act_clear.trigger()
    assert table.rowCount() == 0


SUB_SEQ = useq.MDASequence(
    time_plan=useq.TIntervalLoops(interval=4, loops=4),
    z_plan=useq.ZRangeAround(range=4, step=0.2),
    grid_plan=useq.GridRowsColumns(rows=14, columns=3),
    channels=[{"config": "FITC", "exposure": 32}],
    axis_order="gtcz",
)


MDA = useq.MDASequence(
    time_plan=useq.TIntervalLoops(interval=4, loops=3),
    stage_positions=[(0, 1, 2), useq.Position(x=42, y=0, z=3, sequence=SUB_SEQ)],
    channels=[{"config": "DAPI", "exposure": 42}],
    z_plan=useq.ZRangeAround(range=10, step=0.3),
    grid_plan=useq.GridRowsColumns(rows=10, columns=3),
    axis_order="tpgzc",
    keep_shutter_open_across=("z",),
)

MDA_CP = useq.MDASequence(
    time_plan=useq.TIntervalLoops(interval=timedelta(seconds=2), loops=2),
    stage_positions=[(0, 0), (100, 100)],
    channels=[{"config": "DAPI", "exposure": 42}, {"config": "FITC", "exposure": 20}],
    z_plan=useq.ZRangeAround(range=4, step=0.5),
    axis_order="tcpz",
)

MDA_ZT = useq.MDASequence(
    time_plan=useq.TIntervalLoops(interval=timedelta(seconds=2), loops=100),
    stage_positions=[(0, 0), (100, 100)],
    channels=[{"config": "DAPI", "exposure": 42}, {"config": "FITC", "exposure": 20}],
    z_plan=useq.ZRangeAround(range=4, step=0.5),
    axis_order="pczt",
)


def test_mda_wdg(qtbot: QtBot):
    wdg = MDASequenceWidget()
    wdg.channels.setChannelGroups({"Channel": ["DAPI", "FITC"]})
    qtbot.addWidget(wdg)
    wdg.show()

    wdg.setValue(MDA)
    assert wdg.value().replace(metadata={}) == MDA

    wdg.setValue(SUB_SEQ)
    assert wdg.value().replace(metadata={}) == SUB_SEQ

    wdg.setValue(MDA_CP)
    assert wdg.value().replace(metadata={}) == MDA_CP

    wdg.setValue(MDA_ZT)
    assert wdg.value().replace(metadata={}) == MDA_ZT


@pytest.mark.parametrize("ext", ["json", "yaml", "foo"])
def test_mda_wdg_load_save(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ext: str
) -> None:
    from pymmcore_widgets.useq_widgets._mda_sequence import QFileDialog

    wdg = MDASequenceWidget()
    qtbot.addWidget(wdg)
    wdg.show()

    dest = tmp_path / f"sequence.{ext}"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a: (dest, None))
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a: (dest, None))
    dest.write_text("")

    if ext == "foo":
        with pytest.raises(ValueError):
            wdg.load()
        with pytest.raises(ValueError):
            wdg.save()
        return

    dest.write_text(MDA.yaml() if ext == "yaml" else MDA.model_dump_json())

    wdg.load()
    assert wdg.value().replace(metadata={}) == MDA

    wdg.save()
    mda_no_meta = MDA.replace(
        metadata={PYMMCW_METADATA_KEY: {"version": pymmcore_widgets.__version__}}
    )
    if ext == "json":
        assert dest.read_text() == mda_no_meta.model_dump_json(exclude_defaults=True)
    elif ext == "yaml":
        assert dest.read_text() == mda_no_meta.yaml(exclude_defaults=True)


def test_mda_wdg_set_value_ignore_z(qtbot: QtBot) -> None:
    wdg = MDASequenceWidget()
    qtbot.addWidget(wdg)
    wdg.show()

    MDA_noZ = useq.MDASequence(
        axis_order="p",
        stage_positions=[(0, 1), useq.Position(x=42, y=0)],
        keep_shutter_open_across=("z",),
    )
    assert wdg.stage_positions.include_z.isChecked()
    wdg.setValue(MDA_noZ)
    assert wdg.value().replace(metadata={}) == MDA_noZ
    assert not wdg.stage_positions.include_z.isChecked()

    MDA_partialZ = useq.MDASequence(
        axis_order="p",
        stage_positions=[(0, 1), useq.Position(x=42, y=0, z=3)],
        keep_shutter_open_across=("z",),
    )

    with pytest.warns(match="Only some positions have a z-position"):
        wdg.setValue(MDA_partialZ)
    assert wdg.stage_positions.include_z.isChecked()


def test_qquant_line_edit(qtbot: QtBot) -> None:
    wdg = QTimeLineEdit("1.0 s")
    wdg.show()
    qtbot.addWidget(wdg)
    wdg.setUreg(pint.UnitRegistry())
    wdg.setFocus()
    with pytest.raises(ValueError):
        wdg.setText("sadsfsd")
    with qtbot.waitSignal(wdg.editingFinished):
        qtbot.keyPress(wdg, Qt.Key.Key_Enter)
    assert not wdg.hasFocus()
    assert wdg.text() == "1 s"


def test_qtime_line_edit_formatting(qtbot: QtBot) -> None:
    """Test that QTimeLineEdit formats time values in human-readable units."""
    wdg = QTimeLineEdit()
    qtbot.addWidget(wdg)

    # Test formatting of different time values (using abbreviated humanize output)
    test_cases = [
        # (input_seconds, expected_display)
        (5, "5 s"),  # Integer seconds
        (5.5, "5.5 s"),  # Decimal seconds
        (30, "30 s"),  # Seconds under 1 minute
        (60, "1 min"),  # Exact 1 minute
        (75, "1 min and 15 s"),  # 1 minute 15 seconds
        (300, "5 min"),  # Integer minutes
        (3600, "1 h"),  # Exact 1 hour
        (3660, "1 h and 1 min"),  # 1 hour 1 minute
        (7200, "2 h"),  # 2 hours
        (7320, "2 h and 2 min"),  # 2 hours 2 minutes
        (86400, "1 d"),  # 1 day
        (90000, "1 d and 1 h"),  # 1 day + 1 hour
        (4600, "1 h, 16 min and 40 s"),  # 1 hour 16 minutes 40 seconds
        ("200 min", "3 h and 20 min"),
    ]

    for seconds, expected in test_cases:
        wdg.setValue(seconds)
        assert wdg.text() == expected, (
            f"Failed for {seconds}s: got '{wdg.text()}', expected '{expected}'"
        )

    # Test with timedelta objects
    wdg.setValue(timedelta(seconds=2990))
    assert wdg.text() == "49 min and 50 s"

    # Test with string input (should pass though unchanged)
    wdg.setValue("0 s")
    assert wdg.text() == "0 s"


def test_position_table(qtbot: QtBot):
    wdg = PositionTable()
    qtbot.addWidget(wdg)
    wdg.show()

    wdg.table().setRowCount(1)
    seq_col = wdg.table().indexOf(wdg.SEQ)

    def handle_dialog():
        popup = wdg.findChild(_MDAPopup)
        mda = popup.mda_tabs
        mda.setChecked(mda.indexOf(mda.z_plan), True)
        mda.setChecked(mda.indexOf(mda.channels), True)
        popup.accept()

    QTimer.singleShot(100, handle_dialog)

    with qtbot.waitSignal(wdg.valueChanged):
        click_cell(qtbot, wdg.table(), 0, seq_col, button=0)

    positions = wdg.value()
    assert positions[0].sequence is not None
    assert positions[0].sequence.z_plan is not None
    assert len(positions[0].sequence.channels) == 1


def test_position_table_set_value(qtbot: QtBot) -> None:
    wdg = PositionTable()
    qtbot.addWidget(wdg)
    wdg.show()

    pos = useq.Position(x=1, y=2, z=3, sequence=useq.MDASequence())
    wdg.setValue([pos])

    assert len(wdg.value()) == 1
    # make sure to not set any sub-sequence if the sub-sequence is not None but empty
    table = wdg.table()
    index = table.model().index(0, table.indexOf(wdg.SEQ))
    # the sub-sequence button only: no clear button
    assert len(wdg.delegate().buttons(index, table.visualRect(index))) == 1

    pos = useq.Position(
        x=1,
        y=2,
        z=3,
        sequence=useq.MDASequence(grid_plan=useq.GridRowsColumns(rows=1, columns=1)),
    )
    wdg.setValue([pos])

    index = table.model().index(0, table.indexOf(wdg.SEQ))
    assert len(wdg.delegate().buttons(index, table.visualRect(index))) == 2


def test_position_load_save(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    wdg = PositionTable()
    qtbot.addWidget(wdg)
    wdg.show()

    dest = tmp_path / "positions.json"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a: (dest, None))
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a: (dest, None))

    wdg.setValue(MDA.stage_positions)
    wdg.save()
    wdg.table().setRowCount(0)
    assert wdg.value() != MDA.stage_positions
    wdg.load()
    assert wdg.value() == MDA.stage_positions


def test_channel_groups(qtbot: QtBot) -> None:
    wdg = ChannelTable()
    qtbot.addWidget(wdg)
    wdg.show()

    GROUPS = {"Channels": ["DAPI", "FITC"], "Other": ["foo", "bar"]}
    wdg.setChannelGroups(GROUPS)

    assert wdg.channelGroups() == GROUPS
    wdg.act_add_row.trigger()
    with qtbot.waitSignal(wdg.valueChanged):
        wdg.act_add_row.trigger()
    val = wdg.value()
    assert val[0].group == "Channels"
    assert val[0].config == "DAPI"
    assert val[1].config == "FITC"

    wdg._group_combo.setCurrentText("Other")
    val = wdg.value()
    assert val[0].group == "Other"
    assert val[0].config == "foo"

    wdg.setChannelGroups(None)

    val = wdg.value()
    assert val[0].group == "Channel"  # default
    assert val[0].config == ""
    assert val[1].config == ""
    with qtbot.waitSignal(wdg.valueChanged):
        wdg.act_add_row.trigger()


def test_time_table(qtbot: QtBot) -> None:
    wdg = TimePlanWidget()
    qtbot.addWidget(wdg)
    wdg.show()

    wdg.setValue(useq.TIntervalLoops(interval=0.5, loops=11))
    interval = wdg.table().cellWidget(0, wdg.table().indexOf(wdg.INTERVAL))
    duration = wdg.table().cellWidget(0, wdg.table().indexOf(wdg.DURATION))
    loops = wdg.table().cellWidget(0, wdg.table().indexOf(wdg.LOOPS))
    assert interval.value() == 0.5
    assert duration.value() == 5
    assert loops.value() == 11
    loops.setValue(21)
    assert duration.value() == 10

    # this simulates clicking on the duration column and editing it
    wdg.table().setCurrentCell(0, wdg.table().indexOf(wdg.DURATION))
    duration.setText("20 s")
    duration.textModified.emit("", "")
    assert loops.value() == 41

    wdg.table().setCurrentCell(0, wdg.table().indexOf(wdg.INTERVAL))
    interval.setText("1 s")
    interval.textModified.emit("", "")
    assert duration.value() == 20
    assert loops.value() == 21

    wdg.setValue(None)
    assert wdg.table().rowCount() == 0


def test_z_plan_widget(qtbot: QtBot) -> None:
    wdg = ZPlanWidget()
    qtbot.addWidget(wdg)
    wdg.show()

    wdg.setMode("top_bottom")

    assert wdg.mode() == _z.Mode.TOP_BOTTOM
    assert wdg.top.isVisible()
    assert not wdg.above.isVisible()
    assert wdg._btn_top_bot.isChecked()
    wdg.setMode(_z.Mode.RANGE_AROUND)
    assert wdg.range.isVisible()
    assert not wdg.top.isVisible()
    assert wdg._btn_range.isChecked()
    wdg.setMode(_z.Mode.ABOVE_BELOW)
    assert wdg.above.isVisible()
    assert not wdg.range.isVisible()
    assert wdg._button_above_below.isChecked()

    assert wdg.step.value() == 1

    assert wdg.isGoUp()
    wdg.setGoUp(False)
    assert not wdg.isGoUp()

    plan = useq.ZTopBottom(top=1, bottom=2, step=0.2)
    wdg.setValue(plan)
    assert wdg.value() == plan
    assert wdg.top.isVisible()

    plan = useq.ZRangeAround(range=4, step=0.2)
    wdg.setValue(plan)
    assert wdg.value() == plan
    assert not wdg.above.isVisible()

    plan = useq.ZAboveBelow(above=1, below=2, step=0.2)
    wdg.setValue(plan)
    assert wdg.value() == plan
    assert wdg.above.isVisible()

    assert wdg.currentZRange() == plan.above + plan.below

    assert wdg.steps.value() == 16
    with qtbot.waitSignal(wdg.valueChanged):
        wdg.steps.setValue(6)
    assert wdg.steps.value() == 6
    assert wdg.value().step == 0.5

    with pytest.raises(TypeError):
        plan = useq.ZAbsolutePositions(absolute=[1, 2, 3])
        wdg.setValue(plan)


def test_grid_plan_widget(qtbot: QtBot) -> None:
    wdg = GridPlanWidget()
    qtbot.addWidget(wdg)
    wdg.show()

    wdg.setMode("bounds")
    assert isinstance(wdg.value(), useq.GridFromEdges)
    wdg.setMode("number")
    assert isinstance(wdg.value(), useq.GridRowsColumns)
    wdg.setMode("area")
    assert isinstance(wdg.value(), useq.GridWidthHeight)
    with pytest.raises(ValueError, match="Polygon mode may not be selected"):
        wdg.setMode("polygon")

    plan = useq.GridRowsColumns(rows=3, columns=3, mode="spiral", overlap=10)
    with qtbot.waitSignal(wdg.valueChanged):
        wdg.setValue(plan)
    assert wdg.mode() == _grid.Mode.NUMBER
    assert wdg.value() == plan
    assert wdg._mode_btn_group.checkedButton().text() == "Fields of View"

    plan = useq.GridFromEdges(left=1, right=2, top=3, bottom=4, overlap=10)
    with qtbot.waitSignal(wdg.valueChanged):
        wdg.setValue(plan)
    assert wdg.mode() == _grid.Mode.BOUNDS
    assert wdg.value() == plan
    assert wdg._mode_btn_group.checkedButton().text() == "Absolute Bounds"

    plan = useq.GridWidthHeight(width=1000, height=2000, fov_height=3, fov_width=4)
    with qtbot.waitSignal(wdg.valueChanged):
        wdg.setValue(plan)
    assert wdg.mode() == _grid.Mode.AREA
    assert wdg.value() == plan
    assert wdg._mode_btn_group.checkedButton().text() == "Width && Height"

    plan = useq.GridFromPolygon(
        vertices=[(-4, 0), (5, -5), (5, 9), (0, 10)], fov_height=1, fov_width=1
    )
    with qtbot.waitSignal(wdg.valueChanged):
        wdg.setValue(plan)
    assert wdg.mode() == _grid.Mode.POLYGON
    assert wdg.value().model_dump() == plan.model_dump()
    assert wdg._mode_btn_group.checkedButton().text() == "Polygon"

    assert wdg._fov_height == 1
    wdg.setFovHeight(5)
    assert wdg.fovHeight() == 5

    assert wdg._fov_width == 1
    wdg.setFovWidth(6)
    assert wdg.fovWidth() == 6


def test_proper_checked_index(qtbot) -> None:
    """Testing that the proper tab is checked when setting a value

    https://github.com/pymmcore-plus/pymmcore-widgets/issues/205
    """
    import useq

    from pymmcore_widgets.useq_widgets._positions import _MDAPopup

    seq = useq.MDASequence(grid_plan=useq.GridRowsColumns(rows=2, columns=3))
    pop = _MDAPopup(seq)
    qtbot.addWidget(pop)
    assert pop.mda_tabs.grid_plan.isEnabled()
    assert pop.mda_tabs.isChecked(pop.mda_tabs.grid_plan)


MDA = useq.MDASequence(axis_order="p", stage_positions=[(0, 1, 2)])
AF = useq.MDASequence(
    autofocus_plan=useq.AxesBasedAF(autofocus_motor_offset=10.0, axes=("p",))
)
AF1 = useq.MDASequence(
    autofocus_plan=useq.AxesBasedAF(autofocus_motor_offset=20.0, axes=("p",))
)


def test_mda_wdg_with_autofocus(qtbot: QtBot) -> None:
    wdg = MDASequenceWidget()
    qtbot.addWidget(wdg)
    wdg.show()

    wdg.setValue(MDA)
    assert wdg.value().replace(metadata={}) == MDA

    MDA1 = MDA.replace(
        stage_positions=[
            useq.Position(x=0, y=1, z=2, sequence=AF),
            useq.Position(x=0, y=1, z=2, sequence=AF1),
        ]
    )
    wdg.setValue(MDA1)
    assert wdg.value().replace(metadata={}) == MDA1

    MDA2 = MDA.replace(
        stage_positions=[
            useq.Position(x=0, y=1, z=2, sequence=AF),
            useq.Position(x=0, y=1, z=2, sequence=AF),
        ]
    )
    wdg.setValue(MDA2)
    assert wdg.value().autofocus_plan
    assert not wdg.value().stage_positions[0].sequence
    assert not wdg.value().stage_positions[1].sequence


def test_parse_time() -> None:
    assert parse_timedelta("2") == timedelta(seconds=2)
    assert parse_timedelta("0.5") == timedelta(seconds=0.5)
    assert parse_timedelta("0.500") == timedelta(seconds=0.5)
    assert parse_timedelta("0.75") == timedelta(seconds=0.75)
    # this syntax still fails... it assumes the 2 is hours, and the 30 is seconds...
    # assert parse_timedelta("2:30") == timedelta(minutes=2, seconds=30)
    assert parse_timedelta("1:20:15") == timedelta(hours=1, minutes=20, seconds=15)
    assert parse_timedelta("0:00:00.500000") == timedelta(seconds=0.5)
    assert parse_timedelta("3:40:10.500") == timedelta(
        hours=3, minutes=40, seconds=10.5
    )


def test_autofocus_with_z_plans(qtbot: QtBot) -> None:
    wdg = MDASequenceWidget()
    qtbot.addWidget(wdg)
    wdg.show()

    wdg.tab_wdg.setChecked(wdg.stage_positions, True)

    assert not wdg.tab_wdg.isChecked(wdg.z_plan)
    assert wdg.z_plan.mode() == _z.Mode.TOP_BOTTOM
    assert wdg.af_axis.isEnabled()
    assert wdg.stage_positions.af_per_position.isEnabled()
    wdg.af_axis.setValue(("p", "t"))
    assert wdg.af_axis.value() == ("p", "t")

    # autofocus rules the absolute Z mode out: checking Z keeps autofocus
    assert wdg.z_plan.mode() == _z.Mode.RANGE_AROUND
    assert wdg.z_plan.isModeBlocked(_z.Mode.TOP_BOTTOM)
    wdg.tab_wdg.setChecked(wdg.z_plan, True)
    assert wdg.af_axis.value() == ("p", "t")

    # set from code, an absolute Z plan wins and rules autofocus out
    wdg.z_plan.setValue(useq.ZTopBottom(top=1, bottom=0, step=0.5))
    assert not wdg.af_axis.isEnabled()
    assert not wdg.stage_positions.af_per_position.isEnabled()
    assert wdg.af_axis.value() == ()
    assert not wdg.z_plan.isModeBlocked(_z.Mode.TOP_BOTTOM)

    wdg.tab_wdg.setChecked(wdg.z_plan, False)
    assert wdg.af_axis.isEnabled()
    assert wdg.stage_positions.af_per_position.isEnabled()
    assert wdg.af_axis.value() == ("p", "t")

    wdg.tab_wdg.setChecked(wdg.z_plan, True)
    wdg.z_plan.setValue(useq.ZRangeAround(range=4, step=0.2))
    assert wdg.af_axis.isEnabled()
    assert wdg.stage_positions.af_per_position.isEnabled()


def test_absolute_z_plan_loads_with_autofocus_on(qtbot: QtBot) -> None:
    """A loaded TOP_BOTTOM plan is not turned into a relative one by autofocus."""
    wdg = MDASequenceWidget()
    qtbot.addWidget(wdg)
    wdg.af_axis.setValue(("p",))

    z_plan = useq.ZTopBottom(top=1, bottom=0, step=0.5)
    wdg.setValue(useq.MDASequence(z_plan=z_plan))
    assert wdg.value().z_plan == z_plan
    assert not wdg.af_axis.isEnabled()
    assert not wdg.value().autofocus_plan


def test_autofocus_tab(qtbot: QtBot) -> None:
    wdg = MDASequenceWidget()
    qtbot.addWidget(wdg)
    tabs, af = wdg.tab_wdg, wdg.af_axis
    button = tabs._autofocus_button()

    assert not tabs.isChecked(af)
    assert not af.use_af_p.isEnabled()

    # the tab's checkbox switches autofocus, and the other way around
    tabs.setChecked(af, True)
    assert af.isChecked()
    assert af.use_af_p.isEnabled()
    af.setValue(("t",))
    assert wdg.value().autofocus_plan == useq.AxesBasedAF(axes=("t",))
    af.setChecked(False)
    assert not tabs.isChecked(af)
    assert wdg.value().autofocus_plan is None

    # setting axes switches it on, without leaving the current tab
    tabs.setCurrentWidget(wdg.channels)
    af.setValue(("p",))
    assert tabs.isChecked(af)
    assert tabs.currentWidget() is wdg.channels

    # the checkbox follows whether autofocus can be used, and why not
    af.setEnabled(False)
    af.setToolTip("why not")
    assert not button.isEnabled()
    assert button.toolTip() == "why not"

    # loading a sequence without autofocus switches it off
    wdg.setValue(useq.MDASequence(time_plan=useq.TIntervalLoops(interval=1, loops=2)))
    assert not af.isChecked()


def test_axis_order(qtbot: QtBot) -> None:
    wdg = MDASequenceWidget()
    qtbot.addWidget(wdg)
    loops = useq.TIntervalLoops(interval=1, loops=2)
    wdg.setValue(useq.MDASequence(channels=["DAPI"], time_plan=loops, axis_order="ct"))
    assert wdg.value().axis_order == ("c", "t")

    # a tab that adds no axis keeps the order
    wdg.tab_wdg.setChecked(wdg.af_axis, True)
    assert wdg.value().axis_order == ("c", "t")

    # the axes of a position sub-sequence are in the order too
    sub_seq = useq.MDASequence(z_plan=useq.ZRangeAround(range=2, step=1))
    pos = useq.Position(x=0, y=0, sequence=sub_seq)
    wdg.setValue(useq.MDASequence(stage_positions=[pos], axis_order="pz"))
    assert wdg.value().axis_order == ("p", "z")


def test_autofocus_plan_round_trip(qtbot: QtBot) -> None:
    """The fields of a loaded autofocus plan that the widget does not edit stay."""
    wdg = MDASequenceWidget()
    qtbot.addWidget(wdg)
    plan = useq.AxesBasedAF(
        axes=("p",), autofocus_device_name="Autofocus", autofocus_motor_offset=10
    )
    wdg.setValue(useq.MDASequence(stage_positions=[(0, 0, 0)], autofocus_plan=plan))
    assert wdg.value().autofocus_plan == plan

    wdg.af_axis.use_af_t.setChecked(True)
    assert wdg.value().autofocus_plan == plan.replace(axes=("p", "t"))


def test_z_plan_graphic(qtbot: QtBot) -> None:
    wdg = ZPlanWidget()
    qtbot.addWidget(wdg)
    viz = wdg._viz

    wdg.setValue(useq.ZAboveBelow(above=1, below=3, step=1))
    assert (viz._top, viz._bottom, viz._slices) == (1, -3, 5)
    # the reference is a quarter of the way down
    assert viz._center_fraction == 0.25

    wdg.setValue(useq.ZTopBottom(top=10, bottom=4, step=2))
    assert (viz._top, viz._bottom, viz._center_fraction) == (10, 4, 0.5)


def test_mda_popup_with_polygon(qtbot: QtBot) -> None:
    polygon = useq.GridFromPolygon(
        vertices=[(-10, 0), (12, -5), (10, 20), (0, 10)],
        fov_height=1,
        fov_width=1,
    )
    seq = useq.MDASequence(channels=["DAPI", "GFP"], grid_plan=polygon)
    pop = _MDAPopup(seq)
    qtbot.addWidget(pop)

    assert pop.mda_tabs.isChecked(pop.mda_tabs.channels)

    gp = pop.mda_tabs.grid_plan
    assert pop.mda_tabs.isChecked(gp)
    assert gp._mode_btn_group.checkedButton().text() == "Polygon"
    assert gp.polygon_wdg.scene is not None
    assert gp.polygon_wdg.scene.items()


def test_grid_plan_mode_radios(qtbot: QtBot) -> None:
    """The mode is picked from radio buttons; Polygon only shows once set."""
    wdg = GridPlanWidget()
    qtbot.addWidget(wdg)
    assert wdg.mode() is _grid.Mode.NUMBER
    assert wdg._mode_radios[_grid.Mode.POLYGON].isHidden()
    with qtbot.waitSignal(wdg.valueChanged):
        wdg._mode_radios[_grid.Mode.BOUNDS].click()
    assert wdg.mode() is _grid.Mode.BOUNDS
    assert isinstance(wdg.value(), useq.GridFromEdges)


def test_grid_plan_order_buttons(qtbot: QtBot) -> None:
    """Each order is a button; picking one sets the plan's order."""
    wdg = GridPlanWidget()
    qtbot.addWidget(wdg)
    assert wdg.order.currentEnum() is _grid.OrderMode.row_wise_snake
    with qtbot.waitSignal(wdg.valueChanged):
        wdg.order._buttons[_grid.OrderMode.column_wise].click()
    assert wdg.value().mode == useq.OrderMode.column_wise
    # exclusive: clicking the selected button keeps it selected
    wdg.order._buttons[_grid.OrderMode.column_wise].click()
    assert wdg.order.currentEnum() is _grid.OrderMode.column_wise


def test_grid_plan_mode_icons_follow_the_palette(qtbot: QtBot) -> None:
    """The mode icons are drawn in the text color, not left black."""
    wdg = GridPlanWidget()
    qtbot.addWidget(wdg)
    palette = wdg.palette()
    palette.setColor(QPalette.ColorRole.Text, QColor("#ff0000"))
    wdg.setPalette(palette)
    for radio in wdg._mode_radios.values():
        image = radio.icon().pixmap(16, 16).toImage()
        opaque = {
            image.pixelColor(x, y).name()
            for x in range(image.width())
            for y in range(image.height())
            if image.pixelColor(x, y).alpha() == 255
        }
        assert opaque == {"#ff0000"}


def test_grid_plan_summary(qtbot: QtBot) -> None:
    """The summary states the tiles, rows x columns and size it can know."""
    wdg = GridPlanWidget()
    qtbot.addWidget(wdg)
    times = _grid._TIMES

    # rows and columns are known without a field of view; the size is not
    wdg.setValue(useq.GridRowsColumns(rows=3, columns=4))
    assert wdg._summary.text() == f"12 tiles · 3 {times} 4"

    wdg.setFovWidth(400)
    wdg.setFovHeight(300)
    assert wdg._summary.text() == f"12 tiles · 3 {times} 4 · 1.60 {times} 0.90 mm"

    # an area's tiles depend on the field of view
    wdg.setValue(useq.GridWidthHeight(width=1000, height=600))
    assert wdg._summary.text() == f"6 tiles · 2 {times} 3 · 1.20 {times} 0.60 mm"
    wdg._fov_width = wdg._fov_height = None
    wdg.setMode("bounds")
    assert wdg._summary.text() == "Set the pixel size to compute the tiles."


def test_grid_plan_label_column_shrinks_with_the_font(qtbot: QtBot) -> None:
    """The aligned label column follows a smaller font, not only a larger one.

    Regression test: a QLabel's sizeHint() never reports less than its
    minimum width, so re-measuring labels still pinned by the previous
    alignment could only ever widen the column -- after zooming out, the
    labels kept the larger zoom's width.
    """
    wdg = GridPlanWidget()
    qtbot.addWidget(wdg)
    label = wdg.row_col_wdg.layout().labelForField(wdg.row_col_wdg.rows)
    assert isinstance(label, QLabel)
    labels = wdg.findChildren(QLabel)
    small = QFont(label.font())
    big = QFont(small)
    big.setPointSizeF(small.pointSizeF() * 2)

    # what changeEvent does on a font/style change (e.g. an app zoom), with
    # the labels' fonts set directly: they don't inherit one set on `wdg`
    for font in (big, small):
        for lbl in labels:
            lbl.setFont(font)
        wdg._align_label_columns()
        if font is big:
            wide = label.minimumWidth()
    assert label.minimumWidth() == label.maximumWidth() < wide * 0.75


@pytest.mark.parametrize(
    "mode, field",
    [
        ("number", lambda w: w.row_col_wdg.rows),
        ("area", lambda w: w.width_height_wdg.area_width),
        ("bounds", lambda w: w.bounds_wdg.top),
    ],
)
def test_grid_plan_fields_fill_the_width(
    qtbot: QtBot, mode: str, field: Callable[[GridPlanWidget], QWidget]
) -> None:
    wdg = GridPlanWidget()
    qtbot.addWidget(wdg)
    wdg.setMode(mode)
    wdg.resize(1000, 300)
    wdg.show()
    qtbot.waitExposed(wdg)

    margin = wdg.layout().contentsMargins().right()
    right = field(wdg).mapTo(wdg, QPoint()).x() + field(wdg).width()
    assert right == wdg.width() - margin


@pytest.mark.parametrize(
    "plan",
    [
        useq.GridRowsColumns(rows=2, columns=3, relative_to="top_left"),
        useq.GridWidthHeight(
            width=30, height=30, fov_width=10, fov_height=10, relative_to="top_left"
        ),
    ],
)
def test_grid_plan_set_value_keeps_relative_to(
    qtbot: QtBot, plan: useq.GridRowsColumns | useq.GridWidthHeight
) -> None:
    """Regression test: "top_left" did not match the combo's "top left" text."""
    wdg = GridPlanWidget()
    qtbot.addWidget(wdg)

    wdg.setValue(plan)

    assert wdg.value() == plan
    assert wdg.relative_to.currentEnum() is _grid.RelativeTo.top_left


def test_grid_plan_mode_row_does_not_set_the_width(qtbot: QtBot) -> None:
    """The gaps between the mode radios give way before the fields below do.

    Regression test: with a style that widens the radios, the fixed gaps made the
    row wider than the fields, so the widget could not shrink to fit them.
    """
    wdg = GridPlanWidget()
    qtbot.addWidget(wdg)
    mode_row = wdg.layout().itemAt(0).layout()
    assert mode_row.minimumSize().width() <= mode_row.sizeHint().width() - 50


def test_z_plan_lays_out_again_after_a_font_change(qtbot: QtBot) -> None:
    """Regression test: after a zoom, the first mode switch resized the widget."""
    wdg = ZPlanWidget()
    qtbot.addWidget(wdg)
    wdg.show()
    font = wdg.font()
    font.setPointSizeF(font.pointSizeF() * 1.5)
    wdg.setFont(font)
    qtbot.wait(10)
    height = wdg._viz.height()

    wdg.setMode(wdg.mode())
    assert wdg._viz.height() == height


def test_z_plan_controls_fill_the_width(qtbot: QtBot) -> None:
    wdg = ZPlanWidget()
    qtbot.addWidget(wdg)
    wdg.resize(1000, 300)
    wdg.show()
    qtbot.waitExposed(wdg)

    box = wdg._controls_box
    margin = wdg.layout().contentsMargins().right()
    assert box.mapTo(wdg, QPoint()).x() + box.width() == wdg.width() - margin
    # the box's fields take the spare width, not a gap inside the box
    assert wdg.step.width() > 300


def test_time_table_zero_interval_does_not_raise(qtbot: QtBot) -> None:
    # https://github.com/pymmcore-plus/useq-schema TIntervalDuration.loops divides
    # duration by interval, which raises ZeroDivisionError for a 0 interval.
    wdg = TimePlanWidget()
    qtbot.addWidget(wdg)
    wdg.show()

    wdg.setValue(useq.TIntervalDuration(interval=0, duration=5))

    interval = wdg.table().cellWidget(0, wdg.table().indexOf(wdg.INTERVAL))
    wdg.table().setCurrentCell(0, wdg.table().indexOf(wdg.INTERVAL))
    interval.setText("0 s")
    interval.textModified.emit("", "")


def test_time_plan_set_value_selects_no_row(qtbot: QtBot) -> None:
    wdg = TimePlanWidget()
    qtbot.addWidget(wdg)
    wdg.setValue(
        useq.MultiPhaseTimePlan(
            phases=[{"interval": 1, "loops": 2}, {"interval": 3, "loops": 4}]
        )
    )
    table = wdg.table()
    assert not table.selectedRanges()
    # what `_resolve_duration` goes by
    assert table.currentRow() == 1
    assert table.currentColumn() == table.indexOf(wdg.LOOPS)


def test_tables_rows_as_tall_as_a_combo(qtbot: QtBot) -> None:
    combo_height = QComboBox().sizeHint().height()
    for cls in (ChannelTable, TimePlanWidget, PositionTable):
        wdg = cls(2)
        qtbot.addWidget(wdg)
        table = wdg.table()
        expected = combo_height + int(table.showGrid())
        assert {table.rowHeight(row) for row in range(2)} == {expected}


def test_wheel_does_not_change_z_fields(qtbot: QtBot) -> None:
    wdg = ZPlanWidget()
    qtbot.addWidget(wdg)
    wdg.show()
    step = wdg.step.value()
    event = QWheelEvent(
        QPointF(5, 5),
        QPointF(5, 5),
        QPoint(0, 0),
        QPoint(0, 120),
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
        Qt.ScrollPhase.NoScrollPhase,
        False,
    )
    QApplication.sendEvent(wdg.step, event)
    assert wdg.step.value() == step


def test_cards_fill_their_tab(qtbot: QtBot) -> None:
    wdg = MDASequenceWidget()
    qtbot.addWidget(wdg)
    wdg.resize(600, 800)
    wdg.show()
    for editor in (wdg.z_plan, wdg.grid_plan, wdg.af_axis):
        wdg.tab_wdg.setCurrentWidget(editor)
        qtbot.waitExposed(editor)
        card = editor.parentWidget()
        viewport = card.parentWidget()
        assert card.height() == viewport.height()
        # the editor stays at the top of its card
        assert editor.height() < card.height()


def _xy_indexes(wdg: PositionTable, row: int = 0) -> tuple[QModelIndex, QModelIndex]:
    table = wdg.table()
    index = table.model().index
    return index(row, table.indexOf(wdg.X)), index(row, table.indexOf(wdg.Y))


def test_position_table_edits_through_delegate(qtbot: QtBot) -> None:
    wdg = PositionTable()
    qtbot.addWidget(wdg)
    wdg.show()
    wdg.setValue([useq.Position(x=1.234, y=2, z=3)])
    table = wdg.table()
    x, _ = _xy_indexes(wdg)
    # no cell widgets: an editor exists only while a cell is edited
    assert not table.viewport().findChildren(TableDoubleSpinBox)
    changed = Mock()
    wdg.valueChanged.connect(changed)

    # one click edits a coordinate, as its spin box did
    click_cell(qtbot, table, 0, x.column())
    editor = table.indexWidget(x)
    assert isinstance(editor, TableDoubleSpinBox)
    # closing the editor unchanged keeps the value, not rounded to its decimals
    qtbot.keyClick(editor, Qt.Key.Key_Return)
    qtbot.waitUntil(lambda: table.indexWidget(x) is None)
    assert wdg.value()[0].x == 1.234
    changed.assert_not_called()

    click_cell(qtbot, table, 0, x.column())
    editor = table.indexWidget(x)
    editor.lineEdit().setText("5.5")  # typed: keyboard tracking is off
    qtbot.keyClick(editor, Qt.Key.Key_Return)
    qtbot.waitUntil(lambda: table.indexWidget(x) is None)
    assert wdg.value()[0].x == 5.5
    changed.assert_called_once()


def test_position_table_xy_locked_by_absolute_grids(qtbot: QtBot) -> None:
    wdg = PositionTable()
    qtbot.addWidget(wdg)
    grid = useq.GridFromEdges(top=0, bottom=10, left=0, right=10, fov_width=5)
    sub_seq = useq.MDASequence(grid_plan=grid)
    wdg.setValue([useq.Position(x=1, y=2), useq.Position(sequence=sub_seq)])
    model = wdg.table().model()

    def xy_enabled(row: int) -> bool:
        return all(
            bool(i.flags() & Qt.ItemFlag.ItemIsEnabled) for i in _xy_indexes(wdg, row)
        )

    # a sub-sequence's absolute grid sets the X/Y of its row only
    assert xy_enabled(0)
    assert not xy_enabled(1)
    assert model.data(_xy_indexes(wdg, 1)[0], Qt.ItemDataRole.ToolTipRole)
    # a global one, of every row
    wdg.setXYEnabled(False)
    assert not xy_enabled(0)
    wdg.setXYEnabled(True)
    assert xy_enabled(0)
    assert not xy_enabled(1)
