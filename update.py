#!/usr/bin/env python3
"""抓取轮动指标 + 全球大盘/贵金属/各类ETF行情与估值，写入 data.js。只用标准库。"""
import json, os, sys, time, math, pathlib, statistics, webbrowser, datetime as dt, urllib.request
from concurrent.futures import ThreadPoolExecutor
from zoneinfo import ZoneInfo

HERE = pathlib.Path(__file__).resolve().parent
PAGE = HERE / 'index.html'
LOW, HIGH = 0.19, 0.34
SEED_DATE, SEED_POS = '2026-05-07', '红'  # 经历史回测确认的最近一次换仓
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

def csindex():
    y = dt.datetime.now(BJ).year
    return csindex_years([y, y - 1, y - 2])

def eastmoney(secid):
    j = get(f'https://push2his.eastmoney.com/api/qt/stock/kline/get?secid={secid}'
            '&fields1=f1,f2,f3&fields2=f51,f53&klt=101&fqt=1&end=20500101&lmt=640', 'https://quote.eastmoney.com/')
    return {d: float(v) for d, v in (k.split(',') for k in j['data']['klines'])}

def fetch(name, sources):
    for label, fn in sources:
        for _ in range(2):
            try:
                data = fn()
                if not data:
                    raise ValueError('返回空数据')
                print(f'{name}：{label} 成功')
                return data
            except Exception as e:
                print(f'{name}：{label} 失败（{e}）')
                time.sleep(2)
    raise RuntimeError(f'{name} 的数据源全部失败')

def position(rows):
    """从最近一次已确认的换仓日起推当前持仓与信号日。"""
    pos, sd = SEED_POS, SEED_DATE
    for d, c, h in rows:
        if d <= SEED_DATE:
            continue
        x = c / h
        n = '创' if x < LOW else ('红' if x > HIGH else pos)
        if n != pos:
            pos, sd = n, d
    return sd, pos, sd == rows[-1][0]

# ---------------- 以下用于全球大盘、贵金属和便宜资产买点 ----------------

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

# 近10年回测/轮动观察池 12 个指数：
# (pid, 名称, 对应便宜资产aid, ETF代码, 腾讯代码, 中证代码, 展示分组, 是否属于医药消费链)
POOL_DEFS = [
    ('csi300', '沪深300', 'a_300', '510300', 'sh000300', '000300', '宽基', False),
    ('csi500', '中证500', 'a_500', '510500', 'sh000905', '000905', '宽基', False),
    ('csi1000', '中证1000', 'a_1000', '512100', 'sh000852', '000852', '宽基', False),
    ('sz50', '上证50', 'a_sz50', '510050', 'sh000016', '000016', '宽基', False),
    ('cyb', '创业板指', 'a_cyb', '159915', 'sz399006', None, '宽基', False),
    ('zzhl', '中证红利', 'd_zz', '515080', 'sh000922', '000922', '红利金融', False),
    ('broker', '证券公司', 'i_broker', '512880', 'sz399975', '399975', '行业', False),
    ('bank', '中证银行', 'i_bank', '512800', 'sz399986', '399986', '红利金融', False),
    ('med', '中证医疗', 'i_med', '512170', 'sz399989', '399989', '医药消费链', True),
    ('pharma', '全指医药', 'i_pharma', '159938', 'sh000991', '000991', '医药消费链', True),
    ('cons', '中证消费', 'i_cons', '159928', 'sh000932', '000932', '医药消费链', True),
    ('hlv', '红利低波', 'd_hl', '512890', None, 'H30269', '红利金融', False),
]

HIST_MIN_DATE = '2011-01-01'

