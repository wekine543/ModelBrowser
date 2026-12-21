#!/usr/bin/env python3
# Convert a PersonToCUAMotion static snapshot (.assetbundle.p2c folder) to OBJ + MTL + textures.
# Format reference: ldfec.PersonToCUAMotion1 0.6.12 (P2CMOTION2 / P2CTEX1 / P2CZ).
import os
import sys
import struct
import zlib
import re
import time
import math

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))


def default_export_root():
    # No target given: use P2C_EXPORT_ROOT, else <cwd>/Custom/Assets/PersonToCUAMotion.
    env = os.environ.get('P2C_EXPORT_ROOT')
    if env:
        return env
    return os.path.join(os.getcwd(), 'Custom', 'Assets', 'PersonToCUAMotion')


# ---------------------------------------------------------------------------
# P2CZ container (1 MiB LZ4 blocks) + checksum
# ---------------------------------------------------------------------------
def lz4_block(data, size):
    out = bytearray(size)
    si = 0
    di = 0
    n = len(data)
    while si < n:
        token = data[si]
        si += 1
        lit = token >> 4
        if lit == 15:
            while True:
                add = data[si]
                si += 1
                lit += add
                if add != 255:
                    break
        if lit:
            if si + lit > n or di + lit > size:
                raise ValueError('LZ4 literal out of bounds')
            out[di:di + lit] = data[si:si + lit]
            si += lit
            di += lit
        if si >= n:
            break
        if si + 2 > n:
            raise ValueError('LZ4 offset truncated')
        off = data[si] | (data[si + 1] << 8)
        si += 2
        if off == 0 or off > di:
            raise ValueError('LZ4 offset invalid')
        mlen = token & 15
        if mlen == 15:
            while True:
                add = data[si]
                si += 1
                mlen += add
                if add != 255:
                    break
        mlen += 4
        if di + mlen > size:
            raise ValueError('LZ4 match out of bounds')
        start = di - off
        if off >= mlen:
            out[di:di + mlen] = out[start:start + mlen]
            di += mlen
        else:
            # overlapping copy
            for k in range(mlen):
                out[di] = out[start + k]
                di += 1
    if di != size:
        raise ValueError('LZ4 decoded size mismatch')
    return bytes(out)


def unpack_packed(data):
    if len(data) < 4 or data[:4] != b'P2CZ':
        return data
    if len(data) < 16:
        raise ValueError('Packed header truncated')
    version, size, blocks = struct.unpack_from('<3i', data, 4)
    if version != 1:
        raise ValueError('Unsupported packed version %d' % version)
    if size < 0 or blocks != (size + 1048575) // 1048576:
        raise ValueError('Packed header mismatch')
    out = bytearray(size)
    p = 16
    done = 0
    for _ in range(blocks):
        n, packed, codec = struct.unpack_from('<iiB', data, p)
        p += 9
        if n != min(1048576, size - done) or packed < 1 or packed > n:
            raise ValueError('Packed block header invalid')
        chunk = data[p:p + packed]
        p += packed
        if codec == 0:
            block = chunk
        elif codec == 2:
            block = lz4_block(chunk, n)
        else:
            raise ValueError('Packed codec %d unsupported' % codec)
        out[done:done + n] = block
        done += n
    if done != size or p != len(data):
        raise ValueError('Packed length mismatch')
    return bytes(out)


# ---------------------------------------------------------------------------
# Binary reader
# ---------------------------------------------------------------------------
class Reader:
    __slots__ = ('b', 'p', 'n')

    def __init__(self, b):
        self.b = memoryview(b)
        self.p = 0
        self.n = len(b)

    def u8(self):
        v = self.b[self.p]
        self.p += 1
        return v

    def bool(self):
        return self.u8() != 0

    def i32(self):
        v = struct.unpack_from('<i', self.b, self.p)[0]
        self.p += 4
        return v

    def f32(self):
        v = struct.unpack_from('<f', self.b, self.p)[0]
        self.p += 4
        return v

    def floats(self, cnt):
        if cnt == 0:
            return ()
        v = struct.unpack_from('<%df' % cnt, self.b, self.p)
        self.p += 4 * cnt
        return v

    def ints(self, cnt):
        if cnt == 0:
            return ()
        v = struct.unpack_from('<%di' % cnt, self.b, self.p)
        self.p += 4 * cnt
        return v

    def s(self):
        n = self.i32()
        if n < 0 or self.p + n > self.n:
            raise ValueError('Bad string length/position')
        v = bytes(self.b[self.p:self.p + n]).decode('utf-8', 'replace')
        self.p += n
        return v


def read_array3(r):
    n = r.i32()
    return r.floats(n * 3)


def read_array4(r):
    n = r.i32()
    return r.floats(n * 4)


def read_mesh(r):
    name = r.s()
    verts = read_array3(r)
    norms = read_array3(r)
    tang = read_array4(r)
    nc = r.i32()
    cols = r.floats(nc * 4)
    uvs = []
    for _ in range(4):
        uvs.append(read_array4(r))
    nsub = r.i32()
    subs = []
    for _ in range(nsub):
        topo = r.i32()
        idx = r.ints(r.i32())
        subs.append((topo, idx))
    bounds = r.floats(6)
    return dict(name=name, verts=verts, norms=norms, tang=tang, cols=cols,
                uvs=uvs, subs=subs, bounds=bounds)


def read_material(r):
    m = {}
    m['name'] = r.s()
    m['shader'] = r.s()
    m['renderQueue'] = r.i32()
    m['instancing'] = r.bool()
    m['doubleSidedGI'] = r.bool()
    m['giFlags'] = r.i32()
    n = r.i32()
    m['keywords'] = [r.s() for _ in range(n)]
    n = r.i32()
    for _ in range(n):
        r.s()
        r.s()
    n = r.i32()
    for _ in range(n):
        r.s()
        r.bool()
    fl = {}
    n = r.i32()
    for _ in range(n):
        k = r.s()
        fl[k] = r.f32()
    m['floats'] = fl
    vec = {}
    n = r.i32()
    for _ in range(n):
        k = r.s()
        vec[k] = r.floats(4)
    m['vectors'] = vec
    tex = []
    n = r.i32()
    for _ in range(n):
        prop = r.s()
        idx = r.i32()
        scale = (r.f32(), r.f32(), r.f32())
        offset = (r.f32(), r.f32(), r.f32())
        tex.append((prop, idx, scale, offset))
    m['textures'] = tex
    return m


