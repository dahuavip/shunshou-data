#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
从中国政府网抓《国务院办公厅关于 XXXX 年部分节假日安排的通知》，解析成
holiday-cn 同格式的 JSON，供顺手 App 直接消费。

为什么自己抓而不是继续用第三方仓库：
  · 一手数据，发文当天就能拿到，不用等别人同步
  · 通知全文进 papers 字段，出问题能直接回溯原文
  · 解析器带「共N天」长度校验，解析错位不会静默写出坏数据

用法：
    python gov_holidays.py --year 2027                 # 抓并打印
    python gov_holidays.py --year 2027 --out .        # 写 2027.json
    python gov_holidays.py --year 2027 --check        # 与 holiday-cn 逐日对账
    python gov_holidays.py --year 2027 --out . --check
"""

import argparse
import datetime as dt
import json
import os
import re
import sys
import urllib.parse
import urllib.request
from html import unescape

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
SEARCH = ("https://sousuo.www.gov.cn/search-gov/data?"
          "t=zhengcelibrary_gw&q={q}&timetype=timeqb&sort=pubtime&sortType=1"
          "&searchfield=title&p=1&n=20&type=gwyzcwjk")

# 通知正文里日期永远是阿拉伯数字；月份可能被省略（"1月1日至3日"）
DATE = re.compile(r"(?:(\d{1,2})月)?(\d{1,2})日")
HEAD = re.compile(r"^[一二三四五六七八九十]+、\s*([^：:]{2,10})[：:]")
TOTAL = re.compile(r"(?:共|放假)\s*(\d+)\s*天")
YEAR_IN_TITLE = re.compile(r"(\d{4})\s*年部分节假日安排")

EXPECT_FESTIVALS = ["元旦", "春节", "清明节", "劳动节", "端午节", "中秋节", "国庆节"]


def http_get(url, timeout=20, encoding="utf-8"):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read()
    return raw.decode(encoding, "replace")


# ------------------------------------------------------------------ 发现原文

def discover(year):
    """在国务院政策库里找当年通知，返回 (url, pcode, pubtime)。"""
    q = urllib.parse.quote("%d年部分节假日安排的通知" % year)
    data = json.loads(http_get(SEARCH.format(q=q)))
    items = ((data.get("searchVO") or {}).get("listVO") or [])
    best = None
    for it in items:
        title = re.sub(r"<[^>]+>", "", it.get("title") or "")
        m = YEAR_IN_TITLE.search(title)
        if not m or int(m.group(1)) != year:
            continue
        if "解读" in title or "答问" in title:
            continue
        url = it.get("url") or ""
        if "gov.cn" not in url:
            continue
        # 同一年命中多条时，取发文最早的那条（正本，不是转载/汇编）
        if best is None or (it.get("ptime") or 0) < (best[0].get("ptime") or 0):
            best = (it, url)
    if best is None:
        raise SystemExit("[x] 搜索不到 %d 年的通知，可能国务院还没发文" % year)
    it, url = best
    return url, it.get("pcode") or "", it.get("pubtimeStr") or ""


# ------------------------------------------------------------------ 正文清洗

def html_to_text(h):
    h = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", h)
    h = re.sub(r"(?i)<br\s*/?>", "\n", h)
    h = re.sub(r"(?i)</(p|div|h\d|li|tr)>", "\n", h)
    h = re.sub(r"(?is)<[^>]+>", "", h)
    h = unescape(h)
    h = h.replace("\u3000", " ").replace("\xa0", " ")
    return h


def sentences(text):
    """按句号切句，顺手把换行压成空格，让「一、元旦：」和后面的日期落在同一句。"""
    out = []
    for chunk in re.split(r"[。；]", text):
        s = re.sub(r"\s+", " ", chunk).strip()
        if s:
            out.append(s)
    return out


def body_slice(text):
    """
    只留正文：从「经国务院批准」到落款「国务院办公厅 XXXX年X月X日」之间。

    页面 head 里有成文日期、底部有同一篇的转载/链接区，不裁掉的话
    「国务院办公厅 2026年11月5日 解读 … 放假调休日期…」会连成一个巨长句，
    被当成某节日的一段放假区间（实测把 11-05 算成了国庆节休假日）。
    """
    m = re.search(r"经国务院批准", text)
    start = m.start() if m else 0
    m2 = re.search(r"国务院办公厅\s*\d{4}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日", text[start:])
    end = start + m2.start() if m2 else len(text)
    return text[start:end]


# ------------------------------------------------------------------ 解析

def _next_month(m):
    return 1 if m == 12 else m + 1


def _resolve_month(prev_m, prev_d, m, d):
    """通知里「至3日」这种省略月份的写法，靠前一个日期补。跨月靠大小兜底。"""
    if m:
        return m, d
    if prev_m is None:
        raise ValueError("第一个日期就没有月份，无法推断")
    if prev_d is not None and d < prev_d:
        return _next_month(prev_m), d
    return prev_m, d


def _span_day_count(a, b):
    return (dt.date(*b) - dt.date(*a)).days + 1


def parse(text, year):
    """返回 [{'name','date','isOffDay'}]，按日期升序。"""
    days = []
    cur = None

    for s in sentences(text):
        m = HEAD.match(s)
        if m:
            cur = m.group(1).strip()
            s = s[m.end():]
        if cur is None:
            continue

        if "放假" in s:
            # 页脚/转载区的句子动辄几百字，混着日期会被误当区间，直接丢
            if len(s) > 200:
                continue
            toks = DATE.findall(s)
            if not toks:
                continue
            zhi = s.find("至")
            if zhi >= 0:
                # 「至」前最后一个日期 = 起，「至」后第一个日期 = 止
                all_tok = list(DATE.finditer(s))
                before_pos = [t for t in all_tok if t.start() < zhi]
                after_pos = [t for t in all_tok if t.start() > zhi]
                if not before_pos or not after_pos:
                    raise ValueError("区间句子缺端点：%s" % s)
                a_t, b_t = before_pos[-1], after_pos[0]
                a = _resolve_month(None, None, a_t.group(1) and int(a_t.group(1)),
                                   int(a_t.group(2)))
                b = _resolve_month(a[0], a[1], b_t.group(1) and int(b_t.group(1)),
                                   int(b_t.group(2)))
            else:
                t0 = next(DATE.finditer(s))
                a = _resolve_month(None, None, t0.group(1) and int(t0.group(1)),
                                   int(t0.group(2)))
                b = a

            n = TOTAL.search(s)
            got = _span_day_count((year,) + a, (year,) + b)
            if n and int(n.group(1)) != got:
                raise ValueError("「共%s天」与区间 %s..%s 实为 %d 天不符：%s"
                                 % (n.group(1), a, b, got, s))

            d = dt.date(year, a[0], a[1])
            end = dt.date(year, b[0], b[1])
            while d <= end:
                days.append({"name": cur, "date": d.isoformat(), "isOffDay": True})
                d += dt.timedelta(days=1)

        elif "上班" in s:
            prev_m, prev_d = None, None
            for t in DATE.finditer(s):
                mm = int(t.group(1)) if t.group(1) else None
                dd = int(t.group(2))
                mm, dd = _resolve_month(prev_m, prev_d, mm, dd)
                prev_m, prev_d = mm, dd
                days.append({"name": cur, "date": dt.date(year, mm, dd).isoformat(),
                             "isOffDay": False})

    # 去重 + 排序
    seen, out = set(), []
    for x in sorted(days, key=lambda z: (z["date"], not z["isOffDay"])):
        if x["date"] in seen:
            raise ValueError("同一天被解析出两次：%s" % x["date"])
        seen.add(x["date"])
        out.append(x)
    return out


def sanity(days, year):
    """结构性校验：7 个节日齐全、日期都在年内、不放假的段落不该是空的。"""
    names = {x["name"] for x in days}
    # 国庆与中秋撞一起时通知写成「国庆节、中秋节」一段，所以按子串查
    joined = "".join(names)
    missing = [f for f in EXPECT_FESTIVALS if f not in joined]
    if missing:
        raise SystemExit("[x] 解析结果缺节日：%s（原文格式可能变了）" % "、".join(missing))
    for x in days:
        if not x["date"].startswith(str(year)):
            raise SystemExit("[x] 出现非本年日期：%s" % x["date"])
    off = sum(1 for x in days if x["isOffDay"])
    work = sum(1 for x in days if not x["isOffDay"])
    # 全年放假天数含周末，近年落在 27..32；超出范围说明区间解析跑偏了
    if not (27 <= off <= 34):
        raise SystemExit("[x] 全年放假天数 %d 异常（近年区间 27..34）" % off)
    return off, work


# ------------------------------------------------------------------ 对账

def load_ref(year):
    url = ("https://fastly.jsdelivr.net/gh/NateScarlet/holiday-cn@master/%d.json" % year)
    try:
        return json.loads(http_get(url)), url
    except Exception:
        return None, url


def check(days, year):
    ref, url = load_ref(year)
    if not ref:
        print("  [对账] 参考源不可达，跳过：%s" % url)
        return True
    a = {(x["date"], x["isOffDay"]) for x in days}
    b = {(x["date"], x["isOffDay"]) for x in ref["days"]}
    only_mine, only_ref = sorted(a - b), sorted(b - a)
    name_diff = [(x["date"], x["name"], y["name"])
                 for x, y in zip(sorted(days, key=lambda z: z["date"]),
                                 sorted(ref["days"], key=lambda z: z["date"]))
                 if x["date"] == y["date"] and x["name"] != y["name"]]
    if not only_mine and not only_ref and not name_diff:
        print("  [对账] 与 holiday-cn %d 完全一致（%d 天）" % (year, len(days)))
        return True
    print("  [对账] 存在差异：")
    for d in only_mine:
        print("    仅本文解析：%s %s" % ("休" if d[1] else "班", d[0]))
    for d in only_ref:
        print("    仅参考源有：%s %s" % ("休" if d[1] else "班", d[0]))
    for d, mine, theirs in name_diff:
        print("    名称不同：%s 本文=%s 参考=%s" % (d, mine, theirs))
    return False


# ------------------------------------------------------------------ 主流程

def build(year, verbose=True):
    url, pcode, pubt = discover(year)
    if verbose:
        print("  原文：%s" % url)
        print("  文号：%s   发布：%s" % (pcode, pubt))
    text = html_to_text(http_get(url))
    days = parse(body_slice(text), year)
    off, work = sanity(days, year)
    if verbose:
        print("  放假 %d 天，调休上班 %d 天，共 %d 条" % (off, work, len(days)))
        for x in days:
            if not x["isOffDay"]:
                print("    补班 %s %s" % (x["date"], x["name"]))
    return {
        "$schema": "https://raw.githubusercontent.com/NateScarlet/holiday-cn/master/schema.json",
        "year": year,
        "papers": [url],
        "days": days,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--year", default="",
                    help="年份，支持 '2026,2027'；留空 = 当年 + 次年")
    ap.add_argument("--out", default="", help="输出目录；给了就写 <year>.json")
    ap.add_argument("--check", action="store_true", help="与 holiday-cn 逐日对账")
    a = ap.parse_args()

    if a.year:
        years = [int(x) for x in a.year.replace("，", ",").split(",") if x.strip()]
    else:
        now = dt.date.today().year
        years = [now, now + 1]

    rc = 0
    for year in years:
        print("[%d]" % year)
        try:
            doc = build(year)
        except SystemExit as e:
            # 次年通知没发文是常态，不算失败
            print("  跳过：%s" % e)
            continue
        if a.check and not check(doc["days"], year):
            rc = 1
        if a.out:
            os.makedirs(a.out, exist_ok=True)
            p = os.path.join(a.out, "%d.json" % year)
            with open(p, "w", encoding="utf-8", newline="\n") as f:
                json.dump(doc, f, ensure_ascii=False, indent=2)
                f.write("\n")
            print("  写入：%s（%d 字节）" % (p, os.path.getsize(p)))
        else:
            print(json.dumps(doc, ensure_ascii=False, indent=2))
    return rc


if __name__ == "__main__":
    sys.exit(main())
