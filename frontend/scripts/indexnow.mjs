// Check a build by default, or use --live to verify the public website without submitting.
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import { setTimeout as delay } from "node:timers/promises";
import { fileURLToPath } from "node:url";

const root = fileURLToPath(new URL("../../", import.meta.url));
const read = path => readFileSync(root + path, "utf8").replaceAll("\r\n", "\n");
const origin = read("frontend/src/config/brand.ts").match(/SITE_URL = "(https:\/\/[^"]+)"/)[1];
const host = new URL(origin).hostname;
// Public proof of ownership, served at the root of the same host.
const key = "6999b8dd258f438aabf25d797b436480";
const submit = process.argv.includes("--submit");
const live = submit || process.argv.includes("--live");
const git = args => execFileSync("git", args, { cwd: root, encoding: "utf8" }).trim().split("\n");
const base = process.env.BASE_COMMIT;
if (submit) assert.match(base ?? "", /^[a-f0-9]{40}$/);
const files = submit
  ? git(["diff", "--name-only", "--diff-filter=ACMR", base, "HEAD", "--", "frontend"])
  : ["frontend/index.html", ...git(["ls-files", "--cached", "--others", "--exclude-standard", "frontend/*/index.html"])];
const pages = [...new Set(files)].filter(file => /^frontend\/([a-z0-9-]+\/)?index\.html$/.test(file))
  .map(file => ({
    path: file.slice("frontend".length, -"index.html".length),
    revision: createHash("sha256").update(read(file)).digest("hex"),
  }));
if (!pages.length) process.exit(0);

function builtFile(path) {
  return read("frontend/dist" + path + (path.endsWith("/") ? "index.html" : ""));
}

async function publicFile(path) {
  const response = await fetch(origin + path, {
    redirect: "error", signal: AbortSignal.timeout(12000),
    headers: { "User-Agent": "HumblePawn-Publication-Check/1.0 (+" + origin + "/)" },
  });
  if (response.status === 403) throw new RunnerDenied(path + " returned HTTP 403");
  assert.equal(response.status, 200, path + " returned HTTP " + response.status);
  return response.text();
}

class RunnerDenied extends Error {}

async function verify(resource) {
  const xml = await resource("/sitemap.xml");
  const locations = [...xml.matchAll(/<loc>([^<]+)<\/loc>/g)].map(match => match[1]);
  assert.equal(new Set(locations).size, locations.length);
  for (const { path, revision } of pages) {
    const url = origin + path;
    assert.ok(locations.includes(url), "Missing sitemap URL " + url);
    const html = await resource(path);
    assert.ok(html.includes(`name="page-revision" content="${revision}"`), "Waiting for release of " + path);
    assert.ok(html.includes(`rel="canonical" href="${url}"`), "Canonical mismatch " + path);
    assert.doesNotMatch(html, /noindex|\{\{\w+\}\}/i, "Unindexable or unrendered HTML " + path);
    assert.equal(html.match(/<h1\b/g)?.length, 1);
    const graph = JSON.parse(html.match(/<script type="application\/ld\+json">([\s\S]*?)<\/script>/)[1]);
    assert.ok(graph["@graph"].some(item => item.url === url));
    for (const [, target] of html.matchAll(/<a [^>]*href="(\/[^"]*)"/g)) {
      assert.ok(locations.includes(origin + target.split("#")[0]), "Broken page link " + target);
    }
  }
  // Wait for the new release before requesting cacheable proof files from the CDN.
  assert.equal((await resource("/" + key + ".txt")).trim(), key, "IndexNow ownership file");
  assert.ok((await resource("/robots.txt")).includes("Sitemap: " + origin + "/sitemap.xml"), "Missing sitemap in robots.txt");
}
for (let attempt = 1; ; attempt++) {
  try {
    await verify(live ? publicFile : builtFile);
    break;
  } catch (error) {
    if (error instanceof RunnerDenied && submit && process.argv.includes("--allow-build-fallback")) {
      // The CDN can deny GitHub-hosted runners while allowing search crawlers.
      // Never relax the CDN or send URLs outside the checked production sitemap.
      await verify(builtFile);
      console.warn("::warning::Live check denied. Using the verified main build after a deployment delay.");
      await delay(240000);
      break;
    }
    if (!submit || attempt === 35) throw error;
    console.log("Waiting for public deployment", attempt, error.message.split("\n")[0].slice(0, 180));
    await delay(20000);
  }
}
console.log("Verified", pages.map(page => page.path));
if (submit) {
  const response = await fetch("https://api.indexnow.org/indexnow", {
    method: "POST",
    headers: { "Content-Type": "application/json; charset=utf-8" },
    body: JSON.stringify({ host, key, urlList: pages.map(page => origin + page.path) }),
    signal: AbortSignal.timeout(20000),
  });
  assert.ok([200, 202].includes(response.status), "IndexNow HTTP " + response.status);
  console.log("IndexNow HTTP", response.status);
}
