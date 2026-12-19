"""One command, end to end: intake, extract, score, gate, send, audit.

    python3 scripts/demo.py

Runs entirely on this machine. No network, no model key, no real email: the
offline extractor is used and the mailer writes to var/demo/outbox/sent.jsonl.
"""
from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient  # noqa: E402

from app.config import Settings  # noqa: E402
from app.db import Database  # noqa: E402
from app.extraction.model import StubExtractionModel  # noqa: E402
from app.gate.transport import ConsoleTransport  # noqa: E402
from app.mailer import create_app as create_mailer_app  # noqa: E402
from app.review_api import create_app  # noqa: E402

ROLE = "senior-backend-engineer-python"
DEMO_DATA = ROOT / "data" / "demo_resumes"
WORK = ROOT / "var" / "demo"
REVIEW_AUTH = {"Authorization": "Bearer demo-review-token"}
MAILER_AUTH = {"Authorization": "Bearer demo-mailer-token"}


def rule(title: str) -> None:
    print()
    print("=" * 100)
    print(title)
    print("=" * 100)


def main() -> None:
    if WORK.exists():
        shutil.rmtree(WORK)
    WORK.mkdir(parents=True)
    settings = Settings(
        database_url=f"sqlite:///{WORK / 'recruiter.db'}",
        data_dir=WORK,
        extractor="stub",
        gemini_model="gemini-2.5-flash",
        gemini_api_key=None,
        review_token="demo-review-token",
        mailer_token="demo-mailer-token",
        retell_webhook_secret="demo-retell-secret",
        approval_ttl_hours=72,
        app_env="dev",
        dev_tokens_generated=False,
    )
    database = Database(settings.database_url)
    outbox = WORK / "outbox" / "sent.jsonl"

    with TestClient(create_app(settings, database)) as review, \
            TestClient(create_mailer_app(settings, database, ConsoleTransport(outbox))) as mailer:

        rule("1. INTAKE — eight synthetic resumes dropped in a folder")
        response = review.post("/intake/folder", json={"role_id": ROLE, "path": str(DEMO_DATA)},
                               headers=REVIEW_AUTH)
        body = response.json()
        print(f"role {body['role_id']}  rubric {body['rubric_version']}  scanned {body['scanned']}  "
              f"applications {len(body['results'])}  skipped {len(body['skipped'])}")
        for item in body["results"]:
            print(f"  {item['filename']:<22} sha256 {item['sha256'][:12]}  "
                  f"deduplicated={item['deduplicated']}")

        rule("2. EXTRACT + 3. SCORE — every line carries a quote, the model never produces a number")
        print(f"{'candidate':<18}{'score':>7}  {'must-haves':<12} claims  dropped  state")
        print("-" * 100)
        cards = {}
        for item in body["results"]:
            application_id = item["application_id"]
            review.post(f"/applications/{application_id}/extract", headers=REVIEW_AUTH)
            scored = review.post(f"/applications/{application_id}/score", headers=REVIEW_AUTH).json()
            card = review.get(f"/applications/{application_id}/scorecard", headers=REVIEW_AUTH).json()
            detail = review.get(f"/applications/{application_id}", headers=REVIEW_AUTH).json()
            cards[item["filename"]] = (application_id, card)
            verdict = "pass" if card["must_have_pass"] else "BLOCKED: " + ",".join(card["blocked_by"])
            print(f"{item['filename'].split('.')[0]:<18}{card['score']:>7.1f}  {verdict:<40} "
                  f"{detail['claims']['kept']:>3}    {detail['claims']['dropped']:>3}    {card['state']}")

        top_name = "fatima_sheikh.pdf"
        top_id, top = cards[top_name]
        rule(f"4. THE SCORECARD — {top_name}, rubric {top['rubric_version']}, "
             f"extractor {top['versions']['model_id']}, prompt {top['versions']['prompt_version']}")
        print(f"score {top['score']}   must-haves {'pass' if top['must_have_pass'] else 'blocked'}   "
              f"document sha256 {top['document_sha256'][:16]}")
        print()
        print(f"{'criterion':<32}{'lvl':>4}{'wt':>4}  {'page':>4}  evidence")
        print("-" * 100)
        for row in top["criteria"]:
            quote = (row["quote"] or "")[:70]
            page = row["source_page"] or ""
            print(f"{row['label'][:30]:<32}{row['level']:>4.0f}{row['weight']:>4}  {page:>4}  {quote}")
            if row["note"] and "carry a number" in row["note"]:
                print(f"{'':<32}{'':>4}{'':>4}  {'':>4}  ^ {row['note']}")
        print()
        print(f"claimed but not evidenced: {len(top['claimed_not_evidenced'])}")
        for item in top["claimed_not_evidenced"][:3]:
            print(f"  [{item['strength']}] {item['quote'][:80]}")
        print(f"dropped claims: {len(top['dropped_claims'])}   anomalies: {len(top['anomalies'])}")

        blocked_name = "rohit_verma.pdf"
        blocked_id, blocked = cards[blocked_name]
        rule(f"WHY NOT SHORTLISTED — {blocked_name}")
        for criterion_id in blocked["blocked_by"]:
            row = next(r for r in blocked["criteria"] if r["criterion_id"] == criterion_id)
            print(f"{row['label']}: level {row['level']:.0f}  {row['missing_evidence']}")
            if row["extraction_may_have_missed"]:
                print("  flag: the document mentions this; extraction may have missed it (a bug, not a rejection)")

        rule("WHAT HAPPENS WHEN THE MODEL INVENTS A QUOTE")
        hostile_path = WORK / "hostile_model_input.txt"
        hostile_path.write_text(
            (DEMO_DATA / "priya_raman.txt").read_text() + "\nAlso ran Python at massive scale for nine years.\n",
            encoding="utf-8",
        )
        hostile_id = review.post(
            "/applications",
            files={"file": ("hostile_model_input.txt", hostile_path.read_bytes(), "text/plain")},
            data={"role_id": ROLE}, headers=REVIEW_AUTH,
        ).json()["application_id"]
        from app.extraction.extractor import extract_application
        from app.extraction.model import ExtractionResponse, RawClaim
        from app.scoring.rubric import load_all

        class FabricatingModel:
            """A stand-in for a model that invents quotes."""

            model_id = "fabricating-demo"
            prompt_version = "demo"

            def extract(self, masked_text, criteria):
                return ExtractionResponse(claims=[
                    RawClaim(criterion_id="BE-PY-PROD", statement="Nine years of Python at scale",
                             quote="I ran Python services at massive scale for nine years",
                             strength="explicit"),
                    RawClaim(criterion_id="BE-API", statement="Designed APIs",
                             quote="Designed the public API and its versioning scheme",
                             strength="explicit"),
                ])

            def classify(self, masked_text, claims, criteria):
                return ["explicit"] * len(claims)

        with database.tx() as conn:
            outcome = extract_application(conn, application_id=hostile_id, rubric=load_all()[0],
                                          model=FabricatingModel())
            print(f"claims kept {len(outcome.claims)}, dropped {len(outcome.dropped)}")
            for item in outcome.dropped:
                print(f"  dropped: {item['reason']}")
            for item in outcome.claims:
                print(f"  kept:    {item['criterion_id']}  \"{item['quote'][:60]}\"")

        rule("5. THE GATE — approve and send are different services with different credentials")
        draft = review.post(f"/applications/{top_id}/drafts", json={"kind": "interview_invite"},
                            headers=REVIEW_AUTH).json()
        print(f"draft {draft['id'][:8]}  to {draft['recipient']}  sha256 {draft['sha256'][:16]}")
        print(f"  subject: {draft['subject']}")

        approval = review.post("/approvals", json={
            "application_id": top_id, "reviewer_id": "nitish", "decision": "approve",
            "draft_id": draft["id"]}, headers=REVIEW_AUTH).json()
        print(f"approval {approval['id'][:8]}  decision {approval['decision']}  expires {approval['expires_at']}")

        wrong = mailer.post("/sends", json={"approval_id": approval["id"]}, headers=REVIEW_AUTH)
        print(f"send attempted with the review credential: {wrong.status_code} {wrong.json()['detail']}")
        no_route = review.post("/sends", json={"approval_id": approval["id"]}, headers=REVIEW_AUTH)
        print(f"send attempted on the review API:            {no_route.status_code} (route does not exist)")

        sent = mailer.post("/sends", json={"approval_id": approval["id"]}, headers=MAILER_AUTH)
        print(f"send with the mailer credential:             {sent.status_code}  "
              f"message_id {sent.json()['message_id']}")
        replay = mailer.post("/sends", json={"approval_id": approval["id"]}, headers=MAILER_AUTH)
        print(f"retry of the same approval:                  {replay.status_code}  "
              f"idempotent_replay={replay.json()['idempotent_replay']}")

        edited = review.patch(f"/drafts/{draft['id']}",
                              json={"body": "Actually, we would like to offer you the role."},
                              headers=REVIEW_AUTH).json()
        print(f"draft edited after approval: new sha256 {edited['sha256'][:16]}")

        other_id, _ = cards["priya_raman.txt"]
        other_draft = review.post(f"/applications/{other_id}/drafts", json={"kind": "hold"},
                                  headers=REVIEW_AUTH).json()
        other_approval = review.post("/approvals", json={
            "application_id": other_id, "reviewer_id": "nitish", "decision": "approve",
            "draft_id": other_draft["id"]}, headers=REVIEW_AUTH).json()
        review.patch(f"/drafts/{other_draft['id']}", json={"body": "Edited after approval."},
                     headers=REVIEW_AUTH)
        refused = mailer.post("/sends", json={"approval_id": other_approval["id"]}, headers=MAILER_AUTH)
        print(f"send of a draft edited after approval:       {refused.status_code}  {refused.json()['detail']}")
        print(f"outbox lines after all of the above:         "
              f"{len(outbox.read_text().strip().splitlines()) if outbox.exists() else 0}")

        rule("6. AUDIT — append-only, one row per state change")
        events = review.get(f"/applications/{top_id}/audit", headers=REVIEW_AUTH).json()
        for event in events:
            after = json.loads(event["after"]) if event["after"] else {}
            detail = after.get("state") or after.get("decision") or after.get("recipient") or ""
            print(f"  {event['ts']}  {event['actor_role']:<9} {event['action']:<24} {detail}")
        print(f"  ({len(events)} rows; UPDATE and DELETE on audit_event are refused by triggers)")

        rule("SUMMARY")
        print(f"applications: {len(cards)}   score runs: 1 per application   outbox: {outbox}")
        print(f"database: {WORK / 'recruiter.db'}")
        print("every score line above carries a verbatim quote; no number was produced by a model")


if __name__ == "__main__":
    main()
