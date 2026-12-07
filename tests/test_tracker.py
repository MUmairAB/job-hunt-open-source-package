"""Check tracker rules, linking, storage and the mailbox evaluation offline."""

import json
from contextlib import closing
from dataclasses import replace
from pathlib import Path

import pytest
from typer.testing import CliRunner

from jobcopilot.cli import app
from jobcopilot.db import connect_database, migrate_database
from jobcopilot.evaluation.tracker import (
    TrackerDatasetError,
    load_mailbox,
    run_tracker_evaluation,
    write_mbox,
)
from jobcopilot.runtime import GenerationResult
from jobcopilot.tracker.link import JobRef, link_message, stated_title
from jobcopilot.tracker.mbox import MailMessage, read_mbox
from jobcopilot.tracker.model import rules_then_model
from jobcopilot.tracker.rules import classify, context_keys, is_job_related
from jobcopilot.tracker.store import (
    follow_ups,
    guess_company,
    import_messages,
    list_applications,
    list_unresolved_messages,
)

BASE = MailMessage(
    message_id="<1@x.invalid>",
    thread_key="<1@x.invalid>",
    sender_name="Recruiting",
    sender_address="no-reply@hire.lever.co",
    subject="",
    date="2026-10-01T12:00:00+00:00",
    body_text="",
)


def mail(subject: str, body: str, sender: str = "no-reply@hire.lever.co") -> MailMessage:
    return replace(BASE, subject=subject, body_text=body, sender_address=sender)


@pytest.mark.parametrize(
    "subject,body,label",
    [
        (
            "Application received",
            "Thanks for applying! What happens next: if it looks like a fit, we'll invite you to"
            " a take-home. Strong take-homes move on to a technical interview.",
            "received",
        ),
        (
            "Next steps",
            "Thanks for completing the online assessment. I'd like to set up a 45-minute video"
            " interview next week.",
            "interview",
        ),
        (
            "Next step",
            "We have reviewed your application and would like to invite you to the next step: a"
            " practical exercise.",
            "assessment",
        ),
        (
            "Your application",
            "We were impressed by your background. However, we have decided to move forward with"
            " other candidates.",
            "rejection",
        ),
        ("Offer", "I'm delighted to formally offer you the position of ML Engineer.", "offer"),
        (
            "Votre candidature",
            "Nous avons décidé de poursuivre le processus avec des candidats dont le profil...",
            "rejection",
        ),
        ("8 new jobs for you", "Your job alert for machine learning engineer.", "other"),
        (
            "Quick chat?",
            "I came across your profile and one of our clients is hiring. Interviews start soon.",
            "other",
        ),
    ],
)
def test_rules(subject: str, body: str, label: str) -> None:
    decision = classify(mail(subject, body))
    assert decision is not None and decision.label == label


def test_job_relation_and_undecided_email() -> None:
    personal = mail("dinner sat?", "Bring chili oil.", "friend@mailbox.test")
    assert not is_job_related(personal)
    assert not is_job_related(personal, frozenset({"@mailbox.test"}))
    assert is_job_related(personal, frozenset({"sender:friend@mailbox.test"}))
    assert is_job_related(personal, frozenset({personal.thread_key}))
    assert classify(personal) is not None and classify(personal).label == "other"  # type: ignore[union-attr]
    assert (
        classify(mail("Hello", "Following up on our role discussion and your application.")) is None
    )


def test_model_answers_only_when_rules_cannot() -> None:
    calls: list[str] = []

    class Model:
        def generate(self, request: object) -> GenerationResult:
            calls.append("called")
            return GenerationResult(text='{"label": "interview"}', model="m", device=None)  # type: ignore[arg-type]

    classifier = rules_then_model(Model(), "m")  # type: ignore[arg-type]
    undecided = classifier(
        mail("Hello", "Following up on our role and your application."), frozenset()
    )
    assert undecided is not None and (undecided.label, undecided.rule) == ("interview", "model")
    decided = classifier(mail("Offer", "Pleased to offer you the role."), frozenset())
    assert decided is not None and decided.rule == "offer" and calls == ["called"]


