import ctypes
import json
import math
import os
import sys
import time
import threading
from ctypes import wintypes as wt
from time import perf_counter

from PySide6.QtCore import Qt, QPoint, Signal, QObject
from PySide6.QtGui import QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import (
    QApplication, QWidget, QPushButton, QLabel, QLineEdit, QSpinBox,
    QVBoxLayout, QHBoxLayout, QListWidget, QMessageBox, QCheckBox,
    QGroupBox, QFileDialog, QScrollArea, QTabWidget
)
from pynput import keyboard

# pip install PySide6-Essentials pynput   (Windows only)

BASE_DIR = os.path.dirname(
    sys.executable if getattr(sys, "frozen", False) else os.path.abspath(__file__)
)
CHECKPOINT = os.path.join(BASE_DIR, "checkpoint.json")
LAYOUT = os.path.join(BASE_DIR, "layout.json")

RED = QColor(220, 40, 40, 180)
EXTRA = {"confirm": ("OK", QColor(40, 160, 60, 180)),
         "reset": ("R", QColor(220, 140, 20, 180)),
         "watch": ("W", QColor(40, 100, 220, 180))}
DEFAULT_SYMBOLS = list("1234567890")
EXTRA_POS = {"confirm": (420, 100), "reset": (420, 160), "watch": (420, 220)}

# ---------------- native layer ----------------
user32 = ctypes.WinDLL("user32")
gdi32 = ctypes.WinDLL("gdi32")
winmm = ctypes.WinDLL("winmm")

user32.SendInput.argtypes = (wt.UINT, ctypes.c_void_p, ctypes.c_int)
user32.SendInput.restype = wt.UINT
user32.GetCursorPos.argtypes = (ctypes.POINTER(wt.POINT),)
user32.GetWindowRect.argtypes = (wt.HWND, ctypes.POINTER(wt.RECT))
user32.GetDC.argtypes = (wt.HWND,)
user32.GetDC.restype = wt.HDC
user32.ReleaseDC.argtypes = (wt.HWND, wt.HDC)
gdi32.GetPixel.argtypes = (wt.HDC, ctypes.c_int, ctypes.c_int)
gdi32.GetPixel.restype = wt.DWORD

