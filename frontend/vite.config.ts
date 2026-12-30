import { createHash } from "node:crypto";
import { mkdirSync, readdirSync, readFileSync, writeFileSync } from "node:fs";
import { resolve } from "node:path";

import vue from "@vitejs/plugin-vue";
import { defineConfig, type Plugin } from "vite";

/** Where Frappe serves this app's static files from. */
const ASSET_BASE = "/assets/restaurant_pos/frontend/";

/** Build output, inside the Frappe app's public folder. */
const OUT_DIR = resolve(__dirname, "../restaurant_pos/public/frontend");

/** Self-hosted faces, copied verbatim by Vite and precached by the worker. */
const FONT_DIR = resolve(__dirname, "public/fonts");

/** The app's version, written in one place: Frappe reads this file too (D-504). */
const VERSION = /__version__ = "([^"]+)"/.exec(
  readFileSync(resolve(__dirname, "../restaurant_pos/__init__.py"), "utf-8"),
)?.[1];
if (!VERSION) {
  throw new Error("restaurant_pos/__init__.py has no __version__; the till could not say which it runs.");
}

/** The Jinja page Frappe renders at /restaurant-pos. */
const WWW_PAGE = resolve(__dirname, "../restaurant_pos/www/restaurant-pos.html");

/**
 * Publish the built index.html as a Frappe website page.
 *
 * Vite hashes asset filenames, so the page that loads them has to be generated
 * from the build rather than written by hand.
 *
 * The page **must** go through Jinja, because that is what injects the CSRF
 * token. Without it every POST is rejected with a bare 400 and the app looks
 * broken while every GET keeps working — which is exactly how this surfaced.
 * Vite's index.html is static, so there is nothing here Jinja could misread.
 */
/**
 * The CSRF token, rendered per session by Jinja.
 *
 * This only works because the page is declared `no_cache` in
 * `restaurant_pos/www/restaurant-pos.py`. Frappe caches a rendered www page
 * under its path alone, with no user in the key, so a cached page would hand
 * every terminal the first visitor's token. Do not remove that file.
 *
 * `or ""` guards a smaller version of the same mistake: an anonymous session
 * has no token and Jinja would otherwise render the literal string "None",
 * which looks like a valid token to any truthiness check.
 */
/**
 * The manifest turns the tab into an installed terminal (D-079).
 *
 * Without it the browser never offers **Install**, and the till stays a tab —
 * whose storage the browser is free to evict when the disk fills, taking the
 * cached app *and* any offline sale still in the queue with it. Installed apps
 * are the ones browsers keep.
 *
 * It lives in `www/` rather than the build output because it is content, not
 * code: a restaurant replaces the icon and the name, and rebuilding the
 * frontend to change a logo would be absurd.
 */
const HEAD_INJECTION = [
  '  <script>window.csrf_token = "{{ frappe.session.csrf_token or "" }}";</script>',
  '  <link rel="manifest" href="/rpos-manifest.json">',
  '  <link rel="icon" href="/assets/restaurant_pos/images/rpos-logo.svg" type="image/svg+xml">',
  // An iPad draws its Home Screen icon from a PNG (D-500).
  '  <link rel="apple-touch-icon" href="/assets/restaurant_pos/images/rpos-icon-180.png">',
  '  <meta name="theme-color" content="#2563eb">',
  "  ",
].join("\n");

/** Hand-written; the build only fills in what it alone knows (D-078). */
const SW_TEMPLATE = resolve(__dirname, "sw-template.js");

/**
 * The worker is written to `www/sw.js`, which Frappe serves at **`/sw.js`**.
 *
 * It cannot live under `/restaurant-pos/`: `hooks.website_route_rules` sends
 * every path there to the SPA page, so the request would come back as HTML. And
 * it cannot live under `/assets/`, because a worker's scope is its own
 * directory and `/assets/...` cannot control `/restaurant-pos`.
 */
