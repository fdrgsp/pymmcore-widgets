from __future__ import annotations

import errno
import logging
import time
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from threading import Lock
from typing import TYPE_CHECKING, cast

import numpy as np
import psutil
import useq
from pymmcore_plus import CMMCorePlus, Keyword
from qtpy.QtCore import (
    QEvent,
    QObject,
    QPoint,
    QSignalBlocker,
    QSize,
    Qt,
    QThread,
    QTimer,
    Signal,
    Slot,
)
from qtpy.QtGui import QAction, QActionGroup, QColor, QIcon, QPalette
from qtpy.QtWidgets import (
    QDoubleSpinBox,
    QFormLayout,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMenu,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QToolBar,
    QToolButton,
    QVBoxLayout,
    QWidget,
    QWidgetAction,
)
from superqt import QEnumComboBox, QIconifyIcon, QLabeledRangeSlider
from useq import OrderMode

from pymmcore_widgets._util import (
    DEFAULT_OVERLAP,
    FovChangeObserver,
    memory_limit_defaults,
)
from pymmcore_widgets.control._q_stage_controller import QStageMoveAccumulator
from pymmcore_widgets.control._rois.roi_manager import GRAY, SceneROIManager

from ._mda_positions import MAX_GRID_POINTS, positions_to_xy
from ._overview import GUI_BATCH_ITEMS, GUI_BATCH_SECONDS, MAX_OVERVIEW_BYTES
from ._stage_position_marker import FovMarks, StagePositionMarker
from ._stage_viewer import StageViewer

if TYPE_CHECKING:
    from collections.abc import Hashable, Iterable
    from typing import Any

    from qtpy.QtGui import QCloseEvent, QHideEvent, QKeyEvent, QShowEvent
    from vispy.app.canvas import MouseEvent

    from pymmcore_widgets.control._rois.roi_model import ROI

    from ._stage_viewer import Tile

logger = logging.getLogger(__name__)

STAGE_POLL_INTERVAL_MS = 100
STAGE_POS_TOLERANCE_UM_SQ = 0.01  # 0.1 µm squared

# Coalesce streaming updates to about 30 fps, keeping the newest per location.
REDRAW_INTERVAL_MS = 33  # ~30 fps

# Spatial tolerance for reusing a tile when the stage returns to a location.
SNAP_DEDUP_FOV_FRACTION = 0.01

# Recheck free system RAM before adding each new location, regardless of budget.
LOW_SYSTEM_MEMORY_FLOOR_MB = 512.0

MDA_POSITION_COLOR = "#FFD600"
MDA_POSITION_SIZE_PX = 7
MDA_HIGHLIGHT_COLOR = "#FF00FF"
MDA_HIGHLIGHT_SIZE_PX = 9
# FOVs smaller than this on screen are drawn as dots instead of their outline
MDA_OUTLINE_MIN_PX = 12
# Corners of each FOV edge, in half widths/heights, for a "segments" Line.
_FOV_EDGES = np.array(
    [(-1, -1), (1, -1), (1, -1), (1, 1), (1, 1), (-1, 1), (-1, 1), (-1, -1)]
)
# readable on the black map, like the stage-position label
MDA_WARNING_COLOR = QColor(255, 90, 90)
_GL_OUT_OF_MEMORY = 0x0505


def _is_allocation_error(exc: BaseException) -> bool:
    """Return whether ``exc`` specifically reports exhausted memory."""
    if isinstance(exc, MemoryError):
        return True
    if isinstance(exc, OSError) and exc.errno == errno.ENOMEM:
        return True
    if isinstance(exc, RuntimeError):
        # VisPy's OpenGL debug wrapper exposes the final GL error as ``err``.
        # Some backends only preserve its name in the exception text.
        return getattr(exc, "err", None) == _GL_OUT_OF_MEMORY or (
            "out of memory" in str(exc).lower()
        )
    return False


class _LatestFrameRelay(QObject):
    """Keep only the newest MDA frame per map location before GUI dispatch.

    ``submit`` runs in the acquisition thread under a lock, avoiding an image per
    queued Qt event. One lightweight notification wakes the GUI; keeping it armed
    between drains also limits wake-ups to the redraw cadence.
    """

    framesPending = Signal()
    capacityExceeded = Signal()

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._lock = Lock()
        self._pending: dict[Hashable, tuple[np.ndarray, useq.MDAEvent]] = {}
        self._notification_pending = False
        self._enabled = False
        self._max_bytes = 512 * 1024**2
        self._nbytes = 0
        self._capacity_notified = False

    @Slot(object, object, dict)
    def submit(
        self,
        image: np.ndarray,
        event: useq.MDAEvent,
        _metadata: dict[str, Any],
    ) -> None:
        """Store ``image`` and request one GUI drain when none is outstanding."""
        if event.index.get("cam"):
            return  # a Multi Camera maps its first camera, as a snap does
        notify = False
        rejected = False
        key = self._event_key(event)
        with self._lock:
            if not self._enabled:
                return
            previous = self._pending.get(key)
            size = self._nbytes + image.nbytes
            if previous is not None:
                size -= previous[0].nbytes
            if size > self._max_bytes:
                rejected = not self._capacity_notified
                self._capacity_notified = True
            else:
                # Snapshot while the acquisition callback owns a stable frame.
                # Camera engines may recycle the source as soon as we return.
                owned = np.array(image, copy=True)
                owned.flags.writeable = False
                self._pending.pop(key, None)
                self._pending[key] = (owned, event)
                self._nbytes = size
                if not self._notification_pending:
                    self._notification_pending = True
                    notify = True
        if rejected:
            self.capacityExceeded.emit()
        elif notify:
            self.framesPending.emit()

    def set_limit(self, nbytes: int) -> None:
        """Set the admission budget; existing spatial updates are never evicted."""
        with self._lock:
            self._max_bytes = max(0, nbytes)
            self._capacity_notified = False

    def nbytes(self) -> int:
        with self._lock:
            return self._nbytes

    def set_enabled(self, enabled: bool) -> None:
        """Enable collection, discarding retained frames when disabled."""
        with self._lock:
            self._enabled = enabled
            if not enabled:
                self._pending.clear()
                self._nbytes = 0
                self._notification_pending = False
                self._capacity_notified = False

    def take_or_disarm(
        self, limit: int | None = None
    ) -> tuple[tuple[np.ndarray, useq.MDAEvent], ...]:
        """Take a batch, or atomically allow the next frame to notify the GUI."""
        with self._lock:
            if self._pending:
                count = len(self._pending) if limit is None else limit
                batch = []
                for _ in range(min(count, len(self._pending))):
                    key = next(iter(self._pending))
                    frame = self._pending.pop(key)
                    self._nbytes -= frame[0].nbytes
                    batch.append(frame)
                return tuple(batch)
            self._notification_pending = False
            return ()

    def take_and_disarm(self) -> tuple[tuple[np.ndarray, useq.MDAEvent], ...]:
        """Take all pending frames and allow a future frame to notify again."""
        with self._lock:
            batch = tuple(self._pending.values())
            self._pending.clear()
            self._nbytes = 0
            self._notification_pending = False
            return batch

    @staticmethod
    def _event_key(event: useq.MDAEvent) -> Hashable:
        """Return a cheap, hardware-free key suitable for worker-thread use."""
        p_idx = event.index.get("p")
        g_idx = event.index.get("g")
        if (seq := event.sequence) is not None and (
            p_idx is not None or g_idx is not None
        ):
            return (seq.uid, p_idx, g_idx)
        return ("xy", event.x_pos, event.y_pos)


