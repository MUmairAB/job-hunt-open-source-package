"use strict";
// Job-Hunt Copilot local workspace. Every value from the API is rendered as text
// through textContent or new elements; nothing is parsed as HTML.

// The jobs API returns at most this many roles per request.
const JOB_LIMIT = 100;
const $ = (id) => document.getElementById(id);
const token = document.querySelector('meta[name="jhc-session"]').content;

const VIEWS = {
  jobs: ["Jobs", "Saved roles, ranked by how well your evidence covers what each one asks for."],
  profile: ["Profile & evidence", "The statements behind your fit scores and drafts, each with its source."],
  tracker: ["Application tracker", "Where each application stands, and what needs a follow-up."],
  assistant: ["Assistant", "Ask about your saved jobs, skills, evidence and applications."],
  drafts: ["Draft review", "Check every sentence and its evidence before you use a draft."],
  digest: ["Daily digest", "Your search at a glance: best roles, skill gaps, referrals and follow-ups."],
};
const FAILURES = {
  403: "This page lost its connection to the workspace. Reload the page to continue.",
  404: "That item is no longer in your workspace. Refresh the list and try again.",
  409: "That could not be done with the saved data. Check the saved job and try again.",
  413: "That request is too large. Shorten it and try again.",
  415: "That request was not in a format the workspace accepts.",
  422: "The workspace did not accept that request. Check what you entered and try again.",
  503: "The local workspace is unavailable. Check the terminal running jhc serve.",
};
const DEFAULT_FAILURE = "This local operation could not be completed. Check configuration or try again.";
const FILTER_NAMES = { location: "Location", sponsorship: "Sponsorship", seniority: "Seniority" };
const OUTCOMES = {
  pass: ["✓", "Pass"],
  fail: ["✕", "Fail"],
  unclear: ["?", "Unclear"],
};
const COMPONENTS = {
  coverage: [
    "Skill coverage",
    "How much of what the posting asks for is backed by your confirmed evidence. Required skills count more than nice-to-haves, and a related skill earns partial credit.",
  ],
  profile: ["Profile similarity", "How closely your profile reads like this posting, compared with your other saved roles."],
  similarity: ["Profile similarity", "How closely your profile reads like this posting, compared with your other saved roles."],
  role: ["Title match", "How closely the job title matches the roles you are targeting."],
};
const SOURCES = { cv: "CV", github: "GitHub", portfolio: "Portfolio", linkedin: "LinkedIn", note: "Note" };
const WORK_TYPES = { remote: "Remote", hybrid: "Hybrid", onsite: "On-site" };
const STATUSES = {
  received: ["Received", ""],
  assessment: ["Assessment", "!"],
  interview: ["Interview", ""],
  offer: ["Offer", "✓"],
  rejection: ["Rejected", "✕"],
};
const CHANNELS = {
  linkedin: "LinkedIn",
  indeed: "Indeed",
  workday: "Workday",
  greenhouse: "Greenhouse",
  ashby: "Ashby",
  lever: "Lever",
  smartrecruiters: "SmartRecruiters",
};
const GAP_ACTIONS = {
  "add to CV": "You have confirmed evidence, but none of it is in your CV.",
  "review evidence": "Only unconfirmed evidence mentions it. Review and confirm it.",
  "build a small project": "You have evidence for a related skill. A small project would show this one.",
  learn: "Nothing related is in your evidence yet.",
};
const CONFIDENCE = {
  exact: ["Same employer", "people"],
  variant: ["Close name match", "people"],
  possible: ["Needs confirming", "warn"],
};
const documentLabels = new Map([
  ["cover_letter", "Cover letter"],
  ["cv_bullet", "CV bullet"],
  ["why_company", "Company answer"],
  ["short_answer", "Application answer"],
]);
const DRAFT_KINDS = [
  ["cover_letter", "Prepare cover letter"],
  ["cv_bullet", "Prepare CV bullet"],
  ["why_company", "Prepare company answer"],
];
const SUPPORT = {
  exact_evidence: ["Evidence checked", "evidence"],
  approved_answer: ["Approved answer", "pass"],
  neutral: ["Standard wording", "neutral"],
};
const DRAFT_STATUS = {
  ready_for_review: ["Ready for review", "pass", "✓"],
  refused: ["Not prepared", "fail", "✕"],
  error: ["Could not finish", "fail", "✕"],
};

let applicationReviewOutput;
let jobRequest = 0;
let searchRequest = 0;
let searchTimer = null;
let selectedJob = null;
let modelConfigured = true;
let evidenceCache = null;
let draftEvidence = new Map();
let evidenceFilter = "all";
let trackerFilter = "all";
const jobCards = new Map();

/* Small helpers */

function el(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined && text !== null) node.textContent = String(text);
  if (className) node.className = className;
  return node;
}
function add(parent, tag, text, className) {
  const node = el(tag, text, className);
  parent.append(node);
  return node;
}
function icon(symbol) {
  const node = el("span", symbol, "icon");
  node.setAttribute("aria-hidden", "true");
  return node;
}
function percent(value) {
  const number = Number(value);
  return Number.isFinite(number) ? Math.round(Math.max(0, Math.min(1, number)) * 100) : 0;
}
function plural(count, word, many) {
  return `${count} ${count === 1 ? word : many || `${word}s`}`;
}
function humanize(value) {
  const text = String(value ?? "")
    .replace(/_/g, " ")
    .replace(/\b(id|url|cv)\b/gi, (word) => word.toUpperCase())
    .trim();
  return text ? text[0].toUpperCase() + text.slice(1) : "";
}
function listWords(words) {
  if (words.length < 2) return words.join("");
  return `${words.slice(0, -1).join(", ")} and ${words.at(-1)}`;
}
function formatDate(value) {
  if (!value) return "";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return String(value);
  return date.toLocaleDateString(undefined, { year: "numeric", month: "short", day: "numeric" });
}
function initials(name) {
  const words = String(name || "?").trim().split(/\s+/).filter(Boolean);
  return ((words[0]?.[0] || "?") + (words.length > 1 ? words.at(-1)[0] : "")).toUpperCase();
}
function badge(tone, text, symbol, className = "") {
  const node = el("span", undefined, `badge ${tone} ${className}`.trim());
  if (symbol) node.append(icon(symbol));
  node.append(el("span", text));
  return node;
}
function bar(value, className = "bar") {
  const track = el("span", undefined, className);
  track.setAttribute("aria-hidden", "true");
  const fill = add(track, "span");
  fill.style.width = `${percent(value)}%`;
  return track;
}
function fitPill(score) {
  const value = percent(score);
  const pill = el("span", undefined, "fit-pill");
  pill.append(bar(score, "mini-bar"), el("span", `${value}% fit`));
  return pill;
}
function emptyState(title, text, action) {
  const node = el("div", undefined, "empty-state");
  node.append(el("h3", title));
  if (text) node.append(el("p", text));
  if (action) node.append(action);
  return node;
}
function loading(text) {
  const node = el("p", undefined, "loading");
  node.setAttribute("role", "status");
  const spinner = add(node, "span", undefined, "spinner");
  spinner.setAttribute("aria-hidden", "true");
  node.append(el("span", text));
  return node;
}
function section(title, note, count, className = "detail-section") {
  const node = el("section", undefined, className);
  const head = add(node, "div", undefined, "section-head");
  head.append(el("h3", title));
  if (count) head.append(el("span", count, "count"));
  if (note) node.append(el("p", note, "section-note"));
  return node;
}
function safeUrl(url) {
  try {
    const parsed = new URL(url);
    if (!["http:", "https:"].includes(parsed.protocol) || parsed.username || parsed.password) return null;
    return parsed.href;
  } catch {
    return null;
  }
}
function sourceLink(url, label, className) {
  const href = safeUrl(url);
  if (!href) return null;
  const link = el("a", label, className);
  link.href = href;
  link.target = "_blank";
  link.rel = "noopener noreferrer";
  return link;
}
function notice(text, tone) {
  $("notice").textContent = text;
  $("notice").className = tone ? `notice ${tone}` : "notice";
}
function showError(error) {
  if (error && error.name === "AbortError") notice("Cancelled. You can continue with text.");
  else notice((error && error.message) || DEFAULT_FAILURE, "error");
}

async function api(path, options = {}) {
  let response;
  try {
    response = await fetch(`/api/${path}`, {
      ...options,
      cache: "no-store",
      headers: { "X-JHC-Session": token, ...options.headers },
    });
  } catch (error) {
    if (error && error.name === "AbortError") throw error;
    throw new Error("The local workspace is not responding. Check that jhc serve is still running, then try again.");
  }
  if (!response.ok) throw new Error(FAILURES[response.status] || DEFAULT_FAILURE);
  return options.audio ? response.blob() : response.json();
}
function post(path, value, options = {}) {
  return api(path, {
    method: "POST",
    body: JSON.stringify(value),
    headers: { "Content-Type": "application/json" },
    ...options,
  });
}

