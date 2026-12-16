"""
ui_stark.py — the unified Stark HUD widgets.

Everything here paints itself with QPainter and depends on NOTHING inside
ui.py. That is deliberate: ui.py is 7,500 lines and one import cycle or one
renamed attribute there would take the whole window down. These widgets take
plain numbers through setters, and ui.py mounts them inside a try/except, so a
failure anywhere in this file costs the panel it lives in and nothing else.

WHAT IS IN HERE

    StarkPanel       the angled-corner frame every panel uses
    GaugeRow         three radial gauges — CPU, GPU, MEM
    Heartbeat        the response-time trace
    Donut            where the tool time went
    Globe            the network sphere with live nodes
    SegMeters        segmented machine meters
    ScreenTaskStrip  what the agent is doing on screen, and the STOP button
    paint_reactor()  the tick ring and triangle core, for HudCanvas

COLOURS

    Read live from ui.C on every paint, through _c(). The settings wheel
    re-derives that palette at runtime, so reading it once at import would
    freeze these widgets on the old colour while the rest of the window
    changed. The fallbacks are the shipped palette, so this file also renders
    correctly on its own.
"""
from __future__ import annotations

import math

from PyQt6.QtCore import QPointF, QRectF, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen, QPolygonF
from PyQt6.QtWidgets import (
    QHBoxLayout, QLabel, QPushButton, QSizePolicy, QWidget,
)

# ── palette, read live ───────────────────────────────────────────────────────
_FALLBACK = {
    "BG": "#140608", "PANEL": "#22090C", "PANEL2": "#2E0E10",
    "BORDER": "#4A1712", "BORDER_A": "#7A2C16", "BORDER_B": "#A3401C",
    "PRI": "#FF7A1A", "PRI_DIM": "#A3401C", "PRI_GHO": "#3D1510",
    "ACC": "#FFC24B", "ACC2": "#FFE08A", "GREEN": "#4FD39B",
    "RED": "#FF4D4D", "MUTED_C": "#F0556E",
    "TEXT": "#F3CFB3", "TEXT_DIM": "#A8705A", "TEXT_MED": "#D9A487",
    "WHITE": "#FFF1E3", "DARK": "#1C0709", "BAR_BG": "#3D1510",
}


def _c(name: str, alpha: int = 255) -> QColor:
    """One palette colour, as ui.C has it right now."""
    value = _FALLBACK.get(name, "#FF7A1A")
    try:
        import ui
        value = getattr(ui.C, name, value)
    except Exception:
        pass
    colour = QColor(value)
    colour.setAlpha(alpha)
    return colour


def _mono(size: int, bold: bool = False) -> QFont:
    font = QFont("Baloo Chettan 2", size)
    font.setBold(bold)
    return font


_DISPLAY_CACHE: list = []


def _display(size: int, bold: bool = True) -> QFont:
    """The wide technical face the reference plates use for headings.

    Orbitron if the machine has it, then Bahnschrift (shipped with Windows 10
    and 11 and the closest stock match), then Segoe UI, then whatever the
    system offers. Nothing is downloaded: a font fetched at runtime is a
    network dependency in a HUD that has to draw before the network exists.
    The answer is cached because exactMatch() is a database lookup and this is
    called on every paint.
    """
    if not _DISPLAY_CACHE:
        for name in ("Baloo Chettan 2", "Bahnschrift SemiCondensed", "Bahnschrift",
                     "Segoe UI Semibold", "Segoe UI", "DejaVu Sans"):
            probe = QFont(name, 10)
            if probe.exactMatch():
                _DISPLAY_CACHE.append(name)
                break
        else:
            _DISPLAY_CACHE.append("")
    family = _DISPLAY_CACHE[0]
    font = QFont(family, size) if family else QFont()
    if not family:
        font.setPointSize(size)
    font.setBold(bold)
    # The plates' lettering is widely tracked; Qt spaces it per character.
    font.setLetterSpacing(QFont.SpacingType.PercentageSpacing, 102)
    return font


