import type { DisplayLine } from "@/api/customerDisplay";

/** How often to ask while the line is down. Nothing is asked while it is up. */
const ASK_WHILE_DOWN_MS = 5000;

/**
 * Hear one event from the other device the moment it happens (`D-491`).
 *
 * `ask` fetches what may have been missed: once each time the line comes up, and
 * every few seconds only while it is down — so a shop whose realtime service is
 * off has a slow screen rather than a dead one.
 *
 * The socket library is downloaded here and not with the app: a till with no
 * second device never needs it.
 */
export function listen<T>(
  line: DisplayLine,
  event: string,
  heard: (message: T) => void,
  ask: () => void,
): () => void {
  let stopped = false;
  let asking: number | undefined;
  let close = () => {};

  function up(): void {
    window.clearInterval(asking);
    asking = undefined;
    ask();
  }

  function down(): void {
    if (!stopped && asking === undefined) asking = window.setInterval(ask, ASK_WHILE_DOWN_MS);
  }

  import("socket.io-client")
    .then(({ io }) => {
      if (stopped) return;
      const { protocol, hostname, origin } = window.location;
      const at = line.port ? `${protocol}//${hostname}:${line.port}` : origin;
      const socket = io(`${at}/${line.site}`, { withCredentials: true });

      socket.on("connect", () => {
        socket.emit("task_subscribe", line.channel);
        up();
      });
      socket.on("disconnect", down);
      socket.on("connect_error", down);
      socket.on(event, heard);
      close = () => socket.disconnect();
    })
    .catch(down);

  return () => {
    stopped = true;
    window.clearInterval(asking);
    close();
  };
}
