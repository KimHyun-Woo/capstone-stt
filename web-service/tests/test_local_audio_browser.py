import pytest
from conftest import wave_bytes
from playwright.sync_api import expect
from test_browser import browser as browser
from test_browser import seed
from test_browser import web as web
from test_media_integration import FFPROBE

pytestmark = [
    pytest.mark.browser,
    pytest.mark.skipif(not FFPROBE, reason="ffprobe required"),
]


def test_local_file_segment_playback(web):
    page, api, data = web
    job_id = seed(data)
    path = "/v1/jobs/" + job_id
    job = api.get(path).json()
    job.update(original_filename="원본.wav", duration_ms=3000)
    collection = api.get(path + "/segments").json()
    first = collection["segments"][0]
    first.update(start_ms=250, end_ms=850)
    page.route("**" + path, lambda r: r.fulfill(json=job))
    page.route("**" + path + "/segments", lambda r: r.fulfill(json=collection))
    writes = []
    page.on("request", lambda r: writes.append(r.url) if r.method != "GET" else None)
    page.goto(str(api.base_url) + "/jobs/" + job_id)
    expect(page.locator("#connect-audio")).to_be_hidden()
    page.locator("#open-review").click()
    button = page.locator(".segment-time").first
    expect(button).to_be_disabled()
    picker = page.locator("#review-audio-file")
    picker.set_input_files(
        {"name": "다른.wav", "mimeType": "audio/wav", "buffer": wave_bytes(2)}
    )
    expect(page.locator("#audio-file-warning")).to_contain_text("파일명이 다릅니다")
    expect(page.locator("#audio-file-warning")).to_contain_text("길이가 다릅니다")
    picker.set_input_files(
        {"name": "원본.wav", "mimeType": "audio/wav", "buffer": wave_bytes(3)}
    )
    expect(button).to_be_enabled()
    expect(page.locator("#audio-file-warning")).to_be_empty()
    audio = page.locator("#audio-controls audio")
    button.click()
    expect(button).to_have_attribute("aria-pressed", "true")
    expect(page.locator("#segments-list > li").first).to_have_class(
        "segment segment-playing"
    )
    expect(page.locator("#audio-play-status")).to_contain_text("재생 완료")
    assert audio.evaluate("a => a.paused && Math.abs(a.currentTime - .85) < .03")
    audio.evaluate(
        "a => { window.starts = []; a.onseeking = () => window.starts.push(a.currentTime); }"
    )
    page.locator("#repeat-segment").check()
    button.press("Enter")
    page.wait_for_function(
        "window.starts.filter(t => Math.abs(t - .25) < .08).length >= 2"
    )
    button.press("Enter")
    expect(page.locator("#audio-play-status")).to_contain_text("일시정지")
    button.press("Enter")
    page.locator("#job-review > summary").click()
    expect(page.locator("#job-review")).to_have_js_property("open", False)
    expect(audio).to_have_js_property("paused", True)
    page.locator("#open-review").click()
    picker.set_input_files(
        {"name": "bad.wav", "mimeType": "audio/wav", "buffer": b"bad"}
    )
    expect(page.locator("#audio-file-warning")).to_contain_text("읽을 수 없습니다")
    expect(button).to_be_disabled()
    page.reload()
    page.locator("#open-review").click()
    expect(page.locator("#connect-audio")).to_have_text("원본 파일 연결")
    expect(button).to_be_disabled()
    assert not writes
