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


DIV_FOOTER_PAGE = """
<html><head><title>國立中央大學</title></head><body>
<main><h1>校園公告</h1><p>寒假宿舍開放申請至 1 月 5 日。</p></main>
<div id="Dyn_footer"><div class="footer"><div class="foot">
  <div class="foottitle">校園聯絡資訊</div>
  地址： <a class="location" href="https://goo.gl/maps/x">(320317) 桃園市中壢區中大路300號</a><br />
  電話：03-422-7151<br />
  <strong>駐警隊｜</strong>&nbsp;03-426-7144<br />
</div></div></div>
<footer class="mdialog-foot"><button>關閉</button></footer>
</body></html>
"""


def test_contact_details_in_a_div_footer_survive_extraction() -> None:
    # Many CMS themes, the NCU site among them, build the footer from divs, not <footer>.
    page = extract_readable(DIV_FOOTER_PAGE, "https://www.ncu.edu.tw/")

    assert "寒假宿舍" in page.text
    # A label and its value share a line, so the number still says whose it is.
    assert "地址： (320317) 桃園市中壢區中大路300號" in page.text
    assert "電話：03-422-7151" in page.text
    assert "駐警隊｜ 03-426-7144" in page.text
