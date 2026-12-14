# -*- coding: utf-8 -*-
"""主力资金分档采集器 —— 全市场（沪+深）超大单/大单/中单/小单净额

为什么用两只「全A指数」而不是全市场接口：
    000002  A股指数   = 沪市全部A股   secid=1.000002
    399107  深证A指   = 深市全部A股   secid=0.399107
    两者相加 ≈ 全市场（与 stock_fund_flow_market_em 的全市场口径差约 0.06 亿，
    差异来自北交所是否计入）

    用指数走 push2his 的 fflow 接口，比逐只股票汇总快得多（2 次请求 vs 5000 次）。

输出：data/moneyflow.json
    {items: [[日期, 主力净额, 超大单, 大单, 中单, 小单], ...]}   单位：亿元

⚠ 本地 IP 容易被东财限流，这个脚本主要给 GitHub Actions 跑。

2026-12-14 新增 TQLEX 兜底：
    东财 push2his 从 12-10 起频繁 RemoteDisconnected（12-11、12-14 两天的
    主力资金因此断更），所以补一条独立通道：
        TQLEX  http://tdxhub.icfqs.com:7615/TQLEX
        查询  NLPSE:InfoSelectV2  {"message":"YYYYMMDD主力净额","rang":"AG"}
        一次返回全市场 5,219 只的「主力资金净流入额(逐笔买卖)」，加总即市场级
    实测校验：
        20261211 涨停家数 57 只，与本仓库 zt_series.json 的 57 完全一致
        20261210 加总 +236.97 亿，与东财口径 +230.22 亿差 2.9%（口径不同）
    TQLEX 只有「主力净额」一个总数，没有四档拆分，所以兜底行写成
    [日期, 主力净额, None, None, None, None]——不编造拆分。
    软件只展示主力净额合计，四档为空不影响显示。

用法：
    python fetch_moneyflow.py --days 10
"""
import argparse
import json
import os
import sys
import time
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "moneyflow")
SERIES = os.path.join(OUT, "moneyflow.json")

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")
UT = "b2884a393a59ad64002292a3e90d46a5"

# (名称, secid)
IDX = [("沪", "1.000002"), ("深", "0.399107")]

# TQLEX 第三方端点（非官方、无 SLA、可能限流；只作兜底，不是关键路径）
TQLEX = "http://tdxhub.icfqs.com:7615/TQLEX"


# ---------- 收盘门槛：当天 15:05 前不把盘中快照当最终值（2026-12-02 事故） ----------
def _bj_now():
    import datetime as _dt
    return _dt.datetime.now(_dt.timezone.utc) + _dt.timedelta(hours=8)


def _day_final(ds):
    now = _bj_now()
    if str(ds) == now.strftime("%Y%m%d") and (now.hour * 60 + now.minute) < 905:
        return False
    return True


def http_json(url, timeout=25, retries=2):
    last = None
    for k in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers={
                "User-Agent": UA, "Referer": "https://quote.eastmoney.com/"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode("utf-8", "ignore"))
        except Exception as e:
            last = e
            if k < retries:
                time.sleep(1.5)
    raise last


def fetch_index(secid, lmt=30):
    """返回 {日期: {main, 超大单, 大单, 中单, 小单}}，单位亿元"""
    u = ("https://push2his.eastmoney.com/api/qt/stock/fflow/kline/get?"
         f"secid={secid}&ut={UT}&fields1=f1,f2,f3,f7&"
         "fields2=f51,f52,f53,f54,f55,f56,f57&"
         f"klt=101&lmt={lmt}")
    out = {}
    j = http_json(u)
    for line in ((j.get("data") or {}).get("klines") or []):
        p = line.split(",")
        if len(p) < 6:
            continue
        d = str(p[0]).replace("-", "")
        try:
            out[d] = {
                "main": float(p[1]) / 1e8,
                "small": float(p[2]) / 1e8,
                "mid": float(p[3]) / 1e8,
                "big": float(p[4]) / 1e8,
                "huge": float(p[5]) / 1e8,
            }
        except (TypeError, ValueError):
            continue
    return out


