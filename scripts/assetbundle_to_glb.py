# -*- coding: utf-8 -*-
"""单文件 UnityFS 资源包（PersonToCUAMotion 独立预览包）→ GLB。

独立预览包把网格、材质、着色器和贴图都放在一个 UnityFS 文件里（内嵌类型树），
没有配套的 .assetbundle.p2c 文件夹。这里直接解析资源包，组装成与 P2C 快照
相同的中间结构，再交给 p2c_to_glb.export_glb 输出 GLB。

依赖：标准库 + scripts/vendor/texture2ddecoder（解 Crunch 压缩贴图与 BC 块）。
"""
import array
import math
import os
import struct
import sys
import time

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

import p2c_to_glb as glbmod  # noqa: E402


# ---------------------------------------------------------------------------
# 可选依赖：纹理块解码（Crunch / DXT）
# ---------------------------------------------------------------------------
def _load_texture_decoder():
    vendor = os.path.join(SCRIPT_DIR, 'vendor')
    if os.path.isdir(os.path.join(vendor, 'texture2ddecoder')) and vendor not in sys.path:
        sys.path.insert(0, vendor)
    try:
        import texture2ddecoder  # type: ignore
        return texture2ddecoder
    except Exception:
        return None


# ---------------------------------------------------------------------------
# 二进制读取
# ---------------------------------------------------------------------------
class BinReader:
    __slots__ = ('d', 'p', 'n', 'e')

    def __init__(self, data, endian='<'):
        self.d = data if isinstance(data, (bytes, bytearray, memoryview)) else bytes(data)
        self.p = 0
        self.n = len(self.d)
        self.e = endian

    def take(self, k):
        if k < 0 or self.p + k > self.n:
            raise ValueError('数据截断（偏移 %d 需要 %d 字节，共 %d）' % (self.p, k, self.n))
        s = bytes(self.d[self.p:self.p + k])
        self.p += k
        return s

    def skip(self, k):
        if k < 0 or self.p + k > self.n:
            raise ValueError('数据截断')
        self.p += k

    def align(self, a=4):
        self.p = (self.p + a - 1) & ~(a - 1)

    def unpack(self, fmt):
        v = struct.unpack_from(self.e + fmt, self.d, self.p)[0]
        self.p += struct.calcsize(fmt)
        return v

    def unpack_many(self, fmt, count):
        if count <= 0:
            return [] if fmt not in ('B', 'b', '?') else (b'' if fmt == 'B' else [])
        if fmt == 'B':
            return self.take(count)
        v = struct.unpack_from('%s%d%s' % (self.e, count, fmt), self.d, self.p)
        self.p += struct.calcsize(fmt) * count
        return v

    def u8(self):
        return self.d[self.p] if not self.p >= self.n else self._trunc()

    def _trunc(self):
        raise ValueError('数据截断')

    def bool(self):
        v = self.d[self.p]
        self.p += 1
        return v != 0

    def i16(self):
        return self.unpack('h')

    def u16(self):
        return self.unpack('H')

    def i32(self):
        return self.unpack('i')

    def u32(self):
        return self.unpack('I')

    def i64(self):
        return self.unpack('q')

    def u64(self):
        return self.unpack('Q')

    def f32(self):
        return self.unpack('f')

    def cstr(self):
        end = self.d.find(b'\x00', self.p)
        if end < 0:
            raise ValueError('字符串未以 0 结尾')
        s = bytes(self.d[self.p:end]).decode('utf-8', 'replace')
        self.p = end + 1
        return s

    def aligned_string(self):
        n = self.i32()
        if 0 < n and self.p + n <= self.n:
            s = bytes(self.d[self.p:self.p + n]).decode('utf-8', 'replace')
            self.p += n
            self.align(4)
            return s
        return ''


# ---------------------------------------------------------------------------
# UnityFS 资源包
# ---------------------------------------------------------------------------
def _decompress_block(data, usize, ctype):
    if ctype == 0:
        return data
    if ctype in (2, 3):
        import p2c_to_obj as base
        return base.lz4_block(data, usize)
    if ctype == 1:
        import lzma
        # Unity 的 LZMA 块头：5 字节属性 + 压缩流
        props = data[0]
        lc = props % 9
        rem = props // 9
        lp = rem % 5
        pb = rem // 5
        ds = struct.unpack_from('<I', data, 1)[0]
        dec = lzma.LZMADecompressor(format=lzma.FORMAT_RAW, filters=[{
            'id': lzma.FILTER_LZMA1, 'dict_size': ds, 'lc': lc, 'lp': lp, 'pb': pb}])
        return dec.decompress(data[5:])
    raise ValueError('不支持的资源包压缩方式：%d' % ctype)


def _decompress_blocks_info(data, usize, flags):
    ctype = flags & 0x3F
    if ctype == 1:
        # 块信息区的 LZMA 头在 5 字节属性后还带 8 字节解压长度
        import lzma
        props = data[0]
        lc = props % 9
        rem = props // 9
        lp = rem % 5
        pb = rem // 5
        ds = struct.unpack_from('<I', data, 1)[0]
        dec = lzma.LZMADecompressor(format=lzma.FORMAT_RAW, filters=[{
            'id': lzma.FILTER_LZMA1, 'dict_size': ds, 'lc': lc, 'lp': lp, 'pb': pb}])
        return dec.decompress(data[13:])
    return _decompress_block(data, usize, ctype)


def read_unityfs(raw):
    """返回 (节点路径 -> 节点字节, 引擎版本字符串)。"""
    # UnityFS 头与块信息区固定大端；节点数据里的序列化文件自带字节序标记。
    r = BinReader(raw, '>')
    if r.cstr() != 'UnityFS':
        raise ValueError('不是 UnityFS 资源包')
    version = r.u32()            # 资源包格式代数
    r.cstr()                     # 最低兼容版本（5.x.x）
    engine = r.cstr()            # 打包引擎版本
    r.i64()                      # 文件总大小
    csize = r.u32()
    usize = r.u32()
    flags = r.u32()
    if version >= 7:
        r.align(16)
    start = r.p
    if flags & 0x80:
        r.p = len(raw) - csize
    info_comp = r.take(csize)
    if flags & 0x80:
        r.p = start
    info = _decompress_blocks_info(info_comp, usize, flags)
    br = BinReader(info, '>')
    br.skip(16)                  # 未压缩数据哈希
    blocks = [(br.u32(), br.u32(), br.u16()) for _ in range(br.i32())]
    node_count = br.i32()
    entries = []
    for _ in range(node_count):
        off = br.i64()
        size = br.i64()
        br.u32()                 # 节点标志
        path = br.cstr()
        entries.append((off, size, path))
    blob = bytearray()
    pos = r.p
    for u_size, c_size, bflags in blocks:
        chunk = raw[pos:pos + c_size]
        pos += c_size
        blob += _decompress_block(chunk, u_size, bflags & 0x3F)
    blob = bytes(blob)
    nodes = {path: blob[off:off + size] for off, size, path in entries}
    return nodes, engine


