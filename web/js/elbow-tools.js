/* Elbow helpers for ModelBrowser viewer (three.js r147).
 *
 * 1. refineWeights: narrows and symmetrises the shoulder->forearm skin-weight
 *    hand-over across the elbow (smoothstep along the forearm axis). Converted
 *    CUA snapshots keep ~15-20% upper-arm weight far down the forearm, which
 *    turns the elbow into a soft uniform tube. The pass touches only the
 *    elbow chain, keeps 4 influences / normalised weights and is a no-op when
 *    the arm bones are absent.
 * 2. setupCorrectives: adds elbow corrective morph targets.
 *    - If the asset already ships morph targets named like "elbow_bend_r" /
 *      "elbow_bend_l" (any name with "elbow" and a side token), they are driven
 *      by the elbow bend angle.
 *    - Otherwise a procedural corrective is synthesised per side in rest
 *      space: outer olecranon bump, inner crease compression and a slight
 *      upper-arm bulge. Blend weight = smoothstep(15deg..115deg) of the bend.
 */
(function () {
  'use strict';
  var THREE = window.THREE;
  if (!THREE) return;

  var SIDES = [
    { key: 'r', sh: 'rShldr', co: 'rCollar', fo: 'rForeArm', ha: 'rHand' },
    { key: 'l', sh: 'lShldr', co: 'lCollar', fo: 'lForeArm', ha: 'lHand' }
  ];
  var BAND_LO = -0.020, BAND_HI = 0.020;       // metres around the elbow joint
  var REF_FOREARM = 0.222;                     // reference forearm length (sarah)
  var BASE_AMP = { outer: 0.011, inner: 0.0075, bulge: 0.0042 };

  function clamp(x, a, b) { return x < a ? a : (x > b ? b : x); }
  function smooth01(x) { x = clamp(x, 0, 1); return x * x * (3 - 2 * x); }
  function gauss(x, mu, sig) { var d = (x - mu) / sig; return Math.exp(-0.5 * d * d); }
  function isHairMat(m) { return /^hair/i.test((m && m.name) || ''); }

  function sideBones(rig, side) {
    var rest = rig && rig.rest;
    if (!rest) return null;
    if (!rest[side.sh] || !rest[side.fo] || !rest[side.ha]) return null;
    var S = rest[side.sh].p, E = rest[side.fo].p, W = rest[side.ha].p;
    var f = new THREE.Vector3().subVectors(W, E);
    var armLen = f.length();
    if (!(armLen > 1e-4)) return null;
    f.multiplyScalar(1 / armLen);
    var upperLen = new THREE.Vector3().subVectors(E, S).length();
    if (!(upperLen > 1e-4)) return null;
    // T-pose check: forearm roughly horizontal along +/-X in the rest pose.
    var horizontal = Math.abs(f.y) < 0.35 && Math.abs(f.x) > 0.8;
    return { S: S, E: E, W: W, f: f, armLen: armLen, upperLen: upperLen, horizontal: horizontal,
             k: armLen / REF_FOREARM };
  }

  function findSkeletonSlots(mesh) {
    var names = [], map = {};
    if (!mesh.skeleton || !mesh.skeleton.bones) return null;
    for (var i = 0; i < mesh.skeleton.bones.length; i++) {
      var nm = mesh.skeleton.bones[i].name;
      names.push(nm);
      if (map[nm] === undefined) map[nm] = i;
    }
    return { names: names, map: map };
  }

  // ---------------------------------------------------------------- weights --
  function refineElbowWeights(model, rigState, audit) {
    if (!model || !rigState || !rigState.rig) return 0;
    var rig = rigState.rig;
    var arms = [];
    for (var s = 0; s < SIDES.length; s++) {
      var info = sideBones(rig, SIDES[s]);
      if (info) arms.push({ side: SIDES[s], info: info });
    }
    if (!arms.length) return 0;
    var changedVerts = 0, changedMeshes = 0;
    var tmp = new THREE.Vector3();
    model.traverse(function (mesh) {
      if (!mesh.isSkinnedMesh || !mesh.geometry) return;
      if (isHairMat(mesh.material)) return;
      var sk = findSkeletonSlots(mesh);
      if (!sk) return;
      var g = mesh.geometry;
      var pos = g.attributes.position, si = g.attributes.skinIndex, sw = g.attributes.skinWeight;
      if (!pos || !si || !sw) return;
      var active = [];
      for (var a = 0; a < arms.length; a++) {
        var sd = arms[a].side, mp = sk.map;
        if (mp[sd.sh] === undefined || mp[sd.co] === undefined || mp[sd.fo] === undefined) continue;
        active.push({ sd: sd, info: arms[a].info,
          iSh: mp[sd.sh], iCo: mp[sd.co], iFo: mp[sd.fo] });
      }
      if (!active.length) return;
      var meshChanged = 0;
      var n = pos.count;
      for (var v = 0; v < n; v++) {
        var j0 = si.getX(v), j1 = si.getY(v), j2 = si.getZ(v), j3 = si.getW(v);
        var ix = [j0, j1, j2, j3];
        var w0 = sw.getX(v), w1 = sw.getY(v), w2 = sw.getZ(v), w3 = sw.getW(v);
        var wt = [w0, w1, w2, w3];
        var px = pos.getX(v), py = pos.getY(v), pz = pos.getZ(v);
        var dirty = false;
        for (var c = 0; c < active.length; c++) {
          var ch = active[c];
          var find = function (idx) { return ix[0] === idx ? 0 : (ix[1] === idx ? 1 : (ix[2] === idx ? 2 : (ix[3] === idx ? 3 : -1))); };
          var slotSh = find(ch.iSh), slotCo = find(ch.iCo), slotFo = find(ch.iFo);
          if (slotSh < 0 && slotCo < 0 && slotFo < 0) continue;
          var wE = 0;
          if (slotSh >= 0) wE += wt[slotSh];
          if (slotCo >= 0) wE += wt[slotCo];
          if (slotFo >= 0) wE += wt[slotFo];
          if (wE < 0.02) continue;
          tmp.set(px - ch.info.E.x, py - ch.info.E.y, pz - ch.info.E.z);
          var st = tmp.dot(ch.info.f);
          if (st < -0.12 || st > 0.20) continue;
          var wf = smooth01((st - BAND_LO) / (BAND_HI - BAND_LO));
          // Forearm slot: reuse existing slot, or claim an empty / smallest slot.
          var lostW = 0;
          if (slotFo < 0) {
            var pick = 0;
            for (var q = 1; q < 4; q++) if (wt[q] < wt[pick]) pick = q;
            lostW = wt[pick];
            ix[pick] = ch.iFo;
            wt[pick] = 0;
            slotFo = pick;
            wE += lostW;
          }
          // Other chain slots (shoulder / collar) share the non-forearm share
          // in their original proportions.
          var others = [], shares = [];
          var ow = 0;
          for (var q2 = 0; q2 < 4; q2++) {
            if (ix[q2] === ch.iSh || ix[q2] === ch.iCo) { others.push(q2); shares.push(wt[q2]); ow += wt[q2]; }
          }
          for (var q3 = 0; q3 < 4; q3++) {
            if (ix[q3] === ch.iSh || ix[q3] === ch.iCo || ix[q3] === ch.iFo) wt[q3] = 0;
          }
          var rem = (1 - wf) * wE;
          if (others.length) {
            for (var q4 = 0; q4 < others.length; q4++) {
              wt[others[q4]] = ow > 1e-6 ? rem * (shares[q4] / ow) : rem / others.length;
            }
          } else if (rem > 1e-6) {
            // No shoulder/collar slot left: put the remainder back on forearm.
            wt[slotFo] += rem;
          }
          wt[slotFo] += wf * wE;
          dirty = true;
        }
        if (dirty) {
          // Renormalise defensively (sum should already be 1).
          var sum = wt[0] + wt[1] + wt[2] + wt[3];
          if (sum > 1e-6 && Math.abs(sum - 1) > 1e-5) {
            for (var k = 0; k < 4; k++) wt[k] /= sum;
          }
          si.setX(v, ix[0]); si.setY(v, ix[1]); si.setZ(v, ix[2]); si.setW(v, ix[3]);
          sw.setX(v, wt[0]); sw.setY(v, wt[1]); sw.setZ(v, wt[2]); sw.setW(v, wt[3]);
          meshChanged++; changedVerts++;
        }
      }
      if (meshChanged > 0) {
        si.needsUpdate = true; sw.needsUpdate = true;
        changedMeshes++;
      }
    });
    if (audit) { audit.refinedVerts = changedVerts; audit.refinedMeshes = changedMeshes; }
    return changedVerts;
  }

  // -------------------------------------------------------------- morphs ----
  function assetMorphIndex(dict, sideKey) {
    if (!dict) return -1;
    var keys = Object.keys(dict);
    for (var i = 0; i < keys.length; i++) {
      var key = keys[i], low = key.toLowerCase();
      if (low.indexOf('elbow') < 0) continue;
      var isR = /(^|[_\-\s.])r([_\-\s.]|$)|right/.test(low) || /_r$/.test(low) || /^r_/.test(low);
      var isL = /(^|[_\-\s.])l([_\-\s.]|$)|left/.test(low) || /_l$/.test(low) || /^l_/.test(low);
      if (sideKey === 'r' && isR && !isL) return dict[key];
      if (sideKey === 'l' && isL && !isR) return dict[key];
    }
    return -1;
  }

  // Compute elbow corrective deltas for one side in rest/bind space.
  function elbowDelta(side, info, outer, geo, sk) {
    var pos = geo.attributes.position, si = geo.attributes.skinIndex, sw = geo.attributes.skinWeight;
    if (!pos || !si || !sw) return null;
    var mp = sk.map;
    if (mp[side.sh] === undefined || mp[side.fo] === undefined || mp[side.ha] === undefined) return null;
    var iSh = mp[side.sh], iFo = mp[side.fo], iHa = mp[side.ha];
    var n = pos.count;
    var delta = new Float32Array(n * 3);
    var any = 0;
    var k = info.k;
    var f = info.f, E = info.E;
    var ox = outer.x, oy = outer.y, oz = outer.z;
    var inx = -ox, iny = -oy, inz = -oz;
    for (var v = 0; v < n; v++) {
      // weights of arm bones
      var wSh = 0, wFo = 0, wHa = 0;
      for (var t = 0; t < 4; t++) {
        var ji = t === 0 ? si.getX(v) : (t === 1 ? si.getY(v) : (t === 2 ? si.getZ(v) : si.getW(v)));
        var w = t === 0 ? sw.getX(v) : (t === 1 ? sw.getY(v) : (t === 2 ? sw.getZ(v) : sw.getW(v)));
        if (w <= 0) continue;
        if (ji === iSh) wSh += w;
        else if (ji === iFo) wFo += w;
        else if (ji === iHa) wHa += w;
      }
      var wArm = wSh + wFo + wHa;
      if (wArm < 0.40) continue;
      var px = pos.getX(v) - E.x, py = pos.getY(v) - E.y, pz = pos.getZ(v) - E.z;
      var s = px * f.x + py * f.y + pz * f.z;
      if (s < -0.16 * k || s > 0.11 * k) continue;
      var rx = px - s * f.x, ry = py - s * f.y, rz = pz - s * f.z;
      var rad = Math.sqrt(rx * rx + ry * ry + rz * rz);
      if (rad > 0.09 * k || rad < 1e-5) continue;
      var oc = rx * ox + ry * oy + rz * oz;           // + = back / outer side
      var armMask = smooth01((wArm - 0.45) / 0.35);
      if (armMask <= 0) continue;
      // outer olecranon prominence
      var gOut = gauss(s, -0.004 * k, 0.020 * k) * gauss(oc, 0.030 * k, 0.018 * k);
      // inner crease: pull the front-side skin back toward the joint centre
      var gIn = gauss(s, 0.006 * k, 0.016 * k) * smooth01((-oc - 0.004 * k) / (0.022 * k));
      // slight upper-arm muscle bulge
      var gMu = gauss(s, -0.062 * k, 0.030 * k) * smooth01(rad / (0.012 * k));
      var aOut = BASE_AMP.outer * k * gOut;
      var aIn = -BASE_AMP.inner * k * gIn;
      var aMu = BASE_AMP.bulge * k * gMu;
      var invR = 1 / rad;
      var dx = armMask * (ox * aOut + inx * aIn + rx * invR * aMu);
      var dy = armMask * (oy * aOut + iny * aIn + ry * invR * aMu);
      var dz = armMask * (oz * aOut + inz * aIn + rz * invR * aMu);
      if (Math.abs(dx) + Math.abs(dy) + Math.abs(dz) < 1e-6) continue;
      delta[v * 3] = dx; delta[v * 3 + 1] = dy; delta[v * 3 + 2] = dz;
      if (Math.abs(dx) + Math.abs(dy) + Math.abs(dz) > any) any = Math.abs(dx) + Math.abs(dy) + Math.abs(dz);
    }
    return any > 0.0002 ? delta : null;
  }

  function frontSign(rig) {
    var r = rig && rig.rest;
    if (r && r.rToe && r.rFoot) {
      var dz = r.rToe.p.z - r.rFoot.p.z;
      if (Math.abs(dz) > 1e-4) return dz > 0 ? 1 : -1;
    }
    return 1; // VaM / CUA characters face +Z
  }

  function setupCorrectives(model, rigState, audit) {
    var state = { entries: [], sides: [], model: model, rig: rigState && rigState.rig };
    if (!model || !rigState || !rigState.rig) return state;
    var rig = rigState.rig;
    var fs = frontSign(rig);
    var outer = new THREE.Vector3(0, 0, -fs); // olecranon sits on the back of the elbow
    var usable = {};
    for (var s = 0; s < SIDES.length; s++) {
      var info = sideBones(rig, SIDES[s]);
      if (!info) continue;
      // keep outer perpendicular to the forearm axis
      var o = outer.clone();
      o.addScaledVector(info.f, -o.dot(info.f));
      if (o.lengthSq() < 0.25) continue;
      o.normalize();
      var restA = angleBetween(
        new THREE.Vector3().subVectors(info.E, info.S),
        new THREE.Vector3().subVectors(info.W, info.E));
      usable[SIDES[s].key] = { info: info, outer: o, restAngle: restA };
    }
    state.sides = usable;
    // Synthesised corrections rely on a real T-pose rest; old snapshot-pose
    // models keep their asset behaviour (they can still ship named morphs).
    var bothT = usable.r && usable.l && usable.r.info.horizontal && usable.l.info.horizontal;
    var added = 0, attached = 0;
    model.traverse(function (mesh) {
      if (!mesh.isSkinnedMesh || !mesh.geometry) return;
      if (isHairMat(mesh.material)) return;
      var geo = mesh.geometry;
      if (!geo.attributes.position || !geo.attributes.skinIndex || !geo.attributes.skinWeight) return;
      var sk = findSkeletonSlots(mesh);
      if (!sk) return;
      var entry = { mesh: mesh, r: null, l: null };
      var dict = mesh.morphTargetDictionary || null;
      var infl = mesh.morphTargetInfluences || null;
      var keys = Object.keys(usable);
      if (keys.length && geo.morphAttributes && geo.morphAttributes.position &&
          geo.morphAttributes.position.length && geo.morphTargetsRelative === false) {
        // absolute-position morph stack: leave it to the asset
        keys = [];
      }
      for (var c = 0; c < keys.length; c++) {
        var key = keys[c];
        var ai = assetMorphIndex(dict, key);
        if (ai >= 0 && infl && ai < infl.length) {
          entry[key] = { kind: 'asset', index: ai };
          attached++;
          continue;
        }
        var u = usable[key];
        if (!bothT || !u.info.horizontal) continue;
        var delta = elbowDelta(SIDES[key === 'r' ? 0 : 1], u.info, u.outer, geo, sk);
        if (!delta) continue;
        if (!geo.morphAttributes) geo.morphAttributes = {};
        if (!geo.morphAttributes.position) geo.morphAttributes.position = [];
        geo.morphTargetsRelative = true;
        geo.morphAttributes.position.push(new THREE.BufferAttribute(delta, 3));
        if (!mesh.morphTargetDictionary) mesh.morphTargetDictionary = {};
        if (!mesh.morphTargetInfluences) mesh.morphTargetInfluences = [];
        var mi = geo.morphAttributes.position.length - 1;
        var nm = 'elbow_bend_' + key;
        var uniq = nm, un = 1;
        while (mesh.morphTargetDictionary[uniq] !== undefined) { uniq = nm + '_' + (un++); }
        mesh.morphTargetDictionary[uniq] = mi;
        mesh.morphTargetInfluences[mi] = 0;
        entry[key] = { kind: 'proc', index: mi };
        added++;
      }
      if (entry.r || entry.l) {
        state.entries.push(entry);
        var mats = Array.isArray(mesh.material) ? mesh.material : [mesh.material];
        for (var m = 0; m < mats.length; m++) if (mats[m]) mats[m].needsUpdate = true;
      }
    });
    state.added = added; state.attached = attached;
    if (audit) {
      audit.morphAdded = (audit.morphAdded || 0) + added;
      audit.morphAttached = (audit.morphAttached || 0) + attached;
      audit.morphMeshes = state.entries.length;
    }
    return state;
  }

  function angleBetween(a, b, tmpA, tmpB) {
    if (a.lengthSq() < 1e-12 || b.lengthSq() < 1e-12) return 0;
    var c = clamp(a.dot(b) / Math.sqrt(a.lengthSq() * b.lengthSq()), -1, 1);
    return Math.acos(c) * 180 / Math.PI;
  }

  var _S = null, _E = null, _W = null, _U = null, _F = null;
  function update(state) {
    if (!state || !state.entries.length || !state.sides) return;
    if (!_S) { _S = new THREE.Vector3(); _E = new THREE.Vector3(); _W = new THREE.Vector3();
               _U = new THREE.Vector3(); _F = new THREE.Vector3(); }
    var model = state.model;
    var ang = { r: 0, l: 0 }, flex = { r: 0, l: 0 };
    var keys = Object.keys(state.sides);
    for (var i = 0; i < keys.length; i++) {
      var key = keys[i], sd = SIDES[key === 'r' ? 0 : 1];
      var bs = model.getObjectByName(sd.sh), be = model.getObjectByName(sd.fo), bw = model.getObjectByName(sd.ha);
      if (!bs || !be || !bw) continue;
      bs.getWorldPosition(_S); be.getWorldPosition(_E); bw.getWorldPosition(_W);
      _U.subVectors(_E, _S); _F.subVectors(_W, _E);
      ang[key] = angleBetween(_U, _F);
      var restA = state.sides[key].restAngle || 0;
      flex[key] = Math.max(0, ang[key] - restA);
    }
    // 0 below 15deg of additional flexion, full corrective at >= 115deg
    var inf = { r: smooth01((flex.r - 15) / 100), l: smooth01((flex.l - 15) / 100) };
    state.angles = ang; state.flexion = flex; state.influences = inf;
    for (var e = 0; e < state.entries.length; e++) {
      var en = state.entries[e], mesh = en.mesh;
      var arr = mesh.morphTargetInfluences;
      if (!arr) continue;
      if (en.r && en.r.index < arr.length) arr[en.r.index] = inf.r;
      if (en.l && en.l.index < arr.length) arr[en.l.index] = inf.l;
    }
  }

  // ---------------------------------------------------- forearm twist helper --
  // Adds one virtual twist bone per forearm and gives the mid-forearm part of
  // the forearm skin weight to it. The helper follows the forearm transform
  // rotated by half of the forearm's axial twist, so the wrist end keeps the
  // full hand rotation while the elbow end stays anchored: the twist is spread
  // along the forearm instead of collapsing into one cylinder ring.
  function setupTwistHelpers(model, rigState, audit) {
    var state = { model: model, rig: rigState && rigState.rig, sides: {} };
    if (!model || !rigState || !rigState.rig) return state;
    var rig = rigState.rig;
    var addedBones = 0, reassigned = 0;
    var meshes = [];
    model.traverse(function (m) { if (m.isSkinnedMesh && !isHairMat(m.material)) meshes.push(m); });
    // Make sure all skeletons share the same appended bone count per side.
    for (var s = 0; s < SIDES.length; s++) {
      var sd = SIDES[s];
      if (!rig.rest[sd.fo] || !rig.rest[sd.sh] || !rig.rest[sd.ha]) continue;
      var foreBone = model.getObjectByName(sd.fo);
      var shBone = model.getObjectByName(sd.sh);
      var handBone = model.getObjectByName(sd.ha);
      if (!foreBone || !shBone || !handBone) continue;
      var info = sideBones(rig, sd);
      if (!info) continue;
      var helperName = '__twist_' + sd.key;
      var helper = model.getObjectByName(helperName);
      if (!helper) {
        helper = new THREE.Bone();
        helper.name = helperName;
        helper.position.copy(rig.rest[sd.fo].p);
        helper.quaternion.copy(rig.rest[sd.fo].q);
        helper.scale.copy(rig.rest[sd.fo].s);
        model.add(helper);
        addedBones++;
      }
      var helperIndex = -1;
      for (var mi = 0; mi < meshes.length; mi++) {
        var mesh = meshes[mi], skel = mesh.skeleton, geo = mesh.geometry;
        if (!skel || !geo || !skel.bones) continue;
        var foreIdx = skel.bones.indexOf(foreBone);
        if (foreIdx < 0) continue;
        // Append helper + inverse bind on every mesh skeleton, once.
        if (skel.bones.indexOf(helper) < 0) {
          var inv = skel.boneInverses[foreIdx];
          if (!inv) continue;
          skel.bones.push(helper);
          skel.boneInverses.push(inv.clone());
        }
        helperIndex = skel.bones.indexOf(helper);
        if (helperIndex < 0) continue;
        var si = geo.attributes.skinIndex, sw = geo.attributes.skinWeight;
        var pos = geo.attributes.position;
        if (!si || !sw || !pos) continue;
        var n = pos.count, changedMesh = 0;
        var f = info.f, E = info.E;
        for (var v = 0; v < n; v++) {
          var ix = [si.getX(v), si.getY(v), si.getZ(v), si.getW(v)];
          var wt = [sw.getX(v), sw.getY(v), sw.getZ(v), sw.getW(v)];
          var slotFo = -1, freeSlot = -1;
          for (var k = 0; k < 4; k++) {
            if (ix[k] === foreIdx && wt[k] > 0 && (slotFo < 0 || wt[k] > wt[slotFo])) slotFo = k;
            if (wt[k] <= 1e-6 && freeSlot < 0) freeSlot = k;
          }
          if (slotFo < 0 || freeSlot < 0) continue;
          var sumFo = wt[slotFo];
          if (sumFo < 0.35) continue;
          if (ix[0] === helperIndex || ix[1] === helperIndex || ix[2] === helperIndex || ix[3] === helperIndex) continue;
          var dx = pos.getX(v) - E.x, dy = pos.getY(v) - E.y, dz = pos.getZ(v) - E.z;
          var st = dx * f.x + dy * f.y + dz * f.z;
          if (st < 0.03 || st > 0.135) continue;
          var rx = dx - st * f.x, ry = dy - st * f.y, rz = dz - st * f.z;
          var rad = Math.sqrt(rx * rx + ry * ry + rz * rz);
          if (rad > 0.075) continue;
          var win = smooth01((st - 0.030) / 0.012) * (1 - smooth01((st - 0.108) / 0.022));
          var g = 0.5 * win;
          if (g < 0.01) continue;
          var wh = sumFo * g;
          wt[slotFo] = sumFo * (1 - g);
          // if fore weight was spread over multiple slots (rare), keep it simple: only reduce this slot
          wt[freeSlot] = wh;
          ix[freeSlot] = helperIndex;
          si.setX(v, ix[0]); si.setY(v, ix[1]); si.setZ(v, ix[2]); si.setW(v, ix[3]);
          sw.setX(v, wt[0]); sw.setY(v, wt[1]); sw.setZ(v, wt[2]); sw.setW(v, wt[3]);
          changedMesh++; reassigned++;
        }
        if (changedMesh > 0) { si.needsUpdate = true; sw.needsUpdate = true; }
      }
      if (helperIndex >= 0) {
        state.sides[sd.key] = { helper: helper, helperIndex: helperIndex, sd: sd, info: info,
          foreBone: foreBone, shBone: shBone, handBone: handBone };
      }
    }
    state.helperIndexByName = {};
    if (audit) {
      audit.twistBones = (audit.twistBones || 0) + addedBones;
      audit.twistVerts = (audit.twistVerts || 0) + reassigned;
    }
    return state;
  }

  var _tE = null, _tW = null, _qSh = null, _qFo = null, _qPose = null, _qRest = null, _qDelta = null, _qHalf = null;
  var _axis = null, _fLocal = null, _v3 = null;
  function updateTwistHelpers(state) {
    if (!state || !state.sides) return;
    if (!_tE) {
      _tE = new THREE.Vector3(); _tW = new THREE.Vector3();
      _qSh = new THREE.Quaternion(); _qFo = new THREE.Quaternion();
      _qPose = new THREE.Quaternion(); _qRest = new THREE.Quaternion();
      _qDelta = new THREE.Quaternion(); _qHalf = new THREE.Quaternion();
      _axis = new THREE.Vector3(); _fLocal = new THREE.Vector3(); _v3 = new THREE.Vector3();
    }
    var rig = state.rig;
    for (var key in state.sides) {
      var s = state.sides[key], sd = s.sd, rest = rig.rest;
      s.foreBone.getWorldPosition(_tE);
      s.foreBone.getWorldQuaternion(_qFo);
      s.handBone.getWorldPosition(_tW);
      s.shBone.getWorldQuaternion(_qSh);
      // relative pose rotation (forearm in shoulder space) vs rest
      _qPose.copy(_qSh).invert().multiply(_qFo);
      _qRest.copy(rest[sd.sh].q).invert().multiply(rest[sd.fo].q);
      _qDelta.copy(_qPose).multiply(_qRest.clone().invert());
      if (_qDelta.w < 0) { _qDelta.x *= -1; _qDelta.y *= -1; _qDelta.z *= -1; _qDelta.w *= -1; }
      // rest forearm direction in shoulder-local frame
      _fLocal.set(s.info.W.x - s.info.E.x, s.info.W.y - s.info.E.y, s.info.W.z - s.info.E.z);
      _fLocal.applyQuaternion(rest[sd.sh].q.clone().invert()).normalize();
      var tw = 2 * Math.atan2(
        _qDelta.x * _fLocal.x + _qDelta.y * _fLocal.y + _qDelta.z * _fLocal.z, _qDelta.w);
      // world forearm axis (elbow -> wrist), rotate by half the twist
      _axis.set(_tW.x - _tE.x, _tW.y - _tE.y, _tW.z - _tE.z);
      if (_axis.lengthSq() < 1e-12) { tw = 0; } else { _axis.normalize(); }
      _qHalf.setFromAxisAngle(_axis, tw * 0.5);
      s.helper.quaternion.copy(_qHalf).multiply(_qFo);
      if (s.helper.parent === state.model) s.helper.position.copy(_tE);
      else { _v3.copy(_tE); s.helper.parent.worldToLocal(_v3); s.helper.position.copy(_v3); }
      s.helper.scale.copy(s.foreBone.scale);
      s.twist = tw;
    }
    state.axisReady = true;
  }

  window.MBElbowTools = {
    refineWeights: refineElbowWeights,
    setupCorrectives: setupCorrectives,
    update: update,
    setupTwistHelpers: setupTwistHelpers,
    updateTwistHelpers: updateTwistHelpers,
    BAND_LO: BAND_LO, BAND_HI: BAND_HI, BASE_AMP: BASE_AMP
  };
})();
