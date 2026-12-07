# Matching, gaps and referrals

`jhc match` ranks stored open jobs for the candidate. Each result explains its position: the requirements backed by evidence (with evidence IDs), the missing ones, and red flags from the hard filters. `jhc gaps` turns the requirements of wanted jobs into a short list of actions. `jhc referrals draft` writes a referral request that cites evidence. Nothing is sent or submitted.

```sh
uv run jhc match --limit 20
uv run jhc gaps
uv run jhc referrals find 42
uv run jhc referrals draft 42 7
```

All three read storage without modifying it. Matching uses only evidence marked confirmed with `jhc evidence confirm` (see [candidate evidence](profile.md)).

## Settings

Matching reads the `[target]`, `[match]` and `[models]` tables of the configuration file:

```toml
[target]
roles = ["Machine Learning Engineer", "AI Engineer", "Applied Scientist"]
seniority = ["junior", "intermediate"]   # any of intern, junior, intermediate, senior, lead
work_countries = ["Canada"]               # where you need no sponsorship
commute_cities = ["Toronto", "Waterloo"]  # onsite and hybrid roles must be here
remote = true                             # accept remote roles open to a work country
relocate = false                          # accept onsite roles anywhere in a work country
max_years_required = 4

[match]
coverage_weight = 1.0
profile_weight = 1.0
role_weight = 1.0
nice_to_have_weight = 0.5   # per skill, relative to a must-have
related_skill_credit = 0.5  # for evidence of a related skill
# extractor_version = "..."  # needed only when storage holds several extraction versions

[models]
backend = "ollama"
endpoint = "http://127.0.0.1:11434"
embedding_model = "nomic-embed-text:v1.5"
allow_cpu_fallback = true
```

Without an embedding model, matching still runs: the profile similarity is left out and titles are compared with the target roles word by word.

## Hard filters

Each filter passes, fails, or is unclear when the posting does not say. Unclear jobs stay in the ranking with a red flag. Jobs that fail any filter rank after every job that does not.

| Filter | Rule |
| --- | --- |
| Location | A remote option passes when it is open to a work country, including "North America" and "Worldwide". An onsite or hybrid option passes in a commute city, or anywhere in a work country when relocation is accepted. An option naming only a work country or region, or one that cannot be placed, is unclear. |
| Sponsorship | Applies only when every acceptable location is outside the work countries: "no sponsorship" fails, an unstated policy is unclear. A refusal to sponsor in a country where you can already work is ignored. |
| Seniority | A title marker decides first. Staff, principal, lead, manager, director, head, VP, vice president, chief and distinguished mean lead level, except in "lead scoring" and "lead generation". Senior and sr. mean senior; intern, internship and co-op mean intern; junior, jr, entry level, new grad and early career mean junior. A Roman numeral I to V at the end of the title, or before a comma, parenthesis, dash or slash, maps from junior (I) through intermediate (II) to senior; so does a digit 1 to 5 straight after engineer, scientist, developer, analyst or researcher, so "GPT-4" carries no level. "Member of Technical Staff" carries no level either. Without a marker, the extracted level is used. A level outside the target fails, except that a senior title passes when the stated minimum years fit `max_years_required`. A minimum above that limit fails whatever the title. |

Locations come from the job board's field and from the extracted locations. The board's field is authoritative: when any of its options can be placed, extracted locations count only if they can be placed too. A small gazetteer places countries, multi-country regions, Canadian provinces, US states and common cities. It reads "London, Ontario" as Canada, "Sunnyvale, CA" as California and "Vancouver, WA" as the United States: a US state code wins over a Canadian city name, but not over a city from a third country, so "Bangalore, IN" stays in India. In the 3,574 stored postings, 68 of 4,367 location options (1.6%) could not be placed; most were store addresses or a bare "Remote". Commute cities are matched by name. A commute city may name its region after a comma, as in "London, Ontario", and then the posting must be in that region's country. Otherwise a city the gazetteer knows must be in its own country, so "Waterloo, Belgium" does not count as Waterloo and a bare "London" means the one in the United Kingdom.