/* Evidence lookups shared by job details and the profile view */

function evidenceItems() {
  if (!evidenceCache) {
    const pending = api("evidence").then((items) => new Map(items.map((item) => [item.id, item])));
    pending.catch(() => {
      if (evidenceCache === pending) evidenceCache = null;
    });
    evidenceCache = pending;
  }
  return evidenceCache;
}
function sourceBadge(source) {
  const key = String(source || "").toLowerCase();
  return el("span", SOURCES[key] || humanize(source) || "Source", `source-badge ${key}`);
}
function sourceKey(source) {
  const key = String(source || "").toLowerCase();
  return SOURCES[key] ? key : "other";
}
// Group cited evidence IDs by their readable label, so repeated labels show once.
function evidenceGroups(ids, describe) {
  const groups = new Map();
  for (const id of ids || []) {
    const item = describe(id);
    const label = item?.label || "Unlabelled evidence";
    if (!groups.has(label)) groups.set(label, { label, source: sourceKey(item?.source), items: [] });
    groups.get(label).items.push({ id, text: item?.text || "" });
  }
  return [...groups.values()];
}
function statementCount(count) {
  return count > 1 ? `${count} statements` : "";
}
function labelParts(node, group) {
  const dot = add(node, "span", undefined, "source-dot");
  dot.setAttribute("aria-hidden", "true");
  node.append(el("span", group.label, "ev-label-text"));
  const count = statementCount(group.items.length);
  if (count) node.append(el("span", count, "ev-label-count"));
  node.title = `Evidence ${group.items.map((item) => item.id).join(", ")}`;
}
// A non-interactive label, for drafts and packets.
function evidenceLabel(group) {
  const chip = el("span", undefined, `ev-label ${group.source}`);
  labelParts(chip, group);
  return chip;
}
// A label that reveals the statements it stands for.
function evidenceLabelButton(group, viewer) {
  const button = el("button", undefined, `ev-label ${group.source}`);
  button.type = "button";
  button.setAttribute("aria-expanded", "false");
  labelParts(button, group);
  button.addEventListener("click", () => toggleStatements(button, group, viewer).catch(showError));
  return button;
}
async function toggleStatements(button, group, viewer) {
  const previous = viewer.activeButton;
  if (previous) {
    previous.setAttribute("aria-expanded", "false");
    previous.classList.toggle("active", false);
  }
  if (previous === button) {
    viewer.activeButton = null;
    viewer.hidden = true;
    viewer.replaceChildren();
    return;
  }
  viewer.activeButton = button;
  button.setAttribute("aria-expanded", "true");
  button.classList.toggle("active", true);
  viewer.hidden = false;
  let items = group.items;
  if (items.some((item) => !item.text)) {
    viewer.replaceChildren(loading("Loading evidence…"));
    try {
      const known = await evidenceItems();
      items = items.map((item) => ({ ...item, text: item.text || known.get(item.id)?.text || "" }));
    } catch (error) {
      if (viewer.activeButton === button) viewer.replaceChildren(el("p", "This evidence could not be loaded. Try again.", "muted"));
      throw error;
    }
    if (viewer.activeButton !== button) return;
  }
  const head = el("p", group.label, "evidence-viewer-head");
  const statements = el("ul", undefined, "statements");
  for (const item of items) {
    const row = add(statements, "li");
    row.append(el("p", item.text || "This statement is not in your confirmed or pending evidence. It may have been rejected or withdrawn.", "long-text"));
    row.append(el("span", item.id, "ev-id"));
  }
  viewer.replaceChildren(head, statements);
}

/* Jobs */

