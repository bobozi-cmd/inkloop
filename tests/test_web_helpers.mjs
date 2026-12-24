import assert from "node:assert/strict";
import test from "node:test";

import {
  collectImageArtifactMap,
  isImagePath,
  isSafeHref,
  normalizeRelativePath,
} from "../src/inkloop/web/js/markdown.js";
import { formatBytes, guessArtifactIcon, parseDelimited } from "../src/inkloop/web/js/viewer.js";

test("normalizeRelativePath resolves project-relative and basePath-relative paths safely", () => {
  assert.equal(normalizeRelativePath("docs/arch.svg"), "docs/arch.svg");
  assert.equal(normalizeRelativePath("./docs/arch.svg?v=1#top"), "docs/arch.svg");
  assert.equal(normalizeRelativePath("./img.png", "docs/design/spec.md"), "docs/design/img.png");
  assert.equal(normalizeRelativePath("../architecture/n01.svg", "docs/design/spec.md"), "docs/architecture/n01.svg");
  assert.equal(normalizeRelativePath("../../etc/passwd", "docs/spec.md"), null);
  assert.equal(normalizeRelativePath("/etc/passwd"), null);
  assert.equal(normalizeRelativePath("https://example.com/a.png"), null);
  assert.equal(normalizeRelativePath("javascript:alert(1)"), null);
});

test("collectImageArtifactMap indexes only attached image artifacts", () => {
  const task = {
    artifacts: [
      { id: "A-01", location: "docs/arch.svg" },
      { id: "A-02", location: "docs/design.md" },
      { id: "A-03", location: "https://example.com/pic.png" },
    ],
    nodes: [
      {
        id: "N-01",
        artifacts: [{ id: "A-04", location: "assets/screen.png" }],
      },
    ],
  };
  const map = collectImageArtifactMap(task);
  assert.equal(map.get("docs/arch.svg")?.id, "A-01");
  assert.equal(map.get("assets/screen.png")?.id, "A-04");
  assert.equal(map.has("docs/design.md"), false);
  assert.equal(map.size, 2);
});

test("isSafeHref and isImagePath reject dangerous schemes", () => {
  assert.equal(isSafeHref("https://github.com/bobozi-cmd/inkloop"), true);
  assert.equal(isSafeHref("http://127.0.0.1:7842/"), true);
  assert.equal(isSafeHref("mailto:dev@example.com"), true);
  assert.equal(isSafeHref("#section-1"), true);
  assert.equal(isSafeHref("javascript:alert(1)"), false);
  assert.equal(isSafeHref("data:text/html,<script>alert(1)</script>"), false);
  assert.equal(isSafeHref("vbscript:msgbox(1)"), false);

  assert.equal(isImagePath("docs/diagram.SVG"), true);
  assert.equal(isImagePath("docs/notes.md"), false);
  assert.equal(isImagePath("https://example.com/a.png"), false);
});

test("parseDelimited parses CSV and TSV including quotes and multiline cells", () => {
  const csv = 'name,note,score\n"Alice","line1\nline2",98\n"Bob ""B""","a,b",100\n';
  const rows = parseDelimited(csv, ",");
  assert.deepEqual(rows, [
    ["name", "note", "score"],
    ["Alice", "line1\nline2", "98"],
    ['Bob "B"', "a,b", "100"],
  ]);

  const tsv = "k\tv\r\np50\t12ms\r\n";
  assert.deepEqual(parseDelimited(tsv, "\t"), [
    ["k", "v"],
    ["p50", "12ms"],
  ]);
});

test("formatBytes and guessArtifactIcon handle common file types", () => {
  assert.equal(formatBytes(512), "512 B");
  assert.equal(formatBytes(2048), "2.0 KB");
  assert.equal(formatBytes(3 * 1024 * 1024), "3.00 MB");
  assert.equal(guessArtifactIcon("https://example.com"), "external");
  assert.equal(guessArtifactIcon("docs/arch.svg"), "img");
  assert.equal(guessArtifactIcon("docs/design.md"), "doc");
  assert.equal(guessArtifactIcon("data/bench.csv"), "table");
  assert.equal(guessArtifactIcon("src/app.py"), "code");
  assert.equal(guessArtifactIcon("archive.bin"), "file");
});
