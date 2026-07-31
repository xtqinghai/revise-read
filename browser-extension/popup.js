const statusElement = document.getElementById("status");
const tagsElement = document.getElementById("tags");
chrome.storage.local.get(["captureTags"], ({ captureTags }) => {
  tagsElement.value = captureTags || "";
});

async function pageData() {
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  const [result] = await chrome.scripting.executeScript({
    target: { tabId: tab.id },
    func: () => ({
      title: document.title,
      url: location.href,
      selection: window.getSelection()?.toString() || "",
      html: (document.querySelector("article") || document.querySelector("main") || document.body).outerHTML
    })
  });
  return result.result;
}

async function capture(useSelection) {
  statusElement.textContent = "正在发送...";
  try {
    const data = await pageData();
    const tags = tagsElement.value.split(/[,，]/).map(value => value.trim()).filter(Boolean);
    await chrome.storage.local.set({ captureTags: tagsElement.value });
    const response = await fetch("http://127.0.0.1:27123/capture", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        title: data.title,
        url: data.url,
        content: useSelection ? data.selection : "",
        html: data.html,
        tags,
        source_app: "浏览器扩展"
      })
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || "发送失败");
    statusElement.textContent = `已进入收件箱：${result.title}`;
  } catch (error) {
    statusElement.textContent = `失败：${error.message}。请确认桌面程序已运行。`;
  }
}

document.getElementById("selection").addEventListener("click", () => capture(true));
document.getElementById("article").addEventListener("click", () => capture(false));
