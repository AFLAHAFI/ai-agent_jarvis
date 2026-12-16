"""
ui_chathan.py — the Kuttichathan look.

Everything that makes the HUD look like Kuttichathan instead of an Iron-Man
console lives here, so ui.py and ui_stark.py only call in:

  load_fonts()          registers the bundled Baloo Chettan 2 (Latin + Malayalam)
  FONT                  its family name, used for every label in the app
  ChathanCharacter      the little spirit in the middle of the HUD: a pseudo-3D
                        body lit from the top-left, eyes that blink and follow
                        the mouse, a flame tuft, a mouth that moves with speech,
                        floating bob, squash-and-stretch bounce when clicked
  paint_stage()         the whole HUD canvas: night sky, stars, the character,
                        the status pill and the voice wave
  paint_glass()         the rounded, translucent "glass" card every panel uses
  BounceFilter          app-wide: every button squashes and springs back on click
  app_stylesheet()      rounded buttons, inputs and scrollbars for the whole app

Pure QPainter. No OpenGL, no new package: the "3D" is gradients, rim light and
a contact shadow, which is cheap enough to repaint at 60 fps on a laptop CPU.
"""
from __future__ import annotations

import math
import random
import time
from pathlib import Path

from PyQt6.QtCore import (QEasingCurve, QEvent, QObject, QPointF, QPropertyAnimation,
                          QRect, QRectF, Qt)
from PyQt6.QtGui import (QBrush, QColor, QFont, QFontDatabase, QLinearGradient,
                         QPainter, QPainterPath, QPen, QRadialGradient)
from PyQt6.QtWidgets import QAbstractButton, QWidget

FONT = "Baloo Chettan 2"
_FONT_DIR = Path(__file__).resolve().parent / "assets" / "fonts"
_fonts_loaded = False


def load_fonts() -> str:
    """Register the bundled font once. Returns the family name to use.

    Needs a QApplication. If the file is missing the app still runs; Qt then
    falls back to the system UI font for every label.
    """
    global _fonts_loaded, FONT
    if _fonts_loaded:
        return FONT
    _fonts_loaded = True
    try:
        for f in sorted(_FONT_DIR.glob("*.ttf")):
            fid = QFontDatabase.addApplicationFont(str(f))
            fams = QFontDatabase.applicationFontFamilies(fid) if fid >= 0 else []
            if fams:
                FONT = fams[0]
    except Exception:
        pass
    return FONT


def font(size: float, weight: int = 600) -> QFont:
    f = QFont(FONT)
    f.setPointSizeF(float(size))
    f.setWeight(QFont.Weight(weight))
    return f


def _c(name: str, alpha: int = 255) -> QColor:
    try:
        import ui
        col = QColor(getattr(ui.C, name))
    except Exception:
        col = QColor(_FALLBACK.get(name, "#9b6bff"))
    col.setAlpha(alpha)
    return col


_FALLBACK = {
    "BG": "#140b2b", "PANEL": "#221545", "PANEL2": "#2c1c57", "BORDER": "#3d2a75",
    "PRI": "#9b6bff", "ACC": "#ffc94a", "ACC2": "#ffe08a", "GREEN": "#5ee6a8",
    "RED": "#ff5c8a", "MUTED_C": "#8a7fa8", "TEXT": "#efe7ff", "WHITE": "#ffffff",
    "PINK": "#ff7eb6",
}

PINK = QColor("#ff7eb6")


