# -*- coding: utf-8 -*-
"""PersonToCUAMotion snapshot -> GLB (glTF 2.0 binary) exporter.

Writes one self-contained .glb next to the OBJ output:
  * embedded PNG textures (decoded from P2CTEX1 DXT1/DXT5/RGBA/RGB)
  * PBR materials: base colour, normal map, alpha blend / mask, double sided
  * separate alpha maps (_AlphaTex) composed into the base colour texture
  * hair: every guide strand expanded into K thin ribbons spread across the
    cross-section (with vertex colours), approximating VaM's GPU tessellation.

Standard library only.
"""
import array
import json
import math
import os
import random
import struct
import time
import zlib

import p2c_to_obj as base


# ---------------------------------------------------------------------------
# DXT decoding
# ---------------------------------------------------------------------------
def _rgb565(c):
    r = (c >> 11) & 31
    g = (c >> 5) & 63
    b = c & 31
    return ((r << 3) | (r >> 2), (g << 2) | (g >> 4), (b << 3) | (b >> 2))


def _dxt_palettes(c0, c1, dxt1):
    a = _rgb565(c0)
    b = _rgb565(c1)
    if dxt1 and c0 <= c1:
        return (a, b, ((a[0] + b[0]) >> 1, (a[1] + b[1]) >> 1, (a[2] + b[2]) >> 1), (0, 0, 0))
    return (a, b,
            ((2 * a[0] + b[0]) // 3, (2 * a[1] + b[1]) // 3, (2 * a[2] + b[2]) // 3),
            ((a[0] + 2 * b[0]) // 3, (a[1] + 2 * b[1]) // 3, (a[2] + 2 * b[2]) // 3))


def _alpha_palette(a0, a1):
    if a0 > a1:
        return (a0, a1) + tuple(((7 - i) * a0 + i * a1) // 7 for i in range(1, 7))
    return (a0, a1, (4 * a0 + a1) // 5, (3 * a0 + 2 * a1) // 5,
            (2 * a0 + 3 * a1) // 5, (a0 + 4 * a1) // 5, 0, 255)


def decode_dxt(data, w, h, dxt1):
    """Decode mip 0 of DXT1 / DXT5 into RGBA rows (bottom-up as stored)."""
    bw = (w + 3) // 4
    bh = (h + 3) // 4
    bs = 8 if dxt1 else 16
    need = bw * bh * bs
    if len(data) < need:
        raise ValueError('DXT data too short (%d < %d)' % (len(data), need))
    out = bytearray(w * h * 4)
    stride = w * 4
    p = 0
    for by in range(bh):
        y0 = by * 4
        rows = min(4, h - y0)
        for bx in range(bw):
            x0 = bx * 4
            cols = min(4, w - x0)
            blk = data[p:p + bs]
            p += bs
            if dxt1:
                c0 = blk[0] | (blk[1] << 8)
                c1 = blk[2] | (blk[3] << 8)
                cbits = blk[4] | (blk[5] << 8) | (blk[6] << 16) | (blk[7] << 24)
                pal = _dxt_palettes(c0, c1, True)
                combo = []
                for ci in range(4):
                    rgb = pal[ci]
                    if c0 <= c1 and ci == 3:
                        combo.append(b'\x00\x00\x00\x00')
                    else:
                        combo.append(bytes((rgb[0], rgb[1], rgb[2], 255)))
                for r in range(rows):
                    row = bytearray(cols * 4)
                    for c in range(cols):
                        i = r * 4 + c
                        row[c * 4:c * 4 + 4] = combo[(cbits >> (2 * i)) & 3]
                    o = (y0 + r) * stride + x0 * 4
                    out[o:o + cols * 4] = row
            else:
                a0 = blk[0]
                a1 = blk[1]
                abits = int.from_bytes(blk[2:8], 'little')
                c0 = blk[8] | (blk[9] << 8)
                c1 = blk[10] | (blk[11] << 8)
                cbits = blk[12] | (blk[13] << 8) | (blk[14] << 16) | (blk[15] << 24)
                pal = _dxt_palettes(c0, c1, False)
                apal = _alpha_palette(a0, a1)
                combo = []
                for ci in range(4):
                    rgb = pal[ci]
                    combo.append([bytes((rgb[0], rgb[1], rgb[2], av)) for av in apal])
                for r in range(rows):
                    row = bytearray(cols * 4)
                    for c in range(cols):
                        i = r * 4 + c
                        row[c * 4:c * 4 + 4] = combo[(cbits >> (2 * i)) & 3][(abits >> (3 * i)) & 7]
                    o = (y0 + r) * stride + x0 * 4
                    out[o:o + cols * 4] = row
    return bytes(out)


# ---------------------------------------------------------------------------
# PNG encoding
# ---------------------------------------------------------------------------
def png_bytes(w, h, bpp, data, flip_rows):
    stride = w * bpp
    if len(data) < stride * h:
        raise ValueError('PNG source data too short')
    raw = bytearray((stride + 1) * h)
    if flip_rows:
        for y in range(h):
            d = y * (stride + 1)
            s = (h - 1 - y) * stride
            raw[d + 1:d + 1 + stride] = data[s:s + stride]
    else:
        for y in range(h):
            d = y * (stride + 1)
            s = y * stride
            raw[d + 1:d + 1 + stride] = data[s:s + stride]

    def chunk(tag, body):
        return struct.pack('>I', len(body)) + tag + body + struct.pack('>I', zlib.crc32(tag + body) & 0xFFFFFFFF)

    ihdr = struct.pack('>IIBBBBB', w, h, 8, 6 if bpp == 4 else 2, 0, 0, 0)
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', ihdr) +
            chunk(b'IDAT', zlib.compress(bytes(raw), 6)) + chunk(b'IEND', b''))


# ---------------------------------------------------------------------------
# Texture store for GLB (PNG bytes, alpha composition)
# ---------------------------------------------------------------------------
class GlbStore:
    def __init__(self, p2c_dir, flip):
        self.p2c_dir = p2c_dir
        self.flip = flip
        self.raw = {}
        self.images = {}     # cache key -> png bytes (or None)
        self.notes = []

    def _load(self, idx):
        if idx in self.raw:
            return self.raw[idx]
        t = None
        src_path = os.path.join(self.p2c_dir, 't%04d.p2ct' % idx)
        try:
            if not os.path.isfile(src_path):
                raise IOError('file missing')
            t0 = base.read_texture(src_path)
            if t0.get('cube'):
                raise ValueError('cubemap')
            w, h, fmt = t0['w'], t0['h'], t0['format']
            data = t0['data']
            n = w * h
            if fmt == 10:
                rgba = decode_dxt(data, w, h, True)
            elif fmt == 12:
                rgba = decode_dxt(data, w, h, False)
            elif fmt == 4:  # RGBA32
                if len(data) < n * 4:
                    raise ValueError('RGBA32 data short')
                rgba = bytes(data[:n * 4])
            elif fmt == 3:  # RGB24
                if len(data) < n * 3:
                    raise ValueError('RGB24 data short')
                s3 = data[:n * 3]
                b = bytearray(n * 4)
                b[0::4] = s3[0::3]
                b[1::4] = s3[1::3]
                b[2::4] = s3[2::3]
                b[3::4] = b'\xff' * n
                rgba = bytes(b)
            elif fmt == 14:  # BGRA32
                b = bytearray(data[:n * 4])
                b[0::4], b[2::4] = b[2::4], b[0::4]
                rgba = bytes(b)
            elif fmt == 5:  # ARGB32
                b = data[:n * 4]
                out = bytearray(n * 4)
                out[0::4] = b[1::4]
                out[1::4] = b[2::4]
                out[2::4] = b[3::4]
                out[3::4] = b[0::4]
                rgba = bytes(out)
            elif fmt == 1:  # Alpha8
                a = data[:n]
                if len(a) < n:
                    raise ValueError('Alpha8 data short')
                b = bytearray(b'\xff' * (n * 4))
                b[3::4] = a
                rgba = bytes(b)
            else:
                raise ValueError('unsupported texture format %s' % base.TF.get(fmt, fmt))
            t = dict(w=w, h=h, rgba=rgba, name=t0.get('name', ''), linear=t0.get('linear', False))
        except Exception as e:
            self.notes.append('texture %d skipped: %s' % (idx, e))
            t = None
        self.raw[idx] = t
        return t

    def image_png(self, color_idx, alpha_idx=None, alpha_scale=1.0):
        """PNG bytes for colour texture with optional separate alpha source.

        color_idx None -> white RGB; alpha_idx None -> keep colour alpha.
        Returns (png_bytes, w, h) or (None, 0, 0).
        """
        key = (color_idx, alpha_idx, round(alpha_scale, 4))
        if key in self.images:
            return self.images[key]
        res = (None, 0, 0)
        try:
            color = None if color_idx is None or color_idx < 0 else self._load(color_idx)
            alpha = None if alpha_idx is None or alpha_idx < 0 else self._load(alpha_idx)
            if color is None and alpha is None:
                self.images[key] = res
                return res
            if alpha is not None and color is not None and (color['w'] != alpha['w'] or color['h'] != alpha['h']):
                self.notes.append('texture %d/%d size mismatch, separate alpha dropped' % (color_idx, alpha_idx))
                alpha = None
            if alpha is not None:
                w, h = alpha['w'], alpha['h']
                if color is not None:
                    w, h = color['w'], color['h']
                    buf = bytearray(color['rgba'])
                else:
                    buf = bytearray(b'\xff' * (w * h * 4))
                src_a = alpha['rgba'][3::4]
                if alpha_scale <= 0.0:
                    self.images[key] = res
                    return res
                if abs(alpha_scale - 1.0) < 1e-6:
                    buf[3::4] = src_a
                else:
                    buf[3::4] = bytes(min(255, int(v * alpha_scale)) for v in src_a)
                rgba = bytes(buf)
            else:
                w, h = color['w'], color['h']
                rgba = color['rgba']
            png = png_bytes(w, h, 4, rgba, self.flip)
            res = (png, w, h)
        except Exception as e:
            self.notes.append('texture %s/%s png failed: %s' % (color_idx, alpha_idx, e))
        self.images[key] = res
        return res


# ---------------------------------------------------------------------------
# Material planning (VaM snapshot material -> glTF PBR parameters)
# ---------------------------------------------------------------------------
def _tex_idx(m, prop):
    for (p, i, s, o) in m['textures']:
        if p == prop:
            return i
    return -1


def _tex_entry(m, prop):
    for (p, i, s, o) in m['textures']:
        if p == prop:
            return (p, i, s, o)
    return None


def _roughness(m):
    sh = m['floats'].get('_Shininess', 3.0)
    return max(0.26, min(0.86, 0.86 - 0.06 * sh))


def plan_material(m):
    """Decide glTF appearance for a snapshot material.

    Returns dict: skip(reason) | alpha_mode, cutoff, color [r,g,b,a],
    double_sided, roughness, color_tex (tuple args for store.image_png) or None,
    normal_tex (idx) or None, hair(bool).
    """
    shader = m['shader']
    fl = m['floats']
    vec = m['vectors']
    col = list(vec.get('_Color', (1.0, 1.0, 1.0, 1.0)))
    while len(col) < 4:
        col.append(1.0)
    col = [max(0.0, min(1.0, float(c))) for c in col[:4]]

    no_cull = 'NoCull' in shader
    double_sided = no_cull or ('Cull' not in shader)
    if 'HairOpt' in shader:
        return dict(alpha_mode='OPAQUE', color=[1.0, 1.0, 1.0, 1.0], double_sided=True,
                    roughness=0.52, color_tex=None, normal_tex=None, hair=True)
    is_transparent = ('Transparent' in shader) or ('Glass' in shader)
    is_mask = 'AlphaMask' in shader
    sep_alpha = ('SeparateAlpha' in shader)
    main_prop = None
    for p in ('_MainTex', '_ColorTex', '_DecalTex'):
        if _tex_idx(m, p) >= 0:
            main_prop = p
            break
    main_idx = _tex_idx(m, main_prop) if main_prop else -1
    bump_idx = _tex_idx(m, '_BumpMap')
    rough = _roughness(m)

    if is_mask:
        # Alpha cutout (cornea). Alpha comes from the main texture.
        cutoff = float(fl.get('_Cutoff', 0.3))
        if main_idx < 0:
            return dict(skip='alpha-mask material without texture')
        return dict(alpha_mode='MASK', cutoff=max(0.01, min(0.99, cutoff)), color=col,
                    double_sided=True, roughness=rough,
                    color_tex=dict(color_idx=main_idx, alpha_idx=main_idx, alpha_scale=1.0),
                    normal_tex=None)

    if sep_alpha or is_transparent:
        # SeparateAlpha: base colour (main tex or _Color) + alpha from _AlphaTex
        alpha_idx = _tex_idx(m, '_AlphaTex')
        adj = float(fl.get('_AlphaAdjust', 0.0))
        scale = 1.0 + adj
        if alpha_idx >= 0:
            color_tex = dict(color_idx=main_idx if main_idx >= 0 else None,
                             alpha_idx=alpha_idx, alpha_scale=max(0.0, scale))
            eff_a = col[3]
            if scale <= 0.0:
                return dict(skip='fully transparent (alpha adjust -1)')
            return dict(alpha_mode='BLEND', cutoff=0.0, color=[col[0], col[1], col[2], eff_a],
                        double_sided=True, roughness=rough, color_tex=color_tex, normal_tex=None)
        # no alpha texture: opacity comes from _Color.a adjusted
        eff_a = max(0.0, min(1.0, col[3] * scale))
        if eff_a <= 0.004:
            return dict(skip='fully transparent (alpha %.3f)' % eff_a)
        color_tex = None
        if main_idx >= 0:
            color_tex = dict(color_idx=main_idx, alpha_idx=None, alpha_scale=1.0)
        return dict(alpha_mode='BLEND' if (is_transparent or sep_alpha) and eff_a < 0.999 else 'OPAQUE',
                    cutoff=0.0, color=[col[0], col[1], col[2], eff_a],
                    double_sided=True, roughness=rough, color_tex=color_tex, normal_tex=None)

    # Opaque shaded materials (GlossNMTessMapped..., GlossNMCull, Cull, glass-like)
    if 'Glass' in shader:
        rough = 0.06
    color_tex = None
    if main_idx >= 0:
        color_tex = dict(color_idx=main_idx, alpha_idx=None, alpha_scale=1.0)
    return dict(alpha_mode='OPAQUE', cutoff=0.0, color=col, double_sided=double_sided,
                roughness=rough, color_tex=color_tex, normal_tex=bump_idx if bump_idx >= 0 else None)


# ---------------------------------------------------------------------------
# Hair subdivision
# ---------------------------------------------------------------------------
def _catmull(p0, p1, p2, p3, t):
    t2 = t * t
    t3 = t2 * t
    return 0.5 * ((2.0 * p1) + (-p0 + p2) * t + (2.0 * p0 - 5.0 * p1 + 4.0 * p2 - p3) * t2 +
                  (-p0 + 3.0 * p1 - 3.0 * p2 + p3) * t3)


def _resample(pts, n):
    m = len(pts)
    if m == n:
        return list(pts)
    out = []
    for k in range(n):
        u = k * (m - 1) / (n - 1)
        i = min(int(u), m - 2)
        t = u - i
        p0 = pts[i - 1] if i > 0 else pts[i]
        p1 = pts[i]
        p2 = pts[i + 1]
        p3 = pts[i + 2] if i + 2 < m else pts[i + 1]
        out.append((_catmull(p0[0], p1[0], p2[0], p3[0], t),
                    _catmull(p0[1], p1[1], p2[1], p3[1], t),
                    _catmull(p0[2], p1[2], p2[2], p3[2], t)))
    return out


def _resample_cols(cols, n):
    m = len(cols)
    out = []
    for k in range(n):
        u = k * (m - 1) / (n - 1)
        i = min(int(u), m - 2)
        t = u - i
        a = cols[i]
        b = cols[i + 1]
        out.append((a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, a[2] + (b[2] - a[2]) * t))
    return out


# Sub-strands start spread over a small patch around the guide root instead of
# all converging on the exact guide point (which reads as one clumped hook at
# the scalp). The root radius follows the local guide spacing; going past half
# the nearest-neighbour distance makes neighbouring tufts overlap so the part
# line is covered by strands rather than showing bare scalp.
HAIR_ROOT_SPACING_FRAC = 1.15
HAIR_ROOT_MAX_FRAC = 0.75
HAIR_ROOT_MAX = 0.011
HAIR_ROOT_MIN = 0.0015
HAIR_ROOT_NORMAL = 0.35


def _guide_root_radii(roots, spread):
    """Per-guide root spread radius from the nearest guide root distance."""
    n = len(roots)
    radii = [HAIR_ROOT_MIN] * n
    valid = [i for i, p in enumerate(roots) if p is not None]
    if not valid:
        return radii
    cap = min(spread * HAIR_ROOT_MAX_FRAC, HAIR_ROOT_MAX)
    cell = 0.01
    grid = {}
    for i in valid:
        p = roots[i]
        key = (int(math.floor(p[0] / cell)), int(math.floor(p[1] / cell)), int(math.floor(p[2] / cell)))
        grid.setdefault(key, []).append(i)
    for i in valid:
        p = roots[i]
        cx = int(math.floor(p[0] / cell))
        cy = int(math.floor(p[1] / cell))
        cz = int(math.floor(p[2] / cell))
        best = None
        ring = 1
        while True:
            for gx in range(cx - ring, cx + ring + 1):
                for gy in range(cy - ring, cy + ring + 1):
                    for gz in range(cz - ring, cz + ring + 1):
                        if max(abs(gx - cx), abs(gy - cy), abs(gz - cz)) != ring:
                            continue
                        for j in grid.get((gx, gy, gz), ()):
                            if j == i:
                                continue
                            q = roots[j]
                            d = (p[0] - q[0]) ** 2 + (p[1] - q[1]) ** 2 + (p[2] - q[2]) ** 2
                            if best is None or d < best:
                                best = d
            if best is not None and (ring * cell) ** 2 >= best:
                break
            if ring * cell > 0.2:
                break
            ring += 1
        d = math.sqrt(best) if best is not None else 0.0
        radii[i] = max(HAIR_ROOT_MIN, min(HAIR_ROOT_SPACING_FRAC * d, cap))
    return radii


def build_hair_arrays(snap, hi, density, points, width_m, mirror):
    """Expand one hair system into (pos, nor, col, idx) arrays.

    Every guide strand becomes `density` thin ribbons whose offset from the
    guide grows toward the tip (max _MaxSpread), with a per-strand colour
    variation. Roots spread across a small scalp patch around the guide root
    so a guide does not collapse into a single dark knot. Coordinates follow
    the OBJ export convention (mirror X flips x and winding).
    """
    h = snap['hair'][hi]
    S = h['strands']
    P = h['pointsPerStrand']
    parts = h['particles']
    mt = snap['materials'][h['mat']]
    spread = float(mt['floats'].get('_MaxSpread', 0.012))
    light = h['lightCenter']
    sx = -1.0 if mirror else 1.0
    rng = random.Random(7919 + hi * 131)
    root_rng = random.Random(104729 + hi * 977)
    roots = []
    for s in range(S):
        p = parts[s * P]
        ok = math.isfinite(p[0]) and math.isfinite(p[1]) and math.isfinite(p[2])
        roots.append((p[0], p[1], p[2]) if ok else None)
    root_radii = _guide_root_radii(roots, spread)
    # Smooth curve: oversample the guide polyline with Catmull-Rom; never
    # clamp to the guide point count (that only produced the raw polyline).
    N = max(4, points)
    K = max(1, density)
    halfw0 = max(0.00005, width_m * 0.5)
    pos = array.array('f')
    nor = array.array('f')
    col = bytearray()
    idx = array.array('I')
    vbase = 0
    nstr = 0
    ntris = 0
    tau = 2.0 * math.pi
    for s in range(S):
        root_rad = root_radii[s]
        bi = s * P
        pts = []
        cols = []
        for j in range(P):
            p = parts[bi + j]
            if not (math.isfinite(p[0]) and math.isfinite(p[1]) and math.isfinite(p[2])):
                break
            pts.append((p[0], p[1], p[2]))
            cols.append((p[3], p[4], p[5]))
        if len(pts) < 2:
            continue
        rp = _resample(pts, N)
        rc = _resample_cols(cols, N)
        # frames per sample: tangent t, cross-section axes s1, s2
        frames = []
        for k in range(N):
            a = rp[k - 1] if k > 0 else rp[k]
            b = rp[k + 1] if k < N - 1 else rp[k]
            tx, ty, tz = b[0] - a[0], b[1] - a[1], b[2] - a[2]
            tl = math.sqrt(tx * tx + ty * ty + tz * tz) or 1.0
            tx /= tl
            ty /= tl
            tz /= tl
            q = rp[k]
            rx, ry, rz = q[0] - light[0], q[1] - light[1], q[2] - light[2]
            s1x = ty * rz - tz * ry
            s1y = tz * rx - tx * rz
            s1z = tx * ry - ty * rx
            l1 = math.sqrt(s1x * s1x + s1y * s1y + s1z * s1z)
            if l1 < 1e-9:
                if abs(tx) < 0.9:
                    s1x, s1y, s1z = 0.0, -tz, ty
                else:
                    s1x, s1y, s1z = tz, 0.0, -tx
                l1 = math.sqrt(s1x * s1x + s1y * s1y + s1z * s1z)
            s1x /= l1
            s1y /= l1
            s1z /= l1
            s2x = ty * s1z - tz * s1y
            s2y = tz * s1x - tx * s1z
            s2z = tx * s1y - ty * s1x
            frames.append((tx, ty, tz, s1x, s1y, s1z, s2x, s2y, s2z))
        for q in range(K):
            ang = tau * (q + rng.random()) / K
            ca = math.cos(ang)
            sa = math.sin(ang)
            rho = spread * (0.42 + 0.58 * rng.random())
            wob_a = spread * rng.uniform(0.05, 0.22)
            wob_f = rng.uniform(1.0, 2.3)
            wob_p = rng.random() * tau
            bright = 0.60 + 0.30 * rng.random()
            # Uniform disc around the guide root; separate RNG keeps the tip
            # shape identical to the un-spread conversion.
            root_r = root_rad * math.sqrt(root_rng.random())
            # twisted cross-section offset (per sub-strand constant direction)
            ring = []
            for k in range(N):
                lam = k / (N - 1)
                tx, ty, tz, s1x, s1y, s1z, s2x, s2y, s2z = frames[k]
                grow = lam ** 0.9
                fade = 1.0 - grow
                rad = rho * grow
                wob = wob_a * math.sin(wob_f * math.pi * lam * 2.0 + wob_p) * lam
                # off-guide direction u = ca*s1 + sa*s2, lateral v = -sa*s1 + ca*s2
                ux = ca * s1x + sa * s2x
                uy = ca * s1y + sa * s2y
                uz = ca * s1z + sa * s2z
                vx = -sa * s1x + ca * s2x
                vy = -sa * s1y + ca * s2y
                vz = -sa * s1z + ca * s2z
                # root offset: mostly along the scalp tangent (s1), only a
                # little along the scalp normal (s2), fading out toward the tip
                rx = ca * s1x + sa * HAIR_ROOT_NORMAL * s2x
                ry = ca * s1y + sa * HAIR_ROOT_NORMAL * s2y
                rz = ca * s1z + sa * HAIR_ROOT_NORMAL * s2z
                px = rp[k][0] + rad * ux + wob * vx + root_r * fade * rx
                py = rp[k][1] + rad * uy + wob * vy + root_r * fade * ry
                pz = rp[k][2] + rad * uz + wob * vz + root_r * fade * rz
                # ribbon width direction: cross(tangent, radial dir)
                wx = ty * uz - tz * uy
                wy = tz * ux - tx * uz
                wz = tx * uy - ty * ux
                wl = math.sqrt(wx * wx + wy * wy + wz * wz)
                if wl < 1e-9:
                    wx, wy, wz = vx, vy, vz
                else:
                    wx /= wl
                    wy /= wl
                    wz /= wl
                w = halfw0 * (1.0 - 0.62 * lam)
                # vertex A (left), vertex B (right)
                ring.append((px + wx * w, py + wy * w, pz + wz * w, ux * sx, uy, uz,
                             px - wx * w, py - wy * w, pz - wz * w, ux * sx, uy, uz))
                c = rc[k]
                shade = bright * (0.86 + 0.14 * lam)
                r = int(max(0, min(255, round(c[0] * shade * 255))))
                g = int(max(0, min(255, round(c[1] * shade * 255))))
                b = int(max(0, min(255, round(c[2] * shade * 255))))
                col += bytes((r, g, b, 255, r, g, b, 255))
            for k in range(N):
                a = ring[k]
                pos.extend((a[0] * sx, a[1], a[2], a[6] * sx, a[7], a[8]))
                nor.extend((a[3], a[4], a[5], a[9], a[10], a[11]))
            for k in range(N - 1):
                a0 = vbase + k * 2
                a1 = a0 + 2
                if mirror:
                    idx.extend((a0, a1 + 1, a0 + 1, a0, a1, a1 + 1))
                else:
                    idx.extend((a0, a0 + 1, a1 + 1, a0, a1 + 1, a1))
                ntris += 2
            vbase += N * 2
            nstr += 1
    return pos, nor, bytes(col), idx, nstr, ntris


# ---------------------------------------------------------------------------
# Phong tessellation for smooth silhouettes
# ---------------------------------------------------------------------------
# Organic / cloth materials only; hard-surface parts (teeth, nails, sneakers,
# accessories) keep their original crisp edges.
SMOOTH_MATERIALS = frozenset((
    'legs-1', 'face-1', 'hands-1', 'neck-1', 'torso-1', 'forearms-1',
    'feet-1', 'shoulders-1', 'head-1', 'hips-1', 'ears-1', 'nipples-1',
    'lips-1', 'fabric',
))
PHONG_ALPHA = 0.75


def want_smooth(name):
    return (name or '').strip().lower().split(':')[0] in SMOOTH_MATERIALS


def phong_tessellate(pos, nor, uv, inds, alpha=PHONG_ALPHA):
    """Subdivide triangles once and bend edge midpoints along the vertex
    normals (Phong tessellation). Open mesh borders stay linear so adjacent
    body parts never crack apart."""
    out_pos = array.array('f', pos)
    out_nor = array.array('f', nor)
    out_uv = array.array('f', uv) if uv is not None else None
    use = {}
    nt = len(inds) // 3
    for t in range(nt):
        a, b, c = inds[t * 3], inds[t * 3 + 1], inds[t * 3 + 2]
        for e in ((a, b), (b, c), (c, a)):
            k = (e[0], e[1]) if e[0] < e[1] else (e[1], e[0])
            use[k] = use.get(k, 0) + 1
    mids = {}

    def midpoint(i, j):
        k = (i, j) if i < j else (j, i)
        m = mids.get(k)
        if m is not None:
            return m
        ia, ib = i * 3, j * 3
        ax, ay, az = pos[ia], pos[ia + 1], pos[ia + 2]
        bx, by, bz = pos[ib], pos[ib + 1], pos[ib + 2]
        mx, my, mz = (ax + bx) * 0.5, (ay + by) * 0.5, (az + bz) * 0.5
        nax, nay, naz = nor[ia], nor[ia + 1], nor[ia + 2]
        nbx, nby, nbz = nor[ib], nor[ib + 1], nor[ib + 2]
        nx, ny, nz = nax + nbx, nay + nby, naz + nbz
        nl = math.sqrt(nx * nx + ny * ny + nz * nz)
        if nl > 1e-9:
            nx /= nl
            ny /= nl
            nz /= nl
        else:
            nx, ny, nz = nax, nay, naz
        if use.get(k, 0) == 1:
            # border edge: keep the straight seam
            px, py, pz = mx, my, mz
        else:
            # project onto both vertex tangent planes, then blend
            da = (mx - ax) * nax + (my - ay) * nay + (mz - az) * naz
            db = (mx - bx) * nbx + (my - by) * nby + (mz - bz) * nbz
            fx = (mx - nax * da + mx - nbx * db) * 0.5
            fy = (my - nay * da + my - nby * db) * 0.5
            fz = (mz - naz * da + mz - nbz * db) * 0.5
            px = mx + (fx - mx) * alpha
            py = my + (fy - my) * alpha
            pz = mz + (fz - mz) * alpha
        idx = len(out_pos) // 3
        out_pos.extend((px, py, pz))
        out_nor.extend((nx, ny, nz))
        if out_uv is not None:
            ua, va = uv[i * 2], uv[i * 2 + 1]
            ub, vb = uv[j * 2], uv[j * 2 + 1]
            out_uv.extend(((ua + ub) * 0.5, (va + vb) * 0.5))
        mids[k] = idx
        return idx

    out_inds = array.array('I')
    for t in range(nt):
        a, b, c = inds[t * 3], inds[t * 3 + 1], inds[t * 3 + 2]
        ab = midpoint(a, b)
        bc = midpoint(b, c)
        ca = midpoint(c, a)
        out_inds.extend((a, ab, ca, ab, b, bc, ca, bc, c, ab, bc, ca))
    return out_pos, out_nor, out_uv, out_inds


# ---------------------------------------------------------------------------
# GLB container writer
# ---------------------------------------------------------------------------
class GlbBuilder:
    def __init__(self):
        self.blob = bytearray()
        self.views = []
        self.accessors = []
        self.images = []
        self.textures = []
        self.materials = []
        self.samplers = [dict(magFilter=9729, minFilter=9987, wrapS=10497, wrapT=10497)]
        self._image_keys = {}
        self._mat_keys = {}

    def add_view(self, data, target=None):
        pad = (-len(self.blob)) & 3
        if pad:
            self.blob += b'\x00' * pad
        off = len(self.blob)
        self.blob += data
        v = dict(buffer=0, byteOffset=off, byteLength=len(data))
        if target is not None:
            v['target'] = target
        self.views.append(v)
        return len(self.views) - 1

    def add_accessor(self, data, comp_type, count, type_, target=None, minmax=None, normalized=False):
        vi = self.add_view(data, target)
        a = dict(bufferView=vi, componentType=comp_type, count=count, type=type_)
        if normalized:
            a['normalized'] = True
        if minmax is not None:
            a['min'] = minmax[0]
            a['max'] = minmax[1]
        self.accessors.append(a)
        return len(self.accessors) - 1

    def texture(self, png, w, h, key, name=''):
        if key in self._image_keys:
            return self._image_keys[key]
        if png is None:
            self._image_keys[key] = None
            return None
        vi = self.add_view(png)
        self.images.append(dict(bufferView=vi, mimeType='image/png', name=name[:64]))
        self.textures.append(dict(source=len(self.images) - 1, sampler=0))
        ti = len(self.textures) - 1
        self._image_keys[key] = ti
        return ti

    def material(self, name, plan, color_tex_idx, normal_tex_idx):
        key = (name, plan['alpha_mode'], round(plan['cutoff'], 3), tuple(round(c, 4) for c in plan['color']),
               round(plan['roughness'], 3), plan['double_sided'], color_tex_idx, normal_tex_idx)
        if key in self._mat_keys:
            return self._mat_keys[key]
        pbr = dict(baseColorFactor=[round(c, 5) for c in plan['color']],
                   metallicFactor=0.0, roughnessFactor=round(plan['roughness'], 4))
        if color_tex_idx is not None:
            pbr['baseColorTexture'] = dict(index=color_tex_idx)
        mat = dict(name=name[:64], pbrMetallicRoughness=pbr, doubleSided=bool(plan['double_sided']))
        if plan['alpha_mode'] != 'OPAQUE':
            mat['alphaMode'] = plan['alpha_mode']
            if plan['alpha_mode'] == 'MASK':
                mat['alphaCutoff'] = round(plan['cutoff'], 4)
        if normal_tex_idx is not None:
            mat['normalTexture'] = dict(index=normal_tex_idx)
        self.materials.append(mat)
        mi = len(self.materials) - 1
        self._mat_keys[key] = mi
        return mi


# ---------------------------------------------------------------------------
# Main export
# ---------------------------------------------------------------------------
def export_glb(snap, p2c_dir, out_path, name, mirror=True, tex_flip=True,
               hair_density=10, hair_points=48, hair_width_mm=0.45,
               smooth_edges=True, smooth_levels=1, log=None, progress=None):
    t0 = time.time()
    log = log or (lambda s: None)
    store = GlbStore(p2c_dir, tex_flip)
    gb = GlbBuilder()
    meshes = snap['meshes']
    mats = snap['materials']
    geo_by_mesh = {}
    for g in snap['geometry']:
        geo_by_mesh.setdefault(g['mesh'], g)

    counts = dict(draws=0, verts=0, tris=0, skipped=0, hair_systems=0, hair_strands=0,
                  hair_verts=0, hair_tris=0, textures=0, empty=0)
    warnings = []
    primitives = []
    mat_idx_cache = {}

    # plan all used materials and count image jobs up front (for progress)
    used_order = []
    seen_mi = set()
    for d in snap['draws']:
        mi = d['mat']
        if 0 <= mi < len(mats) and mi not in seen_mi:
            seen_mi.add(mi)
            used_order.append(mi)
    plans = {}
    jobs = set()
    for mi in used_order:
        pl = plan_material(mats[mi])
        plans[mi] = pl
        if pl.get('skip'):
            continue
        ct = pl.get('color_tex')
        if ct:
            jobs.add(('img', ct['color_idx'], ct['alpha_idx'], round(ct['alpha_scale'], 4)))
        if pl.get('normal_tex') is not None and pl['normal_tex'] >= 0:
            jobs.add(('img', pl['normal_tex'], None, 1.0))
    ndraws = len(snap['draws'])
    nhair = len(snap.get('hair') or [])
    total_units = len(jobs) + ndraws + nhair + 1
    unit_state = {'done': 0}

    def tick(label):
        unit_state['done'] += 1
        if progress is not None:
            progress(unit_state['done'], total_units, label)

    emitted_jobs = set()

    def gltf_mat_for(mi):
        if mi in mat_idx_cache:
            return mat_idx_cache[mi]
        m = mats[mi]
        plan = plans[mi]
        if plan.get('skip'):
            log('材质 %d %s 跳过: %s' % (mi, m['name'], plan['skip']))
            mat_idx_cache[mi] = None
            return None
        ct = None
        ntex = None
        if plan.get('color_tex'):
            args = plan['color_tex']
            jk = ('img', args['color_idx'], args['alpha_idx'], round(args['alpha_scale'], 4))
            png, w, h = store.image_png(args['color_idx'], args['alpha_idx'], args['alpha_scale'])
            if png is not None:
                ct = gb.texture(png, w, h, jk, m['name'])
            if jk not in emitted_jobs:
                emitted_jobs.add(jk)
                tick('GLB 贴图')
        if plan.get('normal_tex') is not None and plan['normal_tex'] >= 0:
            jk = ('img', plan['normal_tex'], None, 1.0)
            png, w, h = store.image_png(plan['normal_tex'], None, 1.0)
            if png is not None:
                ntex = gb.texture(png, w, h, jk, m['name'] + '_N')
            if jk not in emitted_jobs:
                emitted_jobs.add(jk)
                tick('GLB 贴图')
        gname = 'm%02d_%s' % (mi, base.safe_name(m['name'], 'mat'))
        gm = gb.material(gname, plan, ct, ntex)
        mat_idx_cache[mi] = gm
        return gm

    # ---- regular draws -----------------------------------------------------
    for di, d in enumerate(snap['draws']):
        tick('GLB 网格 %d/%d' % (di + 1, ndraws))
        mesh = meshes[d['mesh']]
        sub = d['sub']
        if sub < 0 or sub >= len(mesh['subs']):
            warnings.append('draw %d: bad submesh %d' % (di, sub))
            continue
        topo, idx = mesh['subs'][sub]
        if len(idx) == 0:
            counts['empty'] += 1
            continue
        gi = gltf_mat_for(d['mat'])
        if gi is None:
            counts['skipped'] += 1
            continue
        mi = d['mat']
        m = mats[mi]
        nv = len(mesh['verts']) // 3
        g = geo_by_mesh.get(d['mesh']) if d['buffered'] else None
        if g is not None and len(g['baseVertices']) >= nv * 3:
            pv = g['baseVertices']
            pn = g['baseNormals'] if len(g['baseNormals']) >= nv * 3 else mesh['norms']
        else:
            pv = mesh['verts']
            pn = mesh['norms']
        if len(pv) < nv * 3:
            warnings.append('draw %d: vertex buffer shorter than mesh' % di)
            pv = mesh['verts']
        # referenced vertices only
        order = []
        remap = {}
        for i in idx:
            if i < 0 or i >= nv:
                raise ValueError('draw %d: index %d out of range %d' % (di, i, nv))
            if i not in remap:
                remap[i] = len(order)
                order.append(i)
        has_vt = len(mesh['uvs'][0]) >= nv * 4
        has_vn = len(pn) >= nv * 3
        # texture transform (only the base-colour slot matters for display)
        su = sv = 1.0
        ou = ov = 0.0
        te = _tex_entry(m, '_MainTex') or _tex_entry(m, '_ColorTex') or _tex_entry(m, '_AlphaTex')
        if te is not None:
            su, sv = te[2][0], te[2][1]
            ou, ov = te[3][0], te[3][1]
        sx = -1.0 if mirror else 1.0
        ix = d['matrix']
        pos = array.array('f')
        nor = array.array('f')
        uv = array.array('f')
        for i in order:
            x, y, z = base.xform(ix, pv[i * 3], pv[i * 3 + 1], pv[i * 3 + 2])
            pos.extend((x * sx, y, z))
        if has_vn:
            for i in order:
                x, y, z = base.rotate(ix, pn[i * 3], pn[i * 3 + 1], pn[i * 3 + 2])
                ln = math.sqrt(x * x + y * y + z * z)
                if ln > 1e-12:
                    x /= ln
                    y /= ln
                    z /= ln
                else:
                    x, y, z = 0.0, 1.0, 0.0
                nor.extend((x * sx, y, z))
        if has_vt:
            uvs = mesh['uvs'][0]
            for i in order:
                u = uvs[i * 4] * su + ou
                v = 1.0 - (uvs[i * 4 + 1] * sv + ov)
                uv.extend((u, v))
        # indices
        inds = array.array('I')
        if topo == 0:
            for t in range(0, len(idx) - 2, 3):
                a, b, c = remap[idx[t]], remap[idx[t + 1]], remap[idx[t + 2]]
                if mirror:
                    b, c = c, b
                inds.extend((a, b, c))
        elif topo == 2:
            for t in range(0, len(idx) - 3, 4):
                a, b, c, q = remap[idx[t]], remap[idx[t + 1]], remap[idx[t + 2]], remap[idx[t + 3]]
                if mirror:
                    inds.extend((a, c, b, a, q, c))
                else:
                    inds.extend((a, b, c, a, c, q))
        else:
            warnings.append('draw %d: topology %d unsupported in GLB' % (di, topo))
            continue
        if not inds:
            counts['empty'] += 1
            continue
        # bend coarse triangles along their normals so silhouettes read as curves
        if smooth_edges and topo == 0 and has_vn and want_smooth(m['name']):
            for _ in range(max(1, smooth_levels)):
                pos, nor, uv, inds = phong_tessellate(pos, nor, uv if has_vt else None, inds)
        # accessors
        np_ = len(pos) // 3
        mn = [min(pos[0::3]), min(pos[1::3]), min(pos[2::3])]
        mx = [max(pos[0::3]), max(pos[1::3]), max(pos[2::3])]
        ap = gb.add_accessor(pos.tobytes(), 5126, np_, 'VEC3', 34962, (mn, mx))
        attrs = {'POSITION': ap}
        if has_vn:
            attrs['NORMAL'] = gb.add_accessor(nor.tobytes(), 5126, np_, 'VEC3', 34962)
        if has_vt:
            attrs['TEXCOORD_0'] = gb.add_accessor(uv.tobytes(), 5126, np_, 'VEC2', 34962)
        ai = gb.add_accessor(inds.tobytes(), 5125, len(inds), 'SCALAR', 34963)
        primitives.append(dict(attributes=attrs, indices=ai, material=gi, mode=4))
        counts['draws'] += 1
        counts['verts'] += np_
        counts['tris'] += len(inds) // 3

    # ---- hair --------------------------------------------------------------
    hair_stats = []
    for hi in range(len(snap.get('hair') or [])):
        tick('GLB 头发 %d/%d' % (hi + 1, nhair))
        h = snap['hair'][hi]
        if h.get('strands', 0) <= 0 or not h.get('particles'):
            continue
        ha = build_hair_arrays(snap, hi, hair_density, hair_points,
                               hair_width_mm / 1000.0, mirror)
        pos, nor, colb, inds, nstr, ntris = ha
        if not inds:
            continue
        mt = mats[h['mat']]
        plan = dict(alpha_mode='OPAQUE', cutoff=0.0, color=[1.0, 1.0, 1.0, 1.0],
                    double_sided=True, roughness=0.52)
        gname = 'hair%02d_%s' % (hi, base.safe_name(mt['name'], 'hair'))
        gi = gb.material(gname, plan, None, None)
        nvert = len(pos) // 3
        mn = [min(pos[0::3]), min(pos[1::3]), min(pos[2::3])]
        mx = [max(pos[0::3]), max(pos[1::3]), max(pos[2::3])]
        attrs = {'POSITION': gb.add_accessor(pos.tobytes(), 5126, nvert, 'VEC3', 34962, (mn, mx))}
        if nor:
            attrs['NORMAL'] = gb.add_accessor(nor.tobytes(), 5126, len(nor) // 3, 'VEC3', 34962)
        if colb:
            attrs['COLOR_0'] = gb.add_accessor(colb, 5121, len(colb) // 4, 'VEC4', 34962, normalized=True)
        ai = gb.add_accessor(inds.tobytes(), 5125, len(inds), 'SCALAR', 34963)
        primitives.append(dict(attributes=attrs, indices=ai, material=gi, mode=4))
        counts['hair_systems'] += 1
        counts['hair_strands'] += nstr
        counts['hair_verts'] += nvert
        counts['hair_tris'] += ntris
        hair_stats.append(dict(index=hi, guides=h['strands'], sub=nstr, verts=nvert, tris=ntris,
                               spread=float(mt['floats'].get('_MaxSpread', 0.012))))
        log('头发 %d: 引导 %d -> 细分 %d 根, %d 顶点, %d 三角' % (hi, h['strands'], nstr, nvert, ntris))

    if not primitives:
        raise ValueError('没有可导出的几何体')

    counts['textures'] = len(gb.images)
    gltf = dict(
        asset=dict(version='2.0', generator='P2cConverter GLB exporter'),
        scene=0,
        scenes=[dict(nodes=[0], name=name)],
        nodes=[dict(mesh=0, name=name)],
        meshes=[dict(name=name, primitives=primitives)],
        materials=gb.materials,
        textures=gb.textures,
        images=gb.images,
        samplers=gb.samplers,
        accessors=gb.accessors,
        bufferViews=gb.views,
        buffers=[dict(byteLength=0)],
    )
    if not gb.textures:
        for k in ('textures', 'images', 'samplers'):
            gltf.pop(k)
    # JSON chunk (4-byte aligned with spaces)
    js = json.dumps(gltf, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    js += b' ' * ((-len(js)) & 3)
    # BIN chunk (4-byte aligned with zeros)
    binc = bytes(gb.blob)
    bpad = b''
    if len(binc) & 3:
        bpad = b'\x00' * (4 - (len(binc) & 3))
    total = 12 + 8 + len(js) + 8 + len(binc) + len(bpad)
    with open(out_path, 'wb') as f:
        f.write(struct.pack('<4sII', b'glTF', 2, total))
        f.write(struct.pack('<I4s', len(js), b'JSON'))
        f.write(js)
        f.write(struct.pack('<I4s', len(binc) + len(bpad), b'BIN\x00'))
        f.write(binc)
        f.write(bpad)
    tick('GLB 完成')
    log('GLB written: %.1f MB, %d draws, %d verts, %d tris (+%d hair tris) in %.1fs' % (
        total / 1048576.0, counts['draws'], counts['verts'], counts['tris'], counts['hair_tris'],
        time.time() - t0))
    return dict(counts=counts, warnings=warnings, notes=store.notes, hair=hair_stats,
                size=total, materials=len(gb.materials), images=len(gb.images))



# ---------------------------------------------------------------------------
# Offline viewer page (three.js) next to the GLB
# ---------------------------------------------------------------------------
def install_viewer(out_dir, name, glb_size, max_embed_mb, log=None):
    """Copy the offline viewer next to the GLB and write <name>_view.html.

    When the GLB fits the embed limit, viewer/<name>.model.js carries it as
    base64 so double-clicking the html shows the model without any dialog.
    Otherwise the html opens the viewer's drop zone (drag the .glb in).
    """
    import base64
    import shutil
    import urllib.parse
    log = log or (lambda s: None)
    here = os.path.dirname(os.path.abspath(__file__))
    src_dir = os.path.join(os.path.dirname(here), 'viewer')
    dst_dir = os.path.join(out_dir, 'viewer')
    os.makedirs(os.path.join(dst_dir, 'libs'), exist_ok=True)
    for rel in ('viewer.html', os.path.join('libs', 'three.min.js'),
                os.path.join('libs', 'GLTFLoader.js'), os.path.join('libs', 'OrbitControls.js')):
        s = os.path.join(src_dir, rel)
        d = os.path.join(dst_dir, rel)
        if not os.path.isfile(s):
            log('viewer template missing: ' + s)
            continue
        if (not os.path.isfile(d)) or os.path.getsize(s) != os.path.getsize(d):
            shutil.copyfile(s, d)
    embedded = glb_size <= max_embed_mb * 1048576.0
    model_js = os.path.join(dst_dir, name + '.model.js')
    if embedded:
        with open(os.path.join(out_dir, name + '.glb'), 'rb') as f:
            b64 = base64.b64encode(f.read()).decode('ascii')
        with open(model_js, 'w', encoding='ascii', newline='\n') as f:
            f.write('window.__P2C_MODEL_B64="' + b64 + '";\n')
    elif os.path.isfile(model_js):
        try:
            os.remove(model_js)
        except OSError:
            pass
    q = 'viewer/viewer.html?title=' + urllib.parse.quote(name)
    if embedded:
        q += '&m=' + urllib.parse.quote(name + '.model.js')
    html = ('<!DOCTYPE html>\n<html lang="zh-CN"><head><meta charset="utf-8">\n'
            '<meta http-equiv="refresh" content="0; url=%s">\n'
            '<title>%s - 模型查看</title></head>\n'
            '<body style="background:#0e1014;color:#cfd8e6;font-family:sans-serif">\n'
            '<p style="margin:40px">正在打开模型查看器… 若没有自动跳转，'
            '<a style="color:#7fb0ff" href="%s">点这里</a>。</p>\n'
            '</body></html>\n') % (q, name, q)
    view_path = os.path.join(out_dir, name + '_view.html')
    with open(view_path, 'w', encoding='utf-8', newline='\n') as f:
        f.write(html)
    log('查看页: %s%s' % (view_path, '' if embedded else '（GLB 较大未内嵌，页面里拖入 glb）'))
    return dict(html=os.path.basename(view_path), embedded=embedded)


def _cli(argv):
    out_dir = None
    mirror = True
    flip = True
    density = 10
    points = 48
    width_mm = 0.45
    smooth_edges = True
    smooth_levels = 1
    target = None
    i = 0
    while i < len(argv):
        a = argv[i]
        if a in ('-o', '--out-dir'):
            out_dir = argv[i + 1]
            i += 2
        elif a == '--no-mirror':
            mirror = False
            i += 1
        elif a == '--no-tex-flip':
            flip = False
            i += 1
        elif a == '--hair-density':
            density = int(argv[i + 1])
            i += 2
        elif a == '--hair-points':
            points = int(argv[i + 1])
            i += 2
        elif a == '--hair-width':
            width_mm = float(argv[i + 1])
            i += 2
        elif a == '--no-smooth':
            smooth_edges = False
            i += 1
        elif a == '--smooth-levels':
            smooth_levels = max(1, min(3, int(argv[i + 1])))
            i += 2
        else:
            target = a
            i += 1
    p2c = base.find_p2c(target)
    if out_dir is None:
        b = os.path.basename(p2c)
        if b.endswith('.p2c'):
            b = b[:-4]
        if b.endswith('.assetbundle'):
            b = b[:-len('.assetbundle')]
        out_dir = os.path.join(os.path.dirname(p2c), base.safe_name(b, 'person') + '_obj')
    os.makedirs(out_dir, exist_ok=True)
    snap = base.read_snapshot(base.unpack_packed(open(os.path.join(p2c, 'snapshot.p2cn'), 'rb').read()))
    b = os.path.basename(os.path.abspath(out_dir).rstrip('\\/'))
    if b.endswith('_obj'):
        b = b[:-4]
    res = export_glb(snap, p2c, os.path.join(out_dir, b + '.glb'), b, mirror, flip,
                     density, points, width_mm,
                     smooth_edges=smooth_edges, smooth_levels=smooth_levels, log=print)
    for n in res['notes'][:20]:
        print('TEX', n)
    for w in res['warnings'][:20]:
        print('WARN', w)
    return 0


if __name__ == '__main__':
    import sys
    sys.exit(_cli(sys.argv[1:]))