def build_pool(prev_data, h30269_full=None):
    """12 指数日线池 + 红利低波全收益/沪深300全收益基准，带旧 data.js 缓存增量合并。"""
    prev_pool = (prev_data or {}).get('pool') or {}
    prev_hist = prev_pool.get('hist') or {}

    prev_dates = prev_pool.get('dates') or []
    cached = {}
    for key in [p[0] for p in POOL_DEFS] + ['hlvTr', 'csiTr']:
        arr = prev_hist.get(key) or []
        cached[key] = {d: float(v) for d, v in zip(prev_dates, arr) if v is not None} if len(arr) == len(prev_dates) and prev_dates else {}

    cur_year = dt.datetime.now(BJ).year
    cal_ref = None
    tk_results = {}
    tk_codes = {pid: tkc for pid, _, _, _, tkc, *_ in POOL_DEFS if tkc}
    with ThreadPoolExecutor(max_workers=4) as ex:
        futs = {pid: ex.submit(tk_daily_full, tkc, 'cn', HIST_MIN_DATE) for pid, tkc in tk_codes.items()}
        for pid, f in futs.items():
            try:
                tk_results[pid] = f.result()
            except Exception as e:
                print(f'池内腾讯日线 {pid} 抓取失败：{e}')
                tk_results[pid] = {}

    # 沪深300 交易日历（真实开市日，剔除合成 1 月 1 日）
    cal_csi = sorted(d for d in tk_results.get('csi300', {}).keys() if d >= HIST_MIN_DATE)
    if not cal_csi:
        raise RuntimeError('沪深300 交易日历为空，无法构建池矩阵')
    cal_ref = cal_csi

    t_pool0 = time.time()
    def fetch_cs_cached(code, cache_key, also_have=None, always_recent=False):
        old = dict(cached.get(cache_key) or {})
        have = dict(also_have or {})
        have.update(old)
        # 4 年一段检查完整性（完整 4 年约 970 个交易日）；官网独有序列每次再补当年段收盘
        all_spans = [(2011, 2014), (2015, 2018), (2019, 2022), (2023, cur_year)]
        need_spans = []
        for a, b in all_spans:
            cnt = sum(1 for d in have if a <= int(d[:4]) <= b)
            threshold = 190 * (b - a + 1)
            if cnt < threshold or (always_recent and b == cur_year and a <= cur_year):
                # 当年段只需补最近年份区间，避免每次重拉 4 年
                need_spans.append((a, b) if not (always_recent and b == cur_year and cnt >= threshold) else (cur_year, cur_year))
        fresh = {}
        if need_spans:
            print(f'池内中证 {code} ({cache_key}) 需补区间：{need_spans}（已用时 {time.time()-t_pool0:.1f}s）')
            try:
                fresh = csindex_spans(code, need_spans, deadline_s=110, t_start=t_pool0)
            except Exception as e:
                print(f'中证 {code} 补抓异常：{e}')
        merged = dict(old)
        merged.update(also_have or {})
        merged.update(fresh)
        return merged

    merged_map = {}
    for pid, name, aid, etf_code, tkc, csc, grp, is_h in POOL_DEFS:
        dic = dict(tk_results.get(pid) or {})
        if pid == 'hlv' and h30269_full:
            dic.update(h30269_full)
        if csc:
            csdic = fetch_cs_cached(csc, pid, also_have=dic, always_recent=(pid == 'hlv'))
            dic = csdic
        # 再叠加一次缓存（防止本次腾讯个别页失败导致历史丢失）
        for d, v in (cached.get(pid) or {}).items():
            dic.setdefault(d, v)
        merged_map[pid] = dic

    hlv_tr = fetch_cs_cached('H20269', 'hlvTr', always_recent=True)
    csi_tr = fetch_cs_cached('H00300', 'csiTr', always_recent=True)
    if not hlv_tr or not csi_tr:
        print('警告：全收益基准序列偏少，页面将退化为仅用价格指数对照')

    # 对齐到沪深300日历并前值填充（剔除尚未有数据的起始段）
    keys = [p[0] for p in POOL_DEFS]
    first_ok = {}
    for pid in keys:
        ds = sorted(d for d in merged_map[pid] if d in set(cal_ref))
        first_ok[pid] = ds[0] if ds else '2099-01-01'
    start_cal = max([d for d in cal_ref if d >= HIST_MIN_DATE][:1] or ['2099-01-01'])
    # 只要求 2012 年以后全部齐备，或按全部序列首个非空日期最大值
    valid_start = max([v for v in first_ok.values() if v < '2099-01-01'] or ['2099-01-01'])
    cal = [d for d in cal_ref if d >= valid_start]

    def align(dic):
        out = []; last = None
        for d in cal:
            if d in dic:
                last = dic[d]
            out.append(last)
        return out

    aligned = {pid: align(merged_map[pid]) for pid in keys}
    # 去掉开头仍无值的日期
    lead = 0
    while lead < len(cal) and any(aligned[pid][lead] is None for pid in keys):
        lead += 1
    cal = cal[lead:]

    hist = {}
    items = []
    for pid, name, aid, etf_code, tkc, csc, grp, is_h in POOL_DEFS:
        arr = aligned[pid][lead:]
        hist[pid] = [round(v, 2) for v in arr]
        items.append({'id': pid, 'name': name, 'aid': aid, 'etfCode': etf_code,
                      'group': grp, 'health': bool(is_h)})
    hist['hlvTr'] = [round(v, 2) if v is not None else None for v in align(hlv_tr)[lead:]]
    hist['csiTr'] = [round(v, 2) if v is not None else None for v in align(csi_tr)[lead:]]
    print(f'轮动池矩阵完成：{len(cal)} 个交易日（{cal[0]} ~ {cal[-1]}），共 {len(items)} 个指数')
    return {'dates': cal, 'items': items, 'hlvTr': hist['hlvTr'], 'csiTr': hist['csiTr'], 'hist': hist}

