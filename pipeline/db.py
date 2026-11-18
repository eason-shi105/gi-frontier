# -*- coding: utf-8 -*-
"""云数据库访问层。

读：用公开发布密钥（x-wb-webapp-access-key），只读。
写：调用带令牌校验的 RPC `ingest_news`，令牌不对会直接抛异常。

设计意图：客户端密钥随小程序包公开，绝不能给它表级写权限，
所以写入统一走 SECURITY DEFINER 函数，服务端校验令牌后落库。
"""

import json
import urllib.error
import urllib.request

from . import config


def _request(method, path, payload=None, timeout=40):
    url = config.API_BASE.rstrip("/") + config.DB_PATH + path
    headers = {
        "x-wb-webapp-access-key": config.ACCESS_KEY,
        "Accept": "application/json",
    }
    data = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")

    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read().decode("utf-8", "ignore")
            return json.loads(body) if body.strip() else None
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "ignore")[:400]
        raise RuntimeError("数据库请求失败 %s %s -> %s %s" % (method, path, exc.code, detail))


def existing_source_ids(limit=3000):
    """取已入库的 source_id，用于跳过重复选题，省掉一次模型调用。"""
    rows = _request("GET", "/articles?select=source_id&limit=%d" % limit)
    return {row["source_id"] for row in (rows or []) if row.get("source_id")}


def article_count():
    rows = _request("GET", "/articles?select=id&limit=5000")
    return len(rows or [])


def publish(rows):
    """通过 RPC 写入，返回实际新增条数。"""
    if not rows:
        return 0
    result = _request(
        "POST",
        "/rpc/ingest_news",
        {"p_token": config.INGEST_TOKEN, "p_rows": rows},
    )
    # PostgREST 对返回标量的函数直接回一个数字
    if isinstance(result, int):
        return result
    if isinstance(result, list) and result:
        return int(result[0])
    return 0
