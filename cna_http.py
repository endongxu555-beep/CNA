#!/usr/bin/env python3
"""基础行情抓取工具函数（只用标准库）。"""
import json, time, math, statistics, datetime as dt, urllib.request
from zoneinfo import ZoneInfo

BJ = ZoneInfo('Asia/Shanghai')
NY = ZoneInfo('America/New_York')

def get(url, referer, timeout=20):
    # Connection: close 避免长连接被对端挂起后重试仍走同一条死连接
    req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0', 'Referer': referer, 'Connection': 'close'})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode('utf-8'))


def tencent():
    # 指数无除权，直接用不复权日 K 接口（在部分网络比 fqkline 更稳定），失败再退回 fqkline
    try:
        j = get('https://web.ifzq.gtimg.cn/appstock/app/kline/kline?param=sz399006,day,,,640', 'https://gu.qq.com/')
        k = j['data']['sz399006']['day']
        return {r[0]: float(r[2]) for r in k}
    except Exception:
        j = get('https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param=sz399006,day,,,640,qfq', 'https://gu.qq.com/')
        s = j['data']['sz399006']
        return {r[0]: float(r[2]) for r in s.get('day') or s['qfqday']}


def csindex_spans(code, spans, deadline_s=150, t_start=None):
    """按 3~4 年区间段拉取中证收盘（比单年 16 次请求快且更少触发限流）；受总时间预算约束，超时留待下次补齐。"""
    out = {}
    if t_start is None:
        t_start = time.time()
    for a, b in spans:
        if time.time() - t_start > deadline_s:
            print(f'csindex {code} 达到本次时间预算 {deadline_s}s，剩余段留待下次运行补齐')
            break
        ok = False
        for attempt in range(3):
            try:
                j = get(f'https://www.csindex.com.cn/csindex-home/perf/index-perf?indexCode={code}'
                        f'&startDate={a}0101&endDate={b}1231', 'https://www.csindex.com.cn/', timeout=14)
                arr = j.get('data') or []
                if not arr:
                    raise ValueError('返回空 data（可能限流）')
                for x in arr:
                    d = x['tradeDate'].replace('-', '')
                    if x.get('close') and not d.endswith('0101'):
                        out[f'{d[:4]}-{d[4:6]}-{d[6:]}'] = float(x['close'])
                ok = True
                break
            except Exception as e:
                print(f'csindex {code} {a}-{b} 第{attempt+1}次失败：{e}')
                time.sleep(1.2 * (attempt + 1))
        if not ok:
            print(f'警告：中证 {code} {a}-{b} 段本次未取到（缓存有则保留）')
        time.sleep(0.28)
    return dict(sorted(out.items()))


def csindex_years(years, code='H30269'):
    """顺序分年拉取中证指数收盘（供主轮动信号等少量年度调用），带短超时重试。"""
    spans = [(y, y) for y in years]
    out = csindex_spans(code, spans, deadline_s=60)
    if not out:
        raise RuntimeError(f'中证 {code} 年度数据抓取全部失败')
    return out


def eastmoney(secid):
    j = get(f'https://push2his.eastmoney.com/api/qt/stock/kline/get?secid={secid}'
            '&fields1=f1,f2,f3&fields2=f51,f53&klt=101&fqt=1&end=20500101&lmt=640', 'https://quote.eastmoney.com/')
    return {d: float(v) for d, v in (k.split(',') for k in j['data']['klines'])}


def tk_series(code, market='cn', count=1300):
    """返回 (名称, {date: close})。market: cn/hk/us，盘中剔除未收盘 K 线。"""
    if market == 'us':
        url = f'https://web.ifzq.gtimg.cn/appstock/app/usfqkline/get?param={code},day,,,{count},qfq'
    else:
        url = f'https://web.ifzq.gtimg.cn/appstock/app/kline/kline?param={code},day,,,{count}'
    j = get(url, 'https://gu.qq.com/', timeout=15)
    s = j['data'][code]
    k = s.get('day') or s.get('qfqday') or []
    name = (s.get('qt', {}).get(code) or [None, code])[1]
    out = {r[0]: float(r[2]) for r in k if len(r) >= 3}
    now = dt.datetime.now(BJ)
    if market == 'cn' and (now.hour, now.minute) < (16, 0):
        out.pop(now.strftime('%Y-%m-%d'), None)
    elif market == 'hk' and (now.hour, now.minute) < (16, 30):
        out.pop(now.strftime('%Y-%m-%d'), None)
    elif market == 'us':
        nynow = dt.datetime.now(NY)
        td = nynow.strftime('%Y-%m-%d')
        if (nynow.hour, nynow.minute) < (16, 20) and td in out:
            out.pop(td, None)
    return name, dict(sorted(out.items()))


