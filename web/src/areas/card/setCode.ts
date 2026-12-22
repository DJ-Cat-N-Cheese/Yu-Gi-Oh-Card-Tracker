/** ` lob en001 ` is `LOB-EN001`. Undefined if it is no set code. A few have no hyphen, such as `DB14`; `isKnown` tells which. */
export function readCode(text: string, isKnown: (code: string) => boolean = () => false): string | undefined {
  const typed = text.trim();
  if (isKnown(typed)) return typed;
  const code = typed.toUpperCase().replace(/[\s\u2010-\u2015-]+/g, "-");
  return /^[A-Z0-9]{1,8}-[A-Z0-9]{1,10}$/.test(code) || isKnown(code) ? code : undefined;
}
