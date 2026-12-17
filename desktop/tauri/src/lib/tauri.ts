import { convertFileSrc, invoke } from "@tauri-apps/api/core";
import { listen } from "@tauri-apps/api/event";

// Thin wrappers around Tauri APIs that degrade gracefully when running in a
// plain browser (e.g. `npm run dev` without the Tauri shell).

export function isTauri(): boolean {
  return typeof window !== "undefined" && "__TAURI_INTERNALS__" in window;
}

export function invokeDesktop<T>(command: string, args?: Record<string, unknown>): Promise<T> {
  return invoke<T>(command, args);
}

export function listenDesktop<T>(event: string, onEvent: (payload: T) => void): Promise<() => void> {
  return listen<T>(event, ({ payload }) => onEvent(payload));
}

export function desktopImageUrl(url: string): string {
  return isTauri() ? convertFileSrc(url, "kmm-image") : url;
}

/** Claim (or give back) nxm:// links. Only claimed while a free Nexus account's
 * download waits for its click, so other Nexus mod managers keep their links. */
export async function setNxmHandler(enabled: boolean): Promise<void> {
  if (!isTauri()) return;
  try {
      await invoke("set_nxm_handler", { enabled });
  } catch {
    // Best effort: the download falls back to timing out with a clear message.
  }
}

/** Folder picker. `title` names what the player is choosing (the OS default is just "Select Folder"). */
export async function pickDirectory(title?: string): Promise<string | null> {
  if (!isTauri()) {
    // Browser fallback: prompt for a path.
    const p = window.prompt(title ?? "Enter folder path:");
    return p && p.trim() ? p.trim() : null;
  }
  try {
    const { open } = await import("@tauri-apps/plugin-dialog");
    const result = await open({ directory: true, multiple: false, title });
    return typeof result === "string" ? result : null;
  } catch {
    return null;
  }
}

/**
 * Subscribe to OS file/folder drag-drop onto the webview. Returns an
 * unsubscribe function. In a plain browser this is a no-op.
 */
export async function onFilesDropped(
  cb: (paths: string[]) => void,
): Promise<() => void> {
  if (!isTauri()) return () => {};
  try {
    const { getCurrentWebview } = await import("@tauri-apps/api/webview");
    const unlisten = await getCurrentWebview().onDragDropEvent((e) => {
      if (e.payload.type === "drop") cb(e.payload.paths);
    });
    return unlisten;
  } catch {
    return () => {};
  }
}

/**
 * Subscribe to drag-drop hover state (enter/over vs leave/drop) so the UI can
 * highlight a drop zone. Returns an unsubscribe function; no-op in a browser.
 */
export async function onDragHover(
  cb: (active: boolean) => void,
): Promise<() => void> {
  if (!isTauri()) return () => {};
  try {
    const { getCurrentWebview } = await import("@tauri-apps/api/webview");
    const unlisten = await getCurrentWebview().onDragDropEvent((e) => {
      const type = e.payload.type;
      if (type === "enter" || type === "over") cb(true);
      else cb(false);
    });
    return unlisten;
  } catch {
    return () => {};
  }
}

/** Pick an instruction file (TOML, JSON, YAML, XML or Markdown). */
export async function pickInstructionFile(title?: string): Promise<string | null> {
  if (!isTauri()) {
    const p = window.prompt(title ?? "Enter file path:");
    return p && p.trim() ? p.trim() : null;
  }
  try {
    const { open } = await import("@tauri-apps/plugin-dialog");
    const result = await open({
      multiple: false,
      directory: false,
      title,
      filters: [{ name: "Instruction file", extensions: ["toml", "json", "yaml", "yml", "xml", "md", "markdown"] }],
    });
    return typeof result === "string" ? result : null;
  } catch {
    return null;
  }
}

/** Pick a single executable file. Pass [] to include extensionless Linux tools. */
export async function pickFile(
  extensions: string[] = ["exe"],
): Promise<string | null> {
  if (!isTauri()) {
    const p = window.prompt("Enter file path:");
    return p && p.trim() ? p.trim() : null;
  }
  try {
    const { open } = await import("@tauri-apps/plugin-dialog");
    const result = await open({
      multiple: false,
      directory: false,
      filters: extensions.length ? [{ name: "Executable", extensions }] : undefined,
    });
    return typeof result === "string" ? result : null;
  } catch {
    return null;
  }
}
