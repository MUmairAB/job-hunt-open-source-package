# Application tracker

`jhc track` reads a local mailbox export, keeps job-related email, labels each message, and records application events. It never sends email or contacts a mail server.

```sh
uv run jhc track import --mbox data/mail/Takeout.mbox
uv run jhc track list
uv run jhc track reminders
```

## Import

The importer reads an mbox file such as a Google Takeout export. Messages without a usable date are skipped and counted. Gmail thread IDs, then References and In-Reply-To headers, group messages into threads. HTML-only messages are converted to text.

Only job-related email is stored. Email counts as job-related when it comes from an application platform (LinkedIn, Indeed, Greenhouse, Lever, Ashby, Workday, SmartRecruiters and other applicant-tracking systems), when its subject uses a job word such as application, interview or offer, when its opening uses two job words, or when it continues a thread or comes from an employer domain that earlier application email came from. Importing the same mailbox again adds nothing. Prints show only counts.

## Labels

Each stored email gets one label: `received` (an application was submitted or acknowledged, including LinkedIn Easy Apply and Indeed Apply confirmations), `assessment`, `interview`, `rejection`, `offer`, or `other` (alerts, newsletters, recruiter outreach about roles you did not apply for). Rules decide first, in a fixed order: alerts, newsletters and outreach; offer; rejection; a concrete assessment or interview invitation; acknowledgement. Sentences that only describe what may happen ("if it looks like a fit, we'll invite you to an interview") or what already happened ("thanks for completing the assessment") do not count as invitations. With `--use-model`, email the rules cannot decide goes to the local model configured in `[models]`; otherwise it is labelled `other`. Each email records whether a rule or the model labelled it.

## Applications

Every email labelled other than `other` becomes an application event. The tracker links it to a stored job when the employer and title are clear, otherwise to the application of an earlier email in its thread, otherwise to an earlier application at the same employer with a compatible title, and otherwise starts a new application named by the employer the email states. An application's status is the label of its latest event. `jhc track reminders` lists open applications (not rejected and without an offer) with no new event for `follow_up_days` days, 14 by default; set it in `[tracker]` or pass `--days`.

## Measured behaviour and limits

The [tracker evaluation](../eval/tracker.md) uses a synthetic 100-email mailbox with labels assigned by its author, not by a person; results on real mailboxes may differ. The rules are English-first with a few French phrases. Employer names are read from common phrasings and signatures; unusual layouts can leave an application named after the sender.

## Privacy

Keep mailbox exports under the ignored `data/` directory. Only job-related email is stored, in the local database; nothing leaves the machine unless you configure a model, which must be a local Ollama model behind the same locality checks as extraction.
