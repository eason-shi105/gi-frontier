# -*- coding: utf-8 -*-
"""国内资讯采集。

国内学会与政府站点普遍有 WAF 或整站 JS 渲染，无法稳定抓取，
因此这里走三条互相备份的通道：

  1. 国内医学媒体（梅斯医学等）的文章列表 + 编辑摘要
  2. Google News 中文 RSS（境外机器可达，境内网络不通时自动跳过）
  3. 搜狗微信搜索（**仅本机运行**，微信公众号内容，GitHub 机器上会被拦）

任何一路失败都只记日志，不影响 PubMed 主流程。
"""

import hashlib
import http.cookiejar
import os
import re
import sys
import time
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")

# 复用 cookie：搜狗首次访问会下发 SUID/SNUID，带着这两个值请求才不容易弹验证码
_COOKIE_JAR = http.cookiejar.CookieJar()
_OPENER = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(_COOKIE_JAR))

# 专科词：出现任意一个才算目标领域，避免"功能保留""指南"这类泛词误命中
CORE = (
    "胃癌", "胃切除", "近端胃", "保留幽门", "胃空肠", "结直肠", "直肠癌",
    "结肠癌", "直肠肿瘤", "保肛", "括约肌间", "低位前切除", "吻合口",
    "袖状胃", "胃旁路", "减重手术", "减重代谢", "代谢手术", "胃肠外科",
    "胃肠肿瘤", "食管裂孔疝", "胃食管反流",
)

# 语境词：单独出现不足以入选，需至少两个同时出现
CONTEXT = (
    "指南", "共识", "规范", "手术", "外科", "腹腔镜", "机器人", "达芬奇",
    "围手术期", "加速康复", "ERAS", "多学科", "MDT", "临床研究", "随机",
)

# 明显与临床无关的标题，直接剔除
BLOCK = ("招聘", "考试", "题库", "职称", "编制", "医闹", "论文造假", "考研", "规培待遇")

# 大众科普：读者是外科医生，这类内容没有增量
POPULAR = (
    "症状", "预防", "饮食", "吃什么", "怎么吃", "原因", "揭秘", "科普",
    "警惕", "信号", "自查", "体检", "筛查", "问", "误区", "真相",
    "幽门螺杆菌", "感染", "细菌", "养胃", "致癌物",
)

# 外科与临床研究特征词：至少命中一个，才算"医生该知道的新进展"
SURGICAL = (
    "手术", "切除", "术式", "吻合", "重建", "保肛", "保功能", "功能保留",
    "腹腔镜", "机器人", "达芬奇", "微创", "围手术期", "并发症", "预后",
    "指南", "共识", "研究", "试验", "队列", "meta", "综述", "述评",
)

TAG_RULES = (
    ("保肛", ("保肛", "括约肌", "低位前切除")),
    ("保功能", ("保功能", "功能保留", "保留幽门", "神经")),
    ("指南共识", ("指南", "共识", "规范")),
    ("减重代谢", ("减重", "袖状胃", "胃旁路", "代谢手术", "肥胖")),
    ("微创", ("腹腔镜", "机器人", "达芬奇", "内镜")),
    ("围手术期", ("围手术期", "加速康复", "ERAS", "吻合口")),
)


def log(message):
    sys.stderr.write(message + "\n")
    sys.stderr.flush()


def http_get(url, timeout=20, referer=None):
    headers = {
        "User-Agent": UA,
        "Accept-Language": "zh-CN,zh;q=0.9",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    }
    if referer:
        headers["Referer"] = referer
    request = urllib.request.Request(url, headers=headers)
    with _OPENER.open(request, timeout=timeout) as response:
        raw = response.read()
    for encoding in ("utf-8", "gbk", "gb18030"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "ignore")


