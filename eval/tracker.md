# Email tracker evaluation

This protocol measures how well the tracker labels job-search email and links it to applications. It was fixed on 15 November 2026, before the test split was scored. Results are added below only after each run.

## Dataset

`datasets/email-tracker.json` holds a synthetic mailbox for the fictional candidate Avery Synthetic: 100 emails in 43 threads, covering 30 job applications and 13 unrelated threads. Employers, people and addresses are invented; the only real names are application platforms whose notification formats the tracker must recognize (LinkedIn Easy Apply, Indeed Apply and applicant-tracking systems). The mailbox and its machine-proposed labels were fixed before the classifier existed. Cases include warm or indirect rejections, rejections after interviews, interview invitations that mention an assessment, assessment reminders, recruiter outreach about other roles, job alerts, two French emails, a generic subject with the outcome only in the body, and an HTML-only email. No person has reviewed the labels (`review_status` is `NOT_REVIEWED`). `demo/persona/mail/persona.mbox` contains the same 100 emails as an mbox file.

| Label | Development | Test |
| --- | --- | --- |
| received | 15 | 13 |
| assessment | 5 | 5 |
| interview | 8 | 8 |
| rejection | 10 | 10 |
| offer | 2 | 2 |
| other | 11 | 11 |
| **Total** | **51** | **49** |

Threads are split whole and every employer's threads share a split.

## Methods

- **Rules (primary).** The job-related filter, then ordered rules: alerts, newsletters and recruiter outreach; offer; rejection; a concrete assessment or interview invitation; acknowledgement. An email the rules leave undecided counts as `other`.
- **Rules with a local model (secondary).** The same rules; undecided email goes to `qwen2.5:7b-instruct-q4_K_M` through the project's local Ollama adapter with prompt `tracker-labels-v1` and a JSON schema limited to the six labels. On its own, without rules, the model labelled 49 of 51 development emails correctly.

Linking matches each application email to one of the dataset's 30 jobs by employer and title, falling back to an earlier email in the same thread. Separately, the emails are imported into empty storage with no stored jobs, and the tracker groups them into applications by thread, employer and stated title.

## Development

The rules were written while reading development emails only. The author of the rules did not read test emails. The first complete version labelled 43 of 51 development emails correctly and linked 33 of 40 application emails; its errors came from a filter that dropped employers' own replies, an overly broad past-tense rule, and missing interview phrasings. The version frozen for test labels all 51 development emails correctly, links all 40, and rebuilds all 15 development applications without stored jobs. These development figures measure fit to the examples the rules were written from, not accuracy on new mail.

## Test and metrics

The test split is scored once with the committed rules. Reported for each method: label accuracy over all test emails, the confusion matrix, per-label precision and recall, the number of undecided emails, job-link accuracy over application emails, and the number of applications rebuilt exactly without stored jobs (all of an application's emails in one tracked application, with no other application's emails). Any change prompted by test results makes later test results exploratory.

## Results

The test split was scored once, on 15 November 2026, with the rules frozen in the commit "Label, link and store job-search email with jhc track" ([rules](reports/tracker-rules-test.json), [rules with the model](reports/tracker-rules-model-test.json)).

| Historical method | Label accuracy | Undecided | Standalone job links | Historical grouping count |
| --- | --- | --- | --- | --- |
| Rules | 0.82 (40 of 49) | 8, counted as other | 33 of 38 | 12 of 15 |
| Rules with Qwen2.5 7B for undecided email | 0.90 (44 of 49) | 0 | 37 of 38 | 12 of 15 |

With the model, rejections were all found (10 of 10) and offers were exact (2 of 2); received reached 12 of 13, assessment 4 of 5 and interview 6 of 8. Without the model, the 8 undecided emails included 3 rejections, which the model then labelled correctly. The rules labelled every development email correctly but 82% of test emails, so the development figures overstate their accuracy on new mail. The labels are machine-proposed and unreviewed, and one synthetic mailbox cannot represent real inboxes. These results are not evidence about real mailboxes; reviewing the labels, or labelling a sample of a real mailbox locally, would give a stronger measure.

## Runtime evaluation, version 2

The original evaluator linked jobs separately from runtime storage, and its application grouping check considered only emails that had been placed. A grouping count could therefore pass while missing messages. Those historical counts are retained above for traceability and are not full reconstruction accuracy.

Version 2 imports the messages through the actual tracker with stored jobs, then repeats without stored jobs. It requires every reference message to occupy one application with no extra event members. Missing, rejected and ambiguous links stay in the denominator; invalid classifier outputs count as failures. Identical message/context classifier requests are cached between the two passes. Reports record source and dataset hashes.

The [current runtime result](reports/tracker-rules-runtime-test.json) is **exploratory on the previously used test split**: 40/49 labels correct (0.8163), 23/38 job links correct, and 5/15 applications fully rebuilt without stored jobs. One link remained unresolved with stored jobs; there were no classifier failures. The model-assisted path was not rerun with this evaluator. The stricter linking policy prioritizes avoiding unsupported attachments and leaves more messages unlinked. These results show a substantial remaining limitation in application reconstruction; they are not directly comparable to the original grouping count.

### Title extraction fix, 6 December 2026

The rule that reads a role from phrases such as "for the X position" also captured lead-in words. "Thank you for applying to the Machine Learning Engineer position" gave the title "applying to the Machine Learning Engineer", which matched no job, so the email stayed unlinked or started a separate application. The rule now keeps the text after the last "the", "our", "a" or "an" that still contains a role word, and states no title when none remains. With this change the [development result](reports/tracker-rules-development.json) is 51/51 labels, 40/40 job links and 10/15 applications fully rebuilt without stored jobs, up from 28/40 links and 4/15 applications. These are development figures, measuring fit to emails the rules were written from.

The fix was written after reading the titles extracted from the whole synthetic mailbox, test emails included. The test split was not rescored; any later test result for the tracker is exploratory.