## Score

A job's score is the weighted mean of three components between 0 and 1:

- **Coverage:** the share of the job's approved skill requirements backed by confirmed evidence. Nice-to-haves count half as much as must-haves by default. Evidence for a curated related skill, such as Flask for FastAPI, earns half credit. Requirements come from the stored extraction when it produced at least one approved skill; otherwise the description is scanned for approved skill names, all treated as must-haves, and a red flag says so. Extracted names outside the approved vocabulary are listed as unrecognized, not counted.
- **Profile:** cosine similarity between an embedding of the candidate profile (target roles followed by every confirmed evidence item) and an embedding of the posting.
- **Role:** the highest cosine similarity between the job title and a target role.

Profile and role similarities are rescaled to 0–1 across the jobs being ranked, so the weights compare like with like. Ties keep job ID order.

The skills graph behind coverage connects jobs, employers, skills, evidence and connections: a job REQUIRES a skill, evidence DEMONSTRATES a skill, a skill is RELATED_TO a curated neighbour, and a connection WORKS_AT an employer. It is built in memory with NetworkX for each command. The 58 related pairs ship in `graph/skill_relations.json` and name only skills from the curated list.

## Gap report

`jhc gaps` and the daily digest use the top 20 matches that pass the filters. Jobs labelled interested in storage take their place when such labels exist, but no command sets those labels yet. For each approved skill those jobs require, it counts the jobs and suggests one action:

| Action | When |
| --- | --- |
| add to CV | Confirmed evidence exists, but none of it is from the CV. |
| review evidence | Only unconfirmed evidence mentions the skill. |
| build a small project | No evidence, but a related skill is evidenced; the report names it. |
| learn | Nothing related is evidenced. |

Skills already backed by confirmed CV evidence are not gaps.

## Referral drafts

`jhc referrals draft JOB_ID CONNECTION_ID` writes a short request to a connection at the job's employer (see [referrals](profile.md#referrals) for how connections are matched). It picks up to two confirmed evidence items that directly back the most matched requirements, preferring must-haves, and quotes their text, cutting long items at a sentence or word boundary. Every statement about the candidate is therefore evidence text, and each cited evidence ID is listed after the draft. Unless the employer match is exact, the draft asks you to confirm where the connection works, because a variant can name a different employer ("Ada" for Ada Health).

## Embeddings

`OllamaEmbedder` applies the same locality checks as [local generation](local-models.md): cloud features disabled, one exact installed GGUF tag with a digest, and the embedding capability. The digest is checked again after each batch. Postings longer than 16,000 characters are cut before embedding, and each text is a separate request, so the daemon's truncation at the model's context is visible per input. Both kinds count as truncated postings; some model families report one token fewer than the context when they truncate, so that count also marks truncation. A truncated profile is reported separately. Inputs get the prefixes their model family expects: `search_query:` and `search_document:` for nomic-bert models, and a task instruction on queries for Qwen3 embedding models.

Vectors are cached in `embeddings.sqlite3` in the data directory, keyed by model digest, context size and a hash of the exact input. Deleting the file only costs time.

On an Apple M3 Pro with 18 GB of memory, ranking all 3,574 stored postings with `nomic-embed-text:v1.5` took about 8 minutes the first time, almost all of it embedding. With the cache filled, a run took about 8 seconds and peaked at about 350 MB of memory. The model reads at most 2,048 tokens, and 235 of the 3,574 postings were truncated.

## Evaluation and limits

The ranking evaluation protocol, with a keyword-only and an embedding-only baseline, is in [eval/ranking.md](../eval/ranking.md).

Known limits:

- Requirements depend on the extraction; the frozen Qwen2.5 14B extraction reached a skill F1 of 0.38 against owner labels on held-out postings. When the extraction finds no approved skill, the keyword scan sees only names in the curated vocabulary.
- Title levels are rules, not a model; employers use titles differently.
- The gazetteer covers common places only. Unplaced options make the location unclear rather than failed, which keeps some foreign postings in the passing group.
- Similarities depend on the embedding model and on truncation of long postings.
