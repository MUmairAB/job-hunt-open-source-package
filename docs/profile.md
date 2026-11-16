# Candidate evidence

The matcher, gap report and drafting features only use claims that cite an evidence item. Evidence comes from five local or permitted sources, each imported with `jhc profile import`.

| Source | Input | What becomes evidence |
| --- | --- | --- |
| CV | Markdown or plain-text file | Each list entry, with its heading chain as context. A level-1 heading that opens the file is read as the name unless it names a section such as Experience; every other heading starts a section. With headings, entries before the first section (contact lines) are skipped; without headings, every entry is kept. A CV with no list entries is refused rather than imported empty. PDF and Word files must be converted to text first. |
| LinkedIn | Unzipped official data export | Profile summary, each position, each listed skill and each education entry. Files are recognized by their column headers, so file names may vary. Connections are stored separately for referral matching. LinkedIn itself is never contacted. |
| GitHub | Username, or a directory of saved API responses | One item per non-fork repository with a description or README prose, including its languages and topics. |
| Portfolio | HTTPS page URLs, or saved HTML files | Paragraphs and list items of at least 40 characters inside the page's main content; navigation, headers, footers, scripts and styles are ignored. |
| Notes | Directory of Markdown files | Each list entry, or each paragraph when a note has no list. |

```sh
uv run jhc profile import --cv data/profile/cv.md --linkedin data/linkedin --notes data/notes
uv run jhc profile import --github-user your-username --portfolio https://portfolio.example/
uv run jhc evidence list --status pending
uv run jhc evidence confirm EV-001 EV-002
uv run jhc evidence reject EV-003
```

## Identity and review

Every item has a stable ID such as `EV-001`. Importing a source again keeps the IDs of unchanged items. Items with a natural identity (a repository, a LinkedIn position, a listed skill) keep their ID when their text changes, and return to pending review. An item that disappears from its source becomes `withdrawn` instead of being deleted, so earlier citations stay traceable; withdrawn items cannot be confirmed. Review statuses are `pending`, `confirmed`, `rejected` and `withdrawn`.

## Skills

Each item is linked to the skills it states, using the shipped skill list (77 curated skills and their aliases) plus skills approved through `jhc skills`. Matching follows casing rules so ordinary words do not count: short lowercase aliases match their uppercase form ("ML", "NLP", "RAG"); short names, acronyms and everyday words such as React, Spark, Go and R match only as written; "CV" is never read as computer vision. Skills outside that vocabulary are not linked from evidence.

## Network use

GitHub import reads at most the 20 most recently pushed public repositories, using one listing request plus a languages and a README request per repository, all to `api.github.com` without authentication. GitHub documents a limit of 60 unauthenticated requests per hour and returns 403 or 429 when it is exhausted; the import then stops with an error ([REST API documentation](https://docs.github.com/en/rest/repos/repos), checked 15 November 2026). A missing README is not an error. Portfolio pages are fetched only from the exact hosts given, over HTTPS; local, private and LinkedIn or Indeed addresses are refused. Both use the bounded source transport described in [source transport](source-transport.md).

## Fictional persona and acceptance check

The repository includes a fictional candidate, Avery Synthetic, in `demo/persona/`: a CV, a LinkedIn-style export with 50 fictional connections, saved GitHub responses, a portfolio page, notes, and a one-page brief used for ranking labels. `jhc eval` imports the persona into an empty database and compares the result with `demo/persona/evidence-reference.json`, a fixed list of 35 expected items and their skills; all 35 match. The reference was fixed before the importers existed. This checks the intended rules on one synthetic profile; it does not establish accuracy on arbitrary real CVs.

## Referrals

`jhc referrals find JOB_ID` lists imported LinkedIn connections who work at the job's employer. Machine-learning, AI and data-science roles come first, then recruiters and talent partners, then other engineers and developers, then everyone else. Ties go to the closer employer match, then to the more recent connection. Nothing is sent: the command only lists people, and the user decides whether to contact anyone.

A connection's company field is compared with every employer in the local directory after removing punctuation, Latin accents and trailing legal forms such as "Inc.":

| Result | Rule | Example | Listed |
| --- | --- | --- | --- |
| exact | Same name | "COHERE, Inc." for Cohere | Yes |
| variant | The brand part of a directory name, or the name outside a parenthetical | "Cerebras" for Cerebras Systems; "Sentry (Functional Software)" for Sentry | Yes |
| possible | A directory name followed only by descriptor words such as "Technologies", "Media" or "Financial", or a tie between employers | "Linear Technology" for Linear | Only with `--include-possible`, marked for confirmation |
| none | Anything else | "Linear Algebra Club" | No |

Each connection is matched against the whole directory, so a connection whose company field names another employer more closely is never listed for this one. `jhc referrals match` stores exact and variant matches on the connections; LinkedIn import runs it automatically, and running it again after the directory gains employers refreshes the stored matches. `find` always matches afresh.

On the persona's 50 fictional connections, strict accuracy is 0.84 (42 of 50): no exact or variant match named the wrong employer, and the 8 misses are correct employers marked possible, such as "KOHO Financial" for KOHO. Counting possible matches as predictions gives 0.96 (48 of 50); the two errors are look-alike employers, "Ada Health" for Ada and "Linear Technology" for Linear. The same developer wrote the connections, their reference employers and the matching rules, so these figures show that the rules behave as intended on the cases they were written for. Real exports have more varied company fields, and larger directories produce more ties.

## Privacy

Real evidence belongs under the ignored `data/` directory. Imports print only counts and file names. Connections keep only a name, company, position and connection date; email addresses and profile URLs in the export are not stored. Nothing is uploaded except the GitHub and portfolio requests above.
