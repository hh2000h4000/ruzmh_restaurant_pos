/**
 * The only place this app talks to Frappe.
 *
 * Components and views never call `fetch` (03_frontend_vue_rules.md). Two
 * things are enforced here rather than left to each call site:
 *
 * 1. **Every mutating call carries a `queue_id`.** `CLAUDE.md` §5.3 requires
 *    it, and a call that forgets one becomes a duplicate order the first time
 *    the network drops mid-request. `mutate()` generates it; there is no way
 *    to send a write without one.
 * 2. **Frappe's error envelope is unwrapped once.** Errors arrive as
 *    `_server_messages` or `exception`; turning that into a readable message
 *    in twenty components would produce twenty different results.
 */

import { locale, t } from "@/i18n";

const BASE = "/api/method/restaurant_pos.api";

export class ApiError extends Error {
  readonly status: number;
  readonly exception: string;

  constructor(message: string, status: number, exception = "") {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.exception = exception;
  }

  /** True when the request never reached the server. */
  get isOffline(): boolean {
    return this.status === 0;
  }

  get isPermissionDenied(): boolean {
    return this.status === 403 || this.exception.includes("PermissionError");
  }
}

export function newQueueId(): string {
  if (globalThis.crypto?.randomUUID) return globalThis.crypto.randomUUID();

  // Older Safari on iPad. Still a v4-shaped random id.
  return "xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx".replace(/[xy]/g, (char) => {
    const random = (Math.random() * 16) | 0;
    const value = char === "x" ? random : (random & 0x3) | 0x8;
    return value.toString(16);
  });
}

function csrfToken(): string {
  return (window as unknown as { csrf_token?: string }).csrf_token ?? "";
}

function setCsrfToken(value: string): void {
  (window as unknown as { csrf_token?: string }).csrf_token = value;
}

/**
 * Make sure this page can write, fetching the token if it has none.
 *
 * Frappe rejects a write without a CSRF token with a bare 400, which looks
 * identical to a malformed request while every GET keeps working — the app
 * appears half-broken with nothing in the console to explain it. It has cost
 * two separate rounds of debugging (D-030, D-031).
 *
 * The token is injected into the page by Jinja (`frontend/vite.config.ts`),
 * and that covers every load except one: HTML the *browser* kept from a visit
 * made while nobody was signed in comes back with an empty token. So when it
 * is missing, ask the server.
 *
 * **A guest is allowed through without one** (`D-102`). `session.csrf_token`
 * needs a session and answers 403 without one — which was the honest answer
 * while Frappe owned the login screen, and became a deadlock the moment this
 * app grew its own: signing in is a POST, made by somebody with no session, so
 * the one call that could produce a session was the one call this refused to
 * let through. Frappe does not ask a Guest for a CSRF token, so there is
 * nothing to send and nothing to fail.
 */
async function ensureCsrfToken(): Promise<void> {
  if (csrfToken()) return;

  let fresh: { csrf_token?: string } | null = null;
  try {
    fresh = await query<{ csrf_token: string }>("session.csrf_token");
  } catch (cause) {
    // Not signed in: the write about to happen is either the sign-in itself,
    // which needs no token, or one that will be refused on its own merits.
    if (cause instanceof ApiError && (cause.status === 403 || cause.status === 401)) return;
    throw cause;
  }

  if (!fresh?.csrf_token) {
    throw new ApiError(t("err.noCsrf"), 0, "CSRFTokenMissing");
  }

  setCsrfToken(fresh.csrf_token);
}

/**
 * Forget the token, so the next write fetches one for the session in hand.
 *
 * Signing in **replaces the session**, and a token minted for the previous one
 * is refused with a bare 400 — the failure this whole dance exists to avoid,
 * arriving one step later.
 */
export function resetCsrfToken(): void {
  setCsrfToken("");
}

/**
 * Frappe returns `{"message": ...}` on success and messages in a few shapes on failure.
 *
 * **The refusal, not the first thing said.** `_server_messages` is every
 * `msgprint` of the request, in order, and ERPNext prints its own notes on the
 * way — building a credit note announces «Payment methods refreshed» — before
 * our `frappe.throw` is reached. Taking the first one showed a refund refused
 * for a reason the cashier could not see (`D-270`). The message Frappe marks
 * `raise_exception` is the refusal; failing that, the last one that is not a
 * passing alert.
 */
