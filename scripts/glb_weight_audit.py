# -*- coding: utf-8 -*-
"""Audit skin weights inside a ModelBrowser GLB (read-only).

Checks every skinned primitive:
  * four influences max (no JOINTS_1 / weight slots beyond 4)
  * per-vertex nonzero influence count, weight-sum error, zero-weight vertices
  * elbow weight hand-over profile (shoulder+collar -> forearm) along the
    forearm axis for both arms: band width, residual upper-arm weight in the
    mid/distal forearm, inner/outer side shift and steepest per-cm step.

Usage: python glb_weight_audit.py <model.glb> [--json out.json]
"""
import sys, os, json, struct, mmap

CT = {5120: 'b', 5121: 'B', 5122: 'h', 5123: 'H', 5125: 'I', 5126: 'f'}
NC = {'SCALAR': 1, 'VEC2': 2, 'VEC3': 3, 'VEC4': 4, 'MAT4': 16}
SIDES = [('r', 'rShldr', 'rCollar', 'rForeArm', 'rHand'), ('l', 'lShldr', 'lCollar', 'lForeArm', 'lHand')]


class Glb:
    def __init__(self, path):
        self.f = open(path, 'rb'); self.size = os.path.getsize(path)
        self.mm = mmap.mmap(self.f.fileno(), 0, access=mmap.ACCESS_READ)
        magic, ver, total = struct.unpack_from('<4sII', self.mm, 0)
        assert magic == b'glTF' and ver == 2, 'not a GLB v2 file'
        off = 12; self.g = None; self.bin_off = 0
        while off < total:
            clen, ctype = struct.unpack_from('<II', self.mm, off); off += 8
            if ctype == 0x4E4F534A:
                self.g = json.loads(bytes(self.mm[off:off + clen]).decode('utf-8'))
            elif ctype == 0x004E4942:
                self.bin_off = off
            off += clen

    def view(self, acc_idx):
        a = self.g['accessors'][acc_idx]
        bv = self.g['bufferViews'][a['bufferView']]
        fmt = CT[a['componentType']]; n = NC[a['type']]
        stride = bv.get('byteStride') or struct.calcsize(fmt) * n
        base = self.bin_off + bv.get('byteOffset', 0) + a.get('byteOffset', 0)
        norm = bool(a.get('normalized'))
        div = 255.0 if a['componentType'] == 5121 else (65535.0 if a['componentType'] == 5123 else 1.0)
        return base, stride, fmt, n, a['count'], norm, div


