/** ` lob en001 ` is `LOB-EN001`. Undefined if it is no set code. */
export function readCode(text: string): string | undefined {
  const code = text.trim().toUpperCase().replace(/[\s\u2010-\u2015-]+/g, "-");
  return /^[A-Z0-9]{1,8}-[A-Z0-9]{1,10}$/.test(code) ? code : undefined;
}
