# -*- coding: utf-8 -*-
"""大盘速率数据采集器 —— 让「成交额 / ETF占比 / 杠杆率」也能自动更新

背景：
  「大盘速率」页原来靠 MKT_RATE_SEED（内嵌 90 天）+ 每次打开软件追加 localStorage。
  用户几天不开软件，这组数据就停在原地（融资余额却有云端采集），两边对不齐。

  这里把整组数据搬到 GitHub Actions，每天自动采集。

输出格式（和软件里的 MKT_RATE_SEED 完全一致）：
  [日期, 两市成交额亿, 上证收盘, 深证收盘, ETF占比%, 杠杆率%]

数据源：
  指数成交额  腾讯 ifzq K线（sh000001 + sz399001，f6 成交额）
  ETF 成交额  东财 push2 clist（汇总所有 ETF 的成交额）
  杠杆率      融资余额 ÷ 两市成交额（读 fetch_margin.py 产出的数据）

用法：
  python fetch_market.py                # 采最近 5 个交易日
  python fetch_market.py --days 10
"""
import argparse
import json
import os
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "market")
SERIES = os.path.join(OUT, "market_series.json")
MARGIN_SERIES = os.path.join(HERE, "margin", "margin_series.json")

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")


# ---------- 收盘门槛：当天 15:05 前，不把盘中快照当最终值 ----------
# 2026-12-02 事故：调度在北京 14:30 触发，脚本把当日未收盘的
#   上证收盘 3676.14（实际收盘 3667.76）、成交额 16214.7 亿（实际 18178 亿）
# 写进了 market.json，收盘后没有再采，错误就永久留下来了。
# 规则：任何「日期 == 北京今天」的行，必须等 15:05 之后才允许落盘。
def _bj_now():
    import datetime as _dt
    return _dt.datetime.now(_dt.timezone.utc) + _dt.timedelta(hours=8)


def _day_final(ds):
    now = _bj_now()
    if str(ds) == now.strftime("%Y%m%d") and (now.hour * 60 + now.minute) < 905:
        return False
    return True


def http_get(url, timeout=25, headers=None):
    req = urllib.request.Request(url, headers=dict({"User-Agent": UA}, **(headers or {})))
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def index_daily(sym, n=30):
    """腾讯 ifzq 日线 → {日期: (收盘, 成交额亿)}"""
    url = ("https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?"
           f"param={sym},day,,,{n},qfq")
    out = {}
    try:
        raw = http_get(url).decode("utf-8", "ignore")
        j = json.loads(raw)
        node = (j.get("data") or {}).get(sym) or {}
        arr = node.get("qfqday") or node.get("day") or []
        for a in arr:
            if len(a) < 6:
                continue
            d = str(a[0]).replace("-", "")
            # a = [日期, 开, 收, 高, 低, 成交量, ...]  ；成交额在部分接口不含
            try:
                out[d] = {"close": float(a[2]), "vol": float(a[5])}
            except (TypeError, ValueError):
                continue
    except Exception as e:
        print(f"    {sym} 失败: {type(e).__name__}: {str(e)[:60]}")
    return out


def index_amount(sym, n=30):
    """成交额要另取：腾讯 qt 接口给当日实时额，历史额用东财 push2his。
       这里统一用东财 push2his（含 f6 成交额），失败再退回腾讯 qt（仅当日）。"""
    secid = "1.000001" if sym.startswith("sh") else "0.399001"
    url = ("https://push2his.eastmoney.com/api/qt/stock/kline/get?"
           f"secid={secid}&ut=fa5fd1943c7b386f172d6893dbfba10b&"
           "fields1=f1,f2,f3,f4,f5,f6&fields2=f51,f52,f53,f54,f55,f56,f57&"
           f"klt=101&fqt=1&beg=0&end=20500101&lmt={n}")
    out = {}
    try:
        raw = http_get(url, headers={"Referer": "https://quote.eastmoney.com/"})
        j = json.loads(raw)
        for line in ((j.get("data") or {}).get("klines") or []):
            p = line.split(",")
            if len(p) < 7:
                continue
            # f51日期 f52开 f53收 f54高 f55低 f56成交量 f57成交额
            d = str(p[0]).replace("-", "")
            out[d] = {"close": float(p[2]), "amt": float(p[6]) / 1e8}   # 元 → 亿元
    except Exception as e:
        print(f"    成交额 {sym} 失败: {type(e).__name__}: {str(e)[:60]}")
    return out


