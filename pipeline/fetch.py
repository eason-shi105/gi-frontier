# -*- coding: utf-8 -*-
"""第一段：从 PubMed 拉候选素材。

检索式分两族：
  - 胃肠肿瘤 + 保功能关键词（胃癌 / 结直肠癌）
  - 减重代谢手术 + 结局关键词
时间窗为滚动 N 个月，按发布日期倒序，去重后返回。
"""

import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import date, timedelta

ESEARCH = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi"
EFETCH = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi"
TOOL = "gi-frontier-gha"
UA = "gi-frontier-gha/1.0"
ABSTRACT_LIMIT = 2600

GI_FUNCTION = (
    '("pylorus-preserving"[tiab] OR "pylorus preserving"[tiab] '
    'OR "function-preserving"[tiab] OR "function preserving"[tiab] '
    'OR "sphincter-preserving"[tiab] OR "sphincter preservation"[tiab] '
    'OR "intersphincteric resection"[tiab] '
    'OR "nerve-sparing"[tiab] OR "nerve sparing"[tiab] '
    'OR "vagus-preserving"[tiab] '
    'OR "organ preservation"[tiab] OR "organ-preserving"[tiab] '
    'OR "watch and wait"[tiab] OR "watch-and-wait"[tiab] '
    'OR "low anterior resection syndrome"[tiab] OR LARS[tiab] '
    'OR "bowel function"[tiab] OR "urinary function"[tiab] OR "sexual function"[tiab] '
    'OR "quality of life"[tiab])'
)

GI_SITE = (
    '(gastrectomy[tiab] OR "gastric cancer"[tiab] OR "gastric resection"[tiab] '
    'OR "rectal cancer"[tiab] OR "rectal resection"[tiab] '
    'OR "colorectal cancer"[tiab] OR "colon cancer"[tiab] OR proctectomy[tiab])'
)

BAR_SITE = (
    '("bariatric surgery"[tiab] OR bariatric[tiab] '
    'OR "sleeve gastrectomy"[tiab] OR "gastric bypass"[tiab] '
    'OR "metabolic surgery"[tiab] OR "metabolic/bariatric"[tiab] '
    'OR "one anastomosis gastric bypass"[tiab] OR "single anastomosis"[tiab] '
    'OR "duodenal switch"[tiab] OR SADI[tiab] '
    'OR "endoscopic sleeve gastroplasty"[tiab] OR "intragastric balloon"[tiab] '
    'OR "revisional bariatric"[tiab] OR "bariatric revisional"[tiab])'
)

BAR_FUNCTION = (
    '("diabetes remission"[tiab] OR "glycemic control"[tiab] OR "glycaemic control"[tiab] '
    'OR reflux[tiab] OR gastroesophageal[tiab] OR "hiatal hernia"[tiab] '
    'OR "quality of life"[tiab] OR nutritional[tiab] OR micronutrient[tiab] '
    'OR sarcopenia[tiab] OR "body composition"[tiab] OR "lean mass"[tiab] '
    'OR barrett[tiab] OR "esophageal function"[tiab] OR "gastric emptying"[tiab] '
    'OR guideline[tiab] OR consensus[tiab] OR "long-term outcomes"[tiab])'
)

# 中国来源：中文核心期刊（中华系列等）或中国作者单位。
# 国内的学会官网、指南发布页普遍有 WAF 或整站 JS 渲染，抓不动，
# 而中文核心期刊的指南/共识/临床研究都会进 PubMed，是更稳的通道。
CN_ORIGIN = (
    '(Chinese[ta] OR Zhonghua[ta] OR "Chinese journal"[ta] '
    'OR China[ad] OR "Chinese Academy"[ad] OR Beijing[ad] OR Shanghai[ad])'
)

GI_TAGS = {
    "pylorus": "保留幽门", "vagus": "迷走神经", "sphincter": "括约肌保留",
    "intersphincteric": "括约肌间切除", "nerve": "神经保护", "urinary": "排尿功能",
    "sexual": "性功能", "quality of life": "生活质量", "robotic": "机器人",
    "laparoscopic": "腹腔镜", "sentinel": "前哨淋巴结",
    "proximal gastrectomy": "近端胃切除", "double tract": "双通道重建",
    "watch and wait": "观察等待", "watch-and-wait": "观察等待", "lars": "LARS",
    "anastomotic leakage": "吻合口漏", "indocyanine green": "ICG",
}

BAR_TAGS = {
    "sleeve gastrectomy": "袖状胃切除", "gastric bypass": "胃旁路",
    "one anastomosis": "单吻合口", "sadi": "SADI-S",
    "duodenal switch": "十二指肠转位", "endoscopic": "内镜减重",
    "intragastric balloon": "胃内球囊", "revisional": "修正手术",
    "diabetes remission": "糖尿病缓解", "reflux": "胃食管反流",
    "hiatal hernia": "食管裂孔疝", "sarcopenia": "肌少症",
    "body composition": "体成分", "micronutrient": "微量元素",
    "quality of life": "生活质量", "guideline": "指南", "consensus": "共识",
}

