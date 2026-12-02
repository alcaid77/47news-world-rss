
import re
import os
import html
import json
import hashlib
from datetime import datetime, timezone
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright
from feedgen.feed import FeedGenerator

BASE = "https://www.47news.jp"
CATEGORY = "https://www.47news.jp/news/world"
OUTPUT = "feed.xml"
MAX_ITEMS = 100

def clean(text):
    return re.sub(r"\s+", " ", html.unescape(text or "")).strip()

def get_summary(soup):
    # 1. 优先使用网页自带摘要
    for selector in [
        'meta[property="og:description"]',
        'meta[name="description"]',
        'meta[name="twitter:description"]'
    ]:
        tag = soup.select_one(selector)
        if tag and clean(tag.get("content")):
            return clean(tag.get("content"))

    # 2. 查找结构化数据中的摘要
    for tag in soup.select('script[type="application/ld+json"]'):
        try:
            data = json.loads(tag.string or tag.get_text())
            objects = data if isinstance(data, list) else [data]
            for obj in objects:
                if isinstance(obj, dict):
                    desc = obj.get("description")
                    if desc and len(clean(desc)) > 20:
                        return clean(desc)
        except Exception:
            pass

    # 3. 没有原生摘要时，使用正文内容概括
    paragraphs = []
    for p in soup.select("article p, main p"):
        t = clean(p.get_text(" ", strip=True))
        if len(t) >= 25 and t not in paragraphs:
            paragraphs.append(t)

    if paragraphs:
        result = " ".join(paragraphs[:3])
        return result[:450] + ("…" if len(result) > 450 else "")

    return ""

def get_article_links(page):
    page.goto(CATEGORY, wait_until="domcontentloaded", timeout=60000)
    page.wait_for_timeout(3000)

    # 尝试滚动加载更多新闻
    for _ in range(4):
        page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
        page.wait_for_timeout(1200)

    soup = BeautifulSoup(page.content(), "html.parser")
    results = {}

    for a in soup.select("a[href]"):
        href = urljoin(BASE, a.get("href", ""))
        parsed = urlparse(href)
        title = clean(a.get_text(" ", strip=True))

        if parsed.netloc not in ("www.47news.jp", "47news.jp"):
            continue

        if not parsed.path.startswith("/news/"):
            continue

        if parsed.path.rstrip("/") == "/news/world":
            continue

        if len(title) < 8 or len(title) > 150:
            continue

        if any(x in parsed.path.lower() for x in
               ["/world/", "/category/", "/tag/", "/author/"]):
            continue

        href = parsed._replace(query="", fragment="").geturl()
        results[href] = title

    return results

def main():
    fg = FeedGenerator()
    fg.title("47NEWS 世界新闻")
    fg.link(href=CATEGORY, rel="alternate")
    fg.link(href="https://raw.githubusercontent.com/"
            + os.environ.get("GITHUB_REPOSITORY", "YOUR_USERNAME/47news-world-rss")
            + "/refs/heads/main/feed.xml", rel="self")
    fg.description("47NEWS 世界栏目新闻 RSS")
    fg.language("ja")

    items = []

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page(
            locale="ja-JP",
            user_agent="Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/132 Safari/537.36"
        )

        links = get_article_links(page)
        print("栏目找到新闻链接：", len(links))

        for url, title in list(links.items())[:MAX_ITEMS]:
            try:
                page.goto(url, wait_until="domcontentloaded", timeout=45000)
                page.wait_for_timeout(700)

                soup = BeautifulSoup(page.content(), "html.parser")

                real_title = ""
                for selector in ["meta[property='og:title']", "h1"]:
                    tag = soup.select_one(selector)
                    if tag:
                        real_title = clean(
                            tag.get("content") if tag.name == "meta"
                            else tag.get_text(" ", strip=True)
                        )
                        if real_title:
                            break

                title = real_title or title
                summary = get_summary(soup)

                time_text = ""
                date_tag = soup.select_one("time[datetime]")
                if date_tag:
                    time_text = date_tag.get("datetime", "")

                item = {
                    "url": url,
                    "title": title,
                    "summary": summary,
                    "date": time_text
                }
                items.append(item)
                print("已抓取：", title)

            except Exception as e:
                print("文章抓取失败：", url, str(e))

        browser.close()

    if not items:
        raise RuntimeError("没有抓取到世界新闻，停止生成 RSS")

    for item in items:
        entry = fg.add_entry()
        entry.id(item["url"])
        entry.title(item["title"])
        entry.link(href=item["url"])
        entry.description(item["summary"] or item["title"])

        if item["date"]:
            try:
                dt = datetime.fromisoformat(
                    item["date"].replace("Z", "+00:00")
                )
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                entry.pubDate(dt)
            except Exception:
                pass

    fg.rss_file(OUTPUT, pretty=True)
    print("RSS生成成功，新闻数量：", len(items))

if __name__ == "__main__":
    main()
