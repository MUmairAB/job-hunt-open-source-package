// Popup: save the posting in the current tab and show its fit and contacts.
// Page text is untrusted, so everything is rendered with textContent.

import { DEFAULT_SERVER, ServerError, forgetPairing, loadSettings, pair, request } from "./api.js";
import { BLOCKED_MESSAGE, captureTab, isBlockedUrl, isWebPage } from "./capture.js";

const SOURCES = {
  structured_data: "Read from the page's structured job data. Check the fields before saving.",
  selection: "Read from the text you selected. Check the fields before saving.",
  page: "Read from the page's visible text. Trim it to the posting and check the fields before saving.",
};
const SECTIONS = ["setup", "review", "job"];
const FIELDS = ["title", "company", "location", "url", "text"];
let settings = { server: DEFAULT_SERVER, token: "" };
// The open tab's address. The paste form offers it as the posting's reference, because
// the popup closes when the user clicks the page to copy it. It is never opened.
let tabAddress = "";

const byId = (id) => document.getElementById(id);

function say(text, problem = false) {
  byId("message").textContent = text;
  byId("message").className = problem ? "problem" : "";
}

function show(state, section) {
  document.body.dataset.state = state;
  for (const id of SECTIONS) byId(id).hidden = id !== section;
  byId("unpair").hidden = !settings.token;
  byId("workspace").href = settings.server + "/";
}

function showSetup(note, problem = false) {
  byId("server").value = settings.server;
  byId("code").value = "";
  say(note, problem);
  show("setup", "setup");
}

function fillReview(fields) {
  for (const name of FIELDS) byId(name).value = fields[name] || "";
}

function showReview(preview) {
  fillReview(preview);
  byId("review-note").textContent = SOURCES[preview.text_source] || "";
  say("");
  show("review", "review");
}

function showPaste(note, problem = false) {
  fillReview({ url: tabAddress });
  byId("review-note").textContent =
    "Paste the posting text and fill in its details. The address is kept as a reference and never opened.";
  say(note, problem);
  show("paste", "review");
}

// Each entry is [text, detail, class]; the class only selects a style.
function fillList(id, entries, empty) {
  const list = byId(id);
  list.replaceChildren();
  for (const [text, detail, kind] of entries.length ? entries : [[empty, "", "empty"]]) {
    const entry = document.createElement("li");
    if (kind) entry.className = kind;
    const name = document.createElement("span");
    name.textContent = text;
    entry.append(name);
    if (detail) {
      const note = document.createElement("span");
      note.className = "detail";
      note.textContent = detail;
      entry.append(note);
    }
    list.append(entry);
  }
}

function outcome(item) {
  return ["pass", "fail", "unclear"].includes(item.outcome) ? item.outcome : "unclear";
}

function level(skill) {
  return skill.level === "must" ? "required" : "nice to have";
}

// Name where a skill's evidence comes from, such as "backed by CV · Skills; GitHub · policy-qa-rag".
function backedBy(skill, evidence) {
  const labels = new Map();
  let unnamed = 0;
  for (const id of skill.evidence_ids) {
    const label = evidence && Object.hasOwn(evidence, id) ? evidence[id].label : "";
    if (label) labels.set(label, (labels.get(label) || 0) + 1);
    else unnamed += 1;
  }
  const parts = [...labels].map(([label, count]) => (count > 1 ? `${label} (${count})` : label));
  // The popup names the first few sources; the workspace lists them all.
  const more = Math.max(0, parts.length - 3) + unnamed;
  const shown = parts.slice(0, 3);
  if (more) shown.push(`${more} more`);
  return shown.length ? `backed by ${shown.join("; ")}` : "";
}