function filterName(name) {
  return FILTER_NAMES[name] || humanize(name);
}
function filterSummary(match) {
  const filters = match.filters || [];
  const named = (outcome) => filters.filter((item) => item.outcome === outcome).map((item) => filterName(item.name).toLowerCase());
  const failed = named("fail");
  const unclear = named("unclear");
  if (match.passed_filters === false) {
    return {
      tone: "fail",
      symbol: "✕",
      short: failed.length ? `Fails ${listWords(failed)}` : "Fails a filter",
      long: failed.length ? `Fails your ${listWords(failed)} ${failed.length === 1 ? "filter" : "filters"}` : "Fails one of your filters",
    };
  }
  if (unclear.length) {
    return {
      tone: "unclear",
      symbol: "?",
      short: `Check ${listWords(unclear)}`,
      long: `Passes, but the posting does not make ${listWords(unclear)} clear`,
    };
  }
  return { tone: "pass", symbol: "✓", short: "Passes filters", long: "Passes all your filters" };
}
function currentFilters() {
  return {
    query: $("search").value.trim(),
    passes: !!$("filter-passes").checked,
    employer: $("filter-employer").value || "",
    workType: $("filter-work").value || "",
    minFit: Number($("filter-fit").value) || 0,
  };
}
function filterQuery(filters) {
  const parts = [`query=${encodeURIComponent(filters.query)}`];
  if (filters.passes) parts.push("passes=true");
  if (filters.employer) parts.push(`employer=${encodeURIComponent(filters.employer)}`);
  if (filters.workType) parts.push(`work_type=${encodeURIComponent(filters.workType)}`);
  if (filters.minFit) parts.push(`min_fit=${filters.minFit}`);
  return parts.join("&");
}
// Name each filter that is set, in the words the filter bar uses.
function activeFilters(filters) {
  const active = [];
  if (filters.passes) active.push("Passes my filters");
  if (filters.employer) active.push(`Employer: ${filters.employer}`);
  if (filters.workType) active.push(`Work type: ${WORK_TYPES[filters.workType] || filters.workType}`);
  if (filters.minFit) active.push(`Minimum fit: ${filters.minFit}%+`);
  return active;
}
function option(value, text, selected) {
  const node = el("option", text);
  node.value = value;
  if (selected) node.selected = true;
  return node;
}
function updateFilterBar(facets, filters) {
  const employers = facets?.employers || [];
  const employerOptions = [option("", "Any employer", !filters.employer)];
  for (const item of employers) employerOptions.push(option(item.name, `${item.name} (${item.count})`, item.name.toLowerCase() === filters.employer.toLowerCase()));
  if (filters.employer && !employers.some((item) => item.name.toLowerCase() === filters.employer.toLowerCase())) {
    employerOptions.push(option(filters.employer, filters.employer, true));
  }
  const counts = facets?.work_types || {};
  const workOptions = [option("", "Any", !filters.workType)];
  for (const [value, label] of Object.entries(WORK_TYPES)) {
    const count = counts[value];
    workOptions.push(option(value, count === undefined ? label : `${label} (${count})`, value === filters.workType));
  }
  // Rebuild a select only when its choices change, so an open list is left alone.
  for (const [id, options] of [["filter-employer", employerOptions], ["filter-work", workOptions]]) {
    const select = $(id);
    const signature = JSON.stringify(options.map((node) => [node.value, node.textContent]));
    if (select.dataset.signature !== signature) {
      select.replaceChildren(...options);
      select.dataset.signature = signature;
    }
  }
  $("filter-employer").value = optionValue(employerOptions, filters.employer);
  $("filter-work").value = filters.workType;
  for (const [id, active] of [["filter-employer", !!filters.employer], ["filter-work", !!filters.workType], ["filter-fit", !!filters.minFit]]) {
    $(id).classList.toggle("active", active);
  }
  $("clear-filters").hidden = !activeFilters(filters).length;
}
function optionValue(options, wanted) {
  const found = options.find((node) => node.value.toLowerCase() === wanted.toLowerCase());
  return found ? found.value : "";
}
function clearFilters() {
  $("filter-passes").checked = false;
  $("filter-employer").value = "";
  $("filter-work").value = "";
  $("filter-fit").value = "0";
  return loadJobs();
}
function countLine(jobs, facets, filters) {
  const narrowed = !!filters.query || activeFilters(filters).length > 0;
  if (!facets) {
    const capped = jobs.length === JOB_LIMIT;
    return capped ? `Showing your best ${JOB_LIMIT} roles` : plural(jobs.length, narrowed ? "matching role" : "saved role");
  }
  const passing = filters.passes ? "" : ` · ${facets.passing} pass your filters`;
  if (jobs.length < facets.matching) {
    return `Showing ${jobs.length} of ${facets.matching} ${narrowed ? "matching" : "saved"} roles${passing}`;
  }
  if (narrowed) return `${facets.matching} of ${plural(facets.total, "role")} ${facets.matching === 1 ? "matches" : "match"}${passing}`;
  return `${plural(facets.total, "saved role")}${passing}`;
}
function markSelected() {
  for (const [id, { card, open }] of jobCards) {
    const active = id === selectedJob;
    card.classList.toggle("selected", active);
    open.setAttribute("aria-current", active ? "true" : "false");
  }
}
function jobCard(job) {
  const match = job.match || {};
  const card = el("article", undefined, "job-card");
  card.append(el("h3", job.title || "Untitled role", "job-card-title"));
  card.append(el("p", [job.company || job.company_name, job.location || "Location not stated"].filter(Boolean).join(" · "), "job-card-meta"));
  const signals = add(card, "div", undefined, "job-card-signals");
  if (match.score !== undefined) signals.append(fitPill(match.score));
  if (match.passed_filters !== undefined) {
    const summary = filterSummary(match);
    signals.append(badge(summary.tone, summary.short, summary.symbol));
  }
  if (WORK_TYPES[job.work_type]) signals.append(el("span", WORK_TYPES[job.work_type], "work-badge"));
  const open = el("button", undefined, "card-hit");
  open.type = "button";
  open.append(el("span", `View details: ${job.title || "role"}`, "sr"));
  open.addEventListener("click", () => loadJob(job.id).catch(showError));
  card.append(open);
  jobCards.set(job.id, { card, open });
  return card;
}
async function loadJobs(event) {
  event?.preventDefault();
  clearTimeout(searchTimer);
  const request = ++searchRequest;
  const filters = currentFilters();
  const params = filterQuery(filters);
  const list = $("job-list");
  list.classList.toggle("updating", true);
  list.setAttribute("aria-busy", "true");
  let jobs, facets;
  try {
    [jobs, facets] = await Promise.all([
      api(`jobs?${params}&limit=${JOB_LIMIT}`),
      api(`job-facets?${params}`).catch(() => null),
    ]);
  } finally {
    if (request === searchRequest) {
      list.classList.toggle("updating", false);
      list.setAttribute("aria-busy", "false");
    }
  }
  if (request !== searchRequest) return;
  updateFilterBar(facets, filters);
  list.replaceChildren();
  jobCards.clear();
  if (!jobs.length) {
    $("job-count").textContent = facets ? `0 of ${plural(facets.total, "role")} match` : "";
    const relax = [...(filters.query ? [`the search “${filters.query}”`] : []), ...activeFilters(filters)];
    if (relax.length) {
      const actions = el("div", undefined, "empty-actions");
      if (activeFilters(filters).length) {
        const clear = add(actions, "button", "Clear filters", "secondary");
        clear.type = "button";
        clear.addEventListener("click", () => clearFilters().catch(showError));
      }
      list.append(emptyState("No roles match all of these", `Try relaxing one: ${relax.join(" · ")}.`, actions));
    } else {
      list.append(emptyState("No saved jobs yet", "Save a posting with the browser extension, or import postings with jhc, then reload this page."));
    }
    return;
  }
  $("job-count").textContent = countLine(jobs, facets, filters);
  for (const job of jobs) list.append(jobCard(job));
  markSelected();
}
async function loadJob(id) {
  const panel = $("job-detail");
  const request = ++jobRequest;
  applicationReviewOutput = undefined;
  selectedJob = id;
  markSelected();
  panel.replaceChildren(loading("Loading role…"));
  let job;
  try {
    job = await api(`jobs/${id}`);
  } catch (error) {
    if (request === jobRequest) panel.replaceChildren(emptyState("This role could not be loaded", error.message));
    throw error;
  }
  if (request !== jobRequest) return;
  renderJob(panel, job, id);
  if (window.matchMedia?.("(max-width: 960px)").matches) panel.scrollIntoView?.({ block: "start", behavior: "smooth" });
}
function workType(value) {
  return WORK_TYPES[value] || "";
}
function experience(posting) {
  const low = posting.years_min, high = posting.years_max;
  const number = (value) => String(Number(value));
  if (low != null && high != null) return low === high ? `${number(low)} years` : `${number(low)}–${number(high)} years`;
  if (low != null) return `${number(low)}+ years`;
  if (high != null) return `Up to ${number(high)} years`;
  return "";
}
function fact(parent, text) {
  if (text) add(parent, "span", text);
}
function renderJob(panel, job, id) {
  const match = job.match;
  const posting = job.posting;
  const header = el("header", undefined, "detail-header");
  if (job.company || job.company_name) header.append(el("p", job.company || job.company_name, "detail-company"));
  header.append(el("h2", job.title || "Untitled role"));
  const facts = add(header, "div", undefined, "detail-facts");
  fact(facts, job.location || "Location not stated");
  fact(facts, workType(job.work_type || posting?.remote_type || job.remote_type));
  if (posting?.seniority && posting.seniority !== "unknown") fact(facts, humanize(posting.seniority));
  if (posting && experience(posting)) fact(facts, `${experience(posting)} of experience`);
  const actions = add(header, "div", undefined, "detail-actions");
  const review = applicationReview(id);
  actions.append(review.button);
  const link = sourceLink(job.url_canonical || job.url, "Open original posting ↗", "button secondary");
  if (link) actions.append(link);
  panel.replaceChildren(header, review.output, fitSection(match));
  if (match) {
    panel.append(filtersSection(match), skillsSection(match, job.evidence), missingSection(match));
  }
  if (job.referrers) panel.append(peopleSection(job.referrers));
  if (posting) panel.append(postingSection(posting, id));
  panel.append(draftSection(id), descriptionSection(job));
}
function fitSection(match) {
  const node = el("section", undefined, "fit-card");
  node.setAttribute("aria-label", "Fit summary");
  if (!match) {
    node.append(el("p", "Fit has not been computed for this role.", "muted"));
    return node;
  }
  const value = percent(match.score);
  const ring = add(node, "div", undefined, "ring");
  ring.style.setProperty("--score", String(value));
  ring.setAttribute("role", "img");
  ring.setAttribute("aria-label", `Fit score ${value}%`);
  const ringValue = add(ring, "span", undefined, "ring-value");
  ringValue.setAttribute("aria-hidden", "true");
  const number = add(ringValue, "span", String(value), "ring-number");
  number.append(el("small", "%"));
  ringValue.append(el("span", "Fit score", "ring-label"));
  const body = add(node, "div", undefined, "fit-body");
  const summary = filterSummary(match);
  const verdict = add(body, "div");
  verdict.append(badge(summary.tone, summary.long, summary.symbol, "large"));
  body.append(el("p", skillSentence(match), "fit-sentence"));
  const components = Object.entries(match.components || {});
  if (components.length) {
    const list = add(body, "ul", undefined, "components");
    list.setAttribute("aria-label", "How the score is made");
    for (const [key, amount] of components) {
      const [label, text] = COMPONENTS[key] || [humanize(key), ""];
      const item = add(list, "li", undefined, "component");
      const head = add(item, "div", undefined, "component-head");
      head.append(el("span", label), el("span", `${percent(amount)}%`));
      item.append(bar(amount));
      if (text) item.append(el("p", text));
    }
    body.append(el("p", "The fit score is a weighted average of these parts. It says nothing about the filters, which are checked separately.", "fit-footnote"));
  }
  return node;
}
function skillSentence(match) {
  const matched = match.matched || [];
  const missing = match.missing || [];
  const count = (items, level) => items.filter((item) => item.level === level).length;
  const mustHave = count(matched, "must");
  const mustTotal = mustHave + count(missing, "must");
  const niceHave = count(matched, "nice");
  const niceTotal = niceHave + count(missing, "nice");
  if (!mustTotal && !niceTotal) return "No known skills were found in this posting, so skill coverage is 0%.";
  const parts = [];
  if (mustTotal) parts.push(`${mustHave} of ${plural(mustTotal, "required skill")}`);
  if (niceTotal) parts.push(`${niceHave} of ${plural(niceTotal, "nice-to-have")}`);
  const related = matched.filter((item) => item.via).length;
  return `You have evidence for ${parts.join(" and ")}${related ? `, ${related} of them through a related skill` : ""}.`;
}
function filtersSection(match) {
  const node = section("Your filters", "Hard limits from your settings. A role that fails one is ranked after every role that passes.");
  const filters = match.filters || [];
  if (!filters.length) {
    node.append(el("p", "No filters were checked for this role.", "empty-inline"));
    return node;
  }
  const list = add(node, "ul", undefined, "filter-list");
  for (const item of filters) {
    const outcome = OUTCOMES[item.outcome] ? item.outcome : "unclear";
    const [symbol, word] = OUTCOMES[outcome];
    const row = add(list, "li", undefined, `filter-row ${outcome}`);
    row.append(badge(outcome, word, symbol));
    const text = add(row, "div");
    text.append(el("strong", filterName(item.name)));
    if (item.detail) text.append(el("p", item.detail));
  }
  const details = new Set(filters.map((item) => item.detail));
  const extra = (match.red_flags || []).filter((flag) => !details.has(flag));
  for (const flag of extra) node.append(el("p", flag, "callout warn"));
  return node;
}
function level(item) {
  const must = item.level === "must";
  return el("span", must ? "Required" : "Nice to have", `level ${must ? "must" : "nice"}`);
}
function skillsSection(match, evidence) {
  const matched = match.matched || [];
  const node = section(
    "Skills you have evidence for",
    matched.length ? "Each skill lists where its evidence comes from. Select one to read the statements." : "",
    matched.length,
  );
  if (!matched.length) {
    node.append(el("p", "None of the skills this posting asks for are backed by your evidence yet.", "empty-inline"));
    return node;
  }
  const list = add(node, "ul", undefined, "skill-list");
  for (const item of matched) {
    const row = add(list, "li", undefined, "skill-row");
    const line = add(row, "div", undefined, "skill-line");
    const name = add(line, "div", undefined, "skill-name");
    const chip = add(name, "span", undefined, "chip have");
    chip.append(icon("✓"), el("span", item.skill), level(item));
    if (item.via) name.append(el("span", `Through your evidence for ${item.via}`, "via"));
    const ids = item.evidence_ids || [];
    const viewer = el("div", undefined, "evidence-viewer");
    viewer.hidden = true;
    viewer.setAttribute("aria-live", "polite");
    const refs = add(line, "div", undefined, "evidence-ids");
    refs.setAttribute("role", "group");
    refs.setAttribute("aria-label", `Evidence for ${item.skill}`);
    refs.append(el("span", ids.length ? "Backed by" : "No evidence recorded", "label"));
    const describe = (id) => (Object.hasOwn(evidence || {}, id) ? evidence[id] : null);
    for (const group of evidenceGroups(ids, describe)) refs.append(evidenceLabelButton(group, viewer));
    row.append(viewer);
  }
  return node;
}
function missingSection(match) {
  const missing = match.missing || [];
  const node = section(
    "Missing from your evidence",
    missing.length ? "The posting asks for these, but no confirmed evidence shows them yet." : "",
    missing.length,
  );
  if (!missing.length) {
    node.append(el("p", "Nothing is missing. Your evidence covers every skill this posting asks for.", "empty-inline"));
    return node;
  }
  const chips = add(node, "div", undefined, "chips");
  for (const item of missing) {
    const chip = add(chips, "span", undefined, "chip missing");
    chip.append(icon("!"), el("span", item.skill), level(item));
  }
  return node;
}
function peopleSection(referrers) {
  const node = section(
    "People you know there",
    referrers.length ? "From your imported connections. Ask only people you know well enough." : "",
    referrers.length,
  );
  if (!referrers.length) {
    node.append(el("p", "No one in your imported connections works at this employer.", "empty-inline"));
    return node;
  }
  const list = add(node, "ul", undefined, "people");
  for (const person of referrers) list.append(personRow(person));
  return node;
}
function personRow(person, extra, action) {
  const row = el("li", undefined, "person");
  const avatar = add(row, "span", initials(person.name), "avatar");
  avatar.setAttribute("aria-hidden", "true");
  const text = add(row, "div");
  text.append(el("strong", person.name || "Unnamed connection"));
  const details = [person.position, extra].filter(Boolean).join(" · ");
  if (details) text.append(el("p", details));
  if (person.confidence === "possible") {
    const listed = person.company_raw ? `Their profile lists “${person.company_raw}”. ` : "";
    text.append(el("p", `${listed}Confirm they work at this employer before asking.`, "person-note"));
  } else if (person.confidence === "variant" && person.company_raw) {
    text.append(el("p", `Listed as “${person.company_raw}”.`));
  }
  const [label, tone] = CONFIDENCE[person.confidence] || [humanize(person.confidence) || "Connection", "people"];
  const side = add(row, "div", undefined, "person-side");
  side.append(badge(tone, label, tone === "warn" ? "?" : ""));
  if (action) side.append(action);
  return row;
}
function postingSection(posting, id) {
  const node = section("What the posting asks for");
  const facts = add(node, "dl", undefined, "facts");
  const visa = { yes: "Offers sponsorship", no: "No sponsorship" }[posting.visa] || "Not stated";
  const locations = (posting.locations || []).join("; ");
  for (const [term, value] of [
    ["Seniority", posting.seniority && posting.seniority !== "unknown" ? humanize(posting.seniority) : "Not stated"],
    ["Experience", experience(posting) || "Not stated"],
    ["Work type", workType(posting.remote_type) || "Not stated"],
    ["Sponsorship", visa],
    ["Locations", locations || "Not stated"],
  ]) {
    const item = add(facts, "div");
    item.append(el("dt", term), el("dd", value));
  }
  const requirements = posting.requirements || [];
  for (const [wanted, label] of [["must", "Required skills"], ["nice", "Nice to have"]]) {
    const items = requirements.filter((item) => item.level === wanted);
    if (!items.length) continue;
    const group = add(node, "div", undefined, "req-group");
    group.append(el("p", label, "req-label"));
    const chips = add(group, "div", undefined, "chips");
    for (const item of items) chips.append(el("span", item.skill, "chip plain"));
  }
  if (!requirements.length) node.append(el("p", "No skills from your skill list were found in this posting.", "empty-inline"));
  if (posting.unrecognized?.length) {
    const group = add(node, "div", undefined, "req-group");
    group.append(el("p", "Also mentioned, not in your skill list", "req-label"));
    const chips = add(group, "div", undefined, "chips");
    for (const name of posting.unrecognized) chips.append(el("span", name, "chip plain"));
  }
  const scanned = posting.requirement_source === "scan" || posting.extracted === false;
  node.append(
    el(
      "p",
      scanned
        ? `Skills come from a keyword scan of the text and may be incomplete. Run jhc extract ${id} with a local model to read every field.`
        : "Taken from the fields extracted from this posting.",
      "source-note",
    ),
  );
  return node;
}
function descriptionSection(job) {
  const node = el("section", undefined, "detail-section");
  const details = add(node, "details", undefined, "description");
  const summary = add(details, "summary");
  summary.append(el("span", "Job description"), el("span", "Show the full posting text", "summary-hint"));
  details.append(el("div", job.description_text || job.description || "No description available.", "long-text"));
  return node;
}
function draftSection(id) {
  const node = section(
    "Prepare drafts",
    "Drafts use only your confirmed evidence and open in Draft review. Nothing is sent to an employer.",
  );
  if (!modelConfigured) node.append(el("p", "Drafts need a local model. Add an installed model under [models] in your config file, then restart jhc serve.", "callout warn"));
  const actions = add(node, "div", undefined, "draft-actions");
  for (const [kind, label] of DRAFT_KINDS) {
    const button = el("button", label, "secondary");
    button.type = "button";
    button.addEventListener("click", () => prepareDraft(id, kind, "", button));
    actions.append(button);
  }
  const ask = el("button", "Prepare answer", "secondary");
  ask.type = "button";
  actions.append(ask);
  const form = add(node, "form", undefined, "question-form");
  form.hidden = true;
  const fieldId = `question-${id}`;
  const label = add(form, "label", "Application question");
  label.htmlFor = fieldId;
  const field = add(form, "textarea");
  field.id = fieldId;
  field.rows = 2;
  field.maxLength = 8000;
  form.append(el("p", "Legal and attestation questions use only answers you have approved in your answer bank."));
  const row = add(form, "div", undefined, "row");
  const send = add(row, "button", "Prepare this answer");
  send.type = "submit";
  const cancel = add(row, "button", "Cancel", "ghost");
  cancel.type = "button";
  ask.addEventListener("click", () => {
    form.hidden = false;
    field.focus();
  });
  cancel.addEventListener("click", () => {
    form.hidden = true;
    field.value = "";
    ask.focus();
  });
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    const question = field.value.trim();
    if (!question) {
      field.focus();
      return;
    }
    prepareDraft(id, "short_answer", question, send);
  });
  return node;
}
async function prepareDraft(jobId, kind, question, button) {
  button.disabled = true;
  const label = button.textContent;
  button.textContent = "Preparing…";
  notice("Preparing a draft with your local model. This can take up to a minute.");
  try {
    const result = await post("draft", { job_id: jobId, kind, question });
    await navigate("drafts");
    const list = $("draft-list");
    if (!result.id || !Array.from(list.children).some((node) => node.dataset.draftId === String(result.id))) {
      if (list.dataset.empty === "true") list.replaceChildren();
      list.dataset.empty = "false";
      list.prepend(renderDraft(result));
    }
  } catch (error) {
    showError(error);
  } finally {
    button.disabled = false;
    button.textContent = label;
  }
}

