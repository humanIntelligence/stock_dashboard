# 收盘簿 · A 股复盘 Dashboard

GitHub Pages 展示每日扫描、历史信号、行业/概念榜、趋势与 K 线。行情来自原有 AKShare 采集器。

## 自动更新

`.github/workflows/dashboard.yml` 每小时第 17 分钟检查一次缺失交易日，交易日 15:05 后保存初步股池，18:00 后尝试完整复盘，也支持推送 main 和手动 Run workflow。GitHub 定时任务可能延迟；每次启动根据交易日历选择最近一个已收盘交易日，跨日延迟或非交易日会补采缺失的最近交易日。交易日 15:05 至 18:00 手动运行时可先生成日期核验通过的收盘初步快照，完整榜单与分类等 18:20 任务补齐。历史补采仅使用带日期的涨停股池和日线接口，无法还原的历史新高榜、热门板块与分类明确标为缺失。每天运行依赖 GitHub Actions 保持启用。

任务恢复 `data` 分支的压缩 SQLite 数据，运行采集，导出静态 JSON，然后发布 GitHub Pages。采集失败时仍发布旧数据及错误状态，并将工作流标记为失败；可在 Actions 查看原因并手动重试。免费行情接口可能限流或拒绝 GitHub 托管运行器，首次成功采集前页面显示等待状态。

公开站点不包含 SQLite 文件。`data` 分支仅保存公共行情和采集器内部的累计信号池，不保存访客选择。历史信号股票会持续复盘，初次运行时间取决于板块与日线请求数量。

## 每日数据存档

每日数据保存在 [GitHub 的 data 分支](https://github.com/humanIntelligence/stock_dashboard/tree/data)，不依赖临时的 Actions 缓存或构建产物：

- `closebook.sqlite3.gz`：累计数据库，每次采集前自动恢复。
- `archive/YYYY-MM-DD.json.gz`：按交易日保存的扫描报告、股票信号、已保存 K 线及热门板块，解压后可直接读取 JSON。
- `archive/index.json`：所有已归档交易日的目录及记录数量。

同一天重跑会更新该日归档，旧版本保留在 Git 提交历史中。归档保留已有交易日，不自动清理；首次增加此功能时会补导出数据库中已有的历史快照。只保存实际取得的数据，非交易日和完全失败的采集不会生成虚假的当日行情。部分榜单缺失时以 `null` 表示。

## 网页股票池

历史股票池默认自动汇总所有已保存扫描日的命中股票。移除、恢复和额外加入的选择保存在当前浏览器的 localStorage，不同浏览器不共享；清理网站数据后恢复自动汇总。行情和趋势由下一次 Actions 发布更新；缺失有效日线时显示待更新。

页面内嵌最近行情，首次显示不依赖单独的 JSON 请求；后台更新失败时继续显示已加载快照。热门板块独立采集，交易时段取得的数据标记为盘中快照，不计入盘后历史上榜天数。盘后确认后才保存正式榜单。

## 部署

1. 将项目推送到 GitHub 仓库的 `main` 分支。
2. 在仓库 Settings → Pages → Build and deployment 中选择 **GitHub Actions**。
3. Actions → Update data and deploy dashboard → Run workflow。
4. 成功后访问 `https://<用户名>.github.io/<仓库名>/`。

工作流只使用内置 `GITHUB_TOKEN`，无需配置额外行情密钥。工作流需要 `contents: write`、`pages: write` 和 `id-token: write`；仓库或组织不能禁止 Actions 写入分支。Pages 部署环境允许 main 分支。

参考：[GitHub Pages 自定义工作流官方文档](https://docs.github.com/en/pages/getting-started-with-github-pages/using-custom-workflows-with-github-pages)。

## 本机运行与验证

使用 Python 3.12（采集器要求 Python 3.11.5+）：

```sh
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python closebook_server.py --self-test
python -m unittest discover -s tests
node tests/static-api.test.cjs # Node 22
python closebook_server.py
```

静态导出可不安装 AKShare：

```sh
python scripts/build_pages.py --db closebook.sqlite3
python -m http.server 8080 --directory dist
```

本机服务继续支持原有 SQLite 股票池；静态页面使用独立浏览器股票池。原有运行说明见 `收盘簿-本机运行说明.md`。

## 数据日期与分类说明

股池的 `date` 请求参数指定交易日，响应 `qdate` 仅表示最新市场日，不能要求历史请求与它相等。采集使用真实交易日历，并校验总条数、代码及数值；空历史响应不会被当成“当天零涨停”。每次优先补齐最近 5 个已收盘交易日，再尝试板块等可选请求。

行业保留当日股池 `hybk` 字段。当前精准概念由东方财富 F10 公司资料 `ssbk` 中明确标记 `IS_PRECISE=1` 的条目提供，缓存七天，页面标注采集日期；当前概念不写入过去的行情快照、不回算历史概念上榜天数。没有采集到分类时显示“分类未采集”，不当作该股票没有行业或概念。

日线与趋势通过独立步骤补采，不依赖板块目录或热门榜成功。东方财富日线不可用时，使用腾讯证券日线备用接口；每只股票完整更新一个来源的价格序列，记录复权口径。已保存扫描日的 K 线和趋势一并补齐，历史池按最新已收盘日复盘。趋势至少需要 65 根有效日线；不足或缺少当日日线时保留待更新并显示具体原因。

历史股票池采用按需下载的精简快照，复用已有复盘字段，完整交易日历以位图保存。每 45 秒先读取小型 `data/manifest.json`，版本变化才下载新快照。K 线按日期和股票单独加载并缓存，重复查看不下载整池图表；历史日期缓存会随新版本失效。旧版数据文件保留，兼容尚未刷新的标签页。

每日行情按页面快照发布：`data/daily/YYYY-MM-DD/overview.json` 保存总数、默认行业分布与首屏 8 条记录；筛选结果和排序分页在构建时预计算，翻页只取对应小文件。概念分布、搜索索引、个股详情、K 线、历史股票池和热门板块均按需加载，切换日期不下载完整股票池、不现场重算行情统计。每日归档的 `pageSnapshot` 保存当次概况、分组和分页结果，可随 data 分支的 Git 历史找回。
