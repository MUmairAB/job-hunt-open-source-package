"""Decide whether an email concerns job search, and classify it by rules.

Labels say what an email tells the candidate about an application:
received, assessment, interview, rejection, offer, or other. Rules run in a
fixed order: alerts, newsletters and recruiter outreach first, then offer,
rejection, a concrete assessment or interview invitation, and finally an
acknowledgement. Sentences that only describe what may happen ("if it looks
like a fit, we'll invite you…") or what already happened ("thanks for
completing the assessment") do not count as invitations. When no rule
applies to a job-related email, the result is undecided, so a local model may
decide.
"""

import re
import unicodedata
from dataclasses import dataclass
from typing import Literal

from jobcopilot.tracker.mbox import MailMessage

Label = Literal["received", "assessment", "interview", "rejection", "offer", "other"]
LABELS: tuple[Label, ...] = ("received", "assessment", "interview", "rejection", "offer", "other")

PLATFORM_DOMAINS = (
    "ashbyhq.com",
    "bamboohr.com",
    "greenhouse-mail.io",
    "greenhouse.io",
    "icims.com",
    "indeed.com",
    "indeedemail.com",
    "jobvite.com",
    "lever.co",
    "linkedin.com",
    "myworkday.com",
    "smartrecruiters.com",
    "successfactors.com",
    "taleo.net",
    "workable.com",
)
JOB_WORDS = re.compile(
    r"\b(applications?|applied|applying|candidature|candidat|interviews?|entrevue|assessment"
    r"|take-home|offer|offre|recruit\w*|position|poste|role|hiring|job)\b"
)
ALERT_SENDER = re.compile(r"^(job)?alerts?(-noreply)?@|^jobalerts")
ALERT_SUBJECT = re.compile(r"\bnew jobs?\b|\bjob alert\b|\bjobs you may be interested\b")
NEWSLETTER_SENDER = re.compile(r"^(newsletter|news|digest|updates)@")
NEWSLETTER_SUBJECT = re.compile(r"^issue #?\d+")
OUTREACH = re.compile(
    r"came across your profile|reaching out (to you )?directly|one of our clients"
    r"|i hope you don'?t mind (me )?reaching out|interested in a (new|different) (role|opportunity)"
)
APPLICATION_CONTEXT = re.compile(
    r"your application|you applied|application you submitted|applied (for|to)|for applying"
    r"|votre candidature|your candidacy"
)
OFFER = re.compile(
    r"offer you the (position|role)|formally offer|pleased to offer|delighted to (formally )?offer"
    r"|confirm the offer|offer letter|offer package|extend (you )?(an|the|a formal) offer"
    r"|your offer from|vous offrir le poste|offre d'emploi"
)
OFFER_SUBJECT = re.compile(r"\boffer\b|\boffre\b")
REJECTION = re.compile(
    r"\bunfortunately\b|decided to (move|proceed|go|pursue|continue)\w*( forward)? with"
    r" (other|another|a different|a candidate|candidates)"
    r"|(not|won't|will not) be (moving|proceeding|progressing|advancing)( forward)?"
    r"|(not|no longer) (to )?(move|proceed|progress|advance)\w*( forward)? with your"
    r"|position has (now )?been filled|going to go with a candidate|go with another candidate"
    r"|prioriti[sz]ing (other )?candidates|regret to inform|no longer under consideration"
    r"|decided not to (move|proceed)|not selected|other candidates whose|candidates whose"
    r" (experience|background|profile)s? (more closely|better)"
    r"|poursuivre (le processus )?avec d'autres|poursuivre le processus avec des candidat"
    r"|ne pas donner suite|pas retenu"
)
ASSESSMENT = re.compile(
    r"\b(complete|start|take|submit|begin)\b[^.]{0,60}\b(assessment|take-home|exercise|challenge"
    r"|coding test|technical test)"
    r"|invite you to (our|a|an|the)[^.]{0,40}\b(take-home|assessment|exercise|challenge)"
    r"|(next (stage|step)[^.]{0,40}\b(take-home|assessment|exercise|challenge))"
    r"|have not yet submitted|assessment (expires|link|deadline)|\bnot yet (started|submitted)"
)
ASSESSMENT_SUBJECT = re.compile(r"assessment|take-home|exercise|challenge|coding test|évaluation")
# An interview invitation asks for a time or proposes a meeting.
INTERVIEW = re.compile(
    r"(schedule|book|set up|arrange|find a time for)\b[^.]{0,60}\b(interview|call|chat|screen"
    r"|conversation)"
    r"|invite you to (a|an|the|our)[^.]{0,40}\b(interview|final round|call|onsite)"
    r"|(like|love|want) to (have|set up|schedule|arrange|invite you to)[^.]{0,40}\b(interview"
    r"|call|chat|conversation|final round)"
    r"|(move|reschedule|moving) (today's|your|the|our)[^.]{0,30}\binterview"
    r"|open to a [^.?]{0,40}\b(chat|call|conversation)|would [^.?]{0,60}\bwork\?"
    r"|would .{0,40}\btime to (talk|chat|speak)|when: .*(am|pm)|planifier une entrevue"
)
# Interview words without a request; they count only when no acknowledgement is present,
# because acknowledgements describe the process ("…move on to a technical interview").
INTERVIEW_MENTION = re.compile(r"phone screen|video interview|technical interview|final round")
INTERVIEW_SUBJECT = re.compile(
    r"interview|phone screen|^invitation:|\bchat\b|\bcall\b|schedule|entrevue|next steps"
)
CONDITIONAL = re.compile(
    r"\bif\b|\bwhat happens next\b|\btypically\b|\busually\b|\bmay (also )?ask\b|\bsi\b"
)
PAST = re.compile(
    r"\b(completing|completed|submitted) (the |your |an |our )?([\w-]+ )?(assessment|take-home"
    r"|exercise|challenge)|great work on|reviewed your (take-home|assessment|submission|exercise)"
    r"|\bthanks (again )?for (completing|taking)"
)
RECEIVED = re.compile(
    r"thank(s| you) for (applying|your application|submitting)|application (has been |was )?"
    r"(received|submitted|sent)|we('ve| have) received your application|your application was sent"
    r"|application was submitted|indeed application:|application received|application confirmation"
    r"|confirm (that )?we('ve| have)? received your application|received your application"
    r"|is now in our system|bien re[cç]u votre candidature|confirmation de votre candidature"
)


