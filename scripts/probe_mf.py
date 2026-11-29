import urllib.request, json
UA = "Mozilla/5.0 Chrome/126"
def get(u):
    req = urllib.request.Request(u, headers={"User-Agent": UA,
          "Referer": "https://quote.eastmoney.com/"})
    return urllib.request.urlopen(req, timeout=25).read().decode("utf-8", "ignore")

total = 0.0
for name, secid in (("A股指数(沪市全部A股)", "1.000002"), ("深证A指(深市全部A股)", "0.399107")):
    u = ("https://push2his.eastmoney.com/api/qt/stock/fflow/kline/get?"
         f"secid={secid}&ut=b2884a393a59ad64002292a3e90d46a5&"
         "fields1=f1,f2,f3,f7&fields2=f51,f52,f53,f54,f55,f56,f57&klt=101&lmt=5")
    try:
        j = json.loads(get(u))
        kl = (j.get("data") or {}).get("klines") or []
        print(f"=== {name} {secid} === {len(kl)} 条")
        for line in kl:
            p = line.split(",")
            if len(p) >= 6 and p[0] == "2026-11-27":
                print("  DATE", p[0])
                print("  主力净额(元) =", p[1])
                print("  小单 =", p[2], " 中单 =", p[3], " 大单 =", p[4], " 超大单 =", p[5])
                total += float(p[1]) / 1e8
        print("  最后一条:", kl[-1][:100] if kl else "-")
    except Exception as e:
        print(f"=== {name} === FAIL {type(e).__name__} {str(e)[:120]}")

if total:
    print(f"\n两市合计 = {total:.2f} 亿")
