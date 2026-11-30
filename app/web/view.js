/* 独立对照预览页：PDF.js canvas 渲染（原文 / 译文 / 中英文分屏 + 同步滚动 + 内容页对齐 + 缩放） */
"use strict";

import * as pdfjsLib from "./pdfjs/pdf.min.js";

pdfjsLib.GlobalWorkerOptions.workerSrc = "./pdfjs/pdf.worker.min.js";

const $ = (sel) => document.querySelector(sel);
const taskId = new URLSearchParams(location.search).get("task");
const state = {
  zh: null, orig: null, mode: null,
  zoom: { zh: 1, orig: 1, dual: 1 },
  mapping: null,          // { zhToOrig: [dstIdx0based...], origToZh: [...] }
  mappingComputing: false,
};

let syncOn = true;

function toast(msg, ms = 2600) {
  const t = $("#toast");
  t.textContent = msg;
  t.hidden = false;
  clearTimeout(t._timer);
  t._timer = setTimeout(() => (t.hidden = true), ms);
}

function fileUrl(name) {
  return `/api/tasks/${taskId}/files/${encodeURIComponent(name)}`;
}

// ---------------- PDF 阅读面板 ----------------
class Reader {
  constructor(container) {
    this.container = container;   // 滚动容器
    this.pagesEl = container.querySelector(".pages");
    this.url = null;
    this.doc = null;
    this.slots = [];
    this.fitScale = 1;
    this.zoom = 1;
    this.io = new IntersectionObserver(
      (entries) => {
        for (const en of entries) {
          if (en.isIntersecting) this.renderPage(Number(en.target.dataset.page));
        }
      },
      { root: this.container, rootMargin: "600px 0px" }
    );
  }

  async load() {
    if (this.doc || !this.url) return;
    this.doc = await pdfjsLib.getDocument(this.url).promise;
    await this.layout();
  }

  // 计算适配缩放并重建页面占位（懒渲染交给 IntersectionObserver）
  async layout() {
    if (!this.doc || this.container.clientWidth === 0) return;
    const n = this.doc.numPages;
    const p1 = await this.doc.getPage(1);
    const base = p1.getViewport({ scale: 1 });
    this.fitScale = Math.max(0.3, (this.container.clientWidth - 28) / base.width);
    this.scale = this.fitScale * this.zoom;

    this.pagesEl.innerHTML = "";
    this.slots = [];
    this.renderedSet = new Set();
    for (let i = 1; i <= n; i++) {
      const page = await this.doc.getPage(i);
      const vp = page.getViewport({ scale: this.scale });
      const slot = document.createElement("div");
      slot.className = "page-slot";
      slot.dataset.page = i;
      // 缩放直接作用于槽宽：canvas 宽 100% 随之缩放
      slot.style.width = Math.round(vp.width) + "px";
      slot.style.height = Math.round(vp.height) + "px";
      const ph = document.createElement("div");
      ph.className = "page-ph";
      ph.style.height = vp.height + "px";
      ph.textContent = `${i} / ${n}`;
      slot.appendChild(ph);
      this.pagesEl.appendChild(slot);
      this.slots.push(slot);
      this.io.observe(slot);
    }
  }

  async renderPage(i) {
    if (!this.doc || this.renderedSet.has(i)) return;
    this.renderedSet.add(i);
    try {
      const page = await this.doc.getPage(i);
      const vp = page.getViewport({ scale: this.scale });
      const slot = this.slots[i - 1];
      const canvas = document.createElement("canvas");
      canvas.width = vp.width;
      canvas.height = vp.height;
      await page.render({ canvasContext: canvas.getContext("2d"), viewport: vp }).promise;
      slot.replaceChildren(canvas);
    } catch (e) {
      this.renderedSet.delete(i);
    }
  }