def test_linking_uses_employer_and_longest_title() -> None:
    jobs = [
        JobRef("1", "Northwind Analytics", "Machine Learning Engineer"),
        JobRef("2", "Northwind Analytics", "Senior Machine Learning Engineer"),
        JobRef("3", "Boréal Intelligence", "Ingénieur·e en IA (AI Engineer)"),
        JobRef("4", "Maple Ledger", "Data Scientist"),
    ]
    senior = mail("Northwind Analytics", "Your application for the Senior ML Engineer role.")
    assert link_message(senior, jobs) == jobs[1]
    plain = mail("Northwind Analytics", "Your application for the Machine Learning Engineer role.")
    assert link_message(plain, jobs) == jobs[0]
    vague = mail("Northwind Analytics", "Thanks for your application.")
    assert link_message(vague, jobs) is None
    french = mail(
        "Candidature", "Merci, Boréal Intelligence a reçu votre candidature: Ingénieur·e en IA."
    )
    assert link_message(french, jobs) == jobs[2]
    domain = replace(
        mail("Update", "Thanks for applying."), sender_address="hr@mapleledger.example"
    )
    assert link_message(domain, jobs) is None


@pytest.mark.parametrize(
    "body,title",
    [
        (
            "Thank you for applying to the Machine Learning Engineer, Fraud Detection position.",
            "Machine Learning Engineer, Fraud Detection",
        ),
        ("Thanks for your interest in our Data Scientist role.", "Data Scientist"),
        ("Your application for the Senior ML Engineer role.", "Senior ML Engineer"),
        ("We are hiring for the following position: analyst.", None),
    ],
)
def test_stated_title_drops_lead_in_words(body: str, title: str | None) -> None:
    assert stated_title(mail("Update", body)) == title


def test_lead_in_words_do_not_block_a_link() -> None:
    jobs = [
        JobRef("1", "Copperwren AI", "Machine Learning Engineer"),
        JobRef("2", "Copperwren AI", "Data Scientist"),
    ]
    message = mail(
        "Copperwren AI", "Thank you for applying to the Machine Learning Engineer position."
    )
    assert link_message(message, jobs) == jobs[0]


def test_company_guesses() -> None:
    assert guess_company(mail("Thanks", "Your application was sent to Pinecrest Robotics.")) == (
        "Pinecrest Robotics"
    )
    signed = mail(
        "Chat", "Hi Avery,\nLet's talk.\nMei Tanaka\nTalent Acquisition, Cedarline Logistics"
    )
    assert guess_company(replace(signed, sender_address="mei@cedarline.example")) == (
        "Cedarline Logistics"
    )
    unknown = replace(mail("Hi", "Hello."), sender_name="LinkedIn", sender_address="x@linkedin.com")
    assert guess_company(unknown) == "Unknown employer"


def test_import_is_idempotent_and_lists_follow_ups(tmp_path: Path) -> None:
    from datetime import date

    box = tmp_path / "persona.mbox"
    write_mbox(load_mailbox(), box)
    with pytest.raises(TrackerDatasetError):
        write_mbox(load_mailbox(), box)
    with closing(connect_database(tmp_path / "t.sqlite3")) as connection:
        migrate_database(connection)
        first = import_messages(connection, read_mbox(box), "now")
        again = import_messages(connection, read_mbox(box), "later")
        assert first.read == 100 and first.stored + first.not_job_related == 100
        assert again.stored == 0 and again.duplicates == first.stored
        events = connection.execute("SELECT COUNT(*) FROM application_events").fetchone()[0]
        unresolved = len(list_unresolved_messages(connection))
        assert events + unresolved == sum(
            count for label, count in first.labels.items() if label != "other"
        )
        due = follow_ups(connection, date(2026, 12, 31), 14)
        assert due and all(item.status not in {"rejection", "offer"} for item, _ in due)
        assert follow_ups(connection, date(2026, 9, 1), 14) == []


def test_mailbox_dataset_is_checked(tmp_path: Path) -> None:
    data = load_mailbox()
    broken = dict(data, emails=data["emails"] + data["emails"][:1])
    path = tmp_path / "broken.json"
    path.write_text(json.dumps(broken), encoding="utf-8", newline="\n")
    with pytest.raises(TrackerDatasetError, match="unique"):
        load_mailbox(path)


