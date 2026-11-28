from __future__ import annotations

import json
import warnings
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, cast

import useq
from qtpy.QtCore import QModelIndex, QPersistentModelIndex, QRect, Qt, Signal
from qtpy.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QHBoxLayout,
    QPushButton,
    QVBoxLayout,
    QWidget,
)
from superqt.iconify import QIconifyIcon
from superqt.utils import signals_blocked

from pymmcore_widgets._util import use_combo_row_height

from ._column_info import ColumnInfo, FloatColumn, TextColumn
from ._data_table import DataTableWidget
from ._record_model import ColumnDelegate, RecordTableModel, RecordTableView, _column

if TYPE_CHECKING:
    from collections.abc import Sequence
    from typing import Any

    from ._record_model import Button, Index, Record

OK_CANCEL = QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
NULL_SEQUENCE = useq.MDASequence()
MAX = 9999999
CLEAR_BTN_SPACING = 4
CLEAR_BTN_WIDTH = 24
SUB_SEQ_GRID_TOOLTIP = "X/Y defined by the absolute grid in the sub-sequence."
GLOBAL_GRID_TOOLTIP = "X/Y defined by the global absolute grid plan."
AF_PER_POS_TOOLTIP = (
    "If checked, the user can set a different Hardware Autofocus Offset for each "
    "Position in the table."
)


class _MDAPopup(QDialog):
    def __init__(
        self,
        value: useq.MDASequence | None = None,
        parent: QWidget | None = None,
    ) -> None:
        from pymmcore_widgets.mda._core_mda import CoreMDATabs

        from ._mda_sequence import MDATabs

        super().__init__(parent)

        # make the same type of MDA tab widget that we are currently inside of (if
        # possible): tabs, even inside a container presenting them otherwise
        tab_type: type[MDATabs] = MDATabs
        wdg = self.parent()
        while wdg is not None:
            if isinstance(wdg, MDATabs):
                tab_type = CoreMDATabs if isinstance(wdg, CoreMDATabs) else type(wdg)
                break
            wdg = wdg.parent()

        # create a new MDA tab widget without the stage positions tab
        self.mda_tabs = tab_type(self)
        self.mda_tabs.removeTab(self.mda_tabs.indexOf(self.mda_tabs.stage_positions))

        # use the parent's channel groups if possible, but only for non-core-connected
        # channel tables. Core-connected tables manage their own channel groups.
        par = self.parent()
        while par:
            if isinstance(par, MDATabs):
                # Only set channel groups if the channel table is not core-connected
                # Core-connected tables have _mmc attribute and manage their own groups
                if not hasattr(self.mda_tabs.channels, "_mmc"):
                    self.mda_tabs.channels.setChannelGroups(
                        par.channels.channelGroups()
                    )
                break
            par = par.parent()

        # set the value if provided
        if value:
            self.mda_tabs.setValue(value)

        # create ok and cancel buttons
        self._btns = QDialogButtonBox(OK_CANCEL)
        self._btns.accepted.connect(self.accept)
        self._btns.rejected.connect(self.reject)

        # create layout
        layout = QVBoxLayout(self)
        layout.addWidget(self.mda_tabs)
        layout.addWidget(self._btns)


@dataclass(frozen=True)
class SubSeqColumn(ColumnInfo):
    """Column of a position's sub-sequence, edited in a pop-up."""

    data_type: type = useq.MDASequence


def _has_sub_sequence(seq: useq.MDASequence | None) -> bool:
    # an empty sub-sequence (useq.MDASequence()) is treated as none
    return bool(seq and seq != NULL_SEQUENCE)


