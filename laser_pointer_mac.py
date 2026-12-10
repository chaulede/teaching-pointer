import sys
import time
import math
from PyQt6.QtWidgets import (
    QApplication,
    QWidget,
    QSystemTrayIcon,
    QMenu,
    QVBoxLayout,
    QLayout,
    QPushButton,
    QFrame,
)
from PyQt6.QtCore import Qt, QTimer, QPointF, QRectF
from PyQt6.QtGui import (
    QPainter,
    QColor,
    QPen,
    QBrush,
    QRadialGradient,
    QCursor,
    QPainterPath,
    QPixmap,
    QIcon,
    QAction,
    QActionGroup,
    QPolygonF,
    QFont,
)
from pynput import keyboard as pynput_kb


def create_pen_cursor(accent_color: QColor) -> QCursor:
    """绘制高精度画笔光标，热点精确绑定在左下角笔尖 (2, 29)"""
    pixmap = QPixmap(32, 32)
    pixmap.fill(Qt.GlobalColor.transparent)

    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)

    body = QPolygonF([
        QPointF(8.5, 20.5),
        QPointF(23.5, 5.5),
        QPointF(26.5, 8.5),
        QPointF(11.5, 23.5),
    ])
    painter.setPen(QPen(QColor(255, 255, 255, 220), 1.2))
    painter.setBrush(QColor(38, 44, 58, 245))
    painter.drawPolygon(body)

    cap = QPolygonF([
        QPointF(23.5, 5.5),
        QPointF(26.0, 3.0),
        QPointF(29.0, 6.0),
        QPointF(26.5, 8.5),
    ])
    painter.setBrush(accent_color)
    painter.drawPolygon(cap)

    cone = QPolygonF([
        QPointF(2.0, 29.0),
        QPointF(8.5, 20.5),
        QPointF(11.5, 23.5),
    ])
    painter.setPen(QPen(QColor(255, 255, 255, 220), 1.0))
    painter.setBrush(QColor(240, 242, 248, 245))
    painter.drawPolygon(cone)

    tip = QPolygonF([
        QPointF(2.0, 29.0),
        QPointF(5.2, 24.8),
        QPointF(6.8, 26.4),
    ])
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(accent_color)
    painter.drawPolygon(tip)

    painter.end()
    return QCursor(pixmap, 2, 29)


def create_eraser_cursor() -> QCursor:
    """绘制带中心感应圈的橡皮擦光标，热点在中心 (16, 16)"""
    pixmap = QPixmap(32, 32)
    pixmap.fill(Qt.GlobalColor.transparent)

    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)

    pen = QPen(QColor(255, 255, 255, 220), 1.4, Qt.PenStyle.DashLine)
    painter.setPen(pen)
    painter.setBrush(QColor(255, 110, 140, 35))
    painter.drawEllipse(QPointF(16, 16), 13, 13)

    painter.save()
    painter.translate(16, 16)
    painter.rotate(-35)
    painter.setPen(QPen(QColor(255, 255, 255, 230), 1.0))
    painter.setBrush(QColor(255, 118, 148, 240))
    painter.drawRoundedRect(QRectF(-7, -4.5, 8.5, 9), 2, 2)
    painter.setBrush(QColor(235, 240, 248, 245))
    painter.drawRoundedRect(QRectF(0.5, -4.5, 6.5, 9), 2, 2)
    painter.restore()

    painter.end()
    return QCursor(pixmap, 16, 16)


def _dist_point_to_segment(p: QPointF, a: QPointF, b: QPointF) -> float:
    dx = b.x() - a.x()
    dy = b.y() - a.y()
    len_sq = dx * dx + dy * dy
    if len_sq == 0:
        return math.hypot(p.x() - a.x(), p.y() - a.y())
    t = ((p.x() - a.x()) * dx + (p.y() - a.y()) * dy) / len_sq
    t = max(0.0, min(1.0, t))
    proj_x = a.x() + t * dx
    proj_y = a.y() + t * dy
    return math.hypot(p.x() - proj_x, p.y() - proj_y)


class AnnotationItem:
    """批注/板书元素（支持持久保留与临时淡出两种模式）"""
    def __init__(
        self,
        shape_type: str,
        color: QColor,
        width: float,
        start_pos: QPointF,
        persistent: bool = False,
    ):
        self.shape_type = shape_type  # "freehand" | "rect" | "arrow"
        self.color = color
        self.width = width
        self.points = [start_pos]
        self.end_pos = start_pos
        self.persistent = persistent
        self.finished_time = None

    def hits_point(self, pos: QPointF, radius: float = 16.0) -> bool:
        threshold = radius + self.width * 0.5
        if self.shape_type == "freehand":
            if len(self.points) == 1:
                p = self.points[0]
                return math.hypot(pos.x() - p.x(), pos.y() - p.y()) <= threshold
            for i in range(1, len(self.points)):
                if _dist_point_to_segment(pos, self.points[i - 1], self.points[i]) <= threshold:
                    return True
            return False

        elif self.shape_type == "rect":
            rect = QRectF(self.points[0], self.end_pos).normalized()
            tl, tr = rect.topLeft(), rect.topRight()
            bl, br = rect.bottomLeft(), rect.bottomRight()
            edges = [(tl, tr), (tr, br), (br, bl), (bl, tl)]
            return any(_dist_point_to_segment(pos, a, b) <= threshold for a, b in edges)

        elif self.shape_type == "arrow":
            return _dist_point_to_segment(pos, self.points[0], self.end_pos) <= threshold

        return False