def csindex_range(code, start_year, end_year):
    """顺序分年抓取中证指数收盘价。"""
    return csindex_years(range(start_year, end_year + 1), code)


def clean_intraday(out, market='cn'):
    now = dt.datetime.now(BJ)
    if market == 'cn' and (now.hour, now.minute) < (16, 0):
        out.pop(now.strftime('%Y-%m-%d'), None)
    elif market == 'hk' and (now.hour, now.minute) < (16, 30):
        out.pop(now.strftime('%Y-%m-%d'), None)
    elif market == 'us':
        nynow = dt.datetime.now(NY)
        td = nynow.strftime('%Y-%m-%d')
        if (nynow.hour, nynow.minute) < (16, 20) and td in out:
            out.pop(td, None)
    return out


def tk_daily_full(code, market='cn', min_date='2011-01-01'):
    """分最多两页拉取约 15 年日线（腾讯单次上限约 2000 条），覆盖 2011 年初起的 5 年分位窗口。"""
    end = ''
    out = {}
    for page in range(3):
        if market == 'us':
            url = f'https://web.ifzq.gtimg.cn/appstock/app/usfqkline/get?param={code},day,,{end},2000,qfq'
        else:
            url = f'https://web.ifzq.gtimg.cn/appstock/app/kline/kline?param={code},day,,{end},2000'
        j = get(url, 'https://gu.qq.com/', timeout=20)
        s = (j.get('data') or {}).get(code) or {}
        k = s.get('day') or s.get('qfqday') or []
        if not k:
            break
        batch = {r[0]: float(r[2]) for r in k if len(r) >= 3}
        clean_intraday(batch, market)
        for d, v in batch.items():
            if d >= min_date:
                out[d] = v
        earliest = min(batch)
        if earliest <= min_date:
            break
        end = (dt.date.fromisoformat(earliest) - dt.timedelta(days=1)).isoformat()
        time.sleep(0.15)
    return dict(sorted(out.items()))


def tk_week_series(code, market='cn', count=560):
    """周线约 10.7 年；当前未走完的本周 K 线剔除。"""
    if market == 'us':
        url = f'https://web.ifzq.gtimg.cn/appstock/app/usfqkline/get?param={code},week,,,{count},qfq'
    else:
        url = f'https://web.ifzq.gtimg.cn/appstock/app/kline/kline?param={code},week,,,{count}'
    j = get(url, 'https://gu.qq.com/', timeout=15)
    s = (j.get('data') or {}).get(code) or {}
    k = s.get('week') or s.get('qfqweek') or []
    rows = [(r[0], float(r[2])) for r in k if len(r) >= 3]
    loc = dt.datetime.now(NY if market == 'us' else BJ)
    monday = (loc.date() - dt.timedelta(days=loc.weekday())).isoformat()
    if loc.weekday() < 5 and rows and rows[-1][0] >= monday:
        rows = rows[:-1]
    return dict(rows)


def weekly_from_daily(dic):
    out = {}
    for d, v in sorted(dic.items()):
        iso = dt.date.fromisoformat(d).isocalendar()
        out[(iso[0], iso[1])] = (d, v)
    return {v[0]: v[1] for v in out.values()}


def ten_years_ago_iso():
    d = dt.datetime.now(BJ).date()
    try:
        return d.replace(year=d.year - 10).isoformat()
    except ValueError:
        return d.replace(year=d.year - 10, day=28).isoformat()


def sina_metal(sym):
    url = (f'https://stock2.finance.sina.com.cn/futures/api/jsonp_v2.php/var%20t=/'
           f'GlobalFuturesService.getGlobalFuturesDailyKLine?symbol={sym}')
    req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0', 'Referer': 'https://finance.sina.com.cn'})
    txt = urllib.request.urlopen(req, timeout=25).read().decode('utf-8')
    arr = json.loads(txt[txt.index('([') + 1:txt.rindex(');')])
    return {x['date']: float(x['close']) for x in arr if x.get('close')}


def quant(sorted_arr, p):
    if not sorted_arr:
        return None
    i = int(len(sorted_arr) * p)
    return sorted_arr[min(len(sorted_arr) - 1, max(0, i))]


def series_list(dic, limit=1250):
    items = list(sorted(dic.items()))[-limit:]
    return [[d, round(v, 4)] for d, v in items]
