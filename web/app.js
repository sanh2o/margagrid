(function () {
  "use strict";

  const state = {
    overview: null,
    selectedSpine: null,
    selectedReality: null,
    avSim: {
      metro: "new_york",
      regime: "new_av_rules_close_platoon",
      evTech: "long_life_cheap_ev_av",
      results: null,
    },
  };

  function esc(val) {
    return String(val == null ? "" : val)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function fmtNum(n) {
    return Number(n || 0).toLocaleString("en-US");
  }

  function setError(msg) {
    const el = document.getElementById("error-banner");
    if (!msg) {
      el.classList.add("hidden");
      el.textContent = "";
      return;
    }
    el.textContent = msg;
    el.classList.remove("hidden");
  }

  function activateTab(tabName) {
    const tabs = document.querySelectorAll(".tab");
    const panels = document.querySelectorAll(".panel");
    let matched = false;
    tabs.forEach((b) => {
      const isMatch = b.dataset.tab === tabName;
      b.classList.toggle("active", isMatch);
      if (isMatch) matched = true;
    });
    if (!matched) tabName = "overview";
    tabs.forEach((b) => b.classList.toggle("active", b.dataset.tab === tabName));
    panels.forEach((p) => p.classList.toggle("active", p.id === `tab-${tabName}`));
    if (window.MargaGridSimulator) {
      window.MargaGridSimulator.setVisible(tabName === "simulator");
    }
    document.dispatchEvent(new CustomEvent("margagrid:tab", { detail: tabName }));
  }

  function scoreBadge(val) {
    const map = {
      available_high_res: ["pill-teal", "High-Res"],
      available_coarse: ["pill-indigo", "Coarse"],
      proxy_only: ["pill-amber", "Proxy Only"],
      missing: ["pill-terra", "Missing"],
      restricted: ["pill-terra", "Restricted"],
    };
    const [cls, label] = map[val] || ["pill-amber", val || "unknown"];
    return `<span class="pill ${cls}">${esc(label)}</span>`;
  }

  function renderHBarSvg(rows, labelKey, valKey, unit, fillColor) {
    if (!rows || !rows.length) return `<p class="muted">No records.</p>`;
    const maxVal = Math.max(...rows.map((r) => Number(r[valKey] || 0)), 1);
    const barH = 22;
    const gap = 6;
    const width = 520;
    const labelW = 140;
    const chartW = 285;
    const height = rows.length * (barH + gap) + 8;
    const items = rows.map((r, i) => {
      const y = i * (barH + gap) + 4;
      const val = Number(r[valKey] || 0);
      const w = Math.max(2, (val / maxVal) * chartW);
      return `
        <text x="${labelW - 8}" y="${y + 15}" text-anchor="end" font-size="11.5" font-family="ui-monospace, monospace" fill="#1F272D">${esc(r[labelKey])}</text>
        <rect x="${labelW}" y="${y + 3}" width="${w.toFixed(1)}" height="${barH - 6}" rx="3" fill="${fillColor}"/>
        <text x="${labelW + w + 6}" y="${y + 15}" font-size="11.5" font-family="ui-monospace, monospace" fill="#4C5760">${fmtNum(val)}${unit ? " " + esc(unit) : ""}</text>
      `;
    }).join("");
    return `<svg viewBox="0 0 ${width} ${height}" width="100%" role="img">${items}</svg>`;
  }

  function renderHourlySvg(hourly) {
    if (!hourly || !hourly.length) return `<p class="muted">No hourly timestamps available.</p>`;
    const byHour = Array.from({ length: 24 }, (_, h) => {
      const found = hourly.find((x) => x.hour === h);
      return found ? Number(found.count) : 0;
    });
    const maxVal = Math.max(...byHour, 1);
    const w = 520;
    const h = 150;
    const padL = 36;
    const padB = 24;
    const barW = (w - padL - 12) / 24;
    const bars = byHour.map((v, hr) => {
      const bh = (v / maxVal) * (h - padB - 14);
      const x = padL + hr * barW + 1.5;
      const y = h - padB - bh;
      const label = hr % 3 === 0 ? `<text x="${x + barW / 2 - 2}" y="${h - 6}" text-anchor="middle" font-size="10" font-family="ui-monospace, monospace" fill="#4C5760">${String(hr).padStart(2, "0")}</text>` : "";
      return `<rect x="${x.toFixed(1)}" y="${y.toFixed(1)}" width="${Math.max(4, barW - 3).toFixed(1)}" height="${bh.toFixed(1)}" rx="2" fill="#C0553A"><title>${hr}:00 — ${fmtNum(v)} crashes</title></rect>${label}`;
    }).join("");
    return `<svg viewBox="0 0 ${w} ${h}" width="100%" role="img">${bars}</svg>`;
  }

  function renderOverview(ov) {
    const p = ov.policy;
    const c = ov.counts;

    document.getElementById("gate-pill").textContent = `Active Gate: ${ov.active_gate}`;
    const siloPill = document.getElementById("silo-pill");
    siloPill.textContent = `Silo: ${p.silo_used_mb} MB / ${p.silo_cap_gb} GB`;
    siloPill.className = `pill ${p.silo_ok && p.disk_ok ? "pill-teal" : "pill-terra"}`;
    document.getElementById("footer-ts").textContent = `Last scan: ${ov.generated_at}`;

    const kpis = [
      ["Layer-0 Spines", fmtNum(c.spines), `${fmtNum(c.total_edges)} edges · ${fmtNum(c.total_road_km)} km`],
      ["Layer-1 Reality", fmtNum(c.reality_datasets), `${fmtNum(c.total_crash_rows)} empirical records`],
      ["Active Lenses (WIP)", `${c.lenses} / ${p.max_active_lenses}`, `${c.metros} Metro Packs built`],
      ["Locked Sources", fmtNum(c.sources), `${c.audits} region scarcity ledgers`],
      ["Disk Free (/)", `${p.disk_free_gb} GB`, `Floor ${p.disk_floor_gb} GB (${p.disk_ok ? "OK" : "BELOW FLOOR"})`],
      ["Backlog Ideas", fmtNum(c.ideas), "Parked until WIP slot opens"],
    ];
    document.getElementById("kpi-grid").innerHTML = kpis.map(([lbl, val, sub]) => `
      <div class="kpi">
        <div class="kpi-label">${esc(lbl)}</div>
        <div class="kpi-val">${esc(val)}</div>
        <div class="kpi-sub">${esc(sub)}</div>
      </div>
    `).join("");

    const siloPct = Math.min(100, (p.silo_used_mb / (p.silo_cap_gb * 1024)) * 100);
    const scratchPct = Math.min(100, (p.scratch_used_mb / (p.scratch_cap_gb * 1024)) * 100);
    const diskUsedPct = Math.min(100, ((p.disk_total_gb - p.disk_free_gb) / Math.max(p.disk_total_gb, 1)) * 100);
    const lensPct = Math.min(100, (p.active_lens_count / Math.max(p.max_active_lenses, 1)) * 100);

    document.getElementById("guardrails-body").innerHTML = `
      <div class="meter">
        <div class="meter-head"><span>Tier-0 Local Silo (<code>${esc(p.silo_dir)}</code>)</span><span class="mono">${p.silo_used_mb} MB / ${p.silo_cap_gb} GB</span></div>
        <div class="meter-track"><div class="meter-fill ${siloPct > 85 ? "danger" : ""}" style="width:${Math.max(1.5, siloPct).toFixed(1)}%"></div></div>
      </div>
      <div class="meter">
        <div class="meter-head"><span>Ephemeral Scratch (<code>_scratch/</code>)</span><span class="mono">${p.scratch_used_mb} MB / ${p.scratch_cap_gb} GB</span></div>
        <div class="meter-track"><div class="meter-fill ${scratchPct > 80 ? "warn" : "sage"}" style="width:${Math.max(0.5, scratchPct).toFixed(1)}%"></div></div>
      </div>
      <div class="meter">
        <div class="meter-head"><span>Host Disk Utilization (Floor ${p.disk_floor_gb} GB free)</span><span class="mono">${p.disk_free_gb} GB free / ${p.disk_total_gb} GB</span></div>
        <div class="meter-track"><div class="meter-fill ${p.disk_ok ? "" : "danger"}" style="width:${diskUsedPct.toFixed(1)}%"></div></div>
      </div>
      <div class="meter">
        <div class="meter-head"><span>Intelligence Lens WIP Cap</span><span class="mono">${p.active_lens_count} / ${p.max_active_lenses} active</span></div>
        <div class="meter-track"><div class="meter-fill sage" style="width:${lensPct.toFixed(1)}%"></div></div>
      </div>
      <p class="muted">Tier-1 Cloud Lake: <code>${esc(p.drive_remote)}</code></p>
    `;

    document.getElementById("gates-body").innerHTML = (ov.gates || []).map((g) => {
      const cls = g.status === "approved" ? "pill-sage" : "pill-amber";
      const unlocks = (g.unlocks || []).map((u) => esc(u)).join(" · ");
      return `
        <div class="gate-row">
          <div>
            <strong>${esc(g.gate_id)} — ${esc(g.name)}</strong>
            <div class="muted">${unlocks}</div>
          </div>
          <span class="pill ${cls}">${esc(g.status)}${g.approved_at ? " (" + esc(g.approved_at) + ")" : ""}</span>
        </div>
      `;
    }).join("");

    const links = ov.links || [];
    document.getElementById("links-body").innerHTML = links.length
      ? `<table><thead><tr><th>Link Name</th><th>Target Path</th><th>Size</th><th>Status</th></tr></thead><tbody>` +
        links.map((l) => `<tr><td class="mono">${esc(l.name)}</td><td class="mono">${esc(l.target)}</td><td class="mono">${fmtNum(l.size_mb)} MB</td><td><span class="pill ${l.exists ? "pill-sage" : "pill-terra"}">${l.exists ? "Linked OK" : "Broken"}</span></td></tr>`).join("") +
        `</tbody></table>`
      : `<p class="muted">No external symlinks configured.</p>`;
  }

  function renderSpines(ov) {
    const spines = ov.spines || [];
    const grid = document.getElementById("spines-grid");
    if (!spines.length) {
      grid.innerHTML = `<div class="card"><p class="muted">No Layer-0 OSM spines compiled yet.</p></div>`;
      return;
    }
    grid.innerHTML = spines.map((s) => {
      const drivablePct = ((s.drivable_edge_count / Math.max(s.edge_count, 1)) * 100).toFixed(1);
      const cov = s.epistemic_coverage || {};
      const selected = state.selectedSpine === s.region_id ? "selected" : "";
      return `
        <article class="card card-clickable ${selected}" data-spine="${esc(s.region_id)}">
          <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;">
            <h3 style="margin:0;">${esc(s.region_id)}</h3>
            <span class="pill pill-teal">${esc(s.truth_tag)}</span>
          </div>
          <p class="muted mono" style="margin:4px 0 10px;">${esc(s.source_pbf)} · ${s.parquet_mb} MB Parquet</p>
          <div class="kpi-val" style="font-size:20px;">${fmtNum(s.total_road_km)} km</div>
          <div class="muted">${fmtNum(s.edge_count)} edges (${drivablePct}% drivable) · ${fmtNum(s.control_count || s.signal_count)} controls/signs</div>
          <div class="mono muted" style="margin-top:6px;">maxspeed meas: ${cov.maxspeed_measured_pct ?? "—"}% · lanes meas: ${cov.lanes_measured_pct ?? "—"}%</div>
        </article>
      `;
    }).join("");

    grid.querySelectorAll("[data-spine]").forEach((el) => {
      el.addEventListener("click", () => loadSpineDetail(el.dataset.spine));
    });
  }

  async function loadSpineDetail(regionId) {
    state.selectedSpine = regionId;
    renderSpines(state.overview);
    const box = document.getElementById("spine-inspector");
    box.classList.remove("hidden");
    box.innerHTML = `<p class="muted">Querying DuckDB spine analytics for <code>${esc(regionId)}</code>…</p>`;
    try {
      const res = await fetch(`./api/spine/${encodeURIComponent(regionId)}`);
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const d = await res.json();
      const topClasses = (d.highway_classes || []).slice(0, 10);
      const cells = d.top_crash_cells || [];
      const eb = d.epistemic_breakdown || {};
      const ep = d.manifest.epistemic_profile || {};
      const cov = d.manifest.epistemic_coverage || {};
      const ctrls = eb.controls_per_100km || [];
      box.innerHTML = `
        <div class="inspector-head">
          <div>
            <span class="kicker">LIVE DUCKDB SPINE INSPECTOR</span>
            <h3 style="margin:2px 0 0;">${esc(regionId)} — Network Geometry, Epistemic Truth &amp; Crash Hotspots</h3>
          </div>
          <span class="mono muted">SHA-256 ${esc((d.manifest.source_sha256 || "").slice(0, 12))}…</span>
        </div>
        <div style="display:flex;gap:8px;flex-wrap:wrap;margin-bottom:12px;">
          <span class="pill pill-teal">maxspeed MEASURED: ${cov.maxspeed_measured_pct ?? 0}% (${fmtNum(eb.maxspeed_measured_km)} km)</span>
          <span class="pill pill-amber">maxspeed ESTIMATED: ${fmtNum(eb.maxspeed_estimated_km)} km</span>
          <span class="pill pill-teal">lanes MEASURED: ${cov.lanes_measured_pct ?? 0}% (${fmtNum(eb.lanes_measured_km)} km)</span>
          <span class="pill pill-indigo">private ways: ${fmtNum(d.manifest.private_edge_count || 0)} (${fmtNum(eb.private_road_km)} km)</span>
          <span class="pill pill-sage">lit=yes: ${fmtNum(eb.lit_yes_km)} km · lit=? : ${fmtNum(eb.lit_unknown_km)} km</span>
        </div>
        <div class="triad-box">
          <div class="triad-col have">
            <span class="pill pill-teal">Have (MEASURED)</span>
            <ul class="triad-list">${(ep.have_measured || []).map((x) => `<li>${esc(x)}</li>`).join("")}</ul>
          </div>
          <div class="triad-col est">
            <span class="pill pill-amber">Estimating (ESTIMATED)</span>
            <ul class="triad-list">${(ep.estimated_inferred || []).map((x) => `<li>${esc(x)}</li>`).join("")}</ul>
          </div>
          <div class="triad-col ideal">
            <span class="pill pill-terra">Would Love to Have</span>
            <ul class="triad-list">${(ep.would_love_to_have || []).map((x) => `<li>${esc(x)}</li>`).join("")}</ul>
          </div>
        </div>
        <div class="split-2">
          <div class="chart-box">
            <h3>Road Length by Highway Class (km)</h3>
            ${renderHBarSvg(topClasses, "highway_class", "road_km", "km", "#1A6B6D")}
          </div>
          <div class="chart-box">
            <h3>Controls &amp; Signs Mapped in OSM (Total Count)</h3>
            ${ctrls.length ? renderHBarSvg(ctrls, "control_type", "count", "", "#4B7957") : renderHBarSvg(d.speed_bands, "band", "road_km", "km", "#445B7E")}
          </div>
        </div>
        <div class="chart-box" style="margin-top:12px;">
          <h3>Posted vs. Default Speed Bands (km)</h3>
          ${renderHBarSvg(d.speed_bands, "band", "road_km", "km", "#445B7E")}
        </div>
        <h3 style="margin-top:14px;">Top H3-r8 Cells with Overlapping Layer-1 Crashes (Normalized by Road km)</h3>
        ${cells.length ? `
          <div class="table-wrap">
            <table>
              <thead><tr><th>Dataset</th><th>H3 r8 Cell</th><th>Sample Street</th><th>Events</th><th>Fatal</th><th>Road km</th><th>Events / Road km (ESTIMATED proxy)</th></tr></thead>
              <tbody>
                ${cells.map((c) => `<tr><td class="mono">${esc(c.dataset_id)}</td><td class="mono">${esc(c.h3_r8)}</td><td>${esc(c.sample_road)}</td><td class="mono">${fmtNum(c.events)}</td><td class="mono">${fmtNum(c.fatal_events)}</td><td class="mono">${c.road_km}</td><td class="mono">${c.events_per_road_km}</td></tr>`).join("")}
              </tbody>
            </table>
          </div>
        ` : `<p class="muted">No overlapping geocoded Layer-1 crash cells for this spine yet.</p>`}
      `;
    } catch (err) {
      box.innerHTML = `<p class="banner banner-terra">Failed to load spine detail: ${esc(err.message)}</p>`;
    }
  }

  function renderReality(ov) {
    const items = ov.reality || [];
    const grid = document.getElementById("reality-grid");
    grid.innerHTML = items.map((r) => {
      const selected = state.selectedReality === r.dataset_id ? "selected" : "";
      const coordPct = r.row_count ? ((r.valid_coord_count / r.row_count) * 100).toFixed(1) : "0.0";
      return `
        <article class="card card-clickable ${selected}" data-reality="${esc(r.dataset_id)}">
          <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;">
            <h3 style="margin:0;">${esc(r.dataset_id)}</h3>
            <span class="pill pill-terra">${esc(r.category || "crashes")}</span>
          </div>
          <p class="muted mono" style="margin:4px 0 10px;">${esc(r.country)} · ${esc(r.year)} · ${r.parquet_mb} MB Parquet</p>
          <div class="kpi-val" style="font-size:20px;">${fmtNum(r.row_count)} rows</div>
          <div class="muted">${fmtNum(r.valid_coord_count)} geocoded (${coordPct}%) · ${fmtNum(r.vehicle_row_count)} vehicle rows</div>
        </article>
      `;
    }).join("");

    grid.querySelectorAll("[data-reality]").forEach((el) => {
      el.addEventListener("click", () => loadRealityDetail(el.dataset.reality));
    });

    const overlaps = ov.h3_overlaps || [];
    document.getElementById("overlap-matrix").innerHTML = overlaps.length
      ? `<table><thead><tr><th>Layer-0 Spine</th><th>Layer-1 Dataset</th><th>Matched Events</th><th>Distinct H3-r8 Cells</th></tr></thead><tbody>` +
        overlaps.map((o) => `<tr><td class="mono">${esc(o.spine_id)}</td><td class="mono">${esc(o.dataset_id)}</td><td class="mono">${fmtNum(o.matched_events)}</td><td class="mono">${fmtNum(o.matched_h3_cells)}</td></tr>`).join("") +
        `</tbody></table>`
      : `<p class="muted">No geocoded cross-layer overlaps yet.</p>`;
  }

  async function loadRealityDetail(datasetId) {
    state.selectedReality = datasetId;
    renderReality(state.overview);
    const box = document.getElementById("reality-inspector");
    box.classList.remove("hidden");
    box.innerHTML = `<p class="muted">Querying DuckDB reality analytics for <code>${esc(datasetId)}</code>…</p>`;
    try {
      const res = await fetch(`./api/reality/${encodeURIComponent(datasetId)}`);
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const d = await res.json();
      box.innerHTML = `
        <div class="inspector-head">
          <div>
            <span class="kicker">LIVE DUCKDB REALITY INSPECTOR</span>
            <h3 style="margin:2px 0 0;">${esc(datasetId)} — Temporal &amp; Vehicle-Mix Breakdown</h3>
          </div>
          <span class="mono muted">${esc(d.manifest.geocoding_level)}</span>
        </div>
        <div class="split-2">
          <div class="chart-box">
            <h3>24-Hour Crash Distribution (Local Hour)</h3>
            ${renderHourlySvg(d.hourly)}
          </div>
          <div class="chart-box">
            <h3>Severity Breakdown</h3>
            ${renderHBarSvg(d.severity, "label", "count", "", "#B58129")}
          </div>
        </div>
        ${(d.top_vehicle_makes || []).length ? `
          <div class="chart-box" style="margin-top:12px;">
            <h3>Top Involved Vehicle Makes (from paired vehicle Parquet)</h3>
            ${renderHBarSvg(d.top_vehicle_makes, "make", "count", "", "#445B7E")}
          </div>
        ` : ""}
      `;
    } catch (err) {
      box.innerHTML = `<p class="banner banner-terra">Failed to load reality detail: ${esc(err.message)}</p>`;
    }
  }

  function renderAudits(ov) {
    const spines = ov.spines || [];
    const osmEl = document.getElementById("osm-epistemic-table");
    if (spines.length) {
      osmEl.innerHTML = `
        <table>
          <thead>
            <tr>
              <th>Spine Region</th>
              <th>Road km</th>
              <th>maxspeed MEASURED</th>
              <th>lanes MEASURED</th>
              <th>lit tagged</th>
              <th>surface tagged</th>
              <th>turn:lanes</th>
              <th>freight limits</th>
              <th>private edges</th>
              <th>signals / 100km</th>
              <th>stop+yield / 100km</th>
              <th>crossings / 100km</th>
              <th>calming / 100km</th>
            </tr>
          </thead>
          <tbody>
            ${spines.map((s) => {
              const cov = s.epistemic_coverage || {};
              const cc = s.control_type_counts || {};
              const km = Math.max(Number(s.total_road_km || 0), 0.1);
              const per100 = (n) => ((Number(n || 0) / km) * 100).toFixed(1);
              return `
                <tr>
                  <td class="mono"><strong>${esc(s.region_id)}</strong></td>
                  <td class="mono">${fmtNum(s.total_road_km)}</td>
                  <td class="mono">${cov.maxspeed_measured_pct ?? 0}%</td>
                  <td class="mono">${cov.lanes_measured_pct ?? 0}%</td>
                  <td class="mono">${cov.lit_measured_pct ?? 0}%</td>
                  <td class="mono">${cov.surface_measured_pct ?? 0}%</td>
                  <td class="mono">${cov.turn_lanes_measured_pct ?? 0}%</td>
                  <td class="mono">${cov.freight_limits_measured_pct ?? 0}%</td>
                  <td class="mono">${fmtNum(s.private_edge_count || 0)}</td>
                  <td class="mono">${per100(cc.traffic_signals || s.signal_count)}</td>
                  <td class="mono">${per100((cc.stop || 0) + (cc.give_way || 0))}</td>
                  <td class="mono">${per100(cc.crossing || 0)}</td>
                  <td class="mono">${per100(cc.traffic_calming || 0)}</td>
                </tr>
              `;
            }).join("")}
          </tbody>
        </table>
      `;
    } else {
      osmEl.innerHTML = `<p class="muted">No compiled OSM spines found.</p>`;
    }

    const audits = ov.data_audits || [];
    const dims = ov.audit_dimensions || [];
    if (!audits.length) {
      document.getElementById("audit-matrix").innerHTML = `<p class="muted">No data_audit/*.yaml files found.</p>`;
      document.getElementById("triad-grid").innerHTML = "";
      return;
    }
    const headers = audits.map((a) => `<th>${esc(a.region_id)}<br><span class="muted">${esc(a.geography)}</span></th>`).join("");
    const rows = dims.map((dim) => {
      const cells = audits.map((a) => `<td>${scoreBadge((a.dimensions || {})[dim])}</td>`).join("");
      return `<tr><td class="mono">${esc(dim)}</td>${cells}</tr>`;
    }).join("");
    document.getElementById("audit-matrix").innerHTML = `
      <table>
        <thead><tr><th>Dimension</th>${headers}</tr></thead>
        <tbody>${rows}</tbody>
      </table>
    `;

    document.getElementById("triad-grid").innerHTML = audits.map((a) => {
      const t = a.epistemic_triad || {};
      return `
        <article class="card">
          <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;margin-bottom:8px;">
            <h3 style="margin:0;">${esc(a.region_id)}</h3>
            <span class="mono muted">${esc(a.geography)}</span>
          </div>
          <span class="pill pill-teal">Have (MEASURED)</span>
          <ul class="triad-list">${(t.have_measured || []).map((x) => `<li>${esc(x)}</li>`).join("")}</ul>
          <span class="pill pill-amber">Estimating (Proxy / Default)</span>
          <ul class="triad-list">${(t.estimating_via_proxy || []).map((x) => `<li>${esc(x)}</li>`).join("")}</ul>
          <span class="pill pill-terra">Would Love to Have</span>
          <ul class="triad-list">${(t.would_love_to_have || []).map((x) => `<li>${esc(x)}</li>`).join("")}</ul>
        </article>
      `;
    }).join("");
  }

  function renderGovernance(ov) {
    const sources = ov.sources || [];
    document.getElementById("sources-table").innerHTML = `
      <table>
        <thead><tr><th>Source ID</th><th>Region</th><th>Truth</th><th>SHA-256</th><th>Drive Archive / Link</th><th>License</th></tr></thead>
        <tbody>
          ${sources.map((s) => `
            <tr>
              <td class="mono">${esc(s.source_id)}</td>
              <td class="mono">${esc(s.region)}</td>
              <td><span class="pill pill-teal">${esc(s.truth_tag)}</span></td>
              <td class="mono">${s.sha256 ? esc(s.sha256.slice(0, 12)) + "…" : "external-link"}</td>
              <td class="mono">${esc(s.drive_raw_path || s.symlink_path || s.url)}</td>
              <td>${esc(s.license)}</td>
            </tr>
          `).join("")}
        </tbody>
      </table>
    `;

    const ideas = ov.ideas_backlog || [];
    document.getElementById("backlog-list").innerHTML = ideas.map((idea) => `
      <div class="backlog-item">
        <h4>${esc(idea.title)}</h4>
        <div class="muted">${esc(idea.question || "")}</div>
        <div class="mono muted" style="margin-top:4px;">Gate: ${esc(idea.target_gate || "TBD")} · Budget: ${esc(idea.compute___disk_estimate || "TBD")}</div>
      </div>
    `).join("");

    const articles = ov.constitution_articles || [];
    document.getElementById("constitution-list").innerHTML = articles.map((art) => `
      <div class="article-item">
        <h4>${esc(art.title)}</h4>
        <div class="muted">${esc(art.summary)}</div>
      </div>
    `).join("");
  }

  function renderBenchmarks(ov) {
    const b = ov.benchmarks || {};
    const regEl = document.getElementById("bench-regional");
    if (!b.regional_scarcity || !b.regional_scarcity.length) {
      regEl.innerHTML = `<p class="muted">Benchmarks not generated yet (pending pipeline run).</p>`;
      return;
    }

    regEl.innerHTML = `
      <table>
        <thead>
          <tr>
            <th>Continent / Region</th>
            <th>Spines</th>
            <th>Edges</th>
            <th>Road km</th>
            <th>maxspeed MEASURED</th>
            <th>lanes MEASURED</th>
            <th>lit tagged</th>
            <th>surface tagged</th>
            <th>turn:lanes</th>
            <th>controls / 100km</th>
          </tr>
        </thead>
        <tbody>
          ${b.regional_scarcity.map((r) => `
            <tr>
              <td><strong>${esc(r.geography)}</strong></td>
              <td class="mono">${fmtNum(r.spines)}</td>
              <td class="mono">${fmtNum(r.total_edges)}</td>
              <td class="mono">${fmtNum(r.total_road_km)}</td>
              <td class="mono">${r.avg_maxspeed_measured_pct}%</td>
              <td class="mono">${r.avg_lanes_measured_pct}%</td>
              <td class="mono">${r.avg_lit_measured_pct}%</td>
              <td class="mono">${r.avg_surface_measured_pct}%</td>
              <td class="mono">${r.avg_turn_lanes_measured_pct}%</td>
              <td class="mono">${r.avg_controls_per_100km}</td>
            </tr>
          `).join("")}
        </tbody>
      </table>
    `;

    document.getElementById("bench-fars-annual").innerHTML = renderHBarSvg(
      (b.us_fars_annual || []).map((x) => ({ label: String(x.year), val: x.fatalities })),
      "label", "val", "fatalities", "#C0553A"
    );
    document.getElementById("bench-fars-lighting").innerHTML = renderHBarSvg(
      b.us_fars_lighting || [],
      "condition", "crashes", "crashes", "#445B7E"
    );
    document.getElementById("bench-london-mix").innerHTML = renderHBarSvg(
      b.london_vehicle_mix || [],
      "mode", "share_pct", "%", "#1A6B6D"
    );

    const tax = (b.data_scarcity_tax || {}).exposure_rank_distortion || [];
    const taxNote = (b.data_scarcity_tax || {}).methodology_note || "";
    document.getElementById("bench-scarcity-tax").innerHTML = tax.length ? `
      <p class="muted" style="margin-top:0;">${esc(taxNote)}</p>
      <table>
        <thead>
          <tr>
            <th>City</th>
            <th>Measured Exposure Source</th>
            <th>Cells</th>
            <th>Spearman ρ (Proxy vs. Measured)</th>
            <th>Top-K Overlap</th>
            <th>Proxy False-Positive Tax</th>
            <th>Median Rank Shift</th>
            <th>P90 Rank Shift</th>
          </tr>
        </thead>
        <tbody>
          ${tax.map((t) => `
            <tr>
              <td><strong>${esc(t.city)}</strong></td>
              <td>${esc(t.exposure_source)}</td>
              <td class="mono">${fmtNum(t.cells_evaluated)}</td>
              <td class="mono"><strong>${t.spearman_rho_proxy_vs_measured}</strong></td>
              <td class="mono">${t.top_k_overlap_count}/${t.top_k} (${t.top_k_overlap_pct}%)</td>
              <td class="mono"><span class="pill pill-terra">${t.proxy_false_positive_pct}%</span></td>
              <td class="mono">${t.median_rank_shift} ranks (${t.median_rank_shift_pct_of_cells}%)</td>
              <td class="mono">${t.p90_rank_shift} ranks</td>
            </tr>
          `).join("")}
        </tbody>
      </table>
    ` : `<p class="muted">Run Gate G2 pipeline to populate empirical Data-Scarcity Tax.</p>`;

    const snapped = b.snapped_city_profiles || [];
    document.getElementById("bench-snapped").innerHTML = snapped.length ? snapped.map((sp) => `
      <div>
        <h4>${esc(sp.spine_id)} <span class="pill pill-teal">${sp.matched_pct}% snapped</span></h4>
        <p class="muted mono" style="margin:0 0 8px;">${fmtNum(sp.row_count)} crashes · median ${sp.median_snap_dist_m}m · P90 ${sp.p90_snap_dist_m}m · ${sp.within_30m_signal_pct}% within 30m of traffic signal</p>
        <div class="table-wrap">
          <table>
            <thead><tr><th>Highway Class</th><th>Crashes</th><th>KSI/Fatal</th><th>Crashes/km</th><th>maxspeed MEASURED</th><th>&le;30m Signal</th></tr></thead>
            <tbody>
              ${(sp.highway_class_breakdown || []).slice(0, 8).map((r) => `
                <tr>
                  <td class="mono">${esc(r.highway_class)}</td>
                  <td class="mono">${fmtNum(r.crashes)}</td>
                  <td class="mono">${fmtNum(r.ksi_or_fatal)}</td>
                  <td class="mono">${r.crashes_per_drivable_km ?? "—"}</td>
                  <td class="mono">${r.maxspeed_measured_pct}%</td>
                  <td class="mono">${r.signal_30m_pct}%</td>
                </tr>
              `).join("")}
            </tbody>
          </table>
        </div>
      </div>
    `).join("") : `<p class="muted">No snapped city crash profiles built yet.</p>`;

    const bodyRows = b.us_body_type_lethality || [];
    document.getElementById("bench-us-body").innerHTML = bodyRows.length ? `
      <table>
        <thead><tr><th>Vehicle Body Class</th><th>FARS Fatal</th><th>FARS Share</th><th>CRSS Share</th><th>Fatal / CRSS Index</th></tr></thead>
        <tbody>
          ${bodyRows.map((r) => `
            <tr>
              <td><strong>${esc(r.body_class)}</strong></td>
              <td class="mono">${fmtNum(r.fars_fatal_vehicles)}</td>
              <td class="mono">${r.fars_share_pct}%</td>
              <td class="mono">${r.crss_share_pct}%</td>
              <td class="mono"><span class="pill ${r.fatal_to_crss_ratio >= 1.5 ? "pill-terra" : "pill-teal"}">${r.fatal_to_crss_ratio ?? "—"}×</span></td>
            </tr>
          `).join("")}
        </tbody>
      </table>
    ` : `<p class="muted">Pending US body-type lethality table.</p>`;

    const vruRows = b.uk_vru_lethality || [];
    document.getElementById("bench-uk-vru").innerHTML = vruRows.length ? `
      <table>
        <thead><tr><th>Road User Group</th><th>UK Casualties</th><th>UK KSI</th><th>UK KSI Rate</th><th>UK Fatal Rate</th><th>London KSI Rate</th></tr></thead>
        <tbody>
          ${vruRows.map((r) => `
            <tr>
              <td><strong>${esc(r.vru_group)}</strong> ${r.is_vru ? `<span class="pill pill-amber">VRU</span>` : ""}</td>
              <td class="mono">${fmtNum(r.uk_casualties)}</td>
              <td class="mono">${fmtNum(r.uk_ksi)}</td>
              <td class="mono"><strong>${r.uk_ksi_rate_pct}%</strong></td>
              <td class="mono">${r.uk_fatality_rate_pct}%</td>
              <td class="mono">${r.london_ksi_rate_pct != null ? r.london_ksi_rate_pct + "%" : "—"}</td>
            </tr>
          `).join("")}
        </tbody>
      </table>
    ` : `<p class="muted">Pending UK STATS19 casualty tables.</p>`;

    const makes = b.us_vehicle_mix_comparison || [];
    document.getElementById("bench-us-makes").innerHTML = makes.length ? `
      <table>
        <thead><tr><th>Make</th><th>FARS Fatal</th><th>CRSS Weighted</th><th>FARS %</th><th>CRSS %</th><th>Ratio</th></tr></thead>
        <tbody>
          ${makes.map((m) => `<tr><td class="mono">${esc(m.make)}</td><td class="mono">${fmtNum(m.fars_fatal_vehicles)}</td><td class="mono">${fmtNum(m.crss_weighted_vehicles)}</td><td class="mono">${m.fars_share_pct ?? "—"}%</td><td class="mono">${m.crss_share_pct ?? "—"}%</td><td class="mono">${m.fatal_to_crss_ratio != null ? m.fatal_to_crss_ratio + "×" : "—"}</td></tr>`).join("")}
        </tbody>
      </table>
    ` : `<p class="muted">Pending multi-year FARS/CRSS vehicle tables.</p>`;

    const lrisk = b.london_exposure_risk || [];
    document.getElementById("bench-london-risk").innerHTML = lrisk.length ? `
      <table>
        <thead><tr><th>H3-r8 Cell</th><th>Sample Road</th><th>Collisions</th><th>KSI (Fatal/Serious)</th><th>Measured Daily VKT</th><th>Collisions / 1M VKT</th><th>Truth</th></tr></thead>
        <tbody>
          ${lrisk.map((r) => `
            <tr>
              <td class="mono">${esc(r.h3_r8)}</td>
              <td>${esc(r.sample_road)}</td>
              <td class="mono">${fmtNum(r.collisions)}</td>
              <td class="mono">${fmtNum(r.ksi)}</td>
              <td class="mono">${fmtNum(r.daily_vkt_measured)}</td>
              <td class="mono"><strong>${r.collisions_per_m_vkt}</strong></td>
              <td><span class="pill pill-teal">${esc(r.exposure_truth)}</span></td>
            </tr>
          `).join("")}
        </tbody>
      </table>
    ` : `<p class="muted">UK DfT AADF exposure Parquet not built yet.</p>`;

    const nrisk = b.nyc_exposure_risk || [];
    document.getElementById("bench-nyc-risk").innerHTML = nrisk.length ? `
      <table>
        <thead><tr><th>H3-r8 Cell</th><th>Counted Street (Borough)</th><th>Collisions</th><th>Injuries</th><th>Measured Daily Vol</th><th>Collisions / 1M Passes</th><th>Road-km Proxy</th><th>Truth</th></tr></thead>
        <tbody>
          ${nrisk.map((r) => `
            <tr>
              <td class="mono">${esc(r.h3_r8)}</td>
              <td>${esc(r.sample_road)} <span class="muted">(${esc(r.borough)})</span></td>
              <td class="mono">${fmtNum(r.collisions)}</td>
              <td class="mono">${fmtNum(r.injuries)}</td>
              <td class="mono">${fmtNum(r.avg_seg_daily_vol_measured)}</td>
              <td class="mono"><strong>${r.collisions_per_m_veh_passes}</strong></td>
              <td class="mono">${r.collisions_per_road_km_proxy}/km</td>
              <td><span class="pill pill-teal">${esc(r.exposure_truth)}</span></td>
            </tr>
          `).join("")}
        </tbody>
      </table>
    ` : `<p class="muted">NYC DOT measured volume exposure Parquet not built yet.</p>`;

    const mm = b.multimodal_freight || {};
    const mmSpines = mm.multimodal_spines || [];
    const mmMacro = mm.us_freight_macro_trends || [];
    const mmBorders = mm.na_border_freight_gateways || [];
    const mmWorld = mm.global_country_freight_safety || mm.global_8_country_freight || [];
    const mmReg = mm.regional_freight_safety || [];
    const mmEl = document.getElementById("bench-multimodal");
    if (mmEl) {
      mmEl.innerHTML = mmSpines.length ? `
        <div class="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Multimodal Gateway</th>
                <th>Total Rail km</th>
                <th>Freight Rail km</th>
                <th>Electrified %</th>
                <th>Total Hubs</th>
                <th>Ports/Ferry</th>
                <th>Airports</th>
                <th>Level Crossings</th>
                <th>Crashes in Freight Hub Cells</th>
                <th>Freight Limit Tag %</th>
              </tr>
            </thead>
            <tbody>
              ${mmSpines.map((s) => {
                const hc = s.hub_type_counts || {};
                const ports = (hc.port_terminal || 0) + (hc.ferry_terminal || 0);
                const airs = (hc.airport_aerodrome || 0) + (hc.air_cargo_terminal || 0);
                return `
                  <tr>
                    <td class="mono"><strong>${esc(s.region_id)}</strong></td>
                    <td class="mono">${fmtNum(s.total_rail_km)}</td>
                    <td class="mono">${fmtNum(s.freight_candidate_rail_km)}</td>
                    <td class="mono">${s.electrified_rail_pct}%</td>
                    <td class="mono">${fmtNum(s.hub_count)}</td>
                    <td class="mono">${fmtNum(ports)}</td>
                    <td class="mono">${fmtNum(airs)}</td>
                    <td class="mono">${fmtNum(s.level_crossing_count)}</td>
                    <td class="mono">${fmtNum(s.crashes_in_freight_hub_cells)}</td>
                    <td class="mono">${s.freight_limit_coverage_pct}%</td>
                  </tr>
                `;
              }).join("")}
            </tbody>
          </table>
        </div>
        ${mmReg.length ? `
          <h4 style="margin-top:14px;">6-Region Freight Throughput &amp; WHO Road Traffic Mortality Roll-Up (World Bank WDI)</h4>
          <div class="table-wrap">
            <table>
              <thead><tr><th>Region</th><th>Countries</th><th>Total Port TEU (MEASURED)</th><th>Total Rail (M ton-km)</th><th>Total Air (M ton-km)</th><th>Avg Road Mortality / 100k <span class="pill pill-amber">ESTIMATED</span></th></tr></thead>
              <tbody>
                ${mmReg.map((r) => `
                  <tr>
                    <td><strong>${esc(r.region)}</strong></td>
                    <td class="mono">${fmtNum(r.countries)}</td>
                    <td class="mono">${fmtNum(r.total_port_teu)}</td>
                    <td class="mono">${fmtNum(r.total_rail_m_ton_km)}</td>
                    <td class="mono">${fmtNum(r.total_air_m_ton_km)}</td>
                    <td class="mono"><strong>${r.avg_road_mortality_per_100k != null ? r.avg_road_mortality_per_100k : "—"}</strong></td>
                  </tr>
                `).join("")}
              </tbody>
            </table>
          </div>
        ` : ""}
        <div class="split-2" style="margin-top:14px;">
          <div>
            <h4>Global ${mmWorld.length}-Country Freight &amp; Road-Safety Benchmark (World Bank WDI / WHO)</h4>
            <div class="table-wrap">
              <table>
                <thead><tr><th>Country (Region)</th><th>Port TEU</th><th>Rail (M tkm)</th><th>Air (M tkm)</th><th>Road Mort./100k (EST)</th></tr></thead>
                <tbody>
                  ${mmWorld.map((w) => `
                    <tr>
                      <td><strong>${esc(w.country_name)}</strong> <span class="mono muted">(${esc(w.country_iso3)} · ${esc(w.region || "")})</span></td>
                      <td class="mono">${w.port_teu != null ? fmtNum(w.port_teu) : "—"}</td>
                      <td class="mono">${w.rail_m_ton_km != null ? fmtNum(w.rail_m_ton_km) : "—"}</td>
                      <td class="mono">${w.air_m_ton_km != null ? fmtNum(w.air_m_ton_km) : "—"}</td>
                      <td class="mono">${w.road_mortality_per_100k != null ? w.road_mortality_per_100k : "—"}</td>
                    </tr>
                  `).join("")}
                </tbody>
              </table>
            </div>
          </div>
          <div>
            <h4>US BTS / FRED Monthly Intermodal Freight Indices</h4>
            <div class="table-wrap">
              <table>
                <thead><tr><th>Series</th><th>Latest</th><th>Value</th><th>YoY %</th><th>5-Yr %</th></tr></thead>
                <tbody>
                  ${mmMacro.map((m) => `
                    <tr>
                      <td><strong>${esc(m.series_id)}</strong> <span class="muted">(${esc(m.mode)})</span></td>
                      <td class="mono">${esc(m.latest_month)}</td>
                      <td class="mono">${fmtNum(m.latest_value)}</td>
                      <td class="mono">${m.yoy_pct != null ? (m.yoy_pct >= 0 ? "+" : "") + m.yoy_pct + "%" : "—"}</td>
                      <td class="mono">${m.cum_5yr_pct != null ? (m.cum_5yr_pct >= 0 ? "+" : "") + m.cum_5yr_pct + "%" : "—"}</td>
                    </tr>
                  `).join("")}
                </tbody>
              </table>
            </div>
          </div>
        </div>
        ${mmBorders.length ? `
          <h4 style="margin-top:14px;">Top North American Land Ports of Entry — Trucks &amp; Loaded Rail Containers (US BTS ${esc(mmBorders[0].year)})</h4>
          <div class="table-wrap">
            <table>
              <thead><tr><th>Port of Entry</th><th>State</th><th>Border</th><th>Trucks</th><th>Loaded Truck Cont.</th><th>Loaded Rail Cont.</th><th>Trains</th></tr></thead>
              <tbody>
                ${mmBorders.slice(0, 10).map((g) => `
                  <tr>
                    <td><strong>${esc(g.port_name)}</strong></td>
                    <td>${esc(g.state)}</td>
                    <td class="mono">${esc(g.border)}</td>
                    <td class="mono"><strong>${fmtNum(g.trucks)}</strong></td>
                    <td class="mono">${fmtNum(g.truck_containers_loaded)}</td>
                    <td class="mono">${fmtNum(g.rail_containers_loaded)}</td>
                    <td class="mono">${fmtNum(g.trains)}</td>
                  </tr>
                `).join("")}
              </tbody>
            </table>
          </div>
        ` : ""}
      ` : `<p class="muted">Gate G5 multimodal &amp; freight benchmarks pending.</p>`;
    }

    const mh = b.municipal_hotspots || {};
    const blocks = Object.entries(mh).map(([city, rows]) => `
      <div>
        <h4>${esc(city)}</h4>
        <div class="table-wrap">
          <table>
            <thead><tr><th>H3-r8</th><th>Sample Street</th><th>Crashes</th><th>Injuries</th><th>Crashes / km</th></tr></thead>
            <tbody>
              ${rows.map((r) => `<tr><td class="mono">${esc(r.h3_r8)}</td><td>${esc(r.sample_road)}</td><td class="mono">${fmtNum(r.crashes)}</td><td class="mono">${fmtNum(r.injuries)}</td><td class="mono">${r.crashes_per_road_km}</td></tr>`).join("")}
            </tbody>
          </table>
        </div>
      </div>
    `).join("");
    document.getElementById("bench-municipal").innerHTML = blocks || `<p class="muted">Municipal injury feeds pending.</p>`;
  }

  async function renderLenses(ov) {
    const lenses = ov.lenses || [];
    const metros = ov.metros || [];
    const metrosEl = document.getElementById("metros-grid");
    const box = document.getElementById("lenses-body");

    if (metrosEl) {
      metrosEl.innerHTML = metros.length ? metros.map((m) => `
        <article class="card">
          <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;">
            <h3 style="margin:0;">${esc(m.metro_id)}</h3>
            <span class="pill ${m.exposure_truth === "MEASURED" ? "pill-teal" : "pill-amber"}">${esc(m.exposure_truth || "PROXY")}</span>
          </div>
          <p class="muted" style="margin:4px 0 8px;">${esc(m.title || "")}</p>
          <div class="mono" style="font-size:13px;line-height:1.6;">
            H3-r8 Cells: <strong>${fmtNum(m.h3_cell_count)}</strong> (${fmtNum(m.measured_exposure_cells)} measured exp)<br>
            Corridors: <strong>${fmtNum(m.corridor_count)}</strong> (${fmtNum(m.corridor_total_km)} km)<br>
            Snapped Crashes: <strong>${fmtNum(m.snapped_crash_count)}</strong> (med ${m.snapping_median_m ?? "—"}m)<br>
            OSM Measured: maxspeed ${m.maxspeed_measured_pct ?? 0}% · lanes ${m.lanes_measured_pct ?? 0}%
          </div>
        </article>
      `).join("") : `<p class="muted">No Metro Packs compiled yet.</p>`;
    }

    if (!lenses.length) {
      box.innerHTML = `
        <article class="card">
          <h3>0 / ${ov.policy.max_active_lenses} Intelligence Lenses Active (Gate ${esc(ov.active_gate || "G3")})</h3>
          <p class="muted">Drop any <code>manifest.json</code> under <code>main/lenses/&lt;id&gt;/</code> and this tab will populate automatically.</p>
        </article>
      `;
      return;
    }

    const details = await Promise.all(
      lenses.map(async (l) => {
        try {
          const r = await fetch(`./api/lens/${encodeURIComponent(l.lens_id)}`);
          if (!r.ok) return { manifest: l, results: null };
          return await r.json();
        } catch (_e) {
          return { manifest: l, results: null };
        }
      })
    );

    const htmlParts = details.map(({ manifest: l, results: res }) => {
      if (!res || res.status === "pending") {
        return `<article class="card"><span class="pill pill-sage">Active Lens ${esc(l.wip_slot || "")}</span><h3>${esc(l.title || l.lens_id)}</h3><p class="muted">Results pending.</p></article>`;
      }

      if (l.lens_id === "urban_av_sim_v2") {
        state.avSim.results = res;
        if (window.MargaGridSimulator) {
          window.MargaGridSimulator.mount(res);
        }
        return renderUrbanAvSimCard(res);
      }

      if (l.lens_id === "actuarial_gap_lab") {
        const reps = res.metro_reports || [];
        const ukVal = res.uk_ras4001_london_valuation || {};
        const frMtpl = res.france_mtpl_benchmark || {};
        const macroInf = res.macro_insurance_inflation || [];
        return `
          <article class="card" style="margin-top:16px;">
            <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;">
              <div>
                <span class="pill pill-sage">Active Lens ${esc(res.wip_slot || "2/2")}</span>
                <span class="pill pill-teal">CONSTITUTION ART. 9 PUBLIC DATA ONLY</span>
                <span class="pill pill-terra">RESEARCH ONLY · NON-ADVISORY</span>
              </div>
              <span class="mono muted">${fmtNum(res.total_cells_modeled)} measured-exposure H3 cells modeled</span>
            </div>
            <h3 style="margin-top:8px;">${esc(res.title)}</h3>
            <p class="muted">${esc(res.disclaimer || "")}</p>
            <div class="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>Metro</th>
                    <th>Cells</th>
                    <th>OOS Deviance Explained (D²)</th>
                    <th>90% Conformal Coverage</th>
                    <th>Overdispersion φ</th>
                    <th>Cross-Border Pairs</th>
                    <th>Excess Border Jump</th>
                    <th>Permutation p-val</th>
                  </tr>
                </thead>
                <tbody>
                  ${reps.map((r) => {
                    const bc = r.boundary_cliff_audit || {};
                    return `
                      <tr>
                        <td class="mono"><strong>${esc(r.metro_id)}</strong></td>
                        <td class="mono">${fmtNum(r.cells_modeled)}</td>
                        <td class="mono"><strong>${(r.d2_oos_total_vs_const * 100).toFixed(1)}%</strong></td>
                        <td class="mono">${r.conformal_90_empirical_coverage_pct}%</td>
                        <td class="mono">${r.overdispersion_phi}</td>
                        <td class="mono">${fmtNum(bc.adjacent_cross_border_pairs)}</td>
                        <td class="mono">${bc.excess_border_jump}</td>
                        <td class="mono">${bc.permutation_p_value ?? "—"}</td>
                      </tr>
                    `;
                  }).join("")}
                </tbody>
              </table>
            </div>
            <div class="split-2" style="margin-top:14px;">
              ${reps.map((r) => `
                <div>
                  <h4>${esc(r.metro_id)} — Physical Road Drivers (IRR per +1 SD)</h4>
                  <div class="table-wrap">
                    <table>
                      <thead><tr><th>Layer-0 Physical Feature</th><th>IRR (+1 SD)</th><th>Effect %</th></tr></thead>
                      <tbody>
                        ${(r.top_physical_elasticities || []).slice(0, 6).map((e) => `
                          <tr>
                            <td>${esc(e.label)}</td>
                            <td class="mono"><strong>${e.irr_per_1sd}×</strong></td>
                            <td class="mono">${e.effect_pct_per_1sd >= 0 ? "+" : ""}${e.effect_pct_per_1sd}%</td>
                          </tr>
                        `).join("")}
                      </tbody>
                    </table>
                  </div>
                  <h4 style="margin-top:12px;">${esc(r.metro_id)} — Territorial Physical-Risk Residuals (Obs / Pred)</h4>
                  <div class="table-wrap">
                    <table>
                      <thead><tr><th>Territory</th><th>Cells</th><th>Observed</th><th>Predicted</th><th>Obs/Pred Ratio</th><th>Gap</th></tr></thead>
                      <tbody>
                        ${(r.territory_residuals || []).slice(0, 8).map((t) => `
                          <tr>
                            <td><strong>${esc(t.territory)}</strong></td>
                            <td class="mono">${t.cells}</td>
                            <td class="mono">${fmtNum(t.observed_crashes)}</td>
                            <td class="mono">${fmtNum(t.predicted_from_physical_glm)}</td>
                            <td class="mono"><strong>${t.observed_to_predicted_ratio}×</strong></td>
                            <td class="mono">${t.residual_gap_pct >= 0 ? "+" : ""}${t.residual_gap_pct}%</td>
                          </tr>
                        `).join("")}
                      </tbody>
                    </table>
                  </div>
                </div>
              `).join("")}
            </div>
            ${ukVal.london_borough_loss_per_mvkt ? `
              <h4 style="margin-top:16px;">UK DfT RAS4001 Official Crash Valuation (${esc(ukVal.price_year)} GBP) — Greater London Annualized Loss: £${fmtNum(ukVal.london_annualized_total_loss_gbp_m)}M Total (£${fmtNum(ukVal.london_annualized_direct_economic_loss_gbp_m)}M Direct Economic/Insurable)</h4>
              <div class="table-wrap">
                <table>
                  <thead><tr><th>London Borough</th><th>Cells</th><th>4-Yr Collisions</th><th>Annual Total (£M)</th><th>Annual Direct (£M)</th><th>Annual MVKT</th><th>Total £ / 1M VKT</th><th>Direct £ / 1M VKT</th></tr></thead>
                  <tbody>
                    ${(ukVal.london_borough_loss_per_mvkt || []).slice(0, 10).map((b) => `
                      <tr>
                        <td><strong>${esc(b.borough)}</strong></td>
                        <td class="mono">${b.cells}</td>
                        <td class="mono">${fmtNum(b.collisions_4yr)}</td>
                        <td class="mono">£${b.annual_total_gbp_m}M</td>
                        <td class="mono">£${b.annual_direct_gbp_m}M</td>
                        <td class="mono">${b.annual_m_vkt}</td>
                        <td class="mono"><strong>£${fmtNum(b.total_gbp_per_m_vkt)}</strong></td>
                        <td class="mono">£${fmtNum(b.direct_gbp_per_m_vkt)}</td>
                      </tr>
                    `).join("")}
                  </tbody>
                </table>
              </div>
            ` : ""}
            ${frMtpl.policies ? `
              <h4 style="margin-top:16px;">Open French MTPL Pricing Benchmark (CC0 freMTPL2: ${fmtNum(frMtpl.policies)} policies · ${fmtNum(frMtpl.exposure_years)} policy-yrs · Pure Premium €${frMtpl.overall_pure_premium_eur}/yr · Mean Claim €${fmtNum(frMtpl.overall_mean_severity_eur)})</h4>
              <div class="split-2">
                <div class="table-wrap">
                  <table>
                    <thead><tr><th>Urban Area Band</th><th>Avg Density /km²</th><th>Policies</th><th>Freq / 100 yr</th><th>Mean Sev (€)</th><th>Pure Prem (€/yr)</th></tr></thead>
                    <tbody>
                      ${(frMtpl.by_urban_area_band || []).map((a) => `
                        <tr>
                          <td class="mono"><strong>Area ${esc(a.area_code)}</strong></td>
                          <td class="mono">${fmtNum(a.avg_density_km2)}</td>
                          <td class="mono">${fmtNum(a.policies)}</td>
                          <td class="mono">${a.freq_per_100_yr}</td>
                          <td class="mono">€${fmtNum(a.mean_severity_eur)}</td>
                          <td class="mono"><strong>€${a.pure_premium_eur}</strong></td>
                        </tr>
                      `).join("")}
                    </tbody>
                  </table>
                </div>
                <div class="table-wrap">
                  <table>
                    <thead><tr><th>Actuarial Risk Factor (Poisson GLM)</th><th>Relativity IRR (+1 SD)</th><th>Effect %</th></tr></thead>
                    <tbody>
                      ${(frMtpl.frequency_glm_relativities || []).map((f) => `
                        <tr>
                          <td>${esc(f.label)}</td>
                          <td class="mono"><strong>${f.irr_per_1sd}×</strong></td>
                          <td class="mono">${f.effect_pct_per_1sd >= 0 ? "+" : ""}${f.effect_pct_per_1sd}%</td>
                        </tr>
                      `).join("")}
                    </tbody>
                  </table>
                </div>
              </div>
            ` : ""}
            ${macroInf.length ? `
              <h4 style="margin-top:16px;">Transatlantic Auto Insurance vs. Claims-Severity Inflation (US BLS/FRED &amp; UK ONS MM23)</h4>
              <div class="table-wrap">
                <table>
                  <thead><tr><th>Series</th><th>Country</th><th>Latest Month</th><th>Index</th><th>YoY %</th><th>3-Yr Cum %</th><th>5-Yr Cum %</th></tr></thead>
                  <tbody>
                    ${macroInf.map((m) => `
                      <tr>
                        <td><strong>${esc(m.label)}</strong></td>
                        <td class="mono">${esc(m.country)}</td>
                        <td class="mono">${esc(m.latest_month)}</td>
                        <td class="mono">${m.latest_index}</td>
                        <td class="mono">${m.yoy_pct != null ? (m.yoy_pct >= 0 ? "+" : "") + m.yoy_pct + "%" : "—"}</td>
                        <td class="mono">${m.cum_3yr_pct != null ? (m.cum_3yr_pct >= 0 ? "+" : "") + m.cum_3yr_pct + "%" : "—"}</td>
                        <td class="mono">${m.cum_5yr_pct != null ? (m.cum_5yr_pct >= 0 ? "+" : "") + m.cum_5yr_pct + "%" : "—"}</td>
                      </tr>
                    `).join("")}
                  </tbody>
                </table>
              </div>
            ` : ""}
          </article>
        `;
      }

      return `<article class="card"><span class="pill pill-sage">Active Lens</span><h3>${esc(l.lens_id)}</h3><pre class="mono">${esc(JSON.stringify(l, null, 2))}</pre></article>`;
    });

    box.innerHTML = htmlParts.join("");
    bindAvSimControls();
  }

  function renderMultiLineSvg(seriesList, xValues, yLabel, maxYOverride) {
    const w = 540;
    const h = 210;
    const padL = 46;
    const padR = 16;
    const padT = 16;
    const padB = 30;
    const plotW = w - padL - padR;
    const plotH = h - padT - padB;
    const allY = seriesList.flatMap((s) => s.values);
    const maxY = maxYOverride || Math.max(1.2, ...allY) * 1.08;
    const xPos = (xv) => padL + (xv / 100.0) * plotW;
    const yPos = (yv) => padT + plotH - (Math.min(maxY, Math.max(0, yv)) / maxY) * plotH;

    const gridLines = [0.25, 0.5, 0.75, 1.0].map((frac) => {
      const yv = maxY * frac;
      const y = yPos(yv);
      return `<line x1="${padL}" y1="${y.toFixed(1)}" x2="${w - padR}" y2="${y.toFixed(1)}" stroke="#D3CEC2" stroke-dasharray="3 3"/><text x="${padL - 6}" y="${(y + 4).toFixed(1)}" text-anchor="end" font-size="10" font-family="ui-monospace, monospace" fill="#4C5760">${yv.toFixed(1)}</text>`;
    }).join("");

    const x90 = xPos(90);
    const pracLine = `<line x1="${x90.toFixed(1)}" y1="${padT}" x2="${x90.toFixed(1)}" y2="${padT + plotH}" stroke="#C0553A" stroke-width="1.5" stroke-dasharray="4 3"/><text x="${(x90 - 4).toFixed(1)}" y="${padT + 10}" text-anchor="end" font-size="9.5" font-family="ui-monospace, monospace" fill="#C0553A">90% Practical Cap</text>`;

    const xTicks = xValues.map((xv) => {
      const x = xPos(xv);
      return `<text x="${x.toFixed(1)}" y="${h - 8}" text-anchor="middle" font-size="10" font-family="ui-monospace, monospace" fill="#4C5760">${xv}%</text>`;
    }).join("");

    const lines = seriesList.map((s) => {
      const pts = s.values.map((yv, i) => `${xPos(xValues[i]).toFixed(1)},${yPos(yv).toFixed(1)}`).join(" ");
      const dots = s.values.map((yv, i) => `<circle cx="${xPos(xValues[i]).toFixed(1)}" cy="${yPos(yv).toFixed(1)}" r="3.2" fill="${s.color}"><title>${esc(s.label)} @ ${xValues[i]}%: ${yv}</title></circle>`).join("");
      return `<polyline fill="none" stroke="${s.color}" stroke-width="${s.bold ? "2.8" : "2"}" points="${pts}"/>${dots}`;
    }).join("");

    return `
      <svg viewBox="0 0 ${w} ${h}" width="100%" role="img" aria-label="${esc(yLabel)}">
        <line x1="${padL}" y1="${padT}" x2="${padL}" y2="${padT + plotH}" stroke="#B8B2A4"/>
        <line x1="${padL}" y1="${padT + plotH}" x2="${w - padR}" y2="${padT + plotH}" stroke="#B8B2A4"/>
        ${gridLines}
        ${pracLine}
        ${xTicks}
        ${lines}
      </svg>
    `;
  }

  function renderUrbanAvSimExplorer(res) {
    const selMetro = state.avSim.metro;
    const selRegime = state.avSim.regime;
    const selEv = state.avSim.evTech;
    const scenarios = res.scenarios || [];
    const regimes = res.regimes || [];
    const evProfiles = res.ev_tech_profiles || [];
    const mixMap = (res.vehicle_mix_comparisons || {})[selMetro] || {};
    const tcoRows = (res.tco_breakdowns || {})[selMetro] || [];

    const xVals = [0, 20, 40, 60, 75, 90, 100];
    const regimeColors = {
      legacy_rules_solo_av: "#6C767E",
      adaptive_v2i_curb_pricing: "#B58129",
      new_av_rules_close_platoon: "#1A6B6D",
      max_capacity_shared_av_transit: "#4B7957",
    };

    const capSeries = regimes.map((r) => {
      const vals = xVals.map((xp) => {
        const hit = scenarios.find(
          (s) => s.metro_id === selMetro && s.traffic_regime === r.id && s.ev_tech_profile === selEv && s.av_penetration_pct === xp
        );
        return hit ? hit.person_capacity_multiplier : 1.0;
      });
      return { label: r.short_label, color: regimeColors[r.id] || "#445B7E", values: vals, bold: r.id === selRegime };
    });

    const costSeries = evProfiles.map((ep, idx) => {
      const vals = xVals.map((xp) => {
        const hit = scenarios.find(
          (s) => s.metro_id === selMetro && s.traffic_regime === selRegime && s.ev_tech_profile === ep.id && s.av_penetration_pct === xp
        );
        return hit ? hit.scenario_cost_per_pax_km_usd : 0.0;
      });
      return { label: ep.short_label, color: idx === 0 ? "#C0553A" : "#1A6B6D", values: vals, bold: ep.id === selEv };
    });

    const stepRows = scenarios.filter(
      (s) => s.metro_id === selMetro && s.traffic_regime === selRegime && s.ev_tech_profile === selEv
    );
    const activeRegimeObj = regimes.find((r) => r.id === selRegime) || {};

    return `
      <div class="control-bar">
        <div class="control-group">
          <label for="av-metro-sel">City</label>
          <select id="av-metro-sel">
            ${(res.metro_summaries || []).map((m) => `<option value="${esc(m.metro_id)}" ${m.metro_id === selMetro ? "selected" : ""}>${esc(m.city_name)} (${esc(m.region_label)})</option>`).join("")}
          </select>
        </div>
        <div class="control-group">
          <label for="av-regime-sel">Traffic &amp; Rule Regime</label>
          <select id="av-regime-sel">
            ${regimes.map((r) => `<option value="${esc(r.id)}" ${r.id === selRegime ? "selected" : ""}>${esc(r.short_label)}</option>`).join("")}
          </select>
        </div>
        <div class="control-group">
          <label for="av-ev-sel">EV Lifecycle Tier</label>
          <select id="av-ev-sel">
            ${evProfiles.map((ep) => `<option value="${esc(ep.id)}" ${ep.id === selEv ? "selected" : ""}>${esc(ep.short_label)} (${fmtNum(ep.life_km)} km)</option>`).join("")}
          </select>
        </div>
        <div class="muted" style="flex:1;min-width:240px;">${esc(activeRegimeObj.description || "")}</div>
      </div>

      <div class="split-2">
        <div class="chart-box">
          <h4>Person-Throughput Capacity Multiplier vs. AV Penetration (0% → 100%)</h4>
          ${renderMultiLineSvg(capSeries, xVals, "Person Capacity Multiplier")}
          <div class="legend-row">
            ${capSeries.map((s) => `<span><i class="legend-dot" style="background:${s.color}"></i>${esc(s.label)}</span>`).join("")}
          </div>
        </div>
        <div class="chart-box">
          <h4>Passenger Cost per Person-km ($ USD/pax-km) — Current vs. Long-Life EV</h4>
          ${renderMultiLineSvg(costSeries, xVals, "Cost per Person-km USD")}
          <div class="legend-row">
            ${costSeries.map((s) => `<span><i class="legend-dot" style="background:${s.color}"></i>${esc(s.label)}</span>`).join("")}
          </div>
        </div>
      </div>

      <h4 style="margin-top:14px;">Progressive Penetration Sweep — ${esc(mixMap.city_name || selMetro)} · ${esc(activeRegimeObj.short_label || selRegime)}</h4>
      <div class="table-wrap">
        <table>
          <thead>
            <tr>
              <th>AV %</th>
              <th>Avg PCE</th>
              <th>Avg Occ (Pax)</th>
              <th>Road PCU Gain</th>
              <th>Person Cap ×</th>
              <th>Veh Needed Δ</th>
              <th>Peak Speed</th>
              <th>Active h/day</th>
              <th>Median Pax-km Δ</th>
              <th>$/Veh-km</th>
              <th>$/Pax-km</th>
              <th>Same-$ Pax-km ×</th>
            </tr>
          </thead>
          <tbody>
            ${stepRows.map((r) => `
              <tr class="${r.is_practical_full_av ? "row-highlight" : ""}">
                <td class="mono"><strong>${r.av_penetration_pct}%</strong>${r.is_practical_full_av ? ' <span class="pill pill-teal">Practical</span>' : r.is_theoretical_ceiling ? ' <span class="pill pill-amber">Ideal</span>' : ""}</td>
                <td class="mono">${r.avg_pce_per_veh}</td>
                <td class="mono">${r.avg_occupancy_passenger_veh}</td>
                <td class="mono">${r.road_pcu_capacity_gain_pct >= 0 ? "+" : ""}${r.road_pcu_capacity_gain_pct}%</td>
                <td class="mono"><strong>${r.person_capacity_multiplier}×</strong></td>
                <td class="mono">${r.vehicles_needed_delta_pct >= 0 ? "+" : ""}${r.vehicles_needed_delta_pct}%</td>
                <td class="mono">${r.scenario_speed_kph} km/h</td>
                <td class="mono">${r.fleet_active_hours_per_day} h</td>
                <td class="mono"><strong>${r.median_person_km_gain_pct >= 0 ? "+" : ""}${r.median_person_km_gain_pct}%</strong></td>
                <td class="mono">$${r.scenario_cost_per_veh_km_usd}</td>
                <td class="mono"><strong>$${r.scenario_cost_per_pax_km_usd}</strong></td>
                <td class="mono"><strong>${r.same_dollar_person_km_multiplier}×</strong></td>
              </tr>
            `).join("")}
          </tbody>
        </table>
      </div>

      <div class="split-2" style="margin-top:14px;">
        <div>
          <h4>Vehicle Mix &amp; Occupancy Shift — ${esc(mixMap.city_name || selMetro)} (0% → 90% New Rules)</h4>
          <p class="muted" style="margin:0 0 6px;">Mix provenance: <span class="pill pill-teal">${esc(mixMap.vehicle_mix_truth || "")}</span> · Avg PCE ${mixMap.baseline_avg_pce} → ${mixMap.av90_avg_pce} · Avg Pax Occ ${mixMap.baseline_avg_occ_pax} → <strong>${mixMap.av90_avg_occ_pax}</strong></p>
          <div class="table-wrap">
            <table>
              <thead><tr><th>Vehicle Class</th><th>0% Share</th><th>90% Share</th><th>PCE</th><th>Seats</th><th>0% Occ</th><th>90% Occ</th></tr></thead>
              <tbody>
                ${(mixMap.classes || []).map((c) => `
                  <tr>
                    <td>${esc(c.label)}</td>
                    <td class="mono">${c.baseline_share_pct}%</td>
                    <td class="mono"><strong>${c.av90_share_pct}%</strong></td>
                    <td class="mono">${c.pce}</td>
                    <td class="mono">${c.seat_capacity}</td>
                    <td class="mono">${c.baseline_occ}</td>
                    <td class="mono"><strong>${c.av90_occ}</strong></td>
                  </tr>
                `).join("")}
              </tbody>
            </table>
          </div>
        </div>
        <div>
          <h4>EV Lifecycle TCO Breakdown — ${esc(mixMap.city_name || selMetro)} ($/veh-km &amp; $/pax-km)</h4>
          <div class="table-wrap">
            <table>
              <thead><tr><th>Fleet Tier</th><th>CapEx+Fin</th><th>Energy</th><th>Maint</th><th>Ins</th><th>Ops/Park</th><th>Total $/km</th><th>$/pax-km (/$100)</th></tr></thead>
              <tbody>
                ${tcoRows.map((t) => `
                  <tr>
                    <td><strong>${esc(t.label)}</strong></td>
                    <td class="mono">$${(t.capex_dep_usd_km + t.finance_usd_km).toFixed(3)}</td>
                    <td class="mono">$${t.energy_usd_km.toFixed(3)}</td>
                    <td class="mono">$${t.maint_usd_km.toFixed(3)}</td>
                    <td class="mono">$${t.insurance_usd_km.toFixed(3)}</td>
                    <td class="mono">$${(t.parking_tolls_usd_km + t.labor_ops_usd_km).toFixed(3)}</td>
                    <td class="mono"><strong>$${t.total_veh_km_usd.toFixed(3)}</strong></td>
                    <td class="mono"><strong>$${t.blended_fleet_cost_per_pax_km_usd.toFixed(3)}</strong> (${fmtNum(t.pax_km_per_100_usd)} km)</td>
                  </tr>
                `).join("")}
              </tbody>
            </table>
          </div>
        </div>
      </div>
    `;
  }

  function renderUrbanAvSimCard(res) {
    const ms = res.metro_summaries || [];
    const corrByCity = res.top_corridor_impacts || {};
    return `
      <article class="card" style="margin-top:16px;">
        <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;">
          <div>
            <span class="pill pill-sage">Active Lens ${esc(res.wip_slot || "1/2")}</span>
            <span class="pill pill-teal">MEASURED Layer-0/1 Baseline</span>
            <span class="pill pill-amber">ASSUMED 90% Practical AV + EV TCO</span>
          </div>
          <div style="display:flex;gap:10px;align-items:center;flex-wrap:wrap;">
            <span class="mono muted">${fmtNum(res.scenario_count)} deterministic scenarios · Practical Full-AV Cap = ${esc(res.practical_full_av_penetration_pct || 90)}%</span>
            <button id="launch-sim-btn" class="btn" type="button">&#9654; Launch Playable Simulator</button>
          </div>
        </div>
        <h3 style="margin-top:8px;">${esc(res.title)}</h3>
        <p class="muted">${esc(res.disclaimer || "")}</p>

        <h4>3-City Comparison: Current Baseline (0%) vs. Practical Full-AV (90% New Rules + Long-Life EV) vs. Theoretical (100%)</h4>
        <div class="table-wrap">
          <table>
            <thead>
              <tr>
                <th>City (Region)</th>
                <th>Corridors &amp; Mix Truth</th>
                <th>0% Base Speed · Cost/pax-km</th>
                <th>90% Legacy Solo AV (Pax Cap ×)</th>
                <th>90% New Rules + Long EV: Pax Cap ×</th>
                <th>Veh Needed Δ</th>
                <th>Fleet Active h/day</th>
                <th>Median Pax-km Δ</th>
                <th>$/Pax-km · Same-$ ×</th>
                <th>100% Ideal Cap × (10% Friction Gap)</th>
              </tr>
            </thead>
            <tbody>
              ${ms.map((m) => {
                const s0 = m.scen_0_baseline || {};
                const s90L = m.scen_90_legacy_solo_current_ev || {};
                const s90 = m.scen_90_new_rules_long_life_ev || {};
                const s100 = m.scen_100_new_rules_long_life_ev || {};
                return `
                  <tr>
                    <td><strong>${esc(m.city_name || m.metro_id)}</strong><div class="muted mono">${esc(m.region_label)}</div></td>
                    <td class="mono">${fmtNum(m.corridor_count)} (${fmtNum(m.corridor_total_km)} km)<br><span class="pill ${m.exposure_truth === "MEASURED" ? "pill-teal" : "pill-amber"}">${esc(m.vehicle_mix_truth)}</span></td>
                    <td class="mono">${m.baseline_peak_speed_kph} km/h<br>$${s0.baseline_cost_per_pax_km_usd ?? "—"}/pax-km (${fmtNum(s0.baseline_pax_km_per_100_usd)}/$100)</td>
                    <td class="mono">${s90L.person_capacity_multiplier ?? "—"}×<br>(${s90L.vehicles_needed_delta_pct >= 0 ? "+" : ""}${s90L.vehicles_needed_delta_pct ?? 0}% veh)</td>
                    <td class="mono"><strong>${s90.person_capacity_multiplier ?? "—"}×</strong><br>(${s90.scenario_peak_pax_km_cap_m ?? "—"}M vs ${m.baseline_peak_pax_km_cap_m}M)</td>
                    <td class="mono"><strong>${s90.vehicles_needed_delta_pct ?? "—"}%</strong></td>
                    <td class="mono">${s90.fleet_active_hours_per_day ?? "—"} h/d<br>(${s90.private_cars_replaced_per_av ?? "—"}× cars/AV)</td>
                    <td class="mono"><strong>+${s90.median_person_km_gain_pct ?? "—"}%</strong><br>(${s0.baseline_median_daily_pax_km ?? "—"} → ${s90.scenario_median_daily_pax_km ?? "—"} km)</td>
                    <td class="mono"><strong>$${s90.scenario_cost_per_pax_km_usd ?? "—"}</strong><br><strong>${s90.same_dollar_person_km_multiplier ?? "—"}×/$</strong> (${s90.same_dollar_physically_absorbable_multiplier ?? "—"}× abs.)</td>
                    <td class="mono">${s100.person_capacity_multiplier ?? "—"}×<br><span class="muted">-${m.human_friction_cap_gap_90_vs_100_pct ?? "—"}% at 90%</span></td>
                  </tr>
                `;
              }).join("")}
            </tbody>
          </table>
        </div>

        <div id="av-sim-explorer">${renderUrbanAvSimExplorer(res)}</div>

        <h4 style="margin-top:16px;">Top Corridors — Baseline vs. 60% Adaptive V2I vs. 90% Practical New Rules</h4>
        <div class="split-2">
          ${Object.entries(corrByCity).map(([city, rows]) => `
            <div>
              <h4 style="margin:6px 0;">${esc(city)}</h4>
              <div class="table-wrap">
                <table>
                  <thead><tr><th>Corridor</th><th>Class</th><th>Lanes</th><th>Base km/h</th><th>60% Adapt</th><th>90% New Rules</th><th>90% Pax Cap ×</th></tr></thead>
                  <tbody>
                    ${rows.slice(0, 6).map((c) => `
                      <tr>
                        <td>${esc(c.corridor_name)}</td>
                        <td class="mono">${esc(c.primary_class)}</td>
                        <td class="mono">${c.avg_lanes}</td>
                        <td class="mono">${c.baseline_peak_speed_kph}</td>
                        <td class="mono">${c.scen_60pct_adaptive_speed_kph}</td>
                        <td class="mono"><strong>${c.scen_90pct_new_rules_speed_kph}</strong></td>
                        <td class="mono"><strong>${c.scen_90pct_pax_capacity_mult}×</strong></td>
                      </tr>
                    `).join("")}
                  </tbody>
                </table>
              </div>
            </div>
          `).join("")}
        </div>
      </article>
    `;
  }

  function bindAvSimControls() {
    const res = state.avSim.results;
    const explorer = document.getElementById("av-sim-explorer");
    if (!res || !explorer) return;
    const metroSel = document.getElementById("av-metro-sel");
    const regimeSel = document.getElementById("av-regime-sel");
    const evSel = document.getElementById("av-ev-sel");
    const rerender = () => {
      if (metroSel) state.avSim.metro = metroSel.value;
      if (regimeSel) state.avSim.regime = regimeSel.value;
      if (evSel) state.avSim.evTech = evSel.value;
      explorer.innerHTML = renderUrbanAvSimExplorer(res);
      bindAvSimControls();
    };
    if (metroSel) metroSel.addEventListener("change", rerender);
    if (regimeSel) regimeSel.addEventListener("change", rerender);
    if (evSel) evSel.addEventListener("change", rerender);
    const launchBtn = document.getElementById("launch-sim-btn");
    if (launchBtn) {
      launchBtn.addEventListener("click", () => {
        if (window.MargaGridSimulator) {
          window.MargaGridSimulator.setConfig({
            metro: state.avSim.metro,
            regime: state.avSim.regime,
            evTech: state.avSim.evTech,
          });
        }
        history.replaceState(null, "", "#simulator");
        activateTab("simulator");
      });
    }
  }

  async function refresh(force) {
    try {
      setError("");
      const res = await fetch(`./api/overview${force ? "?refresh=1" : ""}`);
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const ov = await res.json();
      state.overview = ov;
      renderOverview(ov);
      renderSpines(ov);
      renderReality(ov);
      renderAudits(ov);
      renderBenchmarks(ov);
      renderGovernance(ov);
      renderLenses(ov);
    } catch (err) {
      setError(`Dashboard refresh error: ${err.message}`);
    }
  }

  let paperLoaded = false;
  async function loadPaperStudy() {
    if (paperLoaded) return;
    const root = document.getElementById("paper-study-root");
    if (!root) return;
    try {
      const res = await fetch("./static/paper/study_results.json");
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const d = await res.json();
      const lon = d.exp1_spatial_exposure.london;
      const nyc = d.exp1_spatial_exposure.nyc;
      const f2 = d.exp2_fremtpl2_actuarial;
      const e3 = d.exp3_trends_ras4001;
      const e4 = d.exp4_inflation_attribution;
      const gap = e4.cumulative_gap_since_2019_12;
      root.innerHTML = `
        <article class="card">
          <h3>1-Minute Short-Equivalent Takeaway</h3>
          <p>Raw urban crash counts misrank <strong>${((1 - lon.top10pct_jaccard_raw_vs_rate) * 100).toFixed(1)}%</strong> of London top-decile hotspots (Jaccard ${lon.top10pct_jaccard_raw_vs_rate.toFixed(3)}) and <strong>${((1 - nyc.top10pct_jaccard_raw_vs_rate) * 100).toFixed(1)}%</strong> of NYC hotspots (Jaccard ${nyc.top10pct_jaccard_raw_vs_rate.toFixed(3)}) vs. measured traffic exposure. Meanwhile, 2021–2024 physical collisions stayed flat-to-down (US FARS ${e3.physical_changes.fars_fatalities_2021_2024_pct.toFixed(1)}%, UK ${e3.physical_changes.uk_collisions_2021_2024_pct.toFixed(1)}%) while UK Motor Insurance CPI jumped <strong>+${gap.uk_motor_ins_cpi_pct.toFixed(1)}%</strong> and US Private Auto PPI rose <strong>+${gap.us_private_auto_ppi_pct.toFixed(1)}%</strong> since 2019-12, lagging vehicle-maintenance YoY by <strong>${e4.best_lag_us_priv_ppi.lag_months} months</strong>.</p>
          <div class="paper-actions">
            <a class="paper-btn" href="./static/paper/urban_crash_exposure_insurance_inflation.pdf" target="_blank" rel="noopener">Open Manuscript PDF</a>
            <a class="paper-btn secondary" href="./static/paper/urban_crash_exposure_insurance_inflation.pdf" download>Download PDF</a>
            <a class="paper-btn secondary" href="./static/paper/study_results.json" download>Download study_results.json</a>
          </div>
        </article>
        <div class="kpi-grid">
          <div class="kpi"><span class="k">London J10% Overlap</span><span class="v">${lon.top10pct_jaccard_raw_vs_rate.toFixed(3)}</span><span class="s">ρ=${lon.spearman_raw_vs_rate.toFixed(3)} · ΔAIC=${fmtNum(Math.round(lon.delta_aic_pois_minus_nb2))}</span></div>
          <div class="kpi"><span class="k">NYC J10% Overlap</span><span class="v">${nyc.top10pct_jaccard_raw_vs_rate.toFixed(3)}</span><span class="s">ρ=${nyc.spearman_raw_vs_rate.toFixed(3)} · n=${nyc.n_h3_matched} H3</span></div>
          <div class="kpi"><span class="k">freMTPL2 Top-10% Loss</span><span class="v">${f2.portfolio.top_shares_eur_pct["10%"].toFixed(1)}%</span><span class="s">Gini ${f2.portfolio.sev_gini.toFixed(3)} · €${f2.portfolio.total_claims_eur_m.toFixed(2)}M</span></div>
          <div class="kpi"><span class="k">US FARS 2021–24</span><span class="v">${e3.physical_changes.fars_fatalities_2021_2024_pct.toFixed(1)}%</span><span class="s">CRSS +${e3.physical_changes.crss_weighted_crashes_2021_2024_pct.toFixed(1)}% · UK ${e3.physical_changes.uk_collisions_2021_2024_pct.toFixed(1)}%</span></div>
          <div class="kpi"><span class="k">UK Motor Ins. CPI</span><span class="v">+${gap.uk_motor_ins_cpi_pct.toFixed(1)}%</span><span class="s">since 2019-12 · US +${gap.us_private_auto_ppi_pct.toFixed(1)}%</span></div>
          <div class="kpi"><span class="k">Repair → Ins. Lag</span><span class="v">${e4.best_lag_us_priv_ppi.lag_months} mo</span><span class="s">r=${e4.best_lag_us_priv_ppi.corr_us_priv_ppi.toFixed(2)} US · ${e4.best_lag_uk_motor_cpi.corr_uk_motor_cpi.toFixed(2)} UK</span></div>
        </div>
        <article class="card">
          <h3>Publication Figures (Vector PDF in Manuscript · 300 dpi PNG Below)</h3>
          <div class="paper-fig-grid">
            <figure class="paper-fig"><img src="./static/paper/fig1_exposure_reranking.png" alt="Figure 1: Exposure reranking and NB2 IRRs" loading="lazy"><figcaption><strong>Figure 1.</strong> London raw crashes vs. measured VKT rate and NB2-GLM road-geometry multipliers.</figcaption></figure>
            <figure class="paper-fig"><img src="./static/paper/fig2_fremtpl2_actuarial.png" alt="Figure 2: freMTPL2 actuarial decomposition" loading="lazy"><figcaption><strong>Figure 2.</strong> French MTPL frequency gradient (Area A–F) vs. severity Lorenz concentration and GLM lift.</figcaption></figure>
            <figure class="paper-fig"><img src="./static/paper/fig3_crash_trends_ras4001.png" alt="Figure 3: Physical crash trends and RAS4001" loading="lazy"><figcaption><strong>Figure 3.</strong> US FARS/CRSS &amp; UK STATS19 physical crash trends alongside UK RAS4001 cost shares.</figcaption></figure>
            <figure class="paper-fig"><img src="./static/paper/fig4_inflation_attribution.png" alt="Figure 4: Inflation attribution" loading="lazy"><figcaption><strong>Figure 4.</strong> Rebased US/UK motor-insurance &amp; repair CPI/PPI trajectories and lead–lag pass-through.</figcaption></figure>
          </div>
        </article>
      `;
      paperLoaded = true;
    } catch (err) {
      root.innerHTML = `<article class="card"><p class="muted">Failed to load study results: ${esc(err.message)}</p></article>`;
    }
  }

  document.querySelectorAll(".tab").forEach((btn) => {
    btn.addEventListener("click", () => {
      const t = btn.dataset.tab;
      history.replaceState(null, "", `#${t}`);
      activateTab(t);
      if (t === "paper") loadPaperStudy();
    });
  });

  document.getElementById("refresh-btn").addEventListener("click", () => refresh(true));

  const initialTab = (location.hash || "#overview").replace("#", "");
  activateTab(initialTab);
  if (initialTab === "paper") loadPaperStudy();
  refresh(false);
})();