# ---------------------------------------------------------------------------
# 序列化文件（内嵌类型树）
# ---------------------------------------------------------------------------
class TypeNode:
    __slots__ = ('t', 'n', 'size', 'meta', 'kids')

    def __init__(self, t, n, size, meta, kids):
        self.t = t
        self.n = n
        self.size = size
        self.meta = meta
        self.kids = kids


# 类型树里高频字段/类型名用公共字符串表的偏移表示（高位 0x80000000），
# 其余才是节点后面字符串缓冲区的偏移。表内容来自 Unity 的类型树公共字符串。
_COMMON_STRINGS = {
    0: 'AABB', 5: 'AnimationClip', 19: 'AnimationCurve', 34: 'AnimationState', 49: 'Array', 55: 'Base',
    60: 'BitField', 69: 'bitset', 76: 'bool', 81: 'char', 86: 'ColorRGBA', 96: 'Component', 106: 'data',
    111: 'deque', 117: 'double', 124: 'dynamic_array', 138: 'FastPropertyName', 155: 'first', 161: 'float',
    167: 'Font', 172: 'GameObject', 183: 'Generic Mono', 196: 'GradientNEW', 208: 'GUID', 213: 'GUIStyle',
    222: 'int', 226: 'list', 231: 'long long', 241: 'map', 245: 'Matrix4x4f', 256: 'MdFour',
    263: 'MonoBehaviour', 277: 'MonoScript', 288: 'm_ByteSize', 299: 'm_Curve',
    307: 'm_EditorClassIdentifier', 331: 'm_EditorHideFlags', 349: 'm_Enabled', 359: 'm_ExtensionPtr',
    374: 'm_GameObject', 387: 'm_Index', 395: 'm_IsArray', 405: 'm_IsStatic', 416: 'm_MetaFlag',
    427: 'm_Name', 434: 'm_ObjectHideFlags', 452: 'm_PrefabInternal', 469: 'm_PrefabParentObject',
    490: 'm_Script', 499: 'm_StaticEditorFlags', 519: 'm_Type', 526: 'm_Version', 536: 'Object', 543: 'pair',
    548: 'PPtr<Component>', 564: 'PPtr<GameObject>', 581: 'PPtr<Material>', 596: 'PPtr<MonoBehaviour>',
    616: 'PPtr<MonoScript>', 633: 'PPtr<Object>', 646: 'PPtr<Prefab>', 659: 'PPtr<Sprite>',
    672: 'PPtr<TextAsset>', 688: 'PPtr<Texture>', 702: 'PPtr<Texture2D>', 718: 'PPtr<Transform>',
    734: 'Prefab', 741: 'Quaternionf', 753: 'Rectf', 759: 'RectInt', 767: 'RectOffset', 778: 'second',
    785: 'set', 789: 'short', 795: 'size', 800: 'SInt16', 807: 'SInt32', 814: 'SInt64', 821: 'SInt8',
    827: 'staticvector', 840: 'string', 847: 'TextAsset', 857: 'TextMesh', 866: 'Texture', 874: 'Texture2D',
    884: 'Transform', 894: 'TypelessData', 907: 'UInt16', 914: 'UInt32', 921: 'UInt64', 928: 'UInt8',
    934: 'unsigned int', 947: 'unsigned long long', 966: 'unsigned short', 981: 'vector', 988: 'Vector2f',
    997: 'Vector3f', 1006: 'Vector4f', 1015: 'm_ScriptingClassIdentifier', 1042: 'Gradient', 1051: 'Type*',
    1057: 'int2_storage', 1070: 'int3_storage', 1083: 'BoundsInt', 1093: 'm_CorrespondingSourceObject',
    1121: 'm_PrefabInstance', 1138: 'm_PrefabAsset', 1152: 'FileSize', 1161: 'Hash128',
    1169: 'RenderingLayerMask', 1188: 'fixed_array', 1200: 'EntityId', 1209: 'LoadableObjectId',
    1226: 'LoadableSceneId',
}


def _read_type_tree_blob(r, version):
    """读取内嵌类型树（序列化文件 v12+ 的节点表 + 字符串缓冲区）。"""
    node_count = r.i32()
    strbuf_size = r.i32()
    rec_size = 32 if version >= 19 else 24
    raw = r.take(node_count * rec_size)
    buf = r.take(strbuf_size)

    def name_at(off):
        if off & 0x80000000:
            return _COMMON_STRINGS.get(off & 0x7FFFFFFF, str(off & 0x7FFFFFFF))
        end = buf.find(b'\x00', off)
        if end < 0:
            end = len(buf)
        return bytes(buf[off:end]).decode('utf-8', 'replace')

    nodes = []
    for i in range(node_count):
        base = i * rec_size
        # 节点记录：version(h) level(B) type_flags(B) type_off(I) name_off(I)
        #           byte_size(i) index(i) meta_flag(i) [ref_type_hash(Q) if v>=19]
        _ver, level, _flags, type_off, name_off, size, _idx, meta = struct.unpack_from(
            r.e + 'hBBIIiii', raw, base)
        nodes.append((level, TypeNode(name_at(type_off), name_at(name_off), size, meta & 0xFFFFFFFF, [])))

    root = TypeNode('', '', 0, 0, [])
    stack = []
    parent = root
    parent_level = -1
    prev_level = -1
    prev_node = root
    for level, node in nodes:
        if level > prev_level:
            stack.append((parent, parent_level))
            parent = prev_node
            parent_level = prev_level
        elif level < prev_level:
            while stack and level <= parent_level:
                parent, parent_level = stack.pop()
        parent.kids.append(node)
        prev_node = node
        prev_level = level
    return root.kids[0] if root.kids else None


_PRIM_FMT = {
    'SInt8': 'b', 'UInt8': 'B', 'char': 'B',
    'short': 'h', 'SInt16': 'h', 'unsigned short': 'H', 'UInt16': 'H',
    'int': 'i', 'SInt32': 'i', 'unsigned int': 'I', 'UInt32': 'I', 'Type*': 'I',
    'long long': 'q', 'SInt64': 'q', 'unsigned long long': 'Q', 'UInt64': 'Q', 'FileSize': 'Q',
    'float': 'f', 'double': 'd', 'bool': '?',
}
_ALIGN_FLAG = 0x4000


def _read_leaf(node, r):
    t = node.t
    fmt = _PRIM_FMT.get(t)
    if fmt:
        return r.unpack(fmt)
    if t == 'string':
        return r.aligned_string()
    return _read_value(node, r)


def _read_seq(sub, r, size):
    t = sub.t
    align = (sub.meta & _ALIGN_FLAG) != 0
    fmt = _PRIM_FMT.get(t)
    if fmt:
        v = r.unpack_many(fmt, size)
    elif t == 'string':
        v = [r.aligned_string() for _ in range(size)]
    elif t == 'TypelessData':
        v = [r.take(r.i32()) for _ in range(size)]
    elif t == 'pair':
        a, b = sub.kids
        v = [(_read_leaf(a, r), _read_leaf(b, r)) for _ in range(size)]
    elif sub.kids and sub.kids[0].t == 'Array':
        inner = sub.kids[0].kids[1]
        v = []
        for _ in range(size):
            n = r.i32()
            v.append(_read_seq(inner, r, n))
    else:
        v = []
        for _ in range(size):
            d = {}
            for ch in sub.kids:
                d[ch.n] = _read_value(ch, r)
            v.append(d)
    if align:
        r.align(4)
    return v