def read_snapshot(raw):
    r = Reader(raw)
    fmt = r.s()
    if fmt not in ('P2CMOTION1', 'P2CMOTION2'):
        raise ValueError('Unsupported snapshot format: ' + fmt)
    rigid = fmt == 'P2CMOTION2'
    snap = {'format': fmt}
    snap['anchorPos'] = r.floats(3)
    snap['anchorRot'] = r.floats(4)
    # rig (kept only for reporting)
    snap['rigId'] = r.s()
    snap['rigSource'] = r.s()
    nb = r.i32()
    bones = []
    bone_parents = []
    bind_world = []
    for _ in range(nb):
        bones.append(r.s())
        bone_parents.append(r.i32())
        bind_world.append(r.floats(16))
    snap['bones'] = bones
    snap['boneParents'] = bone_parents
    snap['bindWorld'] = bind_world
    nm = r.i32()
    snap['meshes'] = [read_mesh(r) for _ in range(nm)]
    nmt = r.i32()
    snap['materials'] = [read_material(r) for _ in range(nmt)]
    ng = r.i32()
    geos = []
    for _ in range(ng):
        g = {}
        g['mesh'] = r.i32()
        g['drawOffset'] = r.floats(3)
        g['baseVertices'] = read_array3(r)
        g['baseNormals'] = read_array3(r)
        g['baseTangents'] = read_array4(r)
        nw = r.i32()
        if nw < 0 or r.p + nw * 32 > r.n:
            raise ValueError('Weights truncated')
        g['weightsRaw'] = bytes(r.b[r.p:r.p + nw * 32])
        r.p += nw * 32
        geos.append(g)
    snap['geometry'] = geos
    nd = r.i32()
    draws = []
    for _ in range(nd):
        d = {}
        d['mesh'] = r.i32()
        d['mat'] = r.i32()
        d['matrix'] = r.floats(16)
        d['sub'] = r.i32()
        d['layer'] = r.i32()
        d['cast'] = r.bool()
        d['receive'] = r.bool()
        d['buffered'] = r.bool()
        d['rigidBone'] = r.i32() if rigid else -1
        draws.append(d)
    snap['draws'] = draws
    nh = r.i32()
    hairs = []
    for _ in range(nh):
        h = {}
        h['mesh'] = r.i32()
        h['mat'] = r.i32()
        h['matrix'] = r.floats(16)
        h['lightCenter'] = r.floats(3)
        h['wavinessAxis'] = r.floats(3)
        nb2 = r.i32()
        r.p += nb2 * 12
        np_ = r.i32()
        # Hair particles pack strands x pointsPerStrand; the tail of the buffer
        # is reserved storage holding non-finite records.
        me = snap['meshes'][h['mesh']] if 0 <= h['mesh'] < len(snap['meshes']) else None
        mt = snap['materials'][h['mat']] if 0 <= h['mat'] < len(snap['materials']) else None
        strands = len(me['verts']) // 3 if me is not None else 0
        pts_per = int(round(mt['vectors'].get('_TessFactor', (0, 0))[1])) if mt is not None else 0
        used = min(np_, strands * pts_per) if strands > 0 and pts_per > 1 else 0
        parts = []
        for _j in range(used):
            f = r.floats(12)
            parts.append((f[0], f[1], f[2], f[9], f[10], f[11]))
            r.f32()
            r.i32()
        r.p += (np_ - used) * 56
        h['strands'] = strands
        h['pointsPerStrand'] = pts_per
        h['particleCount'] = np_
        h['particles'] = parts
        r.i32()
        r.i32()
        r.bool()
        r.i32()
        r.i32()
        r.i32()
        r.i32()
        if r.p > r.n:
            raise ValueError('Hair block truncated')
        hairs.append(h)
    snap['hair'] = hairs
    if r.p != len(raw) - 4:
        print('warning: snapshot tail position %d != %d (hash tail?)' % (r.p, len(raw) - 4))
    return snap


def read_motion(path):
    """读取 PersonToCUAMotion 的 motion_*.p2cm（P2CZ 封装 + P2CBONES1 身体骨骼轨道）。"""
    data = unpack_packed(open(path, 'rb').read())
    if len(data) < 12:
        raise ValueError('Motion file truncated: ' + path)
    h = 2166136261
    for byte in data[:-4]:
        h = ((h ^ byte) * 16777619) & 0xFFFFFFFF
    if h != struct.unpack_from('<I', data, len(data) - 4)[0]:
        raise ValueError('Motion checksum mismatch: ' + path)
    r = Reader(data[:-4])
    if r.s() != 'P2CMOTIONFILE1':
        raise ValueError('Unsupported motion wrapper: ' + path)
    n = r.i32()
    if n < 0 or r.p + n != r.n:
        raise ValueError('Motion payload length mismatch: ' + path)
    payload = bytes(r.b[r.p:r.p + n])
    m = Reader(payload)
    if m.s() != 'P2CBONES1':
        raise ValueError('Unsupported motion format: ' + path)
    clip = dict(rigId=m.s(), name=m.s())
    frames = m.i32()
    scalars = m.i32()
    if frames < 2 or frames > 18001 or scalars < 10 or scalars > 5120 or scalars % 10:
        raise ValueError('Motion frame/channel budget invalid: ' + path)
    clip['times'] = list(m.floats(frames))
    channels = []
    for _ in range(scalars):
        mode = m.u8()
        if mode == 0:
            channels.append(list(m.floats(frames)))
        elif mode == 1:
            v = m.f32()
            channels.append([v] * frames)
        else:
            raise ValueError('Unsupported motion channel mode: ' + path)
    if m.p != m.n:
        raise ValueError('Motion trailing bytes: ' + path)
    clip['frames'] = frames
    clip['channels'] = channels
    return clip


# ---------------------------------------------------------------------------
# P2CTEX1 textures -> PNG / DDS
# ---------------------------------------------------------------------------
TF = {
    1: 'Alpha8', 2: 'ARGB4444', 3: 'RGB24', 4: 'RGBA32', 5: 'ARGB32',
    7: 'RGB565', 9: 'R16', 10: 'DXT1', 12: 'DXT5', 13: 'RGBA4444',
    14: 'BGRA32', 15: 'RHalf', 16: 'RGHalf', 17: 'RGBAHalf', 18: 'RFloat',
    19: 'RGFloat', 20: 'RGBAFloat', 22: 'RGB9e5Float', 24: 'BC6H', 25: 'BC7',
}


def read_texture(path):
    raw = unpack_packed(open(path, 'rb').read())
    r = Reader(raw)
    magic = r.s()
    if magic != 'P2CTEX1':
        raise ValueError('Unsupported texture format: ' + magic)
    t = {'magic': magic, 'name': r.s(), 'cube': r.bool()}
    t['w'] = r.i32()
    t['h'] = r.i32()
    t['linear'] = r.bool()
    r.i32()
    r.i32()
    r.i32()
    r.i32()
    r.i32()
    r.f32()
    if t['cube']:
        r.bool()
        mips = r.i32()
        for _ in range(6 * mips):
            n = r.i32()
            r.p += n * 16
        t['format'] = 'CUBE'
        t['mips'] = mips
        t['data'] = b''
        return t
    t['format'] = r.i32()
    t['mips'] = r.i32()
    n = r.i32()
    t['data'] = bytes(r.b[r.p:r.p + n])
    return t