/* Manual application packet */

function applicationList(parent, heading, items, headingLevel, className = "packet-list") {
  if (!items || !items.length) return;
  const list = el("ul", undefined, className);
  for (const item of items) list.append(el("li", item));
  parent.append(el(headingLevel, heading), list);
}
function referenceRow(parent, label, ids, className = "") {
  if (!ids || !ids.length) return;
  const row = add(parent, "div", undefined, "ref-row");
  row.append(el("span", label, "label"));
  for (const id of ids) row.append(el("span", id, `ref-chip ${className}`.trim()));
}
// Show where cited evidence comes from; the IDs stay as small secondary text.
function evidenceRow(parent, label, ids, known, showIds = true) {
  if (!ids || !ids.length) return;
  const row = add(parent, "div", undefined, "ref-row");
  row.append(el("span", label, "label"));
  for (const group of evidenceGroups(ids, (id) => known?.get(id) || null)) row.append(evidenceLabel(group));
  if (showIds) row.append(el("span", ids.join(", "), "ref-ids"));
}
async function knownEvidence() {
  try {
    return await evidenceItems();
  } catch {
    return new Map();
  }
}
function renderApplicationPacket(packet, close, known) {
  const content = el("div", undefined, "application-packet");
  const head = add(content, "div", undefined, "packet-head");
  const title = add(head, "div");
  title.append(el("h3", packet.title), el("p", `${packet.company} · Saved posting marked ${packet.posting_status}`));
  if (close) head.append(close);
  if (packet.source_url) content.append(el("p", packet.source_url, "posting-address"));
  content.append(el("p", "Owner review required. Check the drafts before applying yourself.", "callout info"));
  const documents = add(content, "div", undefined, "stack");
  if (!packet.documents || !packet.documents.length) {
    documents.append(el("p", "No current drafts are ready for review. Prepare drafts for this role, then prepare the packet again.", "empty-inline"));
  }
  for (const document of packet.documents || []) {
    const item = add(documents, "article", undefined, "application-document");
    item.append(el("h4", documentLabels.get(document.kind) || "Application draft"));
    if (document.question) item.append(el("p", document.question, "application-question long-text"));
    item.append(el("p", document.text, "application-copy long-text"));
    evidenceRow(item, "Evidence", document.evidence_ids, known);
    referenceRow(item, "Answer bank", document.answer_bank_ids, "answer");
  }
  applicationList(content, "Missing documents", (packet.missing_documents || []).map((kind) => documentLabels.get(kind) || humanize(kind)), "h4");
  applicationList(content, "Review checklist", packet.checklist, "h4", "packet-list checklist");
  return content;
}
function applicationReview(jobId) {
  const button = el("button", "Prepare Manual packet");
  button.type = "button";
  const output = el("div", undefined, "application-review");
  applicationReviewOutput = output;
  button.addEventListener("click", async () => {
    button.disabled = true;
    const view = el("div");
    const status = loading("Preparing current drafts…");
    view.append(status);
    output.replaceChildren(view);
    try {
      const [packet, known] = await Promise.all([api(`jobs/${jobId}/application`), knownEvidence()]);
      const close = el("button", "Hide", "ghost small");
      close.type = "button";
      close.addEventListener("click", () => {
        output.replaceChildren();
        button.focus();
      });
      view.append(renderApplicationPacket(packet, close, known));
      status.replaceChildren(el("span", "Manual packet ready for review."));
      status.className = "sr";
    } catch {
      status.className = "callout fail";
      status.replaceChildren(el("span", "Could not prepare the Manual packet. Check the saved posting and try again."));
    } finally {
      button.disabled = false;
    }
  });
  return { button, output };
}