def _read_value(node, r):
    t = node.t
    align = (node.meta & _ALIGN_FLAG) != 0
    if t == 'string':
        v = r.aligned_string()
    elif t == 'TypelessData':
        v = r.take(r.i32())
    elif t == 'pair':
        v = (_read_leaf(node.kids[0], r), _read_leaf(node.kids[1], r))
    elif node.kids and node.kids[0].t == 'Array':
        arr = node.kids[0]
        if arr.meta & _ALIGN_FLAG:
            align = True
        size = r.i32()
        if size < 0:
            raise ValueError('类型树数组长度为负')
        v = _read_seq(arr.kids[1], r, size)
    else:
        fmt = _PRIM_FMT.get(t)
        if fmt:
            v = r.unpack(fmt)
        else:
            d = {}
            for ch in node.kids:
                d[ch.n] = _read_value(ch, r)
            v = d
    if align:
        r.align(4)
    return v


class SerializedFile:
    pass


def read_serialized_file(data):
    # 文件头（大小/版本/数据偏移）固定大端，之后按字节序标记切换
    r = BinReader(data, '>')
    meta_size, file_size, version, data_offset = (r.u32(), r.u32(), r.u32(), r.u32())
    if version > 22:
        raise ValueError('暂不支持序列化文件版本 %d' % version)
    endian_big = r.bool()
    r.skip(3)
    r.e = '>' if endian_big else '<'
    sf = SerializedFile()
    sf.version = version
    sf.endian = r.e
    sf.data_offset = data_offset
    sf.unity_version = r.cstr()
    sf.target_platform = r.i32()
    enable_type_tree = r.bool()
    types = []
    for _ in range(r.i32()):
        class_id = r.i32()
        if version >= 16:
            r.bool()             # is_stripped_type
        if version >= 17:
            r.i16()              # script_type_index
        if class_id == 114 and version >= 16:
            r.take(16)           # script_id
        r.take(16)               # old_type_hash
        node = _read_type_tree_blob(r, version) if enable_type_tree else None
        types.append((class_id, node))
    objects = []
    big_id = version < 14
    for _ in range(r.i32()):
        if big_id:
            path_id = r.i32()
        else:
            r.align(4)
            path_id = r.i64()
        if version >= 22:
            byte_start = r.i64()
        else:
            byte_start = r.u32()
        byte_size = r.u32()
        type_id = r.i32()
        if version < 16:
            r.u16()              # class_id
        if version < 11:
            r.u16()              # is_destroyed
        if 11 <= version < 17:
            r.i16()              # script_type_index
        if version in (15, 16):
            r.u8()
        objects.append((path_id, byte_start + data_offset, byte_size, type_id))
    for _ in range(r.i32()):     # script types
        r.i32()
        if version >= 14:
            r.align(4)
            r.i64()
        else:
            r.i32()
    for _ in range(r.i32()):     # externals
        if version >= 6:
            r.cstr()
        if version >= 5:
            r.take(16)
            r.i32()
        r.cstr()
    if version >= 5:
        r.cstr()                 # userInformation
    sf.types = types
    sf.objects = objects
    return sf


# ---------------------------------------------------------------------------
# 网格解压（与 Unity 2018.1 的 CompressedMesh 位打包格式对应）
# ---------------------------------------------------------------------------
def _unpack_ints(pv, start=0, count=None):
    bits = int(pv.get('m_BitSize') or 0)
    if count is None:
        count = int(pv.get('m_NumItems') or 0)
    if count <= 0:
        return []
    data = pv.get('m_Data') or b''
    if not isinstance(data, (bytes, bytearray, memoryview)):
        data = bytes(data)
    if bits <= 0:
        return [0] * count
    bit = start * bits
    byte_pos = bit >> 3
    shift = bit & 7
    mask = (1 << bits) - 1
    # 字节对齐的常见位宽直接按整数数组展开
    if shift == 0 and bits in (8, 16, 32):
        width = bits // 8
        need = byte_pos + count * width
        if need > len(data):
            raise ValueError('压缩网格数据不足')
        if bits == 8:
            return list(data[byte_pos:need])
        code = 'H' if bits == 16 else 'I'
        return list(struct.unpack_from('<%d%s' % (count, code), data, byte_pos))
    out = [0] * count
    n = len(data)
    acc = 0
    avail = 0
    pos = byte_pos
    if shift:
        acc = data[pos] >> shift
        avail = 8 - shift
        pos += 1
    for i in range(count):
        while avail < bits:
            if pos >= n:
                raise ValueError('压缩网格数据不足')
            acc |= data[pos] << avail
            pos += 1
            avail += 8
        out[i] = acc & mask
        acc >>= bits
        avail -= bits
    return out


def _unpack_floats(pv, start=0, count=None):
    bits = int(pv.get('m_BitSize') or 0)
    if count is None:
        count = int(pv.get('m_NumItems') or 0)
    start_v = float(pv.get('m_Start', 0.0))
    if bits == 0:
        return [start_v] * count
    ints = _unpack_ints(pv, start, count)
    scale = float(pv.get('m_Range', 0.0)) / ((1 << bits) - 1)
    return [v * scale + start_v for v in ints]


def _cm_field(cm, key):
    v = cm.get(key)
    return v if isinstance(v, dict) else {}


