/* Dual-quaternion skinning for body / clothing materials (three.js r147).
 *
 * Linear blend skinning averages bone matrices, which collapses volume when a
 * joint bends (elbow / shoulder / knee creases turn into thin tubes). Blending
 * unit dual quaternions keeps each vertex rigid and preserves volume. Hair
 * ribbons and other pure-translation chains stay on the stock skinning path.
 *
 * Enabled per material with defines.MB_DQS = 1. Disable with ?dqs=0 or
 * window.__MB_DQS = false for A/B comparison.
 */
(function () {
  'use strict';
  var THREE = window.THREE;
  if (!THREE || !THREE.ShaderChunk || THREE.__mbDqsChunks) return;
  THREE.__mbDqsChunks = true;
  var SC = THREE.ShaderChunk;

  var HELPER = [
    '#ifdef MB_DQS',
    'vec4 mbDqQuat( const in mat4 m ) {',
    '  float tr = m[0][0] + m[1][1] + m[2][2];',
    '  if ( tr > 0.0 ) {',
    '    float s = sqrt( tr + 1.0 ) * 2.0;',
    '    return vec4( ( m[1][2] - m[2][1] ) / s, ( m[2][0] - m[0][2] ) / s, ( m[0][1] - m[1][0] ) / s, 0.25 * s );',
    '  }',
    '  if ( m[0][0] > m[1][1] && m[0][0] > m[2][2] ) {',
    '    float s = sqrt( 1.0 + m[0][0] - m[1][1] - m[2][2] ) * 2.0;',
    '    return vec4( 0.25 * s, ( m[1][0] + m[0][1] ) / s, ( m[2][0] + m[0][2] ) / s, ( m[1][2] - m[2][1] ) / s );',
    '  }',
    '  if ( m[1][1] > m[2][2] ) {',
    '    float s = sqrt( 1.0 + m[1][1] - m[0][0] - m[2][2] ) * 2.0;',
    '    return vec4( ( m[1][0] + m[0][1] ) / s, 0.25 * s, ( m[2][1] + m[1][2] ) / s, ( m[2][0] - m[0][2] ) / s );',
    '  }',
    '  float s = sqrt( 1.0 + m[2][2] - m[0][0] - m[1][1] ) * 2.0;',
    '  return vec4( ( m[2][0] + m[0][2] ) / s, ( m[2][1] + m[1][2] ) / s, 0.25 * s, ( m[0][1] - m[1][0] ) / s );',
    '}',
    'vec4 mbDqDual( const in vec4 q, const in vec3 t ) {',
    '  return 0.5 * vec4( q.w * t + cross( t, q.xyz ), -dot( t, q.xyz ) );',
    '}',
    'vec3 mbDqRotate( const in vec4 q, const in vec3 v ) {',
    '  vec3 t = 2.0 * cross( q.xyz, v );',
    '  return v + q.w * t + cross( q.xyz, t );',
    '}',
    'vec4 mbDqBlendQ( vec4 q0, vec4 q1, vec4 q2, vec4 q3, vec4 w ) {',
    '  if ( dot( q1, q0 ) < 0.0 ) q1 = -q1;',
    '  if ( dot( q2, q0 ) < 0.0 ) q2 = -q2;',
    '  if ( dot( q3, q0 ) < 0.0 ) q3 = -q3;',
    '  return w.x * q0 + w.y * q1 + w.z * q2 + w.w * q3;',
    '}',
    '#endif'
  ].join('\n');

  var SKIN_VERTEX = [
    '#ifdef USE_SKINNING',
    '#ifdef MB_DQS',
    '\tmat4 mbM0 = bindMatrixInverse * boneMatX * bindMatrix;',
    '\tmat4 mbM1 = bindMatrixInverse * boneMatY * bindMatrix;',
    '\tmat4 mbM2 = bindMatrixInverse * boneMatZ * bindMatrix;',
    '\tmat4 mbM3 = bindMatrixInverse * boneMatW * bindMatrix;',
    '\tvec4 mbQ0 = mbDqQuat( mbM0 ); vec4 mbD0 = mbDqDual( mbQ0, mbM0[3].xyz );',
    '\tvec4 mbQ1 = mbDqQuat( mbM1 ); vec4 mbD1 = mbDqDual( mbQ1, mbM1[3].xyz );',
    '\tvec4 mbQ2 = mbDqQuat( mbM2 ); vec4 mbD2 = mbDqDual( mbQ2, mbM2[3].xyz );',
    '\tvec4 mbQ3 = mbDqQuat( mbM3 ); vec4 mbD3 = mbDqDual( mbQ3, mbM3[3].xyz );',
    '\tfloat mbS1 = dot( mbQ1, mbQ0 ) < 0.0 ? -1.0 : 1.0;',
    '\tfloat mbS2 = dot( mbQ2, mbQ0 ) < 0.0 ? -1.0 : 1.0;',
    '\tfloat mbS3 = dot( mbQ3, mbQ0 ) < 0.0 ? -1.0 : 1.0;',
    '\tvec4 mbR = skinWeight.x * mbQ0 + mbS1 * skinWeight.y * mbQ1 + mbS2 * skinWeight.z * mbQ2 + mbS3 * skinWeight.w * mbQ3;',
    '\tvec4 mbD = skinWeight.x * mbD0 + mbS1 * skinWeight.y * mbD1 + mbS2 * skinWeight.z * mbD2 + mbS3 * skinWeight.w * mbD3;',
    '\tfloat mbLen = length( mbR );',
    '\tif ( mbLen > 1e-6 ) {',
    '\t\tmbR /= mbLen; mbD /= mbLen;',
    '\t\tvec3 mbT = 2.0 * ( mbR.w * mbD.xyz - mbD.w * mbR.xyz + cross( mbR.xyz, mbD.xyz ) );',
    '\t\ttransformed = mbDqRotate( mbR, transformed ) + mbT;',
    '\t} else {',
    '\t\ttransformed = ( bindMatrixInverse * bindMatrix * vec4( transformed, 1.0 ) ).xyz;',
    '\t}',
    '#else',
    SC.skinning_vertex,
    '#endif',
    '#endif'
  ].join('\n');

  var SKIN_NORMAL = [
    '#ifdef USE_SKINNING',
    '#ifdef MB_DQS',
    '\tmat4 mbNM0 = bindMatrixInverse * boneMatX * bindMatrix;',
    '\tmat4 mbNM1 = bindMatrixInverse * boneMatY * bindMatrix;',
    '\tmat4 mbNM2 = bindMatrixInverse * boneMatZ * bindMatrix;',
    '\tmat4 mbNM3 = bindMatrixInverse * boneMatW * bindMatrix;',
    '\tvec4 mbNR = mbDqBlendQ( mbDqQuat( mbNM0 ), mbDqQuat( mbNM1 ), mbDqQuat( mbNM2 ), mbDqQuat( mbNM3 ), skinWeight );',
    '\tfloat mbNL = length( mbNR );',
    '\tif ( mbNL > 1e-6 ) {',
    '\t\tmbNR /= mbNL;',
    '\t\tobjectNormal = normalize( mbDqRotate( mbNR, objectNormal ) );',
    '\t\t#ifdef USE_TANGENT',
    '\t\t\tobjectTangent = normalize( mbDqRotate( mbNR, objectTangent ) );',
    '\t\t#endif',
    '\t}',
    '#else',
    SC.skinnormal_vertex,
    '#endif',
    '#endif'
  ].join('\n');

  SC.skinning_pars_vertex = SC.skinning_pars_vertex + '\n' + HELPER;
  SC.skinning_vertex = SKIN_VERTEX;
  SC.skinnormal_vertex = SKIN_NORMAL;

  function dqsEnabled() {
    if (typeof window.__MB_DQS === 'boolean') return window.__MB_DQS;
    return true;
  }

  function enableMesh(mesh, material) {
    if (!mesh || !mesh.isSkinnedMesh || !material) return false;
    if (!dqsEnabled()) return false;
    var mats = Array.isArray(material) ? material : [material];
    var any = false;
    for (var i = 0; i < mats.length; i++) {
      var m = mats[i];
      if (!m || !m.isMeshStandardMaterial) continue;
      if (m.userData && m.userData.__mbDqs) continue;
      if (/^hair/i.test(m.name || '')) continue;
      if (!m.userData) m.userData = {};
      m.userData.__mbDqs = true;
      if (!m.defines) m.defines = {};
      m.defines.MB_DQS = 1;
      m.needsUpdate = true;
      any = true;
    }
    return any;
  }

  window.MBDqsSkinning = { enableMesh: enableMesh, installed: true };
})();
