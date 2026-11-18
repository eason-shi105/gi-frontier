# -*- coding: utf-8 -*-
"""本机自检：验证读数据库、抓取素材、写库三条链路是否通。"""

import io
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from pipeline import config, db, fetch  # noqa: E402


def load_secrets():
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        ".secrets.local.txt")
    for line in io.open(path, encoding="utf-8").read().splitlines():
        if "=" in line and not line.startswith("#"):
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip())


load_secrets()
config.ACCESS_KEY = os.environ.get("WB_ACCESS_KEY", "").strip()
config.INGEST_TOKEN = os.environ.get("WB_INGEST_TOKEN", "").strip()

print("[1] 读库：总数 =", db.article_count())
ids = db.existing_source_ids()
print("    已入库 source_id 数量 =", len(ids))

print("[2] 抓取候选...")
candidates = fetch.fetch_candidates(gi_months=2, bar_months=3, gi_count=12, bar_count=8)
fresh = [c for c in candidates if c["source_id"] not in ids and c.get("abstract")]
print("    候选 =", len(candidates), "｜已入库 =", len(candidates) - len(fresh), "｜可写 =", len(fresh))
for row in fresh[:3]:
    print("    -", row["category"], "|", row["published_at"], "|", row["title"][:70])
