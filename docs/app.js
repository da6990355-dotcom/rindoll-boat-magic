let DATA = null, sortKey = "deadline";
const $ = s => document.querySelector(s);
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const eff = r => r.phase === "post" && r.indices_post ? r.indices_post : r.indices;
const fmtDelta = v => (v > 0 ? `▲+${v.toFixed(1)}` : v < 0 ? `▼${v.toFixed(1)}` : "±0");

function idxBox(label, v, delta) {
  return `<div class="idx ${v >= 60 ? "hot" : ""}"><div class="label">${label}</div>
    <div class="val">${Math.round(v)}<small>/100</small></div>
    ${delta !== undefined ? `<div class="delta ${delta > 0 ? "up" : delta < 0 ? "down" : ""}">展示前比 ${fmtDelta(delta)}</div>` : ""}
    <div class="bar"><i style="width:${Math.min(100, v)}%"></i></div></div>`;
}
function formationTickets(list) {
  // Formation style grouped by 1st-place boat: e.g. 3-245-2456.
  // Heads with identical 2nd/3rd sets merge: e.g. 156-4-156.
  // NOTE: formation expansion can include combos beyond the original
  // ticket list, so the expanded point count is shown to the user.
  const byHead = new Map();
  for (const t of list) {
    if (!byHead.has(t[0])) byHead.set(t[0], {heads: [t[0]], sec: new Set(), thi: new Set()});
    const g = byHead.get(t[0]);
    g.sec.add(t[1]); g.thi.add(t[2]);
  }
  const merged = new Map();
  for (const g of byHead.values()) {
    const key = [...g.sec].sort().join("") + "|" + [...g.thi].sort().join("");
    if (merged.has(key)) merged.get(key).heads.push(...g.heads);
    else merged.set(key, g);
  }
  const lines = [...merged.values()].map(g => {
    const h = [...g.heads].sort().join("");
    const sec = [...g.sec].sort().join("");
    const thi = [...g.thi].sort().join("");
    return `${h}-${sec}-${thi}`;
  });
  const expanded = new Set();
  for (const line of lines) {
    const [h, sec, thi] = line.split("-");
    for (const a of h) for (const b of sec) for (const c of thi) {
      if (a === b || b === c || a === c) continue;
      expanded.add(`${a}-${b}-${c}`);
    }
  }
  return {lines, points: expanded.size};
}
function ticketHtml(list) {
  const f = formationTickets(list);
  return f.lines.map(t => `<span class="ticket-line">${t}</span>`).join("")
    + `<span class="ticket-note">フォーメーション${f.points}点</span>`;
}

function ticketHtmlExact(list) {
  return list.map(t => `<span class="ticket-line">${t.join("-")}</span>`).join("");
}

function motorBadge(b) {
  const r = b.motor_2rate;
  if (r >= 45) return `<span class="motor hot">🔥${b.motor_no}・${r.toFixed(0)}%</span>`;
  if (r >= 40) return `<span class="motor good">${b.motor_no}・${r.toFixed(0)}%</span>`;
  if (r < 25) return `<span class="motor weak">${b.motor_no}・${r.toFixed(0)}%</span>`;
  return `${b.motor_no}・${r.toFixed(0)}%`;
}
function phaseBadge(r) {
  if (r.phase === "post") {
    const t = r.beforeinfo?.fetched_at_jst ? ` ${esc(r.beforeinfo.fetched_at_jst.slice(11, 16))}取得` : "";
    return `<span class="phase post">展示後${t}</span>`;
  }
  return `<span class="phase pre">展示前</span>`;
}
function weatherLine(r) {
  const w = r.beforeinfo?.weather;
  if (!w) return "";
  const parts = [];
  if (w.condition) parts.push(w.condition);
  if (w.wind_kind) parts.push(w.wind_compass ? `${w.wind_compass}の風・${w.wind_kind}` : w.wind_kind);
  if (w.wind_ms !== undefined) parts.push(`風速${w.wind_ms}m`);
  if (w.wave_cm !== undefined) parts.push(`波高${w.wave_cm}cm`);
  if (w.temp_c !== undefined) parts.push(`気温${w.temp_c}℃`);
  if (w.water_temp_c !== undefined) parts.push(`水温${w.water_temp_c}℃`);
  return parts.length ? `<div class="weather">水面気象（${esc(w.as_of || "")}）: ${esc(parts.join("・"))}</div>` : "";
}
function boatDetail(b) {
  const p = b.player || {};
  const courseStat = p.course?.[String(b.frame)];
  const kim = p.kimarite_wins && Object.keys(p.kimarite_wins).length
    ? Object.entries(p.kimarite_wins).map(([k, v]) => `${k}${v}`).join("・") : "";
  const post = b.post || {};
  const postRows = [];
  if (post.exhibit_time !== undefined && post.exhibit_time !== null)
    postRows.push(`展示 <b>${post.exhibit_time.toFixed(2)}</b>（${post.exhibit_rank}位）`);
  if (post.nobi !== undefined) postRows.push(`伸び推定 <b>${Math.round(post.nobi)}/100</b>`);
  if (post.deashi !== undefined) postRows.push(`出足推定 <b>${Math.round(post.deashi)}/100</b>`);
  if (post.course) postRows.push(`進入 <b>${post.course}コース</b>${post.course !== b.frame ? "（変更）" : ""}`);
  if (post.start_st_raw) postRows.push(`スタート展示ST <b>${esc(post.start_st_raw)}</b>`);
  if (post.tilt !== undefined && post.tilt !== null) postRows.push(`チルト ${post.tilt.toFixed(1)}`);
  if (post.propeller_new) postRows.push(`プロペラ新`);
  if (post.parts_exchange?.length) postRows.push(`部品交換 ${esc(post.parts_exchange.join("・"))}`);
  if (post.weight_kg) postRows.push(`体重 ${post.weight_kg}kg${post.adjust_weight ? `（調整+${post.adjust_weight}）` : ""}`);
  return `<div class="boat-detail">
    <div class="bd-head"><span class="frame f${b.frame}">${b.frame}</span>
      <span class="name">${esc(b.name)}</span> <span class="muted">${b.class}・${esc(b.branch)}・${b.age}歳</span>
      <span class="bd-strength">強さ ${Math.round(b.strength)}/100${b.strength_post !== undefined ? ` → <b>${Math.round(b.strength_post)}/100</b>` : ""}</span></div>
    <div class="bd-grid">
      <div><span class="bd-label">選手</span> 全国勝率${b.nat_win.toFixed(2)}・2連${b.nat_2rate.toFixed(0)}%／当地勝率${b.loc_win ? b.loc_win.toFixed(2) : "—"}・2連${b.loc_2rate ? b.loc_2rate.toFixed(0) + "%" : "—"}
        ${p.starts ? `<br>直近${p.starts}走 1着率${p.win_rate}%・3着内${p.top3_rate}%${p.avg_st ? `・平均ST ${p.avg_st.toFixed(2)}` : ""}` : ""}
        ${courseStat ? `<br>${b.frame}コース ${courseStat.n}走 1着率${courseStat.win_rate}%・3着内${courseStat.top3_rate}%` : ""}
        ${kim ? `<br>決まり手（勝ち）: ${esc(kim)}` : ""}</div>
      <div><span class="bd-label">モーター</span> <span class="motor ${b.motor_2rate >= 45 ? "hot" : b.motor_2rate >= 40 ? "good" : b.motor_2rate < 25 ? "weak" : ""}">${b.motor_2rate >= 45 ? "🔥" : ""}${b.motor_no}号機 2連率${b.motor_2rate.toFixed(1)}% 評価 ${Math.round(b.motor_score)}/100${b.motor_2rate >= 45 ? " 好モーター" : b.motor_2rate >= 40 ? " 良モーター" : ""}</span><br>
        <span class="bd-label">ボート</span> ${b.boat_no}号艇 2連率${b.boat_2rate.toFixed(1)}% 評価 <b>${Math.round(b.boat_score)}/100</b></div>
      ${postRows.length ? `<div><span class="bd-label">展示・直前</span> ${postRows.join("／")}</div>` : ""}
    </div>
    ${b.tags?.length ? `<div class="tags">${b.tags.map(t => `<span class="tag-chip">${esc(t)}</span>`).join("")}</div>` : ""}
  </div>`;
}

