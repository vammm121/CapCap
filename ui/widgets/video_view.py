"""Qt video surface using the same editor overlays as the MPV preview."""

from PySide6.QtCore import QRectF, QSizeF, Qt, QTimer
from PySide6.QtGui import QImage, QPainter, QPixmap
from PySide6.QtMultimedia import QVideoFrame
from PySide6.QtMultimediaWidgets import QGraphicsVideoItem
from PySide6.QtWidgets import QFrame, QGraphicsScene, QGraphicsView

from .mpv_video_view import MpvVideoView


class QtVideoSurface(QGraphicsView):
    """Draw decoded video normally and composite Blur only on the paused frame."""

    def __init__(self, view):
        super().__init__(view.video_surface)
        self.preview = view
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setFrameShape(QFrame.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setStyleSheet("background: black; border: none;")
        scene = QGraphicsScene(self)
        self.setScene(scene)
        self.video_item = QGraphicsVideoItem()
        self.video_item.setAspectRatioMode(Qt.IgnoreAspectRatio)
        scene.addItem(self.video_item)
        self.blur_item = scene.addPixmap(QPixmap())
        self.blur_item.setZValue(1)
        self._regions = []
        self._playing = False
        self._blur_timer = QTimer(self)
        self._blur_timer.setSingleShot(True)
        self._blur_timer.timeout.connect(self._render_blur)
        self.video_item.videoSink().videoFrameChanged.connect(self._schedule_blur)

    def _video_rect(self):
        origin = self.preview.video_surface.geometry().topLeft()
        return self.preview.get_video_content_rect().translated(-origin.x(), -origin.y())

    def sync_geometry(self):
        self.setGeometry(self.preview.video_surface.rect())
        # The frame-free viewport takes this size on show. Its current size
        # can still be the default while the player is being initialized.
        self.scene().setSceneRect(QRectF(self.rect()))
        rect = self._video_rect()
        self.video_item.setPos(rect.topLeft())
        self.video_item.setSize(QSizeF(rect.width(), rect.height()))
        self._schedule_blur()

    def set_playing(self, playing):
        self._playing = playing
        self._schedule_blur()

    def set_blur_regions(self, regions):
        self._regions = [regions] if isinstance(regions, dict) else list(regions or [])
        self._schedule_blur()

    def clear_frame(self):
        self.video_item.videoSink().setVideoFrame(QVideoFrame())
        self.blur_item.setPixmap(QPixmap())

    def _schedule_blur(self, *_):
        if self._playing or not self._regions:
            self._blur_timer.stop()
            self.blur_item.hide()
        elif not self._blur_timer.isActive():
            self._blur_timer.start(0)

    def _render_blur(self):
        frame = self.video_item.videoSink().videoFrame()
        if not frame.isValid() or self.viewport().size().isEmpty():
            self.blur_item.hide()
            return
        source = frame.toImage()
        if source.isNull():
            self.blur_item.hide()
            return

        display = self._video_rect()
        image = QImage(self.viewport().size(), QImage.Format_ARGB32_Premultiplied)
        image.fill(Qt.transparent)
        painter = QPainter(image)
        painter.setRenderHint(QPainter.SmoothPixmapTransform)
        painter.drawImage(display, source)
        painter.end()

        result = QImage(image.size(), image.format())
        result.fill(Qt.transparent)
        painter = QPainter(result)
        for region in self._regions:
            region_rect = QRectF(
                display.x() + float(region["x"]) * display.width(),
                display.y() + float(region["y"]) * display.height(),
                float(region["width"]) * display.width(),
                float(region["height"]) * display.height(),
            )
            rect = region_rect.toAlignedRect().intersected(image.rect())
            if rect.isEmpty():
                continue
            crop = image.copy(rect)
            pixelate = bool(region.get("pixelate", False))
            strength = region.get("pixelate_size", 12) if pixelate else region.get("blur_strength", 20)
            size = max(2, int(strength))
            transform = Qt.FastTransformation if pixelate else Qt.SmoothTransformation
            small = crop.scaled(max(1, rect.width() // size), max(1, rect.height() // size),
                                Qt.IgnoreAspectRatio, transform)
            painter.setOpacity(max(0.0, min(1.0, float(region.get("blur_opacity", 1.0)))))
            painter.drawImage(rect.topLeft(), small.scaled(rect.size(), Qt.IgnoreAspectRatio, transform))
        painter.end()
        self.blur_item.setPixmap(QPixmap.fromImage(result))
        self.blur_item.show()


class VideoView(MpvVideoView):
    """Editor preview with a compatible Qt decoder."""

    def __init__(self, parent=None):
        super().__init__(parent, native_surface=False)
        self.attach_qt_video_surface()
