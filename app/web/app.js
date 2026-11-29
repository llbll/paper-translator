/* 论文翻译工具前端逻辑（无构建依赖） */
"use strict";

const $ = (sel) => document.querySelector(sel);

// ---------------- 视图切换 ----------------
document.querySelectorAll(".nav-btn").forEach((btn) => {
  btn.addEventListener("click", () => {
    document.querySelectorAll(".nav-btn").forEach((b) => b.classList.remove("active"));
    btn.classList.add("active");
    const view = btn.dataset.view;
    ["home", "tasks", "settings"].forEach((v) => {
      $(`#view-${v}`).hidden = v !== view;
    });
    if (view === "tasks" || view === "home") refreshTasks();
    if (view === "settings") loadConfig();
  });
});

function toast(msg, ms = 2600) {
  const t = $("#toast");
  t.textContent = msg;
  t.hidden = false;
  clearTimeout(t._timer);
  t._timer = setTimeout(() => (t.hidden = true), ms);
}

async function api(path, opts) {
  const resp = await fetch(path, opts);
  if (!resp.ok) {
    let msg = `HTTP ${resp.status}`;
    try { msg = (await resp.json()).detail || msg; } catch (e) { /* ignore */ }
    throw new Error(msg);
  }
  return resp.json();
}

// ---------------- 任务渲染 ----------------
const KIND_LABEL = { arxiv: "arXiv", latex: "LaTeX", pdf: "PDF" };
const STATUS_LABEL = { queued: "排队中", running: "翻译中", done: "已完成", error: "失败" };

// 最近提交的任务：完成后自动跳转对照预览页
function setPendingTask(id) {
  if (id) sessionStorage.setItem("pendingTaskId", id);
  else sessionStorage.removeItem("pendingTaskId");
}
function getPendingTask() {
  return sessionStorage.getItem("pendingTaskId");
}

function taskCard(t) {
  const el = document.createElement("div");
  el.className = "task";
  const isDone = t.status === "done";
  const isErr = t.status === "error";
  const isRunning = t.status === "running" || t.status === "queued";

  const all = t.results || [];
  const hasPdf = all.some((r) => r.kind === "pdf");

  const otherButtons = all
    .filter((r) => r.kind !== "pdf")
    .map((r) =>
      r.kind === "html"
        ? `<button class="link" data-html="${r.name}">双语对照页</button>`
        : `<button class="link" data-file="${r.name}">下载 ${r.name}</button>`
    )
    .join("");

  el.innerHTML = `
    <div class="task-head">
      <span class="badge ${t.type}">${KIND_LABEL[t.type] || t.type}</span>
      <span class="task-title">${escapeHtml(t.title)}</span>
      <span class="badge ${t.status}">${STATUS_LABEL[t.status] || t.status}</span>
      ${!isRunning ? `<button class="del" title="删除记录">✕</button>` : ""}
    </div>
    ${!isDone && !isErr ? `<div class="bar"><div style="width:${t.progress}%"></div></div>` : ""}
    <div class="task-msg">${escapeHtml(t.message || "")}</div>
    ${isErr && t.error ? `<div class="task-err">${escapeHtml(t.error)}</div>` : ""}
    ${all.length ? `<div class="task-actions">${otherButtons}
      ${hasPdf && isDone ? `<button class="link" data-view="1">打开对照预览</button>` : ""}
    </div>` : ""}
    ${t.log && t.log.length ? `
      <details class="log"><summary>日志（${t.log.length}）</summary><pre>${escapeHtml(t.log.join("\n"))}</pre></details>
    ` : ""}
  `;

  const del = el.querySelector("button.del");
  if (del) {
    del.addEventListener("click", async () => {
      try {
        await api(`/api/tasks/${t.id}`, { method: "DELETE" });
        refreshTasks();
      } catch (e) {
        toast(e.message);
      }
    });
  }

  // 打开对照预览页
  const viewBtn = el.querySelector("button.link[data-view]");
  if (viewBtn) {
    viewBtn.addEventListener("click", () => {
      location.href = `/view.html?task=${t.id}`;
    });
  }

  // 下载/对照页按钮
  el.querySelectorAll("button.link[data-html], button.link[data-file]").forEach((btn) => {
    btn.addEventListener("click", () => {
      if (btn.dataset.html) {
        window.open(`/api/tasks/${t.id}/files/${encodeURIComponent(btn.dataset.html)}`, "_blank");
      } else {
        const name = btn.dataset.file;
        const a = document.createElement("a");
        a.href = `/api/tasks/${t.id}/files/${encodeURIComponent(name)}`;
        a.download = name;
        a.click();
      }
    });
  });

  return el;
}

function escapeHtml(s) {
  return String(s).replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  })[c]);
}