# ── the frame every panel shares ─────────────────────────────────────────────
class StarkPanel(QWidget):
    """A panel with the reference plates' cut corner. Subclasses paint inside
    _body(); the frame and the heading are handled here, once."""

    HEADING = ""
    CUT = 11

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, False)

    def _frame(self, p: QPainter) -> QRectF:
        """Draw the frame and heading; return the rectangle left for content."""
        try:
            import ui_chathan
            return ui_chathan.paint_glass(p, QRectF(0, 0, self.width(), self.height()),
                                          14.0, self.HEADING)
        except Exception:
            pass
        w, h = float(self.width()), float(self.height())
        cut = float(self.CUT)

        path = QPainterPath()
        path.moveTo(0.5, 0.5)
        path.lineTo(w - 0.5, 0.5)
        path.lineTo(w - 0.5, h - cut)
        path.lineTo(w - cut, h - 0.5)
        path.lineTo(0.5, h - 0.5)
        path.closeSubpath()

        p.fillPath(path, _c("PANEL", 184))
        p.setPen(QPen(_c("BORDER"), 1))
        p.drawPath(path)

        top = 4.0
        if self.HEADING:
            p.setPen(QPen(_c("TEXT_DIM"), 1))
            p.setFont(_mono(7, True))
            p.drawText(QRectF(8, 4, w - 16, 12),
                       int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                       self.HEADING)
            top = 19.0
        return QRectF(7, top, max(1.0, w - 14), max(1.0, h - top - 7))

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        try:
            self._body(p, self._frame(p))
        except Exception:
            pass          # a panel that cannot draw must not take the window down
        finally:
            p.end()

    def _body(self, p: QPainter, area: QRectF) -> None:
        return


