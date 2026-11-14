# Extraction review packets

`prepare_extraction_review(connection, count=60, job_ids=None)` prepares a blind packet of stored job descriptions for independent owner annotation. It returns a JSON-compatible dictionary and does not modify or commit the database. It reads only jobs, companies, source links and raw source snapshots. Existing extracted fields, skill predictions, owner preference labels, model outputs and scores are excluded.

An optional `job_ids` collection restricts the source-backed cohort before any source description is selected or exported. IDs must be unique positive SQLite integers; missing or unbacked IDs fail explicitly. The requested count is filled only from that cohort. Filter metadata records whether IDs were supplied, the sorted requested IDs and the source-backed candidate count. IDs supplied by a caller establish a selection cohort, not job eligibility or human labels.

Selection is deterministic: sort companies by their stored normalized name, sort jobs within each company by database ID, then take one job from each company in turn until the requested count is reached. Each job appears once. This balances representation across companies; it is not a random sample of the labour market. A count outside 1–1000 or too few source-backed jobs causes an error. A version-1 source envelope must pass its content-hash and identity checks, and its description must exactly match the current job text. For multiple matching snapshots, the most recent fetch timestamp and then largest snapshot ID win.

Each item contains the unchanged Unicode source text, its UTF-8 SHA-256, original source URL and provider ID, database job ID, raw snapshot ID and content hash, snapshot timestamp, and a stable company group ID derived from the normalized company name. No predicted field is inserted into the label slots. All slots start as `null`, the reviewer is unset, and review status is `NOT_REVIEWED`. The packet starts as `DRAFT_NOT_FOR_SCORING`; every split is `UNASSIGNED` and split review is pending. A prepared packet is neither a human-labelled evaluation set nor a measured extraction result.

Keep real packets and completed labels under ignored `data/annotations/`. Export with exclusive file creation, and never overwrite an existing owner packet. Keep the original blank export unchanged and make a separate working copy for review. Preserve `packet_id`, item IDs, grouping IDs, source text, hashes and source provenance in that copy. The packet ID identifies the original blank export, not a checksum that should be recomputed after editing labels. Record actual reviewer provenance only after review; a pseudonymous reviewer ID is sufficient. Do not publish postings or labels without redistribution approval.

## Label rubric

Read the source text without model predictions beside it. Annotate only facts supported by that exact text. Every known scalar value and every list entry needs a span shaped as `{"start": 0, "end": 6, "quote": "Python"}`. This is a synthetic span example. Offsets are zero-based Unicode code points, start inclusive and end exclusive: `source_text[start:end]` must equal `quote`. Count accents and emoji as Python characters, not UTF-8 bytes or UTF-16 units. Do not normalize whitespace, punctuation or Unicode in the source to make a span fit.

| Label slot | Owner judgment |
| --- | --- |
| `title` | A stated role title, with evidence. Leave `null` when the description does not state it; do not copy the database title into a label. |
| `seniority` | `junior`, `intermediate`, `senior` or `unknown`. Use explicit level language; do not infer from company prestige or model suggestions. |
| `locations` | List stated work locations with evidence for each. Distinguish permitted hiring locations from office addresses or customer locations. |
| `remote_type` | `remote`, `hybrid`, `onsite` or `unknown`, based on stated work arrangements. A remote role can still restrict hiring location. |
| `visa_sponsorship` | `yes`, `no` or `unknown`. General work-authorization requirements do not establish sponsorship availability. Preserve conditions and negation. |
| `years_experience` | Stated minimum and/or maximum years plus a span. Keep an unstated bound `null`; do not derive years from seniority. |
| `must_have_skills` | Skills explicitly required, each with a span. Keep alternatives and qualification conditions in `field_notes`; do not silently treat every alternative as mandatory. |
| `nice_to_have_skills` | Skills explicitly preferred or optional, each with a span. Do not promote a preference into a requirement. |
| `salary` | Stated minimum and/or maximum, currency and pay period plus a span. An unstated bound is `null`; unstated currency/period is `unknown`. Do not infer annual pay, currency or an exchange rate. |

Categorical values use `{"value": "unknown", "span": null}` when the text is silent. For known scalar values use `{"value": <value>, "span": <span>}`. Years and salary use their numeric fields and a shared `span`. Use `null` for absent optional facts and an empty array for absent list facts only after reading the item. Blank slots alone do not establish an absence judgment.

Record contradictory, ambiguous or conditional language under the relevant key in `field_notes`, including the source quotes and the unresolved question. Leave that item under review until the judgment is resolved. Do not remove difficult items because a model performs poorly. For each completed item set `review_status` to `HUMAN_REVIEWED`, `annotation_provenance` to `human_reviewed`, and fill `reviewer_id` and `reviewed_at` truthfully. Preserve prior versions and disagreements. No automated label validator or scoring importer is provided by this exporter.

## Split review before scoring

Keep company groups together when assigning development and test splits. Review cross-company duplicates and near-duplicates and merge their split constraints before approving the split; company grouping alone does not detect every duplicate. Declare grouping and ambiguity rules before measurement. A split remains unapproved while any such review is pending.

Use development labels for prompt, schema, model or threshold choices. Hold final test labels out of those choices, teacher labelling and training. If test results influence a later choice, report the result as exploratory and establish a fresh holdout for a confirmatory claim. The packet remains `DRAFT_NOT_FOR_SCORING` until owner labels and split review are complete. This exporter never marks those steps complete or reports human accuracy, extraction F1 or inter-rater agreement.


## Optional title-keyword cohort

A separate private preparation can choose IDs by applying the case-insensitive title pattern `\b(machine learning|ML|AI|applied scientist|research scientist|data scientist|deep learning|computer vision|research engineer)\b` to stored job titles, then pass those IDs to the exporter. Record that exact pattern, case handling and matching-cohort count in the packet metadata. This is a title-keyword filter; it can include unrelated uses of an acronym and miss relevant roles with different titles. It makes no claim about junior/intermediate seniority, Canadian work eligibility, sponsorship or location. All seniorities and locations remain in scope until explicitly reviewed.

Create this as a new private packet with exclusive file creation. Preserve any previously prepared broad packet and any owner edits. Keyword filtering neither fills label slots nor approves splits.
