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


def test_library_folder_navigation_keyboard_and_return(web):
    page, api, data = web
    a = seed(data, filename="설계 A.wav")
    b = seed(data, filename="설계 B.wav")
    page.goto(str(api.base_url))
    expect(page.locator(".library-tree")).to_have_count(0)
    page.get_by_role("link", name="전사 보관함", exact=True).click()
    expect(page.locator("#library-rows li")).to_have_count(2)
    page.locator("#library-all").check()
    page.locator("#move-jobs").click()
    page.locator("#library-target").select_option("new")
    page.locator("#library-name").fill("팀 회의")
    page.locator("#library-submit").click()
    page.locator("#library-folders a", has_text="팀 회의").click()
    rows = page.locator("#library-rows li")
    expect(rows.first).to_have_attribute("data-id", b)
    rows.nth(1).locator(".grip").press("ArrowUp")
    expect(rows.first).to_have_attribute("data-id", a)
    expect(rows.first.locator(".grip")).to_be_focused()
    page.locator("#library-query").fill("설계")
    page.locator("#library-search button").click()
    rows.first.locator("a").click()
    expect(page.locator(".library-tree")).to_have_count(0)
    page.locator(".back-link", has_text="전사 보관함으로").click()
    expect(rows.first.locator("a")).to_be_focused()
    expect(page.locator("#library-query")).to_have_value("설계")
    rows.first.locator("a").click()
    page.go_back()
    expect(rows.first.locator("a")).to_be_focused()
    page.get_by_role("link", name="서버 설정", exact=True).click()
    expect(page.locator(".library-tree")).to_have_count(0)
    page.get_by_role("link", name="전사 보관함", exact=True).click()
    page.locator("#library-folders a", has_text="팀 회의").click()
    expect(rows.first).to_have_attribute("data-id", a)
    first_box, second_box = rows.first.bounding_box(), rows.nth(1).bounding_box()
    x = first_box["x"] + first_box["width"] / 2
    page.mouse.move(x, first_box["y"] + first_box["height"] / 2)
    page.mouse.down()
    page.mouse.move(x, second_box["y"] + second_box["height"] * 0.8, steps=12)
    page.mouse.up()
    expect(rows.first).to_have_attribute("data-id", b)
    page.reload()
    expect(rows.first).to_have_attribute("data-id", b)
