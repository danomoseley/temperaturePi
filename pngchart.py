#!/usr/bin/env python3
"""Draw the PNG graphs (phone widgets) with Pillow, from the chart data export_data.py builds.

Replaces `rrdtool graph` (graphs.py) for the files listed in config['png_graphs']. The data is the
same dict the browser-drawn page gets (export_data.buildChartData), so a PNG costs no extra RRD reads.
Layout follows the old rrdtool graphs: a 1024x500 plot, title above, and a legend with each sensor's
NOW, MIN, MAX and AVG; the legend font shrinks when long sensor names would run off the edge.

    pngchart.py data/temp_day.json out.png [--mobile]     draw one from an exported file (testing)
"""
import math
import os
import sys
import time
from datetime import datetime

from PIL import Image, ImageDraw, ImageFont

FONT_PATHS = ['/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf',
              '/usr/share/fonts/TTF/DejaVuSansMono.ttf']

# PNG filename part -> export range, and the title wording graphs.py used.
RANGE_FILES = {'daily': 'day', 'weekly': 'week', 'monthly': 'month', 'yearly': 'year'}
RANGE_TITLES = {'day': '%s Last 24 Hours', 'week': 'Weekly %s', 'month': 'Monthly %s', 'year': 'Yearly %s'}

# Sizes: (title, axis, legend, unit) font points and line width; mobile is the phone-widget size.
SIZES = {
    False: {'title': 12, 'axis': 8, 'legend': 10, 'unit': 8, 'line': 2},
    True: {'title': 30, 'axis': 17, 'legend': 29, 'unit': 20, 'line': 8},
}
PLOT_W, PLOT_H = 1024, 500

BACK = (243, 243, 243)
CANVAS = (255, 255, 255)
FRAME = (200, 200, 200)
TEXT = (0, 0, 0)
MINOR_GRID = (222, 222, 222)
MAJOR_GRID = (255, 175, 175)
AXIS = (140, 0, 0)


def parseFilename(filename):
    """'temp_daily_mobile.png' -> ('temp', 'day', True); None if it isn't a graph filename."""
    if not filename.endswith('.png'):
        return None
    parts = filename[:-4].split('_')
    mobile = parts[-1] == 'mobile'
    if mobile:
        parts = parts[:-1]
    if len(parts) < 2 or parts[-1] not in RANGE_FILES:
        return None
    return '_'.join(parts[:-1]), RANGE_FILES[parts[-1]], mobile


# rrdtool's font sizes are points at 100 dpi; Pillow's are pixels.
PT = 100 / 72


def font(size):
    for path in FONT_PATHS:
        if os.path.isfile(path):
            return ImageFont.truetype(path, int(round(size * PT)))
    return ImageFont.load_default()


def textWidth(draw, text, f):
    left, _, right, _ = draw.textbbox((0, 0), text, font=f)
    return right - left


def niceStep(span, target=8):
    """A 1/2/5 x 10^n step giving about `target` grid lines over span."""
    raw = span / target if span > 0 else 1
    power = 10 ** math.floor(math.log10(raw))
    for m in (1, 2, 5, 10):
        if m * power >= raw:
            return m * power
    return 10 * power


def yScale(values):
    """(low, high, step) for the y axis: whole steps around the data."""
    if not values:
        return 0, 1, 0.2
    lo, hi = min(values), max(values)
    if hi - lo < 1e-9:
        lo, hi = lo - 1, hi + 1
    step = niceStep(hi - lo)
    low = math.floor(lo / step) * step
    high = math.ceil(hi / step) * step
    if high - low < step * 2:
        high = low + step * 2
    return low, high, step


def timeGrid(range_name):
    """(minor seconds, major seconds, label strftime) for the x axis."""
    return {
        'day': (3600, 3 * 3600, '%H:%M'),     # the weekday at midnight (see render)
        'week': (6 * 3600, 86400, '%a %d'),
        'month': (86400, 7 * 86400, '%b %d'),
        'year': (7 * 86400, 0, '%b'),
    }[range_name]


def stats(values):
    """(now, min, max, avg) over the non-missing values; None when there are none."""
    vs = [v for v in values if v is not None]
    if not vs:
        return None
    return vs[-1], min(vs), max(vs), sum(vs) / len(vs)


