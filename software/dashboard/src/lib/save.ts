/**
 * Saves a generated file. Inside the Claude artifact viewer, page-initiated downloads are blocked,
 * so the viewer's `downloads` capability is used when available; everywhere else a normal link click.
 */
type Downloads = { save(args: { filename: string; data: string }): Promise<unknown> };
type ClaudeRuntime = { use(name: string): Promise<unknown> };

export async function saveFile(blob: Blob, filename: string): Promise<"saved" | "declined"> {
  const runtime = (window as unknown as { claude?: ClaudeRuntime }).claude;
  if (runtime?.use) {
    const timeout = new Promise<null>((r) => setTimeout(() => r(null), 4000));
    const downloads = (await Promise.race([runtime.use("downloads").catch(() => null), timeout])) as Downloads | null;
    if (downloads) {
      try {
        await downloads.save({ filename, data: await blob.text() });
        return "saved";
      } catch {
        return "declined";
      }
    }
  }
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
  return "saved";
}
