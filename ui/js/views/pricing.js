/* Agent pricing view: configured model rates blended by workload. Agents re-read
   their context every turn, so the cache-read rate can matter more than the
   headline input price. Rates come from the model catalog, never from this file. */

import { $view } from "../dom.js";
import { data } from "../data.js";
import { esc } from "../util.js";

const MIX_KEY = "orch.pricing.mix";
const GENERIC = { input: 0.75, cache: 0, output: 0.25 };
const AGENT = { input: 0.025, cache: 0.97, output: 0.005 };

export function clampMix(saved) {
  const v = saved === null || saved === "" ? 1 : Number(saved);
  return Number.isFinite(v) ? Math.max(0, Math.min(1, v)) : 1;
}

export function weightsFor(mix) {
  const at = k => GENERIC[k] + (AGENT[k] - GENERIC[k]) * mix;
  return { input: at("input"), cache: at("cache"), output: at("output") };
}

/* A model with no cache-read rate is billed at its input rate, as in costs.py. */
export function blendedPrice(m, mix) {
  const w = weightsFor(mix);
  return w.input * m.input_price_per_mtok
    + w.cache * (m.cache_read_price_per_mtok || m.input_price_per_mtok)
    + w.output * m.output_price_per_mtok;
}

export function pricedModels(models) {
  return models.filter(m => m.source === "configured" && !m.executor
    && !m.slug.startsWith("openrouter/")
    && (!m.modalities.length || m.modalities.includes("text"))
    && m.input_price_per_mtok > 0 && m.output_price_per_mtok > 0);
}

/* Without a cache-read rate the blended figure is only an upper bound, so once
   cache reads carry weight those models are listed after the ranked ones. */
export function rankModels(models, mix) {
  const cached = weightsFor(mix).cache > 0;
  return models
    .map(m => ({ m, price: blendedPrice(m, mix), bound: cached && !m.cache_read_price_per_mtok }))
    .sort((a, b) => a.bound - b.bound || a.price - b.price);
}

const usd = v => `$${v.toFixed(v < 0.1 ? 4 : 3)}`;
const pct = v => `${(100 * v).toFixed(1)}%`;

export async function viewPricing() {
  const models = pricedModels((await data.modelsCatalog()).models);
  let saved = null;
  try { saved = localStorage.getItem(MIX_KEY); } catch { /* storage blocked */ }
  const start = clampMix(saved);

  $view.innerHTML = `
    <h1>Agent pricing</h1>
    <p class="page-sub">What each configured model costs per million tokens for your mix of work.
    Agents re-read their context every turn, so a low cache-read rate can beat a low input price.
    This ranks price only: check pass rates in Pairings before choosing a model.</p>
    <div class="panel panel-pad">
      <label class="f"><span>Workload, from general use to agent</span>
        <input type="range" id="px-mix" min="0" max="1" step="0.01" value="${start}" style="width:100%"></label>
      <p class="dim sm" id="px-weights" aria-live="polite"></p>
    </div>
    <div class="panel"><table class="data"><thead><tr>
      <th>Model</th><th class="t-num">Input</th><th class="t-num">Cache read</th>
      <th class="t-num">Output</th><th class="t-num">Blended</th><th class="t-num">Times cheapest</th>
    </tr></thead><tbody id="px-rows"></tbody></table></div>
    <p class="dim sm">USD per million tokens, from the rates in models/*.yaml. Where no cache-read rate is set,
    cached tokens are priced as normal input: that figure is an upper bound, so those models are listed last.</p>`;

  const slider = document.getElementById("px-mix");
  const draw = mix => {
    const w = weightsFor(mix);
    document.getElementById("px-weights").textContent =
      `Input ${pct(w.input)}, cache reads ${pct(w.cache)}, output ${pct(w.output)}`;
    const rows = rankModels(models, mix);
    document.getElementById("px-rows").innerHTML = rows.map(({ m, price, bound }) => `<tr>
      <td>${esc(m.name)}<div class="dim sm">${esc(m.slug)}</div></td>
      <td class="t-num">${usd(m.input_price_per_mtok)}</td>
      <td class="t-num${m.cache_read_price_per_mtok ? "" : " dim"}">${m.cache_read_price_per_mtok ? usd(m.cache_read_price_per_mtok) : "not set"}</td>
      <td class="t-num">${usd(m.output_price_per_mtok)}</td>
      <td class="t-num${bound ? " dim" : ""}">${bound ? "up to " : ""}${usd(price)}</td>
      <td class="t-num${bound ? " dim" : ""}">${bound ? "not ranked" : `${(price / rows[0].price).toFixed(1)}×`}</td>
    </tr>`).join("") || '<tr><td colspan="6" class="dim">No configured model has a price.</td></tr>';
  };
  slider.addEventListener("input", () => {
    const mix = clampMix(slider.value);
    try { localStorage.setItem(MIX_KEY, String(mix)); } catch { /* storage blocked */ }
    draw(mix);
  });
  draw(start);
}