function strengthOf(b, post) {
  // 直近30日のF1回につき-1点（12,064R検証: 前半/後半とも回収率改善）
  const base = post && b.strength_post !== undefined ? b.strength_post : b.strength;
  return base - (b.player?.f_recent30 || 0);
}
function ticketViewText(r, t, post, oddsSet) {
  const byFrame = Object.fromEntries(r.boats.map(b => [b.frame, b]));
  const ranked = [...r.boats].sort((a, b) => strengthOf(b, post) - strengthOf(a, post));
  const rankOf = f => ranked.findIndex(b => b.frame === f) + 1;
  const [b1, b2, b3] = t.map(f => byFrame[f]);
  const course = (post && b1.post?.course) || b1.frame;
  const pattern = {1: "イン逃げ", 2: "差し", 3: "まくり・まくり差し", 4: "まくり",
                   5: "まくり差し", 6: "外からの一撃"}[course] || "先行";
  const facts = b => {
    const bits = [`強さ${Math.round(strengthOf(b, post))}/100・${rankOf(b.frame)}位`];
    if (b.motor_2rate >= 40) bits.push(`モーター2連率${b.motor_2rate.toFixed(0)}%`);
    else if (b.motor_2rate < 25) bits.push(`モーター低調${b.motor_2rate.toFixed(0)}%`);
    if (post && b.post?.exhibit_rank) bits.push(`展示${b.post.exhibit_rank}位`);
    if (post && b.post?.nobi !== undefined) bits.push(`伸び推定${Math.round(b.post.nobi)}/100`);
    if (post && b.post?.deashi !== undefined) bits.push(`出足推定${Math.round(b.post.deashi)}/100`);
    if (post && b.post?.wind_adj) bits.push(`風補正${b.post.wind_adj > 0 ? "+" : ""}${b.post.wind_adj}`);
    const xv = r.x_voices?.voices?.filter(x => x.frame === b.frame);
    if (xv?.length) bits.push(`Xの声: ${xv.map(x => x.kind || "足評価").join("・")}`);
    const tag = b.tags?.find(x => !x.startsWith("モーター"));
    if (tag) bits.push(tag);
    return bits.join("・");
  };
  let text = `${b1.frame}号艇${esc(b1.name)}の${pattern}想定（${facts(b1)}）。` +
    `2着は${b2.frame}号艇${esc(b2.name)}（${facts(b2)}）、` +
    `3着は${b3.frame}号艇${esc(b3.name)}（${facts(b3)}）。`;
  const o = oddsSet?.tickets?.find(x => x.combo.join("-") === t.join("-"));
  if (o?.odds) text += ` オッズ${o.odds.toFixed(1)}倍・妙味${o.myomi}/100。`;
  else if (r.odds?.combos?.[t.join("-")]) text += ` オッズ${Number(r.odds.combos[t.join("-")]).toFixed(1)}倍。`;
  return text;
}
function ticketViewsHtml(r, label, tickets, post, oddsSet) {
  if (!tickets?.length) return "";
  const rows = tickets.map(t => `<li><span class="tv-combo">${t.join("-")}</span>` +
    `<span class="tv-text">${ticketViewText(r, t, post, oddsSet)}</span></li>`).join("");
  return `<details class="ticket-views"><summary>${label}の見解（${tickets.length}点）</summary>` +
    `<ul>${rows}</ul></details>`;
}


