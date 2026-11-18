# -*- coding: utf-8 -*-
"""胃肠前沿 · 云端每日任务

三段式流水线：
  1. fetch   从 PubMed 拉取候选素材（近两个月，滚动窗口）
  2. write   调 DeepSeek 把英文摘要写成中文资讯
  3. publish 写入云数据库（经带密钥的 RPC，无法绕过校验）

只用 Python 标准库，无需 pip install。
"""

import json
import os

API_BASE = os.environ.get("WB_API_BASE", "https://mp-api.app.workbuddy.host")
DB_PATH = "/.cloud/database/rest"

# 公开发布密钥：与小程序包内一致，只具备读权限，可安全放仓库
ACCESS_KEY = os.environ.get("WB_ACCESS_KEY", "").strip()
# 写入令牌：仅存于 GitHub Secrets，泄露可随时轮换
INGEST_TOKEN = os.environ.get("WB_INGEST_TOKEN", "").strip()

# DeepSeek
DEEPSEEK_BASE = os.environ.get("DEEPSEEK_BASE", "https://api.deepseek.com")
DEEPSEEK_KEY = os.environ.get("DEEPSEEK_API_KEY", "").strip()
DEEPSEEK_MODEL = os.environ.get("DEEPSEEK_MODEL", "deepseek-chat")

# 每日产出配额
DAILY_TOTAL = int(os.environ.get("DAILY_TOTAL", "4"))
DAILY_BARIATRIC = int(os.environ.get("DAILY_BARIATRIC", "1"))
# 国内来源最低条数：中文核心期刊 + 中国团队，保证国内动态不被国外内容挤掉
DAILY_CN = int(os.environ.get("DAILY_CN", "2"))

# 分类中文名，供提示词使用
CATEGORY_LABEL = {
    "gastric": "胃癌外科的功能保留",
    "colorectal": "结直肠癌外科的功能保留",
    "bariatric": "减重与代谢外科",
}


def require(name, value):
    if not value:
        raise SystemExit("缺少环境变量 %s" % name)
    return value
