chrome.runtime.onInstalled.addListener(() => {
  chrome.contextMenus.create({
    id: "reading-notes-selection",
    title: "剪藏选中文字到读书笔记",
    contexts: ["selection"]
  });
  chrome.contextMenus.create({
    id: "reading-notes-page",
    title: "剪藏网页正文到读书笔记",
    contexts: ["page"]
  });
});

chrome.contextMenus.onClicked.addListener(async (info, tab) => {
  if (!tab?.id || !info.menuItemId.toString().startsWith("reading-notes-")) return;
  try {
    const [pageResult] = await chrome.scripting.executeScript({
      target: { tabId: tab.id },
      func: () => ({
        title: document.title,
        url: location.href,
        html: (document.querySelector("article") || document.querySelector("main") || document.body).outerHTML
      })
    });
    const { captureTags = "" } = await chrome.storage.local.get(["captureTags"]);
    const tags = captureTags.split(/[,，]/).map(value => value.trim()).filter(Boolean);
    const page = pageResult.result;
    const response = await fetch("http://127.0.0.1:27123/capture", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        title: page.title,
        url: page.url,
        content: info.menuItemId === "reading-notes-selection" ? (info.selectionText || "") : "",
        html: page.html,
        tags,
        source_app: "浏览器扩展右键菜单"
      })
    });
    if (!response.ok) throw new Error("本地剪藏服务返回错误");
    await chrome.action.setBadgeBackgroundColor({ color: "#027a48" });
    await chrome.action.setBadgeText({ text: "✓", tabId: tab.id });
    setTimeout(() => chrome.action.setBadgeText({ text: "", tabId: tab.id }), 1800);
  } catch (_error) {
    await chrome.action.setBadgeBackgroundColor({ color: "#b42318" });
    await chrome.action.setBadgeText({ text: "!", tabId: tab.id });
  }
});
