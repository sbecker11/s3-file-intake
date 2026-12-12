"""Small dependency-free SVG charts: one series, CSS-variable colors, a hover title on every mark."""

from __future__ import annotations

from html import escape


def _fmt(v: float) -> str:
    if abs(v) >= 1_000_000:
        return f"{v / 1_000_000:.1f}M"
    if abs(v) >= 10_000:
        return f"{v / 1_000:.0f}k"
    return f"{v:,.0f}" if float(v).is_integer() or abs(v) >= 100 else f"{v:,.2f}"


def _nice_max(v: float) -> float:
    if v <= 0:
        return 1
    mag = 10 ** (len(str(int(v))) - 1)
    for step in (1, 2, 2.5, 5, 10):
        if v <= step * mag:
            return step * mag
    return 10 * mag


def hbar(labels: list[str], values: list[float], title: str, unit: str = "", width: int = 640) -> str:
    """Horizontal bars (ranked categories); value labels at the bar ends."""
    if not values:
        return f'<p class="empty">{escape(title)}: no data yet.</p>'
    row, gap, left, right, top = 26, 6, 220, 70, 8
    height = top + len(values) * (row + gap)
    vmax = _nice_max(max(values))
    plot = width - left - right
    parts = [f'<svg class="chart" viewBox="0 0 {width} {height}" role="img" aria-label="{escape(title)}">']
    for i, (label, v) in enumerate(zip(labels, values, strict=True)):
        y = top + i * (row + gap)
        w = max(2, plot * v / vmax)
        name = label if len(label) <= 32 else label[:31] + "…"
        parts.append(
            f'<g class="mark"><title>{escape(label)}: {_fmt(v)}{escape(unit)}</title>'
            f'<rect x="{left - 210}" y="{y}" width="{width - 20}" height="{row}" class="hit"/>'
            f'<text x="{left - 8}" y="{y + row / 2 + 4}" text-anchor="end" class="label">{escape(name)}</text>'
            f'<path d="M{left},{y + 3} h{w - 4} a4,4 0 0 1 4,4 v{row - 14} a4,4 0 0 1 -4,4 h{-(w - 4)} z" class="bar"/>'
            f'<text x="{left + w + 6}" y="{y + row / 2 + 4}" class="value">{_fmt(v)}{escape(unit)}</text></g>'
        )
    parts.append("</svg>")
    return "".join(parts)


def line(labels: list[str], values: list[float], title: str, width: int = 640, height: int = 240) -> str:
    """One line over time with recessive gridlines; first/last points labelled."""
    if not values:
        return f'<p class="empty">{escape(title)}: no data yet.</p>'
    left, right, top, bottom = 48, 16, 12, 28
    pw, ph = width - left - right, height - top - bottom
    vmax = _nice_max(max(values))
    n = len(values)

    def xy(i: int, v: float) -> tuple[float, float]:
        x = left + (pw * i / (n - 1) if n > 1 else pw / 2)
        return round(x, 1), round(top + ph - ph * v / vmax, 1)

    parts = [f'<svg class="chart" viewBox="0 0 {width} {height}" role="img" aria-label="{escape(title)}">']
    for k in range(5):
        gy = top + ph - ph * k / 4
        parts.append(
            f'<line x1="{left}" x2="{width - right}" y1="{gy}" y2="{gy}" class="grid"/>'
            f'<text x="{left - 6}" y="{gy + 4}" text-anchor="end" class="axis">{_fmt(vmax * k / 4)}</text>'
        )
    pts = [xy(i, v) for i, v in enumerate(values)]
    parts.append('<polyline class="line" points="' + " ".join(f"{x},{y}" for x, y in pts) + '"/>')
    for i in sorted({0, n - 1}):
        x, _ = pts[i]
        anchor = "start" if i == 0 else "end"
        parts.append(f'<text x="{x}" y="{height - 8}" text-anchor="{anchor}" class="axis">{escape(labels[i])}</text>')
    for (x, y), label, v in zip(pts, labels, values, strict=True):
        parts.append(
            f'<g class="mark"><title>{escape(label)}: {_fmt(v)}</title>'
            f'<rect x="{x - pw / (2 * n)}" y="{top}" width="{max(pw / n, 4)}" height="{ph}" class="hit"/>'
            f'<circle cx="{x}" cy="{y}" r="4" class="dot"/></g>'
        )
    parts.append("</svg>")
    return "".join(parts)
