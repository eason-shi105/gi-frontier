# -*- coding: utf-8 -*-
"""按月回填历史资讯。

不做全量：2026 年 PubMed 相关文献约 2000 条，其中大量是小样本回顾性研究，
逐条写成中文资讯只会稀释质量。这里按月取样，每月只留优先级最高的若干条：

  1. 指南 / 共识 / 立场声明
  2. 高影响力期刊
  3. 中国来源（中文核心期刊、中国团队）
  4. 其余按发表日期

用法：
  python -m pipeline.backfill --from 2026-09 --to 2026-09 --per-month 8
  python -m pipeline.backfill --from 2026-01 --to 2026-09 --per-month 8 --dry-run
"""

import argparse
import json
import sys
import time
from datetime import date

from . import config, db, fetch, write

# 影响力靠前、且经常发功能保留 / 减重外科内容的期刊
TOP_JOURNALS = (
    "annals of surgery", "lancet", "jama", "gastroenterology", "gut",
    "journal of clinical oncology", "diseases of the colon", "dis colon rectum",
    "british journal of surgery", "annals of surgical oncology",
    "surgical endoscopy", "obesity surgery", "international journal of obesity",
    "surgery for obesity", "techniques in coloproctology", "colorectal disease",
    "zhonghua", "chinese medical journal", "world journal of gastroenterology",
)

GUIDELINE_WORDS = ("guideline", "consensus", "recommendation", "position statement",
                   "expert consensus", "practice parameter")

# 减重领域有大量营养、内分泌、儿科的共识，标题带 consensus 但和外科无关，直接排除
BARIATRIC_OFFTOPIC = (
    "children", "child", "adolescent", "pediatric", "paediatric",
    "pregnancy", "gestation", "pregnan", "polycystic", "fertility",
    "pharmacotherapy", "semaglutide", "liraglutide", "tirzepatide",
    "glp-1", "glucagon-like", "psychosocial", "binge eating", "eating disorder",
    "weight bias", "eating behavior", "eating behaviour", "food addiction",
    "non-alcoholic", "nonalcoholic", "masld", "nafld",
)

# 外科相关词：同样条件下优先选真正讲手术的
SURGICAL_HINT = (
    "surgery", "surgical", "gastrectomy", "bypass", "operation", "operative",
    "postoperative", "procedure", "anastomosis", "resection", "outcome",
    "complication", "remission", "weight loss", "recurrence", "survival",
)


# 减重类必须真的讲减重手术，否则会混进 ICU 营养、内分泌用药这类内容
BARIATRIC_REQUIRE = (
    "bariatric", "sleeve", "bypass", "metabolic surgery", "obesity",
    "weight loss", "sadi", "duodenal switch", "gastric band", "gastrectomy",
    "metabolic and bariatric", "masld", "type 2 diabetes",
)

# 三个方向通用的越界内容：基础研究/动物实验、纯肿瘤学(化疗/靶向/免疫/转移切除)、
# 非外科干预(运动/营养/心理)、异物取出、质性研究、个案报道。
GENERIC_OFFTOPIC = (
    # 基础研究 / 动物实验（不用 "rat"：会误命中 operative/demonstration 等）
    "mouse", "mice", "murine", "animal model", "in vitro", "in vivo",
    "cell line", "xenograft", "cachexia", "mechanism", "pathway", "signaling",
    "preclinical", "murine model",
    # 纯肿瘤学 / 内科治疗
    "chemotherapy", "chemoradiotherapy", "immunotherapy", "targeted therapy",
    "sintilimab", "pembrolizumab", "nivolumab", "bevacizumab", "cetuximab",
    "trastuzumab", "checkpoint", "anti-pd", "pd-l1", "metastasectomy",
    "peritoneal metastase", "cytoreductive", "hipec",
    # 非外科干预 / 心理行为
    "exercise", "physical activity", "rehabilitation", "dietary",
    "nutrition intervention", "psychosocial", "psychotherapy", "cognitive",
    "qualitative", "lived experience", "interview",
    "eating behavior", "eating behaviour", "weight bias", "food addiction",
    "binge eating", "eating disorder",
    # 其他与外科功能保留无关
    "foreign body", "sewing needle", "case report", "case series",
)

