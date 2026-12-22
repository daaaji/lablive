"""lablive Studio — PySide6 + pyqtgraph 기반 노드형 실시간 감시 워크벤치.

- 노드 종류: Source(레시피 실행), Math(수식/이동평균 연산기), Plot(2D/Waveform/Numeric), Sink(Origin 내보내기 버퍼)
- 측정 스레드(RecipeRunner + FlowEngine)와 화면 갱신(QTimer 30 ms)을 큐로 분리해 고속 실시간 플롯 유지
- 최종 후처리는 Origin 등에서 수행할 수 있도록 원자료 + 파생 연산 열을 CSV/XLSX로 즉시 내보내기
"""
from __future__ import annotations

import json
import math
import os
import queue
import threading
from typing import Any

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import QPointF, Qt, QTimer
from PySide6.QtGui import QBrush, QColor, QFont, QKeyEvent, QPainter, QPainterPath, QPen, QWheelEvent
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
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
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QSplitter,
    QToolBar,
    QVBoxLayout,
    QWidget,
)

from .. import __version__, config
from .bench import load_bench, scan_all_buses
from .bus import BusManager
from .driver import DriverRegistry
from .flow import FlowEdge, FlowEngine, FlowGraph, FlowNode, default_cf_flow, default_iv_flow
from .recipe import RecipeRegistry, RecipeRunner, RunAbortedError
from .safety import LimitsStore
from .store import LabStore

_HEADER_COLORS = {
    "source": "#1565c0",
    "math": "#00695c",
    "plot": "#6a1b9a",
    "sink": "#e65100",
}
_PORT_RADIUS = 6.0
_NODE_WIDTH = 220.0
_HEADER_HEIGHT = 28.0
_PORT_STEP = 20.0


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
        f = QFont("Malgun Gothic", 8)
        self._label_item.setFont(f)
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
        pen = QPen(QColor(color), 2.5 if self.isSelected() else 2.0)
        painter.setPen(pen)
        painter.drawPath(self.path())


class NodeItem(QGraphicsRectItem):
    def __init__(self, node: FlowNode, on_moved, on_selected):
        rows = max(len(node.inputs), len(node.outputs), 1)
        height = _HEADER_HEIGHT + 12.0 + rows * _PORT_STEP
        super().__init__(0, 0, _NODE_WIDTH, height)
        self.node = node
        self._on_moved = on_moved
        self._on_selected = on_selected
        self.in_ports: dict[str, PortItem] = {}
        self.out_ports: dict[str, PortItem] = {}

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

        self._title_item = QGraphicsSimpleTextItem(node.title, self)
        self._title_item.setBrush(QBrush(QColor("#111111")))
        tf = QFont("Malgun Gothic", 9)
        tf.setBold(True)
        self._title_item.setFont(tf)
        self._title_item.setZValue(5)
        tbr = self._title_item.boundingRect()
        self._title_item.setPos(8, (_HEADER_HEIGHT - tbr.height()) / 2)

        for i, pname in enumerate(node.inputs):
            y = _HEADER_HEIGHT + 16.0 + i * _PORT_STEP
            self.in_ports[pname] = PortItem(self, pname, is_output=False, y_pos=y)
        for i, pname in enumerate(node.outputs):
            y = _HEADER_HEIGHT + 16.0 + i * _PORT_STEP
            self.out_ports[pname] = PortItem(self, pname, is_output=True, y_pos=y)

    def paint(self, painter: QPainter, option, widget=None) -> None:
        self.setPen(QPen(QColor("#1565c0") if self.isSelected() else QColor("#111111"), 2.2 if self.isSelected() else 1.6))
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
    def __init__(self, studio: StudioWindow):
        super().__init__()
        self.studio = studio
        self.scene_obj = QGraphicsScene(self)
        self.scene_obj.setBackgroundBrush(QBrush(QColor("#ffffff")))
        self.setScene(self.scene_obj)
        self.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        self.setDragMode(QGraphicsView.DragMode.RubberBandDrag)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)

        self._drag_src_port: PortItem | None = None
        self._temp_line: QGraphicsPathItem | None = None

    def mousePressEvent(self, event) -> None:
        item = self.itemAt(event.pos())
        if isinstance(item, PortItem) and item.is_output and event.button() == Qt.MouseButton.LeftButton:
            self._drag_src_port = item
            self._temp_line = QGraphicsPathItem()
            self._temp_line.setPen(QPen(QColor("#ffca28"), 2.0, Qt.PenStyle.DashLine))
            self.scene_obj.addItem(self._temp_line)
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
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
        factor = 1.15 if event.angleDelta().y() > 0 else 1.0 / 1.15
        self.scale(factor, factor)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace):
            self.studio.delete_selected()
            return
        super().keyPressEvent(event)


