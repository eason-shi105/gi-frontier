# -*- coding: utf-8 -*-
"""本机运行入口：带上公众号通道，补云端拿不到的国内内容。

用法：
  python run_local.py              正式写入
  python run_local.py --dry-run    只生成，不写库

与云端的区别只有一处：多跑搜狗微信通道。写库走同一个接口，
靠 source_id 唯一约束去重，重复跑不会产生重复条目。
"""

import os
import subprocess
import sys

BASE = os.path.dirname(os.path.abspath(__file__))


def load_secrets():
    env = dict(os.environ)
    path = os.path.join(BASE, ".secrets.local.txt")
    if not os.path.exists(path):
        print("缺少 .secrets.local.txt，无法读取密钥")
        return None
    with open(path, encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            env[key.strip()] = value.strip()
    if not env.get("DEEPSEEK_API_KEY"):
        print("缺少 DEEPSEEK_API_KEY：请在 .secrets.local.txt 里加一行")
        return None
    return env


def main():
    env = load_secrets()
    if env is None:
        return 1
    env["WB_LOCAL_EXTRA"] = "1"

    command = [sys.executable, "-m", "pipeline.main", "--local"] + sys.argv[1:]
    return subprocess.call(command, cwd=BASE, env=env)


if __name__ == "__main__":
    sys.exit(main())
