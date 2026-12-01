import pytest

from p2y import deleter
from tests.fake_photos import FakePhotos

pw = pytest.importorskip("playwright.sync_api")


@pytest.fixture
def site(monkeypatch):
    fake = FakePhotos({
        "a1": "IMG_1234.MOV",
        "a2": "IMG_1234.HEIC",
        "a3": "IMG_12345.MOV",
        "b1": "PXL_20230714_183200.mp4",
    })
    monkeypatch.setattr(deleter, "PHOTOS_URL", fake.url)
    yield fake
    fake.close()


@pytest.fixture
def page():
    with pw.sync_playwright() as p:
        try:
            browser = p.chromium.launch()
        except Exception as e:
            pytest.skip(f"no browser: {e}")
        yield browser.new_page()
        browser.close()


def test_deletes_only_the_exact_file(site, page):
    assert deleter.delete_by_filename(page, "IMG_1234.MOV") == "deleted"
    assert set(site.trash) == {"a1"}
    assert "a2" in site.items and "a3" in site.items


def test_not_found(site, page):
    assert deleter.delete_by_filename(page, "nope.mp4") == "not_found"
    assert not site.trash


def test_no_exact_match(site, page):
    site.items.pop("a1")
    assert deleter.delete_by_filename(page, "IMG_1234.MOV") == "no_match"
    assert not site.trash


def test_empty_trash(site, page):
    assert deleter.empty_trash(page) is True
    assert site.emptied


def test_signed_in_url(monkeypatch):
    monkeypatch.setattr(deleter, "PHOTOS_URL", "https://photos.google.com")
    assert deleter.is_signed_in_url("https://photos.google.com/")
    assert not deleter.is_signed_in_url("https://www.google.com/photos/about/")
    assert not deleter.is_signed_in_url("https://accounts.google.com/signin")


def test_skips_when_no_longer_ok(site, page):
    assert deleter.delete_by_filename(page, "IMG_1234.MOV", still_ok=lambda: False) == "skipped"
    assert not site.trash


def test_signed_out_photos_pages_are_not_signed_in():
    from p2y import deleter
    base = deleter.PHOTOS_URL
    assert deleter.is_signed_in_url(f"{base}/")
    assert deleter.is_signed_in_url(f"{base}/search/a.mp4")
    assert not deleter.is_signed_in_url(f"{base}/about")
    assert not deleter.is_signed_in_url(f"{base}/apps?referrer=ABOUT")
    assert not deleter.is_signed_in_url("https://accounts.google.com/ServiceLogin")


def test_direct_link_finds_what_search_misses(site, page):
    site.items["c1"] = "20220807_065156_99.mp4"
    site.unsearchable.add("c1")
    url = "https://photos.google.com/photo/c1"
    assert deleter.delete_by_filename(page, "20220807_065156_99.mp4", photos_url=url) == "deleted"
    assert set(site.trash) == {"c1"}


def test_direct_link_to_another_file_falls_back_to_search(site, page):
    url = "https://photos.google.com/photo/a2"
    assert deleter.delete_by_filename(page, "IMG_1234.MOV", photos_url=url) == "deleted"
    assert set(site.trash) == {"a1"}