MONTHS = {
    "Jan": 1, "Feb": 2, "Mar": 3, "Apr": 4, "May": 5, "Jun": 6,
    "Jul": 7, "Aug": 8, "Sep": 9, "Oct": 10, "Nov": 11, "Dec": 12,
}


def log(message):
    sys.stderr.write(message + "\n")
    sys.stderr.flush()


def http_get(url, params, attempts=4):
    """NCBI 偶尔会吐 502/503，批量回填时中断一次就要重跑，这里退避重试。"""
    request = urllib.request.Request(
        url + "?" + urllib.parse.urlencode(params),
        headers={"User-Agent": UA},
    )

    last = None
    for index in range(attempts):
        try:
            with urllib.request.urlopen(request, timeout=45) as response:
                return response.read()
        except urllib.error.HTTPError as exc:
            last = exc
            if exc.code in (429, 500, 502, 503, 504) and index < attempts - 1:
                time.sleep(5 * (index + 1))
                continue
            raise
        except Exception as exc:
            last = exc
            if index < attempts - 1:
                time.sleep(5 * (index + 1))
                continue
            raise

    raise last


def term(site, function, months, origin=None):
    since = date.today() - timedelta(days=months * 30)
    window = '("%s"[dp] : "3000"[dp])' % since.strftime("%Y/%m/%d")
    parts = [function, site, window]
    if origin:
        parts.insert(1, origin)
    return " AND ".join(parts)


def esearch(search_term, retmax, attempts=3):
    """NCBI 对请求频率有限制，并发或连续跑时容易被拒，退避重试几次。"""
    last = None
    for index in range(attempts):
        try:
            payload = http_get(ESEARCH, {
                "db": "pubmed", "term": search_term, "retmax": retmax,
                "retmode": "json", "sort": "date", "tool": TOOL,
            })
            return json.loads(payload.decode("utf-8")).get("esearchresult", {}).get("idlist", []) or []
        except Exception as exc:
            last = exc
            if index < attempts - 1:
                time.sleep(4 * (index + 1))
    raise last


def efetch(pmids):
    if not pmids:
        return b"<PubmedArticleSet/>"
    return http_get(EFETCH, {"db": "pubmed", "id": ",".join(pmids), "retmode": "xml", "tool": TOOL})


def text_of(node, path):
    found = node.find(path)
    if found is None:
        return ""
    return re.sub(r"\s+", " ", "".join(found.itertext())).strip()


def pub_date(article):
    issue = article.find("Journal/JournalIssue")
    if issue is None:
        return ""
    when = issue.find("PubDate")
    if when is None:
        return ""
    medline = when.findtext("MedlineDate")
    if medline:
        year = re.search(r"(\d{4})", medline)
        return "%s-01-01" % year.group(1) if year else ""
    year = when.findtext("Year")
    if not year:
        return ""
    month = MONTHS.get(when.findtext("Month") or "")
    if month is None:
        try:
            month = int(when.findtext("Month") or 1)
        except ValueError:
            month = 1
    try:
        day = int(when.findtext("Day") or 1)
    except ValueError:
        day = 1
    return "%s-%02d-%02d" % (year, month, day)


def clamp_date(value):
    """电子预出版会标下月甚至明年的期号，未来日期会把当天新闻挤出选题。"""
    today = date.today().isoformat()
    if not value:
        return today
    return min(value, today)


def authors_of(article):
    names = []
    for author in article.findall("AuthorList/Author"):
        collective = author.findtext("CollectiveName") or ""
        last = author.findtext("LastName") or ""
        initials = author.findtext("Initials") or ""
        names.append(collective or ("%s %s" % (last, initials)).strip())
    names = [name for name in names if name]
    if not names:
        return ""
    return ", ".join(names[:6]) + (", et al." if len(names) > 6 else "")


