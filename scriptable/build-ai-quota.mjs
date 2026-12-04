import { readFileSync, writeFileSync } from "node:fs";

const read = (path) => readFileSync(new URL(path, import.meta.url), "utf8").replace(/\r\n/g, "\n");
// Keep the quota module importable for tests and omit its named exports in the install script.
const core = read("./src/quota.mjs").replace(/^export /gm, "");
const output = [read("./src/header.txt"), core, read("./src/host.mjs")]
  .map((part) => part.trimEnd()).join("\n\n") + "\n";
const target = new URL("./AI-Quota.js", import.meta.url);
if (process.argv.includes("--check")) {
  if (read("./AI-Quota.js") !== output) throw new Error("AI-Quota.js is stale. Run node scriptable/build-ai-quota.mjs");
} else {
  writeFileSync(target, output);
}
