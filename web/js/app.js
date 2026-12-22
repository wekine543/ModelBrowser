(function () {
  'use strict';

  var token = window.__MB_TOKEN__ || '';
  var bridge = (window.chrome && window.chrome.webview) ? window.chrome.webview : null;
  var $ = function (id) { return document.getElementById(id); };

  // Compatibility: /#/model/<id> jumps to the dedicated viewer page.
  var hashMatch = location.hash.match(/^#\/model\/([^/?#]+)/);
  if (hashMatch) {
    location.replace('/view/' + encodeURIComponent(decodeURIComponent(hashMatch[1])));
    return;
  }

  var UI_KEY = 'mb_lib_ui_v1';
  var ui = { q: '', sort: 'imported', source: 'all', tab: 'models' };
  var pendingScroll = 0;
  try {
    var saved = JSON.parse(sessionStorage.getItem(UI_KEY) || 'null');
    if (saved && typeof saved === 'object') {
      ui.q = typeof saved.q === 'string' ? saved.q : '';
      ui.sort = saved.sort === 'name' || saved.sort === 'size' ? saved.sort : 'imported';
      ui.source = saved.source === 'glb' || saved.source === 'p2c' ? saved.source : 'all';
      ui.tab = saved.tab === 'motions' ? 'motions' : 'models';
      pendingScroll = typeof saved.scroll === 'number' ? saved.scroll : 0;
    }
  } catch (e) { /* storage blocked */ }

  var models = [];
  var motions = [];
  var counts = { all: 0, glb: 0, p2c: 0 };
  var jobs = [];
  var jobsTimer = 0;
  var modelsReloadTimer = 0;
  var queueCollapsed = false;
  var dupPromptId = null;
  var modalHandle = null;
  var toastTimer = 0;

  function api(path, opts) {
    opts = opts || {};
    opts.headers = Object.assign({ 'X-MB-Token': token }, opts.headers || {});
    return fetch(path, opts).then(function (r) {
      return r.json().catch(function () { return null; }).then(function (j) {
        if (!r.ok) {
          var err = new Error((j && j.error) || ('HTTP ' + r.status));
          err.status = r.status;
          throw err;
        }
        return j;
      });
    });
  }

  function fmtBytes(n) {
    if (typeof n !== 'number' || !isFinite(n)) return '';
    if (n < 1024) return n + ' B';
    if (n < 1048576) return (n / 1024).toFixed(1) + ' KB';
    if (n < 1073741824) return (n / 1048576).toFixed(1) + ' MB';
    return (n / 1073741824).toFixed(2) + ' GB';
  }

  function fmtCount(n) {
    if (typeof n !== 'number' || !isFinite(n)) return '0';
    if (n >= 1000000) return (n / 1000000).toFixed(2) + 'M';
    return Math.round(n).toLocaleString('en-US');
  }

  function fmtDate(iso) {
    if (!iso) return '';
    var d = new Date(iso);
    if (isNaN(d.getTime())) return '';
    var p = function (x) { return (x < 10 ? '0' : '') + x; };
    return d.getFullYear() + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate()) + ' ' + p(d.getHours()) + ':' + p(d.getMinutes());
  }

  function fmtElapsed(sec) {
    if (!isFinite(sec) || sec < 0) sec = 0;
    if (sec < 60) return sec.toFixed(1) + ' 秒';
    return Math.floor(sec / 60) + ' 分 ' + Math.floor(sec % 60) + ' 秒';
  }

  function escapeHtml(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }

  function toast(msg) {
    var el = $('toast');
    el.textContent = msg;
    el.classList.add('show');
    if (toastTimer) clearTimeout(toastTimer);
    toastTimer = setTimeout(function () { el.classList.remove('show'); }, 2600);
  }

  function saveUi(withScroll) {
    try {
      sessionStorage.setItem(UI_KEY, JSON.stringify({
        q: ui.q,
        sort: ui.sort,
        source: ui.source,
        tab: ui.tab,
        scroll: withScroll ? (window.scrollY || 0) : 0
      }));
    } catch (e) { /* ignore */ }
  }

  // ------------------------------------------------------------ toolbar --

  function syncToolbar() {
    $('search').value = ui.q;
    $('search').placeholder = ui.tab === 'motions' ? '搜索动作名、来源模型或文件…' : '搜索模型名或源文件名…';
    $('sort').value = ui.sort;
    var btns = $('sourceFilter').querySelectorAll('button');
    for (var i = 0; i < btns.length; i++) {
      btns[i].classList.toggle('on', btns[i].getAttribute('data-src') === ui.source);
    }
  }

  function syncCounts() {
    var map = { all: counts.all || 0, glb: counts.glb || 0, p2c: counts.p2c || 0 };
    var els = $('sourceFilter').querySelectorAll('b[data-c]');
    for (var i = 0; i < els.length; i++) {
      els[i].textContent = String(map[els[i].getAttribute('data-c')] || 0);
    }
  }

  $('search').addEventListener('input', function () {
    ui.q = this.value || '';
    render();
  });
  $('sort').addEventListener('change', function () {
    ui.sort = this.value;
    render();
  });
  $('sourceFilter').addEventListener('click', function (e) {
    var b = e.target.closest ? e.target.closest('button[data-src]') : null;
    if (!b) return;
    ui.source = b.getAttribute('data-src');
    syncToolbar();
    render();
  });
  $('clearFilter').addEventListener('click', function () {
    ui.q = '';
    ui.source = 'all';
    syncToolbar();
    render();
  });

  window.addEventListener('keydown', function (e) {
    if (e.key === 'Escape' && modalHandle && !modalHandle.blocking && !modalHandle.busy) {
      closeModal();
      return;
    }
    if (modalHandle) return;
    if (e.key === '/' && document.activeElement !== $('search')) {
      e.preventDefault();
      $('search').focus();
      $('search').select();
    } else if (e.key === 'Escape' && document.activeElement === $('search')) {
      $('search').blur();
    }
  });

  // --------------------------------------------------------------- modal --

  function isModalOpen() { return modalHandle !== null; }

  function setModalError(msg) { $('modalErr').textContent = msg || ''; }

  function openModal(opts) {
    $('modalTitle').textContent = opts.title || '';
    $('modalErr').textContent = '';
    var body = $('modalBody');
    body.innerHTML = '';
    if (opts.buildBody) opts.buildBody(body);
    else if (opts.text) {
      var p = document.createElement('p');
      p.className = 'modal-text';
      p.textContent = opts.text;
      body.appendChild(p);
    }
    var foot = $('modalFoot');
    foot.innerHTML = '';

    var handle = {
      busy: false,
      blocking: !!opts.blocking,
      setBusy: function (b) {
        handle.busy = b;
        var btns = foot.querySelectorAll('button');
        for (var i = 0; i < btns.length; i++) btns[i].disabled = b;
      },
      close: function () {
        if (modalHandle !== handle) return;
        modalHandle = null;
        $('modalMask').hidden = true;
        $('modalBody').innerHTML = '';
        $('modalFoot').innerHTML = '';
        $('modalErr').textContent = '';
        if (opts.onClose) opts.onClose();
        setTimeout(maybePromptDuplicate, 0);
      }
    };

    (opts.buttons || []).forEach(function (b) {
      var btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'btn ' + (b.kind === 'primary' ? 'primary' : b.kind === 'danger' ? 'danger' : 'ghost');
      if (b.id) btn.id = b.id;
      btn.textContent = b.label;
      btn.addEventListener('click', function () {
        if (handle.busy) return;
        b.onClick(handle);
      });
      foot.appendChild(btn);
    });

    $('modalMask').hidden = false;
    modalHandle = handle;
    if (opts.onOpen) opts.onOpen(handle);
    return handle;
  }

  function closeModal() { if (modalHandle) modalHandle.close(); }

  $('modalMask').addEventListener('mousedown', function (e) {
    if (e.target === this && modalHandle && !modalHandle.blocking && !modalHandle.busy) closeModal();
  });

  // --------------------------------------------------- card model actions --

  function promptRename(m) {
    var input = null;
    openModal({
      title: '重命名模型',
      kind: 'rename',
      buildBody: function (body) {
        var label = document.createElement('label');
        label.className = 'field-label';
        label.textContent = '模型名称';
        input = document.createElement('input');
        input.type = 'text';
        input.className = 'modal-input';
        input.maxLength = 120;
        input.value = m.name || '';
        input.setAttribute('autocomplete', 'off');
        body.appendChild(label);
        body.appendChild(input);
      },
      buttons: [
        { label: '取消', kind: 'ghost', onClick: function (h) { h.close(); } },
        {
          label: '保存', kind: 'primary', id: 'renameSave',
          onClick: function (h) {
            var name = (input.value || '').trim();
            if (!name) { setModalError('名称不能为空'); input.focus(); return; }
            h.setBusy(true);
            api('/api/models/' + encodeURIComponent(m.id) + '/rename', {
              method: 'POST',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({ name: name })
            }).then(function (res) {
              h.setBusy(false);
              h.close();
              toast('已重命名为「' + res.name + '」');
              loadModels(false);
            }).catch(function (e) {
              h.setBusy(false);
              setModalError(e.message);
            });
          }
        }
      ],
      onOpen: function () { if (input) { input.focus(); input.select(); } }
    });
  }

  function promptDelete(m) {
    openModal({
      title: '删除模型',
      kind: 'delete',
      buildBody: function (body) {
        var p1 = document.createElement('p');
        p1.className = 'modal-text';
        p1.textContent = '将把「' + m.name + '」的整个模型文件夹送入 Windows 回收站，模型库中不再显示。';
        var p2 = document.createElement('p');
        p2.className = 'modal-note';
        p2.textContent = '包含：模型文件、缩略图、独立光照配置。回收站里可以找回。';
        body.appendChild(p1);
        body.appendChild(p2);
      },
      buttons: [
        { label: '取消', kind: 'ghost', onClick: function (h) { h.close(); } },
        {
          label: '送入回收站', kind: 'danger', id: 'deleteConfirm',
          onClick: function (h) {
            h.setBusy(true);
            api('/api/models/' + encodeURIComponent(m.id), { method: 'DELETE' })
              .then(function () {
                h.setBusy(false);
                h.close();
                toast('已送入回收站');
                loadModels(false);
              })
              .catch(function (e) {
                h.setBusy(false);
                setModalError(e.message);
              });
          }
        }
      ]
    });
  }

  function regenerateThumbnail(m) {
    api('/api/models/' + encodeURIComponent(m.id) + '/thumbnail', { method: 'POST' })
      .then(function (job) {
        upsertJobs([job]);
        startPolling();
        toast('开始重新生成缩略图');
      })
      .catch(function (e) {
        toast('无法重新生成缩略图：' + e.message);
      });
  }

  // ------------------------------------------- copy / paste material params --

  var MAT_CLIP_KEY = 'mb_mat_clip_v1';

  function clipHairNum(v, lo, hi, fb) {
    v = parseFloat(v);
    if (!isFinite(v)) return fb;
    return Math.round(Math.max(lo, Math.min(hi, v)) * 1000) / 1000;
  }

  function normalizeHairClip(raw) {
    if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return null;
    var curves = {};
    if (raw.curves && typeof raw.curves === 'object' && !Array.isArray(raw.curves)) {
      Object.keys(raw.curves).forEach(function (k) {
        if (!/^\d+$/.test(String(k))) return;
        var arr = raw.curves[k];
        if (!Array.isArray(arr) || arr.length !== 5) return;
        var out = [];
        for (var i = 0; i < 5; i++) {
          var n = parseFloat(arr[i]);
          if (!isFinite(n)) return;
          out.push(Math.round(Math.max(0, Math.min(100, n)) * 10) / 10);
        }
        curves[String(k)] = out;
      });
    }
    return {
      gravity: clipHairNum(raw.gravity, 0, 1e9, 1),
      weight: clipHairNum(raw.weight, 0.1, 1e9, 1),
      air: clipHairNum(raw.air, 0, 1e9, 1),
      swing: clipHairNum(raw.swing, 0, 1e9, 1),
      collide: clipHairNum(raw.collide, 0, 1e9, 0),
      headRadius: clipHairNum(raw.headRadius, 0.2, 1e9, 1),
      bodyRadius: clipHairNum(raw.bodyRadius, 0.2, 1e9, 1),
      curves: curves
    };
  }

  function hairCurveCountOf(hair) {
    return hair && hair.curves ? Object.keys(hair.curves).length : 0;
  }

  function readMatClip() {
    try {
      var c = JSON.parse(localStorage.getItem(MAT_CLIP_KEY) || 'null');
      if (!c || typeof c !== 'object') return null;
      var ov = (c.overrides && typeof c.overrides === 'object') ? c.overrides : {};
      var states = [];
      if (Array.isArray(c.states)) {
        for (var i = 0; i < c.states.length; i++) {
          var st = c.states[i];
          if (!st || typeof st.name !== 'string' || !st.name.trim()) continue;
          var vis = [];
          if (Array.isArray(st.visible)) {
            for (var j = 0; j < st.visible.length; j++) {
              if (typeof st.visible[j] === 'string' && st.visible[j].trim()) vis.push(st.visible[j]);
            }
          }
          if (!vis.length) continue;
          states.push({ name: st.name.trim(), visible: vis });
        }
      }
      var hair = normalizeHairClip(c.hair);
      if (!Object.keys(ov).length && !states.length && !hair) return null;
      return {
        sourceId: c.sourceId,
        sourceName: c.sourceName,
        overrides: ov,
        states: states,
        hair: hair,
        count: Object.keys(ov).length,
        stateCount: states.length,
        hairCurveCount: hairCurveCountOf(hair),
        ts: c.ts
      };
    } catch (e) { /* ignore */ }
    return null;
  }

  function writeMatClip(c) {
    try {
      if (c) localStorage.setItem(MAT_CLIP_KEY, JSON.stringify(c));
      else localStorage.removeItem(MAT_CLIP_KEY);
    } catch (e) { /* ignore */ }
  }

  function copyMaterialParams(m) {
    var id = encodeURIComponent(m.id);
    Promise.all([
      api('/api/models/' + id + '/materials'),
      api('/api/models/' + id + '/viewer-state').catch(function () { return {}; })
    ]).then(function (arr) {
      var cfg = arr[0] || {}, stCfg = arr[1] || {};
      var ov = (cfg.overrides && typeof cfg.overrides === 'object') ? cfg.overrides : {};
      var n = Object.keys(ov).length;
      var states = [];
      if (Array.isArray(stCfg.states)) {
        for (var i = 0; i < stCfg.states.length; i++) {
          var st = stCfg.states[i];
          if (!st || typeof st.name !== 'string' || !st.name.trim()) continue;
          var vis = [];
          if (Array.isArray(st.visible)) {
            for (var j = 0; j < st.visible.length; j++) {
              if (typeof st.visible[j] === 'string' && st.visible[j].trim()) vis.push(st.visible[j]);
            }
          }
          if (!vis.length) continue;
          states.push({ name: st.name.trim(), visible: vis });
        }
      }
      var hair = normalizeHairClip(stCfg.hair);
      var hc = hairCurveCountOf(hair);
      var sn = states.length;
      if (!n && !sn && !hair) {
        toast('「' + (m.name || m.id) + '」没有调整过的材质参数、材质状态或头发物理参数可复制');
        return;
      }
      writeMatClip({
        sourceId: m.id, sourceName: m.name || m.id,
        overrides: ov, states: states, hair: hair,
        count: n, stateCount: sn, hairCurveCount: hc, ts: Date.now()
      });
      var parts = [];
      if (n) parts.push(n + ' 项材质参数');
      if (sn) parts.push(sn + ' 个材质状态');
      if (hair) parts.push('头发物理参数' + (hc ? '（含 ' + hc + ' 条刚性曲线）' : ''));
      toast('已复制「' + (m.name || m.id) + '」的 ' + parts.join('、') + '，到另一个模型上点“粘贴”');
      render();
    }).catch(function (e) {
      toast('复制材质参数失败：' + e.message);
    });
  }

  function pasteMaterialParams(m) {
    var clip = readMatClip();
    if (!clip) { toast('还没有复制的材质参数'); return; }
    if (clip.sourceId === m.id) { toast('请粘贴到另一个模型'); return; }
    api('/api/models/' + encodeURIComponent(m.id) + '/materials/paste', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        version: 1,
        overrides: clip.overrides,
        states: clip.states || [],
        hair: clip.hair || null,
        sourceId: clip.sourceId || null
      })
    }).then(function (res) {
      res = res || {};
      var applied = res.applied || 0;
      var unmatched = Array.isArray(res.unmatched) ? res.unmatched.length : 0;
      var statesApplied = res.statesApplied || 0;
      var statesSkipped = Array.isArray(res.statesSkipped) ? res.statesSkipped : [];
      var name = m.name || m.id;
      var msgs = [];
      if (applied > 0) {
        msgs.push('已粘贴 ' + applied + ' 项材质参数' +
          (unmatched ? '（' + unmatched + ' 项因没有相同材质 ID 已跳过）' : ''));
      } else if (clip.count > 0) {
        msgs.push('没有相同材质 ID，未粘贴材质参数' + (unmatched ? '（' + unmatched + ' 项已跳过）' : ''));
      }
      if (clip.stateCount > 0) {
        if (statesApplied > 0) {
          msgs.push('已套用 ' + statesApplied + ' 个材质状态' +
            (statesSkipped.length ? '（' + statesSkipped.length + ' 个因目标模型没有相同名称材质已跳过）' : ''));
        } else {
          msgs.push(statesSkipped.length + ' 个材质状态因目标模型没有相同名称材质，未套用');
        }
      }
      if (clip.hair) {
        var hCurves = res.hairCurvesApplied || 0;
        var hUn = Array.isArray(res.hairCurvesUnmatched) ? res.hairCurvesUnmatched.length : 0;
        if (res.hairApplied) {
          var ht = '已套用头发物理参数';
          if (hCurves > 0) {
            ht += '和 ' + hCurves + ' 条头发刚性曲线' +
              (hUn ? '（' + hUn + ' 条因目标模型没有相同头发材质已跳过）' : '');
          } else if (clip.hairCurveCount > 0) {
            ht += '（' + hUn + ' 条刚性曲线因目标模型没有相同头发材质已跳过）';
          }
          msgs.push(ht);
        } else if (res.hairSkipped) {
          msgs.push('目标模型没有头发，未套用头发物理参数');
        }
      }
      if (!msgs.length) msgs.push('没有可粘贴的内容');
      toast(msgs.join('，') + ' → 「' + name + '」');
    }).catch(function (e) {
      toast('粘贴材质参数失败：' + e.message);
    });
  }

  // -------------------------------------------------------- duplicate UI --

  function maybePromptDuplicate() {
    if (isModalOpen()) return;
    var job = null;
    for (var i = 0; i < jobs.length; i++) {
      if (jobs[i].status === 'duplicate' && jobs[i].duplicate) { job = jobs[i]; break; }
    }
    if (!job) { dupPromptId = null; return; }
    if (dupPromptId === job.id) return;
    dupPromptId = job.id;
    openModal({
      title: '发现相同模型',
      kind: 'duplicate',
      blocking: true,
      buildBody: function (body) {
        var p1 = document.createElement('p');
        p1.className = 'modal-text';
        p1.textContent = '库中已存在相同的模型文件《' + job.duplicate.modelName + '》。要用「' + job.fileName + '」替换已有模型吗？';
        var p2 = document.createElement('p');
        p2.className = 'modal-note';
        p2.textContent = '替换会保留原模型的名称、位置和专属光照配置，只替换模型文件并重新生成缩略图；取消则本次导入不生效。';
        body.appendChild(p1);
        body.appendChild(p2);
      },
      buttons: [
        {
          label: '取消导入', kind: 'ghost', id: 'dupCancel',
          onClick: function (h) { resolveDuplicate(job.id, 'cancel', h); }
        },
        {
          label: '替换已有', kind: 'primary', id: 'dupReplace',
          onClick: function (h) { resolveDuplicate(job.id, 'replace', h); }
        }
      ],
      onClose: function () { dupPromptId = null; }
    });
  }

  function resolveDuplicate(jobId, action, h) {
    h.setBusy(true);
    api('/api/import/jobs/' + encodeURIComponent(jobId) + '/resolve', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ action: action })
    }).then(function (job) {
      h.setBusy(false);
      h.close();
      upsertJobs([job]);
      startPolling();
      toast(action === 'replace' ? '开始替换已有模型' : '已取消导入');
    }).catch(function (e) {
      h.setBusy(false);
      setModalError(e.message);
    });
  }

  // -------------------------------------------------------- import queue --

  function jobIsActive(j) {
    return j.status === 'queued' || j.status === 'converting' || j.status === 'importing' || j.status === 'thumbnail';
  }

  function jobKey(j) { return j.status + '|' + (j.finishedAt || '') + '|' + (j.warning || '') + '|' + (j.error || ''); }

  function activeCount() {
    var n = 0;
    jobs.forEach(function (j) { if (jobIsActive(j) || j.status === 'duplicate') n++; });
    return n;
  }

  function scheduleModelsReload() {
    if (modelsReloadTimer) clearTimeout(modelsReloadTimer);
    modelsReloadTimer = setTimeout(function () {
      modelsReloadTimer = 0;
      loadModels(false);
      loadMotions(false);
    }, 220);
  }

  function applyJobs(list) {
    var prev = {};
    jobs.forEach(function (j) { prev[j.id] = jobKey(j); });
    jobs = (list || []).slice().sort(function (a, b) {
      return new Date(b.createdAt || 0).getTime() - new Date(a.createdAt || 0).getTime();
    });
    var reload = false;
    jobs.forEach(function (j) {
      if (prev[j.id] === jobKey(j)) return;
      if (j.modelId && (j.status === 'thumbnail' || j.status === 'ready')) reload = true;
      else if (j.kind === 'motion' && j.status === 'ready') reload = true;
    });
    renderQueue();
    if (reload) scheduleModelsReload();
    maybePromptDuplicate();
  }

  function upsertJobs(list) {
    var map = {};
    jobs.forEach(function (j) { map[j.id] = j; });
    (list || []).forEach(function (j) { map[j.id] = j; });
    applyJobs(Object.keys(map).map(function (k) { return map[k]; }));
  }

  function startPolling() {
    if (!jobsTimer) jobsTimer = setInterval(pollJobs, 800);
  }

  function stopPolling() {
    if (jobsTimer) { clearInterval(jobsTimer); jobsTimer = 0; }
  }

  function pollJobs() {
    api('/api/import/jobs').then(function (res) {
      applyJobs(res.jobs || []);
      if (!activeCount()) {
        stopPolling();
        scheduleModelsReload();
      }
    }).catch(function () {
      stopPolling();
    });
  }

  function stageText(j) {
    switch (j.status) {
      case 'queued': return '排队中';
      case 'converting': return '转换 GLB';
      case 'importing': return j.kind === 'motion' ? '写入动作库' : '写入模型库';
      case 'duplicate': return '等待确认';
      case 'thumbnail': return '生成缩略图';
      case 'ready':
        if (j.kind === 'thumbnail') return '缩略图已更新';
        if (j.kind === 'motion') return j.warning ? '动作已存在' : '动作已入库';
        return '导入完成';
      case 'failed': return '失败';
      case 'cancelled': return '已取消';
      default: return j.status || '';
    }
  }

  function cancelJob(j) {
    api('/api/import/jobs/' + encodeURIComponent(j.id) + '/cancel', { method: 'POST' })
      .then(function (job) {
        upsertJobs([job]);
        startPolling();
        toast(job.status === 'cancelled' ? '已取消' : '正在取消…');
      })
      .catch(function (e) {
        toast('取消失败：' + e.message);
        refreshJobs();
      });
  }

  function retryJob(j) {
    api('/api/import/jobs/' + encodeURIComponent(j.id) + '/retry', { method: 'POST' })
      .then(function (job) {
        upsertJobs([job]);
        startPolling();
        toast('已重新加入队列');
      })
      .catch(function (e) {
        toast('重试失败：' + e.message);
        refreshJobs();
      });
  }

  function renderQueue() {
    var panel = $('queuePanel');
    if (!jobs.length) {
      panel.hidden = true;
      $('qList').innerHTML = '';
      return;
    }
    panel.hidden = false;
    panel.classList.toggle('collapsed', queueCollapsed);
    $('qToggle').textContent = queueCollapsed ? '+' : '−';
    var active = 0;
    jobs.forEach(function (j) { if (jobIsActive(j)) active++; });
    $('qCount').textContent = active ? active + ' 个进行中' : jobs.length + ' 项';

    var list = $('qList');
    list.innerHTML = '';
    jobs.forEach(function (j) {
      var row = document.createElement('div');
      row.className = 'q-item st-' + j.status;

      var top = document.createElement('div');
      top.className = 'q-top';
      var dot = document.createElement('span');
      dot.className = 'q-dot';
      var name = document.createElement('span');
      name.className = 'q-name';
      name.textContent = j.fileName || j.modelName || j.id;
      name.title = j.sourcePath || j.fileName || j.modelName || '';
      var stage = document.createElement('span');
      stage.className = 'q-stage';
      stage.textContent = stageText(j);
      top.appendChild(dot);
      top.appendChild(name);
      top.appendChild(stage);
      row.appendChild(top);

      var meta = document.createElement('div');
      meta.className = 'q-meta';
      var nowMs = j.finishedAt ? new Date(j.finishedAt).getTime() : Date.now();
      var elapsed = (nowMs - new Date(j.createdAt).getTime()) / 1000;
      var eSpan = document.createElement('span');
      eSpan.textContent = fmtElapsed(elapsed);
      meta.appendChild(eSpan);
      if (j.size) {
        var sSpan = document.createElement('span');
        sSpan.textContent = fmtBytes(j.size);
        meta.appendChild(sSpan);
      }
      if (j.modelName && j.kind === 'thumbnail') {
        var mSpan = document.createElement('span');
        mSpan.textContent = j.modelName;
        meta.appendChild(mSpan);
      }
      if (j.motionName && j.kind === 'motion') {
        var moSpan = document.createElement('span');
        moSpan.textContent = j.motionName;
        meta.appendChild(moSpan);
      }
      if (j.warning) {
        var w = document.createElement('span');
        w.className = 'q-warn';
        w.textContent = j.warning;
        meta.appendChild(w);
      }
      if (j.error) {
        var er = document.createElement('span');
        er.className = 'q-err';
        er.textContent = j.error;
        meta.appendChild(er);
      }
      row.appendChild(meta);

      var prog = j.status === 'converting' ? j.progress : null;
      if (prog && (prog.label || prog.total > 0)) {
        var pr = document.createElement('div');
        pr.className = 'q-prog';
        var pl = document.createElement('span');
        pl.className = 'q-prog-label';
        pl.textContent = prog.label || '转换中';
        pr.appendChild(pl);
        var pc = document.createElement('span');
        pc.className = 'q-prog-count';
        pc.textContent = prog.total > 0
          ? Math.min(prog.done, prog.total) + ' / ' + prog.total + ' · ' +
            Math.round(Math.max(0, Math.min(1, prog.done / prog.total)) * 100) + '%'
          : '准备中';
        pr.appendChild(pc);
        row.appendChild(pr);
      }

      if (j.status === 'converting' && prog && prog.total > 0) {
        var bar = document.createElement('div');
        bar.className = 'q-bar det';
        var fill = document.createElement('i');
        fill.className = 'fill';
        fill.style.width = Math.max(0, Math.min(100, Math.round((prog.done / prog.total) * 100))) + '%';
        bar.appendChild(fill);
        row.appendChild(bar);
      } else if (jobIsActive(j)) {
        var bar2 = document.createElement('div');
        bar2.className = 'q-bar';
        bar2.appendChild(document.createElement('i'));
        row.appendChild(bar2);
      }

      var canCancel = j.status === 'queued' || j.status === 'converting' || j.status === 'importing' || j.status === 'thumbnail';
      var canRetry = j.status === 'failed' || j.status === 'cancelled';
      if (canCancel || canRetry) {
        var acts = document.createElement('div');
        acts.className = 'q-actions';
        if (canCancel) {
          var bc = document.createElement('button');
          bc.type = 'button';
          bc.className = 'q-btn';
          bc.setAttribute('data-act', 'cancel');
          bc.textContent = '取消';
          bc.addEventListener('click', function () { cancelJob(j); });
          acts.appendChild(bc);
        }
        if (canRetry) {
          var br = document.createElement('button');
          br.type = 'button';
          br.className = 'q-btn primary';
          br.setAttribute('data-act', 'retry');
          br.textContent = '重试';
          br.addEventListener('click', function () { retryJob(j); });
          acts.appendChild(br);
        }
        row.appendChild(acts);
      }
      list.appendChild(row);
    });
  }

  $('qToggle').addEventListener('click', function () {
    queueCollapsed = !queueCollapsed;
    renderQueue();
  });

  function importPaths(items, source) {
    var paths = [];
    (items || []).forEach(function (it) {
      if (it && it.path) paths.push(it.path);
    });
    if (!paths.length) {
      toast('无法读取文件路径，请在 ModelBrowser 桌面窗口内拖入文件');
      return;
    }
    api('/api/import/paths', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ paths: paths })
    }).then(function (res) {
      upsertJobs(res.jobs || []);
      if (activeCount()) startPolling();
      var failed = (res.jobs || []).filter(function (j) { return j.status === 'failed'; }).length;
      if (failed) toast('已收到 ' + paths.length + ' 个文件，其中 ' + failed + ' 个无法导入');
      else toast('已加入导入队列（' + paths.length + ' 个文件）');
    }).catch(function (e) {
      toast('导入请求失败：' + e.message);
    });
  }

  // --------------------------------------------------------------- render --

  function filteredModels() {
    var q = ui.q.trim().toLowerCase();
    var list = models.filter(function (m) {
      if (ui.source !== 'all' && m.sourceType !== ui.source) return false;
      if (q) {
        var hay = ((m.name || '') + '\n' + (m.sourceFile || '')).toLowerCase();
        if (hay.indexOf(q) < 0) return false;
      }
      return true;
    });
    list.sort(function (a, b) {
      if (ui.sort === 'name') return String(a.name || '').localeCompare(String(b.name || ''), 'zh-Hans-CN');
      if (ui.sort === 'size') return ((b.glb && b.glb.bytes) || 0) - ((a.glb && a.glb.bytes) || 0);
      return new Date(b.importedAt || 0).getTime() - new Date(a.importedAt || 0).getTime();
    });
    return list;
  }

  function makePlaceholder() {
    var ph = document.createElement('div');
    ph.className = 'card-ph';
    var ns = 'http://www.w3.org/2000/svg';
    var svg = document.createElementNS(ns, 'svg');
    svg.setAttribute('viewBox', '0 0 64 64');
    svg.setAttribute('width', '46');
    svg.setAttribute('height', '46');
    svg.setAttribute('aria-hidden', 'true');
    var path = document.createElementNS(ns, 'path');
    path.setAttribute('d', 'M32 6l22 12v28L32 58 10 46V18z');
    path.setAttribute('fill', 'none');
    path.setAttribute('stroke', 'currentColor');
    path.setAttribute('stroke-width', '2.4');
    path.setAttribute('stroke-linejoin', 'round');
    var edges = document.createElementNS(ns, 'path');
    edges.setAttribute('d', 'M10 18l22 12 22-12M32 30v28');
    edges.setAttribute('fill', 'none');
    edges.setAttribute('stroke', 'currentColor');
    edges.setAttribute('stroke-width', '2.4');
    edges.setAttribute('stroke-linejoin', 'round');
    svg.appendChild(path);
    svg.appendChild(edges);
    ph.appendChild(svg);
    return ph;
  }

  var ACTION_ICONS = {
    rename: '<svg viewBox="0 0 24 24" width="14" height="14" aria-hidden="true"><path d="M4 20h4l10.5-10.5-4-4L4 16v4z" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round"/><path d="M13.5 6.5l4 4" fill="none" stroke="currentColor" stroke-width="1.8"/></svg>',
    thumb: '<svg viewBox="0 0 24 24" width="14" height="14" aria-hidden="true"><path d="M20 12a8 8 0 1 1-2.3-5.6" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/><path d="M20 4v4.5h-4.5" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round" stroke-linecap="round"/></svg>',
    copy: '<svg viewBox="0 0 24 24" width="14" height="14" aria-hidden="true"><rect x="9" y="9" width="10" height="10" rx="2" fill="none" stroke="currentColor" stroke-width="1.8"/><path d="M15 9V6.5A1.5 1.5 0 0 0 13.5 5h-7A1.5 1.5 0 0 0 5 6.5v7A1.5 1.5 0 0 0 6.5 15H9" fill="none" stroke="currentColor" stroke-width="1.8"/></svg>',
    paste: '<svg viewBox="0 0 24 24" width="14" height="14" aria-hidden="true"><rect x="5" y="5" width="14" height="15" rx="2" fill="none" stroke="currentColor" stroke-width="1.8"/><rect x="9" y="3.5" width="6" height="3" rx="1" fill="none" stroke="currentColor" stroke-width="1.8"/><path d="M9 11h6M9 14.5h6" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/></svg>',
    bgm: '<svg viewBox="0 0 24 24" width="14" height="14" aria-hidden="true"><path d="M9 17.5V5.6l9-1.8v11.6" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round"/><circle cx="6.6" cy="17.6" r="2.6" fill="none" stroke="currentColor" stroke-width="1.8"/><circle cx="15.6" cy="15.4" r="2.6" fill="none" stroke="currentColor" stroke-width="1.8"/></svg>',
    del: '<svg viewBox="0 0 24 24" width="14" height="14" aria-hidden="true"><path d="M4 7h16M9 7V4.8h6V7M6.5 7l.9 12.2h9.2L17.5 7" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round" stroke-linecap="round"/><path d="M10 10.5v5.5M14 10.5v5.5" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"/></svg>'
  };

  function buildCard(m, thumbBusy) {
    var card = document.createElement('div');
    card.className = 'card';
    card.tabIndex = 0;
    card.setAttribute('role', 'link');
    card.setAttribute('aria-label', m.name || m.id);
    card.title = (m.name || '') + (m.sourceFile ? '\n来源：' + m.sourceFile : '');
    function openViewer() {
      saveUi(true);
      location.href = '/view/' + encodeURIComponent(m.id);
    }
    card.addEventListener('click', openViewer);
    card.addEventListener('keydown', function (e) {
      if (e.target !== card) return;
      if (e.key === 'Enter' || e.key === ' ') {
        e.preventDefault();
        openViewer();
      }
    });

    var th = document.createElement('div');
    th.className = 'card-thumb';
    if (m.hasThumbnail) {
      var img = document.createElement('img');
      img.loading = 'lazy';
      img.alt = m.name || '';
      img.src = '/api/models/' + encodeURIComponent(m.id) + '/thumb?t=' + encodeURIComponent(token) +
                '&v=' + encodeURIComponent(String(m.thumbVersion || 0));
      img.addEventListener('error', function () {
        th.classList.add('noimg');
        if (img.parentNode === th) th.removeChild(img);
        th.appendChild(makePlaceholder());
      });
      th.appendChild(img);
    } else {
      th.classList.add('noimg');
      var ph = makePlaceholder();
      var initial = document.createElement('span');
      initial.textContent = String(m.name || '?').trim().charAt(0).toUpperCase() || '?';
      ph.appendChild(initial);
      if (thumbBusy && thumbBusy[m.id]) {
        var note = document.createElement('div');
        note.className = 'card-ph-note';
        note.textContent = '生成缩略图中…';
        ph.appendChild(note);
      }
      th.appendChild(ph);
    }
    card.appendChild(th);

    var actions = document.createElement('div');
    actions.className = 'card-actions';
    function makeAction(act, title, cls) {
      var btn = document.createElement('button');
      btn.type = 'button';
      btn.setAttribute('data-act', act);
      btn.title = title;
      btn.setAttribute('aria-label', title);
      if (cls) btn.className = cls;
      btn.innerHTML = ACTION_ICONS[act];
      btn.addEventListener('click', function (e) {
        e.preventDefault();
        e.stopPropagation();
        if (act === 'rename') promptRename(m);
        else if (act === 'thumb') regenerateThumbnail(m);
        else if (act === 'copy') copyMaterialParams(m);
        else if (act === 'paste') pasteMaterialParams(m);
        else if (act === 'del') promptDelete(m);
      });
      return btn;
    }
    var clip = readMatClip();
    actions.appendChild(makeAction('rename', '重命名'));
    actions.appendChild(makeAction('copy', '复制材质参数、材质状态和头发物理参数'));
    var clipDesc = [];
    if (clip) {
      if (clip.count) clipDesc.push(clip.count + ' 项材质参数');
      if (clip.stateCount) clipDesc.push(clip.stateCount + ' 个材质状态');
      if (clip.hair) clipDesc.push('头发物理参数' + (clip.hairCurveCount ? '（' + clip.hairCurveCount + ' 条刚性曲线）' : ''));
    }
    var pasteBtn = makeAction('paste', clip
      ? (clip.sourceId === m.id ? '请粘贴到其他模型' : '粘贴「' + clip.sourceName + '」：' + (clipDesc.join(' + ') || '配置'))
      : '粘贴材质参数（尚无已复制的内容）');
    if (!clip || clip.sourceId === m.id) pasteBtn.disabled = true;
    actions.appendChild(pasteBtn);
    actions.appendChild(makeAction('thumb', '重新生成缩略图'));
    actions.appendChild(makeAction('del', '删除（送入回收站）', 'del'));
    card.appendChild(actions);

    var body = document.createElement('div');
    body.className = 'card-body';

    var name = document.createElement('div');
    name.className = 'card-name';
    name.textContent = m.name || m.id;
    body.appendChild(name);

    var meta = document.createElement('div');
    meta.className = 'card-meta';

    var isP2c = m.sourceType === 'p2c';
    var badge = document.createElement('span');
    badge.className = 'src-badge ' + (isP2c ? 'p2c' : 'glb');
    badge.textContent = isP2c ? 'VaM' : 'GLB';
    meta.appendChild(badge);

    var glb = m.glb || {};
    if (glb.triangles) {
      var tris = document.createElement('span');
      tris.textContent = fmtCount(glb.triangles) + ' 三角面';
      meta.appendChild(tris);
    }
    if (glb.bytes) {
      var dot = document.createElement('span');
      dot.className = 'dot';
      dot.textContent = '·';
      meta.appendChild(dot);
      var size = document.createElement('span');
      size.textContent = fmtBytes(glb.bytes);
      meta.appendChild(size);
    }
    if (meta.children.length === 1) {
      var dt = document.createElement('span');
      dt.textContent = fmtDate(m.importedAt);
      meta.appendChild(dt);
    }
    body.appendChild(meta);
    card.appendChild(body);
    return card;
  }

  // -------------------------------------------------------- motion library --

  function fmtMotionTime(sec) {
    if (typeof sec !== 'number' || !isFinite(sec) || sec <= 0) return '0 秒';
    if (sec < 60) return sec.toFixed(1) + ' 秒';
    var m = Math.floor(sec / 60);
    var s = sec - m * 60;
    return m + ' 分 ' + (s < 10 ? '0' : '') + s.toFixed(1) + ' 秒';
  }

  function filteredMotions() {
    var q = ui.q.trim().toLowerCase();
    var list = motions.filter(function (m) {
      if (!q) return true;
      var hay = ((m.name || '') + '\n' + (m.sourceModelName || '') + '\n' + (m.sourceFile || '') + '\n' + (m.rigId || '')).toLowerCase();
      return hay.indexOf(q) >= 0;
    });
    list.sort(function (a, b) {
      if (ui.sort === 'name') return String(a.name || '').localeCompare(String(b.name || ''), 'zh-Hans-CN');
      return new Date(b.importedAt || 0).getTime() - new Date(a.importedAt || 0).getTime();
    });
    return list;
  }

  function syncTabs() {
    var isMotion = ui.tab === 'motions';
    var tabs = $('libTabs').querySelectorAll('button[data-tab]');
    for (var i = 0; i < tabs.length; i++) {
      var on = tabs[i].getAttribute('data-tab') === ui.tab;
      tabs[i].classList.toggle('on', on);
      tabs[i].setAttribute('aria-selected', on ? 'true' : 'false');
    }
    $('tabModelCount').textContent = counts.all || 0;
    $('tabMotionCount').textContent = motions.length || 0;
    document.body.classList.toggle('motions-mode', isMotion);
  }

  function promptRenameMotion(m) {
    var input = null;
    openModal({
      title: '重命名动作',
      kind: 'rename-motion',
      buildBody: function (body) {
        var label = document.createElement('label');
        label.className = 'field-label';
        label.textContent = '动作名称';
        input = document.createElement('input');
        input.type = 'text';
        input.className = 'modal-input';
        input.maxLength = 120;
        input.value = m.name || '';
        input.setAttribute('autocomplete', 'off');
        body.appendChild(label);
        body.appendChild(input);
      },
      buttons: [
        { label: '取消', kind: 'ghost', onClick: function (h) { h.close(); } },
        {
          label: '保存', kind: 'primary', id: 'motionRenameSave',
          onClick: function (h) {
            var name = (input.value || '').trim();
            if (!name) { setModalError('名称不能为空'); input.focus(); return; }
            h.setBusy(true);
            api('/api/motions/' + encodeURIComponent(m.id) + '/rename', {
              method: 'POST',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({ name: name })
            }).then(function (res) {
              h.setBusy(false);
              h.close();
              toast('已重命名为「' + res.name + '」');
              loadMotions(false);
            }).catch(function (e) {
              h.setBusy(false);
              setModalError(e.message);
            });
          }
        }
      ],
      onOpen: function () { if (input) { input.focus(); input.select(); } }
    });
  }

  function promptDeleteMotion(m) {
    openModal({
      title: '删除动作',
      kind: 'delete-motion',
      buildBody: function (body) {
        var p1 = document.createElement('p');
        p1.className = 'modal-text';
        p1.textContent = '将把「' + m.name + '」的整个动作文件夹送入 Windows 回收站，动作库和查看页「动作库」中不再显示。';
        var p2 = document.createElement('p');
        p2.className = 'modal-note';
        p2.textContent = '不会影响任何模型；回收站里可以找回。';
        body.appendChild(p1);
        body.appendChild(p2);
      },
      buttons: [
        { label: '取消', kind: 'ghost', onClick: function (h) { h.close(); } },
        {
          label: '送入回收站', kind: 'danger', id: 'motionDeleteConfirm',
          onClick: function (h) {
            h.setBusy(true);
            api('/api/motions/' + encodeURIComponent(m.id), { method: 'DELETE' })
              .then(function () {
                h.setBusy(false);
                h.close();
                toast('已送入回收站');
                loadMotions(false);
              })
              .catch(function (e) {
                h.setBusy(false);
                setModalError(e.message);
              });
          }
        }
      ]
    });
  }

  // ------------------------------------------------------- motion BGM --
  var BGM_AUDIO_RX = /\.(mp3|wav|ogg|m4a|aac|flac|opus|weba)$/i;
  var BGM_MAX_BYTES = 200 * 1024 * 1024;
  var bgmPickTarget = null;

  function isAudioFile(file) {
    return !!file && BGM_AUDIO_RX.test(file.name || '');
  }

  function audioRejectReason(file) {
    if (!isAudioFile(file)) return '仅支持常见音乐文件（mp3 / wav / ogg / m4a / aac / flac）';
    if (file.size > BGM_MAX_BYTES) return '音乐文件过大（上限 200 MB）';
    return '';
  }

  function bindBgm(m, file) {
    if (!m || !file) return;
    var bad = audioRejectReason(file);
    if (bad) { toast(bad); return; }
    var mid = m.id;
    var title = m.name || '动作';
    toast('正在绑定背景音乐…');
    file.arrayBuffer().then(function (buf) {
      return api('/api/motions/' + encodeURIComponent(mid) + '/bgm?name=' + encodeURIComponent(file.name || '音乐'), {
        method: 'POST',
        headers: { 'Content-Type': file.type || 'application/octet-stream' },
        body: buf
      });
    }).then(function (rec) {
      toast('已将「' + ((rec && rec.bgmName) || file.name) + '」绑定为「' + title + '」的背景音乐');
      loadMotions(false);
    }).catch(function (e) {
      toast('绑定音乐失败：' + e.message);
    });
  }

  function unbindBgm(m) {
    if (!m) return;
    api('/api/motions/' + encodeURIComponent(m.id) + '/bgm', { method: 'DELETE' }).then(function () {
      toast('已解除「' + (m.name || '动作') + '」的背景音乐');
      loadMotions(false);
    }).catch(function (e) {
      toast('解除背景音乐失败：' + e.message);
    });
  }

  function promptReplaceBgm(m, file) {
    var bad = audioRejectReason(file);
    if (bad) { toast(bad); return; }
    openModal({
      title: '替换背景音乐',
      kind: 'replace-bgm',
      text: '「' + (m.name || '动作') + '」已绑定背景音乐「' + (m.bgmName || m.bgmFile || '') +
        '」。是否用「' + (file.name || '新音乐') + '」替换？',
      buttons: [
        { label: '保留原音乐', kind: 'ghost', onClick: function (h) { h.close(); } },
        {
          label: '替换', kind: 'primary', id: 'bgmReplace',
          onClick: function (h) { h.close(); bindBgm(m, file); }
        }
      ]
    });
  }

  function handleCardBgmDrop(card, file) {
    var id = card && card.getAttribute ? card.getAttribute('data-motion-id') : '';
    var m = null;
    for (var i = 0; i < motions.length; i++) {
      if (motions[i].id === id) { m = motions[i]; break; }
    }
    if (!m) return;
    var bad = audioRejectReason(file);
    if (bad) { toast(bad); return; }
    if (m.bgmFile) promptReplaceBgm(m, file);
    else bindBgm(m, file);
  }

  function pickBgmForMotion(m) {
    var inp = $('bgmFilePick');
    if (!inp) return;
    bgmPickTarget = m;
    inp.value = '';
    inp.click();
  }

  (function initBgmPicker() {
    var inp = $('bgmFilePick');
    if (!inp) return;
    inp.addEventListener('change', function () {
      var f = inp.files && inp.files[0];
      var m = bgmPickTarget;
      bgmPickTarget = null;
      if (!f || !m) return;
      if (m.bgmFile) promptReplaceBgm(m, f);
      else bindBgm(m, f);
    });
  })();

  function buildMotionCard(m) {
    var card = document.createElement('article');
    card.className = 'card motion-card';
    card.dataset.motionId = m.id;
    card.title = (m.name || '') + (m.sourceFile ? '\n来源文件：' + m.sourceFile : '') +
      (m.sourceModelName ? '\n来源模型：' + m.sourceModelName : '');

    var cover = document.createElement('div');
    cover.className = 'motion-cover';
    cover.innerHTML = '<svg viewBox="0 0 24 24" width="34" height="34" aria-hidden="true"><path d="M8 5.5v13l11-6.5z" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linejoin="round"/></svg>';
    var dur = document.createElement('span');
    dur.className = 'motion-dur';
    dur.textContent = fmtMotionTime(m.duration);
    cover.appendChild(dur);
    card.appendChild(cover);

    var actions = document.createElement('div');
    actions.className = 'card-actions';
    function actBtn(act, title, cls) {
      var btn = document.createElement('button');
      btn.type = 'button';
      btn.setAttribute('data-act', act);
      btn.title = title;
      btn.setAttribute('aria-label', title);
      if (cls) btn.className = cls;
      btn.innerHTML = ACTION_ICONS[act];
      btn.addEventListener('click', function (e) {
        e.preventDefault();
        e.stopPropagation();
        if (act === 'rename') promptRenameMotion(m);
        else if (act === 'bgm') pickBgmForMotion(m);
        else if (act === 'del') promptDeleteMotion(m);
      });
      return btn;
    }
    actions.appendChild(actBtn('bgm', m.bgmFile
      ? '更换背景音乐「' + (m.bgmName || m.bgmFile) + '」（也可把音乐拖到卡片上）'
      : '绑定背景音乐（也可把音乐拖到卡片上）'));
    actions.appendChild(actBtn('rename', '重命名动作'));
    actions.appendChild(actBtn('del', '删除（送入回收站）', 'del'));
    card.appendChild(actions);

    var body = document.createElement('div');
    body.className = 'card-body';
    var name = document.createElement('div');
    name.className = 'card-name';
    name.textContent = m.name || m.id;
    body.appendChild(name);

    var meta = document.createElement('div');
    meta.className = 'card-meta';
    var badge = document.createElement('span');
    badge.className = 'src-badge motion';
    badge.textContent = m.origin === 'glb' ? '模型提取' : '动作';
    meta.appendChild(badge);
    if (m.frames) {
      var fr = document.createElement('span');
      fr.textContent = m.frames + ' 帧';
      meta.appendChild(fr);
    }
    if (m.duration) {
      var dot = document.createElement('span');
      dot.className = 'dot';
      dot.textContent = '·';
      meta.appendChild(dot);
      var du = document.createElement('span');
      du.textContent = fmtMotionTime(m.duration);
      meta.appendChild(du);
    }
    body.appendChild(meta);

    var meta2 = document.createElement('div');
    meta2.className = 'card-meta';
    if (m.sourceModelName) {
      var src = document.createElement('span');
      src.textContent = '来自模型：' + m.sourceModelName;
      meta2.appendChild(src);
    } else if (m.sourceFile) {
      var sf = document.createElement('span');
      sf.textContent = m.sourceFile;
      meta2.appendChild(sf);
    }
    var dt = document.createElement('span');
    dt.textContent = fmtDate(m.importedAt);
    meta2.appendChild(dt);
    body.appendChild(meta2);

    if (m.bgmFile) {
      var bgm = document.createElement('div');
      bgm.className = 'motion-bgm';
      bgm.title = '已绑定背景音乐：' + (m.bgmName || m.bgmFile) + '\n把其他音乐拖到卡片上可替换';
      var note = document.createElement('span');
      note.className = 'motion-bgm-note';
      note.textContent = '♪';
      note.setAttribute('aria-hidden', 'true');
      var bgmName = document.createElement('span');
      bgmName.className = 'motion-bgm-name';
      bgmName.textContent = m.bgmName || m.bgmFile;
      var bgmX = document.createElement('button');
      bgmX.type = 'button';
      bgmX.className = 'motion-bgm-x';
      bgmX.title = '解除背景音乐';
      bgmX.setAttribute('aria-label', '解除背景音乐');
      bgmX.textContent = '×';
      bgmX.addEventListener('click', function (e) {
        e.preventDefault();
        e.stopPropagation();
        unbindBgm(m);
      });
      bgm.appendChild(note);
      bgm.appendChild(bgmName);
      bgm.appendChild(bgmX);
      body.appendChild(bgm);
    }

    card.appendChild(body);
    return card;
  }

  function renderMotions() {
    var list = filteredMotions();
    var grid = $('motionGrid');
    grid.innerHTML = '';
    $('libSub').textContent = motions.length
      ? '共 ' + motions.length + ' 个动作' + (list.length !== motions.length ? ' · 当前显示 ' + list.length + ' 个' : '') +
        ' · 动作独立保存在本地 data\\motions 文件夹，可在任意旧格式 CUA 模型查看页套用 · 把音乐拖到动作卡片上可绑定背景音乐'
      : '还没有动作';

    if (!motions.length) {
      $('motionEmpty').hidden = false;
      return;
    }
    if (!list.length) {
      $('noMatch').hidden = false;
      return;
    }
    grid.hidden = false;
    var frag = document.createDocumentFragment();
    list.forEach(function (m) { frag.appendChild(buildMotionCard(m)); });
    grid.appendChild(frag);
  }

  function renderModels() {
    var list = filteredModels();
    var grid = $('grid');
    grid.innerHTML = '';

    syncCounts();
    $('libSub').textContent = counts.all
      ? '共 ' + counts.all + ' 个模型' + (list.length !== counts.all ? ' · 当前显示 ' + list.length + ' 个' : '') +
        ' · 数据保存在本地 data\\models 文件夹'
      : '还没有模型';

    if (!models.length) {
      $('empty').hidden = false;
      return;
    }
    if (!list.length) {
      $('noMatch').hidden = false;
      return;
    }
    grid.hidden = false;

    var thumbBusy = {};
    jobs.forEach(function (j) {
      if (j.modelId && j.status === 'thumbnail') thumbBusy[j.modelId] = true;
    });

    var frag = document.createDocumentFragment();
    list.forEach(function (m) { frag.appendChild(buildCard(m, thumbBusy)); });
    grid.appendChild(frag);
  }

  function loadMotions(restoreScroll) {
    return api('/api/motions').then(function (res) {
      motions = Array.isArray(res.motions) ? res.motions : [];
      render();
      if (restoreScroll && pendingScroll > 0) {
        var y = pendingScroll;
        pendingScroll = 0;
        requestAnimationFrame(function () { window.scrollTo(0, y); });
      }
    }).catch(function (e) {
      if (ui.tab === 'motions') $('libSub').textContent = '读取动作库失败：' + e.message;
    });
  }

  function render() {
    var isMotion = ui.tab === 'motions';
    $('libTitle').textContent = isMotion ? '动作库' : '模型库';
    $('grid').hidden = true;
    $('empty').hidden = true;
    $('motionGrid').hidden = true;
    $('motionEmpty').hidden = true;
    $('noMatch').hidden = true;
    $('noMatch').querySelector('h2').textContent = isMotion ? '没有匹配的动作' : '没有匹配的模型';
    $('noMatch').querySelector('p').textContent = isMotion ? '换个关键词试试。' : '换个关键词，或者切回「全部」来源。';
    syncTabs();
    if (isMotion) renderMotions();
    else renderModels();
  }

  function loadModels(restoreScroll) {
    return api('/api/models').then(function (res) {
      models = Array.isArray(res.items) ? res.items : [];
      counts = res.counts || { all: models.length, glb: 0, p2c: 0 };
      render();
      if (restoreScroll && pendingScroll > 0) {
        var y = pendingScroll;
        pendingScroll = 0;
        requestAnimationFrame(function () { window.scrollTo(0, y); });
      }
    }).catch(function (e) {
      $('libSub').textContent = '读取模型库失败：' + e.message;
    });
  }

  function refreshJobs() {
    return api('/api/import/jobs').then(function (res) {
      applyJobs(res.jobs || []);
      if (activeCount()) startPolling();
    }).catch(function () { /* ignore */ });
  }

  // Keep the library page in sync when jobs are started elsewhere (API or a
  // second window) and pick up after the active poll loop has stopped.
  function backgroundPoll() {
    if (jobsTimer) return;
    api('/api/import/jobs').then(function (res) {
      applyJobs(res.jobs || []);
      if (activeCount()) startPolling();
    }).catch(function () { /* ignore */ });
  }

  // -------------------------------------------------------------- status --

  api('/api/health').then(function (h) {
    var bar = document.querySelector('.statusbar');
    bar.classList.add('ok');
    $('statusText').textContent = '本地服务 127.0.0.1:' + h.port + ' · ' + h.version;
    $('dataPath').textContent = h.dataRoot || '';
  }).catch(function (e) {
    var bar = document.querySelector('.statusbar');
    bar.classList.add('bad');
    $('statusText').textContent = '本地服务连接失败：' + e.message;
  });

  // ------------------------------------------------------- import inputs --

  function requestPick() {
    if (bridge) bridge.postMessage({ type: 'pickFiles' });
    else toast('请在 ModelBrowser 桌面窗口内使用导入');
  }
  $('pickBtn').addEventListener('click', requestPick);
  $('emptyPick').addEventListener('click', requestPick);
  if ($('motionPick')) $('motionPick').addEventListener('click', requestPick);
  $('settingsBtn').addEventListener('click', openSettings);
  $('libTabs').addEventListener('click', function (e) {
    var btn = e.target && e.target.closest ? e.target.closest('button[data-tab]') : null;
    if (!btn) return;
    var tab = btn.getAttribute('data-tab') === 'motions' ? 'motions' : 'models';
    if (tab === ui.tab) return;
    ui.tab = tab;
    syncToolbar();
    saveUi(false);
    window.scrollTo(0, 0);
    render();
  });

  var veil = $('dropVeil');
  var dragDepth = 0;
  var dropCard = null;

  function motionCardAtPoint(e) {
    if (ui.tab !== 'motions') return null;
    if (typeof e.clientX !== 'number' || typeof document.elementFromPoint !== 'function') return null;
    var el = document.elementFromPoint(e.clientX, e.clientY);
    return el && el.closest ? el.closest('.motion-card') : null;
  }

  function setDropCard(card) {
    if (dropCard === card) return;
    if (dropCard) dropCard.classList.remove('drop-hover');
    dropCard = card;
    if (dropCard) dropCard.classList.add('drop-hover');
  }

  window.addEventListener('dragenter', function (e) {
    e.preventDefault();
    dragDepth++;
    var card = motionCardAtPoint(e);
    if (card) {
      setDropCard(card);
      veil.classList.remove('show');
    } else {
      veil.classList.add('show');
    }
  });
  window.addEventListener('dragover', function (e) {
    e.preventDefault();
    var card = motionCardAtPoint(e);
    if (card) {
      setDropCard(card);
      veil.classList.remove('show');
    } else {
      setDropCard(null);
      if (dragDepth > 0) veil.classList.add('show');
    }
    if (e.dataTransfer) e.dataTransfer.dropEffect = 'copy';
  });
  window.addEventListener('dragleave', function (e) {
    e.preventDefault();
    dragDepth = Math.max(0, dragDepth - 1);
    if (dragDepth === 0) {
      setDropCard(null);
      veil.classList.remove('show');
    }
  });
  window.addEventListener('drop', function (e) {
    e.preventDefault();
    var card = dropCard || motionCardAtPoint(e);
    dragDepth = 0;
    setDropCard(null);
    veil.classList.remove('show');
    var files = e.dataTransfer && e.dataTransfer.files;
    if (!files || !files.length) return;
    if (card) {
      handleCardBgmDrop(card, files[0]);
      return;
    }
    if (bridge && typeof bridge.postMessageWithAdditionalObjects === 'function') {
      try {
        bridge.postMessageWithAdditionalObjects({ type: 'dropFiles' }, Array.prototype.slice.call(files));
        return;
      } catch (err) { /* fall through */ }
    }
    toast('请在 ModelBrowser 桌面窗口内拖入文件');
  });

  if (bridge) {
    bridge.addEventListener('message', function (e) {
      var msg = e.data;
      if (typeof msg === 'string') {
        try { msg = JSON.parse(msg); } catch (err) { return; }
      }
      if (!msg || typeof msg !== 'object') return;
      if (msg.type === 'paths') importPaths(msg.items || [], msg.source || '');
    });
    bridge.postMessage({ type: 'ready' });
  }

  // ------------------------------------------------------------- settings --

  function settingField(labelText, inputEl, wide) {
    var wrap = document.createElement('div');
    wrap.className = 'set-field' + (wide ? ' wide' : '');
    var lab = document.createElement('label');
    lab.textContent = labelText;
    if (inputEl.id) lab.setAttribute('for', inputEl.id);
    wrap.appendChild(lab);
    wrap.appendChild(inputEl);
    return wrap;
  }

  function makeTextInput(id, type, value, attrs) {
    var el = document.createElement('input');
    el.id = id;
    el.type = type;
    el.className = 'set-input';
    el.value = value === null || value === undefined ? '' : String(value);
    el.setAttribute('autocomplete', 'off');
    if (attrs) {
      for (var k in attrs) {
        if (Object.prototype.hasOwnProperty.call(attrs, k)) el.setAttribute(k, attrs[k]);
      }
    }
    return el;
  }

  function openSettings() {
    api('/api/settings').then(function (st) {
      var s = st.settings || {};
      var d = st.detected || {};
      var fields = {};
      var defaults = {
        setPythonPath: '', setBrowserPath: '', setDataDir: '',
        setHairDensity: 10, setHairPoints: 48, setHairWidth: 0,
        setHairChainsMax: 48, setHairBonesPerChain: 12, setMaxTexSize: 2048,
        setIdleTimeout: 300, setMaxTimeout: 900, setMirrorX: true, setTexFlip: true, setSmoothEdges: true
      };
      function num(id, value, attrs) {
        fields[id] = makeTextInput(id, 'number', value, attrs);
        return fields[id];
      }
      function txt(id, value, attrs) {
        fields[id] = makeTextInput(id, 'text', value, attrs);
        return fields[id];
      }
      function chk(id, value) {
        var el = document.createElement('input');
        el.id = id;
        el.type = 'checkbox';
        el.checked = !!value;
        fields[id] = el;
        return el;
      }

      function build(body) {
        var sec1 = document.createElement('div');
        sec1.className = 'set-sec';
        var t1 = document.createElement('div');
        t1.className = 'set-sec-title';
        t1.textContent = 'VaM 转换（.assetbundle → GLB）';
        sec1.appendChild(t1);
        var grid = document.createElement('div');
        grid.className = 'set-grid';
        grid.appendChild(settingField('Python 路径', txt('setPythonPath', s.pythonPath || '', { placeholder: '留空自动探测（python.exe 完整路径）' }), true));
        var det = document.createElement('div');
        det.className = 'set-hint';
        det.id = 'setPythonDetect';
        det.style.gridColumn = '1 / -1';
        det.innerHTML = '当前生效：<b>' + escapeHtml(d.python || '未找到 Python 3') + '</b>' +
          (d.pythonAuto ? '（自动探测：' + escapeHtml(d.pythonAuto) + '）' : '') +
          (d.python ? '' : ' <span class="set-hint-warn">未找到可用 Python 3，.assetbundle 转换会失败</span>');
        grid.appendChild(det);
        grid.appendChild(settingField('头发细分密度（每根引导发束的发丝数，1～40）', num('setHairDensity', s.hairDensity, { min: 1, max: 40, step: 1 })));
        grid.appendChild(settingField('发丝采样点数（4～96，越大越顺滑）', num('setHairPoints', s.hairPoints, { min: 4, max: 96, step: 1 })));
        grid.appendChild(settingField('发丝宽度 mm（0 = 自动）', num('setHairWidth', s.hairWidth, { min: 0, max: 5, step: 0.05 })));
        grid.appendChild(settingField('每簇头发骨骼数（4～32，越大弯曲越细腻；重新导入模型后生效）', num('setHairBonesPerChain', s.hairBonesPerChain, { min: 4, max: 32, step: 1 })));
        grid.appendChild(settingField('头发最多骨链数（8～192，越大相邻发束越独立；重新导入模型后生效）', num('setHairChainsMax', s.hairChainsMax, { min: 8, max: 192, step: 1 })));
        grid.appendChild(settingField('贴图最大边长（像素，256～8192，越小越省显存）', num('setMaxTexSize', s.maxTexSize, { min: 256, max: 8192, step: 256 })));
        var smoothWrap = document.createElement('div');
        smoothWrap.className = 'set-field';
        smoothWrap.style.gridColumn = '1 / -1';
        var smoothLab = document.createElement('label');
        smoothLab.className = 'set-check';
        smoothLab.appendChild(chk('setSmoothEdges', s.smoothEdges));
        smoothLab.appendChild(document.createTextNode('曲面平滑（自动细分皮肤/衣物，减少低模轮廓折线）'));
        smoothWrap.appendChild(smoothLab);
        grid.appendChild(smoothWrap);
        grid.appendChild(settingField('无进度超时（秒，10～3600）', num('setIdleTimeout', s.convertIdleTimeoutSec, { min: 10, max: 3600, step: 10 })));
        grid.appendChild(settingField('最长时限（秒，30～7200）', num('setMaxTimeout', s.convertMaxTimeoutSec, { min: 30, max: 7200, step: 10 })));
        var chkWrap = document.createElement('div');
        chkWrap.className = 'set-field';
        var chkLabel = document.createElement('label');
        chkLabel.textContent = '方向与贴图';
        chkWrap.appendChild(chkLabel);
        var c1 = document.createElement('label');
        c1.className = 'set-check';
        c1.appendChild(chk('setMirrorX', s.mirrorX));
        c1.appendChild(document.createTextNode('镜像 X 轴（适配 Blender 右手系）'));
        var c2 = document.createElement('label');
        c2.className = 'set-check';
        c2.appendChild(chk('setTexFlip', s.texFlip));
        c2.appendChild(document.createTextNode('贴图上下翻转'));
        chkWrap.appendChild(c1);
        chkWrap.appendChild(c2);
        grid.appendChild(chkWrap);
        sec1.appendChild(grid);
        body.appendChild(sec1);

        var sec2 = document.createElement('div');
        sec2.className = 'set-sec';
        var t2 = document.createElement('div');
        t2.className = 'set-sec-title';
        t2.textContent = '缩略图渲染';
        sec2.appendChild(t2);
        var grid2 = document.createElement('div');
        grid2.className = 'set-grid';
        grid2.appendChild(settingField('浏览器路径（Chrome / Edge，留空自动探测）',
          txt('setBrowserPath', s.browserPath || '', { placeholder: '留空自动探测' }), true));
        var det2 = document.createElement('div');
        det2.className = 'set-hint';
        det2.id = 'setBrowserDetect';
        det2.style.gridColumn = '1 / -1';
        det2.innerHTML = '当前生效：<b>' + escapeHtml(d.browser || '未找到 Chrome / Edge') + '</b>' +
          (d.browserAuto ? '（自动探测：' + escapeHtml(d.browserAuto) + '）' : '');
        grid2.appendChild(det2);
        sec2.appendChild(grid2);
        body.appendChild(sec2);

        var secBg = document.createElement('div');
        secBg.className = 'set-sec';
        var tBg = document.createElement('div');
        tBg.className = 'set-sec-title';
        tBg.textContent = '查看页';
        secBg.appendChild(tBg);
        var gridBg = document.createElement('div');
        gridBg.className = 'set-grid';
        (function () {
          var wrap = document.createElement('div');
          wrap.className = 'set-bg';
          var pick = document.createElement('input');
          pick.type = 'color';
          pick.id = 'setBgColor';
          pick.className = 'set-color';
          var initHex = /^#[0-9a-fA-F]{6}$/.test(s.viewerBackground || '') ? String(s.viewerBackground).toLowerCase() : '';
          pick.value = initHex || '#1b2029';
          pick.dataset.gradient = initHex ? '' : '1';
          var valTxt = document.createElement('span');
          valTxt.className = 'set-bg-val';
          var clr = document.createElement('button');
          clr.type = 'button';
          clr.className = 'set-bg-clr';
          clr.textContent = '使用内置渐变';
          clr.title = '不指定颜色，恢复查看页默认的深色渐变背景';
          function syncBg() {
            var grad = pick.dataset.gradient === '1';
            valTxt.textContent = grad ? '内置深色渐变（默认）' : pick.value;
            clr.disabled = grad;
          }
          pick.addEventListener('input', function () {
            pick.dataset.gradient = '';
            syncBg();
          });
          clr.addEventListener('click', function () {
            pick.dataset.gradient = '1';
            syncBg();
          });
          wrap.appendChild(pick);
          wrap.appendChild(valTxt);
          wrap.appendChild(clr);
          fields.setBgColor = pick;
          fields.__syncBg = syncBg;
          syncBg();
          gridBg.appendChild(settingField('查看页默认背景色', wrap, true));
        })();
        var hintBg = document.createElement('div');
        hintBg.className = 'set-hint';
        hintBg.style.gridColumn = '1 / -1';
        hintBg.textContent = '没有单独设置背景色的模型都使用这个默认值；每个模型可在查看页右侧「光照 / 材质」面板里单独设置背景色，并随时「跟随默认」。';
        gridBg.appendChild(hintBg);
        secBg.appendChild(gridBg);
        body.appendChild(secBg);

        var sec3 = document.createElement('div');
        sec3.className = 'set-sec';
        var t3 = document.createElement('div');
        t3.className = 'set-sec-title';
        t3.textContent = '数据目录';
        sec3.appendChild(t3);
        var grid3 = document.createElement('div');
        grid3.className = 'set-grid';
        grid3.appendChild(settingField('数据文件夹（留空 = 程序旁的 data\\）',
          txt('setDataDir', s.dataDir || '', { placeholder: '留空使用 ' + (st.dataRoot || '') }), true));
        var hint3 = document.createElement('div');
        hint3.className = 'set-hint';
        hint3.id = 'setDataHint';
        hint3.style.gridColumn = '1 / -1';
        hint3.innerHTML = '当前数据目录：<b>' + escapeHtml(st.dataRoot || '') + '</b>' +
          (st.dataRootPending ? '<br><span class="set-hint-warn">已设置新目录，下次启动 ModelBrowser 后生效：' + escapeHtml(st.dataRootPending) + '</span>' : '') +
          '<br>设置保存在：' + escapeHtml(st.settingsPath || '');
        grid3.appendChild(hint3);
        sec3.appendChild(grid3);
        body.appendChild(sec3);
      }

      function applyDefaults() {
        for (var k in defaults) {
          if (!Object.prototype.hasOwnProperty.call(defaults, k)) continue;
          var el = fields[k];
          if (!el) continue;
          if (el.type === 'checkbox') el.checked = defaults[k];
          else el.value = String(defaults[k]);
        }
        if (fields.setBgColor) {
          fields.setBgColor.dataset.gradient = '1';
          if (fields.__syncBg) fields.__syncBg();
        }
      }

      var modal = $('modalMask').querySelector('.modal');
      openModal({
        title: '设置',
        kind: 'settings',
        buildBody: function (body) {
          body.classList.add('set-body');
          build(body);
        },
        buttons: [
          {
            label: '恢复默认', kind: 'ghost', id: 'settingsReset',
            onClick: function () { applyDefaults(); setModalError(''); }
          },
          {
            label: '取消', kind: 'ghost', onClick: function (h) { h.close(); }
          },
          {
            label: '保存', kind: 'primary', id: 'settingsSave',
            onClick: function (h) {
              var payload = {
                pythonPath: fields.setPythonPath.value.trim(),
                browserPath: fields.setBrowserPath.value.trim(),
                dataDir: fields.setDataDir.value.trim(),
                hairDensity: parseInt(fields.setHairDensity.value, 10),
                hairPoints: parseInt(fields.setHairPoints.value, 10),
                hairWidth: parseFloat(fields.setHairWidth.value),
                hairChainsMax: parseInt(fields.setHairChainsMax.value, 10),
                hairBonesPerChain: parseInt(fields.setHairBonesPerChain.value, 10),
                maxTexSize: parseInt(fields.setMaxTexSize.value, 10),
                smoothEdges: fields.setSmoothEdges.checked,
                mirrorX: fields.setMirrorX.checked,
                texFlip: fields.setTexFlip.checked,
                convertIdleTimeoutSec: parseInt(fields.setIdleTimeout.value, 10),
                convertMaxTimeoutSec: parseInt(fields.setMaxTimeout.value, 10),
                viewerBackground: fields.setBgColor && fields.setBgColor.dataset.gradient !== '1'
                  ? String(fields.setBgColor.value || '').toLowerCase() : ''
              };
              if (isNaN(payload.hairDensity) || isNaN(payload.hairPoints) || isNaN(payload.maxTexSize) ||
                  isNaN(payload.hairChainsMax) || isNaN(payload.hairBonesPerChain) ||
                  isNaN(payload.convertIdleTimeoutSec) || isNaN(payload.convertMaxTimeoutSec)) {
                setModalError('请填写有效的整数（头发密度 / 采样点数 / 骨骼数 / 骨链数 / 贴图边长 / 超时秒数）');
                return;
              }
              if (isNaN(payload.hairWidth)) payload.hairWidth = 0;
              h.setBusy(true);
              setModalError('');
              api('/api/settings', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(payload)
              }).then(function (res) {
                h.setBusy(false);
                h.close();
                var pending = res && res.dataRootPending;
                toast(pending ? '设置已保存，数据目录将在重启后生效' : '设置已保存');
              }).catch(function (e) {
                h.setBusy(false);
                setModalError(e.message);
              });
            }
          }
        ],
        onClose: function () {
          $('modalBody').classList.remove('set-body');
          if (modal) modal.style.width = '';
        }
      });
      if (modal) modal.style.width = 'min(560px, 100%)';
    }).catch(function (e) {
      toast('读取设置失败：' + e.message);
    });
  }

  // ----------------------------------------------------------------- boot --

  syncToolbar();
  loadModels(true);
  loadMotions(true);
  refreshJobs();
  setInterval(backgroundPoll, 2000);
  window.addEventListener('pageshow', function (e) {
    if (e.persisted) {
      loadModels(false);
      loadMotions(false);
      refreshJobs();
    }
  });
})();
