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
import re
import struct
import sys
import time
import zlib
from concurrent.futures import ProcessPoolExecutor, as_completed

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


# 2-bit color indices / 3-bit alpha indices for a whole block row (4 pixels).
# DXT stores 4x4 blocks row-major: four 2-bit color indices fill one byte per
# row, and four 3-bit alpha indices fill 12 bits per row.
_ROW_IDX = tuple(tuple((b >> (2 * k)) & 3 for k in range(4)) for b in range(256))
_AROW_IDX = tuple(tuple((v >> (3 * k)) & 7 for k in range(4)) for v in range(4096))
_RGB565_LUT = None


def _rgb565_luts():
    global _RGB565_LUT
    if _RGB565_LUT is None:
        comp = []
        rgba = []
        for c in range(65536):
            r = ((c >> 11) & 31)
            g = ((c >> 5) & 63)
            b = (c & 31)
            r = (r << 3) | (r >> 2)
            g = (g << 2) | (g >> 4)
            b = (b << 3) | (b >> 2)
            comp.append((r, g, b))
            rgba.append(bytes((r, g, b, 255)))
        _RGB565_LUT = (tuple(comp), tuple(rgba))
    return _RGB565_LUT


def decode_dxt(data, w, h, dxt1):
    """Decode mip 0 of DXT1 / DXT5 into RGBA rows (bottom-up as stored).

    Row-wise lookup tables instead of per-pixel shifts: each block row (4
    pixels) is assembled from four palette bytes, which keeps 1024x1024
    textures well under a second in pure Python.
    """
    bw = (w + 3) // 4
    bh = (h + 3) // 4
    bs = 8 if dxt1 else 16
    need = bw * bh * bs
    if len(data) < need:
        raise ValueError('DXT data too short (%d < %d)' % (len(data), need))
    out = bytearray(w * h * 4)
    stride = w * 4
    row_idx = _ROW_IDX
    comp, rgba = _rgb565_luts()
    mv = memoryview(data)
    p = 0
    if dxt1:
        for by in range(bh):
            y0 = by * 4
            rows = min(4, h - y0)
            base = y0 * stride
            full_cols = w == 4 * bw  # w multiple of 4: every block row is full
            for bx in range(bw):
                x0 = bx * 4
                blk = mv[p:p + 8]
                p += 8
                c0 = blk[0] | (blk[1] << 8)
                c1 = blk[2] | (blk[3] << 8)
                idxs = blk[4] | (blk[5] << 8) | (blk[6] << 16) | (blk[7] << 24)
                a = comp[c0]
                b = comp[c1]
                if c0 <= c1:
                    tab = (rgba[c0], rgba[c1],
                           bytes(((a[0] + b[0]) >> 1, (a[1] + b[1]) >> 1, (a[2] + b[2]) >> 1, 255)),
                           b'\x00\x00\x00\x00')
                else:
                    tab = (rgba[c0], rgba[c1],
                           bytes(((2 * a[0] + b[0]) // 3, (2 * a[1] + b[1]) // 3, (2 * a[2] + b[2]) // 3, 255)),
                           bytes(((a[0] + 2 * b[0]) // 3, (a[1] + 2 * b[1]) // 3, (a[2] + 2 * b[2]) // 3, 255)))
                o = base + x0 * 4
                if full_cols and rows == 4:
                    i = row_idx[idxs & 255]
                    out[o:o + 16] = tab[i[0]] + tab[i[1]] + tab[i[2]] + tab[i[3]]
                    o += stride
                    i = row_idx[(idxs >> 8) & 255]
                    out[o:o + 16] = tab[i[0]] + tab[i[1]] + tab[i[2]] + tab[i[3]]
                    o += stride
                    i = row_idx[(idxs >> 16) & 255]
                    out[o:o + 16] = tab[i[0]] + tab[i[1]] + tab[i[2]] + tab[i[3]]
                    o += stride
                    i = row_idx[(idxs >> 24) & 255]
                    out[o:o + 16] = tab[i[0]] + tab[i[1]] + tab[i[2]] + tab[i[3]]
                    continue
                cols = min(4, w - x0)
                n = cols * 4
                for r in range(rows):
                    i = row_idx[(idxs >> (8 * r)) & 255]
                    rb = tab[i[0]] + tab[i[1]] + tab[i[2]] + tab[i[3]]
                    out[o + r * stride:o + r * stride + n] = rb if n == 16 else rb[:n]
    else:
        for by in range(bh):
            y0 = by * 4
            rows = min(4, h - y0)
            base = y0 * stride
            full_cols = w == 4 * bw
            for bx in range(bw):
                x0 = bx * 4
                blk = mv[p:p + 16]
                p += 16
                a0 = blk[0]
                a1 = blk[1]
                abits = int.from_bytes(blk[2:8], 'little')
                c0 = blk[8] | (blk[9] << 8)
                c1 = blk[10] | (blk[11] << 8)
                cbits = blk[12] | (blk[13] << 8) | (blk[14] << 16) | (blk[15] << 24)
                a = comp[c0]
                b = comp[c1]
                p0 = a
                p1 = b
                p2 = ((2 * a[0] + b[0]) // 3, (2 * a[1] + b[1]) // 3, (2 * a[2] + b[2]) // 3)
                p3 = ((a[0] + 2 * b[0]) // 3, (a[1] + 2 * b[1]) // 3, (a[2] + 2 * b[2]) // 3)
                apal = _alpha_palette(a0, a1)
                tab = []
                for (r_, g_, b_) in (p0, p1, p2, p3):
                    for av in apal:
                        tab.append(bytes((r_, g_, b_, av)))
                o = base + x0 * 4
                if full_cols and rows == 4:
                    ci = row_idx[cbits & 255]
                    ai = _AROW_IDX[abits & 4095]
                    out[o:o + 16] = (tab[ci[0] * 8 + ai[0]] + tab[ci[1] * 8 + ai[1]] +
                                     tab[ci[2] * 8 + ai[2]] + tab[ci[3] * 8 + ai[3]])
                    o += stride
                    ci = row_idx[(cbits >> 8) & 255]
                    ai = _AROW_IDX[(abits >> 12) & 4095]
                    out[o:o + 16] = (tab[ci[0] * 8 + ai[0]] + tab[ci[1] * 8 + ai[1]] +
                                     tab[ci[2] * 8 + ai[2]] + tab[ci[3] * 8 + ai[3]])
                    o += stride
                    ci = row_idx[(cbits >> 16) & 255]
                    ai = _AROW_IDX[(abits >> 24) & 4095]
                    out[o:o + 16] = (tab[ci[0] * 8 + ai[0]] + tab[ci[1] * 8 + ai[1]] +
                                     tab[ci[2] * 8 + ai[2]] + tab[ci[3] * 8 + ai[3]])
                    o += stride
                    ci = row_idx[(cbits >> 24) & 255]
                    ai = _AROW_IDX[(abits >> 36) & 4095]
                    out[o:o + 16] = (tab[ci[0] * 8 + ai[0]] + tab[ci[1] * 8 + ai[1]] +
                                     tab[ci[2] * 8 + ai[2]] + tab[ci[3] * 8 + ai[3]])
                    continue
                cols = min(4, w - x0)
                n = cols * 4
                for r in range(rows):
                    ci = row_idx[(cbits >> (8 * r)) & 255]
                    ai = _AROW_IDX[(abits >> (12 * r)) & 4095]
                    rb = (tab[ci[0] * 8 + ai[0]] + tab[ci[1] * 8 + ai[1]] +
                          tab[ci[2] * 8 + ai[2]] + tab[ci[3] * 8 + ai[3]])
                    out[o + r * stride:o + r * stride + n] = rb if n == 16 else rb[:n]
    return bytes(out)


def _dxt_mean(data, w, h, dxt1):
    """Mean RGBA (0..1) of a DXT1/DXT5 mip 0, sampling at most ~16x16 blocks."""
    bw = (w + 3) // 4
    bh = (h + 3) // 4
    step = 1
    while (bw // step) * (bh // step) > 1024:
        step += 1
    bs = 8 if dxt1 else 16
    need = bw * bh * bs
    if len(data) < need:
        raise ValueError('DXT data too short (%d < %d)' % (len(data), need))
    sr = sg = sb = sa = 0.0
    cnt = 0
    for by in range(0, bh, step):
        y0 = by * 4
        rows = min(4, h - y0)
        for bx in range(0, bw, step):
            x0 = bx * 4
            cols = min(4, w - x0)
            p = (by * bw + bx) * bs
            blk = data[p:p + bs]
            if dxt1:
                c0 = blk[0] | (blk[1] << 8)
                c1 = blk[2] | (blk[3] << 8)
                cbits = blk[4] | (blk[5] << 8) | (blk[6] << 16) | (blk[7] << 24)
                pal = _dxt_palettes(c0, c1, True)
                for r in range(rows):
                    for c in range(cols):
                        i = r * 4 + c
                        ci = (cbits >> (2 * i)) & 3
                        if c0 <= c1 and ci == 3:
                            continue
                        rgb = pal[ci]
                        sr += rgb[0]
                        sg += rgb[1]
                        sb += rgb[2]
                        sa += 255
                        cnt += 1
            else:
                a0 = blk[0]
                a1 = blk[1]
                abits = int.from_bytes(blk[2:8], 'little')
                c0 = blk[8] | (blk[9] << 8)
                c1 = blk[10] | (blk[11] << 8)
                cbits = blk[12] | (blk[13] << 8) | (blk[14] << 16) | (blk[15] << 24)
                pal = _dxt_palettes(c0, c1, False)
                apal = _alpha_palette(a0, a1)
                for r in range(rows):
                    for c in range(cols):
                        i = r * 4 + c
                        rgb = pal[(cbits >> (2 * i)) & 3]
                        sr += rgb[0]
                        sg += rgb[1]
                        sb += rgb[2]
                        sa += apal[(abits >> (3 * i)) & 7]
                        cnt += 1
    if cnt == 0:
        return (0.0, 0.0, 0.0, 0.0)
    d = cnt * 255.0
    return (sr / d, sg / d, sb / d, sa / d)


# ---------------------------------------------------------------------------
# Texture downscaling (preview-friendly size cap)
# ---------------------------------------------------------------------------
def _half_rgba(data, w, h):
    """2x box downscale: average each 2x2 pixel block, truncated per pass."""
    nw = w >> 1
    nh = h >> 1
    words = memoryview(data).cast('I')
    out = array.array('I', bytes(nw * nh * 4))
    mask = 0xFEFEFEFE
    for y in range(nh):
        r0 = words[(2 * y) * w:(2 * y + 1) * w]
        r1 = words[(2 * y + 1) * w:(2 * y + 2) * w]
        oo = y * nw
        for x in range(nw):
            a = x << 1
            p = ((r0[a] & mask) >> 1) + ((r0[a + 1] & mask) >> 1)
            q = ((r1[a] & mask) >> 1) + ((r1[a + 1] & mask) >> 1)
            out[oo + x] = ((p & mask) >> 1) + ((q & mask) >> 1)
    return out.tobytes(), nw, nh


def _resize_nearest(data, w, h, nw, nh):
    out = bytearray(nw * nh * 4)
    xs = [min(w - 1, int((x + 0.5) * w / nw)) * 4 for x in range(nw)]
    for y in range(nh):
        sy = min(h - 1, int((y + 0.5) * h / nh))
        srow = sy * w * 4
        o = y * nw * 4
        for x in range(nw):
            sx = xs[x]
            out[o:o + 4] = data[srow + sx:srow + sx + 4]
            o += 4
    return bytes(out), nw, nh


def downscale_rgba(data, w, h, max_side):
    """Shrink RGBA to fit max_side on its longer edge (box filter for 2x steps).

    Large 4K textures from "high" exports exceed WebGL memory budgets once a
    whole model is visible at once; capping them keeps the preview viewer
    stable while 2x/4x box filtering keeps mip-less detail clean.
    """
    if max_side <= 0 or (w <= max_side and h <= max_side):
        return data, w, h
    scale = max_side / float(max(w, h))
    nw = max(1, int(round(w * scale)))
    nh = max(1, int(round(h * scale)))
    if sys.byteorder != 'little':
        return _resize_nearest(data, w, h, nw, nh)
    while w >= nw * 2 and h >= nh * 2 and w % 2 == 0 and h % 2 == 0 and h >= 2:
        data, w, h = _half_rgba(data, w, h)
    if w != nw or h != nh:
        return _resize_nearest(data, w, h, nw, nh)
    return data, w, h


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
    def __init__(self, p2c_dir, flip, max_tex=0, keep_tex=None):
        self.p2c_dir = p2c_dir
        self.flip = flip
        self.max_tex = max_tex or 0
        self.keep_tex = set(keep_tex or ())  # texture indices kept at full size (skin)
        self.raw = {}
        self.images = {}     # cache key -> png bytes (or None)
        self._stats = {}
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
            if self.max_tex > 0 and idx not in self.keep_tex and (w > self.max_tex or h > self.max_tex):
                ow, oh = w, h
                rgba, w, h = downscale_rgba(rgba, w, h, self.max_tex)
                self.notes.append('texture %d resized %dx%d -> %dx%d' % (idx, ow, oh, w, h))
            t = dict(w=w, h=h, rgba=rgba, name=t0.get('name', ''), linear=t0.get('linear', False))
        except Exception as e:
            self.notes.append('texture %d skipped: %s' % (idx, e))
            t = None
        self.raw[idx] = t
        return t

    def stats(self, idx):
        """Mean (r, g, b, a) of a texture in 0..1, cached; None if unavailable.

        DXT textures are sampled block-wise instead of fully decoded: planning
        only needs averages (gloss/specular/alpha strength), so this avoids
        spending a full decode on textures that are not embedded in the GLB.
        """
        if idx is None or idx < 0:
            return None
        if idx in self._stats:
            return self._stats[idx]
        res = None
        try:
            src_path = os.path.join(self.p2c_dir, 't%04d.p2ct' % idx)
            if not os.path.isfile(src_path):
                raise IOError('file missing')
            t0 = base.read_texture(src_path)
            if t0.get('cube'):
                raise ValueError('cubemap')
            w, h, fmt, data = t0['w'], t0['h'], t0['format'], t0['data']
            n = w * h
            if fmt in (10, 12):
                res = _dxt_mean(data, w, h, fmt == 10)
            elif fmt == 4:  # RGBA32
                if len(data) < n * 4:
                    raise ValueError('RGBA32 data short')
                s = [sum(data[i:n * 4:4]) / (n * 255.0) for i in range(4)]
                res = (s[0], s[1], s[2], s[3])
            elif fmt == 3:  # RGB24
                if len(data) < n * 3:
                    raise ValueError('RGB24 data short')
                res = (sum(data[0:n * 3:3]) / (n * 255.0),
                       sum(data[1:n * 3:3]) / (n * 255.0),
                       sum(data[2:n * 3:3]) / (n * 255.0), 1.0)
            elif fmt == 14:  # BGRA32
                if len(data) < n * 4:
                    raise ValueError('BGRA32 data short')
                res = (sum(data[2:n * 4:4]) / (n * 255.0),
                       sum(data[1:n * 4:4]) / (n * 255.0),
                       sum(data[0:n * 4:4]) / (n * 255.0),
                       sum(data[3:n * 4:4]) / (n * 255.0))
            elif fmt == 5:  # ARGB32
                if len(data) < n * 4:
                    raise ValueError('ARGB32 data short')
                res = (sum(data[1:n * 4:4]) / (n * 255.0),
                       sum(data[2:n * 4:4]) / (n * 255.0),
                       sum(data[3:n * 4:4]) / (n * 255.0),
                       sum(data[0:n * 4:4]) / (n * 255.0))
            elif fmt == 1:  # Alpha8
                if len(data) < n:
                    raise ValueError('Alpha8 data short')
                res = (1.0, 1.0, 1.0, sum(data[:n]) / (n * 255.0))
            else:
                raise ValueError('unsupported texture format %s' % base.TF.get(fmt, fmt))
        except Exception:
            res = None
        self._stats[idx] = res
        return res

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
                    # No _MainTex: SeparateAlpha textures (tattoos, lashes,
                    # masks) carry grey/white ink detail in RGB; keep it.
                    w, h = alpha['w'], alpha['h']
                    buf = bytearray(alpha['rgba'])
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


def _srgb_to_linear(c):
    c = max(0.0, min(1.0, float(c)))
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def _luminance(rgb):
    return 0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2]


def _vec4(vec, key, default):
    v = list(vec.get(key, default))
    while len(v) < 4:
        v.append(1.0)
    return [max(0.0, min(1.0, float(c))) for c in v[:4]]


MATERIAL_GROUPS = ('头发', '皮肤', '衣服', '五官', '其他')


def material_group_hint(name, shader='', hair=False):
    """Best-effort UI group written into glTF material extras.group."""
    if hair:
        return '头发'
    sh = str(shader or '')
    if 'HairOpt' in sh or 'MainSeparateAlphaLayerScalp' in sh:
        return '头发'
    raw = str(name or '')
    n = re.sub(r'^m\d+_', '', raw, flags=re.I).lower()
    if re.match(r'^hair', raw, flags=re.I) or re.search(r'(hair|scalp|bangs|ponytail|braid|wig)', n):
        return '头发'
    if re.search(r'(fabric|cloth|gown|skirt|dress|panty|pantie|lingerie|underwear|sock|stocking|sneaker|shoe|boot|glove|shirt|pants|shorts|jacket|coat|sweater|hoodie|belt|collar|sleeve|halter|strap|trim|outfit|uniform|costume|bikini|swimsuit|legging|tights|chest|waist|legs_\d|exoflex)', n):
        return '衣服'
    if re.search(r'(pupil|iris|sclera|cornea|eyereflection|lacrimal|eyelash|eyebrow|brow|tear|nostril|lips|gums|teeth|tooth|tongue|innermouth|mouth|toenail|fingernail|nail|eye|shadow_side|shadow_top|reflect)', n):
        return '五官'
    base = re.sub(r'[-_ ]?\d+$', '', n)
    skin_names = {'legs', 'face', 'hands', 'hand', 'shoulders', 'shoulder', 'neck', 'hips', 'hip',
                  'torso', 'nipples', 'forearms', 'forearm', 'feet', 'foot', 'head', 'ears', 'ear',
                  'arms', 'arm', 'thighs', 'belly'}
    if re.match(r'^(legs|face|hands|shoulders|neck|hips|torso|nipples|forearms|feet|head|ears)-1$', n) or \
            base in skin_names or re.search(r'(^|[_\-])(skin|body)([_\-]|$)', n):
        return '皮肤'
    return '其他'


# Eye catch-light shells (EyeReflection / Iris_Reflect ...) are black diffuse
# layers whose only job is a boosted specular reflection. At full strength they
# white out the eyes in a real-time viewer, so the converter marks the
# strongest shell with a tuned baseline (4% opacity, glossy, 0.10x reflection).
# The viewer applies these as the material's default and still lets the user
# override or reset them.
EYE_REFLECT_DEFAULTS = dict(opacity=0.04, roughness=0.21, metalness=0.0, reflect=0.1)
EYE_REFLECT_MIN_SCORE = 3.0

# Every hair-group material (HairOpt strands and painted scalp caps) starts
# with this tuned baseline: fully opaque, matte, subtle 0.07x reflection.
HAIR_DEFAULTS = dict(opacity=1.0, roughness=0.0, metalness=0.0, reflect=0.07)


def _eye_reflect_score(m):
    """How strongly a material looks like an eye reflection shell."""
    sh = str(m.get('shader', ''))
    if 'HairOpt' in sh or not ('Transparent' in sh or 'Glass' in sh):
        return 0.0
    fl = m.get('floats', {})
    col = _vec4(m.get('vectors', {}), '_Color', (1.0, 1.0, 1.0, 1.0))
    # Reflection shells carry no diffuse colour of their own.
    if max(col[0], col[1], col[2]) > 0.05:
        return 0.0
    spec_int = max(0.0, float(fl.get('_SpecInt', 1.0)))
    if 'Glass' in sh and 'Transparent' not in sh:
        spec = _vec4(m.get('vectors', {}), '_SpecColor', (1.0, 1.0, 1.0, 1.0))
        score = _luminance(spec[:3]) * spec_int
    else:
        ibl = max(0.0, min(1.0, float(fl.get('_IBLFilter', 0.0))))
        score = spec_int * (1.0 + float(fl.get('_SpecOffset', 0.0))) * (1.0 + 2.0 * ibl)
    if float(fl.get('_GlossOffset', 0.0)) >= 0.5:
        score += 1.0
    if float(fl.get('_SpecOffset', 0.0)) >= 0.5:
        score += 1.0
    if _tex_idx(m, '_BumpMap') >= 0:
        score += 0.5
    return score


def find_eye_reflection_material(mats, used_order=None):
    """Index of the eye reflection shell among used materials, or None."""
    best, best_score = None, 0.0
    for mi in (used_order if used_order is not None else range(len(mats))):
        m = mats[mi]
        name = m.get('name', '')
        norm = re.sub(r'^m\d+_', '', name, flags=re.I)
        if material_group_hint(name, m.get('shader', '')) != '五官':
            continue
        if not re.search(r'reflect', norm, flags=re.I):
            continue
        sc = _eye_reflect_score(m)
        if sc > best_score:
            best, best_score = mi, sc
    if best is not None and best_score >= EYE_REFLECT_MIN_SCORE:
        return best
    return None


def plan_material(m, store=None, hair_tint=None):
    """Decide glTF appearance for a snapshot material.

    Returns dict: skip(reason) | alpha_mode, cutoff, color [r,g,b,a],
    double_sided, roughness, color_tex (tuple args for store.image_png) or None,
    normal_tex (idx) or None, hair(bool), metallic, specular (KHR specular
    params or None), normal_scale.
    """
    shader = m['shader']
    fl = m['floats']
    vec = m['vectors']
    raw = _vec4(vec, '_Color', (1.0, 1.0, 1.0, 1.0))
    # Unity material colours are sRGB; glTF factors are linear.
    col = [_srgb_to_linear(raw[0]), _srgb_to_linear(raw[1]), _srgb_to_linear(raw[2]), raw[3]]
    # _SpecColor is a linear specular reflectance factor.
    spec_col = _vec4(vec, '_SpecColor', (1.0, 1.0, 1.0, 1.0))[:3]

    no_cull = 'NoCull' in shader
    double_sided = no_cull or ('Cull' not in shader)
    if 'HairOpt' in shader:
        return dict(alpha_mode='OPAQUE', cutoff=0.0, color=[1.0, 1.0, 1.0, 1.0], double_sided=True,
                    roughness=0.52, color_tex=None, normal_tex=None, hair=True,
                    metallic=0.0, specular=None, normal_scale=1.0)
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
    glass_shader = ('Glass' in shader)
    rough = 0.06 if glass_shader else _roughness(m)

    if is_mask:
        # Alpha cutout (cornea). Semi-transparent settings (Color.a < 1) are a
        # glassy lens layer: keep them blended with alpha = tex.a * Color.a.
        cutoff = float(fl.get('_Cutoff', 0.3))
        if main_idx < 0:
            return dict(skip='alpha-mask material without texture')
        if col[3] < 0.999:
            scale = max(0.0, 1.0 + float(fl.get('_AlphaAdjust', 0.0)))
            eff_a = max(0.0, min(1.0, col[3] * scale))
            if eff_a <= 0.004:
                return dict(skip='fully transparent (alpha %.3f)' % eff_a)
            return dict(alpha_mode='BLEND', cutoff=0.0, color=[col[0], col[1], col[2], 1.0],
                        double_sided=True, roughness=0.15,
                        color_tex=dict(color_idx=main_idx, alpha_idx=main_idx, alpha_scale=eff_a),
                        normal_tex=None, metallic=0.0,
                        specular=dict(factor=1.0, color=[1.0, 1.0, 1.0]), normal_scale=1.0)
        return dict(alpha_mode='MASK', cutoff=max(0.01, min(0.99, cutoff)), color=col,
                    double_sided=True, roughness=rough,
                    color_tex=dict(color_idx=main_idx, alpha_idx=main_idx, alpha_scale=1.0),
                    normal_tex=None, metallic=0.0, specular=None, normal_scale=1.0)

    # Hair scalp cap: painted hair in _MainTex, coverage in separate _AlphaTex.
    # The shader tints the white strand texture with the hair colour; _Color is
    # black/transparent here, so use the actual hair particle colour instead.
    if 'MainSeparateAlphaLayerScalp' in shader:
        if main_idx < 0:
            return dict(skip='scalp material without main texture')
        adj = float(fl.get('_AlphaAdjust', 0.0))
        scale = max(0.0, 1.0 + adj)
        alpha_idx = _tex_idx(m, '_AlphaTex')
        if alpha_idx >= 0 and scale <= 0.0:
            return dict(skip='fully transparent (alpha adjust -1)')
        tint = list(hair_tint) if hair_tint else [0.05, 0.04, 0.035]
        # The two-pass scalp shader accumulates coverage; boosting alpha keeps
        # the painted hair dense instead of a grey veil over the skin.
        color_tex = dict(color_idx=main_idx,
                         alpha_idx=alpha_idx if alpha_idx >= 0 else None,
                         alpha_scale=min(2.5, scale * 2.0))
        return dict(alpha_mode='BLEND' if alpha_idx >= 0 else 'OPAQUE', cutoff=0.0,
                    color=[tint[0], tint[1], tint[2], 1.0], double_sided=True,
                    roughness=0.55, color_tex=color_tex, normal_tex=None,
                    metallic=0.0, specular=None, normal_scale=1.0)

    # Specular-only glass shell (EyeReflection-1): _Color is fully transparent
    # black and only _SpecColor/_Shininess drive reflections. Render it as a
    # light transparent dielectric shell so catchlights appear on the eyes.
    if glass_shader and col[3] <= 0.004 and main_idx < 0:
        # Specular-only glass shell (e.g. EyeReflection): absolute reflectance
        # comes from _SpecColor * _SpecInt, not the 4% dielectric default.
        raw_spec = _vec4(vec, '_SpecColor', (1.0, 1.0, 1.0, 1.0))[:3]
        spec_int = max(0.0, float(fl.get('_SpecInt', 1.0)) * (1.0 + float(fl.get('_SpecOffset', 0.0))))
        shin_v = float(fl.get('_Shininess', 8.0))
        rough = max(0.20, min(0.6, 0.86 - 0.1 * shin_v))
        shell_alpha = 0.30
        spec_rgb = [min(16.0, max(0.0, raw_spec[i] * spec_int / (0.04 * shell_alpha))) for i in range(3)]
        if max(spec_rgb) < 0.2:
            spec_rgb = [1.0, 1.0, 1.0]
        return dict(alpha_mode='BLEND', cutoff=0.0, color=[0.0, 0.0, 0.0, shell_alpha],
                    double_sided=True, roughness=rough, color_tex=None, normal_tex=None,
                    metallic=0.0, specular=dict(factor=1.0, color=[round(c, 4) for c in spec_rgb]),
                    normal_scale=1.0)

    if sep_alpha or is_transparent:
        # VaM transparent / separate-alpha family: diffuse = _Color * _MainTex,
        # alpha = _AlphaTex.a * (1 + _AlphaAdjust), gloss/specular from the
        # Gloss/Shininess/Specular parameters. Map them onto glTF PBR.
        alpha_idx = _tex_idx(m, '_AlphaTex')
        gloss_idx = _tex_idx(m, '_GlossTex')
        spec_idx = _tex_idx(m, '_SpecTex')
        adj = float(fl.get('_AlphaAdjust', 0.0))
        scale = max(0.0, 1.0 + adj)
        diff_off = float(fl.get('_DiffOffset', 0.0))
        diff_scale = max(0.0, 1.0 + diff_off)
        main_stats = store.stats(main_idx) if (store is not None and main_idx >= 0) else None
        main_lum = _luminance(main_stats[:3]) if main_stats is not None else None
        gloss_stats = store.stats(gloss_idx) if (store is not None and gloss_idx >= 0) else None
        spec_stats = store.stats(spec_idx) if (store is not None and spec_idx >= 0) else None
        alpha_stats = store.stats(alpha_idx) if (store is not None and alpha_idx >= 0) else None
        alpha_mean = alpha_stats[3] if alpha_stats is not None else None

        if gloss_stats is not None:
            gloss = max(0.0, min(1.0, _luminance(gloss_stats[:3]) + float(fl.get('_GlossOffset', 0.0))))
        else:
            gloss = max(0.0, min(1.0, 1.0 + float(fl.get('_GlossOffset', 0.0))))
        shin = max(0.0, min(1.0, (float(fl.get('_Shininess', 3.0)) - 2.0) / 6.0))
        glossy = max(0.0, min(1.0, 0.7 * gloss + 0.3 * shin))
        rough = max(0.22, min(0.95, 1.0 - 0.9 * glossy))

        spec_eff = max(0.0, float(fl.get('_SpecInt', 1.0)) * (1.0 + float(fl.get('_SpecOffset', 0.0))))
        # Materials that lean on reflections/IBL (_IBLFilter 0..1) get a
        # proportionally stronger specular response.
        spec_eff *= 1.0 + 2.0 * max(0.0, min(1.0, float(fl.get('_IBLFilter', 0.0))))
        # VaM specular colour = _SpecColor * _SpecTex, intensity = _SpecInt *
        # (1 + _SpecOffset); glTF default dielectric F0 is 0.04, so the KHR
        # specular colour factor is spec_rgb * spec_eff (values > 1 are valid
        # and represent the >4% highlights of glossy layers).
        if spec_stats is not None:
            spec_rgb = [spec_col[i] * spec_stats[i] for i in range(3)]
        else:
            spec_rgb = list(spec_col)
        # No diffuse left (Diffuse Offset -1) or a black main texture whose
        # only visible response is tinted specular (metal earrings, buckles):
        # use the glTF metallic workflow, where baseColor is F0 reflectance.
        metal = (diff_off <= -0.9 or
                 (alpha_idx < 0 and main_idx >= 0 and main_lum is not None and
                  main_lum < 0.01 and spec_eff >= 2.0))
        if metal:
            base_rgb = [min(1.0, max(0.0, c)) for c in spec_rgb]
            if max(base_rgb) < 0.02:
                base_rgb = [1.0, 1.0, 1.0]
            mrough = max(0.12, min(0.7, rough * 0.8))
            return dict(alpha_mode='OPAQUE', cutoff=0.0,
                        color=[base_rgb[0], base_rgb[1], base_rgb[2], 1.0],
                        double_sided=double_sided, roughness=mrough,
                        color_tex=None, normal_tex=bump_idx if bump_idx >= 0 else None,
                        metallic=1.0, specular=None, normal_scale=1.0)

        tint_mul = [min(1.0, col[i] * diff_scale) for i in range(3)]
        specular = None
        if spec_eff > 0.02 and max(spec_rgb) > 0.005:
            spec_color = [min(16.0, max(0.0, spec_rgb[i] * spec_eff)) for i in range(3)]
            if max(spec_color) > 0.02:
                specular = dict(factor=1.0, color=[round(c, 4) for c in spec_color])
        normal_tex = bump_idx if bump_idx >= 0 else None

        if alpha_idx >= 0:
            if scale <= 0.0:
                return dict(skip='fully transparent (alpha adjust -1)')
            eff_a = col[3]
            if eff_a <= 0.004:
                return dict(skip='fully transparent (alpha %.3f)' % eff_a)
            if main_idx >= 0 and alpha_mean is not None and alpha_mean * scale >= 0.99 and eff_a >= 0.999:
                # Alpha layer is opaque apart from UV edge padding (e.g. the
                # white collar); rendering it as opaque avoids blend sorting
                # dots along the seams.
                return dict(alpha_mode='OPAQUE', cutoff=0.0,
                            color=[tint_mul[0], tint_mul[1], tint_mul[2], 1.0],
                            double_sided=True, roughness=rough,
                            color_tex=dict(color_idx=main_idx, alpha_idx=None, alpha_scale=1.0),
                            normal_tex=normal_tex, metallic=0.0, specular=specular, normal_scale=1.0)
            color_tex = dict(color_idx=main_idx if main_idx >= 0 else None,
                             alpha_idx=alpha_idx, alpha_scale=scale)
            return dict(alpha_mode='BLEND', cutoff=0.0,
                        color=[tint_mul[0], tint_mul[1], tint_mul[2], eff_a],
                        double_sided=True, roughness=rough, color_tex=color_tex,
                        normal_tex=normal_tex, metallic=0.0, specular=specular, normal_scale=1.0)
        # no alpha texture: opacity comes from _Color.a adjusted
        eff_a = max(0.0, min(1.0, col[3] * scale))
        if eff_a <= 0.004:
            return dict(skip='fully transparent (alpha %.3f)' % eff_a)
        color_tex = None
        if main_idx >= 0:
            color_tex = dict(color_idx=main_idx, alpha_idx=None, alpha_scale=1.0)
        return dict(alpha_mode='BLEND' if eff_a < 0.999 else 'OPAQUE', cutoff=0.0,
                    color=[tint_mul[0], tint_mul[1], tint_mul[2], eff_a],
                    double_sided=True, roughness=rough, color_tex=color_tex,
                    normal_tex=normal_tex, metallic=0.0, specular=specular, normal_scale=1.0)

    # Opaque shaded materials (GlossNMTessMapped..., GlossNMCull, Cull, glass-like)
    diff_scale = max(0.0, 1.0 + float(fl.get('_DiffOffset', 0.0)))
    col = [min(1.0, col[0] * diff_scale), min(1.0, col[1] * diff_scale), min(1.0, col[2] * diff_scale), col[3]]
    color_tex = None
    if main_idx >= 0:
        color_tex = dict(color_idx=main_idx, alpha_idx=None, alpha_scale=1.0)
    return dict(alpha_mode='OPAQUE', cutoff=0.0, color=col, double_sided=double_sided,
                roughness=rough, color_tex=color_tex, normal_tex=bump_idx if bump_idx >= 0 else None,
                metallic=0.0, specular=None, normal_scale=1.0)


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


def _trim_polyline(pts, cols, max_len):
    """Cut a guide polyline (and its colours) to at most max_len metres."""
    if max_len is None or max_len <= 0 or len(pts) < 2:
        return pts, cols
    acc = 0.0
    out_p = [pts[0]]
    out_c = [cols[0]]
    for i in range(1, len(pts)):
        a = pts[i - 1]
        b = pts[i]
        seg = math.dist(a, b)
        if acc + seg >= max_len:
            t = (max_len - acc) / seg if seg > 1e-9 else 0.0
            out_p.append((a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, a[2] + (b[2] - a[2]) * t))
            ca = cols[i - 1]
            cb = cols[i]
            out_c.append((ca[0] + (cb[0] - ca[0]) * t, ca[1] + (cb[1] - ca[1]) * t, ca[2] + (cb[2] - ca[2]) * t))
            return out_p, out_c
        out_p.append(b)
        out_c.append(cols[i])
        acc += seg
    return out_p, out_c


# Sub-strands start spread over a small patch around the guide root instead of
# all converging on the exact guide point (which reads as one clumped hook at
# the scalp). The root radius follows the local guide spacing; going past half
# the nearest-neighbour distance makes neighbouring tufts overlap so the part
# line is covered by strands rather than showing bare scalp.
# Synthetic physics bones for hair: representative chain bundles per hair
# system, each a bone sequence along its centreline, parented to the head.
# More chains keep neighbouring tufts independent; more bones per chain let a
# contact at the tip bend only the lower part of a strand.
HAIR_BONE_CHAINS_MAX = 48
HAIR_BONES_PER_CHAIN = 12


def _resample_chain_joints(pts, count):
    """Resample a polyline to `count` joints evenly spaced by arc length."""
    m = len(pts)
    if m == 0:
        return [(0.0, 0.0, 0.0)] * count
    if m == 1:
        return [pts[0]] * count
    cum = [0.0]
    for i in range(1, m):
        cum.append(cum[-1] + math.dist(pts[i - 1], pts[i]))
    total = cum[-1]
    if total < 1e-6:
        return [pts[0]] * count
    out = []
    j = 0
    for c in range(count):
        target = total * (c / (count - 1) if count > 1 else 0.0)
        while j < m - 2 and cum[j + 1] < target:
            j += 1
        seg = cum[j + 1] - cum[j]
        t = (target - cum[j]) / seg if seg > 1e-12 else 0.0
        t = max(0.0, min(1.0, t))
        a = pts[j]
        b = pts[j + 1]
        out.append((a[0] + (b[0] - a[0]) * t,
                    a[1] + (b[1] - a[1]) * t,
                    a[2] + (b[2] - a[2]) * t))
    return out


def _cluster_chains(roots, max_chains):
    """Greedy farthest-point clustering of strand roots -> (assignment, count)."""
    n = len(roots)
    if n == 0:
        return [], 0
    if n <= max_chains:
        return list(range(n)), n
    seeds = [0]
    dmin = [math.dist(roots[i], roots[0]) for i in range(n)]
    while len(seeds) < max_chains:
        nxt = max(range(n), key=lambda i: dmin[i])
        if dmin[nxt] <= 1e-9:
            break
        seeds.append(nxt)
        r = roots[nxt]
        for i in range(n):
            d = math.dist(roots[i], r)
            if d < dmin[i]:
                dmin[i] = d
    assign = []
    for i in range(n):
        ri = roots[i]
        best = 0
        bd = 1e18
        for si, sidx in enumerate(seeds):
            rs = roots[sidx]
            d = (ri[0] - rs[0]) ** 2 + (ri[1] - rs[1]) ** 2 + (ri[2] - rs[2]) ** 2
            if d < bd:
                bd = d
                best = si
        assign.append(best)
    return assign, len(seeds)


HAIR_ROOT_SPACING_FRAC = 1.15
HAIR_ROOT_MAX_FRAC = 0.75
HAIR_ROOT_MAX = 0.011
HAIR_ROOT_MIN = 0.0015
HAIR_ROOT_NORMAL = 0.35
# VaM's HairOpt shader uses small _MaxSpread values (normally <= 0.025 m);
# some exports leave it near 0.5, which would scatter sub-strands half a metre
# away from their guide. Cap it to the normal working range.
HAIR_SPREAD_MAX = 0.03
# HairOpt clips a strand at dot(_Length, barycentric) of its guide length.
# Materials with essentially zero _Length (hair hidden, scalp-only exports)
# would only yield invisible strands, so the system is skipped.
HAIR_MIN_LENGTH_FRACTION = 0.03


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


def hair_length_weights(mt):
    """_Length.xyz as three barycentric weights (0..1).

    HairOpt clips a strand at dot(_Length, barycentric) of its guide length, so
    a zero component is meaningful (that scalp corner contributes nothing) and
    must stay in place instead of being dropped. Returns None only when the
    vector is absent; an all-zero vector is returned as [0, 0, 0] so callers
    treat the hair system as invisible (zero length).
    """
    lv = mt['vectors'].get('_Length')
    if not lv or len(lv) < 3:
        return None
    return [float(c) if isinstance(c, (int, float)) and math.isfinite(c) and c > 0 else 0.0
            for c in lv[:3]]


def build_hair_arrays(snap, hi, density, points, width_m, mirror,
                      hair_chains=HAIR_BONE_CHAINS_MAX, hair_bones=HAIR_BONES_PER_CHAIN):
    """Expand one hair system into (pos, nor, col, idx) arrays.

    Every guide strand becomes `density` thin ribbons whose offset from the
    guide grows toward the tip (max _MaxSpread), with a per-strand colour
    variation. Roots spread across a small scalp patch around the guide root
    so a guide does not collapse into a single dark knot. Coordinates follow
    the OBJ export convention (mirror X flips x and winding).
    """
    h = snap['hair'][hi]
    mt = snap['materials'][h['mat']]
    meshes = snap['meshes']
    me = meshes[h['mesh']] if 0 <= h['mesh'] < len(meshes) else None
    return _build_hair_blob(h, hi, mt, me, density, points, width_m, mirror,
                            hair_chains, hair_bones)


def _build_hair_blob(h, hi, mt, me, density, points, width_m, mirror,
                     hair_chains=HAIR_BONE_CHAINS_MAX, hair_bones=HAIR_BONES_PER_CHAIN):
    """Worker body of build_hair_arrays; takes the hair entry, material and
    scalp mesh directly so it can run in a separate process."""
    S = h['strands']
    P = h['pointsPerStrand']
    parts = h['particles']
    spread_raw = float(mt['floats'].get('_MaxSpread', 0.012))
    if not math.isfinite(spread_raw) or spread_raw < 0.0:
        spread_raw = 0.012
    spread = min(spread_raw, HAIR_SPREAD_MAX)
    # VaM's HairOpt uses _Length (Length1/2/3, fraction 0..1) as
    # dot(_Length, barycentric) to cap the rendered strand length; without it
    # long curly guides show their full, often tangled length.
    length_weights = hair_length_weights(mt)
    light = h['lightCenter']
    sx = -1.0 if mirror else 1.0
    rng = random.Random(7919 + hi * 131)
    root_rng = random.Random(104729 + hi * 977)
    roots = []
    for s in range(S):
        p = parts[s * P]
        ok = math.isfinite(p[0]) and math.isfinite(p[1]) and math.isfinite(p[2])
        roots.append((p[0], p[1], p[2]) if ok else None)
    # Some exports keep one half of a symmetric hair part in the un-curled
    # rest pose (long straight guides) while the mirrored half is curled. When
    # both halves share paired roots, rebuild the straight side from the
    # mirrored curled guides so the hairstyle stays symmetric.
    def _repair_uncurled_guides(parts, S, P):
        if S < 4:
            return
        plist = []
        clist = []
        rlist = []
        for s in range(S):
            pts_s = []
            cols_s = []
            for j in range(P):
                q = parts[s * P + j]
                if not (math.isfinite(q[0]) and math.isfinite(q[1]) and math.isfinite(q[2])):
                    break
                pts_s.append((q[0], q[1], q[2]))
                cols_s.append((q[3], q[4], q[5]))
            plist.append(pts_s)
            clist.append(cols_s)
            rlist.append(pts_s[0] if pts_s else None)
        valid = [i for i in range(S) if len(plist[i]) >= 2]
        if len(valid) < 4:
            return
        cx = sum(rlist[i][0] for i in valid) / len(valid)
        stats = {}
        for i in valid:
            pts_i = plist[i]
            path = sum(math.dist(pts_i[k], pts_i[k + 1]) for k in range(len(pts_i) - 1))
            chord = math.dist(pts_i[0], pts_i[-1])
            stats[i] = (path, chord, path / chord if chord > 1e-6 else 99.0)
        repl = {}
        for i in valid:
            path_i, chord_i, ratio_i = stats[i]
            if chord_i < 0.1 or ratio_i > 1.5:
                continue
            rr = rlist[i]
            mx = 2.0 * cx - rr[0]
            best = None
            for j in valid:
                if j == i:
                    continue
                rj = rlist[j]
                d = math.sqrt((mx - rj[0]) ** 2 + (rr[1] - rj[1]) ** 2 + (rr[2] - rj[2]) ** 2)
                if best is None or d < best[0]:
                    best = (d, j)
            if best is None or best[0] > 0.03:
                continue
            j = best[1]
            _, _, ratio_j = stats[j]
            if ratio_j > ratio_i * 1.8 and stats[j][0] > 0.12:
                repl[i] = j
        for i, j in repl.items():
            plist[i] = [(2.0 * cx - q[0], q[1], q[2]) for q in plist[j]]
            clist[i] = list(clist[j])
        # write repaired strands back into parts for the main loop
        for i in repl:
            pts_i = plist[i]
            cols_i = clist[i]
            for k in range(min(P, len(pts_i))):
                parts[i * P + k] = (pts_i[k][0], pts_i[k][1], pts_i[k][2],
                                    cols_i[k][0], cols_i[k][1], cols_i[k][2])
    _repair_uncurled_guides(parts, S, P)
    root_radii = _guide_root_radii(roots, spread)
    # Smooth curve: oversample the guide polyline with Catmull-Rom; never
    # clamp to the guide point count (that only produced the raw polyline).
    N = max(4, points)
    K = max(1, density)
    # VaM's HairOpt tessellates every guide triangle according to the
    # material's own _TessFactor.x. Sparse guide sets (curly side locks, top
    # layers, baby hairs) depend on that tessellation to read as filled hair;
    # with only a dozen ribbons per scalp triangle they show up as thin wire
    # scribbles over the skin. Boost those systems so they fill like the
    # original while the main hair keeps its density.
    tess_boost = 3 if S < 250 else 1
    if tess_boost > 1:
        K = K * tess_boost
        N = min(N, 40)
    # VaM's HairOpt shader blends the tessellated particles of the three
    # guide strands belonging to each scalp triangle: every rendered strand
    # is a barycentric mix of those guides, sampled up to
    # dot(_Length, barycentric) of the guide length. Reproduce that here so
    # curls form a filled lock instead of isolated ribbons.
    def _raw_guide(s):
        out = []
        bi = s * P
        for j in range(P):
            q = parts[bi + j]
            if not (math.isfinite(q[0]) and math.isfinite(q[1]) and math.isfinite(q[2])):
                break
            out.append((q[0], q[1], q[2], q[3], q[4], q[5]))
        return out
    raw_guides = [_raw_guide(s) for s in range(S)]
    bary_guides = []
    tris = []
    if me and me.get('verts') and me.get('subs') and me['subs']:
        idx_raw = me['subs'][0][1]
        for ti in range(0, len(idx_raw) - 2, 3):
            a, b, c = idx_raw[ti], idx_raw[ti + 1], idx_raw[ti + 2]
            if a < len(raw_guides) and b < len(raw_guides) and c < len(raw_guides):
                if len(raw_guides[a]) >= 2 and len(raw_guides[b]) >= 2 and len(raw_guides[c]) >= 2:
                    tris.append((a, b, c))
    use_bary = bool(tris)
    if use_bary:
        def _sample_idx(raw, t):
            m = len(raw)
            if m == 1:
                q = raw[0]
                return (q[0], q[1], q[2], q[3], q[4], q[5])
            f = t * (m - 1)
            i = int(f)
            if i >= m - 1:
                q = raw[m - 1]
                return (q[0], q[1], q[2], q[3], q[4], q[5])
            u = f - i
            q0 = raw[i]
            q1 = raw[i + 1]
            return (q0[0] + (q1[0] - q0[0]) * u,
                    q0[1] + (q1[1] - q0[1]) * u,
                    q0[2] + (q1[2] - q0[2]) * u,
                    q0[3] + (q1[3] - q0[3]) * u,
                    q0[4] + (q1[4] - q0[4]) * u,
                    q0[5] + (q1[5] - q0[5]) * u)
        per_tri = max(1, int(round(S * K / float(len(tris)))))
        for (ia, ib, ic) in tris:
            ra, rb, rc = raw_guides[ia], raw_guides[ib], raw_guides[ic]
            for _t in range(per_tri):
                r1 = rng.random()
                r2 = rng.random()
                if r1 + r2 > 1.0:
                    r1 = 1.0 - r1
                    r2 = 1.0 - r2
                r3 = 1.0 - r1 - r2
                factor = 1.0
                if length_weights:
                    lw = length_weights
                    factor = r1 * lw[0] + r2 * lw[1] + r3 * lw[2]
                    factor = max(0.02, min(1.0, factor))
                pts_g = []
                cols_g = []
                dom_g = []
                if r1 >= r2 and r1 >= r3:
                    wd_pt = ra
                elif r2 >= r3:
                    wd_pt = rb
                else:
                    wd_pt = rc
                for k in range(N):
                    t = (k / (N - 1)) * factor
                    qa = _sample_idx(ra, t)
                    qb = _sample_idx(rb, t)
                    qc = _sample_idx(rc, t)
                    qd = _sample_idx(wd_pt, t)
                    pts_g.append((r1 * qa[0] + r2 * qb[0] + r3 * qc[0],
                                  r1 * qa[1] + r2 * qb[1] + r3 * qc[1],
                                  r1 * qa[2] + r2 * qb[2] + r3 * qc[2]))
                    cols_g.append((r1 * qa[3] + r2 * qb[3] + r3 * qc[3],
                                   r1 * qa[4] + r2 * qb[4] + r3 * qc[4],
                                   r1 * qa[5] + r2 * qb[5] + r3 * qc[5]))
                    dom_g.append((qd[0], qd[1], qd[2]))
                bary_guides.append((pts_g, cols_g, dom_g))
        roots = [g[0][0] for g in bary_guides]
        root_radii = [0.0] * len(bary_guides)
    if tess_boost > 1:
        width_m = width_m * 1.6
    halfw0 = max(0.00005, width_m * 0.5)
    pos = array.array('f')
    nor = array.array('f')
    col = bytearray()
    idx = array.array('I')
    morphs = [array.array('f'), array.array('f'), array.array('f')]
    vbase = 0
    nstr = 0
    ntris = 0
    tau = 2.0 * math.pi
    if bary_guides:
        work = [(True, g[0], g[1], 0.0, 0.0, g[2]) for g in bary_guides]
    else:
        work = []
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
            if length_weights:
                factor = length_weights[(s + hi) % 3]
                if math.isfinite(factor):
                    factor = max(0.02, min(1.0, factor))
                    if factor < 0.999:
                        path_len = sum(math.dist(pts[k], pts[k + 1]) for k in range(len(pts) - 1))
                        pts, cols = _trim_polyline(pts, cols, path_len * factor)
                        if len(pts) < 2:
                            continue
            trimmed_len = sum(math.dist(pts[k], pts[k + 1]) for k in range(len(pts) - 1))
            strand_spread = spread
            if trimmed_len > 0:
                strand_spread = min(spread, max(0.0015, trimmed_len * 0.12))
            work.append((False, pts, cols, strand_spread, root_rad, None))
    # ---- synthetic hair-bone chains (SpringBone) ---------------------------
    # Cluster the rendered strands by root position into at most B-chain
    # bundles. Each cluster gets one averaged centreline resampled to
    # HAIR_BONES_PER_CHAIN joints; every ribbon vertex is skinned to the two
    # nearest joints along its cluster chain by arc length, so the chain
    # carries the strand from root to tip and a tip contact bends only the
    # lower joints.
    B = hair_bones
    work_rp = []
    work_rc = []
    work_roots = []
    for wi in range(len(work)):
        presampled_w, pts_w, cols_w, _ssp, _rr, _dom = work[wi]
        if presampled_w:
            rp_w, rc_w = pts_w, cols_w
        else:
            rp_w = _resample(pts_w, N)
            rc_w = _resample_cols(cols_w, N)
        work_rp.append(rp_w)
        work_rc.append(rc_w)
        work_roots.append(rp_w[0] if rp_w else (0.0, 0.0, 0.0))
    chain_assign, chain_count = _cluster_chains(work_roots, hair_chains)
    chain_members = [[] for _ in range(chain_count)]
    for wi, ci in enumerate(chain_assign):
        chain_members[ci].append(wi)
    # Strand arc lengths: a cluster can mix shoulder-length and long locks.
    # Averaging strand points at the same normalised index u collapsed every
    # chain to the average (short) length, leaving the bottom ~12-15 cm of the
    # visible long hair with NO joints of its own (it was skinned rigidly to
    # the last 1-2 bones, so it stuck out stiffly and could not drape over the
    # shoulder). Instead build the centreline by absolute arc distance up to
    # the longest strand in the cluster: joints then cover the whole visible
    # hair, and weights map each vertex to the bone at its own arc position.
    def _poly_len(pts):
        return sum(math.dist(pts[k], pts[k + 1]) for k in range(len(pts) - 1)) if len(pts) > 1 else 0.0

    def _pt_at_arc(pts, s):
        if not pts:
            return (0.0, 0.0, 0.0)
        acc = 0.0
        for i in range(len(pts) - 1):
            a = pts[i]
            b = pts[i + 1]
            d = math.dist(a, b)
            if acc + d >= s and d > 1e-12:
                t = (s - acc) / d
                return (a[0] + (b[0] - a[0]) * t,
                        a[1] + (b[1] - a[1]) * t,
                        a[2] + (b[2] - a[2]) * t)
            acc += d
        return pts[-1]

    work_len = [_poly_len(pts_w) for pts_w in work_rp]
    chain_joints = []
    chain_lens = []
    for ci in range(chain_count):
        mem = chain_members[ci]
        lens = sorted(work_len[wi] for wi in mem)
        if not lens:
            chain_joints.append([(0.0, 0.0, 0.0)] * B)
            chain_lens.append(0.0)
            continue
        # cover the longest locks (ignore only a tiny top-end outlier by
        # using max directly: missing tail bones is far worse than a slightly
        # long chain for the few short strands, which now bind to intermediate
        # bones by arc length)
        Lmax = lens[-1]
        cj = []
        for b in range(B):
            s = Lmax * (b / (B - 1) if B > 1 else 0.0)
            ax = ay = az = 0.0
            cnt = 0
            for wi in mem:
                pts = work_rp[wi]
                L = work_len[wi]
                if L < 1e-9 or len(pts) < 2:
                    continue
                if s <= L:
                    q = _pt_at_arc(pts, s)
                else:
                    # Short strands are extended smoothly along their last
                    # tangent instead of being dropped from the average: a
                    # hard cutoff (only the longest strand contributing at the
                    # tail) made the averaged centreline jump sideways/back and
                    # produced 100deg+ zigzags in the last chain joints.
                    a = pts[-2]
                    e = pts[-1]
                    d = math.dist(a, e)
                    if d > 1e-9:
                        tx, ty, tz = (e[0] - a[0]) / d, (e[1] - a[1]) / d, (e[2] - a[2]) / d
                    else:
                        tx = ty = 0.0
                        tz = 0.0
                    ext = s - L
                    q = (e[0] + tx * ext, e[1] + ty * ext, e[2] + tz * ext)
                ax += q[0]
                ay += q[1]
                az += q[2]
                cnt += 1
            if cnt > 0:
                cj.append((ax / cnt, ay / cnt, az / cnt))
            elif cj:
                cj.append(cj[-1])
            else:
                cj.append((0.0, 0.0, 0.0))
        chain_joints.append(cj)
        chain_lens.append(_poly_len(cj))
    chain_joints_export = [[[q[0] * sx, q[1], q[2]] for q in cj] for cj in chain_joints]
    hair_joints_arr = array.array('H')
    hair_weights_arr = bytearray()
    chain_wtable = None  # weights are now computed per strand from arc length

    for s in range(len(work)):
        presampled, pts, cols, strand_spread, root_rad, dom_pts = work[s]
        rp = work_rp[s]
        rc = work_rc[s]
        chain_id = chain_assign[s] if chain_assign else 0
        wtable = chain_wtable[chain_id] if chain_wtable else None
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
        sub_count = 1 if presampled else K
        for q in range(sub_count):
            ang = tau * (q + rng.random()) / max(1, sub_count)
            ca = math.cos(ang)
            sa = math.sin(ang)
            if presampled:
                # barycentric strands already fill the scalp triangle; keep
                # only a slight per-strand jitter for a natural fringe
                rho = strand_spread * (0.02 + 0.05 * rng.random())
                wob_a = strand_spread * rng.uniform(0.01, 0.04)
            else:
                rho = strand_spread * (0.42 + 0.58 * rng.random())
                wob_a = strand_spread * rng.uniform(0.05, 0.22)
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
                ox = rad * ux + wob * vx
                oy = rad * uy + wob * vy
                oz = rad * uz + wob * vz
                px = rp[k][0] + ox + root_r * fade * rx
                py = rp[k][1] + oy + root_r * fade * ry
                pz = rp[k][2] + oz + root_r * fade * rz
                # Three morph targets (root / mid / tip tuck): move the
                # strand center toward its dominant guide (barycentric) or
                # the un-jittered guide center (ribbon fallback). Bernstein
                # weights partition unity, so all three at 100% fully tuck.
                if presampled and dom_pts is not None:
                    tcx, tcy, tcz = dom_pts[k]
                else:
                    tcx = rp[k][0] + root_r * fade * rx
                    tcy = rp[k][1] + root_r * fade * ry
                    tcz = rp[k][2] + root_r * fade * rz
                dcx = tcx - px
                dcy = tcy - py
                dcz = tcz - pz
                w0 = (1.0 - lam) * (1.0 - lam)
                w1 = 2.0 * lam * (1.0 - lam)
                w2 = lam * lam
                m0x, m0y, m0z = dcx * w0, dcy * w0, dcz * w0
                m1x, m1y, m1z = dcx * w1, dcy * w1, dcz * w1
                m2x, m2y, m2z = dcx * w2, dcy * w2, dcz * w2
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
                             px - wx * w, py - wy * w, pz - wz * w, ux * sx, uy, uz,
                             m0x, m0y, m0z, m1x, m1y, m1z, m2x, m2y, m2z))
                c = rc[k]
                shade = bright * (0.86 + 0.14 * lam)
                r = int(max(0, min(255, round(c[0] * shade * 255))))
                g = int(max(0, min(255, round(c[1] * shade * 255))))
                b = int(max(0, min(255, round(c[2] * shade * 255))))
                col += bytes((r, g, b, 255, r, g, b, 255))
            cid_w = chain_id if chain_id < chain_count else 0
            Lc_w = chain_lens[cid_w] if cid_w < len(chain_lens) else 0.0
            Ls_w = work_len[s] if s < len(work_len) else 0.0
            if Lc_w > 1e-6:
                base_b = cid_w * B
                for k in range(N):
                    sk = (k / (N - 1) if N > 1 else 0.0) * Ls_w
                    u_w = max(0.0, min(1.0, sk / Lc_w))
                    f = u_w * (B - 1)
                    b0 = int(f)
                    if b0 < 0:
                        b0 = 0
                    elif b0 > B - 2:
                        b0 = B - 2
                    b1 = b0 + 1
                    w1b = int(round((f - b0) * 255.0))
                    if w1b < 0:
                        w1b = 0
                    elif w1b > 255:
                        w1b = 255
                    if b1 == b0:
                        w1b = 0
                    w0b = 255 - w1b
                    jb0 = base_b + b0
                    jb1 = base_b + b1
                    hair_joints_arr.extend((jb0, jb1, 0, 0, jb0, jb1, 0, 0))
                    hair_weights_arr.extend((w0b, w1b, 0, 0, w0b, w1b, 0, 0))
            for k in range(N):
                a = ring[k]
                pos.extend((a[0] * sx, a[1], a[2], a[6] * sx, a[7], a[8]))
                nor.extend((a[3], a[4], a[5], a[9], a[10], a[11]))
                # root / mid / tip morph deltas follow mirror X
                morphs[0].extend((a[12] * sx, a[13], a[14], a[12] * sx, a[13], a[14]))
                morphs[1].extend((a[15] * sx, a[16], a[17], a[15] * sx, a[16], a[17]))
                morphs[2].extend((a[18] * sx, a[19], a[20], a[18] * sx, a[19], a[20]))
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
    hair_rig = dict(
        bonesPerChain=B,
        chains=[dict(system=hi, chain=ci, bones=B, joints=chain_joints_export[ci])
                for ci in range(chain_count)],
        joints=hair_joints_arr,
        weights=bytes(hair_weights_arr),
    )
    return pos, nor, bytes(col), idx, nstr, ntris, morphs, hair_rig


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


def phong_tessellate(pos, nor, uv, inds, alpha=PHONG_ALPHA, joints=None, weights=None):
    """Subdivide triangles once and bend edge midpoints along the vertex
    normals (Phong tessellation). Open mesh borders stay linear so adjacent
    body parts never crack apart. Optional skin attributes are interpolated
    onto new midpoint vertices so skinned animation stays intact."""
    out_pos = array.array('f', pos)
    out_nor = array.array('f', nor)
    out_uv = array.array('f', uv) if uv is not None else None
    out_j = array.array('H', joints) if joints is not None else None
    out_w = array.array('f', weights) if weights is not None else None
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
        if out_j is not None:
            acc = {}
            for q, factor in ((i, 0.5), (j, 0.5)):
                o = q * 4
                for t in range(4):
                    wt = weights[o + t]
                    if wt > 0.0:
                        bn = joints[o + t]
                        acc[bn] = acc.get(bn, 0.0) + wt * factor
            top = sorted(acc.items(), key=lambda kv: -kv[1])[:4]
            total = sum(v for _, v in top)
            if total <= 0.0:
                top, total = [(0, 1.0)], 1.0
            out_j.extend(tuple(bn for bn, _ in top) + (0,) * (4 - len(top)))
            out_w.extend(tuple(v / total for _, v in top) + (0.0,) * (4 - len(top)))
        mids[k] = idx
        return idx

    out_inds = array.array('I')
    for t in range(nt):
        a, b, c = inds[t * 3], inds[t * 3 + 1], inds[t * 3 + 2]
        ab = midpoint(a, b)
        bc = midpoint(b, c)
        ca = midpoint(c, a)
        out_inds.extend((a, ab, ca, ab, b, bc, ca, bc, c, ab, bc, ca))
    return out_pos, out_nor, out_uv, out_inds, out_j, out_w


def compute_tangents(pos, nor, uv, inds):
    """按 UV 导数累积每顶点切线，输出 glTF VEC4（xyz + 符号 w）。

    有法线贴图时 glTF 必须带 TANGENT，否则渲染器只能用逐三角面的屏幕导数
    估算切线基，低面数模型上会在每个三角面边界出现明显折面。
    """
    nv = len(pos) // 3
    tan = [0.0] * (nv * 3)
    bit = [0.0] * (nv * 3)
    for t in range(0, len(inds) - 2, 3):
        i0, i1, i2 = inds[t], inds[t + 1], inds[t + 2]
        u0, v0 = uv[i0 * 2], uv[i0 * 2 + 1]
        u1, v1 = uv[i1 * 2], uv[i1 * 2 + 1]
        u2, v2 = uv[i2 * 2], uv[i2 * 2 + 1]
        du1, dv1 = u1 - u0, v1 - v0
        du2, dv2 = u2 - u0, v2 - v0
        det = du1 * dv2 - du2 * dv1
        if -1e-14 < det < 1e-14:
            continue
        r = 1.0 / det
        a, b, c = i0 * 3, i1 * 3, i2 * 3
        e1x, e1y, e1z = pos[b] - pos[a], pos[b + 1] - pos[a + 1], pos[b + 2] - pos[a + 2]
        e2x, e2y, e2z = pos[c] - pos[a], pos[c + 1] - pos[a + 1], pos[c + 2] - pos[a + 2]
        sx = (e1x * dv2 - e2x * dv1) * r
        sy = (e1y * dv2 - e2y * dv1) * r
        sz = (e1z * dv2 - e2z * dv1) * r
        tx = (e2x * du1 - e1x * du2) * r
        ty = (e2y * du1 - e1y * du2) * r
        tz = (e2z * du1 - e1z * du2) * r
        for i in (i0, i1, i2):
            o = i * 3
            tan[o] += sx
            tan[o + 1] += sy
            tan[o + 2] += sz
            bit[o] += tx
            bit[o + 1] += ty
            bit[o + 2] += tz
    out = array.array('f')
    for i in range(nv):
        o = i * 3
        nx, ny, nz = nor[o], nor[o + 1], nor[o + 2]
        tx, ty, tz = tan[o], tan[o + 1], tan[o + 2]
        d = nx * tx + ny * ty + nz * tz
        tx -= nx * d
        ty -= ny * d
        tz -= nz * d
        ln = math.sqrt(tx * tx + ty * ty + tz * tz)
        if ln > 1e-12:
            tx /= ln
            ty /= ln
            tz /= ln
        else:
            # 法线方向任选一个垂直向量
            ax, ay, az = (1.0, 0.0, 0.0) if abs(nx) < 0.9 else (0.0, 1.0, 0.0)
            tx = ny * az - nz * ay
            ty = nz * ax - nx * az
            tz = nx * ay - ny * ax
            ln = math.sqrt(tx * tx + ty * ty + tz * tz) or 1.0
            tx /= ln
            ty /= ln
            tz /= ln
        # bitangent = cross(n, t) * w 与 UV 的 dv 方向一致
        cx = ny * tz - nz * ty
        cy = nz * tx - nx * tz
        cz = nx * ty - ny * tx
        w = 1.0 if (cx * bit[o] + cy * bit[o + 1] + cz * bit[o + 2]) >= 0.0 else -1.0
        out.extend((tx, ty, tz, w))
    return out


# ---------------------------------------------------------------------------
# Old-format body-bone motion clips (.p2cm) -> glTF skin + animations
# ---------------------------------------------------------------------------
# PersonToCUAMotion only records these bones (MotionBonePolicy). Non-recorded
# bones follow their nearest recorded ancestor, matching the VaM plugin.
_MOTION_CENTER = frozenset(('hip', 'pelvis', 'abdomen', 'abdomen2', 'chest', 'neck', 'head'))
_MOTION_LIMB = frozenset((
    'Collar', 'Shldr', 'ForeArm', 'Hand', 'Thigh', 'Shin', 'Foot', 'Toe',
    'Thumb1', 'Thumb2', 'Thumb3', 'Index1', 'Index2', 'Index3',
    'Mid1', 'Mid2', 'Mid3', 'Ring1', 'Ring2', 'Ring3',
    'Pinky1', 'Pinky2', 'Pinky3', 'Carpal1', 'Carpal2',
    'BigToe', 'SmallToe1', 'SmallToe2', 'SmallToe3', 'SmallToe4',
))


def motion_bone_recorded(name):
    return name in _MOTION_CENTER or (len(name) > 1 and name[0] in 'lr' and name[1:] in _MOTION_LIMB)


def _q_mul(a, b):
    ax, ay, az, aw = a
    bx, by, bz, bw = b
    return (aw * bx + ax * bw + ay * bz - az * by,
            aw * by - ax * bz + ay * bw + az * bx,
            aw * bz + ax * by - ay * bx + az * bw,
            aw * bw - ax * bx - ay * by - az * bz)


def _q_norm(q):
    ln = math.sqrt(q[0] * q[0] + q[1] * q[1] + q[2] * q[2] + q[3] * q[3])
    if ln < 1e-12:
        return (0.0, 0.0, 0.0, 1.0)
    return (q[0] / ln, q[1] / ln, q[2] / ln, q[3] / ln)


def _q_rotate(q, v):
    x, y, z, w = q
    vx, vy, vz = v
    tx = 2.0 * (y * vz - z * vy)
    ty = 2.0 * (z * vx - x * vz)
    tz = 2.0 * (x * vy - y * vx)
    return (vx + w * tx + (y * tz - z * ty),
            vy + w * ty + (z * tx - x * tz),
            vz + w * tz + (x * ty - y * tx))


def _m4_cols(f):
    return [[f[c * 4 + r] for c in range(4)] for r in range(4)]


def _m4_to_cols(m):
    return [m[r][c] for c in range(4) for r in range(4)]


def _m4_mul(a, b):
    return [[a[i][0] * b[0][j] + a[i][1] * b[1][j] + a[i][2] * b[2][j] + a[i][3] * b[3][j]
             for j in range(4)] for i in range(4)]


def _m4_inv(m):
    a = [list(m[i]) + [1.0 if i == j else 0.0 for j in range(4)] for i in range(4)]
    for c in range(4):
        p = max(range(c, 4), key=lambda r: abs(a[r][c]))
        if abs(a[p][c]) < 1e-15:
            raise ValueError('Singular matrix')
        a[c], a[p] = a[p], a[c]
        d = a[c][c]
        a[c] = [v / d for v in a[c]]
        for r in range(4):
            if r != c and a[r][c] != 0.0:
                f = a[r][c]
                a[r] = [v - f * w for v, w in zip(a[r], a[c])]
    return [row[4:] for row in a]


def _m4_from_trs(p, q, s):
    x, y, z, w = q
    xx, yy, zz = x * x, y * y, z * z
    xy, xz, yz = x * y, x * z, y * z
    wx, wy, wz = w * x, w * y, w * z
    r00, r01, r02 = 1.0 - 2.0 * (yy + zz), 2.0 * (xy - wz), 2.0 * (xz + wy)
    r10, r11, r12 = 2.0 * (xy + wz), 1.0 - 2.0 * (xx + zz), 2.0 * (yz - wx)
    r20, r21, r22 = 2.0 * (xz - wy), 2.0 * (yz + wx), 1.0 - 2.0 * (xx + yy)
    return [[r00 * s[0], r01 * s[1], r02 * s[2], p[0]],
            [r10 * s[0], r11 * s[1], r12 * s[2], p[1]],
            [r20 * s[0], r21 * s[1], r22 * s[2], p[2]],
            [0.0, 0.0, 0.0, 1.0]]


def _q_from_m3(r):
    tr = r[0][0] + r[1][1] + r[2][2]
    if tr > 0.0:
        s = math.sqrt(tr + 1.0) * 2.0
        q = ((r[2][1] - r[1][2]) / s, (r[0][2] - r[2][0]) / s,
             (r[1][0] - r[0][1]) / s, 0.25 * s)
    elif r[0][0] > r[1][1] and r[0][0] > r[2][2]:
        s = math.sqrt(max(0.0, 1.0 + r[0][0] - r[1][1] - r[2][2])) * 2.0
        q = (0.25 * s, (r[0][1] + r[1][0]) / s,
             (r[0][2] + r[2][0]) / s, (r[2][1] - r[1][2]) / s)
    elif r[1][1] > r[2][2]:
        s = math.sqrt(max(0.0, 1.0 + r[1][1] - r[0][0] - r[2][2])) * 2.0
        q = ((r[0][1] + r[1][0]) / s, 0.25 * s,
             (r[1][2] + r[2][1]) / s, (r[0][2] - r[2][0]) / s)
    else:
        s = math.sqrt(max(0.0, 1.0 + r[2][2] - r[0][0] - r[1][1])) * 2.0
        q = ((r[0][2] + r[2][0]) / s, (r[1][2] + r[2][1]) / s,
             0.25 * s, (r[1][0] - r[0][1]) / s)
    return _q_norm(q)


def _decompose_trs(m):
    p = (m[0][3], m[1][3], m[2][3])
    cols = [[m[r][c] for r in range(3)] for c in range(3)]
    sizes = [math.sqrt(sum(v * v for v in c)) for c in cols]
    sizes = [s if s > 1e-12 else 1.0 for s in sizes]
    r = [[cols[c][row] / sizes[c] for c in range(3)] for row in range(3)]
    return p, _q_from_m3(r), tuple(sizes)


def _mirror_m4(m):
    sg = (-1.0, 1.0, 1.0, 1.0)
    return [[sg[r] * m[r][c] * sg[c] for c in range(4)] for r in range(4)]


def _mirror_trs(p, q, s):
    return (-p[0], p[1], p[2]), (q[0], -q[1], -q[2], q[3]), s


def load_motion_clips(snap, p2c_dir, log):
    """Load motion_*.p2cm files matching this snapshot's RigId."""
    if not p2c_dir or not os.path.isdir(p2c_dir):
        return []
    try:
        names = sorted(n for n in os.listdir(p2c_dir)
                       if n.lower().startswith('motion_') and n.lower().endswith('.p2cm'))
    except OSError:
        return []
    out = []
    for nm in names:
        try:
            clip = base.read_motion(os.path.join(p2c_dir, nm))
        except Exception as e:
            log('动作 %s 跳过: %s' % (nm, e))
            continue
        if snap.get('rigId') and clip.get('rigId') != snap.get('rigId'):
            log('动作 %s 跳过: RigId 与模型不匹配' % nm)
            continue
        clip['fileName'] = nm
        out.append(clip)
    return out


def _decode_skin_weights(raw, count):
    if not raw:
        return None
    tuples = list(struct.iter_unpack('<4i4f', raw))
    if len(tuples) < count:
        return None
    return tuples


def _build_animations(gb, clips, skin_data, anchor_pos, anchor_rot, mirror, log):
    nb = skin_data['nb']
    tracks = skin_data['tracks']
    recorded = skin_data['recorded']
    ancestors = skin_data['ancestors']
    bind_exp = skin_data['bind_exp']
    wcap_exp = skin_data['wcap_exp']
    animations = []
    used_names = set()
    anchor_pos = tuple(anchor_pos)
    anchor_rot = _q_norm(tuple(anchor_rot))
    for clip in clips:
        frames = clip['frames']
        times = clip['times']
        ch = clip['channels']
        trs = [None] * nb
        for k, bi in enumerate(tracks):
            base_i = k * 10
            p0 = ch[base_i:base_i + 3]
            q0 = ch[base_i + 3:base_i + 7]
            s0 = ch[base_i + 7:base_i + 10]
            ps, qs, ss = [], [], []
            for f in range(frames):
                p = (p0[0][f], p0[1][f], p0[2][f])
                q = (q0[0][f], q0[1][f], q0[2][f], q0[3][f])
                s = (s0[0][f], s0[1][f], s0[2][f])
                rp = _q_rotate(anchor_rot, p)
                pw = (rp[0] + anchor_pos[0], rp[1] + anchor_pos[1], rp[2] + anchor_pos[2])
                qw = _q_norm(_q_mul(anchor_rot, q))
                if mirror:
                    pw, qw, sw = _mirror_trs(pw, qw, s)
                else:
                    sw = s
                ps.append(pw)
                qs.append(qw)
                ss.append(sw)
            trs[bi] = (ps, qs, ss)
        # Non-recorded bones follow their nearest recorded ancestor in the
        # VaM plugin (eyes/jaw/tongue ride along with the head).
        for i in range(nb):
            if trs[i] is not None:
                continue
            a = ancestors[i]
            if recorded[i] or a < 0 or trs[a] is None:
                continue
            aps, aqs, ass = trs[a]
            ps, qs, ss = [], [], []
            for f in range(frames):
                g_a = _m4_from_trs(aps[f], aqs[f], ass[f])
                deform_a = _m4_mul(g_a, bind_exp[a])
                g_i = _m4_mul(deform_a, wcap_exp[i])
                p, q, s = _decompose_trs(g_i)
                ps.append(p)
                qs.append(q)
                ss.append(s)
            trs[i] = (ps, qs, ss)
        time_acc = gb.add_accessor(array.array('f', times).tobytes(), 5126, frames, 'SCALAR',
                                   None, ([min(times)], [max(times)]))
        samplers = []
        channels = []
        for i in range(nb):
            if trs[i] is None:
                continue
            ps, qs, ss = trs[i]
            op = array.array('f')
            oq = array.array('f')
            os_ = array.array('f')
            for f in range(frames):
                op.extend(ps[f])
                oq.extend(qs[f])
                os_.extend(ss[f])
            for path, arr, typ in (('translation', op, 3), ('rotation', oq, 4), ('scale', os_, 3)):
                acc = gb.add_accessor(arr.tobytes(), 5126, frames, 'VEC%d' % typ)
                si = len(samplers)
                samplers.append(dict(input=time_acc, output=acc, interpolation='LINEAR'))
                channels.append(dict(sampler=si, target=dict(node=1 + i, path=path)))
        if not channels:
            continue
        nm = clip.get('name') or clip.get('fileName') or ('motion_%d' % len(animations))
        base_nm = nm
        k = 2
        while nm in used_names:
            nm = '%s (%d)' % (base_nm, k)
            k += 1
        used_names.add(nm)
        animations.append(dict(name=nm, channels=channels, samplers=samplers))
    return animations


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

    def material(self, name, plan, color_tex_idx, normal_tex_idx, group=None, defaults=None):
        metallic = float(plan.get('metallic', 0.0))
        spec = plan.get('specular')
        spec_key = None
        if spec:
            spec_key = (round(spec['factor'], 4), tuple(round(c, 4) for c in spec['color']))
        def_key = tuple(sorted(defaults.items())) if defaults else None
        key = (name, plan['alpha_mode'], round(plan['cutoff'], 3), tuple(round(c, 4) for c in plan['color']),
               round(plan['roughness'], 3), round(metallic, 3), spec_key, plan['double_sided'],
               color_tex_idx, normal_tex_idx, group, def_key)
        if key in self._mat_keys:
            return self._mat_keys[key]
        pbr = dict(baseColorFactor=[round(c, 5) for c in plan['color']],
                   metallicFactor=round(metallic, 4), roughnessFactor=round(plan['roughness'], 4))
        if color_tex_idx is not None:
            pbr['baseColorTexture'] = dict(index=color_tex_idx)
        mat = dict(name=name[:64], pbrMetallicRoughness=pbr, doubleSided=bool(plan['double_sided']))
        extras = {}
        if group:
            extras['group'] = group
        if defaults:
            extras['mbDefaults'] = dict(defaults)
        if extras:
            mat['extras'] = extras
        if plan['alpha_mode'] != 'OPAQUE':
            mat['alphaMode'] = plan['alpha_mode']
            if plan['alpha_mode'] == 'MASK':
                mat['alphaCutoff'] = round(plan['cutoff'], 4)
        if normal_tex_idx is not None:
            mat['normalTexture'] = dict(index=normal_tex_idx)
            ns = float(plan.get('normal_scale', 1.0))
            if abs(ns - 1.0) > 1e-3:
                mat['normalTexture']['scale'] = round(ns, 3)
        if spec:
            mat['extensions'] = {'KHR_materials_specular': dict(
                specularFactor=round(spec['factor'], 4),
                specularColorFactor=[round(c, 4) for c in spec['color']])}
        self.materials.append(mat)
        mi = len(self.materials) - 1
        self._mat_keys[key] = mi
        return mi


# ---------------------------------------------------------------------------
# Parallel prefetch workers (texture PNG, material stats, hair expansion)
# ---------------------------------------------------------------------------
_WORKER_STORE = None


def _pool_init(p2c_dir, flip, max_tex=0, keep_tex=()):
    global _WORKER_STORE
    _WORKER_STORE = GlbStore(p2c_dir, flip, max_tex, keep_tex)


def _pool_task(task):
    """Run one independent export job in a worker process.

    Returns (task, value, notes). Textures and hair systems are independent,
    so every job can run on any worker; each worker keeps its own texture
    cache so repeated colour/alpha loads stay shared within that process.
    """
    kind = task[0]
    if kind == 'img':
        _, color_idx, alpha_idx, alpha_scale = task
        store = _WORKER_STORE
        res = store.image_png(color_idx, alpha_idx, alpha_scale)
        return task, res, list(store.notes)
    if kind == 'stats':
        store = _WORKER_STORE
        return task, store.stats(task[1]), list(store.notes)
    _, hi, h, mt, me, density, points, width_m, mirror, hair_chains, hair_bones = task
    res = _build_hair_blob(h, hi, mt, me, density, points, width_m, mirror,
                           hair_chains, hair_bones)
    return task, res, []


def _stats_candidates(mats, used_order):
    """Texture indices whose block-wise stats plan_material may request."""
    want = set()
    for mi in used_order:
        m = mats[mi]
        sh = m.get('shader', '')
        if 'HairOpt' in sh or 'AlphaMask' in sh or 'MainSeparateAlphaLayerScalp' in sh:
            continue
        if not ('Transparent' in sh or 'Glass' in sh or 'SeparateAlpha' in sh):
            continue
        for prop in ('_MainTex', '_ColorTex', '_DecalTex', '_AlphaTex', '_GlossTex', '_SpecTex'):
            idx = _tex_idx(m, prop)
            if idx >= 0:
                want.add(idx)
    return sorted(want)


# ---------------------------------------------------------------------------
# Main export
# ---------------------------------------------------------------------------
def export_glb(snap, p2c_dir, out_path, name, mirror=True, tex_flip=True,
               hair_density=10, hair_points=48, hair_width_mm=0.45,
               smooth_edges=True, smooth_levels=1, max_tex_size=0,
               log=None, progress=None, store=None,
               hair_chains=HAIR_BONE_CHAINS_MAX, hair_bones=HAIR_BONES_PER_CHAIN):
    t0 = time.time()
    hair_chains = max(2, min(256, int(hair_chains)))
    hair_bones = max(2, min(48, int(hair_bones)))
    log = log or (lambda s: None)
    custom_store = store is not None
    if store is None:
        store = GlbStore(p2c_dir, tex_flip, max_tex_size)
    skin_tex = ()
    gb = GlbBuilder()
    meshes = snap['meshes']
    mats = snap['materials']
    geo_by_mesh = {}
    for g in snap['geometry']:
        geo_by_mesh.setdefault(g['mesh'], g)

    geo_w_cache = {}

    def geo_weight_rows(g):
        if g is None:
            return None
        key = id(g)
        if key not in geo_w_cache:
            geo_w_cache[key] = _decode_skin_weights(g.get('weightsRaw'), 0)
        return geo_w_cache[key]

    # Old-format exports always carry the rig (bind matrices + skin weights), so
    # export a skinned mesh even without local motion clips: the viewer can then
    # retarget Timeline motions recorded on another old-format CUA model. Local
    # motion_*.p2cm files are still embedded as glTF animations.
    clips = []
    skin_data = None
    bones = list(snap.get('bones') or [])
    parents = snap.get('boneParents')
    binds_flat = snap.get('bindWorld')
    if bones and parents is not None and binds_flat and len(binds_flat) == len(bones):
        clips = load_motion_clips(snap, p2c_dir, log)
        nb = len(bones)
        recorded = [motion_bone_recorded(bn) for bn in bones]
        tracks = [i for i in range(nb) if recorded[i]]
        ancestors = []
        for i in range(nb):
            if recorded[i]:
                ancestors.append(i)
            else:
                p = parents[i] if i < len(parents) else -1
                ancestors.append(ancestors[p] if 0 <= p < i else -1)
        valid = []
        for c in clips:
            if len(c['channels']) != len(tracks) * 10:
                log('动作 %s 跳过: 通道数 %d，骨架需要 %d' % (
                    c['name'], len(c['channels']), len(tracks) * 10))
                continue
            valid.append(c)
        clips = valid
        bind_m = [_m4_cols(f) for f in binds_flat]
        bind_exp = [_mirror_m4(m) if mirror else m for m in bind_m]
        wcap = [_m4_inv(m) for m in bind_m]
        wcap_exp = [_mirror_m4(m) if mirror else m for m in wcap]
        rest_trs = [_decompose_trs(wcap_exp[i]) for i in range(nb)]
        skin_data = dict(
            nb=nb, tracks=tracks, recorded=recorded, ancestors=ancestors,
            bind_exp=bind_exp, wcap_exp=wcap_exp, rest_trs=rest_trs,
            parents=[int(p) for p in parents],
            head_idx=(bones.index('head') if 'head' in bones else 0))
        if clips:
            log('检测到 %d 个动作，导出骨骼蒙皮动画: %s' % (
                len(clips), ', '.join(c['name'] for c in clips)))
        else:
            log('没有本地动作文件，仍导出骨骼蒙皮（可在查看页套用其他旧格式模型的动作）')
    skinned = skin_data is not None
    static_used = False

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
    eye_refl_mi = find_eye_reflection_material(mats, used_order)
    if eye_refl_mi is not None:
        log('眼睛反射材质: %s，默认外观 不透明度 %.0f%% / 粗糙度 %.2f / 反光 %.2f×' % (
            mats[eye_refl_mi]['name'], EYE_REFLECT_DEFAULTS['opacity'] * 100,
            EYE_REFLECT_DEFAULTS['roughness'], EYE_REFLECT_DEFAULTS['reflect']))
    # Scalar hair colour (linear) used to tint painted scalp caps, whose
    # snapshot _Color is black/transparent because VaM supplies the colour
    # from the hair particles.
    hair_tint = None
    ht = [0.0, 0.0, 0.0]
    hn = 0
    for h in snap.get('hair') or []:
        for p in h.get('particles') or []:
            if len(p) >= 6 and math.isfinite(p[3]) and math.isfinite(p[4]) and math.isfinite(p[5]):
                ht[0] += p[3]
                ht[1] += p[4]
                ht[2] += p[5]
                hn += 1
    if hn > 0:
        mean = [c / hn for c in ht]
        # particle colours are bright relative to the shaded surface; scale a bit
        hair_tint = [min(1.0, c * 0.8) for c in mean]
    elif snap.get('hairTint'):
        # 单文件资源包没有头发粒子，用头发网格的线性顶点色均值代替
        hair_tint = [min(1.0, max(0.0, float(c))) for c in snap['hairTint']]

    # Skin keeps its original texture resolution; the size cap only shrinks
    # everything else (clothes, hair/eyes/makeup, props).
    if max_tex_size > 0:
        keep = set()
        for mi in used_order:
            m = mats[mi]
            grp_hint = m.get('group') or material_group_hint(m.get('name', ''), m.get('shader', ''))
            if grp_hint != '皮肤':
                continue
            for entry in m.get('textures') or ():
                ti = entry[1] if len(entry) > 1 else -1
                if isinstance(ti, int) and ti >= 0:
                    keep.add(ti)
        if keep:
            skin_tex = tuple(sorted(keep))
            store.keep_tex = set(skin_tex)

    # ---- worker pool (texture decode/png, stats, hair) ---------------------
    pool = None
    pool_broken = False
    note_seen = set(store.notes)

    def add_notes(notes):
        for n in notes:
            if n not in note_seen:
                note_seen.add(n)
                store.notes.append(n)

    def worker_count(n):
        raw = os.environ.get('P2C_JOBS', '').strip()
        if raw:
            try:
                v = int(raw)
            except ValueError:
                v = 0
            return max(1, min(v, n)) if v > 1 else 1
        if n <= 1:
            return 1
        return max(1, min(os.cpu_count() or 1, 16, n))

    def run_prefetch(tasks, apply, sequential):
        """Run independent tasks in worker processes; fall back to serial."""
        nonlocal pool, pool_broken
        if not tasks:
            return
        done = set()
        # 自定义贴图来源（单文件资源包）不落地到 P2C 目录，只能单进程执行
        workers = 1 if custom_store else worker_count(len(tasks))
        if workers > 1 and not pool_broken:
            try:
                if pool is None:
                    pool = ProcessPoolExecutor(max_workers=workers, initializer=_pool_init,
                                               initargs=(p2c_dir, tex_flip, max_tex_size, skin_tex))
                futs = {pool.submit(_pool_task, t): i for i, t in enumerate(tasks)}
                for fut in as_completed(futs):
                    i = futs[fut]
                    task, val, notes = fut.result()
                    done.add(i)
                    apply(task, val, notes)
                return
            except Exception as e:
                pool_broken = True
                if pool is not None:
                    try:
                        pool.shutdown(wait=False, cancel_futures=True)
                    except Exception:
                        pass
                    pool = None
                log('并行预取失败，改用单线程：%s' % (e,))
        for i, t in enumerate(tasks):
            if i not in done:
                sequential(t)

    def shutdown_pool():
        nonlocal pool
        if pool is not None:
            try:
                pool.shutdown(wait=True)
            except Exception:
                pass
            pool = None

    # material planning samples texture averages; decode those blocks in
    # parallel first so planning does not stall on single-threaded reads
    stats_tasks = [('stats', idx) for idx in _stats_candidates(mats, used_order)]

    def apply_stats(task, val, notes):
        store._stats[task[1]] = val
        add_notes(notes)

    def seq_stats(task):
        idx = task[1]
        store._stats[idx] = store.stats(idx)

    run_prefetch(stats_tasks, apply_stats, seq_stats)

    plans = {}
    jobs = set()
    for mi in used_order:
        pl = plan_material(mats[mi], store, hair_tint)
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

    # ---- prefetch textures and hair in parallel ----------------------------
    hair_results = {}
    hair_tasks = []
    for hi in range(nhair):
        h = snap['hair'][hi]
        if h.get('strands', 0) <= 0 or not h.get('particles'):
            continue
        mt = mats[h['mat']]
        lw = hair_length_weights(mt)
        if lw is not None and max(lw) < HAIR_MIN_LENGTH_FRACTION:
            continue
        mesh_i = h['mesh']
        me = meshes[mesh_i] if 0 <= mesh_i < len(meshes) else None
        hair_tasks.append(('hair', hi, h, mt, me, hair_density, hair_points,
                           hair_width_mm / 1000.0, mirror, hair_chains, hair_bones))

    def apply_prefetch(task, val, notes):
        add_notes(notes)
        if task[0] == 'img':
            store.images[(task[1], task[2], round(task[3], 4))] = val
            if task not in emitted_jobs:
                emitted_jobs.add(task)
                tick('GLB 贴图')
        else:
            hair_results[task[1]] = val

    def seq_prefetch(task):
        if task[0] == 'img':
            apply_prefetch(task, store.image_png(task[1], task[2], task[3]), [])
        else:
            _, hi, h, mt, me, density, points, width_m, m_, hchains, hbones = task
            res = _build_hair_blob(h, hi, mt, me, density, points, width_m, m_,
                                   hchains, hbones)
            apply_prefetch(task, res, [])

    run_prefetch(sorted(jobs, key=str) + hair_tasks, apply_prefetch, seq_prefetch)
    shutdown_pool()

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
        grp = m.get('group') or material_group_hint(m.get('name', ''), m.get('shader', ''))
        if grp == '头发':
            defs = HAIR_DEFAULTS
        elif mi == eye_refl_mi:
            defs = EYE_REFLECT_DEFAULTS
        else:
            defs = None
        gm = gb.material(gname, plan, ct, ntex, group=grp, defaults=defs)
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
        mcols = mesh.get('cols') or []
        has_vc = len(mcols) >= nv * 4
        joints_u = None
        weights_u = None
        if skinned:
            wrows = geo_weight_rows(g) if g is not None else None
            joints_u = array.array('H')
            weights_u = array.array('f')
            if wrows is None or len(wrows) < nv:
                rb = d.get('rigidBone', -1)
                if isinstance(rb, int) and 0 <= rb < skin_data['nb']:
                    jb = rb
                else:
                    jb = skin_data['nb']
                    static_used = True
                for _ in order:
                    joints_u.extend((jb, 0, 0, 0))
                    weights_u.extend((1.0, 0.0, 0.0, 0.0))
            else:
                nb_lim = skin_data['nb']
                for i in order:
                    j0, j1, j2, j3, w0, w1, w2, w3 = wrows[i]
                    if (j0 < 0 or j1 < 0 or j2 < 0 or j3 < 0 or
                            j0 >= nb_lim or j1 >= nb_lim or j2 >= nb_lim or j3 >= nb_lim):
                        jb = skin_data['nb']
                        static_used = True
                        joints_u.extend((jb, 0, 0, 0))
                        weights_u.extend((1.0, 0.0, 0.0, 0.0))
                    else:
                        joints_u.extend((j0, j1, j2, j3))
                        weights_u.extend((w0, w1, w2, w3))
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
        if has_vc:
            vc = bytearray()
            for i in order:
                o = i * 4
                for k in range(3):
                    v = mcols[o + k]
                    v = 0.0 if v < 0.0 else (1.0 if v > 1.0 else v)
                    # 顶点色（头发等）按 sRGB 存储；glTF COLOR_0 约定为线性值
                    vc.append(int(_srgb_to_linear(v) * 255.0 + 0.5))
        else:
            vc = None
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
        smooth_this = want_smooth(m['name']) if m.get('smooth') is None else bool(m.get('smooth'))
        if smooth_edges and topo == 0 and has_vn and smooth_this:
            for _ in range(max(1, smooth_levels)):
                pos, nor, uv, inds, joints_u, weights_u = phong_tessellate(
                    pos, nor, uv if has_vt else None, inds, joints=joints_u, weights=weights_u)
        # accessors
        tan = None
        if has_vt and has_vn and 'normalTexture' in gb.materials[gi]:
            tan = compute_tangents(pos, nor, uv, inds)
        np_ = len(pos) // 3
        mn = [min(pos[0::3]), min(pos[1::3]), min(pos[2::3])]
        mx = [max(pos[0::3]), max(pos[1::3]), max(pos[2::3])]
        ap = gb.add_accessor(pos.tobytes(), 5126, np_, 'VEC3', 34962, (mn, mx))
        attrs = {'POSITION': ap}
        if has_vn:
            attrs['NORMAL'] = gb.add_accessor(nor.tobytes(), 5126, np_, 'VEC3', 34962)
        if tan is not None:
            attrs['TANGENT'] = gb.add_accessor(tan.tobytes(), 5126, np_, 'VEC4', 34962)
        if has_vt:
            attrs['TEXCOORD_0'] = gb.add_accessor(uv.tobytes(), 5126, np_, 'VEC2', 34962)
        if vc is not None:
            attrs['COLOR_0'] = gb.add_accessor(bytes(vc), 5121, np_, 'VEC3', 34962, normalized=True)
        if skinned:
            attrs['JOINTS_0'] = gb.add_accessor(joints_u.tobytes(), 5123, np_, 'VEC4', 34962)
            attrs['WEIGHTS_0'] = gb.add_accessor(weights_u.tobytes(), 5126, np_, 'VEC4', 34962)
        ai = gb.add_accessor(inds.tobytes(), 5125, len(inds), 'SCALAR', 34963)
        primitives.append(dict(attributes=attrs, indices=ai, material=gi, mode=4))
        counts['draws'] += 1
        counts['verts'] += np_
        counts['tris'] += len(inds) // 3

    # ---- hair --------------------------------------------------------------
    hair_stats = []
    # Hair bones are appended to the skin joints after the body bones (and the
    # optional static bone): record their names/rest positions in the same
    # order the local joint indices are assigned.
    hair_joint_base = (skin_data['nb'] + (1 if static_used else 0)) if skinned else 0
    hair_bones_meta = []
    hair_bone_positions = []
    for hi in range(len(snap.get('hair') or [])):
        tick('GLB 头发 %d/%d' % (hi + 1, nhair))
        h = snap['hair'][hi]
        if h.get('strands', 0) <= 0 or not h.get('particles'):
            continue
        mt = mats[h['mat']]
        lw = hair_length_weights(mt)
        if lw is not None and max(lw) < HAIR_MIN_LENGTH_FRACTION:
            log('头发 %d: _Length 过小（%s），按不可见跳过' %
                (hi, '/'.join('%.3g' % x for x in lw)))
            continue
        ha = hair_results.pop(hi, None)
        if ha is None:
            ha = build_hair_arrays(snap, hi, hair_density, hair_points,
                                   hair_width_mm / 1000.0, mirror,
                                   hair_chains, hair_bones)
        pos, nor, colb, inds, nstr, ntris, morphs, hair_rig = ha
        if not inds:
            continue
        plan = dict(alpha_mode='OPAQUE', cutoff=0.0, color=[1.0, 1.0, 1.0, 1.0],
                    double_sided=True, roughness=0.52)
        gname = 'hair%02d_%s' % (hi, base.safe_name(mt['name'], 'hair'))
        gi = gb.material(gname, plan, None, None, group='头发', defaults=HAIR_DEFAULTS)
        nvert = len(pos) // 3
        mn = [min(pos[0::3]), min(pos[1::3]), min(pos[2::3])]
        mx = [max(pos[0::3]), max(pos[1::3]), max(pos[2::3])]
        attrs = {'POSITION': gb.add_accessor(pos.tobytes(), 5126, nvert, 'VEC3', 34962, (mn, mx))}
        if nor:
            attrs['NORMAL'] = gb.add_accessor(nor.tobytes(), 5126, len(nor) // 3, 'VEC3', 34962)
        if colb:
            attrs['COLOR_0'] = gb.add_accessor(colb, 5121, len(colb) // 4, 'VEC4', 34962, normalized=True)
        sys_joint_base = hair_joint_base
        if skinned:
            if hair_rig is not None and len(hair_rig['joints']) >= nvert * 4:
                gj = array.array('H', (sys_joint_base + int(v) for v in hair_rig['joints']))
                attrs['JOINTS_0'] = gb.add_accessor(gj.tobytes(), 5123, nvert, 'VEC4', 34962)
                attrs['WEIGHTS_0'] = gb.add_accessor(hair_rig['weights'], 5121, nvert, 'VEC4', 34962, normalized=True)
            else:
                # Fallback: hair particles follow the head bone.
                hj = skin_data['head_idx']
                hj_bytes = array.array('H', [hj, 0, 0, 0]) * nvert
                hw_bytes = array.array('f', [1.0, 0.0, 0.0, 0.0]) * nvert
                attrs['JOINTS_0'] = gb.add_accessor(hj_bytes.tobytes(), 5123, nvert, 'VEC4', 34962)
                attrs['WEIGHTS_0'] = gb.add_accessor(hw_bytes.tobytes(), 5126, nvert, 'VEC4', 34962)
        if hair_rig is not None:
            for cmeta in hair_rig['chains']:
                sys_i = int(cmeta['system'])
                chain_i = int(cmeta['chain'])
                nb_c = int(cmeta['bones'])
                hair_bones_meta.append(dict(system=sys_i, chain=chain_i, bones=nb_c,
                                            joints=cmeta['joints']))
                for b_i, jp in enumerate(cmeta['joints']):
                    hair_bone_positions.append(('hair%02d_c%03d_b%d' % (sys_i, chain_i, b_i), jp))
                hair_joint_base += nb_c
        ai = gb.add_accessor(inds.tobytes(), 5125, len(inds), 'SCALAR', 34963)
        prim = dict(attributes=attrs, indices=ai, material=gi, mode=4)
        if morphs:
            targets = []
            for mm in morphs:
                if not mm or len(mm) != nvert * 3:
                    continue
                tmn = [min(mm[0::3]), min(mm[1::3]), min(mm[2::3])]
                tmx = [max(mm[0::3]), max(mm[1::3]), max(mm[2::3])]
                at = gb.add_accessor(mm.tobytes(), 5126, nvert, 'VEC3', None, (tmn, tmx))
                targets.append({'POSITION': at})
            if targets:
                prim['targets'] = targets
        primitives.append(prim)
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
    nodes = [dict(mesh=0, name=name)]
    if skinned:
        # 供查看页把其他旧格式模型的动作重定向到本模型（仅需父子关系）
        nodes[0]['extras'] = {'mbRig': {'bones': [str(b) for b in bones],
                                        'parents': [int(p) for p in skin_data['parents']]}}
        if hair_bone_positions:
            nodes[0]['extras']['mbHair'] = {
                'bonesPerChain': hair_bones,
                'chains': hair_bones_meta,
            }
    scene_nodes = [0]
    gltf_skins = None
    animations = []
    if skinned:
        nb = skin_data['nb']
        animations = _build_animations(
            gb, clips, skin_data,
            tuple(snap.get('anchorPos') or (0.0, 0.0, 0.0)),
            tuple(snap.get('anchorRot') or (0.0, 0.0, 0.0, 1.0)),
            mirror, log)
        rest_trs = skin_data['rest_trs']
        for i in range(nb):
            p, q, s = rest_trs[i]
            nodes.append(dict(name=bones[i],
                              translation=[round(p[0], 7), round(p[1], 7), round(p[2], 7)],
                              rotation=[round(q[0], 7), round(q[1], 7), round(q[2], 7), round(q[3], 7)],
                              scale=[round(s[0], 7), round(s[1], 7), round(s[2], 7)]))
            scene_nodes.append(1 + i)
        joints = [1 + i for i in range(nb)]
        ibm_flat = []
        for i in range(nb):
            ibm_flat.extend(_m4_to_cols(skin_data['bind_exp'][i]))
        if static_used:
            nodes.append(dict(name='__mb_static', translation=[0.0, 0.0, 0.0],
                              rotation=[0.0, 0.0, 0.0, 1.0], scale=[1.0, 1.0, 1.0]))
            scene_nodes.append(len(nodes) - 1)
            joints.append(len(nodes) - 1)
            ibm_flat.extend((1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0,
                             0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0))
        for hname, hpos in hair_bone_positions:
            nodes.append(dict(name=hname,
                              translation=[round(hpos[0], 7), round(hpos[1], 7), round(hpos[2], 7)],
                              rotation=[0.0, 0.0, 0.0, 1.0],
                              scale=[1.0, 1.0, 1.0]))
            scene_nodes.append(len(nodes) - 1)
            joints.append(len(nodes) - 1)
            ibm_flat.extend((1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0,
                             0.0, 0.0, 1.0, 0.0,
                             round(-hpos[0], 7), round(-hpos[1], 7), round(-hpos[2], 7), 1.0))
        ibm_acc = gb.add_accessor(array.array('f', ibm_flat).tobytes(), 5126, len(joints), 'MAT4')
        gltf_skins = [dict(joints=joints, inverseBindMatrices=ibm_acc)]
        nodes[0]['skin'] = 0
        counts['animations'] = len(animations)
        counts['joints'] = len(joints)
    gltf = dict(
        asset=dict(version='2.0', generator='P2cConverter GLB exporter'),
        scene=0,
        scenes=[dict(nodes=scene_nodes, name=name)],
        nodes=nodes,
        meshes=[dict(name=name, primitives=primitives)],
        materials=gb.materials,
        textures=gb.textures,
        images=gb.images,
        samplers=gb.samplers,
        accessors=gb.accessors,
        bufferViews=gb.views,
        buffers=[dict(byteLength=0)],
    )
    if gltf_skins is not None:
        gltf['skins'] = gltf_skins
    if animations:
        gltf['animations'] = animations
    if not gb.textures:
        for k in ('textures', 'images', 'samplers'):
            gltf.pop(k)
    if any('extensions' in m for m in gb.materials):
        gltf['extensionsUsed'] = ['KHR_materials_specular']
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
    log('GLB written: %.1f MB, %d draws, %d verts, %d tris (+%d hair tris)%s in %.1fs' % (
        total / 1048576.0, counts['draws'], counts['verts'], counts['tris'], counts['hair_tris'],
        (' , %d animations' % counts['animations']) if counts.get('animations') else '',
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
    hair_chains = HAIR_BONE_CHAINS_MAX
    hair_bones = HAIR_BONES_PER_CHAIN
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
        elif a == '--hair-chains':
            hair_chains = int(argv[i + 1])
            i += 2
        elif a == '--hair-bones':
            hair_bones = int(argv[i + 1])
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
                     smooth_edges=smooth_edges, smooth_levels=smooth_levels, log=print,
                     hair_chains=hair_chains, hair_bones=hair_bones)
    for n in res['notes'][:20]:
        print('TEX', n)
    for w in res['warnings'][:20]:
        print('WARN', w)
    return 0


if __name__ == '__main__':
    import sys
    sys.exit(_cli(sys.argv[1:]))