class _StagePoller(QThread):
    """Background thread that polls the XY stage position."""

    positionChanged = Signal(float, float)

    def __init__(self, mmc: CMMCorePlus, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._mmc = mmc

    def run(self) -> None:
        """Poll the stage position.

        If the stage position has changed by more than the tolerance since the last
        poll, emit the positionChanged signal with the new stage position.
        """
        last: tuple[float, float] | None = None
        was_erroring = False
        while not self.isInterruptionRequested():
            if self._mmc.getXYStageDevice():
                try:
                    x, y = self._mmc.getXYPosition()
                except Exception:
                    # Keep polling after transient failures; log once per streak.
                    if not was_erroring:
                        logger.exception("Failed to poll XY stage position")
                        was_erroring = True
                else:
                    was_erroring = False
                    if (
                        last is None
                        or (x - last[0]) ** 2 + (y - last[1]) ** 2
                        >= STAGE_POS_TOLERANCE_UM_SQ
                    ):
                        last = (x, y)
                        self.positionChanged.emit(x, y)
            self.msleep(STAGE_POLL_INTERVAL_MS)

    def stop(self) -> None:
        self.requestInterruption()
        self.wait()


# this might belong in _stage_position_marker.py
class PositionIndicator(StrEnum):
    """Way in which the stage position is indicated."""

    RECTANGLE = "FOV Rectangle"
    CENTER = "FOV Center"
    BOTH = "Both"

    def __str__(self) -> str:
        return self.value

    @property
    def show_rect(self) -> bool:
        """Whether to show the rectangle."""
        return self in (self.RECTANGLE, self.BOTH)

    @property
    def show_marker(self) -> bool:
        """Whether to show the marker."""
        return self in (self.CENTER, self.BOTH)


class StageExplorer(QWidget):
    """A stage positions explorer widget.

    This widget provides a visual representation of the stage positions. The user can
    interact with the stage positions by panning and zooming the view. The user can also
    move the stage to a specific position (and, optionally, snap an image) by
    double-clicking on the view.

    Parameters
    ----------
    parent : QWidget | None
        Optional parent widget, by default None.
    mmcore : CMMCorePlus | None
        Optional [`CMMCorePlus`][pymmcore_plus.CMMCorePlus] micromanager core.
        By default, None. If not specified, the widget will use the active
        (or create a new)
        [`CMMCorePlus.instance`][pymmcore_plus.core._mmcore_plus.CMMCorePlus.instance].

    Properties
    ----------
    auto_zoom_to_fit : bool
        A boolean property that controls whether to automatically "zoom to fit"
        the view when a new image is added to the scene or when the position of the
        stage marker (if enabled) is out of view. By default, False.
    snap_on_double_click : bool
        A boolean property that controls whether to snap an image when the user
        double-clicks on the view. By default, True.
    poll_stage_position : bool
        A boolean property that controls whether to poll the stage position.
        If True, the widget will poll the stage position and display a rectangle
        around the current stage position. By default, True if devices are loaded.
    show_mda_positions : bool
        A boolean property that controls whether to mark on the map the positions
        given to `set_mda_positions` (e.g. an MDA position table). By default, True.
    max_map_memory_mb : float
        Ceiling on the memory held by the map's images, in MB. New locations are
        not added past it. By default, a fraction of the available system memory.
    """

    sendToMDARequested = Signal(list, bool)
    """Emitted as (positions, replace) by "Send to MDA": the `useq.Position` of
    each Explorer ROI, and whether they should replace the existing positions."""

    def __init__(
        self, parent: QWidget | None = None, mmcore: CMMCorePlus | None = None
    ):
        super().__init__(parent)
        self.setWindowTitle("Stage Explorer")

        self._mmc = mmcore or CMMCorePlus.instance()

        self._stage_controller: QStageMoveAccumulator | None = None
        self._set_stage_controller()

        self._stage_viewer = StageViewer(self)
        self._stage_viewer.setCursor(Qt.CursorShape.CrossCursor)
        self.roi_manager = SceneROIManager(self._stage_viewer.canvas)

        self._our_mda_running: bool = False
        self._position_indicator: PositionIndicator = PositionIndicator.RECTANGLE

        # properties
        self._auto_zoom_to_fit: bool = False
        self._snap_on_double_click: bool = True
        self._poll_stage_position: bool = self._has_devices()
        self._show_mda_positions: bool = True
        self._max_map_memory_mb: float = memory_limit_defaults()[2] * 1000.0

        # --- map tiles -----------------------------------------------------
        # One tile per *location*, not per frame. MDA position indices
        # are cached to spatially matched tile keys for the active sequence;
        # snaps use the same spatial matching directly.
        self._tiles: dict[Hashable, Tile] = {}
        self._tile_centers: dict[Hashable, tuple[float, float]] = {}
        self._map_memory_bytes = 0
        self._next_snap_id: int = 0
        self._mda_tile_keys: dict[Hashable, Hashable] = {}
        # The camera and pixel type last used for the map, and its images' format.
        self._camera_state = ("", "")
        self._map_format = (0, 0)
        # Frames waiting to be put on the map, newest-per-location wins.
        self._pending_tiles: dict[Hashable, tuple[np.ndarray, float, float]] = {}
        # Throttle per location so a fresh location is displayed immediately.
        self._tile_last_applied: dict[Hashable, float] = {}
        self._redraw_timer = QTimer(self)
        self._redraw_timer.setInterval(REDRAW_INTERVAL_MS)
        self._redraw_timer.timeout.connect(self._flush_pending_tiles)
        self._frame_relay = _LatestFrameRelay(self)
        self._frame_relay.framesPending.connect(self._on_frames_pending)
        self._frame_relay.capacityExceeded.connect(self._on_relay_capacity_exceeded)
        self._set_processing_limits()
        self._frame_relay_timer = QTimer(self)
        self._frame_relay_timer.setSingleShot(True)
        self._frame_relay_timer.setInterval(REDRAW_INTERVAL_MS)
        self._frame_relay_timer.timeout.connect(self._on_frames_pending)
        self._map_memory_exceeded: bool = False
        # Whether the poller was running when hideEvent last paused it, so
        # showEvent knows whether to restart it (see hideEvent/showEvent).
        self._was_polling_before_hide: bool = False

        # background thread for polling stage position
        self._stage_poller = _StagePoller(self._mmc)
        self._stage_poller.positionChanged.connect(self._on_stage_position_polled)

        # marker for stage position (created when a camera is available)
        self._stage_pos_marker: StagePositionMarker | None = None
        self._create_stage_pos_marker()

        # MDA positions, and the ones to highlight (e.g. selected in the table),
        # above them. Expanded to points only while shown; see set_mda_positions.
        self._mda_positions: Iterable[useq.Position] | useq.WellPlatePlan = ()
        self._mda_positions_stale: bool = False
        self._n_oversized_grids: int = 0
        self._half_img_shift = np.eye(4)
        scene = self._stage_viewer.view.scene
        # above the tiles, below the stage marker
        self._mda_marks = FovMarks(
            scene, MDA_POSITION_COLOR, MDA_POSITION_SIZE_PX, order=0
        )
        self._mda_highlight = FovMarks(
            scene, MDA_HIGHLIGHT_COLOR, MDA_HIGHLIGHT_SIZE_PX, order=0.5
        )
        scene.transform.changed.connect(self._update_mda_pos_style)

        # --- cached parameters for efficient affine calculations ---
        self._affine_state = AffineState(self._mmc)

        # toolbar and actions
        self._toolbar = tb = StageExplorerToolbar()
        # (also add the actions from the ROI manager)
        self._toolbar.insertActions(
            tb.roi_settings_action, self.roi_manager.mode_actions.actions()
        )
        self._stage_pos_label = _CornerLabel(self._stage_viewer)
        # opposite the stage position: MDA grids too big to mark on the map
        self._mda_warning_label = _CornerLabel(
            self._stage_viewer,
            left=True,
            color=MDA_WARNING_COLOR,
            avoid=self._stage_pos_label,
        )
        self._mda_warning_label.hide()

        # connect actions to methods
        tb.clear_action.triggered.connect(self._on_clear_action)
        tb.zoom_to_fit_action.triggered.connect(self._on_zoom_to_fit_action)
        tb.auto_zoom_to_fit_action.triggered.connect(self._on_auto_zoom_to_fit_action)
        tb.snap_action.triggered.connect(self._on_snap_action)
        tb.poll_stage_action.triggered.connect(self._on_poll_stage_action)
        tb.show_mda_positions_action.triggered.connect(
            self._on_show_mda_positions_action
        )
        tb.show_grid_action.triggered.connect(self._on_show_grid_action)
        tb.delete_rois_action.triggered.connect(self.roi_manager.clear)
        tb.delete_roi_action.triggered.connect(self.roi_manager.delete_selected_rois)
        self.roi_manager.roiContextMenuRequested.connect(self._on_roi_context_menu)
        tb.scan_action.triggered.connect(self._on_scan_action)
        tb.stop_scan_action.triggered.connect(self._on_stop_scan_action)
        tb.send_to_mda_action.triggered.connect(self._on_send_to_mda)
        tb.marker_mode_action_group.triggered.connect(self._update_marker_mode)
        tb.scan_menu.valueChanged.connect(self._on_scan_options_changed)
        self._on_scan_options_changed(tb.scan_menu.value())
        tb.map_memory_menu.valueChanged.connect(self._on_map_memory_limit_changed)
        tb.map_memory_menu.set_value(self._max_map_memory_mb / 1000)

        self._contrast_slider = ContrastSlider(self)
        self._contrast_slider.setVisible(False)
        self._contrast_slider.valueChanged.connect(self._on_contrast_slider_changed)

        self._memory_banner = _MapMemoryBanner(self)
        self._memory_banner.clearRequested.connect(self._on_clear_action)
        self._memory_banner.setVisible(False)

        # main layout
        main_layout = QVBoxLayout(self)
        main_layout.setSpacing(0)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.addWidget(self._toolbar, 0)
        main_layout.addWidget(self._memory_banner, 0)
        main_layout.addWidget(self._stage_viewer, 1)
        main_layout.addWidget(self._contrast_slider, 0)

        # connections core events
        self._mmc.events.systemConfigurationLoaded.connect(self._on_sys_config_loaded)
        self._mmc.events.imageSnapped.connect(self._on_image_snapped)
        mda_events = self._mmc.mda.events
        if isinstance(mda_events, QObject):
            # The callback executes in the acquisition thread and only swaps
            # protected Python references. Its lightweight framesPending signal
            # is the sole event queued back to the GUI thread.
            cast("Any", mda_events.frameReady).connect(
                self._frame_relay.submit, Qt.ConnectionType.DirectConnection
            )
        else:
            # Psygnal callbacks are synchronous in the emitting thread, which
            # provides the same pre-GUI-queue behavior without a Qt connection
            # type argument.
            mda_events.frameReady.connect(self._frame_relay.submit)
        mda_events.sequenceFinished.connect(self._on_sequence_finished)
        self._fov_observer = FovChangeObserver(
            self._mmc, self._refresh_fov, self, affine=True
        )
        self._mmc.events.propertyChanged.connect(self._on_property_changed)

        # connections vispy events
        self._stage_viewer.canvas.events.mouse_double_click.connect(
            self._on_mouse_double_click
        )

        # initial setup
        self._check_map_format()
        self._on_roi_changed()
        self._toolbar.snap_action.setChecked(self._snap_on_double_click)
        self._toolbar.show_mda_positions_action.setChecked(self._show_mda_positions)
        self._update_actions_enabled()
        if self._poll_stage_position:
            self._toolbar.poll_stage_action.trigger()
        self._sync_stage_pos_marker()
        self.zoom_to_fit()

    def closeEvent(self, a0: QCloseEvent | None) -> None:
        self._frame_relay.set_enabled(False)
        self._frame_relay_timer.stop()
        self._stop_poller()
        self._stage_viewer.shutdown()
        super().closeEvent(a0)

    def hideEvent(self, a0: QHideEvent | None) -> None:
        """Pause polling and frame delivery while hidden."""
        super().hideEvent(a0)
        self._frame_relay.set_enabled(False)
        self._frame_relay_timer.stop()
        self._was_polling_before_hide = self._stage_poller.isRunning()
        self._stop_poller()

    def showEvent(self, a0: QShowEvent | None) -> None:
        """Resume polling paused by hideEvent and refresh the stale marker."""
        super().showEvent(a0)
        self._frame_relay.set_enabled(True)
        if self._was_polling_before_hide and self._mmc.getXYStageDevice():
            self._stage_poller.start()
            self._sync_stage_pos_marker()
        self._was_polling_before_hide = False

    def __del__(self) -> None:
        self._stop_poller()

    def _stop_poller(self) -> None:
        try:
            if self._stage_poller.isRunning():
                self._stage_poller.stop()
        except RuntimeError:  # pragma: no cover
            pass

    # -----------------------------PUBLIC METHODS-------------------------------------

    def toolBar(self) -> StageExplorerToolbar:
        """Return the toolbar of the widget."""
        return self._toolbar

    @property
    def auto_zoom_to_fit(self) -> bool:
        """Whether to automatically zoom to fit the full scene in the view.

        When True, the view will automatically zoom to fit the full scene
        when a new image is added or when the stage position marker moves
        out of view.
        """
        return self._auto_zoom_to_fit

    @auto_zoom_to_fit.setter
    def auto_zoom_to_fit(self, value: bool) -> None:
        self._auto_zoom_to_fit = value
        self._toolbar.auto_zoom_to_fit_action.setChecked(value)
        if value:
            self.zoom_to_fit()

    @property
    def snap_on_double_click(self) -> bool:
        """Whether to snap an image on double click.

        When True, the widget will snap an image when the user double-clicks
        on the view, after the stage has moved to the clicked position.
        """
        return self._snap_on_double_click

    @snap_on_double_click.setter
    def snap_on_double_click(self, value: bool) -> None:
        self._snap_on_double_click = value
        self._toolbar.snap_action.setChecked(value)

    @property
    def poll_stage_position(self) -> bool:
        """Whether to continually show the current stage position."""
        return self._poll_stage_position

    @poll_stage_position.setter
    def poll_stage_position(self, value: bool) -> None:
        """Set the poll stage position property."""
        self._poll_stage_position = value
        self._toolbar.poll_stage_action.setChecked(value)
        self._on_poll_stage_action(value)

    @property
    def show_mda_positions(self) -> bool:
        """Whether to mark the positions given to `set_mda_positions` on the map."""
        return self._show_mda_positions

    @show_mda_positions.setter
    def show_mda_positions(self, value: bool) -> None:
        self._toolbar.show_mda_positions_action.setChecked(value)
        self._on_show_mda_positions_action(value)

    def set_mda_positions(
        self, positions: Iterable[useq.Position] | useq.WellPlatePlan | None
    ) -> None:
        """Set the MDA positions to mark on the map (see `show_mda_positions`).

        Pass the value of an MDA position table, e.g. connect
        `MDAWidget.stage_positions.valueChanged` to call this with
        `MDAWidget.stage_positions.value()`. Every field of view is marked,
        including those of a plate plan or of a position's sub-sequence grid.
        """
        self._mda_positions = () if positions is None else positions
        self._mda_positions_stale = True
        if self._show_mda_positions:
            self._refresh_mda_pos_markers()

    def set_highlighted_mda_positions(
        self, positions: Iterable[useq.Position] | None
    ) -> None:
        """Highlight these MDA positions on the map, e.g. those selected in the table.

        Like `set_mda_positions`, a position's sub-sequence grid is expanded.
        """
        self._mda_highlight.set_xy(positions_to_xy(positions or ()).xy)
        if self._show_mda_positions:
            self._show_mda_marks(self._mda_highlight)

    def add_image(
        self, image: np.ndarray, stage_x_um: float, stage_y_um: float
    ) -> None:
        """Add or refresh an image at the given stage position in microns."""
        self._queue_tile(
            self._snap_tile_key(stage_x_um, stage_y_um), image, stage_x_um, stage_y_um
        )

    def zoom_to_fit(self, *, margin: float = 0.05) -> None:
        """Zoom to fit the images, the stage position marker and the MDA positions."""
        markers = (self._stage_pos_marker, *self._mda_marks.visuals)
        self._stage_viewer.zoom_to_fit(
            margin=margin,
            include=[m for m in markers if m is not None and m.parent is not None],
        )

    # -----------------------------PRIVATE METHODS------------------------------------

    def _has_devices(self) -> bool:
        """Return True if devices (beyond the core) are loaded."""
        return len(self._mmc.getLoadedDevices()) > 1

    def _update_actions_enabled(self) -> None:
        """Enable/disable toolbar actions based on loaded devices."""
        has_devices = self._has_devices()
        tb = self._toolbar
        tb.snap_action.setEnabled(has_devices)
        tb.poll_stage_action.setEnabled(has_devices)
        tb.scan_action.setEnabled(has_devices)
        tb.delete_rois_action.setEnabled(has_devices)
        tb.delete_roi_action.setEnabled(has_devices)
        tb.roi_settings_action.setEnabled(has_devices)
        tb.stop_scan_action.setEnabled(True)
        for action in self.roi_manager.mode_actions.actions():
            action.setEnabled(has_devices)

    # ACTIONS ----------------------------------------------------------------------

    @Slot()
    def _on_clear_action(self) -> None:
        """Clear the scene and hide the contrast slider."""
        self._frame_relay.take_and_disarm()
        self._frame_relay_timer.stop()
        self._stage_viewer.clear()
        self._tiles.clear()
        self._tile_centers.clear()
        self._map_memory_bytes = 0
        self._mda_tile_keys.clear()
        self._pending_tiles.clear()
        self._tile_last_applied.clear()
        self._redraw_timer.stop()
        self._map_memory_exceeded = False
        self._memory_banner.setVisible(False)
        self._contrast_slider.reset_data_range()
        self._contrast_slider.setVisible(False)

    def _on_roi_changed(self) -> None:
        """Update the ROI manager when a new ROI is set."""
        img_w = self._mmc.getImageWidth()
        img_h = self._mmc.getImageHeight()
        if not img_w or not img_h:
            return
        self._image_bit_depth = self._mmc.getImageBitDepth()
        px = self._mmc.getPixelSizeUm()
        self.roi_manager.update_fovs((img_w * px, img_h * px))

        # by default, vispy add the images from the bottom-left corner. We need to
        # translate by -w/2 and -h/2 so the position corresponds to the center of the
        # images. In addition, this makes sure the rotation (if any) is applied around
        # the center of the image.
        self._half_img_shift = np.eye(4)
        self._half_img_shift[0:2, 3] = (-img_w / 2, -img_h / 2)

        if self._stage_pos_marker is not None:
            self._stage_pos_marker.set_rect_size(img_w, img_h)
        if self._show_mda_positions:
            self._refresh_mda_pos_markers()

    @Slot(bool)
    def _on_snap_action(self, checked: bool) -> None:
        """Update the stage viewer settings based on the state of the action."""
        self.snap_on_double_click = checked

    @Slot(bool)
    def _on_zoom_to_fit_action(self, checked: bool) -> None:
        """Set the zoom to fit property based on the state of the action."""
        self._auto_zoom_to_fit = False
        self.zoom_to_fit()

    @Slot(bool)
    def _on_auto_zoom_to_fit_action(self, checked: bool) -> None:
        """Set the auto zoom to fit property based on the state of the action."""
        self._auto_zoom_to_fit = checked
        if checked:
            self.zoom_to_fit()

    @Slot()
    def _update_marker_mode(self) -> None:
        """Update the poll mode and show/hide the required stage position marker.

        Usually, the sender will be the action_group on the PositionIndicatorMenu.
        """
        sender = self.sender()
        if self._stage_pos_marker is None:
            return
        if isinstance(sender, QActionGroup) and (action := sender.checkedAction()):
            pi = PositionIndicator(action.text())
            self._position_indicator = pi
            self._stage_pos_marker.set_rect_visible(pi.show_rect)
            self._stage_pos_marker.set_marker_visible(pi.show_marker)

    @Slot(tuple)
    def _on_contrast_slider_changed(self, value: tuple[float, float]) -> None:
        """Apply the contrast slider values to all images."""
        self._stage_viewer.set_clims(value)

    @Slot()
    def _on_scan_action(self) -> None:
        """Scan the selected ROI."""
        if not (active_rois := self.roi_manager.selected_rois()):
            return
        active_roi = active_rois[0]

        overlap, mode = self._toolbar.scan_menu.value()
        if plan := active_roi.create_grid_plan(*self._fov_w_h(), overlap, mode):
            seq = useq.MDASequence(grid_plan=plan)
            if not self._mmc.mda.is_running():
                self._our_mda_running = True
                self._mmc.run_mda(seq)

    @Slot()
    def _on_stop_scan_action(self) -> None:
        """Cancel the running scan, or stop the stage if no scan is running."""
        if self._mmc.mda.is_running():
            self._mmc.mda.cancel()
        elif xy_dev := self._mmc.getXYStageDevice():
            self._mmc.stop(xy_dev)

    @Slot()
    def _on_sequence_finished(self) -> None:
        """Reset scan state when the MDA sequence finishes."""
        self._our_mda_running = False
        # Start draining both throttles; large tails continue in bounded ticks.
        self._on_frames_pending()
        self._flush_pending_tiles()
        self._mda_tile_keys.clear()

    @Slot(object)
    def _on_scan_options_changed(self, value: tuple[float, OrderMode]) -> None:
        """Update scan settings on the ROI manager so visuals refresh."""
        overlap, mode = value
        self.roi_manager.set_scan_options(overlap, mode)

    @Slot(float)
    def _on_map_memory_limit_changed(self, gigabytes: float) -> None:
        """Apply a new limit chosen from the toolbar's `MapMemoryMenu`."""
        self.max_map_memory_mb = gigabytes * 1000.0

    @Slot()
    def _on_send_to_mda(self) -> None:
        """Send every Explorer ROI to an MDA position table."""
        self._send_to_mda(self.roi_manager.all_rois())

    @Slot(object, QPoint)
    def _on_roi_context_menu(self, roi: ROI, global_pos: QPoint) -> None:
        """Show the ROI settings for `roi`, with an entry to send it to the MDA."""
        tb = self._toolbar
        if not tb.roi_settings_action.isEnabled():
            return
        self.roi_manager.select_roi(roi)
        menu = tb.scan_menu
        menu.send_roi_action.setEnabled(tb.send_to_mda_action.isEnabled())
        menu.send_roi_action.setVisible(True)
        try:
            chosen = menu.exec(global_pos)
        finally:
            menu.send_roi_action.setVisible(False)
        if chosen is menu.send_roi_action:
            self._send_to_mda([roi])

    def _send_to_mda(self, rois: Iterable[ROI]) -> None:
        """Send `rois` to an MDA position table, replacing or adding to it."""
        fov_w, fov_h = self._fov_w_h()
        z_pos = self._mmc.getZPosition() if self._mmc.getFocusDevice() else None
        manager = self.roi_manager
        positions = [
            roi.create_useq_position(
                fov_w,
                fov_h,
                z_pos=z_pos,
                overlap=manager.scan_overlap,
                mode=manager.scan_mode,
            )
            for roi in rois
        ]
        if not positions:
            return

        msg = QMessageBox(self)
        msg.setWindowTitle("Send to MDA")
        msg.setText("Replace existing stage positions or add to them?")
        replace_btn = msg.addButton("Replace", QMessageBox.ButtonRole.AcceptRole)
        add_btn = msg.addButton("Add", QMessageBox.ButtonRole.AcceptRole)
        msg.addButton("Cancel", QMessageBox.ButtonRole.RejectRole)
        msg.exec()

        clicked = msg.clickedButton()
        if clicked is replace_btn:
            self.sendToMDARequested.emit(positions, True)
        elif clicked is add_btn:
            self.sendToMDARequested.emit(positions, False)

    def keyPressEvent(self, a0: QKeyEvent | None) -> None:
        if a0 is None:
            return
        if a0.key() == Qt.Key.Key_Escape:
            if self._our_mda_running:
                self._mmc.mda.cancel()
        super().keyPressEvent(a0)

    # CORE ------------------------------------------------------------------------

    def _fov_w_h(self) -> tuple[float, float]:
        """Return the field of view width and height."""
        width, height = -2 * self._half_img_shift[:2, 3]
        px = self._affine_state.pixel_size_um
        return width * px, height * px

    def _on_sys_config_loaded(self) -> None:
        """Clear the scene and reinitialize when the system configuration is loaded."""
        self._on_clear_action()
        self._check_map_format()
        self._set_stage_controller()
        self._affine_state.refresh()

        self._create_stage_pos_marker()
        self._on_roi_changed()
        self._update_actions_enabled()

        # start/stop the poller based on whether an XY stage is available
        has_xy = bool(self._mmc.getXYStageDevice())
        if has_xy and not self._stage_poller.isRunning():
            self._toolbar.poll_stage_action.setChecked(True)
            self._on_poll_stage_action(True)
            self._sync_stage_pos_marker()
            self.zoom_to_fit()
        elif not has_xy and self._stage_poller.isRunning():
            self._toolbar.poll_stage_action.setChecked(False)
            self._on_poll_stage_action(False)

    def _create_stage_pos_marker(self) -> None:
        """(Re)create the stage position marker if a camera is available."""
        w, h = self._mmc.getImageWidth(), self._mmc.getImageHeight()
        if not w or not h:
            return
        if self._stage_pos_marker is not None:
            self._stage_pos_marker.parent = None
        self._stage_pos_marker = StagePositionMarker(
            parent=self._stage_viewer.view.scene,
            rect_width=w,
            rect_height=h,
            marker_symbol_size=min(w, h) / 10,
            show_rect=self._position_indicator.show_rect,
            show_marker_symbol=self._position_indicator.show_marker,
        )
        self._stage_pos_marker.visible = False

    def _set_stage_controller(self) -> None:
        self._stage_controller = None
        if xy_dev := self._mmc.getXYStageDevice():
            self._stage_controller = QStageMoveAccumulator.for_device(xy_dev, self._mmc)

    def _on_property_changed(self, device: str, prop: str, _value: object) -> None:
        # (not the field of view, but the format and bit depth of the images)
        if prop == Keyword.PixelType and device == self._mmc.getCameraDevice():
            self._fov_observer.request()

    def _refresh_fov(self) -> None:
        self._check_map_format()
        self.refreshPixelGeometry()

    def refreshPixelGeometry(self) -> None:
        """Refresh camera geometry after camera or pixel-calibration changes."""
        self._affine_state.refresh()
        self._on_roi_changed()
        self._sync_stage_pos_marker()

    def _check_map_format(self) -> None:
        """Clear the map, if the user agrees, before it mixes pixel formats.

        Tiles of another format (e.g. RGB and 16-bit) cannot share the contrast
        and the overview. Declining sets the camera, or its pixel type, back.
        """
        camera, fmt = self._mmc.getCameraDevice(), _pixel_format(self._mmc)
        if not any(fmt):
            return
        if self._tiles and fmt != self._map_format:
            previous, pixel_type = self._camera_state
            if camera != previous:
                setting: tuple[str, str, str] = (
                    Keyword.CoreDevice,
                    Keyword.CoreCamera,
                    previous,
                )
            else:
                setting = (camera, Keyword.PixelType, pixel_type)
            # (without a pixel type to set back, the map can only be cleared)
            if all(setting):
                answer = QMessageBox.question(
                    self,
                    "Clear the Stage Explorer map?",
                    f"{camera!r} takes {_format_name(fmt)} images, which cannot be "
                    f"shown with the map's {_format_name(self._map_format)} images."
                    f"\n\nClear the map? Otherwise, {setting[0]}-{setting[1]} is set "
                    f"back to {setting[2]!r}.",
                )
                if answer != QMessageBox.StandardButton.Yes:
                    self._mmc.setProperty(*setting)
                    return
            self._on_clear_action()
        self._map_format = fmt
        self._camera_state = (camera, _pixel_type(self._mmc, camera))

    def _on_mouse_double_click(self, event: MouseEvent) -> None:
        """Move the stage to the clicked position."""
        if not self._mmc.getXYStageDevice() or self._stage_controller is None:
            return
        if self.roi_manager.mode == "create-poly":
            return

        x, y, _, _ = self._stage_viewer.view.camera.transform.imap(event.pos)
        self._stage_controller.move_absolute((x, y))
        self._stage_controller.snap_on_finish = self._snap_on_double_click
        self._stage_pos_label.setText(f"X: {x:.2f} µm  Y: {y:.2f} µm")

    @Slot()
    def _on_image_snapped(self) -> None:
        """Add the snapped image to the scene."""
        # mmc.events.imageSnapped fires for *any* snap in the app, not just
        # ones from this widget -- skip the scene redraw while hidden (closed
        # dock, or a background tab) since nothing can see it anyway.
        if not self.isVisible() or self._mmc.mda.is_running():
            return
        # get the snapped image
        img = self._mmc.getImage()
        # get the current stage position -- a transient stage error here must
        # not drop the already-captured image, so log and skip placing it
        # rather than propagating (see _StagePoller.run for the same fault).
        try:
            x, y = self._mmc.getXYPosition()
        except Exception:
            logger.exception("Failed to read XY stage position for snapped image")
            return
        self._add_image_and_update_widget(img, x, y)

    @Slot(object, object)
    def _on_frame_ready(
        self,
        image: np.ndarray,
        event: useq.MDAEvent,
        *,
        already_coalesced: bool = False,
    ) -> None:
        """Place one MDA frame, optionally bypassing the tile redraw throttle.

        The core's ``frameReady`` signal is connected to ``_frame_relay`` rather
        than this slot directly.
        """
        # frameReady fires for *any* running MDA, not just one started from
        # this widget -- skip the scene redraw while hidden, same as
        # _on_image_snapped above.
        if not self.isVisible():
            return
        # Only the spatial axes take part in the key: a z-stack or a
        # multi-channel event images the same place on the map, so the last
        # one to arrive is what the map shows.
        x = event.x_pos if event.x_pos is not None else self._mmc.getXPosition()
        y = event.y_pos if event.y_pos is not None else self._mmc.getYPosition()
        self._add_image_and_update_widget(
            image,
            x,
            y,
            key=self._mda_tile_key(event, x, y),
            throttle=not already_coalesced,
        )

    @Slot()
    def _on_relay_capacity_exceeded(self) -> None:
        self._set_memory_exceeded(True)

    @Slot()
    def _on_frames_pending(self) -> None:
        """Drain a bounded batch, keeping other spatial updates in the relay."""
        started = time.monotonic()
        for _ in range(GUI_BATCH_ITEMS):
            batch = self._frame_relay.take_or_disarm(limit=1)
            if not batch:
                return
            self._deliver_frame_batch(batch)
            if time.monotonic() - started >= GUI_BATCH_SECONDS:
                break
        self._frame_relay_timer.start()

    def _deliver_frame_batch(
        self, batch: tuple[tuple[np.ndarray, useq.MDAEvent], ...]
    ) -> None:
        """Apply a bounded batch supplied by the relay on the GUI thread."""
        for image, event in batch:
            self._on_frame_ready(image, event, already_coalesced=True)

    # STAGE POSITION MARKER -----------------------------------------------------

    @Slot(bool)
    def _on_poll_stage_action(self, checked: bool) -> None:
        """Set the poll stage position property based on the state of the action."""
        if self._stage_pos_marker is not None:
            self._stage_pos_marker.visible = checked
        self._poll_stage_position = checked
        if checked and self._mmc.getXYStageDevice():
            self._stage_poller.start()
        else:
            self._stop_poller()

    @Slot(bool)
    def _on_show_grid_action(self, checked: bool) -> None:
        """Set the show grid property based on the state of the action."""
        self._stage_viewer.set_grid_visible(checked)

    @Slot(bool)
    def _on_show_mda_positions_action(self, checked: bool) -> None:
        self._show_mda_positions = checked
        if checked:
            self._refresh_mda_pos_markers()
            if self._auto_zoom_to_fit:
                self.zoom_to_fit()
        else:
            for marks in (self._mda_marks, self._mda_highlight):
                marks.attach(False)
            self._mda_warning_label.hide()

    def _refresh_mda_pos_markers(self) -> None:
        """Show the MDA positions, re-expanding them only if they changed."""
        if self._mda_positions_stale:
            self._mda_positions_stale = False
            xy, self._n_oversized_grids = positions_to_xy(self._mda_positions)
            self._mda_marks.set_xy(xy)
        for marks in (self._mda_marks, self._mda_highlight):
            self._show_mda_marks(marks)
        self._update_mda_pos_style()
        self._update_mda_warning()

    def _show_mda_marks(self, marks: FovMarks) -> None:
        """Outline `marks` with the camera FOV (rotation and flips included)."""
        half_size = -self._half_img_shift[:2, 3]  # camera pixels
        edges = (_FOV_EDGES * half_size) @ self._affine_state.system_affine[:2, :2].T
        marks.set_edges(edges)
        marks.attach(True)

    def _update_mda_pos_style(self, _event: object = None) -> None:
        """Outline the MDA FOVs if big enough on screen, else dot them."""
        world_per_px = self._stage_viewer._world_per_screen_px()
        fov_px = min(self._fov_w_h()) / world_per_px if world_per_px else 0
        outlined = fov_px >= MDA_OUTLINE_MIN_PX * self._stage_viewer.canvas.pixel_scale
        for marks in (self._mda_marks, self._mda_highlight):
            marks.set_outlined(outlined)

    def _update_mda_warning(self) -> None:
        """Say how many MDA grids are left off the map for having too many FOVs."""
        if not (n := self._n_oversized_grids):
            self._mda_warning_label.hide()
            return
        grids = "1 MDA grid has" if n == 1 else f"{n} MDA grids have"
        self._mda_warning_label.setText(
            f"{grids} more than {MAX_GRID_POINTS:,} FOVs: not shown"
        )
        self._mda_warning_label.show()

    def _update_stage_pos_marker(self, stage_x: float, stage_y: float) -> None:
        """Update the marker position and the stage-position label."""
        self._stage_pos_label.setText(f"X: {stage_x:.2f} µm  Y: {stage_y:.2f} µm")
        if self._stage_pos_marker is not None:
            matrix = self._affine_state.system_affine_translated(stage_x, stage_y)
            self._stage_pos_marker.apply_transform(matrix.T)

    def _sync_stage_pos_marker(self) -> None:
        """Synchronously move the marker to the current stage position.

        Read before zoom_to_fit rather than waiting for a queued poller update.
        """
        if self._stage_pos_marker is None or not self._mmc.getXYStageDevice():
            return
        try:
            x, y = self._mmc.getXYPosition()
        except Exception:
            logger.exception("Failed to read initial XY stage position")
            return
        self._update_stage_pos_marker(x, y)

    @Slot(float, float)
    def _on_stage_position_polled(self, stage_x: float, stage_y: float) -> None:
        """Update the marker and label, zooming out if the marker left the view."""
        self._update_stage_pos_marker(stage_x, stage_y)
        if self._auto_zoom_to_fit and not self._is_visual_within_view(stage_x, stage_y):
            self.zoom_to_fit()

    # IMAGES -----------------------------------------------------------------------

    def _add_image_and_update_widget(
        self,
        image: np.ndarray,
        stage_x_um: float,
        stage_y_um: float,
        key: Hashable | None = None,
        *,
        throttle: bool = True,
    ) -> None:
        """Add the image to the scene and update position label and view.

        (called by _on_image_snapped and _on_frame_ready).
        """
        if key is None:
            key = self._snap_tile_key(stage_x_um, stage_y_um)
        self._queue_tile(key, image, stage_x_um, stage_y_um, throttle=throttle)

        if not self._poll_stage_position:
            self._stage_pos_label.setText(
                f"X: {stage_x_um:.2f} µm  Y: {stage_y_um:.2f} µm"
            )
        if self._auto_zoom_to_fit and not self._is_visual_within_view(
            stage_x_um, stage_y_um
        ):
            self.zoom_to_fit()

    # MAP TILES ---------------------------------------------------------------

    def _mda_tile_key(self, event: useq.MDAEvent, x: float, y: float) -> Hashable:
        """Identify the map location an MDA frame belongs to.

        A sequence's position/grid index is cached after its first spatial
        match, keeping repeated timepoints O(1). The first frame at a location
        is matched against the existing map, so a new acquisition at the same
        physical position refreshes the existing tile instead of creating one
        merely because its sequence UUID changed.
        """
        if (seq := event.sequence) is not None and (
            event.index.get("p") is not None or event.index.get("g") is not None
        ):
            event_key = (seq.uid, event.index.get("p"), event.index.get("g"))
            if (tile_key := self._mda_tile_keys.get(event_key)) is not None:
                return tile_key
            tile_key = self._snap_tile_key(x, y)
            self._mda_tile_keys[event_key] = tile_key
            return tile_key
        return self._snap_tile_key(x, y)

    def _snap_tile_key(self, x: float, y: float) -> Hashable:
        """Find the existing tile at (x, y), or mint a key for a new one.

        Used where no position index is available (snaps). Nearest-match
        within a tolerance rather than quantizing coordinates into buckets:
        two images a fraction of a micron apart must never land in different
        buckets just because they straddle a cell boundary.
        """
        fov_w, fov_h = self._fov_w_h()
        tol = min(fov_w, fov_h) * SNAP_DEDUP_FOV_FRACTION
        if tol > 0:
            tol_sq = tol * tol
            best: Hashable | None = None
            best_sq = tol_sq
            for key, (cx, cy) in self._tile_centers.items():
                dist_sq = (x - cx) ** 2 + (y - cy) ** 2
                if dist_sq <= best_sq:
                    best, best_sq = key, dist_sq
            if best is not None:
                return best
        self._next_snap_id += 1
        return ("snap", self._next_snap_id)

    def _queue_tile(
        self,
        key: Hashable,
        image: np.ndarray,
        x: float,
        y: float,
        *,
        throttle: bool = True,
    ) -> None:
        """Apply a frame for `key`, or buffer it if `key` was just updated.

        Per-location leading-edge throttle: a location that hasn't been
        touched in the last REDRAW_INTERVAL_MS is updated right away; one
        being hit faster than that (a fast timelapse revisiting the same
        stage position) has its updates coalesced into the next tick instead.
        Frames from the relay are already limited to one batch per interval:
        they skip the throttle, or the two would combine into ~15 fps.
        """
        now = time.monotonic()
        last = self._tile_last_applied.get(key)
        if throttle and last is not None and (now - last) * 1000 < REDRAW_INTERVAL_MS:
            owned = np.array(image, copy=True)
            owned.flags.writeable = False
            self._pending_tiles.pop(key, None)
            self._pending_tiles[key] = (owned, x, y)
            if not self._redraw_timer.isActive():
                self._redraw_timer.start()
            return
        self._pending_tiles.pop(key, None)
        self._apply_tile(key, image, x, y)
        self._tile_last_applied[key] = now

    def _flush_pending_tiles(self) -> None:
        """Push a bounded number of buffered frames into the scene."""
        if not self._pending_tiles:
            self._redraw_timer.stop()
            return
        started = time.monotonic()
        for _ in range(min(GUI_BATCH_ITEMS, len(self._pending_tiles))):
            key = next(iter(self._pending_tiles))
            image, x, y = self._pending_tiles.pop(key)
            self._apply_tile(key, image, x, y)
            self._tile_last_applied[key] = time.monotonic()
            if time.monotonic() - started >= GUI_BATCH_SECONDS:
                break

    def _apply_tile(self, key: Hashable, image: np.ndarray, x: float, y: float) -> None:
        """Create or refresh the map tile for one location.

        Only tiles in view hold a texture, at about screen resolution, so the
        map's memory is that of its arrays.
        """
        matrix = (
            self._affine_state.system_affine_translated(x, y) @ self._half_img_shift
        )
        if (tile := self._tiles.get(key)) is not None:
            self._map_memory_bytes += image.nbytes - tile.data.nbytes
            self._stage_viewer.update_image(tile, image, transform=matrix)
        else:
            system_low = self._system_memory_low(image.nbytes)
            if system_low or self._would_exceed_memory(image.nbytes):
                # Refuse the *new* location only. Nothing already on the map
                # is discarded, and existing locations keep updating, so this
                # is fully recoverable by clearing the map.
                self._set_memory_exceeded(True, system_low=system_low)
                return
            try:
                tile = self._stage_viewer.add_image(image, transform=matrix)
            except Exception as exc:
                if not _is_allocation_error(exc):
                    raise
                # GPU memory can run out independently of the system RAM checks.
                logger.exception("Failed to add stage-map tile at (%.1f, %.1f)", x, y)
                self._set_memory_exceeded(True, system_low=True)
                return
            self._tiles[key] = tile
            self._map_memory_bytes += image.nbytes
            self._set_memory_exceeded(False)
        self._tile_centers[key] = (x, y)
        self._update_contrast_range(image)

    def _update_contrast_range(self, image: np.ndarray) -> None:
        if not self._contrast_slider.isVisible():
            self._contrast_slider.setVisible(True)
            self._contrast_slider.set_maximum(2**self._image_bit_depth - 1)
        self._contrast_slider.update_data_range(np.min(image), np.max(image))

    # MAP MEMORY ---------------------------------------------------------------

    def _set_processing_limits(self) -> None:
        limit = int(self._max_map_memory_mb * 1e6)
        self._frame_relay.set_limit(limit if limit > 0 else 512 * 1024**2)
        # Allow for CPU chunks, GUI snapshots, and textures.
        self._stage_viewer._overview_limit = min(
            MAX_OVERVIEW_BYTES, limit // 3 if limit > 0 else MAX_OVERVIEW_BYTES
        )

    @property
    def max_map_memory_mb(self) -> float:
        """Ceiling on the memory held by the map, in MB."""
        return self._max_map_memory_mb

    @max_map_memory_mb.setter
    def max_map_memory_mb(self, value: float) -> None:
        self._max_map_memory_mb = float(value)
        self._set_processing_limits()
        # Keep the toolbar's editor in sync when the limit is set
        # programmatically (e.g. a host app computing it from system RAM)
        # rather than through the menu itself.
        self._toolbar.map_memory_menu.set_value(self._max_map_memory_mb / 1000)
        if self._map_memory_exceeded and not (
            self._would_exceed_memory(0) or self._system_memory_low(0)
        ):
            self._set_memory_exceeded(False)

    def map_memory_bytes(self) -> int:
        """Approximate memory currently held by the map's images.

        Includes the reduced overview drawn in place of the tiles when zoomed
        out (see `_overview.py`).
        """
        return (
            self._map_memory_bytes
            + self._stage_viewer.overview_nbytes()
            + self._frame_relay.nbytes()
            + sum(image.nbytes for image, _, _ in self._pending_tiles.values())
        )

    def _would_exceed_memory(self, additional: int) -> bool:
        """Whether `additional` bytes would push the map past its own limit."""
        limit = self._max_map_memory_mb * 1e6
        return limit > 0 and (self.map_memory_bytes() + additional) > limit

    def _system_memory_low(self, additional: int) -> bool:
        """Whether `additional` bytes would leave the machine dangerously low.

        Live-checked (unlike `_would_exceed_memory`'s static per-map limit)
        so it still catches memory pressure caused by something other than
        this widget -- see LOW_SYSTEM_MEMORY_FLOOR_MB.
        """
        available = psutil.virtual_memory().available
        return (available - additional) < LOW_SYSTEM_MEMORY_FLOOR_MB * 1e6

    def _set_memory_exceeded(self, exceeded: bool, *, system_low: bool = False) -> None:
        if exceeded == self._map_memory_exceeded:
            return
        self._map_memory_exceeded = exceeded
        if exceeded:
            self._memory_banner.set_state(
                len(self._tiles),
                self.map_memory_bytes() / 1e9,
                system_low=system_low,
            )
        self._memory_banner.setVisible(exceeded)

    def _is_visual_within_view(self, x: float, y: float) -> bool:
        """Whether the field of view centered at (x, y) is entirely in view."""
        rect = self._stage_viewer.view.camera.rect
        half_w, half_h = (size / 2 for size in self._fov_w_h())
        return bool(
            rect.contains(x - half_w, y - half_h)
            and rect.contains(x + half_w, y + half_h)
        )


_CLIM_SLIDER_STYLE = (
    """
QSlider::groove:horizontal {
    height: 15px;
    background: qlineargradient(
        x1:0, y1:0, x2:0, y2:1,
        stop:0 rgba(128, 128, 128, 0.25),
        stop:1 rgba(128, 128, 128, 0.1)
    );
    border-radius: 3px;
}

QSlider::handle:horizontal {
    width: 38px;
    background: #999999;
    border-radius: 3px;
}

QSlider::sub-page:horizontal {
    background: qlineargradient(
        x1:0, y1:0, x2:0, y2:1,
        stop:0 rgba(100, 100, 100, 0.25),
        stop:1 rgba(100, 100, 100, 0.1)
    );
}

QLabel { font-size: 12px; }

QRangeSlider { qproperty-barColor: qlineargradient(
        x1:0, y1:0, x2:0, y2:1,
        stop:0 rgba(100, 80, 120, 0.2),
        stop:1 rgba(100, 80, 120, 0.4)
    )}
"""
    + "SliderLabel { font-size: 10px; color: white;}"
)


# events of the label a _CornerLabel avoids that can put it in the way
_AVOID_EVENTS = (QEvent.Type.Move, QEvent.Type.Show, QEvent.Type.Hide)


class _CornerLabel(QLabel):
    """A label overlaid on a bottom corner of its parent (the black map).

    Bottom-right by default; `left=True` puts it bottom-left. A label that would
    run into `avoid` (e.g. on a narrow map) moves up to the row above it.
    """

    MARGIN = 6

    def __init__(
        self,
        parent: QWidget,
        *,
        left: bool = False,
        color: QColor | None = None,
        avoid: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._left = left
        self._avoid = avoid
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        # the map is black whatever the app's theme
        pal = self.palette()
        pal.setColor(QPalette.ColorRole.WindowText, color or QColor(220, 220, 220))
        self.setPalette(pal)
        parent.installEventFilter(self)
        if avoid is not None:
            # it resizes and moves with its own text
            avoid.installEventFilter(self)

    def setText(self, a0: str | None) -> None:
        super().setText(a0)
        self._reposition()

    def eventFilter(self, a0: QObject | None, a1: QEvent | None) -> bool:
        if a1 is None:
            return False
        if a1.type() == QEvent.Type.Resize or (
            a0 is self._avoid and a1.type() in _AVOID_EVENTS
        ):
            self._reposition()
        return False

    def _reposition(self) -> None:
        if (parent := self.parentWidget()) is None:
            return
        self.adjustSize()
        x = self.MARGIN if self._left else parent.width() - self.width() - self.MARGIN
        y = parent.height() - self.height() - self.MARGIN
        if (avoid := self._avoid) is not None and not avoid.isHidden():
            mine = self.geometry().translated(x - self.x(), y - self.y())
            if mine.intersects(avoid.geometry()):
                y = avoid.y() - self.height()
        self.move(x, y)
        self.raise_()


class _MapMemoryBanner(QWidget):
    """Offer to clear the map when new locations exceed its memory budget."""

    clearRequested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAutoFillBackground(True)
        pal = self.palette()
        pal.setColor(self.backgroundRole(), pal.color(pal.ColorRole.Highlight))
        self.setPalette(pal)

        self._label = QLabel()
        self._label.setWordWrap(True)
        clear_btn = QPushButton("Clear Map")
        clear_btn.clicked.connect(self.clearRequested)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 4, 8, 4)
        layout.addWidget(self._label, 1)
        layout.addWidget(clear_btn, 0)

    def set_state(
        self, n_tiles: int, gigabytes: float, *, system_low: bool = False
    ) -> None:
        if system_low:
            # Raising the map's own limit wouldn't help here -- the machine
            # itself, not the map's bookkeeping, is what's out of room.
            self._label.setText(
                f"Stage map paused at {n_tiles} tiles (~{gigabytes:.1f} GB) -- "
                "this machine is low on free memory, so no further locations "
                "will be added regardless of the map's own limit. Already "
                "drawn tiles keep updating; free up memory or clear the map."
            )
        else:
            self._label.setText(
                f"Stage map paused at {n_tiles} tiles (~{gigabytes:.1f} GB) -- "
                "further locations won't be added until it's cleared. Already "
                "drawn tiles keep updating."
            )


class ContrastSlider(QWidget):
    """A contrast range slider with an auto-contrast toggle button."""

    valueChanged = Signal(tuple)
    """Emitted as (min, max) floats whenever the effective clim changes."""
    autoToggled = Signal(bool)
    """Emitted when the auto-contrast button is toggled."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._auto: bool = True
        self._data_min: float = float("inf")
        self._data_max: float = float("-inf")

        self._slider = QLabeledRangeSlider(Qt.Orientation.Horizontal, self)
        # Keep the contrast control visually identical to ndv's Qt LUT slider.
        self._slider.setStyleSheet(_CLIM_SLIDER_STYLE)
        self._slider.setRange(0, 2**16 - 1)
        self._slider.setHandleLabelPosition(
            QLabeledRangeSlider.LabelPosition.LabelsOnHandle
        )
        self._slider.setEdgeLabelMode(QLabeledRangeSlider.EdgeLabelMode.NoLabel)
        self._slider.valueChanged.connect(self._on_slider_changed)

        self._auto_btn = QPushButton("Auto", self)
        self._auto_btn.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self._auto_btn.setCheckable(True)
        self._auto_btn.setChecked(True)
        self._auto_btn.toggled.connect(self._on_auto_toggled)

        layout = QHBoxLayout(self)
        layout.setSpacing(5)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self._slider, 1)
        layout.addWidget(self._auto_btn, 0)

    @property
    def auto(self) -> bool:
        """Whether auto-contrast is enabled."""
        return self._auto

    def set_maximum(self, value: int) -> None:
        """Set the slider domain maximum."""
        self._slider.setMaximum(max(1, value))

    def update_data_range(self, img_min: float, img_max: float) -> None:
        """Expand the running data range and, if auto, update the handles."""
        lo, hi = min(self._data_min, img_min), max(self._data_max, img_max)
        if (lo, hi) == (self._data_min, self._data_max):
            return
        self._data_min, self._data_max = lo, hi
        if self._auto:
            self._set_handles(self._data_min, self._data_max)
            self.valueChanged.emit((self._data_min, self._data_max))

    def reset_data_range(self) -> None:
        """Reset the running data range (e.g. after clearing the scene)."""
        self._data_min = float("inf")
        self._data_max = float("-inf")

    def _set_handles(self, lo: float, hi: float) -> None:
        with QSignalBlocker(self._slider):
            self._slider.setValue((int(lo), int(hi)))

    def _on_slider_changed(self, value: tuple[int, int]) -> None:
        if self._auto_btn.isChecked():
            self._auto_btn.setChecked(False)
        self.valueChanged.emit((float(value[0]), float(value[1])))

    def _on_auto_toggled(self, checked: bool) -> None:
        self._auto = checked
        if checked and self._data_min < self._data_max:
            self._set_handles(self._data_min, self._data_max)
            self.valueChanged.emit((self._data_min, self._data_max))
        self.autoToggled.emit(checked)


class PositionIndicatorMenu(QMenu):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.action_group = group = QActionGroup(self)
        group.setExclusive(True)
        for icon, mode in (
            (
                QIconifyIcon("ic:outline-check-box-outline-blank"),
                PositionIndicator.RECTANGLE,
            ),
            (QIconifyIcon("ic:baseline-plus"), PositionIndicator.CENTER),
            (QIconifyIcon("ic:outline-add-box"), PositionIndicator.BOTH),
        ):
            action = cast("QAction", group.addAction(icon, mode.value))
            action.setCheckable(True)
            action.setIconVisibleInMenu(True)
            if mode is PositionIndicator.RECTANGLE:
                action.setChecked(True)
        self.addActions(group.actions())


class StageExplorerToolbar(QToolBar):
    """A custom toolbar for the StageExplorer widget.

    This toolbar contains actions to control the stage explorer, such as zooming to fit,
    snapping images, and showing the current stage position.
    """

    if TYPE_CHECKING:

        def addAction(self, icon: QIcon, text: str) -> QAction: ...

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setIconSize(QSize(22, 22))
        self.setMovable(False)
        self.setContentsMargins(0, 0, 0, 0)

        self.clear_action = self.addAction(
            QIconifyIcon("mdi:close", color=GRAY),
            "Clear View",
        )
        self.zoom_to_fit_action = self.addAction(
            QIconifyIcon("mdi:fullscreen", color=GRAY),
            "Zoom to Fit",
        )
        self.auto_zoom_to_fit_action = self.addAction(
            QIcon(str(Path(__file__).parent / "auto_zoom_to_fit_icon.svg")),
            "Auto Zoom to Fit",
        )
        self.auto_zoom_to_fit_action.setCheckable(True)
        self.snap_action = self.addAction(
            QIconifyIcon("mdi:camera-outline", color=GRAY),
            "Snap on Double Click",
        )
        self.snap_action.setCheckable(True)
        self.poll_stage_action = self.addAction(
            QIconifyIcon("mdi:map-marker-outline", color=GRAY),
            "Show FOV Position",
        )
        self.poll_stage_action.setCheckable(True)
        poll_btn = cast("QToolButton", self.widgetForAction(self.poll_stage_action))

        # menu that can be shown on right-click
        menu = PositionIndicatorMenu(self)
        self.marker_mode_action_group = menu.action_group
        poll_btn.setMenu(menu)
        poll_btn.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)

        self.show_mda_positions_action = self.addAction(
            QIconifyIcon("mdi:map-marker-multiple-outline", color=GRAY),
            "Show MDA Positions",
        )
        self.show_mda_positions_action.setCheckable(True)

        self.show_grid_action = self.addAction(
            QIconifyIcon("mdi:grid", color=GRAY),
            "Show Grid",
        )
        self.show_grid_action.setCheckable(True)

        self.map_memory_action = self.addAction(
            QIconifyIcon("mdi:memory", color=GRAY),
            "Map Memory Limit",
        )
        memory_btn = cast("QToolButton", self.widgetForAction(self.map_memory_action))
        self.map_memory_menu = MapMemoryMenu(self)
        memory_btn.setMenu(self.map_memory_menu)
        # No primary action distinct from the menu, so the whole button opens it.
        memory_btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)

        self.addSeparator()
        self.roi_settings_action = self.addAction(
            QIconifyIcon("mdi:cog-outline", color=GRAY),
            "ROI Settings",
        )
        settings_btn = cast(
            "QToolButton", self.widgetForAction(self.roi_settings_action)
        )
        self.scan_menu = ScanMenu(self)
        settings_btn.setMenu(self.scan_menu)
        settings_btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.delete_roi_action = self.addAction(
            QIconifyIcon("mdi:vector-square-minus", color=GRAY),
            "Delete Selected ROI",
        )
        self.delete_rois_action = self.addAction(
            QIconifyIcon("mdi:vector-square-remove", color=GRAY),
            "Delete All ROIs",
        )
        self.addSeparator()
        self.scan_action = self.addAction(
            QIconifyIcon("mdi:selection-search", color=GRAY),
            "Scan Selected ROI",
        )
        self.send_to_mda_action = self.addAction(
            QIconifyIcon("mdi:send", color=GRAY),
            "Send to MDA",
        )
        self.stop_scan_action = self.addAction(
            QIconifyIcon("bi:sign-stop", color=GRAY),
            "Stop Scan",
        )


class ScanMenu(QMenu):
    """Menu widget that exposes scan grid options (overlap + scan order)."""

    valueChanged = Signal(object)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        opts_widget = QWidget(self)
        # A grid (not a QFormLayout) keeps the labels left-aligned on every style.
        grid = QGridLayout(opts_widget)
        grid.setContentsMargins(8, 8, 8, 8)

        self._overlap_spin = QDoubleSpinBox(opts_widget)
        self._overlap_spin.setRange(-100, 100)
        self._overlap_spin.setSuffix(" %")
        self._overlap_spin.setValue(DEFAULT_OVERLAP)

        self._mode_cbox = QEnumComboBox(self, OrderMode)
        self._mode_cbox.setCurrentEnum(OrderMode.spiral)

        labels = [QLabel("Overlap", opts_widget), QLabel("Order", opts_widget)]
        label_width = max(lbl.sizeHint().width() for lbl in labels)
        for row, (label, editor) in enumerate(
            zip(labels, (self._overlap_spin, self._mode_cbox), strict=True)
        ):
            label.setFixedWidth(label_width)
            grid.addWidget(label, row, 0, Qt.AlignmentFlag.AlignLeft)
            grid.addWidget(editor, row, 1)

        action = QWidgetAction(self)
        action.setDefaultWidget(opts_widget)
        self.addAction(action)

        # only shown when the menu opens on an ROI (see StageExplorer)
        self.addSeparator()
        self.send_roi_action = QAction(
            QIconifyIcon("mdi:send", color=GRAY), "Send to MDA", self
        )
        self.addAction(self.send_roi_action)
        # Qt hides menu icons by default on macOS.
        self.send_roi_action.setIconVisibleInMenu(True)
        self.send_roi_action.setVisible(False)

        self._overlap_spin.valueChanged.connect(self._emit)
        self._mode_cbox.currentTextChanged.connect(self._emit)

    def value(self) -> tuple[float, useq.OrderMode]:
        """Return (overlap, order_mode)."""
        return self._overlap_spin.value(), self._mode_cbox.currentEnum()

    @Slot()
    def _emit(self) -> None:
        self.valueChanged.emit(self.value())


class MapMemoryMenu(QMenu):
    """Menu widget that exposes the map's memory budget (see `max_map_memory_mb`).

    Both the spinbox's range and its initial value scale with this machine's
    real RAM (see `memory_limit_defaults`) rather than a flat, one-size-fits-
    none number.
    """

    valueChanged = Signal(float)  # GB

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        opts_widget = QWidget(self)
        form = QFormLayout(opts_widget)
        form.setContentsMargins(8, 8, 8, 8)

        minimum, maximum, default = memory_limit_defaults()
        self._limit_spin = QDoubleSpinBox(opts_widget)
        self._limit_spin.setRange(minimum, maximum)
        self._limit_spin.setDecimals(1)
        self._limit_spin.setSingleStep(0.5)
        self._limit_spin.setSuffix(" GB")
        self._limit_spin.setValue(default)
        form.addRow("Map memory limit:", self._limit_spin)

        action = QWidgetAction(self)
        action.setDefaultWidget(opts_widget)
        self.addAction(action)

        self._limit_spin.valueChanged.connect(self.valueChanged)

    def value(self) -> float:
        """Return the current limit, in GB."""
        return float(self._limit_spin.value())

    def set_value(self, gigabytes: float) -> None:
        """Set the displayed limit, in GB, without emitting `valueChanged`."""
        with QSignalBlocker(self._limit_spin):
            self._limit_spin.setValue(gigabytes)


def _pixel_format(core: CMMCorePlus) -> tuple[int, int]:
    """The current camera's bytes per pixel and number of components."""
    return core.getBytesPerPixel(), core.getNumberOfComponents()


def _pixel_type(core: CMMCorePlus, camera: str) -> str:
    """The camera's pixel type, or "" if it has no standard one to set."""
    if camera and core.hasProperty(camera, Keyword.PixelType):
        return core.getProperty(camera, Keyword.PixelType)
    return ""


def _format_name(fmt: tuple[int, int]) -> str:
    bytes_per_pixel, components = fmt
    return "RGB" if components > 1 else f"{8 * bytes_per_pixel}-bit"


# The affine MMCore stores for a pixel size preset that does not define one.
_DEFAULT_PIXEL_AFFINE = (1.0, 0.0, 0.0, 0.0, 1.0, 0.0)


@dataclass(slots=True)
class AffineState:
    """Cached state for the affine transformation of the stage viewer.

    Call refresh() to recompute the state based on the current camera settings.
    """

    mmc: CMMCorePlus
    pixel_size_um: float = field(init=False)
    pixel_size_affine: tuple[float, ...] = field(init=False)
    system_affine: np.ndarray = field(init=False)

    def __post_init__(self) -> None:
        self.refresh()

    def refresh(self) -> None:
        """Recompute everything that depends on camera settings."""
        self.pixel_size_um = self.mmc.getPixelSizeUm()
        self.pixel_size_affine = self.mmc.getPixelSizeAffine()
        self.system_affine = self._compute_system_affine()

    def system_affine_translated(self, x: float, y: float) -> np.ndarray:
        """Return the system affine matrix translated to the given (x, y) position."""
        matrix = self.system_affine.copy()
        matrix[0:2, 3] = (x, y)
        return matrix

    def _compute_system_affine(self) -> np.ndarray:
        """Map camera pixels to stage microns, as a 4x4 matrix.

        Follows Micro-Manager's convention (``XYNavigator`` in mmstudio): a
        calibrated pixel-size affine is measured on the images as the camera
        delivers them, so it already includes any mirroring and is used as is.
        Applying the camera's mirror settings on top would flip a calibrated
        system twice. Only without a calibration is the orientation guessed,
        from the pixel size and the camera's mirror settings.
        """
        tform = np.eye(4)
        if self._has_calibrated_affine():
            tform[:2, :3] = np.array(self.pixel_size_affine).reshape(2, 3)
            return tform

        # A pixel size of 0 (no preset for the current objective or resolution)
        # would make a singular matrix, which crashes as a vispy transform: fall
        # back to no scaling.
        px = self.pixel_size_um if self.pixel_size_um > 0 else 1.0
        flip_x = flip_y = False
        if cam := self.mmc.getCameraDevice():
            flip_x = self.mmc.getProperty(cam, Keyword.Transpose_MirrorX) == "1"
            flip_y = self.mmc.getProperty(cam, Keyword.Transpose_MirrorY) == "1"
        tform[0, 0] = -px if flip_x else px
        tform[1, 1] = -px if flip_y else px
        return tform

    def _has_calibrated_affine(self) -> bool:
        """Whether the current pixel size preset defines a usable affine.

        A preset without one stores MMCore's default, the identity, which
        `getPixelSizeAffine` then scales by binning and magnification -- so
        the *stored* affine is what tells the two apart, not the current one.
        """
        if not self.pixel_size_um > 0:
            return False
        try:
            preset = self.mmc.getCurrentPixelSizeConfig()
            stored = self.mmc.getPixelSizeAffineByID(preset)
        except Exception:
            return False
        if np.allclose(stored, _DEFAULT_PIXEL_AFFINE):
            return False
        # Like Micro-Manager, distrust an affine whose scale disagrees with the
        # pixel size, e.g. one left behind after the pixel size was edited.
        linear = np.array(self.pixel_size_affine).reshape(2, 3)[:, :2]
        scale = float(np.sqrt(abs(np.linalg.det(linear))))
        return abs(scale - self.pixel_size_um) <= 0.1 * self.pixel_size_um