function publishToFrappe(): Plugin {
  /** Every chunk Rollup emitted, captured where the list actually exists. */
  let emitted: string[] = [];

  return {
    name: "rpos-publish-to-frappe",
    apply: "build",

    writeBundle(_options, bundle) {
      // **Not read out of index.html.** That page names only the entry chunk;
      // every view is a lazy import, so a precache built from it would leave a
      // terminal that reloads offline with a shell and no screens. The bundle
      // is the only place that knows all of them.
      //
      // Source maps are left out on purpose: a till has no debugger open and
      // they are larger than the code.
      emitted = Object.keys(bundle).filter((file) => /\.(js|css)$/.test(file));
    },

    closeBundle() {
      const html = readFileSync(resolve(OUT_DIR, "index.html"), "utf-8");

      if (!html.includes("</head>")) {
        throw new Error("Built index.html has no </head>; the CSRF token cannot be injected.");
      }

      mkdirSync(resolve(WWW_PAGE, ".."), { recursive: true });
      writeFileSync(WWW_PAGE, html.replace("</head>", `${HEAD_INJECTION}</head>`), "utf-8");

      writeFileSync(resolve(WWW_PAGE, "../sw.js"), buildServiceWorker(emitted), "utf-8");
    },
  };
}

/** Fill the worker in with this build's asset URLs (D-078). */
function buildServiceWorker(files: string[]): string {
  if (!files.length) {
    throw new Error("The bundle emitted no js or css; the service worker would cache nothing.");
  }

  // The manifest and the icons are served from outside the bundle — the icons from
  // `public/images/`: Frappe answers an SVG in `www/` with its own path (D-500) — so
  // the build does not know them — but an installed terminal that opens offline
  // should still have its own name and mark (D-079). Both are tiny.
  //
  // The faces are here for the same reason and read from disk rather than
  // listed: a weight added to `public/fonts/` and forgotten here would work on
  // every terminal that has been online and fail only on the one that has not,
  // which is the hardest kind of fault to be told about (`D-134`).
  const fonts = readdirSync(FONT_DIR)
    .filter((file) => file.endsWith(".woff2"))
    .map((file) => `${ASSET_BASE}fonts/${file}`);

  const urls = [
    ...files.map((file) => ASSET_BASE + file),
    ...fonts,
    "/rpos-manifest.json",
    "/assets/restaurant_pos/images/rpos-logo.svg",
    "/assets/restaurant_pos/images/rpos-icon-180.png",
    "/assets/restaurant_pos/images/rpos-icon-512.png",
  ].sort();

  return (
    readFileSync(SW_TEMPLATE, "utf-8")
      .replace('["__PRECACHE__"]', JSON.stringify(urls, null, 2))
      // Global, because the placeholder is named in the file's own comment
      // first — a plain `replace` renamed the documentation and left the code.
      //
      // The id is derived from the URLs, which carry content hashes: a build
      // that changed nothing must not evict a terminal's cache for no reason.
      .replace(/__BUILD__/g, createHash("sha1").update(urls.join("|")).digest("hex").slice(0, 12))
  );
}

export default defineConfig({
  base: ASSET_BASE,
  /**
   * When this build was made, shown on the sign-in screen (`D-100`).
   *
   * A till caches the whole app on purpose (`D-078`), so "have you got the new
   * version?" is a real question with no way to answer it from the screen.
   * Half an afternoon went into a sign-in that worked on the server and failed
   * in a browser holding an older bundle. A date under the logo settles it in
   * one glance, from across the counter. An instant, so the till can say it on
   * its own clock: written in UTC it was read as a clock running slow (`D-476`).
   */
  define: {
    __RPOS_BUILD__: JSON.stringify(new Date().toISOString()),
    __RPOS_VERSION__: JSON.stringify(VERSION),
  },
  plugins: [vue(), publishToFrappe()],
  resolve: {
    alias: { "@": resolve(__dirname, "src") },
  },
  build: {
    outDir: OUT_DIR,
    emptyOutDir: true,
    target: "es2020",
    sourcemap: true,
    rollupOptions: {
      output: {
        // A cashier on restaurant Wi-Fi should not re-download Vue because a
        // view changed.
        manualChunks: {
          vendor: ["vue", "vue-router", "pinia"],
        },
      },
    },
  },
  server: {
    port: 8080,
    proxy: {
      // `yarn dev` talks to the bench on :8000 so the SPA can be developed
      // against real data without a build step.
      "^/(api|assets|files|private)": {
        target: "http://rpos.localhost:8000",
        changeOrigin: true,
      },
    },
  },
});