export function readError(payload: unknown, status: number): ApiError {
  const body = payload as {
    exc_type?: string;
    exception?: string;
    _server_messages?: string;
    message?: string;
  } | null;

  let message = body?.message ?? "";

  if (body?._server_messages) {
    try {
      const said = (JSON.parse(body._server_messages) as string[]).map(
        (row) => JSON.parse(row) as { message?: string; raise_exception?: number; alert?: number },
      );
      const latest = [...said].reverse();
      const refusal =
        latest.find((row) => row.raise_exception) ?? latest.find((row) => !row.alert) ?? latest[0];
      message = refusal?.message ?? message;
    } catch {
      // Leave whatever we already have.
    }
  }

  if (!message) {
    message = status === 0 ? t("err.offline") : t("err.failed", { status });
  }

  return new ApiError(stripHtml(message), status, body?.exception ?? body?.exc_type ?? "");
}

function stripHtml(value: string): string {
  return value.replace(/<[^>]*>/g, "").trim();
}

/**
 * Ask the server to answer in the language on the screen (`D-104`, `FR-17`).
 *
 * `frappe.throw` messages are translated with the *user's* language, which is a
 * setting on their ERPNext account and has nothing to do with the toggle the
 * cashier just used. A till showing Arabic was refusing an order in English.
 *
 * `_lang` is the first thing Frappe's `get_language` looks at, ahead of the
 * user document, so this is the supported way to say it per request rather
 * than per account.
 */
function withLanguage(body: unknown): unknown {
  if (body === undefined) return { _lang: locale.value };
  if (body === null || typeof body !== "object") return body;

  return { ...(body as Record<string, unknown>), _lang: locale.value };
}

/**
 * A till that draws its own paper names itself on every request (`D-415`).
 *
 * The server hands paper back only to a till that asked and prints direct, and
 * this header is how it knows which till asked. Set from the session
 * (`printing/direct.ts`); null on a till that prints through the server.
 */
let tillName: string | null = null;

export function setTillName(name: string | null): void {
  tillName = name;
}

/** Paper the server put beside an answer, as `rpos_papers` (`D-415`). */
export type PapersHandler = (papers: never[]) => unknown;

let papersHandler: PapersHandler | null = null;

/**
 * Who takes the paper. One place for every endpoint, so no screen has to
 * remember that a payment, a kitchen send or a reprint can carry paper.
 */
export function onPapers(handler: PapersHandler | null): void {
  papersHandler = handler;
}

/**
 * How long a call may hang before it counts as no answer (`D-440`).
 *
 * `fetch` has no limit of its own, so a line that was slow rather than cut froze
 * the screen and the connection probe with it. Counting a day out writes its
 * documents while the till waits, so the shift's calls get the server's own limit.
 */
const TIMEOUT_MS = 30_000;
const SHIFT_TIMEOUT_MS = 120_000;
const PING_TIMEOUT_MS = 8_000;

function timeoutFor(path: string): number {
  if (path.startsWith("session.ping")) return PING_TIMEOUT_MS;
  return path.startsWith("shift.") ? SHIFT_TIMEOUT_MS : TIMEOUT_MS;
}

async function request<T>(method: string, path: string, body?: unknown): Promise<T> {
  if (method !== "GET") await ensureCsrfToken();

  // Not `AbortSignal.timeout`: iPads older than Safari 16 do not have it.
  const abort = new AbortController();
  const timer = setTimeout(() => abort.abort(), timeoutFor(path));

  let response: Response;
  let payload: unknown;

  try {
    response = await fetch(`${BASE}.${path}`, {
      method,
      credentials: "same-origin",
      headers: {
        "Content-Type": "application/json",
        Accept: "application/json",
        "X-Frappe-CSRF-Token": csrfToken(),
        ...(tillName ? { "X-RPOS-Till": encodeURIComponent(tillName) } : {}),
      },
      body: method === "GET" ? undefined : JSON.stringify(withLanguage(body)),
      signal: abort.signal,
    });
    payload = await response.json().catch((cause) => {
      // An answer that is not JSON is still an answer; one cut half way is not.
      if (cause instanceof SyntaxError) return null;
      throw cause;
    });
  } catch (cause) {
    // Network failure, not an application error. The caller decides whether to
    // queue it (09 §5).
    throw new ApiError(t(abort.signal.aborted ? "err.slow" : "err.offline"), 0, String(cause));
  } finally {
    clearTimeout(timer);
  }

  if (!response.ok) {
    // A refused request was rolled back with any paper it made: none is taken.
    throw readError(payload, response.status);
  }

  const papers = (payload as { rpos_papers?: never[] } | null)?.rpos_papers;
  if (papers?.length && papersHandler) {
    // Not awaited: the cashier's answer does not wait for the paper.
    void papersHandler(papers);
  }

  return (payload as { message: T }).message;
}

