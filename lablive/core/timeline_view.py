"""Read-only Studio browser for completed workflow traces."""
import json

from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QAbstractItemView, QComboBox, QDialog, QDialogButtonBox,
                               QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit,
                               QStyledItemDelegate, QTableView, QVBoxLayout)


KINDS = {"node": "노드", "group": "그룹", "analysis": "분석", "stream": "표본 수식",
         "branch": "판정", "bus": "버스", "poll": "Hold 감시", "preflight": "사전 검사",
         "shutdown": "장비 종료", "run": "회차 종료", "benchmark": "후처리 부하 비교"}
LABELS = {"completed": "완료", "failed": "실패", "aborted": "중단", "skipped": "건너뜀",
          "unverified": "종료 미확인", "CONDITION_MET": "조건 충족", "LIMIT_REACHED": "한도 도달",
          "CONTINUE": "반복 계속"}


def _valid_event(event):
    """Check fields used by the table and interval painter before Qt renders them."""
    if not isinstance(event, dict) or not all(isinstance(event.get(k), str) for k in ("kind", "key", "status")):
        return False
    owner = event.get("owner")
    if owner is not None and (not isinstance(owner, (list, tuple)) or len(owner) != 3):
        return False
    return (all(type(event.get(k)) is int for k in ("attempt", "queued_us", "start_us", "end_us"))
            and 0 <= event["queued_us"] <= event["start_us"] <= event["end_us"] < 2**63)


def subject(event):
    owner = event.get("owner")
    if owner:
        return f"{event['key']} · {owner[1]} #{owner[2]}"
    return event["key"] or "—"


class TimelineModel(QAbstractTableModel):
    headers = ("구분", "대상", "회", "대기 시작", "실행 시작", "종료", "구간", "결과", "상세")

    def __init__(self, parent):
        super().__init__(parent)
        self.events = []
        self.rows = []
        self.duration = 1

    def apply_filter(self, kind, text):
        self.beginResetModel()
        query = text.strip().casefold()
        self.rows = [e for e in self.events if (not kind or kind == e["kind"]
                     or kind == "overview" and (e["kind"] not in ("bus", "poll", "stream")
                                                or e["status"] != "completed"))
                     and (not query or query in subject(e).casefold()
                          or query in str(e.get("bus") or "").casefold()
                          or query in str(e.get("device") or "").casefold())]
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.headers)

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if role == Qt.DisplayRole and orientation == Qt.Horizontal:
            return self.headers[section]

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid() or role != Qt.DisplayRole:
            return None
        e = self.rows[index.row()]
        detail = (e.get("reason") or e.get("expression") or e.get("device")
                  or e.get("title") or e.get("mode") or "")
        return (KINDS.get(e["kind"], e["kind"]), subject(e), e["attempt"],
                *(f"{e[k] / 1000:.3f}" for k in ("queued_us", "start_us", "end_us")), "",
                LABELS.get(e["status"], e["status"]), detail)[index.column()]


class IntervalDelegate(QStyledItemDelegate):
    def paint(self, painter, option, index):
        super().paint(painter, option, index)
        model = index.model()
        event = model.rows[index.row()]
        rect = option.rect.adjusted(4, 0, -5, 0)
        left, start, end = [rect.left() + int(rect.width() * event[k] / model.duration)
                            for k in ("queued_us", "start_us", "end_us")]
        y = rect.center().y()
        painter.fillRect(left, y - 2, start - left, 4, QColor("#d89924"))
        color = "#cc5040" if event["status"] in ("aborted", "failed", "unverified") else "#248ab3"
        painter.fillRect(start, y - 5, max(2, end - start), 10, QColor(color))