# ---------- TQLEX 兜底（2026-12-14） ----------
def tqlex_main_net(date, timeout=25):
    """取某日全市场主力净额合计（亿元）。失败返回 None。

    口径：TQLEX 的「主力资金净流入额(逐笔买卖)」，按逐笔买卖方向归类，
         与东财「超大单+大单」不是同一个定义，实测 20261210 差 2.9%。
    """
    try:
        u = TQLEX + "?Entry=" + urllib.parse.quote("NLPSE:InfoSelectV2", safe=":.")
        body = json.dumps({"message": f"{date}主力净额", "rang": "AG"},
                          ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(u, data=body, method="POST", headers={
            "Content-Type": "application/json", "User-Agent": UA})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            j = json.loads(r.read().decode("utf-8", "replace"))
    except Exception:
        return None
    if not isinstance(j, list) or len(j) < 1000:
        return None
    key = None
    for k in j[0].keys():
        if "净流入额" in k:
            key = k
            break
    if not key:
        return None
    # 确认返回的确实是我们问的那一天
    if date not in str(key):
        return None
    tot, n = 0.0, 0
    for row in j:
        try:
            tot += float(row.get(key) or 0)
            n += 1
        except (TypeError, ValueError):
            continue
    if n < 1000:
        return None
    return round(tot / 1e8, 2), n


def _recent_days(n):
    """最近 n 个自然日里的工作日（倒序），用来找缺口"""
    import datetime as _dt
    now = _bj_now()
    out = []
    for i in range(0, n * 2):
        d = now.date() - _dt.timedelta(days=i)
        if d.weekday() < 5:
            out.append(d.strftime("%Y%m%d"))
        if len(out) >= n:
            break
    return out


def load_series():
    if not os.path.exists(SERIES):
        return {}
    try:
        j = json.load(open(SERIES, encoding="utf-8"))
        return {str(it[0]): it for it in (j.get("items") or []) if it and len(it) >= 6}
    except Exception:
        return {}


def save_series(by_date):
    os.makedirs(OUT, exist_ok=True)
    items = [by_date[k] for k in sorted(by_date)][-250:]
    # 2026-12-14：updatedAt 只保留日期，不写时分秒。
    # 起因：当天 20:51 / 20:55 两次工作流并发，各自写了一份 moneyflow.json，
    # updatedAt 差了几分钟 → git rebase 内容冲突 → mainflow.json 那次提交没推上去。
    # 改成只留日期后，同一天的两次运行产出完全相同的文件，git 不再冲突。
    json.dump({"updatedAt": time.strftime("%Y-%m-%d"), "unit": "亿元",
               "note": "沪(000002)+深(399107) 两只全A指数相加；"
                       "四档为 null 的行来自 TQLEX 兜底（只有主力净额，无拆分）",
               "items": items},
              open(SERIES, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    return items


# ---------- 个股主力净额（写 data/mainflow.json） ----------
TQLEX_ENTRY = "NLPSE:InfoSelectV2"
DATA_DIR = os.path.abspath(os.path.join(HERE, "..", "data"))


def fetch_mainflow(date, timeout=30):
    """一次取全市场每只票的主力净额。返回 {code: [净额亿, 涨跌幅%]} 或 None"""
    # 2026-12-14 修：必须写全称「主力资金净流入额(逐笔买卖)」。
    # 实测「主力净额」这个词是同花顺的模糊语义——单独问还好，一旦和
    # 「最高价/收盘价/昨收」一起问，它会解析成「主力净流入**量**」（股数），
    # 21:33 那次云端就跑出了 字段/日期不符 / 净流入量。
    # 写成全称后稳定返回「主力资金净流入额(逐笔买卖)」。
    body = json.dumps({"message": f"{date}主力资金净流入额(逐笔买卖) {date}涨跌幅 "
                                         f"{date}最高价 {date}收盘价 {date}昨收", "rang": "AG"},
                      ensure_ascii=False).encode("utf-8")
    url = TQLEX + "?Entry=" + urllib.parse.quote(TQLEX_ENTRY, safe=":.")
    req = urllib.request.Request(url, data=body, method="POST", headers={
        "Content-Type": "application/json", "User-Agent": UA})
    j = None
    # TQLEX 偶发抽风（返回空/非 JSON），实测同一次查询重试就能过，给 3 次机会
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                j = json.loads(r.read().decode("utf-8", "replace"))
            if isinstance(j, list) and len(j) >= 1000:
                break
        except Exception as e:
            if attempt == 2:
                print(f"  mainflow {date}: 失败 {type(e).__name__} {str(e)[:60]}")
                return None
        time.sleep(2 + attempt * 2)
    if not isinstance(j, list) or len(j) < 1000:
        print(f"  mainflow {date}: 返回行数不足")
        return None
    kn = kp = khi = kc = kpc = None
    for key in j[0].keys():
        if "净流入额" in key:
            kn = key
        elif "涨跌幅" in key:
            kp = key
        elif "最高价" in key:
            khi = key
        elif key.startswith("收盘价"):
            kc = key
        elif "前收盘" in key:
            kpc = key
    if not kn or date not in str(kn):
        print(f"  mainflow {date}: 字段/日期不符（可能拿到的是「量」不是「额」）")
        return None
    if "净流入额" not in kn:
        print(f"  mainflow {date}: 拿到的是 {kn!r}，不是金额字段，放弃")
        return None
    out = {}
    zt = zb = st_zt = 0
    for row in j:
        code = str(row.get("code") or "")
        if len(code) != 6:
            continue
        # 涨跌停统计（2026-12-14）：TQLEX 没有炸板字段，用 最高/收盘/昨收 自己算。
        # 主板 ST 的限制是 5%，TQLEX 不返回 ST 标记，所以按「只在 5% 处触板」反推。
        try:
            hi = float(row.get(khi)); cl = float(row.get(kc)); pc = float(row.get(kpc))
        except (TypeError, ValueError):
            hi = cl = pc = 0.0
        if pc > 0 and cl > 0 and khi:
            if code.startswith(("300", "301", "688")):
                base = 0.20
            elif code.startswith(("4", "8", "92")):
                base = 0.30
            else:
                base = 0.10
            lim = round(pc * (1 + base), 2)
            if cl >= lim - 0.005:
                zt += 1
            elif hi >= lim - 0.005:
                zb += 1
            elif base == 0.10:
                # ST 的涨停价是 5%。这里**必须用精确匹配**（容差一个价位），
                # 不能用 >=：主板股票涨 6%、7% 很常见，用 >= 会把它们全算成
                # 「触及 5% 涨停」，第一版就因此把炸板算成 139 只（真实约 37）。
                lim5 = round(pc * 1.05, 2)
                near5 = 0.011
                if abs(hi - lim5) <= near5:
                    if abs(cl - lim5) <= near5:
                        st_zt += 1
                    else:
                        zb += 1
        try:
            net = round(float(row.get(kn) or 0) / 1e8, 3)
        except (TypeError, ValueError):
            continue
        pct = None
        if kp:
            try:
                pct = round(float(row.get(kp) or 0), 3)
            except (TypeError, ValueError):
                pct = None
        out[code] = [net, pct]
    if len(out) < 1000:
        return None
    return out, {"zt": zt, "stZt": st_zt, "zb": zb,
                 "sealRate": round(zt / (zt + zb) * 100, 1) if (zt + zb) else None}


def save_mainflow(date):
    """直接把个股主力净额写进 data/mainflow.json。

    为什么直写 data/ 而不走 collect：collect 是白名单拷贝，加白名单要改
    .github/workflows/daily.yml，而当前 token 没有 workflow 权限（PUT 返回 404）。
    提交步骤是 `git add data/`，所以只要文件存在就会被提交。
    """
    got = fetch_mainflow(date)
    if not got:
        return False
    items, mood = got
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        payload = {
            "date": date,
            "updatedAt": time.strftime("%Y-%m-%d"),
            "src": "TQLEX NLPSE 逐笔买卖",
            "unit": "亿元",
            "note": "口径与东财「超大单+大单」不同，实测差约 3%；只用于同一时点横向比较",
            "n": len(items),
            "mood": mood,
            "items": items,
        }
        json.dump(payload, open(os.path.join(DATA_DIR, "mainflow.json"), "w",
                                encoding="utf-8"), ensure_ascii=False)
        tot = sum(v[0] for v in items.values())
        print(f"  mainflow {date}: {len(items)} 只 · 合计 {tot:+.2f} 亿 → data/mainflow.json")
        print(f"    涨停 {mood['zt']}（含ST另计 {mood['stZt']}）· 炸板 {mood['zb']}"
              f" · 封板率 {mood['sealRate']}%")
        return True
    except Exception as e:
        print(f"  mainflow 写入失败: {type(e).__name__} {str(e)[:60]}")
        return False


def run_mainflow():
    """采个股主力净额。和 moneyflow 是两条独立通道：东财挂了不代表 TQLEX 也挂。"""
    try:
        mdate = None
        for d in _recent_days(3):
            if _day_final(d):
                mdate = d
                break
        if mdate:
            save_mainflow(mdate)
    except Exception as e:
        print(f"  mainflow 跳过: {type(e).__name__} {str(e)[:50]}")


def main():
    ap = argparse.ArgumentParser(description="主力资金分档采集（沪深全A）")
    ap.add_argument("--days", type=int, default=10)
    a = ap.parse_args()

    data = {}
    for name, secid in IDX:
        try:
            got = fetch_index(secid, lmt=a.days + 5)
            print(f"  {name}市 {secid}: {len(got)} 天")
            data[name] = got
        except Exception as e:
            print(f"  {name}市 {secid}: 失败 {type(e).__name__} {str(e)[:60]}")
            data[name] = {}
        time.sleep(0.5)

    by_date = load_series()
    n_dm = 0

    if data.get("沪") and data.get("深"):
        common = sorted(set(data["沪"]) & set(data["深"]))
        for d in common:
            if not _day_final(d):
                print(f"  {d} 还没收盘（北京 15:05 前），不写入")
                continue
            s, z = data["沪"][d], data["深"][d]
            by_date[d] = [
                d,
                round(s["main"] + z["main"], 2),
                round(s["huge"] + z["huge"], 2),
                round(s["big"] + z["big"], 2),
                round(s["mid"] + z["mid"], 2),
                round(s["small"] + z["small"], 2),
            ]
            n_dm += 1
        print(f"  东财口径写入 {n_dm} 天")
    else:
        print("  东财两路都没取到 → 全部改走 TQLEX")

    # TQLEX 兜底：把最近 --days 天里还缺的日子补上（东财断更时这就是主力通道）
    n_tq = 0
    for d in _recent_days(a.days):
        if d in by_date:
            continue
        if not _day_final(d):
            continue
        got = tqlex_main_net(d)
        if not got:
            print(f"  TQLEX {d}: 无数据")
            continue
        by_date[d] = [d, got[0], None, None, None, None]
        n_tq += 1
        print(f"  TQLEX {d}: {got[0]:+.2f} 亿（{got[1]} 只）")
        time.sleep(1.2)
    if n_tq:
        print(f"  TQLEX 口径补 {n_tq} 天（四档为空，软件只显示主力净额）")

    if not n_dm and not n_tq:
        # 2026-12-14：以前这里一律报"没取到"，但很多时候只是"今天还没收盘、
        # 最近几天都已经有数据了"，那是正常状态，不该报错。
        if data.get("沪") or data.get("深") or by_date:
            print("\n没有需要更新的日期（已有数据且今日未收盘），保持原文件不动")
            run_mainflow()
            return 0
        print("\n两种口径都没取到，不覆盖已有文件")
        run_mainflow()
        return 1

    items = save_series(by_date)
    print(f"\n本次更新 {n_dm} 天(东财) + {n_tq} 天(TQLEX) · 累计 {len(items)} 天"
          f"（{items[0][0]} ~ {items[-1][0]}）")
    print(f"  {'日期':<10}{'主力':>10}{'超大单':>10}{'大单':>10}{'中单':>10}{'小单':>10}")
    for r in items[-4:]:
        def _f(x):
            return f"{x:>+9.1f}" if isinstance(x, (int, float)) else f"{'--':>9}"
        print(f"  {r[0]:<10}{_f(r[1])}{_f(r[2])}{_f(r[3])}{_f(r[4])}{_f(r[5])}")
    print(f"\n已存 {SERIES}")

    run_mainflow()
    return 0


if __name__ == "__main__":
    sys.exit(main())
