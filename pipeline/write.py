# -*- coding: utf-8 -*-
"""第二段：把英文摘要写成中文资讯。

调用 DeepSeek，强制 JSON 输出，再本地做一轮校验。
校验不通过的草稿会带着问题清单重试一次，仍不通过就跳过该条，
绝不把半成品写进数据库。
"""

import json
import re
import time
import urllib.error
import urllib.request

from . import config

SYSTEM = """你是医学资讯编辑，为胃肠外科医生写每日简报。
只报道三件事：胃癌外科的功能保留、结直肠癌外科的功能保留、减重与代谢外科。
读者是会做手术的医生，不要解释常识，要给出数字和判断。"""

TEMPLATE = """请根据下面这篇论文素材，写一条中文资讯。

素材
- 分类：{category_label}
- 原标题：{title}
- 期刊：{journal}
- 发表日期：{published_at}
- 摘要：{abstract}

写作要求
1. headline：中文新闻式标题，说清结论或关键数字，不超过 30 个字，结尾不加句号。
   不要用「某研究发表于某期刊」这种句式。
2. digest：150 到 400 字，2 到 4 段，段与段之间用两个换行分隔。
   按顺序讲清：做了什么、样本与方法、关键结果（带具体数字）、局限或边界条件。
   摘要里有数字的地方，digest 正文必须原样写出来（例如样本量、随访时长、
   发生率、OR/RR/HR、P 值等）；至少出现一个来自摘要的阿拉伯数字。
3. 减重类研究普遍样本小、随访短，必须写出代价与局限，不能只写减重幅度。
4. impact：一句话，说明这条进展对临床实践意味着什么。要有判断，不要写空话套话。
5. key_points：3 到 5 条要点，每条带关键数字，用中文分号「；」连成一行。
6. 所有数字必须来自上面的摘要，不得推测、不得编造；摘要里没有的数字宁可不写。
   摘要几乎总含样本量、随访时长或效应量数字，务必把它们写进 digest 与 key_points。
7. 不写食管癌、不写基础机制研究、不写与该分类无关的内容。

只输出 JSON，格式如下，不要加解释、不要加代码块标记：
{{"headline": "...", "digest": "...", "impact": "...", "key_points": "..."}}"""

NEWS_TEMPLATE = """请根据下面这条国内素材，写一条中文资讯。

素材
- 分类：{category_label}
- 标题：{title}
- 来源：{source}
- 日期：{published_at}
- 摘要：{abstract}

写作要求
1. headline：中文新闻式标题，说清发生了什么或结论，不超过 30 个字，结尾不加句号。
2. digest：150 到 400 字，2 到 4 段，段与段之间用两个换行分隔。
   按顺序讲清：这件事是什么、涉及哪些人或机构、具体内容、对临床意味着什么。
3. 素材里有具体数字就写出来；没有数字就不要编造，宁可只描述事实。
4. impact：一句话，说明这条动态对国内胃肠外科医生意味着什么。要有判断，不要写空话。
5. key_points：3 到 5 条要点，用中文分号「；」连成一行。无数字时写关键信息点。
6. 只写素材里有的内容。素材是媒体报道，措辞要转成专业表述，不要照抄。
7. 不写与该分类无关的内容。

只输出 JSON，格式如下，不要加解释、不要加代码块标记：
{{"headline": "...", "digest": "...", "impact": "...", "key_points": "..."}}"""

RETRY_NOTE = """

上一版存在这些问题，请修正后重新输出完整 JSON：
{issues}"""


