// Arbitrage Trading: buy in one hub station and sell in another. Two modes (instant/instant and instant/sell order),
// filters, a sortable paginated table and a per-tranche breakdown. All maths happens on the server; fees come from the
// signed-in player's profile or, for visitors, from the two skills they type here (remembered in this browser).
import { Fragment, useEffect, useMemo, useState } from "react";
import { createPortal } from "react-dom";
import {
  arbitrageApi, SkillsRequired, type ArbDetail, type ArbMode, type ArbPage, type ArbRow, type Category,
} from "./api";
import { CapitalPicker, REFERENCE_CAPITAL } from "./CapitalPicker";
import type { MessageKey, TFunction } from "./i18n";
import { useSignedIn } from "./MyFees";

const HUBS = [["jita", "Jita"], ["amarr", "Amarr"], ["dodixie", "Dodixie"], ["rens", "Rens"], ["hek", "Hek"]] as const;
const HUB_NAME: Record<string, string> = Object.fromEntries(HUBS);
const PAGE_SIZE = 50;
const SKILLS_KEY = "arb.skills";
const HASH = "#arbitrage";

type SortKey = "name" | "units" | "avg_buy" | "avg_sell" | "investment" | "taxes" | "net_profit" | "roi" | "volume_m3"
  | "isk_per_m3" | "est_days_to_sell" | "price_vs_avg";
interface Skills { accounting: number; broker_relations: number }

function loadSkills(): Skills | null {
  try {
    const raw = JSON.parse(window.localStorage.getItem(SKILLS_KEY) ?? "null");
    const ok = (n: unknown) => Number.isInteger(n) && (n as number) >= 0 && (n as number) <= 5;
    return raw && ok(raw.accounting) && ok(raw.broker_relations) ? raw : null;
  } catch { return null; }
}

function saveSkills(skills: Skills) {
  try { window.localStorage.setItem(SKILLS_KEY, JSON.stringify(skills)); } catch { /* lasts until the page closes */ }
}