# ── three radial gauges ──────────────────────────────────────────────────────
class GaugeRow(StarkPanel):
    HEADING = "SYSTEM LOAD"

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(96)
        self._values = {"CPU": 0.0, "GPU": 0.0, "MEM": 0.0}
        self._shown = {"CPU": 0.0, "GPU": 0.0, "MEM": 0.0}

    def set_values(self, cpu: float, gpu: float, mem: float) -> None:
        self._values = {"CPU": float(cpu), "GPU": float(gpu), "MEM": float(mem)}
        self.update()

    def _body(self, p: QPainter, area: QRectF) -> None:
        names = ("CPU", "GPU", "MEM")
        inks = (_c("PRI"), _c("PRI_DIM"), _c("GREEN"))
        slot = area.width() / 3.0
        radius = min(slot * 0.33, area.height() * 0.33)

        for i, name in enumerate(names):
            # Ease towards the reading, so a gauge sweeps rather than jumps.
            self._shown[name] += (self._values[name] - self._shown[name]) * 0.22
            value = max(0.0, min(100.0, self._shown[name]))
            cx = area.left() + slot * (i + 0.5)
            cy = area.top() + area.height() * 0.42
            box = QRectF(cx - radius, cy - radius, radius * 2, radius * 2)

            p.setPen(QPen(_c("BAR_BG"), 4))
            p.drawArc(box, 0, 360 * 16)

            p.setPen(QPen(inks[i], 4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawArc(box, 90 * 16, -int(360 * 16 * value / 100.0))

            p.setPen(QPen(_c("WHITE"), 1))
            p.setFont(_mono(8, True))
            p.drawText(box, int(Qt.AlignmentFlag.AlignCenter), f"{int(round(value))}")

            p.setPen(QPen(_c("TEXT_DIM"), 1))
            p.setFont(_mono(7))
            p.drawText(QRectF(cx - slot / 2, area.bottom() - 13, slot, 12),
                       int(Qt.AlignmentFlag.AlignCenter), name)


# ── the response-time trace ──────────────────────────────────────────────────
class Heartbeat(StarkPanel):
    HEADING = "RESPONSE MS"
    _KEEP = 56

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(58)
        self._samples: list[float] = []
        self._last = 0.0

    def push(self, milliseconds: float) -> None:
        """One measured round trip. Keeps the last 56."""
        try:
            value = max(0.0, float(milliseconds))
        except Exception:
            return
        self._last = value
        self._samples.append(value)
        del self._samples[:-self._KEEP]
        self.update()

    def _body(self, p: QPainter, area: QRectF) -> None:
        p.setPen(QPen(_c("PRI"), 1))
        p.setFont(_mono(7, True))
        p.drawText(area, int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignTop),
                   f"{int(self._last)}" if self._last else "--")

        if len(self._samples) < 2:
            p.setPen(QPen(_c("BORDER_A"), 1))
            p.drawLine(QPointF(area.left(), area.center().y()),
                       QPointF(area.right(), area.center().y()))
            return

        top = area.top() + 2
        height = max(6.0, area.height() - 6)
        ceiling = max(220.0, max(self._samples))
        step = area.width() / float(len(self._samples) - 1)

        path = QPainterPath()
        for i, sample in enumerate(self._samples):
            x = area.left() + step * i
            y = top + height - (min(sample, ceiling) / ceiling) * height
            path.moveTo(x, y) if i == 0 else path.lineTo(x, y)

        p.setPen(QPen(_c("PRI"), 1.4))
        p.drawPath(path)


# ── where the tool time went ─────────────────────────────────────────────────
class Donut(StarkPanel):
    HEADING = "TOOL TIME"

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(104)
        self._slices: list[tuple[str, float]] = []

    def set_slices(self, slices) -> None:
        """[(name, seconds), ...] — any length; the top four are drawn and the
        rest are folded into OTHER, because five labels do not fit and a legend
        nobody can read is worse than one honest bucket."""
        try:
            rows = sorted(((str(n), float(v)) for n, v in slices if float(v) > 0),
                          key=lambda r: -r[1])
        except Exception:
            return
        if len(rows) > 4:
            rest = sum(v for _, v in rows[3:])
            rows = rows[:3] + [("OTHER", rest)]
        self._slices = rows
        self.update()

    def _body(self, p: QPainter, area: QRectF) -> None:
        if not self._slices:
            p.setPen(QPen(_c("TEXT_DIM"), 1))
            p.setFont(_mono(7))
            p.drawText(area, int(Qt.AlignmentFlag.AlignCenter), "no tool runs yet")
            return

        total = sum(v for _, v in self._slices) or 1.0
        inks = (_c("PRI"), _c("PRI_DIM"), _c("GREEN"), _c("BORDER_B"))

        radius = min(area.height() * 0.46, area.width() * 0.26)
        cx = area.left() + radius + 4
        cy = area.center().y()
        box = QRectF(cx - radius, cy - radius, radius * 2, radius * 2)

        start = 90 * 16
        for i, (_, value) in enumerate(self._slices):
            span = -int(360 * 16 * value / total)
            p.setPen(QPen(inks[i % len(inks)], max(5.0, radius * 0.38)))
            p.drawArc(box, start, span)
            start += span

        left = cx + radius + 10
        row_h = min(14.0, area.height() / max(1, len(self._slices)))
        for i, (name, value) in enumerate(self._slices):
            y = area.top() + 2 + row_h * i
            p.fillRect(QRectF(left, y + row_h / 2 - 3, 6, 6), inks[i % len(inks)])
            p.setPen(QPen(_c("TEXT_MED"), 1))
            p.setFont(_mono(7))
            p.drawText(QRectF(left + 11, y, area.right() - left - 11, row_h),
                       int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                       f"{name[:9]}  {round(100 * value / total)}%")


# ── the network sphere ───────────────────────────────────────────────────────
class Globe(StarkPanel):
    HEADING = "NETWORK"

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(124)
        self._label = ""
        self._phase = 0.0
        self._nodes = [(0.62, 0.30), (0.26, 0.44), (0.74, 0.68), (0.38, 0.76)]

    def set_label(self, text: str) -> None:
        self._label = str(text or "")
        self.update()

    def tick(self) -> None:
        """Advance the sweep. Call from the window's existing animation timer —
        this widget deliberately starts no timer of its own."""
        self._phase = (self._phase + 0.035) % (math.pi * 2)
        self.update()

    def _body(self, p: QPainter, area: QRectF) -> None:
        if self._label:
            p.setPen(QPen(_c("GREEN"), 1))
            p.setFont(_mono(7))
            p.drawText(area, int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignTop),
                       self._label[:22])

        radius = min(area.width() * 0.33, area.height() * 0.42)
        cx, cy = area.center().x(), area.center().y() + 4

        p.setPen(QPen(_c("BORDER_B"), 1))
        p.drawEllipse(QPointF(cx, cy), radius, radius)

        p.setPen(QPen(_c("BORDER"), 1))
        for factor in (0.34, 0.68):
            p.drawEllipse(QPointF(cx, cy), radius, radius * factor)
            p.drawEllipse(QPointF(cx, cy), radius * factor, radius)
        p.drawLine(QPointF(cx - radius, cy), QPointF(cx + radius, cy))
        p.drawLine(QPointF(cx, cy - radius), QPointF(cx, cy + radius))

        # the sweep
        p.setPen(QPen(_c("PRI", 150), 1.4))
        p.drawLine(QPointF(cx, cy),
                   QPointF(cx + radius * math.cos(self._phase),
                           cy + radius * math.sin(self._phase)))

        for i, (fx, fy) in enumerate(self._nodes):
            nx = cx + (fx - 0.5) * radius * 1.9
            ny = cy + (fy - 0.5) * radius * 1.9
            p.setPen(QPen(_c("PRI", 110), 1))
            p.drawLine(QPointF(cx, cy), QPointF(nx, ny))
            ink = _c("GREEN") if i == 2 else _c("PRI")
            p.setBrush(ink)
            p.setPen(Qt.PenStyle.NoPen)
            p.drawEllipse(QPointF(nx, ny), 2.6, 2.6)

        p.setBrush(_c("WHITE"))
        p.drawEllipse(QPointF(cx, cy), 3.4, 3.4)
        p.setBrush(Qt.BrushStyle.NoBrush)


