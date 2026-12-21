# -*- coding: utf-8 -*-
"""学会官网采集：会议通知、指南发布、学术动态。

实测结论（2026-11）：
  中国抗癌协会  /xshy/cacazn/  —— 静态列表，可解析，更新到当天
  中国医师协会  /xsnh/         —— 列表混着导航，需过滤
  中华医学会    /col/col18/    —— 整页 JS 渲染，静态 HTML 里没有条目，放弃

这一类只取与本专业相关的（胃、结直肠、外科、指南），
党建、进校园、行政通知一律剔除。
"""

import re
import sys
import urllib.parse
import urllib.request
from datetime import date

from .domestic import clean, http_get, log, make_record

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")

SOURCES = (
    {
        "name": "中国抗癌协会",
        "list_url": "http://www.caca.org.cn/xshy/cacazn/",
        "base": "http://www.caca.org.cn",
        # 文章地址形如 /system/2026/11/18/030374479.shtml，日期就在路径里
        "pattern": r'href="(?:http://www\.caca\.org\.cn)?(/system/(\d{4})/(\d{2})/(\d{2})/\d+\.shtml)"[^>]*>([^<]{6,80})</a>',
    },
    {
        "name": "中国医师协会",
        "list_url": "http://www.cmda.net/xsnh/index.jhtml",
        "base": "http://www.cmda.net",
        "pattern": r'href="(?:http://www\.cmda\.net(?::80)?)?(/hydt11/\d+\.jhtml)"[^>]*>([^<]{6,80})</a>',
        "dated": False,
    },
)

# 与本专业相关
KEEP = (
    "胃癌", "胃", "结直肠", "结肠", "直肠", "胃肠", "消化道", "消化",
    "外科", "手术", "切除", "吻合", "保肛", "保功能", "微创", "腹腔镜", "机器人",
    "指南", "共识", "规范", "减重", "代谢", "肥胖",
    # 学会大会本身：CCHIO 是中国整合肿瘤学大会，标题里往往不带病种
    "CCHIO", "整合肿瘤", "肿瘤学大会", "肿瘤防治",
)

# 明确无关：先排他科，再排行政事务
DROP = (
    "胸外科", "乳腺", "妇科", "泌尿", "头颈", "骨肿瘤", "血液", "心血管",
    "肺癌", "肝癌", "食管癌", "儿科", "护理", "影像", "放疗", "病理",
    "党建", "党史", "主题教育", "廉政", "进校园", "招聘", "招标", "采购",
    "继教", "培训班", "学分", "考试",
)


def relevant(title):
    if any(word in title for word in DROP):
        return False
    return any(word in title for word in KEEP)


def parse(source, html):
    records = []
    for match in re.finditer(source["pattern"], html, re.S):
        groups = match.groups()
        if source.get("dated", True):
            path, year, month, day, title = groups
            published = "%s-%s-%s" % (year, month, day)
        else:
            path, title = groups
            published = date.today().isoformat()

        title = clean(title)
        if len(title) < 8 or not relevant(title):
            continue
        if published > date.today().isoformat():
            published = date.today().isoformat()

        url = source["base"] + path
        records.append(make_record(
            source_id="soc:" + path.strip("/").replace("/", "-").replace(".shtml", "").replace(".jhtml", ""),
            title=title,
            body=title,
            url=url,
            source=source["name"],
            blob=title,
            published_at=published,
            source_type="conference",
        ))
    return records


def society_items():
    rows = []
    for source in SOURCES:
        try:
            html = http_get(source["list_url"], timeout=25, referer=source["base"] + "/")
        except Exception as exc:
            log("[学会·%s] 请求失败（%s）" % (source["name"], exc.__class__.__name__))
            continue

        items = parse(source, html)
        log("[学会·%s] %d 条" % (source["name"], len(items)))
        rows.extend(items)

    log("[学会] 合计 %d 条" % len(rows))
    return rows
