#!/usr/bin/env node

import { readFileSync } from "node:fs";
import { resolve } from "node:path";

const target = process.argv[2];
if (!target) {
  console.error("用法：node scripts/validate-report.mjs <report.html>");
  process.exit(2);
}

const html = readFileSync(resolve(target), "utf8");
const scripts = [...html.matchAll(/<script([^>]*)>([\s\S]*?)<\/script>/g)].map((match) => ({
  attributes: match[1],
  source: match[2],
}));
const jsonScripts = scripts.filter((item) => /type=["']application\/json["']/.test(item.attributes));
if (!jsonScripts.length) throw new Error("报告必须包含内联 JSON");
for (const script of jsonScripts) JSON.parse(script.source);

const externalAssets = [
  ...html.matchAll(/<script[^>]+src=["']https?:/gi),
  ...html.matchAll(/<link[^>]+href=["']https?:/gi),
];
if (externalAssets.length) throw new Error("报告包含外部脚本或样式资源");
if (!/@media\s*\(max-width:\s*\d+px\)/.test(html)) {
  throw new Error("报告缺少移动端断点");
}

if (html.includes('id="modelData"')) {
  if (!html.includes('class="checks"')) throw new Error("训练报告缺少晋级检查");
  if (!html.includes("<table>")) throw new Error("训练报告缺少滚动验证表");
  if (!html.includes('class="state ')) throw new Error("训练报告缺少晋级状态");
  console.log("训练报告内联 JSON、离线资源和响应式结构检查通过");
} else {
  const executable = scripts.filter(
    (item) => !/type=["']application\/json["']/.test(item.attributes),
  );
  if (!executable.length) throw new Error("每日报告必须包含内联渲染脚本");
  new Function(executable.at(-1).source);
  if (!html.includes('id="matchList"')) throw new Error("报告缺少赛单容器");
  if (!html.includes('data-tab="prices"')) throw new Error("报告缺少概率与价格页签");
  if (!html.includes('class="match-dialog"')) throw new Error("报告缺少单场详情抽屉");
  console.log("HTML 内联 JSON、JavaScript、离线资源和响应式结构检查通过");
}
