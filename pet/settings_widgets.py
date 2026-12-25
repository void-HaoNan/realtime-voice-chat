# -*- coding: utf-8 -*-
"""Modern settings 控件库：可复用的设置控件、装配脚手架及配套常量/helper。

从 modern_settings_dialog.py 纯机械搬移（只搬代码 + 改 import，不改逻辑/行为/样式）。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import shiboken6

from PySide6.QtCore import QEvent, QFileInfo, QObject, QPoint, QPointF, QRect, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QColor, QFontDatabase, QImageReader, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (
    QAbstractButton,
    QAbstractItemView,
    QApplication,
    QBoxLayout,
    QColorDialog,
    QDoubleSpinBox,
    QFileDialog,
    QFileIconProvider,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QLayout,
    QMenu,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QStackedWidget,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from .config import (
    DEFAULT_QUICK_LAUNCH_APPS,
)
from .context_menus.icons import (
    CUSTOM_ICON_SUFFIXES,
    THEMED_ICON_REQUEST,
    vector_widget_icon,
)
from .context_menus.quick_launch import fitted_application_icon


def _system_font_families() -> tuple[str, ...]:
    """缓存系统字体族列表。

    macOS 上 QFontDatabase.families() 走 CoreText 枚举，首次调用可达数百 ms，
    设置窗口每次打开都重建实例，同步枚举会明显拖慢打开速度。
    """
    if _system_font_families._cache is None:
        _system_font_families._cache = tuple(QFontDatabase.families())
    return _system_font_families._cache

_system_font_families._cache = None

def _system_dark() -> bool:
    """按系统调色板判断深色模式（QSS 的 color 不自动级联到子控件，
    深色系统下未显式设 color 的控件会落到 palette 白字，白底上看不清）。"""
    from PySide6.QtGui import QGuiApplication
    return QGuiApplication.palette().window().color().lightness() < 128

BROWSER_CONTROL_SPEC = {
    "field_height": 32,
    "border": "#cfd4da",
    "border_hover": "#aeb6c0",
    "focus": "#0a84ff",
    "radius": 7,
    "scrollbar_width": 8,
}

#: 侧栏 14 域（标签, 图标名）：2026-12-25 统一语义图标——每个域一枚唯一画法，
#: 同一 16 单位单色描边语言；不再让多个域共用 ``chat`` / ``template``。
SETTINGS_DOMAIN_NAV = (
    ("常规", "settings"),        # 齿轮：系统级偏好
    ("桌宠", "pet"),             # 爪印：桌宠本体
    ("互动", "interaction"),     # 点击光标：互动反馈
    ("菜单", "application"),     # 四圆点应用板：右键菜单与快捷启动
    ("功能", "modules"),         # 四宫格模块：功能模块开关
    ("AI 与对话", "chat"),        # 对话气泡：人设与对话体验
    # 2026-12-18 信息架构改版：模型 / API 配置集中到独立侧栏域（紧随 AI 与对话）；
    # 2026-12-25 语音识别/合成迁入「语音对话」，本域只剩对话模型相关。
    ("模型与 API", "chip"),       # 芯片：模型与接口
    # 2026-12-19 信息架构改版（Q6 A）：记忆从「AI 与对话」域末尾迁出成独立侧栏域。
    ("记忆", "memory"),          # 笔记本：记忆条目
    ("自动化与联动", "automation"),  # 节点连线：自动化流转
    ("语音", "sound"),           # 扬声器：语音报时与节日播报
    # 2026-12-17 用户指令改版：语音对话从「语音」域迁出成独立域（一步直达）；
    # 2026-12-25 起改用麦克风图标，与「语音」（扬声器）区分开。
    ("语音对话", "mic"),          # 麦克风：对着麦说话
    ("文件识别", "file"),         # 文档：拖文件解读
    ("插件", "plugin"),          # 插头：插件扩展
    ("更新", "update"),          # 循环箭头：更新
)

BROWSER_CONTROL_STYLESHEET = """
QLineEdit, QSpinBox, QDoubleSpinBox, QPlainTextEdit {
    background: #ffffff;
    color: #202124;
    border: 1px solid #cfd4da;
    border-radius: 7px;
    padding: 4px 8px;
    selection-background-color: #0a84ff;
    selection-color: #ffffff;
}
QLineEdit, QSpinBox, QDoubleSpinBox { min-height: 20px; }
QLineEdit:hover, QSpinBox:hover, QDoubleSpinBox:hover, QPlainTextEdit:hover {
    border-color: #aeb6c0;
}
QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QPlainTextEdit:focus {
    border: 2px solid #0a84ff;
    padding: 3px 7px;
}
QSpinBox::up-button, QDoubleSpinBox::up-button {
    width: 18px;
    border: none;
    border-left: 1px solid #e3e5e8;
    border-bottom: 1px solid #eceef0;
    border-top-right-radius: 6px;
}
QSpinBox::down-button, QDoubleSpinBox::down-button {
    width: 18px;
    border: none;
    border-left: 1px solid #e3e5e8;
    border-bottom-right-radius: 6px;
}
QScrollBar:vertical {
    width: 8px;
    margin: 0;
    background: transparent;
}
QScrollBar::handle:vertical {
    min-height: 24px;
    margin: 1px;
    background: #c4c8cc;
    border-radius: 4px;
}
QScrollBar::handle:vertical:hover { background: #9fa5ab; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }
QScrollBar:horizontal {
    height: 8px;
    margin: 0;
    background: transparent;
}
QScrollBar::handle:horizontal {
    min-width: 24px;
    margin: 1px;
    background: #c4c8cc;
    border-radius: 4px;
}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal { width: 0; }
"""

def _widget_dark(widget: QWidget | None = None) -> bool:
    current = widget
    while current is not None:
        explicit = current.property("settingsDark")
        if explicit is not None:
            return bool(explicit)
        current = current.parentWidget()
    return _system_dark()

class ToggleSwitch(QAbstractButton):
    """Small native-looking toggle used by settings cards."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedSize(38, 22)

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        track = "#0a84ff" if self.isChecked() else ("#3a3a42" if _widget_dark(self) else "#dedede")
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(track))
        painter.drawRoundedRect(QRectF(0, 1, 38, 20), 10, 10)
        knob_x = 19.0 if self.isChecked() else 2.0
        painter.setBrush(QColor("#ffffff"))
        painter.setPen(QPen(QColor("#c9c9c9"), 0.5))
        painter.drawEllipse(QRectF(knob_x, 2, 18, 18))

IMAGE_NAME_FILTER = "图片文件 (*.png *.jpg *.jpeg *.webp *.bmp *.gif *.tif *.tiff)"

AUDIO_NAME_FILTER = "音频文件 (*.wav *.mp3 *.ogg *.flac *.m4a)"

class ClickSoundPackPicker(QWidget):
    """点击音效包选择器（内置默认/小黄鸭/自定义单文件/自定义文件夹）。"""

    changed = Signal()

    def __init__(self, pack: dict | None = None, parent=None):
        super().__init__(parent)
        self.mode_select = ModernSelect(self, width=170)
        self.mode_select.addItem("默认包", "builtin:default")
        self.mode_select.addItem("小黄鸭包", "builtin:duck")
        self.mode_select.addItem("自定义单文件", "file")
        self.mode_select.addItem("自定义文件夹（随机）", "folder")

        self.file_picker = ResourcePathPicker(
            "", name_filter=AUDIO_NAME_FILTER,
            dialog_title="选择音效文件", parent=self,
        )
        self.folder_picker = ResourcePathPicker(
            "", directory=True, dialog_title="选择音效文件夹", parent=self,
        )

        self.stack = QStackedWidget(self)
        empty_page = QWidget(self)
        self.stack.addWidget(empty_page)         # 0: builtin (hidden)
        self.stack.addWidget(self.file_picker)    # 1: file
        self.stack.addWidget(self.folder_picker)  # 2: folder

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        layout.addWidget(self.mode_select)
        layout.addWidget(self.stack)

        self.mode_select.currentIndexChanged.connect(self._on_mode_changed)
        self.file_picker.edit.textChanged.connect(lambda: self.changed.emit())
        self.folder_picker.edit.textChanged.connect(lambda: self.changed.emit())

        self.set_pack(pack or {})

    def _on_mode_changed(self, index: int) -> None:
        data = self.mode_select.currentData()
        if data == "file":
            self.stack.setCurrentIndex(1)
            self.stack.show()
        elif data == "folder":
            self.stack.setCurrentIndex(2)
            self.stack.show()
        else:
            self.stack.setCurrentIndex(0)
            self.stack.hide()
        self.changed.emit()

    def value(self) -> dict:
        data = str(self.mode_select.currentData() or "builtin:default")
        if data.startswith("builtin:"):
            bid = data.split(":", 1)[1]
            return {"kind": "builtin", "id": bid, "path": ""}
        if data == "file":
            return {"kind": "file", "id": "custom", "path": self.file_picker.text()}
        if data == "folder":
            return {"kind": "folder", "id": "custom", "path": self.folder_picker.text()}
        return {"kind": "builtin", "id": "default", "path": ""}

    def set_pack(self, pack: dict) -> None:
        pack = pack if isinstance(pack, dict) else {}
        kind = str(pack.get("kind") or "builtin").strip().lower()
        pack_id = str(pack.get("id") or "default").strip()
        path = str(pack.get("path") or "")

        if kind == "builtin":
            if pack_id == "duck":
                self.mode_select.setCurrentData("builtin:duck")
            else:
                self.mode_select.setCurrentData("builtin:default")
            self.stack.setCurrentIndex(0)
            self.stack.hide()
        elif kind == "file":
            self.file_picker.setText(path)
            self.mode_select.setCurrentData("file")
            self.stack.setCurrentIndex(1)
            self.stack.show()
        elif kind == "folder":
            self.folder_picker.setText(path)
            self.mode_select.setCurrentData("folder")
            self.stack.setCurrentIndex(2)
            self.stack.show()
        else:
            self.mode_select.setCurrentData("builtin:default")
            self.stack.setCurrentIndex(0)
            self.stack.hide()

