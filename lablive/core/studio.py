"""lablive Studio — ComfyUI 스타일 장비 중심 노드 워크벤치 (PySide6 + pyqtgraph).

- 흰 배경 + 검정 테두리 흰색 노드 카드 (노드 안에 모드·핵심 파라미터·실시간 상태 직접 표시)
- 왼쪽 접이식 라이브러리 패널: [프리셋] 탭 + [모드 / 노드] 탭 + 속성 인스펙터
- 자유 그룹 박스(GroupItem): 그룹 간 순서, 그룹 내 노드 순서(step_order, 같은 번호 병렬), 반복, 대기, Mute
- Hold 모드(2400 DC Bias 등)는 다음 단계 동안 출력 유지 후 종료/오류/중단/ESTOP 시 일괄 safe_off()
"""
from __future__ import annotations

import json
import math
from dataclasses import replace
import os
from copy import deepcopy
import queue
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import QPointF, Qt, QTimer
from PySide6.QtGui import QBrush, QColor, QFont, QKeyEvent, QPainter, QPainterPath, QPen, QWheelEvent
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QGraphicsEllipseItem,
    QGraphicsItem,
    QGraphicsPathItem,
    QGraphicsRectItem,
    QGraphicsScene,
    QGraphicsSimpleTextItem,
    QGraphicsView,
    QGroupBox,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QSplitter,
    QTabWidget,
    QToolBar,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .. import __version__, config
from .bench import emergency_shutdown, load_bench, scan_all_buses
from .binding import check_bindings, mode_port, output_errors, role_specs
from .http_analysis import connection_settings
from .driver import DriverRegistry, run_status_label
from .estop import EstopReport, perform_estop
from .flow import (
    FlowEdge,
    FlowEngine,
    FlowGraph,
    FlowGroup,
    FlowNode,
    PortSpec,
    PresetLibrary,
    WorkflowExecutor,
    node_device_key,
)
from .group_library import GroupLibrary, public_ports, role_fields
from .modes import DRIVER_LABELS, ModeRegistry, save_custom_yaml_mode
from .recipe import RecipeRegistry
from .safety import HardLimitError, LimitsStore, WarningAckRequiredError
from .store import LabStore

_PORT_RADIUS = 6.0
_NODE_WIDTH = 240.0
_HEADER_HEIGHT = 28.0
_PORT_STEP = 20.0
_GROUP_HEADER_H = 26.0


def _short_text(text: str, max_chars: int = 32) -> str:
    s = str(text or "")
    return s if len(s) <= max_chars else s[: max_chars - 1] + "…"


class PortItem(QGraphicsEllipseItem):
    def __init__(self, node_item: NodeItem, port_name: str, is_output: bool, y_pos: float):
        super().__init__(-_PORT_RADIUS, -_PORT_RADIUS, 2 * _PORT_RADIUS, 2 * _PORT_RADIUS, node_item)
        self.node_item = node_item
        self.port_name = port_name
        self.is_output = is_output
        color = "#f59e0b" if port_name == "record" else "#ffffff"
        self.setBrush(QBrush(QColor(color)))
        self.setPen(QPen(QColor("#111111"), 1.4))
        x_pos = _NODE_WIDTH if is_output else 0.0
        self.setPos(x_pos, y_pos)
        self.setZValue(4)

        self._label_item = QGraphicsSimpleTextItem(port_name, node_item)
        self._label_item.setBrush(QBrush(QColor("#111111")))
        self._label_item.setFont(QFont("Malgun Gothic", 8))
        self._label_item.setZValue(5)
        br = self._label_item.boundingRect()
        if is_output:
            self._label_item.setPos(_NODE_WIDTH - br.width() - 10, y_pos - br.height() / 2)
        else:
            self._label_item.setPos(10, y_pos - br.height() / 2)

    def scene_center(self) -> QPointF:
        return self.mapToScene(QPointF(0, 0))


class EdgeItem(QGraphicsPathItem):
    def __init__(self, edge: FlowEdge, src_port: PortItem, dst_port: PortItem):
        super().__init__()
        self.edge = edge
        self.src_port = src_port
        self.dst_port = dst_port
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsSelectable, True)
        self.setZValue(0)
        self.update_path()

    def update_path(self) -> None:
        p1 = self.src_port.scene_center()
        p2 = self.dst_port.scene_center()
        dx = max(40.0, abs(p2.x() - p1.x()) * 0.5)
        path = QPainterPath(p1)
        path.cubicTo(QPointF(p1.x() + dx, p1.y()), QPointF(p2.x() - dx, p2.y()), p2)
        self.setPath(path)

    def paint(self, painter: QPainter, option, widget=None) -> None:
        color = "#c62828" if self.isSelected() else ("#d97706" if self.edge.src_port == "record" else "#1565c0")
        painter.setPen(QPen(QColor(color), 2.5 if self.isSelected() else 2.0))
        painter.drawPath(self.path())


class GroupItem(QGraphicsRectItem):
    def __init__(self, group: FlowGroup, on_moved, on_selected):
        super().__init__(0, 0, group.w, group.h)
        self.group = group
        self._on_moved = on_moved
        self._on_selected = on_selected
        self._last_pos = QPointF(group.x, group.y)

        self.setPos(group.x, group.y)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsMovable, True)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsSelectable, True)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemSendsGeometryChanges, True)
        self.setZValue(-2)
        self.setBrush(QBrush(QColor("#f3f4f6" if group.muted else "#f8fafc")))
        self.setPen(QPen(QColor("#666666" if group.muted else "#111111"), 1.6, Qt.PenStyle.DashLine))

        self._header_rect = QGraphicsRectItem(0, 0, group.w, _GROUP_HEADER_H, self)
        self._header_rect.setBrush(QBrush(QColor("#e5e7eb" if group.muted else "#eef2f6")))
        self._header_rect.setPen(QPen(QColor("#111111"), 1.0))

        mute_txt = " [MUTE]" if group.muted else ""
        mode = (group.loop_kind.title() if group.loop_kind in ("if", "else")
                else f"×{group.repeat}  |  {group.settle_s:g}s")
        label = f"#{group.order}  {group.title}  |  {mode}{mute_txt}"
        if group.library_name:
            label += f"  |  {group.library_name} v{group.library_version} · {group.id}"
        self._title_item = QGraphicsSimpleTextItem(label, self)
        self._title_item.setBrush(QBrush(QColor("#555555" if group.muted else "#111111")))
        tf = QFont("Malgun Gothic", 9)
        tf.setBold(True)
        self._title_item.setFont(tf)
        tbr = self._title_item.boundingRect()
        self._title_item.setPos(8, (_GROUP_HEADER_H - tbr.height()) / 2)

    def itemChange(self, change, value):
        if change == QGraphicsItem.GraphicsItemChange.ItemPositionHasChanged:
            p = self.pos()
            dx = p.x() - self._last_pos.x()
            dy = p.y() - self._last_pos.y()
            self._last_pos = QPointF(p.x(), p.y())
            self.group.x = float(p.x())
            self.group.y = float(p.y())
            if self._on_moved and (dx or dy):
                self._on_moved(self.group.id, dx, dy)
        elif change == QGraphicsItem.GraphicsItemChange.ItemSelectedHasChanged and value:
            if self._on_selected:
                self._on_selected(self.group.id)
        return super().itemChange(change, value)


class NodeItem(QGraphicsRectItem):
    def __init__(self, node: FlowNode, mode_line: str, param_line: str, on_moved, on_selected):
        self.node = node
        self._on_moved = on_moved
        self._on_selected = on_selected
        self.in_ports: dict[str, PortItem] = {}
        self.out_ports: dict[str, PortItem] = {}

        has_inline = bool(mode_line or param_line or node.kind in ("instrument", "control", "source"))
        inline_h = 54.0 if has_inline else 0.0
        inputs, outputs = node.input_keys(), node.output_keys()
        rows = max(len(inputs), len(outputs), 1)
        height = _HEADER_HEIGHT + inline_h + 12.0 + rows * _PORT_STEP
        super().__init__(0, 0, _NODE_WIDTH, height)

        self.setPos(node.x, node.y)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsMovable, True)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsSelectable, True)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemSendsGeometryChanges, True)
        self.setBrush(QBrush(QColor("#ffffff")))
        self.setPen(QPen(QColor("#111111"), 1.6))
        self.setZValue(1)

        self._header_rect = QGraphicsRectItem(0, 0, _NODE_WIDTH, _HEADER_HEIGHT, self)
        self._header_rect.setBrush(QBrush(QColor("#f5f5f5")))
        self._header_rect.setPen(QPen(QColor("#111111"), 1.2))
        self._header_rect.setZValue(2)

        hdr_prefix = f"[#{node.step_order}] " if node.kind in ("instrument", "control", "source") else ""
        self._title_item = QGraphicsSimpleTextItem(_short_text(hdr_prefix + node.title, 30), self)
        self._title_item.setBrush(QBrush(QColor("#111111")))
        tf = QFont("Malgun Gothic", 9)
        tf.setBold(True)
        self._title_item.setFont(tf)
        self._title_item.setZValue(5)
        tbr = self._title_item.boundingRect()
        self._title_item.setPos(8, (_HEADER_HEIGHT - tbr.height()) / 2)

        self._mode_item: QGraphicsSimpleTextItem | None = None
        self._param_item: QGraphicsSimpleTextItem | None = None
        self._status_item: QGraphicsSimpleTextItem | None = None
        if has_inline:
            self._mode_item = QGraphicsSimpleTextItem(_short_text(mode_line, 34), self)
            self._mode_item.setBrush(QBrush(QColor("#111111")))
            mf = QFont("Malgun Gothic", 8)
            mf.setBold(True)
            self._mode_item.setFont(mf)
            self._mode_item.setPos(8, _HEADER_HEIGHT + 5)
            self._mode_item.setZValue(5)

            self._param_item = QGraphicsSimpleTextItem(_short_text(param_line, 38), self)
            self._param_item.setBrush(QBrush(QColor("#444444")))
            self._param_item.setFont(QFont("Malgun Gothic", 8))
            self._param_item.setPos(8, _HEADER_HEIGHT + 21)
            self._param_item.setZValue(5)

            self._status_item = QGraphicsSimpleTextItem("● 대기", self)
            self._status_item.setBrush(QBrush(QColor("#555555")))
            self._status_item.setFont(QFont("Malgun Gothic", 8))
            self._status_item.setPos(8, _HEADER_HEIGHT + 37)
            self._status_item.setZValue(5)

            self._sep_line = QGraphicsRectItem(0, _HEADER_HEIGHT + inline_h, _NODE_WIDTH, 1, self)
            self._sep_line.setBrush(QBrush(QColor("#d0d7de")))
            self._sep_line.setPen(QPen(Qt.PenStyle.NoPen))

        port_y0 = _HEADER_HEIGHT + inline_h + 16.0
        for i, pname in enumerate(inputs):
            self.in_ports[pname] = PortItem(self, pname, is_output=False, y_pos=port_y0 + i * _PORT_STEP)
        for i, pname in enumerate(outputs):
            self.out_ports[pname] = PortItem(self, pname, is_output=True, y_pos=port_y0 + i * _PORT_STEP)

    def set_status_text(self, text: str) -> None:
        if self._status_item is None:
            return
        self._status_item.setText(_short_text(f"● {text}", 38))
        self._status_item.setToolTip(text)
        up = text.upper()
        if any(word in up for word in ("충돌", "오류", "실패", "미확인", "FAIL", "TRIP")):
            color = "#c62828"
        elif "HOLD" in up:
            color = "#d97706"
        elif "측정" in text or "실행" in text or "대기:" in text or "설정" in text:
            color = "#1565c0"
        elif "완료" in text or up.startswith("OK"):
            color = "#1b5e20"
        else:
            color = "#555555"
        self._status_item.setBrush(QBrush(QColor(color)))

    def paint(self, painter: QPainter, option, widget=None) -> None:
        self.setPen(
            QPen(QColor("#1565c0") if self.isSelected() else QColor("#111111"), 2.2 if self.isSelected() else 1.6)
        )
        super().paint(painter, option, widget)

    def itemChange(self, change, value):
        if change == QGraphicsItem.GraphicsItemChange.ItemPositionHasChanged:
            p = self.pos()
            self.node.x = float(p.x())
            self.node.y = float(p.y())
            if self._on_moved:
                self._on_moved(self)
        elif change == QGraphicsItem.GraphicsItemChange.ItemSelectedHasChanged and value:
            if self._on_selected:
                self._on_selected(self.node.id)
        return super().itemChange(change, value)


