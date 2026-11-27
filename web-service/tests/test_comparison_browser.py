import pytest
from playwright.sync_api import expect
from test_browser import browser as browser
from test_browser import seed
from test_browser import web as web
from test_media_integration import FFPROBE

pytestmark = [pytest.mark.browser, pytest.mark.skipif(not FFPROBE, reason="ffprobe required")]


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
    page.locator("#timings-heading").click()
    page.locator("#open-comparison").click()
    expect(page.locator("#comparison-cost")).to_have_text("단가 미설정")
    expect(page.locator("#comparison-scope")).to_contain_text("모의 예시")
    page.locator("#comparison-back").click()
    expect(page.locator("#open-comparison")).to_be_focused()
    expect(page.locator("#review-mode")).to_have_value("compare")
    page.locator("#open-comparison").click()
    page.locator("#comparison-changes button").first.click()
    expect(page.locator("#segments-list li").first).to_be_focused()
