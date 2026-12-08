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


def _http_text(url, headers=None, timeout=25, encoding="utf-8"):
    """拿原始文本（新浪返回的是 JS 数组 + GBK）"""
    raw = http_get(url, timeout=timeout, headers=headers)
    if isinstance(raw, bytes):
        return raw.decode(encoding, "ignore")
    return raw


def _http_json(url, headers=None, timeout=25, retries=3):
    last = None
    for k in range(retries):
        try:
            return json.loads(http_get(url, timeout=timeout, headers=headers))
        except Exception as e:
            last = e
            time.sleep(1.0 * (k + 1))
    raise last


# 2026-12-07：缓存改放 data/（工作流会自动提交 data/，CI 每次都是干净检出，
# 放 scripts/market/ 会被清掉，导致「退回缓存」的兜底从未生效过）
ETF_CODES = os.path.join(HERE, "..", "data", "etf_codes.json")
ETF_CODES_OLD = os.path.join(OUT, "etf_codes.json")


def etf_code_list(size=100, pages=12):
    """全市场 ETF 清单（secid）；抓不全就退回昨天缓存的清单"""
    out, ok_pages = [], 0
    for p in range(1, pages + 1):
        url = ("https://push2.eastmoney.com/api/qt/clist/get?"
               f"pn={p}&pz={size}&po=1&np=1&fltt=2&invt=2&fid=f6"
               "&fs=b:MK0021,b:MK0022,b:MK0023,b:MK0024&fields=f12,f13")
        try:
            j = _http_json(url, {"Referer": "https://quote.eastmoney.com/"})
        except Exception as e:
            print(f"    清单第 {p} 页失败: {type(e).__name__}")
            continue
        diff = (j.get("data") or {}).get("diff") or []
        if isinstance(diff, dict):
            diff = list(diff.values())
        if not diff:
            break
        for x in diff:
            code, mk = str(x.get("f12") or ""), x.get("f13")
            if len(code) == 6 and mk in (0, 1):
                out.append(("1." if mk == 1 else "0.") + code)
        ok_pages += 1
        if len(diff) < size:
            break
        time.sleep(0.3)
    out = sorted(set(out))
    if len(out) < 500:
        for cache in (ETF_CODES, ETF_CODES_OLD):
            try:
                old = json.load(open(cache, encoding="utf-8"))
                if isinstance(old, list) and len(old) > len(out):
                    print(f"    清单只拿到 {len(out)} 只，退回缓存 {len(old)} 只（{cache}）")
                    return old
            except Exception:
                continue
    if len(out) >= 500:
        for cache in (ETF_CODES, ETF_CODES_OLD):
            try:
                os.makedirs(os.path.dirname(cache), exist_ok=True)
                json.dump(out, open(cache, "w", encoding="utf-8"))
            except Exception:
                pass
    return out


def etf_amount_sina():
    """新浪兜底：直接求和全市场 ETF 成交额 → (亿元, 只数, 只数)

    2026-12-08 新增。push2 全市场接口从 12-07 起长期「连上就断」，
    ETF 清单抓不到 → ETF 占比整天为空。
    新浪的 etf_hq_fund 节点带 amount 字段，可全量分页（约 1746 只）。

    ⚠ 口径必须剔除债券/货币 ETF，否则会把短融、银华日利那种几百亿的
      货币基金算进来（全量 6164 亿 → 39.6%，剔除后 2845 亿 → 18.3%，
      与历史上 push2 口径的 17.3~17.5% 对得上）。
    """
    import re
    bad = re.compile(r"债|货币|短融|日利|理财|国债|政金|信用|现金|保证金|添利|稳利|快线")
    rows = []
    for page in range(1, 40):
        url = ("https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/"
               f"Market_Center.getHQNodeData?page={page}&num=80&sort=amount&asc=0&node=etf_hq_fund")
        got = None
        for k in range(4):
            try:
                got = _http_text(url, {"Referer": "https://finance.sina.com.cn/"}, encoding="gbk")
                break
            except Exception as e:
                if k == 3:
                    print(f"    新浪 ETF 第 {page} 页失败: {type(e).__name__}")
                time.sleep(1.5 * (k + 1))
        if not got:
            break
        try:
            j = json.loads(got) if got.strip().startswith("[") else []
        except Exception:
            j = []
        if not j:
            break
        rows.extend(j)
        time.sleep(0.2)
    total, cover = 0.0, 0
    for x in rows:
        nm = str(x.get("name") or "")
        if bad.search(nm):
            continue
        try:
            v = float(x.get("amount") or 0)
        except (TypeError, ValueError):
            continue
        if v > 0:
            total += v
            cover += 1
    print(f"    新浪 ETF 兜底：{len(rows)} 只清单 · {cover} 只有成交")
    return total / 1e8, cover, len(rows)


