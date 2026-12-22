/**
 * Loads the page anew after a file of the app could not be loaded. Safari remembers a file that was fetched
 * ahead and failed, also after a reload; only asking for it anew ends that.
 */
export async function reloadPage(): Promise<void> {
  const files = document.querySelectorAll<HTMLLinkElement>("link[rel=modulepreload]");
  await Promise.allSettled([...files].map(({ href }) => fetch(href, { cache: "reload" })));
  window.location.reload();
}
