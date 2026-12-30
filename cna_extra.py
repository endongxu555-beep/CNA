#!/usr/bin/env python3
"""概览、贵金属与便宜资产买点数据组装。"""
import math, statistics, datetime as dt
from concurrent.futures import ThreadPoolExecutor
from cna_http import get, tk_series, csindex_range, sina_metal, quant, series_list
from pool_data import build_pool, build_series10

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
        import traceback; traceback.print_exc()
        pool_data = (prev_data or {}).get('pool')

    # 中证红利低波 5 年历史（优先池内官网全量切片，缺失再单独抓官网）
    trade_cal = set(tasks.get('csi300', (None, {}))[1].keys())
    if h30269_full:
        tasks['idx_d_hl'] = ('H30269', {d: v for d, v in h30269_full.items() if (not trade_cal or d in trade_cal)})
    else:
        for aid, csi_code, etf_code in [('d_hl', 'H30269', 'sh512890')]:
            try:
                dic = csindex_range(csi_code, 2021, dt.datetime.now(BJ).year)
                if len(dic) < 500:
                    raise ValueError('中证历史返回过少')
                if trade_cal:
                    dic = {k: v for k, v in dic.items() if k in trade_cal}
                tasks['idx_' + aid] = (csi_code, dic)
            except Exception as e:
                print(f'{csi_code} 官网长历史失败，用 ETF 价格替代：{e}')

    # 估值快照（蛋卷）
    eva = {}
    try:
        j = get('https://danjuanfunds.com/djapi/index_eva/dj', 'https://danjuanfunds.com/', timeout=20)
        for it in j['data']['items']:
            eva[it['index_code']] = it
        print(f'估值接口成功：{len(eva)} 个指数')
    except Exception as e:
        print('估值接口失败（仅影响 PE/PB 分位展示）：', e)

    # 伦敦金、伦敦银 20 年现货
    metals = {}
    for sym in ('XAU', 'XAG'):
        try:
            metals[sym] = sina_metal(sym)
        except Exception as e:
            print(f'伦敦{sym}抓取失败：{e}')

    # 组装概览卡片
    overview = []
    for gkey, gtitle, items in OVERVIEW_GROUPS:
        for key, title, sub, tcode, mkt in items:
            if key not in tasks:
                continue
            name, dic = tasks[key]
            s = series_list(dic)
            if len(s) < 2:
                continue
            series['ov_' + key] = s
            last_d, last_c = s[-1]
            prev_c = s[-2][1]
            chg = (last_c / prev_c - 1) * 100
            yr = last_d[:4]
            ybase = next((c for d, c in s if d.startswith(yr)), last_c)
            ytd = (last_c / ybase - 1) * 100
            overview.append({
                'key': key, 'group': gkey, 'groupTitle': gtitle, 'name': title,
                'sub': sub or tcode, 'price': round(last_c, 2), 'date': last_d,
                'chg': round(chg, 2), 'ytd': round(ytd, 1), 'skey': 'ov_' + key,
            })

    # 组装贵金属概览 & 金银比
    metal_cards = []
    if 'XAU' in metals and 'XAG' in metals:
        common = sorted(set(metals['XAU']) & set(metals['XAG']))
        xau_s = [[d, round(metals['XAU'][d], 3)] for d in common][-1250:]
        xag_s = [[d, round(metals['XAG'][d], 3)] for d in common][-1250:]
        gsr_s = [[d, round(metals['XAU'][d] / metals['XAG'][d], 3)] for d in common][-1250:]
        series['xau'] = xau_s; series['xag'] = xag_s; series['gsr'] = gsr_s
        # 20 年周线序列用于长周期图
        def weekly(dic):
            out = {}
            for d, v in sorted(dic.items()):
                y, m, _ = d.split('-')
                wk = dt.date(int(y), int(m), 1).isocalendar()
                key = f'{wk[0]}-{wk[1]:02d}'
                out[key] = (d, v)
            return [[v[0], round(v[1], 3)] for v in out.values()]
        series_long['xau'] = weekly({d: metals['XAU'][d] for d in common})
        series_long['xag'] = weekly({d: metals['XAG'][d] for d in common})
        series_long['gsr'] = weekly({d: metals['XAU'][d] / metals['XAG'][d] for d in common})

        gsr_vals = sorted(metals['XAU'][d] / metals['XAG'][d] for d in common)
        gsr_cur = metals['XAU'][common[-1]] / metals['XAG'][common[-1]]
        gsr_prev = metals['XAU'][common[-2]] / metals['XAG'][common[-2]]
        gsr_pct20 = sum(1 for v in gsr_vals if v <= gsr_cur) / len(gsr_vals) * 100
        gsr_summary = {
            'cur': round(gsr_cur, 2), 'prev': round(gsr_prev, 2),
            'chg': round((gsr_cur / gsr_prev - 1) * 100, 2),
            'pct20y': round(gsr_pct20, 1),
            'p10': round(quant(gsr_vals, .10), 1), 'p25': round(quant(gsr_vals, .25), 1),
            'med': round(quant(gsr_vals, .50), 1), 'p75': round(quant(gsr_vals, .75), 1),
            'p90': round(quant(gsr_vals, .90), 1), 'date': common[-1],
        }
        for key, name, dic in [('xau', '伦敦金（现货黄金）', {d: metals['XAU'][d] for d in common}),
                               ('xag', '伦敦银（现货白银）', {d: metals['XAG'][d] for d in common})]:
            s = series[key]
            metal_cards.append({
                'key': key, 'name': name, 'sub': '美元/盎司 · 截至抓取时点', 'price': round(s[-1][1], 2),
                'date': s[-1][0], 'chg': round((s[-1][1] / s[-2][1] - 1) * 100, 2), 'skey': key, 'isMetal': True,
            })
        metal_cards.insert(2, {
            'key': 'gsr', 'name': '金银比（金 ÷ 银）', 'sub': f"20年分位 {round(gsr_pct20)}% · 越高代表银相对金越便宜",
            'price': round(gsr_cur, 2), 'date': common[-1], 'chg': round((gsr_cur / gsr_prev - 1) * 100, 2),
            'skey': 'gsr', 'isRatio': True,
        })
        # 国内黄金/白银场内工具卡片
        for ec, label in [('sh518880', '黄金ETF（人民币场内）'), ('sz161226', '白银LOF（人民币场内）')]:
            if 'etf_' + ec in tasks:
                _, dic = tasks['etf_' + ec]
                s = series_list(dic)
                if len(s) >= 2:
                    series['ov_' + ec] = s
                    metal_cards.append({
                        'key': ec, 'name': label, 'sub': 'ETF/LOF' if '161226' not in ec else '期货LOF · 注意场内溢价',
                        'price': round(s[-1][1], 3), 'date': s[-1][0],
                        'chg': round((s[-1][1] / s[-2][1] - 1) * 100, 2), 'skey': 'ov_' + ec,
                        'warn': '场内价格可能高于基金净值（溢价），下单前先核对基金公司最新净值。' if '161226' in ec else '',
                    })
    else:
        gsr_summary = None

    # 组装便宜资产卡片
    assets = []
    for aid, name, cat, etf_code, eva_code, vm, src in ASSET_DEFS:
        etf_t = tasks.get('etf_' + etf_code)
        idx_t = tasks.get('idx_' + aid)
        if not etf_t or not idx_t:
            print(f'资产 {name} 缺少价格序列，跳过')
            continue
        etf_dic = etf_t[1]; idx_dic = idx_t[1]
        es = series_list(etf_dic)
        cur_idx = list(sorted(idx_dic.items()))
        closes = [v for _, v in cur_idx]
        etf_now = es[-1][1]
        m = metrics(closes)
        skey = 'asset_' + aid
        series[skey] = series_list(idx_dic)
        ev = eva.get(eva_code, {})
        pe = ev.get('pe') or None
        pb = ev.get('pb') or None
        pe_pct = round(ev['pe_percentile'] * 100, 1) if ev.get('pe_percentile') is not None else None
        pb_pct = round(ev['pb_percentile'] * 100, 1) if ev.get('pb_percentile') is not None else None
        div_y = round(ev['yeild'] * 100, 2) if ev.get('yeild') else None
        # 默认综合便宜分位（越低越便宜）
        if vm == 'PB':
            parts = [(0.65, pb_pct), (0.35, m['pricePct5y'])]
        else:
            parts = [(0.50, pe_pct), (0.20, pb_pct), (0.30, m['pricePct5y'])]
        valid_w = sum(w for w, v in parts if v is not None)
        score = round(sum(w * v for w, v in parts if v is not None) / valid_w, 1) if valid_w else m['pricePct5y']
        label, tone = score_label(score)

        s5 = sorted(closes[-1250:])
        tiers = []
        for p, lb, wt in [(.30, '近5年30%分位', 30), (.15, '近5年15%分位', 40), (.05, '近5年5%分位', 30)]:
            tp = quant(s5, p)
            tiers.append({
                'label': lb, 'idxPrice': round(tp, 2), 'etfPrice': round(etf_now * tp / m['cur'], 3),
                'awayPct': round((tp / m['cur'] - 1) * 100, 1), 'hit': m['cur'] <= tp, 'wt': wt,
            })
        note = ''
        if cat == '红利':
            note = '红利资产股息率尚可，但 PE 历史分位偏高：利率下行使估值中枢抬升，别只看绝对 PE 低就追。'
        elif aid == 'a_cyb':
            note = '创业板 PE 分位很低，但轮动比值信号看的是创业板相对红利的强弱——估值便宜不等于相对趋势已反转。'
        elif aid == 'a_star':
            note = '科创50 PE 分位与 PB 分位差异大：盈利基数/成分结构影响 PE，请结合 PB 与价格分位看。'
        elif vm == 'PB':
            note = '证券/银行等强周期行业盈利波动大，PB（市净率）分位通常比 PE 分位更可靠。'
        elif cat == '港股海外' and aid in ('h_spx', 'h_ndx'):
            note = '海外指数 PE 分位统计窗口与 A 股不同，已同时参考 PB 分位与近 5 年价格分位；跨境 ETF 注意场内溢价与汇率风险。'
        elif cat == '港股海外':
            note = '跨境/港股资产受汇率与境外市场时段影响，场内 QDII ETF 注意限购导致的溢价。'

        assets.append({
            'id': aid, 'name': name, 'cat': cat, 'etfCode': etf_code[2:], 'etfName': etf_t[0],
            'etfPrice': etf_now, 'etfDate': es[-1][0], 'cur': round(m['cur'], 2), 'skey': skey,
            'pe': round(pe, 2) if pe else None, 'pePct': pe_pct, 'pb': round(pb, 2) if pb else None,
            'pbPct': pb_pct, 'div': div_y, 'vm': vm, 'score': score, 'label': label, 'tone': tone,
            'pricePct5y': m['pricePct5y'], 'ma250': round(m['ma250'], 2), 'high1y': round(m['high1y'], 2),
            'ddHigh': m['ddHigh'], 'vol': m['vol'], 'mdd5y': m['mdd5y'], 'tiers': tiers, 'note': note,
        })

    # 黄金、白银资产卡片（用现货历史与趋势/金银比逻辑）
    if 'XAU' in metals and 'XAG' in metals:
        # 黄金：按近1年高点回撤 20%/30%/40% 三档
        g_tiers = []
        xau_closes = [metals['XAU'][d] for d in common]
        mg = metrics(xau_closes)
        etf_au = tasks.get('etf_sh518880')
        etf_au_now = series_list(etf_au[1])[-1][1] if etf_au else None
        if etf_au_now:
            for dd, wt in [(20, 30), (30, 40), (40, 30)]:
                tp = mg['high1y'] * (1 - dd / 100)
                g_tiers.append({
                    'label': f'近1年高点回撤{dd}%', 'idxPrice': round(tp, 1),
                    'etfPrice': round(etf_au_now * tp / mg['cur'], 3),
                    'awayPct': round((tp / mg['cur'] - 1) * 100, 1), 'hit': mg['cur'] <= tp, 'wt': wt,
                })
            assets.append({
                'id': 'm_gold', 'name': '黄金（伦敦金）', 'cat': '贵金属', 'etfCode': '518880',
                'etfName': etf_au[0], 'etfPrice': etf_au_now, 'etfDate': series_list(etf_au[1])[-1][0],
                'cur': round(mg['cur'], 1), 'skey': 'xau', 'pe': None, 'pePct': None, 'pb': None, 'pbPct': None,
                'div': None, 'vm': None, 'score': None, 'label': '深度回撤区 · 跌破年线', 'tone': 'blue',
                'pricePct5y': mg['pricePct5y'], 'ma250': round(mg['ma250'], 1), 'high1y': round(mg['high1y'], 1),
                'ddHigh': mg['ddHigh'], 'vol': mg['vol'], 'mdd5y': mg['mdd5y'], 'tiers': g_tiers,
                'isMetal': 'gold',
                'note': '黄金无 PE 估值，买点看趋势与回撤：现价较 1 月高点已回撤超 30% 并跌破 250 日均线，但 5 年价格分位仍不低。左侧按回撤档分批，右侧可等重新站稳年线（MA250）再考虑。',
            })
        # 白银：按近5年 40%/25%/10% 分位 + 金银比参考
        xag_closes = [metals['XAG'][d] for d in common]
        ms = metrics(xag_closes)
        etf_ag = tasks.get('etf_sz161226')
        if etf_ag and gsr_summary:
            etf_ag_now = series_list(etf_ag[1])[-1][1]
            s5 = sorted(xag_closes[-1250:])
            a_tiers = []
            for p, wt in [(.40, 30), (.25, 40), (.10, 30)]:
                tp = quant(s5, p)
                a_tiers.append({
                    'label': f'近5年{int(p*100)}%分位', 'idxPrice': round(tp, 2),
                    'etfPrice': round(etf_ag_now * tp / ms['cur'], 3),
                    'awayPct': round((tp / ms['cur'] - 1) * 100, 1), 'hit': ms['cur'] <= tp, 'wt': wt,
                })
            assets.append({
                'id': 'm_silver', 'name': '白银（伦敦银）', 'cat': '贵金属', 'etfCode': '161226',
                'etfName': etf_ag[0], 'etfPrice': etf_ag_now, 'etfDate': series_list(etf_ag[1])[-1][0],
                'cur': round(ms['cur'], 2), 'skey': 'xag', 'pe': None, 'pePct': None, 'pb': None, 'pbPct': None,
                'div': None, 'vm': None, 'score': None, 'label': '金银比偏高 · 绝对分位不低', 'tone': 'mid',
                'pricePct5y': ms['pricePct5y'], 'ma250': round(ms['ma250'], 2), 'high1y': round(ms['high1y'], 2),
                'ddHigh': ms['ddHigh'], 'vol': ms['vol'], 'mdd5y': ms['mdd5y'], 'tiers': a_tiers,
                'isMetal': 'silver', 'gsr': gsr_summary,
                'note': f"金银比 {gsr_summary['cur']} 处于近 20 年 {gsr_summary['pct20y']:.0f}% 分位，说明白银相对黄金偏便宜；但白银较 1 月高点暴跌后仍处近 5 年价格 {ms['pricePct5y']:.0f}% 分位，且年化波动率远高于黄金，仓位宜轻。161226 为期货 LOF，场内常溢价，务必先核对净值。",
            })

    try:
        series10 = build_series10(tasks, metals, h30269_full, OVERVIEW_GROUPS, ASSET_DEFS)
        print(f'近10年周线序列完成：{len(series10)} 条')
    except Exception as e:
        print('近10年周线序列构建失败：', e)
        series10 = (prev_data or {}).get('series10') or {}

    return overview, metal_cards, gsr_summary, assets, series, series_long, series10, pool_data