  // 缩放后重排版：保持当前阅读位置
  async relayout() {
    if (!this.doc) return;
    const pos = this.pageFraction();
    await this.layout();
    const slot = this.slots[Math.min(pos.i, this.slots.length - 1)];
    if (slot) this.scrollTo(slot.offsetTop + pos.frac * slot.offsetHeight);
  }

  goToPage(i) {
    const slot = this.slots[Math.min(i, this.slots.length) - 1];
    if (slot) this.scrollTo(slot.offsetTop);
  }

  // 程序化滚动：设置 scrollTop 并登记，使由此触发的 scroll 事件不被当作用户操作回传
  scrollTo(top) {
    if (Math.abs(this.container.scrollTop - top) < 2) return false;
    markProgrammatic(this);
    this.container.scrollTop = top;
    return true;
  }

  pageFraction() {
    const y = this.container.scrollTop + 2;
    for (let i = 0; i < this.slots.length; i++) {
      const top = this.slots[i].offsetTop;
      const h = this.slots[i].offsetHeight;
      if (y < top + h || i === this.slots.length - 1) {
        const frac = Math.min(1, Math.max(0, (y - top) / Math.max(h, 1)));
        return { i, frac };
      }
    }
    return { i: 0, frac: 0 };
  }

  // 把本面板滚动到与 src 面板对应的位置（map = src 页索引 → 本面板页索引）
  // 返回是否真的滚动了（用于同步闭环判断，避免互相触发的死循环）
  alignFrom(src, map) {
    const { i, frac } = src.pageFraction();
    let j = i;
    if (map && map.length) j = map[Math.min(i, map.length - 1)];
    j = Math.min(Math.max(j, 0), this.slots.length - 1);
    const slot = this.slots[j];
    if (!slot) return false;
    return this.scrollTo(slot.offsetTop + frac * slot.offsetHeight);
  }
}

// 面板实例：单栏（全宽）+ 分屏（半宽，左中文右英文）
const dualPanes = document.querySelectorAll("#panel-dual .reader-pane");
const readers = {
  zh: new Reader($("#panel-zh")),
  orig: new Reader($("#panel-orig")),
  dualZh: new Reader(dualPanes[0]),
  dualOrig: new Reader(dualPanes[1]),
};

// ---------------- 中英页面对齐（基于每页文本 token 的单调最优映射） ----------------
function tokensOf(textContent) {
  let text = "";
  for (const it of textContent.items) text += it.str + " ";
  const counts = new Map();
  for (const m of text.toLowerCase().matchAll(/[a-z][a-z0-9\-]+|\d+/g)) {
    counts.set(m[0], (counts.get(m[0]) || 0) + 1);
  }
  return counts;
}

function tokenSim(a, b) {
  let s = 0;
  const [small, big] = a.size < b.size ? [a, b] : [b, a];
  for (const [t, c] of small) {
    const o = big.get(t);
    if (o) s += Math.min(c, o);
  }
  return s;
}

// 返回 srcToDst[0based src 页] = 0based dst 页（单调不减，全局最优 DP）
async function buildPageMapping(srcDoc, dstDoc) {
  const m = srcDoc.numPages, n = dstDoc.numPages;
  const S = [], T = [];
  for (let i = 1; i <= m; i++) S.push(tokensOf(await (await srcDoc.getPage(i)).getTextContent()));
  for (let j = 1; j <= n; j++) T.push(tokensOf(await (await dstDoc.getPage(j)).getTextContent()));

  const sim = (i, j) => tokenSim(S[i], T[j]);
  // dp[i][j] = 译文页 i 对齐到原文页 j 的最优总分（允许 j 不减、可多对一）
  let dp = Array.from({ length: n }, (_, j) => sim(0, j));
  const back = [];
  for (let i = 1; i < m; i++) {
    const ndp = new Array(n), nb = new Array(n);
    let best = -Infinity, bestJ = 0;
    for (let j = 0; j < n; j++) {
      if (dp[j] > best) { best = dp[j]; bestJ = j; }
      ndp[j] = best + sim(i, j);
      nb[j] = bestJ;
    }
    dp = ndp;
    back.push(nb);
  }
  let j = 0;
  for (let k = 1; k < n; k++) if (dp[k] > dp[j]) j = k;
  const map = new Array(m).fill(0);
  for (let i = m - 1; i >= 1; i--) { map[i] = j; j = back[i - 1][j]; }
  map[0] = j;
  return map;
}

