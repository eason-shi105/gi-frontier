# -*- coding: utf-8 -*-
"""验证 RPC 写入通道：插入一条测试记录，报告结果，便于随后清理。"""

import io
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from pipeline import config, db  # noqa: E402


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

row = {
    "source_id": "gha-selftest-20261117",
    "title": "pipeline write channel self test",
    "headline": "连接测试：写入通道自检记录",
    "digest": "这条记录由 GitHub Actions 版流水线写入，用于验证 RPC 通道可用性。验证完成后立即删除，不会出现在小程序列表中。",
    "impact": "仅用于验证写入链路",
    "key_points": "测试记录；验证后删除",
    "source_name": "内部自检",
    "source_type": "institution",
    "region": "cn",
    "category": "colorectal",
    "tags": ["自检"],
    "source_url": "",
    "journal": "",
    "authors": "",
    "doi": "",
    "pmid": "",
    "published_at": None,
}

before = db.article_count()
print("写入前 =", before)
inserted = db.publish([row])
after = db.article_count()
print("RPC 返回新增 =", inserted)
print("写入后 =", after)

print("\n幂等性测试（重复提交同一条）：")
print("  再次新增 =", db.publish([row]), "｜当前总数 =", db.article_count())

print("\n错误令牌测试：")
config.INGEST_TOKEN = "wrong-token"
try:
    db.publish([row])
    print("  异常：错误令牌竟然写入成功")
except RuntimeError as exc:
    print("  已正确拒绝 ->", str(exc)[:120])
