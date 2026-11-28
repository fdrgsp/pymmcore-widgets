from __future__ import annotations

from typing import TYPE_CHECKING

import useq

from pymmcore_widgets import CollapsibleMDAWidget, MDAWidget
from pymmcore_widgets.mda._collapsible_mda import CollapsibleCoreMDATabs
from pymmcore_widgets.useq_widgets._mda_sequence import AF_DISABLED_TOOLTIP
from pymmcore_widgets.useq_widgets._positions import _MDAPopup

if TYPE_CHECKING:
    from pytestqt.qtbot import QtBot

MDA = useq.MDASequence(
    time_plan=useq.TIntervalLoops(interval=0.01, loops=2),
    stage_positions=[
        useq.AbsolutePosition(
            x=0,
            y=1,
            z=2,
            name="P1",
            sequence=useq.MDASequence(
                autofocus_plan=useq.AxesBasedAF(
                    autofocus_motor_offset=25.0, axes=("p",)
                )
            ),
        ),
        useq.Position(x=42, y=0, z=3),
    ],
    channels=[
        {"config": "DAPI", "exposure": 1, "acquire_every": 2, "z_offset": 1.5},
        {"config": "FITC", "exposure": 2},
    ],
    z_plan=useq.ZRangeAround(range=1, step=0.3),
    grid_plan=useq.GridRowsColumns(rows=2, columns=1),
    axis_order="tpgzc",
    keep_shutter_open_across=("z",),
)


def test_collapsible_is_mda_widget(qtbot: QtBot) -> None:
    wdg = CollapsibleMDAWidget()
    qtbot.addWidget(wdg)
    tabs = wdg.tab_wdg
    assert isinstance(wdg, MDAWidget)
    assert isinstance(tabs, CollapsibleCoreMDATabs)
    # the axes, then Autofocus and Saving
    assert [s.title for s in tabs.sections] == [
        "Channels",
        "Positions",
        "Z Stack",
        "Time",
        "Grid",
        "Autofocus",
        "Saving",
    ]
    assert tabs.tabBar().isHidden()
    assert tabs.autofocus_section.isAncestorOf(wdg.af_axis)
    assert tabs.saving_section.isAncestorOf(wdg.save_info)
    # the settings that always apply are not a section
    assert not tabs.isAncestorOf(wdg._settings_box)


def test_collapsible_sections_expand(qtbot: QtBot) -> None:
    wdg = CollapsibleMDAWidget()
    qtbot.addWidget(wdg)
    wdg.show()
    section = wdg.tab_wdg.section("z")
    assert not section.expanded
    assert not wdg.z_plan.isVisible()

    section.toggle()
    assert wdg.z_plan.isVisible()
    # expanding does not use the axis, and unchecking collapses it
    assert not wdg.tab_wdg.isChecked(wdg.z_plan)
    section.set_checked(True)
    section.set_checked(False)
    assert not section.expanded


def test_saving_section(qtbot: QtBot) -> None:
    wdg = CollapsibleMDAWidget()
    qtbot.addWidget(wdg)
    section = wdg.tab_wdg.saving_section
    assert section.summary == "Off"

    section.set_checked(True)
    assert wdg.save_info.isChecked()
    save = {"save_dir": "/tmp/data", "save_name": "exp.ome.tiff", "should_save": True}
    wdg.save_info.setValue(save)
    assert section.summary == "exp.ome.tiff · data"
    wdg.save_info.setChecked(False)
    assert not section.checked


def test_autofocus_section_switches_autofocus(qtbot: QtBot) -> None:
    wdg = CollapsibleMDAWidget()
    qtbot.addWidget(wdg)
    section, af = wdg.tab_wdg.autofocus_section, wdg.af_axis
    assert section.summary == "Off"

    section.set_checked(True)
    assert af.isChecked()
    assert section.summary == "On · No axis"
    af.use_af_p.setChecked(True)
    af.use_af_t.setChecked(True)
    assert section.summary == "On · p, t"
    af.setChecked(False)
    assert not section.checked
    assert section.summary == "Off"

    # disabling the editors during a run keeps the summary, like the other sections
    af.setChecked(True)
    wdg._enable_widgets(False)
    assert section.summary == "On · p, t"
    wdg._enable_widgets(True)
    assert section.summary == "On · p, t"

    # where autofocus cannot be used, e.g. with absolute Z, the checkbox says why
    wdg.setValue(useq.MDASequence(z_plan=useq.ZTopBottom(top=1, bottom=0, step=1)))
    assert not section.checkbox.isEnabled()
    assert section.checkbox.toolTip() == AF_DISABLED_TOOLTIP


