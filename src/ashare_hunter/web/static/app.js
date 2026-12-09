(() => {
  function defaultSessionByChinaTime() {
    const cn = new Date(Date.now() + (new Date().getTimezoneOffset() + 480) * 60000);
    const hm = cn.getHours() * 100 + cn.getMinutes();
    if (hm >= 830 && hm <= 932) return "auction";
    if (hm >= 933 && hm < 1415) return "midday";
    if (hm >= 1415 && hm < 1458) return "tail";
    return "close";
  }

  const state = {
    session: defaultSessionByChinaTime(),
    activeTab: "buyable",
    selectedThemeId: null,
    searchQuery: "",
    verdictFilter: "all",
    showEliminated: false,
    strategyFilter: "all",
    sortBy: "winrate",
    report: null,
    history: [],
    loading: false,
    aiCatalystLoading: false,
  };

  const els = {
    btnAuction: document.getElementById("btn-session-auction"),
    btnMidday: document.getElementById("btn-session-midday"),
    btnTail: document.getElementById("btn-session-tail"),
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
    stockActionGate: document.getElementById("stock-action-gate"),
    t1WindowStrip: document.getElementById("t1-window-strip"),
    btnResetFocusLock: document.getElementById("btn-reset-focus-lock"),
    stockCatalystSection: document.getElementById("stock-catalyst-section"),
    stockCatalystMeta: document.getElementById("stock-catalyst-meta"),
    stockCatalystBody: document.getElementById("stock-catalyst-body"),
    btnRunStockAiCatalyst: document.getElementById("btn-run-stock-ai-catalyst"),
    btnStockCatalystConfig: document.getElementById("btn-stock-catalyst-config"),
    metaStamp: document.getElementById("meta-stamp"),
    sentimentBody: document.getElementById("sentiment-body"),
    themeGrid: document.getElementById("theme-grid"),
    btnClearTheme: document.getElementById("btn-clear-theme"),
    notesBar: document.getElementById("notes-bar"),
    workspaceBody: document.getElementById("workspace-body"),
    tableFilters: document.getElementById("table-filters"),
    searchInput: document.getElementById("search-input"),
    verdictFilter: document.getElementById("verdict-filter"),
    chkShowEliminated: document.getElementById("chk-show-eliminated"),
    lblShowEliminated: document.getElementById("lbl-show-eliminated"),
    strategyFilter: document.getElementById("strategy-filter"),
    sortSelect: document.getElementById("sort-select"),
    drawerBackdrop: document.getElementById("drawer-backdrop"),
    detailDrawer: document.getElementById("detail-drawer"),
    drawerTitleRow: document.getElementById("drawer-title-row"),
    drawerSubtitle: document.getElementById("drawer-subtitle"),
    drawerContent: document.getElementById("drawer-content"),
    btnCloseDrawer: document.getElementById("btn-close-drawer"),
    cntBuyable: document.getElementById("cnt-buyable"),
    cntCoreDragons: document.getElementById("cnt-core-dragons"),
    cntPopularity: document.getElementById("cnt-popularity"),
    cntRally: document.getElementById("cnt-rally"),
    cntBenchmarks: document.getElementById("cnt-benchmarks"),
    cntLadder: document.getElementById("cnt-ladder"),
    dragonRegimeBadge: document.getElementById("dragon-regime-badge"),
    macroPresetSelect: document.getElementById("macro-preset-select"),
    macroCustomNote: document.getElementById("macro-custom-note"),
    btnSaveMacroBackdrop: document.getElementById("btn-save-macro-backdrop"),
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
    const styleCls =
      s.style_regime === "科技主线占优"
        ? "good"
        : String(s.style_regime || "").includes("非科技")
        ? "danger"
        : "warn";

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
        <span class="env-badge ${styleCls}" title="全市场涨停池科技主线占比与双创相对强弱">市场风格：<b>${esc(s.style_regime || "科技与顺周期轮动")}${s.tech_zt_share_pct > 0 ? ` (${Number(s.tech_zt_share_pct).toFixed(0)}%科技)` : ""}</b></span>
        <span class="env-badge ${regCls}">监管环境：<b>${esc(s.regulation_env || "中性可控")}</b></span>
        <span class="env-badge ${htCls}">高度生态：<b>${esc(s.height_regime || `${s.max_lbc}板`)}</b></span>
        <span class="env-badge ${liqCls}">量能水位：<b>${esc(s.liquidity_regime || "常规均衡")}</b></span>
        ${s.national_team_hint ? `<span class="env-badge good">国家队：<b>${esc(s.national_team_hint)}</b></span>` : ""}
      </div>
      ${
        String(s.style_regime || "").includes("非科技") && s.style_advice
          ? `<div style="margin:6px 0;padding:7px 10px;border-radius:6px;background:rgba(239,68,68,0.12);border:1px solid rgba(239,68,68,0.35);font-size:12px;color:#fca5a5;">${esc(s.style_advice)}</div>`
          : ""
      }
      <p class="position-advice"><strong>仓位建议：</strong>${esc(s.position_advice)}</p>
    `;
  }

  function relGradeClass(label, score) {
    const s = String(label || "");
    if (s.includes("强顺风") || s.includes("硬逻辑") || Number(score || 0) >= 74) return "strong";
    if (s.includes("逆风") || (Number(score || 0) > 0 && Number(score || 0) <= 43)) return "headwind";
    if (s.includes("景气") || Number(score || 0) >= 58) return "good";
    return "mid";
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
        const hasMd = (t.multiday_heat_score || 0) > 0 && (t.today_heat_score || 0) > 0;
        const mdSub = hasMd
          ? `多日底蕴 ${Number(t.multiday_heat_score).toFixed(0)} · 当日 ${Number(t.today_heat_score).toFixed(0)}${t.zt_count_10d ? ` · 10日${t.zt_count_10d}板` : ""}`
          : `涨停 ${t.zt_count} · 强势 ${t.strong_count}`;
        const ret5Txt = t.avg_ret_5d_pct ? ` · 5日${fmtSigned(t.avg_ret_5d_pct, 1)}` : "";
        const relScore = Number(t.reliability_score ?? 60);
        const relGrade = t.reliability_grade || "🔵 景气顺风";
        const relCls = relGradeClass(relGrade, relScore);
        return `
        <button type="button" class="theme-tile ${active}" data-theme-id="${esc(t.theme_id)}">
          <div class="theme-tile-top">
            <span class="theme-tile-name">
              ${esc(t.theme_name)}
              ${t.is_mainline ? '<span class="mainline-mark">主线</span>' : ""}
            </span>
            <span class="theme-tile-score num" title="60%多日持续性底蕴 + 40%当日盘面热度（叠加大环境可靠性校准）">${Number(t.heat_score).toFixed(1)}</span>
          </div>
          <div class="theme-bar-track"><div class="theme-bar-fill" style="width:${Math.min(100, t.heat_score)}%"></div></div>
          <div class="theme-tile-stats num">
            <span>${esc(mdSub)}</span>
            <span class="${pctClass(t.avg_pct_chg)}">今 ${fmtSigned(t.avg_pct_chg, 1)}${esc(ret5Txt)}</span>
          </div>
          <div class="theme-rel-row">
            <span class="theme-rel-pill ${relCls}" title="题材宏观/地缘可靠性 × 20日资金持续性验证">${esc(relGrade)} · ${relScore.toFixed(0)}分</span>
            ${t.avg_ret_20d_pct ? `<span class="num flat" style="font-size:10px;">20日 ${fmtSigned(t.avg_ret_20d_pct, 1)}</span>` : ""}
          </div>
          ${t.macro_tailwind_reason ? `<div class="theme-macro-note" title="${esc(t.macro_tailwind_reason)}">${esc(t.macro_tailwind_reason)}</div>` : ""}
          ${
            (t.core_dragon_names || []).length
              ? `<div class="theme-codragon-strip" title="该题材多日共识共进真龙梯队（通常2–4只共同领涨）">👑 共进真龙(<b>${Number(t.co_dragon_count || t.core_dragon_names.length)}只</b>${Number(t.buyable_dragon_count || 0) > 0 ? ` · <b>${Number(t.buyable_dragon_count)}只可买</b>` : ""})：${esc(t.core_dragon_names.slice(0, 4).join(" / "))}</div>`
              : `<div class="theme-tile-reps">${esc((t.top_stocks || []).slice(0, 3).join(" / ") || "暂无活跃标的")}</div>`
          }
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
      ...(report.core_dragons || []),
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

  function isEliminatedCandidate(c) {
    const act = c.t1_action || "";
    const id = c.unified_identity || "";
    if (act === "🚫 淘汰回避") return true;
    if (id.startsWith("🚫")) return true;
    if ((c.dragon_buy_tier || "").startsWith("🚫")) return true;
    if (!act && (c.tradeability?.verdict === "建议放弃" || (c.theme_position_label || "").includes("后排跟风"))) return true;
    return false;
  }

  function getActiveList() {
    if (!state.report) return [];
    const r = state.report;
    let list = [];
    if (state.activeTab === "buyable") list = r.buyable_picks || [];
    else if (state.activeTab === "core_dragons") list = r.core_dragons || [];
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

    const preserveAllTab = state.activeTab === "benchmarks" || state.activeTab === "core_dragons";
    const elimCount = preserveAllTab ? 0 : list.filter((c) => isEliminatedCandidate(c)).length;
    if (els.lblShowEliminated) {
      els.lblShowEliminated.textContent = `显示淘汰/非真龙跟风 (${elimCount})`;
    }
    if (!state.showEliminated && !preserveAllTab) {
      list = list.filter((c) => !isEliminatedCandidate(c));
    }

    if (state.verdictFilter === "core_only") {
      list = list.filter((c) => Boolean(c.is_core_dragon) || (c.dragon_buy_tier || "").startsWith("👑"));
    } else if (state.verdictFilter === "attack") {
      list = list.filter((c) => c.t1_action === "🔥 今日主攻");
    } else if (state.verdictFilter === "dip") {
      list = list.filter((c) => c.t1_action === "🎯 等回踩低吸");
    } else if (state.verdictFilter === "good") {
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
        const hay = `${c.code} ${c.name} ${c.primary_theme_name} ${c.supply_chain_tag || ""} ${(c.matched_concepts || []).join(" ")}`.toLowerCase();
        return hay.includes(q);
      });
    }

    const sorted = [...list];
    if (state.activeTab === "core_dragons" && state.sortBy === "winrate") {
      // Preserve pure multi-day consensus ordering for the decoupled Core Dragons pool
      sorted.sort((a, b) => (b.score?.dragon_status_score || 0) - (a.score?.dragon_status_score || 0));
    } else if (state.sortBy === "winrate") {
      const dragonTierRank = {
        "👑 共识真龙·当下可买": 4,
        "🔁 同主线核心替补(轻仓)": 3,
        "👑 共识真龙·等待买点": 2,
        "👀 主线风向标": 1,
        "🚫 非真龙跟风(不凑数)": 0,
      };
      const actionRank = { "🔥 今日主攻": 3, "🎯 等回踩低吸": 2, "👀 只看不买(风向标)": 1, "🚫 淘汰回避": 0 };
      const tierSmooth = { S级核心焦点: 4.5, A级优选执行: 2.5, B级轻仓试错: 0.0, 情绪风向标: -1.5, 放弃观望: -6.0 };
      const verdictSmooth = { 优选可做: 3.5, 谨慎试错: 0.0, 仅作情绪锚: -1.0, 建议放弃: -12.0 };
      const masterScore = (c) => {
        const sc = c.score || {};
        const tr = c.tradeability || {};
        const pb = c.execution_playbook || {};
        let bonus = 0;
        if (tr.verdict !== "建议放弃") {
          if ((c.multi_day_days || 1) >= 2) bonus += Math.min((c.multi_day_days - 1) * 2.5, 6.0);
          if ((c.continuity_count || 1) > 1) bonus += Math.min((c.continuity_count - 1) * 1.5, 3.5);
        }
        const pos = c.theme_position_label || "";
        if (pos.startsWith("题材龙一")) bonus += 5.5;
        else if (pos.includes("后排跟风")) bonus -= 6.5;
        const ct = c.consensus_tag || "";
        if (ct.startsWith("🔥")) bonus += 4.5;
        else if (ct.startsWith("⚡") || ct.startsWith("🔄")) bonus += 2.5;
        return (
          (sc.dragon_status_score ?? sc.composite_score ?? 0) * 0.56 +
          (sc.composite_score || 0) * 0.22 +
          (tr.win_rate_score ?? 60) * 0.22 +
          (tierSmooth[pb.priority_tier] ?? 0) +
          (verdictSmooth[tr.verdict] ?? 0) +
          bonus
        );
      };
      sorted.sort((a, b) => {
        const la = a.focus_locked ? 1 : 0;
        const lb = b.focus_locked ? 1 : 0;
        if (lb !== la) return lb - la;
        const da = dragonTierRank[a.dragon_buy_tier] ?? 1;
        const db = dragonTierRank[b.dragon_buy_tier] ?? 1;
        if (db !== da) return db - da;
        const aa = actionRank[a.t1_action] ?? (a.tradeability?.verdict === "建议放弃" ? 0 : 2);
        const ab = actionRank[b.t1_action] ?? (b.tradeability?.verdict === "建议放弃" ? 0 : 2);
        if (ab !== aa) return ab - aa;
        return masterScore(b) - masterScore(a);
      });
    } else if (state.sortBy === "dragon") {
      sorted.sort((a, b) => (b.score?.dragon_status_score || 0) - (a.score?.dragon_status_score || 0));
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
    if (r === "控异动敏感") return "control";
    if (r === "异动临近") return "near";
    return "safe";
  }

  function renderDragonTierPill(c) {
    const t = c.dragon_buy_tier || "";
    if (!t) return "";
    let cls = "dead";
    if (t.includes("当下可买")) cls = "core-buy";
    else if (t.includes("等待买点") || t.includes("风向标")) cls = "core-wait";
    else if (t.includes("替补")) cls = "sub";
    return `<span class="dragon-tier-pill ${cls}" title="真龙优先分层：优先共识真龙本人，替补仅限同主线龙二/中军轻仓，严禁后排凑数">${esc(t)}</span>`;
  }

  function renderChainReliabilityPill(c) {
    const sc = c.supply_chain_tag || "";
    const rl = c.theme_reliability_label || "";
    const rs = Number(c.theme_reliability_score || 0);
    if (!sc && !rl) return "";
    const cls = relGradeClass(rl, rs);
    const txt = sc && rl ? `${sc} · ${rl}${rs > 0 ? " " + rs.toFixed(0) : ""}` : (sc || rl);
    return `<span class="chain-rel-pill ${cls}" title="${esc(c.theme_reliability_note || txt)}">${esc(txt)}</span>`;
  }

  function renderUnifiedIdentityPill(c) {
    const id = c.unified_identity || "";
    if (!id) return renderDragonPositionPill(c);
    let cls = "front";
    if (id.includes("主线真龙") || id.includes("主线共进龙")) cls = "king";
    else if (id.includes("20cm")) cls = "elastic";
    else if (id.includes("容量中军")) cls = "tank";
    else if (id.includes("风向标")) cls = "watch";
    else if (id.startsWith("🚫")) cls = "dead";
    return `<span class="identity-pill ${cls}">${esc(id)}</span>`;
  }

  function renderIntradayStatusPill(c) {
    const st = c.intraday_status || "";
    if (!st) return "";
    let cls = "neutral";
    if (st.includes("已入买区")) cls = "buyzone";
    else if (st.includes("偏高")) cls = "waitdip";
    else if (st.includes("洗盘")) cls = "washout";
    else if (st.includes("封板") || st.includes("加速") || st.includes("警示") || st.includes("控异动")) cls = "sealed";
    else if (st.includes("破位") || st.includes("淘汰")) cls = "broken";
    return `<span class="intraday-pill ${cls}" title="盘中实时买点状态（与多日真龙身份解耦，洗盘不丢真龙身份）">${esc(st)}</span>`;
  }

  function renderSlowTelemetry(c) {
    const t = c.tech || {};
    const parts = [];
    if (t.rps_20d_pct) parts.push(`<span>20日超额 <b>${fmtSigned(t.rps_20d_pct, 1)}</b></span>`);
    else if (t.ret_20d_pct) parts.push(`<span>20日涨 <b>${fmtSigned(t.ret_20d_pct, 1)}</b></span>`);
    if (t.days_above_ma10_20d > 0) parts.push(`<span>MA10站稳 <b>${t.days_above_ma10_20d}/20日</b></span>`);
    if (t.amt_20d_avg_yi > 0 && t.amt_5d_to_20d_ratio > 0) {
      parts.push(`<span>5d/20d堆量 <b>${Number(t.amt_5d_to_20d_ratio).toFixed(2)}x</b></span>`);
    }
    if ((c.zt_days_10d || 0) >= 2) parts.push(`<span>10日<b>${c.zt_days_10d}板</b></span>`);
    if (t.resilience_days_10d >= 2) parts.push(`<span>逆势抗跌 <b>${t.resilience_days_10d}次</b></span>`);
    if (!parts.length) return "";
    return `<div class="slow-telemetry-strip num">${parts.slice(0, 4).join("")}</div>`;
  }

  function renderT1ActionPill(c) {
    const act = c.t1_action || "";
    if (!act) {
      const v = c.tradeability?.verdict || "谨慎试错";
      return `<span class="verdict-pill ${verdictPillClass(v)}">${esc(v)}</span>`;
    }
    let cls = "dip";
    if (act.includes("主攻")) cls = "attack";
    else if (act.includes("只看不买")) cls = "watch";
    else if (act.includes("淘汰")) cls = "avoid";
    return `<span class="t1-action-pill ${cls}">${esc(act)}</span>`;
  }

  async function toggleFocusLock(code, action) {
    if (!state.report) return;
    try {
      const res = await fetch("/api/stock/focus-lock", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          report_id: state.report.report_id,
          code: code || "",
          action,
        }),
      });
      if (!res.ok) throw new Error(await res.text());
      const data = await res.json();
      if (data.report) {
        applyReport(data.report);
        const msg =
          action === "reset"
            ? "已重置当日核心焦点锁，TOP 3 已按最新分数重新锁定。"
            : action === "pin"
            ? `已手动 📌 锁定 ${code} 至当日 TOP 3 核心焦点，盘中刷新不再跳票。`
            : `已解锁 ${code} 的当日焦点锁定。`;
        setStatus(msg);
      }
    } catch (err) {
      setStatus(`锁定操作失败：${err.message}`, true);
    }
  }

  function renderDragonPositionPill(c) {
    const pos = c.theme_position_label || c.tradeability?.theme_position_label || "";
    if (!pos) return "";
    if (pos.startsWith("题材龙一")) {
      return `<span class="pill pill-dragon-king" style="font-size:10px;padding:1px 6px;">👑 ${esc(pos)}</span>`;
    }
    if (pos.includes("后排跟风") || pos.includes("蹭概念")) {
      return `<span class="pill pill-dragon-laggard" style="font-size:10px;padding:1px 6px;">${esc(pos)}</span>`;
    }
    return `<span class="pill pill-dragon-front" style="font-size:10px;padding:1px 6px;">${esc(pos)}</span>`;
  }

  function renderConsensusPill(c) {
    const tag = c.consensus_tag || c.tradeability?.consensus_status || "";
    if (!tag) return "";
    let cls = "pill-consensus-fire";
    if (tag.startsWith("⏳") || tag.startsWith("⚠️")) cls = "pill-consensus-wait";
    else if (tag.startsWith("💀")) cls = "pill-consensus-fail";
    return `<span class="pill ${cls}" style="font-size:10px;padding:1px 6px;">${esc(tag)}</span>`;
  }

  function renderLifecyclePill(c) {
    const st = c.lifecycle_stage || c.tradeability?.lifecycle_stage || "";
    if (!st) return "";
    let cls = "hot";
    if (st.startsWith("🎯")) cls = "gold";
    else if (st.startsWith("⚡")) cls = "tail";
    else if (st.startsWith("💀")) cls = "dead";
    return `<span class="stage-pill ${cls}">${esc(st)}</span>`;
  }

  function renderLhbPill(c) {
    const lhb = c.dragon_tiger;
    const v = lhb?.seat_verdict || c.tradeability?.lhb_verdict || "";
    if (!v) return "";
    let cls = "mid";
    if (v.startsWith("🟢")) cls = "good";
    else if (v.startsWith("🔴")) cls = "bad";
    else if (v.startsWith("⚠️")) cls = "warn";
    const netTxt = lhb ? ` ${lhb.net_buy_yi >= 0 ? "+" : ""}${Number(lhb.net_buy_yi).toFixed(2)}亿` : "";
    return `<span class="lhb-pill ${cls}" title="${esc(lhb?.seat_summary || v)}">🐉 ${esc(v)}${esc(netTxt)}</span>`;
  }

  function renderCatalystGradePill(c) {
    const g = c.catalyst_grade || "";
    if (!g) return "";
    // Avoid duplicate buzzword tag if unified_identity already shows 🚫 蹭概念杂毛
    if (g === "蹭概念边缘杂毛" && (c.unified_identity || "").includes("蹭概念")) return "";
    let cls = "cat";
    if (g === "正宗核心真龙") cls = "core";
    else if (g === "产业链强受益") cls = "def";
    else if (g === "蹭概念边缘杂毛") cls = "weak";
    else if (g === "逻辑证伪警示") cls = "risk";
    return `<span class="logic-pill ${cls}" title="${esc(c.catalyst_thesis || "")}">${esc(g)}</span>`;
  }

  function renderStockTable(rows) {
    if (!rows.length) {
      const isBuyableTab = state.activeTab === "buyable";
      const hint = !state.showEliminated && isBuyableTab
        ? "当前真龙共识池中的核心真龙均在封板/偏高/风控区，系统已严格拒收非真龙跟风补涨票凑数！建议点下方按钮查看「👑 真龙共识池」每条龙的专属上车路线图，或空仓等待分歧 / 切至「ETF 波段」。"
        : !state.showEliminated
        ? "当前筛选条件下无通过硬风控的核心标的（可勾选上方「显示淘汰/非真龙跟风」查看被过滤的股票，或切至「ETF 波段」寻找顺风机会）。"
        : "可以清除主线/行动/策略筛选，或切换「竞价 / 午盘 / 尾盘 14:30 / 收盘」重新扫描。";
      els.workspaceBody.innerHTML = `
        <div class="empty-state">
          <p class="empty-title">${isBuyableTab && !state.showEliminated ? "👑 今日真龙暂无当下买点 · 拒绝后排凑数" : "当前筛选条件下暂无标的"}</p>
          <p class="empty-desc">${esc(hint)}</p>
          ${isBuyableTab ? '<button id="btn-empty-jump-core" class="btn-ghost accent" type="button" style="margin-top:10px;">切换至 👑 真龙共识池 · 查看每条龙上车路线图 →</button>' : ""}
        </div>
      `;
      document.getElementById("btn-empty-jump-core")?.addEventListener("click", () => switchTab("core_dragons"));
      return;
    }

    const isMidday = state.report.session === "midday";
    const isTail = state.report.session === "tail";
    const isCoreTab = state.activeTab === "core_dragons";
    const tbody = rows
      .map((c, idx) => {
        const popStr = c.popularity_rank ? `#${c.popularity_rank}` : "--";
        const peakLbc = Math.max(c.max_lbc_10d || 0, c.max_lbc_5d || 0);
        const boardTag =
          c.limit_up_days > 0
            ? `${c.limit_up_days}连板`
            : c.is_broken_limit
            ? "炸板"
            : peakLbc >= 2
            ? `休整(近10日${peakLbc}板)`
            : c.board_label;
        const tr = c.tradeability || {};
        const wrScore = tr.win_rate_score ?? 65;
        const regTxt = tr.regulation_risk || "监管安全";
        const idPill = renderUnifiedIdentityPill(c);
        const tierPill = renderDragonTierPill(c);
        const chainPill = renderChainReliabilityPill(c);
        const intradayPill = renderIntradayStatusPill(c);
        const slowTel = renderSlowTelemetry(c);
        const t1Pill = renderT1ActionPill(c);
        const consPill = renderConsensusPill(c);
        const stagePill = renderLifecyclePill(c);
        const lhbPill = renderLhbPill(c);
        const catPill = renderCatalystGradePill(c);
        const rrVal = c.execution_playbook?.risk_reward_ratio || tr.risk_reward_ratio || 0;
        const lockPill = c.focus_locked
          ? `<span class="lock-badge manual">${esc(c.focus_lock_note || "📌 手动锁定")}</span>`
          : "";
        const pinAction = c.focus_locked ? "unpin" : "pin";
        const pinLabel = c.focus_locked ? "🔓" : "📌";
        const pinTitle = c.focus_locked ? "取消手动置顶" : "手动置顶至 TOP 3 核心焦点";
        const showRoadmapInRow = isCoreTab || c.is_limit_up || regTxt === "控异动敏感";
        const whyHtml = showRoadmapInRow && c.why_not_buy_now
          ? `<div class="why-not-line">⏳ <strong>此刻不买：</strong>${esc(c.why_not_buy_now)}</div>`
          : "";
        const roadHtml = showRoadmapInRow && c.dragon_roadmap
          ? `<div class="roadmap-box"><strong>🗺️ 上车路线：</strong>${esc(c.dragon_roadmap)}</div>`
          : "";
        return `
        <tr data-code="${esc(c.code)}">
          <td class="num flat">${idx + 1}</td>
          <td>
            <div class="stock-cell-name">
              <span>${esc(c.name)}</span>
              <span class="num flat" style="font-size:11px;">${esc(c.code)}</span>
              ${tierPill}
              ${lockPill}
              ${state.activeTab === "buyable" && !isEliminatedCandidate(c) ? `<button class="btn-ghost btn-row-pin" data-code="${esc(c.code)}" data-action="${pinAction}" title="${esc(pinTitle)}" type="button" style="padding:0 5px;font-size:11px;line-height:1.4;">${pinLabel}</button>` : ""}
            </div>
            <div class="stock-cell-sub">${esc(boardTag)} · ${esc((c.matched_concepts || []).slice(0, 3).join(" / "))}</div>
            ${slowTel}
            <div style="display:flex;flex-wrap:wrap;gap:4px;margin-top:3px;">${stagePill}${lhbPill}${consPill}</div>
          </td>
          <td>
            <div>${esc(c.primary_theme_name)}</div>
            <div style="display:flex;flex-wrap:wrap;gap:4px;margin-top:3px;">
              ${chainPill}
              ${idPill}
              ${catPill}
            </div>
          </td>
          <td style="${isCoreTab ? "max-width:340px;white-space:normal;" : ""}">
            <div style="display:flex;align-items:center;gap:4px;flex-wrap:wrap;">
              ${t1Pill}
              ${intradayPill}
              <span class="reg-tag ${regTagClass(regTxt)}">${esc(regTxt)}</span>
              ${(tr.landmine_flags || []).length && !(c.consensus_tag || "").startsWith("🔥") ? `<span class="reg-tag danger">💣 暗雷</span>` : ""}
            </div>
            ${
              showRoadmapInRow && (whyHtml || roadHtml)
                ? `${whyHtml}${roadHtml}`
                : `<div class="stock-cell-sub" style="color:var(--text-secondary);margin-top:2px;">${esc(c.t1_trigger_summary || "")}</div>`
            }
            <div class="stock-cell-sub num" style="margin-top:3px;" title="9维规则合规度分（含龙虎榜/阶段/盈亏比/宏观可靠性）">
              合规 ${Number(wrScore).toFixed(0)}${rrVal > 0 ? ` · 盈亏比 1:${Number(rrVal).toFixed(1)}` : ""} · 止损 ${Number(c.execution_playbook?.hard_stop_price || c.key_levels?.stop_loss_ref || 0).toFixed(2)}
            </div>
          </td>
          <td>
            <span class="pill pill-strat">${esc(c.buy_strategy)}</span>
            ${c.t1_next_day_exit ? `<div class="stock-cell-sub" style="margin-top:3px;max-width:190px;white-space:normal;line-height:1.35;">${esc(c.t1_next_day_exit)}</div>` : ""}
          </td>
          <td class="num">
            <div class="${pctClass(c.pct_chg)}" style="font-weight:700;">${Number(c.price).toFixed(2)}</div>
            <div class="${pctClass(c.pct_chg)}" style="font-size:12px;">${fmtSigned(c.pct_chg)}</div>
          </td>
          <td class="spark-cell">${buildSparkline(c.tech?.intraday_points)}</td>
          <td class="num">
            <div>
              ${Number(c.amount_yi).toFixed(1)}亿
              ${c.volume_profile?.volume_grade ? `<span class="vol-pill ${["健康放量", "温和放量", "竞价达标"].includes(c.volume_profile.volume_grade) ? "ok" : ["爆量分歧", "天量滞涨", "竞价爆量"].includes(c.volume_profile.volume_grade) ? "warn" : "mid"}">${esc(c.volume_profile.volume_grade)}</span>` : ""}
            </div>
            <div class="stock-cell-sub">
              ${isMidday || isTail ? "折全天 " + Number(c.est_amount_yi).toFixed(1) + "亿" : "换手 " + Number(c.turnover_pct).toFixed(1) + "%"}
              ${c.volume_profile?.vol_ratio_prev1d ? " · 昨" + Number(c.volume_profile.vol_ratio_prev1d).toFixed(2) + "x" : ""}
            </div>
          </td>
          <td class="num">
            <div>${popStr}</div>
            <div class="stock-cell-sub">量比 ${Number(c.volume_ratio).toFixed(2)}</div>
          </td>
          <td class="num">
            <div class="score-cell" title="6维多日真龙共识分(稳态核心) · 综合分 = 共识(58%) + 双轨(22%) + 主线(12%) + 买点(8%)">
              <span class="score-main" style="color:#2dd4bf;">${Number(c.score.dragon_status_score || c.score.composite_score).toFixed(1)}</span>
              <span class="score-sub">综合 ${Number(c.score.composite_score).toFixed(0)} · 人 ${Number(c.score.popularity_score).toFixed(0)} · 领 ${Number(c.score.rally_score).toFixed(0)}</span>
            </div>
          </td>
        </tr>
      `;
      })
      .join("");

    const st = state.report.stats || {};
    let coDragonBoardHtml = "";
    if (state.activeTab === "core_dragons" && rows.length) {
      const themesOrdered = state.report.themes || [];
      const byTheme = new Map();
      rows.forEach((c) => {
        const tid = c.primary_theme_id || c.primary_theme_name || "other";
        if (!byTheme.has(tid)) byTheme.set(tid, []);
        byTheme.get(tid).push(c);
      });
      const groupEntries = [];
      themesOrdered.forEach((t) => {
        if (byTheme.has(t.theme_id)) {
          groupEntries.push({ theme: t, items: byTheme.get(t.theme_id) });
          byTheme.delete(t.theme_id);
        }
      });
      byTheme.forEach((items, tid) => {
        groupEntries.push({
          theme: { theme_id: tid, theme_name: items[0]?.primary_theme_name || tid, reliability_score: items[0]?.theme_reliability_score || 60, reliability_grade: items[0]?.theme_reliability_label || "🔵 景气顺风", is_mainline: false },
          items,
        });
      });
      if (groupEntries.length) {
        coDragonBoardHtml = `
          <div class="codragon-echelon-grid">
            ${groupEntries
              .map(({ theme, items }) => {
                const relScore = Number(theme.reliability_score ?? 60);
                const relGrade = theme.reliability_grade || "🔵 景气顺风";
                const relCls = relGradeClass(relGrade, relScore);
                const buyCnt = items.filter((x) => x.dragon_buy_tier === "👑 共识真龙·当下可买").length;
                const isRel = relScore >= 70 || theme.is_mainline;
                return `
                <div class="codragon-group-card ${isRel ? "reliable" : ""}">
                  <div class="codragon-group-head">
                    <div>
                      <strong>${esc(theme.theme_name)}</strong>
                      ${theme.is_mainline ? '<span class="mainline-mark" style="margin-left:4px;">主线</span>' : ""}
                      <span class="theme-rel-pill ${relCls}" style="margin-left:4px;">${esc(relGrade)} ${relScore.toFixed(0)}</span>
                    </div>
                    <span class="num flat" style="font-size:11px;">共进 ${items.length} 龙 · <b style="color:${buyCnt > 0 ? "#fef08a" : "#94a3b8"};">${buyCnt} 可买</b></span>
                  </div>
                  <div class="codragon-chips">
                    ${items
                      .map((x) => {
                        const isBuy = x.dragon_buy_tier === "👑 共识真龙·当下可买";
                        const tag =
                          x.t1_action === "🔥 今日主攻"
                            ? "🔥主攻"
                            : x.t1_action === "🎯 等回踩低吸"
                            ? "🎯低吸"
                            : x.is_limit_up
                            ? (x.limit_up_days >= 2 ? `🔒${x.limit_up_days}板` : "🔒封板")
                            : x.tradeability?.regulation_risk === "红线警戒"
                            ? "⚠️红线"
                            : "⏳等买点";
                        return `<button type="button" class="codragon-chip ${isBuy ? "buy" : "wait"}" data-code="${esc(x.code)}" title="点击查看 ${esc(x.name)} 专属上车路线图与精确买卖点">${esc(x.name)} <span>${tag}</span> <span class="num" style="opacity:0.85;">${fmtSigned(x.pct_chg, 1)}</span></button>`;
                      })
                      .join("")}
                  </div>
                </div>
              `;
              })
              .join("")}
          </div>
        `;
      }
    }

    const bannerHtml =
      state.activeTab === "core_dragons"
        ? `<div style="padding:9px 14px;background:rgba(20,184,166,0.09);border-bottom:1px solid rgba(20,184,166,0.28);font-size:12px;color:#99f6e4;">
            👑 <strong>靠谱主线共进真龙作战台（每条靠谱主线 2–4 只真龙共同前进 · 前排总有买点）</strong>：先定靠谱主线，再看每条主线的共进真龙梯队（空间龙 / 20cm先锋 / 容量中军 / 共进龙二）；点击任意真龙徽章或表格行查看专属<strong>为什么此刻不买 + 下一个上车点</strong>。
          </div>${coDragonBoardHtml}`
        : state.activeTab === "buyable"
        ? `<div style="padding:8px 14px;background:rgba(245,158,11,0.08);border-bottom:1px solid rgba(245,158,11,0.24);font-size:12px;color:#fde68a;display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:6px;">
            <span>🎯 <strong>靠谱主线 · 真龙优先铁律</strong>：当前「👑 共识真龙·当下可买」<b>${Number(st.core_buyable_count || 0)}</b> 只 · 「🔁 同主线核心替补(轻仓≤10%)」<b>${Number(st.substitute_count || 0)}</b> 只 · 低辨识度跟风补涨已自动折叠拒绝凑数。</span>
            <button id="btn-banner-jump-core" class="link-btn" type="button" style="font-size:12px;">去 👑 真龙共识池看各主线共进梯队与上车路线 →</button>
          </div>`
        : "";

    els.workspaceBody.innerHTML = `
      ${bannerHtml}
      <table class="stock-table">
        <thead>
          <tr>
            <th>#</th>
            <th>标的 / 真龙分层与底蕴</th>
            <th>主线 · 产业链可靠性与身份</th>
            <th>${isCoreTab ? "实时状态 · 为什么不买 &amp; 真龙上车路线图" : "T+1 指令 / 盘中买点状态"}</th>
            <th>买点策略 / 明日退出铁律</th>
            <th>现价 / 涨幅</th>
            <th>分时均线</th>
            <th>成交额 / 量能评级</th>
            <th>东财人气 / 量比</th>
            <th>共识 / 综合分</th>
          </tr>
        </thead>
        <tbody>${tbody}</tbody>
      </table>
    `;

    document.getElementById("btn-banner-jump-core")?.addEventListener("click", () => switchTab("core_dragons"));
    const rowMap = new Map(rows.map((r) => [r.code, r]));
    els.workspaceBody.querySelectorAll(".codragon-chip").forEach((chip) => {
      chip.addEventListener("click", () => {
        const cand = rowMap.get(chip.getAttribute("data-code"));
        if (cand) openDrawer(cand);
      });
    });
    els.workspaceBody.querySelectorAll(".btn-row-pin").forEach((btn) => {
      btn.addEventListener("click", (ev) => {
        ev.stopPropagation();
        toggleFocusLock(btn.getAttribute("data-code"), btn.getAttribute("data-action"));
      });
    });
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
      els.workspaceBody.innerHTML = '<div class="empty-state"><p class="empty-title">暂无历史扫描存档</p><p class="empty-desc">每次竞价、午盘、尾盘或收盘扫描都会自动持久化至本地 SQLite 数据库。</p></div>';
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
              <td>${h.session === "auction" ? "竞价 9:25" : h.session === "midday" ? "午盘 11:30" : h.session === "tail" ? "尾盘 14:30" : "收盘 15:00"}</td>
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

  async function renderJournal() {
    els.workspaceBody.innerHTML = '<div class="empty-state"><p class="empty-title">正在拉取历史存档选股的次日(T+1)与三日(T+3)真实走势...</p></div>';
    try {
      const src = els.selectSource?.value === "mock" ? "mock" : "live";
      const res = await fetch(`/api/reports/performance?top_k=5&source=${encodeURIComponent(src)}`);
      if (!res.ok) throw new Error(await res.text());
      const data = await res.json();
      const s = data.summary || {};
      const byStrat = data.by_strategy || [];
      const recs = data.records || [];

      if (!recs.length) {
        els.workspaceBody.innerHTML =
          '<div class="empty-state"><p class="empty-title">尚无可供验证的历史实盘选股记录</p><p class="empty-desc">每日竞价/午盘/收盘扫描后自动入库，次日即可自动拉取真实日K线统计各策略的 T+1 溢价与 T+3 胜率。</p></div>';
        return;
      }

      const fmtOptPct = (v) =>
        v === null || v === undefined ? '<span class="flat">待验证</span>' : `<span class="${pctClass(v)}">${fmtSigned(v)}</span>`;
      const fmtOptRate = (v) =>
        v === null || v === undefined ? "--" : `${Number(v).toFixed(1)}%`;

      els.workspaceBody.innerHTML = `
        <div style="padding:14px 16px;">
          <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;margin-bottom:12px;">
            <div>
              <strong style="font-size:14px;">选股绩效实盘验证账本（按已存档前 5 名核心标的真实 T+1 / T+3 走势统计）</strong>
              <div class="meta-stamp">用真实后验收益校准策略，区分「规则合规分」与「真实统计胜率」${data.used_mock_fallback ? "（当前仅含模拟演示存档）" : ""}</div>
            </div>
            <span class="meta-stamp">覆盖 ${data.report_count || 0} 份历史报告 · 共 ${s.total_picks || 0} 笔跟踪（已验证 ${s.settled_t1_count || 0} / 待次日 ${s.pending_count || 0}）</span>
          </div>

          <div class="etf-kpis" style="margin-bottom:14px;">
            <div class="kpi-cell"><label>T+1 收盘胜率</label><strong class="num">${fmtOptRate(s.t1_close_win_rate_pct)}</strong></div>
            <div class="kpi-cell"><label>T+1 冲高≥+2% 溢价率</label><strong class="num up">${fmtOptRate(s.t1_premium_win_rate_pct)}</strong></div>
            <div class="kpi-cell"><label>T+1 均收盘 / 均最高</label><strong class="num">${fmtOptPct(s.avg_t1_close_pct)} / ${fmtOptPct(s.avg_t1_high_pct)}</strong></div>
            <div class="kpi-cell"><label>T+3 均收益 / 胜率</label><strong class="num">${fmtOptPct(s.avg_t3_close_pct)} (${fmtOptRate(s.t3_win_rate_pct)})</strong></div>
            <div class="kpi-cell"><label>T+1 触及止损率</label><strong class="num down">${fmtOptRate(s.stop_hit_rate_pct)}</strong></div>
          </div>

          <h3 style="margin:0 0 8px;font-size:13px;color:var(--text-secondary);">一、按买点策略维度真实表现对比（帮助去弱留强）</h3>
          <table class="history-table" style="margin-bottom:16px;">
            <thead>
              <tr><th>买点策略</th><th>总样本 / 已验证</th><th>T+1 收盘胜率</th><th>T+1 冲高≥2%率</th><th>T+1 均收盘</th><th>T+1 均最高溢价</th><th>T+3 均收益</th><th>次日触止损率</th></tr>
            </thead>
            <tbody>
              ${byStrat
                .map(
                  (st) => `
                <tr>
                  <td><span class="pill pill-strat">${esc(st.strategy)}</span></td>
                  <td class="num">${st.total_picks} / ${st.settled_t1_count}</td>
                  <td class="num">${fmtOptRate(st.t1_close_win_rate_pct)}</td>
                  <td class="num up">${fmtOptRate(st.t1_premium_win_rate_pct)}</td>
                  <td class="num">${fmtOptPct(st.avg_t1_close_pct)}</td>
                  <td class="num">${fmtOptPct(st.avg_t1_high_pct)}</td>
                  <td class="num">${fmtOptPct(st.avg_t3_close_pct)}</td>
                  <td class="num down">${fmtOptRate(st.stop_hit_rate_pct)}</td>
                </tr>
              `
                )
                .join("")}
            </tbody>
          </table>

          <h3 style="margin:0 0 8px;font-size:13px;color:var(--text-secondary);">二、逐笔历史选股后验跟踪明细</h3>
          <table class="history-table">
            <thead>
              <tr><th>扫描日 / 时段</th><th>标的</th><th>策略 / 评级</th><th>规则合规分</th><th>基准价 / 止损</th><th>T+1 收盘</th><th>T+1 最高溢价</th><th>T+3 收盘</th><th>状态</th></tr>
            </thead>
            <tbody>
              ${recs
                .map(
                  (r) => `
                <tr>
                  <td class="num">${esc(r.trade_date)} <span class="flat">${r.session === "auction" ? "竞价" : r.session === "midday" ? "午盘" : "收盘"}</span></td>
                  <td><strong>${esc(r.name)}</strong> <span class="num flat">${esc(r.code)}</span></td>
                  <td><span class="pill pill-strat">${esc(r.buy_strategy)}</span> <span class="flat" style="font-size:11px;">${esc(r.priority_tier)}</span></td>
                  <td class="num">${Number(r.compliance_score || 0).toFixed(0)}</td>
                  <td class="num">${Number(r.entry_price).toFixed(2)} <span class="down">/ ${Number(r.stop_loss_ref).toFixed(2)}</span></td>
                  <td class="num">${fmtOptPct(r.t1_close_pct)}</td>
                  <td class="num">${fmtOptPct(r.t1_high_pct)}</td>
                  <td class="num">${fmtOptPct(r.t3_close_pct)}</td>
                  <td><span class="meta-stamp">${esc(r.status)}${r.hit_stop_t1 ? " · ⚠️触止损" : ""}</span></td>
                </tr>
              `
                )
                .join("")}
            </tbody>
          </table>
        </div>
      `;
    } catch (err) {
      els.workspaceBody.innerHTML = `<div class="empty-state"><p class="empty-title">加载绩效账本失败</p><p class="empty-desc">${esc(err.message)}</p></div>`;
    }
  }

  function renderWorkspace() {
    const showFilters = ["buyable", "core_dragons", "popularity", "rally", "benchmarks"].includes(state.activeTab);
    els.tableFilters.classList.toggle("hidden", !showFilters);

    if (state.activeTab === "history") {
      renderHistory();
      return;
    }
    if (state.activeTab === "journal") {
      renderJournal();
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
    const isAuction = state.report?.session === "auction";

    els.drawerTitleRow.innerHTML = `
      <span class="drawer-stock-name">${esc(c.name)}</span>
      <span class="num flat">${esc(c.code)}</span>
      ${renderUnifiedIdentityPill(c)}
      ${renderIntradayStatusPill(c)}
      <span class="pill pill-strat">${esc(c.buy_strategy)}</span>
      ${renderConsensusPill(c)}
    `;
    els.drawerSubtitle.textContent = `${c.board_label} · ${c.primary_theme_name} · 现价 ${Number(c.price).toFixed(2)} (${fmtSigned(c.pct_chg)}) · 成交 ${Number(c.amount_yi).toFixed(1)}亿`;

    const factorBar = (label, val, cls = "") => `
      <div class="factor-row">
        <div class="factor-head"><span>${esc(label)}</span><span class="num">${Number(val).toFixed(1)}</span></div>
        <div class="factor-track"><div class="factor-fill ${cls}" style="width:${Math.min(100, Math.max(0, val))}%"></div></div>
      </div>
    `;

    const volCls = vp
      ? ["健康放量", "温和放量", "竞价达标"].includes(vp.volume_grade)
        ? "ok"
        : ["爆量分歧", "天量滞涨", "竞价爆量"].includes(vp.volume_grade)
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
          <div class="level-box"><label>${isAuction ? "9:25 竞价成交" : "早盘30分成交"}</label><strong>${Number(isAuction ? (vp.today_amount_yi || 0) : (vp.first_30m_amount_yi || 0)).toFixed(2)}亿${isAuction ? "" : ` (${Number(vp.first_30m_share_pct || 0).toFixed(0)}%)`}</strong></div>
          <div class="level-box"><label>昨日 / 5日均额</label><strong>${Number(vp.prev_day_amount_yi || 0).toFixed(1)} / ${Number(vp.avg_5d_amount_yi || 0).toFixed(1)}亿</strong></div>
          ${
            isMidday
              ? `<div class="level-box"><label>下午补量参考</label><strong>${Number(vp.afternoon_target_yi || 0).toFixed(2)}亿</strong></div>`
              : `<div class="level-box"><label>${isAuction ? "9:25竞价达标区间" : "次日9:25竞价参考"}</label><strong>${Number(vp.next_auction_min_yi || 0).toFixed(2)}~${Number(vp.next_auction_max_yi || 0).toFixed(2)}亿</strong></div>`
          }
        </div>
        ${
          !isMidday
            ? `<div class="levels-grid num" style="margin-top:8px;grid-template-columns:1fr 1fr;">
                <div class="level-box"><label>${isAuction ? "今日" : "次日"}10:00前进攻放量锚</label><strong class="up">≥ ${Number(vp.next_30m_attack_yi || 0).toFixed(2)}亿</strong></div>
                <div class="level-box"><label>${isAuction ? "今日" : "次日"}10:00前缩量低吸锚</label><strong class="down">≤ ${Number(vp.next_30m_dip_max_yi || 0).toFixed(2)}亿</strong></div>
              </div>`
            : ""
        }
        ${vp.volume_guide ? `<div class="volume-guide-box"><strong>实盘量能标准：</strong>${esc(vp.volume_guide)}</div>` : ""}
      </div>
    `
      : "";

    const tr = c.tradeability || null;
    const pb = c.execution_playbook || null;
    const notices = (tr && tr.recent_notices) || [];
    const landmines = (tr && tr.landmine_flags) || [];
    const hasSevereNotice = notices.some((n) => n.level === "severe");
    const hasLandmineNotice = notices.some((n) => n.level === "landmine") || landmines.length > 0;

    const noticeTagMeta = (lvl) => {
      if (lvl === "severe") return { cls: "severe", lbl: "重点监管" };
      if (lvl === "landmine") return { cls: "landmine", lbl: "暗雷/减持" };
      return { cls: "abnormal", lbl: "异常波动" };
    };

    const noticesHtml = notices.length
      ? `
        <div class="notice-box ${hasSevereNotice ? "has-severe" : ""}">
          <div class="notice-box-title">
            近21日交易所官方公告 &amp; 正文排雷（东财公告源实时核验 · ${notices.length} 条）
          </div>
          ${
            landmines.length
              ? `<div class="landmine-chips" style="margin-bottom:6px;">${landmines.map((f) => `<span class="landmine-chip">💣 ${esc(f)}</span>`).join("")}</div>`
              : ""
          }
          ${notices
            .map((n) => {
              const tm = noticeTagMeta(n.level);
              return `
            <div class="notice-item">
              <span class="notice-tag ${tm.cls}">${tm.lbl}</span>
              <span class="num flat" style="flex:0 0 auto;">${esc(n.date)}</span>
              <span>${esc(n.title)}</span>
            </div>
            ${n.body_excerpt ? `<div class="notice-excerpt">正文原话：${esc(n.body_excerpt)}</div>` : ""}
          `;
            })
            .join("")}
        </div>
      `
      : "";

    const tierClass = (tier) => {
      if (tier === "S级核心焦点") return "s";
      if (tier === "A级优选执行") return "a";
      if (tier === "放弃观望") return "avoid";
      return "b";
    };

    const playbookSectionHtml = pb
      ? `
      <div class="drawer-section">
        <h3>
          精确执行卡 · 「如果-那么」3 分支决策矩阵
          <span class="tier-badge ${tierClass(pb.priority_tier)}" style="margin-left:6px;">${esc(pb.priority_tier)}</span>
        </h3>
        <div class="focus-price-strip num" style="margin-bottom:8px;">
          <div><label>精确买入区间</label><strong class="up">${Number(pb.buy_zone_low || 0).toFixed(2)} ~ ${Number(pb.buy_zone_high || 0).toFixed(2)} 元</strong></div>
          <div><label>第一止盈目标</label><strong style="color:var(--amber);">${Number(pb.take_profit_price || 0).toFixed(2)} 元</strong></div>
          <div><label>硬止损铁律价</label><strong class="down">${Number(pb.hard_stop_price || 0).toFixed(2)} 元</strong></div>
        </div>
        <div class="branch-list" style="margin-bottom:8px;">
          <div class="branch-row strong"><span class="branch-tag">强势达标</span><span>${esc(pb.open_strong_branch)}</span></div>
          <div class="branch-row normal"><span class="branch-tag">分歧回踩</span><span>${esc(pb.open_normal_branch)}</span></div>
          <div class="branch-row abort"><span class="branch-tag">直接放弃</span><span>${esc(pb.open_abort_branch)}</span></div>
        </div>
        <div class="volume-guide-box" style="margin-top:0;">
          <strong>分批仓位：</strong>${esc(pb.position_split)}<br/>
          <strong>止盈纪律：</strong>${esc(pb.take_profit_rule)}<br/>
          <strong>止损铁律：</strong>${esc(pb.hard_stop_rule)}
        </div>
      </div>
    `
      : "";

    const tradeabilitySectionHtml =
      tr && tr.checks && tr.checks.length
        ? `
      <div class="drawer-section">
        <h3>
          能否做？${tr.checks.length}维胜率与监管红线体检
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

    const deepAuditSectionHtml = `
      <div class="drawer-section">
        <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;margin-bottom:8px;">
          <h3 style="margin:0;">公告正文深度排雷 &amp; 逻辑精判（近 30 日全文）</h3>
          <button id="btn-run-deep-audit" class="btn-ghost accent" type="button" style="padding:4px 10px;font-size:12px;">
            一键深读公告与逻辑
          </button>
        </div>
        <div id="drawer-deep-audit-body" class="deep-audit-card">
          <span class="flat">点击右上角按钮，实时调取该股近 30 日交易所公告全文（含风险提示、减持、投资者关系记录、业绩预告）与 F10 主营，执行${state.aiActive ? "「AI 大模型 + 规则硬风控」" : "「内置公告正文规则引擎」"}深度排雷。</span>
        </div>
      </div>
    `;

    const lhb = c.dragon_tiger;
    const lhbSectionHtml = lhb
      ? `
      <div class="drawer-section">
        <h3>
          🐉 近 3 日龙虎榜席位拆解（${esc(lhb.trade_date)}）
          ${renderLhbPill(c)}
        </h3>
        <div class="volume-guide-box" style="margin-top:0;">
          <strong>上榜原因：</strong>${esc(lhb.explanation || "异动上榜")}<br/>
          <strong>筹码结构：</strong>${esc(lhb.seat_summary)}（总净买 <b>${lhb.net_buy_yi >= 0 ? "+" : ""}${Number(lhb.net_buy_yi).toFixed(2)} 亿</b> · 机构净买 <b>${lhb.inst_net_yi >= 0 ? "+" : ""}${Number(lhb.inst_net_yi).toFixed(2)} 亿</b> · 拉萨买席 ${lhb.lasa_buy_seats} · 量化买席 ${lhb.quant_buy_seats}）<br/>
          ${(lhb.top_buy_seats || []).length ? `<strong>买榜前排：</strong>${esc(lhb.top_buy_seats.join(" / "))}<br/>` : ""}
          ${(lhb.top_sell_seats || []).length ? `<strong>卖榜前排：</strong>${esc(lhb.top_sell_seats.join(" / "))}` : ""}
        </div>
      </div>
    `
      : "";

    const catSectionHtml = c.catalyst_thesis
      ? `
      <div class="drawer-section">
        <h3>
          🧠 主线催化纯度与证伪红线 ${renderCatalystGradePill(c)}
        </h3>
        <div class="volume-guide-box" style="margin-top:0;">
          <strong>逻辑纯度研判：</strong>${esc(c.catalyst_thesis)}<br/>
          ${c.catalyst_falsification ? `<strong>证伪红线：</strong><span style="color:#fca5a5;">${esc(c.catalyst_falsification)}</span>` : ""}
        </div>
      </div>
    `
      : "";

    const roadmapSectionHtml =
      c.dragon_roadmap || c.why_not_buy_now || c.theme_reliability_note
        ? `
      <div class="drawer-section">
        <h3>
          🗺️ 真龙上车作战路线图 × 题材宏观可靠性
          ${renderDragonTierPill(c)}
          ${renderChainReliabilityPill(c)}
        </h3>
        <div style="display:flex;flex-direction:column;gap:6px;">
          ${c.why_not_buy_now ? `<div class="why-not-line" style="font-size:12px;">⏳ <strong>为什么此刻不买：</strong>${esc(c.why_not_buy_now)}</div>` : ""}
          ${c.dragon_roadmap ? `<div class="roadmap-box" style="margin-top:0;font-size:12px;"><strong>🎯 这条龙怎么买：</strong>${esc(c.dragon_roadmap)}</div>` : ""}
          ${c.theme_reliability_note ? `<div style="font-size:11.5px;color:var(--text-secondary);"><strong>🌍 题材宏观顺逆风：</strong>${esc(c.theme_reliability_note)}</div>` : ""}
        </div>
      </div>
    `
        : "";

    els.drawerContent.innerHTML = `
      ${roadmapSectionHtml}
      ${playbookSectionHtml}
      ${lhbSectionHtml}
      ${catSectionHtml}
      ${tradeabilitySectionHtml}
      ${deepAuditSectionHtml}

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
        <h3>关键均线与技术支撑位</h3>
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
        <h3>6维多日真龙共识与双轨评分拆解（共识 ${Number(sc.dragon_status_score || 0).toFixed(1)} · 综合 ${Number(sc.composite_score).toFixed(1)} · 共振 ${Number(sc.theme_resonance_score).toFixed(1)} · 风险 -${Number(sc.risk_penalty).toFixed(1)}）</h3>
        <div style="margin-bottom:10px;padding:10px 12px;border-radius:8px;background:rgba(20,184,166,0.08);border:1px solid rgba(20,184,166,0.26);">
          <div class="score-group-title" style="margin-bottom:4px;">
            <span>👑 6维多日真龙共识分（${esc(sc.dragon_regime_mode || "均衡主升")} · ~90%慢变量多日共识 + 10%当日健康度）</span>
            <span class="num" style="color:#2dd4bf;">${Number(sc.dragon_status_score || 0).toFixed(1)}</span>
          </div>
          <div class="factor-track"><div class="factor-fill" style="width:${Math.min(100, Math.max(0, sc.dragon_status_score || 0))}%;background:linear-gradient(90deg,#14b8a6,#2dd4bf);"></div></div>
          <div class="consensus-6d-grid">
            ${factorBar(`① 多日超额与持久(20日RPS ${fmtSigned(tech.rps_20d_pct || tech.ret_20d_pct || 0, 1)})`, sc.multi_rps_score || 0)}
            ${factorBar(`② 多日资金统治力(5d/20d ${Number(tech.amt_5d_to_20d_ratio || 1).toFixed(2)}x)`, sc.capital_dom_score || 0)}
            ${factorBar(`③ 10日空间与抗跌(高${Math.max(c.max_lbc_10d || 0, c.max_lbc_5d || 0)}板·抗跌${tech.resilience_days_10d || 0}次)`, sc.space_resilience_score || 0)}
            ${factorBar("④ 龙虎榜与席位筹码质量", sc.seat_quality_score || 0)}
            ${factorBar("⑤ 产业正宗度与跨日催化锚", sc.purity_catalyst_score || 0)}
            ${factorBar("⑥ 当日健康度校验(仅占~10%)", sc.today_health_score || 0, "rally")}
          </div>
          <div class="slow-telemetry-strip num" style="margin-top:8px;">
            <span>5日超额 <b>${fmtSigned(tech.rps_5d_pct || 0, 1)}</b></span>
            <span>10日超额 <b>${fmtSigned(tech.rps_10d_pct || 0, 1)}</b></span>
            <span>MA10站稳 <b>${tech.days_above_ma10_20d || 0}/20日</b></span>
            <span>近10日强势 <b>${tech.strong_days_10d || 0}天</b></span>
            ${c.theme_amt_share_pct > 0 ? `<span>主线吸金占比 <b>${Number(c.theme_amt_share_pct).toFixed(1)}%</b></span>` : ""}
          </div>
        </div>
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

    // Wire Deep Audit button inside drawer
    const auditBtn = document.getElementById("btn-run-deep-audit");
    const auditBody = document.getElementById("drawer-deep-audit-body");
    if (auditBtn && auditBody && state.report) {
      auditBtn.addEventListener("click", async () => {
        auditBtn.disabled = true;
        auditBtn.textContent = "正在深读正文...";
        auditBody.innerHTML = '<span class="flat">正在拉取近 30 日交易所官方公告全文并执行排雷分析...</span>';
        try {
          const resp = await fetch("/api/ai/analyze-stock", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ report_id: state.report.report_id, code: c.code }),
          });
          if (!resp.ok) throw new Error((await resp.text()) || `HTTP ${resp.status}`);
          const d = await resp.json();
          const a = d.audit;
          const lmCls =
            a.landmine_level === "存在实质利空"
              ? "danger"
              : a.landmine_level === "需警惕暗雷"
              ? "near"
              : "safe";
          auditBody.innerHTML = `
            <div class="deep-audit-header">
              <span class="reg-tag ${lmCls}" style="margin-left:0;font-size:11px;padding:2px 7px;">${esc(a.landmine_level)}</span>
              <span class="pill pill-strat">${esc(a.theme_purity)}</span>
              <span class="meta-stamp" style="margin-left:auto;">${esc(a.model_name)} · 核验 ${a.notice_count || 0} 份正文</span>
            </div>
            ${
              (a.landmine_flags || []).length
                ? `<div class="landmine-chips" style="margin-bottom:8px;">${a.landmine_flags.map((f) => `<span class="landmine-chip">💣 ${esc(f)}</span>`).join("")}</div>`
                : ""
            }
            ${a.warning_note ? `<div style="color:#fcd34d;font-size:11px;margin-bottom:6px;">${esc(a.warning_note)}</div>` : ""}
            <div style="margin-bottom:6px;"><strong>公告正文关键实话：</strong>
              <ul class="bullet-list" style="margin-top:4px;font-size:12px;">
                ${(a.notice_digest || []).map((x) => `<li>${esc(x)}</li>`).join("")}
              </ul>
            </div>
            <div style="margin-bottom:4px;"><strong>上涨核心驱动：</strong><span style="color:var(--text-secondary);">${esc(a.bull_case)}</span></div>
            <div style="margin-bottom:6px;"><strong>最大隐蔽风险：</strong><span style="color:#fcd34d;">${esc(a.bear_risk)}</span></div>
            <div class="volume-guide-box" style="margin-top:4px;"><strong>实战锦囊：</strong>${esc(a.tactical_advice)}</div>
          `;
          auditBtn.textContent = "重新深读";
          auditBtn.disabled = false;
        } catch (err) {
          auditBody.innerHTML = `<span style="color:#fca5a5;">深度剖析失败：${esc(err.message)}</span>`;
          auditBtn.textContent = "重试深读";
          auditBtn.disabled = false;
        }
      });
    }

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

  function renderActionGate(report) {
    const el = els.stockActionGate;
    if (!el) return;
    const gate = report?.sentiment?.action_gate;
    if (!gate || !gate.headline) {
      el.classList.add("hidden");
      return;
    }
    el.classList.remove("hidden", "green", "amber", "red");
    el.classList.add(gate.gate_color || "amber");

    const relayPillCls = gate.allow_chase_relay ? "good" : "danger";
    const nucCls = (gate.high_board_nuclear_count || 0) > 0 ? "danger" : "good";
    const contCls =
      gate.mainline_continuity === "主线连续发酵"
        ? "good"
        : gate.mainline_continuity === "常规轮动"
        ? "warn"
        : "danger";

    el.innerHTML = `
      <div class="gate-top-row">
        <div class="gate-headline">${esc(gate.headline)}</div>
        <div class="gate-meta-pills num">
          <span class="gate-pill ${gate.gate_color === "green" ? "good" : gate.gate_color === "red" ? "danger" : "warn"}">总闸：${esc(gate.gate_level)} · 总仓上限 ${Number(gate.max_total_position_pct || 0)}%</span>
          <span class="gate-pill ${relayPillCls}">${gate.allow_chase_relay ? "✓ 允许前排换手接力" : "✗ 禁止高位追涨接力"}</span>
          <span class="gate-pill ${nucCls}">高标核按钮：${Number(gate.high_board_nuclear_count || 0)} 家</span>
          <span class="gate-pill ${contCls}">持续性：${esc(gate.mainline_continuity || "常规轮动")}</span>
          ${gate.macro_risk_appetite_hint ? `<span class="gate-pill warn">跨资产风偏：${esc(gate.macro_risk_appetite_hint)}</span>` : ""}
        </div>
      </div>
      <div class="gate-rule-line"><strong>操作纪律：</strong>${esc(gate.execution_rule)}</div>
      ${
        (gate.reasons || []).length
          ? `<div class="gate-reasons-list">${gate.reasons.map((r) => `<span class="gate-reason-chip">${esc(r)}</span>`).join("")}</div>`
          : ""
      }
    `;
  }

  function renderT1WindowStrip(report) {
    const el = els.t1WindowStrip;
    if (!el) return;
    const hint = report?.t1_window_hint || "";
    const etfHint = report?.etf_synergy_hint || "";
    if (!hint && !etfHint) {
      el.classList.add("hidden");
      return;
    }
    el.classList.remove("hidden");
    const st = report.stats || {};
    const statPills = `
      <div style="display:flex;gap:6px;flex-wrap:wrap;" class="num">
        <span class="t1-action-pill attack">🔥 今日主攻 ${Number(st.t1_attack_count || 0)}</span>
        <span class="t1-action-pill dip">🎯 等回踩 ${Number(st.t1_dip_count || 0)}</span>
        <span class="t1-action-pill avoid">🚫 已折叠淘汰 ${Number(st.t1_avoid_count || 0)}</span>
      </div>
    `;
    const etfHtml = etfHint
      ? `
        <div class="etf-synergy-row">
          <span>${esc(etfHint)}</span>
          <button id="btn-jump-etf-synergy" class="btn-ghost accent" type="button" style="padding:3px 10px;font-size:11.5px;white-space:nowrap;">切换至 ETF 波段 →</button>
        </div>
      `
      : "";
    el.innerHTML = `
      <div class="t1-window-row">
        <span>${esc(hint)}</span>
        ${statPills}
      </div>
      ${etfHtml}
    `;
    document.getElementById("btn-jump-etf-synergy")?.addEventListener("click", () => {
      document.getElementById("btn-mode-etf")?.click();
    });
  }

  function renderStockCatalystPanel(report) {
    const sec = els.stockCatalystSection;
    const body = els.stockCatalystBody;
    const meta = els.stockCatalystMeta;
    if (!sec || !body) return;
    const brief = report?.dragon_brief;
    if (!brief) {
      sec.classList.add("hidden");
      return;
    }
    sec.classList.remove("hidden");
    const isLlm = brief.mode === "llm";
    if (meta) {
      meta.textContent = `${isLlm ? "🧠 大模型 T+1 减法裁判" : "⚙️ 跨源要闻与龙虎榜规则裁判"}（${brief.model_name || ""} · ${brief.generated_at || ""}）`;
    }

    const sustCls =
      brief.mainline_sustainability === "中期强主线"
        ? "mid"
        : brief.mainline_sustainability === "阶段事件催化"
        ? "cat"
        : "short";

    const finalPicks = brief.t1_final_picks || [];
    const skipReasons = brief.t1_skip_reasons || [];
    const refereeHtml = `
      <div class="t1-referee-box">
        <div style="display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:6px;">
          <strong style="font-size:12.5px;color:#7dd3fc;">🎯 T+1 减法裁判 · 今日最值得出手的 ${finalPicks.length} 枪（上限 2 枪，宁缺毋滥）</strong>
          ${brief.t1_next_day_plan ? `<span style="font-size:11px;color:var(--text-secondary);">${esc(brief.t1_next_day_plan)}</span>` : ""}
        </div>
        ${
          finalPicks.length
            ? `<div class="t1-gun-grid">${finalPicks
                .map(
                  (g, i) => `
              <div class="t1-gun-card">
                <div style="display:flex;align-items:center;justify-content:space-between;gap:6px;margin-bottom:4px;">
                  <strong>第 ${i + 1} 枪：${esc(g.name)} <span class="num flat" style="font-size:11px;">${esc(g.code)}</span></strong>
                  <span class="t1-action-pill attack">${esc(g.action || "🔥 今日主攻")}</span>
                </div>
                <div style="color:var(--text);margin-bottom:3px;"><strong>买区：</strong><span class="num up">${esc(g.buy_zone || "--")}</span> · ${esc(g.reason || "")}</div>
                <div style="color:#fecaca;font-size:11.5px;"><strong>明日退出：</strong>${esc(g.next_day_exit || "")}</div>
              </div>
            `
                )
                .join("")}</div>`
            : `<div style="margin-top:6px;font-size:12px;color:#fde68a;">今日主攻枪 = 0：无同时满足「非红灯 + 优选可做 + 正宗前排」的高胜率目标，建议耐心等回踩买区或切 ETF 波段！</div>`
        }
        ${
          skipReasons.length
            ? `<div class="t1-skip-list"><strong style="color:var(--muted);">宁可错过理由：</strong>${skipReasons
                .map((r) => `<span class="t1-skip-chip">${esc(r)}</span>`)
                .join("")}</div>`
            : ""
        }
      </div>
    `;

    const newsHtml = (brief.news_headlines || []).length
      ? `
        <div class="macro-news-strip">
          ${brief.news_headlines
            .slice(0, 6)
            .map(
              (n) =>
                `<span class="macro-news-chip" title="${esc(n.summary || n.title || "")}">[${esc(n.time || "")} ${esc(n.category || "")}] ${esc(n.title || "")}</span>`
            )
            .join("")}
        </div>
      `
      : "";

    const risksHtml = (brief.key_risks || []).length
      ? `<div style="margin-top:8px;font-size:12px;color:#fca5a5;"><strong>⚠️ 核心防坑警示：</strong>${esc(brief.key_risks.join(" ｜ "))}</div>`
      : "";

    const warnHtml = brief.warning_note
      ? `<div style="margin-top:6px;font-size:12px;color:var(--amber);">${esc(brief.warning_note)}</div>`
      : "";

    const macroVerdicts = brief.theme_reliability_verdicts || [];
    const macroEnvHtml =
      brief.macro_environment_summary || macroVerdicts.length
        ? `
      <div class="macro-verdict-strip">
        ${brief.macro_environment_summary ? `<div><strong>🌍 宏观/地缘题材可靠性定调：</strong>${esc(brief.macro_environment_summary)}</div>` : ""}
        ${brief.subchain_bias?.note ? `<div style="margin-top:3px;font-size:11.5px;color:#99f6e4;"><strong>🔗 产业链顺逆风对比：</strong>${esc(brief.subchain_bias.note)}</div>` : ""}
        ${
          macroVerdicts.length
            ? `<div class="macro-theme-chips">${macroVerdicts
                .map((tv) => {
                  const sc = Number(tv.reliability_score || 60);
                  const cls = relGradeClass(tv.stance || "", sc);
                  return `<span class="theme-rel-pill ${cls}" title="${esc(tv.reason || "")}">${esc(tv.theme_name || tv.theme_id)} · ${esc(tv.stance || "")} (${sc.toFixed(0)})</span>`;
                })
                .join("")}</div>`
            : ""
        }
      </div>
    `
        : "";

    body.innerHTML = `
      <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:6px;">
        <span class="macro-sust-pill ${sustCls}">主线持续性定调：${esc(brief.mainline_sustainability || "结构轮动")}</span>
        <span style="font-size:13px;color:var(--text);">${esc(brief.market_catalyst_verdict || "")}</span>
      </div>
      ${macroEnvHtml}
      ${refereeHtml}
      ${risksHtml}
      ${newsHtml}
      ${warnHtml}
    `;
  }

  function renderFocusCards(report) {
    const sec = document.getElementById("focus-picks-section");
    const grid = document.getElementById("focus-picks-grid");
    const meta = document.getElementById("focus-picks-meta");
    const regBadge = els.dragonRegimeBadge;
    if (!sec || !grid) return;

    if (regBadge) {
      if (report.dragon_regime_label) {
        regBadge.textContent = report.dragon_regime_label;
        regBadge.classList.remove("hidden");
      } else {
        regBadge.classList.add("hidden");
      }
    }

    const gate = report?.sentiment?.action_gate || {};
    const isRedGate = gate.gate_color === "red";
    const playable = (report.buyable_picks || []).filter(
      (c) =>
        !isEliminatedCandidate(c) &&
        (c.t1_action || "") !== "👀 只看不买(风向标)" &&
        (c.tradeability?.verdict || "") !== "建议放弃" &&
        (c.execution_playbook?.priority_tier || "") !== "真龙观察(不追)"
    );
    const attackPicks = playable.filter((c) => c.t1_action === "🔥 今日主攻");
    const corePlayableCnt = playable.filter((c) => c.dragon_buy_tier === "👑 共识真龙·当下可买" || c.is_core_dragon).length;
    const subPlayableCnt = playable.filter((c) => (c.dragon_buy_tier || "").startsWith("🔁")).length;

    // Gate 1 Red-Light Protection: NEVER force weak stocks into Focus Cards on a red-light crash day!
    if (isRedGate && !attackPicks.length) {
      sec.classList.remove("hidden");
      if (meta) {
        meta.textContent = `🔴 行情红灯保护生效 · 今日主攻 0 只 · 总仓上限 ${Number(gate.max_total_position_pct || 0)}%`;
      }
      grid.innerHTML = `
        <div class="red-gate-empty-card">
          <h3>🔴 今日行情总闸亮红灯：今日主攻 0 只，建议空仓防守（绝不矮子拔将军硬追！）</h3>
          <p>${esc(gate.execution_rule || "当前处于退潮/冰点或高标核按钮负反馈周期，请管住手等待情绪出清后再出手。")}</p>
        </div>
      `;
      return;
    }

    const pinnedPool = playable.filter((c) => c.focus_locked);
    const organicPool = playable.filter((c) => !c.focus_locked);
    const top3 = [...pinnedPool, ...organicPool].slice(0, 3);
    if (!top3.length) {
      sec.classList.remove("hidden");
      if (meta) {
        meta.textContent = `👑 共识真龙可买 0 只 · 严格拒绝后排跟风凑数`;
      }
      grid.innerHTML = `
        <div class="red-gate-empty-card" style="border-color:rgba(20,184,166,0.45);background:rgba(20,184,166,0.08);">
          <h3 style="color:#5eead4;">👑 当前主线真龙均在封板/偏高/风控区 · 今日宁可空仓等待真龙分歧，绝不拿后排跟风凑数！</h3>
          <p style="color:#cbd5e1;">能买龙就买龙，退潮期后排跟风最先掉队。建议点下方按钮直接查看「👑 真龙共识池」中每条真龙的专属上车路线图（开板回封 / 次日竞价弱转强 / 回踩 MA5 低吸价），或切至 ETF 波段。</p>
          <button id="btn-focus-jump-core" class="btn-ghost accent" type="button" style="margin-top:8px;">查看 👑 真龙共识池 · 每条龙上车路线图 →</button>
        </div>
      `;
      document.getElementById("btn-focus-jump-core")?.addEventListener("click", () => switchTab("core_dragons"));
      return;
    }

    const dipCnt = playable.filter((c) => c.t1_action === "🎯 等回踩低吸").length;
    if (meta) {
      const pinNote = pinnedPool.length ? ` · 📌 手动置顶 ${pinnedPool.length} 只` : "";
      meta.textContent = `👑 真龙可买 ${corePlayableCnt} · 🔁 核心替补 ${subPlayableCnt} · 🔥 主攻 ${attackPicks.length} · 🎯 低吸 ${dipCnt}${pinNote}`;
    }

    const cardCls = (c) => {
      if (c.t1_action === "🔥 今日主攻") return "tier-s";
      if (c.tradeability?.verdict === "优选可做") return "tier-a";
      return "";
    };

    grid.innerHTML = top3
      .map((c, idx) => {
        const pb = c.execution_playbook || {};
        const tr = c.tradeability || {};
        const lm = tr.landmine_flags || [];
        const idBadge = renderUnifiedIdentityPill(c);
        const tierBadge = renderDragonTierPill(c);
        const chainBadge = renderChainReliabilityPill(c);
        const intradayBadge = renderIntradayStatusPill(c);
        const slowTel = renderSlowTelemetry(c);
        const t1Badge = renderT1ActionPill(c);
        const consBadge = renderConsensusPill(c);
        const stageBadge = renderLifecyclePill(c);
        const lhbBadge = renderLhbPill(c);
        const catBadge = renderCatalystGradePill(c);
        const rrVal = pb.risk_reward_ratio || tr.risk_reward_ratio || 0;
        const passedDragon = (c.consensus_tag || "").startsWith("🔥");
        const peakLbc = Math.max(c.max_lbc_10d || 0, c.max_lbc_5d || 0);
        const peakTxt = peakLbc >= 2 ? ` · 近10日${peakLbc}板` : "";
        const isManual = Boolean(c.focus_locked);
        const lockBadge = isManual
          ? `<span class="lock-badge manual">${esc(c.focus_lock_note || "📌 手动锁定")}</span>`
          : "";
        return `
          <div class="focus-card ${cardCls(c)}" data-focus-code="${esc(c.code)}">
            <div class="focus-card-head">
              <div>
                <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;">
                  ${t1Badge}
                  <strong style="font-size:15px;">#${idx + 1} ${esc(c.name)}</strong>
                  <span class="num flat" style="font-size:11px;">${esc(c.code)}</span>
                  ${tierBadge}
                  ${intradayBadge}
                  ${lockBadge}
                </div>
                ${slowTel}
                <div style="display:flex;align-items:center;gap:4px;flex-wrap:wrap;margin-top:4px;">
                  ${chainBadge}
                  ${idBadge}
                  ${stageBadge}
                  ${lhbBadge}
                  ${catBadge}
                  ${consBadge}
                </div>
                <div class="stock-cell-sub" style="margin-top:3px;">
                  ${esc(c.primary_theme_name)} · ${esc(c.buy_strategy)}${esc(peakTxt)}${rrVal > 0 ? ` · 盈亏比 1:${Number(rrVal).toFixed(1)}` : ""}
                </div>
              </div>
              <div class="num" style="text-align:right;">
                <div class="${pctClass(c.pct_chg)}" style="font-weight:700;font-size:14px;">${Number(c.price).toFixed(2)} (${fmtSigned(c.pct_chg)})</div>
                <div class="stock-cell-sub" title="6维多日真龙共识分（~90%慢变量） · 合规分=9维风控分">共识 <b style="color:#2dd4bf;">${Number(c.score?.dragon_status_score || 0).toFixed(0)}</b> · 合规 <b>${Number(tr.win_rate_score || 0).toFixed(0)}</b></div>
              </div>
            </div>

            ${c.dragon_roadmap ? `<div class="roadmap-box" style="margin-top:0;margin-bottom:7px;"><strong>🗺️ 上车路线：</strong>${esc(c.dragon_roadmap)}</div>` : (c.t1_trigger_summary ? `<div style="font-size:12px;color:#7dd3fc;background:rgba(14,165,233,0.10);border:1px solid rgba(56,189,248,0.28);border-radius:6px;padding:6px 9px;margin-bottom:7px;"><strong>买点触发：</strong>${esc(c.t1_trigger_summary)}</div>` : "")}

            <div class="focus-price-strip num">
              <div><label>精确买入区间</label><strong class="up">${Number(pb.buy_zone_low || 0).toFixed(2)}~${Number(pb.buy_zone_high || 0).toFixed(2)}</strong></div>
              <div><label>第一止盈 (1:${Number(rrVal || 0).toFixed(1)})</label><strong style="color:var(--amber);">${Number(pb.take_profit_price || 0).toFixed(2)}</strong></div>
              <div><label>${esc(c.key_levels?.stop_loss_rule_tag ? c.key_levels.stop_loss_rule_tag.split("(")[0] : "硬止损价")}</label><strong class="down">${Number(pb.hard_stop_price || 0).toFixed(2)}</strong></div>
            </div>

            ${c.t1_next_day_exit ? `<div class="t1-exit-box"><strong>T+1 明日退出铁律：</strong>${esc(c.t1_next_day_exit)}</div>` : ""}

            <div class="branch-list">
              <div class="branch-row strong"><span class="branch-tag">强势</span><span>${esc(pb.open_strong_branch || c.action_plan)}</span></div>
              <div class="branch-row normal"><span class="branch-tag">回踩</span><span>${esc(pb.open_normal_branch || "")}</span></div>
              <div class="branch-row abort"><span class="branch-tag">放弃</span><span>${esc(pb.open_abort_branch || "")}</span></div>
            </div>

            <div class="landmine-chips">
              ${
                passedDragon
                  ? `<span class="landmine-chip clean">🔥 公告分歧已渡劫转一致（强承接认证）</span>`
                  : lm.length
                  ? lm.map((f) => `<span class="landmine-chip">💣 ${esc(f)}</span>`).join("")
                  : `<span class="landmine-chip clean">✓ 近21日公告正文无减持/辟谣暗雷</span>`
              }
              <span class="reg-tag ${regTagClass(tr.regulation_risk)}" style="margin-left:0;">${esc(tr.regulation_risk || "监管安全")}</span>
            </div>

            <div class="focus-card-actions">
              <button class="btn-ghost btn-focus-pin" data-code="${esc(c.code)}" data-action="${isManual ? "unpin" : "pin"}" type="button" style="padding:4px 9px;font-size:12px;">${isManual ? "🔓 取消置顶" : "📌 手动置顶"}</button>
              <button class="btn-ghost btn-focus-detail" data-code="${esc(c.code)}" type="button" style="padding:4px 10px;font-size:12px;">6维共识 &amp; 龙虎榜</button>
              <button class="btn-ghost accent btn-focus-watch" data-code="${esc(c.code)}" type="button" style="padding:4px 10px;font-size:12px;">+ 送入盯盘</button>
            </div>
          </div>
        `;
      })
      .join("");

    sec.classList.remove("hidden");

    const map = new Map(top3.map((x) => [x.code, x]));
    grid.querySelectorAll(".btn-focus-pin").forEach((btn) => {
      btn.addEventListener("click", (ev) => {
        ev.stopPropagation();
        toggleFocusLock(btn.getAttribute("data-code"), btn.getAttribute("data-action"));
      });
    });
    grid.querySelectorAll(".btn-focus-detail").forEach((btn) => {
      btn.addEventListener("click", (ev) => {
        ev.stopPropagation();
        const item = map.get(btn.getAttribute("data-code"));
        if (item) openDrawer(item);
      });
    });
    grid.querySelectorAll(".btn-focus-watch").forEach((btn) => {
      btn.addEventListener("click", async (ev) => {
        ev.stopPropagation();
        const code = btn.getAttribute("data-code");
        if (!code || !state.report) return;
        btn.disabled = true;
        btn.textContent = "加入中...";
        try {
          const r = await fetch("/api/monitor/add-from-report", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ report_id: state.report.report_id, code }),
          });
          if (!r.ok) throw new Error(await r.text());
          const d = await r.json();
          btn.textContent = `已入盯盘(${d.total})`;
          if (typeof window.__refreshWatchBadge === "function") window.__refreshWatchBadge(d.total);
        } catch {
          btn.textContent = "加入失败";
          btn.disabled = false;
        }
      });
    });
  }

  function applyReport(report) {
    state.report = report;
    state.session = report.session;
    syncSessionButtons();
    window.__activeStockReportId = report.report_id;

    const cleanBuyable = (report.buyable_picks || []).filter((c) => !isEliminatedCandidate(c)).length;
    els.cntBuyable.textContent = cleanBuyable;
    if (els.cntCoreDragons) els.cntCoreDragons.textContent = (report.core_dragons || []).length;
    els.cntPopularity.textContent = (report.popularity_leaders || []).length;
    els.cntRally.textContent = (report.rally_leaders || []).length;
    els.cntBenchmarks.textContent = (report.benchmarks || []).length;
    els.cntLadder.textContent = (report.ladder || []).length;

    els.btnExportMd.disabled = false;
    els.btnExportHtml.disabled = false;
    const sendBtn = document.getElementById("btn-send-to-monitor");
    if (sendBtn) sendBtn.disabled = false;

    renderIndices(report.indices);
    renderActionGate(report);
    renderT1WindowStrip(report);
    renderSentiment(report);
    renderThemes(report.themes);
    renderNotes(report.summary_notes);
    renderStockCatalystPanel(report);
    renderFocusCards(report);
    populateStrategyFilter(report);
    renderWorkspace();
  }

  async function runStockAiCatalyst(forceRefresh = true) {
    if (!state.report) {
      setStatus("请先执行一次个股扫描，再触发 AI T+1 减法裁判。", true);
      return;
    }
    if (state.aiCatalystLoading) return;
    state.aiCatalystLoading = true;
    const origTxt = els.btnRunStockAiCatalyst ? els.btnRunStockAiCatalyst.textContent : "";
    if (els.btnRunStockAiCatalyst) {
      els.btnRunStockAiCatalyst.disabled = true;
      els.btnRunStockAiCatalyst.textContent = "🧠 裁判中...";
    }
    setStatus("正在结合最新财经要闻、龙虎榜席位与 T+1 赔率结构，调用 AI 执行每日 0–2 枪减法裁判...");
    try {
      const resp = await fetch("/api/stock/ai-catalyst", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          report_id: state.report.report_id,
          force_refresh: Boolean(forceRefresh),
        }),
      });
      if (!resp.ok) throw new Error((await resp.text()) || `HTTP ${resp.status}`);
      const data = await resp.json();
      if (data.report) applyReport(data.report);
      const brief = data.brief || data.report?.dragon_brief;
      if (brief && brief.mode === "llm") {
        setStatus(
          `AI T+1 减法裁判完成（${brief.model_name || "LLM"}${data.cached ? " · 复用缓存" : ""}）：主线持续性【${brief.mainline_sustainability}】，精选出 ${(brief.t1_final_picks || []).length} 枪主攻。`
        );
      } else if (!data.active_llm) {
        setStatus(
          "已刷新【实时要闻 + 龙虎榜 + T+1 规则裁判】基线。如需大模型深度做减法，请点击「配置模型」接入 DeepSeek / 通义千问或本地 Ollama。"
        );
      } else if (brief?.warning_note) {
        setStatus(`AI 裁判已降级至规则引擎：${brief.warning_note}`, true);
      }
    } catch (err) {
      setStatus(`AI T+1 裁判失败：${err.message}`, true);
    } finally {
      state.aiCatalystLoading = false;
      if (els.btnRunStockAiCatalyst) {
        els.btnRunStockAiCatalyst.disabled = false;
        els.btnRunStockAiCatalyst.textContent = origTxt || "🧠 AI T+1 减法裁判";
      }
    }
  }

  function syncSessionButtons() {
    els.btnAuction?.classList.toggle("active", state.session === "auction");
    els.btnMidday.classList.toggle("active", state.session === "midday");
    els.btnTail?.classList.toggle("active", state.session === "tail");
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
        ? state.session === "auction"
          ? "正在采集盘前/9:25 集合竞价定价、昨板高标核按钮、龙虎榜席位、官方公告排雷与 65 日 K 线，约需 8-14 秒..."
          : state.session === "tail"
          ? "正在执行 14:30 T+1 黄金尾盘确认扫描：核验全天均线承接、剔除尾盘偷袭诱多并结合 65 日筹码压力与龙虎榜..."
          : "正在并行采集东财五池 / 龙虎榜席位排雷 / 官方交易所公告全文 / F10概念 / 腾讯+新浪双源分时与 65 日 K 线，约需 8-14 秒..."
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
      const gateLv = data.report.sentiment?.action_gate?.gate_level || "精选试错";
      setStatus(
        `扫描完成（${data.report.trade_date} ${data.report.session_label} · 总闸【${gateLv}】）：🔥今日主攻 ${st.t1_attack_count || 0} 只 · 🎯等回踩 ${st.t1_dip_count || 0} 只 · 已自动折叠淘汰/杂毛 ${st.t1_avoid_count || 0} 只。`
      );
      if (src === "live" && state.aiActive) {
        runStockAiCatalyst(false);
      }
    } catch (err) {
      setStatus(`扫描失败：${err.message}`, true);
    } finally {
      state.loading = false;
      els.btnScan.disabled = false;
      els.btnScan.querySelector(".btn-label").textContent = "立即扫描";
    }
  }

  // Optional AI LLM Settings Modal (with Per-Provider Profile Memory & Auto-Save!)
  let aiPresets = {};
  let aiProfiles = {};
  let aiAutoSaveTimer = null;
  let aiCurrentProvider = "deepseek";
  let aiModalHydrating = false;

  function syncAiDot(active) {
    state.aiActive = Boolean(active);
    const dot = document.getElementById("ai-status-dot");
    if (dot) dot.classList.toggle("active", state.aiActive);
  }

  function applyProviderProfileToInputs(prov) {
    const prof = aiProfiles[prov] || {};
    const preset = aiPresets[prov] || {};
    const elUrl = document.getElementById("ai-base-url");
    const elMod = document.getElementById("ai-model");
    const elKey = document.getElementById("ai-api-key");
    const elSt = document.getElementById("ai-key-status");
    if (elUrl) elUrl.value = prof.base_url || preset.base_url || "";
    if (elMod) elMod.value = prof.model || preset.model || "";
    if (elKey) elKey.value = "";
    if (elSt) {
      if (prov === "ollama") {
        elSt.textContent = "本地 Ollama 零费用离线运行，API Key 可留空";
      } else if (prof.has_api_key) {
        elSt.textContent = `✓ 已自动记住 ${prov} 本地密钥（${prof.api_key_masked}），留空即自动沿用`;
      } else {
        elSt.textContent = `当前 ${prov} 尚未保存密钥（输入后自动保存，不填则降级内置规则引擎）`;
      }
    }
  }

  async function saveAiConfigRequest({ silent = false, providerOverride = null, clearKey = false } = {}) {
    const msg = document.getElementById("ai-modal-msg");
    const prov = providerOverride || document.getElementById("ai-provider")?.value || "deepseek";
    const keyInput = document.getElementById("ai-api-key");
    const payload = {
      enabled: Boolean(document.getElementById("ai-enabled")?.checked),
      provider: prov,
      base_url: document.getElementById("ai-base-url")?.value || "",
      model: document.getElementById("ai-model")?.value || "",
      api_key: clearKey ? "" : (keyInput?.value || ""),
      clear_api_key: Boolean(clearKey),
    };
    try {
      const res = await fetch("/api/ai/config", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      if (!res.ok) throw new Error(await res.text());
      const d = await res.json();
      aiPresets = d.presets || aiPresets;
      aiProfiles = d.profiles || aiProfiles;
      aiCurrentProvider = d.provider || prov;
      syncAiDot(d.active_llm);
      if (keyInput && payload.api_key) keyInput.value = "";
      const elSt = document.getElementById("ai-key-status");
      if (elSt && !providerOverride) {
        if (d.provider === "ollama") {
          elSt.textContent = "本地 Ollama 零费用离线运行，API Key 可留空";
        } else if (d.has_api_key) {
          elSt.textContent = `✓ 已自动保存 ${d.provider} 本地密钥（${d.api_key_masked}），留空即自动沿用`;
        } else {
          elSt.textContent = `当前 ${d.provider} 尚未保存密钥（不填则自动使用零费用内置规则引擎）`;
        }
      }
      if (msg) {
        const nowHm = new Date().toTimeString().slice(0, 8);
        if (clearKey) {
          msg.textContent = `✓ 已清除 ${d.provider} 密钥并自动保存（${nowHm}）。`;
        } else if (silent) {
          msg.textContent = d.active_llm
            ? `✓ 已自动保存至本地（${d.provider} / ${d.model} · ${nowHm}）`
            : `✓ 配置已自动保存（当前为内置规则模式 · ${nowHm}）`;
        } else {
          msg.textContent = d.active_llm
            ? `✓ 保存成功并已生效！已接入 ${d.provider} / ${d.model}，切换其他服务商也会记住此配置。`
            : "✓ 已保存配置（当前将使用内置公告排雷与规则引擎，零费用）。";
        }
      }
      return d;
    } catch (err) {
      if (msg) msg.textContent = `保存失败：${err.message}`;
      return null;
    }
  }

  function scheduleAiAutoSave() {
    if (aiModalHydrating) return;
    if (aiAutoSaveTimer) clearTimeout(aiAutoSaveTimer);
    aiAutoSaveTimer = setTimeout(() => {
      aiAutoSaveTimer = null;
      saveAiConfigRequest({ silent: true });
    }, 450);
  }

  async function loadAiConfig(populateModal = false) {
    try {
      const res = await fetch("/api/ai/config");
      const cfg = await res.json();
      aiPresets = cfg.presets || {};
      aiProfiles = cfg.profiles || {};
      aiCurrentProvider = cfg.provider || "deepseek";
      syncAiDot(cfg.active_llm);
      if (populateModal) {
        aiModalHydrating = true;
        try {
          const elEn = document.getElementById("ai-enabled");
          const elProv = document.getElementById("ai-provider");
          if (elEn) elEn.checked = Boolean(cfg.enabled);
          if (elProv) elProv.value = aiCurrentProvider;
          applyProviderProfileToInputs(aiCurrentProvider);
        } finally {
          aiModalHydrating = false;
        }
      }
    } catch {
      // Ignore startup error
    }
  }

  function openAiModal() {
    const mb = document.getElementById("ai-modal-backdrop");
    const msg = document.getElementById("ai-modal-msg");
    if (msg) msg.textContent = "";
    loadAiConfig(true);
    mb?.classList.remove("hidden");
  }

  async function closeAiModal() {
    if (aiAutoSaveTimer) {
      clearTimeout(aiAutoSaveTimer);
      aiAutoSaveTimer = null;
      await saveAiConfigRequest({ silent: true });
    }
    document.getElementById("ai-modal-backdrop")?.classList.add("hidden");
  }

  document.getElementById("btn-ai-settings")?.addEventListener("click", openAiModal);
  document.getElementById("btn-ai-close")?.addEventListener("click", closeAiModal);
  document.getElementById("ai-modal-backdrop")?.addEventListener("click", (e) => {
    if (e.target.id === "ai-modal-backdrop") closeAiModal();
  });
  document.getElementById("ai-provider")?.addEventListener("change", async (e) => {
    const nextProv = e.target.value;
    // Persist any unsaved edits on the previous provider before switching!
    if (aiAutoSaveTimer) {
      clearTimeout(aiAutoSaveTimer);
      aiAutoSaveTimer = null;
    }
    if (aiCurrentProvider && aiCurrentProvider !== nextProv) {
      await saveAiConfigRequest({ silent: true, providerOverride: aiCurrentProvider });
    }
    aiModalHydrating = true;
    try {
      applyProviderProfileToInputs(nextProv);
      aiCurrentProvider = nextProv;
    } finally {
      aiModalHydrating = false;
    }
    // Persist the newly selected active provider immediately
    await saveAiConfigRequest({ silent: true });
  });
  ["ai-enabled", "ai-base-url", "ai-model", "ai-api-key"].forEach((id) => {
    const el = document.getElementById(id);
    if (!el) return;
    el.addEventListener(id === "ai-enabled" ? "change" : "input", scheduleAiAutoSave);
  });
  document.getElementById("btn-ai-clear-key")?.addEventListener("click", async () => {
    if (aiAutoSaveTimer) {
      clearTimeout(aiAutoSaveTimer);
      aiAutoSaveTimer = null;
    }
    await saveAiConfigRequest({ clearKey: true });
  });
  document.getElementById("btn-ai-test")?.addEventListener("click", async () => {
    const btn = document.getElementById("btn-ai-test");
    const msg = document.getElementById("ai-modal-msg");
    if (aiAutoSaveTimer) {
      clearTimeout(aiAutoSaveTimer);
      aiAutoSaveTimer = null;
    }
    if (btn) {
      btn.disabled = true;
      btn.textContent = "测试中...";
    }
    if (msg) msg.textContent = "正在自动保存并向模型接口发送结构化 JSON 连通性测试...";
    try {
      await saveAiConfigRequest({ silent: true });
      const res = await fetch("/api/ai/test", { method: "POST" });
      const d = await res.json();
      if (d.ok) {
        if (msg) msg.textContent = `✅ 连接成功！${d.provider} / ${d.model} 响应正常（耗时 ${d.elapsed_sec}s · JSON 模式通过）。`;
      } else {
        if (msg) msg.textContent = `❌ 连接失败：${d.error || "未知错误"}`;
      }
    } catch (err) {
      if (msg) msg.textContent = `❌ 测试异常：${err.message}`;
    } finally {
      if (btn) {
        btn.disabled = false;
        btn.textContent = "测试连接";
      }
    }
  });
  document.getElementById("btn-ai-save")?.addEventListener("click", async () => {
    if (aiAutoSaveTimer) {
      clearTimeout(aiAutoSaveTimer);
      aiAutoSaveTimer = null;
    }
    await saveAiConfigRequest({ silent: false });
  });

  // Wire events
  els.btnAuction?.addEventListener("click", () => {
    state.session = "auction";
    syncSessionButtons();
  });
  els.btnMidday.addEventListener("click", () => {
    state.session = "midday";
    syncSessionButtons();
  });
  els.btnTail?.addEventListener("click", () => {
    state.session = "tail";
    syncSessionButtons();
  });
  els.btnClose.addEventListener("click", () => {
    state.session = "close";
    syncSessionButtons();
  });
  els.btnScan.addEventListener("click", runScan);
  els.btnRunStockAiCatalyst?.addEventListener("click", () => runStockAiCatalyst(true));
  els.btnStockCatalystConfig?.addEventListener("click", openAiModal);
  els.btnResetFocusLock?.addEventListener("click", () => toggleFocusLock("", "reset"));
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
  els.chkShowEliminated?.addEventListener("change", (e) => {
    state.showEliminated = Boolean(e.target.checked);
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
    if (e.key === "Escape") {
      closeDrawer();
      closeAiModal();
    }
  });

  els.btnExportMd.addEventListener("click", () => {
    if (!state.report) return;
    window.open(`/api/reports/${encodeURIComponent(state.report.report_id)}/markdown`, "_blank");
  });
  els.btnExportHtml.addEventListener("click", () => {
    if (!state.report) return;
    window.open(`/api/reports/${encodeURIComponent(state.report.report_id)}/html`, "_blank");
  });

  async function loadMacroBackdrop() {
    try {
      const res = await fetch("/api/stock/macro-backdrop");
      if (!res.ok) return;
      const d = await res.json();
      if (els.macroPresetSelect && d.preset) {
        els.macroPresetSelect.value = d.preset;
      }
      if (els.macroCustomNote) {
        els.macroCustomNote.value = d.custom_note || "";
      }
    } catch {
      // Ignore startup fetch error
    }
  }

  async function saveMacroBackdrop(triggerRescan = true) {
    const preset = els.macroPresetSelect ? els.macroPresetSelect.value : "auto";
    const customNote = els.macroCustomNote ? els.macroCustomNote.value.trim() : "";
    if (els.btnSaveMacroBackdrop) {
      els.btnSaveMacroBackdrop.disabled = true;
      els.btnSaveMacroBackdrop.textContent = "保存中...";
    }
    try {
      const res = await fetch("/api/stock/macro-backdrop", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ preset, custom_note: customNote }),
      });
      if (!res.ok) throw new Error(await res.text());
      const d = await res.json();
      setStatus(`🌍 已保存宏观顺逆风锚【${d.preset_label || preset}】${triggerRescan && state.report ? "，正在按最新题材可靠性重新扫描..." : "，下次扫描立即生效。"}`);
      if (triggerRescan && state.report && !state.loading) {
        await runScan();
      }
    } catch (err) {
      setStatus(`保存宏观环境锚失败：${err.message}`, true);
    } finally {
      if (els.btnSaveMacroBackdrop) {
        els.btnSaveMacroBackdrop.disabled = false;
        els.btnSaveMacroBackdrop.textContent = "保存并重扫";
      }
    }
  }

  els.btnSaveMacroBackdrop?.addEventListener("click", () => saveMacroBackdrop(true));
  els.macroCustomNote?.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      saveMacroBackdrop(true);
    }
  });

  // Auto-load latest saved report, macro backdrop & AI config on startup
  (async function bootstrap() {
    syncSessionButtons();
    loadAiConfig(false);
    loadMacroBackdrop();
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
