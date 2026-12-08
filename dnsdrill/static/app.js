/* DNS 修复演练台前端逻辑（原生 JS，无构建依赖）。
 * 所有判定以服务端 /api 为准；本文件中的回绕计算仅用于输入预演。 */
(function () {
  'use strict';

  var MOD = 4294967296;          // 2^32
  var MAX_FWD = 2147483647;      // 2^31 - 1

  var FALLBACK_SLAVES = [
    { id: 's1', name: '从站 ns2', address: '10.20.0.2:53', serial: 2026120701, answer: '10.0.0.99', enabled: true },
    { id: 's2', name: '从站 ns3', address: '10.20.0.3:53', serial: 2026120601, answer: '10.0.0.99', enabled: true },
    { id: 's3', name: '从站 ns4（未启用）', address: '10.20.0.4:53', serial: 2026120501, answer: '10.0.0.99', enabled: false }
  ];

  var session = null;

  // ---------- 工具 ----------
  function $(id) { return document.getElementById(id); }
  function esc(v) {
    return String(v == null ? '' : v).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }
  function wrapDelta(oldS, newS) {
    var d = (Number(newS) - Number(oldS)) % MOD;
    if (d < 0) d += MOD;
    return d;
  }
  function inWindow(d) { return d >= 1 && d <= MAX_FWD; }
  function fmtTime(ts) {
    try { return new Date(ts * 1000).toLocaleTimeString('zh-CN', { hour12: false }); }
    catch (e) { return ''; }
  }
  function toast(msg, kind) {
    var t = $('toast');
    t.textContent = msg;
    t.className = 'toast' + (kind === 'error' ? ' error' : kind === 'ok' ? ' ok' : '');
    t.hidden = false;
    clearTimeout(toast._timer);
    toast._timer = setTimeout(function () { t.hidden = true; }, 3200);
  }
  function scrollToEl(el) {
    if (el && typeof el.scrollIntoView === 'function') {
      try { el.scrollIntoView({ behavior: 'smooth', block: 'start' }); } catch (e) { el.scrollIntoView(); }
    }
  }
  function showError(el, msg) { el.textContent = msg; el.hidden = false; }
  function hideError(el) { el.hidden = true; el.textContent = ''; }

  async function api(path, options) {
    var opts = Object.assign({ headers: { 'Content-Type': 'application/json' } }, options || {});
    var res = await fetch(path, opts);
    var data = null;
    try { data = await res.json(); } catch (e) { /* 非 JSON */ }
    if (!res.ok) {
      var err = new Error((data && data.error) || ('HTTP ' + res.status));
      err.data = data; err.status = res.status;
      throw err;
    }
    return data;
  }

  function parseSerialInput(raw) {
    var text = String(raw == null ? '' : raw).trim();
    if (!text) return { ok: false, error: '请输入新序列号' };
    var n;
    if (/^0x[0-9a-f]+$/i.test(text)) n = parseInt(text, 16);
    else if (/^\d+$/.test(text)) n = Number(text);
    else return { ok: false, error: '序列号必须是 0..4294967295 的十进制整数（或 0x 十六进制）' };
    if (!Number.isInteger(n) || n < 0 || n > 4294967295) {
      return { ok: false, error: '序列号超出 32 位无符号范围 0..4294967295' };
    }
    return { ok: true, value: n };
  }

  // ---------- 录入表单：从站行 ----------
  function renderSlaveRows(slaves) {
    var box = $('slave-forms');
    box.innerHTML = slaves.map(function (s, i) {
      var idx = i + 1;
      return '' +
        '<div class="slave-form" data-id="' + esc(s.id || ('s' + idx)) + '">' +
          '<div class="slave-head">' +
            '<span class="slave-tag">从站 ' + idx + '</span>' +
            '<strong>' + esc(s.name || ('从站 ' + idx)) + '</strong>' +
            '<label class="enable"><input type="checkbox" class="enable-check" ' +
              (s.enabled === false ? '' : 'checked') + '> 启用该从站</label>' +
          '</div>' +
          '<div class="grid grid-4">' +
            '<label class="field"><span>名称</span><input class="slave-name" type="text" value="' + esc(s.name || '') + '"></label>' +
            '<label class="field"><span>站点地址</span><input class="slave-address" type="text" value="' + esc(s.address || '') + '" placeholder="10.0.0.2:53 或 ns2.example"></label>' +
            '<label class="field"><span>SOA 序列号</span><input class="slave-serial" type="text" inputmode="numeric" value="' + esc(s.serial) + '"></label>' +
            '<label class="field"><span>当前应答 A 地址</span><input class="slave-answer" type="text" value="' + esc(s.answer || '') + '" placeholder="10.0.0.66"></label>' +
          '</div>' +
        '</div>';
    }).join('');
  }

  function fillForm(preset) {
    var form = $('setup-form');
    form.elements.zone.value = preset.zone || '';
    form.elements.record.value = preset.record || '';
    form.elements.target_answer.value = preset.target_answer || '';
    form.elements.stale_answer.value = preset.stale_answer || '';
    form.elements.max_publishes.value = (preset.quota && preset.quota.max_publishes != null) ? preset.quota.max_publishes : 2;
    form.elements.max_repulls.value = (preset.quota && preset.quota.max_repulls != null) ? preset.quota.max_repulls : 1;
    form.elements.p_name.value = (preset.primary && preset.primary.name) || '';
    form.elements.p_address.value = (preset.primary && preset.primary.address) || '';
    form.elements.p_serial.value = (preset.primary && preset.primary.serial != null) ? preset.primary.serial : '';
    renderSlaveRows(preset.slaves || FALLBACK_SLAVES);
    hideError($('setup-error'));
  }

  function collectConfig() {
    var form = $('setup-form');
    var rows = Array.prototype.slice.call(document.querySelectorAll('.slave-form'));
    var slaves = rows.map(function (row, i) {
      return {
        id: row.dataset.id || ('s' + (i + 1)),
        enabled: row.querySelector('.enable-check').checked,
        name: row.querySelector('.slave-name').value.trim(),
        address: row.querySelector('.slave-address').value.trim(),
        serial: row.querySelector('.slave-serial').value.trim(),
        answer: row.querySelector('.slave-answer').value.trim()
      };
    }).filter(function (s) { return s.enabled; });
    return {
      zone: form.elements.zone.value.trim(),
      record: form.elements.record.value.trim(),
      target_answer: form.elements.target_answer.value.trim(),
      stale_answer: form.elements.stale_answer.value.trim(),
      quota: {
        max_publishes: Number(form.elements.max_publishes.value),
        max_repulls: Number(form.elements.max_repulls.value)
      },
      primary: {
        name: form.elements.p_name.value.trim(),
        address: form.elements.p_address.value.trim(),
        serial: form.elements.p_serial.value.trim()
      },
      slaves: slaves
    };
  }

  // ---------- 渲染：态势表 / 额度 ----------
  function lastOutcomeMap(state) {
    var map = {};
    (state.history || []).forEach(function (ev) {
      var d = ev.data || {};
      if (ev.kind === 'publish' && Array.isArray(d.results)) {
        d.results.forEach(function (r) { map[r.id] = r; });
      } else if (ev.kind === 'repull' && d.result) {
        map[d.result.id] = d.result;
      }
    });
    return map;
  }

  function statusOf(s, state) {
    if (s.answer === state.target_answer) return { cls: 'status-ok', text: '已返回主站地址' };
    if (state.stale_answer && s.answer === state.stale_answer) return { cls: 'status-stale', text: '仍返回旧地址' };
    return { cls: 'status-other', text: '非主站地址' };
  }

  function outcomeHtml(r) {
    if (!r) return '<span class="faint">尚无操作</span>';
    if (r.kind || r.mode === 'axfr-full-zone') {
      return '<span class="outcome-tag accept">AXFR 重拉</span><span>' + esc(r.reason_text || '') + '</span>';
    }
    var tagCls = r.reason === 'accepted' ? 'accept' : r.reason === 'missed-notify' ? 'missed' : 'reject';
    var tagText = r.reason === 'accepted' ? '已换区' : r.reason === 'missed-notify' ? '漏收' : '回绕拒收';
    return '<span class="outcome-tag ' + tagCls + '">' + tagText + '</span>' +
      '<span class="reason-text">' + esc(r.reason_text || '') + '</span>';
  }

  function renderStations(state) {
    var map = lastOutcomeMap(state);
    var rows = [{
      id: 'primary', role: 'primary', name: state.primary.name, address: state.primary.address,
      serial: state.primary.serial, answer: state.primary.answer, last: null
    }].concat(state.slaves.map(function (s) {
      return {
        id: s.id, role: 'slave', name: s.name, address: s.address,
        serial: s.serial, answer: s.answer, last: map[s.id]
      };
    }));

    $('stations-tbody').innerHTML = rows.map(function (r) {
      var isPrimary = r.role === 'primary';
      var status = isPrimary
        ? { cls: 'status-ok', text: '主站（基准）' }
        : statusOf(r, state);
      var rowCls = isPrimary ? 'row-ok' : (status.cls === 'status-ok' ? 'row-ok' : 'row-stale');
      var answerCls = (r.answer === state.target_answer) ? 'answer-ok' : 'answer-old';
      return '<tr class="' + rowCls + '">' +
        '<td><div class="station-name"><span class="role-pill role-' + r.role + '">' +
          (isPrimary ? '主站' : '从站') + '</span>' + esc(r.name) + '</div></td>' +
        '<td>' + esc(r.address) + '</td>' +
        '<td class="serial-cell">' + r.serial + '</td>' +
        '<td class="answer-cell ' + answerCls + '">' + esc(r.answer) + '</td>' +
        '<td><span class="status-pill ' + status.cls + '">' + status.text + '</span></td>' +
        '<td class="last-outcome">' + (isPrimary ? '<span class="faint">备份恢复后的当前区</span>' : outcomeHtml(r.last)) + '</td>' +
      '</tr>';
    }).join('');

    $('session-id').textContent = '会话 ' + state.session_id + ' · ' + state.fqdn;
    $('rb-target').textContent = state.target_answer;
    $('rb-target-2').textContent = state.target_answer;
  }

  function renderQuota(state) {
    function chip(label, used, max, unit) {
      var pct = max > 0 ? Math.min(100, Math.round(used / max * 100)) : (used > 0 ? 100 : 0);
      var fillCls = used >= max ? 'full' : (pct >= 50 ? 'warn' : '');
      var exhausted = used >= max;
      return '<div class="quota-chip' + (exhausted ? ' exhausted' : '') + '">' +
        '<div class="q-label">' + label + '</div>' +
        '<div class="q-value">' + used + ' <span class="faint">/ ' + max + ' ' + unit + '</span></div>' +
        '<div class="quota-track"><div class="quota-fill ' + fillCls + '" style="width:' + pct + '%"></div></div>' +
      '</div>';
    }
    $('quota-meter').innerHTML =
      chip('普通发布（改主站号 + NOTIFY）', state.used.publishes, state.quota.max_publishes, '轮') +
      chip('整区重拉（AXFR）', state.used.repulls, state.quota.max_repulls, '次');

    $('counts-panel').innerHTML =
      '<div class="count-card used-pub"><div class="cc-label">两类操作统计 · 普通发布已用</div>' +
        '<div class="cc-num">' + state.used.publishes + ' <small>/ 限额 ' + state.quota.max_publishes + ' 轮</small></div></div>' +
      '<div class="count-card used-rep"><div class="cc-label">两类操作统计 · 整区重拉已用</div>' +
        '<div class="cc-num">' + state.used.repulls + ' <small>/ 限额 ' + state.quota.max_repulls + ' 次</small></div></div>';
  }

  function renderGoalBanner(state) {
    var box = $('goal-banner');
    var staleN = state.plan.stuck_slaves.length;
    if (state.plan.goal_met) {
      box.innerHTML = '<div class="goal-banner success"><span class="goal-icon">✅</span>' +
        '<div><div>演练完成：所有从站均返回主站地址 ' + esc(state.target_answer) + '。</div>' +
        '<div style="font-weight:400;font-size:.85rem;margin-top:2px">共执行普通发布 ' +
        state.used.publishes + ' 轮、整区重拉 ' + state.used.repulls + ' 次。可继续用漏收/无解样例反复演练。</div></div></div>';
    } else if (!state.plan.feasible) {
      var names = state.plan.stuck_slaves.map(function (s) { return esc(s.name) + '（' + esc(s.answer) + '）'; }).join('、');
      box.innerHTML = '<div class="goal-banner stuck"><span class="goal-icon">⛔</span>' +
        '<div><div>当前额度与回绕窗口下无解：仍返回旧地址的从站：' + names + '。</div>' +
        '<div style="font-weight:400;font-size:.85rem;margin-top:2px">系统保留各站当前序列号与应答，未做自动变更；可新建会话提高额度或调整序列号基线。</div></div></div>';
    } else {
      box.innerHTML = '<div class="goal-banner running"><span class="goal-icon">🛠️</span>' +
        '<div><div>修复进行中：还有 ' + staleN + ' 台从站未返回主站地址。</div>' +
        '<div style="font-weight:400;font-size:.85rem;margin-top:2px">下方方案已按当前实况与剩余额度续排；可按建议一步执行，或自行改号并模拟漏收。</div></div></div>';
    }
  }

  // ---------- 渲染：方案 ----------
  function renderPlan(state) {
    var plan = state.plan;
    var body = $('plan-body');
    var html = '';

    var summaryCls = plan.goal_met ? 'ok' : (plan.feasible ? 'info' : 'bad');
    html += '<div class="plan-summary ' + summaryCls + '">' + esc(plan.summary) + '</div>';

    if (!plan.feasible && !plan.goal_met) {
      html += '<ul class="stuck-list">' + plan.stuck_slaves.map(function (s) {
        return '<li><span class="status-pill status-stale">仍返回旧地址</span>' +
          '<strong>' + esc(s.name) + '</strong><span class="faint">' + esc(s.address) + '</span>' +
          '<span class="mono">serial=' + s.serial + '</span>' +
          '<span class="mono">answer=' + esc(s.answer) + '</span></li>';
      }).join('') + '</ul>';
      html += '<p class="hint">建议：新建演练会话并把额度设到上限（普通发布 2 轮、整区重拉 1 次），' +
        '或在真实处置中先核对各站 SOA 基线，必要时对上述从站执行整区重拉。</p>';
    }

    if (plan.steps && plan.steps.length) {
      html += '<div class="plan-steps">' + plan.steps.map(function (st) {
        var isRepull = st.op === 'repull';
        var chips = '';
        if (isRepull) {
          chips = '<span class="meta-chip cost">消耗 整区重拉 ×1</span>';
        } else {
          chips = '<span class="meta-chip">新序列号 <b>' + st.serial + '</b></span>' +
            '<span class="meta-chip cost">消耗 普通发布 ×1</span>';
          (st.expect || []).forEach(function (e) {
            chips += '<span class="meta-chip" style="color:' + (e.accept ? 'var(--ok)' : 'var(--bad)') + '">' +
              esc(e.name) + ' Δ=' + e.delta + (e.accept ? ' ✓' : ' ✗') + '</span>';
          });
        }
        var runBtn = isRepull
          ? '<button class="btn btn-warn btn-sm" data-run="repull" data-slave="' + esc(st.slave_id) + '">执行此步</button>'
          : '<button class="btn btn-primary btn-sm" data-run="publish" data-serial="' + st.serial + '">执行此步（通知全送达）</button>';
        return '<div class="plan-step ' + (isRepull ? 'kind-repull' : 'kind-publish') + '">' +
          '<div class="ps-index">' + st.seq + '</div>' +
          '<div class="ps-body"><h4>' + esc(st.title) + '</h4><p>' + esc(st.detail) + '</p>' +
          '<div class="ps-meta">' + chips + '</div></div>' +
          '<div class="ps-actions">' + runBtn + '</div></div>';
      }).join('') + '</div>';
      html += '<p class="hint">方案计数：本序列共需普通发布 <strong>' + plan.counts.publishes +
        '</strong> 轮、整区重拉 <strong>' + plan.counts.repulls + '</strong> 次；' +
        '剩余额度：发布 ' + plan.remaining.publishes + ' 轮、重拉 ' + plan.remaining.repulls + ' 次。' +
        '若执行时勾选漏收，系统会在下一步按实况重新续排。</p>';
    } else if (plan.goal_met) {
      html += '<div class="plan-summary ok">无需更多操作 —— 目标已达成。</div>';
    }
    body.innerHTML = html;
  }

  // ---------- 渲染：执行面板（漏收勾选 / 重拉选择 / 预演） ----------
  function renderOpPanels(state) {
    // 漏收勾选
    $('miss-list').innerHTML = state.slaves.map(function (s) {
      return '<label class="miss-item"><input type="checkbox" class="miss-check" value="' + esc(s.id) + '">' +
        '<span>' + esc(s.name) + '（' + esc(s.address) + '）</span>' +
        '<span class="mi-serial">serial ' + s.serial + ' → 新号待填</span></label>';
    }).join('');

    // 重拉下拉
    var sel = $('repull-slave');
    var prev = sel.value;
    sel.innerHTML = state.slaves.map(function (s) {
      var aligned = s.answer === state.target_answer;
      return '<option value="' + esc(s.id) + '">' + esc(s.name) + ' · ' + esc(s.address) +
        ' · serial ' + s.serial + ' · 应答 ' + esc(s.answer) + (aligned ? '（已对齐）' : '') + '</option>';
    }).join('');
    if (prev && state.slaves.some(function (s) { return s.id === prev; })) sel.value = prev;

    var pubDisabled = state.used.publishes >= state.quota.max_publishes;
    var repDisabled = state.used.repulls >= state.quota.max_repulls;
    $('btn-publish').disabled = pubDisabled;
    $('btn-repull').disabled = repDisabled;
    $('pub-serial').placeholder = pubDisabled ? '发布额度已用完' : '例如 101（回绕窗口内）';

    renderPublishPreview();
  }

  function selectedMissIds() {
    return Array.prototype.slice.call(document.querySelectorAll('.miss-check:checked')).map(function (c) { return c.value; });
  }

  function renderPublishPreview() {
    if (!session) return;
    var hint = $('pub-hint');
    var preview = $('pub-preview');
    var raw = $('pub-serial').value;
    var parsed = parseSerialInput(raw);

    if (!raw.trim()) {
      hint.className = 'serial-hint';
      hint.textContent = '填入新序列号后，这里会按主站当前号校验回绕窗口，并预演每台从站的接收结果。';
      preview.innerHTML = '';
      return;
    }
    if (!parsed.ok) {
      hint.className = 'serial-hint bad';
      hint.textContent = '✗ ' + parsed.error;
      preview.innerHTML = '';
      return;
    }
    var x = parsed.value;
    var dP = wrapDelta(session.primary.serial, x);
    if (inWindow(dP)) {
      hint.className = 'serial-hint good';
      hint.textContent = '✓ 主站改号合法：' + session.primary.serial + ' → ' + x +
        '，回绕 Δ=' + dP + '，在 1..' + MAX_FWD + ' 内。';
    } else {
      hint.className = 'serial-hint bad';
      hint.textContent = '✗ 主站改号不合法：' + session.primary.serial + ' → ' + x +
        '，回绕 Δ=' + dP + ' 不在 1..' + MAX_FWD + ' 内（Δ=2^31 也不算前进）。';
    }

    var misses = selectedMissIds();
    var rows = session.slaves.map(function (s) {
      var d = wrapDelta(s.serial, x);
      var cls, verdict;
      if (misses.indexOf(s.id) !== -1) { cls = 'preview-miss'; verdict = '模拟漏收 → 不变'; }
      else if (inWindow(d)) { cls = 'preview-accept'; verdict = '接收并换区 ✓'; }
      else { cls = 'preview-reject'; verdict = '回绕拒收 ✗'; }
      return '<tr><td>' + esc(s.name) + '</td><td>' + s.serial + '</td><td>' + d +
        '</td><td class="' + cls + '">' + verdict + '</td></tr>';
    }).join('');
    preview.innerHTML = '<table><thead><tr><th>从站</th><th>当前序列号</th><th>Δ(旧→新)</th><th>预演结果</th></tr></thead><tbody>' +
      rows + '</tbody></table>';

    // 更新漏收行上的序列号提示
    document.querySelectorAll('.miss-item .mi-serial').forEach(function (el, i) {
      var s = session.slaves[i];
      if (s) el.textContent = 'serial ' + s.serial + ' → ' + x;
    });
  }

  // ---------- 渲染：时间线 ----------
  function renderHistory(state) {
    var list = $('history-list');
    if (!state.history.length) { list.innerHTML = '<li class="faint">尚无操作记录。</li>'; return; }
    var items = state.history.slice().reverse().map(function (ev) {
      var resultsHtml = '';
      var d = ev.data || {};
      if (ev.kind === 'publish' && Array.isArray(d.results)) {
        resultsHtml = '<div class="tl-results">' + d.results.map(function (r) {
          var tagCls = r.reason === 'accepted' ? 'accept' : r.reason === 'missed-notify' ? 'missed' : 'reject';
          var tagText = r.reason === 'accepted' ? '已换区' : r.reason === 'missed-notify' ? '漏收' : '拒收';
          return '<div class="tl-result">' +
            '<span class="tl-r-name">' + esc(r.name) + ' <span class="outcome-tag ' + tagCls + '">' + tagText + '</span></span>' +
            '<span class="tl-r-serial">' + r.old_serial + ' → ' + r.serial_after +
              '（入号 ' + r.incoming_serial + '，Δ=' + r.delta + '）</span>' +
            '<span class="tl-r-reason">应答 ' + esc(r.old_answer) + ' → ' + esc(r.answer_after) +
              '<span class="reason-text">' + esc(r.reason_text) + '</span></span>' +
          '</div>';
        }).join('') + '</div>';
      } else if (ev.kind === 'repull' && d.result) {
        var r = d.result;
        resultsHtml = '<div class="tl-results"><div class="tl-result">' +
          '<span class="tl-r-name">' + esc(r.name) + ' <span class="outcome-tag accept">AXFR</span></span>' +
          '<span class="tl-r-serial">' + r.old_serial + ' → ' + r.adopted_serial + '</span>' +
          '<span class="tl-r-reason">应答 ' + esc(r.old_answer) + ' → ' + esc(r.answer_after) +
            '<span class="reason-text">' + esc(r.reason_text) + '</span></span></div></div>';
      }
      return '<li class="timeline-item kind-' + ev.kind + '">' +
        '<div class="tl-head"><span class="tl-seq">#' + ev.seq + '</span>' +
        '<span class="tl-title">' + esc(ev.title) + '</span>' +
        '<span class="tl-time">' + fmtTime(ev.ts) + '</span></div>' +
        '<div class="tl-detail">' + esc(ev.detail) + '</div>' + resultsHtml +
      '</li>';
    }).join('');
    list.innerHTML = items;
  }

  function renderAll(state) {
    session = state;
    $('dashboard').hidden = false;
    renderGoalBanner(state);
    renderQuota(state);
    renderStations(state);
    renderPlan(state);
    renderOpPanels(state);
    renderHistory(state);
  }

  // ---------- 动作 ----------
  async function doCreate(ev) {
    ev.preventDefault();
    hideError($('setup-error'));
    var config = collectConfig();
    if (!config.zone || !config.record || !config.target_answer || !config.primary.name ||
        !config.primary.address || !config.primary.serial) {
      showError($('setup-error'), '请完整填写区名、记录名、主站信息与正确应答地址。');
      return;
    }
    if (!config.slaves.length) {
      showError($('setup-error'), '至少启用一台从站。');
      return;
    }
    var btn = $('btn-create');
    btn.disabled = true;
    try {
      var state = await api('/api/sessions', { method: 'POST', body: JSON.stringify(config) });
      renderAll(state);
      toast('演练会话已创建，续排方案已生成', 'ok');
      scrollToEl($('dashboard'));
    } catch (e) {
      showError($('setup-error'), e.message);
    } finally {
      btn.disabled = false;
    }
  }

  async function doPublish(options) {
    options = options || {};
    hideError($('pub-error'));
    var raw = $('pub-serial').value.trim();
    var parsed = parseSerialInput(raw);
    if (!parsed.ok) { showError($('pub-error'), parsed.error); return; }
    var misses = selectedMissIds();
    var btn = $('btn-publish');
    btn.disabled = true;
    try {
      var state = await api('/api/sessions/' + session.session_id + '/publish', {
        method: 'POST',
        body: JSON.stringify({ serial: parsed.value, misses: misses })
      });
      renderAll(state);
      var last = state.history[state.history.length - 1];
      toast(last ? last.detail : '发布完成', 'ok');
    } catch (e) {
      showError($('pub-error'), e.message + (e.data && e.data.field ? '（字段：' + e.data.field + '）' : ''));
    } finally {
      btn.disabled = false;
      renderOpPanels(session);
    }
  }

  async function doRepull(slaveId) {
    hideError($('repull-error'));
    var sid = slaveId || $('repull-slave').value;
    if (!sid) { showError($('repull-error'), '请选择要整区重拉的从站。'); return; }
    var btn = $('btn-repull');
    btn.disabled = true;
    try {
      var state = await api('/api/sessions/' + session.session_id + '/repull', {
        method: 'POST', body: JSON.stringify({ slave_id: sid })
      });
      renderAll(state);
      toast('整区重拉完成，该从站已对齐主站当前区', 'ok');
    } catch (e) {
      showError($('repull-error'), e.message);
    } finally {
      btn.disabled = false;
      renderOpPanels(session);
    }
  }

  function buildSummaryText(state) {
    var lines = [];
    lines.push('【DNS 主站恢复修复演练 · 结论摘要】');
    lines.push('会话：' + state.session_id + '　区记录：' + state.fqdn);
    lines.push('主站当前应答：' + state.target_answer + '（主站序列号 ' + state.primary.serial + '）');
    lines.push('操作统计：普通发布 ' + state.used.publishes + '/' + state.quota.max_publishes +
      ' 轮；整区重拉 ' + state.used.repulls + '/' + state.quota.max_repulls + ' 次。');
    if (state.plan.goal_met) {
      lines.push('结果：✅ 所有从站均返回主站地址。');
    } else if (state.plan.feasible) {
      lines.push('结果：进行中；续排方案 ' + state.plan.steps.length + ' 步（发布 ' +
        state.plan.counts.publishes + ' 轮、重拉 ' + state.plan.counts.repulls + ' 次）。');
      state.plan.steps.forEach(function (st) {
        if (st.op === 'publish') lines.push('  步骤' + st.seq + '：普通发布新序列号 ' + st.serial);
        else lines.push('  步骤' + st.seq + '：对 ' + st.slave_id + ' 整区重拉');
      });
    } else {
      lines.push('结果：⛔ 剩余额度内无解，仍返回旧地址的从站：');
      state.plan.stuck_slaves.forEach(function (s) {
        lines.push('  - ' + s.name + '（' + s.address + '）serial=' + s.serial + ' 应答=' + s.answer);
      });
      lines.push('各站当前应答已保留，未做自动变更。');
    }
    return lines.join('\n');
  }

  async function copySummary() {
    if (!session) return;
    var text = buildSummaryText(session);
    try {
      await navigator.clipboard.writeText(text);
      toast('结论摘要已复制到剪贴板', 'ok');
    } catch (e) {
      var ta = document.createElement('textarea');
      ta.value = text; document.body.appendChild(ta); ta.select();
      try { document.execCommand('copy'); toast('结论摘要已复制', 'ok'); }
      catch (e2) { toast('复制失败，请手动选择文本', 'error'); }
      document.body.removeChild(ta);
    }
  }

  // ---------- 事件绑定 ----------
  function bind() {
    renderSlaveRows(FALLBACK_SLAVES);

    $('setup-form').addEventListener('submit', doCreate);

    document.querySelectorAll('[data-preset]').forEach(function (btn) {
      btn.addEventListener('click', async function () {
        var name = btn.dataset.preset;
        try {
          var preset = await api('/api/presets/' + encodeURIComponent(name));
          fillForm(preset);
          toast('已载入样例：' + (preset.title || name), 'ok');
          scrollToEl($('setup-card'));
        } catch (e) { toast('载入样例失败：' + e.message, 'error'); }
      });
    });

    $('btn-publish').addEventListener('click', function () { doPublish(); });
    $('btn-repull').addEventListener('click', function () { doRepull(); });
    $('btn-suggest-serial').addEventListener('click', function () {
      if (!session || !session.plan.steps.length) { toast('当前没有建议的发布步骤', 'error'); return; }
      var pubStep = session.plan.steps.filter(function (s) { return s.op === 'publish'; })[0];
      if (!pubStep) { toast('方案中没有普通发布步骤（可使用整区重拉）', 'error'); return; }
      $('pub-serial').value = pubStep.serial;
      renderPublishPreview();
      $('pub-serial').focus();
    });
    $('pub-serial').addEventListener('input', renderPublishPreview);
    $('pub-serial').addEventListener('keydown', function (e) { if (e.key === 'Enter') doPublish(); });
    $('miss-list').addEventListener('change', renderPublishPreview);

    $('plan-body').addEventListener('click', function (e) {
      var btn = e.target.closest('button[data-run]');
      if (!btn || !session) return;
      if (btn.dataset.run === 'publish') {
        $('pub-serial').value = btn.dataset.serial;
        document.querySelectorAll('.miss-check').forEach(function (c) { c.checked = false; });
        renderPublishPreview();
        doPublish();
      } else if (btn.dataset.run === 'repull') {
        doRepull(btn.dataset.slave);
      }
    });

    $('btn-replan').addEventListener('click', async function () {
      if (!session) return;
      try {
        var state = await api('/api/sessions/' + session.session_id);
        renderAll(state);
        toast('已按服务端实况重新规划', 'ok');
      } catch (e) { toast('重新规划失败：' + e.message, 'error'); }
    });

    $('btn-new-session').addEventListener('click', function () {
      scrollToEl($('setup-card'));
      $('setup-form').querySelector('input[name="zone"]').focus();
    });
    $('btn-copy-summary').addEventListener('click', copySummary);
  }

  document.addEventListener('DOMContentLoaded', bind);
})();