def test_collapsible_value_parity_with_mda_widget(qtbot: QtBot) -> None:
    """The collapsible presentation must build the identical sequence."""
    ref = MDAWidget()
    qtbot.addWidget(ref)
    wdg = CollapsibleMDAWidget()
    qtbot.addWidget(wdg)

    ref.setValue(MDA)
    wdg.setValue(MDA)

    collapsible_value = wdg.value()
    reference_value = ref.value()
    assert collapsible_value.replace(metadata={}) == reference_value.replace(
        metadata={}
    )
    # per-axis inclusion mirrors the reference
    for axis in "cpgzt":
        assert wdg.tab_wdg.isAxisUsed(axis) == ref.tab_wdg.isAxisUsed(axis)
    # per-position autofocus offset preserved
    restored = wdg.value().stage_positions
    assert restored[0].sequence is not None
    assert restored[0].sequence.autofocus_plan is not None
    assert restored[0].sequence.autofocus_plan.autofocus_motor_offset == 25.0


def test_unchecked_axis_summaries_only_show_off(qtbot: QtBot) -> None:
    wdg = CollapsibleMDAWidget()
    qtbot.addWidget(wdg)
    wdg.setValue(MDA)

    for axis in "cpgzt":
        section = wdg.tab_wdg.section(axis)
        wdg.tab_wdg.setChecked(axis, False)
        assert section.summary == "Off"

        # Refreshing after editor values change must not expose inactive details.
        wdg.tab_wdg.refresh_summaries()
        assert section.summary == "Off"

        wdg.tab_wdg.setChecked(axis, True)
        assert section.summary.startswith("On · ")


def test_collapsible_disables_editors_during_run(qtbot: QtBot) -> None:
    wdg = CollapsibleMDAWidget()
    qtbot.addWidget(wdg)
    tabs = wdg.tab_wdg
    # every axis and Saving start off: turn them on, so disabling them is visible
    wdg.save_info.setChecked(True)
    for axis in "cpgzt":
        tabs.setChecked(axis, True)

    wdg._enable_widgets(False)
    for axis, widget in {
        "c": wdg.channels,
        "p": wdg.stage_positions,
        "g": wdg.grid_plan,
        "z": wdg.z_plan,
        "t": wdg.time_plan,
    }.items():
        section = tabs.section(axis)
        assert section.checkbox is not None
        assert not section.checkbox.isEnabled()
        assert not widget.isEnabled()
    assert not wdg._settings_box.isEnabled()
    assert not wdg.save_info.isEnabled()
    assert not wdg._save_button.isEnabled()
    assert not wdg._load_button.isEnabled()

    wdg._enable_widgets(True)
    assert wdg.channels.isEnabled()
    assert wdg._settings_box.isEnabled()
    assert wdg.save_info.isEnabled()
    assert wdg._save_button.isEnabled()
    assert wdg._load_button.isEnabled()


def test_collapsible_run_preserves_axis_order(qtbot: QtBot) -> None:
    """Running an acquisition must not silently change the axis order combo.

    Disabling the editors at sequenceStarted (_enable_tabs) disables the
    whole Positions widget, which used to be misread by
    CoreConnectedPositionTable.eventFilter as its "HAF Offset"
    checkbox itself losing its enabled state -- toggling that checkbox off and
    repopulating (and thus resetting) the axis-order combo as a side effect.
    """
    wdg = CollapsibleMDAWidget()
    qtbot.addWidget(wdg)
    wdg.setValue(MDA)

    combo = wdg.axis_order
    before = combo.currentText()
    assert before == "tpgzc"

    with qtbot.waitSignal(wdg._mmc.mda.events.sequenceFinished):
        wdg.control_btns.run_btn.click()

    assert combo.currentText() == before
    wdg.control_btns._disconnect()
    wdg._disconnect()


def test_collapsible_runs_acquisition(qtbot: QtBot) -> None:
    wdg = CollapsibleMDAWidget()
    qtbot.addWidget(wdg)
    wdg.setValue(MDA)

    with qtbot.waitSignal(wdg._mmc.mda.events.sequenceFinished):
        wdg.control_btns.run_btn.click()

    assert wdg.control_btns.run_btn.isEnabled()
    wdg.control_btns._disconnect()
    wdg._disconnect()


def test_collapsible_table_editors_keep_min_height(qtbot: QtBot) -> None:
    """Row-based editors must not collapse to a single row when several sections
    are expanded together."""
    wdg = CollapsibleMDAWidget()
    qtbot.addWidget(wdg)
    for editor in (wdg.channels, wdg.stage_positions, wdg.time_plan):
        table = editor.table()
        # tall enough for the header + a few rows
        assert table.minimumHeight() >= 3 * table.verticalHeader().defaultSectionSize()


def test_collapsible_sub_sequence_popup(qtbot: QtBot) -> None:
    """A position's sub-sequence is edited in tabs, without the positions."""
    wdg = CollapsibleMDAWidget()
    qtbot.addWidget(wdg)
    popup = _MDAPopup(parent=wdg.stage_positions)
    qtbot.addWidget(popup)
    tabs = popup.mda_tabs
    assert not isinstance(tabs, CollapsibleCoreMDATabs)
    assert tabs.indexOf(tabs.stage_positions) == -1
    assert tabs.indexOf(tabs.z_plan) >= 0