function taskSig(t) {
  return JSON.stringify([
    t.status, t.progress, t.message, t.error, t.title,
    (t.results || []).map((r) => r.name),
    (t.log || []).length,
  ]);
}

// 差量渲染：数据未变的卡片原地保留（iframe 不重载），其余替换
function renderTaskList(container, list, cap) {
  const items = cap ? list.slice(0, cap) : list;
  const existing = new Map(
    [...container.querySelectorAll(".task")].map((el) => [el.dataset.tid, el])
  );
  const emptyDiv = container.querySelector(".empty");
  if (emptyDiv) emptyDiv.remove();

  if (!items.length) {
    container.innerHTML = '<div class="empty">还没有任务，去上面创建一个吧</div>';
    return;
  }

  for (const t of items) {
    const sig = taskSig(t);
    const old = existing.get(t.id);
    if (old && old.dataset.sig === sig) {
      existing.delete(t.id);
      container.appendChild(old); // 顺带纠正排序（移动节点不销毁 iframe）
      continue;
    }
    const fresh = taskCard(t);
    fresh.dataset.tid = t.id;
    fresh.dataset.sig = sig;
    if (old) {
      old.replaceWith(fresh);
      existing.delete(t.id);
    } else {
      container.appendChild(fresh);
    }
  }
  // 清理已被删除的任务卡片
  for (const [, el] of existing) el.remove();
}

async function refreshTasks() {
  try {
    const list = await api("/api/tasks");
    renderTaskList($("#recent-list"), list, 5);
    renderTaskList($("#task-list"), list);

    // 最近提交的任务完成 → 自动跳转对照预览页
    const pendingId = getPendingTask();
    if (pendingId) {
      const pt = list.find((t) => t.id === pendingId);
      if (pt && pt.status === "done") {
        setPendingTask(null);
        location.href = `/view.html?task=${pendingId}`;
        return;
      }
      if (pt && pt.status === "error") {
        setPendingTask(null);
        toast("任务失败：" + (pt.error || "").slice(0, 160), 6000);
      }
    }

    // 有活动任务时保持轮询
    const active = list.some((t) => t.status === "running" || t.status === "queued");
    if (active) {
      clearTimeout(refreshTasks._timer);
      refreshTasks._timer = setTimeout(refreshTasks, 1500);
    }
  } catch (e) {
    console.warn("刷新任务失败", e);
  }
}

// ---------------- arXiv 翻译 ----------------
$("#arxiv-go").addEventListener("click", async () => {
  const input = $("#arxiv-input");
  const source = input.value.trim();
  if (!source) { toast("请先输入 arXiv 链接或 ID"); return; }
  try {
    $("#arxiv-go").disabled = true;
    const task = await api("/api/tasks?type=arxiv&source=" + encodeURIComponent(source), { method: "POST" });
    setPendingTask(task.id);
    input.value = "";
    toast("任务已创建，完成后自动打开对照预览");
    refreshTasks();
  } catch (e) {
    toast(e.message);
  } finally {
    $("#arxiv-go").disabled = false;
  }
});
$("#arxiv-input").addEventListener("keydown", (e) => {
  if (e.key === "Enter") $("#arxiv-go").click();
});

// ---------------- 文件翻译 ----------------
const drop = $("#drop");
const fileInput = $("#file-input");
let selectedFile = null;

drop.addEventListener("click", () => fileInput.click());
drop.addEventListener("dragover", (e) => { e.preventDefault(); drop.classList.add("over"); });
drop.addEventListener("dragleave", () => drop.classList.remove("over"));
drop.addEventListener("drop", (e) => {
  e.preventDefault();
  drop.classList.remove("over");
  if (e.dataTransfer.files.length) selectFile(e.dataTransfer.files[0]);
});
fileInput.addEventListener("change", () => {
  if (fileInput.files.length) selectFile(fileInput.files[0]);
});

function selectFile(f) {
  const ok = /\.(pdf|zip|tar|gz|tgz|tex)$/i.test(f.name);
  if (!ok) { toast("仅支持 .pdf / .zip / .tar.gz / .tex"); return; }
  selectedFile = f;
  $("#file-name").textContent = `${f.name}（${(f.size / 1e6).toFixed(1)} MB）`;
  drop.hidden = true;
  $("#file-selected").hidden = false;
}

$("#file-clear").addEventListener("click", () => {
  selectedFile = null;
  fileInput.value = "";
  drop.hidden = false;
  $("#file-selected").hidden = true;
});

