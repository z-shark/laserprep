# -*- coding: utf-8 -*-
"""
LaserPrep — підготовка DXF для лазерного різання.

Бере деталювання (DWG/DXF) і, якщо є, збиральне креслення (DWG/DXF),
переносить зі збирального отвори, яких немає в деталюванні,
і розкладає все на шари:
    1_GRAV   — гравіювання (хрестики, контури дрібних пазів)
    1_PIERCE — пробивка (точка Ø0,5 замість кернення)
    2_CUT    — різання
Плюс картинка-превʼю і текстовий звіт з попередженнями.

Запуск:  python laserprep.py ФАЙЛ1 [ФАЙЛ2 ...] [--t ТОВЩИНА] [--no-open]
"""
import sys, os, re, math, shutil, subprocess, tempfile, datetime
from collections import Counter, defaultdict

import ezdxf
from ezdxf import recover
from shapely.geometry import LineString, Polygon, Point
from shapely.ops import polygonize, unary_union

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)

STD_SCALES = [1, 2, 2.5, 4, 5, 10, 15, 20, 25, 40, 50, 0.5, 0.25, 0.2, 0.1]
TOL = 0.3          # мм — допуск збігу положень
EXCL_LAYER = re.compile(r'штамп|размер|розмір|dim|оси$|^оси|осев|осьов|center|текст|text|штрих|hatch|'
                        r'defpoints|рамк|frame|form|^am_\d|viewport|таблиц', re.I)
CENTER_LT = re.compile(r'center|dashdot|осев|iso0?4|iso0?8|iso10|axis', re.I)
HIDDEN_LT = re.compile(r'hidden|iso0?2|dashed|штрих|невид', re.I)


# ───────────────────────── налаштування ─────────────────────────
DEFAULTS = {
    'розмітка': 'хрестик',          # хрестик / пробивка / хрестик+пробивка
    'хрестик_мм': '10',
    'різати_діаметри': '',          # напр. 12.5; 20
    'шар_гравіювання': '1_GRAV',
    'шар_пробивки': '1_PIERCE',
    'шар_різання': '2_CUT',
    'відкривати_превʼю': 'так',
    'k_фактор': '0.4',
    'різати_від_частки_товщини': '1.0',
    'пази_різати_від_мм': '0',
}


def load_settings():
    s = dict(DEFAULTS)
    p = os.path.join(ROOT, 'налаштування.txt')
    if os.path.exists(p):
        for line in open(p, encoding='utf-8-sig'):
            line = line.split('#', 1)[0].strip()
            if '=' in line:
                k, v = line.split('=', 1)
                s[k.strip().lower().replace("'", 'ʼ')] = v.strip()
    s['_cut_d'] = [float(x.replace(',', '.')) for x in re.findall(r'\d+(?:[.,]\d+)?', s.get('різати_діаметри', ''))]
    m = s.get('розмітка', 'хрестик').lower()
    s['_cross'] = 'хрест' in m
    s['_pierce'] = 'проб' in m
    if not (s['_cross'] or s['_pierce']):
        s['_cross'] = True
    def num(key, default):
        try:
            return float(str(s.get(key, default)).replace(',', '.').split()[0])
        except (ValueError, IndexError):
            return default
    s['_cross_mm'] = num('хрестик_мм', 10.0)
    s['_ratio'] = num('різати_від_частки_товщини', 1.0)
    s['_slot_cut'] = num('пази_різати_від_мм', 0.0)
    return s


# ───────────────────────── читання файлів ─────────────────────────
def find_dwg2dxf():
    env = os.environ.get('LASERPREP_DWG2DXF')
    if env and os.path.exists(env):
        return env
    for base in (os.path.join(ROOT, 'libredwg'), ROOT):
        for dp, dn, fn in os.walk(base):
            for f in fn:
                if f.lower() in ('dwg2dxf.exe', 'dwg2dxf'):
                    return os.path.join(dp, f)
    return shutil.which('dwg2dxf')


def ascii_tmpdir():
    for cand in (os.path.join(ROOT, 'tmp'), r'C:\laserprep_tmp', tempfile.gettempdir()):
        try:
            cand.encode('ascii')
            os.makedirs(cand, exist_ok=True)
            return cand
        except Exception:
            continue
    return tempfile.mkdtemp()


