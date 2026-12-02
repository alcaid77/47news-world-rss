
import re
import os
import json
import html
import time
from datetime import datetime, timezone
from urllib.parse import urljoin, urlparse, urlunparse

from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright
from feedgen.feed import FeedGenerator

BASE = "https://www.47news.jp"
CATEGORY = "https://www.47news.jp/news/world"
OUTPUT = "feed.xml"
MAX_ITEMS = 100


def clean(value):
    return re.sub(
        r"\s+", " ",
        html.unescape(str(value or ""))
    ).strip()


def normalize_url(url):
    p = urlparse(url)
    return urlunparse((
        "https", p.netloc.lower(), p.path, "", "", ""
    ))


def is_article_url(url):
    p = urlparse(url)

    if p.netloc.lower() not in (
        "www.47news.jp", "47news.jp"
    ):
        return False

    path = p.path.rstrip("/")

    # 排除栏目及导航页面
    if path in (
        "", "/news", "/news/world"
    ):
        return False

    # 47NEWS文章链接通常采用数字ID.html形式
    # 同时兼容带数字ID的其他文章路径
    if re.search(r"/\d{6,}(?:\.html)?$", path):
        return True

    return False


def get_article_links(page):
    print("=" * 55)
    print("正在读取47NEWS世界栏目")

    response = page.goto(
        CATEGORY,
        wait_until="domcontentloaded",
        timeout=60000
    )

    page.wait_for_timeout(4000)

    print(
        "栏目HTTP状态：",
        response.status if response else "未知"
    )
    print("栏目页面标题：", page.title())

    # 滚动加载
    for i in range(5):
        page.evaluate(
            "window.scrollTo(0, document.body.scrollHeight)"
        )
        page.wait_for_timeout(1200)

    soup = BeautifulSoup(page.content(), "html.parser")

    anchors = soup.select("a[href]")
    print("页面链接总数：", len(anchors))

    results = {}

    for a in anchors:
        href = urljoin(BASE, a.get("href", ""))
        title = clean(a.get_text(" ", strip=True))

        if not is_article_url(href):
            continue

        if len(title) < 5 or len(title) > 180:
            continue

        url = normalize_url(href)

        if url not in results:
            results[url] = title

    print("识别到文章数量：", len(results))

    for url, title in list(results.items())[:15]:
        print("候选文章：", title)
        print("文章地址：", url)

    return results


def get_native_summary(soup):
    # 优先采用网页自己的摘要
    selectors = [
        'meta[property="og:description"]',
        'meta[name="description"]',
        'meta[name="twitter:description"]',
    ]

    for selector in selectors:
        tag = soup.select_one(selector)

        if tag:
            value = clean(tag.get("content"))

            if len(value) >= 20:
                return value

    # 检查结构化数据
    scripts = soup.select(
        'script[type="application/ld+json"]'
    )

    for script in scripts:
        try:
            data = json.loads(
                script.string or script.get_text()
            )

            objects = data if isinstance(data, list) else [data]

            for obj in objects:
                if not isinstance(obj, dict):
                    continue

                desc = clean(obj.get("description"))

                if len(desc) >= 20:
                    return desc

        except Exception:
            continue

    return ""


def get_article_body(soup):
    selectors = [
        "article",
        "main",
        '[itemprop="articleBody"]',
        ".article-body",
        ".article_detail",
        ".article-content",
        ".articleContents",
        ".news-detail",
    ]

    for selector in selectors:
        container = soup.select_one(selector)

        if not container:
            continue

        paragraphs = []

        for p in container.select("p"):
            text = clean(p.get_text(" ", strip=True))

            if len(text) < 20:
                continue

            if text not in paragraphs:
                paragraphs.append(text)

        if paragraphs:
            return paragraphs

    return []


def make_summary(paragraphs):
    # 没有网页原生摘要时，综合正文主要段落
    if not paragraphs:
        return ""

    selected = []
    total = 0

    for paragraph in paragraphs:
        if len(paragraph) < 25:
            continue

        if paragraph in selected:
            continue

        selected.append(paragraph)
        total += len(paragraph)

        if total >= 350 or len(selected) >= 4:
            break

    result = " ".join(selected)

    if len(result) > 450:
        result = result[:450].rsplit("。", 1)[0] + "。"

    return result