export function ArbitrageButton({ t, locale, categories }: { t: TFunction; locale: string; categories: Category[] }) {
  const [open, setOpen] = useState(() => window.location.hash === HASH);
  useEffect(() => {
    const onHash = () => setOpen(window.location.hash === HASH);
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, []);
  const show = (next: boolean) => {
    setOpen(next);
    // A shareable link (#arbitrage) that does not add history entries.
    window.history.replaceState(null, "", next ? HASH : window.location.pathname + window.location.search);
  };
  return (
    <>
      <button className="account-btn" onClick={() => show(true)}>{t("arb.open")}</button>
      {/* Portal: the navbar's backdrop-filter would otherwise confine the fixed overlay to the navbar's box. */}
      {open && createPortal(<ArbitragePanel t={t} locale={locale} categories={categories} onClose={() => show(false)} />, document.body)}
    </>
  );
}

export function ArbitragePanel({ t, locale, categories, onClose }: {
  t: TFunction; locale: string; categories: Category[]; onClose: () => void;
}) {
  const signedIn = useSignedIn();
  const [skills, setSkills] = useState<Skills | null>(loadSkills);
  const [editingSkills, setEditingSkills] = useState(false);
  const [mode, setMode] = useState<ArbMode>("instant_instant");
  const [from, setFrom] = useState("all");
  const [to, setTo] = useState("all");
  const [capital, setCapital] = useState<number | null>(null);
  const [category, setCategory] = useState("");
  const [minProfit, setMinProfit] = useState("");
  const [minRoi, setMinRoi] = useState("");
  const [query, setQuery] = useState("");
  const [withinCap, setWithinCap] = useState(false);
  const [debounced, setDebounced] = useState({ minProfit: "", minRoi: "", query: "" });
  const [sort, setSort] = useState<SortKey>("net_profit");
  const [order, setOrder] = useState<"asc" | "desc">("desc");
  const [page, setPage] = useState(0);
  const [data, setData] = useState<ArbPage | null>(null);
  // The query string whose answer (or failure) is on screen; while it differs from the current one, a request is running.
  const [settled, setSettled] = useState<{ query: string; failed: boolean } | null>(null);
  const [needSkills, setNeedSkills] = useState(false);
  const [open, setOpenRow] = useState<string | null>(null);
  const [detail, setDetail] = useState<Record<string, ArbDetail | "loading" | "error">>({});

  const isk = useMemo(() => new Intl.NumberFormat(locale, { maximumFractionDigits: 0 }), [locale]);
  const price = useMemo(() => new Intl.NumberFormat(locale, { maximumFractionDigits: 2 }), [locale]);
  const pct = useMemo(() => new Intl.NumberFormat(locale, { style: "percent", maximumFractionDigits: 1 }), [locale]);
  const dec = useMemo(() => new Intl.NumberFormat(locale, { maximumFractionDigits: 2 }), [locale]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") onClose(); };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  useEffect(() => {
    const id = setTimeout(() => { setDebounced({ minProfit, minRoi, query }); setPage(0); }, 350);
    return () => clearTimeout(id);
  }, [minProfit, minRoi, query]);

  const feeParams = useMemo(() => {
    const p = new URLSearchParams();
    if (signedIn) p.set("profile", "mine");
    else if (skills) { p.set("accounting", String(skills.accounting)); p.set("broker_relations", String(skills.broker_relations)); }
    return p;
  }, [signedIn, skills]);

  const params = useMemo(() => {
    const p = new URLSearchParams(feeParams);
    p.set("mode", mode);
    if (from !== "all") p.set("from", from);
    if (to !== "all") p.set("to", to);
    p.set("capital", String(capital ?? REFERENCE_CAPITAL));
    if (category) p.set("category", category);
    const profit = Number(debounced.minProfit.replace(",", ".")) * 1e6;
    if (debounced.minProfit && Number.isFinite(profit)) p.set("min_profit", String(profit));
    const roi = Number(debounced.minRoi.replace(",", ".")) / 100;
    if (debounced.minRoi && Number.isFinite(roi)) p.set("min_roi", String(roi));
    if (debounced.query.trim()) p.set("q", debounced.query.trim());
    if (mode === "instant_order" && withinCap) p.set("within_avg_cap", "true");
    p.set("sort", sort);
    p.set("order", order);
    p.set("limit", String(PAGE_SIZE));
    p.set("offset", String(page * PAGE_SIZE));
    return p;
  }, [feeParams, mode, from, to, capital, category, debounced, withinCap, sort, order, page]);

  const canQuery = signedIn || skills !== null;
  const askSkills = !signedIn && (skills === null || needSkills || editingSkills);

  useEffect(() => {
    if (!canQuery) return;
    let alive = true;
    const query = params.toString();
    arbitrageApi.list(params)
      .then((res) => { if (alive) { setData(res); setNeedSkills(false); setOpenRow(null); setSettled({ query, failed: false }); } })
      .catch((e) => {
        if (!alive) return;
        if (e instanceof SkillsRequired) setNeedSkills(true);
        setSettled({ query, failed: !(e instanceof SkillsRequired) });
      });
    return () => { alive = false; };
  }, [params, canQuery]);
  const loading = canQuery && settled?.query !== params.toString();
  const error = !loading && !!settled?.failed;

  function sortBy(key: SortKey) {
    if (key === sort) setOrder(order === "desc" ? "asc" : "desc");
    else { setSort(key); setOrder(key === "name" || key === "est_days_to_sell" || key === "price_vs_avg" ? "asc" : "desc"); }
    setPage(0);
  }

  function rowKey(r: ArbRow) { return `${r.mode}:${r.from}:${r.to}:${r.type_id}`; }
  // Breakdowns depend on the fees and the capital, so both are part of the cache key.
  const detailKey = (r: ArbRow) => `${rowKey(r)}|${feeParams}|${capital ?? REFERENCE_CAPITAL}`;

  function toggle(r: ArbRow) {
    const key = rowKey(r);
    if (open === key) { setOpenRow(null); return; }
    setOpenRow(key);
    const dk = detailKey(r);
    if (detail[dk] && detail[dk] !== "error") return;
    setDetail((d) => ({ ...d, [dk]: "loading" }));
    const p = new URLSearchParams(feeParams);
    p.set("mode", r.mode); p.set("from", r.from); p.set("to", r.to); p.set("capital", String(capital ?? REFERENCE_CAPITAL));
    arbitrageApi.detail(r.type_id, p)
      .then((res) => setDetail((d) => ({ ...d, [dk]: res })))
      .catch(() => setDetail((d) => ({ ...d, [dk]: "error" })));
  }

  const orderMode = mode === "instant_order";
  const pages = data ? Math.max(1, Math.ceil(data.total / PAGE_SIZE)) : 1;
  const header = (key: SortKey, label: MessageKey, className = "num") => (
    <th className={className} aria-sort={sort === key ? (order === "asc" ? "ascending" : "descending") : "none"}>
      <button className="arb-sort" onClick={() => sortBy(key)}>
        {t(label)}{sort === key ? (order === "asc" ? " ▲" : " ▼") : ""}
      </button>
    </th>
  );
  const columns = orderMode ? 13 : 11;

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="modal arb-modal" role="dialog" aria-modal="true" aria-labelledby="arb-title" onClick={(e) => e.stopPropagation()}>
        <div className="arb-head">
          <h2 id="arb-title">{t("arb.title")}</h2>
          <button className="btn-secondary" onClick={onClose}>{t("arb.close")}</button>
        </div>
        <p>{t("arb.intro")}</p>

        <nav className="tabs" aria-label={t("arb.modeLabel")}>
          {(["instant_instant", "instant_order"] as ArbMode[]).map((m) => (
            <button key={m} className={m === mode ? "tab active" : "tab"} aria-pressed={m === mode}
              onClick={() => {
                setMode(m); setPage(0);
                if (m === "instant_instant" && (sort === "est_days_to_sell" || sort === "price_vs_avg")) setSort("net_profit");
              }}>
              {t(m === "instant_instant" ? "arb.modeInstant" : "arb.modeOrder")}
            </button>
          ))}
        </nav>
        <p className="muted arb-mode-help">{t(orderMode ? "arb.modeOrderHelp" : "arb.modeInstantHelp")}</p>

        {signedIn ? (
          <p className="arb-fees">{t("arb.feesMine")}{data && <> · {feeText(data, to, t, pct)}</>}</p>
        ) : skills && !askSkills ? (
          <p className="arb-fees">
            {t("arb.skillsShown", { acc: skills.accounting, br: skills.broker_relations })}
            {data && <> · {feeText(data, to, t, pct)}</>}{" "}
            <button className="capital-reset" onClick={() => setEditingSkills(true)}>{t("arb.skillsEdit")}</button>
          </p>
        ) : (
          <SkillsForm t={t} initial={skills} onSave={(s) => { saveSkills(s); setSkills(s); setEditingSkills(false); setNeedSkills(false); setPage(0); }} />
        )}

        <div className="arb-filters">
          <label>{t("arb.from")}
            <select value={from} onChange={(e) => { const v = e.target.value; setFrom(v); if (v !== "all" && v === to) setTo("all"); setPage(0); }}>
              <option value="all">{t("arb.allStations")}</option>
              {HUBS.map(([id, name]) => <option key={id} value={id}>{name}</option>)}
            </select>
          </label>
          <label>{t("arb.to")}
            <select value={to} onChange={(e) => { setTo(e.target.value); setPage(0); }}>
              <option value="all">{t("arb.allStations")}</option>
              {HUBS.map(([id, name]) => <option key={id} value={id} disabled={id === from}>{name}</option>)}
            </select>
          </label>
          <label>{t("arb.category")}
            <select value={category} onChange={(e) => { setCategory(e.target.value); setPage(0); }}>
              <option value="">{t("arb.allCategories")}</option>
              {categories.map((c) => <option key={c.category_id} value={c.category_id}>{c.category_name}</option>)}
            </select>
          </label>
          <label>{t("arb.minProfit")}
            <input type="number" min={0} step="any" inputMode="decimal" value={minProfit} onChange={(e) => setMinProfit(e.target.value)} placeholder="0" />
          </label>
          <label>{t("arb.minRoi")}
            <input type="number" step="any" inputMode="decimal" value={minRoi} onChange={(e) => setMinRoi(e.target.value)} placeholder="0" />
          </label>
          <label className="arb-search">{t("arb.search")}
            <input type="search" value={query} maxLength={100} onChange={(e) => setQuery(e.target.value)} placeholder={t("arb.searchPlaceholder")} />
          </label>
        </div>
        {orderMode && (
          <label className="arb-check" title={t("arb.avgCapHelp", { k: dec.format(data?.max_price_vs_avg ?? 1.5) })}>
            <input type="checkbox" checked={withinCap} onChange={(e) => { setWithinCap(e.target.checked); setPage(0); }} />
            {t("arb.withinCap", { k: dec.format(data?.max_price_vs_avg ?? 1.5) })}
          </label>
        )}
        <CapitalPicker value={capital} onChange={(c) => { setCapital(c); setPage(0); }} t={t} locale={locale} whole />
        <p className="muted arb-note">{t("arb.noShipping")}</p>

        {!canQuery || (needSkills && !signedIn) ? null : error ? (
          <p className="arb-error" role="alert">{t("arb.error")}</p>
        ) : (
          <div className="arb-table-wrap" aria-busy={loading}>
            <table className="arb-table">
              <thead>
                <tr>
                  {header("name", "arb.col.item", "")}
                  <th>{t("arb.col.route")}</th>
                  {header("units", "arb.col.units")}
                  {header("avg_buy", "arb.col.avgBuy")}
                  {header("avg_sell", orderMode ? "arb.col.target" : "arb.col.avgSell")}
                  {header("investment", "arb.col.investment")}
                  {header("taxes", "arb.col.taxes")}
                  {header("net_profit", "arb.col.profit")}
                  {header("roi", "arb.col.roi")}
                  {header("volume_m3", "arb.col.m3")}
                  {header("isk_per_m3", "arb.col.iskM3")}
                  {orderMode && header("est_days_to_sell", "arb.col.days")}
                  {orderMode && header("price_vs_avg", "arb.col.vsAvg")}
                </tr>
              </thead>
              <tbody>
                {data?.items.map((r) => {
                  const key = rowKey(r);
                  const d = detail[detailKey(r)];
                  return (
                    <Fragment key={key}>
                      <tr className={open === key ? "arb-row open" : "arb-row"} onClick={() => toggle(r)}
                        tabIndex={0} aria-expanded={open === key}
                        onKeyDown={(e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); toggle(r); } }}>
                        <td className="arb-item"><span aria-hidden="true">{open === key ? "▾" : "▸"}</span> {r.name}
                          {r.category_name && <small>{r.category_name}</small>}</td>
                        <td className="arb-route">{HUB_NAME[r.from]} → {HUB_NAME[r.to]}</td>
                        <td className="num">{isk.format(r.units)}</td>
                        <td className="num">{price.format(r.avg_buy)}</td>
                        <td className="num">{price.format(r.avg_sell)}</td>
                        <td className="num">{isk.format(r.investment)}</td>
                        <td className="num">{isk.format(r.taxes)}</td>
                        <td className="num pos">{isk.format(r.net_profit)}</td>
                        <td className="num pos">{pct.format(r.roi)}</td>
                        <td className="num">{r.volume_m3 != null ? dec.format(r.volume_m3) : "—"}</td>
                        <td className="num">{r.isk_per_m3 != null ? isk.format(r.isk_per_m3) : "—"}</td>
                        {orderMode && <td className="num">{r.est_days_to_sell != null ? dec.format(r.est_days_to_sell) : "—"}</td>}
                        {orderMode && (
                          <td className={r.above_avg_cap ? "num arb-warn" : "num"}
                            title={r.dest_avg_price_7d != null
                              ? t("arb.vsAvgTitle", { avg: price.format(r.dest_avg_price_7d) })
                              : t("arb.noHistory")}>
                            {r.price_vs_avg != null ? `${r.above_avg_cap ? "⚠ " : ""}${dec.format(r.price_vs_avg)}×` : "—"}
                          </td>
                        )}
                      </tr>
                      {open === key && (
                        <tr className="arb-detail">
                          <td colSpan={columns}>
                            {d === "loading" || d === undefined ? <p className="muted">{t("arb.loading")}</p>
                              : d === "error" ? <p className="arb-error">{t("arb.detailError")}</p>
                              : (
                                <table className="arb-tranches">
                                  <thead>
                                    <tr>
                                      <th className="num">{t("arb.tr.units")}</th>
                                      <th className="num">{t("arb.tr.buy")}</th>
                                      <th className="num">{t(orderMode ? "arb.tr.target" : "arb.tr.sell")}</th>
                                      <th className="num">{t("arb.tr.investment")}</th>
                                      <th className="num">{t("arb.tr.taxes")}</th>
                                      <th className="num">{t("arb.tr.profit")}</th>
                                    </tr>
                                  </thead>
                                  <tbody>
                                    {d.tranches.map((tr, i) => (
                                      <tr key={i}>
                                        <td className="num">{isk.format(tr.units)}</td>
                                        <td className="num">{price.format(tr.buy_price)}</td>
                                        <td className="num">{price.format(tr.sell_price)}</td>
                                        <td className="num">{isk.format(tr.investment)}</td>
                                        <td className="num">{isk.format(tr.taxes)}</td>
                                        <td className="num pos">{isk.format(tr.profit)}</td>
                                      </tr>
                                    ))}
                                  </tbody>
                                </table>
                              )}
                          </td>
                        </tr>
                      )}
                    </Fragment>
                  );
                })}
                {data && data.items.length === 0 && !loading && (
                  <tr><td colSpan={columns} className="muted arb-empty">{t("arb.empty")}</td></tr>
                )}
              </tbody>
            </table>
            {loading && !data && <p className="muted">{t("arb.loading")}</p>}
          </div>
        )}

        {data && data.total > 0 && (
          <div className="pagination">
            <button className="btn-secondary" disabled={page === 0} onClick={() => setPage(page - 1)}>{t("arb.prev")}</button>
            <span>{t("arb.page", { page: page + 1, pages, total: isk.format(data.total) })}</span>
            <button className="btn-secondary" disabled={page + 1 >= pages} onClick={() => setPage(page + 1)}>{t("arb.next")}</button>
          </div>
        )}
        {data?.computed_at && (
          <p className="muted arb-note">{t("arb.computedAt", { time: new Date(data.computed_at).toLocaleString(locale) })}</p>
        )}
      </div>
    </div>
  );
}

