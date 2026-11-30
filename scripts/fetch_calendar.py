# -*- coding: utf-8 -*-
"""事件前瞻生成器 —— 从新闻里提「未来日期 + 事件」，映射到板块

思路：
    「将来要发生什么」不能直接查，但新闻里到处是「自12月1日起执行」
    「12月3日出席听证会」这类句子。把日期和事件串起来，就是一份简易前瞻。

数据源：
    东财新闻搜索（search-api-web.eastmoney.com），已验证可用

输出：
    calendar/calendar.json
    {genAt, horizon, items: [{date, days, title, sector[], level, src}]}

用法：
    python fetch_calendar.py              # 未来 14 天
    python fetch_calendar.py --days 30
"""
import argparse
import datetime
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "calendar")
SERIES = os.path.join(OUT, "calendar.json")

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")

# ============================================================
# 板块映射：关键词 → 板块（这是整套东西的核心逻辑）
# 越靠前的规则优先级越高；一个事件可以命中多个板块
# ============================================================
SECTOR_MAP = [
    # ---- 华为链 ----
    ("华为海思", ["华为链", "半导体"]),
    ("华为鸿蒙", ["华为链", "软件"]),
    ("华为昇腾", ["华为链", "算力"]),
    ("华为云", ["华为链", "算力"]),
    ("鸿蒙", ["华为链", "软件"]),
    ("昇腾", ["华为链", "算力"]),
    ("华为", ["华为链"]),
    # ---- 算力 / AI ----
    ("英伟达", ["算力", "英伟达概念"]),
    ("GTC", ["算力", "英伟达概念"]),
    ("黄仁勋", ["算力"]),
    ("算力", ["算力"]),
    ("数据中心", ["算力"]),
    ("液冷", ["算力"]),
    ("人工智能", ["AI应用"]),
    ("AI智能体", ["AI应用"]),
    ("大模型", ["AI应用"]),
    ("智能体", ["AI应用"]),
    # ---- 机器人 ----
    ("人形机器人", ["机器人"]),
    ("具身智能", ["机器人", "AI应用"]),
    ("机器人", ["机器人"]),
    ("减速器", ["机器人"]),
    ("伺服", ["机器人"]),
    # ---- 半导体 ----
    ("半导体", ["半导体"]),
    ("芯片", ["半导体"]),
    ("光刻", ["半导体", "芯片设备"]),
    ("封测", ["半导体"]),
    ("存储", ["半导体"]),
    # ---- 航天军工 ----
    ("商业航天", ["商业航天"]),
    ("卫星", ["商业航天", "卫星导航"]),
    ("火箭", ["商业航天"]),
    ("航天", ["商业航天", "军工"]),
    ("军工", ["军工"]),
    ("大飞机", ["军工", "大飞机"]),
    ("国防", ["军工"]),
    # ---- 新能源 ----
    ("光伏", ["光伏"]),
    ("钙钛矿", ["光伏"]),
    ("储能", ["储能"]),
    ("锂电", ["锂电"]),
    ("动力电池", ["锂电"]),
    ("固态电池", ["锂电"]),
    ("新能源车", ["新能源车"]),
    ("智能驾驶", ["智能驾驶"]),
    ("汽车", ["新能源车"]),
    # ---- 金融 ----
    ("券商", ["券商"]),
    ("证券公司", ["券商"]),
    ("保险", ["保险"]),
    ("银行", ["银行"]),
    ("融资保证金", ["券商"]),
    ("降准", ["券商", "银行"]),
    ("降息", ["券商", "黄金"]),
    # ---- 消费医药 ----
    ("白酒", ["白酒"]),
    ("医药", ["医药"]),
    ("创新药", ["医药"]),
    ("集采", ["医药"]),
    # ---- 周期 ----
    ("钢铁", ["钢铁"]),
    ("有色", ["有色"]),
    ("稀土", ["有色"]),
    ("黄金", ["黄金"]),
    ("煤炭", ["煤炭"]),
    ("原油", ["石油"]),
    ("油价", ["石油"]),
    # ---- 宏观（无明确板块但影响全场）----
    ("非农", ["黄金", "宏观"]),
    ("CPI", ["宏观"]),
    ("PPI", ["宏观"]),
    ("PMI", ["宏观"]),
    ("美联储", ["宏观", "黄金"]),
    ("议息", ["宏观"]),
    ("关税", ["宏观", "出口链"]),
    ("出口管制", ["宏观", "半导体"]),
    ("国务院", ["宏观"]),
    ("国常会", ["宏观"]),
    ("政治局", ["宏观"]),
    ("中央经济工作会议", ["宏观"]),
]

