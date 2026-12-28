/**
 * The RPOS app around this page, when there is one (`D-482`, `D-486`).
 *
 * The app is this same till with its print agent inside. The page calls it
 * directly — no port, no key — and it answers through one function, by id.
 */
interface NativeApp {
  device(): string;
  version(): string;
  /** The print agent this app holds the keys of; empty before it is paired. */
  agent(): string;
  pairPrinting(id: string, code: string): void;
  print(id: string, paper: string): void;
  /** Forget the site and the keys, and ask for the site's address again. */
  reset(): void;
}

declare global {
  interface Window {
    RPOSApp?: NativeApp;
    rposAppAnswer?: (id: string, answer: AppAnswer) => void;
  }
}

/** What the app says of a paper, as the Windows agent does; `error` alone for a pairing that failed. */
export interface AppAnswer {
  status?: string;
  reason?: string;
  error?: string;
}

/** The app, or null in a browser. */
export function nativeApp(): NativeApp | null {
  return window.RPOSApp ?? null;
}

const waiting = new Map<string, (answer: AppAnswer) => void>();
let asked = 0;

/** Call the app and wait for its answer: a rejection only when it says nothing in time. */
export function askApp(call: (app: NativeApp, id: string) => void, withinMs: number): Promise<AppAnswer> {
  window.rposAppAnswer = (id, answer) => waiting.get(id)?.(answer);
  const id = String(++asked);
  return new Promise<AppAnswer>((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error("the app did not answer")), withinMs);
    waiting.set(id, (answer) => {
      clearTimeout(timer);
      resolve(answer);
    });
    call(window.RPOSApp!, id);
  }).finally(() => waiting.delete(id));
}
