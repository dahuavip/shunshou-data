# shunshou-data

顺手 App 的法定节假日数据，**从中国政府网原文解析**，不由人工维护。

App 侧消费（`Cal.java` 的 `SRC`）：

```
https://fastly.jsdelivr.net/gh/dahuavip/shunshou-data@main/%d.json
https://ghproxy.net/https://raw.githubusercontent.com/dahuavip/shunshou-data/main/%d.json
```

## 文件

| 文件 | 说明 |
|---|---|
| `20XX.json` | 该年全部休假日与调休上班日，格式与 holiday-cn 完全兼容 |
| `gov_holidays.py` | 抓取 + 解析脚本，纯标准库 |
| `.github/workflows/holidays.yml` | 定时任务：11-12 月每天两次，其余每周一次 |

JSON 结构：

```json
{
  "year": 2027,
  "papers": ["https://www.gov.cn/zhengce/zhengceku/202611/content_7085102.htm"],
  "days": [
    { "name": "元旦", "date": "2027-01-01", "isOffDay": true },
    { "name": "春节", "date": "2027-01-31", "isOffDay": false }
  ]
}
```

`papers` 是国务院通知原文地址，出问题可回溯。`isOffDay=false` 就是补班日。

## 更新流程

```
python gov_holidays.py                  # 当年 + 次年，打印
python gov_holidays.py --out .          # 写 JSON
python gov_holidays.py --check          # 与 holiday-cn 逐日对账
python gov_holidays.py --year 2026,2027 --out . --check
```

平时不用管：Actions 会自动跑，有变化才提交。

## 数据来源

`https://sousuo.www.gov.cn/search-gov/data` 按标题搜「XXXX年部分节假日安排」，
取标题年份匹配、发文机关为国办的那条，抓正文解析。

三个不依赖的地方：
- 不硬编码 URL —— 用搜索接口找，避免政策库改路径就断
- 不用 tyme4j 自带的 `LegalHoliday` —— 那份假日硬编码在 jar 里，只能靠升库更新
- 不读第三方仓库 —— 那边同样是扒 gov.cn，多一层延迟

## 校验

脚本拒绝写出「看起来对不上」的数据，任何一条不满足就非零退出：

1. 七个节日（元旦/春节/清明/劳动/端午/中秋/国庆）全部出现
2. 每段「共N天」与日期区间实际长度一致
3. 所有日期都在该年内
4. 全年放假天数落在 27..34 天
5. 同一日期不重复

已对 2024/2025/2026/2027 四年与 holiday-cn 逐日比对，结果 100% 一致，
覆盖跨月春节（2025-01-28→02-04）、国庆中秋合并（2025 称「国庆节、中秋节」）、
单日不调休（2025 元旦）三种格式。
