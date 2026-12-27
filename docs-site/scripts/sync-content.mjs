import { cp, mkdir, readdir, readFile, rm, writeFile } from "node:fs/promises";
import { existsSync } from "node:fs";
import { spawnSync } from "node:child_process";
import path from "node:path";
import { fileURLToPath } from "node:url";

const siteRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const repoRoot = path.resolve(siteRoot, "..");
const docsSource = path.join(repoRoot, "docs");
const contentRoot = path.join(siteRoot, "src", "content", "docs");
const publicRoot = path.join(siteRoot, "public");
const assetsSource = path.join(docsSource, "assets");
const assetsTarget = path.join(publicRoot, "assets");
const base = "/mail-rag";

function rewriteLinks(markdown) {
  return markdown
    .replace(
      /\]\((?!https?:|#|\/)([^)\s]*?)assets\/([^)\s]+)\)/g,
      (_, _prefix, file) => `](${base}/assets/${file})`,
    )
    .replace(
      /\]\((?!https?:|#|\/)([^)\s]+?)\.md(#[^)]*)?\)/g,
      (_, slug, anchor = "") => `](${base}/${slug.replace(/^docs\//, "")}/${anchor})`,
    );
}

function plainYaml(fields) {
  const lines = ["---"];
  for (const [key, value] of Object.entries(fields)) {
    if (typeof value === "string") {
      lines.push(`${key}: ${JSON.stringify(value)}`);
    } else {
      lines.push(`${key}: ${value}`);
    }
  }
  lines.push("---", "");
  return lines.join("\n");
}

function indexFrontmatter() {
  return `---
title: "Mail RAG"
description: "Local Gmail archive, search, and review-first cleanup assistant."
template: splash
hero:
  tagline: Import Gmail into a local archive, search it, and review cleanup before anything changes in Gmail.
  actions:
    - text: Set up Mail RAG
      link: ${base}/setup/
      icon: right-arrow
    - text: Search and review
      link: ${base}/search-and-triage/
      variant: minimal
---

`;
}

function transformIndex(markdown) {
  // Starlight has no Material "grid cards" component; drop the wrapper and
  // keep the Markdown list of guide links.
  return markdown
    .replace(/^<div[^>]*>\s*$/gm, "")
    .replace(/^<\/div>\s*$/gm, "");
}

async function main() {
  await rm(contentRoot, { recursive: true, force: true });
  await mkdir(contentRoot, { recursive: true });

  if (existsSync(assetsSource)) {
    await mkdir(publicRoot, { recursive: true });
    await rm(assetsTarget, { recursive: true, force: true });
    await cp(assetsSource, assetsTarget, { recursive: true });
  }

  const files = (await readdir(docsSource)).filter((name) => name.endsWith(".md"));
  for (const name of files.sort()) {
    if (name === "reference.md") continue;
    let body = await readFile(path.join(docsSource, name), "utf8");
    const titleMatch = body.match(/^#\s+(.+?)\s*$/m);
    const title = titleMatch ? titleMatch[1].trim() : name.replace(/\.md$/, "");
    if (titleMatch) {
      body = body.replace(titleMatch[0], "").replace(/^\s+/, "");
    }
    body = rewriteLinks(body);
    let header;
    if (name === "index.md") {
      body = transformIndex(body);
      header = indexFrontmatter();
    } else {
      header = plainYaml({ title, description: `${title} — Mail RAG documentation.` });
    }
    await writeFile(path.join(contentRoot, name), header + body, "utf8");
  }

  const python = process.env.PYTHON ?? "python3";
  const result = spawnSync(
    python,
    [
      path.join(siteRoot, "scripts", "generate-reference.py"),
      path.join(repoRoot, "src", "mail_rag"),
      path.join(contentRoot, "reference"),
    ],
    { stdio: "inherit" },
  );
  if (result.status !== 0) {
    throw new Error("generate-reference.py failed");
  }
  console.log(`Synced ${files.length - 1} guide pages and generated the API reference.`);
}

await main();