class FlowCanvas(QGraphicsView):
    MIN_ZOOM = 0.2
    MAX_ZOOM = 3.0
    DEFAULT_VIEW_CENTER = QPointF(350.0, 260.0)

    def __init__(self, studio: StudioWindow):
        super().__init__()
        self.studio = studio
        self.scene_obj = QGraphicsScene(self)
        self.scene_obj.setBackgroundBrush(QBrush(QColor("#ffffff")))
        self.scene_obj.setSceneRect(-5000, -5000, 10000, 10000)
        self.setScene(self.scene_obj)
        self.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        self.setDragMode(QGraphicsView.DragMode.RubberBandDrag)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)

        self._drag_src_port: PortItem | None = None
        self._temp_line: QGraphicsPathItem | None = None
        self._panning: bool = False
        self._pan_last_pos: Any = None
        self._initial_center: QPointF = QPointF(self.DEFAULT_VIEW_CENTER)
        self._initial_zoom: float = 1.0
        self._initial_view_applied: bool = False

        self.btn_reset_view = QPushButton("위치·배율 초기화 (100%)", self.viewport())
        self.btn_reset_view.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_reset_view.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_reset_view.setToolTip("캔버스를 최초 위치와 100% 배율로 되돌립니다 (Ctrl+0 / Home)")
        self.btn_reset_view.setStyleSheet(
            "QPushButton {"
            "background-color: rgba(255, 255, 255, 235);"
            "color: #111111;"
            "border: 1px solid #111111;"
            "border-radius: 4px;"
            "padding: 4px 10px;"
            "font-weight: bold;"
            "}"
            "QPushButton:hover { background-color: #f1f5f9; }"
            "QPushButton:pressed { background-color: #e2e8f0; }"
        )
        self.btn_reset_view.clicked.connect(self.reset_view)
        self._update_view_controls()

    def current_zoom(self) -> float:
        return float(self.transform().m11())

    def set_initial_view(self, center: QPointF | None = None, zoom: float = 1.0) -> None:
        if center is None:
            rect = self.scene_obj.itemsBoundingRect()
            center = rect.center() if not rect.isEmpty() else QPointF(self.DEFAULT_VIEW_CENTER)
        self._initial_center = QPointF(center)
        self._initial_zoom = max(self.MIN_ZOOM, min(self.MAX_ZOOM, float(zoom)))
        self.reset_view()

    def reset_view(self) -> None:
        self.resetTransform()
        if abs(self._initial_zoom - 1.0) > 1e-6:
            self.scale(self._initial_zoom, self._initial_zoom)
        self.centerOn(self._initial_center)
        self._update_view_controls()

    def _update_view_controls(self) -> None:
        pct = max(1, round(self.current_zoom() * 100))
        self.btn_reset_view.setText(f"위치·배율 초기화 ({pct}%)")
        self.btn_reset_view.adjustSize()
        self._position_overlay_controls()

    def _position_overlay_controls(self) -> None:
        margin = 12
        vp = self.viewport().rect()
        x = max(margin, vp.width() - self.btn_reset_view.width() - margin)
        y = max(margin, vp.height() - self.btn_reset_view.height() - margin)
        self.btn_reset_view.move(x, y)
        self.btn_reset_view.raise_()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._position_overlay_controls()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._position_overlay_controls()
        if not self._initial_view_applied:
            self._initial_view_applied = True
            self.reset_view()

    def mousePressEvent(self, event) -> None:
        if event.button() in (Qt.MouseButton.RightButton, Qt.MouseButton.MiddleButton):
            self._panning = True
            self._pan_last_pos = event.position().toPoint() if hasattr(event, "position") else event.pos()
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return
        item = self.itemAt(event.pos())
        if isinstance(item, PortItem) and item.is_output and event.button() == Qt.MouseButton.LeftButton:
            self._drag_src_port = item
            self._temp_line = QGraphicsPathItem()
            self._temp_line.setPen(QPen(QColor("#d97706"), 2.0, Qt.PenStyle.DashLine))
            self.scene_obj.addItem(self._temp_line)
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if self._panning and self._pan_last_pos is not None:
            cur = event.position().toPoint() if hasattr(event, "position") else event.pos()
            delta = cur - self._pan_last_pos
            self._pan_last_pos = cur
            self.horizontalScrollBar().setValue(self.horizontalScrollBar().value() - delta.x())
            self.verticalScrollBar().setValue(self.verticalScrollBar().value() - delta.y())
            event.accept()
            return
        if self._drag_src_port is not None and self._temp_line is not None:
            p1 = self._drag_src_port.scene_center()
            p2 = self.mapToScene(event.pos())
            dx = max(40.0, abs(p2.x() - p1.x()) * 0.5)
            path = QPainterPath(p1)
            path.cubicTo(QPointF(p1.x() + dx, p1.y()), QPointF(p2.x() - dx, p2.y()), p2)
            self._temp_line.setPath(path)
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if self._panning and event.button() in (Qt.MouseButton.RightButton, Qt.MouseButton.MiddleButton):
            self._panning = False
            self._pan_last_pos = None
            self.unsetCursor()
            event.accept()
            return
        if self._drag_src_port is not None:
            item = self.itemAt(event.pos())
            if isinstance(item, PortItem) and not item.is_output and item.node_item is not self._drag_src_port.node_item:
                self.studio.connect_ports(
                    self._drag_src_port.node_item.node.id,
                    self._drag_src_port.port_name,
                    item.node_item.node.id,
                    item.port_name,
                )
            if self._temp_line is not None:
                self.scene_obj.removeItem(self._temp_line)
                self._temp_line = None
            self._drag_src_port = None
            return
        super().mouseReleaseEvent(event)

    def wheelEvent(self, event: QWheelEvent) -> None:
        delta_y = event.angleDelta().y()
        if delta_y == 0:
            return
        cur = self.current_zoom()
        step = 1.15 if delta_y > 0 else 1.0 / 1.15
        target = max(self.MIN_ZOOM, min(self.MAX_ZOOM, cur * step))
        if cur > 0 and abs(target - cur) > 1e-6:
            factor = target / cur
            self.scale(factor, factor)
            self._update_view_controls()
        event.accept()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace):
            self.studio.delete_selected()
            return
        if event.key() == Qt.Key.Key_Home or (
            event.key() == Qt.Key.Key_0 and bool(event.modifiers() & Qt.KeyboardModifier.ControlModifier)
        ):
            self.reset_view()
            event.accept()
            return
        super().keyPressEvent(event)


class PlotDisplayWidget(QGroupBox):
    def __init__(self, node: FlowNode):
        super().__init__(node.title)
        self.node = node
        self.mode = str(node.config.get("mode") or "2d")
        self._x_data: list[float] = []
        self._y_data: list[float] = []
        self._records: list[dict[str, Any]] = []
        self._last_record: dict[str, Any] = {}

        lay = QVBoxLayout(self)
        lay.setContentsMargins(4, 4, 4, 4)
        self.pw: pg.PlotWidget | None = None
        self.curve = None
        self.num_lbl: QLabel | None = None
        if self.mode == "numeric":
            self.num_lbl = QLabel("대기 중...")
            f = QFont("Consolas", 13)
            f.setBold(True)
            self.num_lbl.setFont(f)
            self.num_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.num_lbl.setMinimumHeight(60)
            lay.addWidget(self.num_lbl)
        else:
            pg.setConfigOptions(antialias=True, foreground="#111111", background="#ffffff")
            self.pw = pg.PlotWidget()
            self.pw.setBackground("#ffffff")
            self.pw.showGrid(x=True, y=True, alpha=0.2)
            for axis_name in ("bottom", "left"):
                ax = self.pw.getAxis(axis_name)
                ax.setPen(pg.mkPen("#111111"))
                ax.setTextPen(pg.mkPen("#111111"))
            self.pw.setMinimumHeight(180)
            self.curve = self.pw.plot(
                pen=pg.mkPen("#1565c0", width=2),
                symbol="o",
                symbolSize=5,
                symbolBrush="#1565c0",
                symbolPen="#1565c0",
            )
            lay.addWidget(self.pw)
            self.apply_config()

    def _rebuild_series_from_records(self) -> None:
        self._x_data.clear()
        self._y_data.clear()
        if self.mode == "numeric":
            return
        xk = str(self.node.config.get("x_key") or "freq_Hz")
        yk = str(self.node.config.get("y_key") or "Z")
        if self.mode == "waveform":
            for rec in reversed(self._records):
                xv, yv = rec.get(xk), rec.get(yk)
                if isinstance(xv, (list, np.ndarray)) and isinstance(yv, (list, np.ndarray)):
                    self._x_data = [float(a) for a in xv]
                    self._y_data = [float(b) for b in yv]
                    return
            return
        for rec in self._records:
            xv, yv = rec.get(xk), rec.get(yk)
            if isinstance(xv, (int, float)) and isinstance(yv, (int, float)):
                if math.isfinite(float(xv)) and math.isfinite(float(yv)):
                    self._x_data.append(float(xv))
                    self._y_data.append(float(yv))

    def apply_config(self) -> None:
        self.setTitle(self.node.title)
        if self.pw is not None:
            xk = str(self.node.config.get("x_key") or "x")
            yk = str(self.node.config.get("y_key") or "y")
            self.pw.setLabel("bottom", xk)
            self.pw.setLabel("left", yk)
            self.pw.setLogMode(x=bool(self.node.config.get("log_x", False)), y=bool(self.node.config.get("log_y", False)))
            self._rebuild_series_from_records()
            self.redraw()
        else:
            self.redraw()

    def clear_data(self) -> None:
        self._x_data.clear()
        self._y_data.clear()
        self._records.clear()
        self._last_record.clear()
        if self.curve is not None:
            self.curve.setData([], [])
        if self.num_lbl is not None:
            self.num_lbl.setText("대기 중...")

    def push_record(self, rec: dict[str, Any]) -> None:
        rec_copy = dict(rec)
        self._records.append(rec_copy)
        self._last_record = rec_copy
        if self.mode == "numeric":
            return
        xk = str(self.node.config.get("x_key") or "freq_Hz")
        yk = str(self.node.config.get("y_key") or "Z")
        xv, yv = rec.get(xk), rec.get(yk)
        if self.mode == "waveform" and isinstance(xv, (list, np.ndarray)) and isinstance(yv, (list, np.ndarray)):
            self._x_data = [float(a) for a in xv]
            self._y_data = [float(b) for b in yv]
        elif isinstance(xv, (int, float)) and isinstance(yv, (int, float)):
            if math.isfinite(float(xv)) and math.isfinite(float(yv)):
                self._x_data.append(float(xv))
                self._y_data.append(float(yv))

    def redraw(self) -> None:
        if self.mode == "numeric" and self.num_lbl is not None:
            yk = str(self.node.config.get("y_key") or "Z")
            xk = str(self.node.config.get("x_key") or "freq_Hz")
            yv, xv = self._last_record.get(yk), self._last_record.get(xk)
            if yv is not None:
                yt = f"{yv:.4g}" if isinstance(yv, (int, float)) else str(yv)
                xt = f"{xv:.4g}" if isinstance(xv, (int, float)) else str(xv)
                self.num_lbl.setText(f"{yk} = {yt}\n({xk} = {xt})")
            return
        if self.curve is None or not self._x_data or not self._y_data:
            if self.curve is not None:
                self.curve.setData([], [])
            return
        lx = bool(self.node.config.get("log_x", False))
        ly = bool(self.node.config.get("log_y", False))
        xs = np.asarray(self._x_data, dtype=float)
        ys = np.asarray(self._y_data, dtype=float)
        mask = np.isfinite(xs) & np.isfinite(ys)
        if lx:
            mask &= xs > 0
        if ly:
            mask &= ys > 0
        self.curve.setData(xs[mask], ys[mask])


class CustomModeDialog(QDialog):
    def __init__(self, parent: QWidget, mode_reg: ModeRegistry):
        super().__init__(parent)
        self.setWindowTitle("커스텀 동작 모드 추가")
        self.mode_reg = mode_reg
        lay = QFormLayout(self)

        self.drv_cb = QComboBox()
        self.drv_cb.addItems([d for d in mode_reg.list_drivers() if d != "control"])
        self.drv_cb.currentTextChanged.connect(self._update_base_modes)
        lay.addRow("장비:", self.drv_cb)

        self.name_ed = QLineEdit("my_custom_mode")
        lay.addRow("모드 영문 ID:", self.name_ed)
        self.label_ed = QLineEdit("내 커스텀 모드")
        lay.addRow("표시 이름:", self.label_ed)
        self.base_cb = QComboBox()
        lay.addRow("기반 모드(선택):", self.base_cb)
        self.hold_chk = QCheckBox("출력 유지 (Hold)")
        lay.addRow("유지:", self.hold_chk)
        self.ov_ed = QPlainTextEdit('{"voltage_v": 5.0}')
        self.ov_ed.setMaximumHeight(70)
        lay.addRow("기본값 JSON:", self.ov_ed)
        self.cmd_ed = QPlainTextEdit("")
        self.cmd_ed.setPlaceholderText("기반 모드 미사용 시 SCPI 명령 (한 줄에 하나)")
        self.cmd_ed.setMaximumHeight(90)
        lay.addRow("SCPI 시퀀스:", self.cmd_ed)

        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        lay.addRow(btns)
        self._update_base_modes()

    def _update_base_modes(self) -> None:
        self.base_cb.clear()
        self.base_cb.addItem("(없음 - SCPI 직접 실행)", "")
        for m in self.mode_reg.modes_for(self.drv_cb.currentText()):
            if not m.is_custom:
                self.base_cb.addItem(f"{m.label} ({m.name})", m.name)