MOVE, LDOWN, LUP, ABS, VDESK = 0x0001, 0x0002, 0x0004, 0x8000, 0x4000
STOPPED, OK, HIT = 0, 1, 2


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wt.LONG), ("dy", wt.LONG), ("mouseData", wt.DWORD),
                ("dwFlags", wt.DWORD), ("time", wt.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class INPUT(ctypes.Structure):
    class _U(ctypes.Union):
        _fields_ = [("mi", MOUSEINPUT)]
    _anonymous_ = ("u",)
    _fields_ = [("type", wt.DWORD), ("u", _U)]


ISZ = ctypes.sizeof(INPUT)


class FailSafe(Exception):
    pass


def _norm(x, y):
    vx, vy = user32.GetSystemMetrics(76), user32.GetSystemMetrics(77)
    vw, vh = user32.GetSystemMetrics(78), user32.GetSystemMetrics(79)
    return -((-(x - vx) * 65536) // vw), -((-(y - vy) * 65536) // vh)


def move_bytes(x, y):
    nx, ny = _norm(x, y)
    i = INPUT()
    i.type = 0
    i.mi.dwFlags = MOVE | ABS | VDESK
    i.mi.dx, i.mi.dy = nx, ny
    return bytes(i)


def _flag_bytes(flag):
    i = INPUT()
    i.type = 0
    i.mi.dwFlags = flag
    return bytes(i)


DOWN_EV = _flag_bytes(LDOWN)
UP_EV = _flag_bytes(LUP)


def pixel(hdc, x, y):
    c = gdi32.GetPixel(hdc, x, y)
    return c & 255, (c >> 8) & 255, (c >> 16) & 255


def phys_rect(widget):
    r = wt.RECT()
    user32.GetWindowRect(int(widget.winId()), ctypes.byref(r))
    return r.left, r.top, r.right, r.bottom


def phys_center(widget):
    l, t, r, b = phys_rect(widget)
    return (l + r) // 2, (t + b) // 2


def wait(s):
    if s <= 0:
        return
    end = perf_counter() + s
    if s > 0.002:
        time.sleep(s - 0.002)
    while perf_counter() < end:
        pass


def code_index(seq, base):
    i = 0
    for x in seq:
        i = i * base + x
    return i


def fmt_eta(s):
    if s is None:
        return "—"
    s = int(s)
    d, s = divmod(s, 86400)
    h, s = divmod(s, 3600)
    m, s = divmod(s, 60)
    if d:
        return f"{d}d {h}h {m}m"
    if h:
        return f"{h}h {m}m {s}s"
    if m:
        return f"{m}m {s}s"
    return f"{s}s"


def save_checkpoint(symbols, length, index, custom_done):
    tmp = CHECKPOINT + ".tmp"
    with open(tmp, "w") as f:
        json.dump({"symbols": symbols, "length": length, "index": index,
                   "custom_done": custom_done}, f)
    os.replace(tmp, CHECKPOINT)


def load_checkpoint():
    try:
        with open(CHECKPOINT) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def clear_checkpoint():
    try:
        os.remove(CHECKPOINT)
    except OSError:
        pass


class WorkerSignals(QObject):
    progress = Signal(object, object, str, float)
    countdown = Signal(int)
    found = Signal(str)
    failed = Signal(str)
    finished = Signal()
    stopped = Signal()
    log = Signal(str)


class BruteWorker(threading.Thread):
    """Strict cycle per attempt: reset (N tries) -> combination -> confirm -> scan.
    A fixed step_delay is enforced between every stage; digit_delay between digits."""

    def __init__(self, cfg, signals):
        super().__init__(daemon=True)
        self.cfg = cfg
        self.signals = signals
        self.digit_delay = max(0.0, cfg["digit_delay_ms"] / 1000.0)
        self.step_delay = max(0.0, cfg["step_delay_ms"] / 1000.0)
        self.move_settle = max(0.0, cfg["move_settle_ms"] / 1000.0)
        self.press = max(0.0, cfg["press_ms"] / 1000.0)
        self.reset_retries = max(1, cfg["reset_retries"])
        self.debug_code = cfg.get("debug_code")
        self.stopping = False
        self.send = user32.SendInput
        self.pt = wt.POINT()
        self.hdc = None
        self.syms = cfg["symbols"]
        self.events = [cfg["coords"][s] for s in self.syms]  # index i = symbols[i]
        self.confirm_xy = cfg["confirm"]
        self.reset_xy = cfg["reset"]
        w = cfg["watch"]
        self.watch = w
        if w:
            self.wx, self.wy = w["xy"]
            self.base = tuple(w["baseline"])
            self.tol = w["tol"]
            self.settle = w["settle"] / 1000.0

    def stop(self):
        self.stopping = True

    def changed(self):
        c = pixel(self.hdc, self.wx, self.wy)
        b, t = self.base, self.tol
        return abs(c[0] - b[0]) > t or abs(c[1] - b[1]) > t or abs(c[2] - b[2]) > t

    def hit(self):
        wait(self.settle)
        if self.changed():
            wait(0.1)
            return self.changed()
        return False

    def glide_to(self, x, y):
        """Move the cursor to (x, y) in several eased steps instead of an instant jump."""
        user32.GetCursorPos(self.pt)
        x0, y0 = self.pt.x, self.pt.y
        dist = math.hypot(x - x0, y - y0)
        if dist < 2:
            self.send(1, move_bytes(x, y), ISZ)
            return
        steps = max(6, min(22, int(dist / 22)))
        dur = min(0.11, 0.02 + dist / 3500)
        step_wait = dur / steps
        for i in range(1, steps + 1):
            e = 1 - (1 - i / steps) ** 3  # ease-out cubic
            self.send(1, move_bytes(round(x0 + (x - x0) * e), round(y0 + (y - y0) * e)), ISZ)
            wait(step_wait)

    def click(self, xy, label=""):
        t = perf_counter()
        x, y = xy
        self.glide_to(x, y)
        wait(self.move_settle)
        self.send(1, DOWN_EV, ISZ)   # 1 WM_LBUTTONDOWN
        wait(self.press)
        self.send(1, UP_EV, ISZ)     # 1 WM_LBUTTONUP
        if self.debug_code:
            self.signals.log.emit(
                f"{label}: glide+settle {self.move_settle * 1000:.0f}ms, "
                f"1 down+1 up, total {(perf_counter() - t) * 1000:.0f}ms")

    def attempt(self, digits):
        user32.GetCursorPos(self.pt)
        if self.pt.x == 0 and self.pt.y == 0:
            raise FailSafe

        if self.reset_xy:
            for i in range(self.reset_retries):
                if self.stopping:
                    return STOPPED
                self.click(self.reset_xy, f"reset #{i + 1}")
                wait(self.step_delay)

        for x in digits:
            if self.stopping:
                return STOPPED
            self.click(self.events[x], f"digit {self.syms[x]}")
            wait(self.digit_delay)
        wait(self.step_delay)

        if self.confirm_xy:
            self.click(self.confirm_xy, "confirm")
            wait(self.step_delay)

        if self.watch and self.hit():
            return HIT

        wait(self.step_delay)
        return OK

    def run(self):
        winmm.timeBeginPeriod(1)
        try:
            self._run()
        except FailSafe:
            self.signals.stopped.emit()
        except Exception as e:
            self.signals.failed.emit(f"{type(e).__name__}: {e}")
        finally:
            winmm.timeEndPeriod(1)
            if self.hdc:
                user32.ReleaseDC(None, self.hdc)

    def _run(self):
        c = self.cfg
        n = c["digits"]
        base = len(self.syms)
        total = base ** n
        label = lambda seq: "".join(self.syms[x] for x in seq)

        if self.debug_code:
            if self.watch:
                self.hdc = user32.GetDC(None)
            self.signals.log.emit(f"--- test cycle: code {label(self.debug_code)} ---")
            res = self.attempt(self.debug_code)
            outcome = {STOPPED: "STOPPED", OK: "OK (no pixel change / no watch)", HIT: "HIT (pixel changed)"}[res]
            self.signals.log.emit(f"Result: {outcome}")
            self.signals.finished.emit()
            return

        for s in range(c["countdown"], 0, -1):
            self.signals.countdown.emit(s)
            for _ in range(10):
                if self.stopping:
                    self.signals.stopped.emit()
                    return
                time.sleep(0.1)
        if self.stopping:
            self.signals.stopped.emit()
            return

        if self.watch:
            self.hdc = user32.GetDC(None)

        emit = self.signals.progress.emit
        t0 = perf_counter()
        session = 0
        last_emit = last_save = 0.0
        skip = set()

        if not c["skip_custom"]:
            save_checkpoint(self.syms, n, 0, False)
            seen = set()
            for text, seq in c["custom"]:
                if seq in seen:
                    continue
                seen.add(seq)
                res = self.attempt(seq)
                if res == STOPPED:
                    self.signals.stopped.emit()
                    return
                session += 1
                now = perf_counter()
                if res == HIT or now - last_emit >= 0.25:
                    last_emit = now
                    emit(session, total, text, session / max(now - t0, 1e-9))
                if res == HIT:
                    self.signals.found.emit(text)
                    return
            skip = {code_index(s, base) for s in seen}

        idx = c["start_index"]
        r = idx
        d = []
        for _ in range(n):
            r, m = divmod(r, base)
            d.append(m)
        d.reverse()

        while idx < total:
            if idx not in skip:
                res = self.attempt(d)
                if res == STOPPED:
                    save_checkpoint(self.syms, n, idx, True)
                    self.signals.stopped.emit()
                    return
                session += 1
                now = perf_counter()
                code = label(d)
                if res == HIT:
                    save_checkpoint(self.syms, n, idx, True)
                    emit(idx + 1, total, code, session / max(now - t0, 1e-9))
                    self.signals.found.emit(code)
                    return
                if now - last_emit >= 0.25:
                    last_emit = now
                    emit(idx + 1, total, code, session / max(now - t0, 1e-9))
                if now - last_save >= 2.0:
                    last_save = now
                    save_checkpoint(self.syms, n, idx + 1, True)
            idx += 1
            i = n - 1
            while i >= 0:
                if d[i] < base - 1:
                    d[i] += 1
                    break
                d[i] = 0
                i -= 1

        clear_checkpoint()
        self.signals.finished.emit()


class Overlay(QWidget):
    def __init__(self, label, color=RED):
        super().__init__()
        self.label = str(label)
        self.color = color
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.resize(42, 42)
        self.drag_offset = QPoint()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setBrush(self.color)
        p.setPen(QPen(Qt.white, 2))
        p.drawEllipse(2, 2, 38, 38)
        p.setPen(Qt.white)
        p.setFont(QFont("Arial", 14 if len(self.label) == 1 else 11, QFont.Bold))
        p.drawText(self.rect(), Qt.AlignCenter, self.label)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()

    def mouseMoveEvent(self, event):
        if event.buttons() & Qt.LeftButton:
            self.move(event.globalPosition().toPoint() - self.drag_offset)


class MainWindow(QWidget):
    run_sig = Signal()
    stop_sig = Signal()

    def __init__(self):
        super().__init__()
        self.setWindowFlag(Qt.WindowStaysOnTopHint, True)
        self.setWindowTitle("Game Combination Mapper")
        self.overlays = {}
        self.worker = None
        self.baseline = None
        self.debug_mode = False
        self.signals = WorkerSignals()
        self.signals.progress.connect(self.on_progress)
        self.signals.countdown.connect(self.on_countdown)
        self.signals.found.connect(self.on_found)
        self.signals.failed.connect(self.on_failed)
        self.signals.finished.connect(self.on_finished)
        self.signals.stopped.connect(self.on_stopped)
        self.signals.log.connect(self.on_log)

        self.build_ui()
        if os.path.exists(LAYOUT):
            self.load_layout(quiet=True)

        self.run_sig.connect(self.start)
        self.stop_sig.connect(self.stop)
        self.hotkeys = keyboard.GlobalHotKeys({
            "<f6>": self.run_sig.emit,
            "<f7>": self.stop_sig.emit,
            "<f8>": lambda: os._exit(0),
        })
        self.hotkeys.start()

    def add_spin(self, layout, label, lo, hi, value):
        row = QHBoxLayout()
        row.addWidget(QLabel(label))
        box = QSpinBox()
        box.setRange(lo, hi)
        box.setValue(value)
        row.addWidget(box)
        layout.addLayout(row)
        return box

    def build_ui(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.tabs = QTabWidget()
        outer.addWidget(self.tabs)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOn)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        content = QWidget()
        scroll.setWidget(content)
        self.tabs.addTab(scroll, "Main")

        root = QVBoxLayout(content)
        root.setSpacing(6)
        root.setContentsMargins(8, 8, 8, 8)

        info = QLabel("Map the game's 0-9 buttons. Then set a code length and optional custom codes.")
        info.setWordWrap(True)
        root.addWidget(info)

        map_box = QGroupBox("Button mapping")
        map_layout = QVBoxLayout(map_box)
        row = QHBoxLayout()
        self.map_button = QPushButton("Show / reset overlays")
        self.map_button.clicked.connect(self.show_overlays)
        row.addWidget(self.map_button)
        self.hide_button = QPushButton("Hide overlays")
        self.hide_button.clicked.connect(self.hide_overlays)
        row.addWidget(self.hide_button)
        map_layout.addLayout(row)

        row2 = QHBoxLayout()
        save_btn = QPushButton("Save layout")
        save_btn.clicked.connect(self.save_layout)
        row2.addWidget(save_btn)
        load_btn = QPushButton("Load layout")
        load_btn.clicked.connect(lambda: self.load_layout())
        row2.addWidget(load_btn)
        map_layout.addLayout(row2)

        self.use_confirm = QCheckBox("Confirm button (OK dot)")
        self.use_reset = QCheckBox("Reset button before each attempt (R dot)")
        map_layout.addWidget(self.use_confirm)
        map_layout.addWidget(self.use_reset)
        self.use_adv = QCheckBox("Advanced (custom symbol set)")
        self.use_adv.toggled.connect(self.on_adv_toggled)
        map_layout.addWidget(self.use_adv)
        root.addWidget(map_box)

        det_box = QGroupBox("Success detection")
        det_layout = QVBoxLayout(det_box)
        self.use_watch = QCheckBox("Stop when watched pixel changes (W dot)")
        det_layout.addWidget(self.use_watch)
        base_row = QHBoxLayout()
        cap_btn = QPushButton("Capture baseline")
        cap_btn.clicked.connect(self.capture_baseline)
        base_row.addWidget(cap_btn)
        self.baseline_label = QLabel("Baseline: not set")
        base_row.addWidget(self.baseline_label)
        det_layout.addLayout(base_row)
        tol_row = QHBoxLayout()
        tol_row.addWidget(QLabel("Tolerance:"))
        self.tol = QSpinBox()
        self.tol.setRange(0, 255)
        self.tol.setValue(30)
        tol_row.addWidget(self.tol)
        tol_row.addWidget(QLabel("Settle (ms):"))
        self.settle = QSpinBox()
        self.settle.setRange(0, 5000)
        self.settle.setValue(30)
        tol_row.addWidget(self.settle)
        det_layout.addLayout(tol_row)
        root.addWidget(det_box)

        self.extra_boxes = {"confirm": self.use_confirm, "reset": self.use_reset, "watch": self.use_watch}
        for cb in self.extra_boxes.values():
            cb.toggled.connect(self.sync_extras)

        cfg = QGroupBox("Cycle settings (reset -> combo -> confirm -> scan)")
        cfg_layout = QVBoxLayout(cfg)
        length_row = QHBoxLayout()
        length_row.addWidget(QLabel("Combination length:"))
        self.length = QSpinBox()
        self.length.setRange(1, 9)
        self.length.setValue(8)
        self.length.valueChanged.connect(self.update_total)
        length_row.addWidget(self.length)
        cfg_layout.addLayout(length_row)

        self.digit_delay = self.add_spin(cfg_layout, "Delay between digits (ms):", 0, 60000, 100)
        self.step_delay = self.add_spin(cfg_layout, "Delay between stages (ms):", 0, 60000, 100)
        self.move_settle = self.add_spin(cfg_layout, "Move settle before click (ms):", 0, 1000, 50)
        self.press = self.add_spin(cfg_layout, "Click hold time (ms):", 0, 1000, 30)
        self.reset_retries = self.add_spin(cfg_layout, "Reset press attempts:", 1, 10, 1)
        self.countdown = self.add_spin(cfg_layout, "Start countdown (s):", 0, 60, 3)
        root.addWidget(cfg)

        custom_box = QGroupBox("Custom combinations (optional)")
        custom_layout = QVBoxLayout(custom_box)
        self.use_custom = QCheckBox("Test custom combinations first")
        self.use_custom.setChecked(True)
        custom_layout.addWidget(self.use_custom)
        add_row = QHBoxLayout()
        self.custom_input = QLineEdit()
        self.custom_input.setPlaceholderText("e.g. 12345678")
        add_row.addWidget(self.custom_input)
        add_btn = QPushButton("Add")
        add_btn.clicked.connect(self.add_code)
        add_row.addWidget(add_btn)
        import_btn = QPushButton("Import .txt")
        import_btn.clicked.connect(self.import_codes)
        add_row.addWidget(import_btn)
        custom_layout.addLayout(add_row)
        self.custom_list = QListWidget()
        self.custom_list.setMaximumHeight(90)
        custom_layout.addWidget(self.custom_list)
        remove_btn = QPushButton("Remove selected")
        remove_btn.clicked.connect(self.remove_code)
        custom_layout.addWidget(remove_btn)
        root.addWidget(custom_box)

        debug_box = QGroupBox("Debug — run one cycle")
        debug_layout = QVBoxLayout(debug_box)
        drow = QHBoxLayout()
        self.debug_input = QLineEdit()
        self.debug_input.setPlaceholderText("test code, e.g. 12345678")
        drow.addWidget(self.debug_input)
        debug_btn = QPushButton("Run test cycle")
        debug_btn.clicked.connect(self.run_debug)
        drow.addWidget(debug_btn)
        debug_layout.addLayout(drow)
        self.debug_log = QListWidget()
        self.debug_log.setMaximumHeight(70)
        debug_layout.addWidget(self.debug_log)
        root.addWidget(debug_box)

        stats = QGroupBox("Progress")
        stats_layout = QVBoxLayout(stats)
        self.progress_label = QLabel("Tested: 0")
        self.current_label = QLabel("Current: —")
        self.rate_label = QLabel("Speed: — | ETA: —")
        self.total_label = QLabel("Search space: —")
        for w in (self.progress_label, self.current_label, self.rate_label, self.total_label):
            stats_layout.addWidget(w)
        cp_row = QHBoxLayout()
        self.resume_box = QCheckBox("Resume from checkpoint")
        self.resume_box.setChecked(True)
        cp_row.addWidget(self.resume_box)
        clear_cp = QPushButton("Clear checkpoint")
        clear_cp.clicked.connect(self.clear_checkpoint_clicked)
        cp_row.addWidget(clear_cp)
        stats_layout.addLayout(cp_row)
        self.cp_label = QLabel("Checkpoint: none")
        stats_layout.addWidget(self.cp_label)
        root.addWidget(stats)

        controls = QHBoxLayout()
        self.start_btn = QPushButton("Run (F6)")
        self.start_btn.clicked.connect(self.start)
        controls.addWidget(self.start_btn)
        self.stop_btn = QPushButton("Stop (F7)")
        self.stop_btn.setEnabled(False)
        self.stop_btn.clicked.connect(self.stop)
        controls.addWidget(self.stop_btn)
        self.kill_btn = QPushButton("Kill (F8)")
        self.kill_btn.clicked.connect(lambda: os._exit(0))
        controls.addWidget(self.kill_btn)
        root.addWidget(QLabel("Hotkeys: F6 run | F7 stop | F8 kill"))
        root.addLayout(controls)

        # ---- Advanced tab (added to self.tabs only while the tickbox is on) ----
        self.adv_tab = QWidget()
        adv = QVBoxLayout(self.adv_tab)
        adv_info = QLabel("Symbol set. Search order = list order. One dot per symbol. "
                          "Emojis, symbols or multi-char tokens allowed (no spaces).")
        adv_info.setWordWrap(True)
        adv.addWidget(adv_info)
        srow = QHBoxLayout()
        self.sym_input = QLineEdit()
        self.sym_input.setPlaceholderText("symbol, e.g. A, #, ab")
        self.sym_input.returnPressed.connect(self.add_symbol)
        srow.addWidget(self.sym_input)
        b = QPushButton("Add")
        b.clicked.connect(self.add_symbol)
        srow.addWidget(b)
        b = QPushButton("Import .txt")
        b.clicked.connect(self.import_symbols)
        srow.addWidget(b)
        adv.addLayout(srow)
        self.sym_list = QListWidget()
        self.sym_list.setSelectionMode(QListWidget.ExtendedSelection)
        self.sym_list.addItems(DEFAULT_SYMBOLS)
        adv.addWidget(self.sym_list)
        srow2 = QHBoxLayout()
        b = QPushButton("Remove selected")
        b.clicked.connect(self.remove_symbol)
        srow2.addWidget(b)
        b = QPushButton("Reset to 1-9,0")
        b.clicked.connect(self.reset_symbols)
        srow2.addWidget(b)
        adv.addLayout(srow2)
        self.sym_count = QLabel(f"{len(DEFAULT_SYMBOLS)} symbols")
        adv.addWidget(self.sym_count)

        self.setMinimumWidth(480)
        self.resize(480, 640)
        self.update_total()
        self.refresh_checkpoint_label()

    # ---------------- symbol set ----------------
    def symbols(self):
        if self.use_adv.isChecked():
            return [self.sym_list.item(i).text() for i in range(self.sym_list.count())]
        return DEFAULT_SYMBOLS

    def on_adv_toggled(self, on):
        idx = self.tabs.indexOf(self.adv_tab)
        if on and idx < 0:
            self.tabs.addTab(self.adv_tab, "Advanced")
        elif not on and idx >= 0:
            self.tabs.removeTab(idx)
        self.symbols_changed()

    def symbols_changed(self):
        syms = self.symbols()
        self.sym_count.setText(f"{len(syms)} symbols")
        if self.overlays:
            for key in [k for k in self.overlays if k not in EXTRA and k not in syms]:
                self.overlays.pop(key).close()
            for s in syms:
                if s not in self.overlays:
                    self.make_overlay(s)
        self.update_total()

    def add_symbols(self, items):
        if self.worker:
            return 0
        have = {self.sym_list.item(i).text() for i in range(self.sym_list.count())}
        new = []
        for s in items:
            if s and s not in have and s not in EXTRA:
                have.add(s)
                new.append(s)
        self.sym_list.addItems(new)
        self.symbols_changed()
        return len(new)

    def add_symbol(self):
        s = self.sym_input.text().strip()
        if s and not any(ch.isspace() for ch in s):
            self.add_symbols([s])
            self.sym_input.clear()

    def import_symbols(self):
        path, _ = QFileDialog.getOpenFileName(self, "Import symbols", "", "Text files (*.txt)")
        if not path:
            return
        with open(path, encoding="utf-8-sig", errors="ignore") as f:
            tokens = f.read().split()
        added = self.add_symbols(tokens)
        QMessageBox.information(self, "Import", f"Added {added}. Skipped {len(tokens) - added}.")

    def remove_symbol(self):
        if self.worker:
            return
        for item in self.sym_list.selectedItems():
            self.sym_list.takeItem(self.sym_list.row(item))
        self.symbols_changed()

    def reset_symbols(self):
        if self.worker:
            return
        self.sym_list.clear()
        self.sym_list.addItems(DEFAULT_SYMBOLS)
        self.symbols_changed()

    def tokenize(self, code):
        """Split code into symbol indices (greedy longest match). None if invalid."""
        idx = {s: i for i, s in enumerate(self.symbols())}
        order = sorted(idx, key=len, reverse=True)
        out, p = [], 0
        while p < len(code):
            for s in order:
                if code.startswith(s, p):
                    out.append(idx[s])
                    p += len(s)
                    break
            else:
                return None
        return tuple(out)

    def default_pos(self, key):
        if key in EXTRA_POS:
            return EXTRA_POS[key]
        i = self.symbols().index(key)
        return 100 + (i % 5) * 60, 100 + (i // 5) * 60

    # ---------------- ui helpers ----------------
    def update_total(self):
        n = self.length.value()
        self.total_label.setText(f"Search space: {len(self.symbols()) ** n:,} unique codes")

    def refresh_checkpoint_label(self):
        cp = load_checkpoint()
        if cp:
            length = cp.get("length", 0)
            base = len(cp.get("symbols", range(9)))
            self.cp_label.setText(f"Checkpoint: {cp.get('index', 0):,} / {base ** length:,} (length {length})")
        else:
            self.cp_label.setText("Checkpoint: none")

    def clear_checkpoint_clicked(self):
        if self.worker:
            return
        clear_checkpoint()
        self.refresh_checkpoint_label()

    def update_baseline_label(self):
        self.baseline_label.setText(f"Baseline: {tuple(self.baseline)}" if self.baseline else "Baseline: not set")

    def required_keys(self):
        return self.symbols() + [k for k, cb in self.extra_boxes.items() if cb.isChecked()]

    def make_overlay(self, key, center=None):
        if key in self.overlays:
            self.overlays[key].close()
        label, color = EXTRA.get(key, (key, RED))
        ov = Overlay(label, color)
        ov.move(*(center or self.default_pos(key)))
        if center:
            ov.move(center[0] - 20, center[1] - 20)
        ov.show()
        self.overlays[key] = ov

    def show_overlays(self):
        self.hide_overlays()
        for key in self.required_keys():
            self.make_overlay(key)

    def hide_overlays(self):
        for ov in self.overlays.values():
            ov.close()
        self.overlays.clear()

    def set_overlays_visible(self, visible):
        for ov in self.overlays.values():
            ov.show() if visible else ov.hide()

    def sync_extras(self):
        for key, cb in self.extra_boxes.items():
            if cb.isChecked() and key not in self.overlays:
                self.make_overlay(key)
            elif not cb.isChecked() and key in self.overlays:
                self.overlays.pop(key).close()

    def get_coords(self):
        return {k: phys_center(ov) for k, ov in self.overlays.items()}

    def save_layout(self):
        if not self.overlays:
            QMessageBox.warning(self, "Nothing to save", "Show the overlays and position them first.")
            return
        pts = {k: [ov.geometry().center().x(), ov.geometry().center().y()] for k, ov in self.overlays.items()}
        data = {"points": pts, "advanced": self.use_adv.isChecked(),
                "symbols": [self.sym_list.item(i).text() for i in range(self.sym_list.count())]}
        if self.baseline:
            data["baseline"] = list(self.baseline)
        with open(LAYOUT, "w") as f:
            json.dump(data, f)

    def load_layout(self, quiet=False):
        try:
            with open(LAYOUT) as f:
                data = json.load(f)
        except (OSError, ValueError):
            if not quiet:
                QMessageBox.warning(self, "No layout", "No saved layout found.")
            return
        points = data.get("points", {})
        if data.get("symbols"):
            self.sym_list.clear()
            self.sym_list.addItems(data["symbols"])
        adv = bool(data.get("advanced"))
        self.use_adv.blockSignals(True)
        self.use_adv.setChecked(adv)
        self.use_adv.blockSignals(False)
        self.on_adv_toggled(adv)
        for key, cb in self.extra_boxes.items():
            cb.blockSignals(True)
            cb.setChecked(key in points)
            cb.blockSignals(False)
        self.hide_overlays()
        syms = self.symbols()
        for key, xy in points.items():
            if key in EXTRA or key in syms:
                self.make_overlay(key, tuple(xy))
        for key in self.required_keys():  # e.g. "0" missing from an older layout
            if key not in self.overlays:
                self.make_overlay(key)
        b = data.get("baseline")
        self.baseline = tuple(b) if b else None
        self.update_baseline_label()

    def capture_baseline(self):
        ov = self.overlays.get("watch")
        if not ov:
            QMessageBox.warning(self, "No watch dot", "Enable the watch toggle and place the W dot first.")
            return
        x, y = phys_center(ov)
        ov.hide()
        QApplication.processEvents()
        time.sleep(0.15)
        hdc = user32.GetDC(None)
        self.baseline = pixel(hdc, x, y)
        user32.ReleaseDC(None, hdc)
        ov.show()
        self.update_baseline_label()

    def add_code(self):
        code = self.custom_input.text().strip()
        if not code:
            return
        seq = self.tokenize(code)
        if seq is None:
            QMessageBox.warning(self, "Invalid code", "Use mapped symbols only.")
            return
        if len(seq) != self.length.value():
            QMessageBox.warning(self, "Invalid length", f"Code must be {self.length.value()} symbols.")
            return
        if self.custom_list.findItems(code, Qt.MatchExactly):
            return
        self.custom_list.addItem(code)
        self.custom_input.clear()

    def import_codes(self):
        path, _ = QFileDialog.getOpenFileName(self, "Import combinations", "", "Text files (*.txt)")
        if not path:
            return
        with open(path, encoding="utf-8-sig", errors="ignore") as f:
            text = f.read()
        if "," not in self.symbols():
            text = text.replace(",", " ")
        tokens = text.split()
        n = self.length.value()
        existing = {self.custom_list.item(i).text() for i in range(self.custom_list.count())}
        new, bad = [], 0
        for t in tokens:
            if t in existing:
                continue
            seq = self.tokenize(t)
            if seq is not None and len(seq) == n:
                existing.add(t)
                new.append(t)
            else:
                bad += 1
        self.custom_list.addItems(new)
        QMessageBox.information(self, "Import", f"Added {len(new)}. Skipped {bad} invalid.")

    def remove_code(self):
        for item in self.custom_list.selectedItems():
            self.custom_list.takeItem(self.custom_list.row(item))

    def on_log(self, msg):
        self.debug_log.addItem(msg)
        self.debug_log.scrollToBottom()

    def run_debug(self):
        if self.worker:
            return
        code = self.debug_input.text().strip()
        n = self.length.value()
        seq = self.tokenize(code)
        if seq is None or len(seq) != n:
            QMessageBox.warning(self, "Invalid test code", f"Enter {n} mapped symbols.")
            return
        missing = [k for k in self.required_keys() if k not in self.overlays]
        if missing:
            QMessageBox.warning(self, "Map buttons first", "Show overlays and position every dot.")
            return
        if self.use_watch.isChecked() and not self.baseline:
            QMessageBox.warning(self, "No baseline", "Click 'Capture baseline' first, or untick watch.")
            return

        syms = self.symbols()
        coords = self.get_coords()
        watch = None
        if self.use_watch.isChecked():
            watch = {"xy": coords["watch"], "baseline": self.baseline,
                     "tol": self.tol.value(), "settle": self.settle.value()}

        cfg = {
            "symbols": syms,
            "coords": {s: coords[s] for s in syms},
            "digits": n,
            "digit_delay_ms": self.digit_delay.value(),
            "move_settle_ms": self.move_settle.value(),
            "step_delay_ms": self.step_delay.value(),
            "press_ms": self.press.value(),
            "reset_retries": self.reset_retries.value(),
            "custom": [], "start_index": 0, "skip_custom": True,
            "confirm": coords["confirm"] if self.use_confirm.isChecked() else None,
            "reset": coords["reset"] if self.use_reset.isChecked() else None,
            "watch": watch,
            "countdown": 0,
            "debug_code": seq,
        }
        self.debug_log.clear()
        self.debug_mode = True
        self.set_overlays_visible(False)
        QApplication.processEvents()
        time.sleep(0.3)
        self.worker = BruteWorker(cfg, self.signals)
        self.worker.start()
        self.start_btn.setEnabled(False)
        self.stop_btn.setEnabled(True)

    def start(self):
        if self.worker:
            return
        missing = [k for k in self.required_keys() if k not in self.overlays]
        if missing:
            QMessageBox.warning(self, "Map buttons first", "Show overlays and position every dot.")
            return
        if self.use_watch.isChecked() and not self.baseline:
            QMessageBox.warning(self, "No baseline", "Click 'Capture baseline' first.")
            return

        syms = self.symbols()
        n = self.length.value()
        start_index, skip_custom = 0, False
        if self.resume_box.isChecked():
            cp = load_checkpoint()
            if cp:
                if cp.get("length") != n or cp.get("symbols") != syms:
                    QMessageBox.warning(self, "Checkpoint mismatch",
                                        "Checkpoint was saved for a different length or symbol set.")
                    return
                start_index = int(cp.get("index", 0))
                skip_custom = bool(cp.get("custom_done"))

        coords = self.get_coords()
        l, t, r, b = phys_rect(self)
        if any(l <= x <= r and t <= y <= b for x, y in coords.values()):
            QMessageBox.warning(self, "Window in the way", "Move this window off the game area first.")
            return

        custom = []
        if self.use_custom.isChecked():
            for i in range(self.custom_list.count()):
                text = self.custom_list.item(i).text()
                seq = self.tokenize(text)
                if seq is not None and len(seq) == n:
                    custom.append((text, seq))

        watch = None
        if self.use_watch.isChecked():
            watch = {"xy": coords["watch"], "baseline": self.baseline,
                     "tol": self.tol.value(), "settle": self.settle.value()}

        cfg = {
            "symbols": syms,
            "coords": {s: coords[s] for s in syms},
            "digits": n,
            "digit_delay_ms": self.digit_delay.value(),
            "move_settle_ms": self.move_settle.value(),
            "step_delay_ms": self.step_delay.value(),
            "press_ms": self.press.value(),
            "reset_retries": self.reset_retries.value(),
            "custom": custom,
            "start_index": start_index,
            "skip_custom": skip_custom,
            "confirm": coords["confirm"] if self.use_confirm.isChecked() else None,
            "reset": coords["reset"] if self.use_reset.isChecked() else None,
            "watch": watch,
            "countdown": self.countdown.value(),
        }

        self.set_overlays_visible(False)
        QApplication.processEvents()
        time.sleep(0.3)
        self.worker = BruteWorker(cfg, self.signals)
        self.worker.start()
        self.start_btn.setEnabled(False)
        self.stop_btn.setEnabled(True)

    def stop(self):
        if self.worker:
            self.worker.stop()
        self.stop_btn.setEnabled(False)

    def run_ended(self):
        self.worker = None
        self.start_btn.setEnabled(True)
        self.stop_btn.setEnabled(False)
        self.set_overlays_visible(True)
        self.refresh_checkpoint_label()

    def on_countdown(self, s):
        self.current_label.setText(f"Starting in {s}…")

    def on_progress(self, done, total, code, rate):
        self.progress_label.setText(f"Tested: {done:,} / {total:,} ({done / total * 100:.6f}%)")
        self.current_label.setText(f"Current: {code}")
        eta = (total - done) / rate if rate > 0 else None
        self.rate_label.setText(f"Speed: {rate:,.1f} codes/s | ETA: {fmt_eta(eta)}")

    def on_found(self, code):
        self.run_ended()
        self.current_label.setText(f"Current: {code}")
        self.raise_()
        self.activateWindow()
        if not self.debug_mode:
            QMessageBox.information(self, "Success detected", f"Watched pixel changed on code: {code}")
        self.debug_mode = False

    def on_failed(self, msg):
        self.run_ended()
        self.debug_mode = False
        QMessageBox.critical(self, "Worker error", msg)

    def on_finished(self):
        self.run_ended()
        if not self.debug_mode:
            QMessageBox.information(self, "Finished", "All configured combinations have been attempted.")
        self.debug_mode = False

    def on_stopped(self):
        self.run_ended()
        self.debug_mode = False

    def closeEvent(self, event):
        self.hotkeys.stop()
        if self.worker:
            self.worker.stop()
        self.hide_overlays()
        super().closeEvent(event)


if __name__ == "__main__":
    app = QApplication(sys.argv)
    window = MainWindow()
    window.show()
    sys.exit(app.exec())