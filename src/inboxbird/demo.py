"""Fictional messages for a founder's sample inbox."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from textwrap import dedent

from .config import Settings
from .db import DB, email_id
from .models import Email
from .tone_learner import write_tone_profile

DEMO_ACCOUNT = "you@inboxbird.example"

DEMO_REPLIES = {
    "<sample.1001@inboxbird.example>": (
        "Hi Nemi,\n\n"
        "I'd use the handoff you tried this morning. In the pilot, the second team can open the same "
        "workspace and pick up where the first team stopped. I'll check which step still needs a founder "
        "and get you that detail by noon today.\n\nKit"
    ),
    "<sample.1002@inboxbird.example>": (
        "Hi Olin,\n\n"
        "Hold the batch and skip the retry. I'll check page 40 against "
        "yesterday's batch and update you within the hour.\n\nKit"
    ),
    "<sample.1003@inboxbird.example>": (
        "Hi Veya,\n\n"
        "Tuesday from 2:00 to 2:40 pm Eastern works for me. No diagram needed. "
        "Let's sketch the queue together and walk through what happens when a worker falls behind.\n\nKit"
    ),
    "<sample.1004@inboxbird.example>": (
        "Hi Tavi,\n\n"
        "Yes, hide the old import switch for new workspaces in this release. "
        "Keep it visible for the two pilot workspaces until Friday. Let's check in with both before "
        "we remove it.\n\nKit"
    ),
    "<sample.1005@inboxbird.example>": (
        "Hi Maro,\n\n"
        "Yes, please introduce us by email this week. I'd love to see how she handles a delivery "
        "the scanner misses, from the first note in her notebook to the final manifest.\n\nKit"
    ),
    "<sample.1006@inboxbird.example>": (
        "Hi Sova,\n\n"
        "By 3 pm today I'll confirm how long exported records stay in the active database after "
        "closure. I'll give you a separate window for recoverable backups. "
        "I'll also name the team that handles early removal.\n\nKit"
    ),
    "<sample.1007@inboxbird.example>": (
        "Hi Enna,\n\n"
        "I'll check the source for slide six and confirm by noon whether it counts active teams or "
        "individual seats. I'll fix the wording then. For now, you can say, "
        "“We're checking the unit on this chart before we compare it with last month.”\n\nKit"
    ),
}

DEMO_REASONS = {
    "<sample.1001@inboxbird.example>": "Nemi asks where a founder still needs to step in.",
    "<sample.1002@inboxbird.example>": "A partial export has paused the morning handoff.",
    "<sample.1003@inboxbird.example>": "Veya needs a 40-minute interview slot.",
    "<sample.1004@inboxbird.example>": "Tavi needs your call on the switch before release.",
    "<sample.1005@inboxbird.example>": "Maro wants your OK for an email intro this week.",
    "<sample.1006@inboxbird.example>": "Procurement needs two retention periods.",
    "<sample.1007@inboxbird.example>": "The chart title and footnote use different units.",
}

_REQUESTS = [
    ("Nemi Vell", "nemi@larkquarry.example", "One pilot example for the partners", """
    Kit, I tried the shared workspace again this morning. The change since our first call is that a second team
    can actually pick up where the first team stopped. That's the bit I'd like the partners to understand.

    Could you give me one example from the pilot and tell me which part still needs a founder in the room?
    Two or three sentences are plenty. I have the old deck already.

    Nemi"""),
    ("Olin Fen", "olin@reedmarsh.example", "Export stops on page 40", """
    Hi Kit,

    Our night operator got to page forty and the export stopped moving. Refreshing shows a completed job, but
    the file ends halfway through the last table. I can reproduce it on yesterday's batch. Small exports work fine.

    We paused the morning handoff so nobody makes decisions from a partial file. Should we retry or hold the batch?
    I'll be at my desk until the next shift comes in.

    Olin"""),
    ("Veya Keld", "veya@driftwillow.example", "Systems interview this week?", """
    Hi Kit,

    I enjoyed talking through the queue design with your team. You mentioned a final systems interview where
    we could work through the case of a worker falling behind. I can keep Tuesday between two and four Eastern
    free, or Thursday morning until eleven Eastern.

    Would one of those windows work for a forty-minute call? If there's a diagram you want me to bring, I can
    prepare it beforehand.

    Veya"""),
    ("Tavi Orrel", "tavi@inboxbird.example", "Can we hide the old import switch?", """
    Kit, there's one decision left before I cut the release. Two pilot workspaces still use the old import path.
    Everyone else has moved to the queue, and the rollback rehearsal worked on the staging copy this afternoon.

    My vote is to hide the switch for new workspaces and leave it visible for those two until Friday. Are you
    comfortable with that split? I can get the change in before the release window.

    Tavi"""),
    ("Maro Yelt", "maro@copperthicket.example", "An intro to our field ops lead", """
    Hi Kit, you asked if I knew anyone who reconciles delivery manifests after a shift. Our field operations
    lead does that every night and has a notebook full of exceptions the scanner misses. She's open to
    showing you a handoff on a call.

    Would you like me to introduce you by email this week? Tell me which part matters most and I'll put
    that in the introduction.

    Maro"""),
    ("Sova Tarn", "sova@weftcedar.example", "How long do backups keep exported records?", """
    Hello Kit,

    We finished the access and encryption sections for the pilot. The remaining field asks what happens to
    exported records after a workspace closes. The policy describes the active database, but procurement
    also wants to know how long a recoverable backup can contain those records.

    Could you confirm those two retention periods separately and name the team that handles early removal?
    I'll enter your answer in the questionnaire.

    Sova"""),
    ("Enna Dorrin", "enna@larkquarry.example", "Slide six – active teams or seats?", """
    Kit, I was reading the board deck on the train and got stuck on slide six. The heading says active teams,
    while the footnote still describes individual seats. It makes the jump from the prior month hard to interpret.

    Can you check which definition the chart uses and give me a sentence I can read aloud when that slide
    comes up? The rest of the narrative makes sense to me.

    Enna"""),
]
_UPDATES = [
    ("KilnCloud Billing", "billing@kilncloud.example", "Your November invoice is ready", """
    Your infrastructure invoice is available in the billing workspace. Compute usage fell after the batch
    workers moved to the evening schedule. Object storage increased because last month's export snapshots
    are still inside the retention window.

    The statement separates usage by workspace and includes the credit carried over from October. The existing
    payment method is scheduled for collection on the usual date. This copy is for your finance records."""),
    ("Pebblerail Settlements", "payouts@pebblerail.example", "Weekend payout on its way", """
    The weekend settlement has closed and the transfer to your operating account is in progress. The payout
    includes subscription renewals cleared before the cutoff and a separate adjustment for the customer
    credit issued on Friday.

    You can match the deposit to the settlement reference in your ledger when it arrives. Transactions
    captured after the cutoff will appear in the next settlement. No action is required for this transfer."""),
    ("Branchkiln CI", "noreply@branchkiln.example", "Build failed: export-worker integration checks", """
    The build for the export worker finished with one failed integration check. The test expected the final
    page marker to exist after a retry. The worker completed its task, but the marker was missing from the
    results directory when the assertion ran.

    The deploy stage was skipped and the previous version is still active. The job log and the test artifact
    remain available in the repository's checks tab for review."""),
    ("Reedclock", "calendar@reedclock.example", "Invitation: pilot handoff rehearsal", """
    Your team calendar has a new invitation for the pilot handoff rehearsal on Thursday afternoon. The meeting
    owner reserved the small project room and included a call option for the field team. The agenda covers
    the final export, the operator checklist and the person on duty after handoff.

    The calendar entry contains the current time in your local zone. Updates to the meeting will appear on
    the same entry."""),
    ("Sprigport Hosting", "noreply@sprigport.example", "Usage alert: preview storage reached its threshold", """
    Preview storage in the engineering workspace has reached the notification threshold you selected.
    Most of the increase is in retained previews for branches that have already been merged. Production storage
    is reported separately and is below its threshold.

    The usage page lists previews by branch, creation date and owner. This notice leaves the project limits
    and retention policy in place. The next scheduled cleanup will run overnight."""),
    ("Foldreed Agreements", "noreply@foldreed.example", "Contract signed: field operations pilot addendum", """
    All parties have signed the pilot addendum for the field operations workspace. The completed document
    and signing history are available together in the agreements folder. The effective date is the first
    working day of the pilot, as listed on the cover sheet.

    Each signer has received a copy for their records. The original service agreement remains linked from
    the same folder so finance can reconcile the two documents."""),
]
_PUBLICATIONS = [
    ("The Queue Letter", "editor@queueletter.example", "When a retry finishes twice", """
    This week a reader brought us a small mystery. A background job completed successfully and still appeared
    on the dashboard twice. We walk through the difference between recording an attempt and recording its
    effects, then sketch a test you can run against a local queue.

    The second half is a short reading list on idempotency keys. The next issue will arrive in your inbox on
    Friday."""),
    ("Wickbench Notes", "notes@wickbench.example", "The checklist beside the kettle", """
    For this issue we visited a workshop where the incident checklist lives beside the kettle. The team put
    it there because that's where the second operator naturally waits during a restart. Our field notes cover
    the edits they made after the first three rehearsals.

    There's also a printable blank version in the subscriber archive, along with last month's issue on writing
    notes for the next shift."""),
    ("Tinfern Sessions", "events@tinfern.example", "Workshop sign-up opens early for subscribers", """
    Our next reader workshop is a small-group exercise in drawing service boundaries. Each table starts with
    the same overloaded worker and a pile of index cards. By the end of the session you will have a diagram
    you can explain to someone outside engineering.

    Newsletter subscribers have early access to registration through the weekend. A written recap will go to
    everyone on this list after the session."""),
    ("Latchleaf Editions", "catalog@latchleaf.example", "New field guide: small-team release reviews", """
    The new edition of our release review guide is ready. It includes a chapter on deciding who can call
    off a rollout and a foldout worksheet for recording the signals your team will watch during the first hour.

    Readers of this mailing list can preview the opening chapter in the catalogue. The printed run ships next
    month, and a digital copy is included with every order placed this week."""),
    ("Runnel Ledger", "digest@runnelledger.example", "This week in infrastructure economics", """
    The lead story asks why a less expensive worker can make a batch more costly. We compare two scheduling
    approaches on the same workload and show where waiting time enters the bill. The spreadsheet accompanying
    the article lets you change each assumption.

    Also in this issue are three reader notes about storage minimums and a short glossary for teams opening
    their first detailed cloud statement."""),
    ("Bracken Loom Club", "members@brackenloom.example", "Member preview: a quieter board for your desk", """
    Our spring workshop series begins with a look inside the board we use at the repair bench. The preview
    includes photographs of the switch mount, a short recording from the workroom and a breakdown of the
    material choices that changed the feel of the keys.

    Members can reserve a place at the next open bench session. You are receiving this edition through the
    workshop announcements list."""),
    ("Flintwick Dispatch", "weekly@flintwick.example", "Dispatch 18: what we took out of onboarding", """
    This edition follows a product team through a week of watching new operators set up their first workspace.
    The most useful change was removing a question that almost everyone answered by guessing. We include the
    before and after screens and the interview note that prompted the change.

    The subscriber archive also has a worksheet for planning a similar observation session with two colleagues
    and an afternoon to spare."""),
]
_NOISE = [
    ("Bram Velkin", "bram@rankbriar.example", "Your product pages could get more search traffic", """
    I came across your product pages while putting together a list of software teams that could benefit from
    more search traffic. Our package combines directory listings, guest posts and recurring keyword reports.
    We can start with the same topics we use for other software businesses.

    If organic ranking is on your list this quarter, I can forward a proposed monthly package. A single word
    in reply is enough to reserve a review."""),
    ("Fira Noll", "fira@prospectreed.example", "Room for a few more sales calls?", """
    Are you the person responsible for booking meetings with technical buyers? We maintain a list of founders
    looking for engineering partners and can put appointments directly on your calendar. I have already prepared
    a sample sequence that could run under your name.

    If someone else handles lead generation, please point me their way. I can hold your territory until the
    end of this week."""),
    ("Paperremit Registry", "desk@paperremit.example", "Final notice for directory listing renewal", """
    Your business directory entry is approaching its renewal window. Our records show an outstanding balance
    for continued placement in the supplier catalogue. To avoid suspension, use the payment instructions on
    the renewal card and enter the reference shown beside your company name.

    The amount shown reserves your listing for one further year. In the absence of an existing purchase order,
    remittance constitutes acceptance of a new insertion agreement."""),
    ("Daro Quist", "daro@prizequill.example", "A spot reserved for you in our founders folio", """
    Our editorial desk has selected your company for inclusion in the upcoming regional founders folio. The
    listing comes with a commemorative badge and a profile page you may share with customers. We reserve one
    featured place per category and require a processing payment before publication.

    Reply with your preferred billing contact to release the nomination packet. The editorial desk cannot
    provide the name of the person who nominated you."""),
    ("Mila Vesk", "mila@placementelm.example", "Do you accept guest posts on your blog?", """
    I am following up on a guest article placement for your engineering blog. We can provide a finished
    article about a topic of your choosing as long as the opening section includes our commercial partner's
    link. The content can be delivered under a byline that fits the rest of your site.

    Please share your placement rate and whether older posts can be edited to include the same link."""),
]


