/** While a very large change is sent in parts: how far it is. */
export function PartsSaved({ progress }: { progress: { done: number; total: number } | undefined }) {
  return <div role="status">{progress && <p className="small">{progress.done.toLocaleString("en-US")} of {progress.total.toLocaleString("en-US")} lines saved</p>}</div>;
}
