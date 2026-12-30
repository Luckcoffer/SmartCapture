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
  let poseGotoPollTimer = null;
  let lastDetData = null;
  let lastImgBox = null;
  let roiDrawMode = false;
  let roiDragging = false;
  let roiDragStart = null;
  let roiDragCur = null;
  let roiMarkedState = null;
  let lastRoiDetsSig = '';
  let lastRoiCropB64 = '';
  let lastLoadedFsClip = '';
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
    const hasDrag = roiDragging && roiDragStart && roiDragCur;
    if ((!show && !hasDrag) || !lastImgBox || $('live-img').classList.contains('hidden')) {
      svg.classList.add('hidden');
      return;
    }

    const d = (det && det.ok && det.data) ? det.data : null;
    const dw = Number((d && d.width) || 240);
    const dh = Number((d && d.height) || 320);
    svg.setAttribute('viewBox', `0 0 ${dw} ${dh}`);
    svg.classList.remove('hidden');

    const parts = [];
    parts.push(`<defs>
      <marker id="arr-side" markerWidth="6" markerHeight="6" refX="5" refY="3" orient="auto"><path d="M0,0 L6,3 L0,6 Z" fill="#fb923c"/></marker>
      <marker id="arr-top" markerWidth="6" markerHeight="6" refX="5" refY="3" orient="auto"><path d="M0,0 L6,3 L0,6 Z" fill="#facc15"/></marker>
      <marker id="arr-ref" markerWidth="5" markerHeight="5" refX="4" refY="2.5" orient="auto"><path d="M0,0 L5,2.5 L0,5 Z" fill="#38bdf8"/></marker>
    </defs>`);

    function pushFacesCentersAndTrends(faces, centers, transitions) {
      const facePalette = {
        front:  { stroke: '#38bdf8', fill: 'rgba(56,189,248,0.16)' },
        top:    { stroke: '#facc15', fill: 'rgba(250,204,21,0.18)' },
        bottom: { stroke: '#fb923c', fill: 'rgba(251,146,60,0.18)' },
        left:   { stroke: '#fb923c', fill: 'rgba(251,146,60,0.18)' },
        right:  { stroke: '#fb923c', fill: 'rgba(251,146,60,0.18)' },
        side:   { stroke: '#fb923c', fill: 'rgba(251,146,60,0.18)' },
      };
      if (Array.isArray(faces)) {
        for (const f of faces) {
          if (!Array.isArray(f.corners_px) || f.corners_px.length !== 4) continue;
          const pal = facePalette[f.name] || facePalette[f.role] || facePalette.front;
          const ptsStr = f.corners_px.map((p) => `${Number(p[0]).toFixed(1)},${Number(p[1]).toFixed(1)}`).join(' ');
          parts.push(`<polygon points="${ptsStr}" fill="${pal.fill}" stroke="${pal.stroke}" stroke-width="1.6"/>`);
        }
      }
      // 绘制面中心之间的移动趋势箭头（正面→侧面、正面→顶面、侧面→顶面）
      if (Array.isArray(transitions)) {
        for (const tr of transitions) {
          if (!Array.isArray(tr.from_px) || !Array.isArray(tr.to_px)) continue;
          const x1 = Number(tr.from_px[0]), y1 = Number(tr.from_px[1]);
          const x2 = Number(tr.to_px[0]), y2 = Number(tr.to_px[1]);
          if (Math.hypot(x2 - x1, y2 - y1) < 5) continue;
          const obsBoth = Boolean(tr.observed_both);
          if (!obsBoth && tr.from_role !== 'front') continue;
          const col = tr.to_role === 'top' ? '#facc15' : '#fb923c';
          const mk = tr.to_role === 'top' ? 'url(#arr-top)' : 'url(#arr-side)';
          const dash = obsBoth ? '' : ' stroke-dasharray="3,2" opacity="0.72"';
          parts.push(`<line x1="${x1.toFixed(1)}" y1="${y1.toFixed(1)}" x2="${x2.toFixed(1)}" y2="${y2.toFixed(1)}" stroke="${col}" stroke-width="${obsBoth ? 1.9 : 1.2}"${dash} marker-end="${mk}"/>`);
          if (obsBoth) {
            const mx = (x1 + x2) / 2, my = (y1 + y2) / 2;
            const lbl = `${tr.pair_label || ''}`;
            parts.push(`<text x="${mx.toFixed(1)}" y="${(my - 3).toFixed(1)}" text-anchor="middle" fill="${col}" font-size="7.2" font-weight="600" stroke="#0b0f17" stroke-width="1.8" paint-order="stroke">${escapeHtml(lbl)}</text>`);
          }
        }
      }
      // 绘制正面、侧面、顶面各自几何中心追踪点（十字准星 + 实心追踪点 + 面中心标签）
      if (centers && typeof centers === 'object') {
        const roleMeta = {
          front: { col: '#38bdf8', short: '正面' },
          side:  { col: '#fb923c', short: '侧面' },
          top:   { col: '#facc15', short: '顶面' },
        };
        for (const role of ['front', 'side', 'top']) {
          const c = centers[role];
          if (!c || !Array.isArray(c.center_px)) continue;
          const cx = Number(c.center_px[0]), cy = Number(c.center_px[1]);
          const rm = roleMeta[role];
          const obs = c.observed !== false;
          if (obs) {
            parts.push(`<circle cx="${cx.toFixed(1)}" cy="${cy.toFixed(1)}" r="4.8" fill="none" stroke="${rm.col}" stroke-width="1.4"/>`);
            parts.push(`<line x1="${(cx - 7).toFixed(1)}" y1="${cy.toFixed(1)}" x2="${(cx + 7).toFixed(1)}" y2="${cy.toFixed(1)}" stroke="#fff" stroke-width="0.9"/>`);
            parts.push(`<line x1="${cx.toFixed(1)}" y1="${(cy - 7).toFixed(1)}" x2="${cx.toFixed(1)}" y2="${(cy + 7).toFixed(1)}" stroke="#fff" stroke-width="0.9"/>`);
            parts.push(`<circle cx="${cx.toFixed(1)}" cy="${cy.toFixed(1)}" r="2.5" fill="${rm.col}" stroke="#0b0f17" stroke-width="0.8"/>`);
          } else {
            parts.push(`<circle cx="${cx.toFixed(1)}" cy="${cy.toFixed(1)}" r="3.2" fill="none" stroke="${rm.col}" stroke-width="1.1" stroke-dasharray="2,1.5" opacity="0.78"/>`);
          }
          const lbl = obs ? rm.short : `${rm.short}*`;
          parts.push(`<text x="${(cx + 6).toFixed(1)}" y="${Math.max(9, cy - 4).toFixed(1)}" fill="${rm.col}" font-size="8" font-weight="700" stroke="#0b0f17" stroke-width="2" paint-order="stroke">${escapeHtml(lbl)}</text>`);
        }
      }
      updateFaceTrendBar(centers, transitions);
    }

    function updateFaceTrendBar(centers, transitions) {
      const fmtC = (c, name) => {
        if (!c || !Array.isArray(c.center_px)) return `⊕ ${name}: --`;
        const tag = c.observed === false ? '(参考)' : '';
        return `⊕ ${name}${tag}: (${Math.round(c.center_px[0])},${Math.round(c.center_px[1])}) Δ(${(Number(c.dx || 0) * 100).toFixed(0)}%,${(Number(c.dy || 0) * 100).toFixed(0)}%)`;
      };
      if ($('ft-front')) $('ft-front').textContent = fmtC(centers && centers.front, '正面中心');
      if ($('ft-side')) $('ft-side').textContent = fmtC(centers && centers.side, '侧面中心');
      if ($('ft-top')) $('ft-top').textContent = fmtC(centers && centers.top, '顶面中心');
      if ($('ft-summary')) {
        if (Array.isArray(transitions) && transitions.length) {
          const obs = transitions.filter((t) => t.observed_both);
          const show = obs.length ? obs : transitions.slice(0, 2);
          $('ft-summary').textContent = '换面趋势参考：' + show.map((t) => t.trend_text).join('  ｜  ');
        } else {
          $('ft-summary').textContent = '换面趋势参考：识别到长方体后自动计算「正面→侧面 / 正面→顶面 / 侧面→顶面」中心移动向量';
        }
      }
    }

    // 1) 若正在鼠标拖拽绘制框选空间，优先渲染金色半透明预览选框
    if (hasDrag) {
      const nx0 = Math.min(roiDragStart.nx, roiDragCur.nx);
      const ny0 = Math.min(roiDragStart.ny, roiDragCur.ny);
      const nw = Math.abs(roiDragCur.nx - roiDragStart.nx);
      const nh = Math.abs(roiDragCur.ny - roiDragStart.ny);
      const rx = nx0 * dw, ry = ny0 * dh, rw = nw * dw, rh = nh * dh;
      parts.push(`<rect x="${rx}" y="${ry}" width="${rw}" height="${rh}" fill="rgba(250,204,21,0.16)" stroke="#facc15" stroke-width="2" stroke-dasharray="5,3" rx="2"/>`);
      const tip = `框选 ${(nw * 100).toFixed(0)}%×${(nh * 100).toFixed(0)}% (松手生效)`;
      parts.push(`<text x="${Math.max(3, rx + 3)}" y="${Math.max(12, ry - 4)}" fill="#facc15" font-size="9.5" font-family="ui-monospace,Consolas,monospace">${escapeHtml(tip)}</text>`);
    }

    if (!d) {
      svg.innerHTML = parts.join('');
      if (badge) {
        badge.textContent = '识别框: 未连K40(8091)';
        badge.className = 'badge badge-muted';
      }
      return;
    }

    // 2) 手动框选识别模式（显示手动框 + 模型在框内识别出的全部物体子框）
    if (d.roi_mode && Array.isArray(d.roi_bbox) && d.roi_bbox.length === 4) {
      const [rx, ry, rw, rh] = d.roi_bbox.map(Number);
      const hitMarked = Boolean(d.roi_contains_marked);
      const dets = Array.isArray(d.roi_detections) && d.roi_detections.length
        ? d.roi_detections
        : (Array.isArray(d.roi_model_bbox) && d.roi_model_bbox.length === 4
            ? [{
                bbox: d.roi_model_bbox,
                label: d.roi_matched_name || '框内物体',
                confidence: Number(d.roi_model_conf || 0),
                marked_match: hitMarked,
                marked_name: d.roi_matched_name || '',
                match_score: Number(d.roi_match_score || 0),
              }]
            : []);

      // 机械臂当前实际瞄准的目标中心（object 模式下指向主物体，space 模式下指向手动框中心）
      let tcx = rx + rw / 2, tcy = ry + rh / 2;
      if (Array.isArray(d.bbox) && d.bbox.length === 4 && d.visible) {
        tcx = Number(d.bbox[0]) + Number(d.bbox[2]) / 2;
        tcy = Number(d.bbox[1]) + Number(d.bbox[3]) / 2;
      }
      const rCol = hitMarked ? '#22c55e' : (dets.length ? '#38bdf8' : '#f59e0b');
      parts.push(`<line x1="${dw / 2}" y1="${dh / 2}" x2="${tcx}" y2="${tcy}" stroke="${rCol}" stroke-width="1.4" stroke-dasharray="3,2"/>`);
      parts.push(`<rect x="${rx}" y="${ry}" width="${rw}" height="${rh}" fill="${hitMarked ? 'rgba(34,197,94,0.08)' : 'rgba(56,189,248,0.08)'}" stroke="${rCol}" stroke-width="2" stroke-dasharray="6,3" rx="2"/>`);
      parts.push(`<circle cx="${tcx}" cy="${tcy}" r="3.4" fill="${rCol}" stroke="#0b0f17" stroke-width="1"/>`);

      // 绘制模型在手动框内识别到的全部物体子框（#1 主物体绿实线，其余候选青实线）
      dets.forEach((it, idx) => {
        if (!Array.isArray(it.bbox) || it.bbox.length !== 4) return;
        const [mx, my, mw, mh] = it.bbox.map(Number);
        const isPri = Boolean(it.marked_match) || idx === 0;
        const mCol = it.marked_match ? '#22c55e' : (idx === 0 ? '#4ade80' : '#38bdf8');
        parts.push(`<rect x="${mx}" y="${my}" width="${mw}" height="${mh}" fill="${isPri ? 'rgba(34,197,94,0.14)' : 'rgba(56,189,248,0.09)'}" stroke="${mCol}" stroke-width="${isPri ? 2 : 1.5}" rx="2"/>`);
        const rawLbl = it.label || '物体';
        const colorPrefix = (it.color && !rawLbl.includes(it.color)) ? `${it.color}` : '';
        const namePart = it.marked_match
          ? `✅${it.marked_name || '已标记'}`
          : `${colorPrefix}${rawLbl}`;
        const mTag = `#${idx + 1} ${namePart} ${(Number(it.confidence || 0) * 100).toFixed(0)}%`;
        const mty = Math.max(12, my - 3);
        parts.push(`<rect x="${Math.max(1, mx)}" y="${Math.max(0, mty - 10)}" width="${Math.min(dw - 2, mTag.length * 6.5 + 8)}" height="12" fill="rgba(11,15,23,0.84)" rx="2"/>`);
        parts.push(`<text x="${Math.max(3, mx + 3)}" y="${mty - 1}" fill="${mCol}" font-size="8.8" font-family="ui-monospace,Consolas,monospace">${escapeHtml(mTag)}</text>`);
      });

      // 绘制框内识别到的长方体「正面 + 顶面 + 侧面」多边形、三面几何中心追踪点及面间移动趋势箭头
      const roiFaces = d.roi_cuboid_faces || d.cuboid_faces || [];
      const roiCenters = (d.roi_face_centers && Object.keys(d.roi_face_centers).length) ? d.roi_face_centers : (d.face_centers || {});
      const roiTrans = (Array.isArray(d.roi_face_transitions) && d.roi_face_transitions.length) ? d.roi_face_transitions : (d.face_transitions || []);
      if (roiFaces.length || Object.keys(roiCenters).length) {
        pushFacesCentersAndTrends(roiFaces, roiCenters, roiTrans);
      }

      const rTag = hitMarked
        ? `框选 · 命中「${d.roi_matched_name || '已标记'}」`
        : (d.roi_cuboid_summary ? `框选 · ${d.roi_cuboid_summary}` : (dets.length ? `手动框 · 识别到 ${dets.length} 个物体` : '手动框 · 框内未见明显物体'));
      const rty = Math.max(13, ry - 4);
      parts.push(`<rect x="${Math.max(1, rx)}" y="${Math.max(0, rty - 11)}" width="${Math.min(dw - 2, rTag.length * 6.5 + 10)}" height="13" fill="rgba(11,15,23,0.82)" rx="2"/>`);
      parts.push(`<text x="${Math.max(3, rx + 3)}" y="${rty - 1}" fill="${rCol}" font-size="9.5" font-family="ui-monospace,Consolas,monospace">${escapeHtml(rTag)}</text>`);

      svg.innerHTML = parts.join('');
      if (badge) {
        badge.textContent = hitMarked
          ? `框选✅ ${d.roi_matched_name || '已标记'}`
          : (dets.length ? `框内识别 ${dets.length} 物` : '手动框选搜索中');
        badge.className = 'badge ' + (dets.length ? 'badge-ok' : 'badge-err');
      }
      updateRoiLiveBanner(d);
      renderRoiInspectBox({
        roi_mode: true,
        roi_detections: dets,
        frame_size: [dw, dh],
        crop_b64: lastRoiCropB64,
      }, false);
      return;
    }

    // 3) 默认全局自动识别框
    if (!d.visible || !Array.isArray(d.bbox) || d.bbox.length !== 4) {
      svg.innerHTML = parts.join('');
      if (badge) {
        badge.textContent = '识别: 搜索商品中';
        badge.className = 'badge badge-muted';
      }
      updateFaceTrendBar(null, null);
      updateRoiLiveBanner(d);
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

    parts.push(`<line x1="${dw / 2}" y1="${dh / 2}" x2="${cx}" y2="${cy}" stroke="#38bdf8" stroke-width="1.2" stroke-dasharray="3,2" opacity="0.75"/>`);
    parts.push(`<rect x="${bx}" y="${by}" width="${bw}" height="${bh}" fill="rgba(34,197,94,0.06)" stroke="${strokeCol}" stroke-width="1.8" rx="2"/>`);

    if ((Array.isArray(d.cuboid_faces) && d.cuboid_faces.length) || (d.face_centers && Object.keys(d.face_centers).length)) {
      pushFacesCentersAndTrends(d.cuboid_faces || [], d.face_centers || {}, d.face_transitions || []);
    } else if (Array.isArray(d.face_corners_px) && d.face_corners_px.length === 4) {
      parts.push(`<circle cx="${cx}" cy="${cy}" r="3.2" fill="${strokeCol}" stroke="#0b0f17" stroke-width="1"/>`);
      const ptsStr = d.face_corners_px.map((p) => `${Number(p[0]).toFixed(1)},${Number(p[1]).toFixed(1)}`).join(' ');
      parts.push(`<polygon points="${ptsStr}" fill="rgba(56,189,248,0.10)" stroke="#38bdf8" stroke-width="1.6"/>`);
      for (const p of d.face_corners_px) {
        parts.push(`<circle cx="${Number(p[0]).toFixed(1)}" cy="${Number(p[1]).toFixed(1)}" r="2.8" fill="#facc15"/>`);
      }
    } else {
      parts.push(`<circle cx="${cx}" cy="${cy}" r="3.2" fill="${strokeCol}" stroke="#0b0f17" stroke-width="1"/>`);
      updateFaceTrendBar(null, null);
    }

    const faceBrief = d.cuboid_face_summary ? ` · ${d.cuboid_face_summary}` : '';
    const tagTxt = `${d.state === 'tracked' ? '锁定' : '检出'} ${(conf * 100).toFixed(0)}% Δx:${dxPct}% Δy:${dyPct}%`;
    const ty = Math.max(13, by - 4);
    parts.push(`<rect x="${Math.max(1, bx)}" y="${Math.max(0, ty - 11)}" width="${Math.min(dw - 2, tagTxt.length * 5.8 + 10)}" height="13" fill="rgba(11,15,23,0.78)" rx="2"/>`);
    parts.push(`<text x="${Math.max(3, bx + 3)}" y="${ty - 1}" fill="${strokeCol}" font-size="9.5" font-family="ui-monospace,Consolas,monospace">${escapeHtml(tagTxt)}</text>`);
    svg.innerHTML = parts.join('');

    if (badge) {
      badge.textContent = `${confirmed ? '已锁定' : '跟踪中'} ${(conf * 100).toFixed(0)}%${faceBrief}`;
      badge.className = 'badge ' + (confirmed ? 'badge-ok' : 'badge-err');
    }
    updateRoiLiveBanner(d);
  }

  const ROI_SOURCE_CN = {
    yolo: 'YOLO模型',
    color_box: '彩色盒检测',
    foreground: '前景轮廓',
    marked_template: '标记模板',
  };

  function renderRoiInspectBox(roi, forceUpdate = true) {
    const box = $('roi-inspect-box');
    const list = $('roi-dets-list');
    const imgEl = $('img-roi-crop');
    const metaEl = $('roi-crop-meta');
    if (!box || !list) return;
    const active = Boolean(roi && (roi.roi_mode || roi.crop_b64 || (Array.isArray(roi.roi_detections) && roi.roi_detections.length)));
    if (!active) {
      box.classList.add('hidden');
      lastRoiDetsSig = '';
      return;
    }
    box.classList.remove('hidden');

    if (roi.crop_b64 && imgEl) {
      lastRoiCropB64 = roi.crop_b64;
      imgEl.src = 'data:image/jpeg;base64,' + roi.crop_b64;
      imgEl.classList.remove('hidden');
      if (metaEl) metaEl.textContent = roi.recognized_at ? `识别于 ${roi.recognized_at}` : '框内标注图(点放大)';
    } else if (imgEl && !lastRoiCropB64) {
      imgEl.classList.add('hidden');
      if (metaEl) metaEl.textContent = '实时识别中';
    }

    const dets = Array.isArray(roi.roi_detections) ? roi.roi_detections : [];
    const fs = Array.isArray(roi.frame_size) && roi.frame_size.length === 2 ? roi.frame_size : [240, 320];
    const fw = Math.max(1, Number(fs[0] || 240));
    const fh = Math.max(1, Number(fs[1] || 320));
    const sig = JSON.stringify(dets.map((x) => [
      x.label, x.color, x.marked_name, x.source, Math.round((x.confidence || 0) * 100),
      ...(Array.isArray(x.bbox) ? x.bbox.map((v) => Math.round(v / 6)) : []),
    ]));
    if (!forceUpdate && sig === lastRoiDetsSig) return;
    lastRoiDetsSig = sig;

    if (!dets.length) {
      list.innerHTML = '<div class="roi-det-empty">框内暂未识别到明显物体（可扩大选框、对准物体或点「🔍 重新识别」）</div>';
      return;
    }
    list.innerHTML = dets.map((it, idx) => {
      const b = Array.isArray(it.bbox) && it.bbox.length === 4 ? it.bbox : [0, 0, 0, 0];
      const bn = [
        Math.max(0, Math.min(1, b[0] / fw)).toFixed(4),
        Math.max(0, Math.min(1, b[1] / fh)).toFixed(4),
        Math.max(0.02, Math.min(1, b[2] / fw)).toFixed(4),
        Math.max(0.02, Math.min(1, b[3] / fh)).toFixed(4),
      ].join(',');
      const srcTag = ROI_SOURCE_CN[it.source] || it.source || '模型';
      const confPct = (Number(it.confidence || 0) * 100).toFixed(0);
      const areaTxt = it.area_pct != null ? ` · 占比 ${Number(it.area_pct).toFixed(0)}%` : '';
      const rawLbl = it.label || '物体';
      const colorTxt = (it.color && !rawLbl.includes(it.color)) ? `${it.color} · ` : '';
      const defaultName = `${(it.color && !rawLbl.includes(it.color)) ? it.color : ''}${rawLbl}`.replace(/\//g, '');
      const title = it.marked_match
        ? `#${idx + 1} ✅ 命中「${it.marked_name || '已标记物'}」(${(Number(it.match_score || 0) * 100).toFixed(0)}%)`
        : `#${idx + 1} ${colorTxt}${rawLbl} (${confPct}%)`;
      const meta = `${srcTag} · ${Math.round(b[2])}×${Math.round(b[3])}px${areaTxt}`;
      return `
        <div class="roi-det-item ${idx === 0 || it.marked_match ? 'primary' : ''}">
          <div class="roi-det-info">
            <div class="roi-det-title">${escapeHtml(title)}</div>
            <div class="roi-det-meta">${escapeHtml(meta)}</div>
          </div>
          <button class="btn btn-secondary btn-sm" data-mark-det-box="${escapeHtml(bn)}" data-mark-det-name="${escapeHtml(defaultName)}" title="将模型框出的此物体标记入库">🏷️ 标记此物</button>
        </div>
      `;
    }).join('');
  }

  function updateRoiLiveBanner(d) {
    const modeBadge = $('roi-mode-badge');
    const verdictEl = $('roi-verdict-text');
    const clearBtn = $('btn-roi-clear');
    const recBtn = $('btn-roi-recognize');
    const isRoi = Boolean(d && d.roi_mode);
    if (clearBtn) clearBtn.classList.toggle('hidden', !isRoi);
    if (recBtn) recBtn.classList.toggle('hidden', !isRoi);
    if (modeBadge) {
      if (isRoi) {
        const cnt = Array.isArray(d.roi_detections) ? d.roi_detections.length : (d.roi_model_detected ? 1 : 0);
        const remTxt = (d.roi_remaining_s != null && Number(d.roi_remaining_s) > 0)
          ? ` ${Number(d.roi_remaining_s).toFixed(1)}s`
          : '';
        modeBadge.textContent = d.roi_contains_marked
          ? `框选·命中${remTxt}`
          : (cnt > 0 ? `框选·检出${cnt}物${remTxt}` : `框选${remTxt}`);
        modeBadge.className = 'badge ' + (cnt > 0 || d.roi_contains_marked ? 'badge-ok' : 'badge-err');
      } else {
        modeBadge.textContent = '全局自动';
        modeBadge.className = 'badge badge-muted';
      }
    }
    if (verdictEl && isRoi && d.roi_verdict_text) {
      verdictEl.textContent = d.roi_verdict_text;
    } else if (verdictEl && !isRoi && !roiDrawMode) {
      verdictEl.textContent = '点「✏️ 手动框选识别」在画面拖出选框（有效 5 秒，机械臂或目标一动即自动消失，不长期滞留画面）';
    }
    if ($('marked-objects-list')) {
      const matchedId = isRoi && d.roi_contains_marked ? d.roi_matched_id : null;
      $('marked-objects-list').querySelectorAll('.marked-chip').forEach((ch) => {
        ch.classList.toggle('matched', Boolean(matchedId && ch.dataset.markId === matchedId));
      });
    }
  }

  function renderRoiMarkedUI(st) {
    if (!st) return;
    roiMarkedState = st;
    if (typeof st.tracking_enabled === 'boolean') {
      updateTrackingUI(st.tracking_enabled);
    }
    if ($('sel-roi-follow-mode')) {
      const fm = (st.roi && st.roi.roi_follow_mode) || st.follow_mode || 'all_faces';
      const allowed = ['all_faces', 'front_face', 'top_face', 'side_face', 'object', 'space', 'marked_only'];
      $('sel-roi-follow-mode').value = allowed.includes(fm) ? fm : 'all_faces';
    }
    if (st.roi) {
      if (!st.roi.roi_mode) lastRoiCropB64 = '';
      updateRoiLiveBanner(st.roi);
      renderRoiInspectBox(st.roi, true);
    }
    const listBox = $('marked-objects-list');
    if (!listBox) return;
    const items = st.marked_objects || [];
    if (!items.length) {
      listBox.innerHTML = '<span class="card-sub">已标记物体库为空（手动框选后可直接点上方「🏷️ 标记此物」入库）</span>';
      return;
    }
    const matchedId = (st.roi && st.roi.roi_contains_marked) ? st.roi.roi_matched_id : null;
    listBox.innerHTML = items.map((it) => `
      <div class="marked-chip ${matchedId === it.id ? 'matched' : ''}" data-mark-id="${escapeHtml(it.id)}" title="标记时间: ${escapeHtml(it.created_at || '')}">
        <img src="data:image/jpeg;base64,${it.thumb_b64}" alt="${escapeHtml(it.name)}">
        <span>${escapeHtml(it.name)}</span>
        <button class="marked-chip-del" data-del-mark="${escapeHtml(it.id)}" title="删除此标记物体">×</button>
      </div>
    `).join('');
  }

  // 鼠标在实时监视器上拖拽框选区域，松手即调用模型识别框内物体
  function setRoiDrawMode(on) {
    roiDrawMode = Boolean(on);
    const wrap = $('viewport-wrap');
    const btn = $('btn-roi-draw');
    if (wrap) wrap.classList.toggle('drawing-roi', roiDrawMode);
    if (btn) {
      btn.textContent = roiDrawMode ? '✏️ 拖拽画框中(点此退出)' : '✏️ 框选三面识别';
      btn.className = roiDrawMode ? 'btn btn-warn' : 'btn btn-secondary';
    }
    if (roiDrawMode && $('roi-verdict-text')) {
      $('roi-verdict-text').textContent = '请在上方实时画面中按住鼠标左键拖拽画框，可同时识别正面、顶面与侧面几何中心及移动趋势！';
    }
  }

  function clientToNorm(clientX, clientY) {
    const wrap = $('viewport-wrap');
    if (!wrap || !lastImgBox) return null;
    const rect = wrap.getBoundingClientRect();
    const x = clientX - rect.left - lastImgBox.left;
    const y = clientY - rect.top - lastImgBox.top;
    return {
      nx: Math.max(0, Math.min(1, x / Math.max(1, lastImgBox.width))),
      ny: Math.max(0, Math.min(1, y / Math.max(1, lastImgBox.height))),
    };
  }

  if ($('viewport-wrap')) {
    const wrap = $('viewport-wrap');
    wrap.addEventListener('pointerdown', (e) => {
      if (!roiDrawMode || e.button !== 0) return;
      const pt = clientToNorm(e.clientX, e.clientY);
      if (!pt) return;
      e.preventDefault();
      roiDragging = true;
      roiDragStart = pt;
      roiDragCur = pt;
      wrap.setPointerCapture(e.pointerId);
      renderDetectionOverlay(lastDetData);
    });
    wrap.addEventListener('pointermove', (e) => {
      if (!roiDragging) return;
      const pt = clientToNorm(e.clientX, e.clientY);
      if (!pt) return;
      roiDragCur = pt;
      renderDetectionOverlay(lastDetData);
    });
    const finishDrag = async (e) => {
      if (!roiDragging) return;
      roiDragging = false;
      try { wrap.releasePointerCapture(e.pointerId); } catch (_) {}
      const pt = clientToNorm(e.clientX, e.clientY) || roiDragCur;
      const s = roiDragStart;
      roiDragStart = null;
      roiDragCur = null;
      if (!s || !pt) { renderDetectionOverlay(lastDetData); return; }
      const nx = Math.min(s.nx, pt.nx);
      const ny = Math.min(s.ny, pt.ny);
      const nw = Math.abs(pt.nx - s.nx);
      const nh = Math.abs(pt.ny - s.ny);
      if (nw < 0.035 || nh < 0.035) {
        renderDetectionOverlay(lastDetData);
        return;
      }
      const followMode = ($('sel-roi-follow-mode') && $('sel-roi-follow-mode').value) || 'all_faces';
      if ($('roi-verdict-text')) $('roi-verdict-text').textContent = '⏳ 正在用模型识别框选区域内的正面/顶面/侧面与物体…';
      const res = await api('/api/roi/set', {
        method: 'POST',
        body: {
          bbox_norm: [nx, ny, nw, nh],
          follow_mode: followMode,
          only_follow_when_marked: followMode === 'marked_only',
          auto_enable_tracking: trackingEnabled,
        },
      });
      if (!res.ok) {
        alert('手动框选识别失败: ' + (res.error || '未知错误'));
      } else {
        setRoiDrawMode(false);
        renderRoiMarkedUI(res);
      }
      refreshLogs();
    };
    wrap.addEventListener('pointerup', finishDrag);
    wrap.addEventListener('pointercancel', finishDrag);
  }

  if ($('btn-roi-draw')) {
    $('btn-roi-draw').onclick = () => {
      if (!liveActive && $('live-img').classList.contains('hidden')) {
        alert('请先点击「▶ 开启实时预览」或「📸 抓拍单帧」后再在画面上框选');
        return;
      }
      setRoiDrawMode(!roiDrawMode);
    };
  }
  if ($('btn-roi-recognize')) {
    $('btn-roi-recognize').onclick = async () => {
      const btn = $('btn-roi-recognize');
      btn.disabled = true;
      try {
        if ($('roi-verdict-text')) $('roi-verdict-text').textContent = '⏳ 正在重新识别框内物体…';
        const res = await api('/api/roi/recognize', { method: 'POST', body: {} });
        if (!res.ok) {
          alert('重新识别失败: ' + (res.error || '请先框选区域'));
        } else {
          renderRoiMarkedUI(res);
        }
        refreshLogs();
      } finally {
        btn.disabled = false;
      }
    };
  }
  if ($('btn-roi-clear')) {
    $('btn-roi-clear').onclick = async () => {
      setRoiDrawMode(false);
      lastRoiCropB64 = '';
      const res = await api('/api/roi/clear', { method: 'POST', body: {} });
      if (res.ok) renderRoiMarkedUI(res);
      refreshLogs();
    };
  }
  if ($('sel-roi-follow-mode')) {
    $('sel-roi-follow-mode').onchange = async () => {
      if (roiMarkedState && Array.isArray(roiMarkedState.roi_norm) && roiMarkedState.roi_norm.length === 4) {
        const fm = $('sel-roi-follow-mode').value || 'all_faces';
        const res = await api('/api/roi/set', {
          method: 'POST',
          body: {
            bbox_norm: roiMarkedState.roi_norm,
            follow_mode: fm,
            only_follow_when_marked: fm === 'marked_only',
            auto_enable_tracking: trackingEnabled,
          },
        });
        if (res.ok) renderRoiMarkedUI(res);
        refreshLogs();
      }
    };
  }
  if ($('img-roi-crop')) {
    $('img-roi-crop').onclick = () => {
      if (!lastRoiCropB64) return;
      showModal('框内模型识别放大图', `<img src="data:image/jpeg;base64,${lastRoiCropB64}" style="max-width:100%;border-radius:6px;display:block;margin:0 auto;">`);
    };
  }
  if ($('roi-dets-list')) {
    $('roi-dets-list').onclick = async (e) => {
      const btn = e.target.closest('[data-mark-det-box]');
      if (!btn) return;
      const parts = btn.dataset.markDetBox.split(',').map(Number);
      if (parts.length !== 4 || parts.some((v) => !Number.isFinite(v))) return;
      const typed = ($('inp-mark-name') ? $('inp-mark-name').value : '').trim();
      const name = typed || btn.dataset.markDetName || '';
      const res = await api('/api/marked/add', { method: 'POST', body: { name, bbox_norm: parts } });
      if (!res.ok) {
        alert('标记物体失败: ' + (res.error || '未知错误'));
        return;
      }
      if ($('inp-mark-name')) $('inp-mark-name').value = '';
      renderRoiMarkedUI(res);
      refreshLogs();
    };
  }
  if ($('btn-mark-current')) {
    $('btn-mark-current').onclick = async () => {
      const name = ($('inp-mark-name') ? $('inp-mark-name').value : '').trim();
      const res = await api('/api/marked/add', { method: 'POST', body: { name } });
      if (!res.ok) {
        alert('标记物体失败: ' + (res.error || '请先在画面上拖拽框选物体'));
        return;
      }
      if ($('inp-mark-name')) $('inp-mark-name').value = '';
      renderRoiMarkedUI(res);
      refreshLogs();
    };
  }
  if ($('btn-mark-clear')) {
    $('btn-mark-clear').onclick = async () => {
      if (!confirm('确认清空全部已标记的目标物体库？')) return;
      const res = await api('/api/marked/clear', { method: 'POST', body: {} });
      if (res.ok) renderRoiMarkedUI(res);
      refreshLogs();
    };
  }
  if ($('marked-objects-list')) {
    $('marked-objects-list').onclick = async (e) => {
      const del = e.target.closest('[data-del-mark]');
      if (!del) return;
      const res = await api('/api/marked/delete', { method: 'POST', body: { id: del.dataset.delMark } });
      if (res.ok) renderRoiMarkedUI(res);
      refreshLogs();
    };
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
    if (cfg.local_save_dir && $('inp-local-save-dir')) {
      $('inp-local-save-dir').value = cfg.local_save_dir;
    }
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
  function bumpSegmentInput(baseVal) {
    const inp = $('inp-segment');
    if (!inp) return;
    const cur = (baseVal || inp.value || 's001').trim();
    const m = cur.match(/^(.*?)(\d+)$/);
    if (m) {
      inp.value = m[1] + String(Number(m[2]) + 1).padStart(m[2].length, '0');
    } else {
      inp.value = cur + '002';
    }
  }

  let lastAutoBumpedJobId = '';

  function renderRecordJob(job) {
    const banner = $('record-job-banner');
    if (!job || (!job.running && !job.result && !job.error)) {
      banner.classList.add('hidden');
      return;
    }
    if (job.segment_id && $('inp-segment') && job.running) {
      $('inp-segment').value = job.segment_id;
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
      if (job.job_id && lastAutoBumpedJobId !== job.job_id) {
        lastAutoBumpedJobId = job.job_id;
        bumpSegmentInput(r.segment_id || job.segment_id);
      }
      const f = r.file || {};
      const kb = f.size_bytes ? (f.size_bytes / 1024).toFixed(1) + ' KB' : '-';
      const runName = (job.run_dir || '').split(/[\\/]/).pop();
      const clipName = f.path ? f.path.split(/[\\/]/).pop() : '';
      const clipUrl = runName && clipName ? `/api/runs/file?path=${encodeURIComponent(runName + '/' + clipName)}` : '';
      const locTxt = (r.local_save && r.local_save.ok) ? ` · 💾 已存本地(${escapeHtml(r.local_save.filename || '')})` : '';
      const albTxt = (r.phone_album && r.phone_album.ok) ? ' · 📱 已自动存入手机相册' : '';
      banner.className = 'job-banner ok';
      banner.innerHTML = `✅ 录制校验通过 · <strong>${escapeHtml(r.task_id)}/${escapeHtml(r.segment_id)}</strong> · ${kb}${locTxt}${albTxt}` +
        (clipUrl ? ` <a href="${clipUrl}" download>下载 MP4</a>` : '');
      if (runName && clipName) {
        loadFsVideoOnPage(`${runName}/${clipName}`, {
          encoder: 'minicam_h264',
          local_save: r.local_save,
          phone_album: r.phone_album,
          completed_at: new Date().toTimeString().slice(0, 8),
        });
      }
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

    if (typeof data.tracking_enabled === 'boolean') {
      updateTrackingUI(data.tracking_enabled);
    }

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

  let cachedVideos = [];
  let lastVideosSig = '';
  async function refreshRuns(autoLoadNewest = false) {
    const res = await api('/api/runs');
    if (!res.ok) return;
    const runs = res.runs || [];
    const videos = Array.isArray(res.videos) ? res.videos : runs.filter((r) => Boolean(r.clip));
    cachedVideos = videos;

    if (res.local_save_dir && $('inp-local-save-dir') && document.activeElement !== $('inp-local-save-dir')) {
      $('inp-local-save-dir').value = res.local_save_dir;
    }
    if ($('tab-btn-runs')) {
      $('tab-btn-runs').textContent = `🎬 历史录制成品 (${videos.length}条视频 / ${runs.length}条记录)`;
    }
    if ($('fs-video-count')) {
      $('fs-video-count').textContent = `${videos.length} 条`;
      $('fs-video-count').className = 'badge ' + (videos.length ? 'badge-ok' : 'badge-muted');
    }

    // 累计渲染顶部成片历史列表（绝不删除旧视频！）
    const histBox = $('fs-video-history');
    if (histBox) {
      if (!videos.length) {
        histBox.innerHTML = '<div class="card-sub">暂无已录制 MP4 视频（录制完成后将按时间倒序永久累计在此）</div>';
      } else {
        histBox.innerHTML = videos.map((v, idx) => {
          const kb = v.clip_bytes ? `${(v.clip_bytes / 1024).toFixed(0)}KB` : '-';
          const dur = v.duration_s != null ? `${Number(v.duration_s).toFixed(1)}s · ` : '';
          const loc = v.local_save_path ? ' · 💾本地' : '';
          const alb = v.phone_album_path ? ' · 📱相册' : '';
          const active = lastLoadedFsClip === v.clip ? ' active' : '';
          return `
            <div class="fs-hist-item${active}" data-hist-play="${escapeHtml(v.clip)}">
              <div class="fs-hist-info">
                <div class="fs-hist-name">#${videos.length - idx} ${escapeHtml(v.clip.split('/').pop() || v.name)}</div>
                <div class="fs-hist-sub">${escapeHtml(v.time_str || v.name)} · ${dur}${kb}${loc}${alb}</div>
              </div>
              <div class="fs-hist-btns">
                <button class="btn btn-secondary btn-sm" data-hist-play="${escapeHtml(v.clip)}" title="在上方播放器播放">▶</button>
                <button class="btn btn-ghost btn-sm" data-hist-album="${escapeHtml(v.clip)}" title="复制到手机相册">📱</button>
                <a class="btn btn-ghost btn-sm" href="/api/runs/file?path=${encodeURIComponent(v.clip)}" download title="下载 MP4">⬇</a>
              </div>
            </div>
          `;
        }).join('');
      }
      const sig = videos.map((v) => v.clip).join('|');
      if (videos.length && (!lastLoadedFsClip || (autoLoadNewest && sig !== lastVideosSig))) {
        const newest = videos[0];
        loadFsVideoOnPage(newest.clip, {
          encoder: newest.encoder || 'H.264',
          recorded_sec: newest.duration_s,
          local_save: newest.local_save_path ? { ok: true, path: newest.local_save_path } : null,
          phone_album: newest.phone_album_path ? { ok: true, remote_path: newest.phone_album_path } : null,
          completed_at: newest.time_str || '',
        });
      }
      lastVideosSig = sig;
    }

    const box = $('runs-list');
    if (!runs.length) {
      box.innerHTML = '<div class="card-sub">暂无历史录制记录</div>';
      return;
    }
    box.innerHTML = runs.map((r) => {
      const badgeCls = r.ok === true ? 'badge-ok' : (r.ok === false ? 'badge-err' : 'badge-muted');
      const badgeTxt = r.state || (r.clip ? 'MP4' : (r.preview ? 'PREVIEW' : 'RUN'));
      const actions = [];
      if (r.has_summary) {
        actions.push(`<button data-view-json="${escapeHtml(r.name + '/summary.json')}">summary.json</button>`);
      }
      if (r.clip) {
        actions.push(`<button data-play-video="${escapeHtml(r.clip)}">▶ 播放 MP4</button>`);
        actions.push(`<button data-push-album="${escapeHtml(r.clip)}">📱 存手机相册</button>`);
        actions.push(`<a href="/api/runs/file?path=${encodeURIComponent(r.clip)}" download>下载 MP4</a>`);
      }
      if (r.preview) {
        actions.push(`<button data-view-img="${escapeHtml(r.preview)}">查看截图</button>`);
      }
      const extraMeta = [
        r.time_str || '',
        r.task_id ? `task=${r.task_id}/${r.segment_id || '-'}` : '',
        r.clip_bytes ? `${(r.clip_bytes / 1024).toFixed(0)}KB` : '',
        r.local_save_path ? '💾已存本地' : '',
        r.phone_album_path ? '📱已存相册' : '',
        r.fail_reason || '',
      ].filter(Boolean).join(' · ');
      return `
        <div class="run-item">
          <div class="run-head">
            <strong>${escapeHtml(r.name)}</strong>
            <span class="badge ${badgeCls}">${escapeHtml(badgeTxt)}</span>
          </div>
          <div class="card-sub">${escapeHtml(extraMeta)}</div>
          <div class="run-actions">${actions.join('')}</div>
        </div>
      `;
    }).join('');
  }

  if ($('fs-video-history')) {
    $('fs-video-history').onclick = async (e) => {
      const alb = e.target.closest('[data-hist-album]');
      if (alb) {
        e.stopPropagation();
        alb.disabled = true;
        try {
          const r = await api('/api/runs/push_album', { method: 'POST', body: { path: alb.dataset.histAlbum } });
          alert(r.ok ? r.message : ('复制到手机相册失败: ' + (r.message || r.reason || '未连接手机')));
          refreshLogs();
          refreshRuns(false);
        } finally {
          alb.disabled = false;
        }
        return;
      }
      if (e.target.closest('a')) return;
      const playEl = e.target.closest('[data-hist-play]');
      if (!playEl) return;
      const clip = playEl.dataset.histPlay;
      const found = cachedVideos.find((v) => v.clip === clip) || {};
      loadFsVideoOnPage(clip, {
        encoder: found.encoder || 'H.264',
        recorded_sec: found.duration_s,
        local_save: found.local_save_path ? { ok: true, path: found.local_save_path } : null,
        phone_album: found.phone_album_path ? { ok: true, remote_path: found.phone_album_path } : null,
        completed_at: found.time_str || '',
      }, true);
      refreshRuns(false);
    };
  }

  if ($('btn-pick-save-dir')) {
    $('btn-pick-save-dir').onclick = async () => {
      const btn = $('btn-pick-save-dir');
      btn.disabled = true;
      btn.textContent = '选择中…';
      try {
        const res = await api('/api/save_dir/pick', { method: 'POST', body: {} });
        if (res.local_save_dir && $('inp-local-save-dir')) {
          $('inp-local-save-dir').value = res.local_save_dir;
        }
        if (!res.ok) alert(res.error || '选择文件夹失败');
        refreshLogs();
      } finally {
        btn.disabled = false;
        btn.textContent = '📂 选择文件夹';
      }
    };
  }
  if ($('btn-save-dir-apply')) {
    $('btn-save-dir-apply').onclick = async () => {
      const p = ($('inp-local-save-dir') ? $('inp-local-save-dir').value : '').trim();
      if (!p) return;
      const res = await api('/api/save_dir/set', { method: 'POST', body: { local_save_dir: p } });
      if (!res.ok) { alert('设置保存目录失败: ' + (res.error || '未知错误')); return; }
      if ($('inp-local-save-dir')) $('inp-local-save-dir').value = res.local_save_dir;
      refreshLogs();
    };
  }
  if ($('btn-open-save-dir')) {
    $('btn-open-save-dir').onclick = async () => {
      const res = await api('/api/save_dir/open', { method: 'POST', body: {} });
      if (!res.ok) alert('打开目录失败: ' + (res.error || '未知错误'));
    };
  }

  // 每 4 秒自动后台刷新录制历史，确保新录制的视频无需手动刷新立刻出现！
  setInterval(() => { refreshRuns(false).catch(() => {}); }, 4000);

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
    const albBtn = e.target.closest('[data-push-album]');
    if (albBtn) {
      const p = albBtn.dataset.pushAlbum;
      albBtn.disabled = true;
      try {
        const res = await api('/api/runs/push_album', { method: 'POST', body: { path: p } });
        alert(res.ok ? res.message : ('复制到手机相册失败: ' + (res.message || res.reason || '未连接手机')));
        refreshLogs();
      } finally {
        albBtn.disabled = false;
      }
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
    if (res.used_segment_id && $('inp-segment')) $('inp-segment').value = res.used_segment_id;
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

  function getMoveTimeMs() {
    return Number($('sel-servo-speed') ? $('sel-servo-speed').value : 260) || 260;
  }

  async function sendManualStep(yawDir, pitchDir, quiet = false, repeatOverride = null) {
    const step = Number($('sel-servo-step').value);
    const repeat = repeatOverride != null ? repeatOverride : Number($('sel-servo-repeat').value);
    const yaw = yawDir * step;
    const pitch = pitchDir * step;
    const res = await api('/api/esp/servo_delta', {
      method: 'POST',
      body: { yaw_delta_deg: yaw, pitch_delta_deg: pitch, state: 'TRACKING', repeat, time_ms: getMoveTimeMs(), quiet },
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
    if (typeof res.tracking_enabled === 'boolean') updateTrackingUI(res.tracking_enabled);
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
      if (res.via_face_switch) {
        if (res.profile) renderSideProfileUI(res.profile);
        renderFrontSideUI(null, res.face_switch);
        pollFrontSide();
      } else if (res.servo && res.servo.ok) {
        updateServoUI(res.servo.data);
      } else if (!res.ok && res.message) {
        alert(res.message);
      }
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

  async function toggleTrackingSwitch() {
    const btn = $('btn-tracking-toggle');
    const nextState = !trackingEnabled;
    if (btn) btn.disabled = true;
    try {
      const res = await api('/api/esp/tracking', { method: 'POST', body: { enable: nextState } });
      refreshLogs();
      if (res.ok) {
        updateTrackingUI(res.tracking_enabled);
        $('servo-telemetry').textContent = res.tracking_enabled
          ? `视觉跟随已开启（ESP32=${res.esp_ok ? 'OK' : '未回'} · K40=${res.k40_ok ? 'OK' : '未连'}）`
          : `视觉跟随已关闭并刹停（ESP32=${res.esp_ok ? 'OK' : '未回'} · K40=${res.k40_ok ? 'OK' : '未连'}）`;
      } else {
        alert('切换跟随开关失败：' + (res.message || res.error || 'ESP32/K40 未响应'));
      }
    } finally {
      if (btn) btn.disabled = false;
    }
  }
  $('btn-tracking-toggle').onclick = toggleTrackingSwitch;
  if ($('pill-tracking')) {
    $('pill-tracking').style.cursor = 'pointer';
    $('pill-tracking').title = '点击快速开启/关闭视觉跟随';
    $('pill-tracking').onclick = toggleTrackingSwitch;
  }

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
  const AXIS_LABELS = ['0号 底座', '1号 大臂', '2号 小臂', '3号 腕部', '4号 滚转', '5号 爪/备'];
  const MOTOR_DEFS = [
    { ax: 0, name: '0号 底座', negText: '◀左', negDir: 1, posText: '右▶', posDir: -1 },
    { ax: 1, name: '1号 大臂', negText: '↗伸', negDir: -1, posText: '收↙', posDir: 1 },
    { ax: 2, name: '2号 小臂', negText: '▲抬', negDir: -1, posText: '压▼', posDir: 1 },
    { ax: 3, name: '3号 腕部', negText: '▼低', negDir: -1, posText: '抬▲', posDir: 1 },
    { ax: 4, name: '4号 滚转', negText: '↺左倾', negDir: 1, posText: '右倾↻', posDir: -1 },
    { ax: 5, name: '5号 备用', negText: '−减', negDir: -1, posText: '加+', posDir: 1 },
  ];
  const US_PER_DEG = 2000 / 270;
  // 4 号滚转轴按完整 360° (-180°~+180°) 映射满脉宽 500~2500us，其余轴按 270° (-135°~+135°)
  const axisUsPerDeg = (ax) => (Number(ax) === 4 ? (2000 / 360) : US_PER_DEG);
  const axisDegRange = (ax) => (Number(ax) === 4 ? 180 : 135);

  async function sendAxisDeltaExact(axis, deltaDeg, label, quiet = false) {
    const res = await api('/api/esp/axis', {
      method: 'POST',
      body: { axis, delta_deg: deltaDeg, time_ms: getMoveTimeMs(), label, quiet },
    });
    if (res.limits) renderLimitsUI(res.limits);
    if (res.servo && res.servo.ok) updateServoUI(res.servo.data);
    else if (res.udp_reply && res.udp_reply.ok) {
      updateServoUI({
        mode: 'uart2_bus_servo_active',
        angle_deg: res.udp_reply.angle_deg,
        pwm: res.udp_reply.pwm,
        last_state: res.udp_reply.action || 'axis_moved',
      });
    } else if (res.blocked) {
      $('servo-telemetry').textContent = `🛑 ${res.message || '已触及限位'}`;
    }
    if (res.trajectory) renderTrajUI(res.trajectory);
    if (!quiet) refreshLogs();
  }

  function renderMotorPanel() {
    const box = $('motor-control-list');
    if (!box) return;
    const axLimits = (limitsData && limitsData.axis_limits) || {
      '0': [620, 2380], '1': [820, 2240], '2': [780, 2220], '3': [720, 1850], '4': [500, 2500], '5': [500, 2500],
    };
    const realPwm = (limitsData && limitsData.last_real_pwm) || [];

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
                <button class="btn btn-ghost btn-fine motor-fine-btn" data-f-ax="${m.ax}" data-f-deg="${m.negDir * 0.5}" title="超精微调 ${m.negText} 0.5°">0.5</button>
                <button class="btn btn-ghost btn-fine motor-fine-btn" data-f-ax="${m.ax}" data-f-deg="${m.posDir * 0.5}" title="超精微调 ${m.posText} 0.5°">0.5</button>
                <button class="btn btn-secondary motor-jog-btn" data-m-ax="${m.ax}" data-m-dir="${m.posDir}" data-m-label="${m.name}${m.posText}">${m.posText}</button>
              </div>
            </div>
            <div class="motor-slider-row">
              <span id="motor-lo-${m.ax}">${pair[0]}</span>
              <input type="range" class="motor-slider" id="motor-sl-${m.ax}" data-sl-ax="${m.ax}" min="${pair[0]}" max="${pair[1]}" step="1" value="1500">
              <span id="motor-hi-${m.ax}">${pair[1]}</span>
              <input type="number" class="motor-deg-inp" id="motor-deg-${m.ax}" step="0.5" min="-${axisDegRange(m.ax)}" max="${axisDegRange(m.ax)}" placeholder="角度°" title="直接输入精确目标角度(°)">
              <button class="btn btn-secondary motor-go-btn" data-go-ax="${m.ax}" title="平稳移动到输入的目标角度">去</button>
            </div>
          </div>
        `;
      }).join('');

      // 绑定粗调点动 + 长按连续运动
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

      // 绑定 ±0.5° 超精微调按钮
      box.querySelectorAll('.motor-fine-btn').forEach((btn) => {
        btn.onclick = () => {
          const ax = Number(btn.dataset.fAx);
          const deg = Number(btn.dataset.fDeg);
          sendAxisDeltaExact(ax, deg, `${AXIS_LABELS[ax]}微调`, false);
        };
      });

      // 绑定精确角度输入直达（支持回车和点「去」）
      const goTargetDeg = async (ax) => {
        const inp = $(`motor-deg-${ax}`);
        if (!inp || inp.value === '') return;
        const deg = Number(inp.value);
        if (!Number.isFinite(deg)) return;
        const body = ax === 4
          ? { axis: 4, target_pwm: Math.round(1500 + deg * axisUsPerDeg(4)), time_ms: getMoveTimeMs(), label: `4号滚转直达${deg}°` }
          : { axis: ax, target_deg: deg, time_ms: getMoveTimeMs(), label: `${AXIS_LABELS[ax]}直达${deg}°` };
        const res = await api('/api/esp/axis', { method: 'POST', body });
        if (res.limits) renderLimitsUI(res.limits);
        if (res.servo && res.servo.ok) updateServoUI(res.servo.data);
        else if (res.blocked) $('servo-telemetry').textContent = '🛑 ' + (res.message || '已触及限位');
        refreshLogs();
      };
      box.querySelectorAll('.motor-go-btn').forEach((btn) => {
        btn.onclick = () => goTargetDeg(Number(btn.dataset.goAx));
      });
      box.querySelectorAll('.motor-deg-inp').forEach((inp) => {
        const ax = Number(inp.id.replace('motor-deg-', ''));
        inp.addEventListener('keydown', (e) => {
          if (e.key === 'Enter') { e.preventDefault(); goTargetDeg(ax); }
        });
      });

      // 绑定 1us 高精度滑块目标位置直达
      box.querySelectorAll('.motor-slider').forEach((sl) => {
        const ax = Number(sl.dataset.slAx);
        sl.addEventListener('input', () => {
          sl.dataset.dragging = '1';
          const p = Number(sl.value);
          const deg = ((p - 1500) / axisUsPerDeg(ax)).toFixed(1);
          const el = $(`motor-val-${ax}`);
          if (el) el.innerHTML = `目标 ${deg}° <small>${p}us</small>`;
          const inp = $(`motor-deg-${ax}`);
          if (inp && document.activeElement !== inp) inp.value = deg;
        });
        sl.addEventListener('change', async () => {
          sl.dataset.dragging = '';
          const tgtPwm = Number(sl.value);
          const res = await api('/api/esp/axis', {
            method: 'POST',
            body: { axis: ax, target_pwm: tgtPwm, time_ms: getMoveTimeMs(), label: AXIS_LABELS[ax] },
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
      const inp = $(`motor-deg-${m.ax}`);
      if (valEl && (!sl || !sl.dataset.dragging)) {
        if (p != null) {
          const deg = ((p - 1500) / axisUsPerDeg(m.ax)).toFixed(1);
          valEl.innerHTML = `${deg}° <small>${Math.round(p)}us</small>`;
          if (inp && document.activeElement !== inp) inp.value = deg;
        } else {
          valEl.innerHTML = `<small>未接/待回读</small>`;
        }
      }
    });
  }

  if ($('btn-axis4-level')) {
    $('btn-axis4-level').onclick = async () => {
      const res = await api('/api/esp/roll360', { method: 'POST', body: { action: 'goto_deg', deg: 0.0, time_ms: 350 } });
      if (res.limits) renderLimitsUI(res.limits);
      if (res.servo && res.servo.ok) updateServoUI(res.servo.data);
      refreshLogs();
    };
  }
  document.querySelectorAll('.roll-preset-btn').forEach((btn) => {
    btn.onclick = async () => {
      const deg = Number(btn.dataset.rollDeg);
      const res = await api('/api/esp/roll360', { method: 'POST', body: { action: 'goto_deg', deg, time_ms: getMoveTimeMs() } });
      if (res.limits) renderLimitsUI(res.limits);
      if (res.servo && res.servo.ok) updateServoUI(res.servo.data);
      else if (res.blocked) $('servo-telemetry').textContent = '🛑 ' + (res.message || '已触及限位');
      refreshLogs();
    };
  });
  if ($('btn-roll-spin-l')) {
    $('btn-roll-spin-l').onclick = async () => {
      const res = await api('/api/esp/roll360', { method: 'POST', body: { action: 'spin360', pwm: 1720, time_ms: 0 } });
      if (!res.ok) alert('连续旋转指令未收到回复（请在 Thonny 按 F5 更新最新版 esp32_udp_arm.py）');
      refreshLogs();
    };
  }
  if ($('btn-roll-spin-r')) {
    $('btn-roll-spin-r').onclick = async () => {
      const res = await api('/api/esp/roll360', { method: 'POST', body: { action: 'spin360', pwm: 1280, time_ms: 0 } });
      if (!res.ok) alert('连续旋转指令未收到回复（请在 Thonny 按 F5 更新最新版 esp32_udp_arm.py）');
      refreshLogs();
    };
  }
  if ($('btn-roll-spin-stop')) {
    $('btn-roll-spin-stop').onclick = async () => {
      await api('/api/esp/roll360', { method: 'POST', body: { action: 'spin_stop' } });
      await api('/api/esp/roll360', { method: 'POST', body: { action: 'position' } });
      refreshLogs();
    };
  }

  if ($('btn-motors-sync')) {
    $('btn-motors-sync').onclick = async () => {
      const res = await api('/api/esp/read_state', { method: 'POST', body: {} });
      if (res.ok && res.limits) renderLimitsUI(res.limits);
      refreshLogs();
    };
  }

  // ------------------------------------------------------------------ 目标最终位置记录与任意位置一键直达
  function renderSavedPosesUI(st) {
    if (!st) return;
    const poses = st.poses || [];
    const goto = st.goto || {};
    const badge = $('pose-goto-badge');
    const txt = $('pose-goto-text');
    if (badge) {
      if (goto.running) {
        badge.textContent = `直达中 ${goto.progress || 0}/${goto.total || '?'}`;
        badge.className = 'badge badge-err';
      } else {
        badge.textContent = `已存 ${poses.length} 个`;
        badge.className = 'badge ' + (poses.length ? 'badge-ok' : 'badge-muted');
      }
    }
    if (txt && goto.message) {
      txt.textContent = goto.message;
    }
    const listBox = $('saved-poses-list');
    if (!listBox) return;
    if (!poses.length) {
      listBox.innerHTML = '<div class="card-sub">尚未记录目标最终位置（摆好位置后点上方「📌 记录当前位置」）</div>';
      return;
    }
    listBox.innerHTML = poses.map((p) => {
      const degs = Array.isArray(p.deg) ? p.deg.slice(0, 5).map((v, idx) => `${idx}:${v == null ? '-' : Number(v).toFixed(0) + '°'}`).join(' ') : '-';
      const isActive = goto.running && goto.pose_id === p.id;
      return `
        <div class="saved-pose-item">
          <div class="saved-pose-top">
            <span class="saved-pose-name">${escapeHtml(p.name || p.id)}</span>
            <div class="saved-pose-btns">
              <button class="btn ${isActive ? 'btn-danger' : 'btn-primary'}" data-pose-goto="${escapeHtml(p.id)}">${isActive ? '⏹ 停止' : '🚀 一键直达'}</button>
              <button class="btn btn-secondary" data-pose-update="${escapeHtml(p.id)}" title="用当前机械臂位置覆盖此记录">覆盖</button>
              <button class="btn btn-ghost" data-pose-del="${escapeHtml(p.id)}">删</button>
            </div>
          </div>
          <div class="saved-pose-meta">${escapeHtml(degs)} · ${escapeHtml(p.updated_at || p.created_at || '')}</div>
        </div>
      `;
    }).join('');
  }

  async function pollPoseGoto() {
    clearTimeout(poseGotoPollTimer);
    const res = await api('/api/poses');
    if (res.ok) {
      renderSavedPosesUI(res);
      if (res.goto && res.goto.running) {
        poseGotoPollTimer = setTimeout(pollPoseGoto, 350);
      } else {
        refreshLogs();
        api('/api/esp/servo').then((s) => { if (s.ok) updateServoUI(s.data); }).catch(() => {});
        refreshLimits(false).catch(() => {});
      }
    }
  }

  if ($('btn-pose-record')) {
    $('btn-pose-record').onclick = async () => {
      const name = ($('inp-pose-name').value || '').trim();
      const res = await api('/api/poses/record', { method: 'POST', body: { name } });
      if (!res.ok) {
        alert('记录当前位置失败: ' + (res.error || '请确认 ESP32 在线且主电源已开'));
        return;
      }
      $('inp-pose-name').value = '';
      renderSavedPosesUI(res.state);
      if ($('pose-goto-text')) $('pose-goto-text').textContent = `✅ 已记录「${res.pose.name}」并永久保存，随时可从任意位置一键直达！`;
      refreshLogs();
    };
  }
  if ($('btn-pose-unlock')) {
    $('btn-pose-unlock').onclick = async () => {
      const res = await api('/api/esp/torque', { method: 'POST', body: { enable: false } });
      if ($('pose-goto-text')) {
        $('pose-goto-text').textContent = res.ok
          ? '🔓 已卸力（请托住机械臂手动摆到目标最终位置 → 点「🔒 锁紧」→ 点「📌 记录当前位置」）'
          : '卸力失败：请确认 ESP32 在线';
      }
      refreshLogs();
    };
  }
  if ($('btn-pose-lock')) {
    $('btn-pose-lock').onclick = async () => {
      const res = await api('/api/esp/torque', { method: 'POST', body: { enable: true } });
      await refreshLimits(true);
      if ($('pose-goto-text')) {
        $('pose-goto-text').textContent = res.ok ? '🔒 已恢复锁紧并回读当前位置，现在可点「📌 记录当前位置」' : '锁紧失败';
      }
      refreshLogs();
    };
  }
  if ($('saved-poses-list')) {
    $('saved-poses-list').onclick = async (e) => {
      const gotoBtn = e.target.closest('[data-pose-goto]');
      if (gotoBtn) {
        const id = gotoBtn.dataset.poseGoto;
        const cur = await api('/api/poses');
        if (cur.ok && cur.goto && cur.goto.running && cur.goto.pose_id === id) {
          const sr = await api('/api/poses/stop', { method: 'POST', body: {} });
          if (sr.ok) renderSavedPosesUI(sr.state);
          return;
        }
        const safe_lift = !$('chk-pose-safelift') || $('chk-pose-safelift').checked;
        const res = await api('/api/poses/goto', { method: 'POST', body: { id, safe_lift } });
        if (!res.ok) { alert('无法直达: ' + (res.error || '未知错误')); return; }
        updateTrackingUI(false);
        renderSavedPosesUI(res.state);
        pollPoseGoto();
        return;
      }
      const updBtn = e.target.closest('[data-pose-update]');
      if (updBtn) {
        const id = updBtn.dataset.poseUpdate;
        const res = await api('/api/poses/record', { method: 'POST', body: { overwrite_id: id } });
        if (!res.ok) { alert('覆盖失败: ' + (res.error || '未知错误')); return; }
        renderSavedPosesUI(res.state);
        if ($('pose-goto-text')) $('pose-goto-text').textContent = `✅ 已用当前位置覆盖更新「${res.pose.name}」`;
        refreshLogs();
        return;
      }
      const delBtn = e.target.closest('[data-pose-del]');
      if (delBtn) {
        const res = await api('/api/poses/delete', { method: 'POST', body: { id: delBtn.dataset.poseDel } });
        if (res.ok) renderSavedPosesUI(res.state);
        refreshLogs();
      }
    };
  }

  // ------------------------------------------------------------------ 一键换面、侧面机位精调标定与自动正侧面连拍
  function formatDegsBrief(arr) {
    if (!Array.isArray(arr)) return null;
    return arr.slice(0, 5).map((v, i) => `${i}:${v == null ? '-' : Number(v).toFixed(1) + '°'}`).join(' ');
  }

  function renderSideProfileUI(prof) {
    if (!prof) return;
    if ($('sel-fs-mode') && prof.mode) $('sel-fs-mode').value = prof.mode;
    if ($('sel-fs-dir') && prof.side_dir) $('sel-fs-dir').value = prof.side_dir;
    const orb = prof.orbit || {};
    const setIfIdle = (id, val) => {
      const el = $(id);
      if (el && val != null && document.activeElement !== el) el.value = String(val);
    };
    setIfIdle('inp-orb-yaw', orb.yaw_deg);
    setIfIdle('inp-orb-sh', orb.shoulder_deg);
    setIfIdle('inp-orb-el', orb.elbow_deg);
    setIfIdle('inp-orb-wr', orb.wrist_deg);
    setIfIdle('inp-orb-roll', orb.roll_deg);
    setIfIdle('inp-orb-lift', orb.lift_deg);
    setIfIdle('inp-orb-align', orb.auto_align_s);
    setIfIdle('inp-orb-speed', orb.speed);

    if ($('cal-front-txt')) {
      const fTxt = formatDegsBrief(prof.calibrated_front_deg);
      $('cal-front-txt').textContent = fTxt ? `已标定 · ${fTxt}` : '未标定（自动以出发前当前位置为正面）';
    }
    if ($('cal-side-txt')) {
      const sTxt = formatDegsBrief(prof.calibrated_side_deg);
      $('cal-side-txt').textContent = sTxt ? `已标定 · ${sTxt}` : '未标定（将按下方绕拍参数运行）';
    }
  }

  function readSideProfileInputs() {
    return {
      mode: $('sel-fs-mode') ? $('sel-fs-mode').value : 'orbit',
      side_dir: $('sel-fs-dir') ? $('sel-fs-dir').value : 'right',
      orbit: {
        yaw_deg: Number($('inp-orb-yaw').value),
        shoulder_deg: Number($('inp-orb-sh').value),
        elbow_deg: Number($('inp-orb-el').value),
        wrist_deg: Number($('inp-orb-wr').value),
        roll_deg: Number($('inp-orb-roll').value),
        lift_deg: Number($('inp-orb-lift').value),
        auto_align_s: Number($('inp-orb-align').value),
        speed: Number($('inp-orb-speed').value),
      },
    };
  }

  function loadFsVideoOnPage(clipPath, wf, autoPlay = false) {
    const box = $('fs-video-box');
    const vid = $('fs-video-player');
    const dl = $('btn-fs-video-dl');
    const big = $('btn-fs-video-big');
    const meta = $('fs-video-meta');
    const title = $('fs-video-title');
    if (!box || !vid || !clipPath) return;
    box.classList.remove('hidden');
    vid.classList.remove('hidden');
    const url = '/api/runs/file?path=' + encodeURIComponent(clipPath);
    if (dl) {
      dl.href = url;
      dl.download = clipPath.split('/').pop() || 'front_side.mp4';
    }
    if (big) {
      big.onclick = () => showModal(
        '正侧面自动导出视频流播放',
        `<video src="${url}&t=${Date.now()}" controls autoplay playsinline style="width:100%;max-height:70vh;background:#000;border-radius:6px;"></video>`
      );
    }
    const alb = $('btn-fs-video-album');
    if (alb) {
      alb.onclick = async () => {
        alb.disabled = true;
        try {
          const r = await api('/api/runs/push_album', { method: 'POST', body: { path: clipPath } });
          alert(r.ok ? r.message : ('复制到手机相册失败: ' + (r.message || r.reason || '未连接手机')));
          refreshLogs();
          refreshRuns(false);
        } finally {
          alb.disabled = false;
        }
      };
    }
    if (title) {
      const locOk = Boolean(wf && wf.local_save && wf.local_save.ok);
      const albOk = Boolean(wf && wf.phone_album && wf.phone_album.ok);
      title.textContent = `🎬 ${clipPath.split('/').pop()}` + (locOk ? ' · 💾已存本地' : '') + (albOk ? ' · 📱已入相册' : '');
    }
    if (meta && wf) {
      const dur = wf.recorded_sec != null ? `${Number(wf.recorded_sec).toFixed(1)}s` : '-';
      const fr = wf.recorded_frames != null ? ` · ${wf.recorded_frames}帧` : '';
      const enc = wf.encoder || 'H.264';
      const ts = wf.completed_at ? ` · ${wf.completed_at}` : '';
      const locPath = (wf.local_save && wf.local_save.ok) ? ` · 本地: ${wf.local_save.path}` : '';
      const albPath = (wf.phone_album && wf.phone_album.ok) ? ` · 相册: ${wf.phone_album.remote_path}` : '';
      meta.textContent = `编码: ${enc} · 时长: ${dur}${fr}${ts}${locPath}${albPath}`;
    }
    if (lastLoadedFsClip !== clipPath || autoPlay) {
      lastLoadedFsClip = clipPath;
      vid.src = url + '&t=' + Date.now();
      vid.load();
      if (autoPlay) vid.play().catch(() => {});
    }
  }

  function renderFrontSideUI(wf, fs) {
    const badge = $('fs-status-badge');
    const txt = $('fs-status-text');
    const btnAuto = $('btn-fs-auto');
    const recBanner = $('fs-rec-banner');

    if (recBanner) {
      if (wf && wf.running && wf.recording_active) {
        recBanner.classList.remove('hidden');
        recBanner.textContent = `🔴 正在自动记录视频流… 已录 ${Number(wf.recorded_sec || 0).toFixed(1)}s (${wf.recorded_frames || 0} 帧)`;
      } else {
        recBanner.classList.add('hidden');
      }
    }

    if (wf && wf.final_clip) {
      loadFsVideoOnPage(wf.final_clip, wf);
    }

    if (wf && wf.running) {
      const stageCn = {
        front_move: '回正面',
        front_align: '正面识别居中',
        front_stable: '正面稳定5秒',
        record_front: '正面录流中',
        switch_side: '自动转侧面',
        align_side: '侧面追踪居中',
        record_side: '侧面录流中',
        export: '导出视频流',
      };
      if (badge) { badge.textContent = stageCn[wf.stage] || wf.stage || '运行中'; badge.className = 'badge badge-err'; }
      if (txt) txt.textContent = wf.message || '自动正→侧居中连拍中…';
      if (btnAuto) { btnAuto.textContent = '⏹ 停止当前识别录制流程'; btnAuto.className = 'btn btn-danger btn-lg hero-cta-btn'; }
      return;
    }
    if (btnAuto) { btnAuto.textContent = '🎬 点击一键识别并开始录制导出（正→侧自动居中）'; btnAuto.className = 'btn btn-success btn-lg hero-cta-btn'; }
    if (wf && wf.stage === 'done' && wf.final_clip) {
      if (badge) { badge.textContent = '视频流已加载'; badge.className = 'badge badge-ok'; }
      if (txt) {
        const url = '/api/runs/file?path=' + encodeURIComponent(wf.final_clip);
        txt.innerHTML = `✅ ${escapeHtml(wf.message || '已导出并加载视频')} · <a href="${url}" download>下载 MP4</a>`;
      }
      return;
    }
    if (fs && fs.running) {
      if (badge) { badge.textContent = fs.aligning ? '追踪居中中' : '换面中'; badge.className = 'badge badge-err'; }
      if (txt) txt.textContent = fs.message || '五轴平滑换面中…';
    } else if (fs && fs.message) {
      if (badge) {
        badge.textContent = fs.current_face === 'side'
          ? (fs.side_centered ? '侧面·已居中' : '当前:侧面')
          : (fs.front_centered ? '正面·已居中' : '当前:正面');
        badge.className = 'badge badge-ok';
      }
      if (txt && (!wf || wf.stage === 'idle' || wf.stage === 'stopped')) txt.textContent = fs.message;
    }
  }

  async function pollFrontSide() {
    clearTimeout(fsPollTimer);
    const res = await api('/api/workflow/front_side/status');
    if (res.ok) {
      if (typeof res.tracking_enabled === 'boolean') updateTrackingUI(res.tracking_enabled);
      if (res.profile) renderSideProfileUI(res.profile);
      renderFrontSideUI(res.workflow, res.face_switch);
      if ((res.workflow && res.workflow.running) || (res.face_switch && res.face_switch.running)) {
        fsPollTimer = setTimeout(pollFrontSide, 450);
      } else {
        refreshLogs();
        refreshRuns(true);
        api('/api/esp/servo').then((s) => { if (s.ok) updateServoUI(s.data); }).catch(() => {});
        refreshLimits(false).catch(() => {});
      }
    }
  }

  if ($('btn-cal-front')) {
    $('btn-cal-front').onclick = async () => {
      const res = await api('/api/side_profile/calibrate', { method: 'POST', body: { which: 'front' } });
      if (!res.ok) { alert('标定正面失败: ' + (res.error || '请确认 ESP32 在线')); return; }
      renderSideProfileUI(res.profile);
      if ($('fs-status-text')) $('fs-status-text').textContent = '✅ 已把当前位姿永久保存为「正面机位」';
      refreshLogs();
    };
  }
  if ($('btn-cal-side')) {
    $('btn-cal-side').onclick = async () => {
      const res = await api('/api/side_profile/calibrate', { method: 'POST', body: { which: 'side' } });
      if (!res.ok) { alert('标定侧面失败: ' + (res.error || '请确认 ESP32 在线')); return; }
      renderSideProfileUI(res.profile);
      if ($('fs-status-text')) $('fs-status-text').textContent = '✅ 已把当前位姿保存为「侧面机位」并自动切换为已标定模式！';
      refreshLogs();
    };
  }
  if ($('btn-cal-side-clear')) {
    $('btn-cal-side-clear').onclick = async () => {
      const res = await api('/api/side_profile/calibrate', { method: 'POST', body: { which: 'clear_side' } });
      if (res.ok) renderSideProfileUI(res.profile);
      refreshLogs();
    };
  }
  if ($('btn-side-profile-save')) {
    $('btn-side-profile-save').onclick = async () => {
      const res = await api('/api/side_profile/update', { method: 'POST', body: readSideProfileInputs() });
      if (!res.ok) { alert('保存失败: ' + (res.error || '未知错误')); return; }
      renderSideProfileUI(res.profile);
      if ($('fs-status-text')) $('fs-status-text').textContent = '✅ 侧面绕拍精调参数已保存到本地并生效';
      refreshLogs();
    };
  }
  if ($('btn-switch-stop')) {
    $('btn-switch-stop').onclick = async () => {
      await api('/api/esp/switch_face/stop', { method: 'POST', body: {} });
      await sendStopAll();
      pollFrontSide();
    };
  }
  if ($('btn-switch-side')) {
    $('btn-switch-side').onclick = async () => {
      const inp = readSideProfileInputs();
      const autoLink = !$('chk-front-auto-side') || $('chk-front-auto-side').checked;
      const retFront = Boolean($('chk-fs-return-front') && $('chk-fs-return-front').checked);
      const sec = Number($('sel-fs-sec') ? $('sel-fs-sec').value : 4) || 4;
      await api('/api/side_profile/update', { method: 'POST', body: inp }).catch(() => {});
      const res = await api('/api/esp/switch_face', {
        method: 'POST',
        body: {
          target: 'side',
          ...inp,
          align_until_center: true,
          auto_record_if_front_centered: autoLink,
          front_sec: sec,
          side_sec: sec,
          return_front_after: retFront,
        },
      });
      if (!res.ok) { alert('侧面切换失败: ' + (res.error || '未知错误')); return; }
      if (res.profile) renderSideProfileUI(res.profile);
      renderFrontSideUI(res.workflow || null, res.face_switch);
      pollFrontSide();
    };
  }
  if ($('btn-switch-front')) {
    $('btn-switch-front').onclick = async () => {
      const inp = readSideProfileInputs();
      const autoLink = !$('chk-front-auto-side') || $('chk-front-auto-side').checked;
      const retFront = Boolean($('chk-fs-return-front') && $('chk-fs-return-front').checked);
      const sec = Number($('sel-fs-sec') ? $('sel-fs-sec').value : 4) || 4;
      await api('/api/side_profile/update', { method: 'POST', body: inp }).catch(() => {});
      const res = await api('/api/esp/switch_face', {
        method: 'POST',
        body: {
          target: 'front',
          ...inp,
          align_until_center: true,
          auto_side_when_centered: autoLink,
          front_sec: sec,
          side_sec: sec,
          return_front_after: retFront,
        },
      });
      if (!res.ok) { alert('正面识别启动失败: ' + (res.error || '未知错误')); return; }
      if (res.profile) renderSideProfileUI(res.profile);
      renderFrontSideUI(res.workflow || null, res.face_switch);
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
      const inp = readSideProfileInputs();
      await api('/api/side_profile/update', { method: 'POST', body: inp }).catch(() => {});
      const sec = Number($('sel-fs-sec').value) || 4;
      const retFront = Boolean($('chk-fs-return-front') && $('chk-fs-return-front').checked);
      const task_id = ($('inp-task').value || '').trim();
      const res = await api('/api/workflow/front_side/start', {
        method: 'POST',
        body: {
          task_id,
          front_sec: sec,
          side_sec: sec,
          side_mode: inp.mode,
          side_dir: inp.side_dir,
          wait_front_center: true,
          return_front_after: retFront,
        },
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
      body: { axis, delta_deg: delta, time_ms: getMoveTimeMs(), label, quiet },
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
      if (st.side_profile) renderSideProfileUI(st.side_profile);
      renderFrontSideUI(st.front_side, st.face_switch);
      if ((st.front_side && st.front_side.running) || (st.face_switch && st.face_switch.running)) pollFrontSide();
      if (st.poses) renderSavedPosesUI(st.poses);
      if (st.poses && st.poses.goto && st.poses.goto.running) pollPoseGoto();
      if (st.roi) renderRoiMarkedUI(st.roi);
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