class FloatingToolbar(QWidget):
    """屏幕侧边迷你悬浮控制栏（不抢占焦点，可拖拽、真折叠、带橡皮擦与退出按钮）"""
    def __init__(self, overlay: "LaserPointerOverlay"):
        super().__init__()
        self.overlay = overlay
        self.collapsed = False
        self._drag_pos = None

        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_MacAlwaysShowToolWindow, True)

        self._build_ui()
        self._position_default()

    def _position_default(self):
        screen = QApplication.primaryScreen().availableGeometry()
        self.adjustSize()
        x = screen.right() - self.width() - 16
        y = screen.top() + (screen.height() - self.height()) // 2
        self.move(x, y)

    def _build_ui(self):
        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)
        root_layout.setSizeConstraint(QLayout.SizeConstraint.SetFixedSize)

        self.container = QFrame(self)
        self.container.setObjectName("toolbarContainer")
        self.container.setStyleSheet("""
            QFrame#toolbarContainer {
                background-color: rgba(24, 28, 38, 228);
                border: 1px solid rgba(255, 255, 255, 48);
                border-radius: 14px;
            }
            QPushButton {
                background-color: rgba(255, 255, 255, 16);
                color: #F2F5FA;
                border: 1px solid transparent;
                border-radius: 8px;
                font-family: "PingFang SC", "Helvetica Neue", sans-serif;
                font-size: 12px;
                padding: 3px 2px;
            }
            QPushButton:hover {
                background-color: rgba(255, 255, 255, 36);
            }
            QPushButton:pressed {
                background-color: rgba(255, 255, 255, 55);
            }
        """)

        self.inner_layout = QVBoxLayout(self.container)
        self.inner_layout.setContentsMargins(6, 6, 6, 7)
        self.inner_layout.setSpacing(6)
        self.inner_layout.setSizeConstraint(QLayout.SizeConstraint.SetFixedSize)

        self.btn_collapse = QPushButton("⋮⋮ 收起")
        self.btn_collapse.setFixedSize(48, 22)
        self.btn_collapse.setToolTip("按住可拖动位置 | 单击折叠/展开工具栏")
        self.btn_collapse.setStyleSheet("""
            QPushButton {
                background-color: transparent;
                color: rgba(210, 220, 235, 210);
                font-size: 10px;
                border: none;
            }
            QPushButton:hover {
                color: #FFFFFF;
                background-color: rgba(255, 255, 255, 24);
                border-radius: 6px;
            }
        """)
        self.btn_collapse.installEventFilter(self)
        self.inner_layout.addWidget(self.btn_collapse, alignment=Qt.AlignmentFlag.AlignCenter)

        self.body_widget = QWidget(self.container)
        body_layout = QVBoxLayout(self.body_widget)
        body_layout.setContentsMargins(0, 0, 0, 0)
        body_layout.setSpacing(5)
        body_layout.setSizeConstraint(QLayout.SizeConstraint.SetFixedSize)

        # 1. 模式切换（穿透 vs 自由书写）
        self.btn_mode = QPushButton("🖱️\n穿透")
        self.btn_mode.setFixedSize(46, 40)
        self.btn_mode.setToolTip("切换 穿透操作 / 自由写字画图模式 (Option+D)")
        self.btn_mode.clicked.connect(
            lambda: self.overlay.set_write_mode(not self.overlay.write_mode)
        )
        body_layout.addWidget(self.btn_mode, alignment=Qt.AlignmentFlag.AlignCenter)

        # 2. 教鞭光点开关
        self.btn_laser = QPushButton("🔴\n教鞭")
        self.btn_laser.setFixedSize(46, 40)
        self.btn_laser.setToolTip("开关教鞭光点 (Option+Q)")
        self.btn_laser.clicked.connect(
            lambda: self.overlay.set_active(not self.overlay.active)
        )
        body_layout.addWidget(self.btn_laser, alignment=Qt.AlignmentFlag.AlignCenter)

        # 3. 教鞭样式循环按钮
        self.btn_laser_style = QPushButton("✨\n样式")
        self.btn_laser_style.setFixedSize(46, 36)
        self.btn_laser_style.setToolTip("切换教鞭样式：红光 / 荧光圈 / 聚光灯 (Option+W)")
        self.btn_laser_style.clicked.connect(
            lambda: self.overlay.set_mode((self.overlay.mode + 1) % 3)
        )
        body_layout.addWidget(self.btn_laser_style, alignment=Qt.AlignmentFlag.AlignCenter)

        line1 = QFrame()
        line1.setFrameShape(QFrame.Shape.HLine)
        line1.setFixedWidth(36)
        line1.setStyleSheet("background-color: rgba(255,255,255,30); max-height: 1px;")
        body_layout.addWidget(line1, alignment=Qt.AlignmentFlag.AlignCenter)

        # 4. 快捷颜色圆点按钮组
        self.color_btns = []
        for idx, (cname, qcolor) in enumerate(self.overlay.pen_colors):
            btn = QPushButton()
            btn.setFixedSize(23, 23)
            btn.setToolTip(f"画笔颜色：{cname} (Option+C)")
            btn.clicked.connect(lambda checked, c=idx: self._on_color_clicked(c))
            body_layout.addWidget(btn, alignment=Qt.AlignmentFlag.AlignCenter)
            self.color_btns.append((btn, qcolor))

        line2 = QFrame()
        line2.setFrameShape(QFrame.Shape.HLine)
        line2.setFixedWidth(36)
        line2.setStyleSheet("background-color: rgba(255,255,255,30); max-height: 1px;")
        body_layout.addWidget(line2, alignment=Qt.AlignmentFlag.AlignCenter)

        # 5. 橡皮擦按钮
        self.btn_eraser = QPushButton("🧹\n橡皮")
        self.btn_eraser.setFixedSize(46, 38)
        self.btn_eraser.setToolTip("切换橡皮擦：按住拖动擦除碰到的线条 (Option+E)")
        self.btn_eraser.clicked.connect(
            lambda: self.overlay.set_eraser_mode(not self.overlay.eraser_mode)
        )
        body_layout.addWidget(self.btn_eraser, alignment=Qt.AlignmentFlag.AlignCenter)

        # 6. 撤销上一笔
        self.btn_undo = QPushButton("↩️\n撤销")
        self.btn_undo.setFixedSize(46, 36)
        self.btn_undo.setToolTip("撤销上一笔或恢复误擦 (Option+Z)")
        self.btn_undo.clicked.connect(self.overlay.undo_last)
        body_layout.addWidget(self.btn_undo, alignment=Qt.AlignmentFlag.AlignCenter)

        # 7. 清空屏幕
        self.btn_clear = QPushButton("🗑️\n清屏")
        self.btn_clear.setFixedSize(46, 36)
        self.btn_clear.setToolTip("清空全部屏幕板书 (Option+X)")
        self.btn_clear.clicked.connect(self.overlay.clear_annotations)
        body_layout.addWidget(self.btn_clear, alignment=Qt.AlignmentFlag.AlignCenter)

        # 8. 退出按钮
        self.btn_quit = QPushButton("❌\n退出")
        self.btn_quit.setFixedSize(46, 36)
        self.btn_quit.setToolTip("退出电子教鞭 (Option+Esc)")
        self.btn_quit.setStyleSheet("""
            QPushButton {
                background-color: rgba(255, 59, 48, 45);
                color: #FF8A84;
                border: 1px solid rgba(255, 59, 48, 90);
                border-radius: 8px;
                font-family: "PingFang SC";
                font-size: 11px;
            }
            QPushButton:hover {
                background-color: rgba(255, 59, 48, 190);
                color: #FFFFFF;
                border: 1px solid #FF8A84;
            }
        """)
        self.btn_quit.clicked.connect(self.overlay.quit_app)
        body_layout.addWidget(self.btn_quit, alignment=Qt.AlignmentFlag.AlignCenter)

        self.inner_layout.addWidget(self.body_widget)
        root_layout.addWidget(self.container)
        self.sync_state()

    def _on_color_clicked(self, idx: int):
        self.overlay.set_pen_color(idx)
        if self.overlay.eraser_mode:
            self.overlay.set_eraser_mode(False)
        elif not self.overlay.write_mode:
            self.overlay.set_write_mode(True)

    def sync_state(self):
        if self.overlay.write_mode and not self.overlay.eraser_mode:
            self.btn_mode.setText("✏️\n写字中")
            self.btn_mode.setStyleSheet("""
                QPushButton {
                    background-color: rgba(0, 168, 255, 210);
                    color: #FFFFFF;
                    border: 1px solid #66D9FF;
                    border-radius: 8px;
                    font-family: "PingFang SC";
                    font-size: 11px;
                    font-weight: bold;
                }
            """)
        elif self.overlay.write_mode and self.overlay.eraser_mode:
            self.btn_mode.setText("✏️\n切画笔")
            self.btn_mode.setStyleSheet("""
                QPushButton {
                    background-color: rgba(255, 255, 255, 22);
                    color: #E2E8F0;
                    border: 1px solid rgba(255,255,255,45);
                    border-radius: 8px;
                    font-family: "PingFang SC";
                    font-size: 11px;
                }
                QPushButton:hover { background-color: rgba(255, 255, 255, 42); }
            """)
        else:
            self.btn_mode.setText("🖱️\n穿透中")
            self.btn_mode.setStyleSheet("""
                QPushButton {
                    background-color: rgba(255, 255, 255, 18);
                    color: #DCE4F0;
                    border: 1px solid rgba(255,255,255,35);
                    border-radius: 8px;
                    font-family: "PingFang SC";
                    font-size: 11px;
                }
                QPushButton:hover { background-color: rgba(255, 255, 255, 38); }
            """)

        if self.overlay.write_mode and self.overlay.eraser_mode:
            self.btn_eraser.setText("🧹\n擦除中")
            self.btn_eraser.setStyleSheet("""
                QPushButton {
                    background-color: rgba(255, 95, 130, 215);
                    color: #FFFFFF;
                    border: 1px solid #FFB3C4;
                    border-radius: 8px;
                    font-family: "PingFang SC";
                    font-size: 11px;
                    font-weight: bold;
                }
            """)
        else:
            self.btn_eraser.setText("🧹\n橡皮")
            self.btn_eraser.setStyleSheet("""
                QPushButton {
                    background-color: rgba(255, 255, 255, 16);
                    color: #DCE4F0;
                    border: 1px solid transparent;
                    border-radius: 8px;
                    font-family: "PingFang SC";
                    font-size: 11px;
                }
                QPushButton:hover { background-color: rgba(255, 255, 255, 36); }
            """)

        if self.overlay.active and not self.overlay.write_mode:
            self.btn_laser.setStyleSheet("""
                QPushButton {
                    background-color: rgba(255, 65, 54, 175);
                    color: #FFFFFF;
                    border: 1px solid #FF857D;
                    border-radius: 8px;
                    font-family: "PingFang SC";
                    font-size: 11px;
                    font-weight: bold;
                }
            """)
        else:
            self.btn_laser.setStyleSheet("""
                QPushButton {
                    background-color: rgba(255, 255, 255, 16);
                    color: #B8C2D1;
                    border: 1px solid transparent;
                    border-radius: 8px;
                    font-family: "PingFang SC";
                    font-size: 11px;
                }
                QPushButton:hover { background-color: rgba(255, 255, 255, 36); }
            """)

        style_labels = ["🔴\n激光", "🟡\n光圈", "🔦\n聚光"]
        self.btn_laser_style.setText(style_labels[self.overlay.mode])

        for idx, (btn, qcolor) in enumerate(self.color_btns):
            r, g, b = qcolor.red(), qcolor.green(), qcolor.blue()
            if idx == self.overlay.pen_color_idx and not self.overlay.eraser_mode:
                btn.setStyleSheet(f"""
                    QPushButton {{
                        background-color: rgb({r}, {g}, {b});
                        border: 2.5px solid #FFFFFF;
                        border-radius: 11px;
                    }}
                """)
            else:
                btn.setStyleSheet(f"""
                    QPushButton {{
                        background-color: rgba({r}, {g}, {b}, 190);
                        border: 1px solid rgba(255, 255, 255, 70);
                        border-radius: 11px;
                    }}
                    QPushButton:hover {{
                        border: 2px solid #FFFFFF;
                    }}
                """)

    def eventFilter(self, obj, event):
        if obj is self.btn_collapse:
            if event.type() == event.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
                self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
                self._moved = False
                return True
            elif event.type() == event.Type.MouseMove and self._drag_pos is not None:
                delta = event.globalPosition().toPoint() - self.frameGeometry().topLeft() - self._drag_pos
                if delta.manhattanLength() > 3:
                    self._moved = True
                self.move(event.globalPosition().toPoint() - self._drag_pos)
                return True
            elif event.type() == event.Type.MouseButtonRelease and event.button() == Qt.MouseButton.LeftButton:
                self._drag_pos = None
                if not getattr(self, "_moved", False):
                    self.toggle_collapse()
                return True
        return super().eventFilter(obj, event)

    def toggle_collapse(self):
        self.collapsed = not self.collapsed
        self.body_widget.setVisible(not self.collapsed)
        if self.collapsed:
            self.btn_collapse.setText("✏️ 展开")
            self.inner_layout.setContentsMargins(6, 5, 6, 5)
        else:
            self.btn_collapse.setText("⋮⋮ 收起")
            self.inner_layout.setContentsMargins(6, 6, 6, 7)
        self.container.adjustSize()
        self.adjustSize()


