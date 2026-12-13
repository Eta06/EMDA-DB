// Builds src/ into assets/harbor.js and assets/harbor.css.
// Run with: npm ci && npm run build
import { execFileSync } from "node:child_process";
import { mkdirSync, readdirSync, readFileSync, realpathSync, rmSync, writeFileSync } from "node:fs";
import { createRequire } from "node:module";
import { dirname, join, sep } from "node:path";
import { fileURLToPath } from "node:url";
import esbuild from "esbuild";

const root = dirname(fileURLToPath(import.meta.url));
const require = createRequire(import.meta.url);
const out = join(root, "assets");
const staged = join(root, "node_modules", ".harbor.css");
mkdirSync(out, { recursive: true });

const { metafile, outputFiles } = await esbuild.build({
  metafile: true,
  write: false,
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
rmSync(staged);

// Trace CSS imports, including nested dependencies, for notices only.
// Tailwind still produces the shipped CSS. The inlined font is read above.
const styles = await esbuild.build({
  absWorkingDir: root,
  entryPoints: ["src/harbor.css"],
  bundle: true,
  conditions: ["style"],
  mainFields: ["style"],
  external: ["*.woff2"],
  write: false,
  metafile: true,
});
const packages = new Set(["node_modules/@fontsource-variable/geist"]);
// esbuild may report paths through a symlinked node_modules directory.
const modules = realpathSync(join(root, "node_modules"));
function includePackage(path) {
  const installed = join(root, path);
  if (installed.startsWith(modules + sep)) {
    path = "node_modules/" + installed.slice(modules.length + 1).split(sep).join("/");
  }
  const parts = path.split("/");
  // Use the actual installed copy when npm nests multiple versions.
  const index = parts.lastIndexOf("node_modules");
  if (index === -1) return;
  const end = index + (parts[index + 1].startsWith("@") ? 3 : 2);
  packages.add(parts.slice(0, end).join("/"));
}
for (const path of Object.keys(styles.metafile.inputs)) includePackage(path);
for (const { inputs } of Object.values(metafile.outputs)) {
  for (const [path, { bytesInOutput }] of Object.entries(inputs)) {
    if (bytesInOutput) includePackage(path);
  }
}

const lock = JSON.parse(readFileSync(join(root, "package-lock.json"), "utf8"));
const notices = [...packages].sort().map((path) => {
  const dir = join(root, path);
  const { name, version, license } = JSON.parse(readFileSync(join(dir, "package.json"), "utf8"));
  const pinned = lock.packages[path];
  if (!license || pinned?.version !== version || pinned.license !== license) {
    throw new Error(`Installed version or license differs from package-lock.json for ${path}`);
  }
  const files = readdirSync(dir).filter((file) => /^(license|licence|copying|notice)(\..*)?$/i.test(file)).sort();
  if (!files.some((file) => /^(license|licence|copying)\b/i.test(file))) {
    throw new Error(`Missing license for ${path}`);
  }
  const texts = files.map((file) => {
    const text = readFileSync(join(dir, file), "utf8").trim();
    if (!text) throw new Error(`Empty notice in ${path}/${file}`);
    return text;
  });
  return `${name} ${version} (${license})\n\n${texts.join("\n\n")}\n`;
});

// Validate notices before replacing any shipped asset.
writeFileSync(join(out, "LICENSES.txt"), notices.join(`\n${"-".repeat(72)}\n\n`));
writeFileSync(join(out, "harbor.js"), outputFiles[0].contents);
writeFileSync(
  join(out, "harbor.css"),
  css.replace(/url\(["']?geist\.woff2["']?\)/, `url(data:font/woff2;base64,${font})`),
);
