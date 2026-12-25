//sending a reload would cut short
const work = new Set<string>();
//windows a reload would close
const windows = new Set<string>();

export function holdReloadForWork(reason: string, held: boolean) {
  if (held) work.add(reason); else work.delete(reason);
}

export function holdReloadForWindow(reason: string, held: boolean) {
  if (held) windows.add(reason); else windows.delete(reason);
}

//a stall reload still goes ahead past open windows
export function reloadCutsWork(): boolean {
  return work.size > 0;
}

//an update reload waits for open dialogs and the pop out
export function reloadClosesSomething(): boolean {
  if (work.size || windows.size) return true;
  return typeof document !== "undefined" && Boolean(document.querySelector('dialog[open], [aria-modal="true"]'));
}