# ── the character ────────────────────────────────────────────────────────────
class ChathanCharacter:
    """State and drawing for the little spirit. Call step() once per frame."""

    def __init__(self):
        self.t = 0.0
        self._last = time.time()
        # bounce spring (squash/stretch): y = scale offset, v = velocity
        self._sq = 0.0
        self._sqv = 0.0
        self._hop = 0.0          # extra jump height, decays
        self._hopv = 0.0
        # blink
        self._next_blink = time.time() + random.uniform(2.0, 4.5)
        self._blink = 0.0        # 0 open .. 1 closed
        self._blinking = False
        # where the eyes look (-1..1), smoothed toward the target
        self.look = [0.0, 0.0]
        self.look_tgt = [0.0, 0.0]
        self._look_until = 0.0
        # sparkles: [angle, radius, life, speed, size]
        self._sparks: list[list[float]] = []
        self._giggle = 0.0       # happy-eyes timer after a poke
        self.mouth = 0.0         # 0 closed .. 1 wide open

    # input --------------------------------------------------------------------
    def poke(self) -> None:
        """Clicked: hop, squash, giggle and throw sparkles."""
        self._sqv -= 2.6
        self._hopv = 9.0
        self._giggle = 1.2
        for _ in range(16):
            self._sparks.append([random.uniform(0, math.tau), 0.6,
                                 1.0, random.uniform(0.9, 1.8), random.uniform(3, 7)])

    def wake(self) -> None:
        self.poke()

    def look_at(self, dx: float, dy: float, hold: float = 0.0) -> None:
        self.look_tgt = [max(-1.0, min(1.0, dx)), max(-1.0, min(1.0, dy))]
        if hold:
            self._look_until = time.time() + hold

    # simulation ---------------------------------------------------------------
    def step(self, level: float, speaking: bool) -> None:
        now = time.time()
        dt = min(0.05, max(0.001, now - self._last))
        self._last = now
        self.t += dt

        # spring toward 0: stiff and a little under-damped, so it wobbles
        self._sqv += (-self._sq * 140.0 - self._sqv * 9.0) * dt
        self._sq += self._sqv * dt
        self._hopv -= 38.0 * dt
        self._hop = max(0.0, self._hop + self._hopv * dt)
        if self._hop == 0.0 and self._hopv < 0:
            if self._hopv < -4:          # landing squash
                self._sqv -= 1.2
            self._hopv = 0.0

        # blink
        if not self._blinking and now >= self._next_blink:
            self._blinking = True
        if self._blinking:
            self._blink += dt * 9.0
            if self._blink >= 2.0:
                self._blink = 0.0
                self._blinking = False
                self._next_blink = now + random.uniform(2.2, 5.0)
                if random.random() < 0.18:       # sometimes a double blink
                    self._next_blink = now + 0.18

        # idle glances when the mouse is not steering
        if now > self._look_until and random.random() < dt * 0.35:
            self.look_tgt = [random.uniform(-0.6, 0.6), random.uniform(-0.3, 0.4)]
            self._look_until = now + random.uniform(1.0, 2.5)
        for i in (0, 1):
            self.look[i] += (self.look_tgt[i] - self.look[i]) * min(1.0, dt * 8.0)

        # mouth follows the voice level, with a soft attack and release
        tgt = min(1.0, level * 1.6) if speaking else 0.0
        self.mouth += (tgt - self.mouth) * min(1.0, dt * (22.0 if tgt > self.mouth else 10.0))

        self._giggle = max(0.0, self._giggle - dt)

        # sparkles drift outward and fade
        for s in self._sparks:
            s[1] += s[3] * dt * 0.9
            s[0] += dt * 0.8
            s[2] -= dt * 0.9
        self._sparks = [s for s in self._sparks if s[2] > 0]
        if speaking and random.random() < dt * 6.0 * (0.3 + level):
            self._sparks.append([random.uniform(0, math.tau), 0.75, 0.8,
                                 random.uniform(0.4, 0.9), random.uniform(2, 4)])

    # drawing ------------------------------------------------------------------
    def paint(self, p: QPainter, cx: float, cy: float, r: float, *,
              state: str = "", speaking: bool = False, muted: bool = False,
              level: float = 0.0) -> None:
        t = self.t
        bob = math.sin(t * 1.7) * r * 0.06
        hop = self._hop * r * 0.035
        sq = max(-0.35, min(0.35, self._sq * 0.18))
        sx, sy = 1.0 - sq * 0.6, 1.0 + sq        # squash keeps the volume
        sy += (0.03 * math.sin(t * 3.4)) if speaking else 0.0
        body_cy = cy + bob - hop

        # contact shadow: smaller and lighter when the character is higher up
        lift = (bob + r * 0.06 + hop) / (r * 0.4 + 1e-6)
        sh_w = r * (1.05 - 0.25 * lift)
        shadow = QRadialGradient(QPointF(cx, cy + r * 1.12), sh_w)
        shadow.setColorAt(0.0, QColor(0, 0, 0, int(120 * (1 - 0.4 * lift))))
        shadow.setColorAt(1.0, QColor(0, 0, 0, 0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(shadow))
        p.drawEllipse(QPointF(cx, cy + r * 1.12), sh_w, sh_w * 0.22)

        # state aura behind the body
        self._paint_aura(p, cx, body_cy, r, state, speaking, muted, level)

        p.save()
        p.translate(cx, body_cy + r * 0.95)
        p.scale(sx, sy)
        p.translate(0, -r * 0.95)

        body = _c("MUTED_C") if muted else _c("PRI")
        light = QColor(body).lighter(165)
        dark = QColor(body).darker(260)

        # little arms (behind the body), waving while listening
        wave = math.sin(t * (6.0 if state == "LISTENING" else 2.0))
        for side in (-1, 1):
            ang = (0.35 + 0.25 * wave * (1 if side < 0 else -1)) * side
            ax = side * r * 0.86 + math.sin(ang) * r * 0.1
            ay = r * 0.38 - math.cos(ang) * r * 0.06
            g = QRadialGradient(QPointF(ax - side * r * 0.04, ay - r * 0.05), r * 0.2)
            g.setColorAt(0.0, light)
            g.setColorAt(1.0, QColor(body).darker(160))
            p.setBrush(QBrush(g))
            p.drawEllipse(QPointF(ax, ay), r * 0.17, r * 0.15)

        # horns
        for side in (-1, 1):
            hp = QPainterPath()
            bx = side * r * 0.42
            hp.moveTo(bx - r * 0.13, -r * 0.72)
            hp.quadTo(bx + side * r * 0.05, -r * 1.12, bx + side * r * 0.16, -r * 1.06)
            hp.quadTo(bx + side * r * 0.06, -r * 0.86, bx + r * 0.13, -r * 0.7)
            hp.closeSubpath()
            hg = QLinearGradient(QPointF(bx, -r * 1.1), QPointF(bx, -r * 0.7))
            hg.setColorAt(0.0, QColor("#fff1b8"))
            hg.setColorAt(1.0, _c("ACC"))
            p.setBrush(QBrush(hg))
            p.drawPath(hp)

        # flame tuft on top
        self._paint_flame(p, 0.0, -r * 0.93, r * 0.34, muted)

        # body: a soft egg, lit from the top-left (the "3D")
        path = QPainterPath()
        path.moveTo(0, -r * 0.95)
        path.cubicTo(r * 0.78, -r * 0.95, r * 1.02, -r * 0.1, r * 0.9, r * 0.45)
        path.cubicTo(r * 0.8, r * 0.92, r * 0.42, r * 1.0, 0, r * 1.0)
        path.cubicTo(-r * 0.42, r * 1.0, -r * 0.8, r * 0.92, -r * 0.9, r * 0.45)
        path.cubicTo(-r * 1.02, -r * 0.1, -r * 0.78, -r * 0.95, 0, -r * 0.95)
        g = QRadialGradient(QPointF(-r * 0.32, -r * 0.42), r * 1.55, QPointF(-r * 0.3, -r * 0.45))
        g.setColorAt(0.0, light)
        g.setColorAt(0.45, body)
        g.setColorAt(1.0, dark)
        p.setBrush(QBrush(g))
        p.drawPath(path)
        # rim light along the lower right
        rim = QRadialGradient(QPointF(r * 0.55, r * 0.6), r * 0.9)
        rim.setColorAt(0.0, QColor(255, 126, 182, 0))
        rim.setColorAt(0.7, QColor(255, 126, 182, 0))
        rim.setColorAt(0.95, QColor(255, 126, 182, 70))
        rim.setColorAt(1.0, QColor(255, 126, 182, 0))
        p.setBrush(QBrush(rim))
        p.drawPath(path)
        # glossy highlight
        hl = QRadialGradient(QPointF(-r * 0.38, -r * 0.55), r * 0.38)
        hl.setColorAt(0.0, QColor(255, 255, 255, 150))
        hl.setColorAt(1.0, QColor(255, 255, 255, 0))
        p.setBrush(QBrush(hl))
        p.drawEllipse(QPointF(-r * 0.38, -r * 0.55), r * 0.34, r * 0.24)

        # cheeks
        for side in (-1, 1):
            cg = QRadialGradient(QPointF(side * r * 0.5, r * 0.22), r * 0.18)
            cg.setColorAt(0.0, QColor(255, 126, 182, 150))
            cg.setColorAt(1.0, QColor(255, 126, 182, 0))
            p.setBrush(QBrush(cg))
            p.drawEllipse(QPointF(side * r * 0.5, r * 0.22), r * 0.2, r * 0.13)

        self._paint_eyes(p, r, muted, speaking)
        self._paint_mouth(p, r, muted)
        p.restore()

        # sparkles in front
        for ang, rad, life, _spd, size in self._sparks:
            x = cx + math.cos(ang) * r * (rad + 0.55)
            y = body_cy + math.sin(ang) * r * (rad + 0.45) * 0.8
            col = QColor(_c("ACC") if int(ang * 10) % 3 else PINK)
            col.setAlpha(int(255 * max(0.0, min(1.0, life))))
            _star(p, x, y, size * (0.6 + 0.4 * life), col)

        if muted:
            p.setPen(QPen(_c("TEXT", 180)))
            for i, z in enumerate(("z", "Z", "z")):
                ph = (t * 0.6 + i * 0.33) % 1.0
                p.setFont(font(10 + i * 4 + ph * 4, 700))
                p.drawText(QPointF(cx + r * (0.7 + ph * 0.5), body_cy - r * (0.9 + ph * 0.8)), z)

    def _paint_aura(self, p, cx, cy, r, state, speaking, muted, level):
        t = self.t
        if muted:
            return
        if speaking:
            col = _c("PRI")
            for i in range(3):
                ph = (t * 0.9 + i / 3.0) % 1.0
                a = int(110 * (1 - ph) * (0.4 + level))
                col.setAlpha(max(0, min(255, a)))
                p.setPen(QPen(col, 3))
                p.setBrush(Qt.BrushStyle.NoBrush)
                rr = r * (1.15 + ph * 0.7)
                p.drawEllipse(QPointF(cx, cy), rr, rr * 0.95)
        elif state == "LISTENING":
            pulse = 0.5 + 0.5 * math.sin(t * 3.0)
            g = QRadialGradient(QPointF(cx, cy), r * 1.7)
            col = _c("GREEN")
            col.setAlpha(int(40 + 40 * pulse))
            g.setColorAt(0.55, col)
            g.setColorAt(1.0, QColor(0, 0, 0, 0))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QBrush(g))
            p.drawEllipse(QPointF(cx, cy), r * 1.7, r * 1.7)
        elif state in ("THINKING", "PROCESSING"):
            for i in range(8):
                a = t * 2.4 + i * math.tau / 8
                x = cx + math.cos(a) * r * 1.35
                y = cy + math.sin(a) * r * 1.1
                col = _c("ACC")
                col.setAlpha(int(90 + 160 * (i / 7)))
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(col)
                p.drawEllipse(QPointF(x, y), r * 0.04 + i * 0.6, r * 0.04 + i * 0.6)
        # always: a soft glow so the body never sits on flat black
        g = QRadialGradient(QPointF(cx, cy), r * 1.5)
        col = _c("PRI")
        col.setAlpha(55)
        g.setColorAt(0.0, col)
        g.setColorAt(1.0, QColor(0, 0, 0, 0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(g))
        p.drawEllipse(QPointF(cx, cy), r * 1.5, r * 1.5)

    def _paint_flame(self, p, x, y, s, muted):
        t = self.t
        tips = ((-0.45, 0.75, 0.0), (0.0, 1.1, 1.3), (0.45, 0.8, 2.6))
        for dx, hgt, ph in tips:
            sway = math.sin(t * 5.0 + ph) * s * 0.12
            fp = QPainterPath()
            bx = x + dx * s
            fp.moveTo(bx - s * 0.32, y + s * 0.2)
            fp.cubicTo(bx - s * 0.4, y - s * hgt * 0.5, bx + sway, y - s * hgt * 0.8,
                       bx + sway * 1.4, y - s * hgt)
            fp.cubicTo(bx + s * 0.1 + sway, y - s * hgt * 0.6, bx + s * 0.42, y - s * 0.3,
                       bx + s * 0.32, y + s * 0.2)
            fp.closeSubpath()
            g = QLinearGradient(QPointF(bx, y - s * hgt), QPointF(bx, y + s * 0.2))
            if muted:
                g.setColorAt(0.0, QColor("#d9d2ea"))
                g.setColorAt(1.0, QColor("#8a7fa8"))
            else:
                g.setColorAt(0.0, QColor("#fff6c2"))
                g.setColorAt(0.5, _c("ACC"))
                g.setColorAt(1.0, PINK)
            p.setBrush(QBrush(g))
            p.drawPath(fp)

    def _paint_eyes(self, p, r, muted, speaking):
        lx, ly = self.look
        blink = self._blink if self._blink <= 1.0 else 2.0 - self._blink
        happy = self._giggle > 0 or (speaking and self.mouth > 0.6)
        for side in (-1, 1):
            ex, ey = side * r * 0.3, -r * 0.12
            ew, eh = r * 0.2, r * 0.26
            if muted or happy:
                # closed curves: sleepy (muted) or "^ ^" (happy)
                pen = QPen(QColor("#2a1250"), r * 0.055)
                pen.setCapStyle(Qt.PenCapStyle.RoundCap)
                p.setPen(pen)
                p.setBrush(Qt.BrushStyle.NoBrush)
                arc = QPainterPath()
                if happy:
                    arc.moveTo(ex - ew * 0.8, ey + eh * 0.15)
                    arc.quadTo(ex, ey - eh * 0.75, ex + ew * 0.8, ey + eh * 0.15)
                else:
                    arc.moveTo(ex - ew * 0.8, ey)
                    arc.quadTo(ex, ey + eh * 0.5, ex + ew * 0.8, ey)
                p.drawPath(arc)
                p.setPen(Qt.PenStyle.NoPen)
                continue
            open_h = eh * (1.0 - blink * 0.95)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor("#ffffff"))
            p.drawEllipse(QPointF(ex, ey), ew, open_h)
            if open_h < eh * 0.25:
                continue
            p.save()
            clip = QPainterPath()
            clip.addEllipse(QPointF(ex, ey), ew, open_h)
            p.setClipPath(clip)
            ix, iy = ex + lx * ew * 0.42, ey + ly * eh * 0.35
            ig = QRadialGradient(QPointF(ix, iy), ew * 0.72)
            ig.setColorAt(0.0, QColor("#6d3bd6"))
            ig.setColorAt(0.7, QColor("#2a1250"))
            ig.setColorAt(1.0, QColor("#160a2e"))
            p.setBrush(QBrush(ig))
            p.drawEllipse(QPointF(ix, iy), ew * 0.68, eh * 0.72)
            p.setBrush(QColor(255, 255, 255, 235))
            p.drawEllipse(QPointF(ix - ew * 0.24, iy - eh * 0.28), ew * 0.22, ew * 0.22)
            p.setBrush(QColor(255, 255, 255, 170))
            p.drawEllipse(QPointF(ix + ew * 0.2, iy + eh * 0.2), ew * 0.1, ew * 0.1)
            p.restore()

    def _paint_mouth(self, p, r, muted):
        m = self.mouth
        my = r * 0.36
        if muted:
            pen = QPen(QColor("#2a1250"), r * 0.04)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            p.setPen(pen)
            p.drawLine(QPointF(-r * 0.08, my), QPointF(r * 0.08, my))
            p.setPen(Qt.PenStyle.NoPen)
            return
        if m < 0.08:
            pen = QPen(QColor("#2a1250"), r * 0.05)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            sm = QPainterPath()
            sm.moveTo(-r * 0.16, my - r * 0.03)
            sm.quadTo(0, my + r * 0.12, r * 0.16, my - r * 0.03)
            p.drawPath(sm)
            p.setPen(Qt.PenStyle.NoPen)
            return
        w, h = r * (0.14 + 0.06 * m), r * (0.04 + 0.17 * m)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#2a1250"))
        p.drawEllipse(QPointF(0, my + h * 0.4), w, h)
        p.setBrush(QColor("#ff7eb6"))
        p.drawEllipse(QPointF(0, my + h * 0.95), w * 0.6, h * 0.42)


