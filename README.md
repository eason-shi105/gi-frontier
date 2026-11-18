# 胃肠前沿 · 每日资讯自动更新（GitHub Actions 版）

每天北京时间 08:00，由 GitHub 的服务器完成：抓取 PubMed 素材 → 调 DeepSeek 写成中文资讯 → 写入云数据库。
**运行不需要你的电脑开机。**

---

## 一、部署：五步

### 1. 建仓库

在 GitHub 新建一个仓库（Private 也可以），把**本目录的全部内容**推到仓库根目录。
注意：`.github/workflows/` 必须在仓库根目录下，否则 GitHub 不会识别。

### 2. 配置三个 Secrets

仓库页面 → Settings → Secrets and variables → Actions → New repository secret：

| 名称 | 值 |
|---|---|
| `WB_ACCESS_KEY` | 见本机 `.secrets.local.txt` 里的 `WB_ACCESS_KEY`（只有读权限，公开也无所谓） |
| `WB_INGEST_TOKEN` | 见本机 `.secrets.local.txt` 里的 `WB_INGEST_TOKEN`（**这是写权限，必须保密**） |
| `DEEPSEEK_API_KEY` | 你的 DeepSeek 密钥，形如 `sk-...` |

`.secrets.local.txt` 已在 `.gitignore` 里，不会被提交。

### 3. 手动试跑一次

Actions 标签页 → 左侧「每日资讯更新」→ Run workflow。
约 3–6 分钟。成功的话日志末尾会打印「新增 N 条；库内 48 → 52」这样的字样。

### 4. 验证结果

打开小程序刷新，应该能看到新条目；或者看日志里的总数变化。

### 5. 关掉本机的旧任务

确认云端连续跑通两天后，把 WorkBuddy 里那个「胃肠前沿资讯每日更新」的本地任务删掉，
避免两套同时写入（不会重复，因为靠 `source_id` 唯一约束去重，但没必要跑两份）。

---

## 二、本地测试（可选）

```bash
cd daily-news-bot
export $(grep -v '^#' .secrets.local.txt | xargs)   # 载入密钥
export DEEPSEEK_API_KEY=sk-你的密钥

python -m pipeline.main --dry-run     # 只生成，不写库，打印 JSON
python -m pipeline.main               # 正式跑
```

自检工具：

```bash
python tools/selfcheck.py      # 读库 + 抓取
python tools/test_publish.py   # 写入通道 + 幂等 + 错误令牌（会插入一条测试记录，记得删）
```

---

## 三、结构

```
pipeline/
  config.py    环境变量与常量
  fetch.py     PubMed 检索与解析（国际两族 + 中国来源通道）
  domestic.py  国内媒体采集（梅斯医学检索、Google News RSS，互为备份）
  write.py     DeepSeek 写稿 + 格式校验 + 失败重试
  db.py        云数据库读写（读用公开密钥，写走 RPC + 令牌）
  main.py      编排：选题 → 写稿 → 入库
tools/         本机自检脚本，不参与线上运行
```

设计上的四个约束：

1. **写权限不开在表上。** 客户端那把公开密钥只能读。写入走 `public.ingest_news(token, rows)` 这个
   SECURITY DEFINER 函数，令牌不对直接 403。令牌泄露的补救办法见第五节。
2. **不写半成品。** 标题长度、正文长度、是否含数字、要点条数都会校验；不合格重试一次，仍不合格就跳过这一条，
   绝不把残缺内容塞进数据库。
3. **选题前先查重。** 先取库里已有的 `source_id`，命中的直接跳过，省掉一次模型调用。
4. **国内外分开配额。** 中文期刊的出版日期普遍偏旧，纯按日期排序会被国外新文章挤光，
   所以国内单独占 `DAILY_CN` 个名额（默认 2 条），其余给国际。

---

## 三之一、国内资讯怎么来的

国内学会官网基本抓不动，这是实测结论：

| 站点 | 结果 |
|---|---|
| 国家卫健委 nhc.gov.cn | HTTP 412，WAF 拦截 |
| CSCO csco.org.cn | 列表由 JS 动态加载，HTML 里没有文章 |
| 中国抗癌协会 caca.org.cn | 首页无可解析链接 |
| 中华医学会 cma.org.cn | 可访问，但内容以学会行政动态为主，临床价值低 |

所以国内内容走三条通道，前两条云端和本地都跑，第三条只有本地能跑：

1. **PubMed 中国来源通道**（`fetch.py`）：检索式加 `Chinese[ta] OR Zhonghua[ta] OR China[ad]`。
   中华系列期刊的指南、共识、临床研究都在里面，中国团队发的国际论文也在。
   实测近三个月可出 90+ 条候选。