# ── segmented machine meters ─────────────────────────────────────────────────
class SegMeters(StarkPanel):
    HEADING = "MACHINE"
    CELLS = 24

    def __init__(self, parent=None):
        super().__init__(parent)
        self._rows: list[tuple[str, str, float, str]] = []
        self.setFixedHeight(28 + 18 * 4)

    def set_rows(self, rows) -> None:
        """[(name, reading, percent, palette_colour_name), ...]"""
        try:
            self._rows = [(str(n), str(r), max(0.0, min(100.0, float(pc))), str(ink))
                          for n, r, pc, ink in rows][:4]
        except Exception:
            return
        self.setFixedHeight(28 + 18 * max(1, len(self._rows)))
        self.update()

    def _body(self, p: QPainter, area: QRectF) -> None:
        if not self._rows:
            return
        for i, (name, reading, percent, ink_name) in enumerate(self._rows):
            y = area.top() + 18 * i
            p.setPen(QPen(_c("TEXT_MED"), 1))
            p.setFont(_mono(7))
            p.drawText(QRectF(area.left(), y, 40, 10),
                       int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter), name)
            p.setPen(QPen(_c("WHITE"), 1))
            p.drawText(QRectF(area.right() - 62, y, 62, 10),
                       int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter), reading)

            lit = int(round(self.CELLS * percent / 100.0))
            cell_w = (area.width() - 3 * (self.CELLS - 1)) / self.CELLS
            if cell_w < 1.0:
                cell_w, gap = area.width() / self.CELLS, 0.0
            else:
                gap = 3.0
            ink = _c(ink_name)
            for cell in range(self.CELLS):
                x = area.left() + (cell_w + gap) * cell
                p.fillRect(QRectF(x, y + 11, cell_w, 5),
                           ink if cell < lit else _c("BAR_BG"))