def clean(text):
    text = re.sub(r"<!--.*?-->", "", text, flags=re.S)
    text = re.sub(r"<[^>]+>", "", text)
    text = text.replace("&nbsp;", " ").replace("&amp;", "&").replace("&quot;", '"')
    text = text.replace("&lt;", "<").replace("&gt;", ">").replace("&#39;", "'")
    text = text.replace("&ldquo;", "“").replace("&rdquo;", "”").replace("&mdash;", "—")
    return re.sub(r"\s+", " ", text).strip()


def stale(title):
    """搜索结果按相关度排序，会混进往年的旧文；标题带年份的直接判旧。"""
    years = [int(y) for y in re.findall(r"(20\d\d)", title)]
    return bool(years) and max(years) < date.today().year


def interesting(title):
    if stale(title):
        return False
    if any(word in title for word in BLOCK):
        return False
    if any(word in title for word in POPULAR):
        return False
    if not any(word in title for word in SURGICAL):
        return False
    return any(word in title for word in CORE) or sum(1 for w in CONTEXT if w in title) >= 2


def category_of(text):
    if any(word in text for word in ("减重", "袖状胃", "胃旁路", "代谢手术", "肥胖")):
        return "bariatric"
    if any(word in text for word in ("直肠", "结肠", "结直肠", "保肛", "括约肌")):
        return "colorectal"
    return "gastric"


def tags_of(text):
    found = []
    for label, words in TAG_RULES:
        if any(word in text for word in words) and label not in found:
            found.append(label)
    return found[:4]


def source_type_of(title):
    return "guideline" if any(w in title for w in ("指南", "共识", "规范")) else "news"


# ---------------------------------------------------------------- 通道一：媒体列表

# 站内检索对多词查询几乎不出结果，用单词；噪音交给 CORE/CONTEXT 过滤
MEDSCI_SEARCHES = (
    "胃癌",
    "直肠癌",
    "结肠癌",
    "减重手术",
    "袖状胃",
)


def medsci_items(limit_per_page=12):
    """站内检索比首页精准：首页以心血管、内分泌为主，几乎不出胃肠外科。"""
    items, seen = [], set()
    for query in MEDSCI_SEARCHES:
        page = "https://www.medsci.cn/search?" + urllib.parse.urlencode({"q": query})
        try:
            html = http_get(page, timeout=20)
        except Exception as exc:
            log("[国内·梅斯] 检索失败 %s（%s）" % (query, exc.__class__.__name__))
            continue

        # 结果页有两种写法：缩略图用相对路径、标题用绝对路径，统一取 id 与标题
        pattern = (r'<a[^>]+href="(?:https?://www\.medsci\.cn)?'
                   r'(/article/show_article\.do\?id=[0-9a-zA-Z]+)"[^>]*>(.*?)</a>')
        count = 0
        for match in re.finditer(pattern, html, re.S):
            path, title = match.group(1), clean(match.group(2))
            if len(title) < 10 or path in seen:
                continue
            seen.add(path)
            if interesting(title):
                items.append((title, "https://www.medsci.cn" + path))
                count += 1
            if count >= limit_per_page:
                break
        log("[国内·梅斯] %s → %d 条" % (query, count))

    log("[国内·梅斯] 合计命中 %d 条" % len(items))

    records = []
    for title, url in items[:12]:
        try:
            detail = http_get(url, timeout=20)
        except Exception:
            continue
        desc = re.search(r'name="description"\s+content="(.*?)"', detail, re.S)
        body = clean(desc.group(1)) if desc else ""
        if len(body) < 40:
            continue
        blob = title + body
        records.append(make_record(
            source_id="web:medsci:" + url.rsplit("=", 1)[-1],
            title=title,
            body=body,
            url=url,
            source="梅斯医学",
            blob=blob,
        ))
    return records


# ---------------------------------------------------------------- 通道二：Google News RSS

GOOGLE_QUERIES = (
    "胃癌 手术 保功能",
    "直肠癌 保肛 手术",
    "结直肠癌 外科 指南",
    "减重手术 袖状胃",
    "胃癌 共识 中国",
)