def test_development_evaluation_reports_counts() -> None:
    report = run_tracker_evaluation("development")
    assert report["items"] == 51 and report["provenance"] == "synthetic"
    assert sum(sum(row.values()) for row in report["confusion"].values()) == 51
    assert report["accuracy"] >= 0.95
    assert report["applications_without_stored_jobs"]["gold_applications"] == 15
    with pytest.raises(TrackerDatasetError):
        run_tracker_evaluation("train")


def test_track_commands(tmp_path: Path) -> None:
    config = tmp_path / "config.toml"
    config.write_text('data_dir = "."\n', encoding="utf-8", newline="\n")
    box = tmp_path / "persona.mbox"
    write_mbox(load_mailbox(), box)
    runner = CliRunner()
    imported = runner.invoke(app, ["track", "import", "--mbox", str(box), "--config", str(config)])
    assert imported.exit_code == 0, imported.output
    assert json.loads(imported.stdout)["read"] == 100
    listed = json.loads(runner.invoke(app, ["track", "list", "--config", str(config)]).stdout)
    assert listed and {"company", "status", "events"} <= set(listed[0])
    due = runner.invoke(
        app,
        ["track", "reminders", "--today", "2026-12-31", "--days", "30", "--config", str(config)],
    )
    assert due.exit_code == 0 and json.loads(due.stdout)["follow_up_days"] == 30
    bad = runner.invoke(app, ["track", "reminders", "--today", "soon", "--config", str(config)])
    assert bad.exit_code == 2
    missing = runner.invoke(
        app, ["track", "import", "--mbox", str(tmp_path / "none.mbox"), "--config", str(config)]
    )
    assert missing.exit_code == 2
    model = runner.invoke(
        app, ["track", "import", "--mbox", str(box), "--use-model", "--config", str(config)]
    )
    assert model.exit_code == 2 and "Set [models] model" in model.output


def test_explicit_other_role_does_not_link_sole_company_job() -> None:
    jobs = [JobRef("1", "Acorn Systems", "ML Engineer")]
    message = mail("Acorn Systems application", "Your application for the Accountant role.")
    assert link_message(message, jobs) is None


@pytest.mark.parametrize(
    "domain", ["gmail.com", "yahoo.co.uk", "arbitrary-provider.example", "employer.example"]
)
def test_shared_mail_domains_do_not_learn_unrelated_senders(domain: str) -> None:
    acknowledgement = replace(
        mail("Application received", "Thanks for applying.", "recruiter@" + domain),
        thread_key="job-thread",
    )
    dinner = replace(mail("Dinner", "Bring a salad.", "friend@" + domain), thread_key="dinner")
    known = frozenset(context_keys(acknowledgement))
    assert not is_job_related(dinner, known)
    assert not is_job_related(dinner, frozenset({"@" + domain}))
    assert is_job_related(replace(dinner, sender_address="recruiter@" + domain), known)
    assert is_job_related(replace(dinner, thread_key="job-thread"), known)


@pytest.mark.parametrize("domain", ["yahoo.co.uk", "arbitrary-provider.example"])
def test_shared_domain_context_is_safe_across_imports(tmp_path: Path, domain: str) -> None:
    acknowledgement = replace(
        mail("Application received", "Thanks for applying.", "recruiter@" + domain),
        message_id="ack",
        thread_key="job-thread",
    )
    dinner = replace(
        mail("Dinner", "Bring a salad.", "friend@" + domain),
        message_id="dinner",
        thread_key="dinner",
    )
    with closing(connect_database(tmp_path / "context.sqlite3")) as connection:
        migrate_database(connection)
        assert import_messages(connection, [acknowledgement], "now").stored == 1

        def forbidden_classifier(message: MailMessage, known: frozenset[str]) -> None:
            raise AssertionError("Unrelated email must not reach the classifier")

        result = import_messages(connection, [dinner], "later", classifier=forbidden_classifier)
        assert result.stored == 0 and result.not_job_related == 1
        assert connection.execute("SELECT COUNT(*) FROM emails").fetchone()[0] == 1