def decompress_mesh(tree):
    """把 Mesh 对象（压缩网格）解成顶点/法线/颜色/UV/子网格。"""
    cm = tree.get('m_CompressedMesh') or {}
    verts_pv = _cm_field(cm, 'm_Vertices')
    nv = int(verts_pv.get('m_NumItems') or 0) // 3
    if nv <= 0:
        return None
    verts = _unpack_floats(verts_pv)
    if len(verts) < nv * 3:
        raise ValueError('网格顶点数据不足')
    uv0 = []
    uv1 = []
    uv_pv = _cm_field(cm, 'm_UV')
    if int(uv_pv.get('m_NumItems') or 0) > 0:
        uv_info = int(cm.get('m_UVInfo') or 0)
        if uv_info:
            off = 0
            sets = {}
            for ch in range(8):
                bits = (uv_info >> (ch * 4)) & 0xF
                if bits & 4:
                    dim = 1 + (bits & 3)
                    sets[ch] = (dim, _unpack_floats(uv_pv, off, nv * dim))
                    off += nv * dim

            def _uv_pair(entry):
                if not entry:
                    return []
                dim, vals = entry
                if dim == 2:
                    return vals
                res = [0.0] * (nv * 2)
                for k in range(min(2, dim)):
                    res[k::2] = vals[k::dim]
                return res

            uv0 = _uv_pair(sets.get(0))
            uv1 = _uv_pair(sets.get(1))
        else:
            uv0 = _unpack_floats(uv_pv, 0, nv * 2)
            if int(uv_pv.get('m_NumItems') or 0) >= nv * 4:
                uv1 = _unpack_floats(uv_pv, nv * 2, nv * 2)

    norms = []
    nrm_pv = _cm_field(cm, 'm_Normals')
    if int(nrm_pv.get('m_NumItems') or 0) > 0:
        packed = _unpack_floats(nrm_pv)
        signs = _unpack_ints(_cm_field(cm, 'm_NormalSigns'))
        norms = [0.0] * (nv * 3)
        cnt = min(nv, len(packed) // 2)
        for i in range(cnt):
            x = packed[i * 2]
            y = packed[i * 2 + 1]
            zsqr = 1.0 - x * x - y * y
            if zsqr >= 0.0:
                z = math.sqrt(zsqr)
            else:
                z = 0.0
                ln = math.sqrt(x * x + y * y)
                if ln > 1e-5:
                    x /= ln
                    y /= ln
            if i < len(signs) and signs[i] == 0:
                z = -z
            norms[i * 3] = x
            norms[i * 3 + 1] = y
            norms[i * 3 + 2] = z

    cols = []
    fc = _cm_field(cm, 'm_FloatColors')
    if int(fc.get('m_NumItems') or 0) > 0:
        cols = _unpack_floats(fc)
    color_pv = _cm_field(cm, 'm_Colors')
    if int(color_pv.get('m_NumItems') or 0) > 0:
        cols = []
        for rgba in _unpack_ints(color_pv):
            cols.extend((((rgba >> 24) & 0xFF) / 255.0, ((rgba >> 16) & 0xFF) / 255.0,
                         ((rgba >> 8) & 0xFF) / 255.0, (rgba & 0xFF) / 255.0))

    tpv = _cm_field(cm, 'm_Triangles')
    if int(tpv.get('m_NumItems') or 0) > 0:
        index_buffer = _unpack_ints(tpv)
    else:
        raw_ib = tree.get('m_IndexBuffer') or b''
        use16 = tree.get('m_Use16BitIndices')
        if use16 is None:
            use16 = int(tree.get('m_IndexFormat') or 0) == 0
        width = 2 if use16 else 4
        code = 'H' if use16 else 'I'
        count = len(raw_ib) // width
        index_buffer = list(struct.unpack_from('<%d%s' % (count, code), raw_ib, 0)) if count else []

    use16 = tree.get('m_Use16BitIndices')
    if use16 is None:
        use16 = int(tree.get('m_IndexFormat') or 0) == 0
    step = 2 if use16 else 4
    subs = []
    for sm in tree.get('m_SubMeshes') or []:
        topo = int(sm.get('topology', 0))
        first = int(sm.get('firstByte', 0)) // step
        count = int(sm.get('indexCount', 0))
        idx = index_buffer[first:first + count]
        if idx:
            subs.append((topo, idx))
    if not subs:
        return None

    bounds = []
    aabb = tree.get('m_LocalAABB') or {}
    c = aabb.get('m_Center') or {}
    e = aabb.get('m_Extent') or {}
    if c and e:
        bounds = [c.get('x', 0.0), c.get('y', 0.0), c.get('z', 0.0),
                  e.get('x', 0.0), e.get('y', 0.0), e.get('z', 0.0)]
    # 导出器按每个顶点 4 个浮点读取 uv0（u0, v0, u1, v1），这里直接交错排好
    uv_out = [0.0] * (nv * 4)
    if uv0:
        uv_out[0::4] = uv0[0::2]
        uv_out[1::4] = uv0[1::2]
    if uv1:
        uv_out[2::4] = uv1[0::2]
        uv_out[3::4] = uv1[1::2]
    return dict(name=tree.get('m_Name', ''), verts=verts, norms=norms, cols=cols,
                uvs=[uv_out, uv1, [], []], subs=subs, bounds=bounds)


def _expand_hair_ribbon(mesh, width_m=0.00045):
    """把头发丝带网格从「左右顶点同位置」展开成有宽度、非退化的丝带。

    独立包里的头发网格每两个顶点是同一根发丝横截面的左右两边（位置相同、
    uv.x 为 ±0.1），三角形因此全是零面积；原版着色器在顶点阶段按发丝切线
    撑开宽度。这里离线完成同样的事：沿发丝切线叉乘径向得到横向方向，把左右
    顶点各外移半个发丝宽度，随后重新计算平滑法线。
    """
    verts = mesh['verts']
    uv = mesh['uvs'][0]
    nv = len(verts) // 3
    ns = nv // 2
    if ns < 2 or len(uv) < nv * 4:
        return
    # 采样点按 uv.v 递增排列，uv.v 回落处即下一根发丝开始
    vs = [uv[(k * 2) * 4 + 1] for k in range(ns)]
    starts = [0]
    for k in range(1, ns):
        if vs[k] < vs[k - 1] - 1e-4:
            starts.append(k)
    starts.append(ns)
    # 发根均值当作头部中心，用径向判断丝带朝外
    cx = cy = cz = 0.0
    roots = [starts[i] for i in range(len(starts) - 1)]
    for k in roots:
        o = k * 6
        cx += verts[o]
        cy += verts[o + 1]
        cz += verts[o + 2]
    n = len(roots) or 1
    cx /= n
    cy /= n
    cz /= n
    half = width_m * 0.5
    out = list(verts)
    for si in range(len(starts) - 1):
        a = starts[si]
        b = starts[si + 1]
        m = b - a
        if m < 2:
            continue
        for k in range(a, b):
            o = k * 6
            px, py, pz = verts[o], verts[o + 1], verts[o + 2]
            ka = k - 1 if k > a else k
            kb = k + 1 if k + 1 < b else k
            tx = verts[kb * 6] - verts[ka * 6]
            ty = verts[kb * 6 + 1] - verts[ka * 6 + 1]
            tz = verts[kb * 6 + 2] - verts[ka * 6 + 2]
            tl = (tx * tx + ty * ty + tz * tz) ** 0.5
            nx, ny, nz = px - cx, py - cy, pz - cz
            sx = ty * nz - tz * ny
            sy = tz * nx - tx * nz
            sz = tx * ny - ty * nx
            sl = (sx * sx + sy * sy + sz * sz) ** 0.5
            if sl < 1e-9 or tl < 1e-12:
                # 切线与径向几乎平行：退化为水平横向
                sx, sy, sz = ty, -tx, 0.0
                sl = (sx * sx + sy * sy + sz * sz) ** 0.5
                if sl < 1e-9:
                    sx, sy, sz, sl = 1.0, 0.0, 0.0, 1.0
            ox = sx / sl * half
            oy = sy / sl * half
            oz = sz / sl * half
            out[o] = px - ox
            out[o + 1] = py - oy
            out[o + 2] = pz - oz
            out[o + 3] = px + ox
            out[o + 4] = py + oy
            out[o + 5] = pz + oz
    mesh['verts'] = out


def _smooth_normals(verts, subs, nv):
    """头发飘带等没有法线的网格：按三角面面积加权求顶点法线。"""
    nx = [0.0] * nv
    ny = [0.0] * nv
    nz = [0.0] * nv
    v = verts
    for topo, idx in subs:
        if topo != 0:
            continue
        for t in range(0, len(idx) - 2, 3):
            a = idx[t]
            b = idx[t + 1]
            c = idx[t + 2]
            if a >= nv or b >= nv or c >= nv:
                continue
            a3 = a * 3
            b3 = b * 3
            c3 = c * 3
            ux = v[b3] - v[a3]
            uy = v[b3 + 1] - v[a3 + 1]
            uz = v[b3 + 2] - v[a3 + 2]
            wx = v[c3] - v[a3]
            wy = v[c3 + 1] - v[a3 + 1]
            wz = v[c3 + 2] - v[a3 + 2]
            cx = uy * wz - uz * wy
            cy = uz * wx - ux * wz
            cz = ux * wy - uy * wx
            nx[a] += cx
            ny[a] += cy
            nz[a] += cz
            nx[b] += cx
            ny[b] += cy
            nz[b] += cz
            nx[c] += cx
            ny[c] += cy
            nz[c] += cz
    out = [0.0] * (nv * 3)
    for i in range(nv):
        x = nx[i]
        y = ny[i]
        z = nz[i]
        ln = math.sqrt(x * x + y * y + z * z)
        if ln > 1e-12:
            out[i * 3] = x / ln
            out[i * 3 + 1] = y / ln
            out[i * 3 + 2] = z / ln
        else:
            out[i * 3 + 1] = 1.0
    return out


# ---------------------------------------------------------------------------
# 资源包 → 快照
# ---------------------------------------------------------------------------
def _identity_matrix():
    return [1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0]


def _trs_matrix(tr):
    p = tr['m_LocalPosition']
    q = tr['m_LocalRotation']
    s = tr['m_LocalScale']
    x, y, z, w = q['x'], q['y'], q['z'], q['w']
    sx, sy, sz = s['x'], s['y'], s['z']
    r00 = 1 - 2 * (y * y + z * z)
    r01 = 2 * (x * y - z * w)
    r02 = 2 * (x * z + y * w)
    r10 = 2 * (x * y + z * w)
    r11 = 1 - 2 * (x * x + z * z)
    r12 = 2 * (y * z - x * w)
    r20 = 2 * (x * z - y * w)
    r21 = 2 * (y * z + x * w)
    r22 = 1 - 2 * (x * x + y * y)
    return [r00 * sx, r10 * sx, r20 * sx, 0.0,
            r01 * sy, r11 * sy, r21 * sy, 0.0,
            r02 * sz, r12 * sz, r22 * sz, 0.0,
            p['x'], p['y'], p['z'], 1.0]


def _mat_mul(a, b):
    out = [0.0] * 16
    for col in range(4):
        for row in range(4):
            s = 0.0
            for k in range(4):
                s += a[k * 4 + row] * b[col * 4 + k]
            out[col * 4 + row] = s
    return out


def _is_identity(m):
    ident = _identity_matrix()
    return all(abs(m[i] - ident[i]) < 1e-7 for i in range(16))


def _ptr(p):
    if isinstance(p, dict):
        return int(p.get('m_PathID') or 0)
    return 0


_LEGACY_SHADER_NAMES = {
    'P2C/VaMSubsurfaceOpaque': 'Custom/Subsurface/GlossNMCullComputeBuff',
    'P2C/VaMSubsurfaceCTF': 'Custom/Subsurface/GlossNMTessMappedFixedComputeBuff',
    'P2C/VaMSubsurfaceTransparent': 'Custom/Subsurface/TransparentGlossNMNoCullSeparateAlphaComputeBuff',
    'P2C/VaMHairScalp': 'Custom/Hair/MainSeparateAlphaLayerScalpComputeBuff',
    'P2C/VaMHairOptRibbon': 'GPUTools/MeshedVR/HairOpt',
}
_ALPHA_FMT = (29, 12, 4, 5, 14, 1)
_TRANSPARENT_SHADER = 'Custom/Subsurface/TransparentGlossNMNoCullSeparateAlphaComputeBuff'


def _legacy_shader_name(name):
    """把单文件包的 P2C/ 着色器名映射为旧快照里的名字（材质规划按旧名识别）。"""
    if name in _LEGACY_SHADER_NAMES:
        return _LEGACY_SHADER_NAMES[name]
    if name.startswith('P2C/'):
        return 'Custom/Subsurface/' + name[4:]
    return name


def _normalize_bundle_material(raw_shader, floats, textures, tex_index, texture_names, textures_all,
                               gloss_virtual):
    """单文件包材质 → 旧快照材质字段（贴图槽 + 着色器名）。

    新格式把高光色与光泽合在 _SpecGlossTex(RGB=高光色, A=光泽)，透明度直接
    放在 _MainTex 的 alpha 里，也没有单独的 _AlphaTex。旧材质规划按
    _SpecTex/_GlossTex/_AlphaTex 取值，这里补出对应槽位（光泽用虚贴图把
    SpecGloss 的 alpha 均值作为灰度值）。
    """
    shader = raw_shader
    texs = list(textures)
    by_prop = {p: (i, s, o) for p, i, s, o in texs}

    def add_alias(prop, src):
        if prop not in by_prop and src in by_prop:
            i, s, o = by_prop[src]
            texs.append((prop, i, s, o))
            by_prop[prop] = (i, s, o)

    main_idx = -1
    for p in ('_MainTex', '_ColorTex', '_DecalTex'):
        if p in by_prop:
            main_idx = by_prop[p][0]
            break
    main_has_alpha = main_idx >= 0 and textures_all[main_idx].get('fmt') in _ALPHA_FMT
    if raw_shader == 'P2C/VaMSubsurfaceCTF':
        if main_has_alpha:
            shader = _TRANSPARENT_SHADER
            add_alias('_AlphaTex', '_MainTex')
        else:
            shader = _legacy_shader_name(raw_shader)
    else:
        shader = _legacy_shader_name(raw_shader)
    if raw_shader in ('P2C/VaMSubsurfaceTransparent', 'P2C/VaMHairScalp'):
        add_alias('_AlphaTex', '_MainTex')
    if shader == 'Custom/Subsurface/GlossNMCullComputeBuff' and floats.get('_Cull', 2) == 0:
        shader = 'Custom/Subsurface/GlossNMNoCullComputeBuff'
    if '_SpecGlossTex' in by_prop:
        add_alias('_SpecTex', '_SpecGlossTex')
        if '_GlossTex' not in by_prop:
            src = by_prop['_SpecGlossTex'][0]
            vi = gloss_virtual.get(src)
            if vi is None:
                vi = len(textures_all)
                textures_all.append({
                    'name': textures_all[src]['name'] + '#gloss', 'w': 0, 'h': 0,
                    'fmt': 0, 'mips': 1, 'data': b'', 'gloss_src': src,
                })
                texture_names.append(textures_all[vi]['name'])
                gloss_virtual[src] = vi
            s, o = by_prop['_SpecGlossTex'][1], by_prop['_SpecGlossTex'][2]
            texs.append(('_GlossTex', vi, s, o))
            by_prop['_GlossTex'] = (vi, s, o)
    return shader, texs


def _extract_props(tree, tex_index, texture_names):
    sp = tree.get('m_SavedProperties') or {}
    floats = {}
    for k, v in sp.get('m_Floats') or []:
        floats[k] = float(v)
    vectors = {}
    for k, v in sp.get('m_Colors') or []:
        vectors[k] = (float(v['r']), float(v['g']), float(v['b']), float(v['a']))
    textures = []
    names = {}
    for prop, env in sp.get('m_TexEnvs') or []:
        tp = env.get('m_Texture') or {}
        pid = _ptr(tp)
        if int(tp.get('m_FileID') or 0) != 0 or pid not in tex_index:
            continue
        ti = tex_index[pid]
        sc = env.get('m_Scale') or {}
        of = env.get('m_Offset') or {}
        textures.append((prop, ti, (float(sc.get('x', 1.0)), float(sc.get('y', 1.0)), 1.0),
                         (float(of.get('x', 0.0)), float(of.get('y', 0.0)), 0.0)))
        names[prop] = texture_names[ti]
    return floats, vectors, textures, names


def load_standalone_bundle(path, log=None, hair_width_mm=0.45):
    """解析单文件 .assetbundle → (snapshot, textures, info)。"""
    log = log or (lambda s: None)
    t0 = time.time()
    with open(path, 'rb') as f:
        raw = f.read()
    nodes, engine = read_unityfs(raw)
    log('资源包节点: %s' % ', '.join('%s(%d)' % (os.path.basename(k), len(v)) for k, v in nodes.items()))
    cab_key = None
    for k in nodes:
        if not k.lower().endswith('.ress'):
            cab_key = k
            break
    if cab_key is None:
        raise ValueError('资源包里没有序列化文件节点')
    res_nodes = {os.path.basename(k): v for k, v in nodes.items()}
    sf = read_serialized_file(nodes[cab_key])
    log('序列化文件 v%d, Unity %s, 对象 %d' % (sf.version, sf.unity_version, len(sf.objects)))

    # 逐个对象按内嵌类型树读取
    shaders = {}
    objects = {}     # path_id -> (class_name, tree)
    cab_data = nodes[cab_key]
    for path_id, byte_start, byte_size, type_id in sf.objects:
        class_id, node = sf.types[type_id]
        if node is None:
            continue
        r = BinReader(cab_data[byte_start:byte_start + byte_size], sf.endian)
        try:
            tree = _read_value(node, r)
        except Exception as e:
            log('对象 %d (%s) 解析失败: %s' % (path_id, node.t, e))
            continue
        cls = node.t
        objects[path_id] = (cls, tree)
        if cls == 'Shader':
            pf = tree.get('m_ParsedForm') or {}
            shaders[path_id] = pf.get('m_Name') or tree.get('m_Name') or ''

    # 贴图
    tex_list = []
    for pid, (cls, tree) in objects.items():
        if cls != 'Texture2D':
            continue
        stream = tree.get('m_StreamData') or {}
        data = b''
        if stream.get('size'):
            res_name = os.path.basename(str(stream.get('path', '')))
            res = res_nodes.get(res_name)
            if res is None:
                res = next((v for k, v in res_nodes.items() if k.lower().endswith('.ress')), b'')
            off = int(stream.get('offset') or 0)
            size = int(stream.get('size') or 0)
            data = res[off:off + size]
        else:
            data = tree.get('image data') or tree.get('m_ImageData') or b''
        tex_list.append((str(tree.get('m_Name', '')), pid, {
            'name': str(tree.get('m_Name', '')),
            'w': int(tree.get('m_Width') or 0),
            'h': int(tree.get('m_Height') or 0),
            'fmt': int(tree.get('m_TextureFormat') or 0),
            'mips': int(tree.get('m_MipCount') or 1),
            'data': bytes(data),
        }))
    tex_list.sort(key=lambda x: (x[0], x[1]))
    textures = [x[2] for x in tex_list]
    tex_index = {pid: i for i, (_, pid, _) in enumerate(tex_list)}
    texture_names = [t['name'] for t in textures]

    # 材质
    mat_rows = []
    gloss_virtual = {}
    for pid, (cls, tree) in objects.items():
        if cls != 'Material':
            continue
        raw_sh = shaders.get(_ptr(tree.get('m_Shader')), '')
        floats, vectors, raw_texs, names = _extract_props(tree, tex_index, texture_names)
        sh, texs = _normalize_bundle_material(raw_sh, floats, raw_texs, tex_index, texture_names,
                                              textures, gloss_virtual)
        for prop, ti, sc, of in texs:
            names[prop] = textures[ti]['name']
        mat_rows.append((str(tree.get('m_Name', '')), pid, {
            'name': str(tree.get('m_Name', '')),
            'shader': sh,
            'renderQueue': int(tree.get('m_CustomRenderQueue') or 0),
            'keywords': tree.get('m_ShaderKeywords') or '',
            'floats': floats,
            'vectors': vectors,
            'textures': texs,
            'texture_names': names,
            # 独立包丢失了原版语义材质名，这里直接标记平滑细分与 UI 分组
            'smooth': not ('HairOpt' in sh or 'HairRibbon' in sh),
            'group': ('头发' if ('HairOpt' in sh or 'HairRibbon' in sh or 'Scalp' in sh) else
                      '皮肤' if any('BodyAtlas' in (names.get(e[0]) or '') for e in texs) else '其他'),
        }))
    mat_rows.sort(key=lambda x: (x[0], x[1]))
    materials = [x[2] for x in mat_rows]
    mat_index = {pid: i for i, (_, pid, _) in enumerate(mat_rows)}

    # 场景层级
    gos = {pid: tree for pid, (cls, tree) in objects.items() if cls == 'GameObject'}
    transforms = {pid: tree for pid, (cls, tree) in objects.items() if cls == 'Transform'}
    tr_by_go = {}
    for tid, tr in transforms.items():
        gid = _ptr(tr.get('m_GameObject'))
        tr_by_go[gid] = (tid, tr)
    world = {}

    def world_of(gid):
        if gid in world:
            return world[gid]
        tr_id, tr = tr_by_go.get(gid, (0, None))
        if tr is None:
            world[gid] = _identity_matrix()
            return world[gid]
        local = _trs_matrix(tr)
        father = _ptr(tr.get('m_Father'))
        parent_go = _ptr(transforms[father].get('m_GameObject')) if father in transforms else 0
        if parent_go and parent_go in tr_by_go:
            pm = world_of(parent_go)
            m = _mat_mul(pm, local)
        else:
            m = local
        world[gid] = m
        return m

    mesh_rows = []       # snapshot meshes
    mesh_cache = {}      # mesh path_id -> snapshot mesh index
    mesh_cols = {}       # snapshot mesh index -> colors
    draws = []
    hair_sum = [0.0, 0.0, 0.0]
    hair_cnt = 0
    comp_by_go = {}
    for gid, go in gos.items():
        comp_by_go[gid] = [_ptr(c.get('component')) for c in (go.get('m_Component') or [])]

    ordered_gos = sorted(gos.items(), key=lambda kv: (str(kv[1].get('m_Name', '')), kv[0]))
    for gid, go in ordered_gos:
        comps = comp_by_go.get(gid, [])
        renderer = None
        mesh_pid = 0
        for cid in comps:
            item = objects.get(cid)
            if not item:
                continue
            if item[0] == 'MeshRenderer':
                renderer = item[1]
            elif item[0] == 'MeshFilter':
                mesh_pid = _ptr(item[1].get('m_Mesh'))
        if renderer is None or not mesh_pid:
            continue
        mat_pids = [_ptr(m) for m in (renderer.get('m_Materials') or [])]
        if not mat_pids:
            continue
        if mesh_pid not in mesh_cache:
            item = objects.get(mesh_pid)
            if not item or item[0] != 'Mesh':
                continue
            mesh = decompress_mesh(item[1])
            if mesh is None:
                continue
            if any('HairOpt' in materials[mat_index[p]]['shader']
                   for p in mat_pids if p in mat_index):
                _expand_hair_ribbon(mesh, hair_width_mm / 1000.0)
            nv = len(mesh['verts']) // 3
            if len(mesh['norms']) < nv * 3:
                mesh['norms'] = _smooth_normals(mesh['verts'], mesh['subs'], nv)
            mesh_cache[mesh_pid] = len(mesh_rows)
            mesh_rows.append(mesh)
            mesh_cols[mesh_cache[mesh_pid]] = mesh.get('cols') or []
        mi_mesh = mesh_cache[mesh_pid]
        matrix = world_of(gid)
        if _is_identity(matrix):
            matrix = _identity_matrix()
        go_name = str(go.get('m_Name', ''))
        for sub, mat_pid in enumerate(mat_pids):
            mi = mat_index.get(mat_pid)
            if mi is None:
                continue
            draws.append({
                'mesh': mi_mesh, 'mat': mi, 'matrix': matrix, 'sub': sub, 'layer': 0,
                'cast': True, 'receive': True, 'buffered': False, 'rigidBone': -1,
                'name': go_name,
            })
            sh = materials[mi].get('shader', '')
            if 'HairOpt' in sh or 'HairRibbon' in sh:
                cols = mesh_cols.get(mi_mesh) or []
                n = len(cols) // 4
                if n > 0:
                    for k in range(n):
                        # 头发顶点色按 sRGB 存储，取线性值供头皮色调使用
                        for j in range(3):
                            c = max(0.0, min(1.0, cols[k * 4 + j]))
                            hair_sum[j] += c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
                    hair_cnt += n
    draws.sort(key=lambda d: (d['name'], d['sub']))
    log('模型: 网格 %d, 材质 %d, 贴图 %d, 绘制 %d (%.1fs)' % (
        len(mesh_rows), len(materials), len(textures), len(draws), time.time() - t0))

    snap = {
        'format': 'UnityFS-P2C',
        'anchorPos': (0.0, 0.0, 0.0),
        'anchorRot': (0.0, 0.0, 0.0, 1.0),
        'rigId': '',
        'rigSource': engine,
        'bones': [],
        'meshes': mesh_rows,
        'materials': materials,
        'geometry': [],
        'draws': draws,
        'hair': [],
    }
    if hair_cnt > 0:
        snap['hairTint'] = [hair_sum[i] / hair_cnt for i in range(3)]
    info = dict(engine=engine, unity_version=sf.unity_version,
                objects=len(objects), draws=len(draws))
    return snap, textures, info


# ---------------------------------------------------------------------------
# 贴图存储（与 p2c_to_glb.GlbStore 相同接口，数据来自 Unity Texture2D）
# ---------------------------------------------------------------------------
def _bgra_to_rgba(rgba):
    """texture2ddecoder 输出 BGRA，转成内部使用的 RGBA 字节序。"""
    b = bytearray(rgba)
    b[0::4], b[2::4] = b[2::4], b[0::4]
    return bytes(b)


class BundleTextureStore(glbmod.GlbStore):
    def __init__(self, textures, flip, max_tex=0, keep_tex=None):
        super().__init__('', flip, max_tex, keep_tex)
        self.textures = textures
        self._decoded = {}
        self._t2d = _load_texture_decoder()

    def _decode(self, idx):
        if idx in self._decoded:
            return self._decoded[idx]
        res = None
        try:
            t = self.textures[idx]
            if 'gloss_src' in t:
                raise ValueError('virtual texture')
            w, h, fmt, data = t['w'], t['h'], t['fmt'], t['data']
            n = w * h
            t2d = self._t2d
            if fmt in (28, 29):
                # DXT1Crunched / DXT5Crunched：先解 Crunch 得到 BC 块数据再解码
                if t2d is None:
                    raise ValueError('缺少纹理解码库（vendor/texture2ddecoder）')
                block = t2d.unpack_unity_crunch(data)
                rgba = (t2d.decode_bc1(block, w, h) if fmt == 28
                        else t2d.decode_bc3(block, w, h))
                rgba = _bgra_to_rgba(rgba)
            elif fmt in (10, 12):
                if t2d is not None:
                    block = data[:n // 2] if fmt == 10 else data[:n]
                    rgba = (t2d.decode_bc1(block, w, h) if fmt == 10
                            else t2d.decode_bc3(block, w, h))
                    rgba = _bgra_to_rgba(rgba)
                else:
                    rgba = glbmod.decode_dxt(data[:n // 2] if fmt == 10 else data[:n],
                                             w, h, fmt == 10)
            elif fmt == 4:      # RGBA32
                rgba = bytes(data[:n * 4])
                if len(rgba) < n * 4:
                    raise ValueError('RGBA32 数据不足')
            elif fmt == 3:      # RGB24
                s3 = data[:n * 3]
                if len(s3) < n * 3:
                    raise ValueError('RGB24 数据不足')
                b = bytearray(n * 4)
                b[0::4] = s3[0::3]
                b[1::4] = s3[1::3]
                b[2::4] = s3[2::3]
                b[3::4] = b'\xff' * n
                rgba = bytes(b)
            elif fmt == 14:     # BGRA32
                b = bytearray(data[:n * 4])
                b[0::4], b[2::4] = b[2::4], b[0::4]
                rgba = bytes(b)
            elif fmt == 5:      # ARGB32
                src = data[:n * 4]
                out = bytearray(n * 4)
                out[0::4] = src[1::4]
                out[1::4] = src[2::4]
                out[2::4] = src[3::4]
                out[3::4] = src[0::4]
                rgba = bytes(out)
            elif fmt == 1:      # Alpha8
                a = data[:n]
                if len(a) < n:
                    raise ValueError('Alpha8 数据不足')
                b = bytearray(b'\xff' * (n * 4))
                b[3::4] = a
                rgba = bytes(b)
            else:
                raise ValueError('不支持的贴图格式 %d' % fmt)
            res = (w, h, rgba)
        except Exception as e:
            self.notes.append('texture %d (%s) skipped: %s' % (
                idx, self.textures[idx]['name'] if idx < len(self.textures) else '?', e))
        self._decoded[idx] = res
        return res

    def _load(self, idx):
        if idx in self.raw:
            return self.raw[idx]
        res = None
        dec = self._decode(idx)
        if dec is not None:
            try:
                w, h, rgba = dec
                if self.max_tex > 0 and idx not in self.keep_tex and (w > self.max_tex or h > self.max_tex):
                    ow, oh = w, h
                    rgba, w, h = glbmod.downscale_rgba(rgba, w, h, self.max_tex)
                    self.notes.append('texture %d resized %dx%d -> %dx%d' % (idx, ow, oh, w, h))
                res = dict(w=w, h=h, rgba=rgba, name=self.textures[idx]['name'], linear=False)
            except Exception as e:
                self.notes.append('texture %d skipped: %s' % (idx, e))
        self.raw[idx] = res
        return res

    def stats(self, idx):
        if idx is None or idx < 0:
            return None
        if idx in self._stats:
            return self._stats[idx]
        res = None
        if 0 <= idx < len(self.textures) and 'gloss_src' in self.textures[idx]:
            # SpecGloss 的 A 通道是光泽值，按旧 _GlossTex 的灰度口径返回
            dec = self._decode(self.textures[idx]['gloss_src'])
            if dec is not None:
                w, h, rgba = dec
                n = w * h
                if n > 0 and len(rgba) >= n * 4:
                    g = sum(rgba[3:n * 4:4]) / (n * 255.0)
                    res = (g, g, g, 1.0)
            self._stats[idx] = res
            return res
        dec = self._decode(idx)
        if dec is not None:
            w, h, rgba = dec
            n = w * h
            if n > 0 and len(rgba) >= n * 4:
                res = (sum(rgba[0:n * 4:4]) / (n * 255.0),
                       sum(rgba[1:n * 4:4]) / (n * 255.0),
                       sum(rgba[2:n * 4:4]) / (n * 255.0),
                       sum(rgba[3:n * 4:4]) / (n * 255.0))
        self._stats[idx] = res
        return res


# ---------------------------------------------------------------------------
# 转换入口
# ---------------------------------------------------------------------------
def convert_bundle(src_path, out_dir, name, mirror=True, tex_flip=True,
                   max_tex_size=0, smooth_edges=True, smooth_levels=1,
                   log=None, progress=None, hair_width_mm=0.45,
                   hair_density=10, hair_points=48,
                   hair_chains=48, hair_bones=12):
    t0 = time.time()
    log = log or (lambda s: None)
    log('读取资源包: %s' % src_path)
    snap, textures, info = load_standalone_bundle(src_path, log=log, hair_width_mm=hair_width_mm)
    store = BundleTextureStore(textures, tex_flip, max_tex_size)
    glb_name = name + '.glb'
    log('导出 GLB（PBR 材质）…')
    res = glbmod.export_glb(
        snap, None, os.path.join(out_dir, glb_name), name,
        mirror=mirror, tex_flip=tex_flip,
        hair_density=hair_density, hair_points=hair_points, hair_width_mm=hair_width_mm,
        smooth_edges=smooth_edges, smooth_levels=smooth_levels,
        max_tex_size=max_tex_size, log=log, progress=progress, store=store,
        hair_chains=hair_chains, hair_bones=hair_bones)
    res['snapshot'] = snap
    res['info'] = info
    res['elapsed'] = time.time() - t0
    return res


def write_report(out_dir, src_path, name, res):
    snap = res['snapshot']
    info = res['info']
    gc = res['counts']
    lines = []
    lines.append('source: %s' % src_path)
    lines.append('format: %s (%s), rig bones: %d' % (snap['format'], info.get('engine', ''), len(snap['bones'])))
    lines.append('meshes=%d materials=%d geometry=%d draws=%d hair=%d' % (
        len(snap['meshes']), len(snap['materials']), len(snap['geometry']), len(snap['draws']), len(snap['hair'])))
    lines.append('GLB: %s (%.1f MB) draws=%d verts=%d tris=%d hair_systems=%d hair_strands=%d hair_verts=%d hair_tris=%d images=%d materials=%d' % (
        name + '.glb', res['size'] / 1048576.0, gc['draws'], gc['verts'], gc['tris'], gc['hair_systems'],
        gc['hair_strands'], gc['hair_verts'], gc['hair_tris'], res['images'], res['materials']))
    for w in res['warnings']:
        lines.append('WARN(glb): ' + w)
    for n in res['notes']:
        lines.append('TEX(glb): ' + n)
    with open(os.path.join(out_dir, 'convert_report.txt'), 'w', encoding='utf-8', newline='\n') as f:
        f.write('\n'.join(lines) + '\n')


def run_cli_bundle(bundle_path, out_dir, name, progress_on, mirror=True, tex_flip=True,
                   max_tex_size=0, smooth_edges=True, smooth_levels=1, log=print,
                   hair_width_mm=0.45, hair_density=10, hair_points=48,
                   hair_chains=48, hair_bones=12):
    """p2c_to_obj.py 的单文件资源包分支入口，输出格式与旧流程一致。"""
    os.makedirs(out_dir, exist_ok=True)

    def emit(done, total, label):
        if progress_on:
            sys.stdout.write('PROGRESS\t%d\t%d\t%s\n' % (done, total, label))
            sys.stdout.flush()

    def prog(done, total, label):
        emit(done + 1, total + 1, label)

    emit(0, 2, '解析资源包')
    res = convert_bundle(bundle_path, out_dir, name, mirror=mirror, tex_flip=tex_flip,
                         max_tex_size=max_tex_size, smooth_edges=smooth_edges,
                         smooth_levels=smooth_levels, log=log, progress=prog,
                         hair_width_mm=hair_width_mm, hair_density=hair_density,
                         hair_points=hair_points, hair_chains=hair_chains,
                         hair_bones=hair_bones)
    write_report(out_dir, bundle_path, name, res)
    gc = res['counts']
    log('GLB: %s (%.1f MB) draws=%d verts=%d tris=%d images=%d materials=%d' % (
        name + '.glb', res['size'] / 1048576.0, gc['draws'], gc['verts'], gc['tris'],
        res['images'], res['materials']))
    log('输出目录: %s' % out_dir)
    log('完成: %s' % (name + '.glb'))
    for w in res['warnings'][:10]:
        log('WARN ' + w)
    for n in res['notes'][:10]:
        log('TEX(glb) ' + n)
    emit(2, 2, '完成')
    return 0
