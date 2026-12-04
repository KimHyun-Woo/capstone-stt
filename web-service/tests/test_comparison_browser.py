from uuid import uuid4

import pytest
from playwright.sync_api import expect
from test_browser import browser as browser
from test_browser import seed
from test_browser import web as web
from test_comparison import _local_hybrid_result, _seed_local_job
from test_media_integration import FFPROBE

from stt_service.config import RuntimeConfig
from stt_service.domain.llm import ExternalRequestUsage

pytestmark = [pytest.mark.browser, pytest.mark.skipif(not FFPROBE, reason="ffprobe required")]


@pytest.mark.parametrize("currency,label", [("USD", "< 0.0001 USD"), ("KRW", "< 0.01원")])
def test_small_positive_cost_across_views(web, currency, label):
    page, api, data = web
    usage = ExternalRequestUsage(
        attempt=1, state="response_received", http_status=200, prompt_tokens=1, output_tokens=1
    )
    _seed_local_job(
        RuntimeConfig(data_dir=data), _local_hybrid_result(uuid4(), llm_requests=[usage])
    )
    pricing = {
        "currency": currency, "effective_date": "2026-12-03", "clova_unit_price": "5",
        "vertex_input_per_1m": "0.1", "vertex_output_per_1m": "0.2"
    }
    assert api.put("/v1/admin/settings/pricing", json=pricing).is_success
    page.goto(str(api.base_url))
    row = page.locator("#jobs-body tr")
    expect(row.locator("[data-field=cost]")).to_have_text(label)
    row.locator("[data-field=filename]").click()
    page.locator("#timings-heading").click()
    expect(page.locator("#job-cost")).to_have_text(label)
    page.locator("#open-comparison").click()
    amounts = page.locator("#comparison-amounts")
    expect(amounts.locator("dd").nth(1)).to_have_text(label)
    expect(amounts.locator("dd").nth(2)).to_have_text("0 USD" if currency == "USD" else "0원")
    expect(amounts.locator("dd").nth(3)).to_have_text(label)
    page.locator("#comparison-back").click()
    pricing.update(vertex_input_per_1m="0", vertex_output_per_1m="0")
    assert api.put("/v1/admin/settings/pricing", json=pricing).is_success
    page.locator("#open-comparison").click()
    expect(amounts.locator("dd").nth(1)).to_have_text("0 USD" if currency == "USD" else "0원")
    page.locator("#comparison-back").click()
    expect(page.locator("#job-cost")).to_have_text("0 USD" if currency == "USD" else "0원")


def test_open_return_and_review_changed_segment(web):
    page, api, data = web
    job = seed(data)
    path = f"/v1/jobs/{job}"
    segments = api.get(path + "/segments").json()["segments"]
    segments[0]["local_text"] = "수정 전"
    route_data = {"segments": segments}
    page.route("**" + path + "/segments", lambda route: route.fulfill(json=route_data))
    report = api.get(path + "/comparison").json()
    first = segments[0]
    report["changes"] = [{k: first[k] for k in ("segment_id", "start_ms", "end_ms", "local_text", "text")}]
    page.route("**" + path + "/comparison", lambda route: route.fulfill(json=report))
    page.goto(str(api.base_url) + "/jobs/" + job)
    page.locator("#open-review").click()
    page.locator("#review-mode").select_option("compare")
    expect(page.locator(".timings-panel")).not_to_have_attribute("open", "")
    expect(page.locator(".transcript-actions #open-comparison")).to_be_visible()
    page.locator("#open-comparison").click()
    expect(page.locator("#comparison-cost")).to_have_text("단가 미설정")
    expect(page.locator("#comparison-scope")).to_contain_text("모의 예시")
    page.locator("#comparison-back").click()
    expect(page.locator("#open-comparison")).to_be_focused()
    expect(page.locator("#review-mode")).to_have_value("compare")
    page.locator("#open-comparison").click()
    page.locator("#comparison-changes button").first.click()
    expect(page.locator("#segments-list li").first).to_be_focused()