/* Profile and evidence */

function evidenceCard(item) {
  const card = el("article", undefined, "panel evidence-card");
  const head = add(card, "header");
  head.append(sourceBadge(item.source || item.source_type));
  const confirmed = item.review_status === "confirmed";
  head.append(confirmed ? badge("pass", "Confirmed", "✓") : badge("unclear", item.review_status === "pending" ? "Needs review" : humanize(item.review_status) || "Needs review", "!"));
  // The source badge already names the source, so the title keeps the rest of the label.
  const label = String(item.label || "");
  const title = label.includes(" · ") ? label.slice(label.indexOf(" · ") + 3) : label;
  card.append(el("h3", title || "Evidence", "evidence-title"));
  card.append(el("p", item.text, "evidence-text long-text"));
  if (item.context) card.append(el("p", item.context, "evidence-context"));
  const footer = el("footer");
  footer.append(el("span", item.id, "ev-id"));
  if (item.date) footer.append(el("span", `Dated ${formatDate(item.date)}`));
  const link = sourceLink(item.url, "Open source ↗");
  if (link) footer.append(link);
  if (footer.children.length) card.append(footer);
  return card;
}
async function loadEvidence() {
  const list = $("evidence-list");
  const filters = $("evidence-filters");
  list.replaceChildren(loading("Loading evidence…"));
  evidenceCache = null;
  const items = await api("evidence");
  evidenceCache = Promise.resolve(new Map(items.map((item) => [item.id, item])));
  list.replaceChildren();
  filters.replaceChildren();
  if (!items.length) {
    list.append(emptyState("No evidence yet", "Import your CV, GitHub, portfolio, LinkedIn export or notes with jhc profile import, then confirm each statement with jhc evidence confirm."));
    return;
  }
  const cards = items.map((item) => [String(item.source || item.source_type || "").toLowerCase(), evidenceCard(item)]);
  const counts = new Map();
  for (const [source] of cards) counts.set(source, (counts.get(source) || 0) + 1);
  if (evidenceFilter !== "all" && !counts.has(evidenceFilter)) evidenceFilter = "all";
  const buttons = [];
  const apply = () => {
    for (const [source, card] of cards) card.hidden = evidenceFilter !== "all" && source !== evidenceFilter;
    for (const [value, button] of buttons) button.setAttribute("aria-pressed", String(value === evidenceFilter));
  };
  for (const [value, label, count] of [["all", "All", items.length], ...[...counts].map(([source, count]) => [source, SOURCES[source] || humanize(source) || "Other", count])]) {
    const button = add(filters, "button", undefined, "");
    button.type = "button";
    button.append(el("span", label), el("span", count, "count"));
    button.addEventListener("click", () => {
      evidenceFilter = value;
      apply();
    });
    buttons.push([value, button]);
  }
  for (const [, card] of cards) list.append(card);
  apply();
}

/* Tracker */

