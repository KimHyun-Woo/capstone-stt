import pytest
from playwright.sync_api import expect
from test_browser import browser as browser
from test_browser import seed
from test_browser import web as web
from test_media_integration import FFPROBE

pytestmark = [pytest.mark.browser, pytest.mark.skipif(not FFPROBE, reason="ffprobe required")]


def test_timeline_lazy_vad_recovery_and_filtered_navigation(web):
    page, api, data = web
    path = "/v1/jobs/" + seed(data)
    job = api.get(path).json()
    job.update(duration_ms=10800000, pipeline_mode="local", cloud_stt_provider="clova")
    segments = [
        {"segment_id": sid, "start_ms": start, "end_ms": start + 500, "text": "최종",
         "local_text": "원문", "source": "local", "error": None}
        for sid, start in [("a", 1), ("b", 7200000)]
    ]
    segments[0]["llm_assessment"] = {"spans": [
        {"start_char": 0, "end_char": 1, "risk_score": 0.8, "reasons": ["확인"]}
    ]}
    windows = [
        {"target": {k: seg[k] for k in ("segment_id", "start_ms", "end_ms")},
         "state": state, "attempted": True, "reused": False, "error": None}
        for seg, state in zip(segments, ("replaced", "unconfirmed"), strict=True)
    ]
    collection = {"segments": segments, "clova": {"windows": windows},
                  "llm": {"provider": "vertex_gemini", "model": "fixture"},
                  "v2_summary": {"word_count": 2, "vad_region_count": 1}}
    requests = []

    def vad(route):
        requests.append(route.request.url)
        if len(requests) == 1:
            route.fulfill(status=503, json={"message": "temporary"})
        else:
            route.fulfill(json={"transcription": {"vad_regions": [{"start_sec": 0, "end_sec": 1}]}})

    page.route("**" + path, lambda r: r.fulfill(json=job))
    page.route("**" + path + "/segments", lambda r: r.fulfill(json=collection))
    page.route("**" + path + "/transcription-v2", vad)
    page.goto(str(api.base_url) + path.replace("/v1", ""))
    expect(page.locator("#open-review")).to_be_visible()
    expect(page.locator("#audio-timeline")).to_be_hidden()
    assert not requests
    page.locator("#open-review").click()
    expect(page.locator("#timeline-length")).to_have_text("03:00:00")
    expect(page.locator("#timeline-ruler span")).to_have_text(
        ["00:00:00", "00:45:00", "01:30:00", "02:15:00", "03:00:00"]
    )
    expect(page.locator("#retry-vad")).to_be_visible()
    expect(page.locator("#quiet-key")).to_be_hidden()
    page.locator("#retry-vad").click()
    expect(page.locator("#timeline-vad span")).to_have_count(1)
    expect(page.locator("#quiet-key")).to_be_visible()
    page.locator('[data-filter="suspect"]').click()
    applied = page.locator("#timeline-review .applied.risk")
    applied.press("Enter")
    expect(page.locator('#segments-list [data-segment-id="a"]')).to_be_focused()
    expect(page.locator('[data-filter="suspect"]')).to_have_attribute("aria-pressed", "true")
    applied.press("ArrowRight")
    failed = page.locator("#timeline-review .failed")
    expect(failed).to_be_focused()
    failed.press("Enter")
    expect(page.locator('#segments-list [data-segment-id="b"]')).to_be_focused()
    expect(page.locator('[data-filter="local"]')).to_have_attribute("aria-pressed", "true")
    expect(page.locator("#timeline-info")).to_contain_text("02:00:00.500")
    page.locator("#timeline-local button").first.click()
    expect(page.locator('#segments-list [data-segment-id="a"]')).to_be_focused()
    page.locator("#job-review > summary").click()
    page.locator("#open-review").click()
    assert len(requests) == 2

    collection.pop("v2_summary")
    page.reload()
    page.locator("#open-review").click()
    expect(page.locator("#timeline-local button")).to_have_count(2)
    expect(page.locator("#quiet-key")).to_be_hidden()
    assert len(requests) == 2
