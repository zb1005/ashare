(() => {
  const etfState = {
    mode: "stock",
    activeTab: "all", // "all" | "watchlist" | "right" | "left" | "profit" | "history"
    category: "all",
    searchQuery: "",
    sortBy: "winrate",
    report: null,
    history: [],
    watchlistCodes: new Set(),
    watchlistMap: new Map(), // code -> EtfCandidate
    loading: false,
    aiMacroLoading: false,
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
    etfMacroSection: document.getElementById("etf-macro-section"),
    etfMacroMeta: document.getElementById("etf-macro-meta"),
    etfMacroBody: document.getElementById("etf-macro-body"),
    btnRunEtfAiMacro: document.getElementById("btn-run-etf-ai-macro"),
    btnEtfMacroConfig: document.getElementById("btn-etf-macro-config"),
    btnEtfAiSettings: document.getElementById("btn-etf-ai-settings"),
    etfFocusSection: document.getElementById("etf-focus-section"),
    etfFocusMeta: document.getElementById("etf-focus-meta"),
    etfFocusGrid: document.getElementById("etf-focus-grid"),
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

  function isExitOrStopAlert(c) {
    const p = c.plan || {};
    return p.signal_side === "逢高止盈" || p.action_verb === "立即清仓" || p.action_verb === "严禁追溢";
  }

  function verbPillClass(verb) {
    if (verb === "右侧低吸" || verb === "突破首仓") return "buy-right";
    if (verb === "左侧试错") return "buy-left";
    if (verb === "先卖一半") return "sell-half";
    if (verb === "立即清仓") return "sell-clear";
    if (verb === "严禁追溢") return "veto-prem";
    return "hold";
  }

  function tierBadgeMeta(tier) {
    if (tier === "S级波段焦点") return { card: "tier-s", cls: "s" };
    if (tier === "A级优选波段") return { card: "tier-a", cls: "a" };
    if (tier === "B级轻仓试错") return { card: "", cls: "b" };
    if (tier === "破位止损" || tier === "逢高减仓") return { card: "", cls: "avoid" };
    return { card: "", cls: "b" };
  }

  function renderPremiumBadge(m) {
    const prem = Number(m?.premium_pct || 0);
    const hasIopv = Number(m?.iopv || 0) > 0 || Math.abs(prem) > 0.001;
    if (!hasIopv) return "";
    if (prem >= 3.0) {
      return `<span class="etf-micro-pill prem-danger" title="场内价格显著高于实时参考净值 IOPV=${Number(m.iopv || 0).toFixed(4)}，严禁高位追溢">🚨 溢价 ${fmtSigned(prem, 2)}</span>`;
    }
    if (prem >= 1.5) {
      return `<span class="etf-micro-pill prem-warn" title="场内溢价偏高（IOPV=${Number(m.iopv || 0).toFixed(4)}），压缩安全垫">⚠️ 溢价 ${fmtSigned(prem, 2)}</span>`;
    }
    if (prem <= -0.45) {
      return `<span class="etf-micro-pill prem-disc" title="场内折价自带净值回归安全垫（IOPV=${Number(m.iopv || 0).toFixed(4)}）">折价 ${fmtSigned(prem, 2)}</span>`;
    }
    return `<span class="etf-micro-pill prem-ok" title="IOPV=${Number(m.iopv || 0).toFixed(4)}，折溢价正常">溢 ${fmtSigned(prem, 2)}</span>`;
  }

  function renderShareFlowBadge(m) {
    const lbl = m?.share_flow_label || "";
    const flow = Number(m?.share_flow_5d_yi || 0);
    if (!lbl) return '<span class="etf-micro-pill flow-flat" title="今日实时份额已建档，次日起追踪5日申赎净流">份额建档</span>';
    if (lbl === "机构大举申购" || lbl === "温和净申购") {
      return `<span class="etf-micro-pill flow-in" title="近5日份额变动 ${fmtSigned(m.share_chg_5d_pct, 1)}">${esc(lbl)} ${fmtSigned(flow, 1, "亿")}</span>`;
    }
    if (lbl === "资金大举赎回" || lbl === "温和净赎回") {
      return `<span class="etf-micro-pill flow-out" title="近5日份额变动 ${fmtSigned(m.share_chg_5d_pct, 1)}">${esc(lbl)} ${fmtSigned(flow, 1, "亿")}</span>`;
    }
    return `<span class="etf-micro-pill flow-flat">5日平稳 ${fmtSigned(flow, 1, "亿")}</span>`;
  }

  function renderWeeklyBadge(weekly) {
    const w = weekly || "周线震荡";
    if (w === "周线多头共振") return `<span class="etf-micro-pill week-bull">${esc(w)}</span>`;
    if (w === "周线筑底拐头") return `<span class="etf-micro-pill week-turn">${esc(w)}</span>`;
    if (w === "周线空头压制") return `<span class="etf-micro-pill week-bear">${esc(w)}</span>`;
    return `<span class="etf-micro-pill week-flat">${esc(w)}</span>`;
  }

  function renderReversalBadge(tag) {
    if (!tag) return "";
    if (tag.startsWith("🚨") || tag.startsWith("⚠️")) {
      return `<span class="etf-micro-pill prem-danger">${esc(tag)}</span>`;
    }
    if (tag.startsWith("🔥")) {
      return `<span class="etf-micro-pill flow-in" style="font-weight:700;">${esc(tag)}</span>`;
    }
    return `<span class="etf-micro-pill week-turn" style="font-weight:700;">${esc(tag)}</span>`;
  }

  function renderLogicGradeBadge(c) {
    const lg = c?.logic_grade || "";
    if (!lg) return "";
    let cls = "cat";
    if (lg === "硬核主线逻辑") cls = "core";
    else if (lg === "防御对冲逻辑") cls = "def";
    else if (lg.includes("缺逻辑")) cls = "weak";
    else if (lg.includes("承压") || lg.includes("警示")) cls = "risk";
    const tip = [c.logic_thesis, c.logic_falsification ? `证伪红线：${c.logic_falsification}` : ""].filter(Boolean).join(" | ");
    return `<span class="logic-pill ${cls}" title="${esc(tip)}">🧠 ${esc(lg)}</span>`;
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

  async function sendEtfToMonitor(code, btnEl) {
    if (!code) return;
    const origText = btnEl ? btnEl.textContent : "";
    if (btnEl) {
      btnEl.disabled = true;
      btnEl.textContent = "送入中...";
    }
    try {
      const src = els.etfSource ? els.etfSource.value : "live";
      const resp = await fetch("/api/monitor/add-etf", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          code,
          report_id: etfState.report?.report_id || null,
          source: src,
        }),
      });
      if (!resp.ok) {
        let msg = await resp.text();
        try {
          const parsed = JSON.parse(msg);
          if (parsed.detail) msg = parsed.detail;
        } catch {}
        throw new Error(msg || `HTTP ${resp.status}`);
      }
      const d = await resp.json();
      if (btnEl) {
        btnEl.textContent = `✓ 已入盯盘 (${d.total})`;
      }
      if (typeof window.__refreshWatchBadge === "function") {
        window.__refreshWatchBadge(d.total);
      }
      setStatus(`已将 ${d.item?.name || code}(${code}) 送入「盘中实时盯盘」（已自动锁定防覆盖，现共 ${d.total} 只标的）。`);
    } catch (err) {
      if (btnEl) {
        btnEl.disabled = false;
        btnEl.textContent = origText || "+ 送入盘中盯盘";
      }
      setStatus(`送入盘中盯盘失败：${err.message}`, true);
    }
  }

  async function sendEtfToEtfT(code, btnEl) {
    if (!code) return;
    const origText = btnEl ? btnEl.textContent : "";
    if (btnEl) {
      btnEl.disabled = true;
      btnEl.textContent = "加入做T中...";
    }
    try {
      const src = els.etfSource ? els.etfSource.value : "live";
      const resp = await fetch("/api/etf-t/watchlist", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ code, source: src }),
      });
      if (!resp.ok) {
        let msg = await resp.text();
        try {
          const parsed = JSON.parse(msg);
          if (parsed.detail) msg = parsed.detail;
        } catch {}
        throw new Error(msg || `HTTP ${resp.status}`);
      }
      const d = await resp.json();
      if (btnEl) {
        btnEl.textContent = `✓ 已入做T (${d.total})`;
      }
      if (typeof window.__refreshEtftBadge === "function") {
        window.__refreshEtftBadge(d.total);
      }
      const item = (d.added || [])[0];
      const tTag = item?.t0_eligible ? "T+0回转" : "T+1需底仓";
      setStatus(`已将 ${item?.name || code}(${code} · ${tTag}) 加入「ETF 做T跟踪」，切换至顶部「ETF 做T跟踪」即可实时盯T提醒。`);
    } catch (err) {
      if (btnEl) {
        btnEl.disabled = false;
        btnEl.textContent = origText || "⚡ 送入做T";
      }
      setStatus(`加入 ETF 做T 失败：${err.message}`, true);
    }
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
    const breadth = Number(report.breadth_above_ma20_pct ?? st.breadth_above_ma20_pct ?? 50);
    const regime = report.market_regime || "结构轮动精选";
    const regimeCls = breadth >= 62 ? "good" : breadth >= 36 ? "warn" : "danger";
    const exitCnt = st.exit_alert_count ?? (report.all_etfs || []).filter(isExitOrStopAlert).length;
    const highPremCnt = st.high_premium_count ?? (report.all_etfs || []).filter((c) => Number(c.metrics?.premium_pct || 0) >= 3.0).length;

    const univTxt = st.universe_etfs_scanned ? `扫描全市场 ${st.universe_etfs_scanned} 只 ETF · ` : "";
    const dynTxt = st.dynamic_radar_count ? `（含 ${st.dynamic_radar_count} 只黑马）` : "";
    els.etfMetaStamp.textContent = `${report.trade_date} · ${univTxt}共 ${report.total_sectors} 板块${dynTxt} · ${report.data_source}`;
    els.etfSummaryBody.innerHTML = `
      <div class="env-badges-strip" style="margin-bottom:8px;">
        <span class="env-badge ${regimeCls}">波段定调：<b>${esc(regime)}</b></span>
        <span class="env-badge ${regimeCls}">全市场站上MA20广度：<b class="num">${breadth.toFixed(0)}%</b></span>
        ${report.national_team_hint ? `<span class="env-badge good"><b>${esc(report.national_team_hint)}</b></span>` : ""}
      </div>
      <div class="etf-kpis kpis-6">
        <div class="kpi-cell"><label>右侧买点</label><strong class="num up">${st.right_buy_count ?? 0}</strong></div>
        <div class="kpi-cell"><label>左侧低吸</label><strong class="num" style="color:var(--cyan);">${st.left_buy_count ?? 0}</strong></div>
        <div class="kpi-cell"><label>卖出/止损</label><strong class="num" style="color:var(--amber);">${exitCnt}</strong></div>
        <div class="kpi-cell"><label>高溢价雷</label><strong class="num ${highPremCnt > 0 ? "up" : "flat"}">${highPremCnt}</strong></div>
        <div class="kpi-cell"><label>MA20广度</label><strong class="num ${breadth >= 50 ? "up" : "down"}">${breadth.toFixed(0)}%</strong></div>
        <div class="kpi-cell"><label>沪深300 20日</label><strong class="num ${pctClass(st.hs300_ret_20d)}">${fmtSigned(st.hs300_ret_20d, 1)}</strong></div>
      </div>
      <p class="position-advice">
        <strong>总仓位与风控铁律：</strong>${esc(
          report.position_advice ||
            "每板块严选规模第1龙头；IOPV 溢价 ≥ 3% 一票否决严禁追溢；周线空头压制仅限 B 级轻仓试错；破位 MA20 果断止损。"
        )}
      </p>
    `;
  }

  function renderEtfMacroPanel(report) {
    if (!els.etfMacroSection || !els.etfMacroBody) return;
    const mr = report.macro_regime || {};
    const mb = report.macro_brief || null;
    if (!mr.risk_appetite_label && !mb) {
      els.etfMacroSection.classList.add("hidden");
      return;
    }
    els.etfMacroSection.classList.remove("hidden");

    const raScore = Number(mr.risk_appetite_score ?? 50);
    const raCls = raScore >= 65 ? "up" : raScore < 42 ? "down" : "";
    const isLlm = mb?.mode === "llm";
    if (els.etfMacroMeta) {
      els.etfMacroMeta.textContent = mb
        ? `${isLlm ? "✨ AI 大模型深度研判" : "⚡ 跨资产量化主线引擎"} · ${mb.model_name || ""} · ${mb.generated_at || ""}`
        : "融合股债跷跷板(30年国债)、成长/红利风格剪刀差与外盘风偏";
    }
    if (els.btnRunEtfAiMacro) {
      els.btnRunEtfAiMacro.textContent = isLlm ? "🔄 刷新 AI 宏观研判" : "🧠 AI 宏观主逻辑研判";
    }

    const sustCls = (s) => (s === "中期主升逻辑" ? "mid" : s === "阶段政策催化" ? "cat" : "short");
    const narrativesHtml = (mb?.main_narratives || [])
      .map(
        (n) => `
      <div class="macro-narrative-card">
        <div class="macro-narrative-head">
          <span class="macro-narrative-title">${esc(n.title)}</span>
          <span class="macro-sust-pill ${sustCls(n.sustainability)}">${esc(n.sustainability || "阶段催化")}</span>
        </div>
        <div style="font-size:12px;color:var(--text-secondary);line-height:1.45;margin-bottom:6px;">${esc(n.driver)}</div>
        ${
          (n.beneficiary_sectors || []).length
            ? `<div style="display:flex;flex-wrap:wrap;gap:4px;">${n.beneficiary_sectors
                .map((s) => `<span class="scale-badge" style="margin:0;">${esc(s)}</span>`)
                .join("")}</div>`
            : ""
        }
      </div>
    `
      )
      .join("");

    const risksHtml = (mb?.macro_risks || [])
      .map((r) => `<div style="font-size:12px;color:#fcd34d;">⚠️ ${esc(r)}</div>`)
      .join("");

    const newsHtml = (mb?.news_headlines || [])
      .slice(0, 6)
      .map(
        (n) =>
          `<span class="macro-news-chip" title="${esc(n.summary || n.title)}">[${esc(n.category || "快讯")}] ${esc(n.title)}</span>`
      )
      .join("");

    els.etfMacroBody.innerHTML = `
      <div class="macro-gauge-strip num">
        <div class="kpi-cell">
          <label>全市场风险偏好</label>
          <strong class="${raCls}">${raScore.toFixed(0)}<span style="font-size:11px;font-weight:500;"> / ${esc(mr.risk_appetite_label || "结构均衡")}</span></strong>
        </div>
        <div class="kpi-cell">
          <label>当前主导风格</label>
          <strong style="font-size:13px;color:var(--cyan);">${esc(mr.dominant_style || "均衡轮动")}</strong>
        </div>
        <div class="kpi-cell">
          <label>股债跷跷板(30年国债5日)</label>
          <strong class="${Number(mr.bond_30y_ret_5d || 0) >= 0.45 ? "down" : "up"}" style="font-size:12px;">${fmtSigned(mr.bond_30y_ret_5d || 0, 2)} · ${esc((mr.equity_bond_signal || "中性").split("(")[0])}</strong>
        </div>
        <div class="kpi-cell">
          <label>成长 vs 红利 (20日/5日)</label>
          <strong class="${pctClass(mr.growth_vs_value_20d)}" style="font-size:12px;">${fmtSigned(mr.growth_vs_value_20d || 0, 1)} / ${fmtSigned(mr.growth_vs_value_5d || 0, 1)}</strong>
        </div>
        <div class="kpi-cell">
          <label>中小盘 vs 大盘 (20日)</label>
          <strong class="${pctClass(mr.small_vs_large_20d)}">${fmtSigned(mr.small_vs_large_20d || 0, 1)}</strong>
        </div>
        <div class="kpi-cell">
          <label>黄金 / 恒科 / 纳指 (20日)</label>
          <strong style="font-size:11px;">${fmtSigned(mr.gold_ret_20d || 0, 1)} / ${fmtSigned(mr.hstech_ret_20d || 0, 1)} / ${fmtSigned(mr.nasdaq_ret_20d || 0, 1)}</strong>
        </div>
      </div>

      ${mb?.warning_note ? `<div style="font-size:12px;color:#fcd34d;margin-bottom:8px;">${esc(mb.warning_note)}</div>` : ""}
      ${mb?.risk_appetite_verdict ? `<p style="margin:0 0 10px;font-size:13px;color:var(--text);line-height:1.5;"><strong>宏观定调：</strong>${esc(mb.risk_appetite_verdict)}</p>` : ""}

      ${narrativesHtml ? `<div class="macro-narratives-grid">${narrativesHtml}</div>` : ""}

      <div class="volume-guide-box" style="margin-top:0;">
        <strong>波段配置策略：</strong>${esc(mb?.allocation_strategy || mr.allocation_hint || report.position_advice || "")}
        ${risksHtml ? `<div style="margin-top:6px;display:flex;flex-direction:column;gap:2px;">${risksHtml}</div>` : ""}
      </div>
      ${newsHtml ? `<div class="macro-news-strip"><span class="meta-stamp" style="align-self:center;">实时要闻锚：</span>${newsHtml}</div>` : ""}
    `;
  }

  function renderEtfFocusCards(report) {
    if (!els.etfFocusSection || !els.etfFocusGrid) return;
    const picks = report.focus_picks || [];
    if (!picks.length) {
      els.etfFocusSection.classList.add("hidden");
      return;
    }
    const st = report.stats || {};
    if (els.etfFocusMeta) {
      els.etfFocusMeta.textContent = `跨大类分散精选 · S级焦点 ${st.focus_s_count ?? 0} 只 · A级优选 ${st.focus_a_count ?? 0} 只 · 优先执行`;
    }
    els.etfFocusSection.classList.remove("hidden");

    els.etfFocusGrid.innerHTML = picks
      .map((c) => {
        const m = c.metrics || {};
        const p = c.plan || {};
        const tm = tierBadgeMeta(p.priority_tier);
        return `
        <article class="focus-card ${tm.card}">
          <div class="focus-card-head">
            <div>
              <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;">
                <span class="tier-badge ${tm.cls}">${esc(p.priority_tier || "A级优选波段")}</span>
                <span class="etf-verb-pill ${verbPillClass(p.action_verb)}">${esc(p.action_verb || "右侧低吸")}</span>
                <span class="pill ${signalPillClass(p.signal_side)}" style="font-size:10px;padding:1px 6px;">${esc(p.signal_label)}</span>
                ${renderLogicGradeBadge(c)}
              </div>
              <div style="font-weight:700;font-size:15px;margin-top:5px;">
                ${esc(c.sector_name)} · ${esc(c.name)}
                <span class="num flat" style="font-size:11px;font-weight:500;">${esc(c.code)}</span>
              </div>
              <div class="etf-tag-row">
                <span class="scale-badge" style="margin-left:0;">${esc(c.risk_style || c.category)}</span>
                ${renderWeeklyBadge(m.weekly_trend)}
                ${renderPremiumBadge(m)}
                ${renderShareFlowBadge(m)}
                ${renderReversalBadge(m.reversal_tag)}
              </div>
            </div>
            <div style="text-align:right;" class="num">
              <div class="${pctClass(c.pct_chg)}" style="font-size:16px;font-weight:800;">${Number(c.price).toFixed(3)}</div>
              <div class="${pctClass(c.pct_chg)}" style="font-size:12px;">${fmtSigned(c.pct_chg)}</div>
              <div class="flat" style="font-size:11px;">合规 ${Number(p.win_rate_score ?? 65).toFixed(0)}</div>
            </div>
          </div>

          ${c.logic_thesis ? `<div style="font-size:12px;color:#cbd5e1;background:rgba(20,184,166,0.08);border:1px solid rgba(20,184,166,0.2);border-radius:6px;padding:6px 8px;margin-bottom:8px;"><strong>波段逻辑：</strong>${esc(c.logic_thesis)}</div>` : ""}

          <div class="focus-price-strip num">
            <div><label>参考买点区间</label><strong class="up">${Number(p.buy_zone_low).toFixed(3)}~${Number(p.buy_zone_high).toFixed(3)}</strong></div>
            <div><label>第一止盈 (1:${Number(p.risk_reward_ratio).toFixed(1)})</label><strong class="up">${Number(p.take_profit_1).toFixed(3)}</strong></div>
            <div><label>波段硬止损</label><strong class="down">${Number(p.stop_loss_price).toFixed(3)}</strong></div>
          </div>

          <div class="branch-list">
            ${p.strong_branch ? `<div class="branch-row strong"><span class="branch-tag">强势</span><span>${esc(p.strong_branch)}</span></div>` : ""}
            ${p.dip_branch ? `<div class="branch-row normal"><span class="branch-tag">回踩</span><span>${esc(p.dip_branch)}</span></div>` : ""}
            ${p.exit_branch ? `<div class="branch-row abort"><span class="branch-tag">红线</span><span>${esc(p.exit_branch)}</span></div>` : ""}
          </div>

          ${p.sell_guidance ? `<div class="sell-hint-banner">${esc(p.sell_guidance)}</div>` : ""}

          <div class="focus-card-actions">
            <button class="btn-ghost btn-focus-etf-detail" data-code="${esc(c.code)}" type="button">8维体检 &amp; AI逻辑</button>
            <button class="btn-ghost btn-focus-etf-t" data-code="${esc(c.code)}" type="button" style="border-color:rgba(56,189,248,0.45);color:#7dd3fc;">⚡ 送入做T</button>
            <button class="btn-ghost accent btn-focus-etf-monitor" data-code="${esc(c.code)}" type="button">+ 送入盘中盯盘</button>
          </div>
        </article>
      `;
      })
      .join("");

    const map = new Map(picks.map((c) => [c.code, c]));
    els.etfFocusGrid.querySelectorAll(".btn-focus-etf-detail").forEach((btn) => {
      btn.addEventListener("click", () => {
        const cand = map.get(btn.getAttribute("data-code"));
        if (cand) openEtfDrawer(cand);
      });
    });
    els.etfFocusGrid.querySelectorAll(".btn-focus-etf-t").forEach((btn) => {
      btn.addEventListener("click", () => {
        sendEtfToEtfT(btn.getAttribute("data-code"), btn);
      });
    });
    els.etfFocusGrid.querySelectorAll(".btn-focus-etf-monitor").forEach((btn) => {
      btn.addEventListener("click", () => {
        sendEtfToMonitor(btn.getAttribute("data-code"), btn);
      });
    });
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
            <span><strong>${esc(r.sector_name)}</strong> <span class="num flat">${esc(r.code)}</span>${r.action_verb ? ` <span class="etf-verb-pill ${verbPillClass(r.action_verb)}" style="font-size:10px;padding:0 4px;">${esc(r.action_verb)}</span>` : ""}</span>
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
            <span><strong>${esc(r.sector_name)}</strong> <span class="num flat">${esc(r.code)}</span>${r.action_verb ? ` <span class="etf-verb-pill ${verbPillClass(r.action_verb)}" style="font-size:10px;padding:0 4px;">${esc(r.action_verb)}</span>` : ""}</span>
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
        list = list.filter(isExitOrStopAlert);
      }
    }

    if (etfState.category !== "all") {
      list = list.filter((c) => c.category === etfState.category);
    }

    if (etfState.searchQuery.trim()) {
      const q = etfState.searchQuery.trim().toLowerCase();
      list = list.filter((c) =>
        `${c.sector_name} ${c.category} ${c.name} ${c.code} ${c.tracking_index} ${c.plan?.action_verb || ""}`.toLowerCase().includes(q)
      );
    }

    const tierRank = { S级波段焦点: 5, A级优选波段: 4, B级轻仓试错: 3, 持有观望: 2, 逢高减仓: 1, 破位止损: 0 };
    const sorted = [...list];
    if (etfState.sortBy === "winrate") {
      sorted.sort((a, b) => {
        if (etfState.activeTab === "profit") {
          const ua = a.plan.action_verb === "立即清仓" ? 3 : a.plan.action_verb === "严禁追溢" ? 2 : 1;
          const ub = b.plan.action_verb === "立即清仓" ? 3 : b.plan.action_verb === "严禁追溢" ? 2 : 1;
          if (ub !== ua) return ub - ua;
        }
        const ta = tierRank[a.plan?.priority_tier] ?? 2;
        const tb = tierRank[b.plan?.priority_tier] ?? 2;
        if (tb !== ta) return tb - ta;
        const sa = (a.plan?.win_rate_score ?? 60) * 0.55 + (a.score?.swing_score ?? 50) * 0.45;
        const sb = (b.plan?.win_rate_score ?? 60) * 0.55 + (b.score?.swing_score ?? 50) * 0.45;
        return sb - sa;
      });
    } else if (etfState.sortBy === "flow") {
      sorted.sort((a, b) => Number(b.metrics?.share_flow_5d_yi || 0) - Number(a.metrics?.share_flow_5d_yi || 0));
    } else if (etfState.sortBy === "scale") {
      sorted.sort((a, b) => b.scale_yi - a.scale_yi);
    } else if (etfState.sortBy === "ret20") {
      sorted.sort((a, b) => b.metrics.ret_20d_pct - a.metrics.ret_20d_pct);
    } else if (etfState.sortBy === "pct") {
      sorted.sort((a, b) => b.pct_chg - a.pct_chg);
    } else if (etfState.sortBy === "rsi_asc") {
      sorted.sort((a, b) => a.metrics.rsi14 - b.metrics.rsi14);
    } else if (etfState.sortBy === "premium") {
      sorted.sort((a, b) => Number(b.metrics?.premium_pct || 0) - Number(a.metrics?.premium_pct || 0));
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
        const m = c.metrics || {};
        const p = c.plan || {};
        const starred = etfState.watchlistCodes.has(c.code);
        const badgeTxt = c.is_custom_only
          ? "自选"
          : c.is_dynamic_discovery
          ? `🔍 黑马第1/${c.peer_count}只`
          : `第1/${c.peer_count}只`;
        const tm = tierBadgeMeta(p.priority_tier);
        return `
        <tr data-etf-code="${esc(c.code)}">
          <td style="width:34px;text-align:center;">
            <button class="star-btn ${starred ? "active" : ""}" data-star-code="${esc(c.code)}" type="button" title="${starred ? "移出自选" : "加入自选"}">${starred ? "★" : "☆"}</button>
          </td>
          <td>
            <div style="font-weight:700;">${esc(c.sector_name)}</div>
            <div class="stock-cell-sub">${esc(c.category)}${c.risk_style ? ` · ${esc(c.risk_style)}` : ""}</div>
          </td>
          <td>
            <div class="stock-cell-name">
              <span>${esc(c.name)}</span>
              <span class="num flat" style="font-size:11px;">${esc(c.code)}</span>
            </div>
            <div class="etf-tag-row num">
              <span style="font-size:11px;color:var(--muted);">规模 ${Number(c.scale_yi).toFixed(0)}亿</span>
              <span class="scale-badge" style="margin-left:0;">${badgeTxt}</span>
              ${renderPremiumBadge(m)}
            </div>
          </td>
          <td>
            <div style="display:flex;align-items:center;gap:4px;flex-wrap:wrap;">
              <span class="etf-verb-pill ${verbPillClass(p.action_verb)}">${esc(p.action_verb || "观望等待")}</span>
              <span class="pill ${signalPillClass(p.signal_side)}" style="font-size:11px;padding:1px 6px;">${esc(p.signal_label)}</span>
              ${renderLogicGradeBadge(c)}
            </div>
            <div class="etf-tag-row">
              <span class="tier-badge ${tm.cls}" style="font-size:9px;padding:1px 5px;">${esc(p.priority_tier || "持有观望")}</span>
              ${renderWeeklyBadge(m.weekly_trend)}
              ${renderReversalBadge(m.reversal_tag)}
            </div>
          </td>
          <td class="num">
            <div class="${pctClass(c.pct_chg)}" style="font-weight:700;">${Number(c.price).toFixed(3)}</div>
            <div class="${pctClass(c.pct_chg)}" style="font-size:12px;">${fmtSigned(c.pct_chg)}</div>
          </td>
          <td class="spark-cell">${buildDailyChart(m.daily_series, 96, 28, false)}</td>
          <td class="num">
            <div>${renderShareFlowBadge(m)}</div>
            <div class="stock-cell-sub ${pctClass(m.ret_20d_pct)}">20日 ${fmtSigned(m.ret_20d_pct, 1)} · 5日 ${fmtSigned(m.ret_5d_pct, 1)}</div>
          </td>
          <td class="num">
            <div>位 ${Number(m.pos_60d_pct).toFixed(0)}% · RSI ${Number(m.rsi14).toFixed(0)}</div>
            <div class="pos-bar-wrap"><div class="pos-bar-fill" style="width:${Math.min(100, Math.max(0, m.pos_60d_pct))}%"></div></div>
          </td>
          <td class="num">
            <div>${Number(p.buy_zone_low).toFixed(3)}~${Number(p.buy_zone_high).toFixed(3)}</div>
            <div class="stock-cell-sub down">止损 ${Number(p.stop_loss_price).toFixed(3)}</div>
          </td>
          <td class="num">
            <div class="up">${Number(p.take_profit_1).toFixed(3)}</div>
            <div class="stock-cell-sub">盈亏比 1:${Number(p.risk_reward_ratio).toFixed(1)}</div>
          </td>
          <td class="num">
            <div class="score-cell">
              <span class="score-main">${Number(p.win_rate_score ?? 65).toFixed(0)}<span style="font-size:10px;font-weight:500;color:var(--muted);"> 合规</span></span>
              <span class="score-sub">波段 ${Number(c.score.swing_score).toFixed(1)} · <span class="vol-pill ${volPillClass(m.volume_grade)}" style="margin-left:0;">${esc(m.volume_grade)}</span></span>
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
            <th>ETF / 规模 / IOPV折溢价</th>
            <th>操作指令 / 梯队 / 周线</th>
            <th>现价 / 今日</th>
            <th>60日趋势 / MA20</th>
            <th>5日份额净流 / 动量</th>
            <th>60日位置 / RSI</th>
            <th>买点区间 / 止损</th>
            <th>第一止盈 / 盈亏比</th>
            <th>7维合规 / 波段分</th>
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
    const m = c.metrics || {};
    const p = c.plan || {};
    const sc = c.score || {};
    const starred = etfState.watchlistCodes.has(c.code);
    const tm = tierBadgeMeta(p.priority_tier);

    els.drawerTitleRow.innerHTML = `
      <span class="drawer-stock-name">${esc(c.sector_name)} · ${esc(c.name)}</span>
      <span class="num flat">${esc(c.code)}</span>
      <span class="etf-verb-pill ${verbPillClass(p.action_verb)}">${esc(p.action_verb || "观望等待")}</span>
      <span class="tier-badge ${tm.cls}">${esc(p.priority_tier || "持有观望")}</span>
      <button id="btn-drawer-etf-star" class="btn-ghost" type="button" style="padding:2px 8px;font-size:12px;">${starred ? "★ 已在自选" : "☆ 加入自选"}</button>
      <button id="btn-drawer-etf-t" class="btn-ghost" type="button" style="padding:2px 8px;font-size:12px;border-color:rgba(56,189,248,0.45);color:#7dd3fc;">⚡ 送入做T</button>
      <button id="btn-drawer-etf-monitor" class="btn-ghost accent" type="button" style="padding:2px 8px;font-size:12px;">+ 送入盘中盯盘</button>
    `;
    els.drawerSubtitle.textContent = `${c.category} · ${c.is_custom_only ? "个人自选标的" : `规模第1/${c.peer_count}只`} (${Number(c.scale_yi).toFixed(1)}亿) · 现价 ${Number(c.price).toFixed(3)} (${fmtSigned(c.pct_chg)}) · 合规分 ${Number(p.win_rate_score ?? 65).toFixed(0)}`;

    const drawerStarBtn = document.getElementById("btn-drawer-etf-star");
    if (drawerStarBtn) {
      drawerStarBtn.addEventListener("click", async () => {
        await toggleWatchlistStar(c.code, c);
        const nowStar = etfState.watchlistCodes.has(c.code);
        drawerStarBtn.textContent = nowStar ? "★ 已在自选" : "☆ 加入自选";
      });
    }
    const drawerEtftBtn = document.getElementById("btn-drawer-etf-t");
    if (drawerEtftBtn) {
      drawerEtftBtn.addEventListener("click", () => sendEtfToEtfT(c.code, drawerEtftBtn));
    }
    const drawerMonBtn = document.getElementById("btn-drawer-etf-monitor");
    if (drawerMonBtn) {
      drawerMonBtn.addEventListener("click", () => sendEtfToMonitor(c.code, drawerMonBtn));
    }

    const factorBar = (label, val, cls = "") => `
      <div class="factor-row">
        <div class="factor-head"><span>${esc(label)}</span><span class="num">${Number(val).toFixed(1)}</span></div>
        <div class="factor-track"><div class="factor-fill ${cls}" style="width:${Math.min(100, Math.max(0, val))}%"></div></div>
      </div>
    `;

    const checksHtml = (p.checks || [])
      .map(
        (chk) => `
      <div class="check-item">
        <div class="check-head">
          <span class="lamp ${esc(chk.status || "wait")}"></span>
          <span>${esc(chk.label)}</span>
          <span class="num" style="margin-left:auto;color:${chk.impact > 0 ? "var(--up)" : chk.impact < 0 ? "var(--down)" : "var(--muted)"};">${chk.impact >= 0 ? "+" : ""}${Number(chk.impact || 0).toFixed(0)}</span>
        </div>
        <div class="check-detail">${esc(chk.detail)}</div>
      </div>
    `
      )
      .join("");

    els.drawerContent.innerHTML = `
      <div class="drawer-section">
        <h3>
          60日波段走势 + MA20 &amp; 布林带（20, 2）
          <span style="margin-left:6px;">${renderWeeklyBadge(m.weekly_trend)} ${renderReversalBadge(m.reversal_tag)}</span>
        </h3>
        <div class="chart-box">
          <div class="chart-legend">
            <span>实线：收盘价 · 黄虚线：MA20 (${Number(m.ma20).toFixed(3)}) · 灰虚线：布林上下轨</span>
            <span class="num">60日分位 ${Number(m.pos_60d_pct).toFixed(0)}% · 偏离MA20 ${fmtSigned(m.bias_ma20_pct, 1)}</span>
          </div>
          ${buildDailyChart(m.daily_series, 490, 126, true)}
        </div>
      </div>

      <div class="drawer-section">
        <h3>波段操作剧本与精确价位（${esc(p.signal_label)}）</h3>
        <p style="margin:0 0 8px;color:var(--text);font-size:13px;">${esc(p.action_plan)}</p>
        ${p.sell_guidance ? `<div class="sell-hint-banner" style="margin-bottom:10px;">${esc(p.sell_guidance)}</div>` : ""}
        <div class="branch-list" style="margin-bottom:10px;">
          ${p.strong_branch ? `<div class="branch-row strong"><span class="branch-tag">强势分支</span><span>${esc(p.strong_branch)}</span></div>` : ""}
          ${p.dip_branch ? `<div class="branch-row normal"><span class="branch-tag">回踩低吸</span><span>${esc(p.dip_branch)}</span></div>` : ""}
          ${p.exit_branch ? `<div class="branch-row abort"><span class="branch-tag">离场红线</span><span>${esc(p.exit_branch)}</span></div>` : ""}
        </div>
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

      ${
        checksHtml
          ? `
      <div class="drawer-section">
        <h3>${(p.checks || []).length}维波段胜率与宏观风偏体检（综合合规分 ${Number(p.win_rate_score ?? 65).toFixed(0)} / 100）</h3>
        <div class="checks-grid">${checksHtml}</div>
      </div>
      `
          : ""
      }

      <div class="drawer-section">
        <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;margin-bottom:8px;">
          <h3 style="margin:0;">
            波段逻辑与宏观风偏深度研判
            ${renderLogicGradeBadge(c)}
          </h3>
          <button id="btn-run-etf-single-ai" class="btn-ghost accent" type="button" style="padding:4px 10px;font-size:12px;">
            🧠 AI 深度研判逻辑
          </button>
        </div>
        <div id="drawer-etf-ai-body" class="deep-audit-card">
          ${
            c.logic_thesis
              ? `<div><strong>当前波段逻辑：</strong><span style="color:var(--text-secondary);">${esc(c.logic_thesis)}</span></div>
                 ${c.logic_falsification ? `<div style="margin-top:4px;color:#fcd34d;"><strong>逻辑证伪红线：</strong>${esc(c.logic_falsification)}</div>` : ""}
                 <div class="meta-stamp" style="margin-top:6px;">点击右上角按钮可调用大模型结合最新财经要闻、行业景气与宏观风险偏好做单只 ETF 深度剖析。</div>`
              : '<span class="flat">点击右上角按钮，结合当前市场风险偏好、实时行业要闻与 5 日机构申赎资金，研判该 ETF 是「硬核主线逻辑」还是「纯技术反抽」。</span>'
          }
        </div>
      </div>

      <div class="drawer-section">
        <h3>
          IOPV 折溢价 · 官方份额申赎 · 量价诊断
          <span class="vol-pill ${volPillClass(m.volume_grade)}">${esc(m.volume_grade)}</span>
        </h3>
        <div class="levels-grid num">
          <div class="level-box"><label>实时参考净值 IOPV</label><strong>${Number(m.iopv || 0) > 0 ? Number(m.iopv).toFixed(4) : "--"}</strong></div>
          <div class="level-box"><label>场内实时折溢价</label><strong class="${Number(m.premium_pct || 0) >= 1.5 ? "up" : Number(m.premium_pct || 0) <= -0.45 ? "down" : ""}">${fmtSigned(m.premium_pct || 0, 2)} · ${esc(m.premium_status || "正常")}</strong></div>
          <div class="level-box"><label>近5日官方份额净流</label><strong class="${pctClass(m.share_flow_5d_yi)}">${m.share_flow_label ? `${fmtSigned(m.share_flow_5d_yi, 1, "亿")} (${fmtSigned(m.share_chg_5d_pct, 1)})` : "基准建档中"}</strong></div>
          <div class="level-box"><label>MA5 / MA10 / MA60</label><strong>${Number(m.ma5).toFixed(3)} / ${Number(m.ma10).toFixed(3)} / ${Number(m.ma60).toFixed(3)}</strong></div>
          <div class="level-box"><label>RSI(14) / MACD</label><strong>${Number(m.rsi14).toFixed(1)} · ${esc(m.macd_signal)}</strong></div>
          <div class="level-box"><label>相对沪深300 (20日/5日)</label><strong class="${pctClass(m.rs_vs_hs300_20d)}">${fmtSigned(m.rs_vs_hs300_20d, 1)} / ${fmtSigned(m.rs_vs_hs300_5d || 0, 1)}</strong></div>
          <div class="level-box"><label>日均波幅 ATR(14)</label><strong>${Number(m.atr14_pct).toFixed(2)}%</strong></div>
          <div class="level-box"><label>昨日 / 5日 / 20日量比</label><strong>${Number(m.vol_ratio_prev1d).toFixed(2)} / ${Number(m.vol_ratio_5d).toFixed(2)} / ${Number(m.vol_ratio_20d).toFixed(2)}x</strong></div>
          <div class="level-box"><label>盘中进攻量占比</label><strong>${Number(m.up_vol_ratio_pct).toFixed(0)}%</strong></div>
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
        ${factorBar("左侧位置、赔率与折溢价", sc.value_pos_score)}
        ${factorBar("量价承接与份额资金流", sc.volume_score, "rally")}
        <ul class="bullet-list" style="margin-top:10px;">
          ${(c.reasons || []).map((r) => `<li>${esc(r)}</li>`).join("") || "<li>符合规模第一流动性标准</li>"}
          ${(c.risk_flags || []).map((r) => `<li class="risk">风控提醒：${esc(r)}</li>`).join("")}
        </ul>
      </div>
    `;

    // Wire single-ETF AI logic deep audit button inside drawer
    const singleAiBtn = document.getElementById("btn-run-etf-single-ai");
    const singleAiBody = document.getElementById("drawer-etf-ai-body");
    if (singleAiBtn && singleAiBody && etfState.report) {
      singleAiBtn.addEventListener("click", async () => {
        singleAiBtn.disabled = true;
        singleAiBtn.textContent = "研判中...";
        singleAiBody.innerHTML = '<span class="flat">正在结合宏观风险偏好、实时行业要闻与 5 日机构申赎资金进行波段逻辑深读...</span>';
        try {
          const resp = await fetch("/api/etf/ai-analyze-single", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ report_id: etfState.report.report_id, code: c.code }),
          });
          if (!resp.ok) throw new Error((await resp.text()) || `HTTP ${resp.status}`);
          const d = await resp.json();
          const a = d.audit || {};
          singleAiBody.innerHTML = `
            <div class="deep-audit-header">
              ${renderLogicGradeBadge({ logic_grade: a.logic_grade })}
              <span class="pill pill-strat">${esc(a.macro_fit || "风格中性")}</span>
              <span class="meta-stamp" style="margin-left:auto;">${esc(a.model_name || "")}</span>
            </div>
            ${a.warning_note ? `<div style="color:#fcd34d;font-size:11px;margin-bottom:6px;">${esc(a.warning_note)}</div>` : ""}
            <div style="margin-bottom:5px;"><strong>核心波段逻辑：</strong><span style="color:var(--text-secondary);">${esc(a.core_logic)}</span></div>
            <div style="margin-bottom:5px;"><strong>关键催化跟踪：</strong><span style="color:var(--text-secondary);">${esc(a.catalyst_watch)}</span></div>
            <div style="margin-bottom:6px;"><strong>逻辑证伪风险：</strong><span style="color:#fcd34d;">${esc(a.falsification_risk)}</span></div>
            <div class="volume-guide-box" style="margin-top:4px;"><strong>波段执行锦囊：</strong>${esc(a.tactical_advice)}</div>
            ${
              (a.matched_news || []).length
                ? `<div style="margin-top:6px;font-size:11px;color:var(--muted);">关联快讯：${a.matched_news.map((x) => esc(x)).join(" | ")}</div>`
                : ""
            }
          `;
          singleAiBtn.textContent = "重新研判";
          singleAiBtn.disabled = false;
        } catch (err) {
          singleAiBody.innerHTML = `<span style="color:#fca5a5;">逻辑研判失败：${esc(err.message)}</span>`;
          singleAiBtn.textContent = "重试研判";
          singleAiBtn.disabled = false;
        }
      });
    }

    els.drawerBackdrop.classList.remove("hidden");
    els.detailDrawer.classList.add("open");
    els.detailDrawer.setAttribute("aria-hidden", "false");
  }

  function applyEtfReport(report) {
    etfState.report = report;
    els.cntAll.textContent = (report.all_etfs || []).length;
    els.cntRight.textContent = (report.right_buy_picks || []).length;
    els.cntLeft.textContent = (report.left_buy_picks || []).length;
    els.cntProfit.textContent = (report.all_etfs || []).filter(isExitOrStopAlert).length;

    for (const c of report.watchlist_etfs || []) {
      etfState.watchlistMap.set(c.code, c);
    }
    updateWatchlistCountBadge();

    els.btnEtfExportMd.disabled = false;
    els.btnEtfExportHtml.disabled = false;

    renderSummary(report);
    renderRadar(report);
    renderNotes(report.summary_notes);
    renderEtfMacroPanel(report);
    renderEtfFocusCards(report);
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
    setStatus(`正在拉取 ${rawCode} 实时 IOPV、官方份额净流与 120 日 K 线并计算波段买点...`);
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
        `已加入自选：${c.name}(${c.code}) · 现价 ${Number(c.price).toFixed(3)} · 指令【${c.plan.action_verb}·${c.plan.signal_label}】· 折溢价 ${fmtSigned(c.metrics?.premium_pct || 0, 2)}。`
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
    setStatus(`正在刷新 ${etfState.watchlistCodes.size} 只自选 ETF 的实时波段与 IOPV 折溢价...`);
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
      setStatus(`自选 ETF 刷新完成，共更新 ${(data.candidates || []).length} 只自选标的的实时波段买点与卖出建议。`);
    } catch (err) {
      setStatus(`刷新自选 ETF 失败：${err.message}`, true);
    } finally {
      if (els.btnEtfRefreshWatch) els.btnEtfRefreshWatch.disabled = false;
    }
  }

  async function runEtfAiMacro(forceRefresh = true) {
    if (!etfState.report) {
      setStatus("请先执行一次「扫描全市场 ETF」，再触发 AI 宏观主逻辑研判。", true);
      return;
    }
    if (etfState.aiMacroLoading) return;
    etfState.aiMacroLoading = true;
    const origBtnText = els.btnRunEtfAiMacro ? els.btnRunEtfAiMacro.textContent : "";
    if (els.btnRunEtfAiMacro) {
      els.btnRunEtfAiMacro.disabled = true;
      els.btnRunEtfAiMacro.textContent = "🧠 研判中...";
    }
    setStatus("正在抓取最新宏观/行业财经快讯，并调用 AI 波段策略师结合跨资产风偏校验各 ETF 逻辑...");
    try {
      const resp = await fetch("/api/etf/ai-macro", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          report_id: etfState.report.report_id,
          force_refresh: Boolean(forceRefresh),
        }),
      });
      if (!resp.ok) {
        throw new Error((await resp.text()) || `HTTP ${resp.status}`);
      }
      const data = await resp.json();
      if (data.report) {
        applyEtfReport(data.report);
      }
      const brief = data.brief || data.report?.macro_brief;
      if (brief && brief.mode === "llm") {
        const narrCnt = (brief.main_narratives || []).length;
        const verdictCnt = (brief.sector_verdicts || []).length;
        setStatus(
          `AI 宏观主逻辑研判完成（模型 ${brief.model_name || "LLM"}${data.cached ? " · 复用缓存" : ""}）：提炼 ${narrCnt} 条市场主线，完成 ${verdictCnt} 只核心 ETF 逻辑定级与胜率微调。`
        );
      } else if (!data.active_llm) {
        setStatus(
          "已刷新【跨资产风偏 + 实时财经要闻规则引擎】基线。如需大模型深度提炼主线逻辑与证伪红线，请点击「配置模型」填入 DeepSeek / 通义千问 API Key 或本地 Ollama。"
        );
      } else if (brief?.warning_note) {
        setStatus(`AI 宏观研判已自动回退至规则引擎：${brief.warning_note}`, true);
      } else {
        setStatus("宏观风险偏好与主逻辑基线已更新。");
      }
    } catch (err) {
      setStatus(`AI 宏观主逻辑研判失败：${err.message}`, true);
    } finally {
      etfState.aiMacroLoading = false;
      if (els.btnRunEtfAiMacro) {
        els.btnRunEtfAiMacro.disabled = false;
        els.btnRunEtfAiMacro.textContent = origBtnText || "🧠 AI 宏观主逻辑研判";
      }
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
        ? "正在扫描全市场 1400+ 只 ETF：锁定 45 板块规模龙头 + 6 席动量黑马雷达、校验实时 IOPV 折溢价、拉取近 5 日份额申赎与 30 年国债跨资产风偏（约 10–18 秒）..."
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
      const mr = data.report.macro_regime || {};
      const riskSnippet = mr.risk_appetite_label
        ? ` · 风偏 ${mr.risk_appetite_label}(${Math.round(Number(mr.risk_appetite_score || 50))}分)`
        : "";
      setStatus(
        `ETF 扫描完成（${data.report.trade_date} · ${data.report.market_regime || "结构轮动"}${riskSnippet}）：锁定 ${data.report.total_sectors} 只龙头/黑马 → 右侧 ${st.right_buy_count || 0} · 左侧 ${st.left_buy_count || 0} · 卖出/清仓警示 ${st.exit_alert_count || 0} · 高溢价避雷 ${st.high_premium_count || 0}。`
      );

      // If an LLM model is configured and enabled, automatically run deep macro & logic synthesis in background
      if (src === "live") {
        fetch("/api/ai/config")
          .then((r) => (r.ok ? r.json() : null))
          .then((cfg) => {
            if (cfg && cfg.active_llm && etfState.report?.report_id === data.report.report_id) {
              runEtfAiMacro(false);
            }
          })
          .catch(() => {});
      }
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
      const missingWatch = Array.from(etfState.watchlistCodes).filter(
        (c) => !etfState.watchlistMap.has(c) && !(repData.report?.all_etfs || []).some((x) => x.code === c)
      );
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
  els.btnRunEtfAiMacro?.addEventListener("click", () => runEtfAiMacro(true));
  els.btnEtfMacroConfig?.addEventListener("click", () => {
    document.getElementById("btn-ai-settings")?.click();
  });
  els.btnEtfAiSettings?.addEventListener("click", () => {
    document.getElementById("btn-ai-settings")?.click();
  });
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