def build_series10(tasks, metals, pool_full_h30269):
    """全部卡片/弹窗可用的近10年周线序列（键与 series 对齐）。"""
    s10 = {}
    ten_min = ten_years_ago_iso()
    w_tasks = {}
    for _, _, items in OVERVIEW_GROUPS:
        for key, _, _, tcode, mkt in items:
            w_tasks['ov_' + key] = (tcode, mkt)
    for d in ASSET_DEFS:
        if d[6][0] == 'tk':
            w_tasks['asset_' + d[0]] = (d[6][1], d[6][2])
    # 池内 12 个指数若有现货周线也补上（前端弹窗优先用池内日线，周线做兜底）
    with ThreadPoolExecutor(max_workers=8) as ex:
        futs = {k: ex.submit(tk_week_series, c, m, 560) for k, (c, m) in w_tasks.items()}
        for k, f in futs.items():
            try:
                dic = {d: v for d, v in f.result().items() if d >= ten_min}
                if len(dic) > 50:
                    s10[k] = [[d, round(v, 2 if v >= 50 else 3)] for d, v in sorted(dic.items())]
            except Exception as e:
                print(f'10年周线 {k} 抓取失败（忽略）：{e}')
    if pool_full_h30269:
        w = weekly_from_daily({d: v for d, v in pool_full_h30269.items() if d >= ten_min})
        if w:
            s10['asset_d_hl'] = [[d, round(v, 4)] for d, v in sorted(w.items())]
    for sym, key in [('XAU', 'xau'), ('XAG', 'xag')]:
        if sym in metals:
            w = weekly_from_daily({d: metals[sym][d] for d in metals[sym] if d >= ten_min})
            if w:
                s10[key] = [[d, round(v, 4)] for d, v in sorted(w.items())]
    return s10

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

def metrics(closes):
    """closes 为时间升序收盘价列表。计算近5年分位、MA250、波动率与最大回撤。"""
    last5 = closes[-1250:]
    cur = closes[-1]
    pct5 = sum(1 for v in last5 if v <= cur) / len(last5) * 100
    ma250 = sum(closes[-250:]) / min(250, len(closes))
    h1 = max(closes[-250:])
    rets = [closes[i] / closes[i - 1] - 1 for i in range(max(1, len(closes) - 251), len(closes))]
    vol = statistics.pstdev(rets) * math.sqrt(252) * 100 if len(rets) > 5 else None
    pk = last5[0]; mdd = 0.0
    for v in last5:
        pk = max(pk, v); mdd = min(mdd, v / pk - 1)
    return {
        'cur': cur, 'pricePct5y': round(pct5, 1), 'ma250': round(ma250, 4),
        'high1y': h1, 'ddHigh': round((cur / h1 - 1) * 100, 1),
        'vol': round(vol, 1) if vol else None, 'mdd5y': round(mdd * 100, 1),
    }

def series_list(dic, limit=1250):
    items = list(sorted(dic.items()))[-limit:]
    return [[d, round(v, 4)] for d, v in items]

# 概览「全球大盘」卡片配置：(key, 名称, 副标题, 腾讯代码, 市场)
OVERVIEW_GROUPS = [
    ('cn', 'A股大盘', [
        ('sh_index', '上证指数', '000001', 'sh000001', 'cn'),
        ('csi300', '沪深300', '000300', 'sh000300', 'cn'),
        ('cyb', '创业板指', '399006', 'sz399006', 'cn'),
        ('star50', '科创50', '000688', 'sh000688', 'cn'),
    ]),
    ('hk', '港股大盘', [
        ('hsi', '恒生指数', 'HSI', 'hkHSI', 'hk'),
        ('hstech', '恒生科技', 'HSTECH', 'hkHSTECH', 'hk'),
    ]),
    ('us', '美股大盘', [
        ('spx', '标普500', 'S&P 500', 'usINX', 'us'),
        ('ndx', '纳斯达克100', 'Nasdaq 100', 'usNDX', 'us'),
        ('dji', '道琼斯指数', 'Dow Jones', 'usDJI', 'us'),
    ]),
    ('other', '亚太与欧洲（场内ETF）', [
        ('nikkei_etf', '日经225ETF', '跟踪日经225 · 场内人民币', 'sh513880', 'cn'),
        ('dax_etf', '德国ETF', '跟踪德国DAX · 场内人民币', 'sh513030', 'cn'),
    ]),
]