def _star(p: QPainter, x: float, y: float, s: float, col: QColor) -> None:
    path = QPainterPath()
    for i in range(8):
        rr = s if i % 2 == 0 else s * 0.38
        a = i * math.pi / 4 - math.pi / 2
        pt = QPointF(x + math.cos(a) * rr, y + math.sin(a) * rr)
        if i == 0:
            path.moveTo(pt)
        else:
            path.lineTo(pt)
    path.closeSubpath()
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(col)
    p.drawPath(path)


# ── the whole HUD canvas ─────────────────────────────────────────────────────
_STARS: list[tuple[float, float, float, float]] = []

_STATE_TEXT = {
    "LISTENING": ("കേൾക്കുന്നു", "LISTENING", "GREEN"),
    "THINKING": ("ആലോചിക്കുന്നു", "THINKING", "ACC"),
    "PROCESSING": ("ചെയ്യുന്നു", "WORKING", "ACC"),
    "SPEAKING": ("സംസാരിക്കുന്നു", "SPEAKING", "PRI"),
    "MUTED": ("ഉറങ്ങുന്നു", "MUTED", "MUTED_C"),
}


def paint_stage(canvas, p: QPainter, character: ChathanCharacter) -> None:
    """Paint the HUD canvas. `canvas` is ui.HudCanvas (reads its state)."""
    W, H = float(canvas.width()), float(canvas.height())
    if not _STARS:
        rnd = random.Random(7)
        for _ in range(90):
            _STARS.append((rnd.random(), rnd.random(), rnd.uniform(0.6, 2.2), rnd.uniform(0, math.tau)))

    card = QRectF(1, 1, W - 2, H - 2)
    bg = QLinearGradient(QPointF(0, 0), QPointF(0, H))
    bg.setColorAt(0.0, QColor(_c("PANEL2")))
    bg.setColorAt(0.55, QColor(_c("BG")))
    bg.setColorAt(1.0, QColor(_c("BG")).darker(140))
    p.setPen(QPen(_c("BORDER"), 1.2))
    p.setBrush(QBrush(bg))
    p.drawRoundedRect(card, 26, 26)
    clip = QPainterPath()
    clip.addRoundedRect(card, 26, 26)
    p.setClipPath(clip)

    t = character.t
    p.setPen(Qt.PenStyle.NoPen)
    for sx, sy, size, ph in _STARS:
        a = int(70 + 120 * (0.5 + 0.5 * math.sin(t * 1.3 + ph)))
        col = QColor(255, 244, 214, a)
        x = (sx * W + t * 4.0 * size) % W
        _star(p, x, sy * H * 0.9, size * 1.6, col)

    # soft "moon" glow behind the character
    cx, cy = W / 2, H * 0.44
    fw = min(W, H * 1.15)
    r = fw * 0.2

    muted = bool(getattr(canvas, "muted", False))
    speaking = bool(getattr(canvas, "speaking", False))
    state = str(getattr(canvas, "state", ""))
    level = float(getattr(canvas, "_amp_disp", 0.0))
    character.step(level, speaking)
    character.paint(p, cx, cy, r, state=state, speaking=speaking, muted=muted, level=level)

    # status pill
    key = "MUTED" if muted else ("SPEAKING" if speaking else state)
    ml, en, ink = _STATE_TEXT.get(key, ("", state or "READY", "PRI"))
    label = f"{ml}  ·  {en}" if ml else en
    f = font(11, 700)
    p.setFont(f)
    tw = p.fontMetrics().horizontalAdvance(label) + 44
    pill = QRectF(cx - tw / 2, cy + r * 1.42, tw, 32)
    p.setPen(QPen(_c(ink, 160), 1.5))
    p.setBrush(_c("PANEL2", 220))
    p.drawRoundedRect(pill, 16, 16)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(_c(ink))
    pulse = 0.5 + 0.5 * math.sin(t * 4)
    p.drawEllipse(QPointF(pill.left() + 18, pill.center().y()), 4 + pulse, 4 + pulse)
    p.setPen(QPen(_c("TEXT")))
    p.drawText(pill.adjusted(16, 0, 0, 0), int(Qt.AlignmentFlag.AlignCenter), label)

    # voice wave: rounded gradient bars
    n, bw, gap = 28, 6.0, 4.0
    total = n * (bw + gap)
    x0 = cx - total / 2
    base = pill.bottom() + 34
    mid = (n - 1) / 2
    for i in range(n):
        env = (1.0 - abs(i - mid) / mid) ** 0.8
        idle = 3 + 2 * math.sin(t * 2.2 + i * 0.6)
        hgt = 2 if muted else max(3.0, min(30.0, idle + level * 30 * env * (0.6 + 0.4 * math.sin(t * 9 + i))))
        g = QLinearGradient(QPointF(0, base - hgt), QPointF(0, base + hgt))
        g.setColorAt(0.0, _c("ACC"))
        g.setColorAt(0.5, _c("PRI"))
        g.setColorAt(1.0, PINK)
        p.setBrush(QBrush(g))
        p.drawRoundedRect(QRectF(x0 + i * (bw + gap), base - hgt / 2, bw, hgt), 3, 3)


