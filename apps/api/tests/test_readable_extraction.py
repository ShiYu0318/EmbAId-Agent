from src.ingestion.web import extract_readable

PAGE = """
<html><head><title>資工系</title></head><body>
<nav><a href="/a">關於本系</a><a href="/b">招生資訊</a></nav>
<main><h1>最新公告</h1><p>學位考試申請截止日為 12 月 24 日。</p></main>
<footer>
  <ul><li><a href="/sitemap">網站地圖</a></li><li><a href="/privacy">隱私權政策</a></li></ul>
  <p>(320317) 桃園市中壢區中大路 300 號</p>
  <p>TEL 03-422-7151 分機：35200 FAX 03-422-2681</p>
  <p>ncu4500@ncu.edu.tw</p>
  <p>Copyright © 2026 All rights reserved.</p>
</footer>
</body></html>
"""


def test_footer_contact_details_survive_extraction() -> None:
    page = extract_readable(PAGE, "https://example.edu/")

    assert "學位考試申請截止日" in page.text
    assert "中大路 300 號" in page.text
    assert "03-422-7151" in page.text
    assert "ncu4500@ncu.edu.tw" in page.text


def test_footer_link_lists_and_boilerplate_are_still_dropped() -> None:
    page = extract_readable(PAGE, "https://example.edu/")

    assert "網站地圖" not in page.text
    assert "隱私權政策" not in page.text
    assert "Copyright" not in page.text
    assert "關於本系" not in page.text


def test_page_without_footer_contact_is_unchanged() -> None:
    html = (
        "<html><body><main><p>只有內文。</p></main>"
        "<footer><a href='/x'>連結</a></footer></body></html>"
    )

    assert extract_readable(html, "https://example.edu/").text == "只有內文。"