# 便宜资产池：(id, 名称, 分类, ETF代码, danjuan估值代码, 估值主指标, 价格序列来源)
ASSET_DEFS = [
    ('a_300', '沪深300', '宽基', 'sh510300', 'SH000300', 'PE', ('tk', 'sh000300', 'cn')),
    ('a_500', '中证500', '宽基', 'sh510500', 'SH000905', 'PE', ('tk', 'sh000905', 'cn')),
    ('a_1000', '中证1000', '宽基', 'sh512100', 'SH000852', 'PE', ('tk', 'sh000852', 'cn')),
    ('a_cyb', '创业板指', '宽基', 'sz159915', 'SZ399006', 'PE', ('tk', 'sz399006', 'cn')),
    ('a_star', '科创50', '宽基', 'sh588000', 'SH000688', 'PE', ('tk', 'sh000688', 'cn')),
    ('a_sz50', '上证50', '宽基', 'sh510050', 'SH000016', 'PE', ('tk', 'sh000016', 'cn')),
    ('d_hl', '红利低波', '红利', 'sh512890', 'CSIH30269', 'PE', ('cs', 'H30269', 'sh512890')),
    ('d_zz', '中证红利', '红利', 'sh515080', 'SH000922', 'PE', ('tk', 'sh000922', 'cn')),
    ('h_hsi', '恒生指数', '港股海外', 'sz159920', 'HKHSI', 'PE', ('tk', 'hkHSI', 'hk')),
    ('h_hstech', '恒生科技', '港股海外', 'sh513130', 'HKHSTECH', 'PE', ('tk', 'hkHSTECH', 'hk')),
    ('h_zg', '中概互联50', '港股海外', 'sh513050', 'CSIH30533', 'PE', ('tk', 'sh513050', 'cn')),
    ('h_spx', '标普500', '港股海外', 'sh513500', 'SP500', 'PE', ('tk', 'usINX', 'us')),
    ('h_ndx', '纳斯达克100', '港股海外', 'sh513100', 'NDX', 'PE', ('tk', 'usNDX', 'us')),
    ('h_dax', '德国DAX（ETF）', '港股海外', 'sh513030', 'GDAXI', 'PE', ('tk', 'sh513030', 'cn')),
    ('i_broker', '证券公司', '行业', 'sh512880', 'SZ399975', 'PB', ('tk', 'sz399975', 'cn')),
    ('i_med', '中证医疗', '行业', 'sh512170', 'SZ399989', 'PE', ('tk', 'sz399989', 'cn')),
    ('i_pharma', '全指医药', '行业', 'sz159938', 'SH000991', 'PE', ('tk', 'sh000991', 'cn')),
    ('i_cons', '中证消费（主要消费）', '行业', 'sz159928', 'SH000932', 'PE', ('tk', 'sh000932', 'cn')),
    ('i_bank', '中证银行', '行业', 'sh512800', 'SZ399986', 'PB', ('tk', 'sz399986', 'cn')),
]

def score_label(score):
    if score is None:
        return '估值分位暂缺', 'mid'
    if score < 20:
        return '便宜区', 'good'
    if score < 35:
        return '偏低 · 逢跌关注', 'blue'
    if score < 60:
        return '中性 · 持有/定投', 'mid'
    return '偏高 · 不追新高', 'hot'

def build_extra(rows, prev_data=None):
    series, series_long = {}, {}
    tasks = {}
    # 收集所有需要的腾讯序列统一并发抓取
    codes = {}
    for _, _, items in OVERVIEW_GROUPS:
        for key, _, _, tcode, mkt in items:
            codes[key] = (tcode, mkt)
    etf_codes = {d[3] for d in ASSET_DEFS} | {'sh518880', 'sz161226'}
    for ec in etf_codes:
        codes['etf_' + ec] = (ec, 'cn')
    for d in ASSET_DEFS:
        src = d[6]
        if src[0] == 'tk':
            codes['idx_' + d[0]] = (src[1], src[2])

    with ThreadPoolExecutor(max_workers=8) as ex:
        futs = {k: ex.submit(tk_series, c, m, 1300) for k, (c, m) in codes.items()}
        for k, f in futs.items():
            try:
                name, dic = f.result()
                tasks[k] = (name, dic)
            except Exception as e:
                print(f'序列 {k} 抓取失败（跳过对应卡片）：{e}')

    # 轮动观察池 12 指数长历史（带缓存增量），并复用其中的红利低波日线供卡片/10年图使用
    pool_data = None
    h30269_full = {}
    try:
        pool_data = build_pool(prev_data)
        ph_arr = (pool_data.get('hist') or {}).get('hlv') or []
        h30269_full = {d: v for d, v in zip(pool_data.get('dates') or [], ph_arr) if v is not None}
    except Exception as e:
        import except_placeholder
        import traceback; traceback.print_exc()
        pool_data = (prev_data or {}).get('pool')