"""Mouse cursors that say *what* a drag will move: clip IN / OUT edge, play range START / END."""
from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QColor, QCursor, QFont, QPainter, QPainterPath, QPen, QPixmap, QPolygonF

_W, _H = 46, 36
_CX, _CY = _W // 2, 12          # hot spot: centre of the vertical line
_cache = {}


def edge_cursor(kind: str) -> QCursor:
    """kind: "in" | "out" (clip trim points) | "start" | "end" (play range)."""
    if kind in _cache:
        return _cache[kind]
    pm = QPixmap(_W, _H)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    is_range = kind in ("start", "end")
    col = QColor("#ffd23f") if is_range else QColor("#ffffff")
    cx, cy = _CX, _CY
    s = 1 if kind in ("in", "start") else -1        # side the clip / range lies on: +1 = right of the line

    lines = QPainterPath()
    lines.moveTo(cx, 2)
    lines.lineTo(cx, 22)                             # the edge itself
    if not is_range:                                 # bracket: [ for IN, ] for OUT
        lines.moveTo(cx, 2)
        lines.lineTo(cx + 8 * s, 2)
        lines.moveTo(cx, 22)
        lines.lineTo(cx + 8 * s, 22)
    lines.moveTo(cx - 17, cy)                        # double arrow
    lines.lineTo(cx + 17, cy)
    heads = QPainterPath()
    for sign in (-1, 1):
        tip = cx + 18 * sign
        heads.addPolygon(QPolygonF([QPointF(tip, cy), QPointF(tip - 5 * sign, cy - 4), QPointF(tip - 5 * sign, cy + 4)]))
        heads.closeSubpath()
    if is_range:                                     # flag
        heads.addPolygon(QPolygonF([QPointF(cx, 2), QPointF(cx + 8 * s, 2), QPointF(cx, 9)]))
        heads.closeSubpath()
    font = QFont("Sans", 7)
    font.setBold(True)
    label = {"in": "IN", "out": "OUT", "start": "START", "end": "END"}[kind]
    text = QPainterPath()
    tw = p.fontMetrics().horizontalAdvance(label)
    text.addText(0, 0, font, label)
    br = text.boundingRect()
    text.translate(cx - br.width() / 2 - br.left(), _H - 4)

    p.setPen(QPen(QColor(0, 0, 0), 4, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))   # dark outline
    p.setBrush(QColor(0, 0, 0))
    p.drawPath(lines)
    p.drawPath(heads)
    p.drawPath(text)
    p.setPen(QPen(col, 2, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))                # coloured strokes
    p.setBrush(col)
    p.drawPath(lines)
    p.setPen(Qt.NoPen)
    p.drawPath(heads)
    p.drawPath(text)
    p.end()
    c = QCursor(pm, cx, cy)
    _cache[kind] = c
    return c