class LaserPointerOverlay(QWidget):
    def __init__(self):
        super().__init__()
        self._base_flags = (
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setWindowFlags(self._base_flags | Qt.WindowType.WindowTransparentForInput)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_MacAlwaysShowToolWindow, True)

        self._sync_virtual_screen()

        self.active = True
        self.write_mode = False
        self.eraser_mode = False
        self.is_erasing = False
        self.eraser_pos = None
        self.eraser_radius = 18.0

        self.mode = 0
        self.trail = []
        self.max_trail = 12

        self.annotations = []
        self.undo_stack = []
        self.current_item = None
        self.stroke_width = 4.0
        self.hold_duration = 1.8
        self.fade_duration = 0.8

        self.pen_colors = [
            ("亮红", QColor(255, 65, 54)),
            ("荧光黄", QColor(255, 220, 0)),
            ("荧光绿", QColor(46, 204, 64)),
            ("亮蓝", QColor(0, 191, 255)),
            ("纯白", QColor(255, 255, 255)),
        ]
        self.pen_color_idx = 0

        self.pressed_keys = set()

        self.toolbar = FloatingToolbar(self)
        self.init_tray()

        self.timer = QTimer(self)
        self.timer.timeout.connect(self.update_frame)
        self.timer.start(16)

        app = QApplication.instance()
        app.screenAdded.connect(lambda _: self._sync_virtual_screen())
        app.screenRemoved.connect(lambda _: self._sync_virtual_screen())

        self._start_global_keyboard_listener()

    def _sync_virtual_screen(self):
        virtual_rect = QApplication.primaryScreen().virtualGeometry()
        self.setGeometry(virtual_rect)

    def _update_cursor(self):
        if not self.write_mode:
            self.unsetCursor()
        elif self.eraser_mode:
            self.setCursor(create_eraser_cursor())
        else:
            _, color = self.pen_colors[self.pen_color_idx]
            self.setCursor(create_pen_cursor(color))

    def _start_global_keyboard_listener(self):
        def on_press(key):
            self.pressed_keys.add(key)

        def on_release(key):
            self.pressed_keys.discard(key)

        self.key_listener = pynput_kb.Listener(on_press=on_press, on_release=on_release)
        self.key_listener.daemon = True
        self.key_listener.start()

        self.hotkey_listener = pynput_kb.GlobalHotKeys({
            "<alt>+q": self.toggle_active_threadsafe,
            "<alt>+d": self.toggle_write_mode_threadsafe,
            "<alt>+e": self.toggle_eraser_mode_threadsafe,
            "<alt>+w": self.switch_mode_threadsafe,
            "<alt>+c": self.switch_pen_color_threadsafe,
            "<alt>+z": self.undo_last_threadsafe,
            "<alt>+x": self.clear_annotations_threadsafe,
            "<alt>+<esc>": self.quit_app_threadsafe,
        })
        self.hotkey_listener.daemon = True
        self.hotkey_listener.start()

    def _is_alt_down(self) -> bool:
        return any(
            k in self.pressed_keys
            for k in (pynput_kb.Key.alt, pynput_kb.Key.alt_l, pynput_kb.Key.alt_r)
        )

    def _is_shift_down(self) -> bool:
        return any(
            k in self.pressed_keys
            for k in (pynput_kb.Key.shift, pynput_kb.Key.shift_l, pynput_kb.Key.shift_r)
        )

    def _is_ctrl_down(self) -> bool:
        return any(
            k in self.pressed_keys
            for k in (pynput_kb.Key.ctrl, pynput_kb.Key.ctrl_l, pynput_kb.Key.ctrl_r)
        )

    def create_tray_icon(self) -> QIcon:
        pixmap = QPixmap(64, 64)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        grad = QRadialGradient(32, 32, 30)
        if self.write_mode:
            grad.setColorAt(0.0, QColor(255, 255, 255, 255))
            grad.setColorAt(0.4, QColor(0, 191, 255, 240))
            grad.setColorAt(1.0, QColor(0, 120, 255, 0))
        elif self.active:
            grad.setColorAt(0.0, QColor(255, 255, 255, 255))
            grad.setColorAt(0.35, QColor(255, 45, 45, 240))
            grad.setColorAt(0.8, QColor(255, 0, 0, 90))
            grad.setColorAt(1.0, QColor(255, 0, 0, 0))
        else:
            grad.setColorAt(0.0, QColor(220, 220, 220, 230))
            grad.setColorAt(0.45, QColor(140, 140, 140, 200))
            grad.setColorAt(1.0, QColor(120, 120, 120, 0))

        painter.setBrush(QBrush(grad))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawEllipse(2, 2, 60, 60)
        painter.end()
        return QIcon(pixmap)

    def init_tray(self):
        self.tray_icon = QSystemTrayIcon(self)
        self.tray_icon.setIcon(self.create_tray_icon())
        self.tray_icon.setToolTip("全局电子教鞭与板书")

        menu = QMenu()

        self.action_show_toolbar = QAction("显示侧边悬浮工具栏", self)
        self.action_show_toolbar.setCheckable(True)
        self.action_show_toolbar.setChecked(True)
        self.action_show_toolbar.triggered.connect(self.toggle_toolbar_visible)
        menu.addAction(self.action_show_toolbar)

        self.action_write_mode = QAction("自由写字/画图模式 (Option+D)", self)
        self.action_write_mode.setCheckable(True)
        self.action_write_mode.setChecked(self.write_mode)
        self.action_write_mode.triggered.connect(self.set_write_mode)
        menu.addAction(self.action_write_mode)

        self.action_eraser_mode = QAction("橡皮擦工具 (Option+E)", self)
        self.action_eraser_mode.setCheckable(True)
        self.action_eraser_mode.setChecked(self.eraser_mode)
        self.action_eraser_mode.triggered.connect(self.set_eraser_mode)
        menu.addAction(self.action_eraser_mode)

        self.action_toggle = QAction("启用教鞭光点 (Option+Q)", self)
        self.action_toggle.setCheckable(True)
        self.action_toggle.setChecked(self.active)
        self.action_toggle.triggered.connect(self.set_active)
        menu.addAction(self.action_toggle)

        menu.addSeparator()

        mode_menu = menu.addMenu("教鞭样式 (Option+W)")
        self.mode_group = QActionGroup(self)
        self.mode_actions = []
        mode_names = ["红色激光拖尾", "金色荧光指示圈", "聚光灯模式"]
        for idx, name in enumerate(mode_names):
            act = QAction(name, self, checkable=True)
            act.setChecked(idx == self.mode)
            act.triggered.connect(lambda checked, m=idx: self.set_mode(m))
            self.mode_group.addAction(act)
            mode_menu.addAction(act)
            self.mode_actions.append(act)

        color_menu = menu.addMenu("画笔颜色 (Option+C)")
        self.color_group = QActionGroup(self)
        self.color_actions = []
        for idx, (cname, _) in enumerate(self.pen_colors):
            act = QAction(cname, self, checkable=True)
            act.setChecked(idx == self.pen_color_idx)
            act.triggered.connect(lambda checked, c=idx: self.set_pen_color(c))
            self.color_group.addAction(act)
            color_menu.addAction(act)
            self.color_actions.append(act)

        width_menu = menu.addMenu("画笔粗细")
        width_group = QActionGroup(self)
        widths = [("细 (2.5px - 适合写汉字)", 2.5), ("中 (4.0px - 默认)", 4.0), ("粗 (7.5px)", 7.5)]
        for label, val in widths:
            act = QAction(label, self, checkable=True)
            act.setChecked(abs(self.stroke_width - val) < 0.1)
            act.triggered.connect(lambda checked, w=val: self.set_stroke_width(w))
            width_group.addAction(act)
            width_menu.addAction(act)

        time_menu = menu.addMenu("临时批注停留时间")
        time_group = QActionGroup(self)
        durations = [("快速 (0.8 秒)", 0.8), ("标准 (1.8 秒 - 默认)", 1.8), ("持久 (3.5 秒)", 3.5)]
        for label, val in durations:
            act = QAction(label, self, checkable=True)
            act.setChecked(abs(self.hold_duration - val) < 0.1)
            act.triggered.connect(lambda checked, d=val: self.set_hold_duration(d))
            time_group.addAction(act)
            time_menu.addAction(act)

        menu.addSeparator()

        action_undo = QAction("撤销上一步 (Option+Z)", self)
        action_undo.triggered.connect(self.undo_last)
        menu.addAction(action_undo)

        action_clear = QAction("清空全部板书 (Option+X)", self)
        action_clear.triggered.connect(self.clear_annotations)
        menu.addAction(action_clear)

        action_quit = QAction("退出程序 (Option+Esc)", self)
        action_quit.triggered.connect(self.quit_app)
        menu.addAction(action_quit)

        self.tray_icon.setContextMenu(menu)
        self.tray_icon.show()

    def toggle_toolbar_visible(self, visible: bool):
        self.toolbar.setVisible(visible)

    def _apply_window_passthrough(self, passthrough: bool):
        if passthrough:
            self.setWindowFlags(self._base_flags | Qt.WindowType.WindowTransparentForInput)
        else:
            self.setWindowFlags(self._base_flags)
        self.show()
        if self.toolbar.isVisible():
            self.toolbar.raise_()

    def showEvent(self, event):
        super().showEvent(event)
        if not self.toolbar.isVisible() and self.action_show_toolbar.isChecked():
            self.toolbar.show()
        self.toolbar.raise_()

    def set_write_mode(self, enabled: bool):
        self.write_mode = enabled
        self.is_erasing = False
        self.eraser_pos = None
        if not enabled:
            self.eraser_mode = False

        if self.current_item is not None:
            if self._is_item_valid(self.current_item):
                if not self.current_item.persistent:
                    self.current_item.finished_time = time.time()
                self._commit_item(self.current_item)
            self.current_item = None

        self._apply_window_passthrough(not self.write_mode)
        self.action_write_mode.setChecked(self.write_mode)
        self.action_eraser_mode.setChecked(self.eraser_mode)
        self.tray_icon.setIcon(self.create_tray_icon())
        self.toolbar.sync_state()
        self._update_cursor()
        self.update()

    def set_eraser_mode(self, enabled: bool):
        self.eraser_mode = enabled
        self.is_erasing = False
        self.eraser_pos = None
        if enabled and not self.write_mode:
            self.write_mode = True
            self._apply_window_passthrough(False)

        self.action_write_mode.setChecked(self.write_mode)
        self.action_eraser_mode.setChecked(self.eraser_mode)
        self.tray_icon.setIcon(self.create_tray_icon())
        self.toolbar.sync_state()
        self._update_cursor()
        self.update()

    def set_active(self, state: bool):
        self.active = state
        self.trail.clear()
        self.action_toggle.setChecked(self.active)
        self.tray_icon.setIcon(self.create_tray_icon())
        self.toolbar.sync_state()
        self.update()

    def set_mode(self, mode_idx: int):
        self.mode = mode_idx
        self.mode_actions[mode_idx].setChecked(True)
        self.toolbar.sync_state()
        self.update()

    def set_pen_color(self, color_idx: int):
        self.pen_color_idx = color_idx
        self.color_actions[color_idx].setChecked(True)
        self.toolbar.sync_state()
        self._update_cursor()

    def set_stroke_width(self, width: float):
        self.stroke_width = width

    def set_hold_duration(self, duration: float):
        self.hold_duration = duration

    def _commit_item(self, item: AnnotationItem):
        self.annotations.append(item)
        if item.persistent:
            self.undo_stack.append(("add", item))

    def _erase_at(self, pos: QPointF):
        remaining = []
        erased_any = False
        for item in self.annotations:
            if item.hits_point(pos, self.eraser_radius):
                if item.persistent:
                    self.undo_stack.append(("erase", item))
                erased_any = True
            else:
                remaining.append(item)
        if erased_any:
            self.annotations = remaining

    def undo_last(self):
        while self.undo_stack:
            action, item = self.undo_stack.pop()
            if action == "add" and item in self.annotations:
                self.annotations.remove(item)
                self.update()
                return
            elif action == "erase" and item not in self.annotations:
                self.annotations.append(item)
                self.update()
                return

    def clear_annotations(self):
        self.annotations.clear()
        self.undo_stack.clear()
        self.current_item = None
        self.update()

    def toggle_active_threadsafe(self):
        QTimer.singleShot(0, lambda: self.set_active(not self.active))

    def toggle_write_mode_threadsafe(self):
        QTimer.singleShot(0, lambda: self.set_write_mode(not self.write_mode))

    def toggle_eraser_mode_threadsafe(self):
        QTimer.singleShot(0, lambda: self.set_eraser_mode(not self.eraser_mode))

    def switch_mode_threadsafe(self):
        QTimer.singleShot(0, lambda: self.set_mode((self.mode + 1) % 3))

    def switch_pen_color_threadsafe(self):
        QTimer.singleShot(0, lambda: self.set_pen_color((self.pen_color_idx + 1) % len(self.pen_colors)))

    def undo_last_threadsafe(self):
        QTimer.singleShot(0, self.undo_last)

    def clear_annotations_threadsafe(self):
        QTimer.singleShot(0, self.clear_annotations)

    def quit_app_threadsafe(self):
        QTimer.singleShot(0, self.quit_app)

    def quit_app(self):
        self.toolbar.close()
        self.tray_icon.hide()
        QApplication.quit()

    def mousePressEvent(self, event):
        if not self.write_mode or event.button() != Qt.MouseButton.LeftButton:
            return
        pos = event.position()
        if self.eraser_mode:
            self.is_erasing = True
            self.eraser_pos = pos
            self._erase_at(pos)
            self.update()
            return

        mods = event.modifiers()
        if mods & Qt.KeyboardModifier.ShiftModifier:
            shape = "rect"
        elif mods & Qt.KeyboardModifier.ControlModifier:
            shape = "arrow"
        else:
            shape = "freehand"

        _, color = self.pen_colors[self.pen_color_idx]
        self.current_item = AnnotationItem(
            shape, color, self.stroke_width, pos, persistent=True
        )
        self.update()

    def mouseMoveEvent(self, event):
        if not self.write_mode:
            return
        pos = event.position()
        if self.eraser_mode:
            if self.is_erasing:
                self.eraser_pos = pos
                self._erase_at(pos)
                self.update()
            return

        if self.current_item is not None:
            if self.current_item.shape_type == "freehand":
                last_pt = self.current_item.points[-1]
                if (pos - last_pt).manhattanLength() >= 1.2:
                    self.current_item.points.append(pos)
            else:
                self.current_item.end_pos = pos
            self.update()

    def mouseReleaseEvent(self, event):
        if not self.write_mode or event.button() != Qt.MouseButton.LeftButton:
            return
        if self.eraser_mode:
            self.is_erasing = False
            self.eraser_pos = None
            self.update()
            return

        if self.current_item is not None:
            if self._is_item_valid(self.current_item):
                self._commit_item(self.current_item)
            self.current_item = None
            self.update()

    def _detect_temp_draw_shape(self):
        if not self._is_alt_down():
            return None
        for k in self.pressed_keys:
            if isinstance(k, pynput_kb.KeyCode) and k.char and k.char.lower() in ("q", "d", "e", "w", "c", "z", "x"):
                return None
        if pynput_kb.Key.esc in self.pressed_keys:
            return None
        if self._is_shift_down():
            return "rect"
        if self._is_ctrl_down():
            return "arrow"
        return "freehand"

    def _is_item_valid(self, item: AnnotationItem) -> bool:
        if item.shape_type == "freehand":
            return len(item.points) > 1
        start = item.points[0]
        return (item.end_pos - start).manhattanLength() >= 8.0

    def update_frame(self):
        now = time.time()
        pos = QPointF(self.mapFromGlobal(QCursor.pos()))

        if not self.write_mode:
            target_shape = self._detect_temp_draw_shape()
            if target_shape is not None:
                if self.current_item is None:
                    _, color = self.pen_colors[self.pen_color_idx]
                    self.current_item = AnnotationItem(
                        target_shape, color, self.stroke_width, pos, persistent=False
                    )
                elif self.current_item.shape_type != target_shape:
                    if self._is_item_valid(self.current_item):
                        self.current_item.finished_time = now
                        self.annotations.append(self.current_item)
                    _, color = self.pen_colors[self.pen_color_idx]
                    self.current_item = AnnotationItem(
                        target_shape, color, self.stroke_width, pos, persistent=False
                    )
                else:
                    if target_shape == "freehand":
                        last_pt = self.current_item.points[-1]
                        if (pos - last_pt).manhattanLength() >= 2.0:
                            self.current_item.points.append(pos)
                    else:
                        self.current_item.end_pos = pos
            else:
                if self.current_item is not None and not self.current_item.persistent:
                    if self._is_item_valid(self.current_item):
                        self.current_item.finished_time = now
                        self.annotations.append(self.current_item)
                    self.current_item = None

        total_life = self.hold_duration + self.fade_duration
        self.annotations = [
            item for item in self.annotations
            if item.persistent
            or item.finished_time is None
            or (now - item.finished_time) < total_life
        ]

        if self.active:
            self.trail.append(pos)
            if len(self.trail) > self.max_trail:
                self.trail.pop(0)

        if self.active or self.annotations or self.current_item is not None or self.write_mode:
            self.update()

    def _draw_annotation(self, painter: QPainter, item: AnnotationItem, alpha_ratio: float):
        stroke_color = QColor(item.color)
        stroke_color.setAlpha(int(242 * alpha_ratio))
        pen = QPen(
            stroke_color,
            item.width,
            Qt.PenStyle.SolidLine,
            Qt.PenCapStyle.RoundCap,
            Qt.PenJoinStyle.RoundJoin,
        )
        painter.setPen(pen)

        if item.shape_type == "freehand":
            if len(item.points) < 2:
                return
            painter.setBrush(Qt.BrushStyle.NoBrush)
            path = QPainterPath(item.points[0])
            for pt in item.points[1:]:
                path.lineTo(pt)
            painter.drawPath(path)

        elif item.shape_type == "rect":
            rect = QRectF(item.points[0], item.end_pos).normalized()
            fill_color = QColor(item.color)
            fill_color.setAlpha(int(36 * alpha_ratio))
            painter.setBrush(QBrush(fill_color))
            painter.drawRoundedRect(rect, 8.0, 8.0)

        elif item.shape_type == "arrow":
            start = item.points[0]
            end = item.end_pos
            dx = end.x() - start.x()
            dy = end.y() - start.y()
            length = math.hypot(dx, dy)
            if length < 6.0:
                return

            angle = math.atan2(dy, dx)
            head_len = max(14.0, item.width * 3.6)
            head_angle = math.radians(26)

            shaft_end = QPointF(
                end.x() - (head_len * 0.65) * math.cos(angle),
                end.y() - (head_len * 0.65) * math.sin(angle),
            )
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawLine(start, shaft_end)

            p1 = QPointF(
                end.x() - head_len * math.cos(angle - head_angle),
                end.y() - head_len * math.sin(angle - head_angle),
            )
            p2 = QPointF(
                end.x() - head_len * math.cos(angle + head_angle),
                end.y() - head_len * math.sin(angle + head_angle),
            )
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QBrush(stroke_color))
            painter.drawPolygon(QPolygonF([end, p1, p2]))

    def _draw_write_mode_banner(self, painter: QPainter):
        primary_geo = QApplication.primaryScreen().geometry()
        local_top_left = self.mapFromGlobal(primary_geo.topLeft())

        banner_w = 500
        banner_h = 34
        x = local_top_left.x() + (primary_geo.width() - banner_w) / 2
        y = local_top_left.y() + 34
        rect = QRectF(x, y, banner_w, banner_h)

        if self.eraser_mode:
            border_color = QColor(255, 110, 145, 200)
            dot_color = QColor(255, 110, 145)
            text = "橡皮擦模式（按住左键拖动擦除笔画 | Option+E 切回画笔 | Option+D 恢复操作）"
        else:
            border_color = QColor(0, 191, 255, 180)
            _, dot_color = self.pen_colors[self.pen_color_idx]
            text = "全局板书书写中（左键写字画图 | Option+E 橡皮 | Option+D 恢复操作 | Option+Z 撤销）"

        painter.setPen(QPen(border_color, 1.5))
        painter.setBrush(QColor(20, 25, 35, 185))
        painter.drawRoundedRect(rect, 17, 17)

        painter.setBrush(QBrush(dot_color))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawEllipse(QPointF(x + 22, y + banner_h / 2), 6, 6)

        painter.setPen(QColor(245, 248, 255, 240))
        font = QFont("PingFang SC", 11)
        font.setBold(True)
        painter.setFont(font)
        painter.drawText(
            QRectF(x + 36, y, banner_w - 44, banner_h),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            text,
        )

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        now = time.time()

        if self.write_mode:
            painter.fillRect(self.rect(), QColor(0, 0, 0, 1))

        if self.active and not self.write_mode and self.trail:
            current_pos = self.trail[-1]
            if self.mode == 0:
                for i in range(1, len(self.trail)):
                    alpha = int(180 * (i / len(self.trail)))
                    width = 6 * (i / len(self.trail))
                    pen = QPen(QColor(255, 40, 40, alpha), width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
                    painter.setPen(pen)
                    painter.drawLine(self.trail[i - 1], self.trail[i])

                grad = QRadialGradient(current_pos, 22)
                grad.setColorAt(0.0, QColor(255, 255, 255, 255))
                grad.setColorAt(0.3, QColor(255, 30, 30, 220))
                grad.setColorAt(1.0, QColor(255, 0, 0, 0))
                painter.setBrush(QBrush(grad))
                painter.setPen(Qt.PenStyle.NoPen)
                painter.drawEllipse(current_pos, 22, 22)

            elif self.mode == 1:
                painter.setPen(QPen(QColor(255, 215, 0, 230), 4))
                painter.setBrush(QColor(255, 230, 0, 35))
                painter.drawEllipse(current_pos, 28, 28)

            elif self.mode == 2:
                painter.fillRect(self.rect(), QColor(0, 0, 0, 110))
                painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Clear)
                painter.setBrush(QBrush(Qt.GlobalColor.black))
                painter.setPen(Qt.PenStyle.NoPen)
                painter.drawEllipse(current_pos, 90, 90)
                painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)

        for item in self.annotations:
            if item.persistent:
                alpha_ratio = 1.0
            else:
                elapsed = now - item.finished_time
                if elapsed <= self.hold_duration:
                    alpha_ratio = 1.0
                else:
                    alpha_ratio = max(0.0, 1.0 - (elapsed - self.hold_duration) / self.fade_duration)
            self._draw_annotation(painter, item, alpha_ratio)

        if self.current_item is not None:
            self._draw_annotation(painter, self.current_item, 1.0)

        if self.write_mode and self.eraser_mode and self.is_erasing and self.eraser_pos is not None:
            painter.setPen(QPen(QColor(255, 118, 148, 230), 2.0))
            painter.setBrush(QColor(255, 118, 148, 45))
            painter.drawEllipse(self.eraser_pos, self.eraser_radius, self.eraser_radius)

        if self.write_mode:
            self._draw_write_mode_banner(painter)


if __name__ == "__main__":
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    overlay = LaserPointerOverlay()
    overlay.show()
    sys.exit(app.exec())