def _chat(messages, temperature=0.3):
    url = config.DEEPSEEK_BASE.rstrip("/") + "/chat/completions"
    payload = {
        "model": config.DEEPSEEK_MODEL,
        "messages": messages,
        "temperature": temperature,
        "response_format": {"type": "json_object"},
    }
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=data,
        headers={
            "Content-Type": "application/json",
            "Authorization": "Bearer " + config.DEEPSEEK_KEY,
        },
        method="POST",
    )

    last = None
    for attempt in range(3):
        try:
            with urllib.request.urlopen(request, timeout=120) as response:
                body = json.loads(response.read().decode("utf-8", "ignore"))
            return body["choices"][0]["message"]["content"]
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "ignore")[:300]
            if exc.code in (429, 500, 502, 503) and attempt < 2:
                last = "HTTP %s %s" % (exc.code, detail)
                time.sleep(2 * (attempt + 1))
                continue
            raise RuntimeError("模型调用失败 HTTP %s: %s" % (exc.code, detail))
        except Exception as exc:
            last = repr(exc)
            if attempt < 2:
                time.sleep(2)
                continue
            raise RuntimeError("模型调用失败: %s" % last)


def _parse(raw):
    text = raw.strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\s*|\s*```$", "", text, flags=re.S).strip()
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("返回内容不是 JSON")
    return json.loads(text[start:end + 1])


def _validate(draft, candidate):
    issues = []
    is_news = bool(candidate.get("is_news"))
    headline = (draft.get("headline") or "").strip()
    digest = (draft.get("digest") or "").strip()
    impact = (draft.get("impact") or "").strip()
    points = (draft.get("key_points") or "").strip()

    if not 6 <= len(headline) <= 32:
        issues.append("headline 长度应在 6 到 32 字之间，当前 %d 字" % len(headline))
    if headline.endswith("。"):
        issues.append("headline 结尾不要加句号")
    low = 120 if is_news else 150
    if not low <= len(digest) <= 520:
        issues.append("digest 长度应在 %d 到 520 字之间，当前 %d 字" % (low, len(digest)))
    # 国内媒体报道常无具体数字，只对论文素材强制要求
    if not is_news and not re.search(r"\d", digest):
        issues.append("digest 里没有任何数字，必须给出摘要中的关键数字")
    if not 8 <= len(impact) <= 90:
        issues.append("impact 应为一句 8 到 90 字的话，当前 %d 字" % len(impact))
    parts = [p.strip() for p in points.split("；") if p.strip()]
    if not 2 <= len(parts) <= 5:
        issues.append("key_points 应是 2 到 5 条，用中文分号分隔，当前 %d 条" % len(parts))

    return issues


def write_one(candidate):
    """生成一条资讯。校验失败重试一次，仍失败返回 None。"""
    if candidate.get("is_news"):
        prompt = NEWS_TEMPLATE.format(
            category_label=config.CATEGORY_LABEL.get(candidate["category"], "胃肠外科"),
            title=candidate["title"],
            source=candidate.get("journal") or "国内媒体",
            published_at=candidate.get("published_at") or "未标注",
            abstract=candidate.get("abstract") or "（该素材无摘要）",
        )
    else:
        prompt = TEMPLATE.format(
            category_label=config.CATEGORY_LABEL.get(candidate["category"], "胃肠外科"),
            title=candidate["title"],
            journal=candidate.get("journal") or "未标注",
            published_at=candidate.get("published_at") or "未标注",
            abstract=candidate.get("abstract") or "（该记录无摘要）",
        )
    messages = [
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": prompt},
    ]

    max_attempts = 3
    for attempt in range(max_attempts):
        raw = _chat(messages)
        try:
            draft = _parse(raw)
        except Exception:
            if attempt < max_attempts - 1:
                messages = messages[:2] + [
                    {"role": "assistant", "content": raw[:400]},
                    {"role": "user", "content": "这不是合法 JSON。请只输出 JSON 对象本身。"},
                ]
                continue
            return None, "返回内容无法解析为 JSON"

        issues = _validate(draft, candidate)
        if not issues:
            return {
                "headline": draft["headline"].strip(),
                "digest": draft["digest"].strip(),
                "impact": draft["impact"].strip(),
                "key_points": draft["key_points"].strip(),
            }, None

        if attempt < max_attempts - 1:
            messages = messages[:2] + [
                {"role": "assistant", "content": raw[:1200]},
                {"role": "user", "content": RETRY_NOTE.format(issues="\n".join("- " + i for i in issues))},
            ]
        else:
            return None, "；".join(issues)

    return None, "未知原因"
