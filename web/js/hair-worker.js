/* Hair physics worker: flat typed-array port of the viewer's Verlet/Cosserat hair solver.
   Each worker owns a contiguous slice of chains and returns joint positions,
   local bone quaternions and skinning matrices (world * inverse bind) so the
   main thread only copies matrices into skeleton.boneMatrices.
   Numerics mirror the main-thread solver in viewer.js one-to-one. */
(function () {
  'use strict';

  var HAIR_STEP = 1 / 120;
  var HAIR_MAX_SUBSTEPS = 4;
  var HAIR_G = 9.81;
  var HAIR_ANG_RATE = 22;
  var HAIR_MAX_STEP = 0.12;
  var HAIR_CONTACT_MU = 0.55;
  var HAIR_BEND_RATE = 32;
  var HAIR_BEND_BASE = 0.06;
  var HAIR_KINK_ANGLE = 0.55;
  var HAIR_KINK_RANGE = 0.45;
  var HAIR_CURVE_N = 5;
  var HAIR_CURVE_DEFAULT = [12, 8.5, 5, 2.5, 0];
  var COL_STRIDE = 20;

  var S = null;
  var POOL = [];

  // Frame pose shared with helpers (single-threaded worker).
  var QX = 0, QY = 0, QZ = 0, QW = 1;
  var HPX = 0, HPY = 0, HPZ = 0;
  var HRX = 0, HRY = 0, HRZ = 0;
  var RX = 0, RY = 0, RZ = 0;
  var _ax = 0, _ay = 0, _az = 0;

  function prepCurve(vals) {
    var n = HAIR_CURVE_N, h = 1 / (n - 1);
    var v = [], d = [], m = [];
    for (var i = 0; i < n; i++) {
      v.push(Math.max(0, Math.min(1, (parseFloat(vals[i]) || 0) * 0.01)));
    }
    for (var i2 = 0; i2 < n - 1; i2++) d.push((v[i2 + 1] - v[i2]) / h);
    m[0] = d[0]; m[n - 1] = d[n - 2];
    for (var i3 = 1; i3 < n - 1; i3++) {
      if (d[i3 - 1] * d[i3] <= 0) m[i3] = 0;
      else m[i3] = 2 * d[i3 - 1] * d[i3] / (d[i3 - 1] + d[i3]);
    }
    return { v: v, m: m, h: h };
  }

  function curveEval(prep, u) {
    if (u <= 0) return prep.v[0];
    if (u >= 1) return prep.v[prep.v.length - 1];
    var n = prep.v.length, h = prep.h;
    var s = u / h, i = Math.floor(s);
    if (i > n - 2) i = n - 2;
    var t = s - i, t2 = t * t, t3 = t2 * t;
    var val = (2 * t3 - 3 * t2 + 1) * prep.v[i] + (t3 - 2 * t2 + t) * h * prep.m[i] +
      (-2 * t3 + 3 * t2) * prep.v[i + 1] + (t3 - t2) * h * prep.m[i + 1];
    return val < 0 ? 0 : (val > 1 ? 1 : val);
  }

  function driveAlpha(k, h) {
    if (k <= 0) return 0;
    var base = 1 - Math.exp(-HAIR_ANG_RATE * k * h);
    if (k <= 0.8) return base;
    var t = (k - 0.8) / 0.2;
    if (t > 1) t = 1;
    var e = t * t * (3 - 2 * t);
    var e2 = e * e * (3 - 2 * e);
    return 1 - (1 - base) * (1 - e2);
  }

  function ensureChainProfile(ch) {
    if (ch.profReady) return;
    var sys = String(ch.system);
    var vals = S.curveDefs && S.curveDefs[sys];
    if (!Array.isArray(vals) || vals.length !== HAIR_CURVE_N) vals = HAIR_CURVE_DEFAULT;
    var prep = S.curvePreps[sys];
    if (!prep) prep = S.curvePreps[sys] = prepCurve(vals);
    var n = ch.n, lm = ch.lockM, sp = ch.skProf;
    lm[0] = 1; sp[0] = 1;
    for (var j = 1; j < n; j++) {
      var sk = curveEval(prep, j / (n - 1));
      sp[j] = sk;
      lm[j] = sk >= 0.999 ? 1 : 0;
    }
    ch.profReady = true;
  }

  function ensureCurves(curves) {
    var sig = JSON.stringify(curves || {});
    if (sig === S.curvesSig) return;
    S.curvesSig = sig;
    S.curveDefs = curves || {};
    S.curvePreps = {};
    for (var i = 0; i < S.chains.length; i++) S.chains[i].profReady = false;
  }

  // Rotate (x,y,z) by quaternion q exactly like three.js Vector3.applyQuaternion
  // (same operation order and the same non-unit-q scaling), writing _qrx/y/z.
  var _qrx = 0, _qry = 0, _qrz = 0;
  function qrotate(x, y, z, qx, qy, qz, qw) {
    var l = qw * x + qy * z - qz * y;
    var c = qw * y + qz * x - qx * z;
    var h = qw * z + qx * y - qy * x;
    var u = -qx * x - qy * y - qz * z;
    _qrx = l * qw + u * -qx + c * -qz - h * -qy;
    _qry = c * qw + u * -qy + h * -qx - l * -qz;
    _qrz = h * qw + u * -qz + l * -qy - c * -qx;
  }

  // target = (rest - headRest) rotated by qd + headPos
  function restPointInto(rest, ro, qx, qy, qz, qw, hpX, hpY, hpZ, out, oo) {
    qrotate(rest[ro] - HRX, rest[ro + 1] - HRY, rest[ro + 2] - HRZ, qx, qy, qz, qw);
    out[oo] = hpX + _qrx; out[oo + 1] = hpY + _qry; out[oo + 2] = hpZ + _qrz;
  }

  function restFollowSet(rest, ro, cur, prev, oo) {
    qrotate(rest[ro] - HRX, rest[ro + 1] - HRY, rest[ro + 2] - HRZ, QX, QY, QZ, QW);
    var px = HPX + _qrx, py = HPY + _qry, pz = HPZ + _qrz;
    cur[oo] = px; cur[oo + 1] = py; cur[oo + 2] = pz;
    if (prev) { prev[oo] = px; prev[oo + 1] = py; prev[oo + 2] = pz; }
  }

  // Collision push-out for joint j; adds total delta to _ax/_ay/_az.
  function collidePoint(cur, j, ch) {
    var cols = S.cols, nCols = S.nCols, reff = ch.reff;
    var ri = j * nCols;
    var o = j * 3;
    var px = cur[o], py = cur[o + 1], pz = cur[o + 2];
    var ox = px, oy = py, oz = pz;
    var headRad = S.headRad, bodyRad = S.bodyRad;
    for (var it = 0; it < 3; it++) {
      var moved = false;
      for (var c = 0; c < nCols; c++) {
        var re = reff[ri + c];
        if (re <= 1e-4) continue;
        var co = c * COL_STRIDE;
        var kind = cols[co];
        var rs = cols[co + 1] ? headRad : bodyRad;
        if (kind === 0) {
          var reS = re * rs;
          var dx = px - cols[co + 6], dy = py - cols[co + 7], dz = pz - cols[co + 8];
          var d = Math.sqrt(dx * dx + dy * dy + dz * dz);
          if (d < reS) {
            if (d < 1e-6) { dx = 0; dy = 0; dz = 1; }
            else { var inv = 1 / d; dx *= inv; dy *= inv; dz *= inv; }
            px = cols[co + 6] + dx * reS;
            py = cols[co + 7] + dy * reS;
            pz = cols[co + 8] + dz * reS;
            moved = true;
          }
        } else if (kind === 2) {
          var rxS = cols[co + 3] * rs, ryS = cols[co + 4] * rs, rzS = cols[co + 5] * rs;
          var vx = px - cols[co + 6], vy = py - cols[co + 7], vz = pz - cols[co + 8];
          // inverse rotate by a.invDq (same order as three.js applyQuaternion)
          qrotate(vx, vy, vz, cols[co + 16], cols[co + 17], cols[co + 18], cols[co + 19]);
          var lx = _qrx, ly = _qry, lz = _qrz;
          var nx = lx / rxS, ny = ly / ryS, nz = lz / rzS;
          var nn = Math.sqrt(nx * nx + ny * ny + nz * nz);
          var reN = cols[co + 1] ? Math.min(1, re / rs) : re;
          if (nn < reN) {
            if (nn < 1e-6) { nx = 0; ny = 0; nz = -1; nn = 1; }
            var f = reN / nn;
            var ex = nx * f * rxS, ey = ny * f * ryS, ez = nz * f * rzS;
            qrotate(ex, ey, ez, cols[co + 12], cols[co + 13], cols[co + 14], cols[co + 15]);
            px = cols[co + 6] + _qrx;
            py = cols[co + 7] + _qry;
            pz = cols[co + 8] + _qrz;
            moved = true;
          }
        } else {
          var reC = re * rs;
          var abx = cols[co + 9] - cols[co + 6], aby = cols[co + 10] - cols[co + 7], abz = cols[co + 11] - cols[co + 8];
          var l2 = abx * abx + aby * aby + abz * abz;
          var t = 0;
          if (l2 > 1e-12) {
            t = ((px - cols[co + 6]) * abx + (py - cols[co + 7]) * aby + (pz - cols[co + 8]) * abz) / l2;
            if (t < 0) t = 0; else if (t > 1) t = 1;
          }
          var qx = cols[co + 6] + abx * t, qy = cols[co + 7] + aby * t, qz = cols[co + 8] + abz * t;
          var cdx = px - qx, cdy = py - qy, cdz = pz - qz;
          var dd = Math.sqrt(cdx * cdx + cdy * cdy + cdz * cdz);
          if (dd < reC) {
            if (dd < 1e-6) { cdx = 0; cdy = 0; cdz = 1; }
            else { var invd = 1 / dd; cdx *= invd; cdy *= invd; cdz *= invd; }
            px = qx + cdx * reC;
            py = qy + cdy * reC;
            pz = qz + cdz * reC;
            moved = true;
          }
        }
      }
      if (!moved) break;
    }
    _ax += px - ox; _ay += py - oy; _az += pz - oz;
    cur[o] = px; cur[o + 1] = py; cur[o + 2] = pz;
  }

  function projectChain(ch) {
    var n = ch.n, lm = ch.lockM, cur = ch.cur, segLen = ch.segLen, segDir = ch.segDir;
    var pass, j;
    for (pass = 0; pass < 2; pass++) {
      for (j = 1; j < n; j++) if (!lm[j]) { _ax = 0; _ay = 0; _az = 0; collidePoint(cur, j, ch); }
      for (j = 1; j < n; j++) {
        if (lm[j]) continue;
        var o = j * 3, op = o - 3;
        var dx = cur[o] - cur[op], dy = cur[o + 1] - cur[op + 1], dz = cur[o + 2] - cur[op + 2];
        var dl = Math.sqrt(dx * dx + dy * dy + dz * dz);
        if (dl > 1e-9) { var inv = 1 / dl; dx *= inv; dy *= inv; dz *= inv; }
        else { dx = ch.tdir[op]; dy = ch.tdir[op + 1]; dz = ch.tdir[op + 2]; }
        var sl = segLen[j - 1];
        cur[o] = cur[op] + dx * sl;
        cur[o + 1] = cur[op + 1] + dy * sl;
        cur[o + 2] = cur[op + 2] + dz * sl;
      }
    }
    for (j = 1; j < n; j++) if (!lm[j]) { _ax = 0; _ay = 0; _az = 0; collidePoint(cur, j, ch); }
  }

  function solveBending(ch, baseA, kinkA, minAng) {
    var n = ch.n;
    if (n < 3) return;
    var cur = ch.cur, tdir = ch.tdir, lm = ch.lockM;
    for (var i = 1; i < n - 1; i++) {
      var o1 = 3 * (i - 1), o2 = 3 * i, o3 = 3 * (i + 1);
      var p1x = cur[o1], p1y = cur[o1 + 1], p1z = cur[o1 + 2];
      var p2x = cur[o2], p2y = cur[o2 + 1], p2z = cur[o2 + 2];
      var p3x = cur[o3], p3y = cur[o3 + 1], p3z = cur[o3 + 2];
      var ax = p2x - p1x, ay = p2y - p1y, az = p2z - p1z;
      var bx = p3x - p2x, by = p3y - p2y, bz = p3z - p2z;
      var l1 = Math.sqrt(ax * ax + ay * ay + az * az);
      var l2 = Math.sqrt(bx * bx + by * by + bz * bz);
      if (l1 < 1e-7 || l2 < 1e-7) continue;
      var t1x = ax / l1, t1y = ay / l1, t1z = az / l1;
      var t2x = bx / l2, t2y = by / l2, t2z = bz / l2;
      var sd1 = 3 * (i - 1), sd2 = 3 * i;
      var cx = (t2x - t1x) - (tdir[sd2] - tdir[sd1]);
      var cy = (t2y - t1y) - (tdir[sd2 + 1] - tdir[sd1 + 1]);
      var cz = (t2z - t1z) - (tdir[sd2 + 2] - tdir[sd1 + 2]);
      if (cx * cx + cy * cy + cz * cz < 1e-12) continue;
      var w1 = (i - 1 === 0 || lm[i - 1]) ? 0 : 1;
      var w2 = lm[i] ? 0 : 1;
      var w3 = lm[i + 1] ? 0 : 1;
      if (w1 + w2 + w3 === 0) continue;
      var c12 = t1x * t2x + t1y * t2y + t1z * t2z;
      var aUse = kinkA;
      if (minAng > 0) {
        var ang = Math.acos(Math.max(-1, Math.min(1, c12)));
        if (ang <= minAng) aUse = baseA;
        else aUse = baseA + (kinkA - baseA) * Math.min(1, (ang - minAng) / HAIR_KINK_RANGE);
      }
      var k1 = (w1 + w2) / (l1 * l1);
      var k2 = (w3 + w2) / (l2 * l2);
      var kA = w2 / (l1 * l2);
      var m00 = k1 * (1 - t1x * t1x) + k2 * (1 - t2x * t2x) +
        kA * (2 * (1 - t1x * t1x - t2x * t2x) + 2 * c12 * t1x * t2x) + 1e-6;
      var m01 = -k1 * t1x * t1y - k2 * t2x * t2y +
        kA * (2 * (-t1x * t1y - t2x * t2y) + c12 * (t1x * t2y + t2x * t1y));
      var m02 = -k1 * t1x * t1z - k2 * t2x * t2z +
        kA * (2 * (-t1x * t1z - t2x * t2z) + c12 * (t1x * t2z + t2x * t1z));
      var m11 = k1 * (1 - t1y * t1y) + k2 * (1 - t2y * t2y) +
        kA * (2 * (1 - t1y * t1y - t2y * t2y) + 2 * c12 * t1y * t2y) + 1e-6;
      var m12 = -k1 * t1y * t1z - k2 * t2y * t2z +
        kA * (2 * (-t1y * t1z - t2y * t2z) + c12 * (t1y * t2z + t2y * t1z));
      var m22 = k1 * (1 - t1z * t1z) + k2 * (1 - t2z * t2z) +
        kA * (2 * (1 - t1z * t1z - t2z * t2z) + 2 * c12 * t1z * t2z) + 1e-6;
      var i00 = m11 * m22 - m12 * m12;
      var i01 = -(m01 * m22 - m12 * m02);
      var i02 = m01 * m12 - m11 * m02;
      var i11 = m00 * m22 - m02 * m02;
      var i12 = -(m00 * m12 - m01 * m02);
      var i22 = m00 * m11 - m01 * m01;
      var det = m00 * i00 + m01 * i01 + m02 * i02;
      if (Math.abs(det) < 1e-12) continue;
      var rx = -cx, ry = -cy, rz = -cz;
      var lamx = (i00 * rx + i01 * ry + i02 * rz) / det;
      var lamy = (i01 * rx + i11 * ry + i12 * rz) / det;
      var lamz = (i02 * rx + i12 * ry + i22 * rz) / det;
      var d1 = t1x * lamx + t1y * lamy + t1z * lamz;
      var d2 = t2x * lamx + t2y * lamy + t2z * lamz;
      var vx = (lamx - t1x * d1) / l1, vy = (lamy - t1y * d1) / l1, vz = (lamz - t1z * d1) / l1;
      var ux = (lamx - t2x * d2) / l2, uy = (lamy - t2y * d2) / l2, uz = (lamz - t2z * d2) / l2;
      var d1x = w1 * vx * aUse, d1y = w1 * vy * aUse, d1z = w1 * vz * aUse;
      var d2x = -w2 * (ux + vx) * aUse, d2y = -w2 * (uy + vy) * aUse, d2z = -w2 * (uz + vz) * aUse;
      var d3x = w3 * ux * aUse, d3y = w3 * uy * aUse, d3z = w3 * uz * aUse;
      var maxMove = 0.30 * (l1 < l2 ? l1 : l2);
      var mx2 = d1x * d1x + d1y * d1y + d1z * d1z;
      var m2 = d2x * d2x + d2y * d2y + d2z * d2z;
      var m3 = d3x * d3x + d3y * d3y + d3z * d3z;
      var mm = mx2 > m2 ? mx2 : m2; if (m3 > mm) mm = m3;
      var cap = 1;
      if (mm > maxMove * maxMove) cap = maxMove / Math.sqrt(mm);
      cur[o1] += d1x * cap; cur[o1 + 1] += d1y * cap; cur[o1 + 2] += d1z * cap;
      cur[o2] += d2x * cap; cur[o2 + 1] += d2y * cap; cur[o2 + 2] += d2z * cap;
      cur[o3] += d3x * cap; cur[o3 + 1] += d3y * cap; cur[o3 + 2] += d3z * cap;
    }
  }

  function solveLengths(ch) {
    var n = ch.n, m = ch.m;
    if (m <= 0) return;
    var cur = ch.cur, segLen = ch.segLen, dir = ch.segDir, lm = ch.lockM;
    var nx = ch.skNx, ny = ch.skNy, nz = ch.skNz;
    var a = ch.skA, b = ch.skB, c = ch.skC, x = ch.skX;
    for (var it = 0; it < 12; it++) {
      var maxErr = 0;
      for (var i = 0; i < m; i++) {
        var o = 3 * i, o2 = o + 3;
        var dx = cur[o2] - cur[o], dy = cur[o2 + 1] - cur[o + 1], dz = cur[o2 + 2] - cur[o + 2];
        var l = Math.sqrt(dx * dx + dy * dy + dz * dz);
        if (l < 1e-9) {
          var tdir = ch.tdir;
          dx = tdir[o]; dy = tdir[o + 1]; dz = tdir[o + 2]; l = 1;
        }
        nx[i] = dx / l; ny[i] = dy / l; nz[i] = dz / l;
        var sl = segLen[i];
        b[i] = sl - l;
        var rel = Math.abs(l - sl) / Math.max(sl, 1e-9);
        if (rel > maxErr) maxErr = rel;
      }
      if (maxErr < 2e-4) break;
      for (var i2 = 0; i2 < m; i2++) {
        var m0 = (i2 === 0 || lm[i2]) ? 0 : 1;
        var m1 = lm[i2 + 1] ? 0 : 1;
        var ai = m0 + m1;
        if (ai < 1e-9) {
          a[i2] = 1; b[i2] = 0; c[i2] = 0;
        } else {
          a[i2] = ai;
          if (i2 < m - 1) {
            c[i2] = -m1 * (nx[i2] * nx[i2 + 1] + ny[i2] * ny[i2 + 1] + nz[i2] * nz[i2 + 1]);
          } else c[i2] = 0;
        }
      }
      var ok = true;
      for (var i3 = 1; i3 < m; i3++) {
        var piv = a[i3 - 1];
        if (Math.abs(piv) < 1e-12) { ok = false; break; }
        var f = c[i3 - 1] / piv;
        a[i3] -= f * c[i3 - 1];
        b[i3] -= f * b[i3 - 1];
      }
      if (!ok || Math.abs(a[m - 1]) < 1e-12) break;
      x[m - 1] = b[m - 1] / a[m - 1];
      for (var i4 = m - 2; i4 >= 0; i4--) {
        if (Math.abs(a[i4]) < 1e-12) x[i4] = 0;
        else x[i4] = (b[i4] - c[i4] * x[i4 + 1]) / a[i4];
      }
      for (var j = 1; j < n; j++) {
        if (lm[j]) continue;
        var oo = 3 * j;
        var cx = x[j - 1] * nx[j - 1], cy = x[j - 1] * ny[j - 1], cz = x[j - 1] * nz[j - 1];
        if (j < m) {
          cx -= x[j] * nx[j]; cy -= x[j] * ny[j]; cz -= x[j] * nz[j];
        }
        cur[oo] += cx; cur[oo + 1] += cy; cur[oo + 2] += cz;
      }
    }
  }

  function stepChain(ch, h, gAcc, keep, kInt, driveScale, maxDisp, bounce, bendBase, bendFull) {
    var n = ch.n;
    if (n < 2) return;
    ensureChainProfile(ch);
    var lm = ch.lockM, sp = ch.skProf;
    var cur = ch.cur, prev = ch.prev, push = ch.push, vel = ch.vel, cnorm = ch.cnorm;
    var rest = ch.rest, segLen = ch.segLen, segDir = ch.segDir;
    if (ch.micro) {
      for (var jm = 0; jm < n; jm++) restFollowSet(rest, jm * 3, cur, prev, jm * 3);
      return;
    }
    // 1. root pinned, free particles integrated (Verlet)
    restFollowSet(rest, 0, cur, prev, 0);
    for (var j = 1; j < n; j++) {
      var o = 3 * j;
      push[o] = 0; push[o + 1] = 0; push[o + 2] = 0;
      cnorm[o] = 0; cnorm[o + 1] = 0; cnorm[o + 2] = 0;
      if (lm[j]) {
        restFollowSet(rest, o, cur, prev, o);
        vel[o] = 0; vel[o + 1] = 0; vel[o + 2] = 0;
        continue;
      }
      var dx = (cur[o] - prev[o]) * keep;
      var dy = (cur[o + 1] - prev[o + 1]) * keep;
      var dz = (cur[o + 2] - prev[o + 2]) * keep;
      var dl = Math.sqrt(dx * dx + dy * dy + dz * dz);
      if (dl > maxDisp) {
        var sc = maxDisp / dl;
        dx *= sc; dy *= sc; dz *= sc;
      }
      var cx0 = cur[o], cy0 = cur[o + 1], cz0 = cur[o + 2];
      prev[o] = cx0; prev[o + 1] = cy0; prev[o + 2] = cz0;
      dy -= gAcc * h * h;
      cur[o] = cx0 + dx; cur[o + 1] = cy0 + dy; cur[o + 2] = cz0 + dz;
      vel[o] = dx; vel[o + 1] = dy; vel[o + 2] = dz;
    }
    // internal friction
    for (var jd = n - 1; jd >= 1; jd--) {
      if (lm[jd]) continue;
      var od = 3 * jd, opd = od - 3;
      var fx = cur[od] - prev[od], fy = cur[od + 1] - prev[od + 1], fz = cur[od + 2] - prev[od + 2];
      var gx = cur[opd] - prev[opd], gy = cur[opd + 1] - prev[opd + 1], gz = cur[opd + 2] - prev[opd + 2];
      fx += (gx - fx) * kInt; fy += (gy - fy) * kInt; fz += (gz - fz) * kInt;
      prev[od] = cur[od] - fx; prev[od + 1] = cur[od + 1] - fy; prev[od + 2] = cur[od + 2] - fz;
    }
    // 2. stiffness toward head-rotated rest pose
    for (var j2 = 1; j2 < n; j2++) {
      var o2 = 3 * j2;
      var rx = rest[o2] - HRX, ry = rest[o2 + 1] - HRY, rz = rest[o2 + 2] - HRZ;
      qrotate(rx, ry, rz, QX, QY, QZ, QW);
      var tx = HPX + _qrx, ty = HPY + _qry, tz = HPZ + _qrz;
      if (lm[j2]) {
        cur[o2] = tx; cur[o2 + 1] = ty; cur[o2 + 2] = tz;
        prev[o2] = tx; prev[o2 + 1] = ty; prev[o2 + 2] = tz;
        vel[o2] = 0; vel[o2 + 1] = 0; vel[o2 + 2] = 0;
        continue;
      }
      var sk = sp[j2];
      var kRest = Math.min(1, Math.max(0, sk * driveScale));
      if (kRest > 1e-4) {
        var alpha = driveAlpha(kRest, h);
        cur[o2] += (tx - cur[o2]) * alpha;
        cur[o2 + 1] += (ty - cur[o2 + 1]) * alpha;
        cur[o2 + 2] += (tz - cur[o2 + 2]) * alpha;
      }
    }
    // 2b. bending stiffness
    solveBending(ch, bendBase, bendFull, HAIR_KINK_ANGLE);
    // 3. constraints
    for (var it = 0; it < 3; it++) {
      for (var j3 = 1; j3 < n; j3++) {
        if (lm[j3]) continue;
        _ax = 0; _ay = 0; _az = 0;
        collidePoint(cur, j3, ch);
        var o3 = 3 * j3;
        push[o3] += _ax; push[o3 + 1] += _ay; push[o3 + 2] += _az;
      }
      solveLengths(ch);
    }
    for (var j4 = 1; j4 < n; j4++) {
      if (lm[j4]) continue;
      var o4 = 3 * j4;
      var prex = cur[o4], prey = cur[o4 + 1], prez = cur[o4 + 2];
      _ax = 0; _ay = 0; _az = 0;
      collidePoint(cur, j4, ch);
      push[o4] += _ax; push[o4 + 1] += _ay; push[o4 + 2] += _az;
      cnorm[o4] = cur[o4] - prex;
      cnorm[o4 + 1] = cur[o4 + 1] - prey;
      cnorm[o4 + 2] = cur[o4 + 2] - prez;
    }
    // 4. contact velocity
    for (var j5 = 1; j5 < n; j5++) {
      var o5 = 3 * j5;
      var pl = Math.sqrt(push[o5] * push[o5] + push[o5 + 1] * push[o5 + 1] + push[o5 + 2] * push[o5 + 2]);
      if (pl <= 1e-7) continue;
      var cn = Math.sqrt(cnorm[o5] * cnorm[o5] + cnorm[o5 + 1] * cnorm[o5 + 1] + cnorm[o5 + 2] * cnorm[o5 + 2]);
      var hx, hy, hz;
      if (cn > 1e-9) { hx = cnorm[o5] / cn; hy = cnorm[o5 + 1] / cn; hz = cnorm[o5 + 2] / cn; }
      else { hx = push[o5] / pl; hy = push[o5 + 1] / pl; hz = push[o5 + 2] / pl; }
      var dx5 = cur[o5] - prev[o5], dy5 = cur[o5 + 1] - prev[o5 + 1], dz5 = cur[o5 + 2] - prev[o5 + 2];
      var dn = dx5 * hx + dy5 * hy + dz5 * hz;
      var tgx = dx5 - hx * dn, tgy = dy5 - hy * dn, tgz = dz5 - hz * dn;
      var dtl = Math.sqrt(tgx * tgx + tgy * tgy + tgz * tgz);
      if (dtl > 1e-9) {
        var loss = Math.min(dtl, HAIR_CONTACT_MU * pl);
        var lk = (dtl - loss) / dtl;
        tgx *= lk; tgy *= lk; tgz *= lk;
      }
      var vin = vel[o5] * hx + vel[o5 + 1] * hy + vel[o5 + 2] * hz;
      var dnOut = vin < 0 ? -bounce * vin : 0;
      prev[o5] = cur[o5] - tgx - hx * dnOut;
      prev[o5 + 1] = cur[o5 + 1] - tgy - hy * dnOut;
      prev[o5 + 2] = cur[o5 + 2] - tgz - hz * dnOut;
    }
    // rigid prefix stays on head-rotated rest shape
    for (var jl = 1; jl < n; jl++) {
      if (!lm[jl]) continue;
      var o6 = 3 * jl;
      restFollowSet(rest, o6, cur, prev, o6);
      vel[o6] = 0; vel[o6 + 1] = 0; vel[o6 + 2] = 0;
    }
  }

  function stepAll(h) {
    var cfg = S.cfg;
    var s = Math.max(0, cfg.swing);
    var gravK = cfg.gravity;
    var air = Math.max(0.05, cfg.air);
    var bounceRaw = Math.max(0, cfg.collide * 0.01);
    var bounce = Math.max(0, Math.min(1, 0.3 * bounceRaw * bounceRaw));
    var gAcc = HAIR_G * gravK * S.scale;
    var weight = Math.max(0.1, cfg.weight);
    var keep = Math.exp(-(0.45 + 2.1 * air) * weight * h);
    var kInt = Math.min(0.45, (0.075 + 0.03 * air) * (0.5 + 0.5 * weight));
    var driveScale = 1 / (0.6 + 0.4 * s);
    var maxDisp = HAIR_MAX_STEP * S.scale;
    var bendFull = 1 - Math.exp(-HAIR_BEND_RATE * h);
    var bendBase = 1 - Math.exp(-HAIR_BEND_RATE * HAIR_BEND_BASE * h);
    for (var i = 0; i < S.chains.length; i++) {
      stepChain(S.chains[i], h, gAcc, keep, kInt, driveScale, maxDisp, bounce, bendBase, bendFull);
    }
  }

  function resetAll() {
    for (var i = 0; i < S.chains.length; i++) {
      var ch = S.chains[i];
      ensureChainProfile(ch);
      var n = ch.n, cur = ch.cur, prev = ch.prev, rest = ch.rest;
      for (var j = 0; j < n; j++) restFollowSet(rest, j * 3, cur, prev, j * 3);
      projectChain(ch);
    }
  }

  // q = setFromUnitVectors(from, to) -> globals _qx/_qy/_qz/_qw
  var _qx = 0, _qy = 0, _qz = 0, _qw = 1;
  function quatFromUnit(ax, ay, az, bx, by, bz) {
    var r = ax * bx + ay * by + az * bz + 1;
    if (r < 1e-12) {
      r = 0;
      if (Math.abs(ax) > Math.abs(az)) { _qx = -ay; _qy = ax; _qz = 0; _qw = r; }
      else { _qx = 0; _qy = -az; _qz = ay; _qw = r; }
    } else {
      _qx = ay * bz - az * by;
      _qy = az * bx - ax * bz;
      _qz = ax * by - ay * bx;
      _qw = r;
    }
    var l = Math.sqrt(_qx * _qx + _qy * _qy + _qz * _qz + _qw * _qw);
    if (l > 0) { var inv = 1 / l; _qx *= inv; _qy *= inv; _qz *= inv; _qw *= inv; }
    else { _qx = 0; _qy = 0; _qz = 0; _qw = 1; }
  }

  function buildSnapshot(msg) {
    var total = S.totalJoints || 0;
    if (!total) return;
    var buf = POOL.pop();
    if (!buf) {
      buf = [new Float64Array(total * 3), new Float32Array(total * 4), new Float32Array(total * 16)];
    }
    var pts = buf[0], quats = buf[1], mats = buf[2];
    var pi = 0, qi = 0, mi = 0;
    for (var ci = 0; ci < S.chains.length; ci++) {
      var ch = S.chains[ci];
      var n = ch.n, cur = ch.cur, rest = ch.rest, rdir = ch.restDir, ibm = ch.ibm, bsc = ch.bscale;
      for (var j = 0; j < n; j++) {
        var o = 3 * j;
        var px = cur[o], py = cur[o + 1], pz = cur[o + 2];
        pts[pi++] = px; pts[pi++] = py; pts[pi++] = pz;
        // current bone direction
        var cdx, cdy, cdz;
        if (j < n - 1) {
          cdx = cur[o + 3] - px; cdy = cur[o + 4] - py; cdz = cur[o + 5] - pz;
        } else {
          cdx = px - cur[o - 3]; cdy = py - cur[o - 2]; cdz = pz - cur[o - 1];
        }
        var cl = Math.sqrt(cdx * cdx + cdy * cdy + cdz * cdz);
        if (cl > 1e-12) { cdx /= cl; cdy /= cl; cdz /= cl; }
        else { cdx = rdir[o]; cdy = rdir[o + 1]; cdz = rdir[o + 2]; }
        quatFromUnit(rdir[o], rdir[o + 1], rdir[o + 2], cdx, cdy, cdz);
        var qx = _qx, qy = _qy, qz = _qz, qw = _qw;
        quats[qi++] = qx; quats[qi++] = qy; quats[qi++] = qz; quats[qi++] = qw;
        // world matrix (compose position + quat + scale)
        var sx = bsc[o], sy = bsc[o + 1], sz = bsc[o + 2];
        var x2 = qx + qx, y2 = qy + qy, z2 = qz + qz;
        var xx = qx * x2, xy = qx * y2, xz = qx * z2;
        var yy = qy * y2, yz = qy * z2, zz = qz * z2;
        var wx = qw * x2, wy = qw * y2, wz = qw * z2;
        var w0 = (1 - (yy + zz)) * sx, w1 = (xy + wz) * sx, w2 = (xz - wy) * sx;
        var w4 = (xy - wz) * sy, w5 = (1 - (xx + zz)) * sy, w6 = (yz + wx) * sy;
        var w8 = (xz + wy) * sz, w9 = (yz - wx) * sz, w10 = (1 - (xx + yy)) * sz;
        // out = world * ibm (column-major 4x4)
        var io = j * 16;
        for (var c = 0; c < 4; c++) {
          var cb = io + c * 4;
          var b0 = ibm[cb], b1 = ibm[cb + 1], b2 = ibm[cb + 2], b3 = ibm[cb + 3];
          mats[mi++] = w0 * b0 + w4 * b1 + w8 * b2 + px * b3;
          mats[mi++] = w1 * b0 + w5 * b1 + w9 * b2 + py * b3;
          mats[mi++] = w2 * b0 + w6 * b1 + w10 * b2 + pz * b3;
          mats[mi++] = b3;
        }
      }
    }
    self.postMessage({ type: 'snap', seq: msg.seq, start: S.sliceStart, end: S.sliceEnd, pts: pts, quats: quats, mats: mats },
      [pts.buffer, quats.buffer, mats.buffer]);
  }

  function prepareFrame(msg) {
    QX = msg.qdx; QY = msg.qdy; QZ = msg.qdz; QW = msg.qdw;
    HPX = msg.hpx; HPY = msg.hpy; HPZ = msg.hpz;
    var cols = S.cols;
    var src = msg.cols;
    for (var i = 0; i < src.length && i < cols.length; i++) cols[i] = src[i];
    S.headRad = msg.headRad;
    S.bodyRad = msg.bodyRad;
    S.cfg = msg.cfg;
    for (var ci = 0; ci < S.chains.length; ci++) {
      var ch = S.chains[ci];
      var sd = ch.segDir, td = ch.tdir;
      for (var k = 0; k < ch.m * 3; k += 3) {
        qrotate(sd[k], sd[k + 1], sd[k + 2], QX, QY, QZ, QW);
        td[k] = _qrx;
        td[k + 1] = _qry;
        td[k + 2] = _qrz;
      }
    }
  }

  function handleFrame(msg) {
    if (!S) return;
    ensureCurves(msg.curves);
    prepareFrame(msg);
    if (msg.type === 'reset') {
      resetAll();
    } else {
      var dt = msg.dt;
      if (!(dt > 0)) dt = 1 / 60;
      if (dt > 0.05) dt = 0.05;
      var n = Math.max(1, Math.ceil(dt / HAIR_STEP - 1e-6));
      if (n > HAIR_MAX_SUBSTEPS) n = HAIR_MAX_SUBSTEPS;
      var h = dt / n;
      for (var i = 0; i < n; i++) stepAll(h);
    }
    buildSnapshot(msg);
  }

  function handleInit(msg) {
    S = {
      chains: [], nCols: msg.nCols | 0, scale: +msg.scale || 1,
      sliceStart: msg.start | 0, sliceEnd: msg.end | 0,
      hx: +msg.headRestP[0], hy: +msg.headRestP[1], hz: +msg.headRestP[2],
      cols: new Float64Array((msg.nCols | 0) * COL_STRIDE),
      curveDefs: null, curvePreps: {}, curvesSig: null,
      headRad: 1, bodyRad: 1, cfg: null, totalJoints: 0
    };
    HRX = S.hx; HRY = S.hy; HRZ = S.hz;
    POOL = [];
    for (var ci = 0; ci < msg.chains.length; ci++) {
      var d = msg.chains[ci];
      var n = d.n | 0, m = Math.max(0, n - 1);
      var rest = new Float64Array(n * 3); rest.set(d.rest);
      var segLen = new Float64Array(m); segLen.set(d.segLen);
      var segDir = new Float64Array(m * 3); segDir.set(d.segDir);
      var reff = new Float64Array(n * S.nCols); reff.set(d.reff);
      var restDir = new Float64Array(n * 3); restDir.set(d.restDir);
      var ibm = new Float64Array(n * 16); ibm.set(d.ibm);
      var bscale = new Float64Array(n * 3); bscale.set(d.scale);
      S.chains.push({
        n: n, m: m, micro: !!d.micro, system: d.system | 0,
        rest: rest, cur: rest.slice(), prev: rest.slice(),
        push: new Float64Array(n * 3), vel: new Float64Array(n * 3), cnorm: new Float64Array(n * 3),
        segLen: segLen, segDir: segDir, tdir: segDir.slice(),
        reff: reff, skProf: new Float32Array(n), lockM: new Uint8Array(n), profReady: false,
        skNx: new Float64Array(Math.max(1, m)), skNy: new Float64Array(Math.max(1, m)),
        skNz: new Float64Array(Math.max(1, m)), skA: new Float64Array(Math.max(1, m)),
        skB: new Float64Array(Math.max(1, m)), skC: new Float64Array(Math.max(1, m)),
        skX: new Float64Array(Math.max(1, m)),
        restDir: restDir, ibm: ibm, bscale: bscale
      });
      S.totalJoints += n;
    }
    self.postMessage({ type: 'ready' });
  }

  self.onmessage = function (ev) {
    var msg = ev.data;
    if (!msg || !msg.type) return;
    try {
      if (msg.type === 'init') handleInit(msg);
      else if (msg.type === 'frame' || msg.type === 'reset') handleFrame(msg);
      else if (msg.type === 'recycle') {
        if (S && msg.bufs && msg.bufs.length >= 3 && POOL.length < 2) POOL.push(msg.bufs);
      }
    } catch (e) {
      self.postMessage({ type: 'error', message: String(e && e.stack ? e.stack : e) });
    }
  };
})();
