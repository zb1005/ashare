(() => {
  const teamState = {
    activeTab: "all", // "all" | "large_cap" | "small_growth" | "anomaly" | "history"
    posChartMode: "quarterly", // "quarterly" | "daily"
    sortBy: "default",
    report: null,
    history: [],
    loading: false,
    bootstrapped: false,
  };

  const els = {
    sourceSelect: document.getElementById("team-select-source"),
    btnScan: document.getElementById("btn-run-team-scan"),
    btnExportMd: document.getElementById("btn-team-export-md"),
    btnExportHtml: document.getElementById("btn-team-export-html"),
    statusBar: document.getElementById("status-bar"),

    metaStamp: document.getElementById("team-meta-stamp"),
    stanceBody: document.getElementById("team-stance-body"),
    flowChartBody: document.getElementById("team-flow-chart-body"),
    posChartBody: document.getElementById("team-pos-chart-body"),
    posSubtitle: document.getElementById("team-pos-subtitle"),
    notesBar: document.getElementById("team-notes-bar"),
    tableFilters: document.getElementById("team-table-filters"),
    sortSelect: document.getElementById("team-sort-select"),
    workspaceBody: document.getElementById("team-workspace-body"),

    cntAll: document.getElementById("team-cnt-all"),
    cntLarge: document.getElementById("team-cnt-large"),
    cntSmall: document.getElementById("team-cnt-small"),
    cntAnomaly: document.getElementById("team-cnt-anomaly"),

    drawerBackdrop: document.getElementById("drawer-backdrop"),
    detailDrawer: document.getElementById("detail-drawer"),
    drawerTitleRow: document.getElementById("drawer-title-row"),
    drawerSubtitle: document.getElementById("drawer-subtitle"),
    drawerContent: document.getElementById("drawer-content"),
  };

  function esc(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function pctClass(val) {
    if (val > 0.001) return "up";
    if (val < -0.001) return "down";
    return "flat";
  }

  function fmtSigned(val, digits = 1, suffix = "亿") {
    const n = Number(val || 0);
    return `${n >= 0 ? "+" : ""}${n.toFixed(digits)}${suffix}`;
  }

  function setStatus(msg, isError = false) {
    if (!els.statusBar) return;
    if (!msg) {
      els.statusBar.classList.add("hidden");
      els.statusBar.classList.remove("error");
      return;
    }
    els.statusBar.textContent = msg;
    els.statusBar.classList.remove("hidden");
    els.statusBar.classList.toggle("error", isError);
  }

  function stancePillClass(label) {
    if (label.includes("强力护盘") || label.includes("温和托底")) return "bull";
    if (label.includes("减持降温")) return "warn";
    if (label.includes("撤离")) return "bear";
    return "mid";
  }

  function footprintBadgeClass(sig) {
    if (sig === "疑似尾盘护盘" || sig === "疑似盘中放量吸筹") return "support";
    if (sig === "疑似高位放量派发") return "sell";
    return "normal";
  }

  function trendPillClass(trend) {
    if (trend === "显著增持" || trend === "温和增持") return "pill-sig-right";
    if (trend === "显著减持" || trend === "温和减持") return "pill-sig-avoid";
    return "pill-sig-hold";
  }

  function buildShareSparkline(series, w = 96, h = 28) {
    if (!series || series.length < 2) {
      return '<span class="flat" style="font-size:11px;">基准已建档</span>';
    }
    const vals = series.map((x) => Number(x.shares_yi));
    const lo = Math.min(...vals);
    const hi = Math.max(...vals);
    const span = Math.max(hi - lo, 0.01);
    const n = vals.length - 1;
    const pts = vals
      .map((v, i) => `${((i / n) * w).toFixed(1)},${(h - ((v - lo) / span) * (h - 6) - 3).toFixed(1)}`)
      .join(" ");
    const stroke = vals[vals.length - 1] >= vals[0] ? "#ef4444" : "#22c55e";
    return `
      <svg width="${w}" height="${h}" viewBox="0 0 ${w} ${h}" aria-label="10日份额走势">
        <polyline fill="none" stroke="${stroke}" stroke-width="1.6" points="${pts}" />
      </svg>
    `;
  }

  function buildDailyFlowChart(series) {
    if (!series || !series.length) {
      return '<div class="empty-inline">暂无连续多日官方份额净申赎数据。</div>';
    }
    const W = 560;
    const H = 175;
    const padL = 36;
    const padR = 14;
    const padT = 18;
    const padB = 28;
    const plotW = W - padL - padR;
    const plotH = H - padT - padB;

    const flows = series.map((d) => Number(d.total_flow_yi || 0));
    const cums = series.map((d) => Number(d.cum_flow_yi || 0));
    const maxAbsBar = Math.max(10, ...flows.map((v) => Math.abs(v)));
    const maxAbsCum = Math.max(10, ...cums.map((v) => Math.abs(v)));
    const midY = padT + plotH / 2;

    const barSlot = plotW / Math.max(series.length, 1);
    const barW = Math.min(30, Math.max(10, barSlot * 0.52));

    const barsSvg = series
      .map((d, idx) => {
        const val = Number(d.total_flow_yi || 0);
        const cx = padL + barSlot * idx + barSlot / 2;
        const barH = (Math.abs(val) / maxAbsBar) * (plotH * 0.44);
        const y = val >= 0 ? midY - barH : midY;
        const fill = val >= 0 ? "#ef4444" : "#22c55e";
        const lblY = val >= 0 ? Math.max(11, y - 3) : Math.min(H - padB + 10, y + barH + 10);
        const shortD = String(d.date || "").slice(5);
        return `
          <rect x="${(cx - barW / 2).toFixed(1)}" y="${y.toFixed(1)}" width="${barW.toFixed(1)}" height="${Math.max(1.5, barH).toFixed(1)}" fill="${fill}" opacity="0.82" rx="2">
            <title>${esc(d.date)}: 净申赎 ${fmtSigned(val, 1)}（大盘 ${fmtSigned(d.large_cap_flow_yi, 1)} / 中小盘 ${fmtSigned(d.small_growth_flow_yi, 1)}）</title>
          </rect>
          <text x="${cx.toFixed(1)}" y="${lblY.toFixed(1)}" text-anchor="middle" fill="${val >= 0 ? "#fca5a5" : "#86efac"}" font-size="9" font-family="monospace">${val >= 0 ? "+" : ""}${val.toFixed(0)}</text>
          <text x="${cx.toFixed(1)}" y="${H - 8}" text-anchor="middle" fill="#7f91a8" font-size="9" font-family="monospace">${esc(shortD)}</text>
        `;
      })
      .join("");

    const cumPts = series
      .map((d, idx) => {
        const cx = padL + barSlot * idx + barSlot / 2;
        const val = Number(d.cum_flow_yi || 0);
        const cy = midY - (val / maxAbsCum) * (plotH * 0.42);
        return `${cx.toFixed(1)},${cy.toFixed(1)}`;
      })
      .join(" ");

    return `
      <div class="flow-chart-wrap">
        <svg viewBox="0 0 ${W} ${H}" style="width:100%;height:auto;display:block;" aria-label="近10日国家队核心ETF净申赎趋势">
          <line x1="${padL}" y1="${midY.toFixed(1)}" x2="${W - padR}" y2="${midY.toFixed(1)}" stroke="#334155" stroke-width="1" stroke-dasharray="3,3" />
          <text x="4" y="${(midY + 3).toFixed(1)}" fill="#7f91a8" font-size="9" font-family="monospace">0亿</text>
          ${barsSvg}
          <polyline fill="none" stroke="#e5a93c" stroke-width="1.8" points="${cumPts}" />
        </svg>
        <div style="display:flex;justify-content:space-between;font-size:11px;color:var(--muted);margin-top:4px;">
          <span>统计口径：含上交所官方近10日份额 + 深交所入库日度份额</span>
          <span class="num">区间累计：<b class="${pctClass(cums[cums.length - 1])}">${fmtSigned(cums[cums.length - 1], 1)}</b></span>
        </div>
      </div>
    `;
  }

  function buildPositionRatioChart(report, mode) {
    const qSeries = report.quarterly_position_series || [];
    const dSeries = report.daily_position_series || [];
    const activeMode = mode === "daily" && dSeries.length >= 2 ? "daily" : (qSeries.length >= 2 ? "quarterly" : "daily");
    const series = activeMode === "daily" ? dSeries : qSeries;

    const curPos = Number(report.est_position_ratio_pct || 0);
    const d1 = Number(report.est_position_delta_1d_pct || 0);
    const d10 = Number(report.est_position_delta_10d_pct || 0);
    const lcPos = Number(report.large_cap_position_pct || 0);
    const sgPos = Number(report.small_growth_position_pct || 0);
    const ammo = Number(report.remaining_ammo_pct || 0);
    const peakCap = Number(report.est_peak_capacity_yi || 0);

    const kpiStrip = `
      <div class="pos-kpi-strip">
        <div class="pos-kpi-card">
          <label>国家队当前预估总仓位</label>
          <div class="pos-kpi-main num">
            <strong style="color:${curPos >= 75 ? "#fca5a5" : curPos <= 45 ? "#7dd3fc" : "var(--amber)"};">${curPos.toFixed(1)}%</strong>
            <span class="${pctClass(d1)}" style="font-size:11px;">较上日 ${fmtSigned(d1, 1, "%")}</span>
          </div>
          <div class="pos-gauge-track"><div class="pos-gauge-fill" style="width:${Math.min(100, Math.max(0, curPos))}%"></div></div>
          <div class="pos-kpi-sub num">近10日变动 ${fmtSigned(d10, 1, "%")} · 满仓锚约 ${peakCap.toFixed(0)}亿</div>
        </div>
        <div class="pos-kpi-card">
          <label>大盘蓝筹阵营仓位 (300/50/180)</label>
          <div class="pos-kpi-main num">
            <strong style="color:#38bdf8;">${lcPos.toFixed(1)}%</strong>
          </div>
          <div class="pos-gauge-track"><div style="height:100%;background:#38bdf8;width:${Math.min(100, Math.max(0, lcPos))}%"></div></div>
          <div class="pos-kpi-sub">护指数核心压舱石仓位水位</div>
        </div>
        <div class="pos-kpi-card">
          <label>中小盘成长阵营仓位 (500/1000/创/科)</label>
          <div class="pos-kpi-main num">
            <strong style="color:#a78bfa;">${sgPos.toFixed(1)}%</strong>
          </div>
          <div class="pos-gauge-track"><div style="height:100%;background:#a78bfa;width:${Math.min(100, Math.max(0, sgPos))}%"></div></div>
          <div class="pos-kpi-sub">小盘流动性风险兜底水位</div>
        </div>
        <div class="pos-kpi-card">
          <label>预估剩余可增持弹药空间</label>
          <div class="pos-kpi-main num">
            <strong style="color:${ammo >= 35 ? "#86efac" : "var(--amber)"};">${ammo.toFixed(1)}%</strong>
          </div>
          <div class="pos-gauge-track"><div style="height:100%;background:#22c55e;width:${Math.min(100, Math.max(0, ammo))}%"></div></div>
          <div class="pos-kpi-sub">距3年历史峰值满仓的潜在空间</div>
        </div>
      </div>
    `;

    if (!series.length) {
      return `${kpiStrip}<div class="empty-inline">暂无国家队仓位占比走势序列。</div>`;
    }

    const W = 920;
    const H = 210;
    const padL = 44;
    const padR = 46;
    const padT = 22;
    const padB = 30;
    const plotW = W - padL - padR;
    const plotH = H - padT - padB;

    const allVals = [];
    series.forEach((p) => {
      allVals.push(Number(p.position_pct || 0));
      if (Number(p.large_cap_pct || 0) > 0) allVals.push(Number(p.large_cap_pct));
      if (Number(p.small_growth_pct || 0) > 0) allVals.push(Number(p.small_growth_pct));
    });
    let yMin = 0;
    let yMax = 100;
    if (activeMode === "daily" && allVals.length) {
      const lo = Math.min(...allVals);
      const hi = Math.max(...allVals);
      yMin = Math.max(0, Math.floor((lo - 6) / 10) * 10);
      yMax = Math.min(100, Math.ceil((hi + 6) / 10) * 10);
      if (yMax - yMin < 20) {
        yMin = Math.max(0, yMin - 10);
        yMax = Math.min(100, yMax + 10);
      }
    }
    const ySpan = Math.max(yMax - yMin, 1);
    const xAt = (i) => padL + (series.length <= 1 ? plotW / 2 : (i / (series.length - 1)) * plotW);
    const yAt = (v) => padT + plotH - ((Math.max(yMin, Math.min(yMax, Number(v || 0))) - yMin) / ySpan) * plotH;

    // Reference grid lines
    const refLevels = activeMode === "quarterly" ? [100, 80, 50, 30, 0] : [yMax, Math.round((yMax + yMin) / 2), yMin];
    const gridSvg = refLevels
      .map((lvl) => {
        const yy = yAt(lvl);
        const isZone = lvl === 80 || lvl === 50 || lvl === 30;
        const zoneLbl = lvl === 80 ? "重仓托底" : lvl === 50 ? "均衡中枢" : lvl === 30 ? "轻仓蓄力" : "";
        return `
          <line x1="${padL}" y1="${yy.toFixed(1)}" x2="${W - padR}" y2="${yy.toFixed(1)}" stroke="${isZone ? "#334155" : "#1e2938"}" stroke-width="1" stroke-dasharray="${isZone ? "4,3" : "2,3"}" />
          <text x="${padL - 6}" y="${(yy + 3).toFixed(1)}" text-anchor="end" fill="#7f91a8" font-size="10" font-family="monospace">${lvl}%</text>
          ${zoneLbl ? `<text x="${W - padR + 4}" y="${(yy + 3).toFixed(1)}" fill="#64748b" font-size="9">${zoneLbl}</text>` : ""}
        `;
      })
      .join("");

    const totalCoords = series.map((p, i) => `${xAt(i).toFixed(1)},${yAt(p.position_pct).toFixed(1)}`).join(" ");
    const largeCoords = series.map((p, i) => `${xAt(i).toFixed(1)},${yAt(p.large_cap_pct).toFixed(1)}`).join(" ");
    const smallCoords = series.map((p, i) => `${xAt(i).toFixed(1)},${yAt(p.small_growth_pct).toFixed(1)}`).join(" ");

    const areaPath =
      `M ${xAt(0).toFixed(1)},${(padT + plotH).toFixed(1)} ` +
      series.map((p, i) => `L ${xAt(i).toFixed(1)},${yAt(p.position_pct).toFixed(1)}`).join(" ") +
      ` L ${xAt(series.length - 1).toFixed(1)},${(padT + plotH).toFixed(1)} Z`;

    // Find peak & trough index for key point labels
    let peakIdx = 0;
    let troughIdx = 0;
    series.forEach((p, i) => {
      if (Number(p.position_pct) > Number(series[peakIdx].position_pct)) peakIdx = i;
      if (Number(p.position_pct) < Number(series[troughIdx].position_pct)) troughIdx = i;
    });

    const stepLbl = series.length > 10 ? 2 : 1;
    const nodesSvg = series
      .map((p, i) => {
        const cx = xAt(i);
        const cy = yAt(p.position_pct);
        const isLast = i === series.length - 1;
        const isKey = isLast || i === 0 || i === peakIdx || i === troughIdx || series.length <= 8;
        const shortDate = String(p.date || "").includes("(现)")
          ? String(p.date)
          : activeMode === "daily"
          ? String(p.date || "").slice(5)
          : String(p.date || "").slice(2, 7);
        const showX = isLast || i === 0 || i % stepLbl === 0;
        const valY = cy < padT + 16 ? cy + 14 : cy - 7;
        return `
          <circle cx="${cx.toFixed(1)}" cy="${cy.toFixed(1)}" r="${isLast ? 4.5 : 3}" fill="${isLast ? "#ef4444" : "#e5a93c"}" stroke="#0b0f14" stroke-width="1.2">
            <title>${esc(p.date)} | 总仓位: ${Number(p.position_pct).toFixed(1)}% · 大盘蓝筹: ${Number(p.large_cap_pct).toFixed(1)}% · 中小盘成长: ${Number(p.small_growth_pct).toFixed(1)}% (恒定价规模 ${Number(p.est_value_yi || 0).toFixed(0)}亿)</title>
          </circle>
          ${
            isKey
              ? `<text x="${cx.toFixed(1)}" y="${valY.toFixed(1)}" text-anchor="middle" fill="${isLast ? "#fca5a5" : "#e2e8f0"}" font-size="${isLast ? 11 : 9.5}" font-weight="${isLast ? 700 : 600}" font-family="monospace">${Number(p.position_pct).toFixed(1)}%</text>`
              : ""
          }
          ${
            showX
              ? `<text x="${cx.toFixed(1)}" y="${H - 8}" text-anchor="middle" fill="${isLast ? "#e5a93c" : "#7f91a8"}" font-size="9.5" font-family="monospace">${esc(shortDate)}</text>`
              : ""
          }
        `;
      })
      .join("");

    return `
      ${kpiStrip}
      <div class="flow-chart-wrap">
        <svg viewBox="0 0 ${W} ${H}" style="width:100%;height:auto;display:block;" aria-label="国家队预估仓位占比走势图">
          <defs>
            <linearGradient id="ntPosAreaGrad" x1="0" y1="0" x2="0" y2="1">
              <stop offset="0%" stop-color="#ef4444" stop-opacity="0.26" />
              <stop offset="100%" stop-color="#ef4444" stop-opacity="0.02" />
            </linearGradient>
          </defs>
          ${gridSvg}
          <path d="${areaPath}" fill="url(#ntPosAreaGrad)" />
          <polyline fill="none" stroke="#a78bfa" stroke-width="1.5" stroke-dasharray="3,3" opacity="0.85" points="${smallCoords}" />
          <polyline fill="none" stroke="#38bdf8" stroke-width="1.7" stroke-dasharray="5,3" opacity="0.9" points="${largeCoords}" />
          <polyline fill="none" stroke="#ef4444" stroke-width="2.4" points="${totalCoords}" />
          ${nodesSvg}
        </svg>
        <div class="pos-chart-legend">
          <div class="pos-legend-items">
            <span class="pos-legend-item"><span class="pos-legend-swatch" style="background:#ef4444;"></span>预估总仓位占比 (${curPos.toFixed(1)}%)</span>
            <span class="pos-legend-item"><span class="pos-legend-swatch" style="background:#38bdf8;"></span>大盘蓝筹仓位 (${lcPos.toFixed(1)}%)</span>
            <span class="pos-legend-item"><span class="pos-legend-swatch" style="background:#a78bfa;"></span>中小盘成长仓位 (${sgPos.toFixed(1)}%)</span>
          </div>
          <span>${esc(report.position_formula_note || "口径：12大核心宽基当前官方份额 ÷ 近3年历史峰值份额（恒定价市值加权）")}</span>
        </div>
      </div>
    `;
  }

  function renderPositionChart(report) {
    if (!report || !els.posChartBody) return;
    els.posChartBody.innerHTML = buildPositionRatioChart(report, teamState.posChartMode);
    document.querySelectorAll("[data-pos-mode]").forEach((btn) => {
      btn.classList.toggle("active", btn.getAttribute("data-pos-mode") === teamState.posChartMode);
    });
  }

  function buildIntradayTailChart(points, w = 490, h = 104) {
    if (!points || points.length < 2) {
      return '<div class="flat" style="font-size:12px;padding:10px 0;">暂无当日分钟分时数据</div>';
    }
    const prices = points.map((p) => Number(p.p));
    const vwaps = points.map((p) => Number(p.v));
    const all = prices.concat(vwaps);
    const lo = Math.min(...all);
    const hi = Math.max(...all);
    const span = Math.max(hi - lo, 0.001);
    const n = Math.max(prices.length - 1, 1);
    const coords = (arr) =>
      arr.map((v, i) => `${((i / n) * w).toFixed(1)},${(h - ((v - lo) / span) * (h - 8) - 4).toFixed(1)}`).join(" ");

    // Locate 14:30 index to highlight National Team tail-end support window
    const tailIdx = points.findIndex((pt) => String(pt.t || "") >= "14:30");
    const tailX = tailIdx >= 0 ? (tailIdx / n) * w : w * 0.875;
    const stroke = prices[prices.length - 1] >= prices[0] ? "#ef4444" : "#22c55e";

    return `
      <svg width="${w}" height="${h}" viewBox="0 0 ${w} ${h}" style="width:100%;height:auto;" aria-label="分时均线与尾盘托盘监测区">
        <rect x="${tailX.toFixed(1)}" y="0" width="${Math.max(4, w - tailX).toFixed(1)}" height="${h}" fill="rgba(229,169,60,0.12)" />
        <line x1="${tailX.toFixed(1)}" y1="0" x2="${tailX.toFixed(1)}" y2="${h}" stroke="#e5a93c" stroke-width="1" stroke-dasharray="2,2" opacity="0.6" />
        <polyline fill="none" stroke="#e5a93c" stroke-width="1.2" stroke-dasharray="3,2" points="${coords(vwaps)}" />
        <polyline fill="none" stroke="${stroke}" stroke-width="1.8" points="${coords(prices)}" />
      </svg>
    `;
  }

  function renderStanceAndChart(report) {
    if (els.metaStamp) {
      els.metaStamp.textContent = `行情 ${report.trade_date} · 官方份额 ${report.latest_share_date || "-"} · ${report.data_source}`;
    }

    const campsHtml = (report.camps || [])
      .map(
        (c) => `
          <div class="camp-box">
            <div class="camp-box-head">
              <span>${esc(c.camp_label)} (${c.etf_count}只)</span>
              <span class="num ${pctClass(c.flow_5d_yi)}">5日 ${fmtSigned(c.flow_5d_yi, 1)}</span>
            </div>
            <div class="camp-metrics num">
              <span>预估仓位 <b style="color:var(--amber);">${Number(c.est_position_pct || 0).toFixed(1)}%</b></span>
              <span>1日 <b class="${pctClass(c.flow_1d_yi)}">${fmtSigned(c.flow_1d_yi, 1)}</b></span>
              <span>10日 <b class="${pctClass(c.flow_10d_yi)}">${fmtSigned(c.flow_10d_yi, 1)}</b></span>
              <span>均量 <b>${Number(c.avg_vol_ratio_20d).toFixed(2)}x</b></span>
              <span>规模 <b>${Number(c.total_scale_yi).toFixed(0)}亿</b></span>
              <span>较季末 <b class="${pctClass(c.since_quarter_flow_yi)}">${fmtSigned(c.since_quarter_flow_yi, 0)}</b></span>
            </div>
          </div>
        `
      )
      .join("");

    if (els.stanceBody) {
      els.stanceBody.innerHTML = `
        <div class="nt-stance-hero">
          <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap;">
            <span class="nt-stance-pill ${stancePillClass(report.stance_label)}">${esc(report.stance_label)}</span>
            <span class="num" style="font-size:13px;color:var(--text-secondary);">动向评分 <b>${Number(report.stance_score || 0) >= 0 ? "+" : ""}${Number(report.stance_score || 0).toFixed(0)}</b> / 100</span>
          </div>
          <span class="pill pill-strat">${esc(report.style_bias)}</span>
        </div>
        <div class="etf-kpis">
          <div class="kpi-cell"><label>当前预估总仓位</label><strong class="num" style="color:var(--amber);">${Number(report.est_position_ratio_pct || 0).toFixed(1)}%</strong></div>
          <div class="kpi-cell"><label>最新1日净申赎</label><strong class="num ${pctClass(report.total_flow_1d_yi)}">${fmtSigned(report.total_flow_1d_yi, 1)}</strong></div>
          <div class="kpi-cell"><label>近5日累计净流</label><strong class="num ${pctClass(report.total_flow_5d_yi)}">${fmtSigned(report.total_flow_5d_yi, 1)}</strong></div>
          <div class="kpi-cell"><label>近10日累计净流</label><strong class="num ${pctClass(report.total_flow_10d_yi)}">${fmtSigned(report.total_flow_10d_yi, 1)}</strong></div>
          <div class="kpi-cell"><label>盘中异动指纹</label><strong class="num" style="color:var(--cyan);">${(report.intraday_anomaly_etfs || []).length} 只</strong></div>
        </div>
        <div class="camp-compare-grid">${campsHtml}</div>
        <p class="position-advice"><strong>择时协同建议：</strong>${esc(report.timing_advice)}</p>
      `;
    }

    if (els.flowChartBody) {
      els.flowChartBody.innerHTML = buildDailyFlowChart(report.daily_aggregate_series || []);
    }

    renderPositionChart(report);

    if (els.notesBar) {
      const notes = report.summary_notes || [];
      els.notesBar.classList.toggle("hidden", !notes.length);
      els.notesBar.innerHTML = notes
        .map((n) => `<div class="note-item"><span class="note-dot"></span><span>${esc(n)}</span></div>`)
        .join("");
    }
  }

  function getFilteredTeamEtfs() {
    if (!teamState.report) return [];
    let list = [...(teamState.report.etfs || [])];
    if (teamState.activeTab === "large_cap") {
      list = list.filter((e) => e.camp === "large_cap");
    } else if (teamState.activeTab === "small_growth") {
      list = list.filter((e) => e.camp === "small_growth");
    } else if (teamState.activeTab === "anomaly") {
      list = list.filter((e) => e.intraday_signal !== "常规运行");
    }

    if (teamState.sortBy === "pos") {
      list.sort((a, b) => (b.est_position_pct || 0) - (a.est_position_pct || 0));
    } else if (teamState.sortBy === "flow1d") {
      list.sort((a, b) => b.est_flow_1d_yi - a.est_flow_1d_yi);
    } else if (teamState.sortBy === "flow5d") {
      list.sort((a, b) => b.est_flow_5d_yi - a.est_flow_5d_yi);
    } else if (teamState.sortBy === "sinceq") {
      list.sort((a, b) => b.since_quarter_delta_shares_yi - a.since_quarter_delta_shares_yi);
    } else if (teamState.sortBy === "inst") {
      list.sort((a, b) => b.inst_hold_pct - a.inst_hold_pct);
    } else if (teamState.sortBy === "volratio") {
      list.sort((a, b) => b.vol_ratio_20d - a.vol_ratio_20d);
    } else if (teamState.sortBy === "tail") {
      list.sort((a, b) => b.tail_30m_vol_pct - a.tail_30m_vol_pct);
    }
    return list;
  }

  function renderTeamTable(rows) {
    if (!rows.length) {
      els.workspaceBody.innerHTML = `
        <div class="empty-state">
          <p class="empty-title">当前筛选条件下暂无标的</p>
          <p class="empty-desc">今日暂未触发该维度的国家队异动指纹，可切换回「全部核心池」查看 12 只宽基明细。</p>
        </div>
      `;
      return;
    }

    const tbody = rows
      .map((e) => {
        const hasMultiDay = Number(e.share_history_days || 0) >= 2;
        const flow1dHtml = hasMultiDay
          ? `<div class="${pctClass(e.est_flow_1d_yi)}" style="font-weight:700;">${fmtSigned(e.est_flow_1d_yi, 1)}</div>
             <div class="stock-cell-sub">${fmtSigned(e.delta_1d_shares_yi, 2, "亿份")}</div>`
          : `<div class="flat">基准已建档</div><div class="stock-cell-sub">次日起计日变动</div>`;
        const flow5dHtml = hasMultiDay
          ? `<div class="${pctClass(e.est_flow_5d_yi)}" style="font-weight:700;">${fmtSigned(e.est_flow_5d_yi, 1)}</div>
             <div class="stock-cell-sub">10日 ${fmtSigned(e.est_flow_10d_yi, 1)}</div>`
          : `<div class="flat">--</div><div class="stock-cell-sub">参考右侧较季末</div>`;
        return `
          <tr data-nt-code="${esc(e.code)}">
            <td>
              <div class="stock-cell-name">
                <span>${esc(e.name)}</span>
                <span class="num flat" style="font-size:11px;">${esc(e.code)}</span>
              </div>
              <div class="stock-cell-sub">
                ${esc(e.index_group)} · ${esc(e.control_tier)} · ${e.exchange === "sh" ? "上交所" : "深交所"}
              </div>
            </td>
            <td class="num">
              <div style="font-weight:700;color:${Number(e.est_position_pct || 0) >= 80 ? "#fca5a5" : "var(--text)"};">${Number(e.est_position_pct || 0) > 0 ? `${Number(e.est_position_pct).toFixed(1)}%` : "-"}</div>
              <div class="inst-bar-wrap"><div class="pos-bar-fill" style="width:${Math.min(100, Number(e.est_position_pct || 0))}%"></div></div>
              <div class="stock-cell-sub">峰值 ${Number(e.peak_shares_yi || 0).toFixed(0)}亿份</div>
            </td>
            <td class="num">
              <div style="font-weight:700;">${Number(e.inst_hold_pct || 0) > 0 ? `${Number(e.inst_hold_pct).toFixed(1)}%` : "-"}</div>
              <div class="inst-bar-wrap"><div class="inst-bar-fill" style="width:${Math.min(100, Number(e.inst_hold_pct || 0))}%"></div></div>
              <div class="stock-cell-sub">${esc(e.inst_report_date || "")}</div>
            </td>
            <td class="num">
              <div style="font-weight:600;">${Number(e.scale_yi).toFixed(0)}亿</div>
              <div class="stock-cell-sub">${Number(e.latest_shares_yi).toFixed(1)}亿份</div>
            </td>
            <td class="num">${flow1dHtml}</td>
            <td class="num">${flow5dHtml}</td>
            <td class="num">
              <div class="${pctClass(e.since_quarter_delta_shares_yi)}" style="font-weight:600;">${fmtSigned(e.since_quarter_delta_shares_yi, 1, "亿份")}</div>
              <div class="stock-cell-sub">约 ${fmtSigned(e.since_quarter_est_flow_yi, 0)}</div>
            </td>
            <td class="spark-cell">${buildShareSparkline(e.daily_share_series, 96, 28)}</td>
            <td class="num">
              <div class="${pctClass(e.pct_chg)}" style="font-weight:700;">${Number(e.price).toFixed(3)} (${fmtSigned(e.pct_chg, 2, "%")})</div>
              <div class="stock-cell-sub">成交 ${Number(e.amount_yi).toFixed(1)}亿 · <b>${Number(e.vol_ratio_20d).toFixed(2)}x</b></div>
            </td>
            <td class="num">
              <div style="font-weight:600;${Number(e.tail_30m_vol_pct) >= 26 ? "color:var(--amber);" : ""}">${Number(e.tail_30m_vol_pct).toFixed(1)}%</div>
              <div class="stock-cell-sub">拉升 ${fmtSigned(e.tail_30m_lift_pct, 2, "%")}</div>
            </td>
            <td>
              <span class="fp-badge ${footprintBadgeClass(e.intraday_signal)}">${esc(e.intraday_signal)}</span>
              <div style="margin-top:4px;"><span class="pill ${trendPillClass(e.position_trend)}">${esc(e.position_trend)}</span></div>
            </td>
          </tr>
        `;
      })
      .join("");

    els.workspaceBody.innerHTML = `
      <table class="stock-table">
        <thead>
          <tr>
            <th>核心控盘宽基 ETF / 定位</th>
            <th>预估仓位 / 3年峰值</th>
            <th>机构控盘度</th>
            <th>规模 / 总份额</th>
            <th>最新1日净申赎</th>
            <th>近5日 / 10日净流</th>
            <th>较上季末份额变动</th>
            <th>10日份额走势</th>
            <th>现价 / 今日成交(20日均量比)</th>
            <th>尾盘30分占比 / 拉升</th>
            <th>盘中指纹 / 持仓趋势</th>
          </tr>
        </thead>
        <tbody>${tbody}</tbody>
      </table>
    `;

    const map = new Map(rows.map((r) => [r.code, r]));
    els.workspaceBody.querySelectorAll("tbody tr").forEach((tr) => {
      tr.addEventListener("click", () => {
        const item = map.get(tr.getAttribute("data-nt-code"));
        if (item) openTeamDrawer(item);
      });
    });
  }

  function openTeamDrawer(e) {
    els.drawerTitleRow.innerHTML = `
      <span class="drawer-stock-name">${esc(e.name)}</span>
      <span class="num flat">${esc(e.code)}</span>
      <span class="fp-badge ${footprintBadgeClass(e.intraday_signal)}">${esc(e.intraday_signal)}</span>
      <span class="pill ${trendPillClass(e.position_trend)}">${esc(e.position_trend)}</span>
    `;
    els.drawerSubtitle.textContent = `${e.camp_label} · ${e.index_group} · ${e.control_tier} · 最新官方份额 ${Number(e.latest_shares_yi).toFixed(2)} 亿份 (${e.latest_share_date || "-"})`;

    const dailyRows = [...(e.daily_share_series || [])]
      .reverse()
      .map(
        (d, idx, arr) => `
          <tr>
            <td class="num">${esc(d.date)}</td>
            <td class="num">${Number(d.shares_yi).toFixed(2)}</td>
            <td class="num ${pctClass(d.delta_shares_yi)}">${idx === arr.length - 1 ? "基准" : fmtSigned(d.delta_shares_yi, 2, "")}</td>
            <td class="num ${pctClass(d.est_flow_yi)}">${idx === arr.length - 1 ? "-" : fmtSigned(d.est_flow_yi, 1, "亿")}</td>
            <td class="num">${Number(d.close).toFixed(3)}</td>
          </tr>
        `
      )
      .join("");

    const qRows = (e.quarterly_history || [])
      .map(
        (q) => `
          <tr>
            <td class="num">${esc(q.report_date)}</td>
            <td class="num up">${Number(q.subscribe_yi).toFixed(1)}</td>
            <td class="num down">${Number(q.redeem_yi).toFixed(1)}</td>
            <td class="num">${Number(q.end_shares_yi).toFixed(1)}</td>
            <td class="num">${Number(q.end_nav_yi).toFixed(0)}亿</td>
          </tr>
        `
      )
      .join("");

    els.drawerContent.innerHTML = `
      <div class="drawer-section">
        <h3>国家队池定位与盘中实时指纹</h3>
        <p style="margin:0 0 8px;font-size:13px;color:var(--text-secondary);">${esc(e.role_desc)}</p>
        <div class="volume-guide-box" style="margin-top:0;">
          <strong>盘中指纹研判：</strong>${esc(e.intraday_detail)}<br/>
          <span class="meta-stamp">份额口径：${esc(e.share_tracking_note)}</span>
        </div>
      </div>

      <div class="drawer-section">
        <h3>当日分时均线与尾盘 30 分钟托盘监测区（琥珀阴影 = 14:30–15:00）</h3>
        <div class="chart-box">
          <div class="chart-legend">
            <span>现价 ${Number(e.price).toFixed(3)} · 均价 ${Number(e.vwap).toFixed(3)} (${fmtSigned(e.vwap_diff_pct, 2, "%")})</span>
            <span>尾盘30分占比 ${Number(e.tail_30m_vol_pct).toFixed(1)}% · 尾盘拉升 ${fmtSigned(e.tail_30m_lift_pct, 2, "%")}</span>
          </div>
          ${buildIntradayTailChart(e.intraday_points, 490, 104)}
        </div>
      </div>

      <div class="drawer-section">
        <h3>核心指标总览</h3>
        <div class="levels-grid">
          <div class="level-box"><label>当前预估仓位 (3年峰值)</label><strong class="num" style="color:var(--amber);">${Number(e.est_position_pct || 0).toFixed(1)}% (${Number(e.peak_shares_yi || 0).toFixed(0)}亿份)</strong></div>
          <div class="level-box"><label>最新机构控盘度</label><strong class="num">${Number(e.inst_hold_pct).toFixed(1)}% (上期 ${Number(e.inst_hold_prev_pct).toFixed(1)}%)</strong></div>
          <div class="level-box"><label>实时流通规模</label><strong class="num">${Number(e.scale_yi).toFixed(0)}亿</strong></div>
          <div class="level-box"><label>20日均额 / 今日</label><strong class="num">${Number(e.avg_amount_20d_yi).toFixed(1)} / ${Number(e.amount_yi).toFixed(1)}亿</strong></div>
          <div class="level-box"><label>较上季末份额变动</label><strong class="num ${pctClass(e.since_quarter_delta_shares_yi)}">${fmtSigned(e.since_quarter_delta_shares_yi, 1, "亿份")}</strong></div>
          <div class="level-box"><label>午后成交占比</label><strong class="num">${Number(e.afternoon_vol_pct).toFixed(1)}%</strong></div>
        </div>
      </div>

      <div class="drawer-section">
        <h3>交易所官方每日份额变动明细（近 ${e.daily_share_series.length} 日）</h3>
        ${
          dailyRows
            ? `<table class="history-table"><thead><tr><th>日期</th><th>总份额(亿份)</th><th>日变动(亿份)</th><th>估算净申赎</th><th>收盘价</th></tr></thead><tbody>${dailyRows}</tbody></table>`
            : '<div class="flat" style="font-size:12px;">暂无交易所日度份额记录</div>'
        }
      </div>

      <div class="drawer-section">
        <h3>近 3 年季度申购赎回与份额变迁（东财季报）</h3>
        ${
          qRows
            ? `<table class="history-table"><thead><tr><th>季报日</th><th>期间申购(亿份)</th><th>期间赎回(亿份)</th><th>期末份额(亿份)</th><th>期末规模</th></tr></thead><tbody>${qRows}</tbody></table>`
            : '<div class="flat" style="font-size:12px;">暂无季报规模记录</div>'
        }
      </div>
    `;

    els.drawerBackdrop.classList.remove("hidden");
    els.detailDrawer.classList.add("open");
    els.detailDrawer.setAttribute("aria-hidden", "false");
  }

  async function renderTeamHistory() {
    try {
      const res = await fetch("/api/national-team/reports?limit=30");
      const data = await res.json();
      teamState.history = data.items || [];
    } catch {
      teamState.history = [];
    }
    if (!teamState.history.length) {
      els.workspaceBody.innerHTML = '<div class="empty-state"><p class="empty-title">暂无国家队追踪历史存档</p></div>';
      return;
    }
    els.workspaceBody.innerHTML = `
      <table class="history-table">
        <thead>
          <tr><th>交易日</th><th>官方份额日</th><th>数据源</th><th>综合姿态</th><th>1日净申赎</th><th>5日累计</th><th>生成时间</th><th>操作</th></tr>
        </thead>
        <tbody>
          ${teamState.history
            .map(
              (h) => `
              <tr>
                <td class="num">${esc(h.trade_date)}</td>
                <td class="num">${esc(h.latest_share_date)}</td>
                <td>${esc(h.data_source)}</td>
                <td><strong>${esc(h.stance_label)}</strong></td>
                <td class="num ${pctClass(h.flow_1d_yi)}">${fmtSigned(h.flow_1d_yi, 1)}</td>
                <td class="num ${pctClass(h.flow_5d_yi)}">${fmtSigned(h.flow_5d_yi, 1)}</td>
                <td class="num flat">${esc(h.generated_at)}</td>
                <td><button class="btn-ghost btn-load-team-hist" data-rid="${esc(h.report_id)}" type="button">载入</button></td>
              </tr>
            `
            )
            .join("")}
        </tbody>
      </table>
    `;
    els.workspaceBody.querySelectorAll(".btn-load-team-hist").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const rid = btn.getAttribute("data-rid");
        const r = await fetch(`/api/national-team/reports/${encodeURIComponent(rid)}`);
        const d = await r.json();
        if (d.report) {
          applyTeamReport(d.report);
          switchTeamTab("all");
        }
      });
    });
  }

  function renderTeamWorkspace() {
    const showFilters = teamState.activeTab !== "history";
    els.tableFilters?.classList.toggle("hidden", !showFilters);
    if (teamState.activeTab === "history") {
      renderTeamHistory();
      return;
    }
    if (!teamState.report) return;
    renderTeamTable(getFilteredTeamEtfs());
  }

  function applyTeamReport(report) {
    teamState.report = report;
    const etfs = report.etfs || [];
    if (els.cntAll) els.cntAll.textContent = String(etfs.length);
    if (els.cntLarge) els.cntLarge.textContent = String(etfs.filter((x) => x.camp === "large_cap").length);
    if (els.cntSmall) els.cntSmall.textContent = String(etfs.filter((x) => x.camp === "small_growth").length);
    if (els.cntAnomaly) els.cntAnomaly.textContent = String(etfs.filter((x) => x.intraday_signal !== "常规运行").length);

    if (els.btnExportMd) els.btnExportMd.disabled = false;
    if (els.btnExportHtml) els.btnExportHtml.disabled = false;

    renderStanceAndChart(report);
    renderTeamWorkspace();
  }

  function switchTeamTab(tab) {
    teamState.activeTab = tab;
    document.querySelectorAll(".team-tab-btn").forEach((b) => {
      b.classList.toggle("active", b.getAttribute("data-team-tab") === tab);
    });
    renderTeamWorkspace();
  }

  async function runTeamScan() {
    if (teamState.loading) return;
    teamState.loading = true;
    els.btnScan.disabled = true;
    els.btnScan.querySelector(".btn-label").textContent = "追踪扫描中...";
    const src = els.sourceSelect ? els.sourceSelect.value : "live";
    setStatus(
      src === "live"
        ? "正在并行采集上交所近 10 日官方 ETF 份额、深交所最新官方份额、东财近 3 年季报份额与 12 大核心宽基分钟分时，约需 4–8 秒..."
        : "正在运行国家队动向离线模拟演示..."
    );

    try {
      const resp = await fetch("/api/national-team/scan", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ source: src, export_files: true }),
      });
      if (!resp.ok) throw new Error((await resp.text()) || `HTTP ${resp.status}`);
      const data = await resp.json();
      applyTeamReport(data.report);
      const r = data.report;
      setStatus(
        `国家队动向扫描完成（行情 ${r.trade_date} / 官方份额 ${r.latest_share_date}）：综合姿态【${r.stance_label}】，预估总仓位 ${Number(r.est_position_ratio_pct || 0).toFixed(1)}%（剩余弹药 ${Number(r.remaining_ammo_pct || 0).toFixed(1)}%），近5日净申赎 ${fmtSigned(r.total_flow_5d_yi, 1)}。`
      );
    } catch (err) {
      setStatus(`国家队动向扫描失败：${err.message}`, true);
    } finally {
      teamState.loading = false;
      els.btnScan.disabled = false;
      els.btnScan.querySelector(".btn-label").textContent = "扫描国家队动向";
    }
  }

  async function loadLatestTeamReport() {
    try {
      const res = await fetch("/api/national-team/reports/latest");
      const data = await res.json();
      if (data.report) {
        applyTeamReport(data.report);
      }
    } catch {
      // Ignore startup error
    }
  }

  window.__teamOnEnter = () => {
    if (!teamState.bootstrapped) {
      teamState.bootstrapped = true;
      loadLatestTeamReport();
    }
  };

  els.btnScan?.addEventListener("click", runTeamScan);
  document.querySelectorAll(".team-tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => switchTeamTab(btn.getAttribute("data-team-tab")));
  });
  document.querySelectorAll("[data-pos-mode]").forEach((btn) => {
    btn.addEventListener("click", () => {
      teamState.posChartMode = btn.getAttribute("data-pos-mode") || "quarterly";
      renderPositionChart(teamState.report);
    });
  });
  els.sortSelect?.addEventListener("change", (e) => {
    teamState.sortBy = e.target.value;
    renderTeamWorkspace();
  });
  els.btnExportMd?.addEventListener("click", () => {
    if (!teamState.report) return;
    window.open(`/api/national-team/reports/${encodeURIComponent(teamState.report.report_id)}/markdown`, "_blank");
  });
  els.btnExportHtml?.addEventListener("click", () => {
    if (!teamState.report) return;
    window.open(`/api/national-team/reports/${encodeURIComponent(teamState.report.report_id)}/html`, "_blank");
  });
})();