function feeText(data: ArbPage, to: string, t: TFunction, pct: Intl.NumberFormat): string {
  const brokers = Object.values(data.fees.broker_fee);
  const broker = to !== "all" ? data.fees.broker_fee[to]
    : Math.min(...brokers) === Math.max(...brokers) ? brokers[0] : null;
  return t("arb.feesUsed", {
    tax: pct.format(data.fees.sales_tax),
    broker: broker != null ? pct.format(broker) : `${pct.format(Math.min(...brokers))}–${pct.format(Math.max(...brokers))}`,
  });
}

function SkillsForm({ t, initial, onSave }: { t: TFunction; initial: Skills | null; onSave: (s: Skills) => void }) {
  const [acc, setAcc] = useState(initial?.accounting ?? 0);
  const [br, setBr] = useState(initial?.broker_relations ?? 0);
  const levels = [0, 1, 2, 3, 4, 5];
  return (
    <form className="arb-skills" onSubmit={(e) => { e.preventDefault(); onSave({ accounting: acc, broker_relations: br }); }}>
      <strong>{t("arb.skillsTitle")}</strong>
      <p className="muted">{t("arb.skillsIntro")}</p>
      <div className="arb-filters">
        <label>{t("arb.accounting")}
          <select value={acc} onChange={(e) => setAcc(Number(e.target.value))}>
            {levels.map((n) => <option key={n} value={n}>{n}</option>)}
          </select>
        </label>
        <label>{t("arb.brokerRelations")}
          <select value={br} onChange={(e) => setBr(Number(e.target.value))}>
            {levels.map((n) => <option key={n} value={n}>{n}</option>)}
          </select>
        </label>
        <button className="btn-primary" type="submit">{t("arb.skillsSave")}</button>
      </div>
    </form>
  );
}
