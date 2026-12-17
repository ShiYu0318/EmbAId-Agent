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


CMS_MENU_PAGE = """
<html><head><title>聯絡與交通資訊 - 國立中央大學</title></head><body>
<main id="main-content">
  <div class="module module-cgmenu module-menu"><section class="mb">
    <a accesskey="L" title="左方內容區">:::</a>
    <ul class="cgmenu list-group dropmenu-down">
      <li class="dropdown"><a href="/a">認識中大</a>
        <ul class="dropdown-menu">
          <li><a href="/b">校史沿革</a></li><li><a href="/c">辦學願景</a></li>
        </ul>
      </li>
      <li class="dropdown"><a href="/d">校園生活</a>
        <ul class="dropdown-menu">
          <li><a href="/e">校園公告</a></li><li><a href="/f">中大校曆</a></li>
        </ul>
      </li>
    </ul>
  </section></div>
  <div class="module module-path"><section class="mb">
    <ol class="breadcrumb"><li><a href="/">首頁</a></li><li><a href="/a">關於中大</a></li></ol>
  </section></div>
  <div class="module module-detail"><div class="meditor">
    <a accesskey="C" title="主要內容區">:::</a>
    <h2>交通方式</h2>
    <p>搭乘高鐵至桃園站，轉乘 <a href="/bus">132 號公車</a> 即可抵達校區。</p>
    <ul class="news-list">
      <li><a href="/n1">寒假宿舍開放申請</a></li>
      <li><a href="/n2">期末考週圖書館延長開放</a></li>
    </ul>
  </div></div>
</main>
</body></html>
"""


def test_a_single_page_keeps_menu_like_blocks_but_not_region_anchors() -> None:
    # One page alone cannot tell the site menu from a list that is the page's content
    # (NCU's 教學 page lists every department in the same menu component), so it keeps both.
    # The crawl drops the blocks that repeat across pages.
    page = extract_readable(CMS_MENU_PAGE, "https://www.ncu.edu.tw/")

    assert ":::" not in page.text
    assert "校史沿革" in page.text
    assert "轉乘 132 號公車 即可抵達校區" in " ".join(page.text.split())
    assert page.menus
    # The menu's links are still followed by the crawler.
    assert "https://www.ncu.edu.tw/b" in page.links


def test_menu_blocks_known_to_repeat_are_dropped() -> None:
    first = extract_readable(CMS_MENU_PAGE, "https://www.ncu.edu.tw/")
    page = extract_readable(CMS_MENU_PAGE, "https://www.ncu.edu.tw/", boilerplate=set(first.menus))

    for menu_item in ("校史沿革", "辦學願景", "中大校曆", ":::"):
        assert menu_item not in page.text
    assert "交通方式" in page.text
    # A list of links that is the page's own content stays.
    assert "寒假宿舍開放申請" in page.text