class MasonryLayout(QLayout):
    """A true shortest-column layout whose cards retain their image ratios."""

    def __init__(self, parent=None, *, column_count: int = 3, spacing: int = 10):
        super().__init__(parent)
        self.column_count = max(1, int(column_count))
        self._items = []
        self.setSpacing(spacing)
        self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, item) -> None:  # noqa: N802
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int):  # noqa: N802
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index: int):  # noqa: N802
        return self._items.pop(index) if 0 <= index < len(self._items) else None

    def expandingDirections(self):  # noqa: N802
        return Qt.Orientation.Horizontal

    def hasHeightForWidth(self) -> bool:  # noqa: N802
        return True

    def _arrange(self, rect: QRect, *, apply: bool) -> int:
        left, top, right, bottom = self.getContentsMargins()
        width = max(0, rect.width() - left - right)
        gap = self.spacing()
        column_width = max(1, (width - gap * (self.column_count - 1)) // self.column_count)
        heights = [top] * self.column_count
        for item in self._items:
            column = min(range(self.column_count), key=heights.__getitem__)
            widget = item.widget()
            height = widget.heightForWidth(column_width) if widget and widget.hasHeightForWidth() else item.sizeHint().height()
            x = rect.x() + left + column * (column_width + gap)
            y = rect.y() + heights[column]
            if apply:
                item.setGeometry(QRect(x, y, column_width, height))
            heights[column] += height + gap
        return max(heights, default=top) - (gap if self._items else 0) + bottom

    def heightForWidth(self, width: int) -> int:  # noqa: N802
        return self._arrange(QRect(0, 0, max(0, width), 0), apply=False)

    def setGeometry(self, rect: QRect) -> None:  # noqa: N802
        super().setGeometry(rect)
        self._arrange(rect, apply=True)

    def sizeHint(self) -> QSize:  # noqa: N802
        width = 420
        return QSize(width, self.heightForWidth(width))

    def minimumSize(self) -> QSize:  # noqa: N802
        return QSize(300, self.heightForWidth(300))

_IMAGE_PREVIEW_MAX_ITEMS = 200
_IMAGE_PREVIEW_BATCH = 4
_IMAGE_PREVIEW_MAX_SIDE = 512


class MasonryImageCard(QWidget):
    """Aspect-ratio thumbnail with an elided filename caption."""

    def __init__(self, path: Path, parent=None):
        super().__init__(parent)
        self.path = path
        self.pixmap = QPixmap()
        self._decoded = False
        reader = QImageReader(str(path))
        reader.setAutoTransform(True)
        source_size = reader.size()
        self._source_size = source_size if source_size.isValid() else QSize()
        self.setObjectName("masonryImageCard")
        self.setToolTip(path.name)
        self.setAccessibleName(path.name)

    def decode(self) -> bool:
        if self._decoded:
            return not self.pixmap.isNull()
        self._decoded = True
        try:
            reader = QImageReader(str(self.path))
            reader.setAutoTransform(True)
            source_size = reader.size()
            if source_size.isValid():
                if not self._source_size.isValid():
                    self._source_size = source_size
                if max(source_size.width(), source_size.height()) > _IMAGE_PREVIEW_MAX_SIDE:
                    target = QSize(source_size)
                    target.scale(
                        QSize(_IMAGE_PREVIEW_MAX_SIDE, _IMAGE_PREVIEW_MAX_SIDE),
                        Qt.AspectRatioMode.KeepAspectRatio,
                    )
                    reader.setScaledSize(target)
            image = reader.read()
            if not image.isNull():
                self.pixmap = QPixmap.fromImage(image)
        except Exception:
            self.pixmap = QPixmap()
        self.updateGeometry()
        self.update()
        return not self.pixmap.isNull()

    def hasHeightForWidth(self) -> bool:  # noqa: N802
        return True

    def _image_height(self, width: int) -> int:
        if not self.pixmap.isNull() and self.pixmap.width() > 0:
            source_width, source_height = self.pixmap.width(), self.pixmap.height()
        elif self._source_size.isValid() and self._source_size.width() > 0:
            source_width, source_height = self._source_size.width(), self._source_size.height()
        else:
            return 96
        natural = round(width * source_height / source_width)
        return max(72, min(230, natural))

    def heightForWidth(self, width: int) -> int:  # noqa: N802
        return self._image_height(width) + 28

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(120, self.heightForWidth(120))

    def paintEvent(self, event) -> None:  # noqa: N802
        del event
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        image_height = self._image_height(self.width())
        image_rect = QRectF(0, 0, self.width(), image_height)
        clip = QPainterPath()
        clip.addRoundedRect(image_rect, 9, 9)
        painter.setClipPath(clip)
        if self.pixmap.isNull():
            painter.fillRect(image_rect, QColor("#e9ebee"))
        else:
            scaled = self.pixmap.scaled(
                image_rect.size().toSize(), Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                Qt.TransformationMode.SmoothTransformation,
            )
            source_x = max(0, (scaled.width() - self.width()) // 2)
            source_y = max(0, (scaled.height() - image_height) // 2)
            painter.drawPixmap(image_rect.toRect(), scaled, QRect(source_x, source_y, self.width(), image_height))
        painter.setClipping(False)
        painter.setPen(QColor("#d8d8e0" if _widget_dark(self) else "#404348"))
        text = painter.fontMetrics().elidedText(self.path.name, Qt.TextElideMode.ElideRight, max(0, self.width() - 4))
        painter.drawText(QRectF(2, image_height + 5, self.width() - 4, 20), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, text)

class MasonryFlow(QWidget):
    def __init__(self, parent=None, *, column_count: int = 3):
        super().__init__(parent)
        self.setObjectName("imageMasonryFlow")
        self.layout = MasonryLayout(self, column_count=column_count)
        self.cards: list[MasonryImageCard] = []
        self._pending_decode: list[MasonryImageCard] = []
        self._decode_generation = 0

    def set_paths(self, paths: list[Path]) -> None:
        self._decode_generation += 1
        generation = self._decode_generation
        self._pending_decode = []
        while self.layout.count():
            item = self.layout.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()
        self.cards = [MasonryImageCard(path, self) for path in paths]
        for card in self.cards:
            self.layout.addWidget(card)
        self._sync_height()
        self._pending_decode = list(self.cards)
        if self._pending_decode:
            QTimer.singleShot(0, self, lambda: self._decode_next_batch(generation))

    def _decode_next_batch(self, generation: int) -> None:
        if generation != self._decode_generation or not shiboken6.isValid(self):
            return
        decoded = 0
        while self._pending_decode and decoded < _IMAGE_PREVIEW_BATCH:
            card = self._pending_decode.pop(0)
            if not shiboken6.isValid(card):
                continue
            card.decode()
            decoded += 1
        if decoded:
            self._sync_height()
        if self._pending_decode:
            QTimer.singleShot(0, self, lambda: self._decode_next_batch(generation))

    def _sync_height(self) -> None:
        width = max(300, self.width())
        self.setMinimumHeight(self.layout.heightForWidth(width))
        self.updateGeometry()

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._sync_height()

class ImagePreviewDrawer(QFrame):
    """Right-side on-demand image browser; decoding is deferred until opening."""

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.setObjectName("imagePreviewDrawer")
        self.setProperty("surface", "drawer")
        self.title_label = QLabel("图片预览", self)
        self.title_label.setObjectName("imagePreviewTitle")
        self.count_label = QLabel("0 张图片", self)
        self.count_label.setObjectName("imagePreviewCount")
        self.close_button = QPushButton(self)
        self.close_button.setAutoDefault(False)
        self.close_button.setDefault(False)
        self.close_button.setObjectName("imagePreviewClose")
        self.close_button.setFixedSize(28, 28)
        self.close_button.setIcon(vector_widget_icon(self.close_button, "exit", 14))
        self.close_button.setAccessibleName("关闭图片预览")
        self.close_button.clicked.connect(self.hide)
        header = QHBoxLayout()
        header.addWidget(self.title_label)
        header.addWidget(self.count_label)
        header.addStretch(1)
        header.addWidget(self.close_button)
        self.path_label = QLabel(self)
        self.path_label.setObjectName("imagePreviewPath")
        self.path_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.path_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
            | Qt.TextInteractionFlag.TextSelectableByKeyboard)
        self.path_label.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.scroll = QScrollArea(self)
        self.scroll.setObjectName("imagePreviewScroll")
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.flow = MasonryFlow(column_count=3)
        self.scroll.setWidget(self.flow)
        self.empty_label = QLabel("这个目录中没有可预览的图片", self)
        self.empty_label.setObjectName("imagePreviewEmpty")
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(10)
        root.addLayout(header)
        root.addWidget(self.path_label)
        root.addWidget(self.scroll, 1)
        root.addWidget(self.empty_label, 1)
        parent.installEventFilter(self)
        # 抽屉销毁时移除事件过滤器，杜绝宿主持悬空 QObject*（崩溃点漂移根因之一）。
        self.destroyed.connect(self._release_host_filter)
        self.hide()

    def _sync_geometry(self) -> None:
        parent = self.parentWidget()
        if parent is None:
            return
        width = min(480, max(360, round(parent.width() * 0.46)))
        self.setGeometry(parent.width() - width, 0, width, parent.height())

    def _sync_flow_height(self) -> None:
        """0ms 定时回调：flow 高度同步（isValid 守卫，避免延迟回调撞上已销毁对象）。"""
        flow = self.flow
        if shiboken6.isValid(flow):
            flow._sync_height()

    def _release_host_filter(self, _obj=None) -> None:
        """抽屉销毁时从宿主移除事件过滤器，杜绝宿主持悬空 QObject*。

        用 parentWidget() 而非实例属性取值：teardown 期间 Shiboken 可能重包装
        C++ 对象（Python 侧实例属性丢失），parentWidget() 是 C++ 方法、始终可用。
        """
        host = self.parentWidget()
        if host is None:
            return
        try:
            if shiboken6.isValid(host):
                host.removeEventFilter(self)
        except RuntimeError:
            pass  # 宿主已随 Qt C++ 侧销毁：无需再移除

    def eventFilter(self, watched, event) -> bool:  # noqa: N802
        if watched is self.parentWidget() and event.type() in (QEvent.Type.Resize, QEvent.Type.Show):
            self._sync_geometry()
        return super().eventFilter(watched, event)

    def open_directory(self, value: str) -> None:
        directory = Path(str(value or "")).expanduser()
        paths: list[Path] = []
        if directory.is_dir():
            try:
                candidates = sorted(
                    path for path in directory.iterdir()
                    if path.is_file() and path.suffix.lower() in CUSTOM_ICON_SUFFIXES
                )
                paths = candidates[:_IMAGE_PREVIEW_MAX_ITEMS]
            except OSError:
                paths = []
        self.path_label.setText(str(directory))
        self.path_label.setToolTip(str(directory))
        self.count_label.setText(f"{len(paths)} 张图片")
        self.flow.set_paths(paths)
        self.scroll.setVisible(bool(paths))
        self.empty_label.setVisible(not paths)
        self._sync_geometry()
        self.show()
        self.raise_()
        # 以 self 为 context 的 singleShot：抽屉销毁时 Qt 自动取消，不再在已删对象上回调。
        QTimer.singleShot(0, self, self._sync_flow_height)

class ResourcePathPicker(QWidget):
    """Absolute-path field with a native file or directory chooser."""

    def __init__(
        self, value: str, *, directory: bool = False,
        name_filter: str = IMAGE_NAME_FILTER, image_preview: bool = False,
        dialog_title: str | None = None, parent=None,
    ):
        super().__init__(parent)
        self.directory = bool(directory)
        self.name_filter = name_filter
        # 选择对话框标题：默认沿用图片语义（既有调用方不变），非图片用途可覆盖
        # （例如「音乐播放器程序」选 .exe 时不该写「选择图片」）。
        self.dialog_title = str(
            dialog_title or ("选择图片目录" if self.directory else "选择图片")
        )
        self.edit = QLineEdit(self)
        self.edit.setMinimumWidth(250)
        self.edit.setText(str(value))
        self.button = QPushButton("选择…", self)
        self.button.setAutoDefault(False)
        self.button.setDefault(False)
        self.button.setFixedWidth(66)
        self.button.clicked.connect(self.choose)
        path_row = QHBoxLayout()
        path_row.setContentsMargins(0, 0, 0, 0)
        path_row.setSpacing(6)
        path_row.addWidget(self.edit, 1)
        self.preview_button = (
            QPushButton("预览", self) if self.directory and image_preview else None
        )
        if self.preview_button is not None:
            self.preview_button.setAutoDefault(False)
            self.preview_button.setDefault(False)
            self.preview_button.setIcon(vector_widget_icon(self.preview_button, "screen", 14))
            self.preview_button.clicked.connect(self._open_preview)
            path_row.addWidget(self.preview_button)
        path_row.addWidget(self.button)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        layout.addLayout(path_row)
        self.image_preview = None

    def text(self) -> str:
        return self.edit.text().strip()

    def setText(self, value: str) -> None:  # noqa: N802
        self.edit.setText(str(value))

    def choose(self) -> None:
        current = self.text()
        start = current if current else str(Path.home())
        if self.directory:
            selected = QFileDialog.getExistingDirectory(self, self.dialog_title, start)
        else:
            selected, _ = QFileDialog.getOpenFileName(self, self.dialog_title, start, self.name_filter)
        if selected:
            self.setText(str(Path(selected).expanduser().resolve()))

    def _open_preview(self) -> None:
        host = self.window()
        drawer = host.findChild(ImagePreviewDrawer, "imagePreviewDrawer")
        if drawer is None:
            drawer = ImagePreviewDrawer(host)
        drawer.open_directory(self.text())

class ColorSwatchButton(QAbstractButton):
    """Compact painted color well that does not depend on native button CSS."""

    def __init__(self, value: str, parent=None):
        super().__init__(parent)
        self._color = QColor(value)
        self.setFixedSize(36, 32)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("选择颜色")

    def color(self) -> QColor:
        return QColor(self._color)

    def setColor(self, value) -> None:  # noqa: N802
        color = QColor(value)
        self._color = color if color.isValid() else QColor("#ffffff")
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        del event
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(QPen(QColor("#aeb3b8"), 1.0))
        painter.setBrush(self._color)
        painter.drawRoundedRect(QRectF(3.5, 3.5, self.width() - 7.0, self.height() - 7.0), 6, 6)

class ColorPicker(QWidget):
    """Editable #RRGGBB field paired with the native color panel."""

    def __init__(self, value: str, parent=None):
        super().__init__(parent)
        self.edit = QLineEdit(str(value), self)
        self.edit.setFixedWidth(96)
        self.button = ColorSwatchButton(value, self)
        self.button.clicked.connect(self.choose)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        layout.addWidget(self.edit)
        layout.addWidget(self.button)
        self.edit.textChanged.connect(self._sync_swatch)
        self._sync_swatch(self.edit.text())

    def text(self) -> str:
        return self.edit.text().strip()

    def choose(self) -> None:
        initial = QColor(self.text())
        color = QColorDialog.getColor(initial if initial.isValid() else QColor("#ffffff"), self, "选择颜色")
        if color.isValid():
            self.edit.setText(color.name(QColor.NameFormat.HexRgb))

    def _sync_swatch(self, value: str) -> None:
        color = QColor(value)
        if color.isValid():
            self.button.setColor(color)

def _draw_chevron(widget, center_y: float, *, down: bool) -> None:
    painter = QPainter(widget)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    color = QColor("#a8adb4" if _widget_dark(widget) else "#62676d") if widget.isEnabled() else QColor("#aeb2b7")
    painter.setPen(QPen(color, 1.35, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    center_x = widget.width() - 10.0
    offset = 1.8 if down else -1.8
    painter.drawLine(QPointF(center_x - 2.6, center_y - offset), QPointF(center_x, center_y + offset))
    painter.drawLine(QPointF(center_x, center_y + offset), QPointF(center_x + 2.6, center_y - offset))

SETTINGS_POPUP_OBJECT_NAME = "SettingsPopup"

SETTINGS_POPUP_STYLESHEET = """
QMenu#SettingsPopup {
    background: #ffffff;
    color: #202020;
    border: 1px solid #d8d8d8;
    border-radius: 10px;
    padding: 6px;
    font-size: 13px;
}
QMenu#SettingsPopup::item {
    min-height: 22px;
    padding: 4px 28px 4px 12px;
    border-radius: 7px;
}
QMenu#SettingsPopup::item:selected { background: #eeeeee; }
QMenu#SettingsPopup::indicator { width: 0; height: 0; }
"""

_DARK_POPUP_OVERRIDE = """
QMenu#ModernSelectPopup { background: #2a2a30; color: #e4e4e9; border: 1px solid #45454f; }
QMenu#ModernSelectPopup::item { color: #e4e4e9; }
QMenu#ModernSelectPopup::item:selected { background: #3a3a46; }
"""

def settings_popup_stylesheet(widget: QWidget | None = None) -> str:
    style = SETTINGS_POPUP_STYLESHEET
    if _widget_dark(widget):
        style += _DARK_POPUP_OVERRIDE.replace("ModernSelectPopup", SETTINGS_POPUP_OBJECT_NAME)
    return style

def configure_settings_action_popup(menu: QMenu) -> QMenu:
    """Apply the one shared settings popover surface to any menu."""
    menu.setObjectName(SETTINGS_POPUP_OBJECT_NAME)
    menu.setStyleSheet(settings_popup_stylesheet(menu))
    menu.setProperty("menuStyle", "modern")
    menu.setProperty("settingsPopup", True)
    return menu

class SettingsPopupAction(QAction):
    """Logical checked state painted by SettingsPopupMenu on the trailing edge."""

    def __init__(self, text: str, parent=None):
        super().__init__(text, parent)
        self._settings_checkable = False
        self._settings_checked = False

    def setCheckable(self, checkable: bool) -> None:  # noqa: N802
        self._settings_checkable = bool(checkable)
        super().setCheckable(self._settings_checkable)
        if self._settings_checkable:
            super().setChecked(self._settings_checked)
        self.changed.emit()

    def isCheckable(self) -> bool:  # noqa: N802
        return bool(super().isCheckable())

    def setChecked(self, checked: bool) -> None:  # noqa: N802
        self._settings_checked = bool(checked)
        if self._settings_checkable:
            super().setChecked(self._settings_checked)
        self.changed.emit()

    def isChecked(self) -> bool:  # noqa: N802
        return bool(super().isChecked()) if self._settings_checkable else self._settings_checked

class SettingsPopupMenu(QMenu):
    """Shared menu surface for selectors and commands, including right checks."""

    def addAction(self, *args):  # noqa: N802
        if len(args) == 1 and isinstance(args[0], str):
            action = SettingsPopupAction(args[0], self)
            super().addAction(action)
            return action
        return super().addAction(*args)

    def paintEvent(self, event) -> None:  # noqa: N802
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(QPen(
            QColor("#a0a6b0" if _widget_dark(self) else "#454545"),
            1.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
        ))
        for action in self.actions():
            if not action.isVisible() or not action.isCheckable() or not action.isChecked():
                continue
            rect = self.actionGeometry(action)
            x = rect.right() - 17.0
            y = rect.center().y()
            painter.drawLine(QPointF(x - 4, y), QPointF(x - 1, y + 3))
            painter.drawLine(QPointF(x - 1, y + 3), QPointF(x + 5, y - 5))

class SettingsMenuButton(QPushButton):
    """Command-menu trigger with the same anchor and chevron as ModernSelect."""

    def __init__(self, text: str, parent=None):
        super().__init__(text, parent)
        self._popup_menu: QMenu | None = None
        self.setProperty("settingsMenuButton", True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAutoDefault(False)
        self.setDefault(False)
        self.clicked.connect(self.showPopup)

    def setPopupMenu(self, menu: QMenu) -> None:  # noqa: N802
        self._popup_menu = configure_settings_action_popup(menu)

    def popupMenu(self) -> QMenu | None:  # noqa: N802
        return self._popup_menu

    def showPopup(self) -> None:  # noqa: N802
        if self._popup_menu is None or not self.isEnabled():
            return
        self._popup_menu.setMinimumWidth(self.width())
        self._popup_menu.popup(self.mapToGlobal(QPoint(0, self.height() + 4)))

    def paintEvent(self, event) -> None:  # noqa: N802
        super().paintEvent(event)
        _draw_chevron(self, self.height() / 2.0, down=True)

class ModernSelect(QAbstractButton):
    """Custom-painted selector with a Modern-style popover, not a QComboBox."""

    currentIndexChanged = Signal(int)
    aboutToShowPopup = Signal()

    def __init__(self, parent=None, *, width: int = 132):
        super().__init__(parent)
        self._items: list[tuple[str, object]] = []
        self._index = -1
        self._hovered = False
        self._popup: QMenu | None = None
        # 置灰项（能力暂不可用，如非 Windows 的「桌面端界面」）：只影响弹窗里
        # 该项能否被点中。自绘文本区永远是当前值，调用方保证当前值不是置灰项。
        self._disabled: set[int] = set()
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setFixedHeight(BROWSER_CONTROL_SPEC["field_height"])
        self.setFixedWidth(width)
        self.clicked.connect(self.showPopup)

    def addItem(self, text: str, data=None) -> None:  # noqa: N802
        self._items.append((str(text), data))
        if self._index < 0:
            self.setCurrentIndex(0)

    def count(self) -> int:
        return len(self._items)

    def clear(self) -> None:
        self._items.clear()
        self._disabled.clear()
        self._index = -1
        self.setText("")
        self.update()

    def setItemDisabled(self, index: int, disabled: bool = True) -> None:  # noqa: N802
        """置灰单项：弹窗里点不动（平台能力暂不可用，见 docs/SETTINGS-CHANGE-GATES.md §4）。"""
        if not 0 <= index < len(self._items):
            return
        if disabled:
            self._disabled.add(index)
        else:
            self._disabled.discard(index)

    def isItemDisabled(self, index: int) -> bool:  # noqa: N802
        return index in self._disabled

    def itemData(self, index: int):  # noqa: N802
        return self._items[index][1] if 0 <= index < len(self._items) else None

    def itemText(self, index: int) -> str:  # noqa: N802
        return self._items[index][0] if 0 <= index < len(self._items) else ""

    def setItemText(self, index: int, text: str) -> None:  # noqa: N802
        """原地改一项文案（当前项同步刷新显示），供服务商改名实时回显。"""
        if 0 <= index < len(self._items):
            _old, data = self._items[index]
            self._items[index] = (str(text), data)
            if index == self._index:
                self.setText(str(text))
            self.update()

    def setItemData(self, index: int, value, role=None) -> None:  # noqa: N802
        # Foreground roles are unnecessary because the custom popup owns its
        # palette; other calls update the stored data payload.
        if role is None and 0 <= index < len(self._items):
            text, _old = self._items[index]
            self._items[index] = (text, value)

    def findData(self, data) -> int:  # noqa: N802
        for index, (_, item_data) in enumerate(self._items):
            if item_data == data:
                return index
        return -1

    def setCurrentData(self, data) -> None:  # noqa: N802
        index = self.findData(data)
        if index >= 0:
            self.setCurrentIndex(index)

    def setCurrentIndex(self, index: int) -> None:  # noqa: N802
        if not 0 <= index < len(self._items) or index == self._index:
            return
        self._index = index
        self.setText(self._items[index][0])
        self.currentIndexChanged.emit(index)
        self.update()

    def currentIndex(self) -> int:  # noqa: N802
        return self._index

    def currentData(self):  # noqa: N802
        return self._items[self._index][1] if 0 <= self._index < len(self._items) else None

    def currentText(self) -> str:  # noqa: N802
        return self._items[self._index][0] if 0 <= self._index < len(self._items) else ""

    def suggestedWidth(self) -> int:  # noqa: N802
        """装得下最长项文案所需的控件宽度。

        自绘文本区不带省略号（``paintEvent`` 直接 ``drawText`` 到
        ``width() - 34``：左内缩 10 + 右侧 24 留给 chevron），宽度不够就**裁字**。
        调用方加长下拉文案时用本方法取宽度，别再手算固定值。"""
        widest = max(
            (self.fontMetrics().horizontalAdvance(text) for text, _ in self._items),
            default=0,
        )
        return widest + 34

    def popupStyleSheet(self) -> str:  # noqa: N802
        return settings_popup_stylesheet(self)

    def showPopup(self) -> None:  # noqa: N802
        self.aboutToShowPopup.emit()
        popup = self._popup
        if popup is None:
            popup = configure_settings_action_popup(SettingsPopupMenu(self))
            self._popup = popup
        else:
            # Reuse one native popup instead of retaining a new child QMenu on
            # every open. Deleting on close is unsafe here because Qt performs
            # that deletion asynchronously while Python still owns the wrapper.
            popup.clear()
        popup.setMinimumWidth(self.width())
        for index, (text, _) in enumerate(self._items):
            action = popup.addAction(text)
            action.setCheckable(True)
            action.setChecked(index == self._index)
            action.setEnabled(index not in self._disabled)
            action.triggered.connect(
                lambda _checked=False, index=index: self.setCurrentIndex(index)
            )
        popup.popup(self.mapToGlobal(QPoint(0, self.height() + 4)))

    def enterEvent(self, event) -> None:  # noqa: N802
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802
        del event
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        dark = _widget_dark(self)
        bg, border_idle, fg = ("#2e2e35", "#4a4a54", "#e4e4e9") if dark else ("#ffffff", "#cfd4da", "#202124")
        hover_border = "#56565f" if dark else "#aeb6c0"
        border = "#0a84ff" if self.hasFocus() else (hover_border if self._hovered else border_idle)
        painter.setBrush(QColor(bg))
        painter.setPen(QPen(QColor(border), 1.5 if self.hasFocus() else 1.0))
        painter.drawRoundedRect(QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0), 8, 8)
        painter.setPen(QColor(fg))
        painter.drawText(QRectF(10, 0, self.width() - 34, self.height()), Qt.AlignmentFlag.AlignVCenter, self.currentText())
        painter.end()
        _draw_chevron(self, self.height() / 2.0, down=True)

class BrowserSpinBox(QSpinBox):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedWidth(92)

    def paintEvent(self, event) -> None:  # noqa: N802
        super().paintEvent(event)
        _draw_chevron(self, self.height() * 0.29, down=False)
        _draw_chevron(self, self.height() * 0.71, down=True)

class BrowserDoubleSpinBox(QDoubleSpinBox):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedWidth(92)

    def paintEvent(self, event) -> None:  # noqa: N802
        super().paintEvent(event)
        _draw_chevron(self, self.height() * 0.29, down=False)
        _draw_chevron(self, self.height() * 0.71, down=True)

#: 设置行右侧非开关控件槽的基准宽度：槽内所有内联控件统一右对齐，使各行控件右缘齐平。
FORM_CONTROL_COLUMN_WIDTH = 220
#: 向导式表单行（SettingRow(form=True)）左侧标签列固定宽度（对齐首次向导表单）。
FORM_LABEL_COLUMN_WIDTH = 104

#: 说明超过这个字数就把完整原文收进标题行的「?」浮层，行内只留单行省略。
HINT_HELP_THRESHOLD = 24

#: 「?」浮层的固定宽度（设计稿 .pop：320px）。
HINT_POPOVER_WIDTH = 320


class HintPopover(QFrame):
    """设置行完整说明浮层（点标题行的「?」打开；点击别处自动关闭）。"""

    def __init__(self, text: str, parent=None):
        super().__init__(parent, Qt.WindowType.Popup)
        self.setObjectName("hintPopover")
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(0)
        self.label = QLabel(text, self)
        self.label.setObjectName("hintPopoverText")
        self.label.setWordWrap(True)
        self.label.setTextFormat(Qt.TextFormat.PlainText)
        self.label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.label)
        self.setFixedWidth(HINT_POPOVER_WIDTH)
        self.adjustSize()


class ElidedHintLabel(QLabel):
    """单行省略的设置行说明；text() 始终返回完整原文。

    行内只显示一行（超长尾部省略），完整说明由标题行的「?」浮层展示。
    保留 text() 原文是为了既有搜索索引、文案检查和读屏描述不受影响。
    """

    def __init__(self, text: str = "", parent=None):
        super().__init__(parent)
        self._full_text = str(text or "")
        self.setObjectName("settingHint")
        self.setWordWrap(False)
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self._line_height = max(self.fontMetrics().lineSpacing() + 2, 16)
        self.setFixedHeight(self._line_height)
        self._refresh_elision()

    def text(self) -> str:
        return self._full_text

    def setText(self, text: str) -> None:  # noqa: N802 - Qt API
        self._full_text = str(text or "")
        self._refresh_elision()

    def _refresh_elision(self) -> None:
        width = max(0, self.width() - 2)
        shown = ""
        if width > 0 and self._full_text:
            shown = self.fontMetrics().elidedText(
                self._full_text, Qt.TextElideMode.ElideRight, width
            )
        if super().text() != shown:
            super().setText(shown)

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt API
        return QSize(0, self._line_height)

    def minimumSizeHint(self) -> QSize:  # noqa: N802 - Qt API
        return QSize(0, self._line_height)

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt API
        super().resizeEvent(event)
        self._refresh_elision()

    def changeEvent(self, event) -> None:  # noqa: N802 - Qt API
        super().changeEvent(event)
        if event.type() in (QEvent.Type.FontChange, QEvent.Type.StyleChange):
            self._line_height = max(self.fontMetrics().lineSpacing() + 2, 16)
            if (self.minimumHeight() != self._line_height
                    or self.maximumHeight() != self._line_height):
                self.setFixedHeight(self._line_height)
            self._refresh_elision()


class SaveExitButton(QPushButton):
    """侧栏主按钮：实心强调色 + 未保存白点指示。"""

    def __init__(self, text: str, parent=None):
        super().__init__(text, parent)
        self._dirty = False
        self.dirty_dot = QLabel(self)
        self.dirty_dot.setObjectName("saveDirtyDot")
        self.dirty_dot.setFixedSize(8, 8)
        self.dirty_dot.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.dirty_dot.hide()

    def set_dirty(self, dirty: bool) -> None:
        dirty = bool(dirty)
        self._dirty = dirty
        if self.property("unsavedChanges") != dirty:
            self.setProperty("unsavedChanges", dirty)
            style = self.style()
            if style is not None:
                style.unpolish(self)
                style.polish(self)
            self.update()
        self.dirty_dot.setVisible(dirty)
        self._position_dirty_dot()

    def _position_dirty_dot(self) -> None:
        x = max(0, self.width() - 12 - self.dirty_dot.width())
        y = max(0, (self.height() - self.dirty_dot.height()) // 2)
        self.dirty_dot.move(x, y)
        self.dirty_dot.raise_()

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt API
        super().resizeEvent(event)
        self._position_dirty_dot()


class SettingRow(QFrame):
    """A label and hint on the left, with one control aligned to the right."""

    def __init__(self, key: str, title: str, hint: str, control: QWidget, parent=None, *,
                 stacked: bool = False, form: bool = False):
        super().__init__(parent)
        self.setObjectName(f"settingRow_{key}")
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setProperty("stackedControl", stacked)
        self.setProperty("formStyle", bool(form))
        self._form = bool(form)
        label = QLabel(title, self)
        label.setObjectName("settingLabel")
        # 标题给满标题行宽度（用 stretch，见下），常规宽度单行显示；真的换行时
        # _update_title_row_height 同步把标题行加高，绝不裁切（实机截图回归）。
        label.setWordWrap(True)
        label.setToolTip(title)
        hint_label = ElidedHintLabel(hint, self)
        # 行内说明默认收起：每行只保留标题 + 控件，完整说明收进标题行的「?」浮层。
        hint_label.hide()
        label.setBuddy(control)
        if not control.accessibleName():
            control.setAccessibleName(title)
        if hint and not control.accessibleDescription():
            control.setAccessibleDescription(hint)
        # 「已修改」标记 + 单项「改回默认」入口（设置页第三刀）。默认态两者都收起，行的
        # 呈现与改动前逐位一致；样式全部复用既有令牌（标记走 settingHint 的小字、按钮走
        # 通用 QPushButton），不新增 QSS 面。谁点亮由对话框判定，本类只负责呈现。
        self.modified_mark = QLabel("", self)
        self.modified_mark.setObjectName("settingModifiedDot")
        self.modified_mark.setFixedSize(6, 6)
        self.modified_mark.setAccessibleName("已修改")
        self.modified_mark.hide()
        # 长说明的完整原文收进标题行「?」浮层（设计稿：每行只留一行提示）。
        self.help_button = QPushButton("?", self)
        self.help_button.setObjectName("settingHelpButton")
        self.help_button.setFixedSize(18, 18)
        self.help_button.setAutoDefault(False)
        self.help_button.setDefault(False)
        self.help_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.help_button.setToolTip("查看完整说明")
        self.help_button.setAccessibleName(f"查看「{title}」的完整说明")
        self.help_button.clicked.connect(self._toggle_hint_popover)
        self._hint_popover = None
        # 作用域标注（「影响所有桌宠」这类）：从灰说明的末尾拆出来，**挂在标签这一行的右边**。
        # 它与说明那句是两回事——说明讲"这一项做什么"，标注讲"改了谁受影响"，粘在一句话的
        # 末尾读起来像说明的一部分（见 ``set_scope_note``）。为什么在同一行而不是独占一行：
        # 它只值几个字，独占一行会让每一行的行高多出一整行——常规域带标注的那一行，800 宽下
        # 页面就从"装得下"变成"要滚"，页头重新长出跳转条（短页不摆的判据被自己顶翻了）。
        # **不换行（``setWordWrap(False)``）是必须的**，不是省事：同一行里有两个可换行标签时
        # Qt 的 ``QLayout.heightForWidth`` 会退化成按当前几何求和（实测标签行量出 96px，而
        # 标签自己只要 13px）——页内标签容器取各页的最大值，那份虚高会算进"内容超不超视口"，
        # 于是从未显示过的隐藏标签页也能把整域的页高抬起来（实测 +103px）。只留标签一个
        # 可换行项后判据回到标签自己。样式复用 settingHint 的小字，不新增 QSS 面；
        # 前面那枚间隔点只是为了不让「随桌宠启动 dsh 服务」和整句「此设置影响所有桌宠。」连成一串。
        self.scope_note = QLabel("", self)
        self.scope_note.setObjectName("settingHint")
        self.scope_note.setWordWrap(False)
        self.scope_note.hide()
        self.scope_separator = QLabel("·", self)
        self.scope_separator.setObjectName("settingHint")
        self.scope_separator.hide()
        self.default_reset_button = QPushButton("改回默认", self)
        self.default_reset_button.setObjectName("settingDefaultReset")
        self.default_reset_button.setAutoDefault(False)
        self.default_reset_button.setDefault(False)
        self.default_reset_button.setToolTip(
            "把这一项改回默认值。保存时机跟这一项自己的语义一致：即时生效的开关会立刻"
            "写入配置，其余项随设置窗关闭保存。"
        )
        # 一页里有几十个同名按钮，读屏必须能说清是改哪一项（Tab 到才听得懂）
        self.default_reset_button.setAccessibleName(f"把「{title}」改回默认值")
        self.default_reset_button.hide()
        # 标题 + 作用域标注 + 修改标记/重置按钮全部放在固定高度的标题行里：
        # 修改选项时标记出现/消失不会改变行高（实机反馈：UI 随文字伸缩膨胀）。
        self.default_reset_button.setFixedHeight(20)
        # 不保留隐藏占位：不保留隐藏占位时改回默认只在改动行出现，默认态不占横向空间。
        self.default_reset_button.setSizePolicy(
            QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        mark_policy = QSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        mark_policy.setRetainSizeWhenHidden(True)
        self.modified_mark.setSizePolicy(mark_policy)
        self._title_row = QWidget(self)
        title_line = QHBoxLayout(self._title_row)
        title_line.setContentsMargins(0, 0, 0, 0)
        title_line.setSpacing(6)
        # 标题标签吃满标题行可用宽度（不用单独 stretch）：wordWrap 标签的 sizeHint
        # 宽度只有实际文本的一半左右，只 addWidget 会让标题莫名换行并被固定标题行裁切
        # （实机截图：语音报时页「自定义台词/歌词（中文）」断成两行压到说明上）。
        # 「?」紧随标题（及作用域标注）文字，与 DESIGN-SPEC `.t` 内联 help 徽标一致；
        # 修改圆点/「改回默认」排在「?」之后、弹性留白之前：它们的显隐只吃掉留白，
        # 绝不推动标题或「?」，也完全不依赖右侧控件槽宽度（修复截图里 ? 四种横坐标乱飘）。
        title_line.addWidget(label, 0)
        title_line.addWidget(self.scope_separator)
        title_line.addWidget(self.scope_note)
        title_line.addWidget(self.help_button, 0, Qt.AlignmentFlag.AlignVCenter)
        title_line.addWidget(self.modified_mark, 0, Qt.AlignmentFlag.AlignVCenter)
        title_line.addWidget(self.default_reset_button, 0, Qt.AlignmentFlag.AlignVCenter)
        title_line.addStretch(1)
        self._title_row.setFixedHeight(24)
        self._title_row.installEventFilter(self)
        self._title_measured_width = -1
        self._title_label_stretch = label
        self._control_slot = None
        self._control_slot_layout = None
        self._copy_layout = None
        if self._form:
            # 向导式表单行：左侧固定标签列（标题 + ? + 修改标记），右侧控件伸展占满剩余宽度。
            row = QHBoxLayout(self)
            row.setContentsMargins(16, 8, 16, 8)
            row.setSpacing(12)
            label_column = QWidget(self)
            label_column.setFixedWidth(FORM_LABEL_COLUMN_WIDTH)
            label_layout = QVBoxLayout(label_column)
            label_layout.setContentsMargins(0, 0, 0, 0)
            label_layout.setSpacing(0)
            label_layout.addStretch(1)
            self._title_row.setFixedWidth(FORM_LABEL_COLUMN_WIDTH)
            label_layout.addWidget(self._title_row)
            label_layout.addStretch(1)
            row.addWidget(label_column, 0)
            self._responsive_layout = None
            self._control_slot = None
            self._control_slot_layout = None
            self._copy_layout = None
            self._form_label_column = label_column
            self._form_control_host = QWidget(self)
            self._form_control_host.setSizePolicy(
                QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
            host_layout = QHBoxLayout(self._form_control_host)
            host_layout.setContentsMargins(0, 0, 0, 0)
            host_layout.setSpacing(0)
            if isinstance(control, ToggleSwitch):
                host_layout.addStretch(1)
                host_layout.addWidget(
                    control, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            else:
                host_layout.addWidget(control, 1)
            row.addWidget(self._form_control_host, 1)
            self.setProperty("responsiveStacked", False)
        elif stacked:
            row = QVBoxLayout(self)
            row.setContentsMargins(16, 10, 16, 10)
            row.setSpacing(0)
            row.addWidget(self._title_row)
            row.addWidget(hint_label)
            row.addSpacing(7)
            row.addWidget(
                control, 0,
                Qt.AlignmentFlag.AlignRight
                if isinstance(control, ToggleSwitch) else Qt.AlignmentFlag(0))
            self._responsive_layout = None
            self.setProperty("responsiveStacked", True)
        else:
            row = QHBoxLayout(self)
            row.setContentsMargins(16, 0, 16, 0)
            row.setSpacing(18)
            copy = QVBoxLayout()
            copy.setContentsMargins(0, 10, 0, 10)
            copy.setSpacing(2)
            copy.addWidget(self._title_row)
            copy.addWidget(hint_label)
            copy.addStretch(1)
            row.addLayout(copy, 1)
            # 控件放进占满整行高度的槽，由 _sync_control_slot 按标题行中心定位；
            # 所有内联控件（开关/下拉框/数字框/按钮组）在槽内统一右对齐，而槽本身
            # 是行尾最右控件，因此各行的控件右缘都落在同一竖线（row 右内边距）上。
            self._copy_layout = copy
            self._control_slot = QWidget(self)
            self._control_slot.setSizePolicy(
                QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Expanding)
            self._control_slot_layout = QVBoxLayout(self._control_slot)
            self._control_slot_layout.setContentsMargins(0, 0, 0, 0)
            self._control_slot_layout.setSpacing(0)
            self._control_slot_layout.addWidget(
                control, 0,
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignTop)
            self._control_slot_layout.addStretch(1)
            row.addWidget(self._control_slot, 0)
            self._responsive_layout = row
            self.setProperty("responsiveStacked", False)
        self.label = label
        self.hint_label = hint_label
        self.control = control
        if not stacked and not self._form:
            control.installEventFilter(self)
        self._default_text: str | None = None
        self._refresh_hint_help()
        self._update_title_row_height()
        self._sync_control_slot()

    def _refresh_hint_help(self) -> None:
        """有说明就显示「?」入口（行内说明已收起），并同步已打开浮层的文本。"""
        text = self.hint_label.text()
        self.help_button.setVisible(bool(text.strip()))
        popover = getattr(self, "_hint_popover", None)
        if popover is not None:
            try:
                if shiboken6.isValid(popover):
                    popover.label.setText(text)
            except Exception:  # noqa: BLE001
                self._hint_popover = None

    def _toggle_hint_popover(self) -> None:
        popover = getattr(self, "_hint_popover", None)
        try:
            if popover is not None and shiboken6.isValid(popover) and popover.isVisible():
                popover.hide()
                self._set_hint_popover_open(False)
                return
        except Exception:  # noqa: BLE001
            popover = None
        text = self.hint_label.text()
        if popover is None or not shiboken6.isValid(popover):
            popover = HintPopover(text, self)
            popover.installEventFilter(self)
            self._hint_popover = popover
        else:
            popover.label.setText(text)
            popover.adjustSize()
        anchor = self.help_button.mapToGlobal(
            QPoint(0, self.help_button.height() + 4))
        x, y = anchor.x(), anchor.y()
        screen = self.screen() or QApplication.primaryScreen()
        if screen is not None:
            available = screen.availableGeometry()
            x = max(available.left() + 8,
                    min(x, available.right() - popover.width() - 8))
            if y + popover.height() > available.bottom() - 8:
                y = max(available.top() + 8,
                        self.help_button.mapToGlobal(QPoint(0, 0)).y()
                        - popover.height() - 4)
        popover.move(x, y)
        popover.show()
        self._set_hint_popover_open(True)

    def _set_hint_popover_open(self, opened: bool) -> None:
        opened = bool(opened)
        if bool(self.help_button.property("popoverOpen")) == opened:
            return
        self.help_button.setProperty("popoverOpen", opened)
        style = self.help_button.style()
        if style is not None:
            style.unpolish(self.help_button)
            style.polish(self.help_button)
        self.help_button.update()

    def set_scope_note(self, note: str) -> None:
        """给本行挂上/摘掉作用域标注（「（影响所有桌宠）」这类）。

        **为什么要从灰说明里拆出来**：这句原本拼在说明的末尾
        （「登录系统后自动启动桌宠。（影响所有桌宠）」），读起来仍像在讲"这一项做什么"，
        而它讲的是**改了谁受影响**——两件事该分开。拆法：

        - 说明里**已经带着这句**时（文案表里逐字写着，如 ``STREAM_CAPTURE_RESTART_HINT``、
          ``HARNESS_TARGET_HINT_*``）：从说明末尾削掉，挪到标注里。文案表因此仍是唯一
          来源，不必在别处再抄一份。
        - 说明里没有这句时（overlay 窗口级键是运行期按拓扑补的）：只挂标注。

        **呈现位置是标签那一行的右边**（构造期就摆好，这里只切显隐；标注本身不换行，
        理由见构造期那段注释）：独占一行会让每个带标注的行多占一整行——常规域 800 宽下
        页面因此从"装得下"变"要滚"，页头重新长出跳转条。

        **可访问性与搜索不许丢**：``accessibleDescription`` 保持"说明 + 标注"的全文
        （它在构造期就从 hint 取过一次，删说明末尾时不能跟着丢），搜索索引读的也是
        这一份（见 ``settings_search._row_text``）。``accessibleName`` 不动。

        ``note`` 传空串等于摘掉标注（说明不动，摘不到原文就不还原——调用方只在
        "本行本来就没有这句"时才该传空）。
        """
        note = str(note or "")
        text = self.hint_label.text()
        if note and text.rstrip().endswith(note):
            self.hint_label.setText(text.rstrip()[: -len(note)].rstrip())
        self.scope_note.setText(note)
        self.scope_note.setVisible(bool(note))
        self.scope_separator.setVisible(bool(note))
        self._refresh_hint_help()
        self._update_title_row_height()
        control = self.control
        if control is None:
            return
        description = control.accessibleDescription()
        previous_note = getattr(self, "_accessible_note", "")
        if previous_note and description.endswith(previous_note):
            description = description[: -len(previous_note)]
        if note and not description.endswith(note):
            description = f"{description}{note}" if description else note
        control.setAccessibleDescription(description)
        self._accessible_note = note

    def set_default_state(self, default_text: str | None, *, can_reset: bool) -> None:
        """切换本行的「已修改」呈现；``default_text=None`` 表示当前值就是默认值。

        说明文字保持固定，绝不把默认值追加到 hint_label（那会让行高随修改状态
        伸缩）。默认值放在修改标记/「改回默认」按钮的 tooltip 里；标记与按钮位于
        固定高度的标题行，显隐不改变行高。
        """
        modified = default_text is not None
        self._default_text = default_text
        if modified:
            tip = f"已修改（默认：{default_text}）"
            self.modified_mark.setToolTip(tip)
            self.default_reset_button.setToolTip(
                f"把这一项改回默认值（默认：{default_text}）。保存时机跟这一项自己的语义一致。"
            )
        else:
            self.modified_mark.setToolTip("")
            self.default_reset_button.setToolTip(
                "把这一项改回默认值。保存时机跟这一项自己的语义一致：即时生效的开关会立刻"
                "写入配置，其余项随设置窗关闭保存。"
            )
        self.modified_mark.setVisible(modified)
        self.default_reset_button.setVisible(modified and can_reset)
        self._update_title_row_height()

    def _update_title_row_height(self) -> None:
        """标题行至少 24px；标题换行时同步加高（只按可用宽度估算，不依赖延迟布局）。"""
        try:
            if not shiboken6.isValid(self):
                return
        except Exception:  # noqa: BLE001
            return
        row = getattr(self, "_title_row", None)
        if row is None:
            return
        try:
            if not shiboken6.isValid(row):
                return
        except Exception:  # noqa: BLE001
            return
        width = row.width()
        if width <= 0:
            width = FORM_LABEL_COLUMN_WIDTH if self._form else max(0, self.width() - 32)
        if width <= 0:
            return
        accessories = 0
        count = 0
        for widget in (self.scope_separator, self.scope_note, self.help_button,
                       self.modified_mark, self.default_reset_button):
            # 隐藏但保留占位（RetainSizeWhenHidden）的附件仍会压缩标题可用宽度；
            # 只按 isVisible() 判断会低估标题换行高度，导致第二行被下方说明压住。
            if widget.isVisible() or widget.sizePolicy().retainSizeWhenHidden():
                count += 1
                try:
                    accessories += max(0, int(widget.sizeHint().width()))
                except Exception:  # noqa: BLE001
                    pass
        if count:
            # +1 计入尾部 stretch 与末个附件之间的间隔，保守略多算，避免低估换行高度。
            accessories += 6 * (count + 1)
        label_width = max(24, width - accessories)
        need = 24
        try:
            rect = self.label.fontMetrics().boundingRect(
                QRect(0, 0, label_width, 0),
                int(Qt.AlignmentFlag.AlignLeft | Qt.TextFlag.TextWordWrap),
                self.label.text(),
            )
            need = max(24, int(rect.height()))
        except Exception:  # noqa: BLE001
            pass
        try:
            if row.minimumHeight() != need or row.maximumHeight() != need:
                row.setFixedHeight(need)
                self.updateGeometry()
        except Exception:  # noqa: BLE001
            pass
        self._sync_control_slot()

    def minimumSizeHint(self) -> QSize:  # noqa: N802 - Qt API
        # 宽度交给 resizeEvent 的响应式堆叠判定：固定控件列 + 长标题不应把整页顶宽
        # （否则窄窗下滚动内容会横向溢出，右边被 ScrollBarAlwaysOff 切掉）。
        base = super().minimumSizeHint()
        return QSize(0, base.height())

    def _control_width(self) -> int:
        control = self.control
        if self._form or isinstance(control, ToggleSwitch):
            return max(0, int(max(control.minimumWidth(), control.sizeHint().width())))
        # 非开关控件槽以 220 为基准宽（统一右缘对齐，所以槽内控件一律右对齐）。
        # 槽宽只按「硬最小宽度」（minimumWidth / minimumSizeHint / 复合行偏好宽）放宽，
        # 不用 QLineEdit 默认 sizeHint（210–243px 随字体漂）去顶宽控件列。
        width = max(control.minimumWidth(), int(control.minimumSizeHint().width()))
        preferred_inline_width = getattr(control, "preferred_inline_width", None)
        if callable(preferred_inline_width):
            try:
                width = max(width, int(preferred_inline_width()))
            except Exception:  # noqa: BLE001 - 测试替身/自定义控件容错
                pass
        return max(FORM_CONTROL_COLUMN_WIDTH, max(0, int(width)))

    def _control_height(self) -> int:
        control = self.control
        if control.isVisible() and 0 < control.height() < 2000:
            return int(control.height())
        hint = control.sizeHint().height()
        if hint > 0:
            return int(hint)
        if control.minimumHeight() > 0:
            return int(control.minimumHeight())
        return 24

    def _sync_control_slot(self) -> None:
        """把右侧控件放进槽内，使控件中心与标题行中心对齐（不改变行高/说明宽度）。"""
        slot = getattr(self, "_control_slot", None)
        if slot is None or self._control_slot_layout is None:
            return
        try:
            if not shiboken6.isValid(slot) or not shiboken6.isValid(self.control):
                return
        except Exception:  # noqa: BLE001
            return
        layout = self._control_slot_layout
        stacked = bool(self.property("responsiveStacked"))
        width = self._control_width()
        if slot.minimumWidth() != width or slot.maximumWidth() != width:
            slot.setFixedWidth(width)
        if stacked:
            top = 0
        else:
            title_height = self._title_row.height() or 24
            top = max(0, int(round(10 + title_height / 2.0 - self._control_height() / 2.0)))
        margins = layout.contentsMargins()
        if margins.top() != top or margins.bottom() != 0:
            layout.setContentsMargins(0, top, 0, 0)

    def eventFilter(self, obj, event):  # noqa: N802 - Qt API
        if event.type() == QEvent.Type.Resize and obj is getattr(self, "_title_row", None):
            width = obj.width()
            if width > 0 and width != getattr(self, "_title_measured_width", -1):
                self._title_measured_width = width
                self._update_title_row_height()
        popover = getattr(self, "_hint_popover", None)
        if (
            popover is not None
            and obj is popover
            and event.type() in (QEvent.Type.Hide, QEvent.Type.Close)
        ):
            self._set_hint_popover_open(False)
        if (
            getattr(self, "_control_slot", None) is not None
            and obj is getattr(self, "control", None)
            and event.type() in (QEvent.Type.Resize, QEvent.Type.Show)
        ):
            self._sync_control_slot()
        return super().eventFilter(obj, event)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._update_title_row_height()
        layout = self._responsive_layout
        if layout is None:
            return
        text_width = self.label.fontMetrics().horizontalAdvance(self.label.text())
        try:
            title_minimum = int(self._title_row.minimumSizeHint().width())
        except Exception:  # noqa: BLE001
            title_minimum = 0
        copy_minimum = min(
            320, max(180, self.label.sizeHint().width(), text_width, title_minimum))
        control_width = self._control_width()
        required_width = 32 + copy_minimum + 18 + control_width
        stacked = self.width() < required_width
        if self.property("responsiveStacked") is stacked:
            return
        self.setProperty("responsiveStacked", stacked)
        layout.setDirection(
            QBoxLayout.Direction.TopToBottom
            if stacked
            else QBoxLayout.Direction.LeftToRight
        )
        layout.setSpacing(7 if stacked else 18)
        if self._copy_layout is not None:
            self._copy_layout.setContentsMargins(0, 10, 0, 0 if stacked else 10)
        layout.setAlignment(
            self._control_slot,
            (Qt.AlignmentFlag.AlignRight if isinstance(self.control, ToggleSwitch)
             else Qt.AlignmentFlag.AlignLeft)
            if stacked
            else Qt.AlignmentFlag(0),
        )
        self._sync_control_slot()
        self.updateGeometry()

class ResponsiveActionRow(QWidget):
    """Keep a primary control and adjacent actions usable under localization."""

    def __init__(self, primary: QWidget, actions: list[QWidget], parent=None):
        super().__init__(parent)
        self.primary = primary
        self.actions = list(actions)
        self.grid = QGridLayout(self)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setHorizontalSpacing(6)
        self.grid.setVerticalSpacing(6)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self._mode = None
        self._reflow("compact")

    def _effective_width(self, widget: QWidget) -> int:
        return max(
            widget.minimumWidth() or widget.minimumSizeHint().width(),
            widget.sizeHint().width(),
        )

    def preferred_inline_width(self) -> int:
        widths = [self._effective_width(self.primary), *(
            self._effective_width(action) for action in self.actions
        )]
        return sum(widths) + self.grid.horizontalSpacing() * (len(widths) - 1)

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        widgets = [self.primary, *self.actions]
        width = max(
            (widget.minimumWidth() or widget.minimumSizeHint().width() for widget in widgets),
            default=0,
        )
        heights = [
            widget.minimumHeight() or widget.minimumSizeHint().height()
            for widget in widgets
        ]
        if self._mode == "inline":
            height = max(heights, default=0)
        elif self._mode == "stacked":
            action_height = max(heights[1:], default=0)
            height = heights[0] + (
                self.grid.verticalSpacing() + action_height if self.actions else 0
            )
        else:
            height = sum(heights) + self.grid.verticalSpacing() * max(0, len(heights) - 1)
        return QSize(width, height)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        action_row_width = sum(
            max(action.minimumWidth(), action.sizeHint().width())
            for action in self.actions
        ) + self.grid.horizontalSpacing() * max(0, len(self.actions) - 1)
        if self.width() >= self.preferred_inline_width():
            mode = "inline"
        elif self.width() >= action_row_width:
            mode = "stacked"
        else:
            mode = "compact"
        self._reflow(mode)

    def _reflow(self, mode: str) -> None:
        if self._mode == mode:
            return
        self._mode = mode
        self.setProperty("responsiveMode", mode)
        self.setProperty("responsiveStacked", mode != "inline")
        while self.grid.count():
            self.grid.takeAt(0)
        for column in range(len(self.actions) + 1):
            self.grid.setColumnStretch(column, 0)
        if mode == "compact":
            self.grid.addWidget(self.primary, 0, 0)
            for row, action in enumerate(self.actions, start=1):
                self.grid.addWidget(action, row, 0)
        elif mode == "stacked":
            self.grid.addWidget(self.primary, 0, 0, 1, max(1, len(self.actions)))
            for index, action in enumerate(self.actions):
                self.grid.addWidget(action, 1, index)
        else:
            self.grid.addWidget(self.primary, 0, 0)
            for index, action in enumerate(self.actions, start=1):
                self.grid.addWidget(action, 0, index)
        self.grid.setColumnStretch(0, 1)
        self.updateGeometry()

class ResponsiveToggleActionRow(QWidget):
    """Reflow a toggle, an expanding detail editor, and one trailing action."""

    def __init__(self, toggle: QWidget, detail: QWidget, action: QWidget, parent=None):
        super().__init__(parent)
        self.toggle = toggle
        self.detail = detail
        self.action = action
        self.grid = QGridLayout(self)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setHorizontalSpacing(6)
        self.grid.setVerticalSpacing(6)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self._stacked = None
        self._reflow(True)

    def preferred_inline_width(self) -> int:
        return (
            self.toggle.sizeHint().width()
            + self.detail.sizeHint().width()
            + self.action.sizeHint().width()
            + self.grid.horizontalSpacing() * 2
        )

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        # Localized controls need breathing room; reflow before they touch the
        # card edge rather than waiting for literal minimum-size overflow.
        self._reflow(self.width() < self.preferred_inline_width() + 48)

    def _reflow(self, stacked: bool) -> None:
        if self._stacked is stacked:
            return
        self._stacked = stacked
        self.setProperty("responsiveStacked", stacked)
        while self.grid.count():
            self.grid.takeAt(0)
        if stacked:
            self.grid.addWidget(self.action, 0, 0, Qt.AlignmentFlag.AlignLeft)
            self.grid.addWidget(self.toggle, 0, 1, Qt.AlignmentFlag.AlignRight)
            self.grid.addWidget(self.detail, 1, 0, 1, 2)
            self.grid.setColumnStretch(0, 1)
            self.grid.setColumnStretch(1, 0)
        else:
            self.grid.addWidget(self.detail, 0, 0)
            self.grid.addWidget(self.action, 0, 1)
            self.grid.addWidget(self.toggle, 0, 2, Qt.AlignmentFlag.AlignVCenter)
            self.grid.setColumnStretch(0, 1)
            self.grid.setColumnStretch(1, 0)
            self.grid.setColumnStretch(2, 0)
        self.updateGeometry()

class SettingsCard(QFrame):
    def __init__(self, rows: list[QWidget], parent=None):
        super().__init__(parent)
        self.setObjectName("settingsCard")
        self.rows = list(rows)
        self.separators: list[QFrame] = []
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        for index, row in enumerate(rows):
            if index:
                separator = QFrame(self)
                separator.setObjectName("cardSeparator")
                separator.setFixedHeight(1)
                self.separators.append(separator)
                layout.addWidget(separator)
            layout.addWidget(row)
        self.refresh_separators()

    def refresh_separators(self) -> None:
        """Keep dividers attached to visible rows during progressive disclosure."""
        visible_before = False
        for index, row in enumerate(self.rows):
            if index:
                self.separators[index - 1].setVisible(not row.isHidden() and visible_before)
            visible_before = visible_before or not row.isHidden()

class SettingsDisclosureHeader(QPushButton):
    """QSS-owned one-level disclosure without platform-native tool chrome."""

    def __init__(self, title: str, parent=None):
        super().__init__(parent)
        self.setObjectName("advancedSectionToggle")
        self.setText(title)
        self.setCheckable(True)
        self.setChecked(False)
        self.setAutoDefault(False)
        self.setDefault(False)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName(f"展开{title}")
        self.chevron = QLabel("›", self)
        self.chevron.setObjectName("disclosureChevron")
        self.chevron.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.chevron.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.toggled.connect(self._sync_chevron)

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt API
        return QSize(240, 42)

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt API
        super().resizeEvent(event)
        self.chevron.setGeometry(max(0, self.width() - 36), 0, 28, self.height())

    def _sync_chevron(self, expanded: bool) -> None:
        self.chevron.setText("⌄" if expanded else "›")

class _AutoHeightLabelFilter(QObject):
    """让说明/状态标签至少保留 ``lines`` 行高度，但换行更长时自动长高不裁切。"""

    def __init__(self, label: QLabel, min_lines: int):
        super().__init__(label)
        self._label = label
        self._min_lines = max(1, int(min_lines))
        self._updating = False

    def eventFilter(self, obj, event):  # noqa: N802 - Qt API
        if obj is self._label and event.type() in (
            QEvent.Type.Resize,
            QEvent.Type.LayoutRequest,
            QEvent.Type.FontChange,
            QEvent.Type.Show,
            QEvent.Type.Polish,
            QEvent.Type.StyleChange,
        ):
            self.apply()
        return False

    def apply(self) -> None:
        label = self._label
        if self._updating:
            return
        self._updating = True
        try:
            fm = label.fontMetrics()
            if self._min_lines <= 1:
                # 单行说明不预留额外高度（保持原有行高/滚动范围）；仅在真的换行时撑高
                minimum = 0
            else:
                minimum = max(1, fm.lineSpacing()) * self._min_lines + 4
            width = label.width()
            # 用 QFontMetrics 直接量换行高度，不用 QLabel.heightForWidth：
            # QLabel.heightForWidth 会被自身已设的 minimumHeight 抬高（一旦按初始
            # 小宽度设大，后续变宽也缩不回来）。宽度过小（布局尚未落定）不推算。
            if width >= 120 and label.wordWrap():
                try:
                    rect = fm.boundingRect(
                        QRect(0, 0, width, 0),
                        int(Qt.AlignmentFlag.AlignLeft | Qt.TextFlag.TextWordWrap),
                        label.text(),
                    )
                    needed = int(rect.height())
                except Exception:  # noqa: BLE001 - 字体度量失败按最小行数兜底
                    needed = -1
                if needed and needed > 0:
                    minimum = max(minimum, needed)
            if label.maximumHeight() != 16777215:
                label.setMaximumHeight(16777215)
            if label.minimumHeight() != minimum:
                label.setMinimumHeight(int(minimum))
        finally:
            self._updating = False


def lock_label_height(label: QLabel, *, lines: int = 2) -> None:
    """说明/状态标签保底 ``lines`` 行高度，随实际换行自动长高（不再定高裁切）。

    2026-12-19 实机反馈：固定高度 + 不同字体/窗口宽度会把换行文案截断。这里保留
    最少行数作为稳定下限（短文案高度不跳），但把最大高度放开并在文本/宽度变化时
    按 ``heightForWidth`` 抬高，保证完整可读。
    """
    label.setWordWrap(True)
    label.setMaximumHeight(16777215)
    existing = getattr(label, "_auto_height_filter", None)
    if existing is not None:
        existing._min_lines = max(1, int(lines))
        existing.apply()
        return
    flt = _AutoHeightLabelFilter(label, int(lines))
    label._auto_height_filter = flt
    label.installEventFilter(flt)
    flt.apply()


def _section_description_label(text: str, parent: QWidget) -> QLabel:
    """组标题下的一句人话（``sectionDescription``）：文案在调用方，这里只管呈现。"""
    label = QLabel(str(text), parent)
    label.setObjectName("sectionDescription")
    label.setWordWrap(True)
    label.setVisible(bool(text))
    return label


class SettingsSection(QWidget):
    def __init__(self, title: str, rows: list[QWidget], parent=None, *, advanced: bool = False,
                 description: str = ""):
        super().__init__(parent)
        self.advanced = advanced
        self.rows = list(rows)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(7)
        if advanced:
            self.toggle = SettingsDisclosureHeader(title, self)
            layout.addWidget(self.toggle)
        else:
            self.toggle = None
            label = QLabel(title, self)
            label.setObjectName("sectionTitle")
            layout.addWidget(label)
        # 描述是标题的兄弟而不是卡片的一部分：高级组收起时它照常看得见（否则
        # 「这里是什么」要先展开才知道）。空串＝整条收起，与改动前逐位一致。
        self.description_label = _section_description_label(description, self)
        layout.addWidget(self.description_label)
        self.card = SettingsCard(rows, self)
        layout.addWidget(self.card)
        if self.toggle is not None:
            self.card.setVisible(False)
            self.toggle.toggled.connect(self._set_expanded)

    def set_description(self, text: str) -> None:
        self.description_label.setText(str(text))
        self.description_label.setVisible(bool(text))

    def refresh_dependency_visibility(self) -> None:
        """Hide a section when every row is suppressed by a parent setting."""
        self.setVisible(any(
            all(getattr(row, "_visibility_dependencies", {}).values())
            for row in self.rows
        ))

    def _set_expanded(self, expanded: bool) -> None:
        self.card.setVisible(expanded)
        if self.toggle is not None:
            self.toggle.setAccessibleName(
                f"{'收起' if expanded else '展开'}{self.toggle.text()}"
            )
            self.toggle.update()
class CollapsibleGroup(QWidget):
    """可折叠分组容器：一个折叠头 + 若干「小标题 + 设置卡」子分组。

    用于把同类设置收进一个可折叠框（例如按事件聚合类别划分的汇报概率门，
    每类里滑块与该类气泡文案行同组），子分组复用 ``SettingsSection`` 以保持
    既有视觉令牌与分隔线行为。
    """

    def __init__(self, title: str, parent=None, *, expanded: bool = False, description: str = ""):
        super().__init__(parent)
        self.setObjectName("collapsibleGroup")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(7)
        self.toggle = SettingsDisclosureHeader(title, self)
        layout.addWidget(self.toggle)
        # 与 SettingsSection 同口径：描述常驻在折叠头下面，收起时也看得见。
        self.description_label = _section_description_label(description, self)
        layout.addWidget(self.description_label)
        self.body = QWidget(self)
        self.body.setObjectName("collapsibleGroupBody")
        self.body_layout = QVBoxLayout(self.body)
        self.body_layout.setContentsMargins(0, 0, 0, 0)
        self.body_layout.setSpacing(14)
        layout.addWidget(self.body)
        self.groups: list[SettingsSection] = []
        self.body.setVisible(expanded)
        self.toggle.setChecked(expanded)
        self.toggle.toggled.connect(self._set_expanded)
        self._sync_accessible_name()

    def add_group(self, title: str, rows: list) -> SettingsSection:
        """追加一个「小标题 + 设置卡」子分组，返回该分组以便后续操作。"""
        section = SettingsSection(title, [row for row in rows if row is not None], self.body)
        self.groups.append(section)
        self.body_layout.addWidget(section)
        return section

    def set_description(self, text: str) -> None:
        self.description_label.setText(str(text))
        self.description_label.setVisible(bool(text))

    def set_expanded(self, expanded: bool) -> None:
        self.toggle.setChecked(bool(expanded))

    def is_expanded(self) -> bool:
        return self.toggle.isChecked()

    def _set_expanded(self, expanded: bool) -> None:
        self.body.setVisible(expanded)
        self._sync_accessible_name()

    def _sync_accessible_name(self) -> None:
        state = "收起" if self.toggle.isChecked() else "展开"
        self.toggle.setAccessibleName(f"{state}{self.toggle.text()}")


def reveal_settings_row(row: SettingRow, page: QWidget) -> None:
    """把搜索命中的行露出来：展开它所在的折叠框，并切到它所在的页内标签。

    两种折叠形态都要管：``CollapsibleGroup`` 是 QWidget 嵌套（判祖先即可）；
    语音报时的后端参数行由行级折叠实现——那批行会被「语音」域搬进一张平卡，容器
    活不下来，所以它只在行上挂一个 ``_reveal_fold`` 回调。
    """
    reveal = getattr(row, "_reveal_fold", None)
    if callable(reveal):
        reveal()
    ancestor = row.parentWidget()
    while ancestor is not None and ancestor is not page:
        if isinstance(ancestor, CollapsibleGroup):
            # 命中折叠框内的行：先自动展开，否则搜索结果存在但看不见。
            ancestor.set_expanded(True)
        elif isinstance(ancestor, SettingsSection) and ancestor.advanced:
            # 高级折叠组同理：不展开等于折了搜不到（新老全部 advanced 组一体生效）。
            ancestor.toggle.setChecked(True)
        if isinstance(ancestor, SettingsTabContainer):
            ancestor.activate_for_descendant(row)
            break
        ancestor = ancestor.parentWidget()


class _CurrentPageStack(QStackedWidget):
    """Do not let a hidden tab impose its minimum width on the active task."""

    def sizeHint(self) -> QSize:  # noqa: N802
        current = self.currentWidget()
        return current.sizeHint() if current is not None else QSize()

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        current = self.currentWidget()
        if current is None:
            return QSize()
        hint = current.minimumSizeHint()
        return QSize(0, hint.height())

class SettingsTabContainer(QWidget):
    """Keyboard-accessible in-page tabs for peer tasks within one domain."""

    #: 当前标签变了（键，不是下标）：页内跳转条按当前标签重建自己要列的区。
    currentKeyChanged = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("settingsTaskTabs")
        self._keys: list[str] = []
        self._labels: list[str] = []
        self._buttons: list[QPushButton] = []
        self.tab_bar = QWidget(self)
        self.tab_bar.setObjectName("settingsTaskTabBar")
        self.tab_bar.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        self.tab_layout = QHBoxLayout(self.tab_bar)
        self.tab_layout.setContentsMargins(3, 3, 3, 3)
        self.tab_layout.setSpacing(2)
        self.tab_layout.setAlignment(Qt.AlignmentFlag.AlignLeft)
        self.stack = _CurrentPageStack(self)
        self.stack.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        layout.addWidget(self.tab_bar)
        layout.addWidget(self.stack)

    def addTab(self, key: str, label: str, page: QWidget) -> None:  # noqa: N802
        key = str(key)
        button = QPushButton(str(label), self.tab_bar)
        button.setObjectName("settingsTaskTab")
        button.setAutoDefault(False)
        button.setDefault(False)
        button.setProperty("navigationStyle", "plugin")
        button.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        button.setCheckable(True)
        button.setAutoExclusive(True)
        button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        button.setAccessibleName(f"切换到{label}")
        index = len(self._keys)
        button.clicked.connect(lambda _checked=False, index=index: self.setCurrentIndex(index))
        self._keys.append(key)
        self._labels.append(str(label))
        self._buttons.append(button)
        self.tab_layout.addWidget(button)
        self.stack.addWidget(page)
        if index == 0:
            button.setChecked(True)
            self.stack.setCurrentIndex(0)

    def keys(self) -> tuple[str, ...]:
        return tuple(self._keys)

    def labels(self) -> tuple[str, ...]:
        return tuple(self._labels)

    def currentKey(self) -> str:  # noqa: N802
        index = self.stack.currentIndex()
        return self._keys[index] if 0 <= index < len(self._keys) else ""

    def setCurrentIndex(self, index: int) -> None:  # noqa: N802
        if not 0 <= index < self.stack.count():
            return
        self.stack.setCurrentIndex(index)
        self._buttons[index].setChecked(True)
        self.stack.updateGeometry()
        self.stack.currentWidget().updateGeometry()
        self.updateGeometry()
        self.currentKeyChanged.emit(self.currentKey())

    def setCurrentKey(self, key: str) -> None:  # noqa: N802
        if key in self._keys:
            self.setCurrentIndex(self._keys.index(key))

    def key_for_descendant(self, widget: QWidget) -> str:
        for index, key in enumerate(self._keys):
            if self.stack.widget(index).isAncestorOf(widget) or self.stack.widget(index) is widget:
                return key
        return ""

    def activate_for_descendant(self, widget: QWidget) -> bool:
        key = self.key_for_descendant(widget)
        if not key:
            return False
        self.setCurrentKey(key)
        return True

class _SettingsPageShell(QWidget):
    """Keep the fixed page header aligned with the centered scroll content."""

    def __init__(self, content_max_width: int, parent=None):
        super().__init__(parent)
        self.content_max_width = int(content_max_width)
        self.heading_host: QWidget | None = None
        self._scroll: QScrollArea | None = None

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        if self._scroll is None:
            self._scroll = self.findChild(QScrollArea, "settingsScroll")
            if self._scroll is not None:
                # 视口尺寸才是"内容能有多宽"的真值，而页刚装好时视口还没落定——只在
                # 自己的 resizeEvent 里算会量到一个未布局的视口（实测页头塌成 34px）。
                # 盯视口的 Resize：那一刻量到的就是内容当前能用的宽。
                self._scroll.viewport().installEventFilter(self)
                self._scroll.verticalScrollBar().valueChanged.connect(
                    self._sync_scrolled_state)
        self._sync_heading_width()
        self._sync_scrolled_state()

    def _sync_scrolled_state(self) -> None:
        """滚动后给吸顶页头挂 scrolled 属性（QSS 画底边分隔线）。"""
        if self.heading_host is None or self._scroll is None:
            return
        scrolled = self._scroll.verticalScrollBar().value() > 0
        if bool(self.heading_host.property("scrolled")) == scrolled:
            return
        self.heading_host.setProperty("scrolled", scrolled)
        style = self.heading_host.style()
        if style is not None:
            style.unpolish(self.heading_host)
            style.polish(self.heading_host)
        self.heading_host.update()

    def eventFilter(self, watched, event) -> bool:  # noqa: N802 - Qt API
        if (event.type() == QEvent.Type.Resize and self._scroll is not None
                and watched is self._scroll.viewport()):
            self._sync_heading_width()
        return super().eventFilter(watched, event)

    def _sync_heading_width(self) -> None:
        """页头宽 = min(内容宽上限, 滚动视口宽)。

        取**视口**宽（不是"页宽 − 页边距"）：竖滚动条占掉的那一条不在视口里，内容也就在
        那以外的宽度里居中；页头若按页宽算，在有滚动条的页上会比内容宽出一条。宽度只是
        上限（内容封顶见 CONTENT_READING_MAX_WIDTH），页头跟着同一个数走才是一条契约。
        """
        if self.heading_host is None:
            return
        viewport = self._scroll.viewport().width() if self._scroll is not None else 0
        available = viewport if viewport > 0 else max(0, self.width() - 30 - 28)
        self.heading_host.setFixedWidth(min(self.content_max_width, available))


#: 表单内容的最大阅读宽度（页头标题与滚动内容共用这一个宽度契约）。
#:
#: **只管宽窗**：默认窗口 800×560 下内容宽只有 542px（用不到它），窄窗更用不到
#: （``maximumWidth`` 只封顶、不撑宽，所以窄窗不会被它裁）。它约束的是超宽窗口——
#: 表单是一列"标签 + 右侧控件"，拉到上千像素后一行里的标签与控件隔着一整屏，眼睛
#: 读一行要横跨过去，控件也不再看得出属于哪一行。
#:
#: 取值实测过：把内容宽从 960 一路收到 700，「被迫改成竖排」的行数在十个域里**一个
#: 都没变**（``.scratch/settings-polish2/probe_width.py``）——800 只是让行变短，不会
#: 代价是换布局。例外是「菜单」域：布局编辑器要"编辑区 + 预览"两栏并排，自己在内容
#: 上声明 ``contentMaxWidth=1240``（本常量只做默认值）。
CONTENT_READING_MAX_WIDTH = 800

#: 侧栏宽度令牌（见 references/visual-system.md 的 Layout 表）：默认字体下的固定宽度。
#: 放大字体下按**内容**加宽（见 :class:`SettingsSidebarPane`），不缩字号、不裁文案。
SIDEBAR_MIN_WIDTH = 200

#: 侧栏导航图标与行高：图标按当前主题渲染一次、切主题时重画（见 :func:`refresh_settings_icons`）。
#: 行高 29：能力域 11→12（2026-12-17 新增「语音对话」独立域）后，默认 800×560 窗口里
#: 31 装不下 12 行（实测差 1px）、30 也差 1px。按同一判据继续校准行高（先例：10→11 时
#: 34 → 31），**侧栏间距 3px 与导航行距 1px 一个都不动**（那是所有域共用的呼吸空间）。
#: 29 装得下，本机余量 8px；行高是这一串预算里最后一格可动的地方——再加域就该动默认窗口
#: 高度或侧栏结构，而不是继续压行高。
#: 2026-12-19：用户指令新增「记忆」独立侧栏域（12 → 13 域，Q6 A）。13 行 × 29 实测溢出
#: 23px，按同一判据校准行高 29 → 26（13 × 26 实测余量 16px，与 12 × 29 的 8px 相当），
#: 侧栏间距 3px 与导航行距 1px 仍然一个都没动。
SIDEBAR_ICON_SIZE = 16
SIDEBAR_ROW_HEIGHT = 26

#: 项里的矢量图标请求：``(名字, 尺寸)``。侧栏导航行与快捷启动行都存这一格——列表项不是
#: 控件，没法走 ``themedIconRequest`` 动态属性，只能记在数据角色上。取 ``UserRole`` 之后的
#: 第一格：侧栏项此前不存任何数据，快捷启动项用 ``UserRole`` 存应用字典，都不碰这里。
THEMED_ICON_ROLE = int(Qt.ItemDataRole.UserRole) + 1


def settings_sidebar_item(host, label: str, icon_name: str) -> QListWidgetItem:
    """建一个侧栏导航项：图标按 ``host`` 当前的主题渲染，并把请求记在项上。

    记账是**为换主题准备的**：图标是画出来的位图，``ModernSettingsDialog`` 换主题只换
    QSS，位图不会自己变色。``refresh_settings_icons`` 按这一格重画，所以侧栏行不需要
    各自接线，新增一行也不会漏（见 ``context_menus.icons.THEMED_ICON_REQUEST``）。
    """
    item = QListWidgetItem(vector_widget_icon(host, icon_name, SIDEBAR_ICON_SIZE), label)
    item.setData(THEMED_ICON_ROLE, (str(icon_name), SIDEBAR_ICON_SIZE))
    item.setSizeHint(QSize(0, SIDEBAR_ROW_HEIGHT))
    return item


#: 「保存并退出」的保存时机说明（按钮 tooltip）。写的是**真的会发生的事**：
#: 直接关窗（X / Esc）走的是同一条保存闸门；两个音效开关改一下立刻写盘；写入失败时
#: 对话框会问「继续编辑 / 放弃未保存的改动并关闭」。
#:
#: 为什么是 tooltip 而不是「未保存」标记：表单控件自己持有草稿，全仓库没有「表单里的值
#: 与磁盘不一样」的可靠信号（``Config.has_local_changes`` 比的是 Config 内存与最后一次
#: 成功保存的基线，而编辑期间控件值根本不写进 Config；现有的「· 已修改」标记比的是
#: **出厂默认**，不是盘上现值）。没有真信号就不许伪造一个，于是把保存时机说明白。
SAVE_EXIT_TOOLTIP = (
    "写入设置并关闭窗口。直接关窗（X 或 Esc）同样会保存；"
    "「音效总开关」「点击音效」这类开关改一下就会立刻写盘；"
    "写入失败时会问你是继续编辑，还是放弃未保存的改动并关闭。"
)


def settings_save_exit_button(pane, on_click) -> QPushButton:
    """侧栏底部的「保存并退出」：唯一主按钮（实心强调色 + 未保存白点）。

    外观（图标名字、tooltip、焦点旗标）与接线集中在这里，对话框只留一行——设置窗的行数
    预算按文件约定校准（见 ``tests/test_architecture.py``），控件 chrome 归本模块。
    回车不触发本钮：它是命令而非「默认动作」，误触等于提前落盘并关窗。
    """
    button = SaveExitButton("保存并退出", pane)
    button.setObjectName("saveAndExit")
    button.setProperty("settingsIconOnAccent", True)
    button.setIcon(vector_widget_icon(button, "save", 16))
    button.setToolTip(SAVE_EXIT_TOOLTIP)
    button.setAutoDefault(False)
    button.setDefault(False)
    button.clicked.connect(on_click)
    return button


def refresh_settings_icons(root) -> int:
    """按 ``root``（设置窗）当前的主题重画它里面已渲染过的矢量图标，返回重画枚数。

    **为什么需要这一步**：设置窗的图标是位图，描边色在渲染那一刻烘进像素；换主题时
    QSS 立刻重排、图标不会自己换色。渲染入口把请求记在**消费者**上（``context_menus.icons``），
    这里按同一个名字与尺寸重画一次——因此新增图标不用各自接线，也不会漏掉旧图标。

    三种消费者各自的重画方式：

    - **控件**（按钮、``SettingsMenuButton``…）：``setIcon`` 写回同一个控件（记录就挂在
      消费者自己身上，见 ``_remember_themed_icon``）；
    - **``QLineEdit``**：它没有 ``setIcon``，图标挂在左上角那个 action 上（设置窗里只有
      搜索框这一处，图标是它唯一的 action）；
    - **列表项**（侧栏导航行、快捷启动行）：项不是控件，请求记在 ``THEMED_ICON_ROLE`` 上。

    成本实测（本机，7 次中位，见 ``.scratch/settings-navfix/VERIFICATION.md`` §6）：一次
    调用约 16 ms = 全窗扫 3174 个控件的属性 5 ms + 重画 17 枚 8.5 ms + 侧栏/列表项约 3 ms；
    开窗因此 +24 ms（595 → 619 ms），切一次主题 +21 ms（349 → 370 ms）。不新增系统调用/
    网络/磁盘/线程。
    """
    redrawn = 0
    for host in [root, *root.findChildren(QWidget)]:
        request = host.property(THEMED_ICON_REQUEST)
        if not request:
            continue
        name, size = request
        icon = vector_widget_icon(host, str(name), int(size))
        setter = getattr(host, "setIcon", None)
        if callable(setter):
            setter(icon)
            redrawn += 1
        elif isinstance(host, QLineEdit) and host.actions():
            host.actions()[0].setIcon(icon)
            redrawn += 1
    for view in root.findChildren(QListWidget):
        for index in range(view.count()):
            item = view.item(index)
            request = item.data(THEMED_ICON_ROLE)
            if not request:
                continue
            name, size = request
            item.setIcon(vector_widget_icon(view, str(name), int(size)))
            redrawn += 1
    return redrawn


def sidebar_content_width(layout) -> int:
    """侧栏内容需要的净宽度（不含容器自己的外边距与边框）。

    为什么不能用 ``layout.minimumSize()``：搜索框与导航列表都是撑满列的控件，它们的
    ``sizeHint`` 是 Qt 默认的「十七个字符宽」（实测 269px），拿它当依据会把侧栏顶到
    290px——一条与内容无关的宽度。判据只看**不撑满**的控件（按钮 / 版本号这类按文案
    取宽的），它们才是放大字体下真正会被压到裁字的那几个。
    """
    needed = 0
    for index in range(layout.count()):
        widget = layout.itemAt(index).widget()
        if widget is None or widget.isHidden():
            continue
        # 撑满列的控件（导航列表、搜索框）宽度由列决定，不参与"需要多宽"。
        if widget.sizePolicy().horizontalPolicy() == QSizePolicy.Policy.Expanding:
            continue
        needed = max(needed, widget.sizeHint().width())
    return needed


class SettingsSidebarPane(QFrame):
    """设置窗侧栏容器：宽度 = ``max(200, 内容所需)``，且**跟着字体走**。

    200px 是设计令牌（``SIDEBAR_MIN_WIDTH``），但按钮文案在放大字体下会长过它：实测
    1.5 倍字体（20px）时侧栏按钮（「重置本宠设置…」）的 ``sizeHint`` 要 186px，而
    200px 的侧栏内宽只有 175px——文字被省略号吃掉。宽度因此按内容算，默认字体下恒为
    200（逐像素不变）。

    **为什么盯事件而不是只算一次**：字号可能在构造之后才变大（系统/无障碍放大字体、
    截图脚本的 ``--font-scale``）。逐控件 ``setFont`` 不会给本容器发 FontChange，但会让
    父布局收到 ``LayoutRequest``；子控件换了样式表同理（``StyleChange``）。这几类事件任一
    到达就重排一次重算——重算是幂等的，宽度没变时什么都不做，不会自激。

    **重算必须推到下一拍事件循环**：``QDialog.setStyleSheet`` 会在样式重算过程中把
    ``StyleChange`` 派发给每个子控件，在那一刻改自己的固定宽度会重入 Qt 的样式/布局失效
    流程——本机实测直接 **access violation**（``_apply_selected_theme`` → ``setStyleSheet``，
    ``tests/test_settings_reset_defaults.py`` 与 ``test_settings_sidebar_and_chrome.py``
    都能复现）。推到下一拍既避开重入，语义也够用：宽度只在字号与布局落定之后才需要跟着变。
    定时器挂在容器自己身上（child timer），容器销毁时一并销毁，不会回调到已析构的对象。
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("sidebarPane")
        self.setFixedWidth(SIDEBAR_MIN_WIDTH)
        self._sync_timer = QTimer(self)
        self._sync_timer.setSingleShot(True)
        self._sync_timer.setInterval(0)
        self._sync_timer.timeout.connect(self._sync_width)

    def event(self, event) -> bool:  # noqa: N802 - Qt API
        if event.type() in (
            QEvent.Type.LayoutRequest,
            QEvent.Type.StyleChange,
            QEvent.Type.FontChange,
            QEvent.Type.Show,
        ):
            self._schedule_sync()
        return super().event(event)

    def _schedule_sync(self) -> None:
        if not self._sync_timer.isActive():
            self._sync_timer.start()

    def _sync_width(self) -> None:
        layout = self.layout()
        if layout is None:
            return
        margins = layout.contentsMargins()
        # 内容之外还有两笔固定开销：布局的左右外边距（不进 ``contentsRect``），以及容器
        # 自己的边框（QSS 里 ``QFrame#sidebarPane`` 有一条 1px 右边框，实测 200px 的侧栏
        # 内容区只有 175px）。边框按「宽度 − 内容区宽度」量出来，不把 1px 写成字面量。
        border = max(0, self.width() - self.contentsRect().width())
        width = max(
            SIDEBAR_MIN_WIDTH,
            sidebar_content_width(layout) + margins.left() + margins.right() + border,
        )
        if width != self.maximumWidth():
            self.setFixedWidth(width)


def _line_edit(text: str = "", *, password: bool = False, width: int = 240) -> QLineEdit:
    edit = QLineEdit(text)
    edit.setMinimumWidth(width)
    if password:
        edit.setEchoMode(QLineEdit.EchoMode.Password)
    return edit


class QuickLaunchItemRow(QWidget):
    """Two-line quick-launch row; the owning list keeps selection and drag."""

    def __init__(self, name: str, detail: str, parent=None):
        super().__init__(parent)
        self.setObjectName("quickLaunchItemRow")
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.name_label = QLabel(name, self)
        self.name_label.setObjectName("quickLaunchName")
        self.name_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.detail_label = QLabel(detail, self)
        self.detail_label.setObjectName("quickLaunchDetail")
        self.detail_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.detail_label.setToolTip(detail)
        self.detail_label.setTextInteractionFlags(Qt.TextInteractionFlag.NoTextInteraction)
        copy = QVBoxLayout(self)
        copy.setContentsMargins(62, 5, 10, 5)
        copy.setSpacing(1)
        copy.addWidget(self.name_label)
        copy.addWidget(self.detail_label)

MAX_QUICK_LAUNCH_ITEMS = 20


def _application_dialog_options() -> tuple[str, str]:
    if sys.platform.startswith("win"):
        return "", "应用程序 (*.exe *.lnk *.bat);;所有文件 (*)"
    if os.path.isdir("/Applications"):
        return "/Applications", "应用程序 (*.app);;所有文件 (*)"
    return "", "所有文件 (*)"


class QuickLaunchEditor(QWidget):
    """Small application picker persisted into the modern menu."""

    changed = Signal()

    def __init__(self, apps: list[dict], parent=None):
        super().__init__(parent)
        self._press_pos: QPoint | None = None
        self._press_item: QListWidgetItem | None = None
        self._press_on_check = False
        self._dragging = False
        self.list = QListWidget(self)
        self.list.setObjectName("quickLaunchList")
        self.list.setMinimumHeight(116)
        self.list.setIconSize(QSize(22, 22))
        self.list.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.list.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.list.setDragEnabled(True)
        self.list.setAcceptDrops(True)
        self.list.setDropIndicatorShown(True)
        self.list.setSpacing(2)
        self.list.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.list.viewport().installEventFilter(self)
        self.count_label = QLabel("0 个快捷项", self)
        self.count_label.setObjectName("quickLaunchCount")
        self.empty_label = QLabel("还没有快捷启动项，可从“添加”开始。", self)
        self.empty_label.setObjectName("quickLaunchEmpty")
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_label.setFixedHeight(64)
        self.add_button = SettingsMenuButton("添加", self)
        self.add_button.setIcon(vector_widget_icon(self.add_button, "add", 15))
        self.add_menu = configure_settings_action_popup(SettingsPopupMenu(self.add_button))
        self.choose_application_action = self.add_menu.addAction("选择应用…")
        self.add_default_action = self.add_menu.addAction("添加默认浏览器")
        self.choose_application_action.triggered.connect(self._choose_application)
        self.add_default_action.triggered.connect(self._add_default_browser)
        self.add_button.setPopupMenu(self.add_menu)
        self.remove_button = QPushButton("移除所选", self)
        self.remove_button.setAutoDefault(False)
        self.remove_button.setDefault(False)
        self.remove_button.setIcon(vector_widget_icon(self.remove_button, "remove", 15))
        self.remove_button.clicked.connect(self._remove_checked)

        toolbar = QHBoxLayout()
        toolbar.setContentsMargins(0, 0, 0, 0)
        toolbar.setSpacing(7)
        toolbar.addWidget(self.count_label)
        toolbar.addStretch(1)
        toolbar.addWidget(self.add_button)
        toolbar.addWidget(self.remove_button)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        layout.addLayout(toolbar)
        layout.addWidget(self.list)
        layout.addWidget(self.empty_label)
        for item in apps:
            self.add_app(item)
        self._sync_content_height()

    def add_app(self, app: dict) -> None:
        if self.list.count() >= MAX_QUICK_LAUNCH_ITEMS:
            return
        app = dict(app)
        # 矢量图标（默认浏览器 / 取不到系统图标时的兜底）要记下请求：列表项不是控件，换主题
        # 时只能靠这一格重画（见 ``refresh_settings_icons``）。系统图标不记——那是别人画的。
        request: tuple[str, int] | None = None
        if app.get("kind") == "default_browser":
            request = ("web", 22)
            icon = vector_widget_icon(self, *request)
            app = {"name": str(app.get("name") or "默认浏览器"), "path": "", "kind": "default_browser"}
        else:
            path = str(app.get("path") or "")
            if not path:
                return
            provider_icon = QFileIconProvider().icon(QFileInfo(path))
            if provider_icon.isNull():
                request = ("application", 17)
                icon = vector_widget_icon(self, *request)
            else:
                icon = fitted_application_icon(provider_icon, 22, self)
            app = {"name": str(app.get("name") or Path(path).stem), "path": path, "kind": "application"}
        item = QListWidgetItem(icon, "")
        item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsDragEnabled)
        item.setCheckState(Qt.CheckState.Unchecked)
        item.setData(Qt.ItemDataRole.UserRole, app)
        if request is not None:
            item.setData(THEMED_ICON_ROLE, request)
        item.setToolTip(app["path"] or "使用系统默认浏览器")
        item.setSizeHint(QSize(0, 52))
        self.list.addItem(item)
        detail = "系统默认浏览器" if app["kind"] == "default_browser" else app["path"]
        self.list.setItemWidget(item, QuickLaunchItemRow(app["name"], detail, self.list))
        self._sync_content_height()

    def apps(self) -> list[dict]:
        return [dict(self.list.item(index).data(Qt.ItemDataRole.UserRole)) for index in range(self.list.count())]

    def _choose_application(self) -> None:
        if self.list.count() >= MAX_QUICK_LAUNCH_ITEMS:
            return
        start_dir, name_filter = _application_dialog_options()
        path, _ = QFileDialog.getOpenFileName(
            self,
            "选择需要快捷启动的应用",
            start_dir,
            name_filter,
        )
        if path:
            self.add_app({"name": Path(path).stem, "path": path, "kind": "application"})

    def _remove_checked(self) -> None:
        for index in range(self.list.count() - 1, -1, -1):
            if self.list.item(index).checkState() == Qt.CheckState.Checked:
                self.list.takeItem(index)
        self._sync_content_height()

    def _add_default_browser(self) -> None:
        if not any(item.get("kind") == "default_browser" for item in self.apps()):
            self.add_app(DEFAULT_QUICK_LAUNCH_APPS[0])

    def _sync_content_height(self) -> None:
        count = self.list.count()
        self.count_label.setText(f"{count} 个快捷项")
        self.empty_label.setVisible(count == 0)
        self.list.setVisible(count > 0)
        if count:
            self.list.setFixedHeight(min(226, count * 56 + 10))
        at_limit = count >= MAX_QUICK_LAUNCH_ITEMS
        self.add_button.setEnabled(not at_limit)
        self.add_button.setToolTip(
            f"最多添加 {MAX_QUICK_LAUNCH_ITEMS} 个快捷项" if at_limit else ""
        )
        self.changed.emit()

    def eventFilter(self, watched, event) -> bool:  # noqa: N802
        if watched is not self.list.viewport():
            return super().eventFilter(watched, event)
        event_type = event.type()
        if (
            event_type == QEvent.Type.MouseButtonPress
            and event.button() == Qt.MouseButton.LeftButton
        ):
            point = event.position().toPoint()
            item = self.list.itemAt(point)
            self._press_pos = point
            self._press_item = item
            self._dragging = False
            self._press_on_check = bool(
                item is not None
                and point.x() <= self.list.visualItemRect(item).left() + 36
            )
            return super().eventFilter(watched, event)
        if (
            event_type == QEvent.Type.MouseMove
            and event.buttons() & Qt.MouseButton.LeftButton
        ):
            if self._press_pos is not None:
                if (event.position().toPoint() - self._press_pos).manhattanLength() >= (
                    QApplication.startDragDistance()
                ):
                    self._dragging = True
            if self.list.state() == QAbstractItemView.State.DraggingState:
                self._dragging = True
            return super().eventFilter(watched, event)
        if event_type in (QEvent.Type.Drop, QEvent.Type.DragLeave):
            self._dragging = True
            return super().eventFilter(watched, event)
        if (
            event_type == QEvent.Type.MouseButtonRelease
            and event.button() == Qt.MouseButton.LeftButton
        ):
            dragging = (
                self._dragging
                or self.list.state() == QAbstractItemView.State.DraggingState
            )
            press_item = self._press_item
            press_on_check = self._press_on_check
            self._press_pos = None
            self._press_item = None
            self._press_on_check = False
            self._dragging = False
            if dragging:
                return super().eventFilter(watched, event)
            point = event.position().toPoint()
            item = self.list.itemAt(point)
            if (
                item is not None
                and item is press_item
                and press_on_check
            ):
                row = self.list.visualItemRect(item)
                if point.x() <= row.left() + 36:
                    checked = item.checkState() == Qt.CheckState.Checked
                    item.setCheckState(
                        Qt.CheckState.Unchecked if checked else Qt.CheckState.Checked
                    )
                    return True
            return super().eventFilter(watched, event)
        return super().eventFilter(watched, event)
