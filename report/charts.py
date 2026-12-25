"""Draw the charts as SVG files, one for light and one for dark pages."""
import math, os
from html import escape

THEMES = {
    'light': dict(bg='#ffffff', text='#191919', soft='#5c5c5c', grid='#e6e6e6', axis='#bdbdbd', own='#257de0', other='#8a8a8a',
                  win=('#b6d5f8', '#6aabf1', '#1b64be'), tie='#efefef', lose=('#f9cfcf', '#f09a9a', '#c93637'), band='#f3f3f3',
                  levels=('#84b9f3', '#519ced', '#2370cd', '#0f4a96')),
    'dark': dict(bg='#0d1117', text='#efefef', soft='#a3a3a3', grid='#262c34', axis='#4a525c', own='#338ced', other='#8d949e',
                 win=('#17395f', '#1f5ea6', '#519ced'), tie='#2a3038', lose=('#5a2427', '#96383a', '#eb6263'), band='#171c23',
                 levels=('#b6d5f8', '#6aabf1', '#338ced', '#1b64be')),
}
FONT = "system-ui, -apple-system, 'Segoe UI', Roboto, 'Helvetica Neue', Arial, sans-serif"


class Svg:
    def __init__(self, width, height, theme, title, about):
        self.w, self.h, self.t = width, height, theme
        self.parts = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" width="{width}" height="{height}" role="img" '
                      f'aria-label="{escape(title)}" font-family="{escape(FONT)}"><title>{escape(title)}</title><desc>{escape(about)}</desc>'
                      f'<rect width="{width}" height="{height}" fill="{theme["bg"]}"/>']

    def text(self, x, y, s, size=12, color=None, anchor='start', weight=400):
        self.parts.append(f'<text x="{x:.1f}" y="{y:.1f}" font-size="{size}" fill="{color or self.t["text"]}" text-anchor="{anchor}" font-weight="{weight}">{escape(s)}</text>')

    def line(self, x1, y1, x2, y2, color, width=1, dash=''):
        self.parts.append(f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" stroke="{color}" stroke-width="{width}"' + (f' stroke-dasharray="{dash}"' if dash else '') + '/>')

    def path(self, points, color, width=2):
        self.parts.append(f'<polyline points="{" ".join(f"{x:.1f},{y:.1f}" for x, y in points)}" fill="none" stroke="{color}" stroke-width="{width}" stroke-linejoin="round" stroke-linecap="round"/>')

    def rect(self, x, y, w, h, color, radius=0):
        self.parts.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="{h:.1f}" rx="{radius}" fill="{color}"/>')

    def mark(self, x, y, shape, color, r=5):
        ring = f'fill="{color}" stroke="{self.t["bg"]}" stroke-width="2" paint-order="stroke"'
        pts = {'square': [(-.9, -.9), (.9, -.9), (.9, .9), (-.9, .9)], 'diamond': [(0, -1.3), (1.3, 0), (0, 1.3), (-1.3, 0)],
               'up': [(0, -1.2), (1.15, .9), (-1.15, .9)], 'down': [(0, 1.2), (1.15, -.9), (-1.15, -.9)]}
        if shape == 'circle':
            self.parts.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="{r}" {ring}/>')
        elif shape == 'cross':
            self.parts.append(f'<path d="M{x - r:.1f},{y - r:.1f}L{x + r:.1f},{y + r:.1f}M{x - r:.1f},{y + r:.1f}L{x + r:.1f},{y - r:.1f}" stroke="{color}" stroke-width="2.5" fill="none"/>')
        else:
            self.parts.append(f'<polygon points="{" ".join(f"{x + a * r:.1f},{y + b * r:.1f}" for a, b in pts[shape])}" {ring}/>')

    def save(self, path):
        with open(path, 'w') as f:
            f.write('\n'.join(self.parts) + '\n</svg>\n')


def draw(folder, name, width, height, title, about, body):
    for mode, theme in THEMES.items():
        svg = Svg(width, height, theme, title, about)
        body(svg, theme)
        svg.save(os.path.join(folder, f'{name}-{mode}.svg'))


SHAPES = {'ndelta': 'circle', 'zstd': 'square', 'hdiffz': 'diamond', 'brotli': 'up', 'xdelta3': 'down', 'bsdiff': 'cross', 'zucchini': 'cross', 'recompress': 'cross'}


def place_labels(wanted, taken, box):
    """Put every label beside its point where it hits no other label or point -> [(x, y, anchor, text, bold, leader)]."""
    out = []
    for x, y, s, bold, size in wanted:
        w, h = len(s) * size * .56, size
        best = None
        for dist in (9, 13, 18, 25, 34):
            for dx, dy, anchor in ((1, .35, 'start'), (-1, .35, 'end'), (0, -.9, 'middle'), (0, 1.45, 'middle'), (.75, -.6, 'start'),
                                   (-.75, -.6, 'end'), (.75, 1.3, 'start'), (-.75, 1.3, 'end')):
                lx, ly = x + dx * dist, y + (dy * dist if dy not in (.35,) else .35 * size)
                left = lx if anchor == 'start' else lx - w if anchor == 'end' else lx - w / 2
                r = (left - 1, ly - h * .85, left + w + 1, ly + h * .25)
                hits = sum(r[0] < b[2] and r[2] > b[0] and r[1] < b[3] and r[3] > b[1] for b in taken)
                hits += 10 * (r[0] < box[0] or r[2] > box[2] or r[1] < box[1] or r[3] > box[3])
                if best is None or hits < best[0]:
                    best = (hits, lx, ly, anchor, r, dist)
            if best[0] == 0:
                break
        taken.append(best[4])
        out.append((best[1], best[2], best[3], s, bold, (x, y) if best[5] > 18 else None))
    return out


def tradeoff_panel(svg, t, x0, y0, w, h, heading, x_title, y_title, series, x_ticks, y_ticks, x_range, y_range):
    """One panel of patch size (down is smaller) against time (left is faster). series: {tool: [(label, time, size)]}"""
    lx = [math.log10(v) for v in x_range]
    X = lambda v: x0 + (math.log10(v) - lx[0]) / (lx[1] - lx[0]) * w
    Y = lambda v: y0 + h - (v - y_range[0]) / (y_range[1] - y_range[0]) * h
    svg.text(x0, y0 - 14, heading, 14, weight=600)
    for v, s in x_ticks:
        svg.line(X(v), y0, X(v), y0 + h, t['grid'])
        svg.text(X(v), y0 + h + 17, s, 11, t['soft'], 'middle')
    for v, s in y_ticks:
        svg.line(x0, Y(v), x0 + w, Y(v), t['grid'])
        svg.text(x0 - 7, Y(v) + 4, s, 11, t['soft'], 'end')
    svg.line(x0, y0 + h, x0 + w, y0 + h, t['axis'])
    svg.text(x0 + w / 2, y0 + h + 36, x_title, 12, t['soft'], 'middle')
    if y_title:
        svg.text(x0 - 7, y0 - 14, y_title, 11, t['soft'], 'end')
    order = sorted(series, key=lambda s: s == 'ndelta')
    taken, wanted = [], []
    for tool in order:
        pts = [(X(a), Y(b)) for _, a, b in series[tool]]
        for (xa, ya), (xb, yb) in zip(pts, pts[1:]):  # labels keep off the lines too
            n = max(1, int(math.hypot(xb - xa, yb - ya) / 7))
            taken += [(xa + (xb - xa) * i / n - 1.5, ya + (yb - ya) * i / n - 1.5, xa + (xb - xa) * i / n + 1.5, ya + (yb - ya) * i / n + 1.5) for i in range(n + 1)]
        if len(pts) > 1:
            svg.path(pts, t['own'] if tool == 'ndelta' else t['other'], 2.5 if tool == 'ndelta' else 1.25)
    for tool in order:
        for label, a, b in series[tool]:
            svg.mark(X(a), Y(b), SHAPES[tool], t['own'] if tool == 'ndelta' else t['other'], 5.5 if tool == 'ndelta' else 4.5)
            taken.append((X(a) - 6, Y(b) - 6, X(a) + 6, Y(b) + 6))
    for tool in reversed(order):
        for label, a, b in series[tool]:
            wanted.append((X(a), Y(b), label, tool == 'ndelta', 11.5 if tool == 'ndelta' else 10.5))
    for x, y, anchor, s, bold, leader in place_labels(wanted, taken, (x0 - 4, y0 - 6, x0 + w + 8, y0 + h - 2)):
        if leader:
            svg.line(leader[0], leader[1], x, y - 4, t['axis'])
        svg.text(x, y, s, 11.5 if bold else 10.5, t['text'] if bold else t['soft'], anchor, 600 if bold else 400)


def winner_grid(svg, t, x0, y0, cell_w, cell_h, rows, columns, cells):
    """cells[row][column] = (first line, second line, ndelta's time / best other time)"""
    for c, name in enumerate(columns):
        svg.text(x0 + c * cell_w + cell_w / 2, y0 - 9, name, 12, t['soft'], 'middle')
    for r, name in enumerate(rows):
        y = y0 + r * cell_h
        svg.text(x0 - 10, y + cell_h / 2 + 4, name, 12.5, anchor='end')
        for c in range(len(columns)):
            first, second, ratio = cells[r][c]
            gain = max(ratio, 1 / ratio)
            step = 0 if gain < 1.25 else 1 if gain < 2 else 2
            fill = t['tie'] if .9 <= ratio <= 1 / .9 else (t['win'] if ratio < 1 else t['lose'])[step]
            svg.rect(x0 + c * cell_w + 1, y + 1, cell_w - 2, cell_h - 2, fill, 3)
            lum = sum(k * (int(fill[i:i + 2], 16) / 255) ** 2.2 for k, i in ((.2126, 1), (.7152, 3), (.0722, 5)))
            ink = '#191919' if lum > .26 else '#ffffff'
            svg.text(x0 + (c + .5) * cell_w, y + cell_h / 2 - 2, first, 12, ink, 'middle', 600)
            svg.text(x0 + (c + .5) * cell_w, y + cell_h / 2 + 12, second, 10.5, ink, 'middle')