def png_chunk(tag, data):
    return struct.pack('>I', len(data)) + tag + data + struct.pack('>I', zlib.crc32(tag + data) & 0xFFFFFFFF)


def write_png(path, w, h, bpp, data, flip_rows):
    stride = w * bpp
    if len(data) < stride * h:
        raise ValueError('PNG source data too short')
    rows = range(h - 1, -1, -1) if flip_rows else range(h)
    raw = bytearray()
    for y in rows:
        raw.append(0)
        raw += data[y * stride:(y + 1) * stride]
    ctype = 6 if bpp == 4 else 2
    out = b'\x89PNG\r\n\x1a\n'
    out += png_chunk(b'IHDR', struct.pack('>IIBBBBB', w, h, 8, ctype, 0, 0, 0))
    out += png_chunk(b'IDAT', zlib.compress(bytes(raw), 6))
    out += png_chunk(b'IEND', b'')
    with open(path, 'wb') as f:
        f.write(out)


def write_dds(path, w, h, fourcc, mips, data, flip_rows):
    bs = 16 if fourcc == b'DXT5' else 8
    chunks = []
    p = 0
    for m in range(max(1, mips)):
        mw = max(1, w >> m)
        mh = max(1, h >> m)
        bx = max(1, (mw + 3) // 4)
        by = max(1, (mh + 3) // 4)
        sz = bx * by * bs
        if p + sz > len(data):
            break
        blk = data[p:p + sz]
        p += sz
        if flip_rows and by > 1:
            rb = bx * bs
            parts = [blk[i * rb:(i + 1) * rb] for i in range(by - 1, -1, -1)]
            blk = b''.join(parts)
        chunks.append(blk)
    used_mips = len(chunks)
    if used_mips == 0:
        raise ValueError('DDS mip data missing')
    total = sum(len(c) for c in chunks)
    flags = 0x1 | 0x2 | 0x4 | 0x1000 | 0x80000
    if used_mips > 1:
        flags |= 0x20000
    caps = 0x1000 | (0x400008 if used_mips > 1 else 0)
    hdr = struct.pack('<4s7I', b'DDS ', 124, flags, h, w, len(chunks[0]), 0, used_mips)
    hdr += b'\x00' * 44
    hdr += struct.pack('<8I', 32, 0x4, struct.unpack('<I', fourcc)[0], 0, 0, 0, 0, 0)
    hdr += struct.pack('<5I', caps, 0, 0, 0, 0)
    with open(path, 'wb') as f:
        f.write(hdr)
        for c in chunks:
            f.write(c)
    return total


def safe_name(s, fallback):
    s = re.sub(r'[^0-9A-Za-z_\-]+', '_', s or '').strip('_')
    return s[:48] if s else fallback


class TextureStore:
    def __init__(self, p2c_dir, out_dir, flip_rows, on_export=None):
        self.p2c_dir = p2c_dir
        self.out_dir = out_dir
        self.tex_dir = os.path.join(out_dir, 'tex')
        self.flip = flip_rows
        self.on_export = on_export
        self.cache = {}
        self.notes = []
        os.makedirs(self.tex_dir, exist_ok=True)

    def export(self, index):
        if index in self.cache:
            return self.cache[index]
        if index < 0:
            # Material slot with no texture assigned.
            self.cache[index] = None
            return None
        if self.on_export is not None:
            self.on_export(index)
        src = os.path.join(self.p2c_dir, 't%04d.p2ct' % index)
        if not os.path.isfile(src):
            self.notes.append('texture %d file missing: %s' % (index, src))
            self.cache[index] = None
            return None
        try:
            t = read_texture(src)
        except Exception as e:
            self.notes.append('texture %d unreadable: %s' % (index, e))
            self.cache[index] = None
            return None
        rel = None
        try:
            base = 't%04d_%s' % (index, safe_name(t['name'], 'tex'))
            w, h, fmt = t['w'], t['h'], t['format']
            if t['cube']:
                self.notes.append('texture %d is a cubemap, skipped' % index)
            elif fmt == 10 or fmt == 12:
                fourcc = b'DXT1' if fmt == 10 else b'DXT5'
                rel = 'tex/%s.dds' % base
                write_dds(os.path.join(self.out_dir, rel), w, h, fourcc, t['mips'], t['data'], self.flip)
            elif fmt == 4:
                rel = 'tex/%s.png' % base
                write_png(os.path.join(self.out_dir, rel), w, h, 4, t['data'], self.flip)
            elif fmt == 3:
                rel = 'tex/%s.png' % base
                write_png(os.path.join(self.out_dir, rel), w, h, 3, t['data'], self.flip)
            elif fmt == 14:  # BGRA32
                b = bytearray(t['data'])
                b[0::4], b[2::4] = b[2::4], b[0::4]
                rel = 'tex/%s.png' % base
                write_png(os.path.join(self.out_dir, rel), w, h, 4, bytes(b), self.flip)
            else:
                rel = 'tex/%s.bin' % base
                with open(os.path.join(self.out_dir, rel), 'wb') as f:
                    f.write(t['data'])
                self.notes.append('texture %d format %s (%s) kept as raw .bin' % (index, TF.get(fmt, fmt), t['name']))
        except Exception as e:
            self.notes.append('texture %d export failed: %s' % (index, e))
            rel = None
        self.cache[index] = rel
        return rel


# ---------------------------------------------------------------------------
# Material -> MTL
# ---------------------------------------------------------------------------
DIFFUSE_PRIORITY = ('_MainTex', '_ColorTex', '_DecalTex')
BUMP_PROPS = ('_BumpMap',)


def pick_texture(mat, props):
    for want in props:
        for (prop, idx, scale, offset) in mat['textures']:
            if prop == want:
                return prop, idx, scale, offset
    return None


def build_materials(snap, store):
    mats = snap['materials']
    used = []
    seen = set()
    for d in snap['draws']:
        mi = d['mat']
        if 0 <= mi < len(mats) and mi not in seen:
            seen.add(mi)
            used.append(mi)
    entries = []
    for mi in used:
        m = mats[mi]
        name = 'm%02d_%s' % (mi, safe_name(m['name'], 'mat'))
        comment = m['shader']
        kd = m['vectors'].get('_Color', (1.0, 1.0, 1.0, 1.0))
        props = {}
        spec = m['vectors'].get('_SpecColor')
        pick = pick_texture(m, DIFFUSE_PRIORITY)
        if pick is not None:
            rel = store.export(pick[1])
            if rel:
                props['map_Kd'] = rel
                props['diffuse_prop'] = pick[0]
                props['diffuse_uv'] = (pick[2], pick[3])
        bump = pick_texture(m, BUMP_PROPS)
        if bump is not None:
            rel = store.export(bump[1])
            if rel:
                props['map_Bump'] = rel
        entries.append((mi, name, comment, kd, spec, props))
    return entries


def write_mtl(path, entries):
    with open(path, 'w', encoding='utf-8', newline='\n') as f:
        f.write('# Generated from PersonToCUAMotion snapshot\n')
        for (mi, name, comment, kd, spec, props) in entries:
            f.write('\nnewmtl %s\n' % name)
            f.write('# shader: %s\n' % comment)
            if 'map_Kd' in props:
                f.write('Kd 1.000 1.000 1.000\n')
            else:
                f.write('Kd %.4f %.4f %.4f\n' % (kd[0], kd[1], kd[2]))
            f.write('Ka 0.000 0.000 0.000\n')
            if spec is not None:
                f.write('Ks %.4f %.4f %.4f\n' % (spec[0], spec[1], spec[2]))
            else:
                f.write('Ks 0.040 0.040 0.040\n')
            f.write('Ns 20.000\n')
            f.write('d 1.000\n')
            f.write('illum 2\n')
            if 'map_Kd' in props:
                f.write('map_Kd %s\n' % props['map_Kd'])
            if 'map_Bump' in props:
                f.write('map_Bump -bm 1.000 %s\n' % props['map_Bump'])


# ---------------------------------------------------------------------------
# Snapshot -> OBJ
# ---------------------------------------------------------------------------
def xform(m, x, y, z):
    return (m[0] * x + m[4] * y + m[8] * z + m[12],
            m[1] * x + m[5] * y + m[9] * z + m[13],
            m[2] * x + m[6] * y + m[10] * z + m[14])


def rotate(m, x, y, z):
    return (m[0] * x + m[4] * y + m[8] * z,
            m[1] * x + m[5] * y + m[9] * z,
            m[2] * x + m[6] * y + m[10] * z)


# ---------------------------------------------------------------------------
# Hair: VaM renders these as shader-tessellated strands; rebuild as ribbons
# ---------------------------------------------------------------------------
def collect_hair(snap, width_mm=None):
    systems = []
    for hi, h in enumerate(snap['hair']):
        parts = h.get('particles') or []
        S = h.get('strands', 0)
        P = h.get('pointsPerStrand', 0)
        if S <= 0 or P < 2 or len(parts) < S * P:
            continue
        strands = []
        roots = []
        sr = sg = sb = 0.0
        n = 0
        for s in range(S):
            base = s * P
            pts = []
            for j in range(P):
                p = parts[base + j]
                if not (math.isfinite(p[0]) and math.isfinite(p[1]) and math.isfinite(p[2])):
                    break
                pts.append((p[0], p[1], p[2]))
                sr += p[3]
                sg += p[4]
                sb += p[5]
                n += 1
            if len(pts) >= 2:
                strands.append(pts)
                roots.append(pts[0])
        if not strands or n == 0:
            continue
        if width_mm:
            width = width_mm / 1000.0
        else:
            # Ribbon width follows root spacing so sparse clumps and dense hair both read well.
            nn = []
            step = max(1, len(roots) // 256)
            for i in range(0, len(roots), step):
                ax, ay, az = roots[i]
                best = None
                for j, b in enumerate(roots):
                    if i == j:
                        continue
                    d = (ax - b[0]) ** 2 + (ay - b[1]) ** 2 + (az - b[2]) ** 2
                    if d > 0 and (best is None or d < best):
                        best = d
                if best is not None:
                    nn.append(math.sqrt(best))
            nn.sort()
            spacing = nn[len(nn) // 2] if nn else 0.008
            width = max(0.0006, min(0.004, spacing * 0.4))
        systems.append(dict(index=hi, mat=h['mat'], strands=strands, width=width,
                            color=(sr / n, sg / n, sb / n), light=h['lightCenter'],
                            points=n))
    return systems


def export_obj(snap, obj_path, mtl_name, mat_names, mat_uv, mirror, log, on_draw=None,
               hair_systems=None, hair_mat_names=None, on_hair=None):
    meshes = snap['meshes']
    geos = snap['geometry']
    geo_by_mesh = {}
    for g in geos:
        geo_by_mesh.setdefault(g['mesh'], g)

    counts = {'draws': 0, 'verts': 0, 'tris': 0, 'lines': 0, 'points': 0, 'empty': 0,
              'hair_strands': 0, 'hair_tris': 0, 'hair_verts': 0, 'hair': []}
    warnings = []
    t0 = time.time()
    with open(obj_path, 'w', encoding='utf-8', newline='\n') as f:
        f.write('# PersonToCUAMotion static snapshot (%s)\n' % snap['format'])
        f.write('mtllib %s\n' % mtl_name)
        vbase = 0
        for di, d in enumerate(snap['draws']):
            if on_draw is not None:
                on_draw(di)
            mesh = meshes[d['mesh']]
            sub = d['sub']
            if sub < 0 or sub >= len(mesh['subs']):
                warnings.append('draw %d: bad submesh %d' % (di, sub))
                continue
            topo, idx = mesh['subs'][sub]
            if len(idx) == 0:
                counts['empty'] += 1
                continue
            mat_name = mat_names.get(d['mat'])
            if mat_name is None:
                warnings.append('draw %d: material %d not exported' % (di, d['mat']))
                continue
            nv = len(mesh['verts']) // 3
            g = geo_by_mesh.get(d['mesh']) if d['buffered'] else None
            if g is not None and len(g['baseVertices']) >= nv * 3:
                pv = g['baseVertices']
                pn = g['baseNormals'] if len(g['baseNormals']) >= nv * 3 else mesh['norms']
            else:
                pv = mesh['verts']
                pn = mesh['norms']
            if len(pv) < nv * 3:
                warnings.append('draw %d: vertex buffer shorter than mesh (%s)' % (di, mesh['name']))
                pv = mesh['verts']
            # compress to referenced vertices only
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
            uvscale = (1.0, 1.0, 0.0, 0.0)
            duv = mat_uv.get(d['mat'])
            if has_vt and duv is not None:
                uvscale = (duv[0][0], duv[0][1], duv[1][0], duv[1][1])
            m = d['matrix']
            sx = -1.0 if mirror else 1.0
            f.write('\no d%03d_%s_s%d\n' % (di, safe_name(mesh['name'], 'mesh'), sub))
            f.write('usemtl %s\n' % mat_name)
            for i in order:
                x, y, z = xform(m, pv[i * 3], pv[i * 3 + 1], pv[i * 3 + 2])
                vx = x * sx
                if vx == 0.0:
                    vx = 0.0
                f.write('v %.6g %.6g %.6g\n' % (vx, y, z))
            if has_vt:
                uv = mesh['uvs'][0]
                su, sv, ou, ov = uvscale
                for i in order:
                    f.write('vt %.6g %.6g\n' % (uv[i * 4] * su + ou, uv[i * 4 + 1] * sv + ov))
            if has_vn:
                for i in order:
                    x, y, z = rotate(m, pn[i * 3], pn[i * 3 + 1], pn[i * 3 + 2])
                    ln = (x * x + y * y + z * z) ** 0.5
                    if ln > 1e-12:
                        x, y, z = x / ln, y / ln, z / ln
                    else:
                        x, y, z = 0.0, 1.0, 0.0
                    nx = x * sx
                    if nx == 0.0:
                        nx = 0.0
                    f.write('vn %.6g %.6g %.6g\n' % (nx, y, z))
            counts['verts'] += len(order)
            counts['draws'] += 1
            if has_vt and has_vn:
                def vstr(j):
                    a = vbase + remap[j] + 1
                    return '%d/%d/%d' % (a, a, a)
            elif has_vt:
                def vstr(j):
                    a = vbase + remap[j] + 1
                    return '%d/%d' % (a, a)
            elif has_vn:
                def vstr(j):
                    a = vbase + remap[j] + 1
                    return '%d//%d' % (a, a)
            else:
                def vstr(j):
                    return '%d' % (vbase + remap[j] + 1)
            n = len(idx)
            if topo == 0:  # triangles
                for t in range(0, n - 2, 3):
                    a, b, c = idx[t], idx[t + 1], idx[t + 2]
                    if mirror:
                        b, c = c, b
                    f.write('f %s %s %s\n' % (vstr(a), vstr(b), vstr(c)))
                    counts['tris'] += 1
            elif topo == 2:  # quads
                for t in range(0, n - 3, 4):
                    a, b, c, q = idx[t], idx[t + 1], idx[t + 2], idx[t + 3]
                    if mirror:
                        f.write('f %s %s %s\n' % (vstr(a), vstr(c), vstr(b)))
                        f.write('f %s %s %s\n' % (vstr(a), vstr(q), vstr(c)))
                    else:
                        f.write('f %s %s %s\n' % (vstr(a), vstr(b), vstr(c)))
                        f.write('f %s %s %s\n' % (vstr(a), vstr(c), vstr(q)))
                    counts['tris'] += 2
            elif topo == 3:  # lines
                for t in range(0, n - 1, 2):
                    f.write('l %s %s\n' % (vstr(idx[t]), vstr(idx[t + 1])))
                    counts['lines'] += 1
            elif topo == 4:  # line strip
                for t in range(0, n - 1):
                    f.write('l %s %s\n' % (vstr(idx[t]), vstr(idx[t + 1])))
                    counts['lines'] += 1
            elif topo == 5:  # points
                for t in range(n):
                    f.write('p %s\n' % vstr(idx[t]))
                    counts['points'] += 1
            else:
                warnings.append('draw %d: topology %d unsupported' % (di, topo))
            vbase += len(order)

        for hs in hair_systems or []:
            hi = hs['index']
            mname = hair_mat_names[hi]
            light = hs['light']
            base_w = hs['width']
            sx = -1.0 if mirror else 1.0
            hi_verts = 0
            hi_tris = 0
            f.write('\no hair%02d_%s\n' % (hi, safe_name(meshes[snap['hair'][hi]['mesh']]['name'], 'hair')))
            f.write('usemtl %s\ns 1\n' % mname)

            def tri(i0, i1, i2):
                if mirror:
                    i1, i2 = i2, i1
                f.write('f %d//%d %d//%d %d//%d\n' % (i0, i0, i1, i1, i2, i2))

            for pts in hs['strands']:
                m = len(pts)
                ring_idx = []
                for k in range(m):
                    p = pts[k]
                    a = pts[k - 1] if k > 0 else pts[k]
                    b = pts[k + 1] if k < m - 1 else pts[k]
                    tx, ty, tz = b[0] - a[0], b[1] - a[1], b[2] - a[2]
                    tl = math.sqrt(tx * tx + ty * ty + tz * tz)
                    if tl < 1e-12:
                        tx, ty, tz = 0.0, 1.0, 0.0
                    else:
                        tx /= tl
                        ty /= tl
                        tz /= tl
                    # Ribbon sides face away from the scalp center so strands stay visible.
                    rx, ry, rz = p[0] - light[0], p[1] - light[1], p[2] - light[2]
                    s1x, s1y, s1z = ty * rz - tz * ry, tz * rx - tx * rz, tx * ry - ty * rx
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
                    w = base_w * (1.0 - 0.55 * k / (m - 1))
                    ring_idx.append(vbase + 1)
                    for dxx, dyy, dzz, nx, ny, nz in (
                            (s1x * w, s1y * w, s1z * w, s2x, s2y, s2z),
                            (-s1x * w, -s1y * w, -s1z * w, s2x, s2y, s2z),
                            (s2x * w, s2y * w, s2z * w, s1x, s1y, s1z),
                            (-s2x * w, -s2y * w, -s2z * w, s1x, s1y, s1z)):
                        vx = (p[0] + dxx) * sx
                        f.write('v %.6g %.6g %.6g\n' % (vx if vx != 0.0 else 0.0, p[1] + dyy, p[2] + dzz))
                        f.write('vn %.6g %.6g %.6g\n' % (nx * sx, ny, nz))
                        vbase += 1
                        hi_verts += 1
                for k in range(m - 1):
                    a0 = ring_idx[k]
                    a1 = ring_idx[k + 1]
                    tri(a0, a0 + 1, a1 + 1)
                    tri(a0, a1 + 1, a1)
                    tri(a0 + 2, a1 + 3, a0 + 3)
                    tri(a0 + 2, a1 + 2, a1 + 3)
                    hi_tris += 4
            counts['hair_strands'] += len(hs['strands'])
            counts['hair_tris'] += hi_tris
            counts['hair_verts'] += hi_verts
            counts['hair'].append(dict(index=hi, strands=len(hs['strands']), points=hs['points'],
                                       width=hs['width'], tris=hi_tris))
            log('Hair %d: %d strands, %d points, width %.1f mm, %d tris' % (
                hi, len(hs['strands']), hs['points'], hs['width'] * 1000.0, hi_tris))
            if on_hair is not None:
                on_hair(hs)

    log('OBJ written: %d verts, %d tris, %d draws in %.1fs' % (counts['verts'], counts['tris'], counts['draws'], time.time() - t0))
    return counts, warnings


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------
def usage():
    print('用法: python p2c_to_obj.py [导出路径] [-o 输出目录 | --out-root 上级目录] [--no-mirror] [--no-tex-flip] [--progress]')
    print('  导出路径: .assetbundle 文件、.assetbundle.p2c 文件夹，或不传（自动找当前目录 Custom/Assets/PersonToCUAMotion 下最新导出）')
    print('             单文件 .assetbundle（没有配套 .p2c 文件夹）也支持，直接导出 GLB')
    print('  -o, --out-dir DIR   直接输出到指定目录')
    print('  --out-root DIR      输出到 <DIR>/<名称>_obj')
    print('  --no-mirror         不翻转 X 轴（默认翻转以适配 Blender 右手系）')
    print('  --no-tex-flip       贴图不做上下翻转（默认按 Unity 底朝上数据翻成图片顶朝上）')
    print('  --hair-width MM     OBJ 头发飘带宽度 / GLB 单根发丝宽度（毫米）；OBJ 默认按发根间距自动')
    print('  --no-glb            不导出 GLB 模型和网页查看器（只出 OBJ）')
    print('  --glb-only          只导出 GLB（跳过 OBJ / MTL / 贴图文件 / 网页查看器，供模型浏览器使用）')
    print('  --hair-density N    GLB 每根引导发束细分成多少根发丝（默认 10）')
    print('  --hair-points N     GLB 每根发丝沿长度的采样点数（默认 48；低于引导点数时会降采样，显折线）')
    print('  --hair-chains N     每套头发最多合成骨链数（默认 48，越大相邻发束越独立）')
    print('  --hair-bones N      每条合成骨链的骨骼段数（默认 12，越大弯曲越细腻）')
    print('  --max-tex N         GLB 贴图最大边长（像素，默认不缩小；如 2048 把 4K 贴图缩到 2K，省显存）')
    print('  --no-smooth         关闭模型轮廓平滑（默认对皮肤/衣物做 Phong 细分，减少低模折线）')
    print('  --view-max-mb N      GLB 不超过该大小( MB )时内嵌进网页查看器（默认 96）')
    print('  --progress          额外输出 PROGRESS / OUTPUT_DIR 结构化行（供界面调用）')


def find_p2c(path):
    if path is None:
        root = default_export_root()
        if not os.path.isdir(root):
            raise SystemExit('找不到导出目录 %s\n先在 VaM 里用 PersonToCUAMotion 导出人物外观。' % root)
        cands = []
        for n in os.listdir(root):
            p = os.path.join(root, n)
            if n.endswith('.p2c') and os.path.isfile(os.path.join(p, 'snapshot.p2cn')):
                cands.append(p)
        if not cands:
            raise SystemExit('%s 下没有 *.assetbundle.p2c 导出成品。' % root)
        cands.sort(key=lambda p: os.path.getmtime(p))
        if len(cands) > 1:
            print('发现 %d 个导出，使用最新的: %s' % (len(cands), os.path.basename(cands[-1])))
        return cands[-1]
    p = os.path.abspath(path)
    if os.path.isfile(p) and p.lower().endswith('.assetbundle'):
        d = p + '.p2c'
        if os.path.isfile(os.path.join(d, 'snapshot.p2cn')):
            return d
        if _is_unityfs_bundle(p):
            return p
        raise SystemExit('不是有效的 PersonToCUAMotion 导出: ' + path)
    if os.path.isdir(p) and os.path.isfile(os.path.join(p, 'snapshot.p2cn')):
        return p
    if os.path.isdir(p):
        cands = []
        for dp, dn, fn in os.walk(p):
            if os.path.basename(dp).endswith('.p2c') and 'snapshot.p2cn' in fn:
                cands.append(dp)
        if cands:
            cands.sort(key=lambda q: os.path.getmtime(q))
            if len(cands) > 1:
                print('发现 %d 个导出，使用最新的: %s' % (len(cands), cands[-1]))
            return cands[-1]
    raise SystemExit('不是有效的 PersonToCUAMotion 导出: ' + path)


def _is_unityfs_bundle(path):
    """单文件独立包：文件头是 UnityFS 且没有配套的 .p2c 文件夹。"""
    try:
        with open(path, 'rb') as f:
            return f.read(8) == b'UnityFS\x00'
    except OSError:
        return False


def main(argv):
    out_dir = None
    out_root = None
    mirror = True
    tex_flip = True
    hair_width = None
    progress_on = False
    no_glb = False
    glb_only = False
    smooth_edges = True
    hair_density = 10
    hair_points = 48
    hair_chains = 48
    hair_bones = 12
    max_tex = 0
    view_max_mb = 96.0
    targets = []
    i = 0
    while i < len(argv):
        a = argv[i]
        if a in ('-h', '--help'):
            usage()
            return 0
        elif a in ('-o', '--out', '--out-dir'):
            if i + 1 >= len(argv):
                raise SystemExit('参数 %s 缺少目录。' % a)
            out_dir = argv[i + 1]
            i += 2
        elif a == '--out-root':
            if i + 1 >= len(argv):
                raise SystemExit('参数 %s 缺少目录。' % a)
            out_root = argv[i + 1]
            i += 2
        elif a == '--progress':
            progress_on = True
            i += 1
        elif a == '--no-mirror':
            mirror = False
            i += 1
        elif a == '--no-tex-flip':
            tex_flip = False
            i += 1
        elif a == '--hair-width':
            if i + 1 >= len(argv):
                raise SystemExit('参数 %s 缺少毫米数。' % a)
            try:
                hair_width = float(argv[i + 1])
            except ValueError:
                raise SystemExit('--hair-width 需要数字（毫米）。')
            i += 2
        elif a == '--no-glb':
            no_glb = True
            i += 1
        elif a == '--glb-only':
            glb_only = True
            i += 1
        elif a == '--no-smooth':
            smooth_edges = False
            i += 1
        elif a == '--hair-density':
            if i + 1 >= len(argv):
                raise SystemExit('参数 %s 缺少数量。' % a)
            hair_density = max(1, int(argv[i + 1]))
            i += 2
        elif a == '--hair-points':
            if i + 1 >= len(argv):
                raise SystemExit('参数 %s 缺少数量。' % a)
            hair_points = max(4, int(argv[i + 1]))
            i += 2
        elif a == '--hair-chains':
            if i + 1 >= len(argv):
                raise SystemExit('参数 %s 缺少数量。' % a)
            hair_chains = max(2, min(256, int(argv[i + 1])))
            i += 2
        elif a == '--hair-bones':
            if i + 1 >= len(argv):
                raise SystemExit('参数 %s 缺少数量。' % a)
            hair_bones = max(2, min(48, int(argv[i + 1])))
            i += 2
        elif a == '--max-tex':
            if i + 1 >= len(argv):
                raise SystemExit('参数 %s 缺少边长。' % a)
            try:
                max_tex = int(argv[i + 1])
            except ValueError:
                raise SystemExit('--max-tex 需要整数（像素）。')
            max_tex = max(0, max_tex)
            i += 2
        elif a == '--view-max-mb':
            if i + 1 >= len(argv):
                raise SystemExit('参数 %s 缺少大小。' % a)
            view_max_mb = max(0.0, float(argv[i + 1]))
            i += 2
        else:
            targets.append(a)
            i += 1
    if len(targets) > 1:
        raise SystemExit('一次只能转换一个导出。')
    if out_dir is not None and out_root is not None:
        raise SystemExit('-o 和 --out-root 不能同时使用。')
    if no_glb and glb_only:
        raise SystemExit('--glb-only 和 --no-glb 不能同时使用。')
    p2c = find_p2c(targets[0] if targets else None)
    base = os.path.basename(p2c)
    if base.endswith('.p2c'):
        base = base[:-4]
    if base.endswith('.assetbundle'):
        base = base[:-len('.assetbundle')]
    safe_base = safe_name(base, 'person')
    if out_dir is None:
        if out_root is not None:
            out_dir = os.path.join(os.path.abspath(out_root), safe_base + '_obj')
        else:
            out_dir = os.path.join(os.path.dirname(p2c), safe_base + '_obj')
    out_dir = os.path.abspath(out_dir)
    os.makedirs(out_dir, exist_ok=True)
    if progress_on:
        sys.stdout.write('OUTPUT_DIR\t%s\n' % out_dir)
        sys.stdout.flush()

    def log(msg):
        print(msg, flush=True)

    if os.path.isfile(p2c) and p2c.lower().endswith('.assetbundle'):
        # 单文件独立包（无配套 .p2c 文件夹）：直接解析 UnityFS 资源包导出 GLB
        import assetbundle_to_glb as bundlemod
        hw_mm = hair_width if hair_width else 0.45
        return bundlemod.run_cli_bundle(
            p2c, out_dir, safe_base, progress_on,
            mirror=mirror, tex_flip=tex_flip, max_tex_size=max_tex,
            smooth_edges=smooth_edges, hair_width_mm=hw_mm, log=log,
            hair_density=hair_density, hair_points=hair_points,
            hair_chains=hair_chains, hair_bones=hair_bones)

    log('读取快照: %s' % os.path.join(p2c, 'snapshot.p2cn'))
    raw = unpack_packed(open(os.path.join(p2c, 'snapshot.p2cn'), 'rb').read())
    snap = read_snapshot(raw)
    log('格式 %s: 网格 %d, 材质 %d, 几何 %d, draw %d, 头发系统 %d, 骨头 %d' % (
        snap['format'], len(snap['meshes']), len(snap['materials']), len(snap['geometry']),
        len(snap['draws']), len(snap['hair']), len(snap['bones'])))

    if glb_only:
        progress_state = {'done': 0}
        total_steps = 1

        def emit(done, total, label):
            nonlocal total_steps
            if total > total_steps:
                total_steps = total
            if progress_on:
                sys.stdout.write('PROGRESS\t%d\t%d\t%s\n' % (done, total, label))
                sys.stdout.flush()

        import p2c_to_glb as glbmod
        glb_name = safe_base + '.glb'
        log('导出 GLB（PBR 材质 + 细分头发）…')
        glb_res = glbmod.export_glb(
            snap, p2c, os.path.join(out_dir, glb_name), safe_base,
            mirror=mirror, tex_flip=tex_flip,
            hair_density=hair_density, hair_points=hair_points,
            hair_width_mm=hair_width if hair_width else 0.45,
            smooth_edges=smooth_edges,
            max_tex_size=max_tex,
            log=log,
            progress=(lambda d, t, lb: emit(d, t, lb)) if progress_on else None,
            hair_chains=hair_chains, hair_bones=hair_bones)
        lines = []
        lines.append('source: %s' % p2c)
        lines.append('format: %s, rig bones: %d' % (snap['format'], len(snap['bones'])))
        lines.append('meshes=%d materials=%d geometry=%d draws=%d hair=%d' % (
            len(snap['meshes']), len(snap['materials']), len(snap['geometry']), len(snap['draws']), len(snap['hair'])))
        gc = glb_res['counts']
        lines.append('GLB: %s (%.1f MB) draws=%d verts=%d tris=%d hair_systems=%d hair_strands=%d hair_verts=%d hair_tris=%d images=%d materials=%d' % (
            glb_name, glb_res['size'] / 1048576.0, gc['draws'], gc['verts'], gc['tris'], gc['hair_systems'],
            gc['hair_strands'], gc['hair_verts'], gc['hair_tris'], glb_res['images'], glb_res['materials']))
        if gc.get('animations'):
            lines.append('GLB animations: %d (body-bone motion, skinned joints=%d)' % (
                gc['animations'], gc.get('joints', 0)))
        for hs in glb_res['hair']:
            lines.append('GLB hair %d: guides=%d spread=%.1fmm strands=%d verts=%d tris=%d' % (
                hs['index'], hs['guides'], hs['spread'] * 1000.0, hs['sub'], hs['verts'], hs['tris']))
        for w in glb_res['warnings']:
            lines.append('WARN(glb): ' + w)
        for n in glb_res['notes']:
            lines.append('TEX(glb): ' + n)
        if snap.get('rigSource'):
            lines.append('rig source person: %s' % snap['rigSource'])
        with open(os.path.join(out_dir, 'convert_report.txt'), 'w', encoding='utf-8', newline='\n') as f:
            f.write('\n'.join(lines) + '\n')
        log('输出目录: %s' % out_dir)
        log('完成: %s' % glb_name)
        for n in glb_res['notes'][:10]:
            log('TEX(glb) ' + n)
        emit(total_steps, total_steps, '完成')
        return 0

    hair_systems = collect_hair(snap, hair_width)
    hair_names = {}
    for hs in hair_systems:
        mm = snap['materials'][hs['mat']]
        name = 'hair%02d_%s' % (hs['index'], safe_name(mm['name'], 'hair'))
        hair_names[hs['index']] = name

    # Progress: one step per referenced texture, draw and hair system.
    used_mats = []
    seen_mats = set()
    for d in snap['draws']:
        mi = d['mat']
        if 0 <= mi < len(snap['materials']) and mi not in seen_mats:
            seen_mats.add(mi)
            used_mats.append(mi)
    wanted_tex = set()
    for mi in used_mats:
        mm = snap['materials'][mi]
        pk = pick_texture(mm, DIFFUSE_PRIORITY)
        if pk is not None and pk[1] >= 0:
            wanted_tex.add(pk[1])
        pk = pick_texture(mm, BUMP_PROPS)
        if pk is not None and pk[1] >= 0:
            wanted_tex.add(pk[1])
    total_steps = len(wanted_tex) + len(snap['draws']) + len(hair_systems)
    progress_state = {'done': 0}

    def emit(done, total, label):
        nonlocal total_steps
        if total > total_steps:
            total_steps = total
        if progress_on:
            sys.stdout.write('PROGRESS\t%d\t%d\t%s\n' % (done, total, label))
            sys.stdout.flush()

    def step(label):
        progress_state['done'] += 1
        emit(progress_state['done'], total_steps, label)

    store = TextureStore(p2c, out_dir, tex_flip, on_export=lambda idx: step('贴图 %d' % idx))
    mat_entries = build_materials(snap, store)
    for hs in hair_systems:
        mm = snap['materials'][hs['mat']]
        # Particle colors are linear; MTL Kd is read as linear-ish base color, so
        # lift with sRGB gamma to approximate how the hair reads in VaM.
        kd = tuple(min(1.0, max(0.0, c) ** (1.0 / 2.2)) for c in hs['color'])
        mat_entries.append((hs['mat'], hair_names[hs['index']], mm['shader'] + ' (hair strands)',
                            kd, (0.08, 0.08, 0.08), {'hair': True}))
    mat_names = {}
    mat_uv = {}
    for (mi, name, comment, kd, spec, props) in mat_entries:
        if props.get('hair'):
            continue
        mat_names[mi] = name
        if 'diffuse_uv' in props:
            mat_uv[mi] = props['diffuse_uv']
    mtl_name = safe_base + '.mtl'
    write_mtl(os.path.join(out_dir, mtl_name), mat_entries)

    obj_name = safe_base + '.obj'
    draw_count = len(snap['draws'])
    counts, warnings = export_obj(snap, os.path.join(out_dir, obj_name), mtl_name, mat_names, mat_uv, mirror, log,
                                  on_draw=lambda di: step('网格 %d/%d' % (di + 1, draw_count)),
                                  hair_systems=hair_systems, hair_mat_names=hair_names,
                                  on_hair=lambda hs: step('头发 %d/%d' % (hs['index'] + 1, len(hair_systems))))

    glb_name = safe_base + '.glb'
    glb_res = None
    view_files = None
    if not no_glb:
        import p2c_to_glb as glbmod
        base_done = progress_state['done']

        def glb_progress(done, total, label):
            emit(base_done + done, base_done + total, label)

        log('导出 GLB（PBR 材质 + 细分头发 + 网页查看器）…')
        glb_res = glbmod.export_glb(
            snap, p2c, os.path.join(out_dir, glb_name), safe_base,
            mirror=mirror, tex_flip=tex_flip,
            hair_density=hair_density, hair_points=hair_points,
            hair_width_mm=hair_width if hair_width else 0.45,
            smooth_edges=smooth_edges,
            max_tex_size=max_tex,
            log=log, progress=glb_progress if progress_on else None)
        view_files = glbmod.install_viewer(out_dir, safe_base, glb_res['size'], view_max_mb, log)

    lines = []
    lines.append('source: %s' % p2c)
    lines.append('format: %s, rig bones: %d' % (snap['format'], len(snap['bones'])))
    lines.append('meshes=%d materials=%d geometry=%d draws=%d hair=%d' % (
        len(snap['meshes']), len(snap['materials']), len(snap['geometry']), len(snap['draws']), len(snap['hair'])))
    lines.append('exported: verts=%d tris=%d lines=%d points=%d empty_draws=%d' % (
        counts['verts'], counts['tris'], counts['lines'], counts['points'], counts['empty']))
    lines.append('materials:')
    for (mi, name, comment, kd, spec, props) in mat_entries:
        lines.append('  %s <- %s | diffuse=%s bump=%s' % (name, comment, props.get('map_Kd', '-'), props.get('map_Bump', '-')))
    for hi in counts['hair']:
        lines.append('hair %d: strands=%d points=%d width=%.2fmm tris=%d' % (
            hi['index'], hi['strands'], hi['points'], hi['width'] * 1000.0, hi['tris']))
    if snap['hair'] and len(counts['hair']) < len(snap['hair']):
        lines.append('note: %d hair system(s) had no usable strand data.' % (len(snap['hair']) - len(counts['hair'])))
    if glb_res is not None:
        gc = glb_res['counts']
        lines.append('GLB: %s (%.1f MB) draws=%d verts=%d tris=%d hair_systems=%d hair_strands=%d hair_verts=%d hair_tris=%d images=%d materials=%d' % (
            glb_name, glb_res['size'] / 1048576.0, gc['draws'], gc['verts'], gc['tris'], gc['hair_systems'],
            gc['hair_strands'], gc['hair_verts'], gc['hair_tris'], glb_res['images'], glb_res['materials']))
        if gc.get('animations'):
            lines.append('GLB animations: %d (body-bone motion, skinned joints=%d)' % (
                gc['animations'], gc.get('joints', 0)))
        for hs in glb_res['hair']:
            lines.append('GLB hair %d: guides=%d spread=%.1fmm strands=%d verts=%d tris=%d' % (
                hs['index'], hs['guides'], hs['spread'] * 1000.0, hs['sub'], hs['verts'], hs['tris']))
        for w in glb_res['warnings']:
            lines.append('WARN(glb): ' + w)
        for n in glb_res['notes']:
            lines.append('TEX(glb): ' + n)
    if view_files:
        lines.append('viewer: %s (embedded=%s)' % (view_files['html'], 'yes' if view_files['embedded'] else 'no'))
    if snap.get('rigSource'):
        lines.append('rig source person: %s' % snap['rigSource'])
    for w in warnings:
        lines.append('WARN: ' + w)
    for n in store.notes:
        lines.append('TEX: ' + n)
    rep = '\n'.join(lines) + '\n'
    with open(os.path.join(out_dir, 'convert_report.txt'), 'w', encoding='utf-8', newline='\n') as f:
        f.write(rep)
    log('输出目录: %s' % out_dir)
    log('完成: %s / %s%s' % (obj_name, mtl_name, (' / ' + glb_name) if glb_res is not None else ''))
    for w in warnings[:10]:
        log('WARN ' + w)
    for n in store.notes[:10]:
        log('TEX ' + n)
    if glb_res is not None:
        for n in glb_res['notes'][:10]:
            log('TEX(glb) ' + n)
    if view_files:
        log('网页查看器: %s' % view_files['html'])
    emit(total_steps, total_steps, '完成')
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main(sys.argv[1:]))
    except SystemExit:
        raise
    except Exception as exc:
        print('错误: %s' % exc, file=sys.stderr, flush=True)
        if os.environ.get('P2C_DEBUG'):
            import traceback
            traceback.print_exc()
        sys.exit(1)