# 胃癌 / 结直肠癌方向：标题必须落在「外科 + 功能保留/重建/保肛」语义内，
# 否则会被纯肿瘤、内科、基础内容稀释。
GI_REQUIRE = (
    "surgery", "surgical", "gastrectomy", "resection", "anastomosis",
    "reconstruction", "function-preserving", "function preserving",
    "pylorus", "sphincter", "preservation", "preserving", "anterior resection",
    "intersphincteric", "transanal", "tamis", "local excision",
    "sentinel", "esophagogastrostomy", "double-tract", "double tract",
    "deloyers", "watch and wait", "organ preservation", "stoma", "ileostomy",
    "colostomy", "anastomotic leak", "low anterior resection", "laparoscopic",
    "robotic", "postoperative",
)


def worth_writing(row):
    title = (row.get("title") or "").lower()
    # 三个方向都先排除通用越界内容
    if any(word in title for word in GENERIC_OFFTOPIC):
        return False

    category = row.get("category")
    if category == "bariatric":
        if any(word in title for word in BARIATRIC_OFFTOPIC):
            return False
        return any(word in title for word in BARIATRIC_REQUIRE)

    # 胃癌 / 结直肠癌：必须落在外科功能保留语义内
    return any(word in title for word in GI_REQUIRE)