# ── rounded glass card ───────────────────────────────────────────────────────
def paint_glass(p: QPainter, rect: QRectF, radius: float = 18.0, heading: str = "") -> QRectF:
    """A translucent card with a soft top highlight. Returns the content area."""
    r = rect.adjusted(1, 1, -1, -1)
    g = QLinearGradient(r.topLeft(), r.bottomLeft())
    g.setColorAt(0.0, _c("PANEL2", 235))
    g.setColorAt(1.0, _c("PANEL", 215))
    p.setPen(QPen(_c("BORDER"), 1.2))
    p.setBrush(QBrush(g))
    p.drawRoundedRect(r, radius, radius)
    # top sheen
    sheen = QLinearGradient(r.topLeft(), QPointF(r.left(), r.top() + 26))
    sheen.setColorAt(0.0, QColor(255, 255, 255, 26))
    sheen.setColorAt(1.0, QColor(255, 255, 255, 0))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QBrush(sheen))
    p.drawRoundedRect(QRectF(r.left() + 2, r.top() + 2, r.width() - 4, 26), radius - 2, radius - 2)
    top = 8.0
    if heading:
        p.setPen(QPen(_c("ACC")))
        p.setFont(font(8.5, 700))
        p.drawText(QRectF(r.left() + 14, r.top() + 6, r.width() - 20, 18),
                   int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                   "✦ " + heading.title())
        top = 26.0
    return QRectF(r.left() + 10, r.top() + top, max(1.0, r.width() - 20), max(1.0, r.height() - top - 8))