def tencent_live():
    """腾讯实时（收盘后即当日收盘数据）→ {日期: {close, amt}} 或 {}
       这个源最稳，但只给「当天」一条。"""
    out = {}
    try:
        raw = http_get("https://qt.gtimg.cn/q=sh000001,sz399001",
                       headers={"Referer": "https://gu.qq.com/"})
        txt = raw.decode("gbk", "ignore")
        sh = sz = None
        for line in txt.strip().split("\n"):
            if '="' not in line:
                continue
            f = line.split('"')[1].split("~")
            if len(f) < 40:
                continue
            rec = {"close": float(f[3]), "amt": float(f[37]) / 1e4, "date": str(f[30])[:8]}
            if f[2] == "000001":
                sh = rec
            if f[2] == "399001":
                sz = rec
        if sh and sz:
            d = sh.get("date") or time.strftime("%Y%m%d")
            out[d] = {"sh_close": sh["close"], "sz_close": sz["close"],
                      "amt": sh["amt"] + sz["amt"]}
    except Exception as e:
        print(f"    腾讯实时失败: {type(e).__name__}: {str(e)[:60]}")
    return out


def etf_amount_all(pages=20, size=100):
    """东财 push2 clist 汇总所有 ETF 成交额 → {日期: 亿}（只有当日）
       返回 (当日ETF成交额亿, 当日日期估计)"""
    total = 0.0
    seen = 0
    # ⚠ 东财 clist 每页最多返回 100 条。之前设 pz=200，接口只给 100 条，
    #   代码看到「返回数 < size」就以为是最后一页，结果只汇总了 100 只 ETF，
    #   占比被算成 19.66%（实际约 32%）。改成 pz=100 才能正确翻页。
    for p in range(1, pages + 1):
        url = ("https://push2.eastmoney.com/api/qt/clist/get?"
               f"pn={p}&pz={size}&po=1&np=1&fltt=2&invt=2&fid=f6"
               "&fs=b:MK0021,b:MK0022,b:MK0023,b:MK0024"
               "&fields=f12,f14,f2,f3,f6")
        # 2026-12-02：一次 502 就让整轮只汇总了 300 只 ETF（2,944 亿），
        # 占比从 17% 掉到 16.19%，而且不报错。翻页必须带重试。
        j = None
        for attempt in range(3):
            try:
                raw = http_get(url, headers={"Referer": "https://quote.eastmoney.com/"})
                j = json.loads(raw)
                break
            except Exception as e:
                if attempt == 2:
                    print(f"    ETF 第 {p} 页失败（已重试 3 次）: {type(e).__name__}: {str(e)[:50]}")
                else:
                    time.sleep(1.2 * (attempt + 1))
        if j is None:
            break
        try:
            diff = (j.get("data") or {}).get("diff") or []
            if isinstance(diff, dict):
                diff = list(diff.values())
            if not diff:
                break
            for x in diff:
                v = x.get("f6")
                if v in (None, "-", ""):
                    continue
                try:
                    total += float(v)          # 元
                    seen += 1
                except (TypeError, ValueError):
                    pass
            if len(diff) < size:
                break
        except Exception as e:
            print(f"    ETF 第 {p} 页解析失败: {type(e).__name__}: {str(e)[:50]}")
            break
        time.sleep(0.4)
    return total / 1e8, seen


def load_margin():
    """读 fetch_margin.py 的产出 → {日期: 合计亿元}"""
    if not os.path.exists(MARGIN_SERIES):
        return {}
    try:
        rows = json.load(open(MARGIN_SERIES, encoding="utf-8"))
        return {r["d"]: float(r["tot"]) for r in rows if r.get("d")}
    except Exception:
        return {}


