#!/usr/bin/env python3
"""12 指数轮动观察池与近10年周线序列抓取（带缓存与总时间预算）。"""
import time, datetime as dt
from concurrent.futures import ThreadPoolExecutor
from cna_http import csindex_spans, tk_daily_full, tk_week_series, weekly_from_daily, ten_years_ago_iso, BJ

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



def build_series10(tasks, metals, pool_full_h30269, overview_groups, asset_defs):
    """全部卡片/弹窗可用的近10年周线序列（键与 series 对齐）。"""
    s10 = {}
    ten_min = ten_years_ago_iso()
    w_tasks = {}
    for _, _, items in overview_groups:
        for key, _, _, tcode, mkt in items:
            w_tasks['ov_' + key] = (tcode, mkt)
    for d in asset_defs:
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