def etf_amount_all(batch=60):
    """汇总 ETF 当日成交额 → (亿元, 有成交只数, 清单只数)

    2026-12-03 改：「翻 10 页 clist」换成「先拿清单、再分批查行情」。
    一次 502 只毁掉一批（60 只），不会再让整轮作废（之前一页 502 就从 939 只掉到 300 只）。
    """
    codes = etf_code_list()
    if not codes or len(codes) < 500:
        print("    push2 清单不可用，改用新浪兜底")
        return etf_amount_sina()
    total, cover = 0.0, 0
    for i in range(0, len(codes), batch):
        chunk = codes[i:i + batch]
        url = ("https://push2.eastmoney.com/api/qt/ulist.np/get?fltt=2"
               "&secids=" + ",".join(chunk) + "&fields=f6,f12")
        try:
            j = _http_json(url, {"Referer": "https://quote.eastmoney.com/"})
        except Exception as e:
            print(f"    行情第 {i // batch + 1} 批失败: {type(e).__name__}")
            continue
        for x in ((j.get("data") or {}).get("diff") or []):
            try:
                fv = float(x.get("f6"))
            except (TypeError, ValueError):
                continue
            if fv > 0:
                total += fv
                cover += 1
        time.sleep(0.25)
    return total / 1e8, cover, len(codes)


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
    etf_today, etf_cover, etf_listed = etf_amount_all()
    print(f"  ETF 当日成交额 {etf_today:,.0f} 亿（{etf_cover}/{etf_listed} 只）")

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
    # 2026-12-07：按「缺口长度」自动决定补几天，而不是死用 --days 6。
    # 电脑关机两三天后开机，一次补采就能把中间缺的交易日全部补齐（上限 30 天）。
    use_days = a.days
    if by_date:
        old_last = max(by_date)
        after = [d for d in dates if str(d) > str(old_last)]
        if after:
            use_days = min(30, max(a.days, len(after) + 1))
            if use_days > a.days:
                print(f"  检测到缺口 {len(after)} 个交易日（最后已存 {old_last}），本次补 {use_days} 天")
    for d in dates[-use_days:]:
        if not _day_final(d):
            print(f"  {d} 还没收盘（北京 15:05 前），不写入，等收盘后再采")
            continue
        # 2026-12-04 事故：东财深证历史成交额取数失败 → 腾讯兜底只补了收盘价（amt=0）
        # → sh 有额、sz 为 0 → 把「沪市单边」写成「两市」，杠杆率被动翻倍（134.8→235.5）
        # 规则：任一边的成交额是兜底补的 0，就必须整行用腾讯的「两市合计」，不许相加
        sh_zero = sh_amt[d]["amt"] <= 0
        sz_zero = sz_amt[d]["amt"] <= 0
        live_amt = (live.get(d) or {}).get("amt") or 0
        if (sh_zero or sz_zero) and live_amt > 0:
            amt = live_amt
            print(f"  {d} 指数成交额有一边缺失（沪{'缺' if sh_zero else '有'}/深{'缺' if sz_zero else '有'}），改用腾讯两市合计 {amt:,.0f} 亿")
        else:
            amt = sh_amt[d]["amt"] + sz_amt[d]["amt"]
        if amt <= 0 and live_amt > 0:
            amt = live_amt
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
        # 2026-12-03：最新一天拿不到完整 ETF 汇总就写 None（前端显示 —），
        # 不再沿用旧值——不然「ETF占比」这一格会静默显示上一轮的数
        # ⚠ 只有「最后一天 == 北京今天」时，etf_today 才是这一天的数据。
        #   盘中跑的时候，最后一天是昨天，而 etf_today 是今天的半截数——
        #   这时候绝不能写进昨天那一格（12-02 的盘中事故就是这么来的）。
        cover_ok = etf_cover >= 0.85 * max(etf_listed, 1) and etf_today > 0
        is_last = (d == dates[-1])
        is_today = (str(d) == _bj_now().strftime("%Y%m%d"))
        if is_last and is_today:
            etf_pct = round(etf_today / amt * 100, 2) if (cover_ok and amt > 0) else None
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
                      etf_pct, lev if lev is not None else 0,
                      etf_cover if (is_last and is_today) else None]

    items = [by_date[k] for k in sorted(by_date)]
    if not items:
        print("\n没有采到任何数据（接口全部失败），不覆盖已有文件")
        return 1
    payload = {"updatedAt": time.strftime("%Y-%m-%d %H:%M:%S"), "items": items}
    json.dump(payload, open(SERIES, "w", encoding="utf-8"), ensure_ascii=False, indent=1)

    print(f"\n共 {len(items)} 天：{items[0][0]} ~ {items[-1][0]}")
    for it in items[-3:]:
        _e = f"{it[4]:>5.2f}%" if isinstance(it[4], (int, float)) else "   —  "
        _l = f"{it[5]:>5.1f}%" if isinstance(it[5], (int, float)) and it[5] else "   —  "
        print(f"  {it[0]}  成交额 {it[1]:>9.1f} 亿 · ETF占比 {_e} · 杠杆率 {_l}")
    print(f"\n已存 {SERIES}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
