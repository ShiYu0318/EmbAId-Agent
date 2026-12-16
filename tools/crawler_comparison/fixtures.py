"""Build a static loopback replay from the checked NCU evaluation cache."""

import argparse
import hashlib
import json
from pathlib import Path

from lxml.html import HTMLParser, document_fromstring, tostring

NCU = Path(__file__).resolve().parents[1] / "ncu_eval"
CSP = "default-src 'none'; base-uri 'none'; form-action 'none'; frame-src 'none'"


def sanitized(source):
    doc = document_fromstring(source, parser=HTMLParser(encoding="utf-8", no_network=True))
    for element in doc.xpath("//script|//style|//base|//meta|//link|//iframe|//object|//embed"):
        element.drop_tree()
    for element in doc.iter():
        for attr in list(element.attrib):
            if attr.lower() not in {"class", "id", "hidden", "aria-hidden", "role", "lang"}:
                del element.attrib[attr]
    head = doc.find("head")
    if head is None:
        raise ValueError("Missing head")
    head.insert(0, head.makeelement("meta", {"charset": "utf-8"}))
    head.insert(
        1, head.makeelement("meta", {"http-equiv": "Content-Security-Policy", "content": CSP})
    )
    return tostring(doc, encoding="unicode", method="html")


HYDRATION = """<!doctype html><html lang="zh-Hant"><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy"
content="default-src 'none'; script-src 'unsafe-inline'; connect-src 'self'">
<title>課程預約</title></head>
<body><nav>選單</nav><main aria-busy="true">載入中</main>
<script>
setTimeout(async () => {
  const data = await (await fetch('/schedule.json')).json();
  const root = document.querySelector('main');
  const link = document.createElement('a');
  link.href = data.link;
  link.textContent = '課程辦法';
  root.textContent = data.message;
  root.append(link);
  root.id = 'ready';
  root.setAttribute('aria-busy', 'false');
}, 120);
</script></body></html>"""
SCHEDULE = {
    "message": "課程加選截止時間為星期三下午四點。預約代碼 NCU-DEMO-417。",
    "link": "/details.html",
}
DISCOVERY = """<!doctype html><html lang="zh-Hant"><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy"
content="default-src 'none'; base-uri 'self'">
<title>學生服務入口</title><base href="/student/"></head>
<body><nav><a href="housing.html">住宿</a></nav>
<main><h1>學生服務入口</h1><p>查詢服務窗口與開放時間</p>
<a href="../details.html#office">服務櫃台</a>
<a href="/details.html#office">服務櫃台重複連結</a>
<a href="./financial-aid.html">獎助學金</a>
<a href="mailto:demo@example.invalid">來信</a></main></body></html>"""
CHILDREN = {
    "/student/housing.html": "住宿申請窗口位於三樓",
    "/student/financial-aid.html": "獎助學金週五開放申請",
    "/details.html": "服務櫃台每週二開放",
}


def build(cache, output):
    output.mkdir(exist_ok=True, parents=True)
    sites = json.loads((NCU / "sites.json").read_text(encoding="utf-8"))
    questions = json.loads((NCU / "questions.json").read_text(encoding="utf-8"))
    manifest = {}

    def save(name, html, evidence, links):
        (output / f"{name}.html").write_text(html, encoding="utf-8")
        manifest[name] = {"path": f"/{name}.html", "evidence": evidence, "links": links}

    for name, question in questions.items():
        path = cache / hashlib.sha256(sites[name].encode()).hexdigest()
        save(name, sanitized(path.read_bytes()), question["evidence"], [])
    save("hydration", HYDRATION, ["星期三下午四點", "NCU-DEMO-417"], [SCHEDULE["link"]])
    save("discovery", DISCOVERY, ["查詢服務窗口與開放時間"], list(CHILDREN))
    for path, message in CHILDREN.items():
        target = output / path.lstrip("/")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(f'<meta charset="utf-8"><main>{message}</main>', encoding="utf-8")
    (output / "schedule.json").write_text(json.dumps(SCHEDULE), encoding="utf-8")
    (output / "robots.txt").write_text("User-agent: *\nAllow: /\n", encoding="utf-8")
    (output / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cache", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    build(args.cache, args.output)
