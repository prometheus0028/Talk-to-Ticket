"""Slice 2 tests: MoM upload guard, DOCX/PDF/TXT/VTT parsing, provenance, duplicate detection, and STT."""

from __future__ import annotations

import io
import zipfile

from docx import Document
from fastapi.testclient import TestClient
from pypdf import PdfWriter
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.services.mom_parser import parse_document_bytes
from app.services.storage import LocalFileStorage, StorageSecurityError
from app.services.transcript_parser import parse_plain_transcript, parse_vtt_or_srt
from app.tests.conftest import create_user, login_client


def _make_docx_bytes() -> bytes:
    doc = Document()
    doc.add_heading("Sprint Sync MoM", level=1)
    doc.add_heading("Attendees", level=2)
    doc.add_paragraph("Priya Nair, Rahul Sharma, Ankit Verma")
    doc.add_heading("Action Items", level=2)
    table = doc.add_table(rows=2, cols=3)
    headers = ["Issue", "Action", "Owner"]
    for idx, h in enumerate(headers):
        table.rows[0].cells[idx].text = h
    table.rows[1].cells[0].text = "DEMO-101"
    table.rows[1].cells[1].text = "Fix API timeout query"
    table.rows[1].cells[2].text = "Priya Nair"
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def _make_blank_pdf_bytes(*, encrypt: bool = False) -> bytes:
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    if encrypt:
        writer.encrypt("secret123")
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def _make_malicious_docx(*, add_macro: bool = False, traversal: bool = False) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("[Content_Types].xml", "<Types/>")
        zf.writestr("word/document.xml", "<w:document/>")
        if add_macro:
            zf.writestr("word/vbaProject.bin", b"macro-payload")
        if traversal:
            zf.writestr("../../evil.txt", b"escape")
    return buf.getvalue()


def _make_wav_bytes() -> bytes:
    # Minimal valid RIFF/WAVE header (44 bytes) + tiny silence data.
    return (
        b"RIFF$\x00\x00\x00WAVEfmt \x10\x00\x00\x00\x01\x00\x01\x00"
        b"@\x1f\x00\x00@\x1f\x00\x00\x01\x00\x08\x00data\x00\x00\x00\x00"
    )


def test_docx_upload_parse_with_table_provenance_and_idempotency(
    client: TestClient, db: Session
) -> None:
    create_user(db, tenant_slug="t-doc", email="m@doc.local", display_name="Maya", projects=["DEMO"])
    csrf = login_client(client, "m@doc.local")

    m_resp = client.post(
        "/api/v1/meetings",
        json={"title": "Sprint Review", "project_key": "DEMO", "source_type": "mom_upload"},
        headers={"X-CSRF-Token": csrf},
    )
    assert m_resp.status_code == 201
    mid = m_resp.json()["id"]

    docx_bytes = _make_docx_bytes()
    docx_mime = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    up1 = client.post(
        f"/api/v1/meetings/{mid}/files",
        files={"file": ("sprint_mom.docx", docx_bytes, docx_mime)},
        data={"file_kind": "mom"},
        headers={"X-CSRF-Token": csrf, "Idempotency-Key": "upload-key-1"},
    )
    assert up1.status_code == 201
    up2 = client.post(
        f"/api/v1/meetings/{mid}/files",
        files={"file": ("sprint_mom.docx", docx_bytes, docx_mime)},
        data={"file_kind": "mom"},
        headers={"X-CSRF-Token": csrf, "Idempotency-Key": "upload-key-1"},
    )
    assert up2.status_code == 201
    assert up1.json()["id"] == up2.json()["id"]

    parsed = client.post(f"/api/v1/meetings/{mid}/parse", headers={"X-CSRF-Token": csrf})
    assert parsed.status_code == 200
    body = parsed.json()
    assert any("DEMO-101" in t["text"] and t["table_ref"] == "table:1:row:1" for t in body["turns"])

    # Authorized download works.
    fid = up1.json()["id"]
    dl = client.get(f"/api/v1/meetings/{mid}/files/{fid}/download")
    assert dl.status_code == 200
    assert dl.content == docx_bytes