def ticks(start, end, step):
    """Local-time-aligned tick times from start to end, every step seconds."""
    # Shift by the local UTC offset so 3-hour ticks land on 00:00, 03:00, ... local time.
    off = time.localtime(start).tm_gmtoff
    t = ((start + off) // step + 1) * step - off
    while t < end:
        yield t
        t += step


def monthTicks(start, end):
    d = datetime.fromtimestamp(start).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    while True:
        d = d.replace(year=d.year + 1, month=1) if d.month == 12 else d.replace(month=d.month + 1)
        t = d.timestamp()
        if t >= end:
            return
        yield t


def render(chart, path, mobile=True, title=None, footer_extra='', now=None):
    """Draw chart (an export_data.buildChartData dict) to a PNG at path."""
    size = {k: (v * PT if k != 'line' else v) for k, v in SIZES[bool(mobile)].items()}
    base = SIZES[bool(mobile)]
    f_title, f_axis, f_unit = font(base['title']), font(base['axis']), font(base['unit'])
    series = [s for s in chart['series'] if any(v is not None for v in s['values'])] or chart['series']
    decimals = chart.get('decimals', 1)
    unit = chart.get('unit', '')
    title = title or chart['title']
    now = now if now is not None else time.time()

    start, step = chart['start'], chart['step']
    n = max((len(s['values']) for s in series), default=0)
    end = start + step * max(n - 1, 1)

    # Legend rows: "Name:" then NOW MIN MAX AVG, right-aligned columns.
    rows = []
    for s in series:
        st = stats(s['values'])
        cells = ['%.*f%s' % (decimals, v, unit) if v is not None else 'nan' for v in (st or (None,) * 4)]
        rows.append((s, s['name'] + ':', cells))
    name_w_chars = max((len(r[1]) for r in rows), default=0) + 1
    col_chars = max([len(c) for r in rows for c in r[2]] + [3]) + 2
    legend_chars = name_w_chars + 4 * col_chars

    margin_left = int(size['unit'] * 2.2 + size['axis'] * 3.6)
    margin_right = int(size['axis'] * 1.8)
    width = margin_left + PLOT_W + margin_right

    # Shrink the legend font until the widest row fits (long sensor names).
    legend_pt = SIZES[bool(mobile)]['legend']
    probe = ImageDraw.Draw(Image.new('RGB', (1, 1)))
    box = int(legend_pt * PT * 0.9)
    while legend_pt > 8:
        f_legend = font(legend_pt)
        char_w = textWidth(probe, 'M' * 10, f_legend) / 10
        box = int(legend_pt * PT * 0.9)
        if box * 1.6 + legend_chars * char_w + 2 * margin_right <= width:
            break
        legend_pt -= 1
    f_legend = font(legend_pt)
    char_w = textWidth(probe, 'M' * 10, f_legend) / 10
    line_h = int(legend_pt * PT * 1.3)

    top = int(size['title'] * 3.1)
    plot_bottom = top + PLOT_H
    legend_top = plot_bottom + int(size['axis'] * 2.6)
    height = legend_top + line_h * (len(rows) + 2) + int(legend_pt * PT * 0.5)

    im = Image.new('RGB', (width, height), BACK)
    d = ImageDraw.Draw(im)
    d.rectangle([0, 0, width - 1, height - 1], outline=FRAME, width=2)
    x0, x1, y0, y1 = margin_left, margin_left + PLOT_W, top, plot_bottom
    d.rectangle([x0, y0, x1, y1], fill=CANVAS)

    tw = textWidth(d, title, f_title)
    d.text(((width - tw) / 2, int(size['title'] * 0.9)), title, font=f_title, fill=TEXT)

    # Vertical label, rotated.
    label = chart.get('label', '')
    if label:
        lw = textWidth(d, label, f_unit) + 4
        lh = int(size['unit'] * 1.4)
        tmp = Image.new('RGBA', (lw, lh), BACK + (0,))
        ImageDraw.Draw(tmp).text((2, 0), label, font=f_unit, fill=TEXT)
        tmp = tmp.rotate(90, expand=True)
        im.paste(tmp, (int(size['unit'] * 0.2), int(y0 + (PLOT_H - lw) / 2)), tmp)

    all_values = [v for s in series for v in s['values'] if v is not None]
    low, high, ystep = yScale(all_values)
    def X(t):
        return x0 + (t - start) / (end - start) * PLOT_W
    def Y(v):
        return y1 - (v - low) / (high - low) * PLOT_H

    # Grid: minor lines, then major lines and labels.
    minor, major, fmt = timeGrid(chart['range'])
    for t in ticks(start, end, minor):
        d.line([X(t), y0, X(t), y1], fill=MINOR_GRID, width=1)
    sub = ystep / (5 if ystep * 10 ** 6 % 5 == 0 else 2)
    v = low
    while v <= high + 1e-9:
        d.line([x0, Y(v), x1, Y(v)], fill=MINOR_GRID, width=1)
        v += sub
    label_ticks = list(monthTicks(start, end)) if chart['range'] == 'year' else list(ticks(start, end, major))
    last_right = -1
    for t in label_ticks:
        d.line([X(t), y0, X(t), y1], fill=MAJOR_GRID, width=1)
        when = datetime.fromtimestamp(t)
        text = when.strftime('%a' if chart['range'] == 'day' and when.hour == 0 else fmt)
        w = textWidth(d, text, f_axis)
        left = X(t) - w / 2
        if left > x0 and left + w < x1 + margin_right and left > last_right + size['axis']:
            d.text((left, y1 + int(size['axis'] * 0.4)), text, font=f_axis, fill=TEXT)
            last_right = left + w
    v = low
    ydec = max(0, -int(math.floor(math.log10(ystep)))) if ystep < 1 else 0
    while v <= high + 1e-9:
        d.line([x0, Y(v), x1, Y(v)], fill=MAJOR_GRID, width=1)
        text = '%.*f' % (ydec, v)
        w = textWidth(d, text, f_axis)
        d.text((x0 - w - int(size['axis'] * 0.5), Y(v) - size['axis'] * 0.6), text, font=f_axis, fill=TEXT)
        v += ystep
    d.line([x0, y0, x0, y1], fill=AXIS, width=1)
    d.line([x0, y1, x1, y1], fill=AXIS, width=1)

    # Lines, broken where readings are missing.
    for s in series:
        color = s.get('color') or '#000000'
        run = []
        for i, val in enumerate(s['values']):
            if val is None:
                if len(run) > 1:
                    d.line(run, fill=color, width=size['line'], joint='curve')
                elif len(run) == 1:
                    r = size['line'] / 2
                    d.ellipse([run[0][0] - r, run[0][1] - r, run[0][0] + r, run[0][1] + r], fill=color)
                run = []
            else:
                run.append((X(start + i * step), Y(val)))
        if len(run) > 1:
            d.line(run, fill=color, width=size['line'], joint='curve')
        elif len(run) == 1:
            r = size['line'] / 2
            d.ellipse([run[0][0] - r, run[0][1] - r, run[0][0] + r, run[0][1] + r], fill=color)

    # Legend.
    lx = int(margin_right + box * 1.6)
    def col_right(i):
        return lx + (name_w_chars + col_chars * (i + 1)) * char_w
    y = legend_top
    for i, head in enumerate(('NOW', 'MIN', 'MAX', 'AVG')):
        d.text((col_right(i) - textWidth(d, head, f_legend), y), head, font=f_legend, fill=TEXT)
    y += line_h
    for s, name, cells in rows:
        by = y + (legend_pt * PT * 1.15 - box) / 2
        d.rectangle([margin_right, by, margin_right + box, by + box], fill=s.get('color') or '#000000',
                    outline=TEXT)
        d.text((lx, y), name, font=f_legend, fill=TEXT)
        for i, cell in enumerate(cells):
            d.text((col_right(i) - textWidth(d, cell, f_legend), y), cell, font=f_legend, fill=TEXT)
        y += line_h
    stamp = datetime.fromtimestamp(now).strftime('%m/%d/%y %I:%M ').replace(' 0', '  ')
    stamp += datetime.fromtimestamp(now).strftime('%p').lower()
    d.text((margin_right, y), stamp + footer_extra, font=f_legend, fill=TEXT)

    tmp_path = path + '.tmp'
    im.save(tmp_path, 'PNG', optimize=False)
    os.replace(tmp_path, path)


def graphTitle(chart_id, chart_title, range_name, site_display_name=None):
    """Title as graphs.py made it: site name first, except the lake charts (shared between sites)."""
    title = RANGE_TITLES[range_name] % chart_title
    if site_display_name and chart_id not in ('lake_temp', 'wind_speed'):
        title = '%s %s' % (site_display_name, title)
    return title


if __name__ == '__main__':
    import json
    if len(sys.argv) < 3:
        sys.exit(__doc__.split('\n\n')[-1])
    with open(sys.argv[1]) as f:
        data = json.load(f)
    render(data, sys.argv[2], mobile='--mobile' in sys.argv,
           title=graphTitle(data['id'], data['title'], data['range']))
    print('wrote', sys.argv[2])