async function ensureMapping() {
  if (state.mapping || state.mappingComputing) return state.mapping;
  if (!readers.dualZh.doc || !readers.dualOrig.doc) return null;
  state.mappingComputing = true;
  try {
    toast("正在计算中英页面对齐…");
    const [zhToOrig, origToZh] = await Promise.all([
      buildPageMapping(readers.dualZh.doc, readers.dualOrig.doc),
      buildPageMapping(readers.dualOrig.doc, readers.dualZh.doc),
    ]);
    state.mapping = { zhToOrig, origToZh };
    return state.mapping;
  } finally {
    state.mappingComputing = false;
  }
}

// ---------------- 同步滚动（映射页对齐 + 页内比例） ----------------
// 程序化滚动引发的 scroll 事件标记：事件到达时若该面板正在被程序化滚动，直接忽略。
// （不能用时序锁：scrollTop 赋值后 scroll 事件是异步派发的，rAF 解锁太早会漏过）
const programmatic = new WeakMap(); // container → 剩余待忽略的 scroll 事件数

function markProgrammatic(reader) {
  programmatic.set(reader.container, (programmatic.get(reader.container) || 0) + 1);
}

function bindSync(srcReader, dstReader, getMap) {
  srcReader.container.addEventListener("scroll", () => {
    // 本次 scroll 由程序对齐触发 → 不是用户操作，不回传
    const pending = programmatic.get(srcReader.container) || 0;
    if (pending > 0) {
      programmatic.set(srcReader.container, pending - 1);
      return;
    }
    if (!syncOn || !dstReader.doc || !srcReader.doc) return;
    if (dstReader.alignFrom(srcReader, getMap())) markProgrammatic(dstReader);
  }, { passive: true });
}
bindSync(readers.dualZh, readers.dualOrig, () => state.mapping?.zhToOrig);
bindSync(readers.dualOrig, readers.dualZh, () => state.mapping?.origToZh);

$("#sync-btn").addEventListener("click", () => {
  syncOn = !syncOn;
  $("#sync-btn").classList.toggle("on", syncOn);
  toast(syncOn ? "同步滚动：开" : "同步滚动：关");
});

// 一键对齐：以译文当前位置为准，把英文页面对齐过去
$("#align-btn").addEventListener("click", async () => {
  if (state.mode !== "dual" || !readers.dualZh.doc || !readers.dualOrig.doc) return;
  const map = (await ensureMapping())?.zhToOrig;
  const { i, frac } = readers.dualZh.pageFraction();
  let j = i;
  if (map && map.length) j = map[Math.min(i, map.length - 1)];
  const slot = readers.dualOrig.slots[Math.min(j, readers.dualOrig.slots.length - 1)];
  if (slot) readers.dualOrig.scrollTo(slot.offsetTop + frac * slot.offsetHeight);
  toast(`已对齐：译文第 ${i + 1} 页 ↔ 原文第 ${j + 1} 页`);
});

// ---------------- 缩放（作用于当前模式的面板） ----------------
function activeReaders() {
  if (state.mode === "dual") return [readers.dualZh, readers.dualOrig];
  const r = readerFor(state.mode);
  return r ? [r] : [];
}

function readerFor(mode) {
  if (mode === "zh") return readers.zh;
  if (mode === "orig") return readers.orig;
  return null;
}

async function applyZoom(z) {
  z = Math.min(3, Math.max(0.4, z));
  state.zoom[state.mode] = z;
  $("#zoom-label").textContent = Math.round(z * 100) + "%";
  for (const r of activeReaders()) {
    r.zoom = z;
    await r.relayout();
  }
}

