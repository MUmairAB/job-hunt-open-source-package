// Read the open tab once, after the user clicks the toolbar button.

const MAX_TEXT = 200000;
const BLOCKED_DOMAINS = ["linkedin.com", "lnkd.in", "indeed.com"];

// LinkedIn and Indeed pages are never read, including country domains such as indeed.ca.
export function isBlockedUrl(address) {
  let host;
  try {
    host = new URL(address).hostname.toLowerCase().replace(/\.$/, "");
  } catch {
    return false;
  }
  if (BLOCKED_DOMAINS.some((domain) => host === domain || host.endsWith("." + domain))) {
    return true;
  }
  return host
    .split(".")
    .slice(0, -1)
    .some((label) => label === "indeed" || label === "linkedin");
}

export function isWebPage(address) {
  return /^https?:\/\//i.test(address || "");
}

// Runs inside the page, so it must not use anything from this module.
function readPage(maxText) {
  const clip = (value, limit) => String(value || "").slice(0, limit);
  const blocks = [];
  let total = 0;
  for (const node of document.querySelectorAll('script[type="application/ld+json"]')) {
    const text = node.textContent || "";
    if (blocks.length >= 10 || total + text.length > maxText) break;
    blocks.push(text);
    total += text.length;
  }
  const meta = (property) => {
    const node = document.querySelector(`meta[property="${property}"]`);
    return clip(node && node.getAttribute("content"), 300);
  };
  const heading = document.querySelector("h1");
  // The posting body is often in a description element apart from menus and forms;
  // try the most specific containers first.
  let section = "";
  search: for (const selector of ['[itemprop="description"]', '[class*="description" i]', "main", "article"]) {
    for (const node of document.querySelectorAll(selector)) {
      if ((node.innerText || "").trim().length >= 200) {
        section = node.innerText;
        break search;
      }
    }
  }
  return {
    url: location.href,
    title: clip(document.title, 1000),
    site_name: meta("og:site_name"),
    meta_title: meta("og:title"),
    heading: clip(heading && heading.innerText, 300),
    selection: clip(window.getSelection(), maxText),
    section_text: clip(section, maxText),
    text: clip(document.body ? document.body.innerText : "", maxText),
    json_ld: blocks,
  };
}

export async function captureTab(tabId) {
  const [frame] = await chrome.scripting.executeScript({
    target: { tabId },
    func: readPage,
    args: [MAX_TEXT],
  });
  if (!frame || !frame.result) throw new Error("This page could not be read.");
  return frame.result;
}