@dataclass(frozen=True)
class Classification:
    label: Label
    rule: str


def _plain(text: str) -> str:
    return " ".join(unicodedata.normalize("NFC", text).casefold().split())


def _sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[.!?])\s+|\n+", text)
    return [_plain(part) for part in parts if part.strip()]


def _domain(address: str) -> str:
    return address.rpartition("@")[2].casefold()


def sender_context_keys(thread_key: str, sender: str) -> set[str]:
    """Relate later email only by exact sender or thread."""
    return {thread_key, "sender:" + sender.casefold()}


def context_keys(message: MailMessage) -> set[str]:
    """Return thread and exact-sender context keys."""
    return sender_context_keys(message.thread_key, message.sender_address)


def is_job_related(message: MailMessage, known: frozenset[str] = frozenset()) -> bool:
    """Keep email from application platforms, known threads or senders, or about jobs.

    `known` holds thread and exact-sender keys of earlier job-related email.
    Domains alone never establish a relation. An email is about jobs when its
    subject uses a job word, or its opening uses two job words.
    """
    domain = _domain(message.sender_address)
    if any(domain == item or domain.endswith("." + item) for item in PLATFORM_DOMAINS):
        return True
    if message.thread_key in known or JOB_WORDS.search(_plain(message.subject)):
        return True
    if sender_context_keys(message.thread_key, message.sender_address) & known:
        return True
    opening = _plain(message.body_text[:1500])
    return len(JOB_WORDS.findall(opening)) >= 2


def _first_invitation(sentences: list[str], acknowledged: bool) -> Label | None:
    for sentence in sentences:
        if CONDITIONAL.search(sentence):
            continue
        interview = INTERVIEW.search(sentence) or (
            None if acknowledged else INTERVIEW_MENTION.search(sentence)
        )
        assessment = None if PAST.search(sentence) else ASSESSMENT.search(sentence)
        if interview and assessment:
            return "assessment" if assessment.start() < interview.start() else "interview"
        if assessment:
            return "assessment"
        if interview:
            return "interview"
    return None


def classify(message: MailMessage, known: frozenset[str] = frozenset()) -> Classification | None:
    """Return a label and the rule that chose it, or None when rules cannot decide."""
    subject = _plain(message.subject)
    body = message.body_text
    text = _plain(f"{message.subject}\n{body}")
    local = message.sender_address.casefold()
    if ALERT_SENDER.search(local) or ALERT_SUBJECT.search(subject):
        return Classification("other", "job alert")
    if NEWSLETTER_SENDER.search(local) or NEWSLETTER_SUBJECT.search(subject):
        return Classification("other", "newsletter")
    if OUTREACH.search(text) and not APPLICATION_CONTEXT.search(text):
        return Classification("other", "recruiter outreach")
    if not is_job_related(message, known):
        return Classification("other", "not job-related")
    if OFFER.search(text) or (OFFER_SUBJECT.search(subject) and not REJECTION.search(text)):
        return Classification("offer", "offer")
    if REJECTION.search(text):
        return Classification("rejection", "rejection")
    sentences = _sentences(f"{message.subject}\n{body}")
    acknowledged = RECEIVED.search(text) is not None
    if ASSESSMENT_SUBJECT.search(subject) and not INTERVIEW_SUBJECT.search(subject):
        invitation: Label | None = "assessment"
    elif INTERVIEW_SUBJECT.search(subject) and not ASSESSMENT_SUBJECT.search(subject):
        invitation = _first_invitation(sentences, acknowledged) or (
            "interview" if INTERVIEW.search(text) else None
        )
    else:
        invitation = _first_invitation(sentences, acknowledged)
    if invitation is not None:
        return Classification(invitation, invitation)
    if RECEIVED.search(text):
        return Classification("received", "received")
    return None