# ── what the agent is doing on screen ────────────────────────────────────────
class ScreenTaskStrip(QWidget):
    """The strip under the HUD: the running screen task, the step it is on, the
    last few steps, and a STOP button that is always reachable.

    Hidden until a task starts, so the window looks no different when nothing
    is running.
    """

    stop_clicked = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(54)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._steps: list[tuple[str, str]] = []
        self._task = ""
        self._step_no = 0
        self._max_steps = 0
        self._active = False

        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 6, 10, 6)
        lay.setSpacing(8)

        self._tag = QLabel("SCREEN TASK")
        self._tag.setFont(_mono(7, True))
        self._tag.setStyleSheet(f"color: {_c('PRI').name()}; background: transparent;")
        lay.addWidget(self._tag)

        self._title = QLabel("")
        self._title.setFont(_mono(8))
        self._title.setStyleSheet(f"color: {_c('WHITE').name()}; background: transparent;")
        lay.addWidget(self._title, stretch=1)

        self._count = QLabel("")
        self._count.setFont(_mono(7))
        self._count.setStyleSheet(f"color: {_c('TEXT_MED').name()}; background: transparent;")
        lay.addWidget(self._count)

        self._stop = QPushButton("STOP")
        self._stop.setFont(_mono(7, True))
        self._stop.setCursor(Qt.CursorShape.PointingHandCursor)
        self._stop.setFixedSize(58, 24)
        self._stop.setStyleSheet(
            "QPushButton { color: #F0B4B4; background: rgba(62,18,18,0.75);"
            " border: 1px solid #7E3B3B; }"
            "QPushButton:hover { color: #FFD9D9; border-color: #B35555; }")
        self._stop.clicked.connect(self.stop_clicked.emit)
        lay.addWidget(self._stop)

        self.hide()

    # -- called from the UI thread only --
    def begin(self, task: str, max_steps: int = 0) -> None:
        self._task = str(task or "")
        self._steps = []
        self._step_no = 0
        self._max_steps = int(max_steps or 0)
        self._active = True
        self._title.setText(self._task[:96])
        self._count.setText("")
        self.show()
        self.update()

    def step(self, number: int, text: str, kind: str = "now") -> None:
        self._step_no = int(number or 0)
        self._steps.append((str(kind), str(text or "")))
        del self._steps[:-4]
        self._count.setText(
            f"STEP {self._step_no}/{self._max_steps}" if self._max_steps
            else f"STEP {self._step_no}")
        self.update()

    def finish(self, summary: str = "") -> None:
        self._active = False
        if summary:
            self._title.setText(summary[:96])
        self._count.setText("DONE")
        self.update()

    def dismiss(self) -> None:
        self._active = False
        self.hide()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        try:
            w, h = float(self.width()), float(self.height())
            p.fillRect(QRectF(0, 0, w, h), _c("PANEL2", 220))
            edge = _c("PRI") if self._active else _c("BORDER")
            p.setPen(QPen(edge, 1))
            p.drawLine(QPointF(0, 0.5), QPointF(w, 0.5))
            p.drawLine(QPointF(0, h - 0.5), QPointF(w, h - 0.5))

            if self._steps:
                p.setFont(_mono(7))
                p.setPen(QPen(_c("TEXT_DIM"), 1))
                p.drawText(QRectF(84, h - 17, w - 170, 13),
                           int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                           "  ·  ".join(text[:34] for _, text in self._steps[-2:]))
        except Exception:
            pass
        finally:
            p.end()


