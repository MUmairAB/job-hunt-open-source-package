# Application tracker

`jhc track` reads a local mailbox export, keeps job-related email, labels each message, and records application events. It never sends email or contacts a mail server.

```sh
uv run jhc track import --mbox data/mail/Takeout.mbox
uv run jhc track list
uv run jhc track reminders
uv run jhc track unresolved
```

## Import

The importer reads an mbox file such as a Google Takeout export. Messages without a usable date are skipped and counted. Gmail thread IDs, then References and In-Reply-To headers, group messages into threads. HTML-only messages are converted to text.

Only email that passes the job-related filter is stored. Signals include an application-platform sender, job words in the subject or opening, and earlier application email in the same thread or from the same sender. An application message does not make all mail from its domain job-related. This is a heuristic filter, so review the imported messages before relying on their classifications. Importing the same mailbox again adds nothing. Import output shows only counts, including unresolved links.

## Labels

Each stored email gets one label: `received` (an application was submitted or acknowledged, including LinkedIn Easy Apply and Indeed Apply confirmations), `assessment`, `interview`, `rejection`, `offer`, or `other` (alerts, newsletters, recruiter outreach about roles you did not apply for). Rules decide first, in a fixed order: alerts, newsletters and outreach; offer; rejection; a concrete assessment or interview invitation; acknowledgement. Sentences that only describe what may happen ("if it looks like a fit, we'll invite you to an interview") or what already happened ("thanks for completing the assessment") do not count as invitations. With `--use-model`, email the rules cannot decide goes to the local model configured in `[models]`; otherwise it is labelled `other`. Each email records whether a rule or the model labelled it.

## Applications

The tracker links application email to a stored job when both employer and title have positive support. A title stated in a phrase such as "for the Data Scientist role" counts only when it contains a role word such as engineer, scientist or analyst; lead-in words such as "applying to the" are dropped. Otherwise it can join a unique compatible application in the thread, match an earlier application at the same employer with a compatible title, or start a new application named by the employer the email states. A generic message in a thread containing multiple applications stays unresolved and does not change either status. `jhc track unresolved` lists those messages' IDs, subjects, dates and labels for review, without their bodies. Manual link resolution is not yet implemented.

An application's status is the label of its latest linked event. `jhc track reminders` lists open applications (not rejected and without an offer) with no new event for `follow_up_days` days, 14 by default; set it in `[tracker]` or pass `--days`.

## Measured behaviour and limits

The [tracker evaluation](../eval/tracker.md) uses a synthetic 100-email mailbox with labels assigned by its author, not by a person; results on real mailboxes may differ. The rules are English-first with a few French phrases. Employer names are read from common phrasings and signatures; unusual layouts can leave an application named after the sender.

## Privacy

Keep mailbox exports under the ignored `data/` directory. Only job-related email is stored, in the local database; nothing leaves the machine unless you configure a model, which must be a local Ollama model behind the same locality checks as extraction.
