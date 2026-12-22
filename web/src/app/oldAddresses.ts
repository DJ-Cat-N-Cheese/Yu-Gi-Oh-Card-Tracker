/**
 * Addresses from before the web app, in bookmarks and home-screen links. They only ever come from
 * outside, so main.tsx rewrites them once, before the first page is drawn.
 */
const RENAMED: Record<string, string> = {
  "/collection": "/cards",
  "/bulk_add": "/add",
  "/db_editor": "/catalog",
};

/** The new address, or undefined if `address` is still right. */
export function newAddress(address: string): string | undefined {
  const url = new URL(address, "http://local");
  const query = url.searchParams;
  const path = url.pathname.length > 1 ? url.pathname.replace(/\/+$/, "") : "/";

  const take = (name: string): string | undefined => {
    const value = query.get(name)?.trim();
    query.delete(name);
    return value || undefined;
  };
  const at = (...parts: string[]): string => {
    const rest = query.toString();
    return parts.join("/") + (rest ? `?${rest}` : "") + url.hash;
  };

  if (path === "/login" || path === "/login/callback") {
    const next = localPath(query.get("next"));
    return newAddress(next) ?? next;
  }
  const renamed = RENAMED[path];
  if (renamed) return at(renamed);
  if (path === "/storage" && query.has("location")) {
    const location = take("location");
    return location ? at("/storage", encodeURIComponent(location)) : at("/storage");
  }
  if (path === "/decks" && (query.has("deck") || query.has("group") || query.has("folder"))) {
    const deck = take("deck")?.replace(/\.ydk$/i, "");
    const folder = [take("group"), take("folder")].find(Boolean);
    if (deck) return at("/decks", ...(folder ? folder.split("/") : []).map(encodeURIComponent), encodeURIComponent(deck));
    if (folder) query.set("in", folder);
    return at("/decks");
  }
  if (path === "/purchases") {
    const order = take("order");
    return order ? at("/money/purchases", encodeURIComponent(order)) : at("/money/purchases");
  }
  return undefined;
}

/** A path on this server, else the start page. Browsers drop tabs and line breaks in addresses, so they go first. */
export function localPath(next: string | null): string {
  const cleaned = (next ?? "").replace(/[\t\r\n]/g, "");
  return /^\/(?!\/)/.test(cleaned) && !cleaned.includes("\\") ? cleaned : "/";
}
