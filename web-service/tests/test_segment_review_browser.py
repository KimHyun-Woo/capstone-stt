import pytest
from playwright.sync_api import expect
from test_browser import browser as browser
from test_browser import seed
from test_browser import web as web
from test_media_integration import FFPROBE

pytestmark = [pytest.mark.browser, pytest.mark.skipif(not FFPROBE, reason="ffprobe required")]


def test_transcript_review_preserves_original_and_links_only_relevant_risks(web):
    page, api, data = web
    job_id = seed(data)
    path = f"/v1/jobs/{job_id}"
    job = api.get(path).json()
    job.update(
        pipeline_mode="local",
        llm_provider="vertex_gemini",
        cloud_stt_provider="clova",
        outcome="partial_success",
    )
    original = "😀 타이프라인 확인 예정 금요일"
    final = "😀 파이프라인 확인 완료 금요일"
    pairs = [
        (original, final, "replaced"),
        ("같은 문장", "같은 문장", "replaced"),
        ("미전송", "미전송", "not_sent"),
        ("확인", "확인", "unconfirmed"),
        ("공 백!", "공백?", "replaced"),
        ("삭제 예정", "삭제", "replaced"),
    ]
    segments, windows = [], []
    for i, (local, text, state) in enumerate(pairs):
        sid = str(i)
        interval = dict(start_ms=i * 1000, end_ms=(i + 1) * 1000)
        spans = (
            []
            if i
            else [
                dict(start_char=0, end_char=1, risk_score=0.6, reasons=["이모지"]),
                dict(start_char=2, end_char=7, risk_score=0.9, reasons=["용어 확인"]),
            ]
        )
        error = None if state == "replaced" else {"message": state}
        segments.append(
            dict(
                segment_id=sid,
                **interval,
                local_text=local,
                text=text,
                source="retranscribed" if not error else "retranscription_failed",
                error=error,
                llm_assessment={"spans": spans},
            )
        )
        windows.append(
            dict(
                target=dict(segment_id=sid, **interval),
                state=state,
                attempted=state != "not_sent",
                reused=False,
                error=error,
            )
        )
    collection = dict(
        segments=segments,
        llm=dict(provider="vertex_gemini", model="fixture"),
        clova=dict(windows=windows, new_attempts=5),
    )
    stored = "\n".join(s["text"] for s in segments)
    page.route("**" + path, lambda r: r.fulfill(json=job))
    page.route("**" + path + "/segments", lambda r: r.fulfill(json=collection))
    page.route("**" + path + "/transcript", lambda r: r.fulfill(json={"text": stored}))
    page.route(
        "**" + path + "/transcript?format=txt",
        lambda r: r.fulfill(body=stored, content_type="text/plain; charset=utf-8"),
    )
    page.add_init_script(
        "Object.defineProperty(navigator,'clipboard',{value:{writeText:async text=>window.copied=text}})"
    )
    page.goto(str(api.base_url) + "/jobs/" + job_id)
    mode = page.locator("#review-mode")
    expect(mode).to_be_hidden()
    expect(page.locator("#hybrid-summary")).to_be_hidden()
    page.locator("#open-review").click()
    expect(page.locator("#job-review > summary")).to_be_focused()
    expect(mode).to_have_value("final")
    expect(page.locator("#transcript-text")).to_be_visible()
    mode.select_option("highlight")
    first = page.locator("#segments-list > li").first
    note = first.locator(".review-note")
    first.get_by_role("button", name="변경 · 파이프라인", exact=False).focus()
    expect(note).to_contain_text("타이프라인")
    expect(note).to_contain_text("위험도 0.90 · 용어 확인")
    expect(note).not_to_contain_text("이모지")
    first.get_by_role("button", name="변경 · 완료", exact=False).hover()
    expect(note).to_have_text("로컬 원문 · 예정")
    first.locator(".review-risk").click()
    expect(note).to_contain_text("위험도 0.60 · 이모지")
    expect(
        page.locator(".review-alternative .review-change").filter(has_text="〔삭제〕")
    ).to_be_visible()
    page.locator("#copy-transcript").click()
    assert page.evaluate("window.copied") == stored
    mode.select_option("compare")
    expect(first.locator("dd")).to_have_text([original, final])
    page.locator('[data-filter="changed"]').click()
    expect(page.locator("#segments-list .review-pair:visible")).to_have_count(3)
    expect(page.locator("#transcript-text")).to_have_text(stored)
    with page.expect_download() as download:
        page.locator("#download-txt").click()
    assert download.value.path().read_text(encoding="utf-8") == stored
    mode.select_option("final")
    expect(page.locator("#transcript-text")).to_have_text(stored)
    page.locator("#review-warning").click()
    expect(page.locator('#segments-list [data-segment-id="2"]')).to_be_focused()
    rows = page.locator("#segments-list > li:visible")
    expect(rows).to_have_count(6)
    for key, expected in [
        ("changed", ["0", "4", "5"]),
        ("replaced", ["0", "1", "4", "5"]),
        ("suspect", ["0"]),
        ("failed", ["3"]),
        ("local", list("012345")),
    ]:
        chip = page.locator(f'[data-filter="{key}"]')
        chip.press("Enter")
        expect(rows).to_have_count(len(expected))
        assert rows.evaluate_all("els=>els.map(e=>e.dataset.segmentId)") == expected

    # A run containing only a not-sent warning still opens its original in the unfiltered list.
    windows[3].update(state="empty", error=None)
    segments[3].update(source="local", error=None)
    page.reload()
    page.locator("#review-warning").click()
    expect(page.locator('[data-filter="failed"]')).to_be_disabled()
    expect(page.locator('#segments-list [data-segment-id="2"]')).to_be_focused()
