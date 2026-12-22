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
  const url = parse(address);
  if (!url) return "/";
  const query = url.searchParams;
  const path = url.pathname.length > 1 ? url.pathname.replace(/\/+$/, "") : "/";

  const take = (name: string): string | undefined => {
    const value = query.get(name)?.trim();
    query.delete(name);
    return value || undefined;
  };
  const at = (...parts: (string | undefined)[]): string => {
    const rest = query.toString();
    return parts.filter(Boolean).join("/") + (rest ? `?${rest}` : "") + url.hash;
  };

  if (path === "/login" || path === "/login/callback") {
    const next = localPath(query.get("next"));
    return newAddress(next) ?? next;
  }
  const renamed = RENAMED[path];
  if (renamed) return at(renamed);
  if (path === "/storage" && query.has("location")) {
    const [location, position, collection] = [take("location"), take("position"), take("collection")];
    if (position) query.set("at", position);
    if (collection) query.set("open", collection);
    return at("/storage", part(location ?? ""));
  }
  if (path === "/decks" && (query.has("deck") || query.has("group") || query.has("folder"))) {
    const deck = take("deck")?.replace(/\.ydk$/i, "");
    const folder = [take("group"), take("folder")].find(Boolean);
    if (deck && part(deck)) return at("/decks", ...(folder?.split("/") ?? []).map(part), part(deck));
    if (folder) query.set("in", folder);
    return at("/decks");
  }
  if (path === "/playtest" && query.has("p1")) {
    const [deck, folder] = [take("p1")?.replace(/(\.ydk)?$/i, ".ydk"), take("p1_group")];
    // The other side is chosen on the page, which suggests the last one.
    query.delete("p2");
    query.delete("p2_group");
    if (deck) query.set("deck", folder && folder !== "main" ? `${folder}/${deck}` : deck);
    return at("/playtest");
  }
  if (path === "/purchases") {
    return at("/money/purchases", part(take("order") ?? ""));
  }
  return undefined;
}

/** Undefined for `//` and the like, which a browser takes for the name of another server. */
function parse(address: string): URL | undefined {
  try {
    const url = new URL(address, "http://local");
    return url.host === "local" ? url : undefined;
  } catch {
    return undefined;
  }
}

/** A name as a part of a path. `.` and `..` would be steps in it, also when they are encoded, so they stay out. */
const part = (name: string): string | undefined => (/^\.{0,2}$/.test(name) ? undefined : encodeURIComponent(name));

/** A path on this server, else the start page. Browsers drop tabs and line breaks in addresses, so they go first. */
export function localPath(next: string | null): string {
  const cleaned = (next ?? "").replace(/[\t\r\n]/g, "");
  return /^\/(?!\/)/.test(cleaned) && !cleaned.includes("\\") ? cleaned : "/";
}