$("#zoom-in").addEventListener("click", () => applyZoom(state.zoom[state.mode] * 1.2));
$("#zoom-out").addEventListener("click", () => applyZoom(state.zoom[state.mode] / 1.2));
$("#zoom-fit").addEventListener("click", () => applyZoom(1));

// ---------------- 模式切换 ----------------
function setMode(mode) {
  state.mode = mode;
  document.querySelectorAll("#mode-tabs .mode-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.mode === mode);
  });
  $("#panel-zh").hidden = mode !== "zh";
  $("#panel-orig").hidden = mode !== "orig";
  $("#panel-dual").hidden = mode !== "dual";
  $("#align-btn").hidden = mode !== "dual";
  $("#zoom-label").textContent = Math.round((state.zoom[mode] || 1) * 100) + "%";

  if (mode === "dual") {
    Promise.all([readers.dualZh.load(), readers.dualOrig.load()]).then(() => ensureMapping());
  } else {
    const r = readerFor(mode);
    if (r && !r.doc) r.load();
  }
}

// ---------------- 任务信息加载 ----------------
async function load() {
  const status = $("#load-status");
  if (!taskId) {
    status.textContent = "缺少任务参数，请从任务列表进入";
    return;
  }
  let t;
  try {
    t = await (await fetch(`/api/tasks/${taskId}`)).json();
    if (t.detail) throw new Error(t.detail);
  } catch (e) {
    status.textContent = "任务不存在: " + e.message;
    return;
  }

  $("#doc-title").textContent = t.title || taskId;
  document.title = (t.title || "对照预览").slice(0, 50);

  const pdfs = (t.results || []).filter((r) => r.kind === "pdf");
  state.zh = pdfs.find((r) => /中文译文|mono/.test(r.name)) || null;
  state.orig = pdfs.find((r) => /原文/.test(r.name)) || null;

  $("#extra-links").innerHTML = (t.results || [])
    .filter((r) => r.kind !== "pdf")
    .map((r) =>
      r.kind === "html"
        ? `<a href="${fileUrl(r.name)}" target="_blank">双语对照页</a>`
        : `<a href="${fileUrl(r.name)}" download>下载 ${r.name}</a>`
    )
    .join("");

  const tabs = $("#mode-tabs");
  if (!state.zh && !state.orig) {
    const err = t.status === "error" ? (t.error || "任务失败") : "该任务没有 PDF 产物";
    status.textContent = err;
    if (t.status === "running" || t.status === "queued") {
      status.textContent = "任务尚未完成，页面将在完成后自动刷新…";
      setTimeout(() => location.reload(), 4000);
    }
    return;
  }

  tabs.hidden = false;
  status.hidden = true;
  tabs.querySelectorAll(".mode-btn").forEach((b) => {
    const m = b.dataset.mode;
    if (m === "orig" && !state.orig) b.hidden = true;
    if (m === "zh" && !state.zh) b.hidden = true;
    if (m === "dual" && !(state.zh && state.orig)) b.hidden = true;
    b.addEventListener("click", () => setMode(m));
  });

  readers.zh.url = state.zh ? fileUrl(state.zh.name) : null;
  readers.orig.url = state.orig ? fileUrl(state.orig.name) : null;
  readers.dualZh.url = readers.zh.url;
  readers.dualOrig.url = readers.orig.url;

  $("#sync-btn").classList.add("on");
  setMode(state.zh ? "zh" : "orig");
}

// 窗口尺寸变化：重排版可见面板（防抖，保持位置）
let resizeTimer = null;
window.addEventListener("resize", () => {
  clearTimeout(resizeTimer);
  resizeTimer = setTimeout(() => {
    for (const r of activeReaders()) r.relayout();
  }, 300);
});

// 任务重跑后自动刷新
setInterval(() => {
  if (state.zh || state.orig) return;
  const status = $("#load-status");
  if (status && /自动刷新/.test(status.textContent)) load();
}, 4000);

load();
