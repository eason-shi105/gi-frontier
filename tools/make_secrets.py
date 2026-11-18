# -*- coding: utf-8 -*-
"""生成每日任务所需的本地密钥文件（不提交 Git）。"""
import io
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CFG = os.path.join(os.path.dirname(ROOT), "utils", "cloud.js")

text = io.open(CFG, encoding="utf-8").read()
access_key = ""
for line in text.splitlines():
    if "publishableKey" in line and "publicConfig" not in line:
        access_key = line.split("'")[1].strip()
        break
if not access_key:
    raise SystemExit("未能读取发布密钥")

token = os.environ.get("INGEST_TOKEN", "").strip()
if not token:
    raise SystemExit("请通过环境变量 INGEST_TOKEN 传入写入令牌")

out = os.path.join(ROOT, ".secrets.local.txt")
io.open(out, "w", encoding="utf-8").write(
    "# 不提交 Git。用于本机测试，并复制到 GitHub Secrets\n"
    "WB_ACCESS_KEY=%s\n"
    "WB_INGEST_TOKEN=%s\n" % (access_key, token)
)
print("已写入 %s（access_key %d 字符，token %d 字符）" % (out, len(access_key), len(token)))