class TimelineDialog(QDialog):
    def __init__(self, store, parent=None):
        super().__init__(parent)
        self.store = store
        self.setWindowTitle("실행 타임라인 · 읽기 전용")
        self.resize(1150, 650)
        layout = QVBoxLayout(self)
        self.runs = QComboBox()
        for r in store.workflow_runs():
            status = LABELS.get(r["status"], r["status"])
            self.runs.addItem(f"{r['started_at']}   {r['note']}   ·   {status}   ·   {r['id']}", r["id"])
        layout.addWidget(self.runs)
        self.info = QLabel()
        self.info.setTextFormat(Qt.PlainText)
        self.info.setWordWrap(True)
        layout.addWidget(self.info)
        filters = QHBoxLayout()
        self.kind = QComboBox()
        self.kind.addItem("실행 개요", "overview")
        self.kind.addItem("전체 구간", "")
        for key, title in KINDS.items():
            self.kind.addItem(title, key)
        self.search = QLineEdit()
        self.search.setPlaceholderText("노드 ID, 그룹 ID, 버스 또는 장비 검색")
        self.search.setClearButtonEnabled(True)
        filters.addWidget(self.kind)
        filters.addWidget(self.search)
        filters.addWidget(QLabel("경과 시간 (ms)    노랑  대기    파랑  실행    빨강  오류·중단"))
        layout.addLayout(filters)
        self.table = QTableView()
        self.model = TimelineModel(self)
        self.table.setModel(self.model)
        self.table.setItemDelegateForColumn(6, IntervalDelegate(self.table))
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().hide()
        for col, width in enumerate((80, 175, 50, 95, 95, 95, 205, 92, 170)):
            self.table.setColumnWidth(col, width)
        self.table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.table, 1)
        self.detail = QPlainTextEdit()
        self.detail.setReadOnly(True)
        self.detail.setMaximumHeight(110)
        layout.addWidget(self.detail)
        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        buttons.button(QDialogButtonBox.Close).setText("닫기")
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.table.selectionModel().currentRowChanged.connect(self.show_detail)
        self.runs.currentIndexChanged.connect(self.load_run)
        self.kind.currentIndexChanged.connect(self.filter_events)
        self.search.textChanged.connect(self.filter_events)
        self.load_run()

    def load_run(self):
        rid = self.runs.currentData()
        try:
            trace = self.store.get_timeline(rid) if rid else None
            events = trace["events"] if trace is not None else []
            if not isinstance(events, list) or not all(_valid_event(e) for e in events):
                raise ValueError("invalid timeline events")
        except (ValueError, TypeError, KeyError, RecursionError):
            self.model.events = []
            self.filter_events()
            self.info.setText("타임라인 기록이 손상되어 표시할 수 없습니다.")
            return
        self.model.events = events
        self.model.duration = max(1, max((e["end_us"] for e in events), default=0))
        if events:
            last = next((e for e in events if e["kind"] == "run"), None)
            info = f"{trace.get('origin', '')}  ·  {self.model.duration / 1000:.3f} ms  ·  "
            if last is None:
                info += "회차 종료 기록 누락"
            else:
                info += (f"{LABELS.get(last['status'], last['status'])}  "
                         f"{last.get('code', '')}  {last.get('reason', '')}")
            if trace.get("dropped"):
                info += f"  ·  상세 기록 {trace['dropped']}건 생략"
            self.info.setText(info)
        else:
            self.info.setText("저장된 타임라인이 없습니다." if rid else "Studio 실행 기록이 없습니다.")
        self.filter_events()

    def filter_events(self):
        self.detail.clear()
        self.model.apply_filter(self.kind.currentData(), self.search.text())
        if self.model.rows:
            self.table.selectRow(0)

    def show_detail(self, index):
        if index.isValid():
            event = self.model.rows[index.row()]
            wait = event["start_us"] - event["queued_us"]
            elapsed = event["end_us"] - event["start_us"]
            fields = {"group": "그룹", "title": "이름", "mode": "모드", "device": "장비",
                      "bus": "버스", "period_us": "폴링 주기 (µs)", "sample_us": "표본 수신 (µs)",
                      "scheduled_us": "예약 (µs)", "queued_us": "큐 등록 (µs)",
                      "slots": "예정 표본 수", "blocks": "RMS 계산 횟수", "sensors": "센서별 버스",
                      "sent_us": "작업 호출 (µs)", "response_us": "응답 반환 (µs)",
                      "processed_us": "호출자 수신 (µs)",
                      "priority": "버스 우선순위", "loop_vars": "반복 변수", "expression": "조건",
                      "code": "코드", "reason": "사유", "group_path": "경로", "shutdown": "종료 확인"}
            lines = [f"{subject(event)}    대기 {wait / 1000:.3f} ms    실행 {elapsed / 1000:.3f} ms"]
            for key, title in fields.items():
                if key == "queued_us" and event["kind"] != "bus":
                    continue
                value = event.get(key)
                if value or value == 0:
                    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
                    lines.append(f"{title}  {text}")
            self.detail.setPlainText("\n".join(lines))
