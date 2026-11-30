# -*- coding: utf-8 -*-
"""全市场「个股 → 东财行业」映射缓存

为什么需要：
    软件的实时行业资金流依赖东财报价里的 f100（行业分类）。
    但盘中东财 push2 经常限流（RemoteDisconnected），一降级到腾讯就丢了 f100，
    于是实时行业资金流算不出来，只能看昨天的日报。

    这个脚本在 Actions 里（IP 不同）把映射拉下来存成 json，
    软件读这个缓存就能在盘中算出实时行业资金流，不再依赖东财实时接口。

数据来源（按可靠性排序）：
    ① push2 clist  fs=m:0+t:6,...  fields=f12,f100     —— 一次拿全市场
    ② 逐批 ulist.np secids=...     fields=f12,f100     —— 兜底

输出：data/indu_map.json
    {updatedAt, count, items: {code: industry}}
"""
import json
import os
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
OUT_DIR = os.path.join(HERE, "indu")
OUT = os.path.join(OUT_DIR, "indu_map.json")

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")
UT = "fa5fd1943c7b386f172d6893dbfba10b"


def http_json(u, ref="https://quote.eastmoney.com/", timeout=25, retries=2):
    last = None
    for k in range(retries + 1):
        try:
            req = urllib.request.Request(u, headers={"User-Agent": UA, "Referer": ref})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                txt = r.read().decode("utf-8", "ignore")
            return json.loads(txt)
        except Exception as e:
            last = e
            if k < retries:
                time.sleep(1.5)
    raise last


def universe():
    """全市场代码（datacenter，稳定）"""
    out = []
    for page in range(1, 13):
        u = ("https://datacenter-web.eastmoney.com/api/data/v1/get?"
             "reportName=RPT_DMSK_TS_STOCKNEW&columns=SECURITY_CODE"
             f"&pageSize=500&pageNumber={page}"
             "&sortColumns=SECURITY_CODE&sortTypes=1&callback=cb")
        try:
            req = urllib.request.Request(u, headers={"User-Agent": UA,
                                                    "Referer": "https://data.eastmoney.com/"})
            txt = urllib.request.urlopen(req, timeout=25).read().decode("utf-8", "ignore")
        except Exception as e:
            print(f"  第 {page} 页失败：{type(e).__name__}")
            break
        try:
            import re
            m = re.search(r"cb\((.*)\)\s*;?\s*$", txt, re.S)
            j = json.loads(m.group(1))
        except Exception:
            break
        rows = (j.get("result") or {}).get("data") or []
        for r in rows:
            c = str(r.get("SECURITY_CODE") or "")
            if len(c) == 6 and c.isdigit():
                out.append(c)
        if len(rows) < 500:
            break
        time.sleep(0.15)
    return out


def fetch_clist():
    """① 一次拿全市场（含 f100）"""
    out = {}
    for page in range(1, 13):
        u = ("https://push2.eastmoney.com/api/qt/clist/get?"
             "pn=" + str(page) + "&pz=500&po=1&np=1&fltt=2&invt=2"
             "&fs=m:0+t:6,m:0+t:80,m:1+t:2,m:1+t:23,m:0+t:81+s:2048"
             f"&fields=f12,f100&ut={UT}")
        try:
            j = http_json(u)
        except Exception as e:
            print(f"  clist 第 {page} 页失败：{type(e).__name__}")
            break
        rows = (j.get("data") or {}).get("diff") or []
        if isinstance(rows, dict):
            rows = list(rows.values())
        if not rows:
            break
        for r in rows:
            c = str(r.get("f12") or "")
            ind = r.get("f100")
            if len(c) == 6 and c.isdigit() and ind and ind != "-":
                out[c] = str(ind)
        if len(rows) < 500:
            break
        time.sleep(0.2)
    return out


def fetch_ulist(codes, batch=200):
    """② 逐批 ulist（兜底）"""
    out = {}
    for i in range(0, len(codes), batch):
        part = codes[i:i + batch]
        secids = ",".join(("1." if c.startswith(("6", "9")) else "0.") + c for c in part)
        u = ("https://push2.eastmoney.com/api/qt/ulist.np/get?fltt=2&invt=2"
             f"&secids={secids}&fields=f12,f100&ut={UT}")
        try:
            j = http_json(u)
        except Exception:
            continue
        rows = (j.get("data") or {}).get("diff") or []
        if isinstance(rows, dict):
            rows = list(rows.values())
        for r in rows:
            c = str(r.get("f12") or "")
            ind = r.get("f100")
            if len(c) == 6 and c.isdigit() and ind and ind != "-":
                out[c] = str(ind)
        time.sleep(0.15)
    return out


def main():
    print("拉全市场代码…", flush=True)
    codes = universe()
    print(f"  {len(codes)} 只", flush=True)
    if not codes:
        return 1

    print("① 尝试 clist 一次拉…", flush=True)
    got = fetch_clist()
    print(f"  拿到 {len(got)} 个行业", flush=True)

    if len(got) < 3000:
        print("② 数量不够，改用 ulist 逐批兜底…", flush=True)
        more = fetch_ulist(codes)
        for c, v in more.items():
            got.setdefault(c, v)
        print(f"  累计 {len(got)} 个", flush=True)

    if not got:
        print("一个都没拿到，退出")
        return 1

    # 合并旧文件（避免某天失败把历史冲掉）
    old = {}
    if os.path.exists(OUT):
        try:
            old = json.load(open(OUT, encoding="utf-8")).get("items") or {}
        except Exception:
            pass
    old.update(got)

    os.makedirs(OUT_DIR, exist_ok=True)
    json.dump({"updatedAt": time.strftime("%Y-%m-%d %H:%M:%S"),
               "count": len(old),
               "note": "东财 f100 行业分类缓存；供盘中算实时行业资金流用",
               "items": old},
              open(OUT, "w", encoding="utf-8"), ensure_ascii=False, indent=0)
    print(f"\n已存 {OUT}（累计 {len(old)} 只）")

    # 看看覆盖了多少只
    covered = sum(1 for c in codes if c in old)
    print(f"全市场覆盖率：{covered}/{len(codes)} = {covered / len(codes) * 100:.1f}%")
    return 0


if __name__ == "__main__":
    sys.exit(main())
