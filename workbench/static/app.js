(() => {
  const $ = (id) => document.getElementById(id);

  let liveActive = false;
  let mockRunning = false;
  let trackingEnabled = true;
  let trajRecording = false;
  let trajPlaying = false;
  let trajPollTimer = null;
  let limitsData = null;
  let probeRunning = false;
  let probePollTimer = null;
  let depthPollTimer = null;
  let fsPollTimer = null;
  let lastDetData = null;
  let lastImgBox = null;
  let latestServoPwm = [1500, 2100, 1500, 900, 1500, 1500];
  let frameMeta = { width: 4, height: 3, rotation: 0 };
  let frameLoopTimer = null;
  let recordPollTimer = null;
  let lastBlobUrl = null;

  async function api(path, opts = {}) {
    const res = await fetch(path, {
      cache: 'no-store',
      headers: opts.body ? { 'Content-Type': 'application/json' } : undefined,
      ...opts,
      body: opts.body ? JSON.stringify(opts.body) : undefined,
    });
    return await res.json();
  }

  function showModal(title, htmlContent) {
    $('modal-title').textContent = title;
    $('modal-body').innerHTML = htmlContent;
    $('modal-backdrop').classList.remove('hidden');
  }

  function closeModal() {
    $('modal-backdrop').classList.add('hidden');
    $('modal-body').innerHTML = '';
  }

  $('modal-close').onclick = closeModal;
  $('modal-backdrop').onclick = (e) => {
    if (e.target === $('modal-backdrop')) closeModal();
  };

  function escapeHtml(str) {
    return String(str).replace(/[&<>"']/g, (c) => ({
      '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
    }[c]));
  }

  // ------------------------------------------------------------------ Layout preview
  function layoutPreview() {
    const img = $('live-img');
    const wrap = $('viewport-wrap');
    if (img.classList.contains('hidden')) return;
    const W = wrap.clientWidth, H = wrap.clientHeight;
    if (!W || !H) return;
    const sel = $('sel-rotation').value;
    const r = sel === 'auto' ? (((frameMeta.rotation || 0) % 360 + 360) % 360) : Number(sel);
    const iw = frameMeta.width || img.naturalWidth || 4;
    const ih = frameMeta.height || img.naturalHeight || 3;
    const rw = (r === 90 || r === 270) ? ih : iw;
    const rh = (r === 90 || r === 270) ? iw : ih;
    const s = Math.min(W / rw, H / rh);
    img.style.width = (iw * s) + 'px';
    img.style.height = (ih * s) + 'px';
    img.style.transform = `rotate(${r}deg)`;
    const dispW = rw * s;
    const dispH = rh * s;
    const left = (W - dispW) / 2;
    const top = (H - dispH) / 2;
    lastImgBox = { left, top, width: dispW, height: dispH };
    const svg = $('det-overlay');
    if (svg) {
      svg.style.left = left + 'px';
      svg.style.top = top + 'px';
      svg.style.width = dispW + 'px';
      svg.style.height = dispH + 'px';
      renderDetectionOverlay(lastDetData);
    }
  }
  window.addEventListener('resize', layoutPreview);
  $('sel-rotation').onchange = layoutPreview;
  $('chk-box60').onchange = () => {
    $('box60-overlay').classList.toggle('hidden', !$('chk-box60').checked);
  };
  if ($('chk-det-box')) {
    $('chk-det-box').onchange = () => renderDetectionOverlay(lastDetData);
  }

  function renderDetectionOverlay(det) {
    const svg = $('det-overlay');
    const badge = $('det-badge');
    if (!svg) return;
    const show = !$('chk-det-box') || $('chk-det-box').checked;
    if (!show || !lastImgBox || $('live-img').classList.contains('hidden')) {
      svg.classList.add('hidden');
      return;
    }
    if (!det || !det.ok || !det.data) {
      svg.classList.add('hidden');
      if (badge) {
        badge.textContent = '识别框: 未连K40(8091)';
        badge.className = 'badge badge-muted';
      }
      return;
    }
    const d = det.data;
    const dw = Number(d.width || 0);
    const dh = Number(d.height || 0);
    if (!dw || !dh) {
      svg.classList.add('hidden');
      return;
    }
    svg.setAttribute('viewBox', `0 0 ${dw} ${dh}`);
    svg.classList.remove('hidden');

    if (!d.visible || !Array.isArray(d.bbox) || d.bbox.length !== 4) {
      svg.innerHTML = '';
      if (badge) {
        badge.textContent = '识别: 搜索商品中';
        badge.className = 'badge badge-muted';
      }
      return;
    }

    const [bx, by, bw, bh] = d.bbox.map(Number);
    const cx = bx + bw / 2;
    const cy = by + bh / 2;
    const conf = Number(d.confidence || 0);
    const dxPct = d.dx != null ? (Number(d.dx) * 100).toFixed(1) : '-';
    const dyPct = d.dy != null ? (Number(d.dy) * 100).toFixed(1) : '-';
    const confirmed = d.identity_state === 'confirmed';
    const strokeCol = confirmed ? '#22c55e' : '#f59e0b';

    const parts = [];
    // 中心偏差虚线
    parts.push(`<line x1="${dw / 2}" y1="${dh / 2}" x2="${cx}" y2="${cy}" stroke="#38bdf8" stroke-width="1.4" stroke-dasharray="3,2"/>`);
    parts.push(`<circle cx="${cx}" cy="${cy}" r="3.2" fill="${strokeCol}" stroke="#0b0f17" stroke-width="1"/>`);

    // 绿色目标框 + 四角加粗角标
    parts.push(`<rect x="${bx}" y="${by}" width="${bw}" height="${bh}" fill="rgba(34,197,94,0.08)" stroke="${strokeCol}" stroke-width="2" rx="2"/>`);

    // 蓝色拍摄面四边形 + 黄色四角点
    if (Array.isArray(d.face_corners_px) && d.face_corners_px.length === 4) {
      const ptsStr = d.face_corners_px.map((p) => `${Number(p[0]).toFixed(1)},${Number(p[1]).toFixed(1)}`).join(' ');
      parts.push(`<polygon points="${ptsStr}" fill="rgba(56,189,248,0.10)" stroke="#38bdf8" stroke-width="1.6"/>`);
      for (const p of d.face_corners_px) {
        parts.push(`<circle cx="${Number(p[0]).toFixed(1)}" cy="${Number(p[1]).toFixed(1)}" r="2.8" fill="#facc15"/>`);
      }
    }

    // 顶部标注条
    const tagTxt = `${d.state === 'tracked' ? '锁定' : '检出'} ${(conf * 100).toFixed(0)}% Δx:${dxPct}% Δy:${dyPct}%`;
    const ty = Math.max(13, by - 4);
    parts.push(`<rect x="${Math.max(1, bx)}" y="${Math.max(0, ty - 11)}" width="${Math.min(dw - 2, tagTxt.length * 5.8 + 10)}" height="13" fill="rgba(11,15,23,0.78)" rx="2"/>`);
    parts.push(`<text x="${Math.max(3, bx + 3)}" y="${ty - 1}" fill="${strokeCol}" font-size="9.5" font-family="ui-monospace,Consolas,monospace">${escapeHtml(tagTxt)}</text>`);
    svg.innerHTML = parts.join('');

    if (badge) {
      badge.textContent = `${confirmed ? '已锁定' : '跟踪中'} ${(conf * 100).toFixed(0)}%`;
      badge.className = 'badge ' + (confirmed ? 'badge-ok' : 'badge-err');
    }
  }

  // 每 140ms 轮询一次 K40 实时检测结果用于画面叠加绿框
  setInterval(async () => {
    const show = !$('chk-det-box') || $('chk-det-box').checked;
    if (!show || $('live-img').classList.contains('hidden')) return;
    try {
      const det = await api('/api/vision/live');
      lastDetData = det;
      renderDetectionOverlay(det);
    } catch (_) {}
  }, 140);

  async function scheduleNextFrame() {
    clearTimeout(frameLoopTimer);
    if (!liveActive) return;
    try {
      const resp = await fetch('/api/live/frame.jpg?t=' + Date.now(), { cache: 'no-store' });
      if (!resp.ok) {
        if (liveActive) frameLoopTimer = setTimeout(scheduleNextFrame, 400);
        return;
      }
      const blob = await resp.blob();
      if (!liveActive) return;
      const url = URL.createObjectURL(blob);
      const img = $('live-img');
      img.onload = () => {
        if (lastBlobUrl && lastBlobUrl !== url) URL.revokeObjectURL(lastBlobUrl);
        lastBlobUrl = url;
        img.classList.remove('hidden');
        $('viewport-placeholder').classList.add('hidden');
        layoutPreview();
        if (liveActive) frameLoopTimer = setTimeout(scheduleNextFrame, 50);
      };
      img.onerror = () => {
        URL.revokeObjectURL(url);
        if (liveActive) frameLoopTimer = setTimeout(scheduleNextFrame, 400);
      };
      img.src = url;
    } catch (_) {
      if (liveActive) frameLoopTimer = setTimeout(scheduleNextFrame, 500);
    }
  }

  function setLiveUI(active) {
    liveActive = active;
    $('btn-live-toggle').textContent = active ? '⏹ 停止实时预览' : '▶ 开启实时预览';
    $('btn-live-toggle').classList.toggle('btn-primary', !active);
    $('btn-live-toggle').classList.toggle('btn-danger', active);
    $('live-badge').textContent = active ? '拉流中' : '已停止';
    $('live-badge').className = 'badge ' + (active ? 'badge-ok' : 'badge-muted');
    if (active) {
      scheduleNextFrame();
    } else {
      clearTimeout(frameLoopTimer);
    }
  }

  // ------------------------------------------------------------------ Pills & State
  function updateAuthPill(hasToken) {
    const el = $('pill-auth');
    if (hasToken) {
      el.textContent = '会话: 0.7.0 已登录';
      el.className = 'pill pill-ok';
    } else {
      el.textContent = '会话: 无令牌/0.2.0';
      el.className = 'pill pill-muted';
    }
  }

  function updateTrackingUI(enabled) {
    trackingEnabled = Boolean(enabled);
    const btn = $('btn-tracking-toggle');
    const pill = $('pill-tracking');
    if (btn) {
      if (trackingEnabled) {
        btn.textContent = '🎯 跟踪：开启（点击关闭）';
        btn.className = 'btn btn-success btn-sm';
      } else {
        btn.textContent = '⏸ 跟踪：已关闭（点击开启）';
        btn.className = 'btn btn-warn btn-sm';
      }
    }
    if (pill) {
      pill.textContent = trackingEnabled ? '跟踪: 开启' : '跟踪: 已关闭';
      pill.className = 'pill ' + (trackingEnabled ? 'pill-ok' : 'pill-warn');
    }
  }

  function updateMockUI(mock) {
    mockRunning = Boolean(mock && mock.running);
    const btn = $('btn-mock-toggle');
    if (mockRunning) {
      btn.textContent = `停止 Mock (:${mock.port})`;
      btn.className = 'btn btn-danger btn-sm';
    } else {
      btn.textContent = '启动 Mock 联调';
      btn.className = 'btn btn-ghost btn-sm';
    }
  }

  function applyConfigToInputs(cfg) {
    if (!cfg) return;
    $('cfg-cam-host').value = cfg.minicam_host || '';
    $('cfg-cam-port').value = cfg.minicam_port || 8765;
    $('cfg-cam-pw').value = cfg.minicam_password || '';
    $('cfg-esp-host').value = cfg.esp_host || '';
    $('cfg-esp-port').value = cfg.esp_port || 8080;
    updateAuthPill(cfg.has_token);
    const espPill = $('pill-esp');
    if (cfg.esp_host) {
      espPill.textContent = `ESP32: ${cfg.esp_host}`;
      espPill.className = 'pill pill-warn';
    } else {
      espPill.textContent = 'ESP32: 未设置';
      espPill.className = 'pill pill-muted';
    }
  }

  async function refreshHealth() {
    const res = await api('/api/minicam/health');
    const pill = $('pill-minicam');
    updateAuthPill(res.has_token);
    if (res.ok && res.health) {
      const h = res.health;
      const freeGb = h.storage_free_bytes != null ? (h.storage_free_bytes / (1024 ** 3)).toFixed(1) + 'GB' : '-';
      pill.textContent = `MiniCam: 在线 (${res.elapsed_ms}ms)`;
      pill.className = 'pill pill-ok';
      $('cam-device-info').textContent =
        `${(h.device && h.device.model) || 'MiniCam'} · v${(h.app && h.app.version) || '?'} · 剩余 ${freeGb}`;
      updateCameraState(h.state);
    } else {
      pill.textContent = `MiniCam: ${res.fail_reason || res.error || '离线'}`;
      pill.className = 'pill pill-err';
      $('cam-device-info').textContent = res.error_detail || res.fail_reason || '未连接';
    }
    refreshLogs();
    return res;
  }

  function updateCameraState(st) {
    const el = $('pill-state');
    if (!st) {
      el.textContent = '状态: -';
      el.className = 'pill pill-muted';
      $('rec-indicator').classList.add('hidden');
      return;
    }
    el.textContent = '状态: ' + st;
    if (st === 'RECORDING') {
      el.className = 'pill pill-err';
      $('rec-indicator').classList.remove('hidden');
    } else if (st === 'DONE' || st === 'IDLE') {
      el.className = 'pill pill-ok';
      $('rec-indicator').classList.add('hidden');
    } else {
      el.className = 'pill pill-warn';
      $('rec-indicator').classList.add('hidden');
    }
  }

  async function refreshStatus() {
    const res = await api('/api/minicam/status');
    updateAuthPill(res.has_token);
    if (res.ok && res.status) {
      updateCameraState(res.status.state);
    }
    return res;
  }

  // ------------------------------------------------------------------ Record Job
  function renderRecordJob(job) {
    const banner = $('record-job-banner');
    if (!job || (!job.running && !job.result && !job.error)) {
      banner.classList.add('hidden');
      return;
    }
    banner.classList.remove('hidden');
    if (job.running) {
      const elapsed = ((Date.now() - (job.started_ms || Date.now())) / 1000).toFixed(1);
      banner.className = 'job-banner running';
      banner.innerHTML = `⏳ 正在一键录制 <strong>${escapeHtml(job.task_id)}/${escapeHtml(job.segment_id)}</strong> (目标 ${(job.duration_ms / 1000).toFixed(1)}s，已运行 ${elapsed}s)…`;
      $('btn-record-clip').disabled = true;
      $('rec-indicator').classList.remove('hidden');
      return;
    }
    $('btn-record-clip').disabled = false;
    $('rec-indicator').classList.add('hidden');
    if (job.error) {
      banner.className = 'job-banner err';
      banner.textContent = `❌ 录制异常: ${job.error}`;
      return;
    }
    const r = job.result || {};
    if (r.ok) {
      const f = r.file || {};
      const kb = f.size_bytes ? (f.size_bytes / 1024).toFixed(1) + ' KB' : '-';
      const runName = (job.run_dir || '').split(/[\\/]/).pop();
      const clipName = f.path ? f.path.split(/[\\/]/).pop() : '';
      const clipUrl = runName && clipName ? `/api/runs/file?path=${encodeURIComponent(runName + '/' + clipName)}` : '';
      banner.className = 'job-banner ok';
      banner.innerHTML = `✅ 录制校验通过 · <strong>${escapeHtml(r.task_id)}/${escapeHtml(r.segment_id)}</strong> · ${kb} · sha256=${f.sha256_ok ? 'OK' : 'ERR'}` +
        (clipUrl ? ` <a href="${clipUrl}" target="_blank">下载原片</a>` : '');
    } else {
      banner.className = 'job-banner err';
      banner.textContent = `❌ 录制失败: state=${r.state || '-'} reason=${r.fail_reason || r.detail || 'UNKNOWN'}`;
    }
  }

  async function pollRecordJob() {
    clearTimeout(recordPollTimer);
    const res = await api('/api/minicam/record/job');
    if (res.ok && res.job) {
      renderRecordJob(res.job);
      if (res.job.running) {
        recordPollTimer = setTimeout(pollRecordJob, 500);
      } else {
        refreshLogs();
        refreshRuns();
        refreshStatus();
      }
    }
  }

  // ------------------------------------------------------------------ ESP32 Helpers
  function updateServoUI(data) {
    if (!data) return;
    const isArm = data.mode === 'uart2_bus_servo_active' || Array.isArray(data.cmd_deg) || Array.isArray(data.angle_deg);
    const arr = data.cmd_deg || data.angle_deg;
    const t = data.target_deg || {};
    const pan = (isArm && Array.isArray(arr) && arr[0] != null) ? Number(arr[0]) : Number(t.pan || 0);
    const reach = (isArm && Array.isArray(arr) && arr[1] != null) ? Number(arr[1]) : 0;
    const tilt = (isArm && Array.isArray(arr) && arr[3] != null) ? Number(arr[3]) : Number(t.tilt || 0);
    const panMax = isArm ? 95 : Number((data.limits_deg && data.limits_deg.pan_max) || 30);
    const tiltMax = isArm ? 110 : Number((data.limits_deg && data.limits_deg.tilt_max) || 15);

    $('val-pan').textContent = pan.toFixed(1) + '°';
    if ($('val-reach')) $('val-reach').textContent = reach.toFixed(1) + '°';
    $('val-tilt').textContent = tilt.toFixed(1) + '°';

    const panPct = Math.max(-1, Math.min(1, pan / panMax)) * 50;
    $('bar-pan').style.left = (panPct >= 0 ? 50 : 50 + panPct) + '%';
    $('bar-pan').style.width = Math.abs(panPct) + '%';

    if ($('bar-reach')) {
      const reachPct = Math.max(-1, Math.min(1, reach / 110)) * 50;
      $('bar-reach').style.left = (reachPct >= 0 ? 50 : 50 + reachPct) + '%';
      $('bar-reach').style.width = Math.abs(reachPct) + '%';
    }

    const tiltPct = Math.max(-1, Math.min(1, tilt / tiltMax)) * 50;
    $('bar-tilt').style.left = (tiltPct >= 0 ? 50 : 50 + tiltPct) + '%';
    $('bar-tilt').style.width = Math.abs(tiltPct) + '%';

    const modeTag = isArm ? '机械臂舵机' : (data.mode || '-');
    const jointsTxt = (isArm && Array.isArray(arr)) ? ` | 2小臂:${Number(arr[2] || 0).toFixed(0)}° 4镜头:${Number(arr[4] || 0).toFixed(0)}°` : '';
    $('servo-telemetry').textContent =
      `[${modeTag}] ${data.last_state || '-'} · rx:${data.rx_packets ?? 0}${jointsTxt}`;

    const pwms = data.real_pwm || data.cmd_pwm || data.pwm;
    if (Array.isArray(pwms)) {
      for (let i = 0; i < 6; i++) {
        if (pwms[i] != null) latestServoPwm[i] = Number(pwms[i]);
      }
      renderMotorPanel();
    }
  }

  function updateVisionUI(data) {
    if (!data) return;
    $('v-dxdy').textContent = `${data.dx ?? '-'} / ${data.dy ?? '-'}`;
    $('v-rpy').textContent = `${data.Roll ?? '-'} / ${data.Pitch ?? '-'} / ${data.Yaw ?? '-'}`;
    $('v-area').textContent = data.area_ratio ?? '-';
    $('v-conf').textContent = data.confidence ?? '-';
    $('v-valid').textContent = `${data.valid} / ${data.pose_valid}`;
    $('v-stale').textContent = `stale=${data.stale} · fwd=${data.forward_active}`;
  }

  // ------------------------------------------------------------------ Logs & Runs
  let cachedLogs = [];
  async function refreshLogs() {
    const res = await api('/api/logs');
    if (!res.ok) return;
    cachedLogs = res.logs || [];
    const box = $('log-list');
    box.innerHTML = cachedLogs.map((l, idx) => `
      <div class="log-item">
        <div class="log-head">
          <div class="log-msg">
            <span class="dot ${l.ok ? 'dot-ok' : 'dot-err'}"></span>
            <span>[${escapeHtml(l.category)}] ${escapeHtml(l.message)}</span>
          </div>
          <span class="log-time">${escapeHtml(l.time)}</span>
        </div>
        ${l.detail ? `<button class="log-detail-btn" data-log-idx="${idx}">查看 JSON 详情</button>` : ''}
      </div>
    `).join('');
  }

  $('log-list').onclick = (e) => {
    const btn = e.target.closest('[data-log-idx]');
    if (!btn) return;
    const item = cachedLogs[Number(btn.dataset.logIdx)];
    if (!item) return;
    showModal(`日志详情 · ${item.message}`, `<pre>${escapeHtml(JSON.stringify(item.detail, null, 2))}</pre>`);
  };

  async function refreshRuns() {
    const res = await api('/api/runs');
    if (!res.ok) return;
    const runs = res.runs || [];
    const box = $('runs-list');
    if (!runs.length) {
      box.innerHTML = '<div class="card-sub">暂无历史录制记录</div>';
      return;
    }
    box.innerHTML = runs.map((r) => {
      const badgeCls = r.ok === true ? 'badge-ok' : (r.ok === false ? 'badge-err' : 'badge-muted');
      const badgeTxt = r.state || (r.preview ? 'PREVIEW' : 'RUN');
      const actions = [];
      if (r.has_summary) {
        actions.push(`<button data-view-json="${escapeHtml(r.name + '/summary.json')}">summary.json</button>`);
      }
      if (r.clip) {
        actions.push(`<button data-play-video="${escapeHtml(r.clip)}">▶ 播放 MP4</button>`);
        actions.push(`<a href="/api/runs/file?path=${encodeURIComponent(r.clip)}" download>下载 MP4</a>`);
      }
      if (r.preview) {
        actions.push(`<button data-view-img="${escapeHtml(r.preview)}">查看截图</button>`);
      }
      return `
        <div class="run-item">
          <div class="run-head">
            <strong>${escapeHtml(r.name)}</strong>
            <span class="badge ${badgeCls}">${escapeHtml(badgeTxt)}</span>
          </div>
          <div class="card-sub">${r.task_id ? `task=${escapeHtml(r.task_id)} seg=${escapeHtml(r.segment_id || '-')}` : ''}${r.fail_reason ? ` · ${escapeHtml(r.fail_reason)}` : ''}</div>
          <div class="run-actions">${actions.join('')}</div>
        </div>
      `;
    }).join('');
  }

  $('runs-list').onclick = async (e) => {
    const jsonBtn = e.target.closest('[data-view-json]');
    if (jsonBtn) {
      const p = jsonBtn.dataset.viewJson;
      const resp = await fetch('/api/runs/file?path=' + encodeURIComponent(p));
      const txt = await resp.text();
      showModal(p, `<pre>${escapeHtml(txt)}</pre>`);
      return;
    }
    const vidBtn = e.target.closest('[data-play-video]');
    if (vidBtn) {
      const p = vidBtn.dataset.playVideo;
      showModal(p, `<video src="/api/runs/file?path=${encodeURIComponent(p)}" controls autoplay></video>`);
      return;
    }
    const imgBtn = e.target.closest('[data-view-img]');
    if (imgBtn) {
      const p = imgBtn.dataset.viewImg;
      showModal(p, `<img src="/api/runs/file?path=${encodeURIComponent(p)}" alt="preview">`);
    }
  };

  // ------------------------------------------------------------------ Button Handlers
  $('btn-live-toggle').onclick = async () => {
    if (liveActive) {
      await api('/api/live/stop', { method: 'POST', body: {} });
      setLiveUI(false);
    } else {
      await api('/api/live/start', { method: 'POST', body: { fps_cap: 15 } });
      setLiveUI(true);
    }
    refreshLogs();
  };

  $('btn-snap').onclick = async () => {
    const res = await api('/api/minicam/preview/snap', { method: 'POST', body: {} });
    if (res.ok && res.frame) {
      frameMeta = res.frame;
      const img = $('live-img');
      img.onload = () => {
        img.classList.remove('hidden');
        $('viewport-placeholder').classList.add('hidden');
        layoutPreview();
      };
      img.src = '/api/live/frame.jpg?t=' + Date.now();
    }
    refreshLogs();
    refreshRuns();
  };

  $('btn-seg-next').onclick = () => {
    const inp = $('inp-segment');
    const m = inp.value.match(/^(.*?)(\d+)$/);
    if (m) {
      const nextNum = String(Number(m[2]) + 1).padStart(m[2].length, '0');
      inp.value = m[1] + nextNum;
    } else {
      inp.value = (inp.value || 's') + '001';
    }
  };

  document.querySelectorAll('.chip[data-ms]').forEach((chip) => {
    chip.onclick = () => {
      document.querySelectorAll('.chip[data-ms]').forEach((c) => c.classList.remove('active'));
      chip.classList.add('active');
      $('inp-duration').value = chip.dataset.ms;
    };
  });

  $('btn-record-clip').onclick = async () => {
    const res = await api('/api/minicam/record', {
      method: 'POST',
      body: {
        task_id: $('inp-task').value.trim(),
        segment_id: $('inp-segment').value.trim(),
        duration_ms: Number($('inp-duration').value),
      },
    });
    if (!res.ok) {
      alert('无法启动录制: ' + (res.error || '参数错误'));
      return;
    }
    renderRecordJob(res.job);
    pollRecordJob();
    refreshLogs();
  };

  $('btn-start-only').onclick = async () => {
    const res = await api('/api/minicam/start', {
      method: 'POST',
      body: {
        task_id: $('inp-task').value.trim(),
        segment_id: $('inp-segment').value.trim(),
        max_duration_ms: Number($('inp-duration').value),
      },
    });
    if (res.receipt && res.receipt.state) updateCameraState(res.receipt.state);
    refreshLogs();
  };

  $('btn-stop-only').onclick = async () => {
    const res = await api('/api/minicam/stop', {
      method: 'POST',
      body: {
        task_id: $('inp-task').value.trim(),
        segment_id: $('inp-segment').value.trim(),
      },
    });
    if (res.receipt && res.receipt.state) updateCameraState(res.receipt.state);
    refreshLogs();
  };

  $('btn-fetch-only').onclick = async () => {
    const res = await api('/api/minicam/fetch', {
      method: 'POST',
      body: {
        task_id: $('inp-task').value.trim(),
        segment_id: $('inp-segment').value.trim(),
      },
    });
    refreshLogs();
    refreshRuns();
    if (!res.ok) alert('拉取失败: ' + ((res.file && res.file.fail_reason) || res.detail || '未知错误'));
  };

  $('btn-health').onclick = refreshHealth;
  $('btn-status').onclick = async () => {
    const res = await refreshStatus();
    showModal('拍摄端状态 (/v1/status)', `<pre>${escapeHtml(JSON.stringify(res, null, 2))}</pre>`);
  };
  $('btn-events').onclick = async () => {
    const res = await api('/api/minicam/events?tail=120');
    refreshLogs();
    showModal('拍摄端事件日志 (/v1/events)', `<pre>${escapeHtml(res.text || JSON.stringify(res, null, 2))}</pre>`);
  };
  $('btn-login').onclick = async () => {
    const res = await api('/api/minicam/login', {
      method: 'POST',
      body: { password: $('cfg-cam-pw').value },
    });
    updateAuthPill(res.has_token);
    refreshLogs();
  };
  $('btn-logout').onclick = async () => {
    const res = await api('/api/minicam/logout', { method: 'POST', body: {} });
    updateAuthPill(res.has_token);
    refreshLogs();
  };

  $('btn-save-cfg').onclick = async () => {
    const res = await api('/api/config', {
      method: 'POST',
      body: {
        minicam_host: $('cfg-cam-host').value,
        minicam_port: Number($('cfg-cam-port').value),
        minicam_password: $('cfg-cam-pw').value,
        esp_host: $('cfg-esp-host').value,
        esp_port: Number($('cfg-esp-port').value),
      },
    });
    if (res.ok) {
      applyConfigToInputs(res.config);
      await refreshHealth();
    }
  };

  $('btn-mock-toggle').onclick = async () => {
    if (mockRunning) {
      const res = await api('/api/mock/stop', { method: 'POST', body: {} });
      updateMockUI(res.mock);
    } else {
      const res = await api('/api/mock/start', {
        method: 'POST',
        body: { mode: 'normal', port: 18765, auto_connect: true },
      });
      if (res.ok) {
        updateMockUI(res.mock);
        applyConfigToInputs(res.config);
        await refreshHealth();
        await api('/api/live/start', { method: 'POST', body: { fps_cap: 15 } });
        setLiveUI(true);
      }
    }
    refreshLogs();
  };

  // ESP32 handlers
  $('btn-esp-discover').onclick = async () => {
    const btn = $('btn-esp-discover');
    btn.disabled = true;
    btn.textContent = '发现中(3.5s)…';
    try {
      const res = await api('/api/esp/discover', { method: 'POST', body: { duration: 3.5 } });
      const list = $('esp-discovered-list');
      if (res.devices && res.devices.length) {
        list.classList.remove('hidden');
        list.innerHTML = res.devices.map((d) =>
          `<button class="esp-chip" data-ip="${escapeHtml(d.ip)}" data-port="${d.port || 8080}">${escapeHtml(d.name || 'ESP32')} · ${escapeHtml(d.ip)} (RSSI ${d.rssi ?? '-'})</button>`
        ).join('');
      } else {
        list.classList.remove('hidden');
        list.innerHTML = '<span class="card-sub">未收到 UDP 8766 广播，请确认 ESP32 已连入同一热点</span>';
      }
      refreshLogs();
    } finally {
      btn.disabled = false;
      btn.textContent = '🔍 UDP 发现';
    }
  };

  $('esp-discovered-list').onclick = async (e) => {
    const chip = e.target.closest('.esp-chip');
    if (!chip) return;
    $('cfg-esp-host').value = chip.dataset.ip;
    $('cfg-esp-port').value = chip.dataset.port;
    const res = await api('/api/config', {
      method: 'POST',
      body: { esp_host: chip.dataset.ip, esp_port: Number(chip.dataset.port) },
    });
    if (res.ok) applyConfigToInputs(res.config);
  };

  $('btn-esp-ping').onclick = async () => {
    const res = await api('/api/esp/ping', {
      method: 'POST',
      body: { host: $('cfg-esp-host').value.trim(), port: Number($('cfg-esp-port').value), count: 3 },
    });
    const pill = $('pill-esp');
    if (res.ok) {
      pill.textContent = `ESP32: 在线 (${res.avg_rtt_ms}ms)`;
      pill.className = 'pill pill-ok';
    } else {
      pill.textContent = `ESP32: ${res.error || '离线'}`;
      pill.className = 'pill pill-err';
    }
    refreshLogs();
  };

  $('btn-esp-status').onclick = async () => {
    const res = await api('/api/esp/status');
    showModal('ESP32 设备状态 (/api/status)', `<pre>${escapeHtml(JSON.stringify(res, null, 2))}</pre>`);
  };

  async function sendManualStep(yawDir, pitchDir, quiet = false, repeatOverride = null) {
    const step = Number($('sel-servo-step').value);
    const repeat = repeatOverride != null ? repeatOverride : Number($('sel-servo-repeat').value);
    const yaw = yawDir * step;
    const pitch = pitchDir * step;
    const res = await api('/api/esp/servo_delta', {
      method: 'POST',
      body: { yaw_delta_deg: yaw, pitch_delta_deg: pitch, state: 'TRACKING', repeat, quiet },
    });
    if (res.servo && res.servo.ok) {
      updateServoUI(res.servo.data);
    } else if (res.udp_reply && res.udp_reply.ok) {
      updateServoUI({
        mode: 'uart2_bus_servo_active',
        angle_deg: res.udp_reply.angle_deg,
        target_deg: { pan: res.udp_reply.yaw_deg || 0, tilt: res.udp_reply.pitch_deg || 0 },
        last_state: res.udp_reply.action || 'TRACKING',
        holding: false,
      });
    } else if (!res.ok) {
      $('servo-telemetry').textContent = `控制失败: ${res.reason || res.message || res.error || '未知错误'}`;
    }
    if (res.trajectory) renderTrajUI(res.trajectory);
    if (!quiet) refreshLogs();
  }

  async function sendStopAll() {
    const res = await api('/api/esp/stop', { method: 'POST', body: {} });
    if (res.servo && res.servo.ok) updateServoUI(res.servo.data);
    else if (!res.ok && res.message) $('servo-telemetry').textContent = res.message;
    refreshLogs();
  }

  async function sendZeroHome() {
    const btn = $('btn-servo-zero');
    btn.disabled = true;
    btn.textContent = '归零中…';
    try {
      const res = await api('/api/esp/zero', { method: 'POST', body: { time_ms: 1200 } });
      if (res.servo && res.servo.ok) {
        updateServoUI(res.servo.data);
      } else if (res.ok) {
        updateServoUI({ target_deg: { pan: 0, tilt: 0 }, last_state: 'VIEWPOINT_HOME', holding: true });
      } else if (res.message) {
        alert(res.message);
      }
      refreshLogs();
    } finally {
      btn.disabled = false;
      btn.textContent = '🏠 一键归零';
    }
  }

  // 支持点击单步 + 长按连发（松手立刻停止）
  let holdTimer = null;
  function stopContinuousMove() {
    if (holdTimer) {
      clearInterval(holdTimer);
      holdTimer = null;
      api('/api/esp/servo_delta', {
        method: 'POST',
        body: { yaw_delta_deg: 0, pitch_delta_deg: 0, state: 'OCCLUDED_HOLD', repeat: 1, quiet: true },
      }).catch(() => {});
    }
  }

  document.querySelectorAll('.dpad-btn[data-yaw]').forEach((btn) => {
    const yawDir = Number(btn.dataset.yaw);
    const pitchDir = Number(btn.dataset.pitch);
    let didHold = false;
    let holdStartTimer = null;

    btn.addEventListener('pointerdown', (e) => {
      e.preventDefault();
      didHold = false;
      holdStartTimer = setTimeout(() => {
        didHold = true;
        sendManualStep(yawDir, pitchDir, true, 1);
        holdTimer = setInterval(() => sendManualStep(yawDir, pitchDir, true, 1), 150);
      }, 240);
    });

    const endPress = () => {
      clearTimeout(holdStartTimer);
      if (didHold) {
        stopContinuousMove();
        refreshLogs();
      }
    };
    btn.addEventListener('pointerup', endPress);
    btn.addEventListener('pointerleave', endPress);
    btn.addEventListener('pointercancel', endPress);

    btn.onclick = () => {
      if (didHold) {
        didHold = false;
        return;
      }
      sendManualStep(yawDir, pitchDir, false);
    };
  });

  $('btn-servo-hold').onclick = sendStopAll;
  $('btn-servo-stop').onclick = sendStopAll;
  $('btn-servo-zero').onclick = sendZeroHome;

  document.querySelectorAll('[data-vp]').forEach((btn) => {
    btn.onclick = async () => {
      const vp = btn.dataset.vp;
      const res = await api('/api/esp/viewpoint', { method: 'POST', body: { viewpoint: vp, time_ms: 1200 } });
      if (res.servo && res.servo.ok) updateServoUI(res.servo.data);
      else if (!res.ok && res.message) alert(res.message);
      refreshLogs();
    };
  });

  $('btn-esp-read-real').onclick = async () => {
    const res = await api('/api/esp/read_state', { method: 'POST', body: {} });
    refreshLogs();
    if (res.ok && res.udp_reply) {
      showModal('机械臂真实电机角度 (read_state)', `<pre>${escapeHtml(JSON.stringify(res.udp_reply, null, 2))}</pre>`);
    } else {
      alert('未收到机械臂回包（仅 esp32_udp_arm.py 固件支持 read_state）');
    }
  };

  $('btn-tracking-toggle').onclick = async () => {
    const btn = $('btn-tracking-toggle');
    const nextState = !trackingEnabled;
    btn.disabled = true;
    try {
      const res = await api('/api/esp/tracking', { method: 'POST', body: { enable: nextState } });
      refreshLogs();
      if (res.ok) {
        updateTrackingUI(res.tracking_enabled);
        $('servo-telemetry').textContent = nextState
          ? '视觉跟踪已开启（ESP32 正常响应视觉跟拍流）'
          : '视觉跟踪已关闭（ESP32 忽略视觉流，可自由手动控制）';
      } else {
        alert('切换跟踪失败：' + (res.message || res.error || 'ESP32 未回复（确认 ESP32 已连接并运行 esp32_udp_arm.py）'));
      }
    } finally {
      btn.disabled = false;
    }
  };

  // ------------------------------------------------------------------ 轨迹录制与重播
  function renderTrajUI(t) {
    if (!t) return;
    trajRecording = Boolean(t.recording);
    trajPlaying = Boolean(t.playing);

    const recBtn = $('btn-traj-record');
    const playBtn = $('btn-traj-play');
    const badge = $('traj-status-badge');

    if (trajRecording) {
      recBtn.textContent = `⏹ 停止保存 (${t.rec_steps || 0} 步)`;
      recBtn.className = 'btn btn-warn btn-sm';
      badge.textContent = `录制中 · ${t.rec_steps || 0} 步`;
      badge.className = 'badge badge-err';
    } else {
      recBtn.textContent = '⏺ 开始录轨迹';
      recBtn.className = 'btn btn-danger btn-sm';
    }

    if (trajPlaying) {
      const p = t.play || {};
      playBtn.textContent = '⏹ 停止';
      playBtn.className = 'btn btn-danger btn-sm';
      badge.textContent = `重播「${p.name || ''}」${p.current_step || 0}/${p.total_steps || 0}`;
      badge.className = 'badge badge-ok';
    } else {
      playBtn.textContent = '▶ 重播';
      playBtn.className = 'btn btn-primary btn-sm';
      if (!trajRecording) {
        badge.textContent = `已存 ${(t.trajectories || []).length} 条`;
        badge.className = 'badge badge-muted';
      }
    }

    const sel = $('sel-traj-list');
    const prevVal = sel.value;
    const list = t.trajectories || [];
    if (!list.length) {
      sel.innerHTML = '<option value="">暂无已保存轨迹</option>';
    } else {
      sel.innerHTML = list.map((item) =>
        `<option value="${escapeHtml(item.id)}">${escapeHtml(item.name)} (${item.steps}步 · ${(item.duration_ms / 1000).toFixed(1)}s)</option>`
      ).join('');
      if (prevVal && list.some((x) => x.id === prevVal)) sel.value = prevVal;
    }
  }

  async function pollTrajPlay() {
    clearTimeout(trajPollTimer);
    const res = await api('/api/trajectories');
    if (res.ok) {
      renderTrajUI(res);
      if (res.playing) {
        trajPollTimer = setTimeout(pollTrajPlay, 400);
      } else {
        refreshLogs();
        api('/api/esp/servo').then((s) => { if (s.ok) updateServoUI(s.data); }).catch(() => {});
      }
    }
  }

  $('btn-traj-record').onclick = async () => {
    if (!trajRecording) {
      const res = await api('/api/trajectories/record/start', {
        method: 'POST',
        body: { name: $('inp-traj-name').value.trim() },
      });
      if (!res.ok) { alert(res.error || '无法开始录制'); return; }
      renderTrajUI(res);
      refreshLogs();
    } else {
      const res = await api('/api/trajectories/record/stop', {
        method: 'POST',
        body: { save: true, name: $('inp-traj-name').value.trim() },
      });
      renderTrajUI(res);
      if (res.saved) {
        $('inp-traj-name').value = '';
        $('sel-traj-list').value = res.saved.id;
      }
      refreshLogs();
    }
  };

  $('btn-traj-play').onclick = async () => {
    if (trajPlaying) {
      const res = await api('/api/trajectories/stop', { method: 'POST', body: {} });
      renderTrajUI(res);
      refreshLogs();
      return;
    }
    const id = $('sel-traj-list').value;
    if (!id) { alert('请先录制一条轨迹'); return; }
    const res = await api('/api/trajectories/play', {
      method: 'POST',
      body: {
        id,
        speed: Number($('sel-traj-speed').value),
        home_first: $('chk-traj-home').checked,
      },
    });
    if (!res.ok) { alert('无法重播: ' + (res.error || '未知错误')); return; }
    renderTrajUI(res);
    pollTrajPlay();
    refreshLogs();
  };

  $('btn-traj-del').onclick = async () => {
    const id = $('sel-traj-list').value;
    if (!id) return;
    const res = await api('/api/trajectories/delete', { method: 'POST', body: { id } });
    renderTrajUI(res);
    refreshLogs();
  };

  // ------------------------------------------------------------------ 限位标定、禁区拦截与自动卡住探边
  const AXIS_LABELS = ['0号 底座', '1号 大臂', '2号 小臂', '3号 腕部', '4号 末端', '5号 爪/备'];
  const MOTOR_DEFS = [
    { ax: 0, name: '0号 底座', negText: '◀ 左转', negDir: 1, posText: '右转 ▶', posDir: -1 },
    { ax: 1, name: '1号 大臂', negText: '↗ 前伸', negDir: -1, posText: '后收 ↙', posDir: 1 },
    { ax: 2, name: '2号 小臂', negText: '▲ 上抬', negDir: -1, posText: '下压 ▼', posDir: 1 },
    { ax: 3, name: '3号 腕部', negText: '▼ 低头', negDir: -1, posText: '抬头 ▲', posDir: 1 },
    { ax: 4, name: '4号 末端', negText: '↺ 逆转', negDir: -1, posText: '顺转 ↻', posDir: 1 },
    { ax: 5, name: '5号 备用', negText: '− 减', negDir: -1, posText: '加 +', posDir: 1 },
  ];
  const US_PER_DEG = 2000 / 270;

  function renderMotorPanel() {
    const box = $('motor-control-list');
    if (!box) return;
    const axLimits = (limitsData && limitsData.axis_limits) || {
      '0': [620, 2380], '1': [820, 2240], '2': [780, 2220], '3': [720, 1850], '4': [1100, 1900], '5': [1100, 1900],
    };
    const realPwm = (limitsData && limitsData.last_real_pwm) || [];

    // 首次渲染创建 DOM，后续仅原地刷新文字与滑块避免打断用户拖动
    if (!box.dataset.built) {
      box.dataset.built = '1';
      box.innerHTML = MOTOR_DEFS.map((m) => {
        const pair = axLimits[String(m.ax)] || [600, 2400];
        return `
          <div class="motor-row" data-motor-row="${m.ax}">
            <div class="motor-row-top">
              <span class="motor-name">${m.name}</span>
              <span class="motor-readout" id="motor-val-${m.ax}">-</span>
              <div class="motor-jog-btns">
                <button class="btn btn-secondary motor-jog-btn" data-m-ax="${m.ax}" data-m-dir="${m.negDir}" data-m-label="${m.name}${m.negText}">${m.negText}</button>
                <button class="btn btn-secondary motor-jog-btn" data-m-ax="${m.ax}" data-m-dir="${m.posDir}" data-m-label="${m.name}${m.posText}">${m.posText}</button>
              </div>
            </div>
            <div class="motor-slider-row">
              <span id="motor-lo-${m.ax}">${pair[0]}</span>
              <input type="range" class="motor-slider" id="motor-sl-${m.ax}" data-sl-ax="${m.ax}" min="${pair[0]}" max="${pair[1]}" step="5" value="1500">
              <span id="motor-hi-${m.ax}">${pair[1]}</span>
            </div>
          </div>
        `;
      }).join('');

      // 绑定点动 + 长按连续运动
      box.querySelectorAll('.motor-jog-btn').forEach((btn) => {
        const ax = Number(btn.dataset.mAx);
        const dir = Number(btn.dataset.mDir);
        const label = btn.dataset.mLabel || `${ax}号轴`;
        let didHold = false;
        let startT = null;
        btn.addEventListener('pointerdown', (e) => {
          e.preventDefault();
          didHold = false;
          startT = setTimeout(() => {
            didHold = true;
            sendAxisStep(ax, dir, label, true, 1);
            holdTimer = setInterval(() => sendAxisStep(ax, dir, label, true, 1), 165);
          }, 220);
        });
        const stopH = () => {
          clearTimeout(startT);
          if (didHold) {
            stopContinuousMove();
            refreshLogs();
          }
        };
        btn.addEventListener('pointerup', stopH);
        btn.addEventListener('pointerleave', stopH);
        btn.addEventListener('pointercancel', stopH);
        btn.onclick = () => {
          if (didHold) { didHold = false; return; }
          sendAxisStep(ax, dir, label, false);
        };
      });

      // 绑定滑块目标位置直达
      box.querySelectorAll('.motor-slider').forEach((sl) => {
        const ax = Number(sl.dataset.slAx);
        sl.addEventListener('input', () => {
          sl.dataset.dragging = '1';
          const p = Number(sl.value);
          const deg = ((p - 1500) / US_PER_DEG).toFixed(1);
          const el = $(`motor-val-${ax}`);
          if (el) el.innerHTML = `目标 ${deg}° <small>${p}us</small>`;
        });
        sl.addEventListener('change', async () => {
          sl.dataset.dragging = '';
          const tgtPwm = Number(sl.value);
          const res = await api('/api/esp/axis', {
            method: 'POST',
            body: { axis: ax, target_pwm: tgtPwm, time_ms: 260, label: AXIS_LABELS[ax] },
          });
          if (res.limits) renderLimitsUI(res.limits);
          if (res.servo && res.servo.ok) updateServoUI(res.servo.data);
          else if (res.blocked) $('servo-telemetry').textContent = '🛑 ' + (res.message || '已触及限位');
          refreshLogs();
        });
      });
    }

    MOTOR_DEFS.forEach((m) => {
      const pair = axLimits[String(m.ax)] || [600, 2400];
      const p = realPwm[m.ax] != null ? Number(realPwm[m.ax]) : latestServoPwm[m.ax];
      const sl = $(`motor-sl-${m.ax}`);
      if (sl) {
        sl.min = String(pair[0]);
        sl.max = String(pair[1]);
        if (!sl.dataset.dragging && p != null) {
          sl.value = String(Math.max(pair[0], Math.min(pair[1], Math.round(p))));
        }
      }
      const loEl = $(`motor-lo-${m.ax}`);
      const hiEl = $(`motor-hi-${m.ax}`);
      if (loEl) loEl.textContent = String(pair[0]);
      if (hiEl) hiEl.textContent = String(pair[1]);
      const valEl = $(`motor-val-${m.ax}`);
      if (valEl && (!sl || !sl.dataset.dragging)) {
        if (p != null) {
          const deg = ((p - 1500) / US_PER_DEG).toFixed(1);
          valEl.innerHTML = `${deg}° <small>${Math.round(p)}us</small>`;
        } else {
          valEl.innerHTML = `<small>未接/待回读</small>`;
        }
      }
    });
  }

  if ($('btn-motors-sync')) {
    $('btn-motors-sync').onclick = async () => {
      const res = await api('/api/esp/read_state', { method: 'POST', body: {} });
      if (res.ok && res.limits) renderLimitsUI(res.limits);
      refreshLogs();
    };
  }

  // ------------------------------------------------------------------ 一键换面与自动正侧面连拍
  function renderFrontSideUI(wf, fs) {
    const badge = $('fs-status-badge');
    const txt = $('fs-status-text');
    const btnAuto = $('btn-fs-auto');
    if (wf && wf.running) {
      if (badge) { badge.textContent = wf.stage || '运行中'; badge.className = 'badge badge-err'; }
      if (txt) txt.textContent = wf.message || '自动连拍中…';
      if (btnAuto) { btnAuto.textContent = '⏹ 停止连拍'; btnAuto.className = 'btn btn-danger btn-sm'; }
      return;
    }
    if (btnAuto) { btnAuto.textContent = '🎬 一键正侧面连拍并导出 MP4'; btnAuto.className = 'btn btn-primary btn-sm'; }
    if (wf && wf.stage === 'done' && wf.final_clip) {
      if (badge) { badge.textContent = '成片已导出'; badge.className = 'badge badge-ok'; }
      if (txt) {
        const url = '/api/runs/file?path=' + encodeURIComponent(wf.final_clip);
        txt.innerHTML = `✅ ${escapeHtml(wf.message || '已导出')} · <a href="${url}" target="_blank">下载成片</a>`;
      }
      return;
    }
    if (fs && fs.running) {
      if (badge) { badge.textContent = '换面中'; badge.className = 'badge badge-err'; }
      if (txt) txt.textContent = fs.message || '五轴平滑换面中…';
    } else if (fs && fs.message) {
      if (badge) { badge.textContent = fs.current_face === 'side' ? '当前:侧面' : '当前:正面'; badge.className = 'badge badge-ok'; }
      if (txt && (!wf || wf.stage === 'idle')) txt.textContent = fs.message;
    }
  }

  async function pollFrontSide() {
    clearTimeout(fsPollTimer);
    const res = await api('/api/workflow/front_side/status');
    if (res.ok) {
      renderFrontSideUI(res.workflow, res.face_switch);
      if ((res.workflow && res.workflow.running) || (res.face_switch && res.face_switch.running)) {
        fsPollTimer = setTimeout(pollFrontSide, 500);
      } else {
        refreshLogs();
        refreshRuns();
        api('/api/esp/servo').then((s) => { if (s.ok) updateServoUI(s.data); }).catch(() => {});
      }
    }
  }

  if ($('btn-switch-side')) {
    $('btn-switch-side').onclick = async () => {
      const mode = $('sel-fs-mode').value;
      const res = await api('/api/esp/switch_face', { method: 'POST', body: { target: 'side', mode } });
      if (!res.ok) { alert('换面失败: ' + (res.error || '未知错误')); return; }
      renderFrontSideUI(null, res.face_switch);
      pollFrontSide();
    };
  }
  if ($('btn-switch-front')) {
    $('btn-switch-front').onclick = async () => {
      const mode = $('sel-fs-mode').value;
      const res = await api('/api/esp/switch_face', { method: 'POST', body: { target: 'front', mode } });
      if (!res.ok) { alert('回正面失败: ' + (res.error || '未知错误')); return; }
      renderFrontSideUI(null, res.face_switch);
      pollFrontSide();
    };
  }
  if ($('btn-fs-auto')) {
    $('btn-fs-auto').onclick = async () => {
      const st = await api('/api/workflow/front_side/status');
      if (st.ok && st.workflow && st.workflow.running) {
        await api('/api/workflow/front_side/stop', { method: 'POST', body: {} });
        pollFrontSide();
        return;
      }
      const sec = Number($('sel-fs-sec').value) || 4;
      const side_mode = $('sel-fs-mode').value;
      const task_id = ($('inp-task').value || '').trim();
      const res = await api('/api/workflow/front_side/start', {
        method: 'POST',
        body: { task_id, front_sec: sec, side_sec: sec, side_mode },
      });
      if (!res.ok) { alert('无法启动正侧面连拍: ' + (res.error || '未知错误')); return; }
      renderFrontSideUI(res.workflow, null);
      pollFrontSide();
    };
  }

  // ------------------------------------------------------------------ 多张照片多拍深度估计
  function renderDepthUI(d) {
    if (!d) return;
    const views = d.views || [];
    const job = d.job || {};
    if ($('depth-badge')) {
      $('depth-badge').textContent = job.running ? '自动连拍中…' : `已拍 ${views.length} 张`;
      $('depth-badge').className = 'badge ' + (job.running ? 'badge-err' : (views.length >= 2 ? 'badge-ok' : 'badge-muted'));
    }
    if ($('depth-status-text') && job.message) {
      $('depth-status-text').textContent = job.message;
    }
    if ($('btn-depth-auto')) {
      $('btn-depth-auto').textContent = job.running ? '🛑 停止测深' : '▶ 自动3拍测距';
      $('btn-depth-auto').className = job.running ? 'btn btn-danger btn-sm' : 'btn btn-success btn-sm';
    }
    const listBox = $('depth-views-list');
    if (listBox) {
      listBox.innerHTML = views.map((v) => {
        const imgUrl = '/api/runs/file?path=' + encodeURIComponent(v.thumb);
        const pos = Array.isArray(v.cam_pos_mm) ? `(${v.cam_pos_mm[0]},${v.cam_pos_mm[1]},${v.cam_pos_mm[2]})` : '-';
        const a0 = Array.isArray(v.angles_deg) ? `${v.angles_deg[0]}°` : '-';
        return `
          <div class="depth-view-card">
            <img src="${imgUrl}" alt="${escapeHtml(v.label)}">
            <div class="depth-view-meta">
              <strong>${escapeHtml(v.label)} · 0轴${a0}</strong>
              pos ${pos}mm
            </div>
          </div>
        `;
      }).join('');
    }
    const card = $('depth-result-card');
    const r = job.result;
    if (card && r && r.ok) {
      card.classList.remove('hidden');
      $('d-target-cm').textContent = `${r.target_depth_cm} cm (±${r.target_std_cm}cm)` + (r.metric ? '' : ' [相对]');
      $('d-baseline').textContent = `${r.max_baseline_mm} mm · ${r.points_count} 点`;
      $('d-range').textContent = Array.isArray(r.depth_range_cm) ? `${r.depth_range_cm[0]} ~ ${r.depth_range_cm[1]} cm` : '-';
      const sz = r.estimated_target_size_cm ? `${r.estimated_target_size_cm.width_cm}×${r.estimated_target_size_cm.height_cm}cm` : '未框定';
      $('d-size-conf').textContent = `${sz} · ${(Number(r.confidence || 0) * 100).toFixed(0)}%`;
      const fu = r.file_urls || {};
      if (fu.depth_map) {
        const u = '/api/runs/file?path=' + encodeURIComponent(fu.depth_map) + '&t=' + Date.now();
        $('img-depth-map').src = u;
        $('img-depth-map').onclick = () => showModal('伪彩深度热力图', `<img src="${u}" alt="depth map">`);
      }
      if (fu.matches) {
        const u2 = '/api/runs/file?path=' + encodeURIComponent(fu.matches) + '&t=' + Date.now();
        $('img-depth-matches').src = u2;
        $('img-depth-matches').onclick = () => showModal('多视角特征匹配与视差', `<img src="${u2}" alt="matches">`);
      }
    } else if (card) {
      card.classList.add('hidden');
    }
  }

  async function pollDepth() {
    clearTimeout(depthPollTimer);
    const res = await api('/api/depth/state');
    if (res.ok) {
      renderDepthUI(res);
      if (res.job && res.job.running) {
        depthPollTimer = setTimeout(pollDepth, 500);
      } else {
        refreshLogs();
        refreshRuns();
        api('/api/esp/servo').then((s) => { if (s.ok) updateServoUI(s.data); }).catch(() => {});
      }
    }
  }

  if ($('btn-depth-capture')) {
    $('btn-depth-capture').onclick = async () => {
      const res = await api('/api/depth/capture', { method: 'POST', body: {} });
      if (!res.ok) { alert('抓拍视角失败: ' + (res.error || '请确认 MiniCam 在线')); return; }
      renderDepthUI(res.depth);
      refreshLogs();
    };
  }
  if ($('btn-depth-compute')) {
    $('btn-depth-compute').onclick = async () => {
      const btn = $('btn-depth-compute');
      btn.disabled = true;
      btn.textContent = '计算中…';
      try {
        const res = await api('/api/depth/compute', { method: 'POST', body: {} });
        if (!res.ok && res.error) alert(res.error);
        if (res.depth) renderDepthUI(res.depth);
        refreshLogs();
        refreshRuns();
      } finally {
        btn.disabled = false;
        btn.textContent = '🧮 计算深度';
      }
    };
  }
  if ($('btn-depth-clear')) {
    $('btn-depth-clear').onclick = async () => {
      const res = await api('/api/depth/clear', { method: 'POST', body: {} });
      if (res.ok) renderDepthUI(res.depth);
      refreshLogs();
    };
  }
  if ($('btn-depth-auto')) {
    $('btn-depth-auto').onclick = async () => {
      const cur = await api('/api/depth/state');
      if (cur.ok && cur.job && cur.job.running) {
        const sr = await api('/api/depth/stop', { method: 'POST', body: {} });
        if (sr.ok) renderDepthUI(sr.depth);
        return;
      }
      const axis = Number($('sel-depth-axis').value);
      const span_deg = Number($('sel-depth-span').value);
      const res = await api('/api/depth/auto_scan', { method: 'POST', body: { axis, span_deg } });
      if (!res.ok) { alert('无法启动自动多拍测深: ' + (res.error || '未知错误')); return; }
      updateTrackingUI(false);
      renderDepthUI(res.depth);
      pollDepth();
    };
  }

  function renderLimitsUI(lim) {
    if (!lim) return;
    limitsData = lim;
    if ($('chk-limit-enforce')) $('chk-limit-enforce').checked = Boolean(lim.enforce);
    renderMotorPanel();

    const axLimits = lim.axis_limits || {};
    const realPwm = lim.last_real_pwm || [];
    const realDeg = lim.last_real_deg || [];
    const table = $('limit-axes-table');
    if (table) {
      table.innerHTML = [0, 1, 2, 3, 4].map((ax) => {
        const pair = axLimits[String(ax)] || [500, 2500];
        const curP = realPwm[ax] != null ? `${realPwm[ax]}us` : '-';
        const curD = realDeg[ax] != null ? `${Number(realDeg[ax]).toFixed(1)}°` : '-';
        return `
          <div class="limit-axis-row">
            <span class="limit-axis-name">${AXIS_LABELS[ax]}</span>
            <span class="limit-axis-meta">
              当前 ${curP} (${curD})
              <small>限位 [${pair[0]} ~ ${pair[1]}]</small>
            </span>
            <div class="limit-axis-btns">
              <button class="btn btn-secondary" data-jog-ax="${ax}" data-jog-dir="-1" title="负向微调">−</button>
              <button class="btn btn-secondary" data-jog-ax="${ax}" data-jog-dir="1" title="正向微调">+</button>
              <button class="btn btn-ghost" data-set-lim="axis_min" data-lim-ax="${ax}" title="把当前位置设为该轴最小限位">设下限</button>
              <button class="btn btn-ghost" data-set-lim="axis_max" data-lim-ax="${ax}" title="把当前位置设为该轴最大限位">设上限</button>
            </div>
          </div>
        `;
      }).join('');
    }

    const probe = lim.probe || {};
    probeRunning = Boolean(probe.running);
    const pBtn = $('btn-probe-toggle');
    const pBadge = $('probe-badge');
    const pText = $('probe-status-text');
    if (pBtn && pBadge && pText) {
      if (probeRunning) {
        pBtn.textContent = '🛑 停止探边';
        pBtn.className = 'btn btn-danger btn-sm';
        pBadge.textContent = `探边中 · 第${probe.step || 0}步`;
        pBadge.className = 'badge badge-err';
      } else {
        pBtn.textContent = '▶ 开始探边';
        pBtn.className = 'btn btn-primary btn-sm';
        pBadge.textContent = (probe.found && probe.found.length) ? `已捕 ${probe.found.length} 条` : '空闲';
        pBadge.className = 'badge ' + ((probe.found && probe.found.length) ? 'badge-ok' : 'badge-muted');
      }
      if (probe.message) pText.textContent = probe.message;
    }

    const posesBox = $('limit-poses-list');
    const poses = lim.limit_poses || [];
    if (posesBox) {
      if (!poses.length) {
        posesBox.innerHTML = '<div class="card-sub">暂无已记录的限位位姿（可手动点「设下限/设上限/记录当前位姿」或启动「自动探边」）</div>';
      } else {
        const kindTag = {
          auto_stall: ['自动卡住', 'badge-err'],
          manual_min: ['手动下限', 'badge-ok'],
          manual_max: ['手动上限', 'badge-ok'],
          manual_pose: ['极限禁区', 'badge-err'],
        };
        posesBox.innerHTML = poses.map((p) => {
          const [kt, kc] = kindTag[p.kind] || ['限位', 'badge-muted'];
          const pwmStr = Array.isArray(p.pwm) ? p.pwm.slice(0, 5).map((v) => v == null ? '-' : v).join(', ') : '-';
          return `
            <div class="limit-pose-item">
              <div class="limit-pose-head">
                <div>
                  <span class="badge ${kc}">${kt}</span>
                  <strong>${escapeHtml(p.name || p.id)}</strong>
                </div>
                <button class="btn btn-ghost btn-sm" data-del-pose="${escapeHtml(p.id)}">删</button>
              </div>
              <div class="limit-pose-meta">PWM[0..4]=[${pwmStr}] · ${escapeHtml(p.created_at || '')}</div>
              ${p.note ? `<div class="card-sub">${escapeHtml(p.note)}</div>` : ''}
            </div>
          `;
        }).join('');
      }
    }
  }

  async function refreshLimits(readEsp = false) {
    if (readEsp) {
      await api('/api/esp/read_state', { method: 'POST', body: {} }).catch(() => {});
    }
    const res = await api('/api/limits');
    if (res.ok) renderLimitsUI(res);
  }

  async function pollProbe() {
    clearTimeout(probePollTimer);
    const res = await api('/api/limits');
    if (res.ok) {
      renderLimitsUI(res);
      if (res.probe && res.probe.running) {
        probePollTimer = setTimeout(pollProbe, 450);
      } else {
        refreshLogs();
        api('/api/esp/servo').then((s) => { if (s.ok) updateServoUI(s.data); }).catch(() => {});
      }
    }
  }

  if ($('limit-axes-table')) {
    $('limit-axes-table').onclick = async (e) => {
      const jogBtn = e.target.closest('[data-jog-ax]');
      if (jogBtn) {
        const axis = Number(jogBtn.dataset.jogAx);
        const dir = Number(jogBtn.dataset.jogDir);
        const step = Number($('sel-servo-step').value) || 2.0;
        const res = await api('/api/esp/axis', {
          method: 'POST',
          body: { axis, delta_deg: dir * step, time_ms: 350 },
        });
        if (res.limits) renderLimitsUI(res.limits);
        if (res.servo && res.servo.ok) updateServoUI(res.servo.data);
        if (res.blocked) {
          $('probe-status-text').textContent = '🛑 ' + (res.message || '已触及限位');
          alert(res.message || '已触及本地限位，禁止继续移动');
        }
        refreshLogs();
        return;
      }
      const limBtn = e.target.closest('[data-set-lim]');
      if (limBtn) {
        const mode = limBtn.dataset.setLim;
        const axis = Number(limBtn.dataset.limAx);
        const res = await api('/api/limits/record', {
          method: 'POST',
          body: { mode, axis, auto_sync: true },
        });
        if (!res.ok) {
          alert('记录限位失败: ' + (res.error || '未知错误'));
        } else {
          renderLimitsUI(res.limits);
          $('probe-status-text').textContent = `✅ 已记录「${res.recorded.name}」并写入 arm_limits.json`;
        }
        refreshLogs();
      }
    };
  }

  if ($('btn-limit-record-pose')) {
    $('btn-limit-record-pose').onclick = async () => {
      const name = $('inp-limit-pose-name').value.trim();
      const res = await api('/api/limits/record', {
        method: 'POST',
        body: { mode: 'pose', name, note: '手动标记极限位姿禁区' },
      });
      if (!res.ok) {
        alert('记录位姿失败: ' + (res.error || '未知错误'));
      } else {
        $('inp-limit-pose-name').value = '';
        renderLimitsUI(res.limits);
        $('probe-status-text').textContent = `✅ 已记录极限位姿「${res.recorded.name}」并存本地`;
      }
      refreshLogs();
    };
  }

  if ($('btn-limit-unlock')) {
    $('btn-limit-unlock').onclick = async () => {
      const res = await api('/api/esp/torque', { method: 'POST', body: { enable: false } });
      $('probe-status-text').textContent = res.ok
        ? '🔓 舵机已卸力（请扶稳机械臂，手摆到极限位后点「锁紧」再点记录）'
        : '卸力失败：请确认 ESP32 在线';
      refreshLogs();
    };
  }

  if ($('btn-limit-lock')) {
    $('btn-limit-lock').onclick = async () => {
      const res = await api('/api/esp/torque', { method: 'POST', body: { enable: true } });
      await refreshLimits(true);
      $('probe-status-text').textContent = res.ok ? '🔒 舵机已恢复锁紧并读取当前位置' : '锁紧失败：请确认 ESP32 在线';
      refreshLogs();
    };
  }

  if ($('btn-limit-read')) {
    $('btn-limit-read').onclick = () => refreshLimits(true);
  }

  if ($('btn-limit-sync')) {
    $('btn-limit-sync').onclick = async () => {
      const res = await api('/api/limits/sync', { method: 'POST', body: {} });
      $('probe-status-text').textContent = res.ok
        ? '✅ 已将本地 arm_limits.json 同步到 ESP32 闪存并立即生效'
        : ('同步失败: ' + (res.message || res.error || 'ESP32 未回复'));
      refreshLogs();
    };
  }

  if ($('chk-limit-enforce')) {
    $('chk-limit-enforce').onchange = async () => {
      const res = await api('/api/limits/update', {
        method: 'POST',
        body: { enforce: $('chk-limit-enforce').checked, sync_esp: false },
      });
      if (res.ok) renderLimitsUI(res.limits);
      refreshLogs();
    };
  }

  if ($('btn-probe-toggle')) {
    $('btn-probe-toggle').onclick = async () => {
      if (probeRunning) {
        const res = await api('/api/limits/probe/stop', { method: 'POST', body: {} });
        if (res.ok) renderLimitsUI(res.limits);
        refreshLogs();
        return;
      }
      const axis = $('sel-probe-axis').value;
      const direction = $('sel-probe-dir').value;
      const step_deg = Number($('sel-probe-step').value);
      const res = await api('/api/limits/probe/start', {
        method: 'POST',
        body: { axis, direction, step_deg },
      });
      if (!res.ok) {
        alert('无法启动自动探边: ' + (res.error || '未知错误'));
        return;
      }
      updateTrackingUI(false);
      renderLimitsUI(res.limits);
      pollProbe();
      refreshLogs();
    };
  }

  if ($('limit-poses-list')) {
    $('limit-poses-list').onclick = async (e) => {
      const del = e.target.closest('[data-del-pose]');
      if (!del) return;
      const res = await api('/api/limits/delete', { method: 'POST', body: { id: del.dataset.delPose } });
      if (res.ok) renderLimitsUI(res.limits);
      refreshLogs();
    };
  }

  if ($('btn-limit-reset')) {
    $('btn-limit-reset').onclick = async () => {
      if (!confirm('确认恢复默认安全限位并清空已记录的限位位姿？')) return;
      const res = await api('/api/limits/reset', { method: 'POST', body: {} });
      if (res.ok) renderLimitsUI(res.limits);
      refreshLogs();
    };
  }

  if ($('btn-limit-view-json')) {
    $('btn-limit-view-json').onclick = async () => {
      const res = await api('/api/limits');
      showModal('本地限位文件 (arm_limits.json)', `<pre>${escapeHtml(JSON.stringify(res, null, 2))}</pre>`);
    };
  }

  async function sendAxisStep(axis, dir, label, quiet = false, repeatOverride = null) {
    const step = Number($('sel-servo-step').value);
    const repeat = repeatOverride != null ? repeatOverride : Number($('sel-servo-repeat').value);
    const delta = Math.max(-15, Math.min(15, dir * step * repeat));
    const res = await api('/api/esp/axis', {
      method: 'POST',
      body: { axis, delta_deg: delta, time_ms: 280, label, quiet },
    });
    if (res.limits) renderLimitsUI(res.limits);
    if (res.servo && res.servo.ok) {
      updateServoUI(res.servo.data);
    } else if (res.udp_reply && res.udp_reply.ok) {
      updateServoUI({
        mode: 'uart2_bus_servo_active',
        angle_deg: res.udp_reply.angle_deg,
        pwm: res.udp_reply.pwm,
        last_state: res.udp_reply.action || 'axis_moved',
      });
    } else if (res.blocked) {
      $('servo-telemetry').textContent = `🛑 ${res.message || '已触及限位'}`;
    } else if (!res.ok) {
      $('servo-telemetry').textContent = `单轴控制失败: ${res.message || res.error || 'ESP32 无回包'}`;
    }
    if (res.trajectory) renderTrajUI(res.trajectory);
    if (!quiet) refreshLogs();
  }

  document.querySelectorAll('[data-axis]').forEach((btn) => {
    const axis = Number(btn.dataset.axis);
    const dir = Number(btn.dataset.dir);
    const label = btn.dataset.label || `${axis}号轴`;
    let didHold = false;
    let holdStartTimer = null;

    btn.addEventListener('pointerdown', (e) => {
      e.preventDefault();
      didHold = false;
      holdStartTimer = setTimeout(() => {
        didHold = true;
        sendAxisStep(axis, dir, label, true, 1);
        holdTimer = setInterval(() => sendAxisStep(axis, dir, label, true, 1), 170);
      }, 240);
    });

    const endPress = () => {
      clearTimeout(holdStartTimer);
      if (didHold) {
        stopContinuousMove();
        refreshLogs();
      }
    };
    btn.addEventListener('pointerup', endPress);
    btn.addEventListener('pointerleave', endPress);
    btn.addEventListener('pointercancel', endPress);

    btn.onclick = () => {
      if (didHold) {
        didHold = false;
        return;
      }
      sendAxisStep(axis, dir, label, false);
    };
  });

  // 可选键盘控制：WASD / 方向键控制上下左右，Q 前伸 / E 后收，H 归零，Space 急停
  window.addEventListener('keydown', (e) => {
    if (!$('chk-kbd-ctrl').checked) return;
    const tag = (e.target && e.target.tagName || '').toLowerCase();
    if (tag === 'input' || tag === 'textarea' || tag === 'select') return;
    const k = e.key.toLowerCase();
    if (k === 'arrowup' || k === 'w') { e.preventDefault(); sendManualStep(0, 1, false, 1); }
    else if (k === 'arrowdown' || k === 's') { e.preventDefault(); sendManualStep(0, -1, false, 1); }
    else if (k === 'arrowleft' || k === 'a') { e.preventDefault(); sendManualStep(-1, 0, false, 1); }
    else if (k === 'arrowright' || k === 'd') { e.preventDefault(); sendManualStep(1, 0, false, 1); }
    else if (k === 'q') { e.preventDefault(); sendAxisStep(1, -1, '前伸(1号大臂)', false, 1); }
    else if (k === 'e') { e.preventDefault(); sendAxisStep(1, 1, '后收(1号大臂)', false, 1); }
    else if (k === 'h') { e.preventDefault(); sendZeroHome(); }
    else if (k === ' ') { e.preventDefault(); sendStopAll(); }
  });

  $('btn-esp-servo-refresh').onclick = async () => {
    const res = await api('/api/esp/servo');
    if (res.ok) updateServoUI(res.data);
    else alert('读取 /api/servo 失败: ' + (res.error || res.message || '未知错误'));
  };

  $('btn-esp-vision-refresh').onclick = async () => {
    const res = await api('/api/esp/vision');
    if (res.ok) updateVisionUI(res.data);
    else alert('读取 /api/vision 失败: ' + (res.error || res.message || '未知错误'));
  };

  $('btn-esp-vision-test').onclick = async () => {
    const res = await api('/api/esp/vision_test', { method: 'POST', body: {} });
    if (res.vision && res.vision.ok) updateVisionUI(res.vision.data);
    refreshLogs();
  };

  $('btn-refresh-runs').onclick = () => {
    refreshLogs();
    refreshRuns();
  };

  // Tabs
  function wireTabs(containerId, panelPrefix) {
    $(containerId).onclick = (e) => {
      const tab = e.target.closest('.tab');
      if (!tab) return;
      $(containerId).querySelectorAll('.tab').forEach((t) => t.classList.remove('active'));
      tab.classList.add('active');
      const target = tab.dataset.tab;
      $(containerId).querySelectorAll('.tab').forEach((t) => {
        const panel = $(panelPrefix + t.dataset.tab);
        if (panel) panel.classList.toggle('hidden', t.dataset.tab !== target);
      });
    };
  }
  wireTabs('esp-tabs', 'tab-');
  wireTabs('log-tabs', 'tab-');

  // Periodic live status poll
  setInterval(async () => {
    if (!liveActive) return;
    try {
      const st = await api('/api/live/status');
      if (!st.active) {
        // 后端重启后自动恢复拉流，防止画面定格或裂图
        await api('/api/live/start', { method: 'POST', body: { fps_cap: 15 } });
        scheduleNextFrame();
        return;
      }
      if (st.last_frame) {
        frameMeta = st.last_frame;
        layoutPreview();
        $('hud-meta').textContent =
          `seq ${st.last_frame.seq ?? '-'} · ${st.last_frame.width || '-'}x${st.last_frame.height || '-'} · rot ${st.last_frame.rotation ?? 0}° · ${st.fps_recent || 0} fps · 帧龄 ${st.last_frame_age_ms ?? '-'} ms`;
      }
      if (st.error) {
        $('live-badge').textContent = st.error;
        $('live-badge').className = 'badge badge-err';
      } else if (st.ok) {
        $('live-badge').textContent = '实时在线';
        $('live-badge').className = 'badge badge-ok';
      }
    } catch (_) {}
  }, 600);

  // ------------------------------------------------------------------ Diagnostics & Reconnect
  function renderDiagnostics(st) {
    if (!st) return;
    const cam = st.minicam || {};
    const esp = st.esp || {};
    const live = st.live || {};

    // MiniCam row & top pill
    const camEl = $('diag-cam-val');
    const camPill = $('pill-minicam');
    updateAuthPill(Boolean(cam.has_token));
    if (cam.ok) {
      const freeGb = cam.storage_free_bytes != null ? (cam.storage_free_bytes / (1024 ** 3)).toFixed(1) + 'GB' : '-';
      camEl.textContent = `在线 · ${cam.rtt_ms}ms · ${cam.state || 'IDLE'} · 余${freeGb}`;
      camEl.className = 'diag-val ok';
      camPill.textContent = `MiniCam: 在线 (${cam.rtt_ms}ms)`;
      camPill.className = 'pill pill-ok';
      $('cam-device-info').textContent = `${cam.model || 'MiniCam'} · v${cam.app_version || '?'} · 剩余 ${freeGb}`;
      updateCameraState(cam.state);
    } else {
      camEl.textContent = `离线 · ${cam.fail_reason || cam.error || '不可达'}`;
      camEl.title = cam.hint || '';
      camEl.className = 'diag-val err';
      camPill.textContent = `MiniCam: ${cam.fail_reason || cam.error || '离线'}`;
      camPill.className = 'pill pill-err';
    }

    // ESP32 row & top pill
    const espEl = $('diag-esp-val');
    const espPill = $('pill-esp');
    if (esp.ok) {
      espEl.textContent = `在线 · ${esp.host} · ${esp.rtt_ms}ms · RSSI ${esp.rssi ?? '-'}`;
      espEl.className = 'diag-val ok';
      espPill.textContent = `ESP32: 在线 (${esp.rtt_ms}ms)`;
      espPill.className = 'pill pill-ok';
      if (esp.servo) updateServoUI(esp.servo);
      if (esp.vision) updateVisionUI(esp.vision);
    } else if (!esp.configured) {
      espEl.textContent = '未配置 IP（点重连自查自动发现）';
      espEl.className = 'diag-val muted';
      espPill.textContent = 'ESP32: 未设置';
      espPill.className = 'pill pill-muted';
    } else {
      espEl.textContent = `离线 · ${esp.host} (${esp.error || '无响应'})`;
      espEl.title = esp.hint || '';
      espEl.className = 'diag-val err';
      espPill.textContent = `ESP32: ${esp.error || '离线'}`;
      espPill.className = 'pill pill-err';
    }

    // Live row
    const liveEl = $('diag-live-val');
    if (live.ok) {
      liveEl.textContent = `正常 · ${live.fps_recent || 0} fps · 帧龄 ${live.last_frame_age_ms ?? '-'}ms`;
      liveEl.className = 'diag-val ok';
    } else if (live.active) {
      liveEl.textContent = `异常 · ${live.error || '等待新帧'}`;
      liveEl.className = 'diag-val warn';
    } else {
      liveEl.textContent = '未开启';
      liveEl.className = 'diag-val muted';
    }
  }

  async function runDiagnosticsCheck(showPopup = false) {
    const btns = [$('btn-diag-check'), $('btn-diag-check-card')];
    btns.forEach((b) => { if (b) b.disabled = true; });
    try {
      const res = await api('/api/diagnostics/status');
      if (res.ok && res.status) {
        renderDiagnostics(res.status);
        if (showPopup) {
          showModal('各设备连接状态查询', `<pre>${escapeHtml(JSON.stringify(res.status, null, 2))}</pre>`);
        }
      }
      refreshLogs();
    } finally {
      btns.forEach((b) => { if (b) b.disabled = false; });
    }
  }

  async function runReconnectSelfCheck() {
    const btns = [$('btn-diag-reconnect'), $('btn-diag-reconnect-card')];
    btns.forEach((b) => { if (b) { b.disabled = true; b.textContent = '自查重连中…'; } });
    try {
      const res = await api('/api/diagnostics/reconnect', { method: 'POST', body: { discover_esp_s: 3.0 } });
      if (res.ok) {
        if (res.config) applyConfigToInputs(res.config);
        if (res.status) renderDiagnostics(res.status);
        const lines = (res.steps || []).map((s) =>
          `${s.ok ? '✅' : '❌'} [${s.device}] ${s.step} — ${s.detail}`
        );
        const hints = [];
        if (res.status && res.status.minicam && res.status.minicam.hint) hints.push('• MiniCam: ' + res.status.minicam.hint);
        if (res.status && res.status.esp && res.status.esp.hint) hints.push('• ESP32: ' + res.status.esp.hint);
        const html = `<pre>${escapeHtml(lines.join('\n') + (hints.length ? '\n\n排查建议：\n' + hints.join('\n') : ''))}</pre>`;
        showModal('重连自查结果', html);
      }
      refreshLogs();
    } finally {
      if ($('btn-diag-reconnect')) { $('btn-diag-reconnect').disabled = false; $('btn-diag-reconnect').textContent = '🔄 重连自查'; }
      if ($('btn-diag-reconnect-card')) { $('btn-diag-reconnect-card').disabled = false; $('btn-diag-reconnect-card').textContent = '🔄 一键重连自查'; }
    }
  }

  $('btn-diag-check').onclick = () => runDiagnosticsCheck(true);
  $('btn-diag-check-card').onclick = () => runDiagnosticsCheck(false);
  $('btn-diag-reconnect').onclick = runReconnectSelfCheck;
  $('btn-diag-reconnect-card').onclick = runReconnectSelfCheck;

  // Initial boot
  async function boot() {
    const st = await api('/api/state');
    if (st.ok) {
      applyConfigToInputs(st.config);
      updateMockUI(st.mock);
      updateTrackingUI(st.tracking_enabled !== false);
      if (st.trajectory) renderTrajUI(st.trajectory);
      if (st.trajectory && st.trajectory.playing) pollTrajPlay();
      if (st.limits) renderLimitsUI(st.limits);
      else renderMotorPanel();
      if (st.limits && st.limits.probe && st.limits.probe.running) pollProbe();
      if (st.depth) renderDepthUI(st.depth);
      if (st.depth && st.depth.job && st.depth.job.running) pollDepth();
      renderFrontSideUI(st.front_side, st.face_switch);
      if ((st.front_side && st.front_side.running) || (st.face_switch && st.face_switch.running)) pollFrontSide();
      setLiveUI(Boolean(st.live && st.live.active));
      renderRecordJob(st.record_job);
      if (st.record_job && st.record_job.running) pollRecordJob();
    }
    refreshLogs();
    refreshRuns();
    runDiagnosticsCheck(false);
  }
  boot();
})();
