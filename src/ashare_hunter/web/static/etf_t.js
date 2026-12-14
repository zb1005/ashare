(() => {
  const SIM_STEP_LABELS = {
    1: "演练 1/4 · 09:52 急跌企稳(正T低吸)",
    2: "演练 2/4 · 10:48 脉冲冲高(正T兑现/反T高抛)",
    3: "演练 3/4 · 13:45 午后回踩(反T接回/二次低吸)",
    4: "演练 4/4 · 14:48 尾盘平T窗口",
  };

  const MODE_LABELS = {
    both: "双向做T",
    positive: "仅正T",
    reverse: "仅反T",
  };

  const SENS_LABELS = {
    aggressive: "激进",
    balanced: "均衡",
    conservative: "稳健",
  };

  const state = {
    tick: null,
    presets: [],
    trades: [],
    tradeSummary: {},
    activeSubTab: "cards", // "cards" | "ledger"
    filterSignal: "all",
    polling: false,
    pollTimer: null,
    loading: false,
    simStep: 0,
    bootstrapped: false,
    openEditors: new Set(),
    openLegForm: new Map(), // code -> "LONG_T" | "SHORT_T" | "CLOSE"
    audioCtx: null,
  };

  const els = {
    navBadge: document.getElementById("nav-etft-badge"),
    statusBar: document.getElementById("status-bar"),

    sourceSelect: document.getElementById("etft-source-select"),
    intervalSelect: document.getElementById("etft-interval-select"),
    btnToggle: document.getElementById("btn-etft-toggle"),
    btnRefresh: document.getElementById("btn-etft-refresh"),
    btnSim: document.getElementById("btn-etft-sim"),
    chkSound: document.getElementById("chk-etft-sound"),
    chkDesktop: document.getElementById("chk-etft-desktop"),
    chkWebhook: document.getElementById("chk-etft-webhook"),

    indexRibbon: document.getElementById("etft-index-ribbon"),
    metaStamp: document.getElementById("etft-meta-stamp"),
    statusKpis: document.getElementById("etft-status-kpis"),
    presetsBar: document.getElementById("etft-presets-bar"),
    btnImportWatch: document.getElementById("btn-etft-import-watch"),
    alertsFeed: document.getElementById("etft-alerts-feed"),
    btnClearAlerts: document.getElementById("btn-etft-clear-alerts"),

    cntCards: document.getElementById("etft-cnt-cards"),
    cntLedger: document.getElementById("etft-cnt-ledger"),
    filterSignal: document.getElementById("etft-filter-signal"),
    btnClearList: document.getElementById("btn-etft-clear-list"),

    addForm: document.getElementById("etft-add-form"),
    addCode: document.getElementById("etft-add-code"),
    addMode: document.getElementById("etft-add-mode"),
    addSens: document.getElementById("etft-add-sens"),
    addBaseShares: document.getElementById("etft-add-base-shares"),
    addBaseCost: document.getElementById("etft-add-base-cost"),
    addLot: document.getElementById("etft-add-lot"),
    btnAddSubmit: document.getElementById("btn-etft-add-submit"),

    cardsGrid: document.getElementById("etft-cards-grid"),
    ledgerView: document.getElementById("etft-ledger-view"),
  };

  function esc(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function pctClass(val) {
    const n = Number(val || 0);
    if (n > 0.0005) return "up";
    if (n < -0.0005) return "down";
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

  function updateBadge(count) {
    const n = Math.max(0, Number(count || 0));
    if (els.navBadge) {
      els.navBadge.textContent = String(n);
      els.navBadge.classList.toggle("hidden", n <= 0);
    }
    if (els.cntCards) {
      els.cntCards.textContent = String(n);
    }
  }

  window.__refreshEtftBadge = updateBadge;

  // Differentiated Web Audio alert chimes for 做T timing
  function playAlertSound(alerts) {
    if (!els.chkSound || !els.chkSound.checked) return;
    if (!alerts || !alerts.length) return;
    const hasClose = alerts.some((a) => a.severity === "close");
    const hasBuy = alerts.some((a) => a.severity === "buy");
    const hasSell = alerts.some((a) => a.severity === "sell");
    const hasWarn = alerts.some((a) => a.severity === "warn");
    if (!hasClose && !hasBuy && !hasSell && !hasWarn) return;

    try {
      const AudioCtx = window.AudioContext || window.webkitAudioContext;
      if (!AudioCtx) return;
      if (!state.audioCtx) state.audioCtx = new AudioCtx();
      const ctx = state.audioCtx;
      if (ctx.state === "suspended") ctx.resume().catch(() => {});
      const now = ctx.currentTime;
      const playTone = (freq, offset, dur, type = "sine") => {
        const osc = ctx.createOscillator();
        const gain = ctx.createGain();
        osc.type = type;
        osc.frequency.setValueAtTime(freq, now + offset);
        gain.gain.setValueAtTime(0.001, now + offset);
        gain.gain.exponentialRampToValueAtTime(0.12, now + offset + 0.02);
        gain.gain.exponentialRampToValueAtTime(0.001, now + offset + dur);
        osc.connect(gain);
        gain.connect(ctx.destination);
        osc.start(now + offset);
        osc.stop(now + offset + dur + 0.02);
      };

      if (hasClose) {
        playTone(523.25, 0, 0.11, "triangle");
        playTone(659.25, 0.12, 0.11, "triangle");
        playTone(783.99, 0.24, 0.12, "triangle");
        playTone(1046.5, 0.37, 0.22, "triangle");
      } else if (hasBuy) {
        playTone(880, 0, 0.14, "triangle");
        playTone(1174.66, 0.15, 0.22, "triangle");
      } else if (hasSell) {
        playTone(1046.5, 0, 0.14, "sine");
        playTone(783.99, 0.15, 0.22, "sine");
      } else {
        playTone(660, 0, 0.15, "sine");
      }
    } catch {
      // Ignore audio autoplay constraints
    }
  }

  function pushDesktopNotifications(alerts) {
    if (!els.chkDesktop || !els.chkDesktop.checked) return;
    if (!alerts || !alerts.length) return;
    if (typeof Notification === "undefined" || Notification.permission !== "granted") return;

    const top = alerts.filter((a) => ["buy", "sell", "close"].includes(a.severity)).slice(0, 2);
    for (const a of top) {
      try {
        new Notification(`ETF 做T提醒 · ${a.title}`, {
          body: `现价 ${Number(a.price).toFixed(3)} (${fmtSigned(a.pct_chg)}, 均线偏离 ${fmtSigned(a.vwap_diff_pct)})\n${a.message}`,
          tag: `etft_${a.code}_${a.signal_code}`,
        });
      } catch {
        // Ignore browser notification restrictions
      }
    }
  }

  // Interactive SVG intraday做T chart: Bollinger Band channel + VWAP + Buy/Sell triggers + Active T-leg line
  function buildEtfTChart(item, w = 400, h = 76) {
    const pts = item.intraday_points || [];
    if (pts.length < 2) {
      return '<div class="flat" style="font-size:11px;padding:8px 0;">暂无当日分钟分时走势数据</div>';
    }
    const lv = item.levels || {};
    const watch = item.watch || {};
    const prices = pts.map((pt) => Number(pt.p));
    const vwaps = pts.map((pt) => Number(pt.v));
    const bus = pts.map((pt) => Number(pt.bu || pt.p));
    const bls = pts.map((pt) => Number(pt.bl || pt.p));

    const all = prices.concat(vwaps, bus, bls);
    const minP = Math.min(...all);
    const maxP = Math.max(...all);
    const includeIfNear = (v) => {
      if (v > 0 && v >= minP * 0.97 && v <= maxP * 1.03) all.push(v);
    };
    includeIfNear(lv.effective_buy_trigger);
    includeIfNear(lv.effective_sell_trigger);
    if (watch.active_leg && watch.active_leg_price > 0) includeIfNear(watch.active_leg_price);

    const lo = Math.min(...all);
    const hi = Math.max(...all);
    const span = Math.max(hi - lo, 0.004);
    const n = Math.max(prices.length - 1, 1);

    const xOf = (i) => ((i / n) * w).toFixed(1);
    const yOf = (val) => (h - ((val - lo) / span) * (h - 12) - 6).toFixed(1);
    const coords = (arr) => arr.map((v, i) => `${xOf(i)},${yOf(v)}`).join(" ");

    // Shaded Bollinger channel polygon
    const bandPoly =
      bus.map((v, i) => `${xOf(i)},${yOf(v)}`).join(" ") +
      " " +
      bls
        .slice()
        .reverse()
        .map((v, ri) => `${xOf(n - ri)},${yOf(v)}`)
        .join(" ");

    const hLine = (val, color, dash = "3,3", opacity = "0.75", label = "") => {
      if (!val || val < lo || val > hi) return "";
      const y = yOf(val);
      return `
        <line x1="0" y1="${y}" x2="${w}" y2="${y}" stroke="${color}" stroke-width="1" stroke-dasharray="${dash}" opacity="${opacity}"/>
        ${label ? `<text x="4" y="${Math.max(10, Number(y) - 2)}" fill="${color}" font-size="9" opacity="0.9">${esc(label)}</text>` : ""}
      `;
    };

    const buyLine = hLine(lv.effective_buy_trigger, "#22c55e", "3,3", "0.7", `低吸 ${Number(lv.effective_buy_trigger || 0).toFixed(3)}`);
    const sellLine = hLine(lv.effective_sell_trigger, "#ef4444", "3,3", "0.7", `高抛 ${Number(lv.effective_sell_trigger || 0).toFixed(3)}`);
    const legLine =
      watch.active_leg && watch.active_leg_price > 0
        ? hLine(
            watch.active_leg_price,
            "#38bdf8",
            "none",
            "0.95",
            `${watch.active_leg === "LONG_T" ? "正T买" : "反T卖"} ${Number(watch.active_leg_price).toFixed(3)}`
          )
        : "";

    const stroke = prices[prices.length - 1] >= (item.prev_close || prices[0]) ? "#ef4444" : "#22c55e";
    const lastX = xOf(n);
    const lastY = yOf(prices[n]);
    const firstT = esc(pts[0].t || "09:30");
    const lastT = esc(pts[pts.length - 1].t || "");

    return `
      <div>
        <svg viewBox="0 0 ${w} ${h}" style="width:100%;height:${h}px;display:block;background:rgba(11,15,20,0.72);border:1px solid var(--border);border-radius:6px;" preserveAspectRatio="none" aria-label="ETF做T分时均线与布林带">
          <polygon points="${bandPoly}" fill="rgba(56,189,248,0.08)" stroke="none"/>
          <polyline fill="none" stroke="rgba(56,189,248,0.28)" stroke-width="0.9" points="${coords(bus)}"/>
          <polyline fill="none" stroke="rgba(56,189,248,0.28)" stroke-width="0.9" points="${coords(bls)}"/>
          ${buyLine}
          ${sellLine}
          ${legLine}
          <polyline fill="none" stroke="#e5a93c" stroke-width="1.3" stroke-dasharray="3,2" points="${coords(vwaps)}"/>
          <polyline fill="none" stroke="${stroke}" stroke-width="1.9" points="${coords(prices)}"/>
          <circle cx="${lastX}" cy="${lastY}" r="2.8" fill="${stroke}"/>
        </svg>
        <div style="display:flex;justify-content:space-between;font-size:10px;color:var(--muted);margin-top:3px;">
          <span>${firstT} · 红/绿=现价 · 琥珀虚线=VWAP · 蓝带=分时布林</span>
          <span class="num">${lastT} · 高 ${Number(item.high || 0).toFixed(3)} / 低 ${Number(item.low || 0).toFixed(3)}</span>
        </div>
      </div>
    `;
  }

  function cardBorderClass(code) {
    if (code === "CLOSE_LONG_T" || code === "CLOSE_SHORT_T" || code === "TAIL_CLOSE_T") return "etft-sig-close";
    if (code === "BUY_T") return "etft-sig-buy";
    if (code === "SELL_T") return "etft-sig-sell";
    if (code === "PREPARE_BUY_T" || code === "PREPARE_SELL_T") return "etft-sig-prep";
    return "";
  }

  function verbBadgeClass(code) {
    if (code === "CLOSE_LONG_T" || code === "CLOSE_SHORT_T" || code === "TAIL_CLOSE_T") return "close";
    if (code === "BUY_T") return "buy";
    if (code === "SELL_T") return "sell";
    if (code === "PREPARE_BUY_T" || code === "PREPARE_SELL_T") return "prep";
    if (code === "RISK_HOLD") return "risk";
    return "wait";
  }

  function renderPresets() {
    if (!els.presetsBar) return;
    const tracked = new Set((state.tick?.items || []).map((x) => x.watch?.code));
    els.presetsBar.innerHTML = (state.presets || [])
      .map((p) => {
        const added = tracked.has(p.code);
        return `
          <button
            class="etft-preset-chip ${added ? "added" : ""}"
            type="button"
            data-code="${esc(p.code)}"
            title="${esc(p.hint || "")}"
            ${added ? "disabled" : ""}
          >
            <span class="num">${esc(p.code)}</span>
            <span>${esc(p.name)}</span>
            ${p.t0_eligible ? '<span class="t0-mini">T+0</span>' : ""}
            ${added ? '<span style="color:var(--muted);">✓</span>' : '<span style="color:var(--amber);">+</span>'}
          </button>
        `;
      })
      .join("");

    els.presetsBar.querySelectorAll(".etft-preset-chip:not(:disabled)").forEach((btn) => {
      btn.addEventListener("click", () => {
        const code = btn.getAttribute("data-code");
        if (code) quickAddCode(code);
      });
    });
  }

  function renderRibbon(tick) {
    if (!els.indexRibbon) return;
    const winColor = tick.is_simulated
      ? "color:var(--amber);"
      : tick.t_window_label?.includes("尾盘平T")
        ? "color:#f87171;"
        : tick.is_trading_time
          ? "color:var(--up);"
          : "color:var(--muted);";

    const winChip = `
      <div class="index-chip" style="border-color:var(--border-strong);">
        <span class="idx-name" style="font-weight:700;${winColor}">${esc(tick.t_window_label || tick.market_phase)}</span>
        <span class="idx-val num" style="font-size:12px;color:var(--text-secondary);">${esc((tick.tick_time || "").slice(11))}</span>
      </div>
    `;
    const idxHtml = (tick.indices || [])
      .map(
        (ix) => `
          <div class="index-chip">
            <span class="idx-name">${esc(ix.name)}</span>
            <span class="idx-val num">${Number(ix.price || 0).toFixed(2)}</span>
            <span class="idx-pct num ${pctClass(ix.pct_chg)}">${fmtSigned(ix.pct_chg)}</span>
          </div>
        `
      )
      .join("");
    els.indexRibbon.innerHTML = winChip + idxHtml;
  }

  function renderKpis(tick) {
    const st = tick.stats || {};
    const sum = tick.today_summary || {};
    if (els.metaStamp) {
      els.metaStamp.textContent = `${tick.tick_time || "--"} · ${tick.is_simulated ? `演练 ${tick.sim_step}/4` : "实时跟踪"} · T+0标的 ${st.t0_count ?? 0} 只`;
    }
    if (els.cntLedger) {
      els.cntLedger.textContent = String(sum.total_count ?? state.trades.length ?? 0);
    }
    if (!els.statusKpis) return;
    const todayProfit = Number(sum.today_profit_yuan || 0);
    els.statusKpis.innerHTML = `
      <div class="kpi-cell"><label>正T低吸</label><strong class="num up">${st.buy_t ?? 0}</strong></div>
      <div class="kpi-cell"><label>反T高抛</label><strong class="num" style="color:var(--cyan);">${st.sell_t ?? 0}</strong></div>
      <div class="kpi-cell"><label>待平T闭环</label><strong class="num" style="color:var(--amber);">${st.close_t ?? 0} / ${st.open_legs ?? 0}</strong></div>
      <div class="kpi-cell"><label>准备预警</label><strong class="num" style="color:#fbbf24;">${st.prepare ?? 0}</strong></div>
      <div class="kpi-cell"><label>今日做T</label><strong class="num">${sum.today_count ?? 0} 笔</strong></div>
      <div class="kpi-cell"><label>今日净赚</label><strong class="num ${pctClass(todayProfit)}">${fmtSigned(todayProfit, 1, "元")}</strong></div>
    `;
  }

  function renderAlerts(tick) {
    if (!els.alertsFeed) return;
    const alerts = tick.recent_alerts || [];
    if (!alerts.length) {
      els.alertsFeed.innerHTML =
        '<div class="empty-inline">暂无做T提醒记录。开启自动盯T或点击「演练模拟」，触发正T低吸、反T高抛、闭环兑现或 14:45 尾盘平T时将实时推送并响铃提示。</div>';
      return;
    }
    els.alertsFeed.innerHTML = alerts
      .map(
        (a) => `
          <div class="alert-row etft-sev-${esc(a.severity)}">
            <div class="alert-row-top">
              <span>${esc(a.title)} <span class="num ${pctClass(a.pct_chg)}" style="font-weight:600;margin-left:6px;">${Number(a.price).toFixed(3)} (${fmtSigned(a.pct_chg)} · 均偏 ${fmtSigned(a.vwap_diff_pct)})</span></span>
              <span class="num" style="color:var(--muted);font-weight:400;">${esc(a.timestamp)}</span>
            </div>
            <div class="alert-row-msg">${esc(a.message)}</div>
          </div>
        `
      )
      .join("");
  }

  function renderCards(tick) {
    if (!els.cardsGrid) return;
    const allItems = tick.items || [];
    let filtered = allItems;
    if (state.filterSignal === "triggered") {
      filtered = allItems.filter((x) =>
        ["BUY_T", "SELL_T", "CLOSE_LONG_T", "CLOSE_SHORT_T", "TAIL_CLOSE_T"].includes(x.signal_code)
      );
    } else if (state.filterSignal === "open_leg") {
      filtered = allItems.filter((x) => Boolean(x.watch?.active_leg));
    } else if (state.filterSignal === "prepare") {
      filtered = allItems.filter((x) => ["PREPARE_BUY_T", "PREPARE_SELL_T"].includes(x.signal_code));
    } else if (state.filterSignal === "t0") {
      filtered = allItems.filter((x) => Boolean(x.watch?.t0_eligible));
    }

    if (!allItems.length) {
      els.cardsGrid.innerHTML = `
        <div class="empty-state" style="grid-column:1/-1;">
          <p class="empty-title">当前 ETF 做T 自选池为空</p>
          <p class="empty-desc">可在上方输入任意 6 位 ETF 代码（如 512480, 588000, 513180, 518880）加入做T跟踪，或点击上方「热门做T标的」一键体验实时分时做T提醒。</p>
        </div>
      `;
      return;
    }

    if (!filtered.length) {
      els.cardsGrid.innerHTML = `
        <div class="empty-state" style="grid-column:1/-1;">
          <p class="empty-title">当前筛选条件下暂无 ETF</p>
          <p class="empty-desc">切换右上角「全部自选 ETF」查看所有正在监控的做T标的。</p>
        </div>
      `;
      return;
    }

    els.cardsGrid.innerHTML = filtered
      .map((item) => {
        const w = item.watch || {};
        const lv = item.levels || {};
        const code = w.code;
        const curPx = Number(item.price || w.prev_close || 0);
        const editorOpen = state.openEditors.has(code);
        const legFormMode = state.openLegForm.get(code) || "";

        const t0Badge = w.t0_eligible
          ? '<span class="etft-pill t0">T+0 回转</span>'
          : '<span class="etft-pill t1">T+1 需底仓</span>';
        const regimeBadge =
          item.single_side_regime === "震荡做T佳"
            ? '<span class="etft-pill regime-ok">震荡做T佳</span>'
            : item.single_side_regime === "单边强势·防卖飞"
              ? '<span class="etft-pill regime-up">单边强势·防卖飞</span>'
              : '<span class="etft-pill regime-down">单边弱势·防接飞刀</span>';
        const divBadge = item.intraday_divergence
          ? `<span class="etft-pill div">${esc(item.intraday_divergence)}</span>`
          : "";
        const premBadge =
          item.iopv > 0 || Math.abs(item.premium_pct || 0) > 0.001
            ? `<span class="etf-micro-pill ${
                item.premium_pct >= 2.0
                  ? "prem-danger"
                  : item.premium_pct >= 1.0
                    ? "prem-warn"
                    : item.premium_pct <= -0.35
                      ? "prem-disc"
                      : "prem-ok"
              }" title="IOPV=${Number(item.iopv || 0).toFixed(4)}">溢价 ${fmtSigned(item.premium_pct, 2)}</span>`
            : "";

        const basePosHtml =
          w.base_shares > 0
            ? `<span class="etft-pill pos">底仓 ${w.base_shares}股 · 成本 ${Number(w.base_cost || 0).toFixed(3)}${
                item.base_pnl_pct !== null && item.base_pnl_pct !== undefined
                  ? ` (<b class="${pctClass(item.base_pnl_pct)}">${fmtSigned(item.base_pnl_pct)}</b>)`
                  : ""
              }</span>`
            : "";

        // Active T-Leg live pairing banner
        let activeLegHtml = "";
        if (w.active_leg === "LONG_T" || w.active_leg === "SHORT_T") {
          const isLong = w.active_leg === "LONG_T";
          const netPct = Number(item.active_leg_net_pct || 0);
          const profitY = Number(item.active_leg_est_profit_yuan || 0);
          activeLegHtml = `
            <div class="etft-active-leg ${isLong ? "long" : "short"}">
              <div class="etft-active-leg-top">
                <span>
                  <strong>${isLong ? "📈 正T已低吸" : "📉 反T已高抛"}</strong>
                  <span class="num">${Number(w.active_leg_price).toFixed(3)} × ${w.active_leg_shares}股</span>
                  <span class="meta-stamp">(${esc(w.active_leg_time || "盘中")})</span>
                </span>
                <span class="num ${pctClass(netPct)}" style="font-weight:700;">
                  净价差 ${fmtSigned(netPct)} · ${fmtSigned(profitY, 1, "元")}
                  ${item.projected_new_cost ? ` · 摊薄后成本 ${Number(item.projected_new_cost).toFixed(3)}` : ""}
                </span>
              </div>
              <div style="display:flex;gap:6px;flex-wrap:wrap;margin-top:6px;">
                <button class="btn-primary btn-etft-quick-close" data-code="${esc(code)}" data-price="${curPx.toFixed(3)}" type="button" style="padding:4px 10px;font-size:11px;">
                  ✓ 按现价 ${curPx.toFixed(3)} 闭环平T
                </button>
                <button class="btn-ghost btn-etft-open-close-form" data-code="${esc(code)}" type="button" style="padding:3px 9px;font-size:11px;">
                  改成交价闭环
                </button>
                <button class="btn-ghost btn-etft-cancel-leg" data-code="${esc(code)}" type="button" style="padding:3px 9px;font-size:11px;color:var(--muted);">
                  撤销T单
                </button>
              </div>
            </div>
          `;
        }

        // Inline Open/Close T-leg confirmation form
        let legFormHtml = "";
        if (legFormMode === "LONG_T" || legFormMode === "SHORT_T") {
          const isLong = legFormMode === "LONG_T";
          legFormHtml = `
            <form class="hold-editor etft-open-leg-form" data-code="${esc(code)}" data-dir="${legFormMode}">
              <strong style="font-size:12px;color:${isLong ? "var(--up)" : "var(--cyan)"};">${isLong ? "记录正T买入" : "记录反T卖出"}</strong>
              <label>成交价 <input type="number" step="0.001" min="0.001" name="price" value="${curPx.toFixed(3)}" required /></label>
              <label>股数 <input type="number" step="100" min="100" name="shares" value="${w.t_lot_shares || 1000}" required /></label>
              <button class="btn-primary" type="submit" style="padding:4px 10px;font-size:12px;">确认记录</button>
              <button class="btn-ghost btn-etft-close-inline" data-code="${esc(code)}" type="button" style="padding:4px 8px;font-size:11px;">取消</button>
            </form>
          `;
        } else if (legFormMode === "CLOSE" && w.active_leg) {
          legFormHtml = `
            <form class="hold-editor etft-close-leg-form" data-code="${esc(code)}">
              <strong style="font-size:12px;color:var(--amber);">闭环平T记录</strong>
              <label>平仓成交价 <input type="number" step="0.001" min="0.001" name="close_price" value="${curPx.toFixed(3)}" required /></label>
              <label style="display:inline-flex;align-items:center;gap:4px;cursor:pointer;">
                <input type="checkbox" name="update_base_cost" checked />
                <span>自动摊薄底仓成本</span>
              </label>
              <label>备注 <input type="text" name="note" placeholder="可选复盘备注" style="width:110px;" /></label>
              <button class="btn-primary" type="submit" style="padding:4px 10px;font-size:12px;">完成闭环并记账</button>
              <button class="btn-ghost btn-etft-close-inline" data-code="${esc(code)}" type="button" style="padding:4px 8px;font-size:11px;">取消</button>
            </form>
          `;
        }

        // Inline Parameter & Custom Price Alert Editor
        const editorHtml = editorOpen
          ? `
            <form class="hold-editor etft-param-form" data-code="${esc(code)}">
              <label>方向
                <select name="t_mode" class="ctrl-select compact" style="height:26px;font-size:11px;">
                  <option value="both" ${w.t_mode === "both" ? "selected" : ""}>双向做T</option>
                  <option value="positive" ${w.t_mode === "positive" ? "selected" : ""}>仅正T</option>
                  <option value="reverse" ${w.t_mode === "reverse" ? "selected" : ""}>仅反T</option>
                </select>
              </label>
              <label>灵敏度
                <select name="sensitivity" class="ctrl-select compact" style="height:26px;font-size:11px;">
                  <option value="aggressive" ${w.sensitivity === "aggressive" ? "selected" : ""}>激进</option>
                  <option value="balanced" ${w.sensitivity === "balanced" ? "selected" : ""}>均衡</option>
                  <option value="conservative" ${w.sensitivity === "conservative" ? "selected" : ""}>稳健</option>
                </select>
              </label>
              <label>底仓股数 <input type="number" step="100" min="0" name="base_shares" value="${w.base_shares || 0}" style="width:74px;" /></label>
              <label>底仓成本 <input type="number" step="0.001" min="0" name="base_cost" value="${w.base_cost > 0 ? Number(w.base_cost).toFixed(3) : ""}" placeholder="${curPx.toFixed(3)}" style="width:76px;" /></label>
              <label>单笔T股数 <input type="number" step="100" min="100" name="t_lot_shares" value="${w.t_lot_shares || 1000}" style="width:74px;" /></label>
              <label>目标价差% <input type="number" step="0.1" min="0" name="target_spread_pct" value="${w.target_spread_pct || 0}" title="0=按14日ATR自动自适应" style="width:64px;" /></label>
              <label>手动低吸价 <input type="number" step="0.001" min="0" name="custom_buy_price" value="${w.custom_buy_price > 0 ? Number(w.custom_buy_price).toFixed(3) : ""}" placeholder="0=自动" style="width:76px;" /></label>
              <label>手动高抛价 <input type="number" step="0.001" min="0" name="custom_sell_price" value="${w.custom_sell_price > 0 ? Number(w.custom_sell_price).toFixed(3) : ""}" placeholder="0=自动" style="width:76px;" /></label>
              <label>佣金(万分) <input type="number" step="0.1" min="0" name="fee_rate_bps" value="${w.fee_rate_bps ?? 1.0}" style="width:58px;" /></label>
              <label style="display:inline-flex;align-items:center;gap:4px;cursor:pointer;">
                <input type="checkbox" name="t0_eligible" ${w.t0_eligible ? "checked" : ""} />
                <span>T+0回转</span>
              </label>
              <button class="btn-primary" type="submit" style="padding:4px 10px;font-size:12px;">保存参数</button>
            </form>
          `
          : "";

        return `
          <article class="mon-card ${cardBorderClass(item.signal_code)}" data-code="${esc(code)}">
            <div class="mon-card-head">
              <div>
                <div style="display:flex;flex-wrap:wrap;align-items:center;gap:5px;">
                  <span style="font-size:16px;font-weight:700;">${esc(w.name)}</span>
                  <span class="num" style="font-size:12px;color:var(--muted);">${esc(code)}</span>
                  ${t0Badge}
                  ${regimeBadge}
                  ${divBadge}
                  ${premBadge}
                </div>
                <div style="display:flex;flex-wrap:wrap;align-items:center;gap:6px;font-size:11px;color:var(--muted);margin-top:4px;">
                  <span>${esc(MODE_LABELS[w.t_mode] || "双向做T")} · ${esc(SENS_LABELS[w.sensitivity] || "均衡")} · 做T适宜度 <b class="num" style="color:var(--text-secondary);">${Number(item.t_suitability_score || 60).toFixed(0)}</b></span>
                  <span>日线${esc(w.daily_trend || "震荡")} · ATR14 <b class="num">${Number(w.atr14_pct || 1.6).toFixed(2)}%</b></span>
                  ${basePosHtml}
                </div>
              </div>

              <div style="text-align:right;flex-shrink:0;">
                <div style="display:flex;align-items:center;justify-content:flex-end;gap:4px;flex-wrap:wrap;">
                  <span class="etft-verb-badge ${verbBadgeClass(item.signal_code)}">${esc(item.action_verb)}</span>
                  <span class="mon-signal-pill etft-sig-pill-${verbBadgeClass(item.signal_code)}">${esc(item.signal_label)}</span>
                </div>
                <div class="num ${pctClass(item.pct_chg)}" style="font-size:18px;font-weight:700;margin-top:4px;">
                  ${curPx.toFixed(3)} <span style="font-size:13px;">(${fmtSigned(item.pct_chg)})</span>
                </div>
                <div class="num" style="font-size:11px;color:var(--muted);">
                  均偏 <b class="${pctClass(item.vwap_diff_pct)}">${fmtSigned(item.vwap_diff_pct)}</b> · 3分速 <span class="${Math.abs(item.mom_3m_pct || 0) >= 0.4 ? pctClass(item.mom_3m_pct) : ""}">${fmtSigned(item.mom_3m_pct)}</span> · 振幅 ${Number(item.amplitude_pct || 0).toFixed(2)}%
                </div>
              </div>
            </div>

            ${buildEtfTChart(item)}
            ${activeLegHtml}

            <div class="guidance-banner">
              <div><strong style="color:var(--amber);">即时做T时机：</strong>${esc(item.guidance)}</div>
              <div style="margin-top:4px;font-size:12px;display:flex;flex-wrap:wrap;gap:12px;color:var(--cyan);">
                <span>参考区间：<strong class="num">${esc(item.suggested_price)}</strong></span>
                ${
                  item.expected_pair_price > 0
                    ? `<span>配对目标价：<strong class="num">${Number(item.expected_pair_price).toFixed(3)}</strong>（净差约 ${fmtSigned(item.expected_net_spread_pct, 2)}）</span>`
                    : ""
                }
              </div>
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

            <!-- Dynamic ATR Doing-T Price Ladder -->
            <div class="etft-ladder-strip num">
              <div class="ladder-cell buy">
                <label>强低吸</label>
                <strong>${Number(lv.strong_buy || 0).toFixed(3)}</strong>
              </div>
              <div class="ladder-cell buy-soft">
                <label>${w.custom_buy_price > 0 ? "★手动低吸" : "低吸触发"}</label>
                <strong>${Number(lv.effective_buy_trigger || 0).toFixed(3)}</strong>
              </div>
              <div class="ladder-cell mid">
                <label>分时均价</label>
                <strong>${Number(lv.vwap || 0).toFixed(3)}</strong>
              </div>
              <div class="ladder-cell sell-soft">
                <label>${w.custom_sell_price > 0 ? "★手动高抛" : "高抛触发"}</label>
                <strong>${Number(lv.effective_sell_trigger || 0).toFixed(3)}</strong>
              </div>
              <div class="ladder-cell sell">
                <label>强高抛</label>
                <strong>${Number(lv.strong_sell || 0).toFixed(3)}</strong>
              </div>
            </div>

            <div class="mon-anchors-strip">
              <span>分时RSI6 <b class="num">${Number(item.intraday_rsi6 || 50).toFixed(0)}</b></span>
              <span>布林位 <b class="num">${Number(item.intraday_boll_pos_pct || 50).toFixed(0)}%</b></span>
              <span>站稳均线 <b class="num">${Number(item.above_vwap_ratio_pct || 50).toFixed(0)}%</b></span>
              <span>攻量比 <b class="num">${Number(item.up_vol_ratio_pct || 50).toFixed(0)}%</b></span>
              <span>成交额 <b class="num">${Number(item.amount_yi || 0).toFixed(2)}亿</b></span>
              <span>单笔T <b class="num">${w.t_lot_shares || 1000}股</b></span>
            </div>

            <div class="mon-card-actions">
              <div style="display:flex;gap:6px;flex-wrap:wrap;">
                ${
                  !w.active_leg
                    ? `
                      <button class="btn-ghost btn-etft-trigger-open" data-code="${esc(code)}" data-dir="LONG_T" type="button" style="font-size:11px;padding:4px 9px;border-color:rgba(239,68,68,0.48);color:#fca5a5;">
                        📈 记录正T买入
                      </button>
                      <button class="btn-ghost btn-etft-trigger-open" data-code="${esc(code)}" data-dir="SHORT_T" type="button" style="font-size:11px;padding:4px 9px;border-color:rgba(56,189,248,0.48);color:#7dd3fc;">
                        📉 记录反T卖出
                      </button>
                    `
                    : ""
                }
                <button class="btn-ghost btn-etft-toggle-editor" data-code="${esc(code)}" type="button" style="font-size:11px;padding:4px 9px;">
                  ${editorOpen ? "收起参数" : "⚙️ 底仓/参数/预警价"}
                </button>
              </div>
              <button class="btn-ghost btn-etft-remove" data-code="${esc(code)}" type="button" style="font-size:11px;padding:4px 9px;color:var(--muted);">
                移出做T池
              </button>
            </div>

            ${legFormHtml}
            ${editorHtml}
          </article>
        `;
      })
      .join("");

    bindCardEvents();
  }

  function bindCardEvents() {
    // Open inline正T / 反T form
    els.cardsGrid.querySelectorAll(".btn-etft-trigger-open").forEach((btn) => {
      btn.addEventListener("click", () => {
        const code = btn.getAttribute("data-code");
        const dir = btn.getAttribute("data-dir");
        if (state.openLegForm.get(code) === dir) state.openLegForm.delete(code);
        else state.openLegForm.set(code, dir);
        if (state.tick) renderCards(state.tick);
      });
    });

    // Open custom-price close form
    els.cardsGrid.querySelectorAll(".btn-etft-open-close-form").forEach((btn) => {
      btn.addEventListener("click", () => {
        const code = btn.getAttribute("data-code");
        if (state.openLegForm.get(code) === "CLOSE") state.openLegForm.delete(code);
        else state.openLegForm.set(code, "CLOSE");
        if (state.tick) renderCards(state.tick);
      });
    });

    // Cancel inline leg form
    els.cardsGrid.querySelectorAll(".btn-etft-close-inline").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.openLegForm.delete(btn.getAttribute("data-code"));
        if (state.tick) renderCards(state.tick);
      });
    });

    // 1-click close at current live price
    els.cardsGrid.querySelectorAll(".btn-etft-quick-close").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const code = btn.getAttribute("data-code");
        const px = parseFloat(btn.getAttribute("data-price") || "0");
        if (!px) return;
        btn.disabled = true;
        await submitCloseLeg(code, px, true, "一键现价闭环");
      });
    });

    // Cancel active T-leg
    els.cardsGrid.querySelectorAll(".btn-etft-cancel-leg").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const code = btn.getAttribute("data-code");
        try {
          const resp = await fetch(`/api/etf-t/watchlist/${encodeURIComponent(code)}/cancel-leg`, { method: "POST" });
          if (!resp.ok) throw new Error(await resp.text());
          state.openLegForm.delete(code);
          setStatus(`已撤销 ${code} 的进行中做T记录。`);
          await runTick({ simulate: state.simStep > 0, simStep: state.simStep || 1 });
        } catch (err) {
          setStatus(`撤销做T单失败：${err.message}`, true);
        }
      });
    });

    // Toggle parameter editor
    els.cardsGrid.querySelectorAll(".btn-etft-toggle-editor").forEach((btn) => {
      btn.addEventListener("click", () => {
        const code = btn.getAttribute("data-code");
        if (state.openEditors.has(code)) state.openEditors.delete(code);
        else state.openEditors.add(code);
        if (state.tick) renderCards(state.tick);
      });
    });

    // Remove ETF from做T watchlist
    els.cardsGrid.querySelectorAll(".btn-etft-remove").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const code = btn.getAttribute("data-code");
        try {
          const resp = await fetch(`/api/etf-t/watchlist/${encodeURIComponent(code)}`, { method: "DELETE" });
          const d = await resp.json();
          updateBadge(d.total ?? 0);
          state.openEditors.delete(code);
          state.openLegForm.delete(code);
          await runTick({ simulate: state.simStep > 0, simStep: state.simStep || 1 });
        } catch (err) {
          setStatus(`移出做T池失败：${err.message}`, true);
        }
      });
    });

    // Submit open-leg form
    els.cardsGrid.querySelectorAll("form.etft-open-leg-form").forEach((form) => {
      form.addEventListener("submit", async (e) => {
        e.preventDefault();
        const code = form.getAttribute("data-code");
        const dir = form.getAttribute("data-dir");
        const price = parseFloat(form.querySelector('input[name="price"]').value) || 0;
        const shares = parseInt(form.querySelector('input[name="shares"]').value, 10) || 1000;
        try {
          const resp = await fetch(`/api/etf-t/watchlist/${encodeURIComponent(code)}/open-leg`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ direction: dir, price, shares }),
          });
          if (!resp.ok) throw new Error(await resp.text());
          state.openLegForm.delete(code);
          setStatus(
            `已记录 ${code} ${dir === "LONG_T" ? "正T买入" : "反T卖出"} ${price.toFixed(3)} × ${shares} 股，系统将自动跟踪净价差并在达到目标或 14:45 尾盘时提醒闭环平T！`
          );
          await runTick({ simulate: state.simStep > 0, simStep: state.simStep || 1 });
        } catch (err) {
          setStatus(`记录做T开仓失败：${err.message}`, true);
        }
      });
    });

    // Submit close-leg form
    els.cardsGrid.querySelectorAll("form.etft-close-leg-form").forEach((form) => {
      form.addEventListener("submit", async (e) => {
        e.preventDefault();
        const code = form.getAttribute("data-code");
        const closePrice = parseFloat(form.querySelector('input[name="close_price"]').value) || 0;
        const updateCost = Boolean(form.querySelector('input[name="update_base_cost"]')?.checked);
        const note = form.querySelector('input[name="note"]')?.value || "";
        await submitCloseLeg(code, closePrice, updateCost, note);
      });
    });

    // Submit parameter editor
    els.cardsGrid.querySelectorAll("form.etft-param-form").forEach((form) => {
      form.addEventListener("submit", async (e) => {
        e.preventDefault();
        const code = form.getAttribute("data-code");
        const payload = {
          t_mode: form.querySelector('select[name="t_mode"]').value,
          sensitivity: form.querySelector('select[name="sensitivity"]').value,
          base_shares: parseInt(form.querySelector('input[name="base_shares"]').value, 10) || 0,
          base_cost: parseFloat(form.querySelector('input[name="base_cost"]').value) || 0,
          t_lot_shares: parseInt(form.querySelector('input[name="t_lot_shares"]').value, 10) || 1000,
          target_spread_pct: parseFloat(form.querySelector('input[name="target_spread_pct"]').value) || 0,
          custom_buy_price: parseFloat(form.querySelector('input[name="custom_buy_price"]').value) || 0,
          custom_sell_price: parseFloat(form.querySelector('input[name="custom_sell_price"]').value) || 0,
          fee_rate_bps: parseFloat(form.querySelector('input[name="fee_rate_bps"]').value) || 1.0,
          t0_eligible: Boolean(form.querySelector('input[name="t0_eligible"]').checked),
        };
        try {
          const resp = await fetch(`/api/etf-t/watchlist/${encodeURIComponent(code)}`, {
            method: "PATCH",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(payload),
          });
          if (!resp.ok) throw new Error(await resp.text());
          state.openEditors.delete(code);
          setStatus(`已保存 ${code} 做T参数与底仓/预警价配置，正在重新测算动态做T价位...`);
          await runTick({ simulate: state.simStep > 0, simStep: state.simStep || 1 });
        } catch (err) {
          setStatus(`保存做T参数失败：${err.message}`, true);
        }
      });
    });
  }

  async function submitCloseLeg(code, closePrice, updateBaseCost, note) {
    try {
      const resp = await fetch(`/api/etf-t/watchlist/${encodeURIComponent(code)}/close-leg`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          close_price: closePrice,
          update_base_cost: updateBaseCost,
          note,
        }),
      });
      if (!resp.ok) throw new Error(await resp.text());
      const d = await resp.json();
      const tr = d.trade || {};
      state.openLegForm.delete(code);
      const costMsg = tr.cost_delta ? `，底仓成本摊薄 ${fmtSigned(tr.cost_delta, 4, "元/股")}` : "";
      setStatus(
        `✓ 做T闭环记账完成：${tr.name || code} [${tr.direction}] 买 ${Number(tr.buy_price).toFixed(3)} / 卖 ${Number(tr.sell_price).toFixed(3)} × ${tr.shares}股 → 净赚 ${fmtSigned(tr.net_profit_yuan, 2, "元")} (${fmtSigned(tr.net_spread_pct)})${costMsg}！`
      );
      await Promise.all([
        runTick({ simulate: state.simStep > 0, simStep: state.simStep || 1 }),
        loadTrades(),
      ]);
    } catch (err) {
      setStatus(`闭环平T失败：${err.message}`, true);
    }
  }

  function renderLedger() {
    if (!els.ledgerView) return;
    const sum = state.tradeSummary || {};
    const trades = state.trades || [];
    const totalProfit = Number(sum.total_profit_yuan || 0);
    const todayProfit = Number(sum.today_profit_yuan || 0);

    const kpiHtml = `
      <div class="etf-kpis" style="margin-bottom:14px;">
        <div class="kpi-cell"><label>今日完成做T</label><strong class="num">${sum.today_count ?? 0} 笔</strong></div>
        <div class="kpi-cell"><label>今日做T净赚</label><strong class="num ${pctClass(todayProfit)}">${fmtSigned(todayProfit, 2, "元")}</strong></div>
        <div class="kpi-cell"><label>累计做T笔数</label><strong class="num">${sum.total_count ?? trades.length} 笔</strong></div>
        <div class="kpi-cell"><label>累计做T胜率</label><strong class="num" style="color:var(--amber);">${Number(sum.total_win_rate_pct || 0).toFixed(1)}%</strong></div>
        <div class="kpi-cell"><label>累计做T净收益</label><strong class="num ${pctClass(totalProfit)}">${fmtSigned(totalProfit, 2, "元")}</strong></div>
      </div>
    `;

    if (!trades.length) {
      els.ledgerView.innerHTML = `${kpiHtml}<div class="empty-state"><p class="empty-title">暂无已完成做T战绩记录</p><p class="empty-desc">在「实时做T盯盘面板」点击「记录正T买入」或「记录反T卖出」并在反向触发时点击「闭环平T」，系统将自动扣除ETF佣金、计算净收益与底仓摊薄成本并沉淀在此账本。</p></div>`;
      return;
    }

    els.ledgerView.innerHTML = `
      ${kpiHtml}
      <div style="display:flex;justify-content:flex-end;margin-bottom:8px;">
        <button id="btn-etft-clear-trades" class="btn-ghost" type="button" style="font-size:11px;padding:4px 9px;">清空账本</button>
      </div>
      <div class="table-wrap">
        <table class="data-table">
          <thead>
            <tr>
              <th>日期 / 时段</th>
              <th>ETF</th>
              <th>方向</th>
              <th class="num">买入价</th>
              <th class="num">卖出价</th>
              <th class="num">做T股数</th>
              <th class="num">净价差</th>
              <th class="num">佣金</th>
              <th class="num">净收益</th>
              <th class="num">底仓成本变动</th>
              <th>备注</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            ${trades
              .map(
                (t) => `
                  <tr>
                    <td class="num" style="font-size:12px;">${esc(t.trade_date)}<br/><span class="flat">${esc(t.opened_at || "--")} → ${esc(t.closed_at || "--")}</span></td>
                    <td><strong>${esc(t.name)}</strong><br/><span class="num flat" style="font-size:11px;">${esc(t.code)}</span></td>
                    <td><span class="etft-pill ${t.direction === "正T" ? "regime-up" : "t0"}">${esc(t.direction)}</span></td>
                    <td class="num">${Number(t.buy_price).toFixed(3)}</td>
                    <td class="num">${Number(t.sell_price).toFixed(3)}</td>
                    <td class="num">${t.shares}</td>
                    <td class="num ${pctClass(t.net_spread_pct)}" style="font-weight:700;">${fmtSigned(t.net_spread_pct)}</td>
                    <td class="num flat">${Number(t.fee_yuan).toFixed(2)}元</td>
                    <td class="num ${pctClass(t.net_profit_yuan)}" style="font-weight:700;">${fmtSigned(t.net_profit_yuan, 2, "元")}</td>
                    <td class="num ${t.cost_delta < 0 ? "up" : t.cost_delta > 0 ? "down" : "flat"}">${t.cost_delta ? fmtSigned(t.cost_delta, 4, "元/股") : "-"}</td>
                    <td style="font-size:12px;color:var(--text-secondary);">${esc(t.note || "-")}</td>
                    <td><button class="btn-ghost btn-etft-del-trade" data-id="${esc(t.trade_id)}" type="button" style="font-size:11px;padding:2px 7px;">删除</button></td>
                  </tr>
                `
              )
              .join("")}
          </tbody>
        </table>
      </div>
    `;

    els.ledgerView.querySelectorAll(".btn-etft-del-trade").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const id = btn.getAttribute("data-id");
        await fetch(`/api/etf-t/trades/${encodeURIComponent(id)}`, { method: "DELETE" });
        await loadTrades();
        if (state.tick) renderKpis(state.tick);
      });
    });

    document.getElementById("btn-etft-clear-trades")?.addEventListener("click", async () => {
      await fetch("/api/etf-t/trades", { method: "DELETE" });
      await loadTrades();
      setStatus("已清空做T战绩账本。");
    });
  }

  function switchSubTab(tab) {
    state.activeSubTab = tab;
    document.querySelectorAll(".etft-subtab-btn").forEach((b) => {
      b.classList.toggle("active", b.getAttribute("data-etft-tab") === tab);
    });
    els.cardsGrid?.classList.toggle("hidden", tab !== "cards");
    els.ledgerView?.classList.toggle("hidden", tab !== "ledger");
    if (tab === "ledger") {
      loadTrades();
    }
  }

  function applyTick(tick) {
    state.tick = tick;
    updateBadge((tick.items || []).length);
    renderRibbon(tick);
    renderKpis(tick);
    renderPresets();
    renderAlerts(tick);
    renderCards(tick);

    if (tick.new_alerts && tick.new_alerts.length) {
      playAlertSound(tick.new_alerts);
      pushDesktopNotifications(tick.new_alerts);
    }
  }

  async function runTick({ simulate = false, simStep = 1, silentEmpty = false } = {}) {
    if (state.loading) return;
    state.loading = true;
    if (els.btnRefresh) els.btnRefresh.disabled = true;
    const src = els.sourceSelect ? els.sourceSelect.value : "live";

    try {
      const resp = await fetch("/api/etf-t/tick", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          simulate,
          sim_step: simStep,
          source: src,
          notify_webhook: Boolean(els.chkWebhook && els.chkWebhook.checked && !simulate),
        }),
      });
      if (!resp.ok) throw new Error((await resp.text()) || `HTTP ${resp.status}`);
      const d = await resp.json();
      const tick = d.tick;
      applyTick(tick);

      if (tick.warnings && tick.warnings.length) {
        setStatus(`ETF 做T 刷新提示：${tick.warnings.join("；")}`, true);
      } else if (simulate) {
        setStatus(
          `已进入【${SIM_STEP_LABELS[simStep] || `演练 ${simStep}/4`}】：可点击卡片「记录正T买入 / 反T卖出」后再点「演练模拟」体验闭环平T与自动摊薄成本！`
        );
      } else if (!silentEmpty) {
        const st = tick.stats || {};
        setStatus(
          `ETF 做T 刷新完成（${(tick.tick_time || "").slice(11)} · ${tick.t_window_label}）：跟踪 ${st.total ?? 0} 只 · 正T低吸 ${st.buy_t ?? 0} · 反T高抛 ${st.sell_t ?? 0} · 待平T闭环 ${st.close_t ?? 0}。`
        );
      }
    } catch (err) {
      setStatus(`ETF 做T 刷新失败：${err.message}`, true);
    } finally {
      state.loading = false;
      if (els.btnRefresh) els.btnRefresh.disabled = false;
    }
  }

  async function loadPresets() {
    try {
      const resp = await fetch("/api/etf-t/presets");
      if (resp.ok) {
        const d = await resp.json();
        state.presets = d.presets || [];
        renderPresets();
      }
    } catch {}
  }

  async function loadTrades() {
    try {
      const resp = await fetch("/api/etf-t/trades");
      if (resp.ok) {
        const d = await resp.json();
        state.trades = d.items || [];
        state.tradeSummary = d.summary || {};
        if (els.cntLedger) els.cntLedger.textContent = String(state.trades.length);
        renderLedger();
      }
    } catch {}
  }

  async function quickAddCode(code) {
    const src = els.sourceSelect ? els.sourceSelect.value : "live";
    setStatus(`正在拉取 ${code} 实时行情、IOPV 折溢价与 35 日 K 线校准 ATR 做T 阈值...`);
    try {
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
      updateBadge(d.total ?? 0);
      const item = (d.added || [])[0];
      state.simStep = 0;
      if (els.btnSim) els.btnSim.textContent = "演练模拟";
      await runTick({ simulate: false });
      if (item) {
        setStatus(
          `已加入自选做T：${item.name}(${item.code}) [${item.t0_eligible ? "T+0回转" : "T+1需底仓"}] · 14日ATR ${Number(item.atr14_pct).toFixed(2)}%。`
        );
      }
    } catch (err) {
      setStatus(`添加 ETF ${code} 失败：${err.message}`, true);
    }
  }

  function stopPolling() {
    state.polling = false;
    if (state.pollTimer) {
      clearInterval(state.pollTimer);
      state.pollTimer = null;
    }
    if (els.btnToggle) els.btnToggle.textContent = "开始自动盯T";
  }

  function startPolling() {
    const secs = Number(els.intervalSelect ? els.intervalSelect.value : 10);
    if (!secs || secs <= 0) {
      stopPolling();
      runTick({ simulate: false });
      return;
    }
    stopPolling();
    state.simStep = 0;
    if (els.btnSim) els.btnSim.textContent = "演练模拟";
    state.polling = true;
    if (els.btnToggle) els.btnToggle.textContent = `停止自动盯T (${secs}s)`;
    runTick({ simulate: false });
    state.pollTimer = setInterval(() => {
      runTick({ simulate: false });
    }, secs * 1000);
  }

  // Event listeners
  els.addForm?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const rawCode = (els.addCode?.value || "").trim();
    if (!rawCode) {
      setStatus("请输入 6 位 ETF 代码（支持逗号批量添加，如 512480, 588000, 513180）。", true);
      els.addCode?.focus();
      return;
    }
    const payload = {
      code: rawCode,
      t_mode: els.addMode?.value || "both",
      sensitivity: els.addSens?.value || "balanced",
      base_shares: parseInt(els.addBaseShares?.value || "0", 10) || 0,
      base_cost: parseFloat(els.addBaseCost?.value || "0") || 0,
      t_lot_shares: parseInt(els.addLot?.value || "0", 10) || 0,
      source: els.sourceSelect ? els.sourceSelect.value : "live",
    };

    if (els.btnAddSubmit) {
      els.btnAddSubmit.disabled = true;
      els.btnAddSubmit.textContent = "拉取并校准中...";
    }
    setStatus(`正在添加 ${rawCode} 并拉取 35 日前复权 K 线校准 ATR 振幅与做T阈值...`);
    try {
      const resp = await fetch("/api/etf-t/watchlist", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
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
      updateBadge(d.total ?? 0);
      if (els.addCode) els.addCode.value = "";
      if (els.addBaseShares) els.addBaseShares.value = "";
      if (els.addBaseCost) els.addBaseCost.value = "";
      if (els.addLot) els.addLot.value = "";
      state.simStep = 0;
      if (els.btnSim) els.btnSim.textContent = "演练模拟";
      switchSubTab("cards");
      await runTick({ simulate: false });

      const addedStr = (d.added || [])
        .map((x) => `${x.name}(${x.code}·${x.t0_eligible ? "T+0" : "T+1"}·ATR${Number(x.atr14_pct).toFixed(1)}%)`)
        .join("、");
      const errStr = (d.errors || []).length ? `；跳过无效代码：${d.errors.join("；")}` : "";
      setStatus(`已加入自选做T：${addedStr}${errStr}。`);
    } catch (err) {
      setStatus(`添加自选做T ETF 失败：${err.message}`, true);
    } finally {
      if (els.btnAddSubmit) {
        els.btnAddSubmit.disabled = false;
        els.btnAddSubmit.textContent = "+ 加入自选做T";
      }
    }
  });

  els.btnImportWatch?.addEventListener("click", async () => {
    const src = els.sourceSelect ? els.sourceSelect.value : "live";
    setStatus("正在从「ETF 波段自选」池导入自选 ETF 并校准做T阈值...");
    try {
      const resp = await fetch("/api/etf-t/import-from-etf-watchlist", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ source: src }),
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
      updateBadge(d.total ?? 0);
      await runTick({ simulate: false });
      setStatus(`导入完成：新增 ${(d.added || []).length} 只，已存在跳过 ${d.skipped || 0} 只，当前共跟踪 ${d.total} 只做T ETF。`);
    } catch (err) {
      setStatus(`导入失败：${err.message}`, true);
    }
  });

  els.btnToggle?.addEventListener("click", () => {
    if (state.polling) {
      stopPolling();
      setStatus("已暂停 ETF 做T 自动轮询。");
    } else {
      startPolling();
    }
  });

  els.intervalSelect?.addEventListener("change", () => {
    if (state.polling) startPolling();
  });

  els.btnRefresh?.addEventListener("click", () => {
    state.simStep = 0;
    if (els.btnSim) els.btnSim.textContent = "演练模拟";
    runTick({ simulate: false });
  });

  els.btnSim?.addEventListener("click", async () => {
    if (state.polling) stopPolling();
    // Auto-seed 3 popular ETFs (mock) if watchlist is empty so user gets instant demo!
    if (!state.tick || !(state.tick.items || []).length) {
      try {
        const res = await fetch("/api/etf-t/watchlist");
        const d = await res.json();
        if (!d.items || !d.items.length) {
          await fetch("/api/etf-t/watchlist", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              code: "588000,512480,513180",
              base_shares: 10000,
              t_lot_shares: 2000,
              source: "mock",
            }),
          });
        }
      } catch {}
    }
    state.simStep = (state.simStep % 4) + 1;
    if (els.btnSim) els.btnSim.textContent = `演练模拟 (${state.simStep}/4)`;
    switchSubTab("cards");
    await runTick({ simulate: true, simStep: state.simStep });
  });

  els.chkDesktop?.addEventListener("change", async () => {
    if (!els.chkDesktop.checked) return;
    if (typeof Notification === "undefined") {
      setStatus("当前浏览器不支持系统桌面通知。", true);
      els.chkDesktop.checked = false;
      return;
    }
    if (Notification.permission === "default") {
      const perm = await Notification.requestPermission();
      if (perm !== "granted") {
        setStatus("未获得浏览器桌面通知权限，已取消勾选。", true);
        els.chkDesktop.checked = false;
      } else {
        setStatus("已开启桌面系统通知：触发正T低吸、反T高抛或闭环平T时将实时弹窗提醒！");
      }
    } else if (Notification.permission === "denied") {
      setStatus("浏览器已拦截通知权限，请在地址栏权限设置中允许通知。", true);
      els.chkDesktop.checked = false;
    }
  });

  els.filterSignal?.addEventListener("change", (e) => {
    state.filterSignal = e.target.value;
    if (state.tick) renderCards(state.tick);
  });

  document.querySelectorAll(".etft-subtab-btn").forEach((btn) => {
    btn.addEventListener("click", () => switchSubTab(btn.getAttribute("data-etft-tab")));
  });

  els.btnClearAlerts?.addEventListener("click", async () => {
    try {
      await fetch("/api/etf-t/alerts", { method: "DELETE" });
      if (state.tick) {
        state.tick.recent_alerts = [];
        renderAlerts(state.tick);
      }
      setStatus("已清空做T即时提醒记录。");
    } catch (err) {
      setStatus(`清空提醒失败：${err.message}`, true);
    }
  });

  els.btnClearList?.addEventListener("click", async () => {
    try {
      stopPolling();
      await fetch("/api/etf-t/watchlist", { method: "DELETE" });
      updateBadge(0);
      state.simStep = 0;
      if (els.btnSim) els.btnSim.textContent = "演练模拟";
      await runTick({ simulate: false, silentEmpty: true });
      setStatus("已清空 ETF 做T 自选池。");
    } catch (err) {
      setStatus(`清空做T池失败：${err.message}`, true);
    }
  });

  window.__etftOnEnter = async () => {
    if (!state.bootstrapped) {
      state.bootstrapped = true;
      await Promise.all([loadPresets(), loadTrades()]);
      await runTick({ simulate: false, silentEmpty: true });
    } else if (!state.tick) {
      await runTick({ simulate: false, silentEmpty: true });
    }
  };

  // Startup: populate topbar badge count silently
  (async function bootstrapEtftBadge() {
    try {
      const res = await fetch("/api/etf-t/watchlist");
      if (res.ok) {
        const d = await res.json();
        updateBadge(d.total ?? (d.items || []).length);
      }
    } catch {}
  })();
})();