# 事件类型 → 基础星级
LEVEL_BY_TYPE = [
    (("中央经济工作会议", "政治局", "国常会", "降准", "降息", "美联储", "议息"), 5),
    (("出口管制", "关税", "非农", "CPI", "PPI", "PMI"), 4),
    (("发布会", "大会", "峰会", "论坛", "听证会"), 3),
    (("停牌", "复牌", "解禁", "回购", "分红"), 2),
]

DATE_RE = re.compile(r"(?:(\d{4})\s*年\s*)?(\d{1,2})\s*月\s*(\d{1,2})\s*[日号]")

# 「总结类」文章不是事件预告，整篇丢掉
NOISE_TITLE = ["晚报", "早报", "午评", "收盘", "复盘", "一览", "汇总", "盘点",
               "快讯", "播报", "日报", "周报", "月报", "要闻", "精选", "异动情报",
               "停牌", "复牌", "核查", "风险警示", "撤销其他风险", "ST"]
# 句子层面也要排掉这些（常出现在复盘文里）
NOISE_SENT = ["截至收盘", "三大指数", "震荡走强", "涨跌互现", "两市成交", "北向资金",
              "涨跌停", "个股方面", "板块方面", "盘面上", "回顾", "回溯"]
NEXT_RE = re.compile(r"(下[一二三四五六日]|下下周[一二三四五六日])")


def http_json(u, ref="https://so.eastmoney.com/", timeout=25, retries=2):
    last = None
    for k in range(retries + 1):
        try:
            req = urllib.request.Request(u, headers={"User-Agent": UA, "Referer": ref})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read().decode("utf-8", "ignore")
        except Exception as e:
            last = e
            if k < retries:
                time.sleep(1.2)
    raise last


def search(kw, size=30):
    param = {"uid": "", "keyword": kw, "type": ["cmsArticleWebOld"],
             "client": "web", "clientType": "web", "clientVersion": "curr",
             "param": {"cmsArticleWebOld": {"searchScope": "default", "sort": "time",
                                            "pageIndex": 1, "pageSize": size}}}
    u = ("https://search-api-web.eastmoney.com/search/jsonp?param="
         + urllib.parse.quote(json.dumps(param, ensure_ascii=False)) + "&cb=cb")
    txt = http_json(u)
    m = re.search(r"cb\((.*)\)\s*;?\s*$", txt, re.S)
    if not m:
        return []
    try:
        j = json.loads(m.group(1))
    except Exception:
        return []
    return (j.get("result") or {}).get("cmsArticleWebOld") or []


def strip_tags(t):
    return re.sub(r"<[^>]+>", "", str(t or "")).replace("&nbsp;", " ").strip()


# 这些组合说明「银行/保险」是机构名或委员会名，不是板块
FALSE_FRIEND = [
    ("银行委员会", "银行"), ("众议院", "银行"), ("参议院", "银行"),
    ("银行间", "银行"), ("银行业协会", "银行"),
]


