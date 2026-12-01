from __future__ import annotations

from threading import Thread
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from unittest.mock import MagicMock, patch

import numpy as np
import pytest
import useq
from pymmcore_plus import CMMCorePlus, Keyword
from qtpy.QtCore import QPoint, QPointF, Qt
from qtpy.QtGui import QContextMenuEvent, QMouseEvent
from qtpy.QtWidgets import QApplication, QLabel, QMessageBox, QToolButton
from vispy.app.canvas import MouseEvent

from pymmcore_widgets import _util as util_mod
from pymmcore_widgets.control._rois.roi_model import RectangleROI
from pymmcore_widgets.control._stage_explorer import (
    _stage_explorer as stage_explorer_mod,
)
from pymmcore_widgets.control._stage_explorer._mda_positions import (
    MAX_GRID_POINTS,
    positions_to_xy,
)
from pymmcore_widgets.control._stage_explorer._stage_explorer import (
    ContrastSlider,
    ScanMenu,
    StageExplorer,
)
from pymmcore_widgets.control._stage_explorer._stage_viewer import (
    MAX_SPARE_IMAGES,
    StageViewer,
    Tile,
    visual_bounds,
)

from ._utils import wait_for_stage_viewer

if TYPE_CHECKING:
    from collections.abc import Sequence

    from pytestqt.qtbot import QtBot

IMG = np.random.randint(0, 255, (100, 50), dtype=np.uint8)


def _build_transform_matrix(x: float, y: float) -> np.ndarray:
    T = np.eye(4)
    T[0, 3] += x
    T[1, 3] += y
    return T


def test_stage_viewer_add_image(qtbot: QtBot) -> None:
    stage_viewer = StageViewer()
    qtbot.addWidget(stage_viewer)
    T = _build_transform_matrix(100, 150)
    tile = stage_viewer.add_image(IMG, T.T)
    assert stage_viewer._tiles == [tile]
    stage_viewer.zoom_to_fit()
    assert tile.image is not None
    assert tuple(tile.image.transform.matrix[3, :2]) == (100, 150)


def test_stage_explorer_displays_rgb_snap_and_mda(
    qtbot: QtBot, global_mmcore: CMMCorePlus
) -> None:
    global_mmcore.setProperty("Camera", "PixelType", "32bitRGB")
    explorer = StageExplorer()
    qtbot.addWidget(explorer)
    explorer.show()
    qtbot.waitExposed(explorer)
    global_mmcore.snapImage()
    qtbot.waitUntil(lambda: len(explorer._tiles) == 1)
    image = global_mmcore.getImage()
    np.testing.assert_array_equal(explorer._stage_viewer._tiles[0].data, image)

    event = useq.MDAEvent(index={"p": 1}, x_pos=1000, y_pos=0)
    explorer._on_frame_ready(image, event)
    qtbot.waitUntil(lambda: len(explorer._tiles) == 2)
    wait_for_stage_viewer(qtbot, explorer._stage_viewer)
    np.testing.assert_array_equal(explorer._stage_viewer._tiles[1].data, image)


def test_stage_viewer_clims_cmaps(qtbot: QtBot) -> None:
    stage_viewer = StageViewer()
    qtbot.addWidget(stage_viewer)
    T = _build_transform_matrix(100, 150)
    stage_viewer.add_image(IMG, T.T)

    # just some smoke tests
    stage_viewer.set_clims((0, 1))


def test_stage_viewer_clear_scene(qtbot: QtBot) -> None:
    stage_viewer = StageViewer()
    qtbot.addWidget(stage_viewer)
    T = _build_transform_matrix(200, 50)
    stage_viewer.add_image(IMG, T.T)
    stage_viewer.zoom_to_fit()
    assert stage_viewer._tile_layer.children
    stage_viewer.clear()
    assert not stage_viewer._tiles
    assert not stage_viewer._tile_layer.children


def test_stage_viewer_reset_view(qtbot: QtBot) -> None:
    stage_viewer = StageViewer()
    qtbot.addWidget(stage_viewer)
    T = _build_transform_matrix(500, 100)
    stage_viewer.add_image(IMG, T.T)
    stage_viewer.zoom_to_fit()
    cx, cy = stage_viewer.view.camera.rect.center
    assert round(cx) == 525  # image width is 50, center should be Tx + width/2
    assert round(cy) == 150  # image height is 100, center should be Ty + height/2


def test_stage_viewer_rotated_bounds(qtbot: QtBot) -> None:
    viewer = StageViewer()
    qtbot.addWidget(viewer)
    transform = np.eye(4)
    transform[:2, :2] = np.array([[1, -1], [1, 1]]) / np.sqrt(2)
    x0, x1, y0, y1 = viewer.add_image(IMG, transform).bounds
    assert (x0, x1, y0, y1) == pytest.approx(
        (-100 / np.sqrt(2), 50 / np.sqrt(2), 0, 150 / np.sqrt(2))
    )
    viewer.zoom_to_fit(margin=0)
    rect = viewer.view.camera.rect
    assert rect.contains(x0, y0)
    assert rect.contains(x1, y1)


def _shown_viewer_with_tile(
    qtbot: QtBot, img: np.ndarray | None = None, transform: np.ndarray | None = None
) -> tuple[StageViewer, Tile, np.ndarray]:
    stage_viewer = StageViewer()
    qtbot.addWidget(stage_viewer)
    stage_viewer.resize(400, 400)
    stage_viewer.show()
    qtbot.waitExposed(stage_viewer)
    if img is None:
        img = np.arange(256 * 256, dtype=np.uint16).reshape(256, 256)
    if transform is None:
        transform = _build_transform_matrix(500, 100).T
    tile = stage_viewer.add_image(img, transform)
    return stage_viewer, tile, img


def _zoom_far_out(qtbot: QtBot, stage_viewer: StageViewer) -> None:
    stage_viewer.view.camera.set_range(x=(0, 20000), y=(0, 20000), margin=0)
    stage_viewer.apply_downsampling()
    wait_for_stage_viewer(qtbot, stage_viewer)