def test_upload_guard_rejects_malicious_and_spoofed_files(client: TestClient, db: Session) -> None:
    create_user(db, tenant_slug="t-sec", email="s@sec.local", display_name="Sec", projects=["DEMO"])
    csrf = login_client(client, "s@sec.local")
    mid = client.post(
        "/api/v1/meetings",
        json={"title": "Security Check", "project_key": "DEMO"},
        headers={"X-CSRF-Token": csrf},
    ).json()["id"]

    # Macro extension
    r_macro_ext = client.post(
        f"/api/v1/meetings/{mid}/files",
        files={"file": ("bad.docm", b"PK\x03\x04fake", "application/octet-stream")},
        headers={"X-CSRF-Token": csrf},
    )
    assert r_macro_ext.status_code == 400
    assert r_macro_ext.json()["code"] == "MACRO_OR_EXECUTABLE_REJECTED"

    # Macro payload hidden inside .docx
    r_vba = client.post(
        f"/api/v1/meetings/{mid}/files",
        files={"file": ("sneaky.docx", _make_malicious_docx(add_macro=True), "application/octet-stream")},
        headers={"X-CSRF-Token": csrf},
    )
    assert r_vba.status_code == 400
    assert r_vba.json()["code"] == "MACRO_DOCUMENT_REJECTED"

    # Path traversal inside .docx ZIP
    r_trav = client.post(
        f"/api/v1/meetings/{mid}/files",
        files={"file": ("trav.docx", _make_malicious_docx(traversal=True), "application/octet-stream")},
        headers={"X-CSRF-Token": csrf},
    )
    assert r_trav.status_code == 400
    assert r_trav.json()["code"] == "PATH_TRAVERSAL_ARCHIVE"

    # Spoofed PDF renamed .txt
    r_spoof = client.post(
        f"/api/v1/meetings/{mid}/files",
        files={"file": ("notes.txt", b"%PDF-1.7 fake", "text/plain")},
        headers={"X-CSRF-Token": csrf},
    )
    assert r_spoof.status_code == 400
    assert r_spoof.json()["code"] == "MIME_MISMATCH"

    # Encrypted PDF
    r_enc = client.post(
        f"/api/v1/meetings/{mid}/files",
        files={"file": ("locked.pdf", _make_blank_pdf_bytes(encrypt=True), "application/pdf")},
        headers={"X-CSRF-Token": csrf},
    )
    assert r_enc.status_code == 400
    assert r_enc.json()["code"] == "ENCRYPTED_PDF"

    # Empty file
    r_empty = client.post(
        f"/api/v1/meetings/{mid}/files",
        files={"file": ("empty.txt", b"", "text/plain")},
        headers={"X-CSRF-Token": csrf},
    )
    assert r_empty.status_code == 400
    assert r_empty.json()["code"] == "EMPTY_FILE"


def test_scanned_pdf_warning_detected() -> None:
    blank_pdf = _make_blank_pdf_bytes(encrypt=False)
    parsed = parse_document_bytes(extension=".pdf", data=blank_pdf, ocr_enabled=False)
    assert "SCANNED_PDF_NO_OCR" in parsed.warnings


def test_unicode_and_vtt_offsets_exact() -> None:
    # Decomposed 'e' + combining acute accent normalizes to NFC.
    raw = "Priya Nair (00:01:12): Review cafe\u0301 receipt bug in DEMO-101\nRahul: I will fix it today."
    parsed = parse_plain_transcript(raw)
    assert len(parsed.turns) == 2
    assert parsed.turns[0].speaker_label == "Priya Nair"
    assert parsed.turns[0].start_time_label == "00:01:12"
    sliced = parsed.normalized_text[parsed.turns[0].start_offset : parsed.turns[0].end_offset]
    assert sliced.endswith("DEMO-101")
    assert "caf\u00e9" in sliced

    vtt = "WEBVTT\n\n00:00:01.000 --> 00:00:04.500\n<v Priya>Priya: DEMO-101 is blocked.\n"
    vp = parse_vtt_or_srt(vtt)
    assert len(vp.turns) == 1
    assert vp.turns[0].start_time_label == "00:00:01.000"
    assert vp.turns[0].speaker_label == "Priya"


def test_duplicate_meeting_fingerprint_warning_and_cross_project_denial(
    client: TestClient, db: Session
) -> None:
    create_user(db, tenant_slug="t-dup", email="a@dup.local", display_name="A", projects=["DEMO"])
    create_user(db, tenant_slug="t-dup", email="b@dup.local", display_name="B", projects=["ENG"])
    csrf_a = login_client(client, "a@dup.local")

    m1 = client.post(
        "/api/v1/meetings", json={"title": "M1", "project_key": "DEMO"}, headers={"X-CSRF-Token": csrf_a}
    ).json()["id"]
    m2 = client.post(
        "/api/v1/meetings", json={"title": "M2", "project_key": "DEMO"}, headers={"X-CSRF-Token": csrf_a}
    ).json()["id"]
    text_body = "Priya: I will fix DEMO-101 today."
    r1 = client.put(f"/api/v1/meetings/{m1}/transcript", json={"text": text_body}, headers={"X-CSRF-Token": csrf_a})
    r2 = client.put(f"/api/v1/meetings/{m2}/transcript", json={"text": text_body}, headers={"X-CSRF-Token": csrf_a})
    assert r1.status_code == 200
    assert r2.status_code == 200

    detail = client.get(f"/api/v1/meetings/{m2}").json()
    assert m1 in detail["duplicate_meeting_ids"]

    # User B (only ENG) cannot read DEMO meeting.
    login_client(client, "b@dup.local")
    assert client.get(f"/api/v1/meetings/{m1}").status_code == 403


