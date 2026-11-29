/* 论文翻译助手：arXiv 页面注入「中文翻译」按钮 */
"use strict";

const LOCAL_API = "http://127.0.0.1:8900";

function extractArxivId() {
  const m = location.href.match(
    /arxiv\.org\/(?:abs|pdf|html)\/([0-9]{4}\.[0-9]{4,5})(v\d+)?/
  );
  if (m) return m[1] + (m[2] || "");
  const legacy = location.href.match(/arxiv\.org\/(?:abs|pdf)\/([a-z\-]+\/\d{7})/i);
  return legacy ? legacy[1] : null;
}

function makeButton() {
  const btn = document.createElement("button");
  btn.textContent = "🌐 中文全文翻译";
  Object.assign(btn.style, {
    position: "fixed", right: "24px", bottom: "24px", zIndex: "999999",
    padding: "10px 18px", borderRadius: "24px", border: "none",
    background: "#2563eb", color: "#fff", fontSize: "14px",
    cursor: "pointer", boxShadow: "0 4px 14px rgba(0,0,0,.3)",
    fontFamily: "Microsoft YaHei, sans-serif",
  });
  btn.addEventListener("mouseenter", () => (btn.style.background = "#1d4ed8"));
  btn.addEventListener("mouseleave", () => (btn.style.background = "#2563eb"));
  return btn;
}

async function submitTask(btn) {
  const id = extractArxivId();
  if (!id) { alert("当前页面不是 arXiv 论文页"); return; }
  const original = btn.textContent;
  btn.textContent = "⏳ 提交中…";
  try {
    const resp = await fetch(
      `${LOCAL_API}/api/tasks?type=arxiv&source=${encodeURIComponent(id)}`,
      { method: "POST" }
    );
    const data = await resp.json();
    if (!resp.ok) throw new Error(data.detail || `HTTP ${resp.status}`);
    // 打开对照预览页（任务未完成时页面会自动刷新等待）
    window.open(`${LOCAL_API}/view.html?task=${data.id}`, "_blank");
    btn.textContent = "✓ 已提交，正在翻译";
    setTimeout(() => (btn.textContent = original), 4000);
  } catch (e) {
    alert(
      "本地翻译服务未启动或无响应。\n\n请先启动 Paper Translator（PaperTranslator.exe 或 python server.py），然后重试。\n\n错误：" +
      e.message
    );
    btn.textContent = original;
  }
}

function inject() {
  if (!extractArxivId()) return;
  if (document.querySelector("#paper-translator-btn")) return;
  const btn = makeButton();
  btn.id = "paper-translator-btn";
  btn.addEventListener("click", () => submitTask(btn));
  document.body.appendChild(btn);
}

inject();
// arXiv 部分页面为 SPA 动态加载，延迟补注入
setTimeout(inject, 1500);
setTimeout(inject, 4000);