def get_title(soup, fallback):
    for selector in [
        'meta[property="og:title"]',
        'meta[name="twitter:title"]',
        "article h1",
        "main h1",
        "h1",
    ]:
        tag = soup.select_one(selector)

        if not tag:
            continue

        title = clean(
            tag.get("content")
            if tag.name == "meta"
            else tag.get_text(" ", strip=True)
        )

        if title:
            return title

    return fallback


def get_date(soup):
    selectors = [
        "time[datetime]",
        'meta[property="article:published_time"]',
        'meta[name="date"]',
        'meta[name="pubdate"]',
    ]

    for selector in selectors:
        tag = soup.select_one(selector)

        if not tag:
            continue

        value = (
            tag.get("datetime")
            or tag.get("content")
            or ""
        )

        value = clean(value)

        if not value:
            continue

        try:
            dt = datetime.fromisoformat(
                value.replace("Z", "+00:00")
            )

            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)

            return dt

        except Exception:
            continue

    return None


def scrape_article(page, url, fallback_title):
    response = page.goto(
        url,
        wait_until="domcontentloaded",
        timeout=45000
    )

    if response and response.status >= 400:
        print("文章HTTP错误：", response.status)
        return None

    page.wait_for_timeout(500)

    soup = BeautifulSoup(
        page.content(), "html.parser"
    )

    title = get_title(soup, fallback_title)

    # 优先网页自带摘要
    summary = get_native_summary(soup)

    # 没有原生摘要才从正文综合提取
    if not summary:
        paragraphs = get_article_body(soup)
        summary = make_summary(paragraphs)

    if not summary:
        summary = title

    published = get_date(soup)

    return {
        "url": url,
        "title": title,
        "summary": summary,
        "date": published,
    }


def main():
    print("=" * 55)
    print("47NEWS世界新闻RSS生成程序")
    print("=" * 55)

    articles = []

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)

        page = browser.new_page(
            locale="ja-JP",
            user_agent=(
                "Mozilla/5.0 (X11; Linux x86_64) "
                "AppleWebKit/537.36 "
                "(KHTML, like Gecko) "
                "Chrome/132.0.0.0 Safari/537.36"
            )
        )

        page.set_default_timeout(30000)

        try:
            links = get_article_links(page)

            if not links:
                raise RuntimeError(
                    "世界栏目没有识别到文章链接。"
                    "请检查栏目页面HTML和候选链接规则。"
                )

            print("=" * 55)
            print("开始抓取文章详情")
            print("=" * 55)

            for index, (url, title) in enumerate(
                list(links.items())[:MAX_ITEMS],
                start=1
            ):
                try:
                    print(
                        f"[{index}/{min(len(links), MAX_ITEMS)}] "
                        f"正在抓取：{title}"
                    )

                    item = scrape_article(
                        page, url, title
                    )

                    if item:
                        articles.append(item)
                        print("抓取成功：", item["title"])

                except Exception as e:
                    print("文章抓取失败：", url, str(e))

                time.sleep(0.3)

        finally:
            browser.close()

    if not articles:
        raise RuntimeError(
            "没有成功抓取任何文章，停止生成RSS"
        )

    # 生成RSS 2.0
    fg = FeedGenerator()

    fg.title("47NEWS 世界新闻")
    fg.description(
        "47NEWS世界栏目最新新闻"
    )
    fg.language("ja")
    fg.link(
        href=CATEGORY,
        rel="alternate"
    )

    repo = os.environ.get(
        "GITHUB_REPOSITORY",
        "alcaid77/47news-world-rss"
    )

    fg.link(
        href=(
            "https://raw.githubusercontent.com/"
            + repo
            + "/refs/heads/main/feed.xml"
        ),
        rel="self"
    )

    for article in articles:
        entry = fg.add_entry()

        entry.id(article["url"])
        entry.title(article["title"])
        entry.link(href=article["url"])
        entry.description(article["summary"])

        if article["date"]:
            entry.pubDate(article["date"])

    fg.rss_file(OUTPUT, pretty=True)

    print("=" * 55)
    print("RSS生成成功")
    print("新闻总数：", len(articles))
    print("输出文件：", OUTPUT)
    print("=" * 55)


if __name__ == "__main__":
    main()