class GroupSaveDialog(QDialog):
    def __init__(self, parent, graph: FlowGraph, root: str):
        super().__init__(parent)
        self.setWindowTitle("그룹 라이브러리 · 새 버전 저장")
        self.resize(820, 470)
        layout = QVBoxLayout(self)
        group = graph.groups[root]
        self.name = QLineEdit(group.library_name or group.title)
        layout.addWidget(QLabel("라이브러리 이름 · 같은 이름은 새 버전으로 저장됩니다."))
        layout.addWidget(self.name)
        layout.addWidget(QLabel("공개 포트 · 내부 노드와 포트별로 의미, 자료형, 단위, 필수 여부를 지정하세요."))
        area = QScrollArea()
        area.setWidgetResizable(True)
        panel = QWidget()
        form = QFormLayout(panel)
        self.roles = {}
        for nid, scope, role in role_fields(graph, root):
            self.roles[nid] = QLineEdit(role)
            form.addRow(f"장비 역할 · {nid} ({scope or '직속'})", self.roles[nid])
        self.rows = []
        for port in public_ports(graph, root):
            row = QHBoxLayout()
            desc = QLineEdit(port.spec.description)
            dtype = QComboBox()
            dtype.addItems(["any", "number", "record", "bool", "string"])
            dtype.setCurrentText(port.spec.dtype)
            dtype.setEnabled(not (port.direction == "output" and port.key == "record"))
            unit = QLineEdit(port.spec.unit)
            unit.setPlaceholderText("단위")
            unit.setMaximumWidth(80)
            required = QCheckBox("필수")
            required.setChecked(port.spec.required)
            required.setEnabled(port.direction == "input")
            for widget in (desc, dtype, unit, required):
                row.addWidget(widget)
            direction = "입력" if port.direction == "input" else "출력"
            form.addRow(f"{direction}  {port.node}.{port.key}", row)
            self.rows.append((port, desc, dtype, unit, required))
        area.setWidget(panel)
        layout.addWidget(area)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def apply_to(self, graph: FlowGraph) -> None:
        for nid, role in self.roles.items():
            graph.nodes[nid].config["group_role"] = role.text().strip()
        for port, desc, dtype, unit, required in self.rows:
            n = graph.nodes[port.node]
            specs = n.input_specs if port.direction == "input" else n.output_specs
            specs[port.key] = replace(port.spec, dtype=dtype.currentText(), unit=unit.text().strip(),
                                      required=required.isChecked(),
                                      description=desc.text().strip() or port.spec.description)


class PlanPreviewDialog(QDialog):
    """실행 전 계획 미리보기: 계층 순서·동일 장비/공유 GPIB 경고 확인 + 순서 즉시 조정."""

    def __init__(self, parent: QWidget, graph: FlowGraph, mode_reg: ModeRegistry, *, driver_registry=None):
        super().__init__(parent)
        self.setWindowTitle("실행 계획 미리보기")
        self.resize(620, 520)
        self.graph = graph
        self.mode_reg = mode_reg
        self.driver_registry = driver_registry if driver_registry is not None else getattr(parent, "drv_reg", None)
        self.order_changed = False

        lay = QVBoxLayout(self)
        self.warn_lbl = QLabel("")
        self.warn_lbl.setWordWrap(True)
        self.warn_lbl.setStyleSheet("color:#b45309;background:#fef3c7;border:1px solid #f59e0b;padding:6px;")
        lay.addWidget(self.warn_lbl)

        self.plan_txt = QPlainTextEdit()
        self.plan_txt.setReadOnly(True)
        self.plan_txt.setFont(QFont("Consolas", 9))
        lay.addWidget(self.plan_txt, stretch=2)

        # 순서/우선순위 즉시 조정 영역
        adj_box = QGroupBox("순서 즉시 조정 (변경 시 위 계획 실시간 갱신)")
        adj_scroll = QScrollArea()
        adj_scroll.setWidgetResizable(True)
        adj_scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        adj_inner = QWidget()
        adj_fl = QFormLayout(adj_inner)
        for g in sorted(graph.groups.values(), key=lambda x: (x.order, x.id)):
            sp = QSpinBox()
            sp.setRange(1, 99)
            sp.setValue(int(g.order))
            sp.valueChanged.connect(lambda v, _g=g: self._on_group_order(_g, v))
            adj_fl.addRow(f"[그룹] {g.title} 순서:", sp)
        for n in sorted(graph.nodes.values(), key=lambda x: (int(x.step_order), x.id)):
            if n.kind in ("instrument", "control", "source"):
                sp = QSpinBox()
                sp.setRange(1, 99)
                sp.setValue(int(n.step_order))
                sp.valueChanged.connect(lambda v, _n=n: self._on_node_order(_n, v))
                adj_fl.addRow(f"[노드] {n.title} (#):", sp)
        adj_scroll.setWidget(adj_inner)
        adj_outer = QVBoxLayout(adj_box)
        adj_outer.addWidget(adj_scroll)
        lay.addWidget(adj_box, stretch=1)

        self.chk_skip = QCheckBox("노드 구성이 바뀌기 전까지 다시 보지 않기")
        lay.addWidget(self.chk_skip)

        btns = QDialogButtonBox()
        self.run_button = btns.addButton("실행", QDialogButtonBox.ButtonRole.AcceptRole)
        btns.addButton("취소", QDialogButtonBox.ButtonRole.RejectRole)
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        lay.addWidget(btns)
        self.refresh()

    def _on_group_order(self, grp: FlowGroup, val: int) -> None:
        grp.order = int(val)
        self.order_changed = True
        self.refresh()

    def _on_node_order(self, node: FlowNode, val: int) -> None:
        node.step_order = int(val)
        self.order_changed = True
        self.refresh()

    def refresh(self) -> None:
        info = self.graph.describe_plan(self.mode_reg, hybrid_live=True,
                                        driver_registry=self.driver_registry)
        if isinstance(self.parent(), StudioWindow) and not info["errors"]:
            info["errors"].extend(self.parent().binding_errors(self.graph))
        self.execution_plan = info["execution_plan"]
        self.plan_txt.setPlainText("\n".join(info["lines"]) or "(실행할 노드 없음)")
        self.run_button.setEnabled(not info["errors"])
        if info["errors"]:
            self.warn_lbl.setVisible(True)
            self.warn_lbl.setText("실행 계획 오류\n• " + "\n• ".join(info["errors"]))
        elif info["warnings"]:
            self.warn_lbl.setVisible(True)
            self.warn_lbl.setText("⚠ 주의:\n• " + "\n• ".join(info["warnings"]))
        else:
            self.warn_lbl.setVisible(False)


