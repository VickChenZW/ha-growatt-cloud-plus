const CARD = "growatt-solar-card";
const INTEGRATION = "growatt_cloud_plus";
const SERIES = [
  ["ac_power", "交流输出", "#f4a33b"],
  ["pv1_power", "PV1", "#30b69f"],
  ["pv2_power", "PV2", "#6e9df9"],
  ["pv3_power", "PV3", "#ae8bef"],
];
const SUFFIXES = {energy_total: "total_generation", pv_power: "pv_total_power",
  updated: "cloud_data_timestamp", frequency: "grid_frequency", status: "inverter_status"};
const esc = value => String(value ?? "").replace(/[&<>"']/g, ch =>
  ({"&":"&amp;", "<":"&lt;", ">":"&gt;", '"':"&quot;", "'":"&#39;"})[ch]);
const format = (n, digits = 2) => new Intl.NumberFormat("zh-CN", {maximumFractionDigits: digits}).format(n);
const numeric = raw => raw !== "" && raw != null && Number.isFinite(Number(raw)) ? Number(raw) : null;
const watts = (value, unit) => {
  const n = numeric(value);
  return n === null ? null : n * ({"kW": 1000, "MW": 1000000}[unit] ?? 1);
};
const kilowattHours = state => {
  const value = numeric(state?.state);
  const scale = {Wh: 0.001, kWh: 1, MWh: 1000}[state?.attributes?.unit_of_measurement];
  return value === null || value < 0 || scale === undefined ? null : value * scale;
};

class GrowattSolarCard extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({mode: "open"});
    this.hours = 24;
    this.history = {};
    this.hiddenSeries = new Set();
    this.requestId = 0;
    this.shadowRoot.addEventListener("click", event => {
      const button = event.target.closest("button");
      if (!button) return;
      if (button.dataset.hours) {
        const hours = Number(button.dataset.hours);
        if (hours === this.hours) return;
        this.hours = hours;
        this.history = {};
        this.historyKey = "";
        this.refreshHistory();
      } else if (button.dataset.series) {
        const key = button.dataset.series;
        if (this.hiddenSeries.has(key)) this.hiddenSeries.delete(key);
        else this.hiddenSeries.add(key);
        this.render();
      }
    });
  }

  static getStubConfig() { return {type: "custom:growatt-solar-card"}; }
  getCardSize() { return 9; }

  setConfig(config) {
    if (config.entities != null && (typeof config.entities !== "object" || Array.isArray(config.entities))) {
      throw new Error("entities 必须是一个字段到实体 ID 的映射");
    }
    const price = numeric(config.price_per_kwh);
    if (config.price_per_kwh != null && (price === null || price < 0)) {
      throw new Error("price_per_kwh 必须是大于或等于 0 的每千瓦时电价");
    }
    if (config.currency != null && !/^[A-Za-z]{3}$/.test(config.currency)) {
      throw new Error("currency 必须是三位货币代码，例如 CNY");
    }
    this.config = {...config};
    this.price = price;
    this.requestId++;
    this.historyKey = "";
    this.history = {};
    this.update();
  }

  set hass(hass) {
    this._hass = hass;
    if (!this.registryRequested && hass.callWS) {
      this.registryRequested = true;
      hass.callWS({type: "config/entity_registry/list"}).then(entries => {
        this.registry = Object.fromEntries(entries.filter(e => e.platform === INTEGRATION)
          .map(e => [e.entity_id, e]));
        this.update();
      }).catch(() => { /* Explicit YAML entity IDs remain usable. */ });
    }
    this.update();
  }

  update() {
    if (!this.config || !this._hass) return;
    const {states, devices = {}} = this._hass;
    const entities = {...this._hass.entities, ...this.registry};
    const own = Object.values(entities).filter(e => e.platform === INTEGRATION);
    const candidates = own.filter(e => e.unique_id?.endsWith("_ac_power")).map(e => e.entity_id);
    const fallback = Object.keys(states).filter(id => /^sensor\.growatt_.*_ac_power$/.test(id));
    const ac = this.config.entities?.ac_power || this.config.inverter ||
      (candidates.length === 1 ? candidates[0] : !candidates.length && fallback.length === 1 ? fallback[0] : null);
    const entry = entities[ac];
    const plantDevice = devices[entry?.device_id]?.via_device_id;
    const plantKey = entry?.unique_id?.match(/^(.+?_plant_\d+)_/)?.[1];
    const prefix = ac?.replace(/_ac_power$/, "");
    this.ambiguous = !ac && Math.max(candidates.length, fallback.length) > 1;
    this.entityFor = key => {
      if (this.config.entities?.[key]) return this.config.entities[key];
      if (key === "ac_power") return ac;
      if (/^plant_/.test(key)) {
        const suffix = key.slice(6);
        return own.find(e => (plantKey && e.unique_id === plantKey + "_overview_" + suffix) ||
          (plantDevice && e.device_id === plantDevice && e.unique_id?.endsWith("_" + suffix)))?.entity_id;
      }
      const exact = entry?.device_id &&
        own.find(e => e.device_id === entry.device_id && e.unique_id?.endsWith("_" + key))?.entity_id;
      if (exact) return exact;
      const fallbackKey = key.toLowerCase();
      return prefix && prefix !== ac ? prefix + "_" + (SUFFIXES[key] || fallbackKey) : null;
    };
    this.refreshHistory();
    this.render();
  }

  read(key) { return this._hass.states[this.entityFor(key)]; }

  measure(key, unit) {
    const state = this.read(key);
    const value = unit === "W" ? watts(state?.state, state?.attributes?.unit_of_measurement) : numeric(state?.state);
    if (value === null) return '<span class="muted">—</span>';
    if (unit === "W" && Math.abs(value) >= 1000) return `${format(value / 1000)} <small>kW</small>`;
    return `${format(value)}${unit ? ` <small>${unit}</small>` : ""}`;
  }

  estimatedValue(key) {
    if (this.price === null) return "";
    const energy = kilowattHours(this.read(key));
    const value = energy === null ? null : energy * this.price;
    if (value === null || !Number.isFinite(value)) return '<span class="amount muted">估算 —</span>';
    const currency = this.config.currency || this._hass.config?.currency || "CNY";
    const label = new Intl.NumberFormat("zh-CN", {style: "currency", currency}).format(value);
    return `<span class="amount">估算 ${esc(label)}</span>`;
  }

  async refreshHistory() {
    if (!this.entityFor) return;
    const requested = SERIES.map(([key]) => [key, this.entityFor(key)])
      .filter(([, id]) => id && this._hass.states[id]);
    const ids = [...new Set(requested.map(([, id]) => id))];
    const key = JSON.stringify([this.hours, requested]);
    if (key === this.historyKey && Date.now() < this.nextRefresh) return;
    this.historyKey = key;
    this.nextRefresh = Date.now() + 300_000;
    const requestId = ++this.requestId;
    this.historyError = false;
    this.loading = ids.length > 0;
    if (!ids.length) { this.history = {}; this.render(); return; }
    const end = Date.now();
    const start = end - this.hours * 3_600_000;
    const query = new URLSearchParams({
      filter_entity_id: ids.join(","), end_time: new Date(end).toISOString(), no_attributes: "",
    });
    this.render();
    try {
      const response = await this._hass.callApi("GET",
        `history/period/${encodeURIComponent(new Date(start).toISOString())}?${query}`);
      if (requestId !== this.requestId) return;
      const byId = new Map(response.map(rows => [rows[0]?.entity_id, rows]));
      this.history = Object.fromEntries(requested.map(([series, id]) => {
        const unit = this._hass.states[id]?.attributes?.unit_of_measurement;
        const points = (byId.get(id) || []).map(row => [
          Date.parse(row.last_changed || row.last_updated), watts(row.state, unit),
        ]).filter(([time]) => Number.isFinite(time))
          .sort((a, b) => a[0] - b[0]);
        return [series, points];
      }));
      this.range = [start, end];
    } catch {
      if (requestId !== this.requestId) return;
      this.historyError = true;
    } finally {
      if (requestId === this.requestId) {
        this.loading = false;
        this.render();
      }
    }
  }

  chart() {
    const active = SERIES.filter(([key]) => !this.hiddenSeries.has(key));
    const all = active.flatMap(([key]) => (this.history[key] || []).filter(([, value]) => value !== null));
    if (!this.range || !all.length) {
      const message = this.loading ? "正在读取历史数据…" : this.historyError ?
        "历史读取失败，请检查 HA 的历史记录。" : "暂无可显示的功率历史。";
      return `<div class="empty" role="status">${message}</div>`;
    }
    const [start, end] = this.range;
    const bounds = all.reduce(([min, max], [, n]) => [Math.min(min, n), Math.max(max, n)], [0, 1]);
    const step = 10 ** Math.floor(Math.log10((bounds[1] - bounds[0]) / 3));
    const top = Math.ceil(bounds[1] / step) * step;
    const bottom = Math.floor(bounds[0] / step) * step;
    const x = t => 55 + 523 * Math.max(0, Math.min(1, (t - start) / (end - start)));
    const y = v => 11 + 123 * (top - v) / (top - bottom);
    const dateOptions = this.hours === 24 ? {hour: "2-digit", minute: "2-digit"} : {month: "numeric", day: "numeric"};
    const timezone = this._hass.config?.time_zone;
    const tick = new Intl.DateTimeFormat("zh-CN", {...dateOptions, ...(timezone ? {timeZone: timezone} : {})});
    const grid = Array.from({length: 4}, (_, i) => {
      const value = top - (top - bottom) * i / 3;
      const label = top >= 1000 ? `${format(value / 1000, 1)} kW` : `${format(value, 1)} W`;
      return `<path class="gridline" d="M55 ${y(value)}H578"/><text x="49" y="${y(value) + 4}" text-anchor="end">${label}</text>`;
    }).join("");
    const dates = Array.from({length: 5}, (_, i) => {
      const time = start + (end - start) * i / 4;
      return `<text x="${x(time)}" y="158" text-anchor="${i === 4 ? "end" : "middle"}">${tick.format(time)}</text>`;
    }).join("");
    const paths = active.map(([key, , color]) => {
      let next = "M";
      const d = (this.history[key] || []).map(([time, value]) => {
        if (value === null) { next = "M"; return ""; }
        const part = `${next}${x(time).toFixed(1)} ${y(value).toFixed(1)}`;
        next = "L";
        return part;
      }).join(" ");
      const last = this.history[key]?.filter(([, value]) => value !== null).at(-1);
      return `<path d="${d}" fill="none" stroke="${color}" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"/>
        ${last ? `<circle cx="${x(last[0])}" cy="${y(last[1])}" r="3" fill="${color}"/>` : ""}`;
    }).join("");
    return `<svg viewBox="0 0 590 166" role="img" aria-label="逆变器交流输出与各路 PV 功率随时间变化">
      ${grid}${dates}${paths}</svg>`;
  }

  render() {
    if (!this.entityFor) return;
    const measure = (key, unit) => this.measure(key, unit);
    const status = this.read("status")?.state;
    const updated = this.read("updated")?.state;
    const when = updated && Number.isFinite(Date.parse(updated)) ?
      new Intl.DateTimeFormat("zh-CN", {hour: "2-digit", minute: "2-digit",
        timeZone: this._hass.config?.time_zone}).format(new Date(updated)) : "";
    const counters = [
      ["今日发电", this.read("plant_today_energy") ? "plant_today_energy" : "energy_today"],
      ["本月发电", "plant_monthly_energy"], ["本年发电", "plant_yearly_energy"],
      ["累计发电", this.read("plant_total_energy") ? "plant_total_energy" : "energy_total"],
    ].map(([label, key]) => `<div><span>${label}</span><strong>${measure(key, "kWh")}</strong>
      ${this.estimatedValue(key)}</div>`).join("");
    const rows = (prefixes, label) => prefixes.map(prefix => `<tr><th scope="row">${label(prefix)}</th>
      <td>${measure(prefix + "_voltage", "V")}</td><td>${measure(prefix + "_current", "A")}</td>
      <td>${this.read(prefix + "_apparent_power") ? measure(prefix + "_apparent_power", "VA") : measure(prefix + "_power", "W")}</td></tr>`).join("");
    const limits = [[24, "24 小时"], [168, "7 天"]].map(([hours, label]) =>
      `<button data-hours="${hours}" aria-pressed="${this.hours === hours}">${label}</button>`).join("");
    const legend = SERIES.map(([key, label, color]) => `<button data-series="${key}" style="--dot:${color}"
      aria-pressed="${!this.hiddenSeries.has(key)}"><i></i>${label}</button>`).join("");
    const configurationMessage = this.ambiguous ? "发现多台逆变器，请在卡片 YAML 中用 inverter 指定交流功率实体。" :
      "等待 Growatt Cloud Plus 交流功率实体。若已修改实体 ID，请在卡片 YAML 中指定 inverter。";
    const contents = !this.entityFor("ac_power") ? `<div class="empty">${configurationMessage}</div>` : `
      <div class="main"><div><span>当前交流输出</span><strong>${measure("ac_power", "W")}</strong></div>
        <div class="dc"><span>光伏输入</span><strong>${measure("pv_power", "W")}</strong></div></div>
      <div class="counters">${counters}</div>
      ${this.price !== null ? '<p class="estimate-note">金额按总发电量和设定电价估算，实际结算以电表和账单为准。</p>' : ""}
      <section><div class="section-head"><h3>功率曲线</h3><div class="controls">${limits}</div></div>
        <div class="legend">${legend}</div>${this.chart()}</section>
      <section><h3>PV 输入</h3><table><thead><tr><th>通道</th><th>电压</th><th>电流</th><th>功率</th></tr></thead>
        <tbody>${rows(["pv1", "pv2", "pv3"], key => key.toUpperCase())}</tbody></table></section>
      <section><h3>三相交流</h3><table><thead><tr><th>相位</th><th>电压</th><th>电流</th><th>功率</th></tr></thead>
        <tbody>${rows(["ac_r", "ac_s", "ac_t"], key => key.slice(-1).toUpperCase() + " 相")}</tbody></table></section>
      <footer><span>频率 ${measure("frequency", "Hz")}</span><span>逆变器温度 ${measure("temperature", "°C")}</span>
        <span>告警码 ${measure("warnCode", "")}</span></footer>`;
    const focus = this.shadowRoot.activeElement?.dataset;
    this.shadowRoot.innerHTML = `<style>
      :host{--solar:#da8829;display:block;container-type:inline-size;color:var(--primary-text-color);font-variant-numeric:tabular-nums}
      ha-card{overflow:hidden} header,.main,.counters,section,footer{padding:0 18px}
      header{display:flex;justify-content:space-between;gap:12px;align-items:center;padding-top:17px}
      header p,header h2,h3{margin:0} header p,span,.muted,small,svg text{color:var(--secondary-text-color);fill:var(--secondary-text-color)}
      header p,h3,table,footer{font-size:13px} header h2{font-size:21px;line-height:1.35}
      .badge{border-radius:20px;padding:5px 9px;background:color-mix(in srgb,var(--solar) 15%,transparent);white-space:nowrap;font-size:11px}
      .main{display:flex;justify-content:space-between;align-items:end;gap:10px;margin:16px 0;background:linear-gradient(112deg,color-mix(in srgb,var(--solar) 13%,transparent),transparent);padding-block:13px}
      .main strong,.counters strong{display:block;white-space:nowrap}.main strong{font-size:34px;line-height:1.15}.main small{font-size:16px}.dc{text-align:right}.dc strong{font-size:22px}
      .counters{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:8px}.counters div{min-width:0}.counters span,.main span{font-size:12px}.counters strong{font-size:16px}.counters small{font-size:10px}
      .counters .amount{display:block;margin-top:4px;color:var(--primary-text-color);overflow-wrap:anywhere}.counters .amount.muted{color:var(--secondary-text-color)}
      .estimate-note{margin:8px 18px 0;color:var(--secondary-text-color);font-size:11px}
      section{margin-top:17px}.section-head,.controls,.legend{display:flex;align-items:center;gap:6px}.section-head{justify-content:space-between}.legend{margin:6px 0 0;flex-wrap:wrap}
      button{font:inherit;font-size:11px;color:var(--primary-text-color);border:1px solid var(--divider-color);border-radius:12px;background:transparent;cursor:pointer;padding:3px 8px;min-height:25px}button[aria-pressed=true]{background:color-mix(in srgb,var(--solar) 13%,transparent)}
      i{display:inline-block;width:7px;height:7px;background:var(--dot);border-radius:50%;margin-right:4px}button[aria-pressed=false] i{opacity:.4}
      svg{width:100%;height:auto;display:block;overflow:visible}svg text{font-size:11px}.gridline{stroke:var(--divider-color);stroke-width:1}
      table{border-collapse:collapse;width:100%;margin-top:6px}td,th{text-align:right;padding:5px 0;border-bottom:1px solid var(--divider-color)}th:first-child{text-align:left}thead{color:var(--secondary-text-color)}
      footer{display:flex;flex-wrap:wrap;gap:10px 16px;padding-block:13px}.empty{text-align:center;padding:20px;color:var(--secondary-text-color)}
      @container (max-width:460px){.counters{grid-template-columns:repeat(2,minmax(0,1fr))}.main strong{font-size:28px}.dc strong{font-size:19px}}
    </style><ha-card><header><div><p>GROWATT · 光伏监控</p><h2>${esc(this.config.title || "光伏发电")}</h2></div>
      ${status && !["unknown", "unavailable"].includes(status) ? `<span class="badge">${esc(status === "Normal" ? "正常" : status)}${when ? ` · ${esc(when)}` : ""}</span>` : ""}
      </header>${contents}</ha-card>`;
    if (focus?.hours || focus?.series) {
      for (const button of this.shadowRoot.querySelectorAll("button")) {
        if ((focus.hours && button.dataset.hours === focus.hours) ||
            (focus.series && button.dataset.series === focus.series)) button.focus({preventScroll: true});
      }
    }
  }
}

if (!customElements.get(CARD)) {
  customElements.define(CARD, GrowattSolarCard);
  window.customCards = window.customCards || [];
  window.customCards.push({type: CARD, name: "Growatt 光伏卡片", description: "光伏、三相交流和功率曲线", preview: true});
}
