/* 论文翻译助手 popup */
"use strict";
const LOCAL_API = "http://127.0.0.1:8900";
const statusEl = document.getElementById("status");

function setStatus(msg, cls) {
  statusEl.innerHTML = `<span class="${cls || ""}">${msg}</span>`;
}

document.getElementById("go").addEventListener("click", async () => {
  const src = document.getElementById("src").value.trim();
  if (!src) { setStatus("请先输入 arXiv 链接或 ID", "err"); return; }
  setStatus("提交中…");
  try {
    const resp = await fetch(
      `${LOCAL_API}/api/tasks?type=arxiv&source=${encodeURIComponent(src)}`,
      { method: "POST" }
    );
    const data = await resp.json();
    if (!resp.ok) throw new Error(data.detail || `HTTP ${resp.status}`);
    setStatus("已提交，正在打开对照预览页…", "ok");
    chrome.tabs ? chrome.tabs.create({ url: `${LOCAL_API}/view.html?task=${data.id}` })
                : window.open(`${LOCAL_API}/view.html?task=${data.id}`, "_blank");
    window.close();
  } catch (e) {
    setStatus("本地服务未启动或无响应：" + e.message, "err");
  }
});

document.getElementById("open-app").addEventListener("click", () => {
  window.open(LOCAL_API + "/", "_blank");
});

// 回车提交
document.getElementById("src").addEventListener("keydown", (e) => {
  if (e.key === "Enter") document.getElementById("go").click();
});

// 打开时顺带检查本地服务
(async () => {
  try {
    await fetch(`${LOCAL_API}/api/config`);
    setStatus("本地服务运行中 ✓", "ok");
  } catch (e) {
    setStatus("未检测到本地服务（PaperTranslator.exe / python server.py）", "err");
  }
})();
