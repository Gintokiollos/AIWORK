"""Crisp HiDPI Lucide-style vector icon generator using pure PySide6 QPainter (zero external assets)."""

from __future__ import annotations

from pathlib import Path
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap

from core.paths import get_data_dir, get_resource_root


def load_brand_logo_pixmap(dark: bool = False, max_width: int = 184) -> QPixmap | None:
    """Load the full horizontal company logo (light or dark variant) scaled cleanly for HiDPI."""
    fname = "brand_logo_full_dark.png" if dark else "brand_logo_full.png"
    p = get_resource_root() / "ui" / "assets" / fname
    if not p.exists():
        return None
    pm = QPixmap(str(p))
    if pm.isNull():
        return None
    return pm.scaledToWidth(max_width * 2, Qt.TransformationMode.SmoothTransformation)


def ensure_checkbox_check_icon() -> str:
    """Create a crisp HiDPI white checkmark PNG for modern QCheckBox indicators and return forward-slash path."""
    out = get_data_dir() / "ui_assets" / "check_white.png"
    out.parent.mkdir(parents=True, exist_ok=True)
    if not out.exists():
        px = QPixmap(24, 24)
        px.fill(Qt.GlobalColor.transparent)
        p = QPainter(px)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        pen = QPen(QColor("#FFFFFF"), 3.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        path = QPainterPath()
        path.moveTo(5.0, 12.5)
        path.lineTo(10.0, 17.5)
        path.lineTo(19.0, 7.0)
        p.drawPath(path)
        p.end()
        px.save(str(out), "PNG")
    return out.resolve().as_posix()


def ensure_dropdown_arrow_icon(dark: bool = False) -> str:
    """Create a crisp HiDPI downward chevron PNG for QComboBox drop-down buttons."""
    tag = "dark" if dark else "light"
    color = "#CBD5E1" if dark else "#475569"
    out = get_data_dir() / "ui_assets" / f"chevron_down_{tag}.png"
    out.parent.mkdir(parents=True, exist_ok=True)
    if not out.exists():
        px = QPixmap(28, 28)
        px.fill(Qt.GlobalColor.transparent)
        p = QPainter(px)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        pen = QPen(
            QColor(color),
            2.8,
            Qt.PenStyle.SolidLine,
            Qt.PenCapStyle.RoundCap,
            Qt.PenJoinStyle.RoundJoin,
        )
        p.setPen(pen)
        path = QPainterPath()
        path.moveTo(7.0, 10.5)
        path.lineTo(14.0, 17.5)
        path.lineTo(21.0, 10.5)
        p.drawPath(path)
        p.end()
        px.save(str(out), "PNG")
    return out.resolve().as_posix()


def make_icon(name: str, color: str = "#334155", size: int = 20) -> QIcon:
    """Render a crisp 2x HiDPI monochrome vector icon by name."""
    scale = 2
    px = QPixmap(size * scale, size * scale)
    px.fill(Qt.GlobalColor.transparent)
    px.setDevicePixelRatio(scale)

    p = QPainter(px)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

    # Coordinate space normalized to 24x24
    s = size / 24.0
    p.scale(s, s)

    if name == "brand":
        icon_file = get_resource_root() / "ui" / "assets" / "brand_icon.png"
        if icon_file.exists():
            p.end()
            src_pm = QPixmap(str(icon_file))
            if not src_pm.isNull():
                out_icon = QIcon()
                for sz in (16, 24, 32, 48, 64, 128, 256):
                    out_icon.addPixmap(
                        src_pm.scaled(sz, sz, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
                    )
                return out_icon
        grad = QLinearGradient(0, 0, 24, 24)
        grad.setColorAt(0.0, QColor("#0D9488"))
        grad.setColorAt(1.0, QColor("#2563EB"))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(grad)
        p.drawRoundedRect(QRectF(1, 1, 22, 22), 6, 6)
        pen = QPen(QColor("#FFFFFF"), 2.1, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        # Leaf + spark bolt
        path = QPainterPath()
        path.moveTo(13.5, 5.5)
        path.lineTo(7.5, 13.0)
        path.lineTo(12.2, 13.0)
        path.lineTo(10.5, 18.5)
        path.lineTo(16.5, 11.0)
        path.lineTo(11.8, 11.0)
        path.closeSubpath()
        p.drawPath(path)
        p.end()
        return QIcon(px)

    pen = QPen(
        QColor(color),
        1.9,
        Qt.PenStyle.SolidLine,
        Qt.PenCapStyle.RoundCap,
        Qt.PenJoinStyle.RoundJoin,
    )
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)

    if name == "home":
        path = QPainterPath()
        path.moveTo(3.5, 10.5)
        path.lineTo(12, 3.5)
        path.lineTo(20.5, 10.5)
        p.drawPath(path)
        p.drawRoundedRect(QRectF(5.5, 10, 13, 10), 1.5, 1.5)
        p.drawLine(QPointF(10, 20), QPointF(10, 14.5))
        p.drawLine(QPointF(14, 20), QPointF(14, 14.5))
        p.drawLine(QPointF(10, 14.5), QPointF(14, 14.5))
    elif name == "folder":
        path = QPainterPath()
        path.moveTo(3, 6.5)
        path.lineTo(9.2, 6.5)
        path.lineTo(11.2, 8.8)
        path.lineTo(21, 8.8)
        path.lineTo(21, 18.5)
        path.lineTo(3, 18.5)
        path.closeSubpath()
        p.drawPath(path)
    elif name == "book":
        p.drawRoundedRect(QRectF(4, 3.5, 16, 17), 2, 2)
        p.drawLine(QPointF(8.5, 3.5), QPointF(8.5, 20.5))
        p.drawLine(QPointF(11.5, 8.5), QPointF(17, 8.5))
        p.drawLine(QPointF(11.5, 12.5), QPointF(17, 12.5))
    elif name == "radar":
        p.drawEllipse(QRectF(3.5, 3.5, 17, 17))
        p.drawEllipse(QRectF(7.5, 7.5, 9, 9))
        p.drawLine(QPointF(12, 12), QPointF(18, 6))
        p.setBrush(QColor(color))
        p.drawEllipse(QRectF(10.8, 10.8, 2.4, 2.4))
    elif name == "quote":
        p.drawRoundedRect(QRectF(4.5, 3, 15, 18), 2.2, 2.2)
        p.drawLine(QPointF(8, 8), QPointF(16, 8))
        p.drawLine(QPointF(8, 12), QPointF(13.5, 12))
        p.drawLine(QPointF(8, 16), QPointF(16, 16))
    elif name == "blueprint":
        p.drawRoundedRect(QRectF(3.5, 4.5, 17, 15), 2, 2)
        p.drawLine(QPointF(3.5, 10), QPointF(14, 10))
        p.drawLine(QPointF(10, 10), QPointF(10, 19.5))
        p.drawEllipse(QRectF(14.5, 12.5, 4, 4))
    elif name == "video":
        p.drawRoundedRect(QRectF(3, 5.5, 13, 13), 2.2, 2.2)
        path = QPainterPath()
        path.moveTo(16, 10)
        path.lineTo(21, 7)
        path.lineTo(21, 17)
        path.lineTo(16, 14)
        path.closeSubpath()
        p.drawPath(path)
    elif name == "history":
        p.drawEllipse(QRectF(4, 4, 16, 16))
        p.drawLine(QPointF(12, 7.5), QPointF(12, 12.2))
        p.drawLine(QPointF(12, 12.2), QPointF(15.5, 14))
    elif name == "settings":
        p.drawEllipse(QRectF(9, 9, 6, 6))
        for angle_pt in [(12, 3), (12, 21), (3, 12), (21, 12), (5.6, 5.6), (18.4, 18.4), (18.4, 5.6), (5.6, 18.4)]:
            cx, cy = 12.0, 12.0
            dx, dy = angle_pt[0] - cx, angle_pt[1] - cy
            length = (dx * dx + dy * dy) ** 0.5
            ux, uy = dx / length, dy / length
            p.drawLine(QPointF(cx + ux * 6.2, cy + uy * 6.2), QPointF(cx + ux * 9.0, cy + uy * 9.0))
    elif name == "sparkles":
        path = QPainterPath()
        path.moveTo(12, 3)
        path.lineTo(14.2, 9.8)
        path.lineTo(21, 12)
        path.lineTo(14.2, 14.2)
        path.lineTo(12, 21)
        path.lineTo(9.8, 14.2)
        path.lineTo(3, 12)
        path.lineTo(9.8, 9.8)
        path.closeSubpath()
        p.drawPath(path)
    elif name == "stop":
        p.drawEllipse(QRectF(3.5, 3.5, 17, 17))
        p.setBrush(QColor(color))
        p.drawRoundedRect(QRectF(9, 9, 6, 6), 1, 1)
    elif name == "sun":
        p.drawEllipse(QRectF(8, 8, 8, 8))
        for pt in [(12, 3), (12, 21), (3, 12), (21, 12), (5.6, 5.6), (18.4, 18.4), (18.4, 5.6), (5.6, 18.4)]:
            dx, dy = pt[0] - 12.0, pt[1] - 12.0
            ln = (dx * dx + dy * dy) ** 0.5
            p.drawLine(QPointF(12 + dx / ln * 6.8, 12 + dy / ln * 6.8), QPointF(12 + dx / ln * 9.2, 12 + dy / ln * 9.2))
    elif name == "moon":
        path = QPainterPath()
        path.moveTo(19, 14.5)
        path.arcTo(QRectF(4.5, 4.5, 15, 15), -20, -250)
        path.quadTo(QPointF(11.5, 12.5), QPointF(19, 14.5))
        p.drawPath(path)
    elif name == "help":
        p.drawEllipse(QRectF(3.5, 3.5, 17, 17))
        path = QPainterPath()
        path.moveTo(9.5, 9.5)
        path.cubicTo(QPointF(9.5, 7), QPointF(14.5, 7), QPointF(14.5, 9.8))
        path.cubicTo(QPointF(14.5, 11.5), QPointF(12, 11.8), QPointF(12, 13.8))
        p.drawPath(path)
        p.setBrush(QColor(color))
        p.drawEllipse(QRectF(11.2, 16.2, 1.6, 1.6))
    elif name == "send":
        path = QPainterPath()
        path.moveTo(20.5, 3.5)
        path.lineTo(10.5, 13.5)
        p.drawPath(path)
        tri = QPainterPath()
        tri.moveTo(20.5, 3.5)
        tri.lineTo(14, 20.5)
        tri.lineTo(10.5, 13.5)
        tri.lineTo(3.5, 10)
        tri.closeSubpath()
        p.drawPath(tri)
    elif name == "scissors":
        p.drawEllipse(QRectF(4, 4.5, 5, 5))
        p.drawEllipse(QRectF(4, 14.5, 5, 5))
        p.drawLine(QPointF(8.5, 8.2), QPointF(20, 17.5))
        p.drawLine(QPointF(8.5, 15.8), QPointF(20, 6.5))
    elif name == "users":
        p.drawEllipse(QRectF(6.5, 4.5, 5.5, 5.5))
        path1 = QPainterPath()
        path1.moveTo(3.5, 19.5)
        path1.quadTo(QPointF(9.2, 13.5), QPointF(15.0, 19.5))
        p.drawPath(path1)
        p.drawEllipse(QRectF(14.0, 6.0, 4.2, 4.2))
        path2 = QPainterPath()
        path2.moveTo(15.2, 13.8)
        path2.quadTo(QPointF(18.5, 14.5), QPointF(20.5, 19.0))
        p.drawPath(path2)
    elif name == "map_pin":
        path = QPainterPath()
        path.moveTo(12, 20.5)
        path.cubicTo(QPointF(12, 20.5), QPointF(5.5, 14.5), QPointF(5.5, 9.8))
        path.arcTo(QRectF(5.5, 3.3, 13.0, 13.0), 180, -180)
        path.cubicTo(QPointF(18.5, 14.5), QPointF(12, 20.5), QPointF(12, 20.5))
        p.drawPath(path)
        p.drawEllipse(QRectF(9.6, 7.5, 4.8, 4.8))
    elif name == "download":
        p.drawLine(QPointF(12, 4), QPointF(12, 15))
        path = QPainterPath()
        path.moveTo(7.5, 10.8)
        path.lineTo(12, 15.5)
        path.lineTo(16.5, 10.8)
        p.drawPath(path)
        tray = QPainterPath()
        tray.moveTo(4.5, 16.5)
        tray.lineTo(4.5, 19.5)
        tray.lineTo(19.5, 19.5)
        tray.lineTo(19.5, 16.5)
        p.drawPath(tray)
    else:
        p.drawRoundedRect(QRectF(5, 5, 14, 14), 3, 3)

    p.end()
    return QIcon(px)