class StudioWindow(QMainWindow):
    def __init__(self, home: str | None = None, sim: bool = False):
        super().__init__()
        self.sim = bool(sim)
        if home:
            config.set_home(home)
        elif sim:
            config.set_home(os.path.join(config.home(), "sim"))

        self.bench_path = config.bench_file()
        self.drv_reg = DriverRegistry().load_all(extra_dirs=(config.drivers_dir(),))
        self.rec_reg = RecipeRegistry().load_all(extra_dirs=(config.recipes_dir(),))
        self.mode_reg = ModeRegistry().load_all(extra_dirs=(config.modes_dir(),))
        self.store = LabStore(config.db_file())
        self.limits = LimitsStore(config.limits_file(), defaults=self.drv_reg.limits_defaults())
        log_dir = Path(config.home()) / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        self.log_path = log_dir / f"studio_{datetime.now().strftime('%Y%m%d_%H%M%S')}.log"

        self.graph: FlowGraph = PresetLibrary.load_preset("2400 DC Bias (9268) + 3532-50 C-f")
        self.engine = FlowEngine(self.graph, plot_callback=self._on_plot_data, error_callback=self._on_flow_error)
        self._group_items: dict[str, GroupItem] = {}
        self._node_items: dict[str, NodeItem] = {}
        self._edge_items: list[EdgeItem] = []
        self._plot_widgets: dict[str, PlotDisplayWidget] = {}
        self._selected_node_id: str | None = None
        self._selected_group_id: str | None = None
        self._observed_keys: set[str] = set()
        self._plot_queue: queue.Queue[tuple[str, dict[str, Any]]] = queue.Queue()
        self._status_queue: queue.Queue[tuple[str, str]] = queue.Queue()
        self._output_queue: queue.Queue[tuple[str, bool | None]] = queue.Queue()
        self._estop_queue: queue.Queue[tuple[object, EstopReport]] = queue.Queue()
        self._idle_estop = None
        self._warn_queue: queue.Queue[str] = queue.Queue()
        self._log_queue: queue.Queue[str] = queue.Queue()
        self._abort_event: threading.Event | None = None
        self._active_executor: WorkflowExecutor | None = None
        self._driver_output_state: dict[str, bool | None] = {}
        self._toolbar_toggles: dict[str, QPushButton] = {}
        self._insp_toggle_btn: QPushButton | None = None
        self._insp_toggle_drv: str | None = None
        self._scanned_addresses: dict[str, list[str]] = {}
        self._skip_plan_hash: str | None = None
        self._running = False
        self._moving_group = False

        self.setWindowTitle(f"lablive Studio v{__version__}" + (" [SIM]" if self.sim else ""))
        self.resize(1440, 840)

        self._build_toolbar()
        self._build_layout()
        self.refresh_preset_list()
        self.refresh_mode_tree()
        self.rebuild_scene()
        self.canvas.set_initial_view()

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._flush_queues)
        self._timer.start(30)
        self._append_log(f"로그 파일: {self.log_path}")

    def _append_log(self, line: str) -> None:
        self.log_box.appendPlainText(line)
        try:
            ts = datetime.now().strftime("%H:%M:%S.%f")[:-3]
            with open(self.log_path, "a", encoding="utf-8") as fh:
                fh.write(f"[{ts}] {line}\n")
        except OSError:
            pass

    def _build_toolbar(self) -> None:
        tb = QToolBar("Main")
        tb.setMovable(False)
        self.addToolBar(tb)

        self.btn_drawer = QPushButton("◀ 라이브러리")
        self.btn_drawer.setCheckable(True)
        self.btn_drawer.setChecked(True)
        self.btn_drawer.clicked.connect(self.toggle_drawer)
        tb.addWidget(self.btn_drawer)

        tb.addSeparator()
        self.btn_run = QPushButton("▶ 실행")
        self.btn_run.clicked.connect(self.start_run)
        tb.addWidget(self.btn_run)

        self.btn_stop = QPushButton("■ 중단")
        self.btn_stop.setEnabled(False)
        self.btn_stop.clicked.connect(self.stop_run)
        tb.addWidget(self.btn_stop)

        self.chk_keep_alive = QCheckBox("수동 유지")
        self.chk_keep_alive.setToolTip("Hold 노드 실행 후 중단(■) 전까지 출력 유지 및 실시간 모니터링/토글 허용")
        tb.addWidget(self.chk_keep_alive)

        tb.addSeparator()
        self._toggle_wrap = QWidget()
        self._toggle_lay = QHBoxLayout(self._toggle_wrap)
        self._toggle_lay.setContentsMargins(2, 0, 2, 0)
        self._toggle_lay.setSpacing(4)
        tb.addWidget(self._toggle_wrap)

        tb.addSeparator()
        b_save = QPushButton("그래프 저장")
        b_save.clicked.connect(self.save_graph_dialog)
        tb.addWidget(b_save)
        b_load = QPushButton("그래프 열기")
        b_load.clicked.connect(self.load_graph_dialog)
        tb.addWidget(b_load)
        b_exp = QPushButton("Origin 내보내기")
        b_exp.clicked.connect(self.export_origin_dialog)
        tb.addWidget(b_exp)

        tb.addSeparator()
        b_estop = QPushButton("  비상 OFF (ESTOP)  ")
        b_estop.setStyleSheet("background-color:#c62828;color:white;font-weight:bold;padding:4px 10px;")
        b_estop.clicked.connect(self.trigger_estop)
        tb.addWidget(b_estop)

        if self.sim:
            badge = QLabel("  SIM 모드  ")
            badge.setStyleSheet("background-color:#1976d2;color:white;font-weight:bold;margin-left:8px;")
            tb.addWidget(badge)

    def show_timeline(self):
        if not self._running:
            from .timeline_view import TimelineDialog
            dialog = TimelineDialog(self.store, self)
            dialog.exec()
            dialog.deleteLater()

    def _build_layout(self) -> None:
        self.root_split = QSplitter(Qt.Orientation.Horizontal)
        self.setCentralWidget(self.root_split)

        # 왼쪽: 접이식 라이브러리 패널 (프리셋 / 모드·노드 탭 + 인스펙터)
        self.drawer = QWidget()
        self.drawer.setMinimumWidth(270)
        self.drawer.setMaximumWidth(360)
        d_lay = QVBoxLayout(self.drawer)
        d_lay.setContentsMargins(4, 4, 4, 4)

        self.lib_tabs = QTabWidget()

        # 탭 1: 프리셋 라이브러리
        preset_tab = QWidget()
        pr_lay = QVBoxLayout(preset_tab)
        self.preset_list = QListWidget()
        self.preset_list.itemDoubleClicked.connect(lambda _i: self.load_selected_preset())
        pr_lay.addWidget(self.preset_list)
        pr_btns = QHBoxLayout()
        b_pload = QPushButton("불러오기")
        b_pload.clicked.connect(self.load_selected_preset)
        b_psave = QPushButton("현재 캔버스 저장")
        b_psave.clicked.connect(self.save_current_as_preset)
        pr_btns.addWidget(b_pload)
        pr_btns.addWidget(b_psave)
        pr_lay.addLayout(pr_btns)
        self.lib_tabs.addTab(preset_tab, "프리셋")

        # 탭 2: 장비 모드 / 노드 라이브러리
        mode_tab = QWidget()
        m_lay = QVBoxLayout(mode_tab)
        self.mode_tree = QTreeWidget()
        self.mode_tree.setHeaderLabels(["장비 / 동작 모드"])
        self.mode_tree.itemDoubleClicked.connect(lambda _i, _c: self.add_selected_mode_node())
        m_lay.addWidget(self.mode_tree)
        b_add_inst = QPushButton("+ 선택한 장비/모드 추가")
        b_add_inst.clicked.connect(self.add_selected_mode_node)
        m_lay.addWidget(b_add_inst)
        b_custom = QPushButton("+ 커스텀 모드 추가 (YAML)")
        b_custom.clicked.connect(self.open_custom_mode_dialog)
        m_lay.addWidget(b_custom)

        aux_row = QHBoxLayout()
        for label, kind in (("+ Math", "math"), ("+ Plot", "plot"), ("+ Sink", "sink")):
            b = QPushButton(label)
            b.clicked.connect(lambda _c=False, k=kind: self.add_node_kind(k))
            aux_row.addWidget(b)
        m_lay.addLayout(aux_row)
        b_grp = QPushButton("+ 선택 노드로 그룹 만들기")
        b_grp.clicked.connect(self.create_group_from_selection)
        m_lay.addWidget(b_grp)
        b_load_group = QPushButton("+ 라이브러리 그룹 배치")
        b_load_group.clicked.connect(lambda: self._choose_group_version())
        m_lay.addWidget(b_load_group)
        offline_row = QHBoxLayout()
        add_role = QPushButton("+ 역할 노드")
        add_role.clicked.connect(self.add_role_node)
        offline_row.addWidget(add_role)
        check = QPushButton("오프라인 검사")
        check.clicked.connect(self.check_offline)
        offline_row.addWidget(check)
        m_lay.addLayout(offline_row)
        self.lib_tabs.addTab(mode_tab, "모드 / 노드")

        d_lay.addWidget(self.lib_tabs, stretch=3)

        self.insp_box = QGroupBox("노드 / 그룹 속성")
        insp_outer = QVBoxLayout(self.insp_box)
        insp_outer.setContentsMargins(2, 2, 2, 2)
        insp_scroll = QScrollArea()
        insp_scroll.setWidgetResizable(True)
        insp_scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        insp_inner = QWidget()
        self.insp_layout = QVBoxLayout(insp_inner)
        self.insp_layout.addWidget(QLabel("노드나 그룹을 선택하면 속성이 표시됩니다."))
        insp_scroll.setWidget(insp_inner)
        insp_outer.addWidget(insp_scroll)
        d_lay.addWidget(self.insp_box, stretch=2)

        self.root_split.addWidget(self.drawer)

        # 가운데: 캔버스 + 하단 로그
        center_split = QSplitter(Qt.Orientation.Vertical)
        self.canvas = FlowCanvas(self)
        center_split.addWidget(self.canvas)

        self.log_box = QPlainTextEdit()
        self.log_box.setReadOnly(True)
        self.log_box.setMaximumHeight(150)
        self.log_box.setFont(QFont("Consolas", 9))
        log_panel = QWidget()
        log_layout = QVBoxLayout(log_panel)
        log_layout.setContentsMargins(0, 0, 0, 0)
        header = QHBoxLayout()
        header.addWidget(QLabel("실행 로그"))
        header.addStretch()
        self.btn_timeline = QPushButton("실행 타임라인")
        self.btn_timeline.clicked.connect(self.show_timeline)
        header.addWidget(self.btn_timeline)
        log_layout.addLayout(header)
        log_layout.addWidget(self.log_box)
        center_split.addWidget(log_panel)
        center_split.setSizes([640, 140])
        self.root_split.addWidget(center_split)

        # 오른쪽: 실시간 플롯 패널
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setMinimumWidth(360)
        self.plot_container = QWidget()
        self.plot_layout = QVBoxLayout(self.plot_container)
        self.plot_layout.addStretch(1)
        scroll.setWidget(self.plot_container)
        self.root_split.addWidget(scroll)
        self.root_split.setSizes([300, 720, 420])

    def toggle_drawer(self) -> None:
        visible = self.btn_drawer.isChecked()
        self.drawer.setVisible(visible)
        self.btn_drawer.setText("◀ 라이브러리" if visible else "▶ 라이브러리")

    # ---- 라이브러리 ----
    def refresh_preset_list(self) -> None:
        self.preset_list.clear()
        for p in PresetLibrary.list_presets(config.presets_dir()):
            tag = "[내장]" if p["builtin"] else "[사용자]"
            self.preset_list.addItem(f"{tag} {p['name']}")
            self.preset_list.item(self.preset_list.count() - 1).setData(Qt.ItemDataRole.UserRole, p["name"])

    def load_selected_preset(self) -> None:
        item = self.preset_list.currentItem()
        if item is None or self._running:
            return
        name = item.data(Qt.ItemDataRole.UserRole)
        self._open_design(lambda: PresetLibrary.load_preset(name, config.presets_dir()), name)

    def _open_design(self, read, source):
        try:
            graph = read()
            errors = graph.port_errors()
        except (OSError, ValueError, TypeError, KeyError, OverflowError) as exc:
            QMessageBox.warning(self, "워크플로우 열기 실패", f"{source}\n{exc}")
            return
        self.load_graph(graph)
        self._log_queue.put(f"그래프 불러옴: {source}")
        if errors:
            QMessageBox.warning(self, "연결 확인 필요", "연결 정보를 보존했습니다. 실행 전에 수정하세요.\n"
                                + "\n".join(errors))

    def save_current_as_preset(self) -> None:
        name, ok = QInputDialog.getText(self, "프리셋 저장", "새 프리셋 이름:", text=self.graph.name)
        if not ok or not name.strip():
            return
        try:
            path = PresetLibrary.save_preset(name.strip(), self.graph, config.presets_dir())
        except (OSError, ValueError, TypeError, OverflowError) as exc:
            QMessageBox.warning(self, "프리셋 저장 실패", str(exc))
            return
        self.refresh_preset_list()
        self._log_queue.put(f"프리셋 저장됨: {path}")

    def refresh_mode_tree(self) -> None:
        self.mode_tree.clear()
        for drv in self.mode_reg.list_drivers():
            parent = QTreeWidgetItem([DRIVER_LABELS.get(drv, drv)])
            parent.setData(0, Qt.ItemDataRole.UserRole, (drv, None))
            for m in self.mode_reg.modes_for(drv):
                tag = " [커스텀]" if m.is_custom else (" [Hold]" if m.hold else "")
                child = QTreeWidgetItem([f"{m.label}{tag}"])
                child.setData(0, Qt.ItemDataRole.UserRole, (drv, m.name))
                parent.addChild(child)
            self.mode_tree.addTopLevelItem(parent)
            parent.setExpanded(True)

    def add_role_node(self) -> None:
        if self._running:
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("오프라인 장비 역할")
        form = QFormLayout(dialog)
        role = QLineEdit("source_meter")
        mode = QLineEdit("iv_sweep")
        port = QLineEdit("meas_V")
        unit = QLineEdit("V")
        quantity = QLineEdit()
        quantity.setPlaceholderText("예: voltage, current")
        kind = QComboBox()
        kind.addItems(["", "measurement", "setpoint"])
        shape = QComboBox()
        shape.addItems(["scalar", "array"])
        form.addRow("장비 역할", role)
        form.addRow("요구 기능 (모드 ID)", mode)
        form.addRow("수치 출력 (선택)", port)
        form.addRow("출력 단위", unit)
        form.addRow("물리량 ID", quantity)
        form.addRow("측정값 / 설정값", kind)
        form.addRow("출력 형태", shape)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        form.addRow(buttons)
        if dialog.exec() != QDialog.Accepted:
            return
        name, operation, output = (w.text().strip() for w in (role, mode, port))
        if not name or not operation or output == "record":
            QMessageBox.warning(self, "역할 노드", "역할과 기능을 입력하세요. record는 자동으로 추가됩니다.")
            return
        idx = 1
        while f"role_{idx}" in self.graph.nodes:
            idx += 1
        node = FlowNode(f"role_{idx}", "instrument", operation, 60, 60 + idx * 40,
                        config={"required_role": name, "mode": operation, "params": {}},
                        outputs=["record"], group_id=self._selected_group_id)
        if output:
            node.outputs.append(output)
            node.output_specs[output] = PortSpec("number", unit.text().strip(), quantity=quantity.text().strip(),
                                                value_kind=kind.currentText(), shape=shape.currentText())
        self.graph.add_node(node)
        self.rebuild_scene()
        self._node_items[node.id].setSelected(True)

    def add_selected_mode_node(self) -> None:
        item = self.mode_tree.currentItem()
        if item is None:
            return
        data = item.data(0, Qt.ItemDataRole.UserRole)
        if not data:
            return
        drv, mode_name = data
        if not mode_name:
            modes = self.mode_reg.modes_for(drv)
            if not modes:
                return
            mode_name = modes[0].name
        mode = self.mode_reg.get(drv, mode_name)
        idx = len(self.graph.nodes) + 1
        nid = f"{drv}_{idx}"
        while nid in self.graph.nodes:
            idx += 1
            nid = f"{drv}_{idx}"
        node = FlowNode(
            id=nid,
            kind="control" if drv == "control" else "instrument",
            title=DRIVER_LABELS.get(drv, drv),
            x=60 + (idx % 3) * 40,
            y=60 + idx * 30,
            step_order=1,
            config={
                "driver": drv,
                "mode": mode.name,
                "params": {p.name: p.default for p in mode.params},
            },
            outputs=["record"] + list(mode.outputs),
        )
        self.graph.add_node(node)
        self.rebuild_scene()

    def open_custom_mode_dialog(self) -> None:
        dlg = CustomModeDialog(self, self.mode_reg)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            drv = dlg.drv_cb.currentText()
            name = dlg.name_ed.text().strip()
            label = dlg.label_ed.text().strip()
            base_mode = dlg.base_cb.currentData() or None
            overrides = json.loads(dlg.ov_ed.toPlainText() or "{}") if base_mode else None
            cmds = [ln.strip() for ln in dlg.cmd_ed.toPlainText().splitlines() if ln.strip()] if not base_mode else None
            path = save_custom_yaml_mode(
                config.modes_dir(),
                driver=drv,
                name=name,
                label=label,
                base_mode=base_mode,
                param_overrides=overrides,
                commands=cmds,
                hold=dlg.hold_chk.isChecked(),
            )
            self.mode_reg.load_all(extra_dirs=(config.modes_dir(),))
            self.refresh_mode_tree()
            self._log_queue.put(f"커스텀 모드 저장됨: {path}")
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "커스텀 모드 오류", str(e))

    # ---- 그래프/UI 동기화 ----
    def _short_addr(self, addr: str) -> str:
        s = (addr or "").strip()
        if s.upper().endswith("::INSTR"):
            return s[:-7]
        return s

    def _addresses_for_driver(self, drv: str) -> list[str]:
        out: list[str] = []
        seen: set[str] = set()
        bench = load_bench(self.bench_path)
        for entry in (bench.get("devices") or {}).values():
            if isinstance(entry, dict) and entry.get("driver") == drv and entry.get("address"):
                a = str(entry["address"])
                if a not in seen:
                    seen.add(a)
                    out.append(a)
        for a in self._scanned_addresses.get(drv, []):
            if a not in seen:
                seen.add(a)
                out.append(a)
        return out

    def _device_toggle_label(self, dev_key: str, is_on: bool | None) -> str:
        state_txt = "미확인" if is_on is None else ("ON" if is_on else "OFF")
        if "@" in dev_key:
            drv, addr = dev_key.split("@", 1)
            return f"{DRIVER_LABELS.get(drv, drv)} ({self._short_addr(addr)}) 출력: {state_txt}"
        return f"{DRIVER_LABELS.get(dev_key, dev_key)} 출력: {state_txt}"

    def _node_inline_lines(self, node: FlowNode) -> tuple[str, str]:
        if node.kind in ("instrument", "control"):
            if node.config.get("required_role") and not node.config.get("driver"):
                return f"미연결 · {node.config['required_role']}", str(node.config.get("mode", ""))
            _dk, drv, addr = node_device_key(node)
            mname = str(node.config.get("mode") or "")
            addr_tag = f" [{self._short_addr(addr)}]" if addr else ""
            try:
                mode = self.mode_reg.get(drv, mname)
                params = mode.resolve_params(node.config.get("params"))
                hold_tag = " [HOLD]" if mode.hold else ""
                return f"모드: {mode.label}{hold_tag}{addr_tag}", mode.summary_text(params)
            except (KeyError, TypeError, ValueError):
                return f"모드: {mname}{addr_tag}", ""
        if node.kind == "source":
            return f"레시피: {node.config.get('recipe', '')}", ""
        return "", ""

    def load_graph(self, graph: FlowGraph) -> None:
        self.graph = graph
        self.engine = FlowEngine(self.graph, plot_callback=self._on_plot_data, error_callback=self._on_flow_error)
        self._observed_keys.clear()
        self._selected_node_id = None
        self._selected_group_id = None
        self._clear_all_plot_widgets()
        self.rebuild_scene()
        self.canvas.set_initial_view()

    def rebuild_scene(self) -> None:
        self.canvas.scene_obj.clear()
        self.canvas.scene_obj.setSceneRect(-5000, -5000, 10000, 10000)
        self._group_items.clear()
        self._node_items.clear()
        self._edge_items.clear()

        for grp in self.graph.groups.values():
            gi = GroupItem(grp, on_moved=self._on_group_moved, on_selected=self._on_group_selected)
            self.canvas.scene_obj.addItem(gi)
            self._group_items[grp.id] = gi

        for node in self.graph.nodes.values():
            ml, pl = self._node_inline_lines(node)
            item = NodeItem(node, ml, pl, on_moved=self._on_node_moved, on_selected=self._on_node_selected)
            self.canvas.scene_obj.addItem(item)
            self._node_items[node.id] = item
            for p in node.outputs:
                if p != "record":
                    self._observed_keys.add(p)

        for edge in list(self.graph.edges):
            self._add_edge_item(edge)

        self._rebuild_output_toggles()
        self._rebuild_plot_widgets()

    def _toggle_btn_style(self, is_on: bool | None) -> str:
        if is_on is None:
            return "background-color:#f59e0b;color:#111111;font-weight:bold;border:1px solid #b45309;padding:3px 10px;"
        if is_on:
            return "background-color:#16a34a;color:#ffffff;font-weight:bold;border:1px solid #15803d;padding:3px 10px;"
        return "background-color:#ffffff;color:#111111;border:1px solid #111111;padding:3px 10px;"

    def _rebuild_output_toggles(self) -> None:
        while self._toggle_lay.count():
            ch = self._toggle_lay.takeAt(0)
            if ch.widget():
                ch.widget().deleteLater()
        self._toolbar_toggles.clear()
        seen: list[str] = []
        for n in self.graph.nodes.values():
            if n.kind == "instrument":
                dev_key, drv, _addr = node_device_key(n)
                if self._manual_output(drv) and dev_key not in seen:
                    seen.append(dev_key)
        for dev_key in seen:
            is_on = self._driver_output_state.get(dev_key)
            btn = QPushButton(self._device_toggle_label(dev_key, is_on))
            btn.setCheckable(True)
            btn.setChecked(bool(is_on))
            btn.setEnabled(self._running)
            btn.setStyleSheet(self._toggle_btn_style(is_on))
            btn.toggled.connect(lambda checked, dk=dev_key: self.toggle_driver_output(dk, checked))
            self._toggle_lay.addWidget(btn)
            self._toolbar_toggles[dev_key] = btn

    def _sync_toggle_ui(self, dev_key: str, is_on: bool | None) -> None:
        lbl = self._device_toggle_label(dev_key, is_on)
        style = self._toggle_btn_style(is_on)
        checked = bool(is_on) if is_on is not None else False
        tb_btn = self._toolbar_toggles.get(dev_key)
        if tb_btn is not None:
            tb_btn.blockSignals(True)
            tb_btn.setChecked(checked)
            tb_btn.setText(lbl)
            tb_btn.setStyleSheet(style)
            tb_btn.blockSignals(False)
        if self._insp_toggle_btn is not None and self._insp_toggle_drv == dev_key:
            self._insp_toggle_btn.blockSignals(True)
            self._insp_toggle_btn.setChecked(checked)
            insp_txt = "미확인" if is_on is None else ("ON" if is_on else "OFF")
            self._insp_toggle_btn.setText(f"출력: {insp_txt}")
            self._insp_toggle_btn.setStyleSheet(style)
            self._insp_toggle_btn.blockSignals(False)

    def toggle_driver_output(self, driver_name: str, turn_on: bool) -> None:
        ex = self._active_executor
        if ex is None:
            self._sync_toggle_ui(driver_name, self._driver_output_state.get(driver_name))
            return

        def _do() -> None:
            try:
                ex.set_device_output(driver_name, turn_on)
            except Exception as e:  # noqa: BLE001
                self._log_queue.put(f"[토글 오류:{driver_name}] {e}")
                if ex is self._active_executor:
                    self._output_queue.put((driver_name, None))

        threading.Thread(target=_do, daemon=True).start()

    def _add_edge_item(self, edge: FlowEdge) -> None:
        src_ni = self._node_items.get(edge.src_node)
        dst_ni = self._node_items.get(edge.dst_node)
        if not src_ni or not dst_ni:
            return
        sp = src_ni.out_ports.get(edge.src_port)
        dp = dst_ni.in_ports.get(edge.dst_port)
        if not sp or not dp:
            return
        ei = EdgeItem(edge, sp, dp)
        self.canvas.scene_obj.addItem(ei)
        self._edge_items.append(ei)

    def _clear_all_plot_widgets(self) -> None:
        while self.plot_layout.count():
            child = self.plot_layout.takeAt(0)
            w = child.widget()
            if w is not None:
                w.setParent(None)
                w.deleteLater()
        self._plot_widgets.clear()

    def _rebuild_plot_widgets(self) -> None:
        # 레이아웃 항목만 분리하고, 동일 node.id+mode 위젯은 재사용해 누적 데이터를 보존한다.
        while self.plot_layout.count():
            self.plot_layout.takeAt(0)
        old_widgets = dict(self._plot_widgets)
        new_widgets: dict[str, PlotDisplayWidget] = {}
        reused_ids: set[int] = set()
        for node in self.graph.nodes.values():
            if node.kind == "plot":
                want_mode = str(node.config.get("mode") or "2d")
                prev = old_widgets.get(node.id)
                if prev is not None and prev.mode == want_mode:
                    prev.node = node
                    prev.apply_config()
                    pw = prev
                    reused_ids.add(id(prev))
                else:
                    pw = PlotDisplayWidget(node)
                    if prev is not None:
                        pw._records = [dict(r) for r in prev._records]
                        pw._last_record = dict(prev._last_record)
                        pw.apply_config()
                new_widgets[node.id] = pw
                self.plot_layout.addWidget(pw)
        for old_w in old_widgets.values():
            if id(old_w) not in reused_ids:
                old_w.setParent(None)
                old_w.deleteLater()
        self._plot_widgets = new_widgets
        self.plot_layout.addStretch(1)

    def _on_group_moved(self, group_id: str, dx: float, dy: float) -> None:
        if self._moving_group:
            return
        self._moving_group = True
        try:
            children = self.graph.group_descendants(group_id)
            for child in children:
                if child in self._group_items:
                    self._group_items[child].moveBy(dx, dy)
            for ni in self._node_items.values():
                if ni.node.group_id == group_id or ni.node.group_id in children:
                    ni.moveBy(dx, dy)
        finally:
            self._moving_group = False

    def _on_group_selected(self, group_id: str) -> None:
        self._selected_group_id = group_id
        self._selected_node_id = None
        self._rebuild_group_inspector(group_id)

    def _on_node_moved(self, ni: NodeItem) -> None:
        for ei in self._edge_items:
            if ei.edge.src_node == ni.node.id or ei.edge.dst_node == ni.node.id:
                ei.update_path()

    def _on_node_selected(self, node_id: str) -> None:
        self._selected_node_id = node_id
        self._selected_group_id = None
        self._rebuild_inspector(node_id)

    def _available_keys(self, node_id: str | None = None) -> list[str]:
        if node_id is not None:
            connected = self.graph.available_input_keys(node_id)
            if connected:
                return connected
        keys = set(self._observed_keys)
        for n in self.graph.nodes.values():
            for o in n.outputs:
                if o != "record":
                    keys.add(o)
        base = sorted(k for k in keys if k not in ("elapsed_s", "node_elapsed_s", "step_elapsed_s"))
        if not base:
            base = ["freq_Hz", "Z", "Cp", "set_V", "meas_V", "meas_I_A", "P_W"]
        return base + ["elapsed_s", "node_elapsed_s", "step_elapsed_s"]

    def _clear_inspector(self) -> None:
        self._insp_toggle_btn = None
        self._insp_toggle_drv = None
        while self.insp_layout.count():
            ch = self.insp_layout.takeAt(0)
            if ch.widget():
                ch.widget().deleteLater()

    def _rebuild_group_inspector(self, group_id: str) -> None:
        self._clear_inspector()
        grp = self.graph.groups.get(group_id)
        if grp is None:
            return
        form = QWidget()
        fl = QFormLayout(form)
        title_ed = QLineEdit(grp.title)
        ord_sp = QSpinBox()
        ord_sp.setRange(1, 99)
        ord_sp.setValue(grp.order)

        parent_cb = QComboBox()
        parent_cb.addItem("(최상위 그룹)", "")
        blocked = {grp.id} | self.graph.group_descendants(grp.id)
        for og in self.graph.groups.values():
            if og.id not in blocked:
                parent_cb.addItem(f"#{og.order} {og.title}", og.id)
        p_idx = parent_cb.findData(grp.parent_group_id or "")
        if p_idx >= 0:
            parent_cb.setCurrentIndex(p_idx)

        loop_cb = QComboBox()
        loop_cb.addItems(["repeat", "while", "for", "if", "else"])
        loop_cb.setCurrentText(grp.loop_kind)

        rep_sp = QSpinBox()
        rep_sp.setRange(1, 999)
        rep_sp.setValue(grp.repeat)
        while_ed = QLineEdit(str(grp.while_expr or ""))
        while_ed.setPlaceholderText("예: abs(meas_V - 6.2) > 0.05")
        max_sp = QSpinBox()
        max_sp.setRange(1, 9999)
        max_sp.setValue(int(grp.max_iters or 50))
        fvar_ed = QLineEdit(str(grp.for_var or ""))
        fvar_ed.setPlaceholderText("예: voltage_v 또는 dc_bias_v")
        fvals_ed = QLineEdit(str(grp.for_values or ""))
        fvals_ed.setPlaceholderText("예: 0, 1, 2, 3 또는 0->3:1")
        settle_sp = QDoubleSpinBox()
        settle_sp.setRange(0.0, 3600.0)
        settle_sp.setValue(grp.settle_s)
        mute_chk = QCheckBox("이 그룹 건너뛰기 (Mute)")
        mute_chk.setChecked(grp.muted)

        fl.addRow("그룹 이름:", title_ed)
        fl.addRow("상위 그룹:", parent_cb)
        fl.addRow("실행 순서:", ord_sp)
        fl.addRow("실행 모드:", loop_cb)
        fl.addRow("반복 횟수:", rep_sp)
        fl.addRow("While / If 조건:", while_ed)
        hint = QLabel("If 예시  analysis.found > 0\nElse는 같은 레벨의 If 바로 다음 순서에 배치합니다.\n데이터 부족 시 두 그룹 모두 건너뜁니다.")
        fl.addRow(hint)

        def update_condition(mode):
            hint.setVisible(mode in ("if", "else"))
            while_ed.setEnabled(mode in ("while", "if"))
            rep_sp.setEnabled(mode == "repeat")
            max_sp.setEnabled(mode == "while")
            fvar_ed.setEnabled(mode == "for")
            fvals_ed.setEnabled(mode == "for")
            settle_sp.setEnabled(mode not in ("if", "else"))

        loop_cb.currentTextChanged.connect(update_condition)
        update_condition(loop_cb.currentText())
        fl.addRow("While 최대회수:", max_sp)
        fl.addRow("For 변수명:", fvar_ed)
        fl.addRow("For 값목록:", fvals_ed)
        fl.addRow("반복 간 대기(s):", settle_sp)
        fl.addRow(mute_chk)
        bindings = {}
        if grp.library_name:
            for nid, scope, role in role_fields(self.graph, group_id):
                node = self.graph.nodes[nid]
                address = QLineEdit(str(node.config.get("address") or ""))
                address.setPlaceholderText("자동")
                fl.addRow(f"{scope}{role} · {node.config.get('driver') or '미연결'} 주소", address)
                bindings[nid] = address

        def _apply() -> None:
            grp.title = title_ed.text().strip() or grp.title
            grp.parent_group_id = parent_cb.currentData() or None
            grp.order = int(ord_sp.value())
            grp.loop_mode = loop_cb.currentText()
            grp.repeat = int(rep_sp.value())
            grp.while_expr = while_ed.text().strip()
            grp.max_iters = int(max_sp.value())
            grp.for_var = fvar_ed.text().strip()
            grp.for_values = fvals_ed.text().strip()
            grp.settle_s = float(settle_sp.value())
            grp.muted = mute_chk.isChecked()
            for nid, address in bindings.items():
                node = self.graph.nodes[nid]
                if address.text().strip():
                    node.config["address"] = address.text().strip()
                else:
                    node.config.pop("address", None)
            self.rebuild_scene()

        b = QPushButton("그룹 설정 적용")
        b.clicked.connect(_apply)
        fl.addRow(b)
        save = QPushButton("라이브러리에 새 버전 저장")
        save.clicked.connect(lambda: self._save_group_version(group_id))
        fl.addRow(save)
        if grp.library_name:
            switch = QPushButton(f"{grp.library_name} v{grp.library_version} · 버전 교체")
            switch.clicked.connect(lambda: self._choose_group_version(group_id))
            fl.addRow(switch)
        self.insp_layout.addWidget(form)
        self.insp_layout.addStretch(1)

    def _manual_output(self, driver: str) -> bool:
        return any(spec.name == driver and spec.manual_output for spec in self.drv_reg.list())

    def _parameter_editor(self, node, fl):
        current = node.config.get("param_bindings", {})
        editor = QPlainTextEdit(json.dumps(current, ensure_ascii=False, indent=2) if current else "")
        editor.setObjectName("param_bindings")
        editor.setMaximumHeight(125)
        if node.config.get("mode") == "voltage_segment_sweep":
            example = {"segments": {"start": "analysis.abs_V - 0.1", "stop": "analysis.abs_V + 0.1",
                                    "points": 5, "min": -1, "max": 1}}
        else:
            example = {"voltage_v": {"expr": "analysis.abs_V", "min": 0, "max": 1}}
        editor.setPlaceholderText(json.dumps(example, ensure_ascii=False))
        editor.setToolTip("선행 node_id.field 수식으로 고정값을 대체합니다. min/max는 시료 허용 범위입니다.")
        editor.setReadOnly(self._running)
        fl.addRow("동적 설정 (JSON):", editor)
        return editor

    @staticmethod
    def _read_bindings(editor):
        bindings = json.loads(editor.toPlainText().strip() or "{}")
        if not isinstance(bindings, dict):
            raise ValueError("동적 설정은 JSON 객체여야 합니다.")
        return bindings

    def _binding_form(self, node, fl, title_ed):
        cfg = node.config
        role, operation = str(cfg.get("required_role") or ""), str(cfg.get("mode") or "")
        fl.addRow("요구 역할:", QLabel(role))
        fl.addRow("요구 기능:", QLabel(operation))
        driver = QComboBox()
        driver.addItem("미연결", "")
        for spec in self.drv_reg.by_role(role):
            if any(m.name == operation for m in self.mode_reg.modes_for(spec.name)):
                driver.addItem(spec.model, spec.name)
        current = str(cfg.get("driver") or "")
        if current and driver.findData(current) < 0:
            driver.addItem(f"{current} (기능 미확인)", current)
        driver.setCurrentIndex(driver.findData(current))
        fl.addRow("드라이버:", driver)
        address = QLineEdit(str(cfg.get("address") or ""))
        address.setPlaceholderText("모의 자동 / 실장비 주소 필수")
        driver.currentIndexChanged.connect(lambda: address.clear())
        fl.addRow("장비 주소:", address)

        def selected_mode():
            return next((m for m in self.mode_reg.modes_for(driver.currentData()) if m.name == operation), None)

        try:
            expected = replace(node, output_specs=role_specs(node, selected_mode()))
        except ValueError:
            expected = node
        selectors = {}
        feedback = QLabel()
        feedback.setWordWrap(True)

        def output_map():
            return {key: combo.currentData() for key, combo in selectors.items() if combo.currentData() != key}

        def validate_outputs():
            mode = selected_mode()
            errors = output_errors(expected, mode, output_map()) if mode else ["장비 또는 기능 미연결"]
            feedback.setText("\n".join(errors) or "출력 포트 호환")

        def refresh_outputs():
            mode = selected_mode()
            for key, combo in selectors.items():
                combo.blockSignals(True)
                combo.clear()
                mapped = key
                if driver.currentData() == current and isinstance(cfg.get("output_map"), dict):
                    mapped = cfg["output_map"].get(key, key)
                for field in mode.outputs if mode else ():
                    if field == "record":
                        continue
                    try:
                        spec = mode_port(mode, field)
                        info = " · ".join(filter(None, (spec.quantity, spec.unit, spec.value_kind, spec.shape)))
                    except ValueError as exc:
                        info = str(exc)
                    combo.addItem(f"{field} ({info})", field)
                if combo.findData(mapped) < 0:
                    combo.insertItem(0, f"{mapped} (출력 누락)", mapped)
                combo.setCurrentIndex(combo.findData(mapped))
                combo.blockSignals(False)
            validate_outputs()

        for key in node.output_keys():
            if key != "record":
                combo = QComboBox()
                combo.currentIndexChanged.connect(validate_outputs)
                selectors[key] = combo
                fl.addRow(f"출력 {key} ←", combo)
        if selectors:
            fl.addRow(feedback)
            driver.currentIndexChanged.connect(refresh_outputs)
            refresh_outputs()
        group = QComboBox()
        group.addItem("(그룹 없음)", "")
        for g in self.graph.groups.values():
            group.addItem(g.title, g.id)
        group.setCurrentIndex(group.findData(node.group_id or ""))
        fl.addRow("소속 그룹:", group)
        step = QSpinBox()
        step.setRange(1, 9999)
        step.setValue(node.step_order)
        fl.addRow("실행 순서:", step)
        dependency = QComboBox()
        dependency.addItem("없음", "")
        for n in self.graph.nodes.values():
            if n.kind == "math":
                dependency.addItem(f"{n.title} ({n.id})", n.id)
        dep = str(cfg.get("depends_on") or "")
        if dep and dependency.findData(dep) < 0:
            dependency.addItem(f"{dep} (누락)", dep)
        dependency.setCurrentIndex(dependency.findData(dep))
        fl.addRow("선행 분석:", dependency)
        params = QPlainTextEdit(json.dumps(cfg.get("params", {}), ensure_ascii=False, indent=2))
        fl.addRow("설정 (JSON):", params)
        dynamic = self._parameter_editor(node, fl)
        apply = QPushButton("장비 연결 설정 적용")

        def update():
            if self._running:
                return
            try:
                values = json.loads(params.toPlainText())
                bindings = self._read_bindings(dynamic)
                if not isinstance(values, dict):
                    raise ValueError("설정은 JSON 객체여야 합니다.")
            except ValueError as exc:
                QMessageBox.warning(self, "설정 오류", str(exc))
                return
            node.title = title_ed.text().strip() or node.title
            node.step_order = step.value()
            node.group_id = group.currentData() or None
            cfg.update(params=values, driver=driver.currentData(), depends_on=dependency.currentData(),
                       address=address.text().strip() if driver.currentData() else "")
            cfg["param_bindings"] = bindings
            mapping = output_map()
            if mapping:
                cfg["output_map"] = mapping
            else:
                cfg.pop("output_map", None)
            node.output_specs = expected.output_specs
            self.rebuild_scene()

        apply.clicked.connect(update)
        fl.addRow(apply)

    def _rebuild_inspector(self, node_id: str) -> None:
        self._clear_inspector()
        node = self.graph.nodes.get(node_id)
        if node is None:
            return
        form = QWidget()
        fl = QFormLayout(form)
        title_ed = QLineEdit(node.title)
        fl.addRow("제목:", title_ed)

        if node.kind == "instrument" and "required_role" in node.config:
            self._binding_form(node, fl, title_ed)
        elif node.kind in ("instrument", "control"):
            drv = str(node.config.get("driver") or "control")
            modes = self.mode_reg.modes_for(drv)
            mcb = QComboBox()
            for m in modes:
                mcb.addItem(m.label + (" [커스텀]" if m.is_custom else ""), m.name)
            cur_mode_name = str(node.config.get("mode") or (modes[0].name if modes else ""))
            idx = mcb.findData(cur_mode_name)
            if idx >= 0:
                mcb.setCurrentIndex(idx)
            fl.addRow("동작 모드:", mcb)

            step_sp = QSpinBox()
            step_sp.setRange(1, 99)
            step_sp.setValue(int(node.step_order))
            fl.addRow("실행 순서(#):", step_sp)

            grp_cb = QComboBox()
            grp_cb.addItem("(그룹 없음)", "")
            for g in self.graph.groups.values():
                grp_cb.addItem(f"#{g.order} {g.title}", g.id)
            g_idx = grp_cb.findData(node.group_id or "")
            if g_idx >= 0:
                grp_cb.setCurrentIndex(g_idx)
            fl.addRow("소속 그룹:", grp_cb)

            addr_cb: QComboBox | None = None
            if node.kind == "instrument":
                addr_row = QHBoxLayout()
                addr_cb = QComboBox()
                addr_cb.setEditable(True)
                cur_addr = str(node.config.get("address") or "").strip()

                def _fill_addrs(_cur: str = cur_addr, _drv: str = drv, _cb: QComboBox = addr_cb) -> None:
                    _cb.clear()
                    _cb.addItem("(자동)", "")
                    cands = self._addresses_for_driver(_drv)
                    for a in cands:
                        _cb.addItem(a, a)
                    if _cur and _cur not in cands:
                        _cb.addItem(_cur, _cur)
                    _cb.setCurrentText(_cur if _cur else "(자동)")

                _fill_addrs()
                b_scan = QPushButton("스캔")

                def _do_scan(_drv: str = drv, _cb: QComboBox = addr_cb) -> None:
                    hits = scan_all_buses(self.drv_reg, sim=self.sim)
                    self._scanned_addresses.clear()
                    for h in hits:
                        hd = h.get("driver")
                        ha = h.get("address")
                        if hd and ha:
                            self._scanned_addresses.setdefault(str(hd), []).append(str(ha))
                    sel = "" if _cb.currentText().strip() == "(자동)" else _cb.currentText().strip()
                    _fill_addrs(sel, _drv, _cb)

                b_scan.clicked.connect(_do_scan)
                addr_row.addWidget(addr_cb, stretch=1)
                addr_row.addWidget(b_scan)
                fl.addRow("장치 주소:", addr_row)

            # 구조화된 파라미터 폼 (기본 / 고급 설정 접기·펼치기)
            param_widgets: dict[str, Any] = {}
            cur_mode = self.mode_reg.get(drv, mcb.currentData() or cur_mode_name)
            cur_params = dict(node.config.get("params") or {})

            def _add_param_row(target_fl: QFormLayout, p: Any) -> None:
                val = cur_params.get(p.name, p.default)
                label = f"{p.label or p.name}" + (f" ({p.unit})" if p.unit else "") + ":"
                if cur_mode.name == "wait_until" and p.name == "source_id":
                    w = QComboBox()
                    w.addItem("")
                    for candidate in self.graph.nodes.values():
                        if candidate.kind != "instrument":
                            continue
                        try:
                            sensor = self.mode_reg.get(candidate.config.get("driver"), candidate.config.get("mode"))
                        except KeyError:
                            continue
                        if sensor.hold and sensor.supports_poll:
                            w.addItem(candidate.id)
                            w.setItemData(w.count() - 1, candidate.title, Qt.ItemDataRole.ToolTipRole)
                    w.setCurrentText(str(val or ""))
                elif cur_mode.name == "wait_until" and p.name == "field":
                    w = QComboBox()
                    source_box = param_widgets["source_id"][0]

                    def refresh_fields(nid):
                        w.clear()
                        w.addItem("")
                        source = self.graph.nodes.get(nid)
                        if source:
                            sensor = self.mode_reg.get(source.config["driver"], source.config["mode"])
                            w.addItems([key for key in source.output_keys() if key != "record"
                                        and (not sensor.stability_fields
                                             or source.physical_output(key) in sensor.stability_fields)])

                    source_box.currentTextChanged.connect(refresh_fields)
                    refresh_fields(source_box.currentText())
                    if val and w.findText(str(val)) < 0:
                        w.addItem(str(val))
                    w.setCurrentText(str(val or ""))
                elif p.type is bool:
                    w = QCheckBox()
                    w.setChecked(bool(val))
                elif p.choices:
                    w = QComboBox()
                    w.addItems([str(c) for c in p.choices])
                    w.setCurrentText(str(val))
                else:
                    w = QLineEdit("" if val is None else str(val))
                if p.help:
                    w.setToolTip(p.help)
                param_widgets[p.name] = (w, p)
                target_fl.addRow(label, w)

            basic_params = [p for p in cur_mode.params if not getattr(p, "advanced", False)]
            adv_params = [p for p in cur_mode.params if getattr(p, "advanced", False)]
            for p in basic_params:
                _add_param_row(fl, p)

            if adv_params:
                adv_btn = QPushButton(f"▶ 고급 설정 ({len(adv_params)}개)")
                adv_btn.setCheckable(True)
                adv_btn.setChecked(False)
                adv_btn.setStyleSheet("text-align:left;padding:3px 6px;")
                adv_box = QWidget()
                adv_fl = QFormLayout(adv_box)
                adv_fl.setContentsMargins(6, 4, 2, 4)
                for p in adv_params:
                    _add_param_row(adv_fl, p)
                adv_box.setVisible(False)

                def _toggle_adv(checked: bool, _btn=adv_btn, _box=adv_box, _n=len(adv_params)) -> None:
                    _box.setVisible(checked)
                    _btn.setText(f"{'▼' if checked else '▶'} 고급 설정 ({_n}개)")

                adv_btn.toggled.connect(_toggle_adv)
                fl.addRow(adv_btn)
                fl.addRow(adv_box)

            dynamic = self._parameter_editor(node, fl) if node.kind == "instrument" else None

            def _apply_inst() -> None:
                new_mname = str(mcb.currentData())
                switching = new_mname != node.config.get("mode")
                if switching and self._running:
                    QMessageBox.warning(self, "동작 모드", "실행을 마친 뒤 모드를 변경하세요.")
                    return
                if dynamic is not None and not switching:
                    try:
                        bindings = self._read_bindings(dynamic)
                    except ValueError as exc:
                        QMessageBox.warning(self, "동적 설정 오류", str(exc))
                        return
                    if self._running and (bindings or node.config.get("param_bindings")):
                        QMessageBox.warning(self, "동적 설정", "실행을 마친 뒤 동적 설정을 변경하세요.")
                        return
                    node.config["param_bindings"] = bindings
                node.title = title_ed.text().strip() or node.title
                node.step_order = int(step_sp.value())
                gid = grp_cb.currentData()
                node.group_id = gid or None
                if addr_cb is not None:
                    raw_addr = addr_cb.currentText().strip()
                    if raw_addr in ("", "(자동)"):
                        node.config.pop("address", None)
                    else:
                        node.config["address"] = raw_addr
                new_mode = self.mode_reg.get(drv, new_mname)
                if switching:
                    node.config.pop("param_bindings", None)
                    node.config["mode"] = new_mname
                    node.config["params"] = {p.name: p.default for p in new_mode.params}
                    node.outputs = ["record"] + list(new_mode.outputs)
                    node.output_specs = {k: v for k, v in node.output_specs.items() if k in node.outputs}
                else:
                    out_p: dict[str, Any] = {}
                    for pname, (w, p) in param_widgets.items():
                        if isinstance(w, QCheckBox):
                            out_p[pname] = w.isChecked()
                        elif isinstance(w, QComboBox):
                            out_p[pname] = p.type(w.currentText())
                        else:
                            out_p[pname] = p.type(w.text()) if p.type is not str else w.text()
                    node.config["params"] = out_p
                    if self._running and self._active_executor is not None:
                        ex_live = self._active_executor

                        def _live_update(_ex=ex_live, _nid=node.id, _p=dict(out_p)) -> None:
                            ok, msg = _ex.update_node_params(_nid, _p)
                            if not ok:
                                self._log_queue.put(f"[실시간 적용 거부:{_nid}] {msg}")

                        threading.Thread(target=_live_update, daemon=True).start()
                self.rebuild_scene()
                self._rebuild_inspector(node.id)

            b_apply = QPushButton("노드 설정 적용")
            b_apply.clicked.connect(_apply_inst)
            fl.addRow(b_apply)

            if node.kind == "instrument" and self._manual_output(drv):
                dev_key = node_device_key(node)[0]
                is_on = self._driver_output_state.get(dev_key)
                state = "미확인" if is_on is None else ("ON" if is_on else "OFF")
                tbtn = QPushButton(f"출력: {state}")
                tbtn.setCheckable(True)
                tbtn.setChecked(bool(is_on))
                tbtn.setEnabled(self._running)
                tbtn.setStyleSheet(self._toggle_btn_style(is_on))
                tbtn.toggled.connect(lambda checked, dk=dev_key: self.toggle_driver_output(dk, checked))
                self._insp_toggle_btn = tbtn
                self._insp_toggle_drv = dev_key
                fl.addRow("출력 토글:", tbtn)

        elif node.kind == "math":
            expr_ed = QPlainTextEdit(str(node.config.get("expr") or "y = x"))
            expr_ed.setMaximumHeight(100)
            fl.addRow("수식:", expr_ed)
            units_ed = QLineEdit(json.dumps({k: s.unit for k, s in node.output_specs.items() if s.unit},
                                            ensure_ascii=False))
            units_ed.setToolTip('출력 이름별 단위 예시  {"abs_V": "V"}')
            fl.addRow("출력 단위 (JSON):", units_ed)
            win_sp = QSpinBox()
            win_sp.setRange(1, 200)
            win_sp.setValue(int(node.config.get("window") or 1))
            fl.addRow("이동평균:", win_sp)
            http_on = QCheckBox("로컬 HTTP 분석 사용")
            port = QSpinBox()
            port.setRange(1, 65535)
            timeout = QDoubleSpinBox()
            timeout.setRange(0.05, 60)
            timeout.setSingleStep(0.1)
            port.setValue(8765)
            timeout.setValue(3)
            b_apply = QPushButton("수식 적용")
            if "http_analysis" in node.config:
                try:
                    saved_port, saved_timeout = connection_settings(node.config["http_analysis"])
                except ValueError as exc:
                    warning = QLabel(f"저장된 HTTP 설정 오류 · {exc}\n수식 적용 전에 분석 방식을 선택하세요.")
                    warning.setWordWrap(True)
                    reset_http = QPushButton("HTTP 기본값으로 다시 설정")
                    use_local = QPushButton("내부 수식 사용")
                    fl.addRow(warning)
                    fl.addRow(reset_http, use_local)
                    http_on.setEnabled(False)
                    b_apply.setEnabled(False)

                    def repair_http(enabled):
                        for widget in (warning, reset_http, use_local):
                            widget.hide()
                        http_on.setEnabled(True)
                        http_on.setChecked(enabled)
                        b_apply.setEnabled(True)

                    reset_http.clicked.connect(lambda: repair_http(True))
                    use_local.clicked.connect(lambda: repair_http(False))
                else:
                    http_on.setChecked(True)
                    port.setValue(saved_port)
                    timeout.setValue(saved_timeout)
            fl.addRow(http_on)
            fl.addRow("127.0.0.1 포트:", port)
            fl.addRow("응답 제한 (s):", timeout)
            note = QLabel("장비 한 대의 지정한 열만 회차별로 전송합니다. "
                          "수식은 입출력 선언에 사용하며 로컬 계산으로 대체하지 않습니다.")
            note.setWordWrap(True)
            fl.addRow(note)

            def toggle_http(enabled):
                port.setEnabled(enabled)
                timeout.setEnabled(enabled)
                note.setVisible(enabled)
                win_sp.setEnabled(not enabled)
                if enabled:
                    win_sp.setValue(1)

            http_on.toggled.connect(toggle_http)
            toggle_http(http_on.isChecked())

            def _apply_math() -> None:
                if self._running:
                    return
                try:
                    units = json.loads(units_ed.text().strip() or "{}")
                    if not isinstance(units, dict) or not all(isinstance(u, str) for u in units.values()):
                        raise ValueError("출력 이름과 단위를 JSON 객체로 입력하세요.")
                except ValueError as exc:
                    QMessageBox.warning(self, "출력 단위 오류", str(exc))
                    return
                node.title = title_ed.text().strip() or node.title
                txt = expr_ed.toPlainText()
                node.config["expr"] = txt
                node.config["window"] = int(win_sp.value())
                if http_on.isChecked():
                    node.config["http_analysis"] = {"port": port.value(), "timeout_s": timeout.value()}
                else:
                    node.config.pop("http_analysis", None)
                outs = ["record"]
                for line in txt.splitlines():
                    s = line.strip()
                    if s and not s.startswith("#") and "=" in s:
                        name = s.split("=", 1)[0].strip()
                        if name.isidentifier() and name not in outs:
                            outs.append(name)
                if len(outs) == 1:
                    outs.append(str(node.config.get("out_name") or "y"))
                node.outputs = outs
                node.output_specs = {k: v for k, v in node.output_specs.items() if k in outs}
                for key in outs[1:]:
                    spec = node.output_specs.get(key, PortSpec("number"))
                    if key in units or spec.unit:
                        node.output_specs[key] = replace(spec, unit=units.get(key, "").strip())
                self.rebuild_scene()

            b_apply.clicked.connect(_apply_math)
            fl.addRow(b_apply)

        elif node.kind == "plot":
            keys = self._available_keys(node.id)
            mcb = QComboBox()
            mcb.addItems(["2d", "waveform", "numeric"])
            mcb.setCurrentText(str(node.config.get("mode") or "2d"))
            xcb = QComboBox()
            xcb.setEditable(True)
            xcb.addItems(keys)
            xcb.setCurrentText(str(node.config.get("x_key") or keys[0]))
            ycb = QComboBox()
            ycb.setEditable(True)
            ycb.addItems(keys)
            ycb.setCurrentText(str(node.config.get("y_key") or (keys[1] if len(keys) > 1 else keys[0])))
            lx_chk = QCheckBox("Log X")
            lx_chk.setChecked(bool(node.config.get("log_x", False)))
            ly_chk = QCheckBox("Log Y")
            ly_chk.setChecked(bool(node.config.get("log_y", False)))
            hl = QHBoxLayout()
            hl.addWidget(lx_chk)
            hl.addWidget(ly_chk)
            fl.addRow("종류:", mcb)
            fl.addRow("X축:", xcb)
            fl.addRow("Y축:", ycb)
            fl.addRow("스케일:", hl)

            def _apply_plot() -> None:
                node.title = title_ed.text().strip() or node.title
                node.config["mode"] = mcb.currentText()
                node.config["x_key"] = xcb.currentText().strip()
                node.config["y_key"] = ycb.currentText().strip()
                node.config["log_x"] = lx_chk.isChecked()
                node.config["log_y"] = ly_chk.isChecked()
                self.rebuild_scene()

            b_apply = QPushButton("플롯 적용")
            b_apply.clicked.connect(_apply_plot)
            fl.addRow(b_apply)
            b_clr = QPushButton("데이터 지우기")
            b_clr.clicked.connect(lambda: self._plot_widgets[node.id].clear_data() if node.id in self._plot_widgets else None)
            fl.addRow(b_clr)

        elif node.kind == "sink":
            cnt = self.engine.sink_count(node.id)
            fl.addRow("버퍼 행 수:", QLabel(f"{cnt}행"))
            b_csv = QPushButton("CSV 저장 (Origin)")
            b_csv.clicked.connect(lambda: self.export_origin_dialog(node.id, "csv"))
            b_xlsx = QPushButton("Excel 저장 (Origin)")
            b_xlsx.clicked.connect(lambda: self.export_origin_dialog(node.id, "xlsx"))
            fl.addRow(b_csv)
            fl.addRow(b_xlsx)

        self.insp_layout.addWidget(form)
        self.insp_layout.addStretch(1)

    def add_node_kind(self, kind: str) -> None:
        idx = len(self.graph.nodes) + 1
        nid = f"{kind}_{idx}"
        while nid in self.graph.nodes:
            idx += 1
            nid = f"{kind}_{idx}"
        if kind == "math":
            node = FlowNode(nid, "math", f"Math {idx}", 340, 60 + idx * 30, {"expr": "y = Z", "out_name": "y", "window": 1}, ["in"], ["record", "y"])
        elif kind == "plot":
            node = FlowNode(nid, "plot", f"Plot {idx}", 640, 60 + idx * 30, {"mode": "2d", "x_key": "freq_Hz", "y_key": "Z"}, ["in"])
        else:
            node = FlowNode(nid, "sink", f"Origin Sink {idx}", 640, 60 + idx * 30, {}, ["in"])
        self.graph.add_node(node)
        self.rebuild_scene()

    def _save_group_version(self, root: str) -> None:
        if self._running or root not in self.graph.groups:
            return
        dialog = GroupSaveDialog(self, self.graph, root)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        draft = deepcopy(self.graph)
        dialog.apply_to(draft)
        try:
            version = GroupLibrary(config.groups_dir()).save(draft, root, dialog.name.text())
        except (OSError, ValueError, KeyError) as exc:
            QMessageBox.warning(self, "그룹 저장 오류", str(exc))
            return
        self._show_group(draft, root)
        self._log_queue.put(f"그룹 저장 완료 · {draft.groups[root].library_name} v{version}")

    def _show_group(self, graph: FlowGraph, root: str) -> None:
        self.graph = self.engine.graph = graph
        self.rebuild_scene()
        item = self._group_items[root]
        item.setSelected(True)
        self.canvas.centerOn(item)

    def _choose_group_version(self, root: str | None = None) -> None:
        if self._running:
            return
        try:
            library = GroupLibrary(config.groups_dir())
            options = library.versions(self.graph.groups[root].library_name if root else None)
            if not options:
                QMessageBox.information(self, "그룹 라이브러리", "그룹 속성에서 먼저 새 버전을 저장하세요.")
                return
            labels = [f"{name} v{v}" for name, v in options]
            choice, ok = QInputDialog.getItem(self, "그룹 라이브러리", "저장된 버전", labels, 0, False)
            if not ok:
                return
            name, version = options[labels.index(choice)]
            if root:
                warnings = []
                draft, broken = library.preview_replace(self.graph, root, version, warnings=warnings)
                message = f"{root} 내부를 {choice} 버전으로 교체합니다. 저장하지 않은 내부 변경은 사라집니다."
                if warnings:
                    message += "\n\n" + "\n".join(warnings)
                if broken:
                    message += "\n\n끊어질 연결\n" + "\n".join(
                        f"{e.src_node}.{e.src_port} → {e.dst_node}.{e.dst_port}" for e in broken
                    )
                if QMessageBox.question(self, "그룹 버전 교체", message,
                                        QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
                    return
            else:
                draft = deepcopy(self.graph)
                idx = 1
                used = set(draft.groups) | set(draft.nodes)
                while f"inst_{idx}" in used or any(k.startswith(f"inst_{idx}__") for k in used):
                    idx += 1
                root = f"inst_{idx}"
                y = max([0] + [g.y + g.h for g in draft.groups.values()] +
                        [n.y + 220 for n in draft.nodes.values()])
                library.place(draft, name, version, root, x=40, y=y + 40)
            self._show_group(draft, root)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            QMessageBox.warning(self, "그룹 라이브러리 오류", str(exc))

    def create_group_from_selection(self) -> None:
        selected = [i for i in self.canvas.scene_obj.selectedItems() if isinstance(i, NodeItem)]
        if not selected:
            QMessageBox.information(self, "선택 없음", "그룹으로 묶을 노드를 먼저 선택하세요.")
            return
        xs = [i.node.x for i in selected]
        ys = [i.node.y for i in selected]
        x2s = [i.node.x + _NODE_WIDTH for i in selected]
        y2s = [i.node.y + i.rect().height() for i in selected]
        idx = len(self.graph.groups) + 1
        gid = f"grp_{idx}"
        while gid in self.graph.groups:
            idx += 1
            gid = f"grp_{idx}"
        grp = FlowGroup(
            id=gid,
            title=f"그룹 {idx}",
            x=min(xs) - 24,
            y=min(ys) - 44,
            w=(max(x2s) - min(xs)) + 48,
            h=(max(y2s) - min(ys)) + 68,
            order=idx,
            repeat=1,
            settle_s=0.0,
        )
        self.graph.add_group(grp)
        for ni in selected:
            ni.node.group_id = gid
        self.rebuild_scene()
        self._group_items[gid].setSelected(True)

    def connect_ports(self, src_id: str, src_port: str, dst_id: str, dst_port: str) -> None:
        edge = self.graph.add_edge(src_id, src_port, dst_id, dst_port)
        self._add_edge_item(edge)
        dst = self.graph.nodes.get(dst_id)
        if dst is not None and dst.kind == "plot":
            conn_keys = self.graph.available_input_keys(dst_id)
            if src_port != "record":
                if str(dst.config.get("y_key") or "") not in conn_keys:
                    dst.config["y_key"] = src_port
                if str(dst.config.get("x_key") or "") not in conn_keys:
                    dst.config["x_key"] = "elapsed_s"
            self._rebuild_plot_widgets()
            if self._selected_node_id == dst_id:
                self._rebuild_inspector(dst_id)

    def delete_selected(self) -> None:
        for item in list(self.canvas.scene_obj.selectedItems()):
            if isinstance(item, EdgeItem):
                self.graph.remove_edge(item.edge)
            elif isinstance(item, NodeItem):
                self.graph.remove_node(item.node.id)
            elif isinstance(item, GroupItem):
                self.graph.remove_group(item.group.id)
        self.rebuild_scene()
        if self._selected_node_id and self._selected_node_id in self.graph.nodes:
            self._rebuild_inspector(self._selected_node_id)

    # ---- 실행 / 스트리밍 ----
    def _on_plot_data(self, node_id: str, rec: dict[str, Any]) -> None:
        self._plot_queue.put((node_id, rec))

    def _on_flow_error(self, node_id: str, msg: str) -> None:
        self._log_queue.put(f"[연산 오류:{node_id}] {msg}")

    def _flush_queues(self) -> None:
        dirty: set[str] = set()
        while True:
            try:
                nid, rec = self._plot_queue.get_nowait()
            except queue.Empty:
                break
            for k in rec:
                if not k.startswith("_"):
                    self._observed_keys.add(k)
            pw = self._plot_widgets.get(nid)
            if pw is not None:
                pw.push_record(rec)
                dirty.add(nid)
        for nid in dirty:
            self._plot_widgets[nid].redraw()

        while True:
            try:
                nid, status_txt = self._status_queue.get_nowait()
            except queue.Empty:
                break
            ni = self._node_items.get(nid)
            if ni is not None:
                ni.set_status_text(status_txt)

        while True:
            try:
                drv_name, is_on = self._output_queue.get_nowait()
            except queue.Empty:
                break
            self._driver_output_state[drv_name] = is_on
            self._sync_toggle_ui(drv_name, is_on)

        while True:
            try:
                line = self._log_queue.get_nowait()
            except queue.Empty:
                break
            if line == "__RUN_DONE__":
                self._running = False
                self._abort_event = None
                self._active_executor = None
                self.btn_run.setEnabled(True)
                self.btn_timeline.setEnabled(True)
                self.btn_stop.setEnabled(False)
                for drv_k, btn in self._toolbar_toggles.items():
                    self._sync_toggle_ui(drv_k, self._driver_output_state.get(drv_k))
                    btn.setEnabled(False)
                if self._insp_toggle_btn is not None:
                    self._insp_toggle_btn.setEnabled(False)
            else:
                self._append_log(line)

        while True:
            try:
                token, report = self._estop_queue.get_nowait()
            except queue.Empty:
                break
            # Active executions publish their own per-device states. Ignore
            # late idle readbacks after a new run or a newer request.
            if token is self._idle_estop:
                for key in self._toolbar_toggles:
                    state = report.output_state(key)
                    self._driver_output_state[key] = state
                    self._sync_toggle_ui(key, state)
            self._append_log(("장비 OFF 확인\n" if report.ok else "ESTOP 경고\n") + report.summary)
            if not report.ok:
                QMessageBox.warning(self, "ESTOP 경고", report.summary)

        while True:
            try:
                wmsg = self._warn_queue.get_nowait()
            except queue.Empty:
                break
            ans = QMessageBox.question(
                self,
                "경고 기준 초과 — 숙지 확인",
                wmsg + "\n\n내용을 숙지했으며 실행을 계속하시겠습니까?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if ans == QMessageBox.StandardButton.Yes:
                self.start_run(ack_warnings=True)

    def check_offline(self) -> None:
        info = self.graph.describe_plan(self.mode_reg, hybrid_live=True)
        for node in self.graph.nodes.values():
            cfg = node.config
            if node.kind != "instrument" or not cfg.get("required_role") or not cfg.get("driver"):
                continue
            try:
                mode = self.mode_reg.get(cfg["driver"], cfg.get("mode"))
                errors = output_errors(node, mode, cfg.get("output_map", {}))
                info["errors"].extend(f"{node.id}: {msg}" for msg in errors)
            except KeyError as exc:
                info["errors"].append(f"{node.id}: {exc}")
        if info["errors"]:
            QMessageBox.warning(self, "오프라인 검사", "\n".join(info["errors"]))
            return
        unbound = [n.id for n in self.graph.nodes.values() if n.kind == "instrument" and not n.config.get("driver")]
        message = "포트·단위·실행 순서 검사 통과"
        if unbound:
            message += "\n미연결 장비 노드: " + ", ".join(unbound)
        QMessageBox.information(self, "오프라인 검사", message)

    def binding_errors(self, graph: FlowGraph) -> list[str]:
        plan = graph.compile_plan(self.mode_reg, hybrid_live=True)
        report = check_bindings(graph, plan, self.drv_reg, self.mode_reg, self.limits,
                                sim=self.sim, recipe_registry=self.rec_reg)
        for nid, item in self._node_items.items():
            item.set_status_text(report.errors.get(nid, "대기"))
        return [f"{nid}: {msg}" for nid, msg in report.errors.items()]

    def start_run(self, ack_warnings: bool = False, skip_preview: bool = False) -> None:
        if self._running:
            return
        show_preview = not (ack_warnings or skip_preview) and self._skip_plan_hash != self.graph.structure_hash()
        if show_preview:
            dlg = PlanPreviewDialog(self, self.graph, self.mode_reg)
            if dlg.exec() != QDialog.DialogCode.Accepted:
                return
            expected_plan = dlg.execution_plan
            if dlg.order_changed:
                self.rebuild_scene()
            if dlg.chk_skip.isChecked():
                self._skip_plan_hash = self.graph.structure_hash()
        else:
            info = self.graph.describe_plan(self.mode_reg, hybrid_live=True, driver_registry=self.drv_reg)
            if not info["errors"]:
                info["errors"].extend(self.binding_errors(self.graph))
            if info["errors"]:
                QMessageBox.warning(self, "실행 계획 오류", "\n".join(info["errors"]))
                return
            expected_plan = info["execution_plan"]
        for pw in self._plot_widgets.values():
            pw.clear_data()
        for ni in self._node_items.values():
            ni.set_status_text("대기")
        self.engine.clear_buffers()
        self._idle_estop = None
        self._abort_event = threading.Event()
        self._running = True
        self.btn_run.setEnabled(False)
        self.btn_timeline.setEnabled(False)
        self.btn_stop.setEnabled(True)
        for drv_k, btn in self._toolbar_toggles.items():
            self._driver_output_state[drv_k] = None
            self._sync_toggle_ui(drv_k, None)
            btn.setEnabled(True)
        if self._insp_toggle_btn is not None:
            self._insp_toggle_btn.setEnabled(True)
        keep_alive_s = 0.2 if self.chk_keep_alive.isChecked() else None
        self._append_log(f"=== Studio 실행 시작: {self.graph.name} (sim={self.sim}) ===")

        ex = WorkflowExecutor(
            graph=self.graph,
            engine=self.engine,
            driver_registry=self.drv_reg,
            mode_registry=self.mode_reg,
            store=self.store,
            limits=self.limits,
            bench_path=self.bench_path,
            log=lambda m: self._log_queue.put(str(m)),
            status_callback=lambda nid, txt: self._status_queue.put((nid, txt)),
            output_callback=lambda drv, on: self._output_queue.put((drv, on)),
        )
        self._active_executor = ex

        def _worker() -> None:
            try:
                rid, summary, status = ex.execute(
                    sim=self.sim,
                    ack_warnings=ack_warnings,
                    abort_event=self._abort_event,
                    recipe_registry=self.rec_reg,
                    keep_alive_poll_s=keep_alive_s,
                    hybrid_live=True,
                    expected_plan=expected_plan,
                )
                self._log_queue.put(f"[{run_status_label(status.upper(), summary)}] {rid} -> {summary}")
            except HardLimitError as e:
                label = run_status_label("BLOCKED", {"shutdown": ex.last_shutdown})
                self._log_queue.put(f"[{label}] {e}")
            except WarningAckRequiredError as e:
                label = run_status_label("경고 확인 필요", {"shutdown": ex.last_shutdown})
                self._log_queue.put(f"[{label}] {e}")
                self._warn_queue.put(str(e))
            except Exception as e:  # noqa: BLE001
                status = "ABORTED" if ex.last_status == "aborted" else "FAILED"
                label = run_status_label(status, {"shutdown": ex.last_shutdown})
                self._log_queue.put(f"[{label}] {type(e).__name__}: {e}")
            finally:
                self._active_executor = None
                self._log_queue.put("__RUN_DONE__")

        threading.Thread(target=_worker, daemon=True).start()

    def stop_run(self) -> None:
        if self._abort_event is not None:
            self._abort_event.set()
            self._log_queue.put("!! 중단 요청됨 (abort_event) — safe_off 대기 !!")

    def trigger_estop(self) -> None:
        self.stop_run()
        ex = self._active_executor
        request = ex.latch_emergency_stop() if ex is not None else None
        token = object()
        self._idle_estop = token if ex is None else None
        self._log_queue.put("!! 비상 OFF (ESTOP) 실행 중 !!")

        def _worker() -> None:
            report = perform_estop(
                emergency_shutdown, self.drv_reg, self.sim, request, bench_path=self.bench_path,
                store_factory=lambda: self.store, operator="studio")
            self._estop_queue.put((token, report))

        threading.Thread(target=_worker, daemon=True).start()

    # ---- 저장 / 열기 / Origin 내보내기 ----
    def save_graph_dialog(self) -> None:
        path, _ = QFileDialog.getSaveFileName(self, "그래프 저장", "flow.json", "JSON (*.json)")
        if path:
            try:
                self.graph.save_json(path)
            except (OSError, ValueError, TypeError, OverflowError) as exc:
                QMessageBox.warning(self, "워크플로우 저장 실패", str(exc))
                return
            self._log_queue.put(f"그래프 저장됨: {path}")

    def load_graph_dialog(self) -> None:
        if self._running:
            return
        path, _ = QFileDialog.getOpenFileName(self, "그래프 열기", "", "JSON (*.json)")
        if path:
            self._open_design(lambda: FlowGraph.load_json(path), path)

    def export_origin_dialog(self, sink_id: str | None = None, fmt: str | None = None) -> None:
        if sink_id is None:
            sinks = [n.id for n in self.graph.nodes.values() if n.kind == "sink"]
            if not sinks:
                QMessageBox.information(self, "Sink 없음", "Origin 내보내기 버퍼(Sink) 노드가 없습니다.")
                return
            sink_id = sinks[0]
        if not self.engine.sink_count(sink_id):
            QMessageBox.information(self, "데이터 없음", "먼저 실행해서 Sink 버퍼에 데이터를 모으세요.")
            return
        if fmt == "xlsx":
            path, _ = QFileDialog.getSaveFileName(self, "Origin Excel 저장", "studio_data.xlsx", "Excel (*.xlsx)")
            if path:
                self.engine.export_sink_xlsx(sink_id, path)
                self._log_queue.put(f"Origin Excel 저장됨: {path}")
        else:
            path, _ = QFileDialog.getSaveFileName(
                self, "Origin CSV/Excel 저장", "studio_data.csv", "CSV (*.csv);;Excel (*.xlsx)"
            )
            if path:
                if path.lower().endswith(".xlsx"):
                    self.engine.export_sink_xlsx(sink_id, path)
                else:
                    self.engine.export_sink_csv(sink_id, path)
                self._log_queue.put(f"Origin 데이터 저장됨: {path}")

    def closeEvent(self, event) -> None:
        self._timer.stop()
        if self._abort_event is not None:
            self._abort_event.set()
        super().closeEvent(event)


def run_studio(home: str | None = None, sim: bool = False) -> None:
    app = QApplication.instance() or QApplication([])
    win = StudioWindow(home=home, sim=sim)
    win.show()
    app.exec()