def demo_emails() -> list[Email]:
    anchor = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
    messages = []
    for group in (_REQUESTS, _UPDATES, _PUBLICATIONS, _NOISE):
        for name, address, subject, text in group:
            body = "\n\n".join(" ".join(p.split()) for p in dedent(text).strip().split("\n\n"))
            uid = str(1001 + len(messages))
            mid = f"<sample.{uid}@inboxbird.example>"
            domain = address.rpartition("@")[2]
            headers = {}
            if group is _PUBLICATIONS:
                headers = {"list-unsubscribe": f"<mailto:unsubscribe@{domain}>", "list-id": f"<readers.{domain}>"}
            elif group is _UPDATES:
                headers = {"auto-submitted": "auto-generated"}
            messages.append(Email(id=email_id(DEMO_ACCOUNT, mid), account=DEMO_ACCOUNT, folder="INBOX",
                                  uid=uid, message_id=mid, from_name=name, from_addr=address, to_addrs=[DEMO_ACCOUNT],
                                  subject=subject, body_text=body, snippet=" ".join(body.split())[:160],
                                  headers=headers,
                                  date=(anchor - timedelta(minutes=7 + len(messages) * 43)).isoformat()))
    return messages


def demo_tone_profile() -> str:
    return """Max words: 95
Greeting: Hi, followed by the person's first name on a new thread.
Sign-off: Kit

## Style rules
- Lead with the answer. Give the other person a decision, a time, or a next step.
- Use contractions and short paragraphs. Keep technical details when they explain the decision.
- Ask one follow-up question when it will unblock the work.

## Examples
- Thursday at ten Eastern works for me. Can we spend the first few minutes on the handoff?
- Please hold the batch. I'll check the last page against the source before we retry.
"""


def seed_demo(db: DB, settings: Settings) -> int:
    messages = demo_emails()
    for message in messages:
        db.upsert_email(message)
    write_tone_profile(demo_tone_profile(), settings.tone_profile_path)
    db.set_meta("demo", "1")
    return len(messages)
