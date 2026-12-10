import { useEffect, useState } from "react";
import {
  api, type AppSetting, type Category, type CharacterOrder, type CharacterOrderClosed,
  type CharacterOrderFill, type Eligibility, type ItemDetail, type ItemFilters, type ItemStatus, type Market, type TrendLabel, type Opportunity,
  type Schedule, type Status, type Summary,
} from "./api";
import { DONATE_URL } from "./config";
import {
  LANGS, isLang, langPath, pageFromPath, pagePath, translateReason, translateRecommendation,
  translateSettingCategory, translateSettingLabel, translateSpread, type MessageKey, type TFunction,
} from "./i18n";
import { useI18n } from "./i18n/useI18n";
import { BEST_COUNT, BEST_MIN_ROI, BestNow, FaqSection, Hero, HowItWorks, MarketsSection, SiteFooter, Stats, SupportBand } from "./Landing";
import { AccountMenu } from "./AccountMenu";
import { SimulatorButton } from "./SimulatorPanel";
import { ArbitragePage } from "./ArbitragePage";
import { CapitalPicker, MAX_CAPITAL, MIN_CAPITAL, snapCapital } from "./CapitalPicker";
import { MyFeesSwitch, readUseMyFees, storeUseMyFees, useSignedIn, useWalletCapital, type FeeProfileInfo } from "./MyFees";
import { UnitRecommendationBox } from "./UnitRecommendationBox";
import { ScoreChip, ScorePanel } from "./ScorePanel";
import { isModifiedClick, itemLinkRel, itemPagePath } from "./itemLinks";
import "./App.css";

// Remembers that this browser belongs to the signed-in owner, so the public landing (hero,
// stats...) is not drawn for a moment on every load before the session check answers.
const OWNER_HINT_KEY = "owner";
// The page this document is (the URL path decides it once; moving between pages is a full navigation).
const PAGE = pageFromPath(window.location.pathname);
// The arbitrage view used to open as a panel from `#arbitrage`: links shared in that form go to its page.
if (PAGE === "home" && window.location.hash === "#arbitrage") {
  const lang = window.location.pathname.split("/").filter(Boolean)[0];
  window.location.replace(`${isLang(lang) ? langPath(lang) : "/"}arbitrage/`);
}

function readOwnerHint(): boolean {
  try {
    return window.localStorage.getItem(OWNER_HINT_KEY) === "1";
  } catch {
    return false;
  }
}

function writeOwnerHint(isOwner: boolean) {
  try {
    if (isOwner) window.localStorage.setItem(OWNER_HINT_KEY, "1");
    else window.localStorage.removeItem(OWNER_HINT_KEY);
  } catch {
    // Storage can be blocked; the landing is then just drawn until the session check answers.
  }
}

// The market (trade hub) being explored: ?market=amarr in the URL, then the last choice, then Jita.
const MARKET_KEY = "market";
const DEFAULT_MARKET = "jita";

function readInitialMarket(): string {
  try {
    const fromUrl = new URLSearchParams(window.location.search).get(MARKET_KEY);
    if (fromUrl && /^[a-z0-9-]{1,32}$/.test(fromUrl)) return fromUrl;
    return window.localStorage.getItem(MARKET_KEY) || DEFAULT_MARKET;
  } catch {
    return DEFAULT_MARKET;
  }
}

// The visitor's own capital (ISK) for the score; absent = the server's reference capital.
const CAPITAL_KEY = "capital";

function readInitialCapital(): number | null {
  try {
    const stored = Number(window.localStorage.getItem(CAPITAL_KEY));
    return Number.isFinite(stored) && stored >= MIN_CAPITAL && stored <= MAX_CAPITAL ? stored : null;
  } catch {
    return null;
  }
}

type SortField = "best_buy" | "best_sell" | "roi" | "score" | "avg_daily_order_count_7d" | "price_trend";

// Price columns read best low-to-high; the rest, high-to-low.
const DEFAULT_ORDER: Record<SortField, "asc" | "desc"> = {
  best_buy: "asc", best_sell: "asc", roi: "desc", score: "desc", avg_daily_order_count_7d: "desc", price_trend: "desc",
};

// The backend stores closed-order states in Spanish; these are the known values.
const CLOSED_STATES = ["completada", "expirada", "cancelada", "cerrada"];

const STATUS_TABS: Status[] = ["POTENCIAL", "POTENCIAL_SIN_ORDENES", "EN_OBSERVACION", "DESCARTADO"];
/** "ALL" lists every item of the selected station, whatever its classification. */
type Tab = Status | "ALL";
const TAB_KEYS: Tab[] = [...STATUS_TABS, "ALL"];

const PAGE_SIZE = 50;
const TRACKED_REGION_ID = 10000002; // The Forge / Jita

const SORT_VALUES = [
  "volumen_diario_real", "roi", "score", "spread_bruto", "best_buy", "best_sell",
  "avg_daily_order_count_7d", "price_trend", "name",
];

const ELIGIBILITIES: Eligibility[] = ["RECOMMENDED", "ELIGIBLE", "NO_ELIGIBLE"];

const TREND_LABELS: TrendLabel[] = ["up", "down", "flat", "lowliq", "nodata"];

interface FilterForm {
  q: string;
  categoryId: string;
  minRoi: string;
  maxRoi: string;
  minSpread: string;
  maxSpread: string;
  minBuy: string;
  maxBuy: string;
  minSell: string;
  maxSell: string;
  minVolume: string;
  maxVolume: string;
  trend: string;
  minScore: string;
  eligibility: string;
}

const EMPTY_FILTERS: FilterForm = {
  q: "", categoryId: "", minRoi: "", maxRoi: "", minSpread: "", maxSpread: "",
  minBuy: "", maxBuy: "", minSell: "", maxSell: "", minVolume: "", maxVolume: "", trend: "",
  minScore: "", eligibility: "",
};

function formatCountdown(target: string | null, now: Date, t: TFunction): string {
  if (!target) return t("schedule.none");
  const diffMs = new Date(target).getTime() - now.getTime();
  if (diffMs <= 0) return t("schedule.running");
  const totalSeconds = Math.floor(diffMs / 1000);
  const h = Math.floor(totalSeconds / 3600);
  const m = Math.floor((totalSeconds % 3600) / 60);
  const s = totalSeconds % 60;
  const parts: string[] = [];
  if (h > 0) parts.push(`${h}h`);
  if (h > 0 || m > 0) parts.push(`${m}m`);
  parts.push(`${s}s`);
  return parts.join(" ");
}

function toFilters(form: FilterForm): Partial<ItemFilters> {
  const num = (s: string) => (s.trim() === "" ? undefined : Number(s));
  return {
    q: form.q.trim() || undefined,
    categoryId: num(form.categoryId),
    minRoi: num(form.minRoi) != null ? num(form.minRoi)! / 100 : undefined,
    maxRoi: num(form.maxRoi) != null ? num(form.maxRoi)! / 100 : undefined,
    minSpread: num(form.minSpread) != null ? num(form.minSpread)! / 100 : undefined,
    maxSpread: num(form.maxSpread) != null ? num(form.maxSpread)! / 100 : undefined,
    minBuy: num(form.minBuy),
    maxBuy: num(form.maxBuy),
    minSell: num(form.minSell),
    maxSell: num(form.maxSell),
    minVolume: num(form.minVolume),
    maxVolume: num(form.maxVolume),
    trend: (form.trend || undefined) as TrendLabel | undefined,
    minScore: num(form.minScore),
    eligibility: (form.eligibility || undefined) as Eligibility | undefined,
  };
}

