(() => {
  const etfState = {
    mode: "stock",
    activeTab: "all", // "all" | "watchlist" | "right" | "left" | "profit" | "history"
    category: "all",
    searchQuery: "",
    sortBy: "score",
    report: null,
    history: [],
    watchlistCodes: new Set(),
    watchlistMap: new Map(), // code -> EtfCandidate
    loading: false,
    bootstrapped: false,
  };

  const els = {
    btnModeStock: document.getElementById("btn-mode-stock"),
    btnModeEtf: document.getElementById("btn-mode-etf"),
    stockControls: document.getElementById("stock-controls"),
    etfControls: document.getElementById("etf-controls"),
    stockView: document.getElementById("stock-view"),
    etfView: document.getElementById("etf-view"),
    statusBar: document.getElementById("status-bar"),

    etfSource: document.getElementById("etf-select-source"),
    btnRunEtfScan: document.getElementById("btn-run-etf-scan"),
    btnEtfExportMd: document.getElementById("btn-etf-export-md"),
    btnEtfExportHtml: document.getElementById("btn-etf-export-html"),
    etfMetaStamp: document.getElementById("etf-meta-stamp"),
    etfSummaryBody: document.getElementById("etf-summary-body"),
    etfRadarBody: document.getElementById("etf-radar-body"),
    etfNotesBar: document.getElementById("etf-notes-bar"),
    etfWorkspaceBody: document.getElementById("etf-workspace-body"),
    etfTableFilters: document.getElementById("etf-table-filters"),
    etfCategoryFilter: document.getElementById("etf-category-filter"),
    etfSearchInput: document.getElementById("etf-search-input"),
    etfSortSelect: document.getElementById("etf-sort-select"),

    etfWatchForm: document.getElementById("etf-watch-form"),
    etfWatchCode: document.getElementById("etf-watch-code"),
    etfWatchLabel: document.getElementById("etf-watch-label"),
    btnEtfAddWatch: document.getElementById("btn-etf-add-watch"),
    btnEtfRefreshWatch: document.getElementById("btn-etf-refresh-watch"),

    cntAll: document.getElementById("etf-cnt-all"),
    cntWatchlist: document.getElementById("etf-cnt-watchlist"),
    cntRight: document.getElementById("etf-cnt-right"),
    cntLeft: document.getElementById("etf-cnt-left"),
    cntProfit: document.getElementById("etf-cnt-profit"),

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

  function fmtSigned(val, digits = 2, suffix = "%") {
    const n = Number(val || 0);
    return `${n >= 0 ? "+" : ""}${n.toFixed(digits)}${suffix}`;
  }

  function signalPillClass(side) {
    if (side === "右侧买点") return "pill-sig-right";
    if (side === "左侧低吸") return "pill-sig-left";
    if (side === "逢高止盈") return "pill-sig-profit";
    if (side === "弱势回避") return "pill-sig-avoid";
    return "pill-sig-hold";
  }

  function volPillClass(grade) {
    if (["健康放量", "温和放量"].includes(grade)) return "ok";
    if (["放量滞涨", "放量破位"].includes(grade)) return "warn";
    return "mid";
  }

  function setStatus(msg, isError = false) {
    if (!msg) {
      els.statusBar.classList.add("hidden");
      els.statusBar.classList.remove("error");
      return;
    }
    els.statusBar.textContent = msg;
    els.statusBar.classList.remove("hidden");
    els.statusBar.classList.toggle("error", isError);
  }

  function buildDailyChart(series, w = 104, h = 28, showBands = false) {
    if (!series || series.length < 2) {
      return '<span class="flat" style="font-size:11px;">暂无日线</span>';
    }
    const closes = series.map((x) => Number(x.c));
    const ma20s = series.map((x) => Number(x.m20));
    const ups = showBands ? series.map((x) => Number(x.up)) : [];
    const los = showBands ? series.map((x) => Number(x.lo)) : [];
    const all = closes.concat(ma20s, ups, los);
    const lo = Math.min(...all);
    const hi = Math.max(...all);
    const span = Math.max(hi - lo, 0.001);
    const n = Math.max(closes.length - 1, 1);

    const coords = (arr) =>
      arr
        .map((v, i) => `${((i / n) * w).toFixed(1)},${(h - ((v - lo) / span) * (h - 6) - 3).toFixed(1)}`)
        .join(" ");

    const stroke = closes[closes.length - 1] >= closes[0] ? "#ef4444" : "#22c55e";
    return `
      <svg width="${w}" height="${h}" viewBox="0 0 ${w} ${h}" aria-label="60日波段走势">
        ${showBands ? `<polyline fill="none" stroke="#334155" stroke-width="1" stroke-dasharray="3,3" points="${coords(ups)}"/>` : ""}
        ${showBands ? `<polyline fill="none" stroke="#334155" stroke-width="1" stroke-dasharray="3,3" points="${coords(los)}"/>` : ""}
        <polyline fill="none" stroke="#e5a93c" stroke-width="1.2" stroke-dasharray="2,2" points="${coords(ma20s)}"/>
        <polyline fill="none" stroke="${stroke}" stroke-width="${showBands ? 1.8 : 1.5}" points="${coords(closes)}"/>
      </svg>
    `;
  }

  function buildIntradayChart(points, w = 490, h = 92) {
    if (!points || points.length < 2) {
      return '<div class="flat" style="font-size:12px;padding:12px 0;">暂无当日分钟分时数据</div>';
    }
    const prices = points.map((p) => Number(p.p));
    const vwaps = points.map((p) => Number(p.v));
    const all = prices.concat(vwaps);
    const lo = Math.min(...all);
    const hi = Math.max(...all);
    const span = Math.max(hi - lo, 0.001);
    const n = Math.max(prices.length - 1, 1);
    const coords = (arr) =>
      arr
        .map((v, i) => `${((i / n) * w).toFixed(1)},${(h - ((v - lo) / span) * (h - 6) - 3).toFixed(1)}`)
        .join(" ");
    const stroke = prices[prices.length - 1] >= prices[0] ? "#ef4444" : "#22c55e";
    return `
      <svg width="${w}" height="${h}" viewBox="0 0 ${w} ${h}" aria-label="ETF分时均线">
        <polyline fill="none" stroke="#e5a93c" stroke-width="1.1" stroke-dasharray="2,2" points="${coords(vwaps)}"/>
        <polyline fill="none" stroke="${stroke}" stroke-width="1.6" points="${coords(prices)}"/>
      </svg>
    `;
  }

  window.__etfOnEnter = () => {
    if (!etfState.bootstrapped) {
      etfState.bootstrapped = true;
      loadLatestEtfReport();
    }
  };

  function renderSummary(report) {
    const st = report.stats || {};
    els.etfMetaStamp.textContent = `${report.trade_date} · 共 ${report.total_sectors} 板块（每板块规模第1）· ${report.data_source}`;
    els.etfSummaryBody.innerHTML = `
      <div class="etf-kpis">
        <div class="kpi-cell"><label>右侧趋势买点</label><strong class="num up">${st.right_buy_count ?? 0}</strong></div>
        <div class="kpi-cell"><label>左侧低吸买点</label><strong class="num" style="color:var(--cyan);">${st.left_buy_count ?? 0}</strong></div>
        <div class="kpi-cell"><label>高位止盈警示</label><strong class="num" style="color:var(--amber);">${st.profit_take_count ?? 0}</strong></div>
        <div class="kpi-cell"><label>弱势空仓回避</label><strong class="num down">${st.avoid_count ?? 0}</strong></div>
        <div class="kpi-cell"><label>沪深300 20日</label><strong class="num ${pctClass(st.hs300_ret_20d)}">${fmtSigned(st.hs300_ret_20d, 1)}</strong></div>
      </div>
      <p class="position-advice">
        <strong>波段铁律：</strong>每个板块严格只选实时规模第 1 的 ETF（流动性最好、无清盘/大幅折溢价风险）；右侧买点回踩 MA10/MA20 分批进，左侧低吸按 3:3:4 拉大间距建仓，绝不在 RSI &gt; 74 高位追涨。
      </p>
    `;
  }

  function renderRadar(report) {
    const etfMap = new Map((report.all_etfs || []).map((e) => [e.code, e]));
    const momRows = (report.momentum_ranking || []).slice(0, 5);
    const osRows = (report.oversold_ranking || []).slice(0, 5);

    els.etfRadarBody.innerHTML = `
      <div>
        <div class="radar-col-title">近20日动量领涨 TOP 5（右侧主线）</div>
        ${momRows
          .map(
            (r) => `
          <button type="button" class="radar-mini-row" data-etf-code="${esc(r.code)}">
            <span><strong>${esc(r.sector_name)}</strong> <span class="num flat">${esc(r.code)}</span></span>
            <span class="num ${pctClass(r.ret_20d_pct)}" style="font-weight:700;">20日 ${fmtSigned(r.ret_20d_pct, 1)}</span>
          </button>
        `
          )
          .join("")}
      </div>
      <div>
        <div class="radar-col-title">RSI / 60日分位最低 TOP 5（左侧观察）</div>
        ${osRows
          .map(
            (r) => `
          <button type="button" class="radar-mini-row" data-etf-code="${esc(r.code)}">
            <span><strong>${esc(r.sector_name)}</strong> <span class="num flat">${esc(r.code)}</span></span>
            <span class="num" style="color:var(--cyan);">RSI ${Number(r.rsi14).toFixed(0)} · 位${Number(r.pos_60d_pct).toFixed(0)}%</span>
          </button>
        `
          )
          .join("")}
      </div>
    `;

    els.etfRadarBody.querySelectorAll(".radar-mini-row").forEach((btn) => {
      btn.addEventListener("click", () => {
        const item = etfMap.get(btn.getAttribute("data-etf-code"));
        if (item) openEtfDrawer(item);
      });
    });
  }

  function renderNotes(notes) {
    if (!notes || !notes.length) {
      els.etfNotesBar.classList.add("hidden");
      return;
    }
    els.etfNotesBar.classList.remove("hidden");
    els.etfNotesBar.innerHTML = notes
      .map((n) => `<div class="note-item"><span class="note-dot"></span><span>${esc(n)}</span></div>`)
      .join("");
  }

  function getWatchlistCandidates() {
    const merged = new Map();
    if (etfState.report) {
      for (const c of etfState.report.watchlist_etfs || []) {
        if (etfState.watchlistCodes.has(c.code)) merged.set(c.code, c);
      }
      for (const c of etfState.report.all_etfs || []) {
        if (etfState.watchlistCodes.has(c.code) && !merged.has(c.code)) merged.set(c.code, c);
      }
    }
    for (const [code, cand] of etfState.watchlistMap.entries()) {
      if (etfState.watchlistCodes.has(code)) {
        merged.set(code, cand);
      }
    }
    return Array.from(merged.values());
  }

  function updateWatchlistCountBadge() {
    if (els.cntWatchlist) {
      els.cntWatchlist.textContent = String(etfState.watchlistCodes.size);
    }
  }

  function getFilteredEtfs() {
    let list = [];
    if (etfState.activeTab === "watchlist") {
      list = getWatchlistCandidates();
    } else {
      if (!etfState.report) return [];
      list = etfState.report.all_etfs || [];
      if (etfState.activeTab === "right") {
        list = list.filter((c) => c.plan.signal_side === "右侧买点");
      } else if (etfState.activeTab === "left") {
        list = list.filter((c) => c.plan.signal_side === "左侧低吸");
      } else if (etfState.activeTab === "profit") {
        list = list.filter((c) => c.plan.signal_side === "逢高止盈");
      }
    }

    if (etfState.category !== "all") {
      list = list.filter((c) => c.category === etfState.category);
    }

    if (etfState.searchQuery.trim()) {
      const q = etfState.searchQuery.trim().toLowerCase();
      list = list.filter((c) =>
        `${c.sector_name} ${c.category} ${c.name} ${c.code} ${c.tracking_index}`.toLowerCase().includes(q)
      );
    }

    const sorted = [...list];
    if (etfState.sortBy === "scale") {
      sorted.sort((a, b) => b.scale_yi - a.scale_yi);
    } else if (etfState.sortBy === "ret20") {
      sorted.sort((a, b) => b.metrics.ret_20d_pct - a.metrics.ret_20d_pct);
    } else if (etfState.sortBy === "pct") {
      sorted.sort((a, b) => b.pct_chg - a.pct_chg);
    } else if (etfState.sortBy === "rsi_asc") {
      sorted.sort((a, b) => a.metrics.rsi14 - b.metrics.rsi14);
    } else if (etfState.sortBy === "rr") {
      sorted.sort((a, b) => b.plan.risk_reward_ratio - a.plan.risk_reward_ratio);
    } else {
      sorted.sort((a, b) => b.score.swing_score - a.score.swing_score);
    }
    return sorted;
  }

  function renderEtfTable(rows) {
    if (!rows.length) {
      const isWl = etfState.activeTab === "watchlist";
      els.etfWorkspaceBody.innerHTML = `
        <div class="empty-state">
          <p class="empty-title">${isWl ? "自选 ETF 池为空" : "当前筛选条件下暂无 ETF 标的"}</p>
          <p class="empty-desc">${
            isWl
              ? "在上方输入任意 6 位 ETF 代码（如 512480、513100、159915）点击「+ 加入自选并分析」，或在「全部板块」中点击行首 ☆ 星标收藏。"
              : "可切换至「全部板块」或调整资产类别筛选条件。"
          }</p>
        </div>
      `;
      return;
    }

    const tbody = rows
      .map((c) => {
        const m = c.metrics;
        const p = c.plan;
        const starred = etfState.watchlistCodes.has(c.code);
        const badgeTxt = c.is_custom_only ? "自选" : `第1/${c.peer_count}只`;
        return `
        <tr data-etf-code="${esc(c.code)}">
          <td style="width:34px;text-align:center;">
            <button class="star-btn ${starred ? "active" : ""}" data-star-code="${esc(c.code)}" type="button" title="${starred ? "移出自选" : "加入自选"}">${starred ? "★" : "☆"}</button>
          </td>
          <td>
            <div style="font-weight:700;">${esc(c.sector_name)}</div>
            <div class="stock-cell-sub">${esc(c.category)}</div>
          </td>
          <td>
            <div class="stock-cell-name">
              <span>${esc(c.name)}</span>
              <span class="num flat" style="font-size:11px;">${esc(c.code)}</span>
            </div>
            <div class="stock-cell-sub num">
              规模 ${Number(c.scale_yi).toFixed(0)}亿
              <span class="scale-badge">${badgeTxt}</span>
              · 日额 ${Number(c.amount_yi).toFixed(1)}亿
            </div>
          </td>
          <td>
            <span class="pill ${signalPillClass(p.signal_side)}">${esc(p.signal_label)}</span>
            <div class="stock-cell-sub">${esc(m.trend_state)}</div>
          </td>
          <td class="num">
            <div class="${pctClass(c.pct_chg)}" style="font-weight:700;">${Number(c.price).toFixed(3)}</div>
            <div class="${pctClass(c.pct_chg)}" style="font-size:12px;">${fmtSigned(c.pct_chg)}</div>
          </td>
          <td class="spark-cell">${buildDailyChart(m.daily_series, 102, 28, false)}</td>
          <td class="num">
            <div class="${pctClass(m.ret_20d_pct)}" style="font-weight:600;">20日 ${fmtSigned(m.ret_20d_pct, 1)}</div>
            <div class="stock-cell-sub">5日 ${fmtSigned(m.ret_5d_pct, 1)}</div>
          </td>
          <td class="num">
            <div>位 ${Number(m.pos_60d_pct).toFixed(0)}% · RSI ${Number(m.rsi14).toFixed(0)}</div>
            <div class="pos-bar-wrap"><div class="pos-bar-fill" style="width:${Math.min(100, Math.max(0, m.pos_60d_pct))}%"></div></div>
          </td>
          <td class="num">
            <div>${Number(p.buy_zone_low).toFixed(3)}~${Number(p.buy_zone_high).toFixed(3)}</div>
            <div class="stock-cell-sub">止损 ${Number(p.stop_loss_price).toFixed(3)}</div>
          </td>
          <td class="num">
            <div class="up">${Number(p.take_profit_1).toFixed(3)}</div>
            <div class="stock-cell-sub">盈亏比 1:${Number(p.risk_reward_ratio).toFixed(1)}</div>
          </td>
          <td class="num">
            <div class="score-cell">
              <span class="score-main">${Number(c.score.swing_score).toFixed(1)}</span>
              <span class="vol-pill ${volPillClass(m.volume_grade)}" style="margin-left:0;width:fit-content;">${esc(m.volume_grade)}</span>
            </div>
          </td>
        </tr>
      `;
      })
      .join("");

    els.etfWorkspaceBody.innerHTML = `
      <table class="stock-table">
        <thead>
          <tr>
            <th style="width:34px;text-align:center;">自选</th>
            <th>板块 / 类别</th>
            <th>ETF / 实时规模</th>
            <th>波段信号 / 趋势</th>
            <th>现价 / 今日</th>
            <th>60日趋势 / MA20</th>
            <th>20日 / 5日动量</th>
            <th>60日位置 / RSI</th>
            <th>参考买点 / 止损</th>
            <th>第一止盈 / 盈亏比</th>
            <th>波段分 / 量能</th>
          </tr>
        </thead>
        <tbody>${tbody}</tbody>
      </table>
    `;

    const map = new Map(rows.map((r) => [r.code, r]));
    els.etfWorkspaceBody.querySelectorAll(".star-btn").forEach((btn) => {
      btn.addEventListener("click", async (ev) => {
        ev.stopPropagation();
        const code = btn.getAttribute("data-star-code");
        const cand = map.get(code);
        await toggleWatchlistStar(code, cand);
      });
    });

    els.etfWorkspaceBody.querySelectorAll("tbody tr").forEach((tr) => {
      tr.addEventListener("click", () => {
        const item = map.get(tr.getAttribute("data-etf-code"));
        if (item) openEtfDrawer(item);
      });
    });
  }

  async function renderEtfHistory() {
    try {
      const res = await fetch("/api/etf/reports?limit=30");
      const data = await res.json();
      etfState.history = data.items || [];
    } catch {
      etfState.history = [];
    }
    if (!etfState.history.length) {
      els.etfWorkspaceBody.innerHTML = '<div class="empty-state"><p class="empty-title">暂无 ETF 历史存档</p></div>';
      return;
    }
    els.etfWorkspaceBody.innerHTML = `
      <table class="history-table">
        <thead>
          <tr><th>交易日</th><th>数据源</th><th>覆盖板块</th><th>右侧买点</th><th>左侧低吸</th><th>最强20日板块</th><th>生成时间</th><th>操作</th></tr>
        </thead>
        <tbody>
          ${etfState.history
            .map(
              (h) => `
            <tr>
              <td class="num">${esc(h.trade_date)}</td>
              <td>${esc(h.data_source)}</td>
              <td class="num">${h.sector_count}</td>
              <td class="num up">${h.right_buy_count}</td>
              <td class="num" style="color:var(--cyan);">${h.left_buy_count}</td>
              <td>${esc(h.top_sector)}</td>
              <td class="num flat">${esc(h.generated_at)}</td>
              <td><button class="btn-ghost btn-load-etf-hist" data-rid="${esc(h.report_id)}" type="button">载入</button></td>
            </tr>
          `
            )
            .join("")}
        </tbody>
      </table>
    `;
    els.etfWorkspaceBody.querySelectorAll(".btn-load-etf-hist").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const rid = btn.getAttribute("data-rid");
        const r = await fetch(`/api/etf/reports/${encodeURIComponent(rid)}`);
        const d = await r.json();
        if (d.report) {
          applyEtfReport(d.report);
          switchEtfTab("all");
        }
      });
    });
  }

  function renderEtfWorkspace() {
    const showFilters = etfState.activeTab !== "history";
    els.etfTableFilters.classList.toggle("hidden", !showFilters);
    if (etfState.activeTab === "history") {
      renderEtfHistory();
      return;
    }
    if (etfState.activeTab === "watchlist") {
      renderEtfTable(getFilteredEtfs());
      return;
    }
    if (!etfState.report) return;
    renderEtfTable(getFilteredEtfs());
  }

  function openEtfDrawer(c) {
    const m = c.metrics;
    const p = c.plan;
    const sc = c.score;
    const starred = etfState.watchlistCodes.has(c.code);

    els.drawerTitleRow.innerHTML = `
      <span class="drawer-stock-name">${esc(c.sector_name)} · ${esc(c.name)}</span>
      <span class="num flat">${esc(c.code)}</span>
      <span class="pill ${signalPillClass(p.signal_side)}">${esc(p.signal_label)}</span>
      <button id="btn-drawer-etf-star" class="btn-ghost accent" type="button" style="padding:2px 8px;font-size:12px;">${starred ? "★ 已在自选" : "☆ 加入自选"}</button>
    `;
    els.drawerSubtitle.textContent = `${c.category} · ${c.is_custom_only ? "个人自选标的" : `规模第1/${c.peer_count}只`} (${Number(c.scale_yi).toFixed(1)}亿) · 现价 ${Number(c.price).toFixed(3)} (${fmtSigned(c.pct_chg)})`;

    const drawerStarBtn = document.getElementById("btn-drawer-etf-star");
    if (drawerStarBtn) {
      drawerStarBtn.addEventListener("click", async () => {
        await toggleWatchlistStar(c.code, c);
        const nowStar = etfState.watchlistCodes.has(c.code);
        drawerStarBtn.textContent = nowStar ? "★ 已在自选" : "☆ 加入自选";
      });
    }

    const factorBar = (label, val, cls = "") => `
      <div class="factor-row">
        <div class="factor-head"><span>${esc(label)}</span><span class="num">${Number(val).toFixed(1)}</span></div>
        <div class="factor-track"><div class="factor-fill ${cls}" style="width:${Math.min(100, Math.max(0, val))}%"></div></div>
      </div>
    `;

    els.drawerContent.innerHTML = `
      <div class="drawer-section">
        <h3>60日波段走势 + MA20 &amp; 布林带（20, 2）</h3>
        <div class="chart-box">
          <div class="chart-legend">
            <span>实线：收盘价 · 黄虚线：MA20 (${Number(m.ma20).toFixed(3)}) · 灰虚线：布林上下轨</span>
            <span class="num">60日分位 ${Number(m.pos_60d_pct).toFixed(0)}% · 偏离MA20 ${fmtSigned(m.bias_ma20_pct, 1)}</span>
          </div>
          ${buildDailyChart(m.daily_series, 490, 130, true)}
        </div>
      </div>

      <div class="drawer-section">
        <h3>波段交易计划（右侧趋势 + 左侧低吸双信号）</h3>
        <p style="margin:0 0 8px;color:var(--text);font-size:13px;">${esc(p.action_plan)}</p>
        <p style="margin:0 0 10px;color:var(--amber);font-size:12px;"><strong>仓位纪律：</strong>${esc(p.position_hint)}</p>
        <div class="levels-grid num">
          <div class="level-box"><label>参考买点区间</label><strong class="up">${Number(p.buy_zone_low).toFixed(3)}~${Number(p.buy_zone_high).toFixed(3)}</strong></div>
          <div class="level-box"><label>加仓/强支撑位</label><strong>${Number(p.add_support_price).toFixed(3)}</strong></div>
          <div class="level-box"><label>估算盈亏比</label><strong style="color:var(--cyan);">1 : ${Number(p.risk_reward_ratio).toFixed(2)}</strong></div>
          <div class="level-box"><label>第一分批止盈</label><strong class="up">${Number(p.take_profit_1).toFixed(3)}</strong></div>
          <div class="level-box"><label>波段高目标位</label><strong class="up">${Number(p.take_profit_2).toFixed(3)}</strong></div>
          <div class="level-box"><label>波段止损参考</label><strong class="down">${Number(p.stop_loss_price).toFixed(3)}</strong></div>
        </div>
      </div>

      <div class="drawer-section">
        <h3>
          ETF 量能与技术指标诊断
          <span class="vol-pill ${volPillClass(m.volume_grade)}">${esc(m.volume_grade)}</span>
        </h3>
        <div class="levels-grid num">
          <div class="level-box"><label>MA5 / MA10 / MA60</label><strong>${Number(m.ma5).toFixed(3)} / ${Number(m.ma10).toFixed(3)} / ${Number(m.ma60).toFixed(3)}</strong></div>
          <div class="level-box"><label>RSI(14) / MACD</label><strong>${Number(m.rsi14).toFixed(1)} · ${esc(m.macd_signal)}</strong></div>
          <div class="level-box"><label>日均波幅 ATR(14)</label><strong>${Number(m.atr14_pct).toFixed(2)}%</strong></div>
          <div class="level-box"><label>昨日 / 5日 / 20日量比</label><strong>${Number(m.vol_ratio_prev1d).toFixed(2)} / ${Number(m.vol_ratio_5d).toFixed(2)} / ${Number(m.vol_ratio_20d).toFixed(2)}x</strong></div>
          <div class="level-box"><label>盘中进攻量占比</label><strong>${Number(m.up_vol_ratio_pct).toFixed(0)}%</strong></div>
          <div class="level-box"><label>相对沪深300(20日)</label><strong class="${pctClass(m.rs_vs_hs300_20d)}">${fmtSigned(m.rs_vs_hs300_20d, 1)}</strong></div>
        </div>
        ${p.volume_guide ? `<div class="volume-guide-box"><strong>波段量能标准：</strong>${esc(p.volume_guide)}</div>` : ""}
      </div>

      <div class="drawer-section">
        <h3>${c.is_custom_only ? "自选标的概况" : `同板块规模第 1 验证（本板块共比对 ${c.peer_count} 只 ETF）`}</h3>
        ${c.tracking_index ? `<p style="margin:0 0 6px;font-size:12px;color:var(--text-secondary);">跟踪标的指数：<strong>${esc(c.tracking_index)}</strong></p>` : ""}
        <div class="peer-compare-list num">
          ${(c.top_peers || [])
            .map(
              (pr, idx) => `
            <div class="peer-chip ${idx === 0 ? "winner" : ""}">
              ${idx === 0 ? "★ " : `第${idx + 1} `}
              <strong>${esc(pr.name)}</strong> (${esc(pr.code)}) · 规模 ${Number(pr.scale_yi).toFixed(1)}亿 · 日额 ${Number(pr.amount_yi).toFixed(1)}亿
            </div>
          `
            )
            .join("")}
        </div>
      </div>

      <div class="drawer-section">
        <h3>当日分时均价线 (VWAP = ${Number(m.vwap).toFixed(3)} · 偏离 ${fmtSigned(m.vwap_diff_pct)})</h3>
        <div class="chart-box">${buildIntradayChart(m.intraday_points)}</div>
      </div>

      <div class="drawer-section">
        <h3>波段三维评分（综合 ${Number(sc.swing_score).toFixed(1)}）与风险提示</h3>
        ${factorBar("右侧趋势与动量", sc.trend_score, "rally")}
        ${factorBar("左侧位置与赔率", sc.value_pos_score)}
        ${factorBar("量价承接与流动性", sc.volume_score, "rally")}
        <ul class="bullet-list" style="margin-top:10px;">
          ${(c.reasons || []).map((r) => `<li>${esc(r)}</li>`).join("") || "<li>符合规模第一流动性标准</li>"}
          ${(c.risk_flags || []).map((r) => `<li class="risk">风控提醒：${esc(r)}</li>`).join("")}
        </ul>
      </div>
    `;

    els.drawerBackdrop.classList.remove("hidden");
    els.detailDrawer.classList.add("open");
    els.detailDrawer.setAttribute("aria-hidden", "false");
  }

  function applyEtfReport(report) {
    etfState.report = report;
    els.cntAll.textContent = (report.all_etfs || []).length;
    els.cntRight.textContent = (report.right_buy_picks || []).length;
    els.cntLeft.textContent = (report.left_buy_picks || []).length;
    els.cntProfit.textContent = (report.all_etfs || []).filter((c) => c.plan.signal_side === "逢高止盈").length;

    for (const c of report.watchlist_etfs || []) {
      etfState.watchlistMap.set(c.code, c);
    }
    updateWatchlistCountBadge();

    els.btnEtfExportMd.disabled = false;
    els.btnEtfExportHtml.disabled = false;

    renderSummary(report);
    renderRadar(report);
    renderNotes(report.summary_notes);
    renderEtfWorkspace();
  }

  function switchEtfTab(tab) {
    etfState.activeTab = tab;
    document.querySelectorAll(".etf-tab-btn").forEach((b) => {
      b.classList.toggle("active", b.getAttribute("data-etf-tab") === tab);
    });
    renderEtfWorkspace();
  }

  async function toggleWatchlistStar(code, existingCandidate = null) {
    const isStarred = etfState.watchlistCodes.has(code);
    try {
      if (isStarred) {
        const resp = await fetch(`/api/etf/watchlist/${encodeURIComponent(code)}`, { method: "DELETE" });
        const data = await resp.json();
        etfState.watchlistCodes = new Set(data.codes || []);
        etfState.watchlistMap.delete(code);
        setStatus(`已将 ${code} 移出自选 ETF 池。`);
      } else {
        const src = els.etfSource ? els.etfSource.value : "live";
        const resp = await fetch("/api/etf/watchlist", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ code, custom_label: "", source: src }),
        });
        if (!resp.ok) throw new Error((await resp.text()) || `HTTP ${resp.status}`);
        const data = await resp.json();
        etfState.watchlistCodes = new Set(data.codes || []);
        if (data.candidate) {
          etfState.watchlistMap.set(code, data.candidate);
        } else if (existingCandidate) {
          etfState.watchlistMap.set(code, existingCandidate);
        }
        setStatus(`已将 ${data.item?.name || code}(${code}) 加入自选 ETF 池。`);
      }
      updateWatchlistCountBadge();
      renderEtfWorkspace();
    } catch (err) {
      setStatus(`更新自选 ETF 失败：${err.message}`, true);
    }
  }

  async function addCustomWatchlistEtf(e) {
    e.preventDefault();
    const rawCode = (els.etfWatchCode?.value || "").trim();
    const label = (els.etfWatchLabel?.value || "").trim();
    if (!rawCode) {
      setStatus("请输入 6 位 ETF 证券代码（如 512480、159915、513100）。", true);
      return;
    }
    const src = els.etfSource ? els.etfSource.value : "live";
    if (els.btnEtfAddWatch) els.btnEtfAddWatch.disabled = true;
    setStatus(`正在拉取 ${rawCode} 实时行情与 120 日 K 线并计算波段买点...`);
    try {
      const resp = await fetch("/api/etf/watchlist", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ code: rawCode, custom_label: label, source: src }),
      });
      if (!resp.ok) {
        let msg = await resp.text();
        try {
          const parsed = JSON.parse(msg);
          if (parsed.detail) msg = parsed.detail;
        } catch {}
        throw new Error(msg || `HTTP ${resp.status}`);
      }
      const data = await resp.json();
      etfState.watchlistCodes = new Set(data.codes || []);
      if (data.candidate) {
        etfState.watchlistMap.set(data.candidate.code, data.candidate);
      }
      updateWatchlistCountBadge();
      if (els.etfWatchCode) els.etfWatchCode.value = "";
      if (els.etfWatchLabel) els.etfWatchLabel.value = "";
      switchEtfTab("watchlist");
      const c = data.candidate;
      setStatus(
        `已加入自选：${c.name}(${c.code}) · 现价 ${Number(c.price).toFixed(3)} · 信号【${c.plan.signal_label}】· 参考买点 ${Number(c.plan.buy_zone_low).toFixed(3)}~${Number(c.plan.buy_zone_high).toFixed(3)}。`
      );
    } catch (err) {
      setStatus(`添加自选 ETF 失败：${err.message}`, true);
    } finally {
      if (els.btnEtfAddWatch) els.btnEtfAddWatch.disabled = false;
    }
  }

  async function refreshWatchlistOnly() {
    if (!etfState.watchlistCodes.size) {
      setStatus("当前自选 ETF 池为空，请先输入代码添加自选或点击表格行首 ☆ 收藏。");
      return;
    }
    const src = els.etfSource ? els.etfSource.value : "live";
    if (els.btnEtfRefreshWatch) els.btnEtfRefreshWatch.disabled = true;
    setStatus(`正在刷新 ${etfState.watchlistCodes.size} 只自选 ETF 的实时波段信号...`);
    try {
      const resp = await fetch("/api/etf/watchlist/refresh", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ source: src }),
      });
      if (!resp.ok) throw new Error((await resp.text()) || `HTTP ${resp.status}`);
      const data = await resp.json();
      etfState.watchlistCodes = new Set(data.codes || []);
      etfState.watchlistMap.clear();
      for (const c of data.candidates || []) {
        etfState.watchlistMap.set(c.code, c);
      }
      updateWatchlistCountBadge();
      switchEtfTab("watchlist");
      setStatus(`自选 ETF 刷新完成，共更新 ${(data.candidates || []).length} 只自选标的的实时波段买点。`);
    } catch (err) {
      setStatus(`刷新自选 ETF 失败：${err.message}`, true);
    } finally {
      if (els.btnEtfRefreshWatch) els.btnEtfRefreshWatch.disabled = false;
    }
  }

  async function runEtfScan() {
    if (etfState.loading) return;
    etfState.loading = true;
    els.btnRunEtfScan.disabled = true;
    els.btnRunEtfScan.querySelector(".btn-label").textContent = "扫描中...";
    const src = els.etfSource.value;
    setStatus(
      src === "live"
        ? "正在扫描全市场近 500 只活跃 ETF，按 29 大板块筛选每板块规模第 1 标的并同步分析你的自选 ETF（约 8–15 秒）..."
        : "正在运行离线模拟 ETF 波段扫描..."
    );

    try {
      const resp = await fetch("/api/etf/scan", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ source: src, export_files: true }),
      });
      if (!resp.ok) {
        throw new Error((await resp.text()) || `HTTP ${resp.status}`);
      }
      const data = await resp.json();
      applyEtfReport(data.report);
      const st = data.report.stats || {};
      setStatus(
        `ETF 扫描完成（${data.report.trade_date}）：全市场比对 ${st.universe_etfs_scanned || 0} 只 ETF → 锁定 ${data.report.total_sectors} 个板块规模第 1 龙头 · 自选 ${st.watchlist_count || 0} 只 → 右侧买点 ${st.right_buy_count || 0} 个 · 左侧低吸 ${st.left_buy_count || 0} 个。`
      );
    } catch (err) {
      setStatus(`ETF 扫描失败：${err.message}`, true);
    } finally {
      etfState.loading = false;
      els.btnRunEtfScan.disabled = false;
      els.btnRunEtfScan.querySelector(".btn-label").textContent = "扫描全市场 ETF";
    }
  }

  async function loadLatestEtfReport() {
    try {
      const [repRes, wlRes] = await Promise.all([fetch("/api/etf/reports/latest"), fetch("/api/etf/watchlist")]);
      const wlData = await wlRes.json();
      etfState.watchlistCodes = new Set(wlData.codes || []);
      updateWatchlistCountBadge();

      const repData = await repRes.json();
      if (repData.report) {
        applyEtfReport(repData.report);
      }
      // If user has saved watchlist ETFs that aren't in the latest saved report, fetch their swing plans quickly
      const missingWatch = Array.from(etfState.watchlistCodes).filter((c) => !etfState.watchlistMap.has(c) && !(repData.report?.all_etfs || []).some((x) => x.code === c));
      if (missingWatch.length) {
        const refRes = await fetch("/api/etf/watchlist/refresh", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ source: els.etfSource ? els.etfSource.value : "live" }),
        });
        if (refRes.ok) {
          const refData = await refRes.json();
          for (const c of refData.candidates || []) {
            etfState.watchlistMap.set(c.code, c);
          }
          renderEtfWorkspace();
        }
      }
    } catch {
      // Ignore startup error
    }
  }

  // Bind events
  els.btnRunEtfScan.addEventListener("click", runEtfScan);
  els.etfWatchForm?.addEventListener("submit", addCustomWatchlistEtf);
  els.btnEtfRefreshWatch?.addEventListener("click", refreshWatchlistOnly);

  document.querySelectorAll(".etf-tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => switchEtfTab(btn.getAttribute("data-etf-tab")));
  });

  els.etfCategoryFilter.addEventListener("change", (e) => {
    etfState.category = e.target.value;
    renderEtfWorkspace();
  });
  els.etfSearchInput.addEventListener("input", (e) => {
    etfState.searchQuery = e.target.value;
    renderEtfWorkspace();
  });
  els.etfSortSelect.addEventListener("change", (e) => {
    etfState.sortBy = e.target.value;
    renderEtfWorkspace();
  });

  els.btnEtfExportMd.addEventListener("click", () => {
    if (!etfState.report) return;
    window.open(`/api/etf/reports/${encodeURIComponent(etfState.report.report_id)}/markdown`, "_blank");
  });
  els.btnEtfExportHtml.addEventListener("click", () => {
    if (!etfState.report) return;
    window.open(`/api/etf/reports/${encodeURIComponent(etfState.report.report_id)}/html`, "_blank");
  });
})();