# 实体别名：同一个主体的不同叫法，用于事件去重
# 「英伟达听证会」被写成「黄仁勋出席听证会」「GTC 演讲」时，应视为同一件事
ENTITY_ALIASES = {
    "英伟达": ["英伟达", "黄仁勋", "GTC", "NVDA", "BIS新规"],
    "华为": ["华为", "昇腾", "鸿蒙", "灵衢"],
    "特斯拉": ["特斯拉", "马斯克", "Optimus"],
    "字节": ["字节", "抖音", "PICO"],
    "美联储": ["美联储", "FOMC", "鲍威尔"],
    "国常会": ["国常会", "国务院常务"],
    "中央经济工作会议": ["中央经济工作会议"],
}


def entities_of(text):
    """返回这段文字涉及的主体集合"""
    out = set()
    for ent, aliases in ENTITY_ALIASES.items():
        if any(a in text for a in aliases):
            out.add(ent)
    return out


# 太细碎的公司事务，不进前瞻
# 只留「几乎只出现在公司事务里」的词；停牌/复牌/核查太常见，容易误伤，
# 改到标题层过滤（见 NOISE_TITLE）
MINOR = ["可转债", "转债", "退市", "上市地位", "除息", "兑息", "付息",
         "解禁", "上市流通", "股东会", "股东大会", "回购", "分红"]


def dedup_events(evs):
    """同一天、共享 2 个以上关键词的事件视为同一个，合并成一条。

    典型场景：「黄仁勋 12.03 出席参议院听证会」被 9 家媒体各写一遍，
    不去重就会出现 9 条重复。合并后保留最高星级 + 全部板块。
    """
    out = []
    for e in evs:
        kws = set(k for k, _ in SECTOR_MAP if k in e["title"])
        ents = entities_of(e["title"])
        merged = False
        for o in out:
            if o["date"] != e["date"]:
                continue
            okws = set(k for k, _ in SECTOR_MAP if k in o["title"])
            oents = entities_of(o["title"])
            # 命中同一实体 → 同一事件
            if ents and oents and (ents & oents):
                merged = True
            elif len(kws & okws) >= 2 or (kws and kws == okws):
                merged = True
            if merged:
                o["sector"] = list(dict.fromkeys(o["sector"] + e["sector"]))
                o["level"] = max(o["level"], e["level"])
                if len(e["title"]) > len(o["title"]):
                    o["title"] = e["title"]
                o["dup"] = o.get("dup", 1) + 1
                break
        if not merged:
            out.append(e)
    return out


def map_sectors(text):
    """关键词 → 板块列表（带误伤修正）"""
    hit = []
    for kw, secs in SECTOR_MAP:
        if kw in text:
            for s in secs:
                if s not in hit:
                    hit.append(s)
    # 「参议院银行委员会」不是银行板块
    for bad, sec in FALSE_FRIEND:
        if bad in text and sec in hit and sec == "银行":
            # 只有当「银行」没被别处正当地提到时才删
            if text.count("银行") <= 1:
                hit.remove(sec)
    return hit


def level_of(text):
    for kws, lv in LEVEL_BY_TYPE:
        if any(k in text for k in kws):
            return lv
    return 3


def extract_events(news, today, horizon):
    """从新闻正文里抽 (日期, 事件句子)"""
    out = []
    for it in news:
        title = strip_tags(it.get("title"))
        if any(w in title for w in NOISE_TITLE):
            continue          # 总结类文章整篇丢弃
        content = strip_tags(it.get("content"))
        src_date = str(it.get("date") or "")[:10]
        body = (title + "。" + content)
        # 按句号切句，逐句找日期
        for sent in re.split(r"[。；;\n]", body):
            sent = sent.strip()
            if len(sent) < 8 or len(sent) > 200:
                continue
            if any(w in sent for w in NOISE_SENT):
                continue
            if any(w in sent for w in MINOR):
                continue
            # 一句里可能并列多个事件（「ADP就业 韩国CPI 字节PICO发布会」），
            # 按 2 个以上连续空格或「、」再切，避免把无关事件合并成一条
            for piece in re.split(r"\s{2,}|[、]", sent):
                piece = piece.strip()
                if len(piece) < 6:
                    continue
                _extract_one(piece, today, horizon, src_date, out)
    return out


