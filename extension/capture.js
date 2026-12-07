// Read the open tab once, after the user clicks the toolbar button.

const MAX_TEXT = 200000;
const MAX_ADDRESS = 2048;
// The same two patterns as the server: a LinkedIn or Indeed label followed by another
// label (country domains and proxy hosts too), and such an address inside the path.
const BLOCKED_HOST = /(?:^|[.-])(?:linkedin|indeed)[.-]|(?:^|[.-])lnkd[.-]in(?:[.-]|$)/;
const BLOCKED_REFERENCE = /(?<![a-z0-9])(?:linkedin|indeed|lnkd)\.[a-z]{2}/;
export const BLOCKED_MESSAGE =
  "Job-Hunt Copilot does not read LinkedIn or Indeed pages. Paste the posting text here instead.";

function decoded(text) {
  try {
    return decodeURIComponent(text);
  } catch {
    return text;
  }
}

// An address that cannot be parsed counts as blocked.
export function isBlockedUrl(address) {
  let url;
  try {
    url = new URL(address);
  } catch {
    return true;
  }
  const rest = (url.pathname + url.search).toLowerCase();
  return (
    BLOCKED_HOST.test(url.hostname.toLowerCase().replace(/\.$/, "")) ||
    BLOCKED_REFERENCE.test(rest) ||
    BLOCKED_REFERENCE.test(decoded(rest))
  );
}

export function isWebPage(address) {
  try {
    return ["http:", "https:"].includes(new URL(address).protocol);
  } catch {
    return false;
  }
}

// Runs inside the page, so it must not use anything from this module. It checks the
// page's own address again, in case the tab moved after the popup opened.
function readPage(maxText, hostPattern, referencePattern) {
  const rest = (location.pathname + location.search).toLowerCase();
  let plain = rest;
  try {
    plain = decodeURIComponent(rest);
  } catch {}
  if (
    new RegExp(hostPattern).test(location.hostname.toLowerCase().replace(/\.$/, "")) ||
    new RegExp(referencePattern).test(rest) ||
    new RegExp(referencePattern).test(plain)
  ) {
    return { blocked: true };
  }
  // Clip by code point and drop lone surrogates, which the server cannot accept.
  const clip = (value, limit) =>
    Array.from(String(value || "").toWellFormed()).slice(0, limit).join("");
  const blocks = [];
  let total = 0;
  for (const node of document.querySelectorAll('script[type="application/ld+json"]')) {
    const text = (node.textContent || "").toWellFormed();
    if (blocks.length >= 10) break;
    if (total + text.length > maxText) continue;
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
    args: [MAX_TEXT, BLOCKED_HOST.source, BLOCKED_REFERENCE.source],
  });
  const page = frame && frame.result;
  if (!page) throw new Error("This page could not be read. Paste the posting instead.");
  if (page.blocked) throw new Error(BLOCKED_MESSAGE);
  if (page.url.length > MAX_ADDRESS) {
    throw new Error("This page's address is too long to save. Paste the posting instead.");
  }
  return page;
}
