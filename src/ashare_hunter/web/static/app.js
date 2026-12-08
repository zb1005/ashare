(() => {
  const state = {
    session: "close",
    activeTab: "buyable",
    selectedThemeId: null,
    searchQuery: "",
    verdictFilter: "all",
    strategyFilter: "all",
    sortBy: "winrate",
    report: null,
    history: [],
    loading: false,
  };

  const els = {
    btnMidday: document.getElementById("btn-session-midday"),
    btnClose: document.getElementById("btn-session-close"),
    selectSource: document.getElementById("select-source"),
    chkMain: document.getElementById("chk-main"),
    chkChinext: document.getElementById("chk-chinext"),
    chkStar: document.getElementById("chk-star"),
    btnScan: document.getElementById("btn-run-scan"),
    btnExportMd: document.getElementById("btn-export-md"),
    btnExportHtml: document.getElementById("btn-export-html"),
    statusBar: document.getElementById("status-bar"),
    indexRibbon: document.getElementById("index-ribbon"),
    metaStamp: document.getElementById("meta-stamp"),
    sentimentBody: document.getElementById("sentiment-body"),
    themeGrid: document.getElementById("theme-grid"),
    btnClearTheme: document.getElementById("btn-clear-theme"),
    notesBar: document.getElementById("notes-bar"),
    workspaceBody: document.getElementById("workspace-body"),
    tableFilters: document.getElementById("table-filters"),
    searchInput: document.getElementById("search-input"),
    verdictFilter: document.getElementById("verdict-filter"),
    strategyFilter: document.getElementById("strategy-filter"),
    sortSelect: document.getElementById("sort-select"),
    drawerBackdrop: document.getElementById("drawer-backdrop"),
    detailDrawer: document.getElementById("detail-drawer"),
    drawerTitleRow: document.getElementById("drawer-title-row"),
    drawerSubtitle: document.getElementById("drawer-subtitle"),
    drawerContent: document.getElementById("drawer-content"),
    btnCloseDrawer: document.getElementById("btn-close-drawer"),
    cntBuyable: document.getElementById("cnt-buyable"),
    cntPopularity: document.getElementById("cnt-popularity"),
    cntRally: document.getElementById("cnt-rally"),
    cntBenchmarks: document.getElementById("cnt-benchmarks"),
    cntLadder: document.getElementById("cnt-ladder"),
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

  function rolePillClass(role) {
    if (role === "双料核心龙") return "pill-role-dual";
    if (role === "人气龙") return "pill-role-pop";
    if (role === "领涨龙") return "pill-role-rally";
    if (role === "板块风向标") return "pill-role-bm";
    return "pill-role-trend";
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

  function buildSparkline(points, w = 96, h = 28) {
    if (!points || points.length < 2) {
      return '<span class="flat" style="font-size:11px;">暂无分时</span>';
    }
    const prices = points.map((p) => Number(p.p));
    const vwaps = points.map((p) => Number(p.v));
    const all = prices.concat(vwaps);
    const lo = Math.min(...all);
    const hi = Math.max(...all);
    const span = Math.max(hi - lo, 0.01);
    const coords = (arr) =>
      arr
        .map((v, i) => {
          const x = (i / Math.max(arr.length - 1, 1)) * w;
          const y = h - ((v - lo) / span) * (h - 4) - 2;
          return `${x.toFixed(1)},${y.toFixed(1)}`;
        })
        .join(" ");
    const stroke = prices[prices.length - 1] >= prices[0] ? "#ef4444" : "#22c55e";
    return `
      <svg width="${w}" height="${h}" viewBox="0 0 ${w} ${h}" aria-label="分时均线图">
        <polyline fill="none" stroke="#e5a93c" stroke-width="1" stroke-dasharray="2,2" points="${coords(vwaps)}"/>
        <polyline fill="none" stroke="${stroke}" stroke-width="1.6" points="${coords(prices)}"/>
      </svg>
    `;
  }

  function renderIndices(indices) {
    if (!indices || !indices.length) {
      els.indexRibbon.innerHTML = '<div class="index-placeholder">暂无大盘指数快照</div>';
      return;
    }
    els.indexRibbon.innerHTML = indices
      .map(
        (ix) => `
      <div class="index-chip">
        <span class="idx-name">${esc(ix.name)}</span>
        <span class="idx-price num ${pctClass(ix.pct_chg)}">${Number(ix.price).toFixed(2)}</span>
        <span class="idx-pct num ${pctClass(ix.pct_chg)}">${fmtSigned(ix.pct_chg)}</span>
        <span class="idx-amt num">${Number(ix.amount_yi).toFixed(0)}亿</span>
      </div>
    `
      )
      .join("");
  }

  function renderSentiment(report) {
    const s = report.sentiment;
    els.metaStamp.textContent = `${report.trade_date} · ${report.session_label} · ${report.data_source}`;
    const stageCls =
      s.stage.includes("高潮") || s.stage.includes("发酵")
        ? "hot"
        : s.stage.includes("冰点") || s.stage.includes("退潮")
        ? "cold"
        : "";
    const regCls =
      s.regulation_env === "宽松活跃"
        ? "good"
        : s.regulation_env === "高压压制"
        ? "danger"
        : s.regulation_env === "严控异动"
        ? "warn"
        : "";
    const htCls = String(s.height_regime || "").includes("空间打开")
      ? "good"
      : String(s.height_regime || "").includes("强压制")
      ? "danger"
      : "";
    const liqCls = s.liquidity_regime === "充裕增量" ? "good" : s.liquidity_regime === "缩量轮动" ? "warn" : "";

    els.sentimentBody.innerHTML = `
      <div class="mood-headline">
        <div class="mood-score-block">
          <span class="mood-number num">${Number(s.score).toFixed(1)}</span>
          <span class="stage-tag ${stageCls}">${esc(s.stage)}</span>
        </div>
        <span class="meta-stamp">最高 ${s.max_lbc} 板${s.max_lbc_stocks?.length ? " · " + esc(s.max_lbc_stocks.slice(0, 2).join("/")) : ""}</span>
      </div>
      <div class="mood-meter"><div class="mood-meter-fill" style="width:${Math.min(100, Math.max(0, s.score))}%"></div></div>
      <div class="mood-kpis">
        <div class="kpi-cell"><label>涨停 / 跌停</label><strong class="num"><span class="up">${s.zt_count}</span> / <span class="down">${s.dt_count}</span></strong></div>
        <div class="kpi-cell"><label>炸板 / 晋级率</label><strong class="num">${Number(s.broken_rate_pct).toFixed(0)}% / ${Number(s.promotion_rate_pct || 0).toFixed(0)}%</strong></div>
        <div class="kpi-cell"><label>昨板今溢价</label><strong class="num ${pctClass(s.yzt_avg_premium_pct)}">${fmtSigned(s.yzt_avg_premium_pct)}</strong></div>
        <div class="kpi-cell"><label>两市成交额</label><strong class="num">${Number(s.market_amount_yi || 0) > 0 ? Number(s.market_amount_yi).toFixed(0) + "亿" : Number(s.yzt_win_rate_pct).toFixed(0) + "%胜"}</strong></div>
      </div>
      <div class="env-badges-strip">
        <span class="env-badge ${regCls}">监管环境：<b>${esc(s.regulation_env || "中性可控")}</b></span>
        <span class="env-badge ${htCls}">高度生态：<b>${esc(s.height_regime || `${s.max_lbc}板`)}</b></span>
        <span class="env-badge ${liqCls}">量能水位：<b>${esc(s.liquidity_regime || "常规均衡")}</b></span>
        ${s.national_team_hint ? `<span class="env-badge good">国家队：<b>${esc(s.national_team_hint)}</b></span>` : ""}
      </div>
      <p class="position-advice"><strong>仓位建议：</strong>${esc(s.position_advice)}</p>
    `;
  }

  function renderThemes(themes) {
    if (!themes || !themes.length) {
      els.themeGrid.innerHTML = '<div class="empty-inline">暂无主线数据</div>';
      return;
    }
    els.btnClearTheme.classList.toggle("hidden", !state.selectedThemeId);
    els.themeGrid.innerHTML = themes
      .map((t) => {
        const active = state.selectedThemeId === t.theme_id ? "active" : "";
        return `
        <button type="button" class="theme-tile ${active}" data-theme-id="${esc(t.theme_id)}">
          <div class="theme-tile-top">
            <span class="theme-tile-name">
              ${esc(t.theme_name)}
              ${t.is_mainline ? '<span class="mainline-mark">主线</span>' : ""}
            </span>
            <span class="theme-tile-score num">${Number(t.heat_score).toFixed(1)}</span>
          </div>
          <div class="theme-bar-track"><div class="theme-bar-fill" style="width:${Math.min(100, t.heat_score)}%"></div></div>
          <div class="theme-tile-stats num">
            <span>涨停 ${t.zt_count} · 强势 ${t.strong_count}</span>
            <span class="${pctClass(t.avg_pct_chg)}">均 ${fmtSigned(t.avg_pct_chg)}</span>
          </div>
          <div class="theme-tile-reps">${esc((t.top_stocks || []).slice(0, 3).join(" / ") || "暂无活跃标的")}</div>
        </button>
      `;
      })
      .join("");

    els.themeGrid.querySelectorAll(".theme-tile").forEach((btn) => {
      btn.addEventListener("click", () => {
        const tid = btn.getAttribute("data-theme-id");
        state.selectedThemeId = state.selectedThemeId === tid ? null : tid;
        renderThemes(state.report.themes);
        renderWorkspace();
      });
    });
  }

  function renderNotes(notes) {
    if (!notes || !notes.length) {
      els.notesBar.classList.add("hidden");
      return;
    }
    els.notesBar.classList.remove("hidden");
    els.notesBar.innerHTML = notes
      .map((n) => `<div class="note-item"><span class="note-dot"></span><span>${esc(n)}</span></div>`)
      .join("");
  }

  function populateStrategyFilter(report) {
    const all = [
      ...(report.buyable_picks || []),
      ...(report.benchmarks || []),
    ];
    const strategies = Array.from(new Set(all.map((x) => x.buy_strategy).filter(Boolean)));
    const current = state.strategyFilter;
    els.strategyFilter.innerHTML =
      '<option value="all">全部买点策略</option>' +
      strategies.map((s) => `<option value="${esc(s)}">${esc(s)}</option>`).join("");
    els.strategyFilter.value = strategies.includes(current) ? current : "all";
    state.strategyFilter = els.strategyFilter.value;
  }

  function getActiveList() {
    if (!state.report) return [];
    const r = state.report;
    let list = [];
    if (state.activeTab === "buyable") list = r.buyable_picks || [];
    else if (state.activeTab === "popularity") list = r.popularity_leaders || [];
    else if (state.activeTab === "rally") list = r.rally_leaders || [];
    else if (state.activeTab === "benchmarks") list = r.benchmarks || [];

    if (state.selectedThemeId) {
      const selectedThemeObj = (r.themes || []).find((t) => t.theme_id === state.selectedThemeId);
      const tName = selectedThemeObj ? selectedThemeObj.theme_name : "";
      list = list.filter(
        (c) => c.primary_theme_id === state.selectedThemeId || (c.matched_themes || []).includes(tName)
      );
    }

    if (state.verdictFilter === "good") {
      list = list.filter((c) => c.tradeability?.verdict === "优选可做");
    } else if (state.verdictFilter === "playable") {
      list = list.filter((c) => ["优选可做", "谨慎试错"].includes(c.tradeability?.verdict));
    }

    if (state.strategyFilter !== "all") {
      list = list.filter((c) => c.buy_strategy === state.strategyFilter);
    }

    if (state.searchQuery.trim()) {
      const q = state.searchQuery.trim().toLowerCase();
      list = list.filter((c) => {
        const hay = `${c.code} ${c.name} ${c.primary_theme_name} ${(c.matched_concepts || []).join(" ")}`.toLowerCase();
        return hay.includes(q);
      });
    }

    const verdictRank = { 优选可做: 2, 谨慎试错: 1, 仅作情绪锚: 1, 建议放弃: 0 };
    const sorted = [...list];
    if (state.sortBy === "winrate") {
      sorted.sort((a, b) => {
        const va = verdictRank[a.tradeability?.verdict] ?? 0;
        const vb = verdictRank[b.tradeability?.verdict] ?? 0;
        if (vb !== va) return vb - va;
        const sa = (a.score.composite_score || 0) * 0.6 + (a.tradeability?.win_rate_score ?? 60) * 0.4;
        const sb = (b.score.composite_score || 0) * 0.6 + (b.tradeability?.win_rate_score ?? 60) * 0.4;
        return sb - sa;
      });
    } else if (state.sortBy === "popularity") {
      sorted.sort((a, b) => b.score.popularity_score - a.score.popularity_score);
    } else if (state.sortBy === "rally") {
      sorted.sort((a, b) => b.score.rally_score - a.score.rally_score);
    } else if (state.sortBy === "pct") {
      sorted.sort((a, b) => b.pct_chg - a.pct_chg);
    } else if (state.sortBy === "amount") {
      sorted.sort((a, b) => b.amount_yi - a.amount_yi);
    } else {
      sorted.sort((a, b) => b.score.composite_score - a.score.composite_score);
    }
    return sorted;
  }

  function verdictPillClass(v) {
    if (v === "优选可做") return "good";
    if (v === "谨慎试错") return "caution";
    if (v === "建议放弃") return "avoid";
    return "anchor";
  }

  function regTagClass(r) {
    if (r === "红线警戒") return "danger";
    if (r === "异动临近") return "near";
    return "safe";
  }

  function renderStockTable(rows) {
    if (!rows.length) {
      els.workspaceBody.innerHTML = `
        <div class="empty-state">
          <p class="empty-title">当前筛选条件下暂无标的</p>
          <p class="empty-desc">可以清除主线/胜率/策略筛选，或切换「午盘 11:30 / 收盘 15:00」重新扫描。</p>
        </div>
      `;
      return;
    }

    const isMidday = state.report.session === "midday";
    const tbody = rows
      .map((c, idx) => {
        const popStr = c.popularity_rank ? `#${c.popularity_rank}` : "--";
        const boardTag = c.limit_up_days > 0 ? `${c.limit_up_days}连板` : c.is_broken_limit ? "炸板" : c.board_label;
        const tr = c.tradeability || {};
        const verdictTxt = tr.verdict || "谨慎试错";
        const wrScore = tr.win_rate_score ?? 65;
        const regTxt = tr.regulation_risk || "监管安全";
        return `
        <tr data-code="${esc(c.code)}">
          <td class="num flat">${idx + 1}</td>
          <td>
            <div class="stock-cell-name">
              <span>${esc(c.name)}</span>
              <span class="num flat" style="font-size:11px;">${esc(c.code)}</span>
            </div>
            <div class="stock-cell-sub">${esc(boardTag)} · ${esc((c.matched_concepts || []).slice(0, 3).join(" / "))}</div>
          </td>
          <td>
            <div>${esc(c.primary_theme_name)}</div>
            <div class="stock-cell-sub">${c.matched_themes.length > 1 ? "+" + (c.matched_themes.length - 1) + "主线共振" : "核心概念"}</div>
          </td>
          <td>
            <div>
              <span class="verdict-pill ${verdictPillClass(verdictTxt)}">${esc(verdictTxt)}</span>
              <span class="reg-tag ${regTagClass(regTxt)}">${esc(regTxt)}</span>
            </div>
            <div class="stock-cell-sub num">胜率 ${Number(wrScore).toFixed(0)} · 10日偏离 ${Number(tr.dev_10d_pct || 0) >= 0 ? "+" : ""}${Number(tr.dev_10d_pct || 0).toFixed(0)}%${(tr.recent_notices || []).length ? ` · 公告${tr.recent_notices.length}条` : ""}</div>
          </td>
          <td>
            <span class="pill ${rolePillClass(c.leader_role)}">${esc(c.leader_role)}</span>
            <div style="margin-top:3px;"><span class="pill pill-strat">${esc(c.buy_strategy)}</span></div>
          </td>
          <td class="num">
            <div class="${pctClass(c.pct_chg)}" style="font-weight:700;">${Number(c.price).toFixed(2)}</div>
            <div class="${pctClass(c.pct_chg)}" style="font-size:12px;">${fmtSigned(c.pct_chg)}</div>
          </td>
          <td class="spark-cell">${buildSparkline(c.tech?.intraday_points)}</td>
          <td class="num">
            <div>
              ${Number(c.amount_yi).toFixed(1)}亿
              ${c.volume_profile?.volume_grade ? `<span class="vol-pill ${["健康放量", "温和放量"].includes(c.volume_profile.volume_grade) ? "ok" : ["爆量分歧", "天量滞涨"].includes(c.volume_profile.volume_grade) ? "warn" : "mid"}">${esc(c.volume_profile.volume_grade)}</span>` : ""}
            </div>
            <div class="stock-cell-sub">
              ${isMidday ? "折全天 " + Number(c.est_amount_yi).toFixed(1) + "亿" : "换手 " + Number(c.turnover_pct).toFixed(1) + "%"}
              ${c.volume_profile?.vol_ratio_prev1d ? " · 昨" + Number(c.volume_profile.vol_ratio_prev1d).toFixed(2) + "x" : ""}
            </div>
          </td>
          <td class="num">
            <div>${popStr}</div>
            <div class="stock-cell-sub">量比 ${Number(c.volume_ratio).toFixed(2)}</div>
          </td>
          <td class="num">
            <div class="score-cell">
              <span class="score-main">${Number(c.score.composite_score).toFixed(1)}</span>
              <span class="score-sub">人 ${Number(c.score.popularity_score).toFixed(0)} · 领 ${Number(c.score.rally_score).toFixed(0)}</span>
            </div>
          </td>
        </tr>
      `;
      })
      .join("");

    els.workspaceBody.innerHTML = `
      <table class="stock-table">
        <thead>
          <tr>
            <th>#</th>
            <th>标的 / 核心概念</th>
            <th>主线归属</th>
            <th>能否做 / 监管红线</th>
            <th>龙头角色 / 买点策略</th>
            <th>现价 / 涨幅</th>
            <th>分时均线</th>
            <th>成交额 / 量能评级</th>
            <th>东财人气 / 量比</th>
            <th>双轨综合分</th>
          </tr>
        </thead>
        <tbody>${tbody}</tbody>
      </table>
    `;

    const rowMap = new Map(rows.map((r) => [r.code, r]));
    els.workspaceBody.querySelectorAll("tbody tr").forEach((tr) => {
      tr.addEventListener("click", () => {
        const cand = rowMap.get(tr.getAttribute("data-code"));
        if (cand) openDrawer(cand);
      });
    });
  }

  function renderLadder(ladder) {
    if (!ladder || !ladder.length) {
      els.workspaceBody.innerHTML = '<div class="empty-state"><p class="empty-title">暂无 2 板及以上连板梯队</p></div>';
      return;
    }
    els.workspaceBody.innerHTML = `<div class="list-pad">${ladder
      .map(
        (tier) => `
      <div class="ladder-row">
        <div class="ladder-tier-label num">${tier.boards} 连板</div>
        <div class="ladder-chips">
          ${tier.stocks
            .map(
              (st) => `
            <div class="ladder-chip ${st.is_tech ? "tech" : ""}">
              <strong>${esc(st.name)}</strong> <span class="num flat">${esc(st.code)}</span>
              <span class="flat"> · ${esc(st.theme)}</span>
              ${st.first_seal_time ? `<span class="num flat"> · 首封 ${esc(st.first_seal_time.slice(0, 5))}</span>` : ""}
            </div>
          `
            )
            .join("")}
        </div>
      </div>
    `
      )
      .join("")}</div>`;
  }

  async function renderHistory() {
    try {
      const res = await fetch("/api/reports?limit=30");
      const data = await res.json();
      state.history = data.items || [];
    } catch {
      state.history = [];
    }
    if (!state.history.length) {
      els.workspaceBody.innerHTML = '<div class="empty-state"><p class="empty-title">暂无历史扫描存档</p><p class="empty-desc">每次午盘或收盘扫描都会自动持久化至本地 SQLite 数据库。</p></div>';
      return;
    }
    els.workspaceBody.innerHTML = `
      <table class="history-table">
        <thead>
          <tr><th>交易日</th><th>时段</th><th>数据源</th><th>情绪分 / 阶段</th><th>最强主线</th><th>可买标的数</th><th>生成时间</th><th>操作</th></tr>
        </thead>
        <tbody>
          ${state.history
            .map(
              (h) => `
            <tr>
              <td class="num">${esc(h.trade_date)}</td>
              <td>${h.session === "midday" ? "午盘 11:30" : "收盘 15:00"}</td>
              <td>${esc(h.data_source)}</td>
              <td class="num">${Number(h.mood_score).toFixed(1)} · ${esc(h.mood_stage)}</td>
              <td>${esc(h.top_theme)}</td>
              <td class="num">${h.buyable_count}</td>
              <td class="num flat">${esc(h.generated_at)}</td>
              <td><button class="btn-ghost btn-load-history" data-rid="${esc(h.report_id)}" type="button">载入复盘</button></td>
            </tr>
          `
            )
            .join("")}
        </tbody>
      </table>
    `;
    els.workspaceBody.querySelectorAll(".btn-load-history").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const rid = btn.getAttribute("data-rid");
        const r = await fetch(`/api/reports/${encodeURIComponent(rid)}`);
        const d = await r.json();
        if (d.report) {
          applyReport(d.report);
          switchTab("buyable");
        }
      });
    });
  }

  function renderWorkspace() {
    const showFilters = ["buyable", "popularity", "rally", "benchmarks"].includes(state.activeTab);
    els.tableFilters.classList.toggle("hidden", !showFilters);

    if (state.activeTab === "history") {
      renderHistory();
      return;
    }
    if (!state.report) return;
    if (state.activeTab === "ladder") {
      renderLadder(state.report.ladder);
      return;
    }
    renderStockTable(getActiveList());
  }

  function openDrawer(c) {
    const kl = c.key_levels || {};
    const sc = c.score || {};
    const tech = c.tech || {};
    const vp = c.volume_profile || null;
    const isMidday = state.report?.session === "midday";

    els.drawerTitleRow.innerHTML = `
      <span class="drawer-stock-name">${esc(c.name)}</span>
      <span class="num flat">${esc(c.code)}</span>
      <span class="pill ${rolePillClass(c.leader_role)}">${esc(c.leader_role)}</span>
      <span class="pill pill-strat">${esc(c.buy_strategy)}</span>
    `;
    els.drawerSubtitle.textContent = `${c.board_label} · ${c.primary_theme_name} · 现价 ${Number(c.price).toFixed(2)} (${fmtSigned(c.pct_chg)}) · 成交 ${Number(c.amount_yi).toFixed(1)}亿`;

    const factorBar = (label, val, cls = "") => `
      <div class="factor-row">
        <div class="factor-head"><span>${esc(label)}</span><span class="num">${Number(val).toFixed(1)}</span></div>
        <div class="factor-track"><div class="factor-fill ${cls}" style="width:${Math.min(100, Math.max(0, val))}%"></div></div>
      </div>
    `;

    const volCls = vp
      ? ["健康放量", "温和放量"].includes(vp.volume_grade)
        ? "ok"
        : ["爆量分歧", "天量滞涨"].includes(vp.volume_grade)
        ? "warn"
        : "mid"
      : "mid";

    const volumeSectionHtml = vp
      ? `
      <div class="drawer-section">
        <h3>
          量能量化诊断与盘中观察锚
          <span class="vol-pill ${volCls}">${esc(vp.volume_grade || "平量承接")}</span>
        </h3>
        <p style="margin:0 0 10px;color:var(--text-secondary);font-size:12px;">${esc(vp.volume_comment || "")}</p>
        <div class="levels-grid num">
          <div class="level-box"><label>相对昨日量比</label><strong>${Number(vp.vol_ratio_prev1d || 0).toFixed(2)}x</strong></div>
          <div class="level-box"><label>相对5日均量</label><strong>${Number(vp.vol_ratio_5d || 0).toFixed(2)}x</strong></div>
          <div class="level-box"><label>进攻量占比</label><strong class="${Number(vp.up_vol_ratio_pct || 0) >= 52 ? "up" : ""}">${Number(vp.up_vol_ratio_pct || 0).toFixed(0)}%</strong></div>
          <div class="level-box"><label>早盘30分成交</label><strong>${Number(vp.first_30m_amount_yi || 0).toFixed(2)}亿 (${Number(vp.first_30m_share_pct || 0).toFixed(0)}%)</strong></div>
          <div class="level-box"><label>昨日 / 5日均额</label><strong>${Number(vp.prev_day_amount_yi || 0).toFixed(1)} / ${Number(vp.avg_5d_amount_yi || 0).toFixed(1)}亿</strong></div>
          ${
            isMidday
              ? `<div class="level-box"><label>下午补量参考</label><strong>${Number(vp.afternoon_target_yi || 0).toFixed(2)}亿</strong></div>`
              : `<div class="level-box"><label>次日9:25竞价参考</label><strong>${Number(vp.next_auction_min_yi || 0).toFixed(2)}~${Number(vp.next_auction_max_yi || 0).toFixed(2)}亿</strong></div>`
          }
        </div>
        ${
          !isMidday
            ? `<div class="levels-grid num" style="margin-top:8px;grid-template-columns:1fr 1fr;">
                <div class="level-box"><label>次日10:00前进攻放量锚</label><strong class="up">≥ ${Number(vp.next_30m_attack_yi || 0).toFixed(2)}亿</strong></div>
                <div class="level-box"><label>次日10:00前缩量低吸锚</label><strong class="down">≤ ${Number(vp.next_30m_dip_max_yi || 0).toFixed(2)}亿</strong></div>
              </div>`
            : ""
        }
        ${vp.volume_guide ? `<div class="volume-guide-box"><strong>实盘量能标准：</strong>${esc(vp.volume_guide)}</div>` : ""}
      </div>
    `
      : "";

    const tr = c.tradeability || null;
    const notices = (tr && tr.recent_notices) || [];
    const hasSevereNotice = notices.some((n) => n.level === "severe");
    const noticesHtml = notices.length
      ? `
        <div class="notice-box ${hasSevereNotice ? "has-severe" : ""}">
          <div class="notice-box-title">近14日交易所官方披露异动 / 监管公告（东财公告源实时核验 · ${notices.length} 条）</div>
          ${notices
            .map(
              (n) => `
            <div class="notice-item">
              <span class="notice-tag ${n.level === "severe" ? "severe" : "abnormal"}">${n.level === "severe" ? "重点监管" : "异常波动"}</span>
              <span class="num flat" style="flex:0 0 auto;">${esc(n.date)}</span>
              <span>${esc(n.title)}</span>
            </div>
          `
            )
            .join("")}
        </div>
      `
      : "";
    const tradeabilitySectionHtml =
      tr && tr.checks && tr.checks.length
        ? `
      <div class="drawer-section">
        <h3>
          能否做？7维胜率与监管红线体检
          <span class="verdict-pill ${verdictPillClass(tr.verdict)}" style="margin-left:6px;">${esc(tr.verdict)} · 胜率分 ${Number(tr.win_rate_score).toFixed(0)}</span>
          <span class="reg-tag ${regTagClass(tr.regulation_risk)}">${esc(tr.regulation_risk)}</span>
        </h3>
        <p style="margin:0 0 8px;font-size:12px;color:var(--text);">${esc(tr.summary)}</p>
        <div class="levels-grid num" style="margin-bottom:8px;">
          <div class="level-box"><label>10日指数偏离 (红线+100%)</label><strong class="${Number(tr.dev_10d_pct) >= 85 ? "down" : ""}">${Number(tr.dev_10d_pct) >= 0 ? "+" : ""}${Number(tr.dev_10d_pct).toFixed(1)}% (余${Number(tr.headroom_to_100_pct).toFixed(0)}%)</strong></div>
          <div class="level-box"><label>30日指数偏离 (红线+200%)</label><strong>${Number(tr.dev_30d_pct) >= 0 ? "+" : ""}${Number(tr.dev_30d_pct).toFixed(1)}%</strong></div>
          <div class="level-box"><label>单票仓位上限</label><strong style="color:var(--amber);font-size:12px;">${esc(tr.position_cap)}</strong></div>
        </div>
        ${noticesHtml}
        <div class="checks-grid">
          ${tr.checks
            .map(
              (chk) => `
            <div class="check-item">
              <div class="check-head">
                <span class="lamp ${esc(chk.status)}"></span>
                <span>${esc(chk.label)}</span>
                <span class="num" style="margin-left:auto;color:${chk.impact >= 0 ? "var(--up)" : "var(--down)"};">${chk.impact >= 0 ? "+" : ""}${Number(chk.impact).toFixed(0)}</span>
              </div>
              <div class="check-detail">${esc(chk.detail)}</div>
            </div>
          `
            )
            .join("")}
        </div>
      </div>
    `
        : "";

    els.drawerContent.innerHTML = `
      ${tradeabilitySectionHtml}

      <div class="drawer-section">
        <h3>分时价格 vs 均价线 (VWAP)</h3>
        <div class="chart-box">
          <div class="chart-legend">
            <span>实线：分时价格 · 虚线：均价线 (${Number(tech.vwap || 0).toFixed(2)})</span>
            <span class="num">站稳率 ${Math.round((tech.above_vwap_ratio || 0) * 100)}% · 均价偏离 ${fmtSigned(tech.vwap_diff_pct)}</span>
          </div>
          ${buildSparkline(tech.intraday_points, 490, 120)}
        </div>
      </div>

      ${volumeSectionHtml}

      <div class="drawer-section">
        <h3>操作剧本与关键参考位</h3>
        <p style="margin:0 0 10px;color:var(--text);font-size:13px;">${esc(c.action_plan)}</p>
        ${c.unbuyable_reason ? `<p style="margin:0 0 10px;color:#fbbf24;font-size:12px;">不可买说明：${esc(c.unbuyable_reason)}</p>` : ""}
        <div class="levels-grid num">
          <div class="level-box"><label>分时均价 VWAP</label><strong>${Number(kl.support_vwap || 0).toFixed(2)}</strong></div>
          <div class="level-box"><label>5日均线 MA5</label><strong>${Number(kl.support_ma5 || 0).toFixed(2)}</strong></div>
          <div class="level-box"><label>10日均线 MA10</label><strong>${Number(kl.support_ma10 || 0).toFixed(2)}</strong></div>
          <div class="level-box"><label>压力参考位</label><strong>${Number(kl.resistance_high || 0).toFixed(2)}</strong></div>
          <div class="level-box"><label>止损参考线</label><strong class="down">${Number(kl.stop_loss_ref || 0).toFixed(2)}</strong></div>
          <div class="level-box"><label>5日乖离率</label><strong>${fmtSigned(tech.bias_ma5_pct, 1)}</strong></div>
        </div>
      </div>

      <div class="drawer-section">
        <h3>双轨龙头评分拆解（综合 ${Number(sc.composite_score).toFixed(1)} · 题材共振 ${Number(sc.theme_resonance_score).toFixed(1)} · 风险扣分 -${Number(sc.risk_penalty).toFixed(1)}）</h3>
        <div class="bar-grid">
          <div>
            <div class="score-group-title"><span>人气龙轨道</span><span class="num" style="color:var(--amber);">${Number(sc.popularity_score).toFixed(1)}</span></div>
            ${factorBar("东财人气排名", sc.popularity_rank_part)}
            ${factorBar("资金容量流动性", sc.popularity_liquidity_part)}
            ${factorBar("连板与涨停基因", sc.popularity_gene_part)}
            ${factorBar("换手健康度", sc.popularity_turnover_part)}
          </div>
          <div>
            <div class="score-group-title"><span>领涨龙轨道</span><span class="num" style="color:var(--cyan);">${Number(sc.rally_score).toFixed(1)}</span></div>
            ${factorBar("涨幅与相对强度", sc.rally_strength_part, "rally")}
            ${factorBar("分时均线结构", sc.rally_intraday_part, "rally")}
            ${factorBar("先锋与封板质量", sc.rally_pioneer_part, "rally")}
            ${factorBar("趋势与放量新高", sc.rally_trend_part, "rally")}
          </div>
        </div>
      </div>

      <div class="drawer-section">
        <h3>科技主线与 F10 核心概念</h3>
        <div class="concept-chips">
          ${(c.matched_concepts || []).map((x) => `<span class="concept-chip">${esc(x)}</span>`).join("")}
        </div>
        ${c.core_logic ? `<p style="margin:0;font-size:12px;color:var(--text-secondary);">${esc(c.core_logic)}</p>` : ""}
      </div>

      <div class="drawer-section">
        <h3>入选归因与风险提示</h3>
        <ul class="bullet-list">
          ${(c.reasons || []).map((r) => `<li>${esc(r)}</li>`).join("") || "<li>符合主线与双轨量化标准</li>"}
          ${(c.risk_flags || []).map((r) => `<li class="risk">风控提醒：${esc(r)}</li>`).join("")}
        </ul>
        <div style="margin-top:12px;">
          <button id="btn-drawer-add-watch" class="btn-ghost accent" type="button">+ 加入盘中实时盯盘</button>
        </div>
      </div>
    `;

    const addBtn = document.getElementById("btn-drawer-add-watch");
    if (addBtn && state.report) {
      addBtn.addEventListener("click", async () => {
        addBtn.disabled = true;
        addBtn.textContent = "加入中...";
        try {
          const r = await fetch("/api/monitor/add-from-report", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ report_id: state.report.report_id, code: c.code }),
          });
          if (!r.ok) throw new Error(await r.text());
          const d = await r.json();
          addBtn.textContent = `已加入盯盘（当前 ${d.total} 只）`;
          if (typeof window.__refreshWatchBadge === "function") window.__refreshWatchBadge(d.total);
        } catch (err) {
          addBtn.textContent = "加入失败";
          addBtn.disabled = false;
        }
      });
    }

    els.drawerBackdrop.classList.remove("hidden");
    els.detailDrawer.classList.add("open");
    els.detailDrawer.setAttribute("aria-hidden", "false");
  }

  function closeDrawer() {
    els.drawerBackdrop.classList.add("hidden");
    els.detailDrawer.classList.remove("open");
    els.detailDrawer.setAttribute("aria-hidden", "true");
  }

  function applyReport(report) {
    state.report = report;
    state.session = report.session;
    syncSessionButtons();
    window.__activeStockReportId = report.report_id;

    els.cntBuyable.textContent = (report.buyable_picks || []).length;
    els.cntPopularity.textContent = (report.popularity_leaders || []).length;
    els.cntRally.textContent = (report.rally_leaders || []).length;
    els.cntBenchmarks.textContent = (report.benchmarks || []).length;
    els.cntLadder.textContent = (report.ladder || []).length;

    els.btnExportMd.disabled = false;
    els.btnExportHtml.disabled = false;
    const sendBtn = document.getElementById("btn-send-to-monitor");
    if (sendBtn) sendBtn.disabled = false;

    renderIndices(report.indices);
    renderSentiment(report);
    renderThemes(report.themes);
    renderNotes(report.summary_notes);
    populateStrategyFilter(report);
    renderWorkspace();
  }

  function syncSessionButtons() {
    els.btnMidday.classList.toggle("active", state.session === "midday");
    els.btnClose.classList.toggle("active", state.session === "close");
  }

  function switchTab(tab) {
    state.activeTab = tab;
    document.querySelectorAll(".tab-btn").forEach((b) => {
      b.classList.toggle("active", b.getAttribute("data-tab") === tab);
    });
    renderWorkspace();
  }

  async function runScan() {
    if (state.loading) return;
    state.loading = true;
    els.btnScan.disabled = true;
    els.btnScan.querySelector(".btn-label").textContent = "扫描中...";
    const src = els.selectSource.value;
    setStatus(
      src === "live"
        ? "正在并行采集东财五池 / 人气榜 / 官方交易所异动监管公告 / F10概念 / 腾讯+新浪双源分时日K与大盘基准指数，请稍候约 5-10 秒..."
        : "正在运行离线模拟科技主线扫描..."
    );

    try {
      const resp = await fetch("/api/scan", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          session: state.session,
          source: src,
          allow_main_board: els.chkMain.checked,
          allow_chinext: els.chkChinext.checked,
          allow_star_market: els.chkStar.checked,
          allow_bse: false,
          export_files: true,
        }),
      });
      if (!resp.ok) {
        const err = await resp.text();
        throw new Error(err || `HTTP ${resp.status}`);
      }
      const data = await resp.json();
      applyReport(data.report);
      const st = data.report.stats || {};
      setStatus(
        `扫描完成（${data.report.trade_date} ${data.report.session_label}）：召回 ${st.recalled_total || 0} 只 → 科技主线匹配 ${st.tech_matched_total || 0} 只 → 深度分时/日K建模 ${st.deep_analyzed_total || 0} 只 → 精选可买 ${data.report.buyable_picks.length} 只。`
      );
    } catch (err) {
      setStatus(`扫描失败：${err.message}`, true);
    } finally {
      state.loading = false;
      els.btnScan.disabled = false;
      els.btnScan.querySelector(".btn-label").textContent = "立即扫描";
    }
  }

  // Wire events
  els.btnMidday.addEventListener("click", () => {
    state.session = "midday";
    syncSessionButtons();
  });
  els.btnClose.addEventListener("click", () => {
    state.session = "close";
    syncSessionButtons();
  });
  els.btnScan.addEventListener("click", runScan);
  els.btnClearTheme.addEventListener("click", () => {
    state.selectedThemeId = null;
    if (state.report) renderThemes(state.report.themes);
    renderWorkspace();
  });

  document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => switchTab(btn.getAttribute("data-tab")));
  });

  els.searchInput.addEventListener("input", (e) => {
    state.searchQuery = e.target.value;
    renderWorkspace();
  });
  els.verdictFilter?.addEventListener("change", (e) => {
    state.verdictFilter = e.target.value;
    renderWorkspace();
  });
  els.strategyFilter.addEventListener("change", (e) => {
    state.strategyFilter = e.target.value;
    renderWorkspace();
  });
  els.sortSelect.addEventListener("change", (e) => {
    state.sortBy = e.target.value;
    renderWorkspace();
  });

  els.btnCloseDrawer.addEventListener("click", closeDrawer);
  els.drawerBackdrop.addEventListener("click", closeDrawer);
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") closeDrawer();
  });

  els.btnExportMd.addEventListener("click", () => {
    if (!state.report) return;
    window.open(`/api/reports/${encodeURIComponent(state.report.report_id)}/markdown`, "_blank");
  });
  els.btnExportHtml.addEventListener("click", () => {
    if (!state.report) return;
    window.open(`/api/reports/${encodeURIComponent(state.report.report_id)}/html`, "_blank");
  });

  // Auto-load latest saved report on startup if available
  (async function bootstrap() {
    try {
      const res = await fetch("/api/reports/latest");
      const data = await res.json();
      if (data.report) {
        applyReport(data.report);
      }
    } catch {
      // Ignore startup fetch error
    }
  })();
})();