def audit(path):
    g = Glb(path); J = g.g
    rep = {'file': os.path.basename(path), 'bytes': g.size,
           'meshes': len(J.get('meshes', [])), 'skins': len(J.get('skins', []))}
    if not J.get('skins'):
        rep['error'] = 'no skin'
        return rep
    skin = J['skins'][0]
    jnames = [J['nodes'][i].get('name', '?') for i in skin['joints']]
    rep['joints'] = len(jnames)
    npos = {}
    for n in J['nodes']:
        if 'name' in n:
            npos[n['name']] = tuple(n.get('translation') or (0.0, 0.0, 0.0))

    elbow_geom = {}
    for sd in SIDES:
        if all(b in npos for b in sd[1:]):
            E = npos[sd[3]]; W = npos[sd[4]]
            f = [W[k] - E[k] for k in range(3)]
            L = sum(x * x for x in f) ** 0.5
            if L > 1e-6:
                front = 1.0
                if 'rToe' in npos and 'rFoot' in npos:
                    front = 1.0 if npos['rToe'][2] - npos['rFoot'][2] >= 0 else -1.0
                elbow_geom[sd[0]] = dict(E=E, f=[x / L for x in f], L=L, front=front)

    infl_hist = [0] * 5
    over4 = 0; max_infl = 0; zero_w = 0; bad_sum = 0; worst_sum_err = 0.0
    total_verts = 0; total_tris = 0; skinned_prims = 0
    mats = {}
    elbow_samples = {s[0]: [] for s in SIDES}

    for mesh in J.get('meshes', []):
        for prim in mesh.get('primitives', []):
            at = prim.get('attributes', {})
            if 'JOINTS_0' not in at or 'WEIGHTS_0' not in at:
                continue
            skinned_prims += 1
            if 'JOINTS_1' in at or 'WEIGHTS_1' in at:
                over4 += 1
            mi = prim.get('material')
            matname = J['materials'][mi].get('name', 'mat%d' % mi) if mi is not None else ''
            wbase, wstride, wfmt, _, wcount, wnorm, wdiv = g.view(at['WEIGHTS_0'])
            jbase, jstride, jfmt, _, _, _, _ = g.view(at['JOINTS_0'])
            pbase, pstride, pfmt, _, _, _, _ = g.view(at['POSITION'])
            mstat = mats.setdefault(matname, {'verts': 0, 'tris': 0})
            mstat['verts'] += wcount
            if 'indices' in prim:
                ia = J['accessors'][prim['indices']]
                mstat['tris'] += ia['count'] // 3
                total_tris += ia['count'] // 3
            total_verts += wcount
            # local joint index -> name (skin joint order; JOINTS_0 values are skin joint indices)
            side_d = {}
            for sd in SIDES:
                if sd[0] in elbow_geom:
                    ch = {}
                    for nm in (sd[1], sd[2], sd[3], sd[4]):
                        if nm in jnames: ch[jnames.index(nm)] = nm
                    if sd[1] in ch.values() and sd[3] in ch.values():
                        side_d[sd[0]] = (ch, sd, elbow_geom[sd[0]])
            ufmt = '<' + wfmt * 4; jf = '<' + jfmt * 4; pf = '<' + pfmt * 3
            for v in range(wcount):
                ws = struct.unpack_from(ufmt, g.mm, wbase + v * wstride)
                if wnorm: ws = tuple(x / wdiv for x in ws)
                ssum = 0.0; infl = 0
                for k in range(4):
                    if ws[k] > 1e-6:
                        infl += 1; ssum += ws[k]
                infl_hist[infl] += 1
                if infl > max_infl: max_infl = infl
                err = abs(ssum - 1.0)
                if err > 1e-3:
                    bad_sum += 1
                if err > worst_sum_err: worst_sum_err = err
                if infl == 0:
                    zero_w += 1
                if not side_d:
                    continue
                js = struct.unpack_from(jf, g.mm, jbase + v * jstride)
                px, py, pz = struct.unpack_from(pf, g.mm, pbase + v * pstride)
                for skey, (ch, sd, eg) in side_d.items():
                    wE = 0.0; wf = 0.0
                    for k in range(4):
                        w = ws[k]
                        if w <= 0: continue
                        nm = ch.get(int(js[k]))
                        if nm == sd[1] or nm == sd[2] or nm == sd[3]:
                            wE += w
                            if nm == sd[3]: wf += w
                    if wE < 0.02: continue
                    f = eg['f']
                    dx, dy, dz = px - eg['E'][0], py - eg['E'][1], pz - eg['E'][2]
                    st = dx * f[0] + dy * f[1] + dz * f[2]
                    if st < -0.20 or st > 0.22: continue
                    rx, ry, rz = dx - st * f[0], dy - st * f[1], dz - st * f[2]
                    rad = (rx * rx + ry * ry + rz * rz) ** 0.5
                    if rad > 0.075: continue
                    back = -rz * eg['front']
                    side = 'back' if back > 0.25 * rad else ('front' if back < -0.25 * rad else 'mid')
                    elbow_samples[skey].append((matname, st, wf / wE, side))

    rep.update(dict(primitives=skinned_prims, vertices=int(total_verts), triangles=int(total_tris),
                    max_influences=int(max_infl), influence_hist=infl_hist, prims_with_over4=over4,
                    verts_zero_weight=int(zero_w), verts_bad_weight_sum=int(bad_sum),
                    worst_weight_sum_err=round(worst_sum_err, 6),
                    materials=dict(sorted(mats.items(), key=lambda kv: -kv[1]['verts'])[:12])))
    eout = {}
    for sd in SIDES:
        key = sd[0]
        if key not in elbow_geom: continue
        samples = elbow_samples[key]
        if not samples: continue
        bins = {}
        for mat, st, wfn, side in samples:
            b = int(round(st * 100))
            if b < -15 or b > 20: continue
            bins.setdefault(b, []).append((wfn, side))
        prof = []
        for b in sorted(bins):
            a = bins[b]
            mean = sum(x[0] for x in a) / len(a)
            fr = [x[0] for x in a if x[1] != 'back']
            bk = [x[0] for x in a if x[1] != 'front']
            prof.append(dict(s=b, n=len(a), mean=round(mean, 3),
                             front=round(sum(fr) / len(fr), 3) if fr else None,
                             back=round(sum(bk) / len(bk), 3) if bk else None))

        def cross(level, rising=True):
            for i in range(len(prof) - 1):
                a, b = prof[i], prof[i + 1]
                if rising and a['mean'] <= level < b['mean'] and b['mean'] != a['mean']:
                    return a['s'] + (level - a['mean']) / (b['mean'] - a['mean'])
                if (not rising) and a['mean'] >= level > b['mean'] and a['mean'] != b['mean']:
                    return a['s'] + (a['mean'] - level) / (a['mean'] - b['mean'])
            return None

        s05 = cross(0.05, True); s95 = cross(0.95, True)

        def mean_at(lo, hi):
            a = [x[2] for x in samples if lo <= x[1] * 100 <= hi]
            return round(sum(a) / len(a), 3) if a else None

        maxstep = 0.0
        for i in range(len(prof) - 1):
            if prof[i + 1]['s'] - prof[i]['s'] <= 1:
                maxstep = max(maxstep, abs(prof[i + 1]['mean'] - prof[i]['mean']))
        eout[key] = {
            'forearm_cm': round(elbow_geom[key]['L'] * 100, 1),
            'arm_verts': len(samples),
            'band_5_95_cm': None if (s05 is None or s95 is None) else [round(s05, 1), round(s95, 1)],
            'band_width_cm': None if (s05 is None or s95 is None) else round(s95 - s05, 1),
            'forearm_weight_mean_0_4cm': mean_at(0, 4),
            'forearm_weight_mean_5_10cm': mean_at(5, 10),
            'forearm_weight_mean_10_15cm': mean_at(10, 15),
            'steepest_per_cm': round(maxstep, 3),
            'profile': prof,
        }
    rep['elbow'] = eout
    return rep