def test_ambiguous_thread_email_waits_for_review(tmp_path: Path) -> None:
    with closing(connect_database(tmp_path / "thread.sqlite3")) as connection:
        migrate_database(connection)
        company = connection.execute(
            "INSERT INTO companies(name, normalized_name) VALUES ('Acorn Systems', 'acorn systems')"
        ).lastrowid
        for title in ("ML Engineer", "Accountant"):
            connection.execute(
                "INSERT INTO jobs(company_id, title, url_canonical, description_text, first_seen, "
                "last_seen, status) VALUES (?, ?, ?, 'Synthetic job', 'now', 'now', 'open')",
                (company, title, "https://example.invalid/" + title.replace(" ", "-")),
            )
        messages = [
            replace(
                mail("Acorn Systems application", f"Thanks for applying for the {title} role."),
                message_id=str(index),
                thread_key="shared-thread",
            )
            for index, title in enumerate(("ML Engineer", "Accountant"))
        ]
        rejected = replace(
            mail("Acorn Systems application", "Unfortunately, we will not be moving forward."),
            message_id="rejected",
            thread_key="shared-thread",
            date="2026-10-02T12:00:00+00:00",
        )
        first = import_messages(connection, messages, "now")
        assert first.applications_created == 2
        summary = import_messages(connection, [rejected], "later")
        assert summary.unresolved_links == 1 and summary.applications_created == 0
        assert [item.status for item in list_applications(connection)] == ["received", "received"]
        assert len(list_unresolved_messages(connection)) == 1
        assert import_messages(connection, [rejected], "again").duplicates == 1
        assert connection.execute("SELECT COUNT(*) FROM application_events").fetchone()[0] == 2


def test_conflicting_title_does_not_mutate_sole_thread_application(tmp_path: Path) -> None:
    acknowledgement = replace(
        mail("Acorn Systems", "Thanks for applying for the ML Engineer role."),
        message_id="ack",
        thread_key="single-thread",
    )
    rejection = replace(
        mail(
            "Acorn Systems", "Unfortunately, your application for the Accountant role was rejected."
        ),
        message_id="reject",
        thread_key="single-thread",
        date="2026-10-02T12:00:00+00:00",
    )
    with closing(connect_database(tmp_path / "conflict.sqlite3")) as connection:
        migrate_database(connection)
        import_messages(connection, [acknowledgement], "now")
        result = import_messages(connection, [rejection], "later")
        assert result.unresolved_links == 1
        assert len(list_applications(connection)) == 1
        assert list_applications(connection)[0].status == "received"


@pytest.mark.parametrize(
    "stored,explicit",
    [
        ("Data Scientist (Remote)", "Accountant (Remote)"),
        ("Data Scientist (Toronto)", "Accountant (Toronto)"),
        ("Data Scientist (Hybrid)", "Accountant (Hybrid)"),
        ("Machine Learning Engineer", "Senior Machine Learning Engineer"),
    ],
)
def test_link_requires_full_explicit_role(stored: str, explicit: str) -> None:
    message = mail("Acorn Systems application", f"Your application for the {explicit} role.")
    assert link_message(message, [JobRef("1", "Acorn Systems", stored)]) is None


def test_translation_alias_can_match_an_explicit_role() -> None:
    job = JobRef("1", "Acorn Systems", "Ingénieur·e en IA (AI Engineer)")
    message = mail("Acorn Systems application", "Thanks for applying for AI Engineer role.")
    assert link_message(message, [job]) == job


def test_common_explicit_role_conflict_does_not_join_thread(tmp_path: Path) -> None:
    acknowledgement = replace(
        mail("Acorn Systems", "Thanks for applying for Machine Learning Engineer role."),
        message_id="ack",
        thread_key="role-thread",
    )
    rejection = replace(
        mail("Acorn Systems", "Unfortunately, your application for Senior ML Engineer role ended."),
        message_id="reject",
        thread_key="role-thread",
        date="2026-10-02T12:00:00+00:00",
    )
    with closing(connect_database(tmp_path / "roles.sqlite3")) as connection:
        migrate_database(connection)
        import_messages(connection, [acknowledgement], "now")
        result = import_messages(connection, [rejection], "later")
        assert result.unresolved_links == 1
        assert list_applications(connection)[0].status == "received"