def google_items(per_query=6):
    """境外机器可访问；境内网络不通时静默跳过。"""
    records, seen = [], set()
    for query in GOOGLE_QUERIES:
        url = "https://news.google.com/rss/search?" + urllib.parse.urlencode({
            "q": query, "hl": "zh-CN", "gl": "CN", "ceid": "CN:zh-Hans",
        })
        try:
            xml = http_get(url, timeout=15)
        except Exception as exc:
            log("[国内·GoogleNews] 不可达（%s），跳过" % exc.__class__.__name__)
            return records

        for block in re.findall(r"<item>(.*?)</item>", xml, re.S)[:per_query]:
            title = clean((re.search(r"<title>(.*?)</title>", block, re.S) or [None, ""])[1])
            link = (re.search(r"<link>(.*?)</link>", block, re.S) or [None, ""])[1].strip()
            desc = clean((re.search(r"<description>(.*?)</description>", block, re.S) or [None, ""])[1])
            pub = (re.search(r"<pubDate>(.*?)</pubDate>", block, re.S) or [None, ""])[1].strip()
            if not title or not link or title in seen:
                continue
            seen.add(title)

            # Google 的标题形如「标题 - 来源」，拆出来源
            source = "Google新闻"
            if " - " in title:
                title, source = title.rsplit(" - ", 1)

            if not interesting(title):
                continue
            body = clean(re.sub(r"<[^>]+>", " ", desc))[:600]
            records.append(make_record(
                source_id="gnews:" + urllib.parse.quote(title, safe="")[:80],
                title=title,
                body=body or title,
                url=link,
                source=source.strip() or "Google新闻",
                blob=title + body,
                published_at=rfc822_to_date(pub),
            ))
    log("[国内·GoogleNews] 命中 %d 条" % len(records))
    return records


def rfc822_to_date(value):
    for fmt in ("%a, %d %b %Y %H:%M:%S %Z", "%a, %d %b %Y %H:%M:%S %z"):
        try:
            parsed = datetime.strptime(value.replace("GMT", "+0000"), fmt)
            return parsed.date().isoformat()
        except ValueError:
            continue
    return date.today().isoformat()


# ---------------------------------------------------------------- 通道三：搜狗微信

# 仅本机运行。GitHub 的机器在境外，搜狗会对境外 IP 弹验证码，所以默认关闭，
# 由 `--local` 或环境变量 WB_LOCAL_EXTRA=1 打开。
# 搜狗对长查询召回很差，用短词多撒几网，噪音交给 interesting() 过滤
SOGOU_QUERIES = (
    "胃癌保功能",
    "胃癌",
    "直肠癌",
    "结肠癌",
    "袖状胃",
    "减重手术",
)

# 一天最多跑两轮：搜狗按 IP 限流，跑密了会连续弹验证码，恢复要等半小时以上
SOGOU_STAMP = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".sogou_stamp")


def title_key(title):
    """转载改写常只差一两个字，用前 16 字归一化后去重。"""
    flat = re.sub(r"[\s\W_]+", "", title)
    return flat[:16]