def test_stage_viewer_downsamples_when_zoomed_out(qtbot: QtBot) -> None:
    stage_viewer, tile, img = _shown_viewer_with_tile(qtbot)

    _zoom_far_out(qtbot, stage_viewer)
    assert tile.image is not None and tile.factor is not None
    fy, fx = tile.factor
    assert fy == fx > 1
    blocks = img.reshape(256 // fy, fy, 256 // fx, fx).astype(np.int64)
    expected = (blocks.sum(axis=(1, 3)) // (fy * fx)).astype(img.dtype)
    np.testing.assert_array_equal(tile.image._data, expected)
    # the tile still covers the same world rect
    assert visual_bounds(tile.image) == (500, 756, 100, 356)

    stage_viewer.view.camera.set_range(x=(500, 600), y=(100, 200), margin=0)
    stage_viewer.apply_downsampling()
    assert tile.image._data is tile.data
    assert tile.factor == (1, 1)


def test_stage_viewer_downsampling_keeps_extent_of_odd_sizes(qtbot: QtBot) -> None:
    img = np.ones((257, 131), dtype=np.uint16)
    stage_viewer, tile, _ = _shown_viewer_with_tile(qtbot, img)

    _zoom_far_out(qtbot, stage_viewer)
    assert tile.image is not None
    assert tile.factor != (1, 1)
    assert visual_bounds(tile.image) == pytest.approx((500, 631, 100, 357))


def test_stage_viewer_downsampling_keeps_single_bright_pixel(qtbot: QtBot) -> None:
    img = np.zeros((256, 256), dtype=np.uint16)
    img[77, 133] = 60000  # off every power-of-two stride
    stage_viewer, tile, _ = _shown_viewer_with_tile(qtbot, img)

    _zoom_far_out(qtbot, stage_viewer)
    assert tile.image is not None
    assert tile.factor != (1, 1)
    assert tile.image._data.max() > 0


def test_stage_viewer_downsampling_is_per_axis(qtbot: QtBot) -> None:
    # each row is 8x taller in world units than each column is wide, so rows
    # need 8x less reduction to keep one texture pixel per screen pixel
    transform = np.diag([1.0, 8.0, 1.0, 1.0])
    stage_viewer, tile, _ = _shown_viewer_with_tile(qtbot, transform=transform)

    _zoom_far_out(qtbot, stage_viewer)
    assert tile.factor is not None
    fy, fx = tile.factor
    assert fx == 8 * fy


def test_stage_viewer_downsample_disabled_restores_full_resolution(
    qtbot: QtBot,
) -> None:
    stage_viewer, tile, img = _shown_viewer_with_tile(qtbot)
    _zoom_far_out(qtbot, stage_viewer)
    assert tile.image is not None
    assert tile.image._data is not img

    stage_viewer.set_downsample(False)
    assert tile.image._data is tile.data


def test_stage_viewer_update_image_keeps_downsampling(qtbot: QtBot) -> None:
    stage_viewer, tile, img = _shown_viewer_with_tile(qtbot)
    _zoom_far_out(qtbot, stage_viewer)
    factor = tile.factor
    assert tile.image is not None and factor is not None

    new = img[::-1].copy()
    stage_viewer.update_image(tile, new)
    qtbot.waitUntil(lambda: tile.factor == factor)
    assert tile.image._data.shape == (256 // factor[0], 256 // factor[1])
    assert tile.image._data[0, 0] > tile.image._data[-1, 0]  # flipped data uploaded
    assert tuple(tile.image.transform.matrix[3, :2]) == (500, 100)


def _shown_viewer(qtbot: QtBot) -> StageViewer:
    viewer = StageViewer()
    qtbot.addWidget(viewer)
    viewer.resize(400, 400)
    viewer.show()
    qtbot.waitExposed(viewer)
    return viewer


def test_stage_viewer_refreshed_tile_is_drawn_on_top(qtbot: QtBot) -> None:
    viewer = _shown_viewer(qtbot)
    viewer.set_clims((0, 1))
    old = viewer.add_image(np.ones((64, 64), np.uint16))
    viewer.add_image(np.zeros((64, 64), np.uint16))  # newer, so on top
    viewer.zoom_to_fit(margin=0)

    def center() -> int:
        rgba = viewer.canvas.render()
        return int(rgba[rgba.shape[0] // 2, rgba.shape[1] // 2, 0])

    assert center() == 0
    viewer.update_image(old, np.ones((64, 64), np.uint16))
    assert center() == 255


def test_stage_viewer_only_tiles_in_view_hold_an_image(qtbot: QtBot) -> None:
    viewer = _shown_viewer(qtbot)
    viewer.set_downsample(False)  # no overview: every tile in view is drawn
    for i in range(200):
        viewer.add_image(TILE_IMG, _build_transform_matrix(i * 100, 0).T)
    viewer.zoom_to_fit()
    qtbot.waitUntil(lambda: len(viewer._drawn) == 200, timeout=30000)

    viewer.view.camera.set_range(x=(0, 150), y=(0, 64), margin=0)
    assert 0 < len(viewer._drawn) <= 2
    images = viewer._tile_layer.children
    assert len(images) == len(viewer._drawn) + MAX_SPARE_IMAGES
    assert sum(image.visible for image in images) == len(viewer._drawn)


def test_stage_viewer_tile_back_in_view_reuses_its_image(qtbot: QtBot) -> None:
    viewer = _shown_viewer(qtbot)
    a = viewer.add_image(np.full((64, 64), 1, np.uint16))
    b = viewer.add_image(
        np.full((64, 64), 2, np.uint16), _build_transform_matrix(1e4, 0)
    )
    viewer.add_image(np.full((64, 64), 3, np.uint16), _build_transform_matrix(2e4, 0))

    def look_at(x: float) -> None:
        viewer.view.camera.set_range(x=(x, x + 64), y=(0, 64), margin=0)

    look_at(0)
    look_at(1e4)
    assert b.image is not None
    b_image, b_data = b.image, b.image._data
    look_at(0)
    assert b not in viewer._drawn
    look_at(1e4)  # its own spare image, as uploaded before
    assert b.image is b_image
    assert b.image._data is b_data

    look_at(2e4)  # c takes the least recently used spare: a's
    assert a.image is None
    look_at(0)  # a takes b's, which must then show a's data
    assert a.image is b_image
    assert a.image._data[0, 0] == 1
    assert b.image is None
    assert viewer._drawn == {a}


def test_stage_explorer_initialization(qtbot: QtBot) -> None:
    explorer = StageExplorer()
    qtbot.addWidget(explorer)
    assert explorer.windowTitle() == "Stage Explorer"
    assert explorer.snap_on_double_click is True


def test_stage_explorer_snap_on_double_click(qtbot: QtBot) -> None:
    explorer = StageExplorer()
    qtbot.addWidget(explorer)
    explorer.snap_on_double_click = True
    assert explorer.snap_on_double_click is True
    explorer.snap_on_double_click = False
    assert explorer.snap_on_double_click is False


def test_mda_frame_display_does_not_query_camera_geometry(
    qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    explorer = StageExplorer()
    qtbot.addWidget(explorer)
    explorer.show()
    expected_fov = explorer._fov_w_h()
    core = MagicMock(wraps=explorer._mmc)
    for name in (
        "getImageWidth",
        "getImageHeight",
        "getPixelSizeUm",
        "getImageBitDepth",
    ):
        getattr(core, name).side_effect = AssertionError("camera is busy acquiring")
    with monkeypatch.context() as patch:
        patch.setattr(explorer, "_mmc", core)
        explorer._on_frame_ready(IMG, useq.MDAEvent(x_pos=100, y_pos=200))
        assert explorer._fov_w_h() == expected_fov
        assert len(explorer._tiles) == 1
        assert explorer._contrast_slider.isVisible()


def test_stage_explorer_add_image(qtbot: QtBot) -> None:
    explorer = StageExplorer()
    qtbot.addWidget(explorer)
    image = np.random.randint(0, 255, (100, 100), dtype=np.uint8)
    stage_x, stage_y = 50.0, 75.0
    explorer.add_image(image, stage_x, stage_y)
    # Verify the image was added to the stage viewer
    nimages = len(explorer._stage_viewer._tiles)
    assert nimages == 1


def test_stage_explorer_actions(qtbot: QtBot) -> None:
    explorer = StageExplorer()
    qtbot.addWidget(explorer)
    explorer.add_image(IMG, 0, 0)

    snap_action = explorer._toolbar.snap_action
    assert explorer.snap_on_double_click is True
    with qtbot.waitSignal(snap_action.triggered):
        snap_action.trigger()
    assert explorer.snap_on_double_click is False

    auto_action = explorer._toolbar.auto_zoom_to_fit_action
    auto_action.trigger()
    assert explorer.auto_zoom_to_fit
    # this turns it off
    explorer._toolbar.zoom_to_fit_action.trigger()
    assert not explorer.auto_zoom_to_fit

    assert not explorer._stage_viewer._grid_lines.visible
    grid_action = explorer._toolbar.show_grid_action
    grid_action.trigger()
    assert explorer._stage_viewer._grid_lines.visible


def test_stage_explorer_move_on_click(qtbot: QtBot) -> None:
    explorer = StageExplorer()
    qtbot.addWidget(explorer)

    explorer.add_image(IMG, 0, 0)
    stage_pos = explorer._mmc.getXYPosition()

    explorer._snap_on_double_click = True
    event = MouseEvent("mouse_press", pos=(100, 100), button=1)
    with qtbot.waitSignal(explorer._mmc.events.imageSnapped):
        explorer._on_mouse_double_click(event)

    assert explorer._mmc.getXYPosition() != stage_pos


def test_stage_explorer_position_indicator(qtbot: QtBot) -> None:
    explorer = StageExplorer()
    qtbot.addWidget(explorer)

    poll_action = explorer._toolbar.poll_stage_action
    assert explorer._poll_stage_position is True
    assert explorer._stage_poller.isRunning()

    # wait for the poller to emit at least once
    qtbot.waitUntil(lambda: explorer._stage_pos_marker is not None, timeout=1000)
    assert explorer._stage_pos_marker is not None
    assert explorer._stage_pos_marker.visible

    with qtbot.waitSignal(poll_action.triggered):
        poll_action.trigger()

    assert explorer._poll_stage_position is False
    assert not explorer._stage_poller.isRunning()


def test_stage_poller_survives_transient_hardware_error(qtbot: QtBot) -> None:
    """A getXYPosition failure must not permanently kill the poller thread.

    Regression test: the poller's run() loop used to call getXYPosition() with
    no exception handling, so an uncaught error (e.g. a transient stage
    communication fault) ended the QThread's run() method for good -- nothing
    ever restarted it, silently freezing the position display for the rest of
    the session even after the device recovered.
    """
    explorer = StageExplorer()
    qtbot.addWidget(explorer)
    assert explorer._stage_poller.isRunning()

    real_getXYPosition = explorer._mmc.getXYPosition
    calls = {"n": 0}

    def flaky_getXYPosition(*args: object, **kwargs: object) -> Sequence[float]:
        calls["n"] += 1
        if calls["n"] <= 3:
            raise RuntimeError('Error in device "XYStage": (Error message unavailable)')
        return real_getXYPosition(*args, **kwargs)

    with patch.object(explorer._mmc, "getXYPosition", flaky_getXYPosition):
        # The thread must still be alive and retrying after several failures.
        qtbot.waitUntil(lambda: calls["n"] > 3, timeout=2000)
        assert explorer._stage_poller.isRunning()

        # And it recovers on its own once the device starts responding again.
        qtbot.waitUntil(lambda: explorer._stage_pos_marker is not None, timeout=2000)
    assert explorer._stage_poller.isRunning()


def test_mouse_hover_shows_position(qtbot: QtBot) -> None:
    viewer = StageViewer()
    viewer.show()
    qtbot.addWidget(viewer)
    # Simulate mouse move event
    event = MouseEvent("mouse_move", pos=(100, 2))
    viewer._on_mouse_move(event)

    # Check if the hover label is visible and shows the correct position
    assert viewer._hover_pos_label.isVisible()
    assert viewer._hover_pos_label.text().startswith("(")


# ---------------------------------------------------------------------------
# ScanMenu
# ---------------------------------------------------------------------------


def test_scan_menu_default_value(qtbot: QtBot) -> None:
    menu = ScanMenu()
    qtbot.addWidget(menu)
    overlap, mode = menu.value()
    assert overlap == util_mod.DEFAULT_OVERLAP
    assert mode == useq.OrderMode.spiral


def test_scan_menu_value_changed_signal(qtbot: QtBot) -> None:
    menu = ScanMenu()
    qtbot.addWidget(menu)
    with qtbot.waitSignal(menu.valueChanged):
        menu._overlap_spin.setValue(20.0)
    assert menu.value()[0] == 20.0


def test_scan_menu_mode_change(qtbot: QtBot) -> None:
    menu = ScanMenu()
    qtbot.addWidget(menu)
    with qtbot.waitSignal(menu.valueChanged):
        menu._mode_cbox.setCurrentEnum(useq.OrderMode.row_wise_snake)
    assert menu.value()[1] == useq.OrderMode.row_wise_snake


def test_scan_menu_labels_share_the_widest_width(qtbot: QtBot) -> None:
    menu = ScanMenu()
    qtbot.addWidget(menu)
    labels = {lbl.text(): lbl for lbl in menu.findChildren(QLabel)}
    overlap, order = labels["Overlap"], labels["Order"]
    assert overlap.width() == order.width() == overlap.sizeHint().width()
    assert overlap.alignment() & Qt.AlignmentFlag.AlignLeft


# ---------------------------------------------------------------------------
# StageExplorer - scan options propagation
# ---------------------------------------------------------------------------


def test_scan_options_start_as_the_menu_shows(qtbot: QtBot) -> None:
    """The ROI manager starts with the scan menu's overlap and order."""
    explorer = StageExplorer()
    qtbot.addWidget(explorer)

    overlap, mode = explorer._toolbar.scan_menu.value()
    assert explorer.roi_manager.scan_overlap == overlap == util_mod.DEFAULT_OVERLAP
    assert explorer.roi_manager.scan_mode == mode


def test_scan_options_propagate_to_manager(qtbot: QtBot) -> None:
    """Changing scan menu options updates overlap/mode on the ROI manager."""
    explorer = StageExplorer()
    qtbot.addWidget(explorer)

    explorer._on_scan_options_changed((5.0, useq.OrderMode.spiral))

    assert explorer.roi_manager.scan_overlap == 5.0
    assert explorer.roi_manager.scan_mode == useq.OrderMode.spiral


def test_scan_options_available_via_manager(qtbot: QtBot) -> None:
    """ROI manager exposes scan settings for use when building positions."""
    explorer = StageExplorer()
    qtbot.addWidget(explorer)

    explorer._toolbar.scan_menu._overlap_spin.setValue(3.0)
    explorer._toolbar.scan_menu._mode_cbox.setCurrentEnum(useq.OrderMode.spiral)

    assert explorer.roi_manager.scan_overlap == 3.0
    assert explorer.roi_manager.scan_mode == useq.OrderMode.spiral


# ---------------------------------------------------------------------------
# roi_manager - all_rois / selected_rois
# ---------------------------------------------------------------------------


def test_all_rois(qtbot: QtBot) -> None:
    explorer = StageExplorer()
    qtbot.addWidget(explorer)

    assert explorer.roi_manager.all_rois() == []

    roi_a = RectangleROI((0, 0), (10, 10), fov_size=(5.0, 5.0))
    roi_b = RectangleROI((20, 20), (30, 30), fov_size=(5.0, 5.0))
    explorer.roi_manager.add_roi(roi_a)
    explorer.roi_manager.add_roi(roi_b)
    assert explorer.roi_manager.all_rois() == [roi_a, roi_b]


def test_selected_rois(qtbot: QtBot) -> None:
    explorer = StageExplorer()
    qtbot.addWidget(explorer)

    roi = RectangleROI((0, 0), (10, 10), fov_size=(5.0, 5.0))
    explorer.roi_manager.add_roi(roi)
    assert explorer.roi_manager.selected_rois() == []

    explorer.roi_manager.select_roi(roi)
    assert explorer.roi_manager.selected_rois() == [roi]


# ---------------------------------------------------------------------------
# ContrastSlider - data range tracking
# ---------------------------------------------------------------------------


def test_contrast_slider_data_range_expands(qtbot: QtBot) -> None:
    """update_data_range expands the running data range and auto-sets handles."""
    widget = ContrastSlider()
    qtbot.addWidget(widget)

    widget.update_data_range(10, 200)
    assert widget._slider.value() == (10, 200)

    widget.update_data_range(5, 180)  # expands min, not max
    assert widget._slider.value() == (5, 200)


def test_contrast_slider_data_range_no_clobber_when_auto_off(qtbot: QtBot) -> None:
    """update_data_range does not move handles when auto is off."""
    widget = ContrastSlider()
    qtbot.addWidget(widget)

    widget.update_data_range(0, 255)
    widget._slider.setValue((50, 150))  # user manually adjusts (turns auto off)

    widget.update_data_range(0, 300)  # range expands
    lo, hi = widget._slider.value()
    assert lo == 50
    assert hi == 150


def test_contrast_slider_emits_only_when_the_range_grows(qtbot: QtBot) -> None:
    widget = ContrastSlider()
    qtbot.addWidget(widget)
    with qtbot.waitSignal(widget.valueChanged):
        widget.update_data_range(10, 200)
    with qtbot.assertNotEmitted(widget.valueChanged):
        widget.update_data_range(20, 100)


def test_contrast_slider_reset_data_range(qtbot: QtBot) -> None:
    """reset_data_range clears the running range."""
    widget = ContrastSlider()
    qtbot.addWidget(widget)

    widget.update_data_range(0, 255)
    widget.reset_data_range()

    assert widget._data_min == float("inf")
    assert widget._data_max == float("-inf")


# ---------------------------------------------------------------------------
# StageExplorer - _has_devices / _update_actions_enabled
# ---------------------------------------------------------------------------


def test_stage_explorer_has_devices(qtbot: QtBot) -> None:
    """_has_devices returns True when the test config is loaded."""
    explorer = StageExplorer()
    qtbot.addWidget(explorer)
    assert explorer._has_devices()


def test_stage_explorer_update_actions_enabled(qtbot: QtBot) -> None:
    """Toolbar actions are all enabled when devices are loaded."""
    explorer = StageExplorer()
    qtbot.addWidget(explorer)
    tb = explorer._toolbar
    tb.stop_scan_action.setEnabled(False)
    explorer._update_actions_enabled()
    assert tb.snap_action.isEnabled()
    assert tb.poll_stage_action.isEnabled()
    assert tb.scan_action.isEnabled()
    assert tb.delete_rois_action.isEnabled()
    assert tb.delete_roi_action.isEnabled()
    assert tb.roi_settings_action.isEnabled()
    assert tb.stop_scan_action.isEnabled()
    for action in explorer.roi_manager.mode_actions.actions():
        assert action.isEnabled()


def test_stage_explorer_update_actions_disabled_without_devices(
    qtbot: QtBot,
) -> None:
    """Device-dependent actions are disabled, but Stop Scan remains available."""
    mmc = CMMCorePlus()  # empty core - only the 'Core' device
    explorer = StageExplorer(mmcore=mmc)
    qtbot.addWidget(explorer)
    tb = explorer._toolbar
    tb.stop_scan_action.setEnabled(False)
    explorer._update_actions_enabled()
    assert not tb.snap_action.isEnabled()
    assert not tb.poll_stage_action.isEnabled()
    assert not tb.scan_action.isEnabled()
    assert not tb.delete_rois_action.isEnabled()
    assert not tb.delete_roi_action.isEnabled()
    assert not tb.roi_settings_action.isEnabled()
    assert tb.stop_scan_action.isEnabled()
    for action in explorer.roi_manager.mode_actions.actions():
        assert not action.isEnabled()


# ---------------------------------------------------------------------------
# StageExplorer - contrast slider
# ---------------------------------------------------------------------------


def test_stage_explorer_contrast_slider_hidden_initially(qtbot: QtBot) -> None:
    """The contrast slider starts hidden."""
    explorer = StageExplorer()
    qtbot.addWidget(explorer)
    explorer.show()
    assert not explorer._contrast_slider.isVisible()


def test_stage_explorer_contrast_slider_shown_after_image(qtbot: QtBot) -> None:
    """Adding an image makes the contrast slider visible."""
    explorer = StageExplorer()
    qtbot.addWidget(explorer)
    explorer.show()
    img = np.random.randint(0, 255, (100, 100), dtype=np.uint8)
    explorer.add_image(img, 0.0, 0.0)
    assert explorer._contrast_slider.isVisible()


def test_stage_explorer_contrast_slider_values_set_on_first_image(
    qtbot: QtBot,
) -> None:
    """Slider handle values are auto-set from the first image's data range."""
    explorer = StageExplorer()
    qtbot.addWidget(explorer)
    img = np.array([[10, 200]], dtype=np.uint8)
    explorer.add_image(img, 0.0, 0.0)
    lo, hi = explorer._contrast_slider._slider.value()
    assert lo == 10
    assert hi == 200
    assert explorer._contrast_slider._slider.maximum() == (
        2 ** explorer._mmc.getImageBitDepth() - 1
    )


def test_stage_explorer_contrast_slider_not_reset_by_second_image(
    qtbot: QtBot,
) -> None:
    """Slider handles are NOT reset when a second image expands the data range."""
    explorer = StageExplorer()
    qtbot.addWidget(explorer)
    explorer.show()
    img1 = np.array([[10, 200]], dtype=np.uint8)
    explorer.add_image(img1, 0.0, 0.0)
    # manually change slider values after first image
    explorer._contrast_slider._slider.setValue((50, 150))

    img2 = np.array([[0, 255]], dtype=np.uint8)  # wider range
    explorer.add_image(img2, 10.0, 0.0)

    # slider handles should still reflect the manually set values
    lo, hi = explorer._contrast_slider._slider.value()
    assert lo == 50
    assert hi == 150


def test_stage_explorer_contrast_slider_applies_clims(qtbot: QtBot) -> None:
    """Moving the contrast slider updates the clims on all images."""
    explorer = StageExplorer()
    qtbot.addWidget(explorer)
    img = np.random.randint(0, 255, (50, 50), dtype=np.uint8)
    explorer.add_image(img, 0.0, 0.0)

    explorer._on_contrast_slider_changed((30, 220))

    assert explorer._stage_viewer._clims == (30.0, 220.0)


# ---------------------------------------------------------------------------
# ContrastSlider - auto button toggles off on manual slider interaction
# ---------------------------------------------------------------------------


def test_contrast_slider_auto_off_on_user_interaction(qtbot: QtBot) -> None:
    """Manually moving the slider turns the auto button off."""
    widget = ContrastSlider()
    qtbot.addWidget(widget)
    widget._slider.setRange(0, 255)
    assert widget._auto_btn.isChecked()

    widget._slider.setValue((50, 200))

    assert not widget._auto_btn.isChecked()
    assert not widget.auto


def test_contrast_slider_uses_ndv_style(qtbot: QtBot) -> None:
    """The Stage Explorer contrast control uses ndv's slider rendering."""
    widget = ContrastSlider()
    qtbot.addWidget(widget)

    style = widget._slider.styleSheet()
    assert "QSlider::groove:horizontal" in style
    assert "QSlider::handle:horizontal" in style
    assert "SliderLabel { font-size: 10px; color: white;}" in style


def test_contrast_slider_matches_ndv_controls(qtbot: QtBot) -> None:
    """Only the editable handle labels and Auto button are shown, as in ndv."""
    widget = ContrastSlider()
    qtbot.addWidget(widget)

    layout = widget.layout()
    assert layout is not None
    assert layout.count() == 2
    assert layout.itemAt(0).widget() is widget._slider
    assert layout.itemAt(1).widget() is widget._auto_btn
    assert widget._slider.minimum() == 0
    assert widget._slider.maximum() == 2**16 - 1

    widget.set_maximum(4095)
    assert widget._slider.maximum() == 4095

    widget._slider.setValue((100, 1000))
    assert tuple(label.value() for label in widget._slider._handle_labels) == (
        100,
        1000,
    )


def test_contrast_slider_auto_stays_on_during_programmatic_update(
    qtbot: QtBot,
) -> None:
    """Programmatic update_data_range does NOT disable the auto button."""
    widget = ContrastSlider()
    qtbot.addWidget(widget)
    assert widget._auto_btn.isChecked()

    widget.update_data_range(10, 200)

    assert widget._auto_btn.isChecked()
    assert widget.auto


def test_contrast_slider_auto_toggle_restores_handles(qtbot: QtBot) -> None:
    """Re-enabling auto restores handles to the tracked data range."""
    widget = ContrastSlider()
    qtbot.addWidget(widget)

    widget.update_data_range(10, 200)
    widget._slider.setValue((50, 150))  # turns auto off
    assert not widget.auto

    widget._auto_btn.setChecked(True)
    assert widget.auto
    assert widget._slider.value() == (10, 200)


def test_stage_explorer_clear_action_hides_contrast_slider(qtbot: QtBot) -> None:
    """Triggering the clear action hides the contrast slider and clears images."""
    explorer = StageExplorer()
    qtbot.addWidget(explorer)
    explorer.show()
    img = np.random.randint(0, 255, (50, 50), dtype=np.uint8)
    explorer.add_image(img, 0.0, 0.0)
    assert explorer._contrast_slider.isVisible()

    explorer._toolbar.clear_action.trigger()

    assert not explorer._contrast_slider.isVisible()
    assert not explorer._stage_viewer._tiles


# ---------------------------------------------------------------------------
# StageExplorer - _on_roi_changed early-return guard
# ---------------------------------------------------------------------------


def test_stage_explorer_roi_changed_skipped_when_no_image_dimensions(
    qtbot: QtBot,
) -> None:
    """_on_roi_changed returns early when width/height are 0."""
    explorer = StageExplorer()
    qtbot.addWidget(explorer)
    half_before = explorer._half_img_shift.copy()

    with (
        patch.object(explorer._mmc, "getImageWidth", return_value=0),
        patch.object(explorer._mmc, "getImageHeight", return_value=0),
    ):
        explorer._on_roi_changed()

    # half_img_shift should be unchanged (early return was hit)
    np.testing.assert_array_equal(explorer._half_img_shift, half_before)


def test_stage_explorer_follows_camera_fov(
    qtbot: QtBot, global_mmcore: CMMCorePlus, second_camera: str
) -> None:
    """Switching camera, binning, or mirroring updates the FOV used for tiles."""
    explorer = StageExplorer()
    qtbot.addWidget(explorer)

    global_mmcore.setProperty(Keyword.CoreDevice, Keyword.CoreCamera, second_camera)
    qtbot.waitUntil(lambda: tuple(-2 * explorer._half_img_shift[:2, 3]) == (256, 128))
    global_mmcore.setProperty(second_camera, Keyword.Binning, 2)
    qtbot.waitUntil(lambda: tuple(-2 * explorer._half_img_shift[:2, 3]) == (128, 64))
    assert explorer._affine_state.system_affine[0, 0] > 0
    global_mmcore.setProperty(second_camera, Keyword.Transpose_MirrorX, 1)
    qtbot.waitUntil(lambda: explorer._affine_state.system_affine[0, 0] < 0)


@pytest.mark.parametrize("switch_camera", [True, False])
@pytest.mark.parametrize("clear", [True, False])
def test_stage_explorer_asks_before_mixing_pixel_formats(
    qtbot: QtBot,
    global_mmcore: CMMCorePlus,
    second_camera: str,
    monkeypatch: pytest.MonkeyPatch,
    clear: bool,
    switch_camera: bool,
) -> None:
    """A camera or pixel type of another format clears the map, or is set back."""
    explorer = StageExplorer()
    qtbot.addWidget(explorer)
    explorer.add_image(TILE_IMG, 0, 0)
    no, yes = QMessageBox.StandardButton.No, QMessageBox.StandardButton.Yes
    ask = MagicMock(return_value=yes if clear else no)
    monkeypatch.setattr(QMessageBox, "question", ask)

    # the same pixel format keeps the map
    global_mmcore.setProperty(Keyword.CoreDevice, Keyword.CoreCamera, second_camera)
    global_mmcore.setProperty(Keyword.CoreDevice, Keyword.CoreCamera, "Camera")
    ask.assert_not_called()

    if switch_camera:
        global_mmcore.setProperty(second_camera, "PixelType", "32bitRGB")
        setting = (Keyword.CoreDevice, Keyword.CoreCamera)
        old, new = "Camera", second_camera
    else:
        setting = ("Camera", Keyword.PixelType)
        old, new = global_mmcore.getProperty(*setting), "32bitRGB"
    global_mmcore.setProperty(*setting, new)
    qtbot.waitUntil(lambda: ask.call_count == 1)
    assert f"{'-'.join(setting)} is set back to {old!r}" in ask.call_args.args[2]
    assert bool(explorer._tiles) is not clear
    assert global_mmcore.getProperty(*setting) == (new if clear else old)


# ---------------------------------------------------------------------------
# StageExplorer - _update_marker_mode guard when marker is None
# ---------------------------------------------------------------------------


def test_stage_explorer_update_marker_mode_no_marker(qtbot: QtBot) -> None:
    """_update_marker_mode returns gracefully when stage_pos_marker is None."""
    explorer = StageExplorer()
    qtbot.addWidget(explorer)
    explorer._stage_pos_marker = None
    # should not raise
    explorer._update_marker_mode()


# ---------------------------------------------------------------------------
# StageExplorer - _on_sys_config_loaded
# ---------------------------------------------------------------------------


def test_stage_explorer_sys_config_loaded_restarts_poller(
    qtbot: QtBot, global_mmcore: CMMCorePlus
) -> None:
    """_on_sys_config_loaded restarts the poller when an XY stage is present."""
    explorer = StageExplorer(mmcore=global_mmcore)
    qtbot.addWidget(explorer)
    # stop the poller first so we can verify it restarts
    explorer._stop_poller()
    assert not explorer._stage_poller.isRunning()

    explorer._on_sys_config_loaded()

    assert explorer._stage_poller.isRunning()


def test_stage_explorer_sys_config_loaded_stops_poller_when_no_xy(
    qtbot: QtBot, global_mmcore: CMMCorePlus
) -> None:
    """_on_sys_config_loaded stops the poller when no XY stage is available."""
    explorer = StageExplorer(mmcore=global_mmcore)
    qtbot.addWidget(explorer)
    # wait until the poller is running
    qtbot.waitUntil(lambda: explorer._stage_poller.isRunning(), timeout=2000)

    with patch.object(explorer._mmc, "getXYStageDevice", return_value=""):
        explorer._on_sys_config_loaded()

    assert not explorer._stage_poller.isRunning()


def test_stage_explorer_config_reload_clears_map(
    qtbot: QtBot, global_mmcore: CMMCorePlus
) -> None:
    explorer = StageExplorer(mmcore=global_mmcore)
    qtbot.addWidget(explorer)
    explorer.add_image(IMG, 100, 100)
    assert explorer.map_memory_bytes() > 0

    explorer._on_sys_config_loaded()
    assert explorer.map_memory_bytes() == 0
    assert not explorer._tiles
    assert not explorer._pending_tiles

    explorer.add_image(IMG, 100, 100)
    assert len(explorer._stage_viewer._tiles) == 1


# ---------------------------------------------------------------------------
# StageExplorer - _create_stage_pos_marker replaces existing marker
# ---------------------------------------------------------------------------


def test_stage_explorer_create_stage_pos_marker_replaces_existing(
    qtbot: QtBot,
) -> None:
    """_create_stage_pos_marker detaches and replaces a pre-existing marker."""
    explorer = StageExplorer()
    qtbot.addWidget(explorer)
    assert explorer._stage_pos_marker is not None
    first_marker = explorer._stage_pos_marker

    explorer._create_stage_pos_marker()

    assert explorer._stage_pos_marker is not None
    assert explorer._stage_pos_marker is not first_marker
    # old marker must be detached from the scene
    assert first_marker.parent is None


# ---------------------------------------------------------------------------
# StageExplorer - _set_stage_controller
# ---------------------------------------------------------------------------


def test_stage_explorer_stage_controller_none_without_xy_device(
    qtbot: QtBot,
) -> None:
    """_set_stage_controller sets controller to None when no XY device is loaded."""
    mmc = CMMCorePlus()  # empty - no XY stage
    explorer = StageExplorer(mmcore=mmc)
    qtbot.addWidget(explorer)
    assert explorer._stage_controller is None


def test_stage_explorer_stage_controller_set_with_xy_device(
    qtbot: QtBot, global_mmcore: CMMCorePlus
) -> None:
    """_set_stage_controller creates a controller when an XY device is present."""
    explorer = StageExplorer(mmcore=global_mmcore)
    qtbot.addWidget(explorer)
    assert explorer._stage_controller is not None


def test_stage_explorer_coalesces_camera_and_calibration_changes(
    qtbot: QtBot, global_mmcore: CMMCorePlus, second_camera: str
) -> None:
    explorer = StageExplorer()
    qtbot.addWidget(explorer)
    for preset in global_mmcore.getAvailablePixelSizeConfigs():
        global_mmcore.definePixelSizeConfig(preset, "Core", "Camera", "Camera")
    qtbot.waitUntil(lambda: not explorer._fov_observer._timer.isActive())

    with patch.object(
        explorer, "refreshPixelGeometry", wraps=explorer.refreshPixelGeometry
    ) as refresh:
        global_mmcore.setProperty("Camera", "Binning", 2)
        global_mmcore.events.pixelSizeAffineChanged.emit(1, 0, 0, 0, 1, 0)
        qtbot.waitUntil(lambda: refresh.call_count > 0)
        assert refresh.call_count == 1
        assert tuple(-2 * explorer._half_img_shift[:2, 3]) == (256, 256)


# ---------------------------------------------------------------------------
# StageExplorer - stop scan action
# ---------------------------------------------------------------------------


def test_stop_scan_action_cancels_when_mda_running(qtbot: QtBot) -> None:
    """Triggering stop_scan_action calls mda.cancel() when a sequence is running."""
    explorer = StageExplorer()
    qtbot.addWidget(explorer)
    with (
        patch.object(explorer._mmc.mda, "is_running", return_value=True),
        patch.object(explorer._mmc.mda, "cancel") as mock_cancel,
    ):
        explorer._toolbar.stop_scan_action.trigger()
    mock_cancel.assert_called_once()


def test_stop_scan_action_stops_stage_when_no_mda(qtbot: QtBot) -> None:
    """Triggering stop_scan_action stops the XY stage when no sequence is running."""
    explorer = StageExplorer()
    qtbot.addWidget(explorer)
    xy_dev = explorer._mmc.getXYStageDevice()
    with (
        patch.object(explorer._mmc.mda, "is_running", return_value=False),
        patch.object(explorer._mmc, "stop") as mock_stop,
    ):
        explorer._toolbar.stop_scan_action.trigger()
    mock_stop.assert_called_once_with(xy_dev)


def test_sequence_finished_resets_our_mda_running(qtbot: QtBot) -> None:
    """_on_sequence_finished resets _our_mda_running to False."""
    explorer = StageExplorer()
    qtbot.addWidget(explorer)
    explorer._our_mda_running = True
    explorer._on_sequence_finished()
    assert not explorer._our_mda_running


def test_send_to_mda_emits_roi_positions(qtbot: QtBot) -> None:
    explorer = StageExplorer()
    qtbot.addWidget(explorer)
    explorer.roi_manager.add_roi(RectangleROI((0, 0), (100, 100), fov_size=(50, 50)))

    def choose_replace(msg: QMessageBox) -> int:
        replace = next(btn for btn in msg.buttons() if btn.text() == "Replace")
        replace.click()
        return 0

    with (
        patch.object(QMessageBox, "exec", choose_replace),
        qtbot.waitSignal(explorer.sendToMDARequested) as emitted,
    ):
        explorer._toolbar.send_to_mda_action.trigger()

    positions, replace = emitted.args
    assert len(positions) == 1
    assert isinstance(positions[0], useq.AbsolutePosition)
    assert replace is True


def test_roi_toolbar(qtbot: QtBot) -> None:
    """The cog opens the scan options; scan only scans; delete only the selection."""
    explorer = StageExplorer()
    qtbot.addWidget(explorer)
    tb = explorer._toolbar
    actions = tb.actions()
    start = actions.index(tb.roi_settings_action)
    assert actions[start - 1] is explorer.roi_manager.mode_actions.actions()[-1]
    assert actions[start : start + 3] == [
        tb.roi_settings_action,
        tb.delete_roi_action,
        tb.delete_rois_action,
    ]
    assert actions[start + 3].isSeparator()
    assert actions[start + 4] is tb.scan_action

    settings_btn = tb.widgetForAction(tb.roi_settings_action)
    assert settings_btn.menu() is tb.scan_menu
    assert settings_btn.popupMode() == QToolButton.ToolButtonPopupMode.InstantPopup
    assert tb.widgetForAction(tb.scan_action).menu() is None
    assert not tb.scan_menu.send_roi_action.isVisible()
    assert not tb.scan_menu.send_roi_action.icon().isNull()
    assert tb.scan_menu.send_roi_action.isIconVisibleInMenu()

    manager = explorer.roi_manager
    keep = manager.add_roi(RectangleROI((0, 0), (10, 10), fov_size=(5, 5)))
    drop = manager.add_roi(RectangleROI((20, 20), (30, 30), fov_size=(5, 5)))
    manager.select_roi(drop)
    tb.delete_roi_action.trigger()
    assert manager.all_rois() == [keep]


def _context_menu_at(explorer: StageExplorer, x: float, y: float) -> None:
    """Right-click the map at stage position (x, y)."""
    native = explorer.roi_manager._canvas.native
    cx, cy = explorer.roi_manager.view.scene.transform.map((x, y))[:2]
    pos = QPoint(round(cx), round(cy))
    QApplication.sendEvent(
        native, QContextMenuEvent(QContextMenuEvent.Reason.Mouse, pos, pos)
    )


def test_roi_context_menu_sends_only_that_roi(qtbot: QtBot) -> None:
    explorer = StageExplorer()
    qtbot.addWidget(explorer)
    menu = explorer._toolbar.scan_menu
    manager = explorer.roi_manager
    manager.add_roi(RectangleROI((0, 0), (100, 100), fov_size=(50, 50)))
    clicked = manager.add_roi(RectangleROI((500, 0), (600, 100), fov_size=(50, 50)))

    shown: list[bool] = []

    def choose_send(*_: Any) -> Any:
        shown.append(menu.send_roi_action.isVisible())
        return menu.send_roi_action

    def choose_add(msg: QMessageBox) -> int:
        next(btn for btn in msg.buttons() if btn.text() == "Add").click()
        return 0

    with (
        patch.object(type(menu), "exec", choose_send),
        patch.object(QMessageBox, "exec", choose_add),
        qtbot.waitSignal(explorer.sendToMDARequested) as emitted,
    ):
        _context_menu_at(explorer, 550, 50)

    assert shown == [True]
    assert not menu.send_roi_action.isVisible()
    assert manager.selected_rois() == [clicked]
    (position,), replace = emitted.args
    assert (position.x, position.y) == pytest.approx((550, 50))
    assert replace is False


def test_roi_context_menu_ignores_empty_map_and_right_drag(qtbot: QtBot) -> None:
    # patched before the explorer connects it
    with patch.object(StageViewer, "_show_context_menu") as flip_menu:
        explorer = StageExplorer()
    qtbot.addWidget(explorer)
    manager = explorer.roi_manager
    manager.add_roi(RectangleROI((0, 0), (100, 100), fov_size=(50, 50)))
    menu = explorer._toolbar.scan_menu

    with patch.object(type(menu), "exec") as exec_menu:
        _context_menu_at(explorer, 1000, 1000)
        # a right-drag (camera zoom) that ends on the ROI
        QApplication.sendEvent(
            manager._canvas.native,
            QMouseEvent(
                QMouseEvent.Type.MouseButtonPress,
                QPointF(0, 0),
                QPointF(0, 0),
                Qt.MouseButton.RightButton,
                Qt.MouseButton.RightButton,
                Qt.KeyboardModifier.NoModifier,
            ),
        )
        _context_menu_at(explorer, 50, 50)
        exec_menu.assert_not_called()
        # both fall through to the map's own menu
        assert flip_menu.call_count == 2

        _context_menu_at(explorer, 50, 50)
        exec_menu.assert_called_once()
        assert flip_menu.call_count == 2


# ---------------------------------------------------------------------------
# Map tiles: dedup, tile reuse, redraw throttling
# ---------------------------------------------------------------------------

TILE_IMG = np.random.randint(0, 4096, (64, 64), dtype=np.uint16)


def test_frame_relay_coalesces_before_gui_dispatch() -> None:
    """A burst retains one image and emits one lightweight GUI notification."""
    relay = stage_explorer_mod._LatestFrameRelay()
    relay.set_enabled(True)
    notifications: list[None] = []
    relay.framesPending.connect(lambda: notifications.append(None))
    event = next(iter(useq.MDASequence(stage_positions=[(0, 0)])))

    for value in range(100):
        relay.submit(np.full((8, 8), value, dtype=np.uint16), event, {})

    assert len(notifications) == 1
    batch = relay.take_or_disarm()
    assert len(batch) == 1
    assert batch[0][0][0, 0] == 99

    # An empty timer tick disarms the relay, allowing the next burst to send
    # exactly one new wake-up.
    assert relay.take_or_disarm() == ()
    relay.submit(TILE_IMG, event, {})
    assert len(notifications) == 2


def test_frame_relay_keeps_latest_frame_for_each_location() -> None:
    """Coalescing drops intermediate timepoints, never distinct map locations."""
    relay = stage_explorer_mod._LatestFrameRelay()
    relay.set_enabled(True)
    seq = useq.MDASequence(stage_positions=[(0, 0), (500, 0), (1000, 0)])

    for value, event in enumerate(seq):
        relay.submit(np.full((8, 8), value, dtype=np.uint16), event, {})

    batch = relay.take_or_disarm()
    assert len(batch) == 3
    assert [int(image[0, 0]) for image, _event in batch] == [0, 1, 2]


def test_frame_relay_maps_first_multi_camera_camera() -> None:
    """Like a snap, the map shows a Multi Camera's first camera."""
    relay = stage_explorer_mod._LatestFrameRelay()
    relay.set_enabled(True)
    event = next(iter(useq.MDASequence(stage_positions=[(0, 0)])))

    for cam in (0, 1):
        index = {**event.index, "cam": cam}
        relay.submit(
            np.full((8, 8), cam, dtype=np.uint16),
            event.model_copy(update={"index": index}),
            {},
        )

    ((image, _event),) = relay.take_or_disarm()
    assert image[0, 0] == 0


def test_frame_ready_burst_is_coalesced_before_qt_event_queue(
    qtbot: QtBot, global_mmcore: CMMCorePlus
) -> None:
    """Cross-thread frameReady emissions queue one wake-up, not every image."""
    explorer = StageExplorer(mmcore=global_mmcore)
    qtbot.addWidget(explorer)
    explorer.show()
    event = next(iter(useq.MDASequence(stage_positions=[(0, 0)])))

    def emit_burst() -> None:
        for value in range(100):
            image = np.full((16, 16), value, dtype=np.uint16)
            global_mmcore.mda.events.frameReady.emit(image, event, {})

    worker = Thread(target=emit_burst)
    worker.start()
    worker.join()

    # The main thread has not processed the relay's lightweight wake-up yet;
    # no image-bearing Qt events were queued for the 100 individual frames.
    assert not explorer._tiles
    qtbot.waitUntil(lambda: bool(explorer._tiles), timeout=1000)
    tile = next(iter(explorer._tiles.values()))
    assert tile.data[0, 0] == 99


def test_sequence_finished_drains_pre_gui_frame_relay(qtbot: QtBot) -> None:
    """The newest relayed frame is displayed even if its timer has not fired."""
    explorer = StageExplorer()
    qtbot.addWidget(explorer)
    explorer.show()
    event = next(iter(useq.MDASequence(stage_positions=[(0, 0)])))
    explorer._frame_relay.submit(np.full((16, 16), 1, dtype=np.uint16), event, {})
    explorer._frame_relay.submit(np.full((16, 16), 9, dtype=np.uint16), event, {})

    explorer._on_sequence_finished()

    assert len(explorer._tiles) == 1
    tile = next(iter(explorer._tiles.values()))
    assert tile.data[0, 0] == 9


def test_frame_ready_dedup_by_position_index(qtbot: QtBot) -> None:
    """Revisiting the same (p, g) index reuses one tile instead of stacking.

    Regression test: the explorer used to build a brand-new scene node for
    *every* frame, so a long timelapse at a fixed position accumulated one
    GPU-backed node per frame -- unbounded memory growth and an ever slower
    canvas. Frames belonging to the same MDA position/grid index must now
    share a single tile, refreshed in place.
    """
    explorer = StageExplorer()
    qtbot.addWidget(explorer)
    explorer.show()

    seq = useq.MDASequence(
        stage_positions=[(0, 0)],
        time_plan={"interval": 0, "loops": 5},
    )
    for event in seq:
        explorer._on_frame_ready(TILE_IMG, event)

    assert len(explorer._tiles) == 1
    assert len(explorer._stage_viewer._tiles) == 1


def test_frame_ready_distinct_positions_create_distinct_tiles(qtbot: QtBot) -> None:
    """Distinct (p, g) indices each get their own tile."""
    explorer = StageExplorer()
    qtbot.addWidget(explorer)
    explorer.show()

    seq = useq.MDASequence(stage_positions=[(0, 0), (500, 0), (1000, 0)])
    for event in seq:
        explorer._on_frame_ready(TILE_IMG, event)

    assert len(explorer._tiles) == 3
    assert len(explorer._stage_viewer._tiles) == 3


def test_frame_ready_same_position_across_sequences_reuses_tile(qtbot: QtBot) -> None:
    """Sequence UUIDs must not duplicate the same physical map location."""
    explorer = StageExplorer()
    qtbot.addWidget(explorer)
    explorer.show()

    first = next(iter(useq.MDASequence(stage_positions=[(100, 200)])))
    second = next(iter(useq.MDASequence(stage_positions=[(100, 200)])))
    assert first.sequence.uid != second.sequence.uid

    explorer._on_frame_ready(TILE_IMG, first)
    explorer._on_sequence_finished()
    explorer._on_frame_ready(TILE_IMG, second)

    assert len(explorer._tiles) == 1
    assert len(explorer._stage_viewer._tiles) == 1


def test_frame_ready_same_index_at_new_position_creates_tile(qtbot: QtBot) -> None:
    """Equal position indices in separate sequences are not physical identity."""
    explorer = StageExplorer()
    qtbot.addWidget(explorer)
    explorer.show()

    first = next(iter(useq.MDASequence(stage_positions=[(0, 0)])))
    second = next(iter(useq.MDASequence(stage_positions=[(500, 0)])))
    explorer._on_frame_ready(TILE_IMG, first)
    explorer._on_sequence_finished()
    explorer._on_frame_ready(TILE_IMG, second)

    assert len(explorer._tiles) == 2


def test_snap_dedup_within_tolerance(qtbot: QtBot) -> None:
    """Two snaps close enough together (stage repeatability error) share a tile."""
    explorer = StageExplorer()
    qtbot.addWidget(explorer)
    explorer._add_image_and_update_widget(TILE_IMG, 0.0, 0.0)
    explorer._add_image_and_update_widget(TILE_IMG, 0.05, -0.05)  # well within tol
    assert len(explorer._tiles) == 1


def test_snap_no_dedup_beyond_tolerance(qtbot: QtBot) -> None:
    """Two snaps far enough apart become separate tiles, not merged."""
    explorer = StageExplorer()
    qtbot.addWidget(explorer)
    explorer._add_image_and_update_widget(TILE_IMG, 0.0, 0.0)
    explorer._add_image_and_update_widget(TILE_IMG, 500.0, 0.0)
    assert len(explorer._tiles) == 2


def _frozen_clock() -> Any:
    """Freeze the explorer's clock: frames arrive at once, however slow the host."""
    return patch.object(
        stage_explorer_mod, "time", SimpleNamespace(monotonic=lambda: 0.0)
    )


def test_redraw_throttle_coalesces_same_location_bursts(qtbot: QtBot) -> None:
    """Frames hitting the same location faster than the redraw interval coalesce.

    The first frame applies immediately (no added latency for a snap or a
    slow acquisition); a rapid follow-up for the *same* location is buffered
    and only reaches the GPU on the next tick, with the newest data winning.
    """
    explorer = StageExplorer()
    qtbot.addWidget(explorer)

    first = np.full((64, 64), 100, dtype=np.uint16)
    second = np.full((64, 64), 200, dtype=np.uint16)
    with _frozen_clock():
        explorer._add_image_and_update_widget(first, 0.0, 0.0)
        tile = next(iter(explorer._tiles.values()))
        assert tile.data[0, 0] == 100
        explorer._add_image_and_update_widget(second, 0.0, 0.0)
    # Still buffered -- no second tile, and the tile's data hasn't jumped yet.
    assert len(explorer._tiles) == 1
    assert explorer._pending_tiles
    assert tile.data[0, 0] == 100

    qtbot.waitUntil(lambda: not explorer._pending_tiles, timeout=1000)
    assert tile.data[0, 0] == 200


def test_sequence_finished_flushes_pending_tile(qtbot: QtBot) -> None:
    """A throttled frame isn't stranded -- sequenceFinished force-flushes it."""
    explorer = StageExplorer()
    qtbot.addWidget(explorer)

    first = np.full((64, 64), 1, dtype=np.uint16)
    last = np.full((64, 64), 9, dtype=np.uint16)
    with _frozen_clock():
        explorer._add_image_and_update_widget(first, 0.0, 0.0)
        explorer._add_image_and_update_widget(last, 0.0, 0.0)
    tile = next(iter(explorer._tiles.values()))
    assert explorer._pending_tiles

    explorer._on_sequence_finished()
    assert not explorer._pending_tiles
    assert tile.data[0, 0] == 9


# ---------------------------------------------------------------------------
# Viewport culling
# ---------------------------------------------------------------------------


def test_culling_hides_offscreen_shows_onscreen(qtbot: QtBot) -> None:
    viewer = StageViewer()
    qtbot.addWidget(viewer)
    viewer.resize(700, 700)
    viewer.show()

    near = viewer.add_image(TILE_IMG, _build_transform_matrix(0, 0).T)
    far = viewer.add_image(TILE_IMG, _build_transform_matrix(100_000, 100_000).T)
    viewer.view.camera.set_range(x=(-50, 100), y=(-50, 100), margin=0)
    viewer.cull_to_view()

    assert near.image is not None
    assert far.image is None


def test_culling_accounts_for_non_square_viewport_padding(qtbot: QtBot) -> None:
    """A tile between camera.rect and the aspect-padded render extent stays visible.

    Regression test: this widget's camera uses aspect=1 (square pixels), so on
    any non-square viewport (virtually every real dock or window) vispy pads
    the requested range on one axis to preserve that aspect ratio -- what's
    actually rendered is wider/taller than `camera.rect` alone reports.
    Culling used to read only `camera.rect`, hiding tiles that were still
    genuinely on screen inside that padded region.
    """
    viewer = StageViewer()
    qtbot.addWidget(viewer)
    viewer.resize(1000, 500)  # deliberately non-square
    viewer.show()
    qtbot.wait(50)  # let the native widget actually resize before zooming

    viewer.add_image(TILE_IMG, _build_transform_matrix(0, 0).T)
    viewer.zoom_to_fit(margin=0.05)

    cam = viewer.view.camera
    real_rect = getattr(cam, "_real_rect", None)
    assert real_rect is not None, "test assumes vispy still exposes _real_rect"
    assert real_rect.right > cam.rect.right, "viewport must actually be padded"

    # place a probe strictly between the unpadded and padded right edges
    probe_x = (cam.rect.right + real_rect.right) / 2
    probe = viewer.add_image(
        np.full((30, 30), 65535, dtype=np.uint16),
        _build_transform_matrix(probe_x - 15, -15).T,
    )
    assert probe.image is not None


# ---------------------------------------------------------------------------
# Map memory budget
# ---------------------------------------------------------------------------


def test_map_memory_limit_refuses_new_location_over_budget(qtbot: QtBot) -> None:
    explorer = StageExplorer()
    qtbot.addWidget(explorer)
    explorer.show()
    explorer.max_map_memory_mb = TILE_IMG.nbytes * 1.5 / 1e6  # room for 1 tile

    explorer._add_image_and_update_widget(TILE_IMG, 0.0, 0.0)
    assert len(explorer._tiles) == 1
    assert not explorer._memory_banner.isVisible()

    explorer._add_image_and_update_widget(TILE_IMG, 5000.0, 0.0)
    assert len(explorer._tiles) == 1, "second, new location must be refused"
    assert explorer._memory_banner.isVisible()
    assert "low on free memory" not in explorer._memory_banner._label.text()

    # nothing already on the map was touched, and it keeps updating
    explorer._add_image_and_update_widget(TILE_IMG, 0.0, 0.0)
    assert len(explorer._tiles) == 1


def test_clear_action_resets_memory_budget_state(qtbot: QtBot) -> None:
    explorer = StageExplorer()
    qtbot.addWidget(explorer)
    explorer.show()
    explorer.max_map_memory_mb = TILE_IMG.nbytes * 1.5 / 1e6
    explorer._add_image_and_update_widget(TILE_IMG, 0.0, 0.0)
    explorer._add_image_and_update_widget(TILE_IMG, 5000.0, 0.0)
    assert explorer._memory_banner.isVisible()

    explorer._toolbar.clear_action.trigger()
    assert not explorer._memory_banner.isVisible()
    assert not explorer._tiles
    assert explorer.map_memory_bytes() == 0

    explorer._add_image_and_update_widget(TILE_IMG, 5000.0, 0.0)
    assert len(explorer._tiles) == 1


def test_low_system_memory_blocks_new_location_regardless_of_own_limit(
    qtbot: QtBot,
) -> None:
    """A live system-RAM shortage blocks new tiles even under a generous limit.

    Regression scenario: the map's own limit is a static number, possibly set
    (or defaulted) from whatever RAM was free when the explorer opened.
    Something else on the machine can claim RAM afterwards -- the map's own
    bookkeeping alone would stay well under its limit and keep growing
    regardless. This must be caught independently of the per-map limit.
    """
    explorer = StageExplorer()
    qtbot.addWidget(explorer)
    explorer.show()
    explorer.max_map_memory_mb = 10_000.0  # nowhere near being hit

    low_vm = MagicMock(available=100 * 1024**2)  # 100 MB free
    with patch.object(stage_explorer_mod.psutil, "virtual_memory", return_value=low_vm):
        explorer._add_image_and_update_widget(TILE_IMG, 0.0, 0.0)

    assert not explorer._tiles
    assert explorer.map_memory_bytes() == 0
    assert explorer._memory_banner.isVisible()
    assert "low on free memory" in explorer._memory_banner._label.text()


def test_memory_banner_clears_once_a_location_actually_succeeds(qtbot: QtBot) -> None:
    explorer = StageExplorer()
    qtbot.addWidget(explorer)
    explorer.show()
    explorer.max_map_memory_mb = 10_000.0

    low_vm = MagicMock(available=100 * 1024**2)
    with patch.object(stage_explorer_mod.psutil, "virtual_memory", return_value=low_vm):
        explorer._add_image_and_update_widget(TILE_IMG, 0.0, 0.0)
    assert explorer._memory_banner.isVisible()

    healthy_vm = MagicMock(available=8 * 1024**3)  # 8 GB free
    with patch.object(
        stage_explorer_mod.psutil, "virtual_memory", return_value=healthy_vm
    ):
        explorer._add_image_and_update_widget(TILE_IMG, 5000.0, 0.0)
    assert len(explorer._tiles) == 1
    assert not explorer._memory_banner.isVisible()


def test_map_memory_total_updates_incrementally(qtbot: QtBot) -> None:
    explorer = StageExplorer()
    qtbot.addWidget(explorer)
    explorer.show()
    small = np.zeros((8, 8), dtype=np.uint8)
    large = np.zeros((16, 16), dtype=np.uint16)

    def tiles_bytes() -> int:
        # the zoomed-out overview's share is covered by test_stage_overview.py
        return explorer.map_memory_bytes() - explorer._stage_viewer.overview_nbytes()

    explorer._add_image_and_update_widget(small, 0.0, 0.0, throttle=False)
    assert tiles_bytes() == small.nbytes

    # Replacing a location accounts only for the size difference.
    explorer._add_image_and_update_widget(large, 0.0, 0.0, throttle=False)
    assert tiles_bytes() == large.nbytes

    explorer._add_image_and_update_widget(small, 5000.0, 0.0, throttle=False)
    assert tiles_bytes() == large.nbytes + small.nbytes


def test_map_memory_includes_the_overview(qtbot: QtBot) -> None:
    explorer = StageExplorer()
    qtbot.addWidget(explorer)
    explorer.show()
    explorer._add_image_and_update_widget(TILE_IMG, 0.0, 0.0, throttle=False)

    overview = explorer._stage_viewer.overview_nbytes()
    assert overview > 0  # at least the tile's thumbnail
    assert explorer.map_memory_bytes() == TILE_IMG.nbytes + overview

    explorer._toolbar.clear_action.trigger()
    assert explorer.map_memory_bytes() == 0


def test_tile_allocation_failure_degrades_gracefully(qtbot: QtBot) -> None:
    """A resource failure while adding a tile must not crash the app.

    The map-memory checks only see *system* RAM; GPU texture memory is a
    separate pool on most non-unified-memory hardware, so a genuine
    allocation failure there is a distinct, uncatchable-in-advance failure
    mode. It must degrade the same way as running low on system memory
    (refuse further locations, nothing already drawn is touched) instead of
    propagating and taking the whole app down over one tile.
    """
    explorer = StageExplorer()
    qtbot.addWidget(explorer)
    explorer.show()

    with patch.object(
        StageViewer, "add_image", side_effect=MemoryError("simulated GL failure")
    ):
        explorer._add_image_and_update_widget(TILE_IMG, 0.0, 0.0)  # must not raise

    assert not explorer._tiles
    assert explorer.map_memory_bytes() == 0
    assert explorer._memory_banner.isVisible()

    # and the widget is fully usable again once the failure clears
    explorer._add_image_and_update_widget(TILE_IMG, 0.0, 0.0)
    assert len(explorer._tiles) == 1
    assert not explorer._memory_banner.isVisible()


def test_tile_programming_error_is_not_hidden(qtbot: QtBot) -> None:
    explorer = StageExplorer()
    qtbot.addWidget(explorer)
    explorer.show()

    with (
        patch.object(StageViewer, "add_image", side_effect=ValueError("bad transform")),
        pytest.raises(ValueError, match="bad transform"),
    ):
        explorer._add_image_and_update_widget(TILE_IMG, 0.0, 0.0)


def test_autozoom_on_poll_only_when_the_marker_leaves_the_view(qtbot: QtBot) -> None:
    explorer = StageExplorer()
    qtbot.addWidget(explorer)
    explorer.auto_zoom_to_fit = True
    explorer._stage_viewer.view.camera.set_range(x=(-5e3, 5e3), y=(-5e3, 5e3))

    with patch.object(explorer, "zoom_to_fit") as zoom:
        explorer._on_stage_position_polled(0, 0)
        zoom.assert_not_called()
        explorer._on_stage_position_polled(1e6, 0)
        zoom.assert_called_once()


def test_zoom_to_fit_includes_the_stage_marker(qtbot: QtBot) -> None:
    explorer = StageExplorer()
    qtbot.addWidget(explorer)
    explorer._update_stage_pos_marker(10_000, 0)
    explorer.add_image(TILE_IMG, 0, 0)
    explorer.zoom_to_fit(margin=0)
    rect = explorer._stage_viewer.view.camera.rect
    assert rect.left < 0 and rect.right > 10_000


def test_affine_mirrors_without_rotating(global_mmcore: CMMCorePlus) -> None:
    cam = global_mmcore.getCameraDevice()
    global_mmcore.setProperty(cam, Keyword.Transpose_MirrorX, "1")
    px = global_mmcore.getPixelSizeUm()
    affine = stage_explorer_mod.AffineState(global_mmcore).system_affine
    np.testing.assert_allclose(affine, np.diag([-px, px, 1, 1]))


def test_affine_without_calibration_follows_binning(
    global_mmcore: CMMCorePlus,
) -> None:
    """A preset with only a pixel size scales tiles by it at any binning.

    MMCore scales the preset's default identity affine by binning, which must
    not be mistaken for a calibrated 2 um/pixel affine.
    """
    preset = global_mmcore.getCurrentPixelSizeConfig()
    global_mmcore.setPixelSizeUm(preset, 0.5)
    global_mmcore.setProperty(global_mmcore.getCameraDevice(), Keyword.Binning, 2)
    px = global_mmcore.getPixelSizeUm()
    assert px == pytest.approx(1.0)
    affine = stage_explorer_mod.AffineState(global_mmcore).system_affine
    np.testing.assert_allclose(affine, np.diag([px, px, 1, 1]))


@pytest.mark.parametrize("mirror_x", ["0", "1"])
@pytest.mark.parametrize(
    "linear",
    [
        ((0.5, 0.0), (0.0, 0.5)),  # axis-aligned
        ((0.0, -0.5), (0.5, 0.0)),  # rotated 90 degrees
        ((-0.5, 0.0), (0.0, 0.5)),  # mirrored in x
        ((0.433, -0.25), (0.25, 0.433)),  # rotated 30 degrees
    ],
)
def test_calibrated_affine_is_used_as_is(
    global_mmcore: CMMCorePlus,
    linear: tuple[tuple[float, float], tuple[float, float]],
    mirror_x: str,
) -> None:
    """A calibrated affine already describes the delivered (mirrored) images."""
    preset = global_mmcore.getCurrentPixelSizeConfig()
    (a, b), (c, d) = linear
    global_mmcore.setPixelSizeUm(preset, 0.5)
    global_mmcore.setPixelSizeAffine(preset, [a, b, 0.0, c, d, 0.0])
    cam = global_mmcore.getCameraDevice()
    global_mmcore.setProperty(cam, Keyword.Transpose_MirrorX, mirror_x)
    affine = stage_explorer_mod.AffineState(global_mmcore).system_affine
    np.testing.assert_allclose(affine[:2, :2], np.array(linear))


def test_stale_calibrated_affine_falls_back_to_pixel_size(
    global_mmcore: CMMCorePlus,
) -> None:
    """An affine whose scale disagrees with the pixel size is not trusted."""
    preset = global_mmcore.getCurrentPixelSizeConfig()
    global_mmcore.setPixelSizeUm(preset, 0.5)
    global_mmcore.setPixelSizeAffine(preset, [0.0, -2.0, 0.0, 2.0, 0.0, 0.0])
    affine = stage_explorer_mod.AffineState(global_mmcore).system_affine
    np.testing.assert_allclose(affine, np.diag([0.5, 0.5, 1, 1]))


def test_autozoom_check_is_skipped_when_disabled(qtbot: QtBot) -> None:
    explorer = StageExplorer()
    qtbot.addWidget(explorer)
    explorer.show()
    explorer.auto_zoom_to_fit = False

    with patch.object(explorer, "_is_visual_within_view") as within_view:
        explorer._add_image_and_update_widget(TILE_IMG, 0.0, 0.0)

    within_view.assert_not_called()


# ---------------------------------------------------------------------------
# MapMemoryMenu
# ---------------------------------------------------------------------------


def test_map_memory_defaults_range_bounded_by_total_ram() -> None:
    vm = MagicMock(total=16 * 1024**3, available=4 * 1024**3)
    with patch.object(util_mod.psutil, "virtual_memory", return_value=vm):
        lo, hi, default = util_mod.memory_limit_defaults()
    assert lo == 0.1
    assert hi == 16.0
    assert default == 0.8  # 20% of 4 GB available


def test_map_memory_defaults_floored_under_severe_memory_pressure() -> None:
    """Genuine scarcity shouldn't round the default to nothing.

    The floor keeps the *default* usable under genuine scarcity
    without touching the live per-add check (LOW_SYSTEM_MEMORY_FLOOR_MB),
    which still runs independently of whatever this default gets set to.
    """
    vm = MagicMock(total=16 * 1024**3, available=2 * 1024**3)  # 20% would be 0.4 GB
    with patch.object(util_mod.psutil, "virtual_memory", return_value=vm):
        _, _, default = util_mod.memory_limit_defaults()
    assert default == util_mod.MEMORY_DEFAULT_FLOOR_GB


def test_map_memory_defaults_scale_with_available_ram() -> None:
    """The default follows *available* RAM, not just total.

    Total RAM is only used for the spinbox's upper bound, not the default
    itself, so a machine with a lot of *total* RAM but little currently
    *free* still gets a modest default -- raising it is the user's call, not
    something assumed on the app's behalf just because the hardware could
    technically support it.
    """
    vm = MagicMock(total=64 * 1024**3, available=20 * 1024**3)
    with patch.object(util_mod.psutil, "virtual_memory", return_value=vm):
        lo, hi, default = util_mod.memory_limit_defaults()
    assert (lo, hi) == (0.1, 64.0)
    assert default == 4.0  # 20% of 20 GB available, not of the 64 GB total


def test_map_memory_menu_property_sync_both_directions(qtbot: QtBot) -> None:
    explorer = StageExplorer()
    qtbot.addWidget(explorer)
    menu = explorer._toolbar.map_memory_menu

    # UI -> property
    with qtbot.waitSignal(menu.valueChanged):
        menu._limit_spin.setValue(5.0)
    assert explorer.max_map_memory_mb == 5000.0

    # property -> UI
    # low enough for any machine: the menu's maximum is the total physical RAM
    explorer.max_map_memory_mb = 2500.0
    assert menu.value() == 2.5


def test_map_memory_action_is_instant_popup(qtbot: QtBot) -> None:
    """The whole button opens the menu -- unlike poll, it has no other job.

    poll_stage_action uses MenuButtonPopup because it has a primary action
    distinct from its menu (toggle polling); the split-button look
    communicates that. This button's only job is showing the limit editor,
    so InstantPopup is correct here even though it looks different -- a real
    click isn't simulated (that enters a native event loop that only returns
    once the popup is dismissed, which would hang a headless test), just the
    wiring that produces that behavior.
    """
    explorer = StageExplorer()
    qtbot.addWidget(explorer)
    tb = explorer._toolbar
    memory_btn = tb.widgetForAction(tb.map_memory_action)

    assert memory_btn.popupMode() == QToolButton.ToolButtonPopupMode.InstantPopup
    assert memory_btn.menu() is tb.map_memory_menu


# ------------------------------- MDA positions -------------------------------


def test_positions_to_xy_plain_and_sub_grids() -> None:
    rel = useq.GridRowsColumns(rows=1, columns=2, fov_width=10, fov_height=10)
    edges = useq.GridFromEdges(
        top=10, bottom=0, left=0, right=10, fov_width=10, fov_height=10
    )
    xy = positions_to_xy(
        [
            useq.Position(x=1, y=2),
            useq.Position(),  # no xy: skipped
            useq.Position(x=100, y=100, sequence=useq.MDASequence(grid_plan=rel)),
            useq.Position(sequence=useq.MDASequence(grid_plan=edges)),
        ]
    ).xy
    expected = [(1, 2), (95, 100), (105, 100), *((p.x, p.y) for p in edges)]
    np.testing.assert_allclose(xy, expected)
    assert positions_to_xy([]).xy.shape == (0, 2)


def test_positions_to_xy_skips_grid_without_fov() -> None:
    """A FOV-less area grid has millions of points: never iterate it."""
    poly = useq.GridFromPolygon(
        vertices=[(0, 0), (5000, 0), (5000, 5000)], fov_width=0, fov_height=0
    )
    area = useq.GridWidthHeight(width=5000, height=5000, fov_width=0, fov_height=0)
    xy, n_oversized = positions_to_xy(
        [
            useq.Position(sequence=useq.MDASequence(grid_plan=poly)),
            useq.Position(x=7, y=8, sequence=useq.MDASequence(grid_plan=area)),
        ]
    )
    # the absolute grid is dropped, the relative one falls back to its position
    np.testing.assert_allclose(xy, [(7, 8)])
    # the polygon can't be counted at all (not a valid scan, not reported); useq
    # steps the width/height grid 1 µm at a time: 25 million FOVs, reported
    assert n_oversized == 1


def test_positions_to_xy_counts_oversized_grids() -> None:
    """A grid over MAX_GRID_POINTS is left out and counted (e.g. a small FOV)."""
    small = useq.GridFromEdges(
        top=0, left=0, bottom=40, right=40, fov_width=10, fov_height=10
    )
    big = small.model_copy(update={"bottom": 5000, "right": 5000})
    assert small.num_positions() <= MAX_GRID_POINTS < big.num_positions()
    rel = useq.GridRowsColumns(rows=300, columns=300, fov_width=1, fov_height=1)
    assert rel.num_positions() > MAX_GRID_POINTS

    xy, n_oversized = positions_to_xy(
        [
            useq.Position(sequence=useq.MDASequence(grid_plan=small)),
            useq.Position(sequence=useq.MDASequence(grid_plan=big)),
            useq.Position(x=7, y=8, sequence=useq.MDASequence(grid_plan=rel)),
        ]
    )
    # the big absolute grid is dropped, the relative one shows only its position
    expected = [*((p.x, p.y) for p in small), (7, 8)]
    np.testing.assert_allclose(xy, expected)
    assert n_oversized == 2


@pytest.mark.parametrize(
    "wpp",
    [
        useq.GridRowsColumns(rows=300, columns=300, fov_width=1, fov_height=1),
        useq.RandomPoints(num_points=MAX_GRID_POINTS + 1),
        useq.RandomPoints(num_points=MAX_GRID_POINTS + 1, random_seed=0),
    ],
)
def test_positions_to_xy_plate_counts_oversized_well_grid(
    wpp: useq.MultiPointPlan,
) -> None:
    plan = useq.WellPlatePlan(
        plate=96,
        a1_center_xy=(0, 0),
        selected_wells=np.s_[:1, :2],
        well_points_plan=wpp,
    )
    with patch.object(
        type(wpp), "__iter__", side_effect=AssertionError("oversized grid expanded")
    ):
        xy, n_oversized = positions_to_xy(plan)
    assert n_oversized == 1
    assert len(xy) == 2  # only the well centers


@pytest.mark.parametrize(
    "points",
    [
        useq.GridRowsColumns(rows=3, columns=2, fov_width=100, fov_height=80),
        useq.RandomPoints(num_points=4, fov_width=50, fov_height=50, random_seed=0),
        useq.RandomPoints(num_points=4, fov_width=50, fov_height=50),
        useq.RelativePosition(),
    ],
)
def test_positions_to_xy_plate_matches_useq(points: useq.MultiPointPlan) -> None:
    plan = useq.WellPlatePlan(
        plate=96,
        a1_center_xy=(1000, 2000),
        rotation=3,
        selected_wells=np.s_[:3, :4],
        well_points_plan=points,
    )
    expected = [(p.x, p.y) for p in plan.image_positions]
    xy, n_oversized = positions_to_xy(plan)
    np.testing.assert_allclose(xy, expected, atol=0.01)
    assert n_oversized == 0


def test_stage_explorer_show_mda_positions(qtbot: QtBot) -> None:
    explorer = StageExplorer()
    qtbot.addWidget(explorer)
    markers = explorer._mda_marks.dots
    scene = explorer._stage_viewer.view.scene
    action = explorer._toolbar.show_mda_positions_action

    # on by default, but nothing to show yet
    assert explorer.show_mda_positions
    assert markers.parent is None

    action.trigger()
    assert not explorer.show_mda_positions

    # set while hidden: stored, not expanded
    with patch.object(
        stage_explorer_mod, "positions_to_xy", wraps=stage_explorer_mod.positions_to_xy
    ) as spy:
        explorer.set_mda_positions(
            [useq.Position(x=0, y=0), useq.Position(x=5000, y=0)]
        )
        spy.assert_not_called()

        action.trigger()
        assert explorer.show_mda_positions
        assert markers.parent is scene
        assert spy.call_count == 1
        np.testing.assert_allclose(
            markers._data["a_position"][:, :2], [(0, 0), (5000, 0)]
        )

        # toggling again without new positions doesn't recompute
        action.trigger()
        assert markers.parent is None
        action.trigger()
        assert markers.parent is scene
        assert spy.call_count == 1

    # zoom to fit frames the positions
    explorer.zoom_to_fit()
    rect = explorer._stage_viewer.view.camera.rect
    assert rect.left <= 0 and rect.right >= 5000

    # set while shown: updated now; empty hides
    explorer.set_mda_positions([])
    assert markers.parent is None
    explorer.show_mda_positions = False
    explorer.show_mda_positions = True
    assert markers.parent is None  # empty stays hidden, no stale points

    explorer.set_mda_positions(None)
    assert markers.parent is None


def test_stage_explorer_warns_about_oversized_grids(qtbot: QtBot) -> None:
    """Grids too big to mark get a red note in the map's bottom-left corner."""
    explorer = StageExplorer()
    qtbot.addWidget(explorer)
    explorer.resize(600, 400)
    explorer.show()
    label = explorer._mda_warning_label
    big = useq.GridFromEdges(
        top=0, left=0, bottom=5000, right=5000, fov_width=10, fov_height=10
    )
    oversized = useq.Position(sequence=useq.MDASequence(grid_plan=big))
    explorer.show_mda_positions = True

    explorer.set_mda_positions([useq.Position(x=1, y=2)])
    assert label.isHidden()

    explorer.set_mda_positions([useq.Position(x=1, y=2), oversized])
    assert not label.isHidden()
    assert (
        label.text() == f"1 MDA grid has more than {MAX_GRID_POINTS:,} FOVs: not shown"
    )
    assert label.x() == label.MARGIN
    assert label.y() + label.height() + label.MARGIN == explorer._stage_viewer.height()
    # the other positions are still marked
    assert explorer._mda_marks.dots.parent is explorer._stage_viewer.view.scene

    explorer.set_mda_positions([oversized, oversized])
    assert label.text().startswith("2 MDA grids have")
    # only the warning: no markers to attach
    assert explorer._mda_marks.dots.parent is None

    # on a narrow map it moves above the stage-position label, not over it
    coords = explorer._stage_pos_label
    coords.setText("X: -12345.67 µm  Y: -12345.67 µm")
    assert not label.geometry().intersects(coords.geometry())
    explorer.resize(250, 400)
    assert not label.geometry().intersects(coords.geometry())
    assert label.y() + label.height() == coords.y()
    explorer.resize(1200, 400)
    assert label.y() + label.height() + label.MARGIN == explorer._stage_viewer.height()

    # hidden with the positions, back with them
    explorer.show_mda_positions = False
    assert label.isHidden()
    explorer.show_mda_positions = True
    assert not label.isHidden()

    explorer.set_mda_positions(None)
    assert label.isHidden()


def test_stage_explorer_mda_positions_survive_clear(qtbot: QtBot) -> None:
    explorer = StageExplorer()
    qtbot.addWidget(explorer)
    explorer.set_mda_positions([useq.Position(x=1, y=2)])
    explorer.show_mda_positions = True
    explorer.add_image(IMG, 0, 0)
    explorer._toolbar.clear_action.trigger()
    assert explorer._mda_marks.dots.parent is explorer._stage_viewer.view.scene


def test_stage_marker_follows_a_new_pixel_affine(
    qtbot: QtBot, global_mmcore: CMMCorePlus
) -> None:
    """A new calibration turns the marker without waiting for the stage to move."""
    explorer = StageExplorer()
    qtbot.addWidget(explorer)
    marker = explorer._stage_pos_marker
    assert marker is not None
    preset = global_mmcore.getCurrentPixelSizeConfig()
    global_mmcore.setPixelSizeUm(preset, 0.5)
    global_mmcore.setPixelSizeAffine(preset, [0.0, -0.5, 0.0, 0.5, 0.0, 0.0])
    # (vispy matrices are transposed)
    rotated = [[0.0, 0.5], [-0.5, 0.0]]
    qtbot.waitUntil(lambda: np.allclose(marker.transform.matrix[:2, :2], rotated))


def test_stage_marker_draws_above_mda_positions(qtbot: QtBot) -> None:
    explorer = StageExplorer()
    qtbot.addWidget(explorer)
    assert explorer._stage_pos_marker is not None
    assert explorer._stage_pos_marker.order > explorer._mda_marks.dots.order


def test_mda_positions_outline_the_camera_fov(
    qtbot: QtBot, global_mmcore: CMMCorePlus
) -> None:
    """Each MDA FOV is outlined with the camera ROI and the pixel affine."""
    preset = global_mmcore.getCurrentPixelSizeConfig()
    global_mmcore.setPixelSizeUm(preset, 0.5)
    global_mmcore.setPixelSizeAffine(preset, [0.0, -0.5, 0.0, 0.5, 0.0, 0.0])
    global_mmcore.setROI(0, 0, 40, 20)
    explorer = StageExplorer()
    qtbot.addWidget(explorer)
    explorer.set_mda_positions([useq.Position(x=100, y=200)])
    outlines = explorer._mda_marks.outlines
    assert outlines.parent is explorer._stage_viewer.view.scene

    # 40x20 px at 0.5 µm/px, turned 90°: 10 µm wide, 20 µm tall, as 4 segments
    assert len(outlines.pos) == 8
    np.testing.assert_allclose(
        np.unique(outlines.pos, axis=0), [(95, 190), (95, 210), (105, 190), (105, 210)]
    )

    global_mmcore.setROI(0, 0, 20, 20)
    qtbot.waitUntil(lambda: np.ptp(outlines.pos[:, 1]) == 10)

    explorer.show_mda_positions = False
    assert outlines.parent is None


def test_mda_positions_are_dots_when_too_small_to_outline(qtbot: QtBot) -> None:
    explorer = StageExplorer()
    qtbot.addWidget(explorer)
    explorer.resize(600, 400)
    explorer.show()
    qtbot.waitExposed(explorer)
    explorer.set_mda_positions([useq.Position(x=0, y=0)])
    explorer.set_highlighted_mda_positions([useq.Position(x=0, y=0)])
    marks, highlight = explorer._mda_marks, explorer._mda_highlight
    fov = min(explorer._fov_w_h())
    camera = explorer._stage_viewer.view.camera

    camera.set_range(x=(-fov, fov), y=(-fov, fov))
    for m in (marks, highlight):
        assert m.outlines.visible and not m.dots.visible

    camera.set_range(x=(-1000 * fov, 1000 * fov), y=(-1000 * fov, 1000 * fov))
    for m in (marks, highlight):
        assert m.dots.visible and not m.outlines.visible


def test_highlighted_mda_positions(qtbot: QtBot) -> None:
    """Highlighted positions (e.g. selected in the table) are marked again above."""
    explorer = StageExplorer()
    qtbot.addWidget(explorer)
    scene = explorer._stage_viewer.view.scene
    grid = useq.GridRowsColumns(rows=1, columns=2, fov_width=10, fov_height=10)
    gridded = useq.Position(x=500, y=0, sequence=useq.MDASequence(grid_plan=grid))
    explorer.set_mda_positions([useq.Position(x=0, y=0), gridded])
    dots = explorer._mda_highlight.dots
    assert dots.parent is None

    explorer.set_highlighted_mda_positions([gridded])
    assert dots.parent is scene
    np.testing.assert_allclose(dots._data["a_position"][:, :2], [(495, 0), (505, 0)])
    assert explorer._mda_marks.dots.order < dots.order
    assert explorer._stage_pos_marker is not None
    assert dots.order < explorer._stage_pos_marker.order

    explorer.show_mda_positions = False
    assert dots.parent is None
    explorer.show_mda_positions = True
    assert dots.parent is scene

    explorer.set_highlighted_mda_positions(None)
    assert dots.parent is None


def test_mda_positions_follow_the_mda_table(qtbot: QtBot) -> None:
    """Rows added, edited, unchecked or deleted in the table update the map."""
    from pymmcore_widgets.useq_widgets import PositionTable

    explorer = StageExplorer()
    table = PositionTable()
    qtbot.addWidget(explorer)
    qtbot.addWidget(table)
    table.valueChanged.connect(lambda: explorer.set_mda_positions(table.value()))
    explorer.show_mda_positions = True
    markers = explorer._mda_marks.dots

    def shown() -> list[list[float]]:
        if markers.parent is None:
            return []
        return markers._data["a_position"][:, :2].tolist()

    table.setValue([useq.Position(x=1, y=2), useq.Position(x=3, y=4)])
    assert shown() == [[1, 2], [3, 4]]

    table.table().removeRow(0)
    assert shown() == [[3, 4]]

    table.table().removeRow(0)
    assert shown() == []