def test_audio_upload_mock_stt_and_privacy_discard(client: TestClient, db: Session) -> None:
    create_user(db, tenant_slug="t-stt", email="v@stt.local", display_name="Voice", projects=["DEMO"])
    csrf = login_client(client, "v@stt.local")
    mid = client.post(
        "/api/v1/meetings",
        json={"title": "Voice Standup", "project_key": "DEMO"},
        headers={"X-CSRF-Token": csrf},
    ).json()["id"]

    up = client.post(
        f"/api/v1/meetings/{mid}/recording-upload",
        files={"file": ("standup.wav", _make_wav_bytes(), "audio/wav")},
        headers={"X-CSRF-Token": csrf},
    )
    assert up.status_code == 201
    body = up.json()
    assert body["is_mock"] is True
    assert body["transcript"]["diarization_confirmed"] is False
    assert "speaker_unconfirmed" in body["transcript"]["warnings"]

    job_id = body["job_id"]
    discard = client.delete(f"/api/v1/speech/transcriptions/{job_id}", headers={"X-CSRF-Token": csrf})
    assert discard.status_code == 204
    meta = client.get(f"/api/v1/speech/transcriptions/{job_id}").json()
    assert meta["parse_status"] == "AUDIO_PURGED"
    assert meta["purged_at"] is not None


def test_storage_blocks_path_traversal(test_settings: Settings) -> None:
    storage = LocalFileStorage(test_settings)
    try:
        storage.read_bytes("../secret.env")
        raise AssertionError("Expected StorageSecurityError")
    except StorageSecurityError:
        pass


def test_spoken_jira_key_normalization_and_validation() -> None:
    from app.db.models import TranscriptTurn
    from app.schemas.extraction import CandidateItemSchema
    from app.services.evidence_validator import validate_candidate_item
    from app.services.jql_builder import extract_issue_keys_from_text, normalize_spoken_issue_keys

    assert normalize_spoken_issue_keys("I will update TTT 1 tomorrow.", ["TTT"]) == "I will update TTT-1 tomorrow."
    assert normalize_spoken_issue_keys("Please check T T T 2 now.", ["TTT"]) == "Please check TTT-2 now."
    assert normalize_spoken_issue_keys("Fixed triple T one today.", ["TTT"]) == "Fixed TTT-1 today."
    assert normalize_spoken_issue_keys("Blocked on ttt dash 12.", ["TTT"]) == "Blocked on TTT-12."
    assert normalize_spoken_issue_keys("See DEMO number three.", ["DEMO"]) == "See DEMO-3."
    # Unrelated projects / ordinary text must stay untouched.
    assert normalize_spoken_issue_keys("Check other team 5 items.", ["TTT"]) == "Check other team 5 items."
    assert normalize_spoken_issue_keys("Met at room 101.", ["TTT"]) == "Met at room 101."

    assert extract_issue_keys_from_text("Update TTT 1 and T T T dash two.", project_keys=["TTT"]) == [
        "TTT-1",
        "TTT-2",
    ]

    # Validator recognizes spoken key in raw historical turn when project_keys provided.
    turn = TranscriptTurn(
        id="t0",
        tenant_id="tn",
        transcript_id="tr",
        turn_index=0,
        speaker_label="Alex",
        text="I will update TTT 1 within the deadline.",
        start_offset=0,
        end_offset=40,
    )
    cand = CandidateItemSchema(
        item_id="c0",
        turn_index=0,
        kind="next_step",
        source_text="I will update TTT 1 within the deadline.",
        explicit_issue_keys=["TTT-1"],
        explicit_owner_mentions=[],
        commitment_type="self_commitment",
        model_reasoning_summary="Spoken key normalized.",
    )
    validated, drop = validate_candidate_item(cand, {0: turn}, diarization_confirmed=True, project_keys=["TTT"])
    assert drop is None
    assert validated is not None
    assert validated.explicit_issue_keys == ["TTT-1"]