function statusPill(status) {
  const key = String(status || "").toLowerCase();
  const [label, symbol] = STATUSES[key] || [humanize(status) || "Unknown", ""];
  const pill = el("span", undefined, `status ${key}`);
  if (symbol) pill.append(icon(symbol));
  pill.append(el("span", label));
  return pill;
}
function channelName(channel) {
  return channel ? CHANNELS[String(channel).toLowerCase()] || humanize(channel) : "";
}
function applicationTable(applications) {
  const wrap = el("div", undefined, "table-wrap");
  const table = add(wrap, "table");
  const head = add(add(table, "thead"), "tr");
  for (const label of ["Role", "Status", "Applied", "Channel"]) {
    const cell = add(head, "th", label);
    cell.scope = "col";
  }
  const body = add(table, "tbody");
  for (const item of applications) {
    const row = add(body, "tr");
    const role = add(row, "td");
    role.append(el("strong", item.title || item.job_title || `Application ${item.id}`), el("span", item.company || item.company_name || "Employer not recorded", "sub"));
    add(row, "td").append(statusPill(item.status));
    add(row, "td", formatDate(item.applied_at) || "Not recorded", "nowrap");
    add(row, "td", channelName(item.channel) || "Not recorded", "nowrap");
  }
  return wrap;
}
async function loadTracker() {
  const parent = $("tracker-content");
  parent.replaceChildren(loading("Loading applications…"));
  const data = await api("tracker");
  const applications = data.applications || [];
  parent.replaceChildren();
  const counts = new Map();
  for (const item of applications) {
    const key = String(item.status || "unknown").toLowerCase();
    counts.set(key, (counts.get(key) || 0) + 1);
  }
  const order = [...Object.keys(STATUSES), ...[...counts.keys()].filter((key) => !STATUSES[key])].filter((key) => counts.has(key));
  if (trackerFilter !== "all" && !counts.has(trackerFilter)) trackerFilter = "all";
  const toolbar = add(parent, "div", undefined, "toolbar");
  const filters = add(toolbar, "div", undefined, "segmented");
  filters.setAttribute("role", "group");
  filters.setAttribute("aria-label", "Show applications with status");
  const layout = add(parent, "div", undefined, "tracker-layout");
  const main = add(layout, "section", undefined, "panel");
  main.setAttribute("aria-labelledby", "applications-title");
  const mainHead = add(main, "div", undefined, "panel-head");
  const title = add(mainHead, "h2", "Applications");
  title.id = "applications-title";
  const shown = add(mainHead, "p");
  const tableSlot = add(main, "div");
  const buttons = [];
  const render = () => {
    const visible = applications.filter((item) => trackerFilter === "all" || String(item.status || "unknown").toLowerCase() === trackerFilter);
    shown.textContent = applications.length ? `Showing ${visible.length} of ${applications.length}` : "";
    tableSlot.replaceChildren(
      visible.length
        ? applicationTable(visible)
        : emptyState("No applications yet", "Import your application history with jhc track import to see where each one stands."),
    );
    for (const [value, button] of buttons) button.setAttribute("aria-pressed", String(value === trackerFilter));
  };
  for (const [value, label, count] of [["all", "All", applications.length], ...order.map((key) => [key, (STATUSES[key] || [humanize(key)])[0], counts.get(key)])]) {
    const button = add(filters, "button");
    button.type = "button";
    button.append(el("span", label), el("span", count, "count"));
    button.addEventListener("click", () => {
      trackerFilter = value;
      render();
    });
    buttons.push([value, button]);
  }
  render();

  const side = add(layout, "div", undefined, "tracker-side");
  const reminders = data.reminders || [];
  const followPanel = add(side, "section", undefined, "panel");
  const followHead = add(followPanel, "div", undefined, "panel-head");
  followHead.append(el("h2", "Follow-ups due"), el("p", reminders.length ? plural(reminders.length, "application") : ""));
  if (!reminders.length) followPanel.append(el("p", "Nothing to chase. Every application has had a recent update.", "empty-inline"));
  const followList = add(followPanel, "ul", undefined, "item-list");
  for (const item of reminders) {
    const row = add(followList, "li", undefined, "item");
    const top = add(row, "div", undefined, "item-top");
    top.append(el("strong", item.title || `Application ${item.id}`), statusPill(item.status));
    row.append(el("p", [item.company, channelName(item.channel)].filter(Boolean).join(" · ")));
    row.append(el("p", `${plural(Number(item.silent_days) || 0, "day")} without a reply${item.last_event_at ? ` · last update ${formatDate(item.last_event_at)}` : ""}`, "silent"));
  }
  const unresolved = data.unresolved || [];
  const mailPanel = add(side, "section", undefined, "panel");
  const mailHead = add(mailPanel, "div", undefined, "panel-head");
  mailHead.append(el("h2", "Emails to sort"), el("p", unresolved.length ? plural(unresolved.length, "email") : ""));
  if (!unresolved.length) mailPanel.append(el("p", "Nothing to sort. Every application email is linked to an application.", "empty-inline"));
  else mailPanel.append(el("p", "These look like application emails but are not linked yet. Review them with jhc track unresolved.", "section-note"));
  const mailList = add(mailPanel, "ul", undefined, "item-list");
  for (const item of unresolved) {
    const row = add(mailList, "li", undefined, "item");
    const top = add(row, "div", undefined, "item-top");
    top.append(el("strong", item.subject || "No subject"));
    if (item.class) top.append(statusPill(item.class));
    if (item.date) row.append(el("p", formatDate(item.date)));
  }
}

/* Drafts */

function renderDraft(draft, known = draftEvidence) {
  const stale = draft.stale_source === true;
  const node = el("article", undefined, `panel draft-card${stale ? " stale" : ""}`);
  if (draft.id) node.dataset.draftId = String(draft.id);
  const head = add(node, "div", undefined, "draft-head");
  head.append(el("h3", documentLabels.get(draft.kind) || humanize(draft.kind) || "Prepared draft"));
  const details = [draft.id ? `Draft ${draft.id}` : "Manual preparation only", draft.job_id ? `job ${draft.job_id}` : ""].filter(Boolean).join(" · for ");
  head.append(el("p", details));
  if (stale) head.append(badge("unclear", "Historical draft · sources changed", "!"));
  else {
    const [label, tone, symbol] = DRAFT_STATUS[draft.status] || ["Review required", "unclear", "!"];
    head.append(badge(tone, label, symbol));
  }
  if (stale) node.append(el("p", "Sources or approvals have changed. Prepare a new draft and review its current evidence.", "callout warn"));
  if (draft.text && !draft.sentences?.length) node.append(el("p", draft.text, "long-text"));
  for (const sentence of draft.sentences || []) {
    const support = SUPPORT[sentence.support_status];
    const block = add(node, "div", undefined, `sentence ${stale ? "stale" : sentence.support_status || ""}`.trim());
    block.append(el("p", sentence.text, "long-text"));
    const meta = add(block, "div", undefined, "sentence-meta");
    if (stale) meta.append(badge("unclear", "Historical source snapshot"));
    else meta.append(badge(support ? support[1] : "unclear", support ? support[0] : humanize(sentence.support_status) || "Review required"));
    const ids = (sentence.citations || []).map(referenceId).filter(Boolean);
    for (const group of evidenceGroups(ids, (id) => known?.get(id) || null)) meta.append(evidenceLabel(group));
    if (sentence.answer_bank_id) meta.append(el("span", sentence.answer_bank_id, "ref-chip answer"));
  }
  const removed = (draft.removed_sentences || []).length + (draft.flagged_sentences || []).length;
  if (removed) node.append(el("p", `${plural(removed, "sentence")} left out because no evidence or approved answer supported ${removed === 1 ? "it" : "them"}.`, "muted"));
  for (const error of draft.errors || []) node.append(el("p", error, "callout fail"));
  if (draft.error) node.append(el("p", draft.error, "callout fail"));
  if (!draft.text && !draft.sentences) node.append(el("p", "This draft has no text to show. Prepare a new draft from the role.", "muted"));
  return node;
}
async function loadDrafts() {
  const parent = $("draft-list");
  parent.replaceChildren(loading("Loading drafts…"));
  const [drafts, known] = await Promise.all([api("drafts"), knownEvidence()]);
  draftEvidence = known;
  parent.replaceChildren();
  parent.dataset.empty = String(!drafts.length);
  if (!drafts.length) {
    const go = el("button", "Go to Jobs", "secondary");
    go.type = "button";
    go.addEventListener("click", () => navigate("jobs").catch(showError));
    parent.append(emptyState("No drafts yet", "Open a role in Jobs and choose Prepare cover letter, CV bullet or an answer. Drafts appear here for review.", go));
  }
  for (const draft of drafts) parent.append(renderDraft(draft));
}

/* Daily digest */