class PlotDisplayWidget(QGroupBox):
    def __init__(self, node: FlowNode):
        super().__init__(node.title)
        self.node = node
        self.mode = str(node.config.get("mode") or "2d")
        self._x_data: list[float] = []
        self._y_data: list[float] = []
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

    def apply_config(self) -> None:
        self.setTitle(self.node.title)
        if self.pw is not None:
            xk = str(self.node.config.get("x_key") or "x")
            yk = str(self.node.config.get("y_key") or "y")
            lx = bool(self.node.config.get("log_x", False))
            ly = bool(self.node.config.get("log_y", False))
            self.pw.setLabel("bottom", xk)
            self.pw.setLabel("left", yk)
            self.pw.setLogMode(x=lx, y=ly)
            self.redraw()

    def clear_data(self) -> None:
        self._x_data.clear()
        self._y_data.clear()
        self._last_record.clear()
        if self.curve is not None:
            self.curve.setData([], [])
        if self.num_lbl is not None:
            self.num_lbl.setText("대기 중...")

    def push_record(self, rec: dict[str, Any]) -> None:
        self._last_record = dict(rec)
        xk = str(self.node.config.get("x_key") or "freq_Hz")
        yk = str(self.node.config.get("y_key") or "Z")
        if self.mode == "numeric":
            return
        xv = rec.get(xk)
        yv = rec.get(yk)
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
            yv = self._last_record.get(yk)
            xv = self._last_record.get(xk)
            if yv is not None:
                yt = f"{yv:.4g}" if isinstance(yv, (int, float)) else str(yv)
                xt = f"{xv:.4g}" if isinstance(xv, (int, float)) else str(xv)
                self.num_lbl.setText(f"{yk} = {yt}\n({xk} = {xt})")
            return
        if self.curve is None:
            return
        if not self._x_data or not self._y_data:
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
        self.store = LabStore(config.db_file())
        self.limits = LimitsStore(config.limits_file(), defaults=self.drv_reg.limits_defaults())

        self.graph: FlowGraph = default_cf_flow()
        self.engine = FlowEngine(self.graph, plot_callback=self._on_plot_data, error_callback=self._on_flow_error)
        self._node_items: dict[str, NodeItem] = {}
        self._edge_items: list[EdgeItem] = []
        self._plot_widgets: dict[str, PlotDisplayWidget] = {}
        self._selected_node_id: str | None = None
        self._observed_keys: set[str] = set()
        self._plot_queue: queue.Queue[tuple[str, dict[str, Any]]] = queue.Queue()
        self._log_queue: queue.Queue[str] = queue.Queue()
        self._abort_event: threading.Event | None = None
        self._running = False

        self.setWindowTitle(f"lablive Studio v{__version__}" + (" [SIM]" if self.sim else ""))
        self.resize(1380, 820)

        self._build_toolbar()
        self._build_layout()
        self.rebuild_scene()

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._flush_queues)
        self._timer.start(30)

    def _build_toolbar(self) -> None:
        tb = QToolBar("Main")
        tb.setMovable(False)
        self.addToolBar(tb)

        self.btn_run = QPushButton("▶ 실행")
        self.btn_run.clicked.connect(self.start_run)
        tb.addWidget(self.btn_run)

        self.btn_stop = QPushButton("■ 중단")
        self.btn_stop.setEnabled(False)
        self.btn_stop.clicked.connect(self.stop_run)
        tb.addWidget(self.btn_stop)

        tb.addSeparator()
        b_cf = QPushButton("프리셋: 3532-50 C-f")
        b_cf.clicked.connect(lambda: self.load_graph(default_cf_flow()))
        tb.addWidget(b_cf)
        b_iv = QPushButton("프리셋: SMU I-V")
        b_iv.clicked.connect(lambda: self.load_graph(default_iv_flow()))
        tb.addWidget(b_iv)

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

    def _build_layout(self) -> None:
        root = QSplitter(Qt.Orientation.Horizontal)
        self.setCentralWidget(root)

        # 왼쪽: 팔레트 + 인스펙터
        left = QWidget()
        left.setMinimumWidth(260)
        left.setMaximumWidth(330)
        l_lay = QVBoxLayout(left)
        pal_box = QGroupBox("노드 팔레트")
        p_lay = QVBoxLayout(pal_box)
        for label, kind in (
            ("+ Source (레시피)", "source"),
            ("+ Math (연산기)", "math"),
            ("+ Plot (2D / Waveform / Numeric)", "plot"),
            ("+ Sink (Origin 버퍼)", "sink"),
        ):
            btn = QPushButton(label)
            btn.clicked.connect(lambda _c=False, k=kind: self.add_node_kind(k))
            p_lay.addWidget(btn)
        l_lay.addWidget(pal_box)

        self.insp_box = QGroupBox("노드 속성")
        self.insp_layout = QVBoxLayout(self.insp_box)
        self.insp_layout.addWidget(QLabel("노드를 선택하면 속성이 표시됩니다."))
        l_lay.addWidget(self.insp_box, stretch=1)
        root.addWidget(left)

        # 가운데: 캔버스 + 하단 로그
        center_split = QSplitter(Qt.Orientation.Vertical)
        self.canvas = FlowCanvas(self)
        center_split.addWidget(self.canvas)

        self.log_box = QPlainTextEdit()
        self.log_box.setReadOnly(True)
        self.log_box.setMaximumHeight(150)
        self.log_box.setFont(QFont("Consolas", 9))
        center_split.addWidget(self.log_box)
        center_split.setSizes([600, 140])
        root.addWidget(center_split)

        # 오른쪽: 실시간 플롯 패널
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setMinimumWidth(360)
        self.plot_container = QWidget()
        self.plot_layout = QVBoxLayout(self.plot_container)
        self.plot_layout.addStretch(1)
        scroll.setWidget(self.plot_container)
        root.addWidget(scroll)
        root.setSizes([280, 680, 420])

    # ---- 그래프/UI 동기화 ----
    def load_graph(self, graph: FlowGraph) -> None:
        self.graph = graph
        self.engine = FlowEngine(self.graph, plot_callback=self._on_plot_data, error_callback=self._on_flow_error)
        self._observed_keys.clear()
        self._selected_node_id = None
        self.rebuild_scene()

    def rebuild_scene(self) -> None:
        self.canvas.scene_obj.clear()
        self._node_items.clear()
        self._edge_items.clear()

        for node in self.graph.nodes.values():
            item = NodeItem(node, on_moved=self._on_node_moved, on_selected=self._on_node_selected)
            self.canvas.scene_obj.addItem(item)
            self._node_items[node.id] = item
            for p in node.outputs:
                if p != "record":
                    self._observed_keys.add(p)

        for edge in list(self.graph.edges):
            self._add_edge_item(edge)

        self._rebuild_plot_widgets()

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

    def _rebuild_plot_widgets(self) -> None:
        while self.plot_layout.count():
            child = self.plot_layout.takeAt(0)
            if child.widget():
                child.widget().deleteLater()
        self._plot_widgets.clear()
        for node in self.graph.nodes.values():
            if node.kind == "plot":
                pw = PlotDisplayWidget(node)
                self._plot_widgets[node.id] = pw
                self.plot_layout.addWidget(pw)
        self.plot_layout.addStretch(1)

    def _on_node_moved(self, ni: NodeItem) -> None:
        for ei in self._edge_items:
            if ei.edge.src_node == ni.node.id or ei.edge.dst_node == ni.node.id:
                ei.update_path()

    def _on_node_selected(self, node_id: str) -> None:
        self._selected_node_id = node_id
        self._rebuild_inspector(node_id)

    def _available_keys(self) -> list[str]:
        keys = set(self._observed_keys)
        for n in self.graph.nodes.values():
            for o in n.outputs:
                if o != "record":
                    keys.add(o)
        return sorted(keys) or ["freq_Hz", "Z", "Cp", "set_I_A", "meas_V", "meas_I_A", "P_W"]

    def _rebuild_inspector(self, node_id: str) -> None:
        while self.insp_layout.count():
            ch = self.insp_layout.takeAt(0)
            if ch.widget():
                ch.widget().deleteLater()
        node = self.graph.nodes.get(node_id)
        if node is None:
            return

        form = QWidget()
        fl = QFormLayout(form)
        title_ed = QLineEdit(node.title)
        title_ed.editingFinished.connect(lambda: (setattr(node, "title", title_ed.text()), self.rebuild_scene()))
        fl.addRow("제목:", title_ed)

        if node.kind == "source":
            rcb = QComboBox()
            rnames = [r["name"] for r in self.rec_reg.list()]
            rcb.addItems(rnames)
            cur = str(node.config.get("recipe") or "")
            if cur in rnames:
                rcb.setCurrentText(cur)
            fl.addRow("레시피:", rcb)

            params_ed = QPlainTextEdit(json.dumps(node.config.get("params") or {}, ensure_ascii=False, indent=2))
            params_ed.setMaximumHeight(130)
            fl.addRow("파라미터:", params_ed)

            def _apply_src() -> None:
                rname = rcb.currentText()
                node.config["recipe"] = rname
                try:
                    node.config["params"] = json.loads(params_ed.toPlainText() or "{}")
                except Exception as e:  # noqa: BLE001
                    QMessageBox.warning(self, "JSON 오류", str(e))
                    return
                rmeta = next((r for r in self.rec_reg.list() if r["name"] == rname), None)
                if rmeta:
                    ports = ["record"] + list(rmeta.get("output_ports") or [])
                    node.outputs = ports
                self.rebuild_scene()

            b_apply = QPushButton("적용 (포트 갱신)")
            b_apply.clicked.connect(_apply_src)
            fl.addRow(b_apply)

        elif node.kind == "math":
            expr_ed = QPlainTextEdit(str(node.config.get("expr") or "y = x"))
            expr_ed.setMaximumHeight(110)
            fl.addRow("수식:", expr_ed)
            win_sp = QSpinBox()
            win_sp.setRange(1, 200)
            win_sp.setValue(int(node.config.get("window") or 1))
            fl.addRow("이동평균:", win_sp)

            def _apply_math() -> None:
                txt = expr_ed.toPlainText()
                node.config["expr"] = txt
                node.config["window"] = int(win_sp.value())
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
                self.rebuild_scene()

            b_apply = QPushButton("수식 적용")
            b_apply.clicked.connect(_apply_math)
            fl.addRow(b_apply)

        elif node.kind == "plot":
            keys = self._available_keys()
            mcb = QComboBox()
            mcb.addItems(["2d", "waveform", "numeric"])
            mcb.setCurrentText(str(node.config.get("mode") or "2d"))
            fl.addRow("종류:", mcb)

            xcb = QComboBox()
            xcb.setEditable(True)
            xcb.addItems(keys)
            xcb.setCurrentText(str(node.config.get("x_key") or keys[0]))
            fl.addRow("X축:", xcb)

            ycb = QComboBox()
            ycb.setEditable(True)
            ycb.addItems(keys)
            ycb.setCurrentText(str(node.config.get("y_key") or (keys[1] if len(keys) > 1 else keys[0])))
            fl.addRow("Y축:", ycb)

            lx_chk = QCheckBox("Log X")
            lx_chk.setChecked(bool(node.config.get("log_x", False)))
            ly_chk = QCheckBox("Log Y")
            ly_chk.setChecked(bool(node.config.get("log_y", False)))
            hl = QHBoxLayout()
            hl.addWidget(lx_chk)
            hl.addWidget(ly_chk)
            fl.addRow("스케일:", hl)

            def _apply_plot() -> None:
                node.config["mode"] = mcb.currentText()
                node.config["x_key"] = xcb.currentText().strip()
                node.config["y_key"] = ycb.currentText().strip()
                node.config["log_x"] = lx_chk.isChecked()
                node.config["log_y"] = ly_chk.isChecked()
                self._rebuild_plot_widgets()

            b_apply = QPushButton("플롯 적용")
            b_apply.clicked.connect(_apply_plot)
            fl.addRow(b_apply)
            b_clr = QPushButton("데이터 지우기")
            b_clr.clicked.connect(lambda: self._plot_widgets[node.id].clear_data() if node.id in self._plot_widgets else None)
            fl.addRow(b_clr)

        elif node.kind == "sink":
            cnt = len(self.engine.sink_buffers.get(node.id) or [])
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
        if kind == "source":
            node = FlowNode(
                id=nid,
                kind="source",
                title=f"Source {idx}",
                x=60,
                y=60 + idx * 30,
                config={"recipe": "cf_sweep", "params": {}},
                outputs=["record", "freq_Hz", "Z", "phase_deg", "Cp"],
            )
        elif kind == "math":
            node = FlowNode(
                id=nid,
                kind="math",
                title=f"Math {idx}",
                x=320,
                y=60 + idx * 30,
                config={"expr": "y = Z", "out_name": "y", "window": 1},
                inputs=["in"],
                outputs=["record", "y"],
            )
        elif kind == "plot":
            node = FlowNode(
                id=nid,
                kind="plot",
                title=f"Plot {idx}",
                x=600,
                y=60 + idx * 30,
                config={"mode": "2d", "x_key": "freq_Hz", "y_key": "Z"},
                inputs=["in"],
            )
        else:
            node = FlowNode(id=nid, kind="sink", title=f"Origin Sink {idx}", x=600, y=60 + idx * 30, inputs=["in"])
        self.graph.add_node(node)
        self.rebuild_scene()

    def connect_ports(self, src_id: str, src_port: str, dst_id: str, dst_port: str) -> None:
        edge = self.graph.add_edge(src_id, src_port, dst_id, dst_port)
        self._add_edge_item(edge)

    def delete_selected(self) -> None:
        for item in list(self.canvas.scene_obj.selectedItems()):
            if isinstance(item, EdgeItem):
                self.graph.remove_edge(item.edge)
            elif isinstance(item, NodeItem):
                self.graph.remove_node(item.node.id)
        self.rebuild_scene()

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
                line = self._log_queue.get_nowait()
            except queue.Empty:
                break
            if line == "__RUN_DONE__":
                self._running = False
                self._abort_event = None
                self.btn_run.setEnabled(True)
                self.btn_stop.setEnabled(False)
            else:
                self.log_box.appendPlainText(line)

    def start_run(self) -> None:
        if self._running:
            return
        sources = [n for n in self.graph.nodes.values() if n.kind == "source"]
        if not sources:
            QMessageBox.information(self, "Source 없음", "실행할 Source 노드가 없습니다.")
            return
        for pw in self._plot_widgets.values():
            pw.clear_data()
        self.engine.clear_buffers()
        self._abort_event = threading.Event()
        self._running = True
        self.btn_run.setEnabled(False)
        self.btn_stop.setEnabled(True)
        self.log_box.appendPlainText(f"=== Studio 실행 시작 (sim={self.sim}) ===")

        def _worker() -> None:
            runner = RecipeRunner(
                self.drv_reg,
                self.store,
                self.limits,
                self.bench_path,
                log=lambda m: self._log_queue.put(str(m)),
            )
            mode = str(load_bench(self.bench_path).get("mode") or "auto")
            try:
                for src in sources:
                    if self._abort_event and self._abort_event.is_set():
                        break
                    rname = str(src.config.get("recipe") or "")
                    params = dict(src.config.get("params") or {})
                    recipe = self.rec_reg.create(rname)

                    def _emit(_topic: str, data: dict[str, Any], sid: str = src.id) -> None:
                        self.engine.push_source(sid, data)

                    rid, summary, status = runner.execute(
                        recipe=recipe,
                        raw_params=params,
                        mode=mode,
                        ack_warnings=False,
                        sim=self.sim,
                        recipe_registry=self.rec_reg,
                        abort_event=self._abort_event,
                        emit_callback=_emit,
                    )
                    self._log_queue.put(f"[{status.upper()}] {rname} ({rid}) -> {summary}")
            except RunAbortedError as e:
                self._log_queue.put(f"[ABORTED] {e}")
            except Exception as e:  # noqa: BLE001
                self._log_queue.put(f"[FAILED] {type(e).__name__}: {e}")
            finally:
                self._log_queue.put("__RUN_DONE__")

        threading.Thread(target=_worker, daemon=True).start()

    def stop_run(self) -> None:
        if self._abort_event is not None:
            self._abort_event.set()
            self._log_queue.put("!! 중단 요청됨 (abort_event) — safe_off 대기 !!")

    def trigger_estop(self) -> None:
        self.stop_run()
        self._log_queue.put("!! 비상 OFF (ESTOP) 실행 중 !!")

        def _worker() -> None:
            bm = BusManager()
            ok_all = True
            msgs: list[str] = []
            try:
                hits = scan_all_buses(self.drv_reg, sim=self.sim)
                for h in hits:
                    drv_name = h.get("driver")
                    roles = h.get("roles") or []
                    if not drv_name or not any(r in ("source_meter", "pulse_generator", "impedance_analyzer") for r in roles):
                        continue
                    d = self.drv_reg.open_driver(drv_name, h["address"], bm, sim=self.sim)
                    try:
                        ok = d.safe_off(reason="estop")
                        ok_all &= ok
                        msgs.append(f"{drv_name}@{h['address']}: {'OFF' if ok else 'FAIL'}")
                    finally:
                        d.close()
            finally:
                bm.close_all()
            self.store.log_audit(event_type="estop", operator="studio", target="all", new_obj={"ok": ok_all}, reason="Studio ESTOP")
            self._log_queue.put("ESTOP: " + (", ".join(msgs) if msgs else "대상 장비 없음"))

        threading.Thread(target=_worker, daemon=True).start()

    # ---- 저장 / 열기 / Origin 내보내기 ----
    def save_graph_dialog(self) -> None:
        path, _ = QFileDialog.getSaveFileName(self, "그래프 저장", "flow.json", "JSON (*.json)")
        if path:
            self.graph.save_json(path)
            self._log_queue.put(f"그래프 저장됨: {path}")

    def load_graph_dialog(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "그래프 열기", "", "JSON (*.json)")
        if path:
            self.load_graph(FlowGraph.load_json(path))
            self._log_queue.put(f"그래프 불러옴: {path}")

    def export_origin_dialog(self, sink_id: str | None = None, fmt: str | None = None) -> None:
        if sink_id is None:
            sinks = [n.id for n in self.graph.nodes.values() if n.kind == "sink"]
            if not sinks:
                QMessageBox.information(self, "Sink 없음", "Origin 내보내기 버퍼(Sink) 노드가 없습니다.")
                return
            sink_id = sinks[0]
        if not self.engine.sink_buffers.get(sink_id):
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