/** A read. Safe to retry, carries no queue id. */
export function query<T>(path: string, params: Record<string, unknown> = {}): Promise<T> {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value === undefined || value === null) continue;
    search.set(key, typeof value === "object" ? JSON.stringify(value) : String(value));
  }

  // A GET has no body to carry it in (`D-104`).
  search.set("_lang", locale.value);

  return request<T>("GET", `${path}?${search.toString()}`);
}

/**
 * A POST that is not a business write: no `queue_id`, nothing to replay.
 *
 * Used for anything that must not travel in a URL — a manager PIN in a query
 * string would be copied into the web server's access log and the browser's
 * history, where it outlives the sixty-second approval it bought.
 */
export function command<T>(path: string, payload: Record<string, unknown> = {}): Promise<T> {
  return request<T>("POST", path, payload);
}

/**
 * A write. Always carries a `queue_id`, so replaying it is safe (09 §8).
 *
 * Pass an existing `queueId` when re-sending something the offline queue held:
 * reusing the id is what makes the server return the first result instead of
 * acting twice.
 */
export function mutate<T>(
  path: string,
  payload: Record<string, unknown> = {},
  queueId: string = newQueueId(),
): Promise<T> {
  return request<T>("POST", path, { ...payload, queue_id: queueId });
}

/** Money requests with no certain answer yet: what was sent → the id it went under. */
const UNANSWERED = "rpos:unanswered";
/** Past a shift, the same figure for the same reason is another movement. */
const UNANSWERED_FOR_MS = 12 * 60 * 60 * 1000;

type Unanswered = Record<string, { queueId: string; at: number }>;
/** Stands in for the storage a browser refuses; lost on a reload, no worse than before. */
let inMemory: Unanswered = {};

function unanswered(): Unanswered {
  let held = inMemory;
  try {
    held = JSON.parse(localStorage.getItem(UNANSWERED) ?? "{}") as Unanswered;
  } catch {
    // Unreadable or refused: what this page remembers will do.
  }
  const oldest = Date.now() - UNANSWERED_FOR_MS;
  return Object.fromEntries(Object.entries(held).filter(([, row]) => row.at > oldest));
}

function holdUnanswered(held: Unanswered): void {
  inMemory = held;
  try {
    localStorage.setItem(UNANSWERED, JSON.stringify(held));
  } catch {
    // Kept in memory above.
  }
}

/**
 * A write that moves money, safe to send twice (`D-440`, `D-445`, `09` §8).
 *
 * A request that got no answer may have landed. Until the **same** request
 * succeeds it keeps its id — through a refusal in between, the dialog closed
 * and opened again, or the page reloaded — so the server hands back the first
 * result instead of acting twice. Anything changed makes it a new request, and
 * so does a first try the server plainly refused.
 *
 * Written down before it is sent: a page reloaded while it waits never sees the
 * failure.
 *
 * `seen` is what the cashier was looking at, when that tells a repeat from a
 * second one on purpose: a refund after the first shows in what is left.
 *
 * `override_token` fields are left out of the comparison: a manager approving
 * the same request a second time has not made it a different request.
 */
export async function sendMoney<T>(
  path: string,
  payload: Record<string, unknown>,
  seen: unknown = null,
): Promise<T> {
  const sent = JSON.stringify([path, payload, seen], (key, value) =>
    key.endsWith("override_token") ? undefined : value,
  );
  const before = unanswered()[sent];
  const queueId = before?.queueId ?? newQueueId();
  if (!before) holdUnanswered({ ...unanswered(), [sent]: { queueId, at: Date.now() } });

  const settle = () => {
    const held = unanswered();
    delete held[sent];
    holdUnanswered(held);
  };

  try {
    const result = await mutate<T>(path, payload, queueId);
    settle();
    return result;
  } catch (cause) {
    const refused = cause instanceof ApiError && cause.status >= 400 && cause.status < 500;
    if (refused && !before) settle();
    throw cause;
  }
}

/**
 * Send a write under a `queue_id` the caller chose.
 *
 * Used by the offline queue: replaying with the original id is what makes it
 * safe, because if the first attempt did reach the server after all, the
 * backend returns that first result instead of acting twice (09 §8).
 */
export function sendQueued<T>(
  path: string,
  payload: Record<string, unknown>,
  queueId: string,
): Promise<T> {
  return request<T>("POST", path, { ...payload, queue_id: queueId });
}

export function ping(): Promise<{ status: string; timestamp: string }> {
  return query("session.ping");
}