# ── the reactor, for HudCanvas ───────────────────────────────────────────────
def paint_reactor(p: QPainter, cx: float, cy: float, radius: float,
                  phase: float = 0.0, main: QColor = None,
                  level: float = 0.0) -> None:
    """The tick ring and triangle core, drawn into an existing painter.

    cx, cy, radius are the centre and outer radius. `phase` turns the segmented
    ring, `level` (0.0-1.0) swells the core with the microphone. Nothing here
    reads widget state, so HudCanvas can call it from inside its own paint pass
    without this file knowing anything about HudCanvas.
    """
    ink = main or _c("PRI")

    # 60 ticks, every fifth one long — the reference plate's outer scale.
    p.save()
    for i in range(60):
        angle = math.radians(i * 6 + phase * 12.0)
        major = (i % 5 == 0)
        inner = radius * (0.90 if major else 0.945)
        p.setPen(QPen(ink if major else _c("BORDER_A"), 2 if major else 1))
        p.drawLine(QPointF(cx + inner * math.cos(angle), cy + inner * math.sin(angle)),
                   QPointF(cx + radius * math.cos(angle), cy + radius * math.sin(angle)))
    p.restore()

    def ring(factor: float, pen: QPen) -> None:
        r = radius * factor
        p.setPen(pen)
        p.drawEllipse(QPointF(cx, cy), r, r)

    ring(0.86, QPen(_c("BORDER"), 1))

    # the broken ring, turning
    p.setPen(QPen(ink, 1.4, Qt.PenStyle.DashLine))
    p.drawEllipse(QPointF(cx, cy), radius * 0.78, radius * 0.78)
    p.setPen(QPen(Qt.PenStyle.NoPen))

    # the thick arc segment
    arc_r = radius * 0.69
    box = QRectF(cx - arc_r, cy - arc_r, arc_r * 2, arc_r * 2)
    p.setPen(QPen(_c("PRI_DIM"), max(3.0, radius * 0.045),
                  Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    p.drawArc(box, int((-phase * 40 - 62) * 16), 170 * 16)

    ring(0.60, QPen(_c("BORDER"), 1))
    p.setPen(QPen(ink, 2.2, Qt.PenStyle.DotLine))
    p.drawEllipse(QPointF(cx, cy), radius * 0.53, radius * 0.53)

    ring(0.44, QPen(ink, 1.8))

    # the core disc
    p.setBrush(_c("PANEL2"))
    p.setPen(QPen(_c("BORDER_B"), 1))
    p.drawEllipse(QPointF(cx, cy), radius * 0.37, radius * 0.37)

    # the triangle, Mark L's core
    swell = 1.0 + 0.06 * max(0.0, min(1.0, level))
    tri = radius * 0.30 * swell
    poly = QPolygonF([
        QPointF(cx, cy - tri),
        QPointF(cx + tri * 0.87, cy + tri * 0.5),
        QPointF(cx - tri * 0.87, cy + tri * 0.5),
    ])
    p.setBrush(QColor(ink.red(), ink.green(), ink.blue(), 64))
    p.setPen(QPen(ink, max(2.0, radius * 0.022), Qt.PenStyle.SolidLine,
                  Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    p.drawPolygon(poly)

    p.setBrush(ink)
    p.setPen(Qt.PenStyle.NoPen)
    p.drawEllipse(QPointF(cx, cy), radius * 0.075 * swell, radius * 0.075 * swell)
    p.setBrush(Qt.BrushStyle.NoBrush)


# ── the window frame ─────────────────────────────────────────────────────────
class FrameOverlay(QWidget):
    """The reference plates' border: corner brackets, hairline rules and edge
    tick scales, drawn OVER everything.

    A transparent child of the central widget rather than a stylesheet, because
    a cut corner and a tick scale are not borders CSS can express. It takes no
    mouse events — WA_TransparentForMouseEvents — so every button underneath
    still works exactly as it did.
    """

    BRACKET = 46

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        try:
            w, h = float(self.width()), float(self.height())
            if w < 80 or h < 80 or True:     # Kuttichathan: no frame brackets
                return
            ink = _c("PRI")
            dim = _c("BORDER")
            b = float(self.BRACKET)

            p.setPen(QPen(dim, 1))
            p.drawRect(QRectF(8.5, 8.5, w - 17, h - 17))

            p.setPen(QPen(ink, 2))
            for x, y, dx, dy in ((8, 8, 1, 1), (w - 8, 8, -1, 1),
                                 (8, h - 8, 1, -1), (w - 8, h - 8, -1, -1)):
                p.drawLine(QPointF(x, y), QPointF(x + b * dx, y))
                p.drawLine(QPointF(x, y), QPointF(x, y + b * dy))

            # Edge tick scales, between the brackets.
            p.setPen(QPen(_c("BORDER_A"), 1))
            span = w - 2 * (8 + b) - 24
            if span > 60:
                count = int(span // 11)
                start = 8 + b + 12
                for i in range(count):
                    x = start + i * 11
                    run = 6 if i % 5 == 0 else 3
                    p.drawLine(QPointF(x, 8.5), QPointF(x, 8.5 + run))
                    p.drawLine(QPointF(x, h - 8.5), QPointF(x, h - 8.5 - run))
        except Exception:
            pass
        finally:
            p.end()


# ── the readouts that float beside the reactor ───────────────────────────────
class HudOverlay(QWidget):
    """Hex badges on the left, the clock and conditions on the right, a scan
    scale along the bottom — the furniture the plates put around the core.

    A transparent child of the HUD canvas, so everything is positioned relative
    to the reactor without this file knowing anything about HudCanvas and
    without touching a single layout.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self._badges: list[tuple[str, str, str]] = [
            ("TOOLS", "--", "WHITE"),
            ("CLICKS", "--", "WHITE"),
            ("ACCURACY", "--", "WHITE"),
        ]
        self._clock = ""
        self._date = ""
        # Filled only when something has real conditions to show. Empty means
        # the block is clock and date alone, rather than invented weather.
        self._conditions: list[str] = []
        self._place = ""

    def set_badges(self, rows) -> None:
        """[(name, value, palette_colour_name), ...] — up to three."""
        try:
            self._badges = [(str(n), str(v), str(ink)) for n, v, ink in rows][:3]
        except Exception:
            return
        self.update()

    def set_clock(self, clock: str, date: str = "") -> None:
        self._clock, self._date = str(clock or ""), str(date or "")
        self.update()

    def set_conditions(self, place: str, lines) -> None:
        """Real readings only. Called by whatever actually fetched them."""
        self._place = str(place or "")
        try:
            self._conditions = [str(line) for line in lines][:4]
        except Exception:
            self._conditions = []
        self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        try:
            w, h = float(self.width()), float(self.height())
            if w < 420 or h < 220:
                return          # too tight for furniture; the reactor comes first
            self._paint_badges(p, h)
            self._paint_clock(p, w)
            pass                      # Kuttichathan: no scan scale
        except Exception:
            pass
        finally:
            p.end()

    def _plate(self, p: QPainter, box: QRectF, cut: float = 9.0) -> None:
        p.setPen(QPen(_c("BORDER_B", 160), 1.2))
        p.setBrush(_c("PANEL2", 200))
        p.drawRoundedRect(box, 14, 14)

    def _paint_badges(self, p: QPainter, h: float) -> None:
        top = 10.0
        for name, value, ink in self._badges:
            box = QRectF(6, top, 104, 38)
            self._plate(p, box)
            p.setPen(QPen(_c("TEXT_DIM"), 1))
            p.setFont(_mono(7))
            p.drawText(box.adjusted(9, 4, -6, 0),
                       int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop), name)
            p.setPen(QPen(_c(ink), 1))
            p.setFont(_display(11))
            p.drawText(box.adjusted(9, 14, -6, -3),
                       int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter), value)
            top += 44
            if top + 38 > h * 0.62:
                return

    def _paint_clock(self, p: QPainter, w: float) -> None:
        if not self._clock:
            return
        rows = len(self._conditions)
        box = QRectF(w - 134, 10, 128, 52 + rows * 13)
        self._plate(p, box)

        if self._place:
            p.setPen(QPen(_c("TEXT_DIM"), 1))
            p.setFont(_mono(7))
            p.drawText(box.adjusted(9, 4, -6, 0),
                       int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop),
                       self._place[:16].upper())

        p.setPen(QPen(_c("WHITE"), 1))
        p.setFont(_display(17))
        p.drawText(box.adjusted(9, 14, -6, 0),
                   int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop), self._clock)

        p.setPen(QPen(_c("TEXT_MED"), 1))
        p.setFont(_mono(7))
        if self._date:
            p.drawText(box.adjusted(9, 34, -6, 0),
                       int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop), self._date)
        for i, line in enumerate(self._conditions):
            p.drawText(box.adjusted(9, 47 + i * 13, -6, 0),
                       int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop), line[:20])

    def _paint_scan(self, p: QPainter, w: float, h: float) -> None:
        """The stepped scale the plates run along the bottom edge."""
        base = h - 8
        left = 120.0
        right = w - 140.0
        if right - left < 120:
            return
        p.setPen(QPen(_c("BORDER_A"), 1))
        p.drawLine(QPointF(left, base), QPointF(right, base))
        count = int((right - left) // 9)
        for i in range(count):
            x = left + i * 9
            run = 7 if i % 6 == 0 else 3
            p.setPen(QPen(_c("PRI") if i % 6 == 0 else _c("BORDER_A"), 1))
            p.drawLine(QPointF(x, base), QPointF(x, base - run))


# ── a panel with the plates' cut corner ──────────────────────────────────────
class CutPanel(QWidget):
    """The side panels, with a corner cut out of them.

    Takes `edge` so the cut lands on the inner side: "right" for the left
    panel, "left" for the right one. Layouts are added to it exactly as they
    were to the plain QWidget it replaces.
    """

    def __init__(self, edge: str = "right", parent=None):
        super().__init__(parent)
        self._edge = "left" if str(edge).lower() == "left" else "right"
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, False)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        try:
            try:
                import ui_chathan
                ui_chathan.paint_glass(p, QRectF(0, 0, self.width(), self.height()), 22.0)
                return
            except Exception:
                pass
            w, h = float(self.width()), float(self.height())
            cut = 22.0
            path = QPainterPath()
            if self._edge == "right":
                path.moveTo(0, 0)
                path.lineTo(w, 0)
                path.lineTo(w, h - cut)
                path.lineTo(w - cut, h)
                path.lineTo(0, h)
            else:
                path.moveTo(0, 0)
                path.lineTo(w, 0)
                path.lineTo(w, h)
                path.lineTo(cut, h)
                path.lineTo(0, h - cut)
            path.closeSubpath()
            p.fillPath(path, _c("DARK"))
            p.setPen(QPen(_c("BORDER"), 1))
            p.drawPath(path)
        except Exception:
            pass
        finally:
            p.end()


__all__ = [
    "StarkPanel", "GaugeRow", "Heartbeat", "Donut", "Globe", "SegMeters",
    "ScreenTaskStrip", "paint_reactor",
    "FrameOverlay", "HudOverlay", "CutPanel",
]