function xVoicesHtml(r) {
  const v = r.x_voices;
  if (!v?.voices?.length) return "";
  const rows = v.voices.map(x => `<li><span class="frame f${x.frame}">${x.frame}</span> ${esc(x.summary)}${x.kind ? `（${esc(x.kind)}）` : ""}</li>`).join("");
  return `<div class="x-voices"><b>Xの声（足評価・未検証）</b>${v.fetched_at ? ` <span class="muted">${esc(v.fetched_at)}時点</span>` : ""}<ul>${rows}</ul></div>`;
}


const KIMARITE_ORDER = ["逃げ", "差し", "まくり差し", "まくり", "抜き", "恵まれ"];
function kimariteText(b) {
  const kw = b.player?.kimarite_wins || {};
  const short = {"まくり差し": "ま差"};
  const parts = KIMARITE_ORDER.filter(k => kw[k]).map(k => `${short[k] || k}${kw[k]}`);
  return parts.length ? parts.join("・") : "—";
}
function courseText(b) {
  const c = b.player?.course?.[String(b.frame)];
  return c ? `${c.n}走 1着${Math.round(c.win_rate)}% 3内${Math.round(c.top3_rate)}%` : "—";
}
function styleScore(b) {
  // コース別1着率（縮小推定）+ 決まり手の適性。買い目の順位付けに弱く反映
  // （検証: 重み0.1は回収率ほぼ中立、大きくすると悪化した）。
  const prior = {1: .55, 2: .15, 3: .12, 4: .10, 5: .05, 6: .03}[b.frame];
  const fitKeys = {1: ["逃げ"], 2: ["差し", "まくり差し"], 3: ["まくり", "まくり差し"],
                   4: ["まくり", "まくり差し"], 5: ["まくり", "まくり差し"], 6: ["まくり"]}[b.frame];
  const pl = b.player;
  if (!pl || pl.starts < 5) return 50;
  const c = pl.course?.[String(b.frame)];
  const wr = c ? (c.win_rate / 100 * c.n + prior * 10) / (c.n + 10) : prior;
  const fit = fitKeys.reduce((a, k) => a + (pl.kimarite_wins?.[k] || 0), 0);
  const share = pl.wins ? (fit + 1.5) / (pl.wins + 5) : 0.3;
  return Math.max(0, Math.min(100, 50 + 60 * (wr - prior) + 25 * (share - 0.3)));
}
function headScore(b, post) {
  // 頭選び: 強さ(展示・風込み) + モーター評価 + 伸び + 出足 + 決まり手適性
  const coursePrior = {1: 55, 2: 15, 3: 12, 4: 10, 5: 5, 6: 3}[b.frame] * 0.3;
  if (post && b.post?.nobi !== undefined) {
    return strengthOf(b, post) * 0.45 + b.motor_score * 0.2 +
      b.post.nobi * 0.15 + (b.post.deashi ?? 50) * 0.1 + styleScore(b) * 0.1 + coursePrior;
  }
  return strengthOf(b, post) * 0.55 + b.motor_score * 0.25 + styleScore(b) * 0.2 + coursePrior;
}
function secondScore(b, post) {
  // 2着選び: 出足・ST・決まり手適性・モーター
  const st = b.player?.avg_st ? Math.max(0, Math.min(100, (0.22 - b.player.avg_st) * 500)) : 50;
  if (post && b.post?.deashi !== undefined) {
    return strengthOf(b, post) * 0.4 + b.post.deashi * 0.25 + st * 0.15 + styleScore(b) * 0.1 + b.motor_score * 0.1;
  }
  return strengthOf(b, post) * 0.5 + st * 0.2 + styleScore(b) * 0.15 + b.motor_score * 0.15;
}
function thirdScore(b, post) {
  // 3着選び: 3着内安定率 + モーター + 伸び
  const top3 = b.player?.top3_rate ?? 50;
  if (post && b.post?.nobi !== undefined) {
    return strengthOf(b, post) * 0.4 + top3 * 0.25 + b.motor_score * 0.15 + b.post.nobi * 0.2;
  }
  return strengthOf(b, post) * 0.5 + top3 * 0.3 + b.motor_score * 0.2;
}
function rankedBy(r, post, frames, scoreFn) {
  return r.boats.filter(b => !frames || frames.includes(b.frame))
    .sort((a, b) => scoreFn(b, post) - scoreFn(a, post)).map(b => b.frame);
}
function headFacts(r, heads, post) {
  const byFrame = Object.fromEntries(r.boats.map(b => [b.frame, b]));
  return heads.map(f => {
    const b = byFrame[f];
    const bits = [`決まり手 ${kimariteText(b)}`, `${f}コース ${courseText(b)}`,
      `モーター${b.motor_no}号機2連率${b.motor_2rate.toFixed(0)}%・評価${Math.round(b.motor_score)}/100`];
    if (post && b.post?.nobi !== undefined) bits.push(`伸び推定${Math.round(b.post.nobi)}/100`);
    if (post && b.post?.deashi !== undefined) bits.push(`出足推定${Math.round(b.post.deashi)}/100`);
    if (post && b.post?.wind_adj) bits.push(`風補正${b.post.wind_adj > 0 ? "+" : ""}${b.post.wind_adj}`);
    if (post && b.post?.exhibit_rank) bits.push(`展示${b.post.exhibit_rank}位`);
    return `${f}号艇${esc(b.name)}: ${bits.join("／")}`;
  }).join("<br>");
}
function rankedFrames(r, post, frames) {
  const key = b => strengthOf(b, post) + 0.1 * (styleScore(b) - 50);
  return r.boats.filter(b => !frames || frames.includes(b.frame))
    .sort((a, b) => key(b) - key(a)).map(b => b.frame);
}
function formationExpand(heads, seconds, thirds) {
  const out = [];
  for (const h of heads) for (const sec of seconds) for (const thi of thirds) {
    if (new Set([h, sec, thi]).size === 3) out.push([h, sec, thi]);
  }
  return out;
}
const formationText = (heads, seconds, thirds) =>
  [heads, seconds, thirds].map(a => [...a].sort((x, y) => x - y).join("")).join("-");