$("#file-go").addEventListener("click", async () => {
  if (!selectedFile) return;
  const type = /\.(pdf)$/i.test(selectedFile.name) ? "pdf" : "latex";
  const fd = new FormData();
  fd.append("file", selectedFile);
  try {
    $("#file-go").disabled = true;
    const task = await api(`/api/tasks?type=${type}`, { method: "POST", body: fd });
    setPendingTask(task.id);
    $("#file-clear").click();
    toast("任务已创建，完成后自动打开对照预览");
    refreshTasks();
  } catch (e) {
    toast(e.message);
  } finally {
    $("#file-go").disabled = false;
  }
});

// ---------------- 设置 ----------------
async function loadConfig() {
  try {
    const data = await api("/api/config");
    const cfg = data.config;
    $("#cfg-base-url").value = cfg.base_url || "";
    $("#cfg-api-key").value = "";
    setProtocol(cfg.protocol || "openai");
    // 模型下拉：先放当前已保存的模型，Key 存在则自动拉取完整列表
    setModelOptions([cfg.model || ""], cfg.model || "");
    if (cfg.api_key_set) fetchModels(true);
    $("#cfg-concurrency").value = cfg.concurrency || 6;
    $("#key-status").textContent = cfg.api_key_set
      ? `已保存 Key：${cfg.api_key}（留空则不修改）`
      : "尚未配置 API Key";
    const tt = $("#env-tectonic");
    tt.textContent = data.tectonic_ready
      ? "✓ LaTeX 编译器（Tectonic）就绪"
      : "✗ 未找到 Tectonic，LaTeX 任务无法编译 PDF —— 请运行 python scripts/setup_tectonic.py";
    tt.className = data.tectonic_ready ? "env-ok" : "env-bad";
  } catch (e) {
    toast("加载配置失败: " + e.message);
  }
}

// ---------------- 模型列表 ----------------
function setModelOptions(models, current) {
  const sel = $("#cfg-model");
  const cur = current || sel.dataset.current || sel.value || "";
  sel.dataset.current = cur;
  const list = (models || []).filter(Boolean);
  if (cur && !list.includes(cur)) list.unshift(cur);
  sel.innerHTML = "";
  list.forEach((m) => {
    const opt = document.createElement("option");
    opt.value = m;
    opt.textContent = m;
    sel.appendChild(opt);
  });
  if (cur) sel.value = cur;
}

async function fetchModels(silent = false) {
  const btn = $("#cfg-fetch-models");
  const hint = $("#model-hint");
  const body = {
    base_url: $("#cfg-base-url").value.trim(),
    protocol: currentProtocol(),
  };
  const key = $("#cfg-api-key").value.trim();
  if (key) body.api_key = key;
  try {
    btn.disabled = true;
    btn.textContent = "获取中…";
    const res = await api("/api/models", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    setModelOptions(res.models);
    hint.textContent = `✓ 已获取 ${res.models.length} 个可用模型`;
    return true;
  } catch (e) {
    hint.textContent = "获取失败：请确认 API Key 已填写且有效，或手动保存后再试";
    if (!silent) toast(e.message);
    return false;
  } finally {
    btn.disabled = false;
    btn.textContent = "⟳ 获取模型列表";
  }
}

$("#cfg-fetch-models").addEventListener("click", () => fetchModels(false));

// ---------------- 协议选择 ----------------
function currentProtocol() {
  const active = document.querySelector("#cfg-protocol .proto.active");
  return active ? active.dataset.proto : "openai";
}

function setProtocol(proto) {
  document.querySelectorAll("#cfg-protocol .proto").forEach((b) => {
    b.classList.toggle("active", b.dataset.proto === proto);
  });
}

document.querySelectorAll("#cfg-protocol .proto").forEach((btn) => {
  btn.addEventListener("click", () => setProtocol(btn.dataset.proto));
});

$("#cfg-save").addEventListener("click", async () => {
  const patch = {
    base_url: $("#cfg-base-url").value.trim(),
    model: $("#cfg-model").value || $("#cfg-model").dataset.current || "",
    protocol: currentProtocol(),
    concurrency: parseInt($("#cfg-concurrency").value, 10) || 6,
  };
  const key = $("#cfg-api-key").value.trim();
  if (key) patch.api_key = key;
  try {
    await api("/api/config", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(patch),
    });
    toast("设置已保存");
    loadConfig();
  } catch (e) {
    toast("保存失败: " + e.message);
  }
});

$("#cfg-test").addEventListener("click", async () => {
  const r = $("#cfg-test-result");
  r.textContent = "测试中…";
  try {
    const res = await api("/api/config/test", { method: "POST" });
    r.textContent = res.ok ? `✓ 连接成功（模型回复: ${res.reply}）` : `✗ 失败: ${res.error}`;
  } catch (e) {
    r.textContent = "✗ " + e.message;
  }
});

// ---------------- 启动 ----------------
refreshTasks();