def _extract_one(sent, today, horizon, src_date, out):
    """从单句里抽一个事件"""
    if True:
        if True:
            for m in DATE_RE.finditer(sent):
                yy, mm, dd = m.group(1), int(m.group(2)), int(m.group(3))
                y = int(yy) if yy else today.year
                try:
                    dt = datetime.date(y, mm, dd)
                except ValueError:
                    continue
                # 跨年：如果月份比今天小很多，可能是明年
                if (dt - today).days < -180:
                    try:
                        dt = datetime.date(y + 1, mm, dd)
                    except ValueError:
                        continue
                days = (dt - today).days
                # 只做前瞻：今天的不留（当天新闻 80% 是公司公告，噪音太大）。
                # 今天为什么涨，看「题材涨停」页的板块分组 + 新闻搜索更直接。
                if days < 1 or days > horizon:
                    continue
                out.append({
                    "date": dt.strftime("%Y%m%d"),
                    "days": days,
                    "title": sent[:140],
                    "sector": map_sectors(sent),
                    "level": level_of(sent),
                    "src": src_date,
                })
                break   # 一句只取第一个日期
    return out


KEYWORDS = ["12月 事件", "下周 公布", "即将 实施", "12月1日", "12月 会议",
            "发布会 预告", "听证会", "经济数据 公布", "政策 12月"]


def main():
    ap = argparse.ArgumentParser(description="事件前瞻生成器")
    ap.add_argument("--days", type=int, default=14)
    a = ap.parse_args()

    today = datetime.date.today()
    print(f"今天 {today} · 前瞻窗口 {a.days} 天\n", flush=True)

    news = []
    for kw in KEYWORDS:
        try:
            got = search(kw, 30)
            print(f"  「{kw}」→ {len(got)} 条", flush=True)
            news.extend(got)
        except Exception as e:
            print(f"  「{kw}」失败：{type(e).__name__}", flush=True)
        time.sleep(0.4)

    # 去重（按标题）
    seen = set()
    uniq = []
    for it in news:
        t = strip_tags(it.get("title"))
        if t in seen:
            continue
        seen.add(t)
        uniq.append(it)
    print(f"\n去重后 {len(uniq)} 条新闻", flush=True)

    events = extract_events(uniq, today, a.days)
    # 同一天 + 同标题去重
    keyed = {}
    for e in events:
        k = (e["date"], e["title"][:40])
        if k not in keyed:
            keyed[k] = e
        else:
            for s in e["sector"]:
                if s not in keyed[k]["sector"]:
                    keyed[k]["sector"].append(s)
    evs = sorted(keyed.values(), key=lambda x: (x["date"], -x["level"]))
    before = len(evs)
    evs = dedup_events(evs)
    evs = sorted(evs, key=lambda x: (x["date"], -x["level"]))
    print(f"去重后 {before} → {len(evs)} 个（合并同一事件的多家报道）")

    os.makedirs(OUT, exist_ok=True)
    json.dump({"genAt": time.strftime("%Y-%m-%d %H:%M:%S"),
               "horizon": a.days,
               "items": evs},
              open(SERIES, "w", encoding="utf-8"), ensure_ascii=False, indent=1)

    print(f"\n提取到 {len(evs)} 个未来事件\n")
    by_date = {}
    for e in evs:
        by_date.setdefault(e["date"], []).append(e)
    for d in sorted(by_date):
        arr = by_date[d]
        dt = datetime.datetime.strptime(d, "%Y%m%d").date()
        print(f"--- {d}（周{'一二三四五六日'[dt.weekday()]}，{arr[0]['days']} 天后）---")
        for e in arr[:6]:
            sec = "/".join(e["sector"][:3]) or "—"
            print(f"  {'★'*e['level']:<5} [{sec}] {e['title'][:60]}")
        if len(arr) > 6:
            print(f"  …还有 {len(arr)-6} 条")
    print(f"\n已存 {SERIES}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