function formationHtml(f) {
  const group = (label, arr) => `<span class="fgroup"><span class="flabel">${label}</span>` +
    [...arr].sort((x, y) => x - y).map(n => `<span class="frame f${n} fchip">${n}</span>`).join("") + `</span>`;
  return `<span class="formation-row">${group("1着", f.heads)}<span class="fsep">－</span>` +
    `${group("2着", f.seconds)}<span class="fsep">－</span>${group("3着", f.thirds)}</span>` +
    `<span class="formation-plain">${formationText(f.heads, f.seconds, f.thirds)}</span>`;
}
function chuFormation(r, post) {
  // 中穴: 1号艇頭・相手3艇（例 1-456-456、6点）。
  const head = [...r.boats].sort((a,b)=>strengthOf(b,post)-strengthOf(a,post))[0].frame;
  const ranked = rankedBy(r, post, [1,2,3,4,5,6].filter(f=>f!==head), secondScore);
  return {heads: [head], seconds: ranked.slice(0, 3), thirds: ranked.slice(0, 4)};
}
function narrowChu(r, post) {
  const f = chuFormation(r, post);
  return formationExpand(f.heads, f.seconds, f.thirds);
}

function attackScore(b, post) {
  // 展開: その艇が攻める力。決まり手実績+伸び/出足+モーター+風
  const kw = b.player?.kimarite_wins || {};
  const wins = b.player?.wins || 0;
  const makuri = ((kw["まくり"]||0)+(kw["まくり差し"]||0) + 1.5) / (wins + 5);
  const sashi = ((kw["差し"]||0)+(kw["まくり差し"]||0) + 1.5) / (wins + 5);
  const fit = b.frame === 2 ? sashi : makuri;
  let v = strengthOf(b, post) * 0.45 + b.motor_score * 0.2 + fit * 60 + {2:15,3:12,4:10,5:5,6:3}[b.frame] * 0.6;
  // 平均STの重み120→300（12,064R検証: 穴64.4→69.8%・前後半とも改善）。
  // スタート展示STは分散が大きく未検証のため従来120のまま。
  if (post && b.post?.start_st !== undefined) v += (0.16 - b.post.start_st) * 120;
  else if (b.player?.avg_st) v += (0.16 - b.player.avg_st) * 300;
  if (post && b.post?.nobi !== undefined) v += (b.post.nobi - 50) * 0.25 + ((b.post.deashi ?? 50) - 50) * 0.15;
  if (post && b.post?.wind_adj) v += b.post.wind_adj * 2;
  if (post && b.post?.tilt !== undefined && b.frame >= 3) v += Math.max(0, b.post.tilt + 0.5) * 4;
  return v;
}
const VENUE_IN = {"徳山":63,"大村":63,"下関":61,"芦屋":58,"唐津":57,"常滑":56,"津":56,"三国":55,"桐生":51,"平和島":47,"江戸川":49,"戸田":43};
function scenario(r, post) {
  const boats = Object.fromEntries(r.boats.map(b => [b.frame, b]));
  const attackers = [2,3,4,5,6].map(f => ({f, s: attackScore(boats[f], post) + strengthOf(boats[f], post) * 0.5})).sort((a,b)=>b.s-a.s);
  const a = attackers[0];
  const kind = a.f === 2 ? "差し" : (a.f === 3 ? "まくり差し" : "まくり");
  const inside = [1,2,3,4,5,6].filter(f => f < a.f);
  const escape = strengthOf(boats[1], post) + ((VENUE_IN[r.venue] ?? 55) - 55) + (post && boats[1].post?.deashi !== undefined ? (boats[1].post.deashi-50)*0.2 : 0);
  return {head: a.f, kind, inside, escapeStrong: escape >= a.s};
}
function scenarioText(r, post) {
  const sc = scenario(r, post);
  const b = r.boats.find(x => x.frame === sc.head);
  const insideText = sc.inside.length ? `内側${sc.inside.join("・")}号艇が残る展開` : "インが残る展開";
  const moved = post ? r.boats.filter(x => x.post?.course && x.post.course !== x.frame)
    .map(x => `${x.frame}号艇→${x.post.course}コース`).join("・") : "";
  return `展開予想: ${sc.head}号艇${esc(b.name)}の${sc.kind}攻め／${insideText}${sc.escapeStrong ? "／1号艇の逃げも強い" : ""}${moved ? `／進入変更 ${moved}` : ""}`;
}
function anaFormation(r, post) {
  // 穴: 外の1頭・相手3艇（例 4-156-156、6点）。
  const sc = scenario(r, post);
  const heads = [sc.head];
  const partnerScore = (b, p) => {
    let v = (secondScore(b, p) + thirdScore(b, p)) / 2;
    if (sc.kind === "まくり") {
      if (b.frame === sc.head + 1) v += 14; // まくりに乗る隣
      if (b.frame === 1) v -= 10; // まくりでは1が飛ばされる形
      if (sc.inside.includes(b.frame) && b.frame > 1) v += 6;
    } else if (sc.kind === "まくり差し") {
      if (b.frame === 1) v += 16; // 1残し本線
    } else { // 差し
      if (b.frame === 1) v += 16;
    }
    return v;
  };
  const partners = rankedBy(r, post, [1, 2, 3, 4, 5, 6], partnerScore).filter(f => f !== heads[0]).slice(0, 3);
  return {heads, seconds: partners, thirds: partners};
}
function narrowAna(r, post) {
  const f = anaFormation(r, post);
  const all = formationExpand(f.heads, f.seconds, f.thirds);
  const odds = r.odds?.combos;
  return odds ? all.filter(c => (odds[c.join("-")] || 0) >= 30) : [];
}
function anaFormationWith1(r, post) {
  // 穴・1残り: 外頭でも1号艇が2・3着に残る形（外頭の44.6%）。
  const heads = [scenario(r, post).head];
  const partnerScore = (b, p) => (secondScore(b, p) + thirdScore(b, p)) / 2;
  const ranked = rankedBy(r, post, [2, 3, 4, 5, 6], partnerScore).filter(f => f !== heads[0]);
  const partners = [1, ranked[0], ranked[2]];
  return {heads, seconds: partners, thirds: partners};
}
function narrowAnaWith1(r, post) {
  const f = anaFormationWith1(r, post);
  const all = formationExpand(f.heads, f.seconds, f.thirds);
  const odds = r.odds?.combos;
  return odds ? all.filter(c => (odds[c.join("-")] || 0) >= 30) : [];
}
function ticketSets(r, post) {
  // 重複買い目排除: 中穴→穴→1残りの順に、既出の組み合わせを除く
  const seen = new Set();
  const dedupe = list => list.filter(c => { const k = c.join("-"); if (seen.has(k)) return false; seen.add(k); return true; });
  const chu = dedupe(narrowChu(r, post));
  const ana = dedupe(narrowAna(r, post));
  const with1 = dedupe(narrowAnaWith1(r, post));
  return {chu, ana, with1, unique: chu.length + ana.length + with1.length};
}
function anaNote(r, post) {
  return r.odds?.combos ? "30倍以上だけ表示" : "オッズ取得後に30倍以上だけ表示";
}
function minsToDeadline(r) {
  if (!DATA || DATA.date !== new Date().toLocaleDateString("sv-SE", {timeZone: "Asia/Tokyo"})) return "";
  const now = new Date(new Date().toLocaleString("en-US", {timeZone: "Asia/Tokyo"}));
  const [hh, mm] = String(r.deadline || "").split(":").map(Number);
  if (isNaN(hh)) return "";
  const diff = hh * 60 + mm - (now.getHours() * 60 + now.getMinutes());
  if (diff < 0) return "（締切済み）";
  if (diff === 0) return "（まもなく締切）";
  return `（あと${diff}分）`;
}