function showJob(job, heading) {
  const match = job.match;
  byId("job-heading").textContent = `${heading} as job ${job.job_id}`;
  byId("job-title").textContent =
    `${job.title} at ${job.company}` + (job.location ? `, ${job.location}` : "");
  const score = Math.round(match.score * 100);
  const failed = match.filters.filter((item) => item.outcome === "fail").map((item) => item.name);
  byId("fit-gauge").style.setProperty("--score", String(score));
  byId("fit-gauge").setAttribute("aria-label", `Fit score ${score}%`);
  byId("fit-value").textContent = `${score}%`;
  byId("fit").className = match.passed_filters ? "pass" : "fail";
  byId("fit").textContent = match.passed_filters
    ? "Passes your filters"
    : failed.length
      ? `Fails your ${failed.join(" and ")} filter`
      : "Fails a filter";
  const scan = byId("scan-note");
  scan.hidden = job.extracted;
  scan.textContent = job.extracted
    ? ""
    : `Skills come from a keyword scan of the text. Run jhc extract ${job.job_id} with a local model for all fields.`;
  fillList(
    "matched",
    match.matched.map((skill) => [
      skill.skill,
      [level(skill), backedBy(skill, job.evidence)].filter(Boolean).join(", "),
      "have",
    ]),
    "None found.",
  );
  fillList("missing", match.missing.map((skill) => [skill.skill, level(skill), "missing"]), "None.");
  fillList(
    "filters",
    match.filters.map((item) => [`${item.name}: ${item.outcome}`, item.detail, outcome(item)]),
    "None.",
  );
  fillList(
    "referrers",
    job.referrers.map((person) => [
      person.name,
      [person.position, person.confidence === "possible" ? "employer needs confirming" : ""]
        .filter(Boolean)
        .join("; "),
      person.confidence === "possible" ? "person possible" : "person",
    ]),
    "No connections found at this employer.",
  );
  say("");
  show("job", "job");
}

export async function start(tab) {
  tabAddress = tab && isWebPage(tab.url) ? tab.url : "";
  settings = await loadSettings();
  if (!settings.token) return showSetup("");
  say("Connecting…");
  show("loading", null);
  try {
    await request(settings, "POST", "/api/extension/status");
  } catch (error) {
    if (error instanceof ServerError && error.status === 403) {
      return showSetup("This extension is not paired with the running workspace. Pair it again.", true);
    }
    throw error;
  }
  const address = tab && tab.url;
  if (!isWebPage(address)) return showPaste("Open a job posting page, or paste a posting here.");
  if (isBlockedUrl(address)) return showPaste(BLOCKED_MESSAGE);
  say("Reading this page…");
  let reply;
  try {
    reply = await request(settings, "POST", "/api/extension/preview", await captureTab(tab.id));
  } catch (error) {
    if (error instanceof ServerError && error.status === 0) throw error;
    return showPaste(error.message, true);
  }
  if (reply.saved) return showJob(reply.saved, "Already saved");
  return showReview(reply.preview);
}

async function activeTab() {
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  return tab;
}

function busy(button, active) {
  button.disabled = active;
}

byId("setup-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const button = event.submitter;
  busy(button, true);
  say("Pairing…");
  try {
    settings = await pair(byId("server").value, byId("code").value);
    await start(await activeTab());
  } catch (error) {
    say(error.message, true);
  } finally {
    busy(button, false);
  }
});

byId("review-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const fields = Object.fromEntries(FIELDS.map((name) => [name, byId(name).value]));
  if (!/^https:\/\//i.test(fields.url.trim())) {
    say("Saving needs the posting's https address.", true);
    return;
  }
  const button = event.submitter;
  busy(button, true);
  say("Saving…");
  try {
    showJob(await request(settings, "POST", "/api/extension/jobs", fields), "Saved");
  } catch (error) {
    say(error.message, true);
  } finally {
    busy(button, false);
  }
});

byId("paste").addEventListener("click", () => showPaste(""));

byId("unpair").addEventListener("click", async () => {
  let revoked = false;
  try {
    revoked = (await request(settings, "DELETE", "/api/extension/pairing")).revoked === true;
  } catch {
    // The local token is removed even when the server cannot be reached.
  }
  await forgetPairing();
  settings = await loadSettings();
  showSetup(revoked ? "Unpaired." : "Unpaired here; end the old pairing with jhc extension revoke.");
});

start(await activeTab()).catch((error) => {
  say(error.message || "Something went wrong.", true);
  if (document.body.dataset.state === "loading") show("problem", null);
});
