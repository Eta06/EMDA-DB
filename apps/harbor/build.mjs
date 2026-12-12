// Builds src/ into assets/harbor.js and assets/harbor.css.
// Run with: npm ci && npm run build
import { execFileSync } from "node:child_process";
import { mkdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { createRequire } from "node:module";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import esbuild from "esbuild";

const root = dirname(fileURLToPath(import.meta.url));
const require = createRequire(import.meta.url);
const out = join(root, "assets");
const staged = join(root, "node_modules", ".harbor.css");
mkdirSync(out, { recursive: true });

await esbuild.build({
  absWorkingDir: root,
  entryPoints: ["src/main.jsx"],
  outfile: join(out, "harbor.js"),
  bundle: true,
  minify: true,
  format: "iife", // Classic script: file:// pages cannot load modules.
  jsx: "automatic",
  target: ["chrome111", "firefox115", "safari16.4"],
  define: { "process.env.NODE_ENV": '"production"' },
  legalComments: "none",
  charset: "ascii",
});

const tailwind = join(dirname(require.resolve("@tailwindcss/cli/package.json")), "dist/index.mjs");
const runtimeArgs = typeof Deno !== "undefined" ? ["run", "-A"] : [];
execFileSync(process.execPath, [...runtimeArgs, tailwind, "-i", "src/harbor.css", "-o", staged, "--minify"], {
  cwd: root,
  stdio: ["ignore", "ignore", "inherit"],
});

// Inline the font so the page has no further files to resolve.
const font = readFileSync(
  require.resolve("@fontsource-variable/geist/files/geist-latin-wght-normal.woff2"),
).toString("base64");
const css = readFileSync(staged, "utf8");
if (!css.includes("geist.woff2")) throw new Error("font placeholder missing from CSS");
writeFileSync(
  join(out, "harbor.css"),
  css.replace(/url\(["']?geist\.woff2["']?\)/, `url(data:font/woff2;base64,${font})`),
);
rmSync(staged);

// Bundled packages require their notices to travel with the build.
const notices = [
  "@heroui/react", "@heroui/styles", "react", "react-dom", "react-aria",
  "react-aria-components", "tailwindcss", "tailwind-variants", "@fontsource-variable/geist",
].map((name) => {
  const dir = join(root, "node_modules", name);
  const { version, license } = JSON.parse(readFileSync(join(dir, "package.json"), "utf8"));
  return `${name} ${version} (${license})\n\n${readFileSync(join(dir, "LICENSE"), "utf8").trim()}\n`;
});
writeFileSync(join(out, "LICENSES.txt"), notices.join(`\n${"-".repeat(72)}\n\n`));
