(() => {
  const SIM_STEP_LABELS = {
    1: "演练 1/4 · 9:24 竞价",
    2: "演练 2/4 · 9:42 承接",
    3: "演练 3/4 · 10:12 突破",
    4: "演练 4/4 · 13:35 午后分化",
  };

  const monState = {
    mode: "stock", // "stock" | "monitor" | "etf"
    tick: null,
    watchlistCount: 0,
    filterSignal: "all",
    polling: false,
    pollTimer: null,
    loading: false,
    simStep: 0, // 0 = live, 1..4 = simulation step
    openEditors: new Set(),
    openPlans: new Set(),
    audioCtx: null,
  };

  const els = {
    btnModeStock: document.getElementById("btn-mode-stock"),
    btnModeMonitor: document.getElementById("btn-mode-monitor"),
    btnModeEtf: document.getElementById("btn-mode-etf"),
    btnModeEtft: document.getElementById("btn-mode-etft"),
    btnModeTeam: document.getElementById("btn-mode-team"),
    navMonBadge: document.getElementById("nav-mon-badge"),

    stockControls: document.getElementById("stock-controls"),
    monitorControls: document.getElementById("monitor-controls"),
    etfControls: document.getElementById("etf-controls"),
    etftControls: document.getElementById("etft-controls"),
    teamControls: document.getElementById("team-controls"),

    stockView: document.getElementById("stock-view"),
    monitorView: document.getElementById("monitor-view"),
    etfView: document.getElementById("etf-view"),
    etftView: document.getElementById("etft-view"),
    teamView: document.getElementById("team-view"),
    statusBar: document.getElementById("status-bar"),

    btnSendToMonitor: document.getElementById("btn-send-to-monitor"),
    btnMonImport: document.getElementById("btn-mon-import"),
    btnMonMerge: document.getElementById("btn-mon-merge"),
    monIntervalSelect: document.getElementById("mon-interval-select"),
    btnMonToggle: document.getElementById("btn-mon-toggle"),
    btnMonRefresh: document.getElementById("btn-mon-refresh"),
    btnMonSim: document.getElementById("btn-mon-sim"),
    chkMonSound: document.getElementById("chk-mon-sound"),
    chkMonWebhook: document.getElementById("chk-mon-webhook"),

    monIndexRibbon: document.getElementById("mon-index-ribbon"),
    monMetaStamp: document.getElementById("mon-meta-stamp"),
    monStatusKpis: document.getElementById("mon-status-kpis"),
    monBenchmarksBody: document.getElementById("mon-benchmarks-body"),
    monAlertsFeed: document.getElementById("mon-alerts-feed"),
    btnMonClearAlerts: document.getElementById("btn-mon-clear-alerts"),
    monWatchCount: document.getElementById("mon-watch-count"),
    monFilterSignal: document.getElementById("mon-filter-signal"),
    btnMonClearList: document.getElementById("btn-mon-clear-list"),
    monCardsGrid: document.getElementById("mon-cards-grid"),

    monCustomForm: document.getElementById("mon-custom-form"),
    monAddCode: document.getElementById("mon-add-code"),
    monAddStrategy: document.getElementById("mon-add-strategy"),
    monAddHolding: document.getElementById("mon-add-holding"),
    monAddCost: document.getElementById("mon-add-cost"),
    monAddStop: document.getElementById("mon-add-stop"),
    btnMonAddCustom: document.getElementById("btn-mon-add-custom"),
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

  function updateWatchBadge(count) {
    const n = Math.max(0, Number(count || 0));
    monState.watchlistCount = n;
    if (!els.navMonBadge) return;
    els.navMonBadge.textContent = String(n);
    els.navMonBadge.classList.toggle("hidden", n <= 0);
  }

  window.__refreshWatchBadge = updateWatchBadge;

  // Web Audio synthesized notification chime (no external audio assets needed)
  function playAlertSound(alerts) {
    if (!els.chkMonSound || !els.chkMonSound.checked) return;
    if (!alerts || !alerts.length) return;
    const hasBuy = alerts.some((a) => a.severity === "buy");
    const hasDanger = alerts.some((a) => a.severity === "danger");
    const hasWarn = alerts.some((a) => a.severity === "warn");
    if (!hasBuy && !hasDanger && !hasWarn) return;

    try {
      const AudioCtx = window.AudioContext || window.webkitAudioContext;
      if (!AudioCtx) return;
      if (!monState.audioCtx) {
        monState.audioCtx = new AudioCtx();
      }
      const ctx = monState.audioCtx;
      if (ctx.state === "suspended") {
        ctx.resume().catch(() => {});
      }
      const now = ctx.currentTime;
      const playTone = (freq, startOffset, duration, type = "sine") => {
        const osc = ctx.createOscillator();
        const gain = ctx.createGain();
        osc.type = type;
        osc.frequency.setValueAtTime(freq, now + startOffset);
        gain.gain.setValueAtTime(0.001, now + startOffset);
        gain.gain.exponentialRampToValueAtTime(0.12, now + startOffset + 0.02);
        gain.gain.exponentialRampToValueAtTime(0.001, now + startOffset + duration);
        osc.connect(gain);
        gain.connect(ctx.destination);
        osc.start(now + startOffset);
        osc.stop(now + startOffset + duration + 0.02);
      };

      if (hasDanger) {
        // Urgent 3-beep descending sell/stop-loss alarm
        playTone(620, 0, 0.14, "sawtooth");
        playTone(480, 0.16, 0.14, "sawtooth");
        playTone(340, 0.32, 0.22, "sawtooth");
      } else if (hasBuy) {
        playTone(880, 0, 0.14, "triangle");
        playTone(1174.66, 0.15, 0.22, "triangle");
      } else {
        playTone(740, 0, 0.14, "sine");
        playTone(620, 0.16, 0.18, "sine");
      }
    } catch {
      // Ignore autoplay / headless audio restrictions
    }
  }

  // Unified 5-mode router
  function switchMode(mode) {
    if (!["stock", "monitor", "etf", "etft", "team"].includes(mode)) return;
    monState.mode = mode;

    els.btnModeStock?.classList.toggle("active", mode === "stock");
    els.btnModeMonitor?.classList.toggle("active", mode === "monitor");
    els.btnModeEtf?.classList.toggle("active", mode === "etf");
    els.btnModeEtft?.classList.toggle("active", mode === "etft");
    els.btnModeTeam?.classList.toggle("active", mode === "team");

    els.stockControls?.classList.toggle("hidden", mode !== "stock");
    els.monitorControls?.classList.toggle("hidden", mode !== "monitor");
    els.etfControls?.classList.toggle("hidden", mode !== "etf");
    els.etftControls?.classList.toggle("hidden", mode !== "etft");
    els.teamControls?.classList.toggle("hidden", mode !== "team");

    els.stockView?.classList.toggle("hidden", mode !== "stock");
    els.monitorView?.classList.toggle("hidden", mode !== "monitor");
    els.etfView?.classList.toggle("hidden", mode !== "etf");
    els.etftView?.classList.toggle("hidden", mode !== "etft");
    els.teamView?.classList.toggle("hidden", mode !== "team");

    if (mode === "etf" && typeof window.__etfOnEnter === "function") {
      window.__etfOnEnter();
    } else if (mode === "etft" && typeof window.__etftOnEnter === "function") {
      window.__etftOnEnter();
    } else if (mode === "team" && typeof window.__teamOnEnter === "function") {
      window.__teamOnEnter();
    } else if (mode === "monitor") {
      onEnterMonitorMode();
    }
  }

  window.ashareSwitchMode = switchMode;

  async function onEnterMonitorMode() {
    if (!monState.tick) {
      await runTick({ simulate: false, silentEmpty: true });
    }
  }

  function buildIntradaySparkline(points, planStopLoss, w = 380, h = 52) {
    if (!points || points.length < 2) {
      return '<div class="flat" style="font-size:11px;padding:6px 0;">暂无当日分钟分时点位</div>';
    }
    const prices = points.map((pt) => Number(pt.p));
    const vwaps = points.map((pt) => Number(pt.v));
    const all = prices.concat(vwaps);
    if (planStopLoss > 0 && planStopLoss >= Math.min(...all) * 0.94 && planStopLoss <= Math.max(...all) * 1.06) {
      all.push(planStopLoss);
    }
    const lo = Math.min(...all);
    const hi = Math.max(...all);
    const span = Math.max(hi - lo, 0.01);
    const n = Math.max(prices.length - 1, 1);

    const yOf = (val) => (h - ((val - lo) / span) * (h - 8) - 4).toFixed(1);
    const coords = (arr) =>
      arr.map((v, i) => `${((i / n) * w).toFixed(1)},${yOf(v)}`).join(" ");

    const stroke = prices[prices.length - 1] >= prices[0] ? "#ef4444" : "#22c55e";
    const stopLine =
      planStopLoss > 0 && planStopLoss >= lo && planStopLoss <= hi
        ? `<line x1="0" y1="${yOf(planStopLoss)}" x2="${w}" y2="${yOf(planStopLoss)}" stroke="#22c55e" stroke-width="1" stroke-dasharray="3,3" opacity="0.65"/>`
        : "";
    const firstT = esc(points[0].t || "09:30");
    const lastT = esc(points[points.length - 1].t || "");

    return `
      <div style="display:flex;align-items:center;gap:8px;">
        <svg viewBox="0 0 ${w} ${h}" style="width:100%;height:${h}px;display:block;background:rgba(11,15,20,0.6);border:1px solid var(--border);border-radius:5px;" preserveAspectRatio="none" aria-label="实时分时与均价线">
          ${stopLine}
          <polyline fill="none" stroke="#e5a93c" stroke-width="1.2" stroke-dasharray="3,2" points="${coords(vwaps)}"/>
          <polyline fill="none" stroke="${stroke}" stroke-width="1.8" points="${coords(prices)}"/>
        </svg>
      </div>
      <div style="display:flex;justify-content:space-between;font-size:10px;color:var(--muted);margin-top:2px;">
        <span>${firstT} · 红/绿=现价 · 琥珀虚线=分时均价</span>
        <span>${lastT}</span>
      </div>
    `;
  }

  function cardSignalBorderClass(code) {
    if (code === "SELL_NOW") return "sig-sell";
    if (code === "TAKE_PROFIT") return "sig-tp";
    if (code === "BUY_NOW") return "sig-buy";
    if (code === "READY" || code === "AVOID_CHASE") return "sig-ready";
    if (code === "ABORT") return "sig-danger";
    return "";
  }

  function renderRibbon(tick) {
    if (!els.monIndexRibbon) return;
    const phaseTag = tick.is_simulated
      ? `${tick.market_phase} · 演练 ${tick.sim_step}/4`
      : `${tick.market_phase}${tick.is_trading_time ? " · 实盘交易中" : " · 非交易时段"}`;
    const phaseColor = tick.is_simulated
      ? "color:var(--amber);"
      : tick.is_trading_time
        ? "color:var(--up);"
        : "color:var(--muted);";

    const phaseChip = `
      <div class="index-chip" style="border-color:var(--border-strong);">
        <span class="idx-name" style="font-weight:700;${phaseColor}">${esc(phaseTag)}</span>
        <span class="idx-val num" style="font-size:12px;color:var(--text-secondary);">${esc(tick.tick_time.slice(11))}</span>
      </div>
    `;

    const idxHtml = (tick.indices || [])
      .map(
        (idx) => `
          <div class="index-chip">
            <span class="idx-name">${esc(idx.name)}</span>
            <span class="idx-val num">${Number(idx.price || 0).toFixed(2)}</span>
            <span class="idx-pct num ${pctClass(idx.pct_chg)}">${fmtSigned(idx.pct_chg)}</span>
          </div>
        `
      )
      .join("");

    els.monIndexRibbon.innerHTML = phaseChip + idxHtml;
  }

  function renderStatusAndBenchmarks(tick) {
    const st = tick.stats || {};
    if (els.monMetaStamp) {
      els.monMetaStamp.textContent = `${tick.tick_time} · ${tick.is_simulated ? `演练步骤 ${tick.sim_step}/4` : "实时行情"}`;
    }

    const bmColor =
      tick.benchmark_health === "稳固"
        ? "up"
        : tick.benchmark_health === "走弱警告"
          ? "down"
          : tick.benchmark_health === "分化"
            ? ""
            : "flat";
    const bmStyle = tick.benchmark_health === "分化" ? 'style="color:var(--amber);"' : "";

    if (els.monStatusKpis) {
      const sellNowCnt = st.sell_now ?? 0;
      const tpCnt = st.take_profit ?? 0;
      els.monStatusKpis.innerHTML = `
        <div class="kpi-cell"><label>触发买点</label><strong class="num up">${st.buy_now ?? 0}</strong></div>
        <div class="kpi-cell"><label>止盈减仓</label><strong class="num" style="color:${tpCnt > 0 ? "#fbbf24" : "var(--text-secondary)"};">${tpCnt}</strong></div>
        <div class="kpi-cell"><label>清仓止损</label><strong class="num" style="color:${sellNowCnt > 0 ? "#ef4444" : "var(--text-secondary)"};">${sellNowCnt}</strong></div>
        <div class="kpi-cell"><label>准备介入</label><strong class="num" style="color:var(--amber);">${st.ready ?? 0}</strong></div>
        <div class="kpi-cell"><label>破位放弃</label><strong class="num down">${st.abort ?? 0}</strong></div>
        <div class="kpi-cell"><label>风向标状态</label><strong class="${bmColor}" ${bmStyle}>${esc(tick.benchmark_health || "无风向标")}</strong></div>
      `;
    }

    if (!els.monBenchmarksBody) return;
    const bms = tick.benchmarks || [];
    const breadthHtml =
      tick.market_breadth_warn && tick.market_breadth_note
        ? `<div style="margin-bottom:8px;padding:7px 10px;border-radius:6px;background:rgba(239,68,68,0.12);border:1px solid rgba(239,68,68,0.35);font-size:12px;color:#fca5a5;">${esc(tick.market_breadth_note)}</div>`
        : "";

    if (!bms.length) {
      els.monBenchmarksBody.innerHTML = `${breadthHtml}<div class="empty-inline">${esc(tick.benchmark_summary || "当前未跟踪板块情绪风向标。")}</div>`;
      return;
    }

    els.monBenchmarksBody.innerHTML = `
      ${breadthHtml}
      <div style="font-size:12px;color:var(--text-secondary);margin-bottom:8px;">${esc(tick.benchmark_summary)}</div>
      <div class="bm-list">
        ${bms
          .map((b) => {
            const ok = b.signal_code === "BENCHMARK_OK";
            const badgeCls = ok ? "BUY_NOW" : "ABORT";
            return `
              <div class="bm-row">
                <div>
                  <strong>${esc(b.watch.name)}</strong>
                  <span class="num" style="color:var(--muted);margin-left:4px;">${esc(b.watch.code)}</span>
                  <span class="pill pill-role-bm" style="margin-left:6px;">${esc(b.watch.primary_theme_name || "主线风向标")}</span>
                </div>
                <div style="display:flex;align-items:center;gap:10px;">
                  <span class="num ${pctClass(b.pct_chg)}" style="font-weight:700;">${Number(b.price).toFixed(2)} (${fmtSigned(b.pct_chg)})</span>
                  <span class="num" style="color:var(--text-secondary);">封单 ${Number(b.bid1_seal_yi || 0).toFixed(2)}亿</span>
                  <span class="mon-signal-pill ${badgeCls}" style="font-size:11px;padding:2px 7px;">${esc(b.signal_label)}</span>
                </div>
                <div style="width:100%;font-size:11px;color:var(--muted);">${esc(b.guidance)}</div>
              </div>
            `;
          })
          .join("")}
      </div>
    `;
  }

  function renderAlerts(tick) {
    if (!els.monAlertsFeed) return;
    const alerts = tick.recent_alerts || [];
    if (!alerts.length) {
      els.monAlertsFeed.innerHTML =
        '<div class="empty-inline">暂无触发提醒。开启自动盯盘或点击「演练模拟」后，买点触发、冲高止盈、炸板减半、风向标走弱与止损清仓将实时推送到此。</div>';
      return;
    }
    els.monAlertsFeed.innerHTML = alerts
      .map(
        (a) => `
          <div class="alert-row ${esc(a.severity)}">
            <div class="alert-row-top">
              <span>${esc(a.title)} <span class="num ${pctClass(a.pct_chg)}" style="font-weight:600;margin-left:6px;">${Number(a.price).toFixed(2)} (${fmtSigned(a.pct_chg)})</span></span>
              <span class="num" style="color:var(--muted);font-weight:400;">${esc(a.timestamp)}</span>
            </div>
            <div class="alert-row-msg">${esc(a.message)}</div>
          </div>
        `
      )
      .join("");
  }

  function renderBattleCards(tick) {
    if (!els.monCardsGrid) return;
    const allItems = tick.items || [];
    let filtered = allItems;
    if (monState.filterSignal === "sell") {
      filtered = allItems.filter(
        (x) => ["SELL_NOW", "TAKE_PROFIT"].includes(x.signal_code) || Boolean(x.sell_hint)
      );
    } else if (monState.filterSignal === "actionable") {
      filtered = allItems.filter((x) => ["BUY_NOW", "READY"].includes(x.signal_code));
    } else if (monState.filterSignal === "locked") {
      filtered = allItems.filter((x) => x.watch.locked || x.watch.holding);
    } else if (monState.filterSignal === "manual") {
      filtered = allItems.filter((x) => x.watch.source_session === "manual");
    } else if (monState.filterSignal === "holding") {
      filtered = allItems.filter((x) => x.watch.holding);
    } else if (monState.filterSignal === "risk") {
      filtered = allItems.filter((x) => ["SELL_NOW", "ABORT", "AVOID_CHASE", "TAKE_PROFIT"].includes(x.signal_code));
    }

    if (els.monWatchCount) {
      const manualCnt = allItems.filter((x) => x.watch.source_session === "manual").length;
      const lockedCnt = allItems.filter((x) => x.watch.locked).length;
      const holdCnt = allItems.filter((x) => x.watch.holding).length;
      const extras = [];
      if (holdCnt > 0) extras.push(`${holdCnt} 只持仓盯卖`);
      if (manualCnt > 0) extras.push(`${manualCnt} 只自选`);
      if (lockedCnt > 0) extras.push(`${lockedCnt} 只已锁定`);
      els.monWatchCount.textContent = allItems.length
        ? `（显示 ${filtered.length} / 共 ${allItems.length} 只${extras.length ? `，含 ${extras.join(" · ")}` : ""}）`
        : "";
    }

    if (!allItems.length) {
      els.monCardsGrid.innerHTML = `
        <div class="empty-state" style="grid-column:1/-1;">
          <p class="empty-title">当前盯盘池为空</p>
          <p class="empty-desc">可在上方输入 6 位 A 股代码直接添加个人自选股盯盘，或先在「个股科技龙头」扫一次竞价/午盘/收盘标的再点击「导入最新选股」。</p>
        </div>
      `;
      return;
    }

    if (!filtered.length) {
      els.monCardsGrid.innerHTML = `
        <div class="empty-state" style="grid-column:1/-1;">
          <p class="empty-title">当前筛选条件下暂无标的</p>
          <p class="empty-desc">切换右上角「全部跟踪标的」查看所有正在监控的计划标的；如需激活完整 8 大卖点监控，请点击任意卡片的「✓ 已买入·盯卖点」。</p>
        </div>
      `;
      return;
    }

    const stratChoices = [
      "均线分歧低吸",
      "次日换手接力",
      "次日弱转强观察",
      "20cm弹性先锋",
      "趋势加速跟随",
      "竞价抢筹先锋",
      "竞价弱转强",
      "竞价换手接力",
      "竞价分歧低吸",
      "午盘半路领涨",
      "炸板回封观察",
    ];

    els.monCardsGrid.innerHTML = filtered
      .map((item) => {
        const w = item.watch;
        const code = w.code;
        const editorOpen = monState.openEditors.has(code);
        const planOpen = monState.openPlans.has(code);
        const momHighlight = Math.abs(item.momentum_5m_pct || 0) >= 1.5;
        const isManual = w.source_session === "manual";
        const manualBadge = isManual
          ? `<span class="pill" style="background:rgba(245,158,11,0.18);color:#fbbf24;border:1px solid rgba(245,158,11,0.35);">★ 自选</span>`
          : "";
        const lockBadge = w.locked
          ? `<span class="pill" style="background:rgba(20,184,166,0.18);color:#2dd4bf;border:1px solid rgba(20,184,166,0.35);">🔒 已锁定</span>`
          : "";
        const holdingBadge = w.holding
          ? `<span class="pill" style="background:rgba(56,189,248,0.18);color:#7dd3fc;">已持仓 成本 ${Number(w.cost_price || 0).toFixed(2)}${
              item.pnl_pct !== null && item.pnl_pct !== undefined
                ? ` · <b class="${pctClass(item.pnl_pct)}">${fmtSigned(item.pnl_pct)}</b>`
                : ""
            }</span>`
          : "";
        const sessionTag =
          w.source_session === "auction"
            ? "竞价计划"
            : w.source_session === "midday"
            ? "午盘计划"
            : w.source_session === "close"
            ? "收盘计划"
            : "手动自选";

        const stratOpts = (stratChoices.includes(w.buy_strategy) ? stratChoices : [w.buy_strategy, ...stratChoices])
          .filter(Boolean)
          .map((s) => `<option value="${esc(s)}" ${s === w.buy_strategy ? "selected" : ""}>${esc(s)}</option>`)
          .join("");

        const aucPts = item.auction_points || [];
        const aucTrail =
          aucPts.length >= 2
            ? aucPts
                .slice(-4)
                .map((pt) => `${String(pt.t || "").slice(0, 5)} ${fmtSigned(pt.pct, 1)}`)
                .join(" → ")
            : "";
        const auctionTraceHtml = item.auction_trend
          ? `<div style="margin:6px 0 0;padding:5px 8px;border-radius:5px;background:rgba(245,158,11,0.08);border:1px solid rgba(245,158,11,0.22);font-size:11px;display:flex;justify-content:space-between;gap:8px;flex-wrap:wrap;">
              <span style="color:var(--amber);font-weight:600;">9:20–9:25 竞价轨迹：${esc(item.auction_trend)}</span>
              ${aucTrail ? `<span class="num" style="color:var(--text-secondary);">${esc(aucTrail)}</span>` : ""}
            </div>`
          : "";

        const sellHintHtml = item.sell_hint
          ? `<div class="sell-hint-banner"><strong>📤 卖出参考提醒：</strong>${esc(item.sell_hint)}</div>`
          : "";

        const stabilityHtml = item.stability_note
          ? `<div style="margin-top:4px;font-size:11px;color:${item.signal_locked ? "#2dd4bf" : "var(--muted)"};">${item.signal_locked ? "🛡️ " : ""}${esc(item.stability_note)}</div>`
          : "";

        const verbHtml = item.action_verb
          ? `<span class="action-verb-tag ${esc(item.signal_code)}">${esc(item.action_verb)}</span>`
          : "";

        const curPrice = Number(item.price || w.plan_price || 0);

        return `
          <article class="mon-card ${cardSignalBorderClass(item.signal_code)}" data-code="${esc(code)}">
            <div class="mon-card-head">
              <div>
                <div style="display:flex;flex-wrap:wrap;align-items:center;gap:6px;">
                  <span style="font-size:16px;font-weight:700;">${esc(w.name)}</span>
                  <span class="num" style="font-size:12px;color:var(--muted);">${esc(code)}</span>
                  ${lockBadge}
                  ${manualBadge}
                  <span class="pill pill-strat">${esc(w.buy_strategy || "核心跟踪")}</span>
                  ${holdingBadge}
                </div>
                <div style="font-size:11px;color:var(--muted);margin-top:4px;">
                  ${esc(w.primary_theme_name || "科技主线")} · ${esc(w.leader_role || "核心标的")} · ${esc(w.board_label)} · ${esc(w.source_date)} ${sessionTag}
                </div>
              </div>

              <div style="text-align:right;flex-shrink:0;">
                <div style="display:flex;align-items:center;justify-content:flex-end;gap:4px;flex-wrap:wrap;">
                  ${verbHtml}
                  <span class="mon-signal-pill ${esc(item.signal_code)}">${esc(item.signal_label)}</span>
                </div>
                <div class="num ${pctClass(item.pct_chg)}" style="font-size:17px;font-weight:700;margin-top:4px;">
                  ${curPrice.toFixed(2)} <span style="font-size:13px;">(${fmtSigned(item.pct_chg)})</span>
                </div>
                <div class="num" style="font-size:11px;color:var(--muted);">
                  开 ${fmtSigned(item.open_pct)} · 5分速 <span class="${momHighlight ? pctClass(item.momentum_5m_pct) : ""}" style="${momHighlight ? "font-weight:700;" : ""}">${fmtSigned(item.momentum_5m_pct)}</span>
                </div>
              </div>
            </div>

            ${buildIntradaySparkline(item.intraday_points, w.plan_stop_loss)}
            ${auctionTraceHtml}

            <div class="guidance-banner">
              <div><strong style="color:${item.signal_code === "SELL_NOW" ? "#f87171" : "var(--amber)"};">${w.holding ? "持仓卖点指导：" : "即时操作指导："}</strong>${esc(item.guidance)}</div>
              ${
                item.suggested_price_range
                  ? `<div style="margin-top:4px;font-size:12px;color:var(--cyan);">执行/参考价位：<strong class="num">${esc(item.suggested_price_range)}</strong></div>`
                  : ""
              }
              ${sellHintHtml}
              ${stabilityHtml}
            </div>

            <div class="checks-grid">
              ${(item.checks || [])
                .map(
                  (chk) => `
                    <div class="check-item">
                      <div class="check-head">
                        <span class="lamp ${esc(chk.status)}"></span>
                        <span>${esc(chk.label)}</span>
                      </div>
                      <div class="check-detail">${esc(chk.detail)}</div>
                    </div>
                  `
                )
                .join("")}
            </div>

            <div class="mon-anchors-strip">
              <span>实时均价 <b class="num">${Number(item.live_vwap || 0).toFixed(2)}</b> (${fmtSigned(item.vwap_diff_pct)})</span>
              <span>实盘成交 <b class="num">${Number(item.amount_yi || 0).toFixed(2)}亿</b> (${esc(item.volume_status_label)} ${Number(item.volume_progress_pct || 0).toFixed(0)}%)</span>
              <span>换手 <b class="num">${Number(item.turnover_pct || 0).toFixed(1)}%</b></span>
              <span>攻量比 <b class="num">${Number(item.up_vol_ratio_pct || 50).toFixed(0)}%</b></span>
              <span>高点回撤 <b class="num">${Number(item.pullback_from_high_pct || 0).toFixed(1)}%</b></span>
            </div>

            <div class="mon-anchors-strip" style="padding-top:4px;border-top-style:dashed;">
              <span>计划基准价 <b class="num">${Number(w.plan_price || 0).toFixed(2)}</b></span>
              <span>MA5 <b class="num">${Number(w.plan_ma5 || 0).toFixed(2)}</b></span>
              <span>压力 <b class="num">${Number(w.plan_resistance || 0).toFixed(2)}</b></span>
              <span>止损 <b class="num down">${Number(w.plan_stop_loss || 0).toFixed(2)}</b></span>
              <span>9:25竞价锚 <b class="num">${Number(w.plan_auction_min_yi || 0).toFixed(2)}~${Number(w.plan_auction_max_yi || 0).toFixed(2)}亿</b></span>
              <span>10:00攻/吸 <b class="num">${Number(w.plan_30m_attack_yi || 0).toFixed(2)}/${Number(w.plan_30m_dip_max_yi || 0).toFixed(2)}亿</b></span>
            </div>

            <div class="mon-card-actions">
              <div style="display:flex;gap:6px;flex-wrap:wrap;">
                <button class="btn-ghost btn-quick-hold ${w.holding ? "" : "accent"}" data-code="${esc(code)}" data-holding="${w.holding ? "1" : "0"}" data-price="${curPrice.toFixed(2)}" type="button" style="font-size:11px;padding:4px 9px;${w.holding ? "color:#7dd3fc;border-color:rgba(56,189,248,0.45);" : ""}" title="${w.holding ? "切回空仓买点跟踪模式" : "一键按现价标记为已持仓，立即开启 8 大止盈/炸板/止损卖出提醒"}">
                  ${w.holding ? "📤 已持仓·切空仓" : "✓ 已买入·盯卖点"}
                </button>
                <button class="btn-ghost btn-toggle-lock" data-code="${esc(code)}" data-locked="${w.locked ? "1" : "0"}" type="button" style="font-size:11px;padding:4px 9px;${w.locked ? "color:#2dd4bf;border-color:rgba(20,184,166,0.45);" : ""}" title="锁定后，重新导入最新选股时绝不替换此标的">
                  ${w.locked ? "🔓 取消锁定" : "🔒 锁定标的"}
                </button>
                <button class="btn-ghost btn-toggle-hold" data-code="${esc(code)}" type="button" style="font-size:11px;padding:4px 9px;">
                  ${w.holding ? "改成本/止损" : "改策略/止损"}
                </button>
                <button class="btn-ghost btn-toggle-plan" data-code="${esc(code)}" type="button" style="font-size:11px;padding:4px 9px;">
                  ${planOpen ? "收起原计划" : "原复盘思路"}
                </button>
              </div>
              <button class="btn-ghost btn-remove-watch" data-code="${esc(code)}" type="button" style="font-size:11px;padding:4px 9px;color:var(--muted);">
                移出盯盘
              </button>
            </div>

            ${
              planOpen
                ? `<div class="volume-guide-box" style="margin-top:0;">
                    <div><strong>原选股操作策略：</strong>${esc(w.plan_action_text || "无")}</div>
                    ${w.plan_volume_guide ? `<div style="margin-top:4px;"><strong>原量能锚定说明：</strong>${esc(w.plan_volume_guide)}</div>` : ""}
                  </div>`
                : ""
            }

            ${
              editorOpen
                ? `<form class="hold-editor" data-code="${esc(code)}">
                    <label>策略 <select name="buy_strategy" class="ctrl-select compact" style="height:26px;font-size:11px;">${stratOpts}</select></label>
                    <label style="display:inline-flex;align-items:center;gap:4px;cursor:pointer;">
                      <input type="checkbox" name="holding" ${w.holding ? "checked" : ""} />
                      <span>已持仓</span>
                    </label>
                    <label>成本价 <input type="number" step="0.01" min="0" name="cost_price" value="${w.cost_price > 0 ? Number(w.cost_price).toFixed(2) : curPrice.toFixed(2)}" /></label>
                    <label>止损位 <input type="number" step="0.01" min="0" name="plan_stop_loss" value="${Number(w.plan_stop_loss || 0).toFixed(2)}" /></label>
                    <button class="btn-primary" type="submit" style="padding:4px 10px;font-size:12px;">保存</button>
                  </form>`
                : ""
            }
          </article>
        `;
      })
      .join("");

    // Bind 1-click quick holding toggle ("已买入·盯卖点" <-> "切空仓")
    els.monCardsGrid.querySelectorAll(".btn-quick-hold").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const c = btn.getAttribute("data-code");
        const nextHold = btn.getAttribute("data-holding") !== "1";
        const px = parseFloat(btn.getAttribute("data-price") || "0") || 0;
        btn.disabled = true;
        try {
          const resp = await fetch(`/api/monitor/watchlist/${encodeURIComponent(c)}`, {
            method: "PATCH",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              holding: nextHold,
              cost_price: nextHold ? px : 0,
            }),
          });
          if (!resp.ok) throw new Error(await resp.text());
          setStatus(
            nextHold
              ? `已将 ${c} 标记为「已持仓」（参考成本 ${px.toFixed(2)} 元，可点「改成本/止损」微调），已立即启动 8 大卖出/止盈/止损盯盘！`
              : `已将 ${c} 切回空仓买点跟踪模式。`
          );
          await runTick({ simulate: monState.simStep > 0, simStep: monState.simStep || 1 });
        } catch (err) {
          btn.disabled = false;
          setStatus(`切换持仓状态失败：${err.message}`, true);
        }
      });
    });

    // Bind dynamic card buttons
    els.monCardsGrid.querySelectorAll(".btn-toggle-lock").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const c = btn.getAttribute("data-code");
        const nextLocked = btn.getAttribute("data-locked") !== "1";
        btn.disabled = true;
        try {
          const resp = await fetch(`/api/monitor/watchlist/${encodeURIComponent(c)}`, {
            method: "PATCH",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ locked: nextLocked }),
          });
          if (!resp.ok) throw new Error(await resp.text());
          if (monState.tick && Array.isArray(monState.tick.items)) {
            const target = monState.tick.items.find((x) => x.watch && x.watch.code === c);
            if (target) target.watch.locked = nextLocked;
            renderBattleCards(monState.tick);
          }
          setStatus(`已${nextLocked ? "锁定" : "解锁"} ${c}：${nextLocked ? "重新导入选股时将持久保留此标的" : "已恢复可随最新选股更新"}。`);
        } catch (err) {
          btn.disabled = false;
          setStatus(`锁定设置失败：${err.message}`, true);
        }
      });
    });

    els.monCardsGrid.querySelectorAll(".btn-toggle-hold").forEach((btn) => {
      btn.addEventListener("click", () => {
        const c = btn.getAttribute("data-code");
        if (monState.openEditors.has(c)) monState.openEditors.delete(c);
        else monState.openEditors.add(c);
        if (monState.tick) renderBattleCards(monState.tick);
      });
    });

    els.monCardsGrid.querySelectorAll(".btn-toggle-plan").forEach((btn) => {
      btn.addEventListener("click", () => {
        const c = btn.getAttribute("data-code");
        if (monState.openPlans.has(c)) monState.openPlans.delete(c);
        else monState.openPlans.add(c);
        if (monState.tick) renderBattleCards(monState.tick);
      });
    });

    els.monCardsGrid.querySelectorAll(".btn-remove-watch").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const c = btn.getAttribute("data-code");
        try {
          const resp = await fetch(`/api/monitor/watchlist/${encodeURIComponent(c)}`, { method: "DELETE" });
          const data = await resp.json();
          updateWatchBadge(data.total ?? 0);
          monState.openEditors.delete(c);
          monState.openPlans.delete(c);
          await runTick({ simulate: monState.simStep > 0, simStep: monState.simStep || 1 });
        } catch (err) {
          setStatus(`移出盯盘失败：${err.message}`, true);
        }
      });
    });

    els.monCardsGrid.querySelectorAll("form.hold-editor").forEach((form) => {
      form.addEventListener("submit", async (e) => {
        e.preventDefault();
        const c = form.getAttribute("data-code");
        const holding = form.querySelector('input[name="holding"]').checked;
        const costPrice = parseFloat(form.querySelector('input[name="cost_price"]').value) || 0;
        const stopLoss = parseFloat(form.querySelector('input[name="plan_stop_loss"]').value) || 0;
        const buyStrategy = form.querySelector('select[name="buy_strategy"]')?.value || null;
        try {
          const resp = await fetch(`/api/monitor/watchlist/${encodeURIComponent(c)}`, {
            method: "PATCH",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              holding,
              cost_price: holding ? costPrice : 0,
              plan_stop_loss: stopLoss > 0 ? stopLoss : null,
              buy_strategy: buyStrategy,
            }),
          });
          if (!resp.ok) throw new Error(await resp.text());
          monState.openEditors.delete(c);
          setStatus(`已更新 ${c} ${holding ? `持仓（成本 ${costPrice.toFixed(2)}）` : "为空仓跟踪"}${buyStrategy ? ` · 策略：${buyStrategy}` : ""}，正在重新评估买卖操作指导...`);
          await runTick({ simulate: monState.simStep > 0, simStep: monState.simStep || 1 });
        } catch (err) {
          setStatus(`保存持仓/策略设置失败：${err.message}`, true);
        }
      });
    });
  }

  function applyTick(tick) {
    monState.tick = tick;
    const totalWatch = (tick.items || []).length + (tick.benchmarks || []).length;
    updateWatchBadge(totalWatch);
    renderRibbon(tick);
    renderStatusAndBenchmarks(tick);
    renderAlerts(tick);
    renderBattleCards(tick);

    if (tick.new_alerts && tick.new_alerts.length) {
      playAlertSound(tick.new_alerts);
    }
  }

  async function runTick({ simulate = false, simStep = 1, silentEmpty = false } = {}) {
    if (monState.loading) return;
    monState.loading = true;
    if (els.btnMonRefresh) els.btnMonRefresh.disabled = true;

    try {
      const resp = await fetch("/api/monitor/tick", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          simulate,
          sim_step: simStep,
          notify_webhook: Boolean(els.chkMonWebhook && els.chkMonWebhook.checked && !simulate),
        }),
      });
      if (!resp.ok) {
        throw new Error((await resp.text()) || `HTTP ${resp.status}`);
      }
      const data = await resp.json();
      const tick = data.tick;
      applyTick(tick);

      if (tick.warnings && tick.warnings.length) {
        setStatus(`盘中刷新提示：${tick.warnings.join("；")}`, true);
      } else if (simulate) {
        setStatus(
          `已进入【${SIM_STEP_LABELS[simStep] || `演练步骤 ${simStep}`}】：再次点击「演练模拟」可推进到下一盘中阶段（标记任意票「已买入·盯卖点」即可演练止盈/清仓提醒）。`
        );
      } else if (!silentEmpty) {
        const st = tick.stats || {};
        setStatus(
          `盘中刷新完成（${tick.tick_time.slice(11)} · ${tick.market_phase}）：跟踪 ${st.total ?? 0} 只 · 买点 ${st.buy_now ?? 0} · 止盈减仓 ${st.take_profit ?? 0} · 清仓止损 ${st.sell_now ?? 0} · 破位放弃 ${st.abort ?? 0}。`
        );
      }
    } catch (err) {
      setStatus(`盘中盯盘刷新失败：${err.message}`, true);
    } finally {
      monState.loading = false;
      if (els.btnMonRefresh) els.btnMonRefresh.disabled = false;
    }
  }

  function stopPolling() {
    monState.polling = false;
    if (monState.pollTimer) {
      clearInterval(monState.pollTimer);
      monState.pollTimer = null;
    }
    if (els.btnMonToggle) {
      els.btnMonToggle.textContent = "开始自动盯盘";
    }
  }

  function startPolling() {
    const secs = Number(els.monIntervalSelect ? els.monIntervalSelect.value : 10);
    if (!secs || secs <= 0) {
      stopPolling();
      runTick({ simulate: false });
      return;
    }
    stopPolling();
    monState.simStep = 0;
    if (els.btnMonSim) els.btnMonSim.textContent = "演练模拟";
    monState.polling = true;
    if (els.btnMonToggle) {
      els.btnMonToggle.textContent = `停止自动盯盘 (${secs}s)`;
    }
    runTick({ simulate: false });
    monState.pollTimer = setInterval(() => {
      runTick({ simulate: false });
    }, secs * 1000);
  }

  async function importLatestToMonitor(autoSwitch = false, { mergeMode = false } = {}) {
    try {
      setStatus(
        mergeMode
          ? "正在增量增补最新核心选股（保留当前盯盘池全部标的并更新锚点）..."
          : "正在导入最新竞价/午盘/收盘选股计划与量能锚点（自动保留手动自选、已锁定与持仓股）..."
      );
      const resp = await fetch("/api/monitor/import-latest", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          report_id: window.__activeStockReportId || null,
          max_picks: 8,
          max_benchmarks: 3,
          replace_all: true,
          keep_manual: true,
          keep_locked: true,
          merge_mode: mergeMode,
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
      const data = await resp.json();
      const allItems = data.items || [];
      const totalItems = allItems.length;
      const manualKept = allItems.filter((x) => x.source_session === "manual").length;
      const lockedKept = allItems.filter((x) => x.locked).length;
      updateWatchBadge(totalItems);
      monState.simStep = 0;
      if (els.btnMonSim) els.btnMonSim.textContent = "演练模拟";
      if (autoSwitch) {
        switchMode("monitor");
      }
      await runTick({ simulate: false });
      const keptNotes = [];
      if (manualKept > 0) keptNotes.push(`${manualKept} 只自选`);
      if (lockedKept > 0) keptNotes.push(`${lockedKept} 只已锁定`);
      setStatus(
        `${mergeMode ? "已增量融合" : "已导入"}【${data.source_label}】现共跟踪 ${totalItems} 只标的${
          keptNotes.length ? `（已保留 ${keptNotes.join("、")}）` : ""
        }。`
      );
    } catch (err) {
      setStatus(`导入盯盘池失败：${err.message}`, true);
    }
  }

  // Bind custom watchlist quick-add bar
  els.monAddHolding?.addEventListener("change", () => {
    if (!els.monAddCost) return;
    const on = Boolean(els.monAddHolding.checked);
    els.monAddCost.disabled = !on;
    if (on) {
      els.monAddCost.focus();
    } else {
      els.monAddCost.value = "";
    }
  });

  els.monCustomForm?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const rawCode = (els.monAddCode?.value || "").trim();
    if (!rawCode) {
      setStatus("请输入 6 位 A 股代码（支持逗号分隔批量添加，例如 600570, 300059）。", true);
      els.monAddCode?.focus();
      return;
    }

    const strategy = els.monAddStrategy?.value || "自动智能匹配";
    const holding = Boolean(els.monAddHolding?.checked);
    const costPrice = holding ? parseFloat(els.monAddCost?.value || "0") || 0 : 0;
    const stopLoss = parseFloat(els.monAddStop?.value || "0") || 0;

    if (els.btnMonAddCustom) {
      els.btnMonAddCustom.disabled = true;
      els.btnMonAddCustom.textContent = "拉取行情并加入...";
    }
    setStatus(`正在拉取 ${rawCode} 实时行情、近30日MA5/压力位与量能锚点...`);

    try {
      const resp = await fetch("/api/monitor/add-custom", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          code: rawCode,
          buy_strategy: strategy,
          holding,
          cost_price: costPrice,
          plan_stop_loss: stopLoss,
          source: "live",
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
      const data = await resp.json();
      const added = data.added || [];
      const errors = data.errors || [];
      updateWatchBadge(data.total ?? added.length);

      if (els.monAddCode) els.monAddCode.value = "";
      if (els.monAddStop) els.monAddStop.value = "";
      if (els.monAddHolding) els.monAddHolding.checked = false;
      if (els.monAddCost) {
        els.monAddCost.value = "";
        els.monAddCost.disabled = true;
      }

      monState.simStep = 0;
      if (els.btnMonSim) els.btnMonSim.textContent = "演练模拟";
      await runTick({ simulate: false });

      const namesStr = added.map((x) => `${x.name}(${x.code} · ${x.buy_strategy})`).join("、");
      const errSuffix = errors.length ? `；跳过无效代码：${errors.join("；")}` : "";
      setStatus(`已加入自选实时盯盘：${namesStr}${errSuffix}。`, errors.length > 0 && added.length === 0);
    } catch (err) {
      setStatus(`添加自选盯盘失败：${err.message}`, true);
    } finally {
      if (els.btnMonAddCustom) {
        els.btnMonAddCustom.disabled = false;
        els.btnMonAddCustom.textContent = "+ 加入实时盯盘";
      }
    }
  });

  // Bind navigation buttons
  els.btnModeStock?.addEventListener("click", () => switchMode("stock"));
  els.btnModeMonitor?.addEventListener("click", () => switchMode("monitor"));
  els.btnModeEtf?.addEventListener("click", () => switchMode("etf"));
  els.btnModeEtft?.addEventListener("click", () => switchMode("etft"));
  els.btnModeTeam?.addEventListener("click", () => switchMode("team"));

  // Bind Monitor actions
  els.btnSendToMonitor?.addEventListener("click", () => importLatestToMonitor(true, { mergeMode: false }));
  els.btnMonImport?.addEventListener("click", () => importLatestToMonitor(false, { mergeMode: false }));
  els.btnMonMerge?.addEventListener("click", () => importLatestToMonitor(false, { mergeMode: true }));

  els.btnMonToggle?.addEventListener("click", () => {
    if (monState.polling) {
      stopPolling();
      setStatus("已暂停自动盯盘轮询。");
    } else {
      startPolling();
    }
  });

  els.monIntervalSelect?.addEventListener("change", () => {
    if (monState.polling) {
      startPolling();
    }
  });

  els.btnMonRefresh?.addEventListener("click", () => {
    monState.simStep = 0;
    if (els.btnMonSim) els.btnMonSim.textContent = "演练模拟";
    runTick({ simulate: false });
  });

  els.btnMonSim?.addEventListener("click", async () => {
    if (monState.polling) stopPolling();
    if (monState.watchlistCount <= 0) {
      // Auto-import latest report first if watchlist is empty
      try {
        const res = await fetch("/api/monitor/watchlist");
        const data = await res.json();
        if (!data.items || !data.items.length) {
          await importLatestToMonitor(false);
        }
      } catch {}
    }
    monState.simStep = (monState.simStep % 4) + 1;
    if (els.btnMonSim) {
      els.btnMonSim.textContent = `演练模拟 (${monState.simStep}/4)`;
    }
    await runTick({ simulate: true, simStep: monState.simStep });
  });

  els.monFilterSignal?.addEventListener("change", (e) => {
    monState.filterSignal = e.target.value;
    if (monState.tick) renderBattleCards(monState.tick);
  });

  els.btnMonClearAlerts?.addEventListener("click", async () => {
    try {
      await fetch("/api/monitor/alerts", { method: "DELETE" });
      if (monState.tick) {
        monState.tick.recent_alerts = [];
        renderAlerts(monState.tick);
      }
      setStatus("已清空盘中异动提醒记录。");
    } catch (err) {
      setStatus(`清空提醒失败：${err.message}`, true);
    }
  });

  els.btnMonClearList?.addEventListener("click", async () => {
    try {
      stopPolling();
      await fetch("/api/monitor/watchlist", { method: "DELETE" });
      updateWatchBadge(0);
      monState.simStep = 0;
      if (els.btnMonSim) els.btnMonSim.textContent = "演练模拟";
      await runTick({ simulate: false, silentEmpty: true });
      setStatus("已清空盘中盯盘池。");
    } catch (err) {
      setStatus(`清空盯盘池失败：${err.message}`, true);
    }
  });

  // Startup: fetch existing watchlist count for badge
  (async function bootstrapMonitorBadge() {
    try {
      const res = await fetch("/api/monitor/watchlist");
      const data = await res.json();
      updateWatchBadge((data.items || []).length);
    } catch {
      // Ignore startup error
    }
  })();
})();
