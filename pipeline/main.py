# -*- coding: utf-8 -*-
"""入口：采集 → 写稿 → 入库，一次跑完。

用法：
  python -m pipeline.main              # 正式跑
  python -m pipeline.main --dry-run    # 只打印结果，不写库
"""

import argparse
import json
import os
import sys

from . import config, db, domestic, fetch, write


def pick(candidates, existing, total, bariatric_quota, cn_quota=2):
    """选题：国内保底，其余留给国际，两边都不能被对方挤光。

    中文期刊的出版日期普遍偏早，纯按日期排会被国外新文章压掉，
    所以先给国内划出固定名额，剩下的才按日期取国际内容。
    """
    fresh = [c for c in candidates if c["source_id"] not in existing and c.get("abstract")]
    # 同一天里，优先选媒体报道（真新闻）而不是论文，论文有预出版日期会长期占位
    fresh.sort(key=lambda r: (r.get("published_at") or "", 1 if r.get("is_news") else 0),
               reverse=True)

    cn_pool = [r for r in fresh if r.get("region") == "cn"]
    intl_pool = [r for r in fresh if r.get("region") != "cn"]

    cn_target = min(cn_quota, len(cn_pool), total)
    intl_target = min(total - cn_target, len(intl_pool))
    # 国际池不够时，把名额还给国内
    cn_target = min(total - intl_target, len(cn_pool))

    chosen, used = [], set()
    state = {"bar": bariatric_quota}
    counts = {}
    # 单一分类不超过一半，否则一天可能全是减重，胃癌和结直肠被挤掉
    cap = max(2, total // 2)

    def add(row):
        chosen.append(row)
        used.add(row["source_id"])
        counts[row["category"]] = counts.get(row["category"], 0) + 1

    def take(pool, quota, respect_cap=True):
        picked = 0
        # 先在名额内照顾减重专题
        for row in pool:
            if picked >= quota or state["bar"] <= 0:
                break
            if row["category"] != "bariatric" or row["source_id"] in used:
                continue
            if respect_cap and counts.get("bariatric", 0) >= cap:
                break
            add(row)
            picked += 1
            state["bar"] -= 1
        for row in pool:
            if picked >= quota:
                break
            if row["source_id"] in used:
                continue
            if respect_cap and counts.get(row["category"], 0) >= cap:
                continue
            add(row)
            picked += 1

    take(cn_pool, cn_target)
    take(intl_pool, intl_target)

    # 任意一侧候选不足时补满，这一轮不再限分类
    if len(chosen) < total:
        take(cn_pool + intl_pool, total - len(chosen), respect_cap=False)

    chosen.sort(key=lambda row: row.get("published_at") or "", reverse=True)
    return chosen[:total]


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
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--total", type=int, default=config.DAILY_TOTAL)
    parser.add_argument("--bariatric", type=int, default=config.DAILY_BARIATRIC)
    parser.add_argument("--cn", type=int, default=config.DAILY_CN)
    parser.add_argument("--skip-domestic", action="store_true", help="只跑 PubMed 通道")
    parser.add_argument("--local", action="store_true",
                        help="本机运行：额外启用搜狗微信通道（云端会被验证码拦）")
    args = parser.parse_args()

    if args.local:
        os.environ["WB_LOCAL_EXTRA"] = "1"

    config.require("WB_ACCESS_KEY", config.ACCESS_KEY)
    config.require("WB_INGEST_TOKEN", config.INGEST_TOKEN)
    config.require("DEEPSEEK_API_KEY", config.DEEPSEEK_KEY)

    before = db.article_count()
    print("库内现有 %d 条" % before)

    candidates = fetch.fetch_candidates()

    # 国内媒体通道：失败不影响 PubMed 结果
    if not args.skip_domestic:
        try:
            extra = domestic.fetch_domestic()
            known = {c["source_id"] for c in candidates}
            candidates.extend([c for c in extra if c["source_id"] not in known])
        except Exception as exc:
            print("国内媒体通道异常，已跳过：%s" % exc)

    if not candidates:
        print("没有拿到任何候选素材，本次结束")
        return 0

    existing = db.existing_source_ids()
    chosen = pick(candidates, existing, args.total, args.bariatric, args.cn)
    if not chosen:
        print("候选都已入库，本次无需新增")
        return 0

    print("本次选题 %d 条：" % len(chosen))
    for item in chosen:
        print("  - [%s] %s" % (item["category"], item["title"][:80]))

    rows, skipped = [], []
    for candidate in chosen:
        try:
            draft, reason = write.write_one(candidate)
        except RuntimeError as exc:
            # 鉴权失败、网络中断这类是系统性问题，继续写下去没有意义
            print("模型调用中断：%s" % exc)
            print("本次未写入任何内容")
            return 1
        if draft is None:
            skipped.append((candidate, reason))
            print("  跳过：%s（%s）" % (candidate["title"][:60], reason))
            continue
        rows.append(build_row(candidate, draft))
        print("  完成：%s" % draft["headline"])

    if not rows:
        print("全部候选都没通过校验，本次不写库")
        return 1

    if args.dry_run:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
        return 0

    inserted = db.publish(rows)
    after = db.article_count()
    print("新增 %d 条；库内 %d → %d" % (inserted, before, after))
    if skipped:
        print("跳过 %d 条，原因见上" % len(skipped))
    return 0


if __name__ == "__main__":
    sys.exit(main())
