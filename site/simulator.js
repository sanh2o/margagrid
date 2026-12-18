(function () {
  "use strict";

  const ROAD_LEN_M = 1000.0;
  const SCREENLINE_M = 760.0;

  const PRESETS = [
    {
      id: "practical_90",
      label: "90% Practical Future (New Rules + Long EV)",
      metro: "new_york",
      avPct: 90,
      regime: "new_av_rules_close_platoon",
      evTech: "long_life_cheap_ev_av",
      lensMode: "max_capacity",
    },
    {
      id: "solo_trap",
      label: "Solo AV Trap (90% Old Rules)",
      metro: "new_york",
      avPct: 90,
      regime: "legacy_rules_solo_av",
      evTech: "current_ev_av",
      lensMode: "max_capacity",
    },
    {
      id: "ideal_vs_90",
      label: "London 100% Ideal (vs. 10% Human Friction)",
      metro: "greater_london",
      avPct: 100,
      regime: "new_av_rules_close_platoon",
      evTech: "long_life_cheap_ev_av",
      lensMode: "max_capacity",
    },
    {
      id: "sg_shared_freight",
      label: "Singapore Fewer Vehicles + Off-Peak Freight",
      metro: "singapore",
      avPct: 90,
      regime: "max_capacity_shared_av_transit",
      evTech: "long_life_cheap_ev_av",
      lensMode: "same_people",
    },
  ];

  const TIME_WINDOWS = [
    { id: "am_peak", label: "08:00 AM Peak", hour: 8, demandFactor: 1.0, freightFactor: 1.0 },
    { id: "midday", label: "13:00 Midday", hour: 13, demandFactor: 0.72, freightFactor: 1.1 },
    { id: "pm_peak", label: "18:00 PM Peak", hour: 18, demandFactor: 1.05, freightFactor: 0.85 },
    { id: "night", label: "23:00 Night Freight", hour: 23, demandFactor: 0.34, freightFactor: 1.75 },
  ];

  const VEH_STYLES = {
    private_car: { label: "Human Private Car", len: 4.5, wid: 1.9, color: "#C0553A", isAv: false },
    taxi_fhv: { label: "Human Taxi / FHV", len: 4.5, wid: 1.9, color: "#D49B35", isAv: false },
    av_pod: { label: "AV Micro-Pod (2-seat)", len: 2.9, wid: 1.45, color: "#27B7BA", isAv: true },
    av_sedan: { label: "AV Pooled Sedan (4-seat)", len: 4.3, wid: 1.85, color: "#1A8F92", isAv: true },
    av_shuttle: { label: "AV Micro-Shuttle (10-seat)", len: 6.4, wid: 2.15, color: "#4B9B64", isAv: true },
    bus: { label: "Human Transit Bus", len: 11.2, wid: 2.4, color: "#445B7E", isAv: false },
    av_bus: { label: "Autonomous Rapid Bus", len: 11.2, wid: 2.4, color: "#2B809B", isAv: true },
    lgv: { label: "Light Goods Van (LGV)", len: 5.4, wid: 2.05, color: "#9C9486", isAv: false },
    hgv: { label: "Heavy Goods Truck (HGV)", len: 10.6, wid: 2.45, color: "#7F6547", isAv: false },
    motorcycle: { label: "Motorcycle / 2-Wheeler", len: 2.2, wid: 0.9, color: "#E0A443", isAv: false },
  };

  const REGIME_PARAMS = {
    legacy_rules_solo_av: {
      usesNewRules: false,
      avSameGapS: 1.45,
      avHumanGapS: 1.55,
      curbBay: false,
      aimSignals: false,
      freightShift: 0.0,
      deadhead: 0.28,
      avActiveH: 5.5,
      busOccBoost: 0.0,
      avSplit: { av_pod: 0.2, av_sedan: 0.8, av_shuttle: 0.0 },
      occ: { av_pod: 1.05, av_sedan: 1.15, av_shuttle: 6.8 },
    },
    adaptive_v2i_curb_pricing: {
      usesNewRules: false,
      avSameGapS: 0.98,
      avHumanGapS: 1.38,
      curbBay: true,
      aimSignals: false,
      freightShift: 0.0,
      deadhead: 0.18,
      avActiveH: 13.5,
      busOccBoost: 0.08,
      avSplit: { av_pod: 0.35, av_sedan: 0.5, av_shuttle: 0.15 },
      occ: { av_pod: 1.5, av_sedan: 2.2, av_shuttle: 5.5 },
    },
    new_av_rules_close_platoon: {
      usesNewRules: true,
      avSameGapS: 0.56,
      avHumanGapS: 1.35,
      curbBay: true,
      aimSignals: true,
      freightShift: 0.0,
      deadhead: 0.13,
      avActiveH: 16.0,
      busOccBoost: 0.15,
      avSplit: { av_pod: 0.25, av_sedan: 0.45, av_shuttle: 0.3 },
      occ: { av_pod: 1.55, av_sedan: 2.55, av_shuttle: 6.8 },
    },
    max_capacity_shared_av_transit: {
      usesNewRules: true,
      avSameGapS: 0.48,
      avHumanGapS: 1.32,
      curbBay: true,
      aimSignals: true,
      freightShift: 0.45,
      deadhead: 0.11,
      avActiveH: 17.5,
      busOccBoost: 0.25,
      avSplit: { av_pod: 0.15, av_sedan: 0.35, av_shuttle: 0.5 },
      occ: { av_pod: 1.6, av_sedan: 2.8, av_shuttle: 7.8 },
    },
  };

  function esc(val) {
    return String(val == null ? "" : val)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function fmt(n, dec) {
    const num = Number(n || 0);
    return dec != null
      ? num.toLocaleString("en-US", { minimumFractionDigits: dec, maximumFractionDigits: dec })
      : num.toLocaleString("en-US");
  }

  function clamp(v, lo, hi) {
    return Math.max(lo, Math.min(hi, v));
  }

  const sim = {
    results: null,
    mounted: false,
    visible: false,
    rafId: null,
    lastTs: 0,

    // User-playable state
    metro: "new_york",
    corridorIdx: 1, // e.g. Broadway in NYC
    avPct: 90,
    regime: "new_av_rules_close_platoon",
    evTech: "long_life_cheap_ev_av",
    lensMode: "max_capacity", // max_capacity | same_people | same_dollar
    timeWindow: "am_peak",
    playing: true,
    sweepActive: false,
    simSpeed: 1,
    activePresetId: "practical_90",

    // Physics world state
    topRoad: null,
    botRoad: null,
    simClockS: 0,
    lastStructKey: "",
    lastRespawnKey: "",
    hoverInfo: null,
    mouseCanvas: null,
    resizeObserver: null,
    signalTimerS: 0,
  };

  function getActiveCorridor() {
    if (!sim.results) return { corridor_name: "Urban Arterial", primary_class: "primary", avg_lanes: 3, free_flow_kph: 50, signals_per_km: 1.5, baseline_peak_speed_kph: 38 };
    const list = (sim.results.top_corridor_impacts || {})[sim.metro] || [];
    return list[sim.corridorIdx] || list[0] || {
      corridor_name: "Urban Arterial",
      primary_class: "primary",
      avg_lanes: 3,
      free_flow_kph: 50,
      signals_per_km: 1.5,
      baseline_peak_speed_kph: 38,
    };
  }

  function interpolateScenario(metro, avPct, regime, evTech) {
    const scenarios = (sim.results && sim.results.scenarios) || [];
    const slice = scenarios
      .filter((s) => s.metro_id === metro && s.traffic_regime === regime && s.ev_tech_profile === evTech)
      .sort((a, b) => a.av_penetration_pct - b.av_penetration_pct);
    if (!slice.length) return null;
    if (avPct <= slice[0].av_penetration_pct) return { ...slice[0] };
    if (avPct >= slice[slice.length - 1].av_penetration_pct) return { ...slice[slice.length - 1] };

    let lo = slice[0];
    let hi = slice[slice.length - 1];
    for (let i = 0; i < slice.length - 1; i++) {
      if (avPct >= slice[i].av_penetration_pct && avPct <= slice[i + 1].av_penetration_pct) {
        lo = slice[i];
        hi = slice[i + 1];
        break;
      }
    }
    const span = Math.max(1, hi.av_penetration_pct - lo.av_penetration_pct);
    const t = (avPct - lo.av_penetration_pct) / span;
    const out = { ...lo, av_penetration_pct: Math.round(avPct) };
    for (const k of Object.keys(lo)) {
      if (typeof lo[k] === "number" && typeof hi[k] === "number" && k !== "av_penetration_pct") {
        out[k] = lo[k] + (hi[k] - lo[k]) * t;
      }
    }
    out.is_practical_full_av = Math.round(avPct) === 90;
    out.is_theoretical_ceiling = Math.round(avPct) === 100;
    return out;
  }

  function computeBlendedMix(metro, avPct, regimeId) {
    const comp = ((sim.results && sim.results.vehicle_mix_comparisons) || {})[metro];
    const rp = REGIME_PARAMS[regimeId] || REGIME_PARAMS.new_av_rules_close_platoon;
    const p = clamp(avPct / 100.0, 0, 1);
    const tw = TIME_WINDOWS.find((w) => w.id === sim.timeWindow) || TIME_WINDOWS[0];

    // Base shares from vehicle_mix_comparisons (0% baseline column)
    const baseShares = { private_car: 0.60, taxi_fhv: 0.14, bus: 0.03, lgv: 0.14, hgv: 0.04, motorcycle: 0.05 };
    const baseOcc = { private_car: 1.38, taxi_fhv: 1.0, bus: 32.0, lgv: 1.2, hgv: 1.05, motorcycle: 1.08 };
    if (comp && comp.classes) {
      for (const c of comp.classes) {
        if (c.vehicle_class in baseShares) {
          baseShares[c.vehicle_class] = c.baseline_share_pct / 100.0;
          baseOcc[c.vehicle_class] = c.baseline_occ;
        }
      }
    }

    const lightPax = baseShares.private_car + baseShares.taxi_fhv;
    const shift = tw.id === "night" ? -0.35 * p : rp.freightShift * p;
    const freightScale = tw.freightFactor * Math.max(0.15, 1.0 - shift);

    const raw = {
      private_car: baseShares.private_car * (1.0 - p),
      taxi_fhv: baseShares.taxi_fhv * (1.0 - p),
      av_pod: lightPax * p * rp.avSplit.av_pod,
      av_sedan: lightPax * p * rp.avSplit.av_sedan,
      av_shuttle: lightPax * p * rp.avSplit.av_shuttle,
      bus: baseShares.bus * (1.0 - p),
      av_bus: baseShares.bus * p,
      lgv: baseShares.lgv * freightScale,
      hgv: baseShares.hgv * freightScale,
      motorcycle: baseShares.motorcycle,
    };
    const tot = Object.values(raw).reduce((a, b) => a + b, 0) || 1;
    const weights = [];
    for (const [k, v] of Object.entries(raw)) {
      if (v <= 0.0001) continue;
      let occ = baseOcc[k] || 1.2;
      let isDeadhead = false;
      if (k === "taxi_fhv") {
        isDeadhead = Math.random() < 0.35;
        occ = isDeadhead ? 0 : 1.55;
      } else if (k === "av_pod" || k === "av_sedan" || k === "av_shuttle") {
        occ = rp.occ[k];
      } else if (k === "av_bus") {
        occ = baseOcc.bus * (1.0 + rp.busOccBoost);
      }
      weights.push({ kind: k, prob: v / tot, occ, deadheadRate: (k === "av_pod" || k === "av_sedan" || k === "av_shuttle") ? rp.deadhead : (k === "taxi_fhv" ? 0.35 : 0) });
    }
    return weights;
  }

  function pickKind(weights) {
    let r = Math.random();
    for (const w of weights) {
      r -= w.prob;
      if (r <= 0) return w;
    }
    return weights[0];
  }

  function createRoadState(isScenario) {
    return {
      isScenario,
      nLanes: 3,
      vehicles: [],
      parkedSlots: [],
      doubleParker: null,
      gateFlash: 0,
      stats: {
        elapsedS: 0,
        paxPassed: 0,
        vehPassed: 0,
        paxKm: 0,
        spendUsd: 0,
        platoonLinks: 0,
        humanBrakes: 0,
      },
    };
  }

  function buildVehiclesForRoad(road, avPct, regimeId, scenData, baseData) {
    const corr = getActiveCorridor();
    const tw = TIME_WINDOWS.find((w) => w.id === sim.timeWindow) || TIME_WINDOWS[0];
    const nLanes = clamp(Math.round(corr.avg_lanes || 3), 2, 4);
    road.nLanes = nLanes;

    const effAv = road.isScenario ? avPct : 0;
    const effReg = road.isScenario ? regimeId : "legacy_rules_solo_av";
    const rp = REGIME_PARAMS[effReg] || REGIME_PARAMS.new_av_rules_close_platoon;
    const weights = computeBlendedMix(sim.metro, effAv, effReg);

    // Determine target vehicles per lane according to Comparison Lens Mode
    const baseVehPerLane = clamp(Math.round(11 * tw.demandFactor), 4, 13);
    let targetPerLane = baseVehPerLane;
    if (road.isScenario && scenData && baseData) {
      if (sim.lensMode === "same_people") {
        targetPerLane = clamp(Math.round(baseVehPerLane * scenData.vehicles_needed_for_baseline_demand_ratio), 3, 18);
      } else if (sim.lensMode === "max_capacity") {
        const capRatio = scenData.vehicle_capacity_multiplier || 1.0;
        targetPerLane = clamp(Math.round(baseVehPerLane * (0.85 + 0.55 * (capRatio - 1.0))), 4, 22);
      } else {
        // same_dollar: spend-equalized vehicle count
        const vehCostRatio = baseData.baseline_cost_per_veh_km_usd / Math.max(scenData.scenario_cost_per_veh_km_usd, 0.25);
        targetPerLane = clamp(Math.round(baseVehPerLane * Math.min(1.8, vehCostRatio * 0.72)), 4, 20);
      }
    }

    const freeSpdMs = clamp((corr.free_flow_kph || 50) / 3.6, 10.0, 25.0);
    const vehicles = [];
    let vid = 1;

    for (let lane = 0; lane < nLanes; lane++) {
      // Reserve lane 0 for heavier/bus/curb-bay mix and fast lane for pods/sedans
      let cursor = ROAD_LEN_M - 25;
      for (let i = 0; i < targetPerLane; i++) {
        let picked = pickKind(weights);
        // Keep buses & trucks mostly in curb/right lanes
        if (lane === nLanes - 1 && (picked.kind === "bus" || picked.kind === "av_bus" || picked.kind === "hgv")) {
          picked = weights.find((w) => w.kind === "av_sedan" || w.kind === "private_car" || w.kind === "av_pod") || picked;
        }
        const st = VEH_STYLES[picked.kind];
        const isDeadhead = Math.random() < picked.deadheadRate;
        const paxCount = isDeadhead ? 0 : Math.max(1, Math.round(picked.occ * (0.75 + Math.random() * 0.5)));
        const spacing = Math.max(st.len + 7.0, (ROAD_LEN_M - 30) / targetPerLane);
        const x = (cursor - i * spacing + ROAD_LEN_M) % ROAD_LEN_M;
        const desiredSpd = freeSpdMs * (picked.kind === "hgv" || picked.kind === "bus" || picked.kind === "av_bus" ? 0.86 : 1.0) * (st.isAv ? 1.02 : 0.94 + Math.random() * 0.12);
        vehicles.push({
          id: `${road.isScenario ? "S" : "B"}-${vid++}`,
          kind: picked.kind,
          label: st.label,
          isAv: st.isAv,
          len: st.len,
          wid: st.wid,
          color: st.color,
          lane,
          x,
          v: desiredSpd * 0.65,
          vDesired: desiredSpd,
          pax: paxCount,
          isDeadhead,
          jitter: 0.92 + Math.random() * 0.16,
          platooned: false,
          humanBuffer: false,
          costPerPaxKm: road.isScenario && scenData ? scenData.scenario_cost_per_pax_km_usd : (baseData ? baseData.baseline_cost_per_pax_km_usd : 0.5),
        });
      }
    }
    road.vehicles = vehicles;

    // Curbside parking stalls (Top road ~92% filled; Bottom road freed up as AV active hours rise)
    const nStalls = 14;
    const fillProb = road.isScenario ? clamp(0.92 - (effAv / 100.0) * (rp.avActiveH / 18.0) * 0.85, 0.08, 0.92) : 0.92;
    road.parkedSlots = Array.from({ length: nStalls }, (_, idx) => ({
      idx,
      x: 42 + idx * ((ROAD_LEN_M - 90) / nStalls),
      occupied: Math.random() < fillProb,
      color: idx % 3 === 0 ? "#8E5748" : idx % 3 === 1 ? "#6B747C" : "#9E8458",
    }));

    // Double-parked delivery van friction on arterial top road (removed when dedicated curb bays active)
    const isMotorway = corr.primary_class === "motorway" || corr.primary_class === "trunk";
    const hasCurbBays = road.isScenario && effAv > 0 && rp.curbBay;
    road.doubleParker = (!isMotorway && !hasCurbBays) ? { x: 430, lane: 0, len: 5.5 } : null;
  }

  function stepRoadPhysics(road, dt, avPct, regimeId, scenData) {
    const corr = getActiveCorridor();
    const isMotorway = corr.primary_class === "motorway" || corr.primary_class === "trunk";
    const effAv = road.isScenario ? avPct : 0;
    const effReg = road.isScenario ? regimeId : "legacy_rules_solo_av";
    const rp = REGIME_PARAMS[effReg] || REGIME_PARAMS.new_av_rules_close_platoon;
    const p = effAv / 100.0;
    const ruleAct = rp.usesNewRules ? clamp((p - 0.45) / 0.45, 0.0, 1.0) : 0.0;

    // Intersection positions
    const sigX = isMotorway ? [] : (corr.signals_per_km >= 1.5 ? [310, 680] : [520]);
    const cycleS = 18.0;
    const greenShare = (road.isScenario && effAv > 0 && rp.aimSignals)
      ? clamp(0.62 + 0.24 * (p * p) + 0.06 * ruleAct, 0.62, 0.90)
      : (road.isScenario && effAv > 0 && rp.curbBay)
        ? clamp(0.56 + 0.14 * (p * p), 0.56, 0.72)
        : 0.54;
    const phase = (sim.signalTimerS % cycleS) / cycleS;
    const sigState = phase < greenShare ? "green" : (phase < greenShare + 0.08 ? "amber" : "red");

    road.stats.elapsedS += dt;
    road.gateFlash = Math.max(0, road.gateFlash - dt * 2.8);

    let platoonCount = 0;
    let humanBrakeCount = 0;

    for (let lane = 0; lane < road.nLanes; lane++) {
      const laneVehs = road.vehicles.filter((v) => v.lane === lane).sort((a, b) => a.x - b.x);
      const n = laneVehs.length;
      for (let i = 0; i < n; i++) {
        const v = laneVehs[i];
        const leader = laneVehs[(i + 1) % n];

        let gapM = (leader.x - v.x - leader.len + ROAD_LEN_M) % ROAD_LEN_M;
        if (n === 1) gapM = ROAD_LEN_M;
        let leaderV = leader.v;
        let leaderIsAv = leader.isAv;

        // Check red/amber signal stop lines ahead
        if (sigState !== "green" && sigX.length) {
          for (const sx of sigX) {
            const distToSig = (sx - v.x + ROAD_LEN_M) % ROAD_LEN_M;
            if (distToSig > 2.0 && distToSig < gapM && distToSig < 85.0) {
              gapM = distToSig - 2.0;
              leaderV = 0.0;
              leaderIsAv = false;
            }
          }
        }

        // Double-parked delivery friction on lane 0
        if (road.doubleParker && lane === road.doubleParker.lane) {
          const distDp = (road.doubleParker.x - v.x - road.doubleParker.len + ROAD_LEN_M) % ROAD_LEN_M;
          if (distDp > 0.5 && distDp < 65.0) {
            v.vDesiredCap = v.vDesired * 0.45;
          } else {
            v.vDesiredCap = v.vDesired;
          }
        } else {
          v.vDesiredCap = v.vDesired;
        }

        // Determine car-following headway T (IDM + CACC + 10% human friction)
        let T = 1.65 * v.jitter;
        v.platooned = false;
        v.humanBuffer = false;
        if (v.isAv) {
          if (leaderIsAv) {
            const tBase = rp.usesNewRules
              ? (1.0 - ruleAct) * 0.98 + ruleAct * rp.avSameGapS
              : rp.avSameGapS;
            // Mild 10% human-mix turbulence penalty when p < 1.0
            const turb = rp.usesNewRules ? (1.0 + 0.16 * (1.0 - p)) : 1.0;
            T = tBase * turb;
            if (gapM < 24.0 && T < 1.05 && leaderV > 2.5) {
              v.platooned = true;
              platoonCount++;
            }
          } else {
            T = rp.avHumanGapS;
            if (gapM < 34.0 && leader !== v) {
              v.humanBuffer = true;
              humanBrakeCount++;
            }
          }
        }

        // IDM acceleration
        const s0 = v.platooned ? 2.2 : 3.4;
        const aMax = v.isAv ? 2.4 : 1.7;
        const bComf = 2.6;
        const dv = v.v - leaderV;
        const sStar = s0 + Math.max(0, v.v * T + (v.v * dv) / (2 * Math.sqrt(aMax * bComf)));
        const freeRatio = Math.pow(v.v / Math.max(v.vDesiredCap, 2.0), 4);
        const intRatio = Math.pow(sStar / Math.max(gapM, 0.8), 2);
        const accel = aMax * (1.0 - freeRatio - intRatio);

        v.v = clamp(v.v + accel * dt, 0.0, v.vDesiredCap);
        const prevX = v.x;
        let nextX = v.x + v.v * dt;

        // Hard non-overlap guard against physical leader
        if (n > 1) {
          const maxClear = (leader.x - leader.len - 2.6 - prevX + ROAD_LEN_M) % ROAD_LEN_M;
          if (v.v * dt > maxClear && maxClear < 40.0) {
            nextX = prevX + Math.max(0, maxClear);
            v.v = Math.min(v.v, leaderV);
          }
        }
        v.x = nextX % ROAD_LEN_M;

        // Screenline crossing counter
        if (prevX < SCREENLINE_M && (prevX + v.v * dt) >= SCREENLINE_M) {
          road.stats.vehPassed += 1;
          road.stats.paxPassed += v.pax;
          road.stats.paxKm += v.pax * (ROAD_LEN_M / 1000.0);
          road.stats.spendUsd += v.pax * (ROAD_LEN_M / 1000.0) * v.costPerPaxKm;
          road.gateFlash = 1.0;
        }
      }
    }
    road.stats.platoonLinks = platoonCount;
    road.stats.humanBrakes = humanBrakeCount;
  }

  function drawVehicle(ctx, v, cx, cy, pxPerM, hovered) {
    const wPx = Math.max(10, v.len * pxPerM);
    const hPx = Math.max(6, v.wid * pxPerM * 1.35);
    const x0 = cx - wPx;
    const y0 = cy - hPx / 2;

    ctx.save();
    if (hovered) {
      ctx.shadowColor = "#FFFFFF";
      ctx.shadowBlur = 10;
      ctx.strokeStyle = "#FFFFFF";
      ctx.lineWidth = 2;
      ctx.strokeRect(x0 - 2, y0 - 2, wPx + 4, hPx + 4);
    }

    // Body silhouette
    ctx.fillStyle = v.isDeadhead ? "rgba(212, 155, 53, 0.25)" : v.color;
    const r = v.kind === "av_pod" ? hPx / 2 : 3;
    ctx.beginPath();
    ctx.roundRect(x0, y0, wPx, hPx, r);
    ctx.fill();

    if (v.isDeadhead) {
      ctx.strokeStyle = v.color;
      ctx.lineWidth = 1.5;
      ctx.setLineDash([3, 2]);
      ctx.stroke();
      ctx.setLineDash([]);
    } else {
      ctx.strokeStyle = "rgba(18, 24, 28, 0.65)";
      ctx.lineWidth = 1;
      ctx.stroke();
    }

    // AV LiDAR dome accent on roof
    if (v.isAv) {
      ctx.fillStyle = "#A9F5F6";
      ctx.beginPath();
      ctx.arc(x0 + wPx * 0.66, cy, Math.max(1.8, hPx * 0.14), 0, Math.PI * 2);
      ctx.fill();
    }

    // Glowing passenger dots inside vehicle
    const dots = Math.min(v.pax, v.kind === "bus" || v.kind === "av_bus" ? 12 : 8);
    if (dots > 0) {
      ctx.fillStyle = "#FFF8E7";
      const rows = dots > 4 ? 2 : 1;
      const cols = Math.ceil(dots / rows);
      for (let d = 0; d < dots; d++) {
        const col = d % cols;
        const row = Math.floor(d / cols);
        const dx = x0 + 3.5 + ((col + 0.5) / cols) * Math.max(4, wPx - 8);
        const dy = rows === 1 ? cy : (y0 + (row === 0 ? hPx * 0.34 : hPx * 0.66));
        ctx.beginPath();
        ctx.arc(dx, dy, Math.max(1.3, Math.min(2.3, hPx * 0.14)), 0, Math.PI * 2);
        ctx.fill();
      }
    }
    ctx.restore();
  }

  function drawRoadway(ctx, road, topY, roadH, padX, roadW, pxPerM, title, badgeText, isAvRoad, scenData) {
    const corr = getActiveCorridor();
    const isMotorway = corr.primary_class === "motorway" || corr.primary_class === "trunk";
    const effAv = road.isScenario ? sim.avPct : 0;
    const effReg = road.isScenario ? sim.regime : "legacy_rules_solo_av";
    const rp = REGIME_PARAMS[effReg] || REGIME_PARAMS.new_av_rules_close_platoon;
    const p = effAv / 100.0;
    const ruleAct = rp.usesNewRules ? clamp((p - 0.45) / 0.45, 0.0, 1.0) : 0.0;

    // Header band above asphalt
    ctx.fillStyle = "#DCE2E6";
    ctx.font = "700 12px ui-monospace, monospace";
    ctx.fillText(title, padX, topY - 8);
    ctx.fillStyle = isAvRoad ? "#6CC7C9" : "#E8A28E";
    ctx.font = "600 11.5px ui-monospace, monospace";
    const tw = ctx.measureText(badgeText).width;
    ctx.fillText(badgeText, padX + roadW - tw, topY - 8);

    // Asphalt surface
    const curbH = 18;
    const asphaltH = roadH - curbH;
    ctx.fillStyle = "#242C33";
    ctx.fillRect(padX, topY, roadW, asphaltH);

    // Curbside strip (parked cars vs. reclaimed green/PUDO bays)
    const reclaimedFrac = isAvRoad ? clamp(p * (rp.avActiveH / 18.0), 0, 0.9) : 0;
    ctx.fillStyle = reclaimedFrac > 0.45 ? "#263B32" : "#2D363E";
    ctx.fillRect(padX, topY + asphaltH, roadW, curbH);
    ctx.strokeStyle = "#48555F";
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(padX, topY + asphaltH);
    ctx.lineTo(padX + roadW, topY + asphaltH);
    ctx.stroke();

    // Draw curbside stalls (idle parked cars vs reclaimed active space / PUDO bay)
    for (const slot of road.parkedSlots) {
      const sx = padX + slot.x * pxPerM;
      if (isAvRoad && rp.curbBay && p > 0 && slot.idx === 5) {
        // Dedicated PUDO curb bay
        ctx.fillStyle = "rgba(26, 107, 109, 0.55)";
        ctx.fillRect(sx, topY + asphaltH + 2, 28, curbH - 4);
        ctx.fillStyle = "#8BE3E4";
        ctx.font = "700 8.5px ui-monospace, monospace";
        ctx.fillText("PUDO", sx + 3, topY + asphaltH + 12);
        continue;
      }
      ctx.strokeStyle = "rgba(184, 178, 164, 0.35)";
      ctx.strokeRect(sx, topY + asphaltH + 2, 16, curbH - 4);
      if (slot.occupied) {
        ctx.fillStyle = slot.color;
        ctx.fillRect(sx + 2, topY + asphaltH + 4, 12, curbH - 8);
      } else if (reclaimedFrac > 0.45) {
        ctx.fillStyle = "#4B7957";
        ctx.beginPath();
        ctx.arc(sx + 8, topY + asphaltH + curbH / 2, 3.2, 0, Math.PI * 2);
        ctx.fill();
      }
    }

    // Lane dividers
    const laneH = asphaltH / road.nLanes;
    ctx.strokeStyle = "rgba(230, 226, 217, 0.28)";
    ctx.setLineDash([12, 10]);
    ctx.lineWidth = 1.2;
    for (let l = 1; l < road.nLanes; l++) {
      const ly = topY + l * laneH;
      ctx.beginPath();
      ctx.moveTo(padX, ly);
      ctx.lineTo(padX + roadW, ly);
      ctx.stroke();
    }
    ctx.setLineDash([]);

    // Intersections / Signals / AIM Slot Rings
    const sigX = isMotorway ? [] : (corr.signals_per_km >= 1.5 ? [310, 680] : [520]);
    const cycleS = 18.0;
    const greenShare = (isAvRoad && p > 0 && rp.aimSignals)
      ? clamp(0.62 + 0.24 * (p * p) + 0.06 * ruleAct, 0.62, 0.90)
      : (isAvRoad && p > 0 && rp.curbBay)
        ? clamp(0.56 + 0.14 * (p * p), 0.56, 0.72)
        : 0.54;
    const phase = (sim.signalTimerS % cycleS) / cycleS;
    const sigState = phase < greenShare ? "green" : (phase < greenShare + 0.08 ? "amber" : "red");
    for (const sxM of sigX) {
      const sx = padX + sxM * pxPerM;
      ctx.fillStyle = "rgba(255,255,255,0.06)";
      ctx.fillRect(sx - 5, topY, 10, asphaltH);
      const dotColor = sigState === "green" ? "#4CD48B" : (sigState === "amber" ? "#E6AE42" : "#E35D44");
      ctx.fillStyle = dotColor;
      ctx.beginPath();
      ctx.arc(sx, topY + 7, 4.5, 0, Math.PI * 2);
      ctx.fill();
      if (isAvRoad && p > 0 && rp.aimSignals) {
        ctx.strokeStyle = "#6CC7C9";
        ctx.lineWidth = 1.2;
        ctx.beginPath();
        ctx.arc(sx, topY + 7, 7.5, 0, Math.PI * 2);
        ctx.stroke();
      }
    }

    // Double-parked delivery friction marker
    if (road.doubleParker) {
      const dpX = padX + road.doubleParker.x * pxPerM;
      const dpY = topY + (road.nLanes - 0.5) * laneH;
      ctx.fillStyle = "#B58129";
      ctx.fillRect(dpX - 10, dpY - 5, 18, 10);
      ctx.strokeStyle = "#F5C451";
      ctx.lineWidth = 1.5;
      ctx.strokeRect(dpX - 11, dpY - 6, 20, 12);
      ctx.fillStyle = "#F5C451";
      ctx.font = "700 8.5px ui-monospace, monospace";
      ctx.fillText("2xPARK", dpX - 14, dpY - 9);
    }

    // Virtual Screenline Counting Gate
    const gx = padX + SCREENLINE_M * pxPerM;
    ctx.strokeStyle = road.gateFlash > 0.1 ? "#8CF2F4" : "rgba(108, 199, 201, 0.45)";
    ctx.lineWidth = road.gateFlash > 0.1 ? 2.6 : 1.5;
    ctx.setLineDash([4, 3]);
    ctx.beginPath();
    ctx.moveTo(gx, topY);
    ctx.lineTo(gx, topY + asphaltH);
    ctx.stroke();
    ctx.setLineDash([]);

    // Draw V2V Platoon Coupling Beams & Human Friction Safety Wedges first
    for (let lane = 0; lane < road.nLanes; lane++) {
      const laneVehs = road.vehicles.filter((v) => v.lane === lane).sort((a, b) => a.x - b.x);
      const cy = topY + (road.nLanes - 1 - lane + 0.5) * laneH;
      for (let i = 0; i < laneVehs.length; i++) {
        const v = laneVehs[i];
        const leader = laneVehs[(i + 1) % laneVehs.length];
        const gapM = (leader.x - v.x - leader.len + ROAD_LEN_M) % ROAD_LEN_M;
        if (leader.x > v.x && gapM < 32) {
          const xFront = padX + v.x * pxPerM;
          const xLeaderBack = padX + (leader.x - leader.len) * pxPerM;
          if (v.platooned && xLeaderBack > xFront) {
            ctx.strokeStyle = "rgba(108, 224, 226, 0.78)";
            ctx.lineWidth = 2.2;
            ctx.beginPath();
            ctx.moveTo(xFront, cy);
            ctx.lineTo(xLeaderBack, cy);
            ctx.stroke();
          } else if (v.humanBuffer && xLeaderBack > xFront) {
            ctx.strokeStyle = "rgba(235, 169, 64, 0.65)";
            ctx.lineWidth = 1.6;
            ctx.setLineDash([3, 3]);
            ctx.beginPath();
            ctx.moveTo(xFront, cy);
            ctx.lineTo(xLeaderBack, cy);
            ctx.stroke();
            ctx.setLineDash([]);
          }
        }
      }
    }

    // Draw Vehicles & detect hover
    let hoverHit = null;
    for (const v of road.vehicles) {
      const cx = padX + v.x * pxPerM;
      const cy = topY + (road.nLanes - 1 - v.lane + 0.5) * laneH;
      const wPx = Math.max(10, v.len * pxPerM);
      const hPx = Math.max(6, v.wid * pxPerM * 1.35);
      let isHovered = false;
      if (sim.mouseCanvas) {
        const mx = sim.mouseCanvas.x;
        const my = sim.mouseCanvas.y;
        if (mx >= cx - wPx - 4 && mx <= cx + 4 && my >= cy - hPx / 2 - 4 && my <= cy + hPx / 2 + 4) {
          isHovered = true;
          hoverHit = { v, cx, cy, isScenario: road.isScenario };
        }
      }
      drawVehicle(ctx, v, cx, cy, pxPerM, isHovered);
    }

    // Live Gate Readout Pill on asphalt top-right
    const rateScale = road.stats.elapsedS > 1.5 ? (60.0 / road.stats.elapsedS) : 0;
    const paxMin = Math.round(road.stats.paxPassed * rateScale);
    const gateLabel = `GATE: ${fmt(road.stats.paxPassed)} pax (${fmt(paxMin)}/min)`;
    ctx.fillStyle = "rgba(18, 24, 28, 0.82)";
    ctx.fillRect(gx - 95, topY + asphaltH - 20, 190, 16);
    ctx.fillStyle = "#DCEFEF";
    ctx.font = "600 10.5px ui-monospace, monospace";
    ctx.fillText(gateLabel, gx - 88, topY + asphaltH - 8);

    return hoverHit;
  }

  function renderRoadCanvas(scenData, baseData) {
    const canvas = document.getElementById("sim-road-canvas");
    if (!canvas) return;
    const dpr = window.devicePixelRatio || 1;
    const rect = canvas.getBoundingClientRect();
    if (rect.width < 50) return;
    if (canvas.width !== Math.round(rect.width * dpr) || canvas.height !== Math.round(rect.height * dpr)) {
      canvas.width = Math.round(rect.width * dpr);
      canvas.height = Math.round(rect.height * dpr);
    }
    const ctx = canvas.getContext("2d");
    ctx.save();
    ctx.scale(dpr, dpr);
    const W = rect.width;
    const H = rect.height;
    ctx.clearRect(0, 0, W, H);
    ctx.fillStyle = "#161C20";
    ctx.fillRect(0, 0, W, H);

    const padX = 18;
    const roadW = W - padX * 2;
    const pxPerM = roadW / ROAD_LEN_M;
    const roadH = 148;
    const topY1 = 30;
    const topY2 = 228;

    const corr = getActiveCorridor();
    const baseSpd = baseData ? baseData.baseline_speed_kph.toFixed(1) : "—";
    const scenSpd = scenData ? scenData.scenario_speed_kph.toFixed(1) : "—";
    const rp = REGIME_PARAMS[sim.regime] || REGIME_PARAMS.new_av_rules_close_platoon;

    const hit1 = drawRoadway(
      ctx,
      sim.topRoad,
      topY1,
      roadH,
      padX,
      roadW,
      pxPerM,
      `TODAY · 0% HUMAN BASELINE (${corr.corridor_name}, ${sim.topRoad.nLanes} lanes)`,
      `${baseSpd} km/h · 1.00× cap · $${baseData ? baseData.baseline_cost_per_pax_km_usd.toFixed(3) : "—"}/pax-km`,
      false,
      baseData
    );

    const hit2 = drawRoadway(
      ctx,
      sim.botRoad,
      topY2,
      roadH,
      padX,
      roadW,
      pxPerM,
      `LIVE SCENARIO · ${Math.round(sim.avPct)}% AV · ${rp ? (sim.results.regimes.find((r) => r.id === sim.regime) || {}).short_label : sim.regime}`,
      `${scenSpd} km/h · ${scenData ? scenData.person_capacity_multiplier.toFixed(2) : "—"}× pax cap · $${scenData ? scenData.scenario_cost_per_pax_km_usd.toFixed(3) : "—"}/pax-km`,
      true,
      scenData
    );

    // Mid divider callout showing live platoon & friction state
    ctx.fillStyle = "#8FA0AC";
    ctx.font = "600 11px ui-monospace, monospace";
    const midTxt = `LIVE V2V PLATOON LINKS: ${sim.botRoad.stats.platoonLinks}   ·   HUMAN-MIX SAFETY BUFFERS (FRICTION): ${sim.botRoad.stats.humanBrakes}   ·   MODE: ${sim.lensMode.replace("_", " ").toUpperCase()}`;
    ctx.fillText(midTxt, padX, topY1 + roadH + 22);

    ctx.restore();

    const tipEl = document.getElementById("sim-tooltip");
    const hit = hit2 || hit1;
    if (tipEl && hit) {
      const v = hit.v;
      const spdKph = (v.v * 3.6).toFixed(1);
      const status = v.isDeadhead
        ? "Empty Deadhead Cruise"
        : v.platooned
          ? "CACC V2V Platoon Locked"
          : v.humanBuffer
            ? "Cautious Buffer behind Human"
            : v.isAv
              ? "Autonomous Cruise"
              : "Human Driver";
      tipEl.innerHTML = `
        <div><strong>${esc(v.label)}</strong></div>
        <div class="mono">${v.isAv ? '<span style="color:#6CC7C9">AUTONOMOUS</span>' : '<span style="color:#E8A28E">HUMAN</span>'} · ${esc(status)}</div>
        <div class="mono">Speed: <strong>${spdKph} km/h</strong> · Pax: <strong>${v.pax}</strong></div>
        <div class="mono">Cost: $${v.costPerPaxKm.toFixed(3)}/pax-km</div>
      `;
      tipEl.classList.remove("hidden");
      const left = clamp(hit.cx + 12, 8, Math.max(8, W - 220));
      const top = clamp(hit.cy - 34, 8, Math.max(8, H - 86));
      tipEl.style.left = `${left}px`;
      tipEl.style.top = `${top}px`;
    } else if (tipEl) {
      tipEl.classList.add("hidden");
    }
  }

  function renderDiurnalCanvas(scenData) {
    const canvas = document.getElementById("sim-diurnal-canvas");
    if (!canvas || !scenData) return;
    const dpr = window.devicePixelRatio || 1;
    const rect = canvas.getBoundingClientRect();
    if (rect.width < 50) return;
    if (canvas.width !== Math.round(rect.width * dpr) || canvas.height !== Math.round(rect.height * dpr)) {
      canvas.width = Math.round(rect.width * dpr);
      canvas.height = Math.round(rect.height * dpr);
    }
    const ctx = canvas.getContext("2d");
    ctx.save();
    ctx.scale(dpr, dpr);
    const W = rect.width;
    const H = rect.height;
    ctx.clearRect(0, 0, W, H);

    const padL = 42;
    const padR = 16;
    const padT = 18;
    const padB = 26;
    const pw = W - padL - padR;
    const ph = H - padT - padB;

    // 24-hour curves: baseline spiky rush-hour vs. dynamic-priced smooth fleet utilization
    const p = sim.avPct / 100.0;
    const utilBoost = clamp(scenData.fleet_active_hours_per_day / 17.5, 0.08, 1.0);
    const baseCurve = [];
    const avCurve = [];
    for (let h = 0; h <= 24; h++) {
      const am = Math.exp(-Math.pow((h - 8.5) / 2.0, 2));
      const pm = Math.exp(-Math.pow((h - 17.8) / 2.2, 2));
      const midday = 0.35 * Math.exp(-Math.pow((h - 13) / 4.0, 2));
      const bVal = clamp(0.08 + 0.72 * Math.max(am, pm) + midday, 0.05, 0.95);
      // Dynamic pricing flattens peaks and fills midday/night freight & errands
      const flatTarget = clamp(0.22 + 0.58 * utilBoost + 0.14 * Math.max(am, pm), 0.12, 0.92);
      const aVal = bVal * (1.0 - p) + flatTarget * p;
      baseCurve.push(bVal);
      avCurve.push(aVal);
    }

    const xOf = (h) => padL + (h / 24) * pw;
    const yOf = (val) => padT + ph - val * ph;

    // Grid
    ctx.strokeStyle = "#D3CEC2";
    ctx.lineWidth = 1;
    for (const g of [0.25, 0.5, 0.75]) {
      const y = yOf(g);
      ctx.beginPath();
      ctx.moveTo(padL, y);
      ctx.lineTo(W - padR, y);
      ctx.stroke();
    }

    // Highlight active time window
    const tw = TIME_WINDOWS.find((w) => w.id === sim.timeWindow) || TIME_WINDOWS[0];
    const hx = xOf(tw.hour);
    ctx.fillStyle = "rgba(26, 107, 109, 0.12)";
    ctx.fillRect(hx - 14, padT, 28, ph);
    ctx.strokeStyle = "#1A6B6D";
    ctx.beginPath();
    ctx.moveTo(hx, padT);
    ctx.lineTo(hx, padT + ph);
    ctx.stroke();

    // Baseline curve (terracotta dashed)
    ctx.strokeStyle = "#C0553A";
    ctx.lineWidth = 2;
    ctx.setLineDash([5, 3]);
    ctx.beginPath();
    baseCurve.forEach((v, h) => {
      if (h === 0) ctx.moveTo(xOf(h), yOf(v));
      else ctx.lineTo(xOf(h), yOf(v));
    });
    ctx.stroke();
    ctx.setLineDash([]);

    // AV dynamic-priced curve (teal solid + fill)
    ctx.fillStyle = "rgba(26, 107, 109, 0.16)";
    ctx.beginPath();
    ctx.moveTo(xOf(0), yOf(0));
    avCurve.forEach((v, h) => ctx.lineTo(xOf(h), yOf(v)));
    ctx.lineTo(xOf(24), yOf(0));
    ctx.closePath();
    ctx.fill();

    ctx.strokeStyle = "#1A6B6D";
    ctx.lineWidth = 2.6;
    ctx.beginPath();
    avCurve.forEach((v, h) => {
      if (h === 0) ctx.moveTo(xOf(h), yOf(v));
      else ctx.lineTo(xOf(h), yOf(v));
    });
    ctx.stroke();

    // Labels
    ctx.fillStyle = "#4C5760";
    ctx.font = "600 10px ui-monospace, monospace";
    for (const h of [0, 4, 8, 12, 16, 20, 24]) {
      ctx.fillText(`${String(h).padStart(2, "0")}:00`, xOf(h) - 14, H - 8);
    }
    ctx.fillText("100%", 6, yOf(0.95) + 4);
    ctx.fillText("50%", 10, yOf(0.5) + 4);
    ctx.fillText("0%", 14, yOf(0.02));
    ctx.restore();
  }

  function getMilestoneText(avPct, regime) {
    if (avPct <= 5) return "Baseline 0%: Human 1.65s reaction gap, fixed signals, double-parked vans, and cars parked ~93% of the day.";
    if (avPct < 55) return `Mixed Transition (${Math.round(avPct)}% AV): Isolated AVs leave safety buffers behind humans; platoon links scale only as p².`;
    if (regime === "legacy_rules_solo_av") return `Solo AV Trap (${Math.round(avPct)}% AV): Without pooling or dynamic pricing, 28% empty deadheading adds vehicles to the road.`;
    if (avPct < 88) return `Tipping Point (${Math.round(avPct)}% AV): Cooperative platoons & dedicated curb bays begin locking in; pooled shuttles cut vehicle count.`;
    if (avPct <= 92) return "90% Practical Full-AV Cap: New close-following rules active, while the 10% residual human/2W mix still breaks ~19% of platoons.";
    return "100% Theoretical Ideal: Zero human turbulence unlocks maximum theoretical throughput (~25% above the practical 90% world).";
  }

  function updateHud(scenData, baseData) {
    if (!scenData || !baseData) return;
    const setText = (id, txt) => {
      const el = document.getElementById(id);
      if (el) el.textContent = txt;
    };

    setText("sim-av-pct-badge", `${Math.round(sim.avPct)}% AV${Math.round(sim.avPct) === 90 ? " · Practical Cap" : Math.round(sim.avPct) === 100 ? " · Ideal Ceiling" : ""}`);
    setText("sim-milestone-text", getMilestoneText(sim.avPct, sim.regime));

    // KPI Cards
    setText("skpi-pax-cap", `${scenData.person_capacity_multiplier.toFixed(2)}×`);
    setText("skpi-pax-cap-sub", `${scenData.scenario_peak_pax_km_cap_m.toFixed(1)}M vs ${baseData.baseline_peak_pax_km_cap_m.toFixed(1)}M pax-km/h`);

    const vehDelta = scenData.vehicles_needed_delta_pct;
    setText("skpi-veh-delta", `${vehDelta >= 0 ? "+" : ""}${vehDelta.toFixed(1)}%`);
    setText("skpi-veh-sub", `${scenData.private_cars_replaced_per_av.toFixed(1)}× cars replaced / AV`);

    const medGain = scenData.median_person_km_gain_pct;
    setText("skpi-med-km", `${medGain >= 0 ? "+" : ""}${medGain.toFixed(1)}%`);
    setText("skpi-med-sub", `${scenData.baseline_median_daily_pax_km.toFixed(1)} → ${scenData.scenario_median_daily_pax_km.toFixed(1)} km/day`);

    setText("skpi-active-h", `${scenData.fleet_active_hours_per_day.toFixed(1)} h/d`);
    setText("skpi-active-sub", `vs ${baseData.fleet_active_hours_per_day.toFixed(1)} h/d human fleet`);

    setText("skpi-cost", `$${scenData.scenario_cost_per_pax_km_usd.toFixed(3)}`);
    setText("skpi-cost-sub", `vs $${baseData.baseline_cost_per_pax_km_usd.toFixed(3)}/pax-km (${scenData.pax_km_cost_cut_pct.toFixed(1)}% cut)`);

    setText("skpi-same-dollar", `${scenData.same_dollar_person_km_multiplier.toFixed(2)}× / $`);
    setText("skpi-same-dollar-sub", `${fmt(Math.round(scenData.scenario_pax_km_per_100_usd))} vs ${fmt(Math.round(baseData.baseline_pax_km_per_100_usd))} km per $100`);

    // Live Race & Gate Counters
    const bRate = sim.topRoad.stats.elapsedS > 1.2 ? 60.0 / sim.topRoad.stats.elapsedS : 0;
    const sRate = sim.botRoad.stats.elapsedS > 1.2 ? 60.0 / sim.botRoad.stats.elapsedS : 0;
    const bPaxMin = Math.round(sim.topRoad.stats.paxPassed * bRate);
    const sPaxMin = Math.round(sim.botRoad.stats.paxPassed * sRate);
    const maxPaxBar = Math.max(80, bPaxMin, sPaxMin);

    setText("race-base-pax", `${fmt(sim.topRoad.stats.paxPassed)} pax (${fmt(bPaxMin)}/min)`);
    setText("race-scen-pax", `${fmt(sim.botRoad.stats.paxPassed)} pax (${fmt(sPaxMin)}/min)`);
    const bpEl = document.getElementById("bar-base-pax");
    const spEl = document.getElementById("bar-scen-pax");
    if (bpEl) bpEl.style.width = `${clamp((bPaxMin / maxPaxBar) * 100, 4, 100).toFixed(1)}%`;
    if (spEl) spEl.style.width = `${clamp((sPaxMin / maxPaxBar) * 100, 4, 100).toFixed(1)}%`;

    const b100 = baseData.baseline_pax_km_per_100_usd;
    const s100 = scenData.scenario_pax_km_per_100_usd;
    const max100 = Math.max(100, b100, s100);
    setText("race-base-100", `${fmt(Math.round(b100))} pax-km per $100`);
    setText("race-scen-100", `${fmt(Math.round(s100))} pax-km per $100 (${scenData.same_dollar_person_km_multiplier.toFixed(2)}×)`);
    const b100El = document.getElementById("bar-base-100");
    const s100El = document.getElementById("bar-scen-100");
    if (b100El) b100El.style.width = `${clamp((b100 / max100) * 100, 4, 100).toFixed(1)}%`;
    if (s100El) s100El.style.width = `${clamp((s100 / max100) * 100, 4, 100).toFixed(1)}%`;

    // Dynamic pricing indicator
    const tw = TIME_WINDOWS.find((w) => w.id === sim.timeWindow) || TIME_WINDOWS[0];
    const rp = REGIME_PARAMS[sim.regime] || REGIME_PARAMS.new_av_rules_close_platoon;
    const priceLabel = rp.avActiveH < 8
      ? "Static Pricing (OFF)"
      : tw.id === "am_peak" || tw.id === "pm_peak"
        ? "Dynamic Surge +32% (Pools Subsidized)"
        : tw.id === "midday"
          ? "Balanced -18% Midday Rate"
          : "Night Off-Peak -42% (Freight Shifted)";
    setText("sim-price-pill", priceLabel);
  }

  function morphBottomRoadMix(road, avPct, regimeId, scenData, baseData) {
    const rp = REGIME_PARAMS[regimeId] || REGIME_PARAMS.new_av_rules_close_platoon;
    const weights = computeBlendedMix(sim.metro, avPct, regimeId);
    const avOnlyWeights = weights.filter((w) => VEH_STYLES[w.kind].isAv);
    const humanOnlyWeights = weights.filter((w) => !VEH_STYLES[w.kind].isAv);
    const p = clamp(avPct / 100.0, 0, 1);

    // Morph existing vehicles cleanly without resetting positions or velocities
    for (let i = 0; i < road.vehicles.length; i++) {
      const v = road.vehicles[i];
      if (v.kind === "lgv" || v.kind === "hgv" || v.kind === "motorcycle") continue;
      // Deterministic threshold per vehicle so slider feels continuous and reversible
      const hash = ((i * 2654435761) % 100) / 100.0;
      const shouldBeAv = hash < p;
      if (shouldBeAv && !v.isAv && avOnlyWeights.length) {
        const picked = pickKind(avOnlyWeights);
        const st = VEH_STYLES[picked.kind];
        v.kind = picked.kind;
        v.label = st.label;
        v.isAv = true;
        v.len = st.len;
        v.wid = st.wid;
        v.color = st.color;
        v.isDeadhead = Math.random() < picked.deadheadRate;
        v.pax = v.isDeadhead ? 0 : Math.max(1, Math.round(picked.occ * (0.85 + Math.random() * 0.3)));
      } else if (!shouldBeAv && v.isAv && humanOnlyWeights.length) {
        const picked = pickKind(humanOnlyWeights);
        const st = VEH_STYLES[picked.kind];
        v.kind = picked.kind;
        v.label = st.label;
        v.isAv = false;
        v.len = st.len;
        v.wid = st.wid;
        v.color = st.color;
        v.isDeadhead = Math.random() < picked.deadheadRate;
        v.pax = v.isDeadhead ? 0 : Math.max(1, Math.round(picked.occ * (0.85 + Math.random() * 0.3)));
      }
      if (scenData) v.costPerPaxKm = scenData.scenario_cost_per_pax_km_usd;
    }

    // Update curb stalls & double-parking dynamically
    const nStalls = road.parkedSlots.length;
    const fillProb = clamp(0.92 - p * (rp.avActiveH / 18.0) * 0.85, 0.08, 0.92);
    for (let idx = 0; idx < nStalls; idx++) {
      road.parkedSlots[idx].occupied = ((idx * 37 + 11) % 100) / 100.0 < fillProb;
    }
    const corr = getActiveCorridor();
    const isMotorway = corr.primary_class === "motorway" || corr.primary_class === "trunk";
    const hasCurbBays = avPct > 0 && rp.curbBay;
    road.doubleParker = (!isMotorway && !hasCurbBays) ? { x: 430, lane: 0, len: 5.5 } : null;
  }

  function ensureRoadSynced(scenData, baseData) {
    const structKey = `${sim.metro}|${sim.corridorIdx}|${sim.regime}|${sim.evTech}|${sim.lensMode}|${sim.timeWindow}`;
    const avBucket = Math.round(sim.avPct / 5) * 5;
    const fullKey = `${structKey}|${avBucket}`;
    if (sim.lastStructKey !== structKey) {
      sim.lastStructKey = structKey;
      sim.lastRespawnKey = fullKey;
      buildVehiclesForRoad(sim.topRoad, 0, "legacy_rules_solo_av", baseData, baseData);
      buildVehiclesForRoad(sim.botRoad, sim.avPct, sim.regime, scenData, baseData);
    } else if (sim.lastRespawnKey !== fullKey) {
      sim.lastRespawnKey = fullKey;
      morphBottomRoadMix(sim.botRoad, sim.avPct, sim.regime, scenData, baseData);
    }
  }

  function tick(ts) {
    if (!sim.mounted || !sim.visible) {
      sim.rafId = null;
      return;
    }
    if (!sim.lastTs) sim.lastTs = ts;
    const rawDt = (ts - sim.lastTs) / 1000.0;
    sim.lastTs = ts;
    const dt = clamp(rawDt, 0.001, 0.05) * sim.simSpeed;

    if (sim.playing && sim.sweepActive) {
      sim.avPct += (dt / sim.simSpeed) * 4.5;
      if (sim.avPct >= 100) {
        sim.avPct = 100;
        sim.sweepActive = false;
        const swBtn = document.getElementById("sim-sweep-btn");
        if (swBtn) swBtn.classList.remove("active");
      }
      const slider = document.getElementById("sim-av-slider");
      if (slider) slider.value = String(Math.round(sim.avPct));
    }

    const scenData = interpolateScenario(sim.metro, sim.avPct, sim.regime, sim.evTech);
    const baseData = interpolateScenario(sim.metro, 0, sim.regime, sim.evTech);
    ensureRoadSynced(scenData, baseData);

    if (sim.playing) {
      sim.simClockS += dt;
      sim.signalTimerS += dt;
      stepRoadPhysics(sim.topRoad, dt, 0, "legacy_rules_solo_av", baseData);
      stepRoadPhysics(sim.botRoad, dt, sim.avPct, sim.regime, scenData);
    }

    renderRoadCanvas(scenData, baseData);
    renderDiurnalCanvas(scenData);
    updateHud(scenData, baseData);

    sim.rafId = requestAnimationFrame(tick);
  }

  function startLoop() {
    if (!sim.mounted || !sim.visible || sim.rafId !== null) return;
    sim.lastTs = 0;
    sim.rafId = requestAnimationFrame(tick);
  }

  function stopLoop() {
    if (sim.rafId !== null) {
      cancelAnimationFrame(sim.rafId);
      sim.rafId = null;
    }
  }

  function buildMarkup() {
    const root = document.getElementById("playable-sim-root");
    if (!root || !sim.results) return;
    const metros = sim.results.metro_summaries || [];
    const regimes = sim.results.regimes || [];
    const evProfs = sim.results.ev_tech_profiles || [];
    const corridors = (sim.results.top_corridor_impacts || {})[sim.metro] || [];

    root.innerHTML = `
      <div class="sim-shell">
        <div class="sim-presets">
          <span class="sim-preset-label">Story Presets:</span>
          ${PRESETS.map((pr) => `<button class="sim-preset-btn ${sim.activePresetId === pr.id ? "active" : ""}" data-preset="${esc(pr.id)}" type="button">${esc(pr.label)}</button>`).join("")}
        </div>

        <div class="sim-toolbar">
          <div class="sim-toolbar-row">
            <div class="sim-transport">
              <button id="sim-play-btn" class="btn" type="button">${sim.playing ? "⏸ Pause" : "▶ Play"}</button>
              <button id="sim-sweep-btn" class="btn-secondary ${sim.sweepActive ? "active" : ""}" type="button">⏩ Auto-Sweep 0→100%</button>
              <button id="sim-reset-btn" class="btn-secondary" type="button">↺ Reset Gate</button>
              <div class="sim-pill-group" aria-label="Simulation speed">
                ${[0.5, 1, 2, 4].map((sp) => `<button class="sim-pill-btn ${sim.simSpeed === sp ? "active" : ""}" data-speed="${sp}" type="button">${sp}×</button>`).join("")}
              </div>
            </div>

            <div class="sim-pill-group" aria-label="City selector">
              ${metros.map((m) => `<button class="sim-pill-btn ${sim.metro === m.metro_id ? "active" : ""}" data-metro="${esc(m.metro_id)}" type="button">${esc(m.city_name)} (${esc(m.region_label)})</button>`).join("")}
            </div>

            <div class="control-group" style="min-width:210px;">
              <label for="sim-corridor-sel">Real Corridor Geometry</label>
              <select id="sim-corridor-sel">
                ${corridors.slice(0, 8).map((c, idx) => `<option value="${idx}" ${idx === sim.corridorIdx ? "selected" : ""}>${esc(c.corridor_name)} (${esc(c.primary_class)}, ${c.avg_lanes}L)</option>`).join("")}
              </select>
            </div>
          </div>

          <div class="sim-toolbar-row">
            <div class="sim-slider-block">
              <div class="sim-slider-head">
                <span><strong>Self-Driving Fleet Penetration</strong></span>
                <span id="sim-av-pct-badge" class="pill pill-teal">${Math.round(sim.avPct)}% AV</span>
              </div>
              <div class="sim-slider-wrap">
                <input id="sim-av-slider" type="range" min="0" max="100" step="1" value="${Math.round(sim.avPct)}" />
                <span class="sim-cap-tick">▲ 90% Practical Cap</span>
              </div>
              <div style="display:flex;gap:6px;flex-wrap:wrap;margin-top:4px;">
                ${[0, 50, 90, 100].map((v) => `<button class="sim-pill-btn" data-snap-av="${v}" type="button" style="border:1px solid var(--border);background:var(--surface);">${v === 90 ? "90% Practical" : v === 100 ? "100% Ideal" : v + "%"}</button>`).join("")}
              </div>
            </div>

            <div style="flex:1 1 320px;display:flex;flex-direction:column;gap:8px;">
              <div>
                <div class="sim-preset-label" style="margin-bottom:4px;">Traffic &amp; Operating Rules:</div>
                <div class="sim-pill-group">
                  ${regimes.map((r, i) => `<button class="sim-pill-btn ${sim.regime === r.id ? (r.id === "legacy_rules_solo_av" ? "warn-active" : "active") : ""}" data-regime="${esc(r.id)}" type="button">${i + 1} · ${esc(r.short_label)}</button>`).join("")}
                </div>
              </div>
              <div style="display:flex;flex-wrap:wrap;gap:10px;align-items:center;">
                <div>
                  <span class="sim-preset-label">EV Tier:</span>
                  <div class="sim-pill-group">
                    ${evProfs.map((ep) => `<button class="sim-pill-btn ${sim.evTech === ep.id ? "active" : ""}" data-ev="${esc(ep.id)}" type="button">${esc(ep.short_label)}</button>`).join("")}
                  </div>
                </div>
                <div>
                  <span class="sim-preset-label">Compare Lens:</span>
                  <div class="sim-pill-group">
                    ${[
                      ["max_capacity", "Max Capacity"],
                      ["same_people", "Same People (Fewer Veh)"],
                      ["same_dollar", "Same-$ Budget"],
                    ].map(([id, lbl]) => `<button class="sim-pill-btn ${sim.lensMode === id ? "active" : ""}" data-lens="${id}" type="button">${lbl}</button>`).join("")}
                  </div>
                </div>
              </div>
            </div>
          </div>
        </div>

        <div class="sim-canvas-card">
          <div class="sim-milestone-banner">
            <span id="sim-milestone-text">—</span>
            <span class="mono" style="font-size:11.5px;color:#A9F5F6;">Hover any vehicle to inspect speed, occupancy &amp; $/pax-km</span>
          </div>
          <div class="sim-canvas-wrap">
            <canvas id="sim-road-canvas"></canvas>
            <div id="sim-tooltip" class="sim-tooltip hidden"></div>
          </div>
          <div class="sim-legend">
            <span class="sim-legend-item"><i class="legend-dot" style="background:#C0553A"></i>Human Car</span>
            <span class="sim-legend-item"><i class="legend-dot" style="background:#D49B35"></i>Human Taxi (dashed = empty)</span>
            <span class="sim-legend-item"><i class="legend-dot" style="background:#27B7BA"></i>AV Micro-Pod (2-seat)</span>
            <span class="sim-legend-item"><i class="legend-dot" style="background:#1A8F92"></i>AV Pooled Sedan (4-seat)</span>
            <span class="sim-legend-item"><i class="legend-dot" style="background:#4B9B64"></i>AV Shuttle (10-seat)</span>
            <span class="sim-legend-item"><i class="legend-dot" style="background:#2B809B"></i>Bus / AV Bus</span>
            <span class="sim-legend-item"><i class="legend-dot" style="background:#9C9486"></i>LGV/HGV Freight</span>
            <span class="sim-legend-item"><i class="legend-dot" style="background:#FFF8E7;border-radius:999px;"></i>Passenger Dots</span>
            <span class="sim-legend-item"><i class="legend-dot" style="background:#6CE0E2"></i>V2V Platoon Beam</span>
            <span class="sim-legend-item"><i class="legend-dot" style="background:#EBA940"></i>10% Human Friction Buffer</span>
          </div>
        </div>

        <div class="sim-kpi-strip">
          <div class="sim-kpi accent">
            <div class="kpi-label">Peak Person Capacity</div>
            <div id="skpi-pax-cap" class="sim-kpi-val">—</div>
            <div id="skpi-pax-cap-sub" class="kpi-sub">—</div>
          </div>
          <div class="sim-kpi accent">
            <div class="kpi-label">Vehicles Needed (Same Pax)</div>
            <div id="skpi-veh-delta" class="sim-kpi-val">—</div>
            <div id="skpi-veh-sub" class="kpi-sub">—</div>
          </div>
          <div class="sim-kpi accent">
            <div class="kpi-label">Median Daily Pax-km</div>
            <div id="skpi-med-km" class="sim-kpi-val">—</div>
            <div id="skpi-med-sub" class="kpi-sub">—</div>
          </div>
          <div class="sim-kpi">
            <div class="kpi-label">Fleet Active Movement</div>
            <div id="skpi-active-h" class="sim-kpi-val">—</div>
            <div id="skpi-active-sub" class="kpi-sub">—</div>
          </div>
          <div class="sim-kpi">
            <div class="kpi-label">Passenger Cost / km</div>
            <div id="skpi-cost" class="sim-kpi-val">—</div>
            <div id="skpi-cost-sub" class="kpi-sub">—</div>
          </div>
          <div class="sim-kpi warn">
            <div class="kpi-label">Same-$100 Extraction</div>
            <div id="skpi-same-dollar" class="sim-kpi-val">—</div>
            <div id="skpi-same-dollar-sub" class="kpi-sub">—</div>
          </div>
        </div>

        <div class="sim-race-grid">
          <article class="card" style="margin-bottom:0;">
            <h3 style="margin-top:0;">Live Virtual Screenline &amp; Same-$100 Distance Race</h3>
            <div class="sim-bar-row">
              <div class="sim-bar-head"><span>Today (0% Baseline) Gate</span><span id="race-base-pax" class="mono">—</span></div>
              <div class="sim-bar-track"><div id="bar-base-pax" class="sim-bar-fill base" style="width:20%"></div></div>
            </div>
            <div class="sim-bar-row">
              <div class="sim-bar-head"><span>Live AV Scenario Gate</span><span id="race-scen-pax" class="mono"><strong>—</strong></span></div>
              <div class="sim-bar-track"><div id="bar-scen-pax" class="sim-bar-fill scen" style="width:45%"></div></div>
            </div>
            <hr style="border:none;border-top:1px solid var(--border);margin:12px 0;">
            <div class="sim-bar-row">
              <div class="sim-bar-head"><span>Today ($100 Budget Distance)</span><span id="race-base-100" class="mono">—</span></div>
              <div class="sim-bar-track"><div id="bar-base-100" class="sim-bar-fill base" style="width:22%"></div></div>
            </div>
            <div class="sim-bar-row">
              <div class="sim-bar-head"><span>Live EV/AV ($100 Budget Distance)</span><span id="race-scen-100" class="mono"><strong>—</strong></span></div>
              <div class="sim-bar-track"><div id="bar-scen-100" class="sim-bar-fill sage" style="width:75%"></div></div>
            </div>
          </article>

          <article class="card" style="margin-bottom:0;">
            <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:8px;">
              <h3 style="margin:0;">24h Dynamic Pricing &amp; Fleet Utilization</h3>
              <span id="sim-price-pill" class="pill pill-teal">—</span>
            </div>
            <div class="sim-pill-group" style="margin-bottom:8px;">
              ${TIME_WINDOWS.map((tw) => `<button class="sim-pill-btn ${sim.timeWindow === tw.id ? "active" : ""}" data-tw="${tw.id}" type="button">${esc(tw.label)}</button>`).join("")}
            </div>
            <div class="sim-diurnal-wrap">
              <canvas id="sim-diurnal-canvas"></canvas>
            </div>
            <div class="legend-row">
              <span><i class="legend-dot" style="background:#C0553A"></i>Today (Peak-Spiky, Parked ~93%)</span>
              <span><i class="legend-dot" style="background:#1A6B6D"></i>Dynamic-Priced AV (Continuous 14.5–17.5 h/day)</span>
            </div>
          </article>
        </div>
      </div>
    `;

    bindEvents();
  }

  function bindEvents() {
    const root = document.getElementById("playable-sim-root");
    if (!root) return;

    root.querySelectorAll("[data-preset]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const pr = PRESETS.find((x) => x.id === btn.dataset.preset);
        if (!pr) return;
        sim.activePresetId = pr.id;
        sim.metro = pr.metro;
        sim.corridorIdx = 0;
        sim.avPct = pr.avPct;
        sim.regime = pr.regime;
        sim.evTech = pr.evTech;
        sim.lensMode = pr.lensMode;
        sim.sweepActive = false;
        sim.playing = true;
        sim.lastRespawnKey = "";
        buildMarkup();
      });
    });

    const playBtn = document.getElementById("sim-play-btn");
    if (playBtn) {
      playBtn.addEventListener("click", () => {
        sim.playing = !sim.playing;
        playBtn.textContent = sim.playing ? "⏸ Pause" : "▶ Play";
      });
    }

    const sweepBtn = document.getElementById("sim-sweep-btn");
    if (sweepBtn) {
      sweepBtn.addEventListener("click", () => {
        sim.sweepActive = !sim.sweepActive;
        if (sim.sweepActive) {
          if (sim.avPct >= 99) sim.avPct = 0;
          sim.playing = true;
          if (playBtn) playBtn.textContent = "⏸ Pause";
        }
        sweepBtn.classList.toggle("active", sim.sweepActive);
      });
    }

    const resetBtn = document.getElementById("sim-reset-btn");
    if (resetBtn) {
      resetBtn.addEventListener("click", () => {
        sim.topRoad = createRoadState(false);
        sim.botRoad = createRoadState(true);
        sim.lastStructKey = "";
        sim.lastRespawnKey = "";
        renderOnce();
      });
    }

    root.querySelectorAll("[data-speed]").forEach((btn) => {
      btn.addEventListener("click", () => {
        sim.simSpeed = Number(btn.dataset.speed) || 1;
        root.querySelectorAll("[data-speed]").forEach((b) => b.classList.toggle("active", Number(b.dataset.speed) === sim.simSpeed));
      });
    });

    root.querySelectorAll("[data-metro]").forEach((btn) => {
      btn.addEventListener("click", () => {
        sim.metro = btn.dataset.metro;
        sim.corridorIdx = 0;
        sim.activePresetId = null;
        sim.lastRespawnKey = "";
        buildMarkup();
      });
    });

    const corrSel = document.getElementById("sim-corridor-sel");
    if (corrSel) {
      corrSel.addEventListener("change", () => {
        sim.corridorIdx = Number(corrSel.value) || 0;
        sim.lastRespawnKey = "";
      });
    }

    const slider = document.getElementById("sim-av-slider");
    if (slider) {
      slider.addEventListener("input", () => {
        sim.avPct = Number(slider.value);
        sim.sweepActive = false;
        sim.activePresetId = null;
        if (sweepBtn) sweepBtn.classList.remove("active");
        if (!sim.playing) renderOnce();
      });
    }

    root.querySelectorAll("[data-snap-av]").forEach((btn) => {
      btn.addEventListener("click", () => {
        sim.avPct = Number(btn.dataset.snapAv);
        sim.sweepActive = false;
        sim.activePresetId = null;
        if (slider) slider.value = String(sim.avPct);
        if (sweepBtn) sweepBtn.classList.remove("active");
        if (!sim.playing) renderOnce();
      });
    });

    root.querySelectorAll("[data-regime]").forEach((btn) => {
      btn.addEventListener("click", () => {
        sim.regime = btn.dataset.regime;
        sim.activePresetId = null;
        sim.lastRespawnKey = "";
        buildMarkup();
      });
    });

    root.querySelectorAll("[data-ev]").forEach((btn) => {
      btn.addEventListener("click", () => {
        sim.evTech = btn.dataset.ev;
        sim.activePresetId = null;
        sim.lastRespawnKey = "";
        buildMarkup();
      });
    });

    root.querySelectorAll("[data-lens]").forEach((btn) => {
      btn.addEventListener("click", () => {
        sim.lensMode = btn.dataset.lens;
        sim.activePresetId = null;
        sim.lastRespawnKey = "";
        buildMarkup();
      });
    });

    root.querySelectorAll("[data-tw]").forEach((btn) => {
      btn.addEventListener("click", () => {
        sim.timeWindow = btn.dataset.tw;
        sim.lastRespawnKey = "";
        buildMarkup();
      });
    });

    const roadCanvas = document.getElementById("sim-road-canvas");
    if (roadCanvas) {
      roadCanvas.addEventListener("mousemove", (ev) => {
        const rect = roadCanvas.getBoundingClientRect();
        sim.mouseCanvas = { x: ev.clientX - rect.left, y: ev.clientY - rect.top };
      });
      roadCanvas.addEventListener("mouseleave", () => {
        sim.mouseCanvas = null;
        const tip = document.getElementById("sim-tooltip");
        if (tip) tip.classList.add("hidden");
      });
    }
  }

  function renderOnce() {
    if (!sim.mounted) return;
    const scenData = interpolateScenario(sim.metro, sim.avPct, sim.regime, sim.evTech);
    const baseData = interpolateScenario(sim.metro, 0, sim.regime, sim.evTech);
    ensureRoadSynced(scenData, baseData);
    renderRoadCanvas(scenData, baseData);
    renderDiurnalCanvas(scenData);
    updateHud(scenData, baseData);
  }

  function mount(results) {
    if (!results || !results.scenarios) return;
    stopLoop();
    sim.results = results;
    if (!sim.topRoad) sim.topRoad = createRoadState(false);
    if (!sim.botRoad) sim.botRoad = createRoadState(true);
    sim.mounted = true;
    sim.lastStructKey = "";
    sim.lastRespawnKey = "";
    buildMarkup();

    const tabPanel = document.getElementById("tab-simulator");
    sim.visible = !!(tabPanel && tabPanel.classList.contains("active"));
    renderOnce();
    if (sim.visible) startLoop();
  }

  function setVisible(visible) {
    sim.visible = !!visible;
    if (sim.visible && sim.mounted) {
      startLoop();
    } else {
      stopLoop();
    }
  }

  function setConfig(cfg) {
    if (!cfg) return;
    if (cfg.metro) {
      sim.metro = cfg.metro;
      sim.corridorIdx = 0;
    }
    if (cfg.regime) sim.regime = cfg.regime;
    if (cfg.evTech) sim.evTech = cfg.evTech;
    if (cfg.avPct != null) sim.avPct = Number(cfg.avPct);
    sim.activePresetId = null;
    sim.lastRespawnKey = "";
    if (sim.mounted) buildMarkup();
  }

  document.addEventListener("visibilitychange", () => {
    if (document.hidden) stopLoop();
    else if (sim.visible && sim.mounted) startLoop();
  });

  window.MargaGridSimulator = {
    mount,
    setVisible,
    setConfig,
  };
})();