class PositionTableModel(RecordTableModel):
    """The positions: an absolute grid plan, of a row or global, sets X/Y."""

    def __init__(self, columns: Sequence[ColumnInfo], rows: int = 0) -> None:
        super().__init__(columns, rows)
        self._xy_locked = False
        # the columns that an absolute grid plan disables
        self.xy_keys = {PositionTable.X.key, PositionTable.Y.key}

    def setXYLocked(self, locked: bool) -> None:
        """Disable X/Y in every row, as a global absolute grid plan sets them."""
        self._xy_locked = locked
        self._all_changed()

    def data(self, index: Index, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if role == Qt.ItemDataRole.ToolTipRole and (tip := self._xy_tooltip(index)):
            return tip
        return super().data(index, role)

    def flags(self, index: Index) -> Qt.ItemFlag:
        flags = super().flags(index)
        if self._xy_tooltip(index):
            flags &= ~Qt.ItemFlag.ItemIsEnabled
        return flags

    def _xy_tooltip(self, index: Index) -> str:
        """Return why a grid plan sets the X/Y at `index`, or `""`."""
        if self._columns[index.column()].key not in self.xy_keys:
            return ""
        if _seq_has_absolute_grid(self._rows[index.row()].get(PositionTable.SEQ.key)):
            return SUB_SEQ_GRID_TOOLTIP
        return GLOBAL_GRID_TOOLTIP if self._xy_locked else ""


class PositionDelegate(ColumnDelegate):
    """Also paint the sub-sequence column: a button and, once set, a clear one."""

    # the row whose sub-sequence button was clicked
    editRequested = Signal(int)

    def __init__(self, view: RecordTableView) -> None:
        super().__init__(view)
        self._icons = (
            QIconifyIcon("mdi:axis"),
            QIconifyIcon("mdi:axis-arrow", color="green"),
            QIconifyIcon("mdi:close-circle", color="red"),
        )

    def fixedWidth(self, column: ColumnInfo) -> int | None:
        if not isinstance(column, SubSeqColumn):
            return super().fixedWidth(column)
        # widen for the clear button only while some row shows it
        model = self._view.model()
        rows = range(model.rowCount())
        if any(_has_sub_sequence(model.value(row, column)) for row in rows):
            return self._view.buttonWidth() + CLEAR_BTN_SPACING + CLEAR_BTN_WIDTH
        return self._view.buttonWidth()

    def buttons(self, index: QModelIndex, rect: QRect) -> list[Button]:
        if not isinstance(_column(index), SubSeqColumn):
            return super().buttons(index, rect)
        # the grid line takes a pixel from each cell, as from a ButtonColumn's
        width = self._view.buttonWidth() - int(self._view.showGrid())
        edit = QRect(rect.x(), rect.y(), width, rect.height())
        empty, configured, clear_icon = self._icons
        if not _has_sub_sequence(index.data(Qt.ItemDataRole.EditRole)):
            return [(edit, empty)]
        x = edit.right() + 1 + CLEAR_BTN_SPACING
        clear = QRect(x, rect.y(), CLEAR_BTN_WIDTH, rect.height())
        return [(edit, configured), (clear, clear_icon)]

    def buttonClicked(self, index: QModelIndex, button: int) -> None:
        if not isinstance(_column(index), SubSeqColumn):
            super().buttonClicked(index, button)
        elif button:
            index.model().setData(index, None)
        else:
            self.editRequested.emit(index.row())


class PositionTable(DataTableWidget):
    """Table to edit a list of [useq.Position](https://pymmcore-plus.github.io/useq-schema/schema/axes/#useq.Position)."""

    NAME = TextColumn(key="name", default=None, is_row_selector=True)
    X = FloatColumn(key="x", header="X [µm]", default=0.0, maximum=MAX, minimum=-MAX)
    Y = FloatColumn(key="y", header="Y [µm]", default=0.0, maximum=MAX, minimum=-MAX)
    Z = FloatColumn(key="z", header="Z [µm]", default=0.0, maximum=MAX, minimum=-MAX)
    AF = FloatColumn(key="af", header="AF", default=0.0, maximum=MAX, minimum=-MAX)
    SEQ = SubSeqColumn(key="sequence", header="Sub-Sequence", default=None)

    def __init__(self, rows: int = 0, parent: QWidget | None = None):
        super().__init__(rows, parent)
        use_combo_row_height(self._table)
        self.delegate().editRequested.connect(self.editSubSequence)

        self.include_z = QCheckBox("Include Z")
        self.include_z.setChecked(True)
        self.include_z.toggled.connect(self._on_include_z_toggled)

        self.af_per_position = QCheckBox("Set AF Offset per Position")
        self.af_per_position.setToolTip(AF_PER_POS_TOOLTIP)
        self.af_per_position.toggled.connect(self._on_af_per_position_toggled)
        self._on_af_per_position_toggled(self.af_per_position.isChecked())

        self._save_button = QPushButton("Save...")
        self._save_button.clicked.connect(self.save)
        self._load_button = QPushButton("Load...")
        self._load_button.clicked.connect(self.load)

        self._btn_row = QHBoxLayout()
        self._btn_row.setSpacing(15)
        self._btn_row.addWidget(self.include_z)
        self._btn_row.addWidget(self.af_per_position)
        self._btn_row.addStretch()
        self._btn_row.addWidget(self._save_button)
        self._btn_row.addWidget(self._load_button)

        layout = cast("QVBoxLayout", self.layout())
        layout.addLayout(self._btn_row)

    # ------------------------- Public API -------------------------

    def table(self) -> RecordTableView:
        return cast("RecordTableView", self._table)

    def delegate(self) -> PositionDelegate:
        """Return the delegate that paints the table's buttons."""
        return cast("PositionDelegate", self._table.itemDelegate())

    def value(
        self, exclude_unchecked: bool = True, exclude_hidden_cols: bool = True
    ) -> Sequence[useq.Position]:
        """Return the current value of the table as a tuple of [useq.Position](https://pymmcore-plus.github.io/useq-schema/schema/axes/#useq.Position).

        Note that `exclude_hidden_cols` has the result of:
            - excluding the Z position in each of the Positions if
              `include_z.isChecked()` is False
            - excluding the AF offset in each of the Positions if
              `af_per_position.isChecked()` is False

        Parameters
        ----------
        exclude_unchecked : bool, optional
            Exclude unchecked rows, by default True
        exclude_hidden_cols : bool, optional
            Exclude hidden columns, by default True

        Returns
        -------
        tuple[useq.Position, ...]
            A tuple of [useq.Position](https://pymmcore-plus.github.io/useq-schema/schema/axes/#useq.Position).
        """
        out: list[useq.Position] = []
        for r in self.table().iterRecords(
            exclude_unchecked=exclude_unchecked, exclude_hidden_cols=exclude_hidden_cols
        ):
            if not r.get(self.NAME.key, True):
                r.pop(self.NAME.key, None)

            if self.af_per_position.isChecked() and self.af_per_position.isEnabled():
                af_offset = r.get(self.AF.key, None)
                if af_offset is not None:
                    # get the current sub-sequence as dict or create a new one
                    sub_seq = r.get("sequence")
                    sub_seq = (
                        sub_seq.model_dump()
                        if isinstance(sub_seq, useq.MDASequence)
                        else {}
                    )
                    # add the autofocus plan to the sub-sequence
                    sub_seq["autofocus_plan"] = useq.AxesBasedAF(
                        autofocus_motor_offset=af_offset, axes=("p",)
                    )
                    # update the sub-sequence dict in the record
                    r["sequence"] = sub_seq

            # If a sub-sequence uses an absolute grid plan, x/y on the
            # position are meaningless (the grid defines them). Clear them
            # to avoid useq validation warnings.
            sub = r.get("sequence")
            if isinstance(sub, useq.MDASequence) and sub.grid_plan is not None:
                if not sub.grid_plan.is_relative:
                    r.pop("x", None)
                    r.pop("y", None)

            pos = useq.Position(**r)
            out.append(pos)

        return tuple(out)

    def setValue(self, value: Sequence[useq.Position]) -> None:  # type: ignore [override]
        """Set the current value of the table from a Sequence of [useq.Position](https://pymmcore-plus.github.io/useq-schema/schema/axes/#useq.Position).

        Parameters
        ----------
        value : Sequence[useq.Position]
            A Sequence of [useq.Position](https://pymmcore-plus.github.io/useq-schema/schema/axes/#useq.Position).
        """
        _values = []
        _use_af = False
        value = [useq.Position.model_validate(v) for v in value]

        n_pos_with_z = sum(1 for v in value if v.z is not None)
        if (_include_z := n_pos_with_z > 0) and n_pos_with_z < len(value):
            warnings.warn(
                "Only some positions have a z-position set. Z will be included, "
                "but missing z-positions will be set to 0.",
                stacklevel=2,
            )

        for v in value:
            _af = {}
            if v.sequence is not None and v.sequence.autofocus_plan is not None:
                # set sub-sequence to None if empty or we simply exclude the af plan
                sub_seq: useq.MDASequence | None = useq.MDASequence(
                    **v.sequence.model_dump(exclude={"autofocus_plan"})
                )
                if sub_seq == NULL_SEQUENCE:
                    sub_seq = None

                # get autofocus plan device name and offset
                _af_offset = v.sequence.autofocus_plan.autofocus_motor_offset

                # set the autofocus offset that will be added to the table
                _af = {self.AF.key: _af_offset}

                # remopve autofocus plan from sub-sequence
                v = v.replace(sequence=sub_seq)

                _use_af = True

            # the sub-sequence as is: model_dump would make it a dict
            seq = v.sequence
            _values.append({**v.model_dump(exclude_unset=True), **_af, "sequence": seq})
        self._set_records(_values, _include_z, _use_af)

    def editSubSequence(self, row: int) -> None:
        """Edit the sub-sequence of the position at `row` in a pop-up."""
        table = self.table()
        index = QPersistentModelIndex(table.model().index(row, table.indexOf(self.SEQ)))
        dialog = _MDAPopup(index.data(Qt.ItemDataRole.EditRole), table)
        if dialog.exec() and index.isValid():
            table.model().setData(index, dialog.mda_tabs.value())

    def save(self, file: str | Path | None = None) -> None:
        """Save the current positions to a JSON file."""
        if not isinstance(file, (str, Path)):
            file, _ = QFileDialog.getSaveFileName(
                self, "Save MDASequence and filename.", "", "json(*.json)"
            )
            if not file:
                return  # pragma: no cover

        dest = Path(file)
        if not dest.suffix:
            dest = dest.with_suffix(".json")

        if dest.suffix != ".json":  # pragma: no cover
            raise ValueError(f"Invalid file extension: {dest.suffix!r}, expected .json")

        # doing it this way because model_json_dump knows how to serialize everything.
        inner = ",\n".join([x.model_dump_json() for x in self.value()])
        dest.write_text(f"[\n{inner}\n]\n")

    def load(self, file: str | Path | None = None) -> None:
        """Load positions from a JSON file and set the table value."""
        if not isinstance(file, (str, Path)):
            file, _ = QFileDialog.getOpenFileName(
                self, "Select an MDAsequence file.", "", "json(*.json)"
            )
            if not file:
                return  # pragma: no cover

        src = Path(file)
        if not src.is_file():  # pragma: no cover
            raise FileNotFoundError(f"File not found: {src}")

        try:
            data = json.loads(src.read_text())
            self.setValue([useq.Position(**d) for d in data])
        except Exception as e:  # pragma: no cover
            raise ValueError(f"Failed to load MDASequence file: {src}") from e

    def setXYEnabled(self, enabled: bool) -> None:
        """Disable or enable X/Y columns for all rows (e.g. global absolute grid)."""
        cast("PositionTableModel", self.table().model()).setXYLocked(not enabled)

    # ------------------------- Private API -------------------------

    def _create_table(self, rows: int) -> RecordTableView:
        model = PositionTableModel(self.COLUMNS, rows)
        return RecordTableView(model, self, PositionDelegate)

    def _set_records(
        self, records: Sequence[Record], include_z: bool, use_af: bool
    ) -> None:
        super().setValue(records)
        with signals_blocked(self):
            self.include_z.setChecked(include_z)
            self.af_per_position.setChecked(use_af)

    def _on_include_z_toggled(self, checked: bool) -> None:
        z_col = self.table().indexOf(self.Z)
        self.table().setColumnHidden(z_col, not checked)
        self.valueChanged.emit()

    def _on_af_per_position_toggled(self, checked: bool) -> None:
        af_col = self.table().indexOf(self.AF)
        self.table().setColumnHidden(af_col, not checked)
        self.valueChanged.emit()


def _seq_has_absolute_grid(seq: useq.MDASequence | None) -> bool:
    """Return True if the sequence has an absolute grid plan."""
    return bool(seq and seq.grid_plan and not seq.grid_plan.is_relative)