2. **国内媒体检索**（`domestic.py`）：梅斯医学站内检索，命中标题后抓编辑摘要。
   只收命中专科词（胃癌、直肠癌、保肛、袖状胃等）的条目，泛健康内容一律剔除。
3. **搜狗微信**（`domestic.py`，仅本机）：搜微信公众号文章。这是国内指南解读、会议报道的第一现场，
   但搜狗会对境外 IP 弹验证码，GitHub 的机器用不了，所以只在本机启用。

4. **Google News 中文 RSS**（`domestic.py`，主要给云端）：境外机器可达，境内网络不通时静默跳过。

三路都是独立 try/except，任何一路挂掉不影响其他两路，也不会中断当天的更新。

搜狗那条有三个脾气，写在代码里了：必须用短词查询（长查询召回为零）、请求间隔 8 秒、
一旦出现验证码当轮立即停止（硬闯只会让封禁时间变长）。

---

## 三之二、混合运行：云端保底，本地补国内

云端和本地各有对方拿不到的东西，所以两边都跑，写同一个库。

| | 负责 | 频率 |
|---|---|---|
| GitHub 云端 | PubMed 国际 + 中文期刊 + 梅斯 + Google News | 每天 08:00，不用开机 |
| 本机 | 在上面基础上多跑搜狗微信（公众号内容） | 开机时手动跑一次 |

本机运行：

```bash
cd daily-news-bot
python run_local.py              # 正式写入
python run_local.py --dry-run    # 只生成不写库
```

`run_local.py` 会读 `.secrets.local.txt` 里的三个密钥，然后带着 `--local` 跑完整流程。
两个入口写同一个表，靠 `source_id` 唯一约束去重，**同一天跑两次也不会重复**。

建议节奏：想起来就开一次，比如每天上班打开电脑时点一下。不开机的日子云端照常更新，
只是那几天没有公众号内容，等你下次开机自动补上。

---

搜狗那条有三个脾气，写在代码里了：必须用短词查询（长查询召回为零）、请求间隔 8 秒、
一旦出现验证码当轮立即停止（硬闯只会让封禁时间变长）。

---

**还没覆盖到的**：国内学术会议的现场报道、卫健委政策原文。这两类没有稳定的机器可读入口，
需要人工补录，方式见第四节。

---

## 四、已知限制

| 限制 | 说明 | 影响 |
|---|---|---|
| 学术类国内资讯已覆盖，会议政策类没有 | 中文期刊靠 PubMed，会议与政策没有机器可读入口 | 重要会议、政策原文需人工补录，见下 |
| 调度有延迟 | GitHub 的 schedule 在高峰时段可能晚几分钟到几十分钟 | 不影响当天完成，不必处理 |
| 时区 | cron 用 UTC，`0 0 * * *` 对应北京时间 08:00 | 改时间时记得换算 |
| 60 天无活动会停 | GitHub 会自动暂停长期无提交仓库的定时任务 | 已带 `keepalive.yml`，每月自动提交一次时间戳 |
| 写稿质量依赖模型 | 数字是从摘要里抄的，但判断和措辞由模型生成 | 建议每周扫一眼新入库内容，发现跑偏就调 `write.py` 里的提示词 |

**人工补录的方式**：在 WorkBuddy 里说一句「把这条加进去：〈标题〉〈内容〉〈链接〉」，
由助手调用同一个写入通道补一条，`source_id` 用 `manual:日期-序号`，不会和自动采集冲突。

---

## 五、运维

**换令牌**（怀疑泄露时）：让 AI 助手执行

```sql
UPDATE public.ingest_secrets SET token = replace(gen_random_uuid()::text,'-','')
  || replace(gen_random_uuid()::text,'-','') WHERE id = 1;
```

然后同步更新 GitHub 里的 `WB_INGEST_TOKEN`。轮换期间旧令牌失效，任务会报 403，不会写入任何数据。

**调条数**：改 workflow 里的 `DAILY_TOTAL`（每天总条数）、`DAILY_BARIATRIC`（减重配额）、
`DAILY_CN`（国内条数下限）。总条数要大于等于国内配额，否则国内会占满全部位置。

**临时停跑**：Actions 页面右上角 Disable workflow，或直接删掉 `daily.yml`。

---

## 六、成本

- GitHub Actions：Private 仓库每月 2000 分钟免费额度，本任务每天约 5 分钟，一个月约 150 分钟，占用不到 8%。
- DeepSeek：每条资讯约 1500–2500 tokens，每天 4 条约 1 万 tokens，按现行价格每天不到 0.02 元。
