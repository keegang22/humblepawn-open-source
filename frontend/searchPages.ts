import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import type { Plugin } from "vite";
import {
  APP_NAME, SITE_URL, HOME_HEADING, HOME_TITLE, HOME_DESCRIPTION, GUIDE_PATH, PGN_PATH, PUZZLES_PATH,
  MINIMUM_AGE, NON_AFFILIATION_NOTICE,
} from "./src/config/brand.ts";

const home = SITE_URL + "/";
const pages = [
  { path: "/", title: HOME_TITLE, description: HOME_DESCRIPTION },
  {
    path: GUIDE_PATH, title: "How to Analyze a Game With an AI Chess Coach",
    description: "Use Stockfish to find turning points in your chess games. Get move explanations, test alternatives on the board and practice decisions with Active Recall.",
  },
  {
    path: PGN_PATH, title: "Stockfish Chess Analysis for PGN, Chess.com and Lichess",
    description: "Analyze a PGN with Stockfish 19 or import a finished game from Chess.com or Lichess. Compare accuracy, winning chances and critical moves without an AI key.",
  },
  {
    path: PUZZLES_PATH, title: "Personalized Chess Puzzles From Your Games",
    description: "Practice positions from your saved chess games. Compare your move with the engine’s choice and revisit mistakes with spaced repetition in HumblePawn.",
  },
];
export const pageInputs = pages.map(page => page.path.slice(1) + "index.html");

export function searchPages(): Plugin {
  return {
    name: "search-pages",
    transformIndexHtml(html, context) {
      const path = context.path.replace(/index\.html$/, "");
      const page = pages.find(item => item.path === path);
      if (!page) return html;
      const url = SITE_URL + path;
      const article = path !== "/";
      const title = article ? page.title + " | " + APP_NAME : HOME_TITLE;
      const description = page.description;
      const image = SITE_URL + "/humblepawn-share.png";
      // A release marker lets IndexNow wait for the new HTML on the public host.
      const source = readFileSync(context.filename, "utf8").replaceAll("\r\n", "\n");
      const revision = createHash("sha256").update(source).digest("hex");
      const schema = article
        ? { "@graph": [
            { "@type": "Article", headline: page.title, description, url, image,
              isPartOf: { "@id": home + "#site" }, mainEntityOfPage: url },
            { "@type": "BreadcrumbList", itemListElement: [
              { "@type": "ListItem", position: 1, name: APP_NAME, item: home },
              { "@type": "ListItem", position: 2, name: page.title, item: url },
            ] },
          ] }
        : { "@graph": [
            { "@type": "WebSite", "@id": home + "#site", name: APP_NAME, url: home },
            { "@type": "WebApplication", name: APP_NAME, url: home, description, image,
              applicationCategory: "EducationalApplication", operatingSystem: "Any",
              browserRequirements: "Requires JavaScript and WebAssembly" },
          ] };
      return {
        html: html.replaceAll("{{brand}}", APP_NAME).replaceAll("{{heading}}", HOME_HEADING)
          .replaceAll("{{description}}", HOME_DESCRIPTION).replaceAll("{{guide}}", GUIDE_PATH)
          .replaceAll("{{pgn}}", PGN_PATH).replaceAll("{{puzzles}}", PUZZLES_PATH)
          .replaceAll("{{age}}", String(MINIMUM_AGE)).replaceAll("{{disclaimer}}", NON_AFFILIATION_NOTICE),
        tags: [
          { tag: "title", children: title.replaceAll("&", "&amp;") },
          { tag: "link", attrs: { rel: "canonical", href: url } },
          { tag: "link", attrs: { rel: "icon", href: "/favicon.svg", type: "image/svg+xml" } },
          { tag: "meta", attrs: { name: "description", content: description } },
          { tag: "meta", attrs: { name: "page-revision", content: revision } },
          { tag: "meta", attrs: { name: "twitter:card", content: "summary_large_image" } },
          ...Object.entries({
            "og:title": title, "og:description": description, "og:site_name": APP_NAME,
            "og:url": url, "og:type": article ? "article" : "website",
            "og:image": image, "og:image:width": "1200", "og:image:height": "630",
            "og:image:alt": APP_NAME + " AI chess coach and Stockfish analysis",
          }).map(([property, content]) => ({ tag: "meta", attrs: { property, content } })),
          { tag: "script", attrs: { type: "application/ld+json" },
            children: JSON.stringify({ "@context": "https://schema.org", ...schema }) },
        ].map(tag => ({ ...tag, injectTo: "head" as const })),
      };
    },
    generateBundle() {
      this.emitFile({
        type: "asset", fileName: "robots.txt",
        source: `User-agent: *\nAllow: /\nDisallow: /api/\n\nSitemap: ${home}sitemap.xml\n`,
      });
      this.emitFile({
        type: "asset", fileName: "sitemap.xml",
        source: `<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
${pages.map(page => "  <url><loc>" + SITE_URL + page.path + "</loc></url>").join("\n")}
</urlset>\n`,
      });
    },
  };
}
