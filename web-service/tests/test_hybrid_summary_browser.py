"""Job detail summary and navigation using synthetic API results on the real job page."""

import pytest
from playwright.sync_api import expect
from test_browser import browser as browser
from test_browser import seed
from test_browser import web as web
from test_media_integration import FFPROBE

pytestmark = [
    pytest.mark.browser,
    pytest.mark.skipif(not FFPROBE, reason="ffprobe required"),
]


def test_summary_counts_coverage_and_segment_navigation(web):
    page, api, data = web
    job_id = seed(data)
    path = f"/v1/jobs/{job_id}"
    job = api.get(path).json()
    job.update(
        pipeline_mode="local",
        local_stt_provider="v2",
        llm_provider="vertex_gemini",
        cloud_stt_provider="clova",
        duration_ms=10000,
        parent_job_id=job_id,
    )
    collection = api.get(path + "/segments").json()
    segments, windows = [], []
    for i, state in enumerate(
        ["replaced", "replaced", "replaced", "failed", "not_sent"]
    ):
        sid = f"s{i}"
        target = dict(segment_id=sid, start_ms=i * 1000, end_ms=i * 1000 + 2000)
        risk = (
            [dict(start_char=0, end_char=1, risk_score=0.5, reasons=["표기"])]
            if i == 1
            else []
        )
        segments.append(
            dict(
                **target,
                text="원문",
                local_text="원문",
                source="local",
                llm_assessment=dict(spans=risk),
            )
        )
        windows.append(
            dict(target=target, state=state, attempted=i != 4, reused=i == 0)
        )
    collection.update(
        segments=segments,
        clova=dict(windows=windows, new_attempts=3),
        llm=dict(provider="vertex_gemini", model="test"),
    )
    page.route("**" + path, lambda route: route.fulfill(json=job))
    page.route("**" + path + "/segments", lambda route: route.fulfill(json=collection))
    page.goto(str(api.base_url) + f"/jobs/{job_id}")
    panel = page.locator("#hybrid-summary")
    expect(page.locator("#transcript-text")).to_be_visible()
    expect(page.locator("#review-filters")).to_be_hidden()
    expect(panel).to_be_hidden()
    page.locator("#timings-heading").click()
    expect(panel).to_be_visible()
    expect(panel.locator(".hybrid-steps strong")).to_have_text(
        ["5구간", "5구간", "4구간", "3구간"]
    )
    expect(page.locator("#hybrid-coverage")).to_have_text("50%")
    expect(page.locator("#hybrid-new-attempts")).to_contain_text("3회")
    requests = []
    page.on("request", lambda request: requests.append(request.url))
    rows = page.locator("#segments-list > li:visible")
    for key, expected in [
        ("selected", 5),
        ("attempted", 4),
        ("replaced", 3),
        ("suspect", 1),
    ]:
        button = panel.locator(f'[data-summary-key="{key}"]')
        button.focus()
        button.press("Enter")
        expect(rows).to_have_count(expected)
        expect(rows.first).to_be_focused()
    expect(rows.first).to_have_attribute("data-segment-id", "s1")
    page.locator("#show-all-segments").click()
    expect(rows).to_have_count(5)
    assert not [url for url in requests if "/v1/jobs/" in url]

    # A recorded empty run, a missing historical run and an unused provider have distinct labels.
    for run, provider, expected in [
        (dict(windows=[], new_attempts=0), "clova", "0구간"),
        (None, "clova", "기록 없음"),
        (None, "none", "사용 안 함"),
    ]:
        collection["clova"] = run
        job["cloud_stt_provider"] = provider
        page.reload()
        page.locator("#timings-heading").click()
        expect(panel.locator('[data-summary-key="selected"] strong')).to_have_text(
            expected
        )
        expect(panel.locator('[data-summary-key="selected"]')).to_be_disabled()
        expect(page.locator("#hybrid-coverage")).to_have_text("0%" if run else expected)