def test_description_overlap_low_confidence_on_small_project() -> None:
    from app.integrations.jira.base import JiraIssueDTO
    from app.services.jira_matcher import match_issue_candidates

    # Only 2 tickets where "review" appears in BOTH -> BM25 IDF collapses to 0!
    issues = [
        JiraIssueDTO(
            issue_key="TTT-1",
            project_key="TTT",
            summary="Database backup review",
            description="Verify nightly backup snapshot retention schedule review.",
            status_name="To Do",
        ),
        JiraIssueDTO(
            issue_key="TTT-2",
            project_key="TTT",
            summary="OAuth callback redirect review",
            description="Inspect callback redirect URL logs during SSO login review.",
            status_name="In Progress",
        ),
    ]
    outcome = match_issue_candidates(
        evidence_text="the redirect logs need review today",
        explicit_keys_in_evidence=[],
        meeting_keys=[],
        target_project_key="TTT",
        authorized_issues=issues,
    )
    assert outcome.candidates
    assert outcome.candidates[0].issue.issue_key == "TTT-2"
    # Even when matched from description overlap on a tiny project, confidence stays low or medium
    assert outcome.confidence_band in ("low", "medium")
    if outcome.decision == "ambiguous":
        assert outcome.confidence_band == "low"


def test_spoken_self_introduction_suggests_unique_and_refuses_ambiguous(db: Session) -> None:
    from sqlalchemy import select

    from app.db.models import Meeting, MeetingSpeakerMap, Transcript, TranscriptTurn
    from app.services.owner_resolver import extract_spoken_self_name, suggest_speakers_from_introductions

    assert extract_spoken_self_name("hello my name is Alex") == "Alex"
    assert extract_spoken_self_name("Hi, I'm Priya Nair and I'll handle billing.") == "Priya Nair"
    assert extract_spoken_self_name("Hello I am blocked waiting on logs.") is None

    # Unique user match -> suggested with confirmed=False
    priya = create_user(
        db, tenant_slug="intro-uniq", email="priya@i.local", display_name="Priya Nair", projects=["TTT"]
    )
    m1 = Meeting(
        tenant_id=priya.tenant_id,
        project_key="TTT",
        created_by_user_id=priya.id,
        title="Intro Test 1",
        source_type="audio_record",
    )
    db.add(m1)
    db.flush()
    tr1 = Transcript(tenant_id=priya.tenant_id, meeting_id=m1.id, source_kind="paste", normalized_text="hi")
    db.add(tr1)
    db.flush()
    t1 = TranscriptTurn(
        tenant_id=priya.tenant_id,
        transcript_id=tr1.id,
        turn_index=0,
        speaker_label="Speaker 1",
        text="hello my name is Priya",
        start_offset=0,
        end_offset=22,
    )
    db.add(t1)
    db.commit()

    res1 = suggest_speakers_from_introductions(db, tenant_id=priya.tenant_id, meeting_id=m1.id, turns=[t1])
    db.commit()
    assert len(res1) == 1
    assert res1[0]["user_id"] == priya.id
    sm1 = db.scalar(select(MeetingSpeakerMap).where(MeetingSpeakerMap.meeting_id == m1.id))
    assert sm1 is not None
    assert sm1.resolved_user_id == priya.id
    assert sm1.confirmed is False

    # Two users named "Alex" -> must stay unresolved (never guess!)
    s1 = create_user(db, tenant_slug="intro-dup", email="s1@i.local", display_name="Alex Rivera", projects=["TTT"])
    create_user(db, tenant_slug="intro-dup", email="s2@i.local", display_name="Alex Rao", projects=["TTT"])
    m2 = Meeting(
        tenant_id=s1.tenant_id,
        project_key="TTT",
        created_by_user_id=s1.id,
        title="Intro Test 2",
        source_type="audio_record",
    )
    db.add(m2)
    db.flush()
    tr2 = Transcript(tenant_id=s1.tenant_id, meeting_id=m2.id, source_kind="paste", normalized_text="hi")
    db.add(tr2)
    db.flush()
    t2 = TranscriptTurn(
        tenant_id=s1.tenant_id,
        transcript_id=tr2.id,
        turn_index=0,
        speaker_label="Speaker 1",
        text="hello my name is Alex",
        start_offset=0,
        end_offset=21,
    )
    db.add(t2)
    db.commit()

    res2 = suggest_speakers_from_introductions(db, tenant_id=s1.tenant_id, meeting_id=m2.id, turns=[t2])
    assert res2[0]["status"] == "ambiguous"
    assert res2[0]["user_id"] is None
