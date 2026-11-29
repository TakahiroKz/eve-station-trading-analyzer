// Real links from the Screener to each item's public page (`/items/{id}-{slug}`), so crawlers that
// render the app can follow them from the home page. A plain click keeps opening the in-app detail;
// Ctrl/Cmd/Shift-click and middle-click open the page like any other link.
import type { MouseEvent } from "react";

/** Same slug as backend/api/pages.py `slugify`: lowercase, runs of non [a-z0-9] become "-". */
export function itemSlug(name: string): string {
  return name.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "") || "item";
}

export function itemPagePath(typeId: number, name: string): string {
  return `/items/${typeId}-${itemSlug(name)}`;
}

/** Statuses whose item page is indexable (backend INDEXABLE_STATUSES); other pages are noindex. */
const INDEXABLE = new Set(["POTENCIAL", "POTENCIAL_SIN_ORDENES"]);

/** rel for a link to an item page: crawlers should not spend budget on noindex pages. */
export function itemLinkRel(status: string | null | undefined): string | undefined {
  return status && INDEXABLE.has(status) ? undefined : "nofollow";
}

/** True when the click should be left to the browser (new tab/window, download...). */
export function isModifiedClick(e: MouseEvent): boolean {
  return e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey;
}
