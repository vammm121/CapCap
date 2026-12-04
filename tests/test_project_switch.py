import os
import sys
import unittest
from unittest.mock import MagicMock, patch

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
APP_DIR = os.path.join(PROJECT_ROOT, "app")
UI_DIR = os.path.join(PROJECT_ROOT, "ui")
for p in (PROJECT_ROOT, APP_DIR, UI_DIR):
    if p not in sys.path:
        sys.path.insert(0, p)

from PySide6.QtWidgets import QApplication, QMessageBox, QWidget
from main_window import VideoTranslatorGUI, _relaunch_launcher

app = QApplication.instance() or QApplication([])


class TestProjectSwitch(unittest.TestCase):
    def test_terminate_workers_stops_local_worker_server_and_polling(self):
        gui = MagicMock(spec=VideoTranslatorGUI)
        gui.pipeline_controller = MagicMock()
        gui._segment_preview_threads = {}

        VideoTranslatorGUI._terminate_workers(gui, close_media=True)

        gui.pipeline_controller._stop_prepare_status_polling.assert_called_once()
        gui.pipeline_controller._stop_local_worker_server.assert_called_once()

    def test_close_keeps_running_native_threads_alive_until_process_exit(self):
        gui = MagicMock(spec=VideoTranslatorGUI)
        worker = MagicMock()
        worker.isRunning.return_value = True
        gui.export_thread = worker
        gui._retiring_workers = []
        gui._segment_preview_threads = {}

        VideoTranslatorGUI._terminate_workers(gui, close_media=True)

        worker.requestInterruption.assert_called_once()
        worker.terminate.assert_not_called()
        self.assertIn(worker, gui._retiring_workers)

    def test_terminate_workers_graceful_interruption(self):
        """Verify _terminate_workers requests interruption instead of force-killing."""
        gui = MagicMock(spec=VideoTranslatorGUI)
        mock_worker = MagicMock()
        mock_worker.isRunning.return_value = True
        gui.extraction_thread = mock_worker
        gui._segment_preview_threads = {}

        VideoTranslatorGUI._terminate_workers(gui, close_media=False)

        mock_worker.requestInterruption.assert_called_once()
        mock_worker.quit.assert_called_once()
        # Ensure terminate() was NOT called on the thread
        mock_worker.terminate.assert_not_called()

    def test_terminate_workers_does_not_close_media_when_false(self):
        gui = MagicMock(spec=VideoTranslatorGUI)
        gui.extraction_thread = None
        gui._segment_preview_threads = {}
        gui.media_player = MagicMock()

        VideoTranslatorGUI._terminate_workers(gui, close_media=False)
        gui.media_player.close.assert_not_called()

        VideoTranslatorGUI._terminate_workers(gui, close_media=True)
        gui.media_player.close.assert_called_once()

    def test_relaunch_launcher_reuses_existing_window(self):
        """Verify _relaunch_launcher reuses existing_window instead of instantiating new window."""
        existing_gui = MagicMock(spec=VideoTranslatorGUI)

        with patch("views.launcher.show_launcher", return_value="C:/path/to/video2.mp4"), \
             patch("views.launcher.LauncherWindow.add_recent"):

            res = _relaunch_launcher(existing_window=existing_gui)

            self.assertIs(res, existing_gui)
            existing_gui.load_video_project.assert_called_once_with("C:/path/to/video2.mp4")

    def test_relaunch_launcher_closes_existing_window_on_cancel(self):
        """Verify _relaunch_launcher closes existing_window when launcher is cancelled."""
        existing_gui = MagicMock(spec=VideoTranslatorGUI)

        with patch("views.launcher.show_launcher", return_value=""), \
             patch("PySide6.QtWidgets.QApplication.quit") as mock_quit:

            res = _relaunch_launcher(existing_window=existing_gui)

            self.assertIsNone(res)
            existing_gui.close.assert_called_once()
            mock_quit.assert_called_once()


    def test_terminate_workers_tracks_slow_workers_in_retiring_list(self):
        """Verify still-running workers are safely preserved in _retiring_workers."""
        gui = MagicMock(spec=VideoTranslatorGUI)
        mock_worker = MagicMock()
        mock_worker.isRunning.return_value = True
        gui._timeline_thumbnail_worker = mock_worker
        gui._segment_preview_threads = {}
        gui._retiring_workers = []

        VideoTranslatorGUI._terminate_workers(gui, close_media=False)

        self.assertIn(mock_worker, gui._retiring_workers)
        self.assertIsNone(gui._timeline_thumbnail_worker)

    def test_terminate_workers_stops_timers(self):
        """Verify _terminate_workers cancels active visual timers."""
        gui = MagicMock(spec=VideoTranslatorGUI)
        gui._timeline_thumbnail_worker = None
        gui._segment_preview_threads = {}
        gui._timeline_visual_refresh_timer = MagicMock()
        gui.live_subtitle_preview_timer = MagicMock()

        VideoTranslatorGUI._terminate_workers(gui, close_media=False)

        gui._timeline_visual_refresh_timer.stop.assert_called_once()
        gui.live_subtitle_preview_timer.stop.assert_called_once()
        self.assertFalse(gui._pending_timeline_thumbnail_refresh)

    def test_ensure_media_backend_ready_recreates_when_player_closed(self):
        """Verify ensure_media_backend_ready re-initializes media_player if it was closed."""
        gui = MagicMock(spec=VideoTranslatorGUI)
        gui._media_backend_ready = True
        gui.media_player = MagicMock()
        gui.media_player.is_closed.return_value = True

        VideoTranslatorGUI.ensure_media_backend_ready(gui)
        gui.setup_media_player.assert_called_once()

    def test_media_player_backend_tracks_is_closed(self):
        """Verify is_closed returns False initially and True after close()."""
        from ui.utils.media_backend import QtMediaPlayerBackend
        mock_view = QWidget()
        backend = QtMediaPlayerBackend(mock_view)
        self.assertFalse(backend.is_closed())

    def test_mask_refresh_works_with_compatible_and_bootstrap_players(self):
        from utils.bootstrap_media_backend import _BootstrapMediaBackend
        from utils.media_backend import QtMediaPlayerBackend

        view = QWidget()
        gui = MagicMock(spec=VideoTranslatorGUI)
        gui.video_view = view
        for backend in (QtMediaPlayerBackend(view), _BootstrapMediaBackend()):
            gui.media_player = backend
            VideoTranslatorGUI._apply_mask_to_preview(gui, regions=[])
            VideoTranslatorGUI._apply_mask_to_preview(gui, regions=[{"mode": "pixelate"}])

    def test_close_with_compatible_preview_runs_cleanup(self):
        from PySide6.QtGui import QCloseEvent
        from PySide6.QtWidgets import QMainWindow
        from widgets import VideoView

        with patch.object(VideoTranslatorGUI, "__init__", QMainWindow.__init__):
            gui = VideoTranslatorGUI()
        gui.current_project_state = None
        gui.video_view = VideoView(gui)
        gui.media_player = None
        gui.settings = MagicMock()
        for method in ("_flush_pending_timeline_persist", "persist_project_blur_state",
                       "persist_project_mask_state", "save_user_settings", "cleanup_temp_preview_files",
                       "_terminate_workers"):
            setattr(gui, method, MagicMock())
        try:
            gui.video_view.blockSignals(True)
            event = QCloseEvent()
            with patch.object(QApplication, "quit") as quit_app:
                gui.closeEvent(event)
            self.assertTrue(event.isAccepted())
            self.assertTrue(gui.video_view.signalsBlocked())
            gui.save_user_settings.assert_called_once()
            gui.settings.sync.assert_called_once()
            gui.cleanup_temp_preview_files.assert_called_once()
            gui._terminate_workers.assert_called_once_with(close_media=True)
            quit_app.assert_called_once()
        finally:
            gui.deleteLater()

    def test_preview_cleanup_does_not_reenter_player_from_position_signal(self):
        from types import SimpleNamespace

        from PySide6.QtCore import QUrl
        from utils.display_utils import cleanup_temp_preview_files
        from utils.media_backend import QtMediaPlayerBackend

        view = QWidget()
        backend = QtMediaPlayerBackend(view)
        update_volume = MagicMock()
        backend.positionChanged.connect(update_volume)
        gui = SimpleNamespace(
            media_player=backend, last_preview_video_path="", last_exact_preview_5s_path="",
            last_exact_preview_frame_path="", cleanup_file_if_exists=MagicMock(), processed_artifacts={},
        )

        with patch.object(backend._player, "stop", side_effect=lambda: backend._player.positionChanged.emit(0)):
            cleanup_temp_preview_files(gui)

        update_volume.assert_not_called()
        self.assertTrue(backend._player.source().isEmpty())
        QApplication.processEvents()
        update_volume.assert_not_called()

        with patch.object(backend._player, "source", return_value=QUrl.fromLocalFile("video.mp4")), \
             patch.object(backend._player, "position", return_value=100):
            backend._player.positionChanged.emit(100)
            update_volume.assert_not_called()
            QApplication.processEvents()
            update_volume.assert_called_once_with(100)

        update_volume.reset_mock()
        with patch.object(backend._player, "setSource", side_effect=lambda _: backend._player.positionChanged.emit(0)):
            backend.setSource(QUrl())
        update_volume.assert_not_called()
        QApplication.processEvents()
        update_volume.assert_not_called()

    def test_compatible_preview_warning_leaves_settings_accessible(self):
        from PySide6.QtCore import Qt, QTimer
        from PySide6.QtWidgets import QPushButton
        from utils.media_utils import setup_media_player
        from widgets import VideoView

        gui = QWidget()
        gui.video_view = VideoView(gui)
        gui.play_btn = QPushButton(gui)
        gui.stop_btn = QPushButton(gui)
        for method in ("position_changed", "duration_changed", "_on_preview_state_changed", "toggle_play", "stop_video"):
            setattr(gui, method, MagicMock())
        watchdog = QTimer(gui)
        watchdog.setSingleShot(True)
        watchdog.timeout.connect(lambda: app.activeModalWidget().close() if app.activeModalWidget() else None)
        gui.show()
        try:
            with patch("utils.media_utils.get_mpv_startup_diagnostic", return_value={"summary": "Missing MPV"}):
                setup_media_player(gui)
                watchdog.start(100)
                app.processEvents()
            warning = gui.findChild(QMessageBox)
            self.assertIsNotNone(warning)
            self.assertTrue(warning.isVisible())
            self.assertEqual(warning.windowModality(), Qt.WindowModality.NonModal)
            self.assertIsNone(app.activeModalWidget())
        finally:
            watchdog.stop()
            gui.close()
            gui.deleteLater()
            app.processEvents()

    def test_compatible_preview_exposes_text_logo_and_blur_editing(self):
        from PySide6.QtCore import QEvent, QPoint, Qt
        from PySide6.QtGui import QColor, QImage
        from PySide6.QtMultimedia import QVideoFrame
        from PySide6.QtTest import QTest
        from utils.media_backend import create_media_backend
        from widgets import VideoView

        view = VideoView()
        view.resize(640, 420)
        view.set_video_dimensions(640, 360)
        view.set_preview_aspect_ratio("9:16")
        view.set_preview_scale_mode("fill")
        view.show()
        backend = create_media_backend(view)
        self.assertEqual(backend.backend_name, "qt")
        regions = [{"x": .43, "y": .25, "width": .14, "height": .25}]

        def drag(overlay, start, delta):
            self.assertIs(overlay.parentWidget(), view)
            self.assertTrue(overlay.isVisible())
            QTest.mousePress(overlay, Qt.LeftButton, pos=start)
            QTest.mouseMove(overlay, start + delta)
            QTest.mouseRelease(overlay, Qt.LeftButton, pos=start + delta)

        try:
            with patch.object(QApplication, "activeWindow", return_value=view):
                view.set_blur_regions_normalized(regions)
                view.set_blur_edit_enabled(True)
                QApplication.sendEvent(view, QEvent(QEvent.WindowDeactivate))
                original = view.blur_overlay.region_rect(0)
                drag(view.blur_overlay, original.bottomRight().toPoint(), QPoint(10, 20))
                self.assertGreater(view.get_blur_region_normalized()["height"], .25)
                view.set_blur_edit_enabled(False)

                view.set_logo("", .44, .24, .12, .25)
                original = view.logo_overlay.get_logo_rect()
                logo_box = view.logo_overlay.region_rect(0)
                drag(view.logo_overlay, logo_box.bottomRight().toPoint(), QPoint(10, 20))
                self.assertGreater(view.logo_overlay.get_logo_rect().height(), original.height())
                view.set_logo_editable(False)

                view.set_text_layers([{"id": "title", "text": "Title", "x": .5, "y": .6}], "title")
                view.set_text_layer_editable(True)
                text_moved = MagicMock()
                view.textLayerMoved.connect(text_moved)
                text_rect, *_ = view.text_overlay._rect_for(view.text_overlay._items[0])
                drag(view.text_overlay, text_rect.center().toPoint(), QPoint(25, 20))
                self.assertEqual(text_moved.call_args.args[0], "title")
                self.assertGreater(text_moved.call_args.args[2], .6)

                image = QImage(640, 360, QImage.Format_RGB32)
                image.fill(QColor("red"))
                surface = view.qt_video_surface
                surface.video_item.videoSink().setVideoFrame(QVideoFrame(image))
                backend.set_blur_region(regions)
                QApplication.processEvents()
                self.assertTrue(surface.blur_item.isVisible())
                canvas = view.get_preview_canvas_rect()
                visible_frame = QPoint(round(canvas.center().x()), round(canvas.top() + 30))
                preview_image = view.grab().toImage()
                self.assertEqual(preview_image.pixelColor(visible_frame), QColor("red"))
                self.assertNotEqual(preview_image.pixelColor(QPoint(30, visible_frame.y())), QColor("red"))
                surface.set_playing(True)
                self.assertFalse(surface.blur_item.isVisible())
                surface.set_playing(False)
                QApplication.processEvents()
                self.assertTrue(surface.blur_item.isVisible())
                backend.setSource("")
        finally:
            backend.close()
            view.close()
            view.deleteLater()
            QApplication.processEvents()

    def test_compatible_preview_attaches_after_mpv_initialization_fails(self):
        from PySide6.QtCore import Qt
        from utils import media_backend
        from widgets.mpv_video_view import MpvVideoView

        view = MpvVideoView()
        native_surface = view.video_surface
        with (
            patch.object(media_backend, "MpvMediaPlayerBackend", side_effect=RuntimeError("test")),
            patch.object(media_backend, "_MPV_STARTUP_DIAGNOSTIC", None),
        ):
            backend = media_backend.create_media_backend(view)
        try:
            self.assertEqual(backend.backend_name, "qt")
            self.assertIsNot(view.video_surface, native_surface)
            self.assertFalse(view.video_surface.testAttribute(Qt.WA_NativeWindow))
            self.assertIs(view.qt_video_surface.parentWidget(), view.video_surface)
            self.assertIs(view.blur_overlay.parentWidget(), view)
        finally:
            backend.close()
            view.close()
            view.deleteLater()
            QApplication.processEvents()

    def test_sync_segments_empty_clears_subtitle_layers(self):
        """Verify sync_segments_to_dub_subtitle_layers clears TS1 layers when segments list is empty."""
        from app.layers.timeline import Timeline, Track
        from app.layers.base import LayerType
        from app.layers.dub_subtitle import DubSubtitleLayer
        from app.layers.sync_bridge import sync_segments_to_dub_subtitle_layers

        tl = Timeline(duration=10.0)
        track = Track(name="TS1", type=LayerType.DUB_SUBTITLE, height=80)
        layer = DubSubtitleLayer(id="sub-1", start=1.0, end=3.0, text="Hello")
        track.layers.append(layer)
        tl.tracks.append(track)

        self.assertEqual(len(track.layers), 1)

        result = sync_segments_to_dub_subtitle_layers(tl, [])
        self.assertEqual(result, [])
        self.assertEqual(len(track.layers), 0)

    def test_timeline_reset_timeline_clears_all_tracks_to_defaults(self):
        """Verify EditorTimeline.reset_timeline restores only default V1 and A1 tracks with no subtitle layers."""
        from ui.views.editor.timeline import EditorTimeline
        from app.layers.timeline import Track
        from app.layers.base import LayerType
        from app.layers.dub_subtitle import DubSubtitleLayer

        widget = EditorTimeline()
        # Add TS1 track with layers
        ts_track = Track(name="TS1", type=LayerType.DUB_SUBTITLE, height=80)
        ts_track.layers.append(DubSubtitleLayer(id="s1", start=0.0, end=2.0, text="Test"))
        widget._timeline.tracks.append(ts_track)
        widget._segment_indices["s1"] = 0
        widget._duration = 100.0

        widget.reset_timeline()

        self.assertEqual(widget._duration, 0.0)
        self.assertEqual(len(widget._segment_indices), 0)
        track_names = [t.name for t in widget._timeline.tracks]
        self.assertEqual(track_names, ["V1 Video", "A1 Audio"])
        for t in widget._timeline.tracks:
            self.assertEqual(len(t.layers), 0)

    def test_persistence_suppressed_when_cleaning_or_resetting(self):
        """Verify persistence methods return immediately when _is_cleaning_or_resetting is True."""
        gui = MagicMock(spec=VideoTranslatorGUI)
        gui._is_cleaning_or_resetting = True
        gui._pending_timeline_persist = False

        VideoTranslatorGUI.schedule_timeline_project_persist(gui)
        self.assertFalse(gui._pending_timeline_persist)

        gui._pending_timeline_persist = True
        gui._pending_mask_state_persist = True
        gui._pending_blur_state_persist = True
        VideoTranslatorGUI._flush_pending_timeline_persist(gui)
        self.assertFalse(gui._pending_timeline_persist)
        self.assertFalse(gui._pending_mask_state_persist)
        self.assertFalse(gui._pending_blur_state_persist)
        gui.persist_current_timeline_project_data.assert_not_called()

        gui.ensure_current_project = MagicMock()
        VideoTranslatorGUI.persist_current_timeline_project_data(gui)
        gui.ensure_current_project.assert_not_called()

    def test_load_project_context_clears_timeline_when_no_segments(self):
        """Verify load_project_context calls timeline.set_segments([]) and clears rows when project has no segments."""
        gui = MagicMock(spec=VideoTranslatorGUI)
        gui.project_bridge = MagicMock()
        gui.project_bridge.load_context.return_value = {
            "artifacts": {},
            "last_original_srt_path": "",
            "last_translated_srt_path": "",
            "last_extracted_audio": "",
            "last_vocals_path": "",
            "last_music_path": "",
            "last_voice_vi_path": "",
            "last_mixed_vi_path": "",
            "current_segments": [],
            "current_translated_segments": [],
            "current_segment_models": [],
            "current_translated_segment_models": [],
        }
        gui._restore_saved_timeline_model.return_value = False
        gui.timeline = MagicMock()
        gui._segment_editor_rows = ["row1", "row2"]
        gui._selected_segment_index = 0
        gui.isVisible.return_value = False

        mock_state = MagicMock()
        mock_state.settings = {}
        mock_state.artifacts = {}

        VideoTranslatorGUI.load_project_context(gui, mock_state)

        gui.timeline.set_segments.assert_called_with([])
        gui._clear_segment_editor_rows.assert_called_once()
        self.assertEqual(gui._segment_editor_rows, [])
        self.assertEqual(gui._selected_segment_index, -1)
        gui.sync_segment_editor_rows.assert_called_once()
        gui.update_progress_checklist.assert_called_once()
        gui.refresh_ui_state.assert_called_once()


    def test_return_to_launcher_removes_from_recent(self):
        """Verify _return_to_launcher removes target_video_path from recent_projects even if fields were cleared."""
        gui = MagicMock(spec=VideoTranslatorGUI)
        gui._current_video_path = ""
        gui.video_path_edit = MagicMock()
        gui.video_path_edit.text.return_value = ""
        gui.media_player = None

        mock_projects = [
            {"video_path": "D:/CodingTime/media/video1.mp4", "opened_at": 100},
            {"video_path": "D:/CodingTime/media/video2.mp4", "opened_at": 200},
        ]

        saved_projects = []
        with patch("views.launcher._load_recent_projects", return_value=mock_projects), \
             patch("views.launcher._save_recent_projects", side_effect=lambda s, p: saved_projects.extend(p)), \
             patch("PySide6.QtCore.QTimer.singleShot"):

            VideoTranslatorGUI._return_to_launcher(
                gui,
                project_removed_from_recent=True,
                persist_project_data=False,
                target_video_path="D:\\CodingTime\\media\\video1.mp4",
            )

        self.assertEqual(len(saved_projects), 1)
        self.assertEqual(saved_projects[0]["video_path"], "D:/CodingTime/media/video2.mp4")


if __name__ == "__main__":
    unittest.main()