function openJob(jobId) {
  return navigate("jobs").then(() => loadJob(jobId));
}
function stat(parent, value, label, tone) {
  const tile = add(parent, "div", undefined, `panel stat ${tone}`);
  tile.append(el("strong", value), el("span", label));
}
function digestPanel(parent, title, note) {
  const panel = add(parent, "section", undefined, "panel");
  const head = add(panel, "div", undefined, "panel-head");
  head.append(el("h2", title));
  if (note) head.append(el("p", note));
  return panel;
}
async function loadDigest() {
  const parent = $("digest-content");
  parent.replaceChildren(loading("Gathering your digest…"));
  const [digest, tracker] = await Promise.all([api("digest"), api("tracker").catch(() => null)]);
  const roles = digest.roles || [];
  const gaps = digest.gaps?.items || [];
  const referrals = digest.referrals || [];
  const followUps = digest.follow_ups || [];
  parent.replaceChildren();
  const stats = add(parent, "div", undefined, "stat-row");
  stat(stats, roles.length, "top roles", "primary");
  stat(stats, roles.filter((role) => role.passed_filters).length, "of them pass your filters", "pass");
  stat(stats, gaps.length, gaps.length === 1 ? "skill gap" : "skill gaps", "warn");
  stat(stats, referrals.length, referrals.length === 1 ? "person to ask" : "people to ask", "people");
  stat(stats, followUps.length, followUps.length === 1 ? "follow-up due" : "follow-ups due", "neutral");
  const grid = add(parent, "div", undefined, "digest-grid");
  const left = add(grid, "div", undefined, "digest-column");
  const right = add(grid, "div", undefined, "digest-column");

  const rolePanel = digestPanel(left, "Top roles", "Select a role to open it");
  if (!roles.length) rolePanel.append(el("p", "No saved roles yet. Save postings to see your best matches here.", "empty-inline"));
  const roleList = add(rolePanel, "ol", undefined, "role-list");
  roles.forEach((role, index) => {
    const item = add(roleList, "li");
    const button = add(item, "button", undefined, "role-row");
    button.type = "button";
    const rank = add(button, "span", String(index + 1), "rank");
    rank.setAttribute("aria-hidden", "true");
    const text = add(button, "span", undefined, "role-text");
    text.append(el("strong", role.title), el("span", [role.company, role.location].filter(Boolean).join(" · ")));
    const signals = add(button, "span", undefined, "role-signals");
    signals.append(fitPill(role.score));
    signals.append(role.passed_filters ? badge("pass", "Passes", "✓") : badge("fail", "Fails a filter", "✕"));
    button.addEventListener("click", () => openJob(role.job_id).catch(showError));
  });

  const basis = digest.gaps?.basis === "interested" ? "Across jobs you marked interested" : "Across your top matches that pass your filters";
  const gapPanel = digestPanel(right, "Skill gaps", basis);
  if (!gaps.length) gapPanel.append(el("p", "No gaps found. Your CV evidence covers the skills these roles ask for.", "empty-inline"));
  const most = Math.max(1, ...gaps.map((gap) => Number(gap.jobs) || 0));
  const actions = [...Object.keys(GAP_ACTIONS), ...gaps.map((gap) => gap.action).filter((action) => !GAP_ACTIONS[action])];
  for (const action of new Set(actions)) {
    const group = gaps.filter((gap) => gap.action === action);
    if (!group.length) continue;
    const block = add(gapPanel, "div", undefined, "gap-group");
    const head = add(block, "div", undefined, "gap-group-head");
    head.append(el("h3", humanize(action)), el("span", group.length, "count"));
    if (GAP_ACTIONS[action]) block.append(el("p", GAP_ACTIONS[action], "section-note"));
    const list = add(block, "ul", undefined, "gap-list");
    for (const gap of group) {
      const jobs = Number(gap.jobs) || 0;
      const row = add(list, "li", undefined, "gap-row");
      row.append(el("strong", gap.skill), bar(jobs / most), el("span", plural(jobs, "role"), "gap-count"));
    }
  }

  const peoplePanel = digestPanel(left, "People to ask for a referral", "At your top employers");
  if (!referrals.length) peoplePanel.append(el("p", "No one in your imported connections works at your top employers.", "empty-inline"));
  const peopleList = add(peoplePanel, "ul", undefined, "people");
  for (const person of referrals) {
    const view = el("button", "View role", "secondary small");
    view.type = "button";
    view.addEventListener("click", () => openJob(person.job_id).catch(showError));
    peopleList.append(personRow(person, person.company ? `at ${person.company}` : "", view));
  }

  const reminders = new Map((tracker?.reminders || []).map((item) => [item.id, item]));
  const followPanel = digestPanel(right, "Follow-ups", "Applications with no reply for a while");
  if (!followUps.length) followPanel.append(el("p", "Nothing to chase today.", "empty-inline"));
  const followList = add(followPanel, "ul", undefined, "item-list");
  for (const item of followUps) {
    const known = reminders.get(item.application_id);
    const row = add(followList, "li", undefined, "item");
    const top = add(row, "div", undefined, "item-top");
    top.append(el("strong", known?.title || `Application ${item.application_id}`));
    if (known?.status) top.append(statusPill(known.status));
    const line = add(row, "p");
    if (known?.company) line.append(el("span", `${known.company} · `));
    line.append(el("span", `${plural(Number(item.silent_days) || 0, "day")} without a reply`, "silent"));
  }
}

/* Navigation */

async function navigate(view) {
  if (view !== "jobs") applicationReviewOutput?.replaceChildren();
  document.querySelectorAll(".view").forEach((node) => {
    node.hidden = node.id !== view;
  });
  document.querySelectorAll("nav button").forEach((node) => {
    const active = node.dataset.view === view;
    node.classList.toggle("active", active);
    node.setAttribute("aria-current", active ? "page" : "false");
  });
  window.scrollTo?.(0, 0);
  $("page-title").textContent = VIEWS[view][0];
  $("subtitle").textContent = VIEWS[view][1];
  notice("");
  if (view === "jobs") await loadJobs();
  if (view === "profile") await loadEvidence();
  if (view === "tracker") await loadTracker();
  if (view === "drafts") await loadDrafts();
  if (view === "digest") await loadDigest();
}

/* Assistant answers */

function renderValue(value, depth = 0) {
  if (value === null || value === undefined || value === "") return el("p", "Nothing to show.", "muted");
  if (typeof value === "boolean") return el("p", value ? "Yes" : "No");
  if (typeof value !== "object") return el("p", value, "long-text");
  if (depth > 3) return el("p", Array.isArray(value) ? plural(value.length, "item") : "More details", "muted");
  if (Array.isArray(value)) {
    if (!value.length) return el("p", "No matching records.", "muted");
    const simple = value.every((item) => item === null || typeof item !== "object");
    const list = el("ul", undefined, simple ? "value-list plain" : "value-list");
    for (const item of value) {
      const entry = add(list, "li", undefined, simple ? "" : "value-card");
      if (simple) entry.textContent = String(item ?? "");
      else entry.append(renderValue(item, depth + 1));
    }
    return list;
  }
  const entries = Object.entries(value);
  if (!entries.length) return el("p", "Nothing to show.", "muted");
  const list = el("dl", undefined, "kv");
  for (const [key, child] of entries) {
    list.append(el("dt", humanize(key)));
    const cell = add(list, "dd");
    if (child === null || typeof child !== "object") cell.textContent = typeof child === "boolean" ? (child ? "Yes" : "No") : String(child ?? "");
    else cell.append(renderValue(child, depth + 1));
  }
  return list;
}
function referenceId(ref) {
  if (typeof ref === "string" || typeof ref === "number") return String(ref);
  return ref?.evidence_id || ref?.id || "";
}
const RECORD_KINDS = { J: "Job", A: "Application", C: "Company", E: "Email" };
function recordName(id) {
  const found = /^([JACE])(\d+)$/.exec(id);
  return found ? `${RECORD_KINDS[found[1]]} ${found[2]}` : id;
}
function renderAnswer(answer, known = new Map()) {
  const node = el("article", undefined, "message assistant");
  const head = add(node, "div", undefined, "message-head");
  const labels = {
    answered: ["Answer", "primary", ""],
    refused: ["Could not answer that", "unclear", "?"],
    exhausted: ["Stopped before an answer", "unclear", "!"],
    error: ["Answer failed", "fail", "✕"],
  };
  const [label, tone, symbol] = labels[answer.status] || ["Answer", "primary", ""];
  head.append(badge(tone, label, symbol));
  const value = answer.status === "answered" && answer.value !== undefined && answer.value !== null ? answer.value : answer.text || answer.error || "No answer available.";
  node.append(renderValue(value));
  const ids = (answer.references || []).map(referenceId).filter(Boolean);
  const cited = ids.filter((id) => known.has(id) || /^EV-/i.test(id));
  const records = ids.filter((id) => !cited.includes(id));
  if (cited.length || records.length) {
    const row = add(node, "div", undefined, "ref-row");
    row.append(el("span", "Sources", "label"));
    for (const group of evidenceGroups(cited, (id) => known.get(id) || null)) row.append(evidenceLabel(group));
    for (const id of records) {
      const chip = add(row, "span", recordName(id), "ref-chip");
      chip.title = id;
    }
  }
  if (speechOutput && answer.run_id && answer.status === "answered") {
    const button = el("button", "Listen", "secondary small");
    button.type = "button";
    button.addEventListener("click", () => listen(answer.run_id));
    node.append(button);
  }
  return node;
}

/* Voice: push-to-talk capture, local transcription and checked playback */

let speechInput = false,
  speechOutput = false,
  maxDuration = 30,
  recording = null,
  voiceController = null,
  playback = null,
  playbackURL = null,
  capturePending = false,
  voiceEpoch = 0;