function resultHtml(r, post) {
  if (!r.result) return "";
  const combo = r.result.combo.join("-");
  const hit = list => list.some(t => t.join("-") === combo);
  const chuT = post && r.tickets_chu_post ? r.tickets_chu_post : r.tickets_chu;
  const anaT = post && r.tickets_ana_post ? r.tickets_ana_post : r.tickets_ana;
  const marks = [];
  const ts = ticketSets(r, post);
  if (hit(ts.chu)) marks.push("中穴🎯");
  if (hit(ts.ana)) marks.push("穴🎯");
  if (hit(ts.with1)) marks.push("穴1残り🎯");
  return `<div class="result-line">結果 <b>${combo}</b> 払戻 ${r.result.payout3.toLocaleString()}円` +
    (marks.length ? ` <span class="hit-mark">${marks.join("・")}</span>` : ` <span style="color:#e05252;font-weight:700">不的中</span>`) + `</div>`;
}

function oddsHtml(r) {
  const o = r.odds;
  if (!o) return "";
  const setHtml = (label, set) => {
    if (!set) return "";
    const cls = set.ev_per_100yen >= 130 ? "ev-good" : set.ev_per_100yen >= 30 ? "ev-mid" : "ev-low";
    const rows = set.tickets.map(t => `<tr>
      <td>${t.combo.join("-")}</td>
      <td>${t.odds ? t.odds.toFixed(1) : "—"}</td>
      <td>${t.payout_yen ? t.payout_yen.toLocaleString() + "円" : "—"}</td>
      <td>${t.model_prob_pct.toFixed(1)}%</td>
      <td class="${t.myomi >= 130 ? "ev-good" : ""}">${t.myomi ?? "—"}</td></tr>`).join("");
    return `<div class="odds-set">
      <b>${label}</b> 妙味 <span class="ev-badge ${cls}">${set.ev_per_100yen}/100</span>
      <span class="verdict">${esc(set.verdict)}</span>
      <span class="muted">モデル的中率合計 ${set.model_prob_sum_pct}%</span>
      <details class="odds-detail"><summary>買い目別オッズ・想定払戻・妙味</summary>
      <table class="odds-table"><tr><th>買い目</th><th>オッズ</th><th>想定払戻</th><th>モデル確率</th><th>妙味</th></tr>${rows}</table>
      </details></div>`;
  };
  return `<div class="odds">
    <div class="odds-head">オッズ連携（3連単・公式${o.updated_text ? " " + esc(o.updated_text) + "更新" : ""}）</div>
    ${setHtml("中穴買い目", o.chu)}
    ${setHtml("穴買い目", o.ana)}
    <div class="odds-note">妙味＝モデル確率×オッズ×100（100が損益分岐）。モデル確率は過去検証で較正確認済み、妙味の有効性は未検証です。</div>
  </div>`;
}
function headReason(r, f, post) {
  const b = r.boats.find(x => x.frame === f);
  const bits = [`${f}号艇${esc(b.name)}`, `強さ${Math.round(strengthOf(b, post))}/100`,
    `モーター${b.motor_2rate.toFixed(0)}%`];
  if (post && b.post?.exhibit_rank) bits.push(`展示${b.post.exhibit_rank}位`);
  if (post && b.post?.nobi !== undefined) bits.push(`伸び${Math.round(b.post.nobi)}/100`);
  return `<div class="muted" style="font-size:11px">頭の根拠: ${bits.join("・")}</div>`;
}
function tiltNote(r) {
  const up = r.boats.filter(b => b.frame >= 3 && b.post?.tilt !== undefined && b.post.tilt > -0.5);
  return up.length ? ` <span class="muted">チルト上げ: ${up.map(b => b.frame + "号艇" + b.post.tilt).join("・")}</span>` : "";
}
function rankBadge(r) {
  const e = eff(r); const v = Math.max(e.chu, e.ana);
  const [label, color] = v >= 70 ? ["指数S", "#d4af37"] : v >= 65 ? ["指数A", "#e05252"] :
    v >= 60 ? ["指数B", "#3ecf6e"] : v >= 55 ? ["指数C", "#5aa9e6"] : ["指数低", "#8a94a6"];
  return `<span style="background:${color};color:#0a1120;font-weight:800;border-radius:999px;padding:2px 10px;font-size:12px">${label}</span> <span class="muted" style="font-size:11px">検証12,436Rでは指数帯で回収率に差なし（約47%）</span>`;
}
function raceCard(r) {
  const e = eff(r);
  const hot = Math.max(e.chu, e.ana) >= 60;
  const post = r.phase === "post";
  const boats = r.boats.map(b => `<tr>
    <td><span class="frame f${b.frame}">${b.frame}</span> <span class="name">${esc(b.name)}</span></td>
    <td>${b.class}</td><td>${b.nat_win.toFixed(2)}</td>
    <td>${motorBadge(b)}</td>
    <td class="kimarite">${kimariteText(b)}</td>
    <td class="kimarite">${courseText(b)}</td>
    ${post ? `<td>${b.post?.exhibit_time?.toFixed(2) ?? "—"}</td><td>${b.post?.nobi !== undefined ? Math.round(b.post.nobi) + "/100" : "—"}</td>` : ""}
    <td><b>${Math.round(post && b.strength_post !== undefined ? b.strength_post : b.strength)}/100</b></td></tr>`).join("");
  const chuT = post && r.tickets_chu_post ? r.tickets_chu_post : r.tickets_chu;
  const anaT = post && r.tickets_ana_post ? r.tickets_ana_post : r.tickets_ana;
  const ts = ticketSets(r, post);
  const chuN = ts.chu, anaN = ts.ana, with1N = ts.with1;
  return `<article class="card ${hot ? "top" : ""}">
    <div class="card-head">
      <div><span class="venue">${esc(r.venue)} ${r.race_no}R</span>
      <span class="race-name">${esc(r.race_name)} ${r.distance}m</span> ${phaseBadge(r)}</div>
      <div class="deadline">締切 ${r.deadline}${minsToDeadline(r)}${r.deadline_changed ? `<span class="dl-changed">締切変更（当初${r.deadline_original}）</span>` : ""}</div>
    </div>
    ${post && r.indices_delta && Math.max(r.indices_delta.chu, r.indices_delta.ana) >= 5 ? `<div class="jump-badge">展示で指数ジャンプ（中穴${fmtDelta(r.indices_delta.chu)}・穴${fmtDelta(r.indices_delta.ana)}）</div>` : ""}
    ${resultHtml(r, post)}
    <div style="margin:6px 0">${rankBadge(r)} <span style="background:#1a2947;border:1px solid #2a3c5e;border-radius:999px;padding:2px 10px;font-size:12px">展開：${scenario(r, post).head}号艇${scenario(r, post).kind}</span></div>
    
    ${xVoicesHtml(r)}
    <div class="indices">
      ${idxBox("中穴指数", e.chu, post ? r.indices_delta?.chu : undefined)}
      ${idxBox("穴指数", e.ana, post ? r.indices_delta?.ana : undefined)}
      ${idxBox("荒れ度", e.are, post ? r.indices_delta?.are : undefined)}
    </div>
    ${post ? `<div class="pre-line">展示前: 中穴${Math.round(r.indices.chu)}/100・穴${Math.round(r.indices.ana)}/100・荒れ度${Math.round(r.indices.are)}/100</div>` : ""}
    
    <details class="detail"><summary>6艇表</summary><table class="boats"><tr><th>艇・選手</th><th>級</th><th>全国勝率</th><th>モーター</th><th>決まり手（勝ち）</th><th>コース成績</th>${post ? "<th>展示</th><th>伸び推定</th>" : ""}<th>強さ</th></tr>${boats}</table></details>
    ${rankBadge(r)} <div class="pattern-label${post ? " post-label" : ""}">${hot ? `買い目（中穴${chuN.length}点＋穴${anaN.length}点＋1残り${with1N.length}点＝ユニーク${ts.unique}点）` : "見送り推奨（中穴・穴指数とも60未満）"}${post ? "・展示後" : ""}</div>
    <div class="tickets"><b>中穴${chuN.length}点</b>${e.chu < 60 ? ' <span class="muted">中穴指数60未満・参考</span>' : ""}<br>${formationHtml(chuFormation(r, post))}${headReason(r, chuFormation(r, post).heads[0], post)}<div class="muted" style="font-size:11px">${scenarioText(r, post)}</div></div>
    ${ticketViewsHtml(r, "中穴・絞り", chuN, post, r.odds?.chu)}
    <div class="tickets"><b>穴・万舟${anaN.length}点</b>${post ? tiltNote(r) : ""} <span class="muted">${anaNote(r, post)}</span><br>${anaN.map(c=>`<span class="frame f${c[0]}">${c[0]}</span>-<span class="frame f${c[1]}">${c[1]}</span>-<span class="frame f${c[2]}">${c[2]}</span>${r.odds?.combos ? " "+r.odds.combos[c.join("-")]+"倍" : ""}`).join("　") || (r.odds?.combos ? "30倍以上なし" : "オッズ取得前")}${headReason(r, anaFormation(r, post).heads[0], post)}</div>
    <div class="tickets"><b>穴・1残り${with1N.length}点</b> <span class="muted">外頭でも1号艇が残る形</span><br>${with1N.map(c=>`<span class="frame f${c[0]}">${c[0]}</span>-<span class="frame f${c[1]}">${c[1]}</span>-<span class="frame f${c[2]}">${c[2]}</span>${r.odds?.combos ? " "+r.odds.combos[c.join("-")]+"倍" : ""}`).join("　") || (r.odds?.combos ? "30倍以上なし" : "オッズ取得前")}</div>
    ${ticketViewsHtml(r, "穴・万舟絞り", anaN, post, r.odds?.ana)}
    ${oddsHtml(r)}
    <details class="detail"><summary>根拠</summary><ul class="reasons">${r.reasons.map(x => `<li>${esc(x)}</li>`).join("")}
    ${post && r.reasons_post ? r.reasons_post.map(x => `<li>${esc(x)}</li>`).join("") : ""}</ul></details>
    <details class="detail"><summary>6艇詳細（選手特徴・モーター・ボート${post ? "・展示" : ""}）</summary>
      ${r.boats.map(boatDetail).join("")}
    </details>
  </article>`;
}