export default function App() {
  const { t, lang, setLang, locale } = useI18n();

  const formatIsk = (value: number | null | undefined) => {
    if (value == null) return "—";
    // maximumFractionDigits: 2 porque el ISK no tiene más precisión que eso — cubre
    // sin redondear a cero los precios chicos (ítems de pocas ISK con decimales
    // significativos), sin agregar ".00" de más en los enteros (no hay minimum).
    // useGrouping "always": Spanish (es-ES) otherwise leaves 4-digit numbers ungrouped
    // ("2830") while 5-digit ones get a separator ("12.080"), which reads as two formats.
    return new Intl.NumberFormat(locale, { maximumFractionDigits: 2, useGrouping: "always" }).format(value);
  };
  // Un precio 0 significa que ese lado del libro no tiene órdenes (el motor lo deja DESCARTADO sin ROI).
  const priced = (item: { best_buy: number; best_sell: number }) => item.best_buy > 0 && item.best_sell > 0;
  const formatIskValue = (value: number | null | undefined) =>
    value == null ? "—" : `${formatIsk(value)} ISK`;
  // Percentages and per-day counts follow the language too (they used a fixed "." decimal).
  const formatPct = (value: number) =>
    new Intl.NumberFormat(locale, { style: "percent", minimumFractionDigits: 1, maximumFractionDigits: 1 }).format(value);
  // Price trend: arrow + % when the reading is reliable, a dash otherwise (low liquidity / no data).
  const trendText = (item: ItemStatus) => {
    if (item.price_trend == null || item.price_trend_label === "lowliq" || item.price_trend_label === "nodata") return "—";
    const arrow = item.price_trend_label === "up" ? "▲" : item.price_trend_label === "down" ? "▼" : "→";
    const sign = item.price_trend > 0 ? "+" : "";
    return `${arrow} ${sign}${new Intl.NumberFormat(locale, { minimumFractionDigits: 1, maximumFractionDigits: 1 }).format(item.price_trend * 100)}%`;
  };
  const trendClass = (item: ItemStatus) =>
    item.price_trend_label === "up" ? "positive" : item.price_trend_label === "down" ? "negative" : "muted-num";
  const formatTrades = (value: number) =>
    new Intl.NumberFormat(locale, { minimumFractionDigits: 1, maximumFractionDigits: 1, useGrouping: "always" }).format(value);

  const [markets, setMarkets] = useState<Market[]>([]);
  const [market, setMarket] = useState<string>(readInitialMarket);
  const [summary, setSummary] = useState<Summary | null>(null);
  const [categories, setCategories] = useState<Category[]>([]);
  const [tab, setTab] = useState<Tab>("POTENCIAL");
  const [filterForm, setFilterForm] = useState<FilterForm>(EMPTY_FILTERS);
  const [appliedFilters, setAppliedFilters] = useState<Partial<ItemFilters>>({});
  const [capital, setCapital] = useState<number | null>(readInitialCapital);
  const signedIn = useSignedIn();
  // With an account the capital is the wallet balance (no selector); without one, what the visitor chose (or the reference).
  const walletCapital = useWalletCapital(signedIn);
  const effectiveCapital: number | null = signedIn
    ? (walletCapital != null ? snapCapital(Math.min(MAX_CAPITAL, Math.max(MIN_CAPITAL, walletCapital))) : null)
    : capital;
  const [useMyFees, setUseMyFees] = useState<boolean>(readUseMyFees);
  const [feeInfo, setFeeInfo] = useState<FeeProfileInfo | null>(null);
  // The player's own fees apply only with a session; a stored choice without one is ignored (and never sent).
  const profile = signedIn && useMyFees ? ("mine" as const) : undefined;
  const [showFilters, setShowFilters] = useState(false);
  const [sortField, setSortField] = useState("volumen_diario_real");
  const [sortOrder, setSortOrder] = useState<"asc" | "desc">("desc");
  const [page, setPage] = useState(0);
  const [items, setItems] = useState<ItemStatus[]>([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [selected, setSelected] = useState<ItemDetail | null>(null);
  const [openWindowMsg, setOpenWindowMsg] = useState<string | null>(null);
  // "thanks" es la página de agradecimiento: PayPal redirige a `/?gracias=1` al terminar
  // una donación (se configura como return URL del botón Donar, ver OPERATIONS.md).
  const [view, setView] = useState<"screener" | "orders" | "settings" | "thanks">(() => {
    const params = new URLSearchParams(window.location.search);
    if (params.has("gracias") || params.has("thanks")) return "thanks";
    // The owner's view buttons on the Arbitrage page link back here with ?view=.
    const asked = params.get("view");
    return asked === "orders" || asked === "settings" ? asked : "screener";
  });
  // From another page (Arbitrage) the owner's view buttons go back to the home page and open that view.
  const openView = (next: "screener" | "orders" | "settings") => {
    if (PAGE === "home") setView(next);
    else window.location.assign(`${langPath(lang)}${next === "screener" ? "" : `?view=${next}`}`);
  };
  const [characterOrders, setCharacterOrders] = useState<CharacterOrder[]>([]);
  const [closedOrders, setClosedOrders] = useState<CharacterOrderClosed[]>([]);
  const [orderFills, setOrderFills] = useState<CharacterOrderFill[]>([]);
  const [schedule, setSchedule] = useState<Schedule | null>(null);
  const [ordersLoading, setOrdersLoading] = useState(false);
  const [ordersRefreshing, setOrdersRefreshing] = useState(false);
  const [orderSearch, setOrderSearch] = useState("");
  const [orderRegion, setOrderRegion] = useState<"all" | "tracked" | "other">("all");
  const [orderUndercutOnly, setOrderUndercutOnly] = useState(false);
  const [orderSort, setOrderSort] = useState<"name" | "price" | "value">("name");
  const [orderSortDir, setOrderSortDir] = useState<"asc" | "desc">("asc");
  const [showOrderFilters, setShowOrderFilters] = useState(false);
  const [settings, setSettings] = useState<AppSetting[]>([]);
  const [settingsForm, setSettingsForm] = useState<Record<string, string>>({});
  const [settingsLoading, setSettingsLoading] = useState(false);
  const [settingsSaving, setSettingsSaving] = useState(false);
  const [settingsResetting, setSettingsResetting] = useState(false);
  const [settingsMsg, setSettingsMsg] = useState<string | null>(null);
  // Fail-closed: sin sesión confirmada de Cloudflare Access hasta que el probe
  // responda (T14) — ver el useEffect de authPing más abajo.
  const [authenticated, setAuthenticated] = useState(false);
  const [wallet, setWallet] = useState<number | null>(null);
  const [recommendation, setRecommendation] = useState<Opportunity | null>(null);
  const [bestItems, setBestItems] = useState<ItemStatus[]>([]);
  const [ownerHint, setOwnerHint] = useState(readOwnerHint);

  const [now, setNow] = useState(new Date());

  useEffect(() => {
    api.markets().then((list) => {
      setMarkets(list);
      // A stale ?market= or saved choice (disabled or unknown market) falls back to the first one.
      if (list.length > 0 && !list.some((m) => m.market_id === market)) setMarket(list[0].market_id);
    }).catch(() => {});
    // eslint-disable-next-line
  }, []);

  useEffect(() => {
    api.categories(market).then(setCategories).catch(() => {});
    if (PAGE !== "home") return; // the Arbitrage page needs only the category list
    api.summary(market).then(setSummary).catch((e) => setError(String(e)));
    // "Best right now": the most-traded items (trades/day, 7d) with ROI above BEST_MIN_ROI. The API
    // cannot filter by ROI, so a wide page sorted by trades is filtered here.
    api
      .items({ market, status: "POTENCIAL", sort: "avg_daily_order_count_7d", order: "desc", limit: 200 })
      .then((res) => setBestItems(
        res.items.filter((i) => i.roi > BEST_MIN_ROI).slice(0, BEST_COUNT),
      ))
      .catch(() => {});
  }, [market]);

  useEffect(() => {
    // Keep the choice in the URL (shareable) and in this browser; Jita, the default, leaves the URL clean.
    if (PAGE !== "home") return;
    try {
      const params = new URLSearchParams(window.location.search);
      if (market === DEFAULT_MARKET) params.delete(MARKET_KEY);
      else params.set(MARKET_KEY, market);
      const rest = params.toString();
      // The hash is kept (#screener, #how-it-works...).
      window.history.replaceState(null, "", window.location.pathname + (rest ? `?${rest}` : "") + window.location.hash);
      window.localStorage.setItem(MARKET_KEY, market);
    } catch {
      // Storage or history can be blocked; the choice then lasts only for this visit.
    }
  }, [market]);

  useEffect(() => {
    const id = setInterval(() => setNow(new Date()), 1000);
    return () => clearInterval(id);
  }, []);

  useEffect(() => {
    // Un visitante sin sesión no necesita repetir el chequeo: iniciar sesión pasa por
    // /api/private/login, que recarga la página y vuelve a probar. Así cada visitante anónimo
    // genera una sola petición (que Cloudflare Access redirige) en vez de una por minuto.
    let hasSession = false;
    const checkAuth = () =>
      api
        .authPing()
        .then(() => { hasSession = true; setAuthenticated(true); setOwnerHint(true); writeOwnerHint(true); })
        .catch(() => { hasSession = false; setAuthenticated(false); setOwnerHint(false); writeOwnerHint(false); });
    checkAuth();
    // Con sesión, se repite (solo con la pestaña visible) para notar una sesión de Access vencida
    // sin necesidad de recargar.
    const id = setInterval(() => {
      if (hasSession && document.visibilityState === "visible") checkAuth();
    }, 60_000);
    return () => clearInterval(id);
  }, []);

  useEffect(() => {
    // Si se pierde la sesión estando en una vista privada, volver al Screener.
    if (!authenticated && view !== "screener" && view !== "thanks") setView("screener");
  }, [authenticated, view]);

  useEffect(() => {
    // Al salir de la página de agradecimiento, sacar `?gracias=1` de la URL para que
    // recargar no la vuelva a mostrar (se conserva `?lang=`).
    const params = new URLSearchParams(window.location.search);
    if (view !== "thanks" && (params.has("gracias") || params.has("thanks"))) {
      params.delete("gracias");
      params.delete("thanks");
      const rest = params.toString();
      window.history.replaceState(null, "", window.location.pathname + (rest ? `?${rest}` : ""));
    }
  }, [view]);

  useEffect(() => {
    if (!authenticated) { setWallet(null); return; }
    api.wallet().then((w) => setWallet(w.wallet_balance)).catch(() => setWallet(null));
  }, [authenticated]);

  useEffect(() => {
    if (!authenticated || view !== "orders") return;
    setOrdersLoading(true);
    setError(null);
    Promise.all([api.characterOrders(), api.characterOrdersClosed(), api.characterOrderFills()])
      .then(([active, closed, fills]) => {
        setCharacterOrders(active);
        setClosedOrders(closed);
        setOrderFills(fills);
      })
      .catch((e) => setError(String(e)))
      .finally(() => setOrdersLoading(false));
  }, [authenticated, view]);

  useEffect(() => {
    // Vive en la cabecera fija, visible en cualquier vista — no solo en Mis Órdenes.
    const loadSchedule = () => api.schedule().then(setSchedule).catch(() => {});
    loadSchedule();
    // Los timers de abajo cuentan regresivamente sobre este valor con el reloj `now`,
    // pero el disparo real (Windows) puede adelantarse por su cuenta — se repregunta
    // cada minuto para que no se quede mostrando "en curso…" indefinidamente.
    const id = setInterval(loadSchedule, 60_000);
    return () => clearInterval(id);
  }, []);

  function loadSettings() {
    setSettingsLoading(true);
    setSettingsMsg(null);
    return api
      .settings()
      .then((rows) => {
        setSettings(rows);
        setSettingsForm(Object.fromEntries(rows.map((s) => [s.key, String(s.value)])));
      })
      .catch((e) => setSettingsMsg(String(e)))
      .finally(() => setSettingsLoading(false));
  }

  useEffect(() => {
    if (!authenticated || view !== "settings") return;
    loadSettings();
  }, [authenticated, view]);

  function saveSettings() {
    const changed = settings.filter((s) => {
      const formValue = Number(settingsForm[s.key]);
      return !Number.isNaN(formValue) && formValue !== s.value;
    });
    const invalid = settings.some((s) => Number.isNaN(Number(settingsForm[s.key])) || Number(settingsForm[s.key]) < 0);
    if (invalid) {
      setSettingsMsg(t("settings.invalid"));
      return;
    }
    if (changed.length === 0) {
      setSettingsMsg(t("settings.noChanges"));
      return;
    }

    setSettingsSaving(true);
    setSettingsMsg(null);
    Promise.all(changed.map((s) => api.updateSetting(s.key, Number(settingsForm[s.key]))))
      .then(() => {
        setSettingsMsg(t(changed.length === 1 ? "settings.savedOne" : "settings.savedMany", { n: changed.length }));
        return loadSettings();
      })
      .catch((e) => setSettingsMsg(String(e)))
      .finally(() => setSettingsSaving(false));
  }

  function resetSettings() {
    setSettingsResetting(true);
    setSettingsMsg(null);
    api
      .resetSettings()
      .then((rows) => {
        setSettings(rows);
        setSettingsForm(Object.fromEntries(rows.map((s) => [s.key, String(s.value)])));
        setSettingsMsg(t("settings.resetDone"));
      })
      .catch((e) => setSettingsMsg(String(e)))
      .finally(() => setSettingsResetting(false));
  }

  const settingsByCategory = settings.reduce<Record<string, AppSetting[]>>((acc, s) => {
    (acc[s.category] ??= []).push(s);
    return acc;
  }, {});

  function refreshOrders() {
    setOrdersRefreshing(true);
    setError(null);
    api
      .refreshCharacterOrders()
      .then((active) => {
        setCharacterOrders(active);
        return api.characterOrdersClosed();
      })
      .then((closed) => {
        setClosedOrders(closed);
        return api.characterOrderFills();
      })
      .then(setOrderFills)
      .then(() => Promise.all([api.summary(market), api.wallet()]))
      .then(([s, w]) => {
        setSummary(s);
        setWallet(w.wallet_balance);
      })
      .catch((e) => setError(String(e)))
      .finally(() => setOrdersRefreshing(false));
  }

  useEffect(() => {
    if (PAGE !== "home") return;
    setLoading(true);
    setError(null);
    api
      .items({
        market, status: tab === "ALL" ? undefined : tab, ...appliedFilters, sort: sortField, order: sortOrder,
        limit: PAGE_SIZE, offset: page * PAGE_SIZE, capital: effectiveCapital ?? undefined, profile,
      })
      .then((res) => {
        setItems(res.items);
        setTotal(res.total);
        setFeeInfo(res.profile ?? null);
      })
      .catch((e) => setError(String(e)))
      .finally(() => setLoading(false));
  }, [market, tab, appliedFilters, sortField, sortOrder, page, effectiveCapital, profile]);

  // Name search: applied on its own 300 ms after the last keystroke (one request per pause, not per letter).
  useEffect(() => {
    const q = filterForm.q.trim();
    if ((appliedFilters.q ?? "") === q) return;
    const id = setTimeout(() => {
      setAppliedFilters((prev) => {
        const next = { ...prev };
        if (q) next.q = q;
        else delete next.q;
        return next;
      });
      setPage(0);
    }, 300);
    return () => clearTimeout(id);
  }, [filterForm.q, appliedFilters.q]);

  function switchMarket(next: string) {
    if (next === market) return;
    setMarket(next);
    setSelected(null);
    setRecommendation(null);
    // Categories differ between markets: drop that filter, keep the rest (name, ranges, sort).
    setFilterForm((form) => ({ ...form, categoryId: "" }));
    setAppliedFilters((prev) => {
      const rest = { ...prev };
      delete rest.categoryId;
      return rest;
    });
    setPage(0);
  }

  function changeCapital(next: number | null) {
    setCapital(next);
    setPage(0);
    try {
      if (next == null) window.localStorage.removeItem(CAPITAL_KEY);
      else window.localStorage.setItem(CAPITAL_KEY, String(next));
    } catch {
      // Storage can be blocked: the choice then lasts until the page is closed.
    }
  }

  function openItem(typeId: number) {
    setOpenWindowMsg(null);
    setRecommendation(null);
    api.itemDetail(typeId, market, effectiveCapital ?? undefined, profile).then(setSelected).catch((e) => setError(String(e)));
    if (authenticated && effectiveCapital == null) {
      api.itemRecommendation(typeId, market).then(setRecommendation).catch(() => setRecommendation(null));
    }
  }

  function openInClient(typeId: number) {
    setOpenWindowMsg(t("common.opening"));
    api
      .openInClient(typeId)
      .then((res) => setOpenWindowMsg(res.detail))
      .catch((e) => setOpenWindowMsg(String(e)));
  }

  function applyFilters() {
    setAppliedFilters(toFilters(filterForm));
    setPage(0);
  }

  function clearFilters() {
    setFilterForm(EMPTY_FILTERS);
    setAppliedFilters({});
    setPage(0);
  }

  // The quick filters above the table apply on their own, without the "Apply" button.
  function applyForm(next: FilterForm) {
    setFilterForm(next);
    setAppliedFilters(toFilters(next));
    setPage(0);
  }

  // Column headers sort: a second click on the same column flips the direction.
  function sortBy(field: SortField) {
    if (sortField === field) {
      setSortOrder((o) => (o === "asc" ? "desc" : "asc"));
    } else {
      setSortField(field);
      setSortOrder(DEFAULT_ORDER[field]);
    }
    setPage(0);
  }

  function renderSortHeader(field: SortField, label: string, className = "col-num") {
    const active = sortField === field;
    return (
      <button
        className={`${className} col-sort${active ? " is-active" : ""}`}
        onClick={() => sortBy(field)}
        aria-label={`${t("common.sortBy")}: ${label}`}
      >
        {label}{active ? (sortOrder === "asc" ? " ↑" : " ↓") : ""}
      </button>
    );
  }

  // The marketing sections (hero, stats...) are for visitors; the signed-in owner goes
  // straight to the table.
  const showLanding = !authenticated && !ownerHint;

  const undercutCount = characterOrders.filter((o) => o.is_undercut).length;
  const totalPages = Math.max(1, Math.ceil(total / PAGE_SIZE));
  const orderFiltersActive = orderSearch.trim() !== "" || orderRegion !== "all" || orderUndercutOnly;

  function clearOrderFilters() {
    setOrderSearch("");
    setOrderRegion("all");
    setOrderUndercutOnly(false);
    setOrderSort("name");
    setOrderSortDir("asc");
  }

  function filterAndSortOrders(orders: CharacterOrder[]): CharacterOrder[] {
    const q = orderSearch.trim().toLowerCase();
    const filtered = orders.filter((o) => {
      if (q && !o.name.toLowerCase().includes(q)) return false;
      if (orderRegion === "tracked" && o.region_id !== TRACKED_REGION_ID) return false;
      if (orderRegion === "other" && o.region_id === TRACKED_REGION_ID) return false;
      if (orderUndercutOnly && !o.is_undercut) return false;
      return true;
    });
    const dir = orderSortDir === "asc" ? 1 : -1;
    return [...filtered].sort((a, b) => {
      if (orderSort === "name") return a.name.localeCompare(b.name) * dir;
      if (orderSort === "price") return (a.price - b.price) * dir;
      return (a.price * a.volume_remain - b.price * b.volume_remain) * dir;
    });
  }

  const filteredOrders = filterAndSortOrders(characterOrders);
  const buyOrders = filteredOrders.filter((o) => o.is_buy_order);
  const sellOrders = filteredOrders.filter((o) => !o.is_buy_order);
  const filteredClosedOrders = orderSearch.trim()
    ? closedOrders.filter((o) => o.name.toLowerCase().includes(orderSearch.trim().toLowerCase()))
    : closedOrders;
  const filteredFills = orderSearch.trim()
    ? orderFills.filter((f) => f.name.toLowerCase().includes(orderSearch.trim().toLowerCase()))
    : orderFills;
  type HistoryEvent =
    | { kind: "closed"; ts: string; data: CharacterOrderClosed }
    | { kind: "fill"; ts: string; data: CharacterOrderFill };
  const historyEvents: HistoryEvent[] = [
    ...filteredClosedOrders.map((o): HistoryEvent => ({ kind: "closed", ts: o.closed_at, data: o })),
    ...filteredFills.map((f): HistoryEvent => ({ kind: "fill", ts: f.filled_at, data: f })),
  ].sort((a, b) => b.ts.localeCompare(a.ts));
  const orderValue = (orders: CharacterOrder[]) =>
    orders.reduce((sum, o) => sum + o.price * o.volume_remain, 0);

  function renderOrderRow(o: CharacterOrder) {
    return (
      <div key={o.order_id} className={o.is_undercut ? "order-card undercut" : "order-card"}>
        <div className="order-card-top">
          <span className="row-name">{o.name}</span>
          <button
            className="row-action"
            title={t("common.openInClient")}
            onClick={() => openInClient(o.type_id)}
          >
            ↗
          </button>
        </div>
        <div className="order-card-prices">
          <span className={o.is_undercut ? "order-price negative" : "order-price"}>{formatIskValue(o.price)}</span>
          <span className={o.is_undercut ? "order-mkt negative" : "order-mkt positive"}>
            {o.is_undercut
              ? t("orders.ahead", { n: o.orders_ahead, gap: formatIskValue(o.price_gap) })
              : t("orders.first")}
          </span>
        </div>
        <span className="row-sub">
          {o.is_undercut && t("orders.undercutFlag")}
          {o.region_id !== TRACKED_REGION_ID && t("orders.outsideForge")}
          {formatIsk(o.volume_remain)}/{formatIsk(o.volume_total)} {t("common.units")}
        </span>
      </div>
    );
  }

  return (
    <div className={authenticated ? "app" : "app is-public"}>
      <div className="bg-blob blob-a" />
      <div className="bg-blob blob-b" />

      <nav className="navbar">
        <div className="navbar-inner">
          <div className="navbar-brand">
            <span className="live-dot" />
            <span className="navbar-title">EveMarket</span>
          </div>
          {authenticated ? (
            <div className="navbar-meta">
              <span>{t("nav.wallet")} <b>{wallet != null ? formatIskValue(wallet) : t("nav.notAuthorized")}</b></span>
              <span>EVE {now.toISOString().slice(11, 19)} · {t("nav.local")} {now.toLocaleTimeString(locale)}</span>
              <span>{t("nav.market")}: <b>{formatCountdown(schedule?.market_next_run ?? null, now, t)}</b></span>
              <span>{t("nav.positions")}: <b>{formatCountdown(schedule?.positions_next_run ?? null, now, t)}</b></span>
            </div>
          ) : (
            // Visitors get the page links instead of the engine clocks, which only mean
            // something to the owner (the next-refresh time is in the stats cards).
            <div className="public-nav">
              <a className="public-nav-link" href={PAGE === "home" ? "#screener" : `${langPath(lang)}#screener`}>{t("nav.screener")}</a>
              <a className="public-nav-link" href={PAGE === "home" ? "#how-it-works" : `${langPath(lang)}#how-it-works`}>{t("nav.howItWorks")}</a>
              <a className="public-nav-link" href="/items">{t("nav.allItems")}</a>
            </div>
          )}
          <div className={authenticated ? "navbar-links" : "navbar-links is-public"}>
            <SimulatorButton t={t} />
            <a
              className={PAGE === "arbitrage" ? "account-btn active" : "account-btn"}
              href={pagePath(lang, "arbitrage")}
              aria-current={PAGE === "arbitrage" ? "page" : undefined}
            >
              {t("arb.open")}
            </a>
            <AccountMenu t={t} />
            <label className="lang-picker">
              <svg className="lang-icon" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="9" /><path d="M3 12h18M12 3c3 3.2 3 14.8 0 18M12 3c-3 3.2-3 14.8 0 18" /></svg>
              <select
                className="lang-select"
                aria-label={t("nav.language")}
                value={lang}
                onChange={(e) => { if (isLang(e.target.value)) setLang(e.target.value); }}
              >
                {LANGS.map((l) => (
                  <option key={l.code} value={l.code}>{l.label}</option>
                ))}
              </select>
              <svg className="lang-chevron" width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="M6 9l6 6 6-6" /></svg>
            </label>
            {authenticated && (
              <button
                className={PAGE === "home" && view === "screener" ? "navbar-link active" : "navbar-link"}
                onClick={() => openView("screener")}
              >
                {t("nav.screener")}
              </button>
            )}
            {authenticated && (
              <button
                className={PAGE === "home" && view === "orders" ? "navbar-link active" : "navbar-link"}
                onClick={() => openView("orders")}
              >
                {t("nav.orders")}
                {undercutCount > 0 && <span className="badge badge-warning">{undercutCount}</span>}
              </button>
            )}
            {authenticated && (
              <button
                className={PAGE === "home" && view === "settings" ? "navbar-link active" : "navbar-link"}
                onClick={() => openView("settings")}
              >
                {t("nav.settings")}
              </button>
            )}
            {DONATE_URL && (
              <a
                className={authenticated ? "navbar-link navbar-donate" : "btn-donate-nav"}
                href={DONATE_URL}
                target="_blank"
                rel="noopener noreferrer"
              >
                {t("nav.donate")}
              </a>
            )}
          </div>
        </div>
      </nav>

      {PAGE === "arbitrage" ? (
        <ArbitragePage t={t} locale={locale} categories={categories} />
      ) : view === "thanks" ? (
        <div className="glass-panel thanks-panel">
          <div className="thanks-heart">♥</div>
          <h2>{t("thanks.title")}</h2>
          <p>{t("thanks.body")}</p>
          <button className="btn-primary" onClick={() => setView("screener")}>
            {t("thanks.back")}
          </button>
        </div>
      ) : view === "orders" ? (
        <>
          {error && <p className="error">{authenticated ? error : t("common.loadError")}</p>}
          {ordersLoading && <p className="muted">{t("common.loading")}</p>}

          <div className="section-title-row">
            <h3 className="section-title">{t("orders.active", { n: characterOrders.length })}</h3>
            <button className="btn-refresh" onClick={refreshOrders} disabled={ordersRefreshing}>
              {ordersRefreshing ? t("orders.refreshing") : t("orders.refresh")}
            </button>
          </div>

          <button className="filters-toggle glass-panel" onClick={() => setShowOrderFilters((s) => !s)}>
            {showOrderFilters ? t("filters.hide") : t("filters.show")}
            {orderFiltersActive && <span className="badge">{t("filters.active")}</span>}
          </button>

          {showOrderFilters && (
            <div className="glass-panel filters-panel">
              <label>
                {t("orders.searchByName")}
                <input
                  type="text"
                  placeholder={t("orders.searchPlaceholder")}
                  value={orderSearch}
                  onChange={(e) => setOrderSearch(e.target.value)}
                />
              </label>

              <div className="sort-row">
                <label>
                  {t("common.sortBy")}
                  <select value={orderSort} onChange={(e) => setOrderSort(e.target.value as "name" | "price" | "value")}>
                    <option value="name">{t("orders.sortName")}</option>
                    <option value="price">{t("orders.sortPrice")}</option>
                    <option value="value">{t("orders.sortValue")}</option>
                  </select>
                </label>
                <div className="sort-order-toggle">
                  <button
                    className={orderSortDir === "asc" ? "btn-toggle active" : "btn-toggle"}
                    onClick={() => setOrderSortDir("asc")}
                  >
                    {t("common.ascending")}
                  </button>
                  <button
                    className={orderSortDir === "desc" ? "btn-toggle active" : "btn-toggle"}
                    onClick={() => setOrderSortDir("desc")}
                  >
                    {t("common.descending")}
                  </button>
                </div>
              </div>

              <label>
                {t("orders.region")}
                <select value={orderRegion} onChange={(e) => setOrderRegion(e.target.value as "all" | "tracked" | "other")}>
                  <option value="all">{t("orders.regionAll")}</option>
                  <option value="tracked">{t("orders.regionTracked")}</option>
                  <option value="other">{t("orders.regionOther")}</option>
                </select>
              </label>

              <label className="checkbox-label">
                <input
                  type="checkbox"
                  checked={orderUndercutOnly}
                  onChange={(e) => setOrderUndercutOnly(e.target.checked)}
                />
                {t("orders.undercutOnly")}
              </label>

              <div className="filter-actions">
                <button className="btn-secondary" onClick={clearOrderFilters}>{t("common.clear")}</button>
              </div>
            </div>
          )}

          <div className="order-groups">
            <div className="order-group">
              <div className="section-title-row">
                <h4 className="section-subtitle">{t("orders.buy", { n: buyOrders.length })}</h4>
                <span className="section-value">{formatIskValue(orderValue(buyOrders))}</span>
              </div>
              <div className="glass-panel data-panel">
                {buyOrders.map(renderOrderRow)}
                {!ordersLoading && buyOrders.length === 0 && (
                  <p className="muted panel-empty">
                    {orderFiltersActive ? t("filters.noResults") : t("orders.noBuy")}
                  </p>
                )}
              </div>
            </div>

            <div className="order-group">
              <div className="section-title-row">
                <h4 className="section-subtitle">{t("orders.sell", { n: sellOrders.length })}</h4>
                <span className="section-value">{formatIskValue(orderValue(sellOrders))}</span>
              </div>
              <div className="glass-panel data-panel">
                {sellOrders.map(renderOrderRow)}
                {!ordersLoading && sellOrders.length === 0 && (
                  <p className="muted panel-empty">
                    {orderFiltersActive ? t("filters.noResults") : t("orders.noSell")}
                  </p>
                )}
              </div>
            </div>
          </div>

          {!ordersLoading && characterOrders.length === 0 && (
            <p className="muted panel-empty">{t("orders.noneOrNotAuthorized")}</p>
          )}
          {openWindowMsg && <p className="muted">{openWindowMsg}</p>}

          <h3 className="section-title">{t("orders.history")}</h3>
          <div className="glass-panel data-panel">
            <div className="data-row data-header">
              <span className="col-item">{t("orders.colItem")}</span>
              <span className="col-num">{t("orders.colPrice")}</span>
              <span className="col-num">{t("orders.colStatus")}</span>
              <span className="col-action-spacer" />
            </div>
            {historyEvents.map((e) =>
              e.kind === "closed" ? (
                <div key={`closed-${e.data.order_id}-${e.data.closed_at}`} className="data-row">
                  <span className="col-item">
                    <span className="row-name">{e.data.name}</span>
                    <span className="row-sub">
                      {e.data.is_buy_order ? t("orders.kindBuy") : t("orders.kindSell")} · {e.data.closed_at.slice(0, 16).replace("T", " ")}
                    </span>
                  </span>
                  <span className="col-num">{formatIskValue(e.data.price)}</span>
                  <span className="col-num muted-num">
                    {CLOSED_STATES.includes(e.data.final_state)
                      ? t(`closed.${e.data.final_state}` as MessageKey)
                      : e.data.final_state}
                  </span>
                  <button
                    className="row-action"
                    title={t("common.openInClient")}
                    onClick={() => openInClient(e.data.type_id)}
                  >
                    ↗
                  </button>
                </div>
              ) : (
                <div key={`fill-${e.data.id}`} className="data-row">
                  <span className="col-item">
                    <span className="row-name">{e.data.name}</span>
                    <span className="row-sub">
                      {e.data.is_buy_order ? t("orders.kindPartialBuy") : t("orders.kindPartialSell")} ·{" "}
                      {e.data.filled_at.slice(0, 16).replace("T", " ")}
                    </span>
                  </span>
                  <span className="col-num">{formatIskValue(e.data.price)}</span>
                  <span className="col-num muted-num">{formatIsk(e.data.filled_units)} {t("common.units")}</span>
                  <button
                    className="row-action"
                    title={t("common.openInClient")}
                    onClick={() => openInClient(e.data.type_id)}
                  >
                    ↗
                  </button>
                </div>
              ),
            )}
            {!ordersLoading && historyEvents.length === 0 && (
              <p className="muted panel-empty">
                {orderSearch.trim() ? t("filters.noResults") : t("orders.historyEmpty")}
              </p>
            )}
          </div>
        </>
      ) : view === "settings" ? (
        <>
          <h3 className="section-title">{t("settings.title")}</h3>
          <p className="muted">{t("settings.intro")}</p>

          {settingsLoading && <p className="muted">{t("common.loading")}</p>}

          {Object.entries(settingsByCategory).map(([category, rows]) => (
            <div key={category}>
              <h4 className="section-subtitle-standalone">{translateSettingCategory(t, category)}</h4>
              <div className="glass-panel filters-panel">
                {rows.map((s) => (
                  <label key={s.key}>
                    {translateSettingLabel(t, s.key, s.label)}
                    <input
                      type="number"
                      min={0}
                      step="any"
                      value={settingsForm[s.key] ?? ""}
                      onChange={(e) => setSettingsForm({ ...settingsForm, [s.key]: e.target.value })}
                    />
                    <span className="field-hint">{s.description}</span>
                  </label>
                ))}
              </div>
            </div>
          ))}

          {settings.length > 0 && (
            <div className="glass-panel filters-panel">
              <div className="filter-actions">
                <button className="btn-primary" onClick={saveSettings} disabled={settingsSaving}>
                  {settingsSaving ? t("settings.saving") : t("settings.save")}
                </button>
                <button className="btn-secondary" onClick={resetSettings} disabled={settingsResetting}>
                  {settingsResetting ? t("settings.resetting") : t("settings.reset")}
                </button>
              </div>
              {settingsMsg && <p className="muted">{settingsMsg}</p>}
            </div>
          )}
        </>
      ) : (
      <>
      {showLanding && (
        <>
          <Hero t={t} />
          <Stats
            t={t}
            opportunities={summary ? formatIsk(summary.counts.POTENCIAL ?? 0) : "—"}
            analyzed={summary ? formatIsk(summary.total) : "—"}
            nextRefresh={formatCountdown(schedule?.market_next_run ?? null, now, t)}
          />
          <BestNow
            t={t}
            items={bestItems}
            formatPrice={formatIsk}
            formatRoi={formatPct}
            formatCount={formatTrades}
            onOpen={openItem}
          />
        </>
      )}
      <section id="screener" className="screener-section">
      {showLanding && <h2 className="section-heading">{t("screener.title")}</h2>}
      {markets.length > 1 && (
        <div className="market-switch" role="group" aria-label={t("market.label")}>
          <span className="market-switch-label">{t("market.label")}</span>
          {markets.map((m) => (
            <button
              key={m.market_id}
              className={m.market_id === market ? "tab active" : "tab"}
              aria-pressed={m.market_id === market}
              onClick={() => switchMarket(m.market_id)}
            >
              {m.name}
            </button>
          ))}
        </div>
      )}
      {!signedIn && <CapitalPicker value={capital} onChange={changeCapital} t={t} locale={locale} />}
      {signedIn && effectiveCapital != null && (
        <p className="myfees-info">
          {t("capital.fromWallet", { n: new Intl.NumberFormat(locale, { maximumFractionDigits: 1 }).format(effectiveCapital / 1e6) })}
        </p>
      )}
      {signedIn && (
        <MyFeesSwitch on={useMyFees} info={feeInfo} t={t}
          onChange={(next) => { setUseMyFees(next); storeUseMyFees(next); setPage(0); }} />
      )}
      <nav className="tabs">
        {TAB_KEYS.map((key) => (
          <button
            key={key}
            className={key === tab ? "tab active" : "tab"}
            onClick={() => { setTab(key); setPage(0); }}
          >
            {t(`tab.${key}` as MessageKey)}
            {summary && (
              <span className="badge">
                {key === "ALL"
                  ? STATUS_TABS.reduce((sum, s) => sum + (summary.counts[s] ?? 0), 0)
                  : summary.counts[key] ?? 0}
              </span>
            )}
          </button>
        ))}
      </nav>

      <div className="filter-bar">
        <input
          className="filter-quick filter-search"
          type="search"
          maxLength={100}
          autoComplete="off"
          placeholder={t("filters.searchName")}
          aria-label={t("filters.searchName")}
          value={filterForm.q}
          onChange={(e) => setFilterForm({ ...filterForm, q: e.target.value })}
        />
        <select
          className="filter-quick"
          aria-label={t("filters.category")}
          value={filterForm.categoryId}
          onChange={(e) => applyForm({ ...filterForm, categoryId: e.target.value })}
        >
          <option value="">{t("filters.category")}: {t("common.all")}</option>
          {categories.map((c) => (
            <option key={c.category_id} value={c.category_id}>{c.category_name}</option>
          ))}
        </select>
        <input
          className="filter-quick"
          type="number"
          inputMode="decimal"
          placeholder={t("filters.minRoiShort")}
          aria-label={t("filters.minRoiShort")}
          value={filterForm.minRoi}
          onChange={(e) => setFilterForm({ ...filterForm, minRoi: e.target.value })}
          onBlur={applyFilters}
          onKeyDown={(e) => { if (e.key === "Enter") applyFilters(); }}
        />
        <input
          className="filter-quick"
          type="number"
          inputMode="decimal"
          placeholder={t("filters.minVolumeShort")}
          aria-label={t("filters.minVolumeShort")}
          value={filterForm.minVolume}
          onChange={(e) => setFilterForm({ ...filterForm, minVolume: e.target.value })}
          onBlur={applyFilters}
          onKeyDown={(e) => { if (e.key === "Enter") applyFilters(); }}
        />
        <button className="filters-more" onClick={() => setShowFilters((s) => !s)}>
          {showFilters ? t("filters.hide") : t("filters.show")}
          {Object.keys(appliedFilters).length > 0 && <span className="badge">{t("filters.active")}</span>}
        </button>
      </div>

      {showFilters && (
        <div className="glass-panel filters-panel">
          <div className="sort-row">
            <label>
              {t("common.sortBy")}
              <select value={sortField} onChange={(e) => { setSortField(e.target.value); setPage(0); }}>
                {SORT_VALUES.map((value) => (
                  <option key={value} value={value}>{t(`sort.${value}` as MessageKey)}</option>
                ))}
              </select>
            </label>
            <div className="sort-order-toggle">
              <button
                className={sortOrder === "desc" ? "btn-toggle active" : "btn-toggle"}
                onClick={() => { setSortOrder("desc"); setPage(0); }}
              >
                {t("common.descending")}
              </button>
              <button
                className={sortOrder === "asc" ? "btn-toggle active" : "btn-toggle"}
                onClick={() => { setSortOrder("asc"); setPage(0); }}
              >
                {t("common.ascending")}
              </button>
            </div>
          </div>

          <label>
            {t("filters.category")}
            <select
              value={filterForm.categoryId}
              onChange={(e) => setFilterForm({ ...filterForm, categoryId: e.target.value })}
            >
              <option value="">{t("common.all")}</option>
              {categories.map((c) => (
                <option key={c.category_id} value={c.category_id}>{c.category_name}</option>
              ))}
            </select>
          </label>

          <label>
            {t("filters.trend")}
            <select
              value={filterForm.trend}
              onChange={(e) => setFilterForm({ ...filterForm, trend: e.target.value })}
            >
              <option value="">{t("common.all")}</option>
              {TREND_LABELS.map((label) => (
                <option key={label} value={label}>{t(`trend.${label}` as MessageKey)}</option>
              ))}
            </select>
          </label>

          <label>
            {t("filters.minScore")}
            <input type="number" min={0} max={100} placeholder="0-100" value={filterForm.minScore}
              onChange={(e) => setFilterForm({ ...filterForm, minScore: e.target.value })} />
          </label>

          <label>
            {t("filters.eligibility")}
            <select
              value={filterForm.eligibility}
              onChange={(e) => setFilterForm({ ...filterForm, eligibility: e.target.value })}
            >
              <option value="">{t("common.all")}</option>
              {ELIGIBILITIES.map((value) => (
                <option key={value} value={value}>{t(`elig.${value}` as MessageKey)}</option>
              ))}
            </select>
          </label>

          <div className="filter-range">
            <span>{t("filters.roi")}</span>
            <input type="number" placeholder={t("common.min")} value={filterForm.minRoi}
              onChange={(e) => setFilterForm({ ...filterForm, minRoi: e.target.value })} />
            <input type="number" placeholder={t("common.max")} value={filterForm.maxRoi}
              onChange={(e) => setFilterForm({ ...filterForm, maxRoi: e.target.value })} />
          </div>

          <div className="filter-range">
            <span>{t("filters.spread")}</span>
            <input type="number" placeholder={t("common.min")} value={filterForm.minSpread}
              onChange={(e) => setFilterForm({ ...filterForm, minSpread: e.target.value })} />
            <input type="number" placeholder={t("common.max")} value={filterForm.maxSpread}
              onChange={(e) => setFilterForm({ ...filterForm, maxSpread: e.target.value })} />
          </div>

          <div className="filter-range">
            <span>{t("filters.buyPrice")}</span>
            <input type="number" placeholder={t("common.min")} value={filterForm.minBuy}
              onChange={(e) => setFilterForm({ ...filterForm, minBuy: e.target.value })} />
            <input type="number" placeholder={t("common.max")} value={filterForm.maxBuy}
              onChange={(e) => setFilterForm({ ...filterForm, maxBuy: e.target.value })} />
          </div>

          <div className="filter-range">
            <span>{t("filters.sellPrice")}</span>
            <input type="number" placeholder={t("common.min")} value={filterForm.minSell}
              onChange={(e) => setFilterForm({ ...filterForm, minSell: e.target.value })} />
            <input type="number" placeholder={t("common.max")} value={filterForm.maxSell}
              onChange={(e) => setFilterForm({ ...filterForm, maxSell: e.target.value })} />
          </div>

          <div className="filter-range">
            <span>{t("filters.dailyVolume")}</span>
            <input type="number" placeholder={t("common.min")} value={filterForm.minVolume}
              onChange={(e) => setFilterForm({ ...filterForm, minVolume: e.target.value })} />
            <input type="number" placeholder={t("common.max")} value={filterForm.maxVolume}
              onChange={(e) => setFilterForm({ ...filterForm, maxVolume: e.target.value })} />
          </div>

          <div className="filter-actions">
            <button className="btn-primary" onClick={applyFilters}>{t("common.apply")}</button>
            <button className="btn-secondary" onClick={clearFilters}>{t("common.clear")}</button>
          </div>
        </div>
      )}

      {error && <p className="error">{authenticated ? error : t("common.loadError")}</p>}
      {loading && <p className="muted">{t("common.loading")}</p>}

      <p className="table-note">{t("screener.pricesInIsk")}</p>
      <div className="glass-panel data-panel">
        <div className="data-row data-header">
          <span className="col-item">{t("screener.colItem")}</span>
          {renderSortHeader("best_buy", t("screener.colBuy"))}
          {renderSortHeader("best_sell", t("screener.colSell"))}
          <span className="col-num col-extra">{t("screener.colSpread")}</span>
          {renderSortHeader("roi", t("screener.colRoi"))}
          {renderSortHeader("score", t("score.col"), "col-num col-extra col-score")}
          {renderSortHeader("avg_daily_order_count_7d", t("screener.colOps"), "col-num col-extra")}
          {renderSortHeader("price_trend", t("screener.colTrend"), "col-num col-extra")}
        </div>
        {items.map((item) => (
          <div key={item.type_id} className="data-row clickable" onClick={() => openItem(item.type_id)}>
            <span className="col-item">
              <a
                className="row-name row-link"
                href={itemPagePath(item.type_id, item.name)}
                rel={itemLinkRel(item.status, item.avg_daily_order_count_7d)}
                onClick={(e) => {
                  // Plain click: the row opens the in-app detail. Modified click: the browser opens the page.
                  if (isModifiedClick(e)) e.stopPropagation();
                  else e.preventDefault();
                }}
              >
                {item.name}
              </a>
              {tab === "ALL" && (
                <span className={`status-chip status-${item.status}`}>{t(`tab.${item.status}` as MessageKey)}</span>
              )}
              <span className="row-sub">
                {item.category_name ?? "—"} · {translateSpread(t, item.evaluacion_spread)}
              </span>
              <span className="row-sub row-sub-ops">
                {item.score != null && <><ScoreChip score={item.score} scoreClass={item.score_class} t={t} />{" "}</>}
                {t("screener.tradesPerDay", { n: formatTrades(item.avg_daily_order_count_7d) })}
                {item.price_trend != null && ` · ${trendText(item)}`}
              </span>
            </span>
            <span className="col-num">{formatIsk(item.best_buy || null)}</span>
            <span className="col-num">{formatIsk(item.best_sell || null)}</span>
            <span className="col-num col-extra">{formatIsk(priced(item) ? item.best_sell - item.best_buy : null)}</span>
            <span className={item.roi >= 0 ? "col-num positive" : "col-num negative"}>{priced(item) ? formatPct(item.roi) : "—"}</span>
            <span className="col-num col-extra col-score">
              <ScoreChip score={item.score} scoreClass={item.score_class} t={t} />
            </span>
            <span className="col-num col-extra">{formatTrades(item.avg_daily_order_count_7d)}</span>
            <span className={`col-num col-extra ${trendClass(item)}`} title={t(`trend.${item.price_trend_label}` as MessageKey)}>
              {trendText(item)}
            </span>
          </div>
        ))}
        {!loading && !error && items.length === 0 && <p className="muted panel-empty">{t("screener.empty")}</p>}
      </div>

      {total > 0 && (
        <div className="glass-panel pagination">
          <button disabled={page === 0} onClick={() => setPage((p) => p - 1)}>{t("screener.prev")}</button>
          <span>{t("screener.page", { page: page + 1, total: totalPages, count: formatIsk(total) })}</span>
          <button disabled={page + 1 >= totalPages} onClick={() => setPage((p) => p + 1)}>{t("screener.next")}</button>
        </div>
      )}
      </section>
      {showLanding && (
        <>
          <HowItWorks t={t} />
          <MarketsSection t={t} lang={lang} />
          <FaqSection t={t} />
          <SupportBand t={t} />
        </>
      )}
      </>
      )}

      {selected && (
        <div className="drawer" onClick={() => setSelected(null)}>
          <div className="glass-panel drawer-content" onClick={(e) => e.stopPropagation()}>
            <button className="close" onClick={() => setSelected(null)}>✕</button>
            <h2>{selected.status.name}</h2>
            <p className="muted">
              {selected.status.category_name ? `${selected.status.category_name} · ${selected.status.group_name}` : ""}
            </p>
            <p className="muted">{translateReason(t, selected.status.reason)}</p>
            {selected.profile?.personalized && (
              <p className="muted">{t("myfees.detail", { broker: selected.profile.broker_fee_pct, tax: selected.profile.sales_tax_pct })}</p>
            )}

            {authenticated && (
              <button className="btn-secondary open-client-btn" onClick={() => openInClient(selected.status.type_id)}>
                {t("common.openInClientButton")}
              </button>
            )}
            {openWindowMsg && <p className="muted">{openWindowMsg}</p>}

            {selected.latest_snapshot && (
              <div className="detail-grid">
                <div><span className="label">{t("detail.bestBuy")}</span>{formatIskValue(selected.latest_snapshot.best_buy)}</div>
                <div><span className="label">{t("detail.bestSell")}</span>{formatIskValue(selected.latest_snapshot.best_sell)}</div>
                <div><span className="label">{t("detail.activeBuyOrders")}</span>{formatIsk(selected.latest_snapshot.buy_order_count)}</div>
                <div><span className="label">{t("detail.activeSellOrders")}</span>{formatIsk(selected.latest_snapshot.sell_order_count)}</div>
                {selected.latest_snapshot.buy_depth_5pct != null && selected.latest_snapshot.sell_depth_5pct != null && (
                  <div>
                    <span className="label">{t("detail.bookDepth")}</span>
                    {t("detail.bookDepthValue", {
                      buy: formatIsk(selected.latest_snapshot.buy_depth_5pct),
                      sell: formatIsk(selected.latest_snapshot.sell_depth_5pct),
                    })}
                  </div>
                )}
                <div><span className="label">{t("detail.realVolume7d")}</span>{formatIsk(selected.status.avg_daily_volume_7d)} {t("detail.unitsPerDay")}</div>
                <div><span className="label">{t("detail.trades7d")}</span>{selected.status.avg_daily_order_count_7d.toFixed(1)}{t("detail.perDay")}</div>
                <div title={t("detail.trendHelp")}>
                  <span className="label">{t("detail.priceTrend")}</span>
                  <span className={trendClass(selected.status)}>{trendText(selected.status)}</span>{" "}
                  <span className="muted">({t(`trend.${selected.status.price_trend_label}` as MessageKey)})</span>
                </div>
              </div>
            )}

            {recommendation && effectiveCapital == null && (
              /* Signed-in owner, no capital chosen: the live recommendation sized with the real wallet. */
              <div className="recommendation">
                <strong>{t("detail.recommendation")}</strong>{" "}
                {translateRecommendation(t, recommendation.recomendacion, locale)}
                {recommendation.unidades_sugeridas != null && (
                  <>
                    {" "}
                    <span className="muted">
                      {t("detail.suggestedNow", { n: formatIsk(recommendation.unidades_sugeridas) })}
                    </span>
                  </>
                )}
              </div>
            )}
            {!(recommendation && effectiveCapital == null) && selected.recommendation && (
              <UnitRecommendationBox
                reco={selected.recommendation} t={t} locale={locale} formatIsk={formatIsk}
              />
            )}

            <ScorePanel status={selected.status} assessment={selected.assessment ?? null} t={t} locale={locale} />

            <h3>{t("detail.history")}</h3>
            {selected.history_info && (
              <p className={selected.history_info.late ? "profile-warn" : "muted"} role={selected.history_info.late ? "alert" : undefined}>
                {selected.history_info.late
                  ? t("detail.historyLate", { date: selected.history_info.latest_date ?? "—", expected: selected.history_info.expected_date })
                  : t("detail.historyUntil", { date: selected.history_info.latest_date ?? "—", next: selected.history_info.next_date, time: selected.history_info.next_publish_at.slice(11, 16) })}
              </p>
            )}
            <table className="history-table">
              <thead>
                <tr><th>{t("detail.colDate")}</th><th>{t("detail.colAvg")}</th><th>{t("detail.colVol")}</th></tr>
              </thead>
              <tbody>
                {selected.history.slice(0, 14).map((h) => (
                  <tr key={h.date}>
                    <td>{h.date}</td>
                    <td>{formatIskValue(h.avg_price)}</td>
                    <td>{formatIsk(h.volume)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      <SiteFooter
        t={t}
        lang={lang}
        setLang={setLang}
        loginUrl={api.authLoginUrl}
        showLogin={!authenticated}
      />
    </div>
  );
}