function voiceStatus(text) {
  $("voice-status").textContent = text;
}
function updateVoice() {
  const active = !!recording || capturePending;
  $("record").disabled = !speechInput || active || !!playback || !!voiceController;
  $("record").classList.toggle("recording", !!recording);
  $("stop-record").disabled = !recording;
  $("cancel-voice").disabled = !active && !voiceController && !playback;
}
async function releaseRecording() {
  const state = recording;
  recording = null;
  if (!state) return null;
  clearTimeout(state.timer);
  state.processor.onaudioprocess = null;
  state.source.disconnect();
  state.processor.disconnect();
  state.mute.disconnect();
  state.stream.getTracks().forEach((track) => track.stop());
  await state.context.close();
  updateVoice();
  return state;
}
function stopPlayback() {
  if (playback) {
    playback.pause();
    playback.removeAttribute("src");
    playback.load();
    playback = null;
  }
  if (playbackURL) {
    URL.revokeObjectURL(playbackURL);
    playbackURL = null;
  }
  updateVoice();
}
async function cancelVoice() {
  const epoch = ++voiceEpoch;
  capturePending = false;
  voiceController?.abort();
  voiceController = null;
  const state = await releaseRecording();
  if (state) state.chunks.length = 0;
  if (epoch !== voiceEpoch) return;
  stopPlayback();
  $("question").value = "";
  voiceStatus("Voice cancelled. Audio and transcript cleared. You can type a question.");
  updateVoice();
}
function wav(state) {
  const count = state.chunks.reduce((n, chunk) => n + chunk.length, 0);
  const input = new Float32Array(count);
  let at = 0;
  for (const chunk of state.chunks) {
    input.set(chunk, at);
    at += chunk.length;
  }
  state.chunks.length = 0;
  const length = Math.floor((input.length * 16000) / state.rate);
  const buffer = new ArrayBuffer(44 + length * 2);
  const view = new DataView(buffer);
  const write = (offset, text) => {
    for (let i = 0; i < text.length; i++) view.setUint8(offset + i, text.charCodeAt(i));
  };
  write(0, "RIFF");
  view.setUint32(4, 36 + length * 2, true);
  write(8, "WAVEfmt ");
  view.setUint32(16, 16, true);
  view.setUint16(20, 1, true);
  view.setUint16(22, 1, true);
  view.setUint32(24, 16000, true);
  view.setUint32(28, 32000, true);
  view.setUint16(32, 2, true);
  view.setUint16(34, 16, true);
  write(36, "data");
  view.setUint32(40, length * 2, true);
  for (let i = 0; i < length; i++) {
    const start = Math.floor((i * state.rate) / 16000),
      end = Math.max(start + 1, Math.floor(((i + 1) * state.rate) / 16000));
    let sample = 0;
    for (let j = start; j < Math.min(end, input.length); j++) sample += input[j];
    sample = Math.max(-1, Math.min(1, sample / (end - start)));
    view.setInt16(44 + i * 2, sample < 0 ? sample * 32768 : sample * 32767, true);
  }
  return buffer;
}
async function stopRecord() {
  const epoch = voiceEpoch;
  const state = await releaseRecording();
  if (!state) return;
  if (epoch !== voiceEpoch) {
    state.chunks.length = 0;
    return;
  }
  voiceController = new AbortController();
  updateVoice();
  voiceStatus("Transcribing locally. Review and edit the result before Send.");
  try {
    const result = await api("voice/transcribe", {
      method: "POST",
      headers: { "Content-Type": "audio/wav" },
      body: wav(state),
      signal: voiceController.signal,
    });
    if (epoch !== voiceEpoch) return;
    $("question").value = result.text || "";
    $("question").focus();
    voiceStatus("Transcript ready. Edit it, then select Send question.");
  } catch (error) {
    if (epoch === voiceEpoch) {
      showError(error);
      voiceStatus("Transcription unavailable. You can type your question.");
    }
  } finally {
    state.chunks.length = 0;
    if (epoch === voiceEpoch) {
      voiceController = null;
      updateVoice();
    }
  }
}
async function startRecord() {
  if (recording || playback || voiceController || capturePending) return;
  const epoch = ++voiceEpoch;
  capturePending = true;
  updateVoice();
  voiceStatus(`Microphone requested. Recording is limited to ${maxDuration} seconds.`);
  let stream = null,
    context = null;
  try {
    stream = await navigator.mediaDevices.getUserMedia({ audio: true, video: false });
    if (epoch !== voiceEpoch) {
      stream.getTracks().forEach((track) => track.stop());
      return;
    }
    context = new AudioContext();
    await context.resume();
    if (epoch !== voiceEpoch) {
      stream.getTracks().forEach((track) => track.stop());
      await context.close();
      return;
    }
    const source = context.createMediaStreamSource(stream),
      processor = context.createScriptProcessor(4096, 1, 1),
      mute = context.createGain();
    mute.gain.value = 0;
    recording = { stream, context, source, processor, mute, chunks: [], rate: context.sampleRate, samples: 0, timer: null };
    processor.onaudioprocess = (event) => {
      if (!recording) return;
      const chunk = event.inputBuffer.getChannelData(0);
      const remain = Math.max(0, Math.floor(maxDuration * context.sampleRate) - recording.samples);
      if (remain > 0) {
        recording.chunks.push(new Float32Array(chunk.subarray(0, remain)));
        recording.samples += Math.min(chunk.length, remain);
      }
      if (remain <= chunk.length) stopRecord().catch(showError);
    };
    source.connect(processor);
    processor.connect(mute);
    mute.connect(context.destination);
    recording.timer = setTimeout(() => stopRecord().catch(showError), maxDuration * 1000);
    voiceStatus(`Recording · maximum ${maxDuration} seconds. Stop to review your transcript.`);
  } catch {
    stream?.getTracks().forEach((track) => track.stop());
    if (context && context.state !== "closed") await context.close();
    if (epoch === voiceEpoch) voiceStatus("Microphone unavailable or permission denied. Type your question instead.");
  } finally {
    if (epoch === voiceEpoch) capturePending = false;
    updateVoice();
  }
}
async function listen(runId) {
  if (recording || capturePending) return;
  voiceController?.abort();
  voiceController = null;
  stopPlayback();
  const epoch = ++voiceEpoch;
  voiceController = new AbortController();
  updateVoice();
  voiceStatus("Preparing speech locally…");
  try {
    const blob = await post("voice/synthesize", { run_id: runId }, { audio: true, signal: voiceController.signal });
    if (epoch !== voiceEpoch) return;
    playbackURL = URL.createObjectURL(blob);
    playback = new Audio(playbackURL);
    playback.onended = () => {
      stopPlayback();
      voiceStatus("Playback finished.");
    };
    playback.onerror = () => {
      stopPlayback();
      voiceStatus("Playback unavailable. Read the text answer.");
    };
    await playback.play();
    voiceStatus("Playing checked answer. Cancel voice stops playback.");
  } catch (error) {
    if (epoch === voiceEpoch) {
      stopPlayback();
      showError(error);
      voiceStatus("Speech unavailable. The text answer remains available.");
    }
  } finally {
    if (epoch === voiceEpoch) {
      voiceController = null;
      updateVoice();
    }
  }
}

/* Event wiring */

$("ask-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const question = $("question").value.trim();
  if (!question || recording || capturePending) return;
  $("send").disabled = true;
  $("conversation-empty").hidden = true;
  $("conversation").append(el("div", question, "message user long-text"));
  $("assistant-busy").hidden = false;
  try {
    const [answer, known] = await Promise.all([post("ask", { question }), knownEvidence()]);
    const reply = renderAnswer(answer, known);
    $("conversation").append(reply);
    reply.scrollIntoView?.({ block: "nearest" });
    $("question").value = "";
  } catch (error) {
    showError(error);
  } finally {
    $("assistant-busy").hidden = true;
    $("send").disabled = false;
  }
});
$("question").addEventListener("keydown", (event) => {
  if (event.key === "Enter" && (event.metaKey || event.ctrlKey)) {
    event.preventDefault();
    $("ask-form").requestSubmit();
  }
});
$("suggestions").addEventListener("click", (event) => {
  const button = event.target.closest?.("button[data-question]");
  if (!button) return;
  $("question").value = button.dataset.question;
  $("question").focus();
});
$("search-form").addEventListener("submit", (event) => loadJobs(event).catch(showError));
for (const id of ["filter-passes", "filter-employer", "filter-work", "filter-fit"]) {
  $(id).addEventListener("change", () => loadJobs().catch(showError));
}
$("clear-filters").addEventListener("click", () => clearFilters().catch(showError));
$("search").addEventListener("input", () => {
  clearTimeout(searchTimer);
  searchTimer = setTimeout(() => loadJobs().catch(showError), 300);
});
document.querySelectorAll("nav button").forEach((button) => button.addEventListener("click", () => navigate(button.dataset.view).catch(showError)));
$("record").addEventListener("click", () => startRecord().catch(showError));
$("stop-record").addEventListener("click", () => stopRecord().catch(showError));
$("cancel-voice").addEventListener("click", () => cancelVoice().catch(showError));
window.addEventListener("pagehide", () => {
  voiceEpoch++;
  voiceController?.abort();
  if (recording) {
    clearTimeout(recording.timer);
    recording.stream.getTracks().forEach((track) => track.stop());
    recording.chunks.length = 0;
    recording.context.close();
    recording = null;
  }
  stopPlayback();
  $("question").value = "";
});
(async () => {
  try {
    const session = await api("session");
    const voice = session.voice || {};
    modelConfigured = session.model?.configured !== false;
    $("model-note").hidden = modelConfigured;
    speechInput = !!voice.enabled && !!voice.transcription_configured;
    speechOutput = !!voice.enabled && !!voice.synthesis_configured;
    maxDuration = Math.min(60, Math.max(1, Number(voice.max_recording_seconds) || 30));
    if (!navigator.mediaDevices?.getUserMedia || !window.AudioContext) speechInput = false;
    voiceStatus(
      speechInput
        ? `Local transcription configured · maximum ${maxDuration} seconds. Select Record to request microphone access.`
        : "Voice input is not configured or available. Type your question below.",
    );
    updateVoice();
    await loadJobs();
  } catch (error) {
    showError(error);
  }
})();