def main():
    if len(sys.argv) < 2:
        print(__doc__); return 1
    rep = audit(sys.argv[1])
    if '--json' in sys.argv:
        out = sys.argv[sys.argv.index('--json') + 1]
        open(out, 'w', encoding='utf-8').write(json.dumps(rep, ensure_ascii=False, indent=1))
    print('==', rep.get('file'), '%.1f MB' % (rep['bytes'] / 1048576.0))
    for k in ('joints', 'primitives', 'vertices', 'triangles', 'max_influences', 'influence_hist',
              'prims_with_over4', 'verts_zero_weight', 'verts_bad_weight_sum', 'worst_weight_sum_err'):
        print('  %-22s %s' % (k, rep.get(k)))
    for side, e in rep.get('elbow', {}).items():
        print('  elbow[%s] band5-95 %s cm width %s | wFore 0-4cm %s, 5-10cm %s, 10-15cm %s | steepest/cm %s | arm verts %d' % (
            side, e['band_5_95_cm'], e['band_width_cm'], e['forearm_weight_mean_0_4cm'],
            e['forearm_weight_mean_5_10cm'], e['forearm_weight_mean_10_15cm'], e['steepest_per_cm'], e['arm_verts']))
    return 0


if __name__ == '__main__':
    sys.exit(main())