def sogou_items(per_query=10, max_age_days=60, pause=10.0):
    if os.environ.get("WB_LOCAL_EXTRA") != "1":
        log("[国内·搜狗微信] 未启用（仅本机运行），跳过")
        return []

    # 距上次运行不足 6 小时就跳过，避免手贱连点导致 IP 被临时封
    try:
        elapsed = time.time() - os.path.getmtime(SOGOU_STAMP)
        if elapsed < 6 * 3600 and os.environ.get("WB_SOGOU_FORCE") != "1":
            log("[国内·搜狗微信] %.1f 小时前刚跑过，跳过（要强制请设 WB_SOGOU_FORCE=1）" % (elapsed / 3600))
            return []
    except OSError:
        pass

    # 先落地一次首页，把 cookie 拿到手，否则直接查搜索页容易吃验证码
    try:
        http_get("https://weixin.sogou.com/", timeout=15)
    except Exception:
        pass
    time.sleep(3)

    records, seen = [], set()
    now = time.time()
    for query in SOGOU_QUERIES:
        url = "https://weixin.sogou.com/weixin?" + urllib.parse.urlencode(
            {"type": "2", "query": query})
        try:
            html = http_get(url, timeout=20, referer="https://weixin.sogou.com/")
        except Exception as exc:
            log("[国内·搜狗微信] %s 请求失败（%s）" % (query, exc.__class__.__name__))
            time.sleep(pause)
            continue

        if "请输入验证码" in html or "antispider" in html:
            log("[国内·搜狗微信] 触发验证码，本轮停止")
            break

        count = 0
        for block in re.split(r"<li[^>]*>", html):
            if "txt-box" not in block:
                continue
            head = re.search(r'<h3>\s*<a[^>]*href="([^"]+)"[^>]*>(.*?)</a>', block, re.S)
            if not head:
                continue
            link = head.group(1).replace("&amp;", "&")
            if link.startswith("/"):
                link = "https://weixin.sogou.com" + link
            title = clean(head.group(2))
            if len(title) < 8:
                continue

            stamp = re.search(r"timeConvert\('(\d+)'\)", block)
            age_days = (now - int(stamp.group(1))) / 86400 if stamp else 9999
            if age_days > max_age_days:
                continue
            if not interesting(title):
                continue
            key = title_key(title)
            if key in seen:
                continue
            seen.add(key)

            summary = re.search(r'class="txt-info"[^>]*>(.*?)</p>', block, re.S)
            account = re.search(r'class="all-time-y2"[^>]*>(.*?)</span>', block, re.S)
            body = clean(summary.group(1)) if summary else ""
            account_name = clean(account.group(1)) if account else "微信公众号"

            records.append(make_record(
                source_id="wx:" + hashlib.md5(title.encode("utf-8")).hexdigest()[:16],
                title=title,
                body=body or title,
                url=link,
                source=account_name,
                blob=title + body,
                published_at=date.fromtimestamp(int(stamp.group(1))).isoformat() if stamp else None,
            ))
            count += 1
            if count >= per_query:
                break

        log("[国内·搜狗微信] %s → %d 条" % (query, count))
        time.sleep(pause)

    log("[国内·搜狗微信] 合计 %d 条" % len(records))

    # 无论成没成，都记一次时间戳：失败那次更要冷却，否则会越试越封
    try:
        with open(SOGOU_STAMP, "w", encoding="utf-8") as handle:
            handle.write(str(int(time.time())))
    except OSError:
        pass
    return records


# ---------------------------------------------------------------- 公共

def make_record(source_id, title, body, url, source, blob, published_at=None,
                source_type=None):
    return {
        "source_id": source_id,
        "category": category_of(blob),
        "title": title,
        "abstract": body,
        "journal": source,
        "authors": "",
        "doi": "",
        "pmid": "",
        "source_url": url,
        "published_at": published_at or date.today().isoformat(),
        # 学会官网来的直接标会议，其余按标题猜
        "source_type": source_type or source_type_of(title),
        "region": "cn",
        "tags": tags_of(blob),
        "is_news": True,
    }


def fetch_domestic():
    """四路都试，合并去重。任一路失败不影响其他路。"""
    # 局部导入：society 依赖本模块的工具函数，放顶部会循环引用
    from . import society

    rows = []
    for collector in (sogou_items, medsci_items, society.society_items, google_items):
        try:
            rows.extend(collector())
        except Exception as exc:
            log("[国内] %s 异常：%s" % (collector.__name__, exc))

    seen, unique = set(), []
    for row in rows:
        if row["source_id"] not in seen:
            seen.add(row["source_id"])
            unique.append(row)

    # 太旧的国内新闻没有价值，只留最近 10 天
    cutoff = (date.today() - timedelta(days=10)).isoformat()
    unique = [r for r in unique if (r.get("published_at") or "") >= cutoff]

    log("[国内] 合计 %d 条候选" % len(unique))
    return unique


if __name__ == "__main__":
    import json
    json.dump(fetch_domestic(), sys.stdout, ensure_ascii=False, indent=1)