def read_drawing(path):
    """Повертає ezdxf-документ. DWG спершу конвертується через LibreDWG."""
    if path.lower().endswith('.dxf'):
        doc, _ = recover.readfile(path)
        return doc
    exe = find_dwg2dxf()
    if not exe:
        raise RuntimeError('Не знайдено програму dwg2dxf (LibreDWG). Запустіть «Встановити.bat».')
    tmp = ascii_tmpdir()
    stamp = datetime.datetime.now().strftime('%H%M%S%f')
    src = os.path.join(tmp, f'in_{stamp}.dwg')
    dst = os.path.join(tmp, f'in_{stamp}.dxf')
    shutil.copyfile(path, src)
    env = dict(os.environ)
    exedir = os.path.dirname(exe)
    env['PATH'] = exedir + os.pathsep + env.get('PATH', '')
    env['LD_LIBRARY_PATH'] = exedir + os.pathsep + env.get('LD_LIBRARY_PATH', '')
    r = subprocess.run([exe, '-y', '-o', dst, src], capture_output=True, env=env,
                       creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    if not os.path.exists(dst) or os.path.getsize(dst) < 100:
        raise RuntimeError('Не вдалося прочитати DWG: ' + os.path.basename(path) +
                           '\n' + r.stderr.decode('utf-8', 'replace')[-500:])
    doc, _ = recover.readfile(dst)
    for f in (src, dst):
        try:
            os.remove(f)
        except OSError:
            pass
    return doc


def lt_of(e, doc):
    lt = e.dxf.get('linetype', 'BYLAYER') or 'BYLAYER'
    if lt.upper() == 'BYLAYER':
        try:
            lt = doc.layers.get(e.dxf.layer).dxf.linetype
        except Exception:
            lt = ''
    return lt or ''


def iter_flat(layout, depth=0):
    for e in layout:
        t = e.dxftype()
        if t == 'INSERT' and depth < 4:
            try:
                for v in e.virtual_entities():
                    if v.dxftype() == 'INSERT':
                        yield from iter_flat([v], depth + 1)
                    else:
                        yield v
            except Exception:
                pass
        elif t in ('LWPOLYLINE', 'POLYLINE'):
            try:
                yield from e.virtual_entities()
            except Exception:
                pass
        else:
            yield e


def prims_of(layout, doc):
    """Геометричні примітиви: лінії, дуги, кола (без розмірів, осьових, тексту)."""
    out = []
    for e in iter_flat(layout):
        t = e.dxftype()
        if t not in ('LINE', 'ARC', 'CIRCLE'):
            continue
        layer = e.dxf.get('layer', '0')
        if EXCL_LAYER.search(layer):
            continue
        lt = lt_of(e, doc)
        if CENTER_LT.search(lt):
            continue
        hidden = bool(HIDDEN_LT.search(lt))
        if t == 'LINE':
            a, b = e.dxf.start, e.dxf.end
            if math.dist((a.x, a.y), (b.x, b.y)) < 1e-6:
                continue
            out.append(dict(t='L', a=(a.x, a.y), b=(b.x, b.y), layer=layer, hid=hidden))
        elif t == 'ARC':
            c = e.dxf.center
            out.append(dict(t='A', c=(c.x, c.y), r=e.dxf.radius, s=e.dxf.start_angle % 360,
                            e=e.dxf.end_angle % 360, layer=layer, hid=hidden))
        else:
            c = e.dxf.center
            out.append(dict(t='C', c=(c.x, c.y), r=e.dxf.radius, layer=layer, hid=hidden))
    return out


def texts_of(doc):
    res = []
    for lay in [doc.modelspace()] + [l for l in doc.layouts if l.name != 'Model']:
        for e in lay.query('TEXT MTEXT'):
            try:
                res.append(e.plain_text() if e.dxftype() == 'MTEXT' else e.dxf.text)
            except Exception:
                pass
    for b in doc.blocks:
        if b.name.startswith('*D'):
            for e in b.query('TEXT MTEXT'):
                try:
                    res.append(e.plain_text() if e.dxftype() == 'MTEXT' else e.dxf.text)
                except Exception:
                    pass
    return res


def snap_scale(v):
    best = min(STD_SCALES, key=lambda s: abs(v / s - 1))
    return best if abs(v / best - 1) < 0.02 else None


def layout_scale(layout, doc):
    """Масштаб = показане число на розмірі / виміряна довжина на аркуші."""
    votes = Counter()
    for e in layout.query('DIMENSION'):
        try:
            m = e.get_measurement()
            if not isinstance(m, (int, float)) or m <= 0.5:
                continue
            txt = ''
            blk = doc.blocks.get(e.dxf.geometry) if e.dxf.hasattr('geometry') else None
            if blk is not None:
                for t in blk.query('MTEXT TEXT'):
                    txt = t.plain_text() if t.dxftype() == 'MTEXT' else t.dxf.text
                    break
            if not txt:
                txt = e.dxf.get('text', '')
            mm = re.search(r'(\d+(?:[.,]\d+)?)', txt.replace('%%c', '').replace('Ø', ''))
            if not mm:
                continue
            v = float(mm.group(1).replace(',', '.'))
            if e.dimtype & 7 in (2, 5):   # кутові
                continue
            sc = snap_scale(v / m)
            if sc:
                votes[sc] += 1
        except Exception:
            continue
    if votes:
        return votes.most_common(1)[0][0], sum(votes.values()), [v for v, _ in votes.most_common()]
    return None, 0, []


def pick_layout(doc):
    best, bestn = doc.modelspace(), -1
    for lay in [doc.modelspace()] + [l for l in doc.layouts if l.name != 'Model']:
        n = len(prims_of(lay, doc))
        if n > bestn:
            best, bestn = lay, n
    return best, bestn


def load(path):
    doc = read_drawing(path)
    lay, n = pick_layout(doc)
    sc, nv, allsc = layout_scale(lay, doc)
    if sc is None:
        sc = 1.0
        for t in texts_of(doc):
            m = re.fullmatch(r'\s*(\d+(?:[.,]\d+)?)\s*:\s*(\d+(?:[.,]\d+)?)\s*', t or '')
            if m:
                a, b = float(m.group(1).replace(',', '.')), float(m.group(2).replace(',', '.'))
                if a > 0 and b > 0:
                    sc = b / a
                    break
    texts = texts_of(doc)
    is_asm = any(re.search(r'\bСБ\b|сборочн|складальн', t or '', re.I) for t in texts)
    prims = [scale_prim(p, sc) for p in prims_of(lay, doc)]
    tpts = []
    for e in iter_flat(lay):
        if e.dxftype() in ('TEXT', 'MTEXT'):
            try:
                ip = e.dxf.insert
                tpts.append((ip.x * sc, ip.y * sc))
            except Exception:
                pass
    return dict(path=path, doc=doc, prims=prims, scale=sc, scale_votes=nv, scales=allsc, texts=texts, tpts=tpts,
                is_asm=is_asm, n=n, name=os.path.splitext(os.path.basename(path))[0])


def scale_prim(p, s):
    q = dict(p)
    if p['t'] == 'L':
        q['a'] = (p['a'][0] * s, p['a'][1] * s)
        q['b'] = (p['b'][0] * s, p['b'][1] * s)
    else:
        q['c'] = (p['c'][0] * s, p['c'][1] * s)
        q['r'] = p['r'] * s
    return q


# ───────────────────────── геометрія ─────────────────────────
def arc_span(p):
    return (p['e'] - p['s']) % 360 or 360


def arc_pts(c, r, s, e, step=5):
    span = (e - s) % 360 or 360
    n = max(4, int(span / step) + 1)
    return [(c[0] + r * math.cos(math.radians(s + span * i / n)),
             c[1] + r * math.sin(math.radians(s + span * i / n))) for i in range(n + 1)]


def to_line(p):
    if p['t'] == 'L':
        return LineString([p['a'], p['b']])
    if p['t'] == 'A':
        return LineString(arc_pts(p['c'], p['r'], p['s'], p['e']))
    return LineString(arc_pts(p['c'], p['r'], 0, 360))


def bbox(p):
    if p['t'] == 'L':
        xs, ys = (p['a'][0], p['b'][0]), (p['a'][1], p['b'][1])
        return min(xs), min(ys), max(xs), max(ys)
    c, r = p['c'], p['r']
    if p['t'] == 'C':
        return c[0] - r, c[1] - r, c[0] + r, c[1] + r
    b = LineString(arc_pts(c, r, p['s'], p['e'])).bounds
    return b


def clusters(prims, gap=1.0):
    n = len(prims)
    par = list(range(n))

    def f(i):
        while par[i] != i:
            par[i] = par[par[i]]
            i = par[i]
        return i
    bbs = [bbox(p) for p in prims]
    order = sorted(range(n), key=lambda i: bbs[i][0])
    active = []
    for i in order:
        bi = bbs[i]
        active = [j for j in active if bbs[j][2] + gap >= bi[0]]
        for j in active:
            bj = bbs[j]
            if bj[1] - gap <= bi[3] and bi[1] - gap <= bj[3]:
                a, b = f(i), f(j)
                if a != b:
                    par[a] = b
        active.append(i)
    g = defaultdict(list)
    for i in range(n):
        g[f(i)].append(i)
    return list(g.values())


def snap_lines(lines, tol=0.05):
    """Зводить майже-збіжні кінці ліній в одну точку (креслення рідко ідеально замкнуті)."""
    reps = []
    grid = defaultdict(list)

    def rep(pt):
        gx, gy = int(pt[0] // tol), int(pt[1] // tol)
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for q in grid.get((gx + dx, gy + dy), ()):
                    if math.dist(q, pt) <= tol:
                        return q
        grid[(gx, gy)].append(pt)
        return pt
    out = []
    for ls in lines:
        cs = list(ls.coords)
        cs[0], cs[-1] = rep(cs[0]), rep(cs[-1])
        if len(cs) >= 2 and not (len(cs) == 2 and cs[0] == cs[1]):
            out.append(LineString(cs))
    return out


def faces(lines):
    try:
        merged = unary_union(snap_lines(lines))
        return [p for p in polygonize(merged) if p.area > 1e-3]
    except Exception:
        return []


def main_view(prims, tpts=()):
    """Знаходить головний вид деталі: найбільший замкнутий контур, усередині якого
    не лежать інші види (такий контур — рамка аркуша)."""
    vis = [p for p in prims if not p['hid']]
    cands = []
    for idx in clusters(vis):
        if len(idx) < 3:
            continue
        ps = [vis[i] for i in idx]
        fs = faces([to_line(p) for p in ps])
        if not fs:
            continue
        u = unary_union(fs)
        if u.geom_type != 'Polygon':
            u = max(u.geoms, key=lambda g: g.area)
        cands.append((Polygon(u.exterior), ps))
    best = None
    for outer, ps in cands:
        inside = sum(1 for o2, _ in cands if o2 is not outer and outer.contains(o2.representative_point())
                     and o2.area < 0.6 * outer.area)
        # рамка аркуша: прямокутник, усередині якого інші види і надписи штампа
        is_rect = abs(outer.area - outer.envelope.area) < 0.01 * outer.envelope.area
        ntxt = sum(1 for x, y in tpts if outer.contains(Point(x, y)))
        if inside >= 1 and is_rect and ntxt >= 5:
            continue
        if best is None or outer.area > best[0].area:
            best = (outer, ps)
    return best


DIAM_RE = re.compile(r'(?:%%[cC]|Ø|∅|\\U\+2205|⌀)\s*(\d+(?:[.,]\d+)?)')


def revolved_diameter(part, outer):
    """Тіло обертання, намальоване тільки в розрізі: вузький вид, довга сторона = розмір «Ø»."""
    x0, y0, x1, y1 = outer.bounds
    a, b = sorted((x1 - x0, y1 - y0))
    if a > 0.4 * b:
        return None
    for t in part.get('texts', []):
        for m in DIAM_RE.finditer(t or ''):
            d = float(m.group(1).replace(',', '.'))
            if abs(d - b) < 0.6:
                return d
    return None


def on_ring(p, ring, tol=0.05):
    ls = to_line(p)
    return ring.buffer(tol).contains(ls)


def circle_feats(prims):
    return [(p['c'][0], p['c'][1], p['r']) for p in prims if p['t'] in ('C', 'A') and p['r'] > 0.2]


def stamp_thickness(texts):
    """Товщина з графи «матеріал»: «Б-ПН-2 ГОСТ 19903», «Лист 16 ГОСТ…», «S=8», «δ8»."""
    T = [(t or '').replace(',', '.') for t in texts]
    for t in T:
        m = re.search(r'ПН[-–\s]*(?:[А-ЯA-Z]{1,3}[-–\s]*)*(\d+(?:\.\d+)?)(?=\s|$)', t)
        if m:
            return float(m.group(1))
    for t in T:
        m = re.search(r'Лист\s+(\d+(?:\.\d+)?)\s*(?:мм)?\s*ГОСТ', t) or \
            re.search(r'(?:^|\s)(?:S|δ)\s*=?\s*(\d+(?:\.\d+)?)\s*(?:мм)?\s*$', t.strip())
        if m:
            return float(m.group(1))
    return None


def view_thickness(part):
    """Товщина з бокового виду: вузький прямокутник, довга сторона якого = габарит деталі."""
    try:
        pv = main_view(part['prims'], part.get('tpts', ()))
        if not pv:
            return None
        x0, y0, x1, y1 = pv[0].bounds
        dims = (x1 - x0, y1 - y0)
        vis = [p for p in part['prims'] if not p['hid'] and p['t'] == 'L']
        found = []
        fs = faces([to_line(p) for p in vis])
        u = unary_union([f.buffer(0.05) for f in fs]) if fs else None
        if u is not None:
            fs = fs + [Polygon(g.exterior).buffer(-0.05) for g in getattr(u, 'geoms', [u]) if g.geom_type == 'Polygon']
        for f in fs:
            if f.is_empty or f.geom_type != 'Polygon':
                continue
            bx0, by0, bx1, by1 = f.bounds
            a, b = sorted((bx1 - bx0, by1 - by0))
            if a < 0.5 or a > 40 or a > 0.3 * b:
                continue
            if pv[0].buffer(1).intersects(f):
                continue
            if b >= 0.5 * min(dims) and a < 0.15 * b and abs(f.area - a * b) < 0.02 * a * b + 1:
                found.append(round(a, 1))
        if found:
            from collections import Counter as _C
            return _C(found).most_common(1)[0][0]
    except Exception:
        pass
    return None


def detect_bends(prims, K=0.4):
    """Гнута деталь: на одному з видів є пари концентричних дуг (внутрішній і зовнішній радіус згину).
    Повертає (товщина, кількість згинів, довжина розгортки) або None."""
    vis = [p for p in prims if not p['hid']]
    best = None
    for idx in clusters(vis):
        ps = [vis[i] for i in idx]
        arcs = [p for p in ps if p['t'] == 'A']
        bends = []
        for i, a in enumerate(arcs):
            for b in arcs[i + 1:]:
                if math.dist(a['c'], b['c']) < 0.05 and 0.3 <= abs(a['r'] - b['r']) <= 30 and \
                        abs(arc_span(a) - arc_span(b)) < 1 and arc_span(a) < 180:
                    rin, rout = sorted((a['r'], b['r']))
                    bends.append((rin, rout - rin, math.radians(arc_span(a))))
        if not bends:
            continue
        t = round(Counter(round(b[1], 2) for b in bends).most_common(1)[0][0], 2)
        lines = [p for p in ps if p['t'] == 'L']
        tot = sum(math.dist(p['a'], p['b']) for p in lines if abs(math.dist(p['a'], p['b']) - t) > 0.01)
        dev = tot / 2 + sum(th * (rin + K * t) for rin, tt, th in bends)
        if best is None or len(bends) > best[1]:
            best = (t, len(bends), round(dev, 2))
    return best


# ───────────────────────── пошук виду на збиральному ─────────────────────────
def apply(T, x, y):
    th, mir, tx, ty = T
    if mir:
        y = -y
    c, s = math.cos(th), math.sin(th)
    return (c * x - s * y + tx, s * x + c * y + ty)


def invert(T, x, y):
    th, mir, tx, ty = T
    x, y = x - tx, y - ty
    c, s = math.cos(-th), math.sin(-th)
    x, y = c * x - s * y, s * x + c * y
    if mir:
        y = -y
    return x, y


class Grid:
    def __init__(self, feats, cell=5.0):
        self.cell, self.g = cell, defaultdict(list)
        for f in feats:
            self.g[(int(f[0] // cell), int(f[1] // cell))].append(f)

    def near(self, x, y, r, tol=TOL):
        cx, cy = int(x // self.cell), int(y // self.cell)
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for f in self.g.get((cx + dx, cy + dy), ()):
                    if abs(f[2] - r) <= max(0.06, 0.01 * r) and math.hypot(f[0] - x, f[1] - y) <= tol:
                        return f
        return None


def find_view(part_feats, asm_feats):
    """Шукає положення деталі на збиральному кресленні (поворот кратний 90°, дзеркало).
    Опорні елементи: центри кіл/дуг (x, y, r) і кути контуру (x, y, 0)."""
    import numpy as np
    if len(part_feats) < 2 or not asm_feats:
        return None, []
    grid = Grid(asm_feats)
    byr = Counter(round(f[2], 1) for f in asm_feats)
    rnd = [f for f in part_feats if f[2] > 0]
    pts = [f for f in part_feats if f[2] == 0]
    seeds = sorted(rnd, key=lambda f: (byr.get(round(f[2], 1), 0) or 1e9, -f[2]))[:5]
    if pts:
        ext = [min(pts, key=lambda f: f[0] + f[1]), max(pts, key=lambda f: f[0] + f[1]),
               min(pts, key=lambda f: f[0] - f[1]), max(pts, key=lambda f: f[0] - f[1])]
        for f in ext:
            if f not in seeds:
                seeds.append(f)
    pairs = []
    for i in range(len(seeds)):
        for j in range(i + 1, len(seeds)):
            if math.dist(seeds[i][:2], seeds[j][:2]) > 5:
                pairs.append((seeds[i], seeds[j]))
    # спершу пари з колами (їх мало на збиральному), потім — найдовші
    pairs.sort(key=lambda pr: ((pr[0][2] == 0) + (pr[1][2] == 0), -math.dist(pr[0][:2], pr[1][:2])))
    pairs = pairs[:15]
    AF = np.array([f[:3] for f in asm_feats], dtype=float)
    results = {}
    for p1, p2 in pairs:
        dp = math.dist(p1[:2], p2[:2])
        m1 = np.abs(AF[:, 2] - p1[2]) <= max(0.06, 0.01 * p1[2])
        m2 = np.abs(AF[:, 2] - p2[2]) <= max(0.06, 0.01 * p2[2])
        C1, C2 = AF[m1], AF[m2]
        if len(C1) == 0 or len(C2) == 0 or len(C1) * len(C2) > 2.5e7:
            continue
        for a1 in C1:
            d = np.hypot(C2[:, 0] - a1[0], C2[:, 1] - a1[1])
            for a2 in C2[np.abs(d - dp) <= TOL]:
                for mir in (False, True):
                    v1 = (p2[0] - p1[0], (p2[1] - p1[1]) * (-1 if mir else 1))
                    va = (a2[0] - a1[0], a2[1] - a1[1])
                    th = math.atan2(va[1], va[0]) - math.atan2(v1[1], v1[0])
                    q = round(th / (math.pi / 2))
                    if abs(th - q * math.pi / 2) > math.radians(0.5):
                        continue
                    th = (q % 4) * math.pi / 2
                    c, s_ = math.cos(th), math.sin(th)
                    y1 = -p1[1] if mir else p1[1]
                    tx, ty = a1[0] - (c * p1[0] - s_ * y1), a1[1] - (s_ * p1[0] + c * y1)
                    key = (q % 4, mir, round(tx, 0), round(ty, 0))
                    if key in results:
                        continue
                    T = (th, mir, tx, ty)
                    score = sum(1 for f in part_feats if grid.near(*apply(T, f[0], f[1]), f[2]))
                    results[key] = (score, T)
    if not results:
        return None, []
    ranked = sorted(results.values(), key=lambda r: (-r[0], r[1][1], r[1][0]))
    best = refine(ranked[0], part_feats, grid)
    return best, ranked


def refine(best, part_feats, grid):
    """Уточнює зсув за кутами контуру (середнє), повертає і розбіжності окремих елементів."""
    score, T = best
    pairs = []
    for f in part_feats:
        a = grid.near(*apply(T, f[0], f[1]), f[2])
        if a:
            pairs.append((f, a))
    corners = [(f, a) for f, a in pairs if f[2] == 0] or pairs
    if corners:
        dx = sum(a[0] - apply(T, f[0], f[1])[0] for f, a in corners) / len(corners)
        dy = sum(a[1] - apply(T, f[0], f[1])[1] for f, a in corners) / len(corners)
        T = (T[0], T[1], T[2] + dx, T[3] + dy)
    dev = []
    for f, a in pairs:
        x, y = apply(T, f[0], f[1])
        d = math.hypot(a[0] - x, a[1] - y)
        if d > 0.05:
            dev.append((f, round(d, 2)))
    return (score, T, dev)


def outline_samples(prims, step=2.0):
    pts = []
    for p in prims:
        ls = to_line(p)
        n = max(2, int(ls.length / step))
        pts += [ls.interpolate(i / n, normalized=True).coords[0] for i in range(n + 1)]
    return pts


def make_tree(prims):
    from shapely.strtree import STRtree
    geoms = [to_line(p) for p in prims if not p['hid']]
    return STRtree(geoms), geoms


def coverage(T, samples, tree):
    """Частка точок контуру деталі, які після перенесення лежать на лініях збирального."""
    if not samples:
        return 0.0
    hit = 0
    for x, y in samples:
        ax, ay = apply(T, x, y)
        if len(tree.query(Point(ax, ay), predicate='dwithin', distance=TOL)):
            hit += 1
    return hit / len(samples)


def bbox_candidates(outer, aprims):
    """Положення за габаритом: на збиральному шукаємо замкнуті контури того ж розміру."""
    x0, y0, x1, y1 = outer.bounds
    W, H, cx, cy = x1 - x0, y1 - y0, (x0 + x1) / 2, (y0 + y1) / 2
    vis = [p for p in aprims if not p['hid'] and p['t'] != 'C']
    out = []
    fs = faces([to_line(p) for p in vis])
    try:
        u = unary_union([f.buffer(0.05) for f in fs])
        fs = fs + [Polygon(g.exterior).buffer(-0.05) for g in getattr(u, 'geoms', [u]) if g.geom_type == 'Polygon']
    except Exception:
        pass
    for f in fs:
        if f.is_empty or f.geom_type != 'Polygon':
            continue
        bx0, by0, bx1, by1 = f.bounds
        bw, bh = bx1 - bx0, by1 - by0
        for q in range(4):
            ww, hh = (W, H) if q % 2 == 0 else (H, W)
            if abs(bw - ww) > 1.5 or abs(bh - hh) > 1.5:
                continue
            if abs(Polygon(f.exterior).area - Polygon(outer.exterior).area) > 0.05 * Polygon(outer.exterior).area:
                continue
            for mir in (False, True):
                th = q * math.pi / 2
                c, s_ = math.cos(th), math.sin(th)
                yy = -cy if mir else cy
                tx = (bx0 + bx1) / 2 - (c * cx - s_ * yy)
                ty = (by0 + by1) / 2 - (s_ * cx + c * yy)
                out.append((th, mir, tx, ty))
    return out


def vertex_feats(prims):
    seen, out = set(), []
    for p in prims:
        if p['t'] == 'L' and not p['hid']:
            for pt in (p['a'], p['b']):
                k = (round(pt[0], 1), round(pt[1], 1))
                if k not in seen:
                    seen.add(k)
                    out.append((pt[0], pt[1], 0.0))
    return out


# ───────────────────────── класифікація ─────────────────────────
def build(part, asm, T_mm, S, log):
    pv = main_view(part['prims'], part.get('tpts', ()))
    if not pv:
        raise RuntimeError('Не вдалося знайти контур деталі на кресленні ' + part['name'])
    outer, vprims = pv
    rev_d = revolved_diameter(part, outer)
    if rev_d:
        R = rev_d / 2
        circ = dict(t='C', c=(0.0, 0.0), r=R, layer='LP', hid=False)
        outer = Point(0, 0).buffer(R, quad_segs=90)
        vprims = [circ]
        part = dict(part, prims=[circ])
        log(f'  Деталь — диск Ø{rev_d:g} (на кресленні тільки розріз).')
    W = outer.bounds
    ring = outer.exterior
    shrink = outer.buffer(-0.2)

    ext = [p for p in vprims if on_ring(p, ring)] if not rev_d else list(vprims)
    big = outer.buffer(0.2)
    inner = [p for p in part['prims'] if not p['hid'] and p not in ext and big.contains(to_line(p))]
    # кола деталі — всі видимі й невидимі в межах контуру
    allpart = [p for p in part['prims'] if outer.buffer(0.2).contains(Point(*p.get('c', p.get('a'))))]
    circles = [dict(c=p['c'], r=p['r'], src='деталювання', hid=p['hid']) for p in allpart
               if p['t'] == 'C' and p not in ext]
    thread_arcs = [p for p in allpart if p['t'] == 'A' and 250 <= arc_span(p) <= 290]
    inner_nc = [p for p in inner if p['t'] != 'C' and not (p['t'] == 'A' and 250 <= arc_span(p) <= 290)]

    transferred = []
    edge_lines = []
    aprims_used = None
    asm_info = None
    if asm is not None:
        pf = circle_feats(vprims) + circle_feats([p for p in part['prims'] if p['t'] == 'C' and outer.buffer(0.2).contains(Point(*p['c']))])
        pf = list({(round(f[0], 2), round(f[1], 2), round(f[2], 2)): f for f in pf}.values())
        pf += vertex_feats(ext)
        need = max(3, int(0.4 * len(pf) + 0.5))
        samples = outline_samples(ext)
        cands = [asm['scale']] + [x for x in asm.get('scales', []) if x != asm['scale']] + \
                [x for x in (1, 2, 2.5, 4, 5, 10, 0.5, 0.25, 20) if x not in asm.get('scales', []) and x != asm['scale']]
        best, ranked, aprims, used, best_cov, best_all = None, [], asm['prims'], asm['scale'], 0.0, []
        for sc in cands:
            f = sc / asm['scale']
            ap = asm['prims'] if f == 1 else [scale_prim(q, f) for q in asm['prims']]
            af = circle_feats(ap) + vertex_feats(ap)
            grid = Grid(af)
            tree, _ = make_tree(ap)
            b, r = find_view(pf, af)
            Ts = [x[1] for x in r[:30]] + bbox_candidates(outer, ap)
            if rev_d:
                Ts += [(0.0, False, q['c'][0], q['c'][1]) for q in ap
                       if q['t'] == 'C' and not q['hid'] and abs(q['r'] - rev_d / 2) < 0.3]
            evals = []
            for T in Ts:
                cov = coverage(T, samples, tree)
                sc_f = sum(1 for ff in pf if grid.near(*apply(T, ff[0], ff[1]), ff[2]))
                evals.append((round(cov, 2), sc_f, T))
            if not evals:
                continue
            evals.sort(key=lambda e: (-e[0], -e[1], e[2][1], e[2][0]))
            top = evals[0]
            if top[0] > best_cov or (top[0] == best_cov and best and top[1] > best[0]):
                best_cov, aprims, used, best_all = top[0], ap, sc, evals
                best = refine((top[1], top[2]), pf, grid) if top[1] >= 2 else (top[1], top[2], [])
                ranked = [(e[1], e[2]) for e in evals if e[0] >= top[0] - 0.02]
            if best_cov >= 0.9:
                break
        if used != asm['scale']:
            asm['scale_used'] = used
        if best and best_cov >= 0.75:
            score, T, dev = best
            # рівний збіг і контуру, і власних отворів деталі = справжня симетрія: вирізана деталь однакова
            # за будь-якого варіанту, тож попереджати немає про що. Попереджаємо лише при меншій впевненості.
            ties = [r for r in ranked if r[0] == score and (r[1][1] != T[1] or abs(r[1][0] - T[0]) > 0.1)] \
                if best_cov < 0.9 else []
            transferred = transfer(aprims, T, shrink)
            aprims_used = aprims
            ringb = ring.buffer(0.1)
            edge_lines = []
            for q0 in aprims:
                if q0['t'] != 'L' or q0['hid']:
                    continue
                q1 = map_prim(q0, T)
                ls = LineString([q1['a'], q1['b']])
                if big.contains(ls) and not shrink.contains(ls) and not ls.within(ringb):
                    edge_lines.append(q1)
            tie = False
            alt_T = None
            if ties:
                alt = transfer(aprims, ties[0][1], shrink)
                ca = [q for q in transferred if q['t'] == 'C']
                cb = [q for q in alt if q['t'] == 'C']
                same = len(ca) == len(cb) and all(any(math.dist(x['c'], y['c']) < TOL and abs(x['r'] - y['r']) < 0.06
                                                      for y in cb) for x in ca)
                tie = not same
                alt_T = ties[0][1]
            asm_info = dict(score=score, total=len(pf), T=T, mirror_tie=tie, alt_T=alt_T, cov=best_cov, dev=[(f, d) for f, d in dev if f[2] > 0])
        else:
            asm_info = dict(score=best[0] if best else 0, total=len(pf), T=None, cov=best_cov)

    # інші деталі, що на збиральному накладаються на нашу (менша пластина, ребра):
    # замкнуті контури без дуг усередині деталі — це не вирізи, а сусідні деталі.
    foreign, foreign_holes = [], Counter()
    if transferred:
        lines_only = [q for q in transferred if q['t'] == 'L' and not q['hid']] + edge_lines
        arcsl = [q for q in transferred if q['t'] == 'A' and not q['hid'] and not (250 <= arc_span(q) <= 290)]
        ring_l = [to_line(q) for q in ext]
        for f in faces([to_line(q) for q in lines_only + arcsl] + ring_l):
            if f.area < 20 or f.area > 0.5 * outer.area:
                continue
            # окрема деталь має власний контур; область, яку відрізала одна лінія від краю нашої деталі, — ні
            per = f.exterior.length
            ring_len = f.exterior.intersection(ring.buffer(0.3)).length if per else 0
            if per and ring_len / per > 0.35:
                continue
            mem_arcs = [q for q in arcsl if f.exterior.buffer(0.05).contains(to_line(q))]
            mem_lines = [q for q in lines_only if f.exterior.buffer(0.05).contains(to_line(q))]
            if not mem_lines:
                continue
            has_circle = any(q['t'] == 'C' and f.contains(Point(*q['c'])) and q['r'] * q['r'] * 3.14 * 3 < f.area
                             for q in transferred)
            mrr = f.minimum_rotated_rectangle
            xs = list(mrr.exterior.coords)
            e1, e2 = math.dist(xs[0], xs[1]), math.dist(xs[1], xs[2])
            if has_circle or not mem_arcs or max(e1, e2) > 0.6 * max(W[2] - W[0], W[3] - W[1]):
                foreign.append(f)
        if foreign:
            keep = []
            for q in transferred:
                pt = Point(*(q['c'] if q['t'] != 'L' else ((q['a'][0] + q['b'][0]) / 2, (q['a'][1] + q['b'][1]) / 2)))
                inside = any(f.buffer(0.1).contains(pt) for f in foreign)
                if inside:
                    if q['t'] == 'C' and not q['hid']:
                        foreign_holes[round(2 * q['r'], 2)] += 1
                    continue
                keep.append(q)
            transferred = keep
    if asm_info is not None and asm_info.get('mirror_tie') and foreign and asm_info.get('alt_T'):
        # після відкидання чужих деталей перевіряємо симетрію ще раз
        cs = [q for q in transferred if q['t'] == 'C' and not q['hid']]
        T0, T1 = asm_info['T'], asm_info['alt_T']
        def _same(q):
            x, y = invert(T1, *apply(T0, *q['c']))
            return any(math.dist((x, y), o['c']) < TOL and abs(o['r'] - q['r']) < 0.06 for o in cs)
        if all(_same(q) for q in cs):
            asm_info['mirror_tie'] = False
    if asm_info is not None and rev_d and asm_info.get('T') is not None and aprims_used:
        cx, cy = apply(asm_info['T'], 0, 0)
        R = rev_d / 2
        st = sorted({round(2 * q['r'], 1) for q in aprims_used if q['t'] == 'C'
                     and math.dist(q['c'], (cx, cy)) < 0.5 and 0.6 * R < q['r'] < 1.6 * R and abs(q['r'] - R) > 0.3})
        asm_info['stacked'] = st
    if asm_info is not None:
        asm_info['foreign'] = len(foreign)
        asm_info['foreign_holes'] = foreign_holes

    # кола зі збирального
    for q in transferred:
        if q['t'] == 'C':
            circles.append(dict(c=q['c'], r=q['r'], src='збиральне', hid=q['hid']))
        elif q['t'] == 'A' and 250 <= arc_span(q) <= 290:
            thread_arcs.append(q)
    asm_nc = [q for q in transferred if q['t'] != 'C' and not q['hid'] and
              not (q['t'] == 'A' and 250 <= arc_span(q) <= 290)]

    # групи концентричних кіл
    groups = []
    circles.sort(key=lambda c: c['src'] != 'деталювання')
    for c in circles:
        for g in groups:
            own = any(x['src'] == 'деталювання' for x in g['rs'])
            tol = 0.6 if (own and c['src'] == 'збиральне') else 0.1
            if math.dist(g['c'], c['c']) < tol:
                g['rs'].append(c)
                break
        else:
            groups.append(dict(c=c['c'], rs=[c]))
    holes, notes = [], []
    for g in groups:
        rs = sorted(g['rs'], key=lambda c: c['r'])
        own = [c for c in rs if c['src'] == 'деталювання']
        if own:
            # отвір є на кресленні деталі — кола інших деталей (втулки тощо) на збиральному ігноруємо
            vis_own = [c for c in own if not c['hid']] or own
            through = vis_own[0]
            rs = [c for c in rs if c['src'] == 'деталювання' or c['r'] > through['r']]
        else:
            vis = [c for c in rs if not c['hid']] or rs
            through = vis[0]
        center, moved = g['c'], None
        if own:
            same = [c for c in g['rs'] if c['src'] == 'збиральне' and abs(c['r'] - through['r']) < 0.06]
            if same and math.dist(same[0]['c'], g['c']) > 0.05:
                moved = round(math.dist(same[0]['c'], g['c']), 2)
                center = same[0]['c']        # збиральне креслення має пріоритет
        thr = [a for a in thread_arcs if math.dist(a['c'], center) < 0.6]
        h = dict(c=center, d=round(2 * through['r'], 2), src=through['src'], thread=None, extra=[], moved=moved)
        if thr:
            h['thread'] = round(2 * max(a['r'] for a in thr), 1)
        bigger = sorted({round(2 * c['r'], 2) for c in rs if c['r'] > through['r'] + 0.05})
        if h['thread']:
            bigger = [b for b in bigger if abs(b - h['thread']) > 0.05]
        h['extra'] = bigger
        holes.append(h)

    if rev_d and not any(math.dist(h['c'], (0, 0)) < 0.1 for h in holes):
        holes.append(dict(c=(0.0, 0.0), d=0, src='центр диска', thread=None, extra=[], moved=None, center=True))

    # замкнуті внутрішні контури (вікна, пази)
    loops = []
    for src, plist in (('деталювання', inner_nc), ('збиральне', asm_nc)):
        fs = faces([to_line(p) for p in plist])
        used = set()
        for f in fs:
            if any(f.symmetric_difference(l['poly']).area < 0.02 * max(f.area, 1) for l in loops):
                continue
            # пропускаємо грані, що лежать всередині іншої грані (кільця)
            mrr = f.minimum_rotated_rectangle
            xs = list(mrr.exterior.coords)
            e1, e2 = math.dist(xs[0], xs[1]), math.dist(xs[1], xs[2])
            members = [p for p in plist if f.exterior.buffer(0.05).contains(to_line(p))]
            if len(members) < 4 and not any(m['t'] == 'A' for m in members):
                continue   # трикутники тощо — це не вирізи (значки зварювання, виноски)
            loops.append(dict(poly=f, w=min(e1, e2), l=max(e1, e2), prims=members, src=src))
    # прибираємо грані, які повністю всередині іншої (залишаємо зовнішні)
    loops = [l for l in loops if not any(o is not l and o['poly'].buffer(0.05).contains(l['poly']) and
                                          o['poly'].area > l['poly'].area + 1 for o in loops)]
    # кола, які лежать усередині вирізу — не потрібні
    leftovers = [p for p in inner_nc if not any(p in l['prims'] for l in loops)]
    return dict(outer=outer, ext=ext, holes=holes, loops=loops, leftovers=leftovers,
                asm=asm_info, bounds=W, aprims=aprims_used)


def transfer(prims, T, shrink):
    out = []
    for p in prims:
        q = map_prim(p, T)
        if q['t'] == 'L':
            inside = shrink.contains(LineString([q['a'], q['b']]))
        else:
            inside = shrink.buffer(0.15).contains(Point(*q['c'])) and shrink.buffer(0.2).contains(to_line(q))
        if inside:
            out.append(q)
    return out


def map_prim(p, T):
    q = dict(p)
    if p['t'] == 'L':
        q['a'] = invert(T, *p['a'])
        q['b'] = invert(T, *p['b'])
        return q
    q['c'] = invert(T, *p['c'])
    if p['t'] == 'A':
        th, mir = T[0], T[1]
        s, e = p['s'] - math.degrees(th), p['e'] - math.degrees(th)
        if mir:
            s, e = -e, -s
        q['s'], q['e'] = s % 360, e % 360
    return q


def decide(model, T_mm, S):
    cut_d = S['_cut_d']
    lim = round(S['_ratio'] * T_mm, 2)
    plan = []
    for h in model['holes']:
        D = h['d']
        exc = any(abs(D - x) < 0.06 for x in cut_d)
        if h.get('center'):
            act, why = 'mark', 'центр для токарної обробки'
        elif h['thread']:
            act, why = 'mark', f'різьба M{h["thread"]:g}'
        elif exc:
            act, why = 'cut', 'вказано: різати'
        elif D >= lim - 1e-6:
            act, why = 'cut', f'Ø ≥ {lim:g} ({S["_ratio"]:g}×товщини)'
        else:
            act, why = 'mark', f'Ø < {lim:g} ({S["_ratio"]:g}×товщини)'
        plan.append(dict(kind='hole', h=h, act=act, why=why))
    for l in model['loops']:
        act = 'cut' if l['w'] >= min(lim, S['_slot_cut'] or lim) - 1e-6 else 'engrave'
        plan.append(dict(kind='loop', l=l, act=act, why=f'ширина {l["w"]:.1f}'))
    return plan


# ───────────────────────── запис ─────────────────────────
def add_prim(m, p, dx, dy, layer):
    a = {'layer': layer}
    if p['t'] == 'L':
        m.add_line((p['a'][0] - dx, p['a'][1] - dy), (p['b'][0] - dx, p['b'][1] - dy), dxfattribs=a)
    elif p['t'] == 'A':
        m.add_arc((p['c'][0] - dx, p['c'][1] - dy), p['r'], p['s'], p['e'], dxfattribs=a)
    else:
        m.add_circle((p['c'][0] - dx, p['c'][1] - dy), p['r'], dxfattribs=a)


def dedupe_lines(prims):
    out = []
    for p in prims:
        if p['t'] == 'L':
            ls = LineString([p['a'], p['b']])
            dup = False
            for i, q in enumerate(out):
                if q['t'] != 'L':
                    continue
                lq = LineString([q['a'], q['b']])
                if lq.buffer(0.02).contains(ls):
                    dup = True
                    break
                if ls.buffer(0.02).contains(lq):
                    out[i] = p
                    dup = True
                    break
            if not dup:
                out.append(p)
        else:
            if not any(q['t'] == p['t'] and math.dist(q['c'], p['c']) < 0.02 and abs(q['r'] - p['r']) < 0.02 and
                       (p['t'] == 'C' or (abs(q['s'] - p['s']) < 0.5 and abs(q['e'] - p['e']) < 0.5)) for q in out):
                out.append(p)
    return out


def write_dxf(model, plan, S, path):
    G, P, C = S['шар_гравіювання'], S['шар_пробивки'], S['шар_різання']
    doc = ezdxf.new('R2010', setup=False)
    doc.units = ezdxf.units.MM
    doc.layers.add(G, color=1)
    doc.layers.add(P, color=6)
    doc.layers.add(C, color=7)
    m = doc.modelspace()
    x0, y0 = model['bounds'][0], model['bounds'][1]
    k = S['_cross_mm'] / 2
    cnt = Counter()
    # 1) гравіювання і пробивка — першими
    for it in plan:
        if it['kind'] == 'hole' and it['act'] == 'mark':
            x, y = it['h']['c'][0] - x0, it['h']['c'][1] - y0
            if S['_cross']:
                m.add_line((x - k, y), (x + k, y), dxfattribs={'layer': G})
                m.add_line((x, y - k), (x, y + k), dxfattribs={'layer': G})
                cnt['хрестик'] += 1
            if S['_pierce']:
                m.add_circle((x, y), 0.25, dxfattribs={'layer': P})
                cnt['пробивка'] += 1
        elif it['kind'] == 'loop' and it['act'] == 'engrave':
            for p in it['l']['prims']:
                add_prim(m, p, x0, y0, G)
            cnt['контур паза'] += 1
    # 2) різання
    for p in dedupe_lines(model['ext']):
        add_prim(m, p, x0, y0, C)
    for it in plan:
        if it['kind'] == 'hole' and it['act'] == 'cut':
            m.add_circle((it['h']['c'][0] - x0, it['h']['c'][1] - y0), it['h']['d'] / 2, dxfattribs={'layer': C})
            cnt['отвір різати'] += 1
        elif it['kind'] == 'loop' and it['act'] == 'cut':
            for p in dedupe_lines(it['l']['prims']):
                add_prim(m, p, x0, y0, C)
            cnt['виріз різати'] += 1
    doc.saveas(path)
    return cnt


def draw_preview(model, plan, S, T_mm, title, path):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    x0, y0, x1, y1 = model['bounds']
    w, h = x1 - x0, y1 - y0
    fig_w = 9 if w >= h else max(5.5, 9 * w / h)
    fig_h = max(5.5, fig_w * h / w) if w >= h else 11
    a_info = model.get('asm') or {}
    overlay = a_info.get('T') is not None and model.get('aprims')
    if overlay:
        fig, (ax, ax2) = plt.subplots(1, 2, figsize=(fig_w * 2, fig_h), gridspec_kw=dict(wspace=0.15))
    else:
        fig, ax = plt.subplots(figsize=(fig_w, fig_h))
    RED, BLUE, MAG, GREY = '#d62728', '#1f63b4', '#c71585', '#8c8c8c'
    if overlay:
        GREEN = '#1a9641'
        T = a_info['T']
        poly = [apply(T, *xy) for xy in model['outer'].exterior.coords]
        px, py = [q[0] for q in poly], [q[1] for q in poly]
        cx0, cx1, cy0, cy1 = min(px), max(px), min(py), max(py)
        m = 0.35 * max(cx1 - cx0, cy1 - cy0)
        box = Polygon([(cx0 - m, cy0 - m), (cx1 + m, cy0 - m), (cx1 + m, cy1 + m), (cx0 - m, cy1 + m)])
        for q in model['aprims']:
            ls = to_line(q)
            if not box.intersects(ls):
                continue
            xy = list(ls.coords)
            ax2.plot([a for a, b in xy], [b for a, b in xy], color='#555555' if not q['hid'] else '#bbbbbb',
                     lw=0.7, ls='-' if not q['hid'] else '--')
        ax2.fill(px, py, color=GREEN, alpha=0.12)
        ax2.plot(px, py, color=GREEN, lw=2.5)
        ax2.set_xlim(cx0 - m, cx1 + m)
        ax2.set_ylim(cy0 - m, cy1 + m)
        ax2.set_aspect('equal')
        ax2.set_xticks([]); ax2.set_yticks([])
        ax2.set_title('ДЕ ЗНАЙДЕНО НА ЗБИРАЛЬНОМУ\n(зелене — контур деталі; має точно лягти на її вид)',
                      fontsize=10, color=GREEN)

    def draw(p, col, lw=1.6, ls='-'):
        xy = list(to_line(p).coords)
        ax.plot([a - x0 for a, b in xy], [b - y0 for a, b in xy], color=col, lw=lw, ls=ls)
    for p in model['ext']:
        draw(p, RED, 1.8)
    for p in model['leftovers']:
        draw(p, GREY, 0.8, '--')
    k = S['_cross_mm'] / 2
    fs = 7 if max(w, h) > 400 else 8
    for it in plan:
        if it['kind'] == 'hole':
            hh = it['h']
            x, y = hh['c'][0] - x0, hh['c'][1] - y0
            lab = 'центр' if hh.get('center') else f'M{hh["thread"]:g}' if hh['thread'] else f'Ø{hh["d"]:g}'
            for d in hh['extra']:
                ax.add_patch(plt.Circle((x, y), d / 2, fill=False, ec=GREY, ls='--', lw=0.8))
            if it['act'] == 'cut':
                ax.add_patch(plt.Circle((x, y), hh['d'] / 2, fill=False, ec=RED, lw=1.8))
            else:
                if S['_cross']:
                    ax.plot([x - k, x + k], [y, y], color=BLUE, lw=1.2)
                    ax.plot([x, x], [y - k, y + k], color=BLUE, lw=1.2)
                if S['_pierce']:
                    ax.plot([x], [y], marker='o', ms=3, color=MAG)
            ax.text(x + max(hh['d'] / 2, k) + 1.5, y + 1.5, lab, fontsize=fs,
                    color=RED if it['act'] == 'cut' else BLUE)
        else:
            for p in it['l']['prims']:
                draw(p, RED if it['act'] == 'cut' else BLUE, 1.6 if it['act'] == 'cut' else 1.2)
    ax.set_aspect('equal')
    pad = 0.04 * max(w, h)
    ax.set_xlim(-pad, w + pad)
    ax.set_ylim(-pad, h + pad)
    leg = [plt.Line2D([], [], color=RED, lw=2, label='2_CUT — різати (другим)')]
    if S['_cross']:
        leg.insert(0, plt.Line2D([], [], color=BLUE, lw=2, label='1_GRAV — гравіювати (першим)'))
    if S['_pierce']:
        leg.insert(0, plt.Line2D([], [], color=MAG, marker='o', lw=0, label='1_PIERCE — пробивка (першим)'))
    leg.append(plt.Line2D([], [], color=GREY, ls='--', label='не для лазера (цековки, заглиблення)'))
    ax.legend(handles=leg, loc='upper center', bbox_to_anchor=(0.5, -0.08), ncol=2, fontsize=8, frameon=False)
    ax.set_title(f'{title}\nлист {T_mm:g} мм · габарит {w:.1f} × {h:.1f}', fontsize=10)
    if model.get('asm') is not None and model['asm'].get('T') is None:
        ax.text(0.5, 0.5, 'ДЕТАЛЬ НЕ ЗНАЙДЕНО НА ЗБИРАЛЬНОМУ\nотвори зі збирального НЕ перенесені\nНЕ РІЗАТИ без перевірки',
                transform=ax.transAxes, ha='center', va='center', fontsize=13, color=RED, fontweight='bold',
                bbox=dict(fc='white', ec=RED, lw=2, alpha=0.9))
    fig.savefig(path, dpi=130, bbox_inches='tight')
    plt.close(fig)


def fmt_sc(sc):
    return f'1:{sc:g}' if sc >= 1 else f'{1 / sc:g}:1'


def fits_in_texts(texts):
    out = set()
    for t in texts:
        for m in re.finditer(r'(?:Ø|%%c|⌀|∅|ø)\s*(\d+(?:[.,]\d+)?)\s*([HhJjKkNnPpGgFf]\d{1,2})', t or ''):
            out.add((float(m.group(1).replace(',', '.')), m.group(2)))
    return out


def report(part, asm, model, plan, cnt, T_mm, S, outdir, files):
    L = []
    L.append(f'LaserPrep — звіт  {datetime.datetime.now():%d.%m.%Y %H:%M}')
    L.append('=' * 60)
    L.append(f'Деталь (деталювання): {os.path.basename(part["path"])}  масштаб {fmt_sc(part["scale"])}')
    if asm:
        L.append(f'Збиральне креслення: {os.path.basename(asm["path"])}  масштаб {fmt_sc(asm["scale"])}')
    x0, y0, x1, y1 = model['bounds']
    L.append(f'Товщина листа: {T_mm:g} мм.   Габарит деталі: {x1 - x0:.1f} × {y1 - y0:.1f} мм')
    mode = ' + '.join([m for m, f in (('хрестик', S['_cross']), ('пробивка', S['_pierce'])) if f])
    L.append(f'Розмітка дрібних і різьбових отворів: {mode}')
    L.append('')
    warn = []
    if part['scale_votes'] == 0:
        warn.append(f'У кресленні деталі не знайшов розмірів — прийнято масштаб {fmt_sc(part["scale"])}. Перевірте габарит.')
    if asm:
        a = model['asm']
        if a and a.get('T') is not None:
            L.append(f'Вид деталі на збиральному кресленні знайдено (контур збігся на {int(round(100 * a.get("cov", 0)))}%).')
            if a.get('stacked'):
                warn.insert(0, 'НЕ ВПЕВНЕНА: на збиральному на одній осі з цим диском є інші диски (' +
                            ', '.join(f'Ø{d:g}' for d in a['stacked']) + '). Їхні отвори могли потрапити в цей файл, '
                            'а власні отвори диска — бути закриті. Перевірте отвори по кресленню вручну.')
            if a.get('foreign') and a.get('foreign_holes'):
                fh = a.get('foreign_holes') or {}
                warn.append('На збиральному в межах цієї деталі намальовані інші деталі (накладаються на неї). '
                            'Їхні контури' + (' і отвори ' + ', '.join(f'Ø{d:g}×{n}' for d, n in sorted(fh.items())) if fh else '') +
                            ' НЕ перенесені. Перевірте по збиральному, чи не пропущено отвір самої деталі.')
            if asm.get('scale_used'):
                L.append(f'  Деталь показана на збиральному в масштабі {fmt_sc(asm["scale_used"])} (місцевий вид).')
            for it in plan:
                if it['kind'] == 'hole' and it['h'].get('moved'):
                    warn.append(f'ПОМИЛКА В КРЕСЛЕННЯХ: отвір Ø{it["h"]["d"]:g} на деталюванні зміщений на '
                                f'{it["h"]["moved"]:g} мм відносно збирального. У файлі — як на ЗБИРАЛЬНОМУ '
                                '(воно має пріоритет). Варто повідомити замовника.')
            if a['mirror_tie']:
                warn.append('Контур деталі симетричний: програма не може напевно визначити, з якого боку '
                            'показана деталь на збиральному. Обрано варіант «без дзеркала». '
                            'Перевірте по несиметричних отворах.')
        else:
            warn.append('НЕ вдалося НАДІЙНО знайти цю деталь на збиральному кресленні — отвори зі збирального НЕ перенесені! '
                        'DXF зроблено тільки за деталюванням. Перевірте, чи це те саме збиральне креслення.')
    L.append('')
    L.append('ОТВОРИ:')
    rows = defaultdict(list)
    for it in plan:
        if it['kind'] == 'hole':
            h = it['h']
            key = ('центр' if h.get('center') else ('M%g' % h['thread']) if h['thread'] else ('Ø%g' % h['d']),
                   it['act'], it['why'], h['src'])
            rows[key].append(h)
    actname = {'cut': 'РІЗАТИ', 'mark': 'розмітити', 'engrave': 'гравіювати контур'}
    for (lab, act, why, src), hs in sorted(rows.items(), key=lambda kv: (kv[0][1], kv[0][0])):
        L.append(f'  {lab:<8} × {len(hs):<3} {actname[act]:<12} ({why}; з: {src})')
    loops = [it for it in plan if it['kind'] == 'loop']
    if loops:
        L.append('')
        L.append('ВНУТРІШНІ ВИРІЗИ / ПАЗИ:')
        lr = Counter((f'{it["l"]["l"]:.1f}×{it["l"]["w"]:.1f}', it['act'], it['l']['src']) for it in loops)
        for (sz, act, src), n in sorted(lr.items()):
            L.append(f'  {sz:<12} × {n:<3} {actname[act]} (з: {src})')
        if any(it['act'] == 'cut' for it in loops):
            warn.append('Внутрішні вирізи ріжуться наскрізь — переконайтеся, що вони справді наскрізні, а не заглиблення.')
    extras = Counter()
    for it in plan:
        if it['kind'] == 'hole':
            for d in it['h']['extra']:
                extras[d] += 1
    if extras:
        warn.append('Концентричні кола (цековки, фаски, зенковки або сусідні деталі на збиральному) — НЕ для лазера: ' +
                    ', '.join(f'Ø{d:g}×{n}' for d, n in sorted(extras.items())))
    if model['leftovers']:
        warn.append('Усередині контуру є лінії, які не утворюють наскрізних вирізів (ймовірно заглиблення, '
                    f'уступи, фаски; показані сірим пунктиром) — у файл для лазера не включені. Кількість: {len(model["leftovers"])}.')
    fits = fits_in_texts(part['texts'] + (asm['texts'] if asm else []))
    for it in plan:
        if it['kind'] == 'hole' and it['act'] == 'cut':
            for d, f in fits:
                if abs(d - it['h']['d']) < 0.01:
                    warn.append(f'Ø{d:g}{f} — точний отвір, ріжеться в номінал (без припуску).')
    small_cut = [it for it in plan if it['kind'] == 'hole' and it['act'] == 'cut' and it['h']['d'] < T_mm]
    if small_cut:
        warn.append('Ріжуться отвори, менші за товщину листа (' +
                    ', '.join(sorted({f'Ø{it["h"]["d"]:g}' for it in small_cut})) +
                    ') — потрібен лазер достатньої потужності. Узгодьте з лазерниками.')
    L.append('')
    L.append('НА ЩО ЗВЕРНУТИ УВАГУ:')
    if warn:
        for i, w in enumerate(dict.fromkeys(warn), 1):
            L.append(f'  {i}. {w}')
    else:
        L.append('  — зауважень немає')
    L.append('')
    L.append('ФАЙЛИ:')
    for f in files:
        L.append('  ' + os.path.basename(f))
    L.append('')
    L.append(f'Шари: {S["шар_гравіювання"]} — гравіювання (першим), {S["шар_пробивки"]} — пробивка (першим), '
             f'{S["шар_різання"]} — різання (другим).')
    L.append('Перед різанням обовʼязково перегляньте картинку і цей звіт.')
    txt = '\n'.join(L)
    return txt, list(dict.fromkeys(warn))


# ───────────────────────── головна ─────────────────────────
def guess_thickness(paths, texts):
    for p in paths:
        m = re.search(r'\((\d{1,2}(?:[.,]\d)?)\)|[sSδ]\s*=?\s*(\d{1,2})(?!\d)', os.path.basename(p))
        if m:
            return float((m.group(1) or m.group(2)).replace(',', '.'))
    return None


def safe_name(s):
    return re.sub(r'[\\/:*?"<>|]+', '_', s).strip() or 'detal'


def run(paths, T_mm=None, interactive=True, open_after=True):
    S = load_settings()
    print('Читаю креслення…')
    loaded = []
    for p in paths:
        try:
            d = load(p)
            print(f'  ✓ {os.path.basename(p)}')
            loaded.append(d)
        except Exception as ex:
            print(f'  ✗ {os.path.basename(p)}: {ex}')
    loaded = [d for d in loaded if d['n'] >= 8]
    if not loaded:
        raise RuntimeError('Немає креслень з геометрією.')
    asm = None
    if len(loaded) >= 2:
        asms = [d for d in loaded if d['is_asm']]
        if asms:
            asm = max(asms, key=lambda d: d['n'])
        else:
            asm = max(loaded, key=lambda d: d['n'])
        parts = [d for d in loaded if d is not asm]
    else:
        parts = loaded
    T_given = T_mm
    if T_mm is None and len(parts) == 1:
        T_mm = stamp_thickness(parts[0]['texts'])
        if T_mm and interactive:
            a = input(f'Товщина листа з креслення: {T_mm:g} мм. Enter — так, або введіть іншу: ').strip().replace(',', '.')
            if a:
                try:
                    T_mm = float(a)
                except ValueError:
                    pass
    if T_mm is None and len(parts) > 1 and all(stamp_thickness(p_['texts']) for p_ in parts):
        T_mm = stamp_thickness(parts[0]['texts'])
    if T_mm is None:
        g = (view_thickness(parts[0]) if len(parts) == 1 else None) or guess_thickness(paths, [])
        if interactive:
            q = f'Введіть товщину листа в мм' + (f' (Enter = {g:g})' if g else '') + ': '
            while True:
                a = input(q).strip().replace(',', '.')
                if not a and g:
                    T_mm = g
                    break
                try:
                    T_mm = float(a)
                    if 0.5 <= T_mm <= 100:
                        break
                except ValueError:
                    pass
                print('  Потрібне число, наприклад 16')
        else:
            T_mm = g or 10.0
    outs = []
    try:
        K = float(S.get('k_фактор', '0.4').replace(',', '.'))
    except ValueError:
        K = 0.4
    for part in parts:
        print(f'Обробляю: {part["name"]}')
        T_part = T_mm
        if T_given is None and len(parts) > 1:
            st = stamp_thickness(part['texts'])
            if st:
                T_part = st
                print(f'  товщина з креслення: {st:g} мм')
        bend = detect_bends(part['prims'], K)
        if bend:
            t_b, nb, dev = bend
            outdir = os.path.join(os.path.dirname(os.path.abspath(part['path'])), safe_name(part['name']) + '_ЛАЗЕР')
            os.makedirs(outdir, exist_ok=True)
            ftxt = os.path.join(outdir, safe_name(part['name']) + '_звіт.txt')
            txt = '\n'.join([
                f'LaserPrep — звіт  {datetime.datetime.now():%d.%m.%Y %H:%M}', '=' * 60,
                f'Деталь: {os.path.basename(part["path"])}', '',
                'ГНУТА ДЕТАЛЬ — для лазера потрібна РОЗГОРТКА.',
                'Програма поки не робить розгортки, тому DXF для лазера НЕ створено',
                '(вид у плані має менший розмір, ніж заготовка, і різати по ньому не можна).', '',
                f'Для перевірки розгортки від конструктора:',
                f'  товщина листа (за радіусами згину): {t_b:g} мм',
                f'  кількість згинів: {nb}',
                f'  розрахункова довжина розгортки по профілю: ≈ {dev:g} мм (K = {K:g})',
                '', 'Порада: перетягніть на програму DXF-розгортку від конструктора —',
                'програма розкладе її на шари за звичайними правилами.'])
            open(ftxt, 'w', encoding='utf-8-sig').write(txt)
            print()
            print(txt)
            outs.append((outdir, None, ftxt))
            if open_after and S.get('відкривати_превʼю', 'так').lower().startswith('т'):
                try:
                    os.startfile(ftxt)
                except Exception:
                    pass
            continue
        T_mm_save, T_mm = T_mm, T_part
        model = build(part, asm, T_mm, S, print)
        if interactive:
            small = Counter(h['d'] for h in model['holes'] if not h['thread'] and h['d'] < S['_ratio'] * T_mm and
                            not any(abs(h['d'] - x) < 0.06 for x in S['_cut_d']))
            if small:
                print()
                print(f'Отвори, менші за {S["_ratio"] * T_mm:g} мм (їх буде РОЗМІЧЕНО, а не вирізано):')
                print('   ' + ',  '.join(f'Ø{d:g} × {n}' for d, n in sorted(small.items())))
                a = input('Якщо якісь із них треба ВИРІЗАТИ — введіть діаметри через пробіл. '
                          'Якщо ні — просто Enter: ').strip()
                for x in re.findall(r'\d+(?:[.,]\d+)?', a):
                    S['_cut_d'].append(float(x.replace(',', '.')))
        plan = decide(model, T_mm, S)
        outdir = os.path.join(os.path.dirname(os.path.abspath(part['path'])), safe_name(part['name']) + '_ЛАЗЕР')
        os.makedirs(outdir, exist_ok=True)
        base = os.path.join(outdir, safe_name(part['name']) + f'_s{T_mm:g}')
        fdxf, fpng, ftxt = base + '.dxf', base + '_перевірка.png', base + '_звіт.txt'
        cnt = write_dxf(model, plan, S, fdxf)
        draw_preview(model, plan, S, T_mm, part['name'], fpng)
        txt, warns = report(part, asm, model, plan, cnt, T_mm, S, outdir, [fdxf, fpng, ftxt])
        open(ftxt, 'w', encoding='utf-8-sig').write(txt)
        print()
        print(txt)
        outs.append((outdir, fpng, ftxt))
        T_mm = T_mm_save
        if open_after and S.get('відкривати_превʼю', 'так').lower().startswith('т'):
            for f in (fpng, ftxt):
                try:
                    os.startfile(f)  # Windows
                except Exception:
                    pass
    return outs


def main(argv):
    args = [a for a in argv if not a.startswith('--')]
    T = None
    for i, a in enumerate(argv):
        if a == '--t' and i + 1 < len(argv):
            T = float(argv[i + 1].replace(',', '.'))
            args = [x for x in args if x != argv[i + 1]]
    files = [a for a in args if a.lower().endswith(('.dwg', '.dxf')) and os.path.exists(a)]
    if not files:
        print('Перетягніть файли креслень (DWG або DXF) на «Зробити DXF для лазера».')
        return 1
    run(files, T_mm=T, interactive=('--batch' not in argv), open_after=('--no-open' not in argv))
    return 0


if __name__ == '__main__':
    try:
        code = main(sys.argv[1:])
    except Exception as ex:
        print('\nПОМИЛКА:', ex)
        code = 2
    sys.exit(code)