function deadlineRank(r) {
  // 当日データでは締切前のレースを先に（締切が近い順）、終了分は後ろへ。
  const now = new Date(new Date().toLocaleString("en-US", {timeZone: "Asia/Tokyo"}));
  const today = now.getFullYear() + "-" + String(now.getMonth()+1).padStart(2,"0") + "-" + String(now.getDate()).padStart(2,"0");
  if (!DATA || DATA.date !== today) return 0;
  const cur = String(now.getHours()).padStart(2,"0") + ":" + String(now.getMinutes()).padStart(2,"0");
  return String(r.deadline || "") >= cur ? 0 : 1;
}
function render() {
  if (!DATA) return;
  const venue = $("#venueFilter").value;
  const onlyTop = $("#onlyTop").checked;
  const onlyPost = $("#onlyPost")?.checked;
  let races = DATA.races.filter(r => (sortKey === "result" ? !!r.result : !r.result && deadlineRank(r) === 0) && (!venue || r.venue === venue) &&
    (!onlyTop || Math.max(eff(r).chu, eff(r).ana, eff(r).are) >= 60) &&
    (!onlyPost || r.phase === "post"));
  if (sortKey === "deadline") races.sort((a, b) => deadlineRank(a) - deadlineRank(b) || a.deadline.localeCompare(b.deadline) || a.venue_code - b.venue_code);
  else if (sortKey === "myomi") {
    const ev = r => Math.max(r.odds?.chu?.ev_per_100yen || 0, r.odds?.ana?.ev_per_100yen || 0);
    races.sort((a, b) => deadlineRank(a) - deadlineRank(b) || ev(b) - ev(a));
  }
  else if (sortKey === "result") races.sort((a, b) => b.deadline.localeCompare(a.deadline));
  else races.sort((a, b) => eff(b)[sortKey] - eff(a)[sortKey]);
  const fin = DATA.races.filter(r => r.result);
  let hit = 0, ret = 0, stake = 0;
  for (const r of fin) {
    const ts = ticketSets(r, r.phase === "post");
    stake += ts.unique * 100;
    const combos = [...ts.chu, ...ts.ana, ...ts.with1].map(c => c.join("-"));
    if (combos.includes(r.result.combo.join("-"))) { hit++; ret += r.result.payout3; }
  }
  const roi = stake ? Math.round(ret / stake * 100) : 0;
  const venues = [...new Set(DATA.races.map(r => r.venue))];
  const vhtml = venues.map(v => {
    const rs = DATA.races.filter(r => r.venue === v).sort((a,b)=>a.race_no-b.race_no);
    const fin2 = rs.filter(r => r.result);
    let h2 = 0, ret2 = 0;
    for (const r of fin2) { const post2 = r.phase === "post";
      const ts2 = ticketSets(r, post2); const cs = [...ts2.chu, ...ts2.ana, ...ts2.with1].map(c=>c.join("-"));
      if (cs.includes(r.result.combo.join("-"))) { h2++; ret2 += r.result.payout3; } }
    const roi2 = fin2.length ? Math.round(ret2/(fin2.length*1800)*100) : 0;
    const cells = rs.map(r => `<span style="display:inline-block;width:15%;margin:2px;padding:4px 0;text-align:center;border-radius:8px;font-size:11px;background:${r.result ? "#123524" : "#1a2947"};color:${r.result ? "#3ecf6e" : "#eef2f8"}">${r.race_no}R<br>${r.result ? r.result.combo.join("-") : r.deadline}</span>`).join("");
    return `<div class="card"><b style="font-size:17px">${esc(v)}</b> <span class="muted">本日 的中${h2}/${fin2.length}R 回収率${roi2}%</span><br>${cells}</div>`;
  }).join("");
  $("#count").innerHTML = `${races.length}レース表示中｜本日確定${fin.length}R 的中${hit}R 回収率<span style="color:${roi >= 30 ? "#3ecf6e" : "#e05252"};font-weight:800">${roi}%</span>（重複排除後のユニーク点数・1点100円換算）`;
  if (sortKey === "result") {
    $("#list").innerHTML = races.map(r => {
      const post = r.phase === "post";
      const ts = ticketSets(r, post);
      const cs = [...ts.chu, ...ts.ana, ...ts.with1].map(c=>c.join("-"));
      const hitR = cs.includes(r.result.combo.join("-"));
      const diff = (hitR ? r.result.payout3 : 0) - ts.unique * 100;
      return `<div class="card" style="padding:8px 12px;margin:6px 0;display:flex;justify-content:space-between;align-items:center">
        <span><b>${esc(r.venue)} ${r.race_no}R</b> <span class="muted">${r.deadline}</span><br>
        <b style="font-size:17px">${r.result.combo.join("-")}</b> 払戻 ${r.result.payout3.toLocaleString()}円</span>
        <span style="text-align:right"><b style="color:${hitR ? "#3ecf6e" : "#e05252"}">${hitR ? "的中🎯" : "不的中"}</b><br>
        <span style="color:${diff >= 0 ? "#3ecf6e" : "#e05252"};font-weight:800">${diff >= 0 ? "+" : ""}${diff.toLocaleString()}円</span></span></div>`;
    }).join("") || "<p>確定済みレースはまだありません。</p>";
  } else {
    $("#list").innerHTML = races.map(raceCard).join("") || "<p>条件に合うレースはありません。</p>";
  }
}
fetch("data.json?t=" + Date.now()).then(r => r.json()).then(d => {
  DATA = d;
  const gen = new Date(d.generated_at_jst.replace(" JST", "").replace(" ", "T") + ":00+09:00");
  const ageMin = Math.round((Date.now() - gen.getTime()) / 60000);
  $("#meta").innerHTML = (ageMin > 12
    ? `<span style="color:#ff5a5a;font-weight:800">⚠️ 更新が止まっています（${ageMin}分前・${d.generated_at_jst}生成）。この表示で買わないでください</span>`
    : `${d.date}｜更新 ${d.generated_at_jst}｜展示後${d.post_count || 0}レース`)
    + ((d.cancelled_venues || []).length
      ? `<br><span style="color:#ffb020;font-weight:800">⚠️ 本日中止（順延）：${d.cancelled_venues.map(esc).join("・")}（買い目は表示していません）</span>`
      : "");
  const sel = $("#venueFilter");
  d.venues.forEach(v => { const o = document.createElement("option"); o.value = v; o.textContent = v; sel.appendChild(o); });
  const bt = d.backtest_summary;
  if (bt && bt.chu_all) {
    $("#backtest").innerHTML = `<b>過去検証（展示前指数・${bt.period}・${bt.races}R）</b><br>
      中穴指数上位20%：中穴帯（2,000〜9,990円）${bt.chu_top20.chu_rate}%（${bt.chu_top20.chu_band}/${bt.chu_top20.n}R）／全体 ${bt.chu_all.chu_rate}%（${bt.chu_all.chu_band}/${bt.chu_all.n}R）<br>
      穴指数上位20%：万舟 ${bt.ana_top20.manshu_rate}%（${bt.ana_top20.manshu}/${bt.ana_top20.n}R）／全体 ${bt.ana_all.manshu_rate}%（${bt.ana_all.manshu}/${bt.ana_all.n}R）<br>
      展示後指数は過去の展示データが無いため未検証です。買い目回収率は検証期間・点数条件で変動します。`;
  }
  render();
}).catch(e => { $("#meta").textContent = "データ読み込みに失敗しました: " + e; });

$("#tabs").addEventListener("click", e => {
  if (e.target.tagName !== "BUTTON") return;
  document.querySelectorAll("#tabs button").forEach(b => b.classList.remove("active"));
  e.target.classList.add("active");
  sortKey = e.target.dataset.sort;
  render();
});
$("#venueFilter").addEventListener("change", render);
$("#onlyTop").addEventListener("change", render);
$("#onlyPost")?.addEventListener("change", render);

$("#showAll")?.addEventListener("click", () => {
  $("#venueFilter").value = "";
  $("#onlyTop").checked = false;
  $("#onlyPost").checked = false;
  sortKey = "deadline";
  document.querySelectorAll("#tabs button").forEach(b => b.classList.toggle("active", b.dataset.sort === "deadline"));
  render();
});
