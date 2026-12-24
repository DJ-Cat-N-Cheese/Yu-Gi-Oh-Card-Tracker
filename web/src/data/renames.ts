const followers = new Set<(from: string, to: string) => void>();
/** For what is kept under the name of a file: it goes along, and another file can get the old name. */
export const followRenames = (follow: (from: string, to: string) => void): void => void followers.add(follow);
/** What was renamed since the page was loaded. The name of a change begins with its file. */
const renamed = new Map<string, string>();
const all: (readonly [from: string, to: string])[] = [];
export function fileRenamed(from: string, to: string): void {
  all.push([from, to]);
  renamed.set(from, to);
  renamed.delete(to); // that name is the present one again
  followers.forEach((follow) => follow(from, to));
}

/** What a file is called after every rename that this page knows of. */
export function fileNow(file: string): string {
  let now = file;
  const seen = new Set<string>(); // renamed there and back
  while (renamed.has(now) && !seen.has(now)) {
    seen.add(now);
    now = renamed.get(now)!;
  }
  return now;
}

/** What a file is called later that has its name now. Unlike `fileNow` it is right for one that got the name of a renamed one. */
export function renamesFromNow(): (file: string) => string {
  const start = all.length;
  return (file) => all.slice(start).reduce((now, [from, to]) => (now === from ? to : now), file);
}

/** `file#number`, with the name that the file has now. */
export function nameNow(id: string): string {
  const end = id.lastIndexOf("#");
  return end < 0 ? id : fileNow(id.slice(0, end)) + id.slice(end);
}