# ── bounce on click, for every button in the app ─────────────────────────────
class BounceFilter(QObject):
    """Squash a button when pressed, spring it back past its size on release."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._anims: dict[int, QPropertyAnimation] = {}
        self._home: dict[int, QRect] = {}

    def eventFilter(self, obj, ev):  # noqa: N802 (Qt name)
        try:
            if isinstance(obj, QAbstractButton) and obj.isEnabled():
                et = ev.type()
                if et == QEvent.Type.MouseButtonPress:
                    self._run(obj, shrink=True)
                elif et == QEvent.Type.MouseButtonRelease:
                    self._run(obj, shrink=False)
        except Exception:
            pass
        return False

    def _run(self, w: QWidget, shrink: bool) -> None:
        key = id(w)
        old = self._anims.pop(key, None)
        if old is not None:
            old.stop()
        # "home" is the size the layout gave the button. Remember it on the
        # first press only, so a press during a running bounce does not
        # record a half-squashed size as the new normal.
        if shrink and old is None:
            self._home[key] = QRect(w.geometry())
        home = self._home.get(key)
        if home is None:
            return
        a = QPropertyAnimation(w, b"geometry", w)
        if shrink:
            dx, dy = max(1, int(home.width() * 0.06)), max(1, int(home.height() * 0.08))
            a.setDuration(70)
            a.setEndValue(home.adjusted(dx, dy, -dx, -dy))
            a.setEasingCurve(QEasingCurve.Type.OutQuad)
        else:
            a.setDuration(420)
            a.setEndValue(home)
            a.setEasingCurve(QEasingCurve.Type.OutElastic)

        def _done(k=key, released=not shrink):
            self._anims.pop(k, None)
            if released:
                self._home.pop(k, None)
        a.finished.connect(_done)
        self._anims[key] = a
        a.start()


# ── app-wide stylesheet ──────────────────────────────────────────────────────
def app_stylesheet() -> str:
    import ui
    C = ui.C
    return f"""
    QWidget {{ font-family: '{FONT}'; }}
    QMainWindow, QDialog {{
        background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 {C.PANEL}, stop:1 {C.BG});
    }}
    QPushButton {{
        border-radius: 12px; padding: 5px 12px;
        font-family: '{FONT}'; font-weight: 600;
    }}
    QPushButton:hover {{ border-color: {C.ACC}; }}
    QLineEdit, QTextEdit, QComboBox {{
        border-radius: 12px; font-family: '{FONT}';
    }}
    QScrollBar:vertical {{ background: transparent; width: 8px; margin: 4px 0; }}
    QScrollBar::handle:vertical {{ background: {C.PRI_DIM}; border-radius: 4px; min-height: 24px; }}
    QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; }}
    QToolTip {{
        background: {C.PANEL2}; color: {C.TEXT}; border: 1px solid {C.PRI};
        border-radius: 8px; padding: 4px 8px; font-family: '{FONT}';
    }}
    """
