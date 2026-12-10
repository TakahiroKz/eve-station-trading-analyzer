import { useCallback, useEffect, useMemo, useState, type ReactNode } from "react";
import { I18nContext, type I18nValue } from "./context";
import {
  detectLang, LOCALES, pageFromPath, pagePath, storeLang, translate, type Lang, type MessageKey,
} from "./index";

// Title and description keys of each page (the home page uses the general ones).
const META_KEYS = {
  home: { title: "meta.title", description: "meta.description", og: "meta.ogDescription" },
  arbitrage: { title: "meta.arbTitle", description: "meta.arbDescription", og: "meta.arbDescription" },
} as const;

function setMeta(selector: string, content: string) {
  document.querySelector(selector)?.setAttribute("content", content);
}

/** Point the address bar at the language's own path (same page), keeping any other query parameter. */
function syncUrl(lang: Lang) {
  const params = new URLSearchParams(window.location.search);
  params.delete("lang"); // old URL form; the path carries the language now
  const rest = params.toString();
  window.history.replaceState(
    null, "", pagePath(lang, pageFromPath(window.location.pathname)) + (rest ? `?${rest}` : "") + window.location.hash,
  );
}

export function I18nProvider({ children }: { children: ReactNode }) {
  const [lang, setLangState] = useState<Lang>(detectLang);

  const setLang = useCallback((next: Lang) => {
    storeLang(next);
    // Keep the choice in the URL so a shared link opens in the same language.
    syncUrl(next);
    setLangState(next);
  }, []);

  useEffect(() => {
    // A link shared in the old `?lang=es` form is rewritten to `/es/` once the app loads.
    if (new URLSearchParams(window.location.search).has("lang")) syncUrl(lang);
  }, [lang]);

  useEffect(() => {
    const text = (key: MessageKey) => translate(lang, key);
    const page = pageFromPath(window.location.pathname);
    const keys = META_KEYS[page];
    const url = `${window.location.origin}${pagePath(lang, page)}`;
    document.documentElement.lang = lang;
    document.title = text(keys.title);
    setMeta('meta[name="description"]', text(keys.description));
    setMeta('meta[property="og:title"]', text(keys.title));
    setMeta('meta[property="og:description"]', text(keys.og));
    setMeta('meta[property="og:locale"]', LOCALES[lang].replace("-", "_"));
    setMeta('meta[property="og:url"]', url);
    document.querySelector('link[rel="canonical"]')?.setAttribute("href", url);
  }, [lang]);

  const value = useMemo<I18nValue>(
    () => ({
      lang,
      setLang,
      locale: LOCALES[lang],
      t: (key, vars) => translate(lang, key, vars),
    }),
    [lang, setLang],
  );

  return <I18nContext.Provider value={value}>{children}</I18nContext.Provider>;
}