def abstract_of(article):
    parts = []
    for chunk in article.findall("Abstract/AbstractText"):
        label = chunk.get("Label")
        body = re.sub(r"\s+", " ", "".join(chunk.itertext())).strip()
        if body:
            parts.append("%s: %s" % (label, body) if label else body)
    text = " ".join(parts).strip()
    if len(text) > ABSTRACT_LIMIT:
        # 结构化摘要的数字集中在 RESULTS/CONCLUSIONS 段，
        # 从头截断会把这些数字整体切掉，导致写稿校验失败。
        # 改为：保留头部（背景/方法），并把超出的尾部按句号截掉前导部分，
        # 保证 RESULTS 段仍在文本内。
        cut = text.rfind(". ", ABSTRACT_LIMIT // 2, ABSTRACT_LIMIT)
        if cut > ABSTRACT_LIMIT // 2:
            text = text[: cut + 1] + "..."
        else:
            text = text[:ABSTRACT_LIMIT] + "..."
    return text


def tags_of(blob, table):
    found = []
    for token, label in table.items():
        if token in blob and label not in found:
            found.append(label)
    return found[:5]


def source_type_of(title):
    lowered = title.lower()
    if any(k in lowered for k in ("guideline", "consensus", "position statement", "recommendation")):
        return "guideline"
    return "journal"


def region_of(journal):
    lowered = journal.lower()
    return "cn" if any(k in lowered for k in ("chinese", "zhonghua", "zhongguo")) else "intl"


def normalize(xml_bytes, family, force_region=None):
    root = ET.fromstring(xml_bytes)
    records = []

    for node in root.findall(".//PubmedArticle"):
        citation = node.find("MedlineCitation")
        article = citation.find("Article") if citation is not None else None
        if article is None:
            continue

        title = text_of(article, "ArticleTitle")
        if not title:
            continue

        pmid = (citation.findtext("PMID") or "").strip()
        abstract = abstract_of(article)
        journal = text_of(article, "Journal/Title") or text_of(article, "Journal/ISOAbbreviation")
        blob = ("%s %s" % (title, abstract)).lower()

        doi = ""
        for article_id in node.findall("PubmedData/ArticleIdList/ArticleId"):
            if article_id.get("IdType") == "doi":
                doi = (article_id.text or "").strip()
                break

        if family == "gi":
            title_l = title.lower()
            # 袖状胃 / 减重手术虽含 gastrectomy，但属减重代谢外科，不归胃癌
            if any(k in title_l for k in ("sleeve gastrectomy", "bariatric", "metabolic surgery",
                                          "gastric bypass", "roux-en-y", "obesity")):
                continue
            if any(k in title_l for k in ("gastrectomy", "gastric resection", "gastric cancer")):
                category = "gastric"
            elif any(k in title_l for k in ("rectal", "colorectal", "colon", "anorectal")):
                category = "colorectal"
            elif any(k in blob for k in ("rectal", "colorectal", "colon", "anorectal")):
                category = "colorectal"
            elif "gastr" in blob:
                category = "gastric"
            else:
                continue
            tags = tags_of(blob, GI_TAGS)
        else:
            category = "bariatric"
            tags = tags_of(blob, BAR_TAGS)

        records.append({
            "source_id": ("pmid:%s" % pmid) if pmid else ("doi:%s" % doi),
            "category": category,
            "title": title,
            "abstract": abstract,
            "journal": journal,
            "authors": authors_of(article),
            "doi": doi,
            "pmid": pmid,
            "source_url": ("https://pubmed.ncbi.nlm.nih.gov/%s/" % pmid) if pmid
                          else (("https://doi.org/%s" % doi) if doi else ""),
            "published_at": clamp_date(pub_date(article)),
            "source_type": source_type_of(title),
            "region": force_region or region_of(journal),
            "tags": tags,
        })

    return records


def collect(search_term, family, want, retmax, force_region=None):
    pmids = esearch(search_term, retmax)
    log("[%s] 检索到 %d 篇" % (family, len(pmids)))
    records = []
    for start in range(0, len(pmids), 20):
        records.extend(normalize(efetch(pmids[start:start + 20]), family, force_region))
        time.sleep(0.4)
    records.sort(key=lambda row: row["published_at"], reverse=True)
    return records[:want]


def fetch_candidates(gi_months=2, bar_months=3, gi_count=12, bar_count=8):
    rows = []
    rows.extend(collect(term(GI_SITE, GI_FUNCTION, gi_months), "gi", gi_count, 40))
    rows.extend(collect(term(BAR_SITE, BAR_FUNCTION, bar_months), "bar", bar_count, 30))

    # 国内通道：中文核心期刊与中国团队，单独检索，标记 region=cn
    rows.extend(collect(term(GI_SITE, GI_FUNCTION, 3, CN_ORIGIN), "gi", 10, 30, "cn"))
    rows.extend(collect(term(BAR_SITE, BAR_FUNCTION, 4, CN_ORIGIN), "bar", 6, 20, "cn"))

    seen, unique = set(), []
    for row in rows:
        if row["source_id"] and row["source_id"] not in seen:
            seen.add(row["source_id"])
            unique.append(row)

    counts = {}
    for row in unique:
        key = "%s/%s" % (row["region"], row["category"])
        counts[key] = counts.get(key, 0) + 1
    log("[素材] 共 %d 条 %s" % (len(unique), json.dumps(counts, ensure_ascii=False)))
    return unique


if __name__ == "__main__":
    json.dump(fetch_candidates(), sys.stdout, ensure_ascii=False, indent=1)