def quotas(per_month):
    """减重占四分之一，胃肠和结直肠对半分，避免某个月全是减重。"""
    bariatric = max(1, per_month // 4)
    rest = per_month - bariatric
    gastric = rest // 2
    return {
        "gastric": gastric,
        "colorectal": rest - gastric,
        "bariatric": bariatric,
    }


def pick_month(fresh, per_month):
    usable = [row for row in fresh if worth_writing(row)]

    pools = {}
    for row in usable:
        pools.setdefault(row["category"], []).append(row)
    for pool in pools.values():
        pool.sort(key=priority, reverse=True)

    chosen, used = [], set()
    for category, quota in quotas(per_month).items():
        for row in pools.get(category, [])[:quota]:
            chosen.append(row)
            used.add(row["source_id"])

    # 配额没填满就用剩下的补，仍按优先级
    if len(chosen) < per_month:
        rest = [row for row in usable if row["source_id"] not in used]
        rest.sort(key=priority, reverse=True)
        chosen.extend(rest[: per_month - len(chosen)])

    return chosen[:per_month]


def month_list(start, end):
    """'2026-01'..'2026-09' -> ['2026-01', ...]，含首尾。"""
    def parse(text):
        year, month = text.split("-")
        return int(year), int(month)

    y1, m1 = parse(start)
    y2, m2 = parse(end)
    months = []
    while (y1, m1) <= (y2, m2):
        months.append("%04d-%02d" % (y1, m1))
        m1 += 1
        if m1 > 12:
            y1, m1 = y1 + 1, 1
    return months


def bounds(month):
    """返回该月的 [起, 止) 日期，止为下月一号。"""
    year, mon = [int(x) for x in month.split("-")]
    start = "%04d/%02d/01" % (year, mon)
    if mon == 12:
        end = "%04d/01/01" % (year + 1)
    else:
        end = "%04d/%02d/01" % (year, mon + 1)
    return start, end


def priority(row):
    title = (row.get("title") or "").lower()
    journal = (row.get("journal") or "").lower()
    surgical = 1 if any(word in title for word in SURGICAL_HINT) else 0
    guideline = 1 if any(word in title for word in GUIDELINE_WORDS) else 0
    top = 1 if any(name in journal for name in TOP_JOURNALS) else 0
    chinese = 1 if row.get("region") == "cn" else 0
    return (surgical, guideline, top, chinese, row.get("published_at") or "")


def collect_month(month, retmax=60):
    start, end = bounds(month)
    rows = []

    for site, function, family in (
        (fetch.GI_SITE, fetch.GI_FUNCTION, "gi"),
        (fetch.BAR_SITE, fetch.BAR_FUNCTION, "bar"),
    ):
        term = " AND ".join([
            function, site, '("%s"[dp] : "%s"[dp])' % (start, end),
        ])
        rows.extend(fetch.collect(term, family, retmax, retmax))

        # 中国来源单独再捞一遍，避免被国际文献挤掉
        term_cn = " AND ".join([
            function, fetch.CN_ORIGIN, site, '("%s"[dp] : "%s"[dp])' % (start, end),
        ])
        rows.extend(fetch.collect(term_cn, family, 20, 20, "cn"))

    seen, unique = set(), []
    for row in rows:
        if row["source_id"] and row["source_id"] not in seen:
            seen.add(row["source_id"])
            unique.append(row)
    return unique


def build_row(candidate, draft):
    return {
        "source_id": candidate["source_id"],
        "title": candidate["title"],
        "headline": draft["headline"],
        "digest": draft["digest"],
        "impact": draft["impact"],
        "key_points": draft["key_points"],
        "source_name": candidate.get("journal") or "PubMed",
        "source_type": candidate.get("source_type") or "journal",
        "region": candidate.get("region") or "intl",
        "category": candidate["category"],
        "tags": candidate.get("tags") or [],
        "source_url": candidate.get("source_url") or "",
        "journal": candidate.get("journal") or "",
        "authors": candidate.get("authors") or "",
        "doi": candidate.get("doi") or "",
        "pmid": candidate.get("pmid") or "",
        "published_at": candidate.get("published_at") or None,
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--from", dest="start", required=True, help="起始月，如 2026-01")
    parser.add_argument("--to", dest="end", required=True, help="结束月，如 2026-09")
    parser.add_argument("--per-month", type=int, default=8, help="每月最多写几条")
    parser.add_argument("--dry-run", action="store_true", help="只打印选题，不调模型不写库")
    args = parser.parse_args()

    config.require("WB_ACCESS_KEY", config.ACCESS_KEY)
    config.require("WB_INGEST_TOKEN", config.INGEST_TOKEN)

    months = month_list(args.start, args.end)
    print("计划回填 %d 个月：%s" % (len(months), ", ".join(months)))

    existing = db.existing_source_ids()
    before = db.article_count()
    print("库内现有 %d 条" % before)

    total_written = 0
    for month in months:
        candidates = collect_month(month)
        fresh = [c for c in candidates
                 if c["source_id"] not in existing and c.get("abstract")]
        chosen = pick_month(fresh, args.per_month)

        print("\n[%s] 候选 %d，去重后 %d，取 %d" % (
            month, len(candidates), len(fresh), len(chosen)))
        for row in chosen:
            print("   - [%s/%s] %s" % (
                row["region"], row["category"], row["title"][:60]))

        if args.dry_run or not chosen:
            continue

        rows, skipped = [], 0
        for candidate in chosen:
            try:
                draft, reason = write.write_one(candidate)
            except RuntimeError as exc:
                print("  模型调用中断：%s" % exc)
                print("  已写入 %d 条，本次结束" % total_written)
                return 1
            if draft is None:
                skipped += 1
                print("  跳过：%s（%s）" % (candidate["title"][:40], reason))
                continue
            rows.append(build_row(candidate, draft))
            existing.add(candidate["source_id"])
            print("  完成：%s" % draft["headline"])
            time.sleep(0.5)

        if rows:
            inserted = db.publish(rows)
            total_written += inserted
            print("  入库 %d 条（跳过 %d）" % (inserted, skipped))

    after = db.article_count()
    print("\n完成：本次新增 %d 条；库内 %d → %d" % (total_written, before, after))
    return 0


if __name__ == "__main__":
    sys.exit(main())