def main():
    ap = argparse.ArgumentParser(description="大盘速率数据采集")
    ap.add_argument("--days", type=int, default=6)
    a = ap.parse_args()

    os.makedirs(OUT, exist_ok=True)
    print(f"采最近 {a.days} 个交易日")

    sh_amt = index_amount("sh000001", a.days + 3)
    sz_amt = index_amount("sz399001", a.days + 3)
    print(f"  上证 {len(sh_amt)} 天 · 深证 {len(sz_amt)} 天")

    # 东财不通时，用腾讯实时补当天（收盘后即为当日收盘数据）
    live = tencent_live()
    if live:
        for d, v in live.items():
            if d not in sh_amt:
                sh_amt[d] = {"close": v["sh_close"], "amt": 0}
            if d not in sz_amt:
                sz_amt[d] = {"close": v["sz_close"], "amt": 0}
            print(f"  腾讯补 {d}: {v['amt']:,.0f} 亿（上证 {v['sh_close']} 深证 {v['sz_close']}）")

    margin = load_margin()
    print(f"  融资余额 {len(margin)} 天")

    # ETF 成交额只有当日（东财不提供历史 ETF 汇总）
    etf_today, etf_cnt = etf_amount_all()
    print(f"  ETF 当日成交额 {etf_today:,.0f} 亿（汇总 {etf_cnt} 只）")

    # 合并已有 series（保留历史）
    by_date = {}
    if os.path.exists(SERIES):
        try:
            old = json.load(open(SERIES, encoding="utf-8"))
            for it in (old.get("items") or []):
                if it and len(it) >= 4:
                    by_date[str(it[0])] = list(it)
        except Exception:
            pass

    dates = sorted(set(sh_amt) & set(sz_amt))
    for d in dates[-a.days:]:
        if not _day_final(d):
            print(f"  {d} 还没收盘（北京 15:05 前），不写入，等收盘后再采")
            continue
        amt = sh_amt[d]["amt"] + sz_amt[d]["amt"]
        if amt <= 0 and d in live:
            amt = live[d]["amt"]
        sh_close = sh_amt[d]["close"]
        sz_close = sz_amt[d]["close"]
        # ETF 占比：只有最新一天有数据，历史沿用旧值
        old = by_date.get(d)
        etf_pct = old[4] if old and len(old) >= 5 and old[4] else None
        # 只有「最新一天」能拿到 ETF 成交额（东财不提供历史汇总），
        # 其余日子沿用最近一个已知值，避免整天显示 0.00%
        if etf_pct is None:
            prev = [k for k in sorted(by_date) if k < d and len(by_date[k]) >= 5 and by_date[k][4]]
            if prev:
                etf_pct = by_date[prev[-1]][4]
        if etf_today > 0 and d == dates[-1] and amt > 0:
            etf_pct = round(etf_today / amt * 100, 2)
        # 杠杆率 = 融资余额 ÷ 两市成交额
        # ⚠ 融资余额是 T+1 数据（今天的余额明天才公布），
        #   所以当天没有就用「最近一个已公布的」前向填充，否则杠杆率会全空。
        lev = None
        if amt > 0:
            m = margin.get(d)
            if m is None:
                cands = [k for k in margin if k <= d]
                m = margin[max(cands)] if cands else None
            if m:
                lev = round(m / amt * 100, 1)
        by_date[d] = [d, round(amt, 1), round(sh_close, 2), round(sz_close, 2),
                      etf_pct if etf_pct is not None else 0, lev if lev is not None else 0]

    items = [by_date[k] for k in sorted(by_date)]
    if not items:
        print("\n没有采到任何数据（接口全部失败），不覆盖已有文件")
        return 1
    payload = {"updatedAt": time.strftime("%Y-%m-%d %H:%M:%S"), "items": items}
    json.dump(payload, open(SERIES, "w", encoding="utf-8"), ensure_ascii=False, indent=1)

    print(f"\n共 {len(items)} 天：{items[0][0]} ~ {items[-1][0]}")
    for it in items[-3:]:
        print(f"  {it[0]}  成交额 {it[1]:>9.1f} 亿 · ETF占比 {it[4]:>6.2f}% · 杠杆率 {it[5]:>6.1f}%")
    print(f"\n已存 {SERIES}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
