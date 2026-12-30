#!/usr/bin/env python3
"""入口：抓取创业板/红利轮动指标 + 扩展模块，写入 data.js；CI 下组装 index.html 并加入暂存区。只用标准库。版本：双账户 v1"""
import json, os, sys, pathlib, subprocess, datetime as dt, urllib.request
from cna_http import csindex_years
from cna_extra import build_extra

HERE = pathlib.Path(__file__).resolve().parent
LOW, HIGH = 0.19, 0.34
SEED_DATE, SEED_POS = '2026-05-07', '红'  # 经历史回测确认的最近一次换仓
BJ = dt.timezone(dt.timedelta(hours=8))

def eastmoney_fallback(secid):
    req = urllib.request.Request(f'https://push2his.eastmoney.com/api/qt/stock/kline/get?secid={secid}&fields1=f1,f2,f3&fields2=f51,f53&klt=101&fqt=1&end=20500101&lmt=640', headers={'User-Agent': 'Mozilla/5.0', 'Referer': 'https://quote.eastmoney.com/'})
    with urllib.request.urlopen(req, timeout=20) as r:
        j = json.loads(r.read().decode('utf-8'))
    return {d: float(v) for d, v in (k.split(',') for k in j['data']['klines'])}

def tencent_cyb():
    req = urllib.request.Request('https://web.ifzq.gtimg.cn/appstock/app/kline/kline?param=sz399006,day,,,640', headers={'User-Agent': 'Mozilla/5.0', 'Referer': 'https://gu.qq.com/'})
    with urllib.request.urlopen(req, timeout=20) as r:
        j = json.loads(r.read().decode('utf-8'))
    return {r[0]: float(r[2]) for r in j['data']['sz399006']['day']}

def fetch(name, sources):
    import time
    for label, fn in sources:
        for _ in range(2):
            try:
                data = fn()
                if data:
                    print(f'{name}：{label} 成功')
                    return data
            except Exception as e:
                print(f'{name}：{label} 失败（{e}）')
                time.sleep(2)
    raise RuntimeError(f'{name} 的数据源全部失败')

def position(rows):
    pos, sd = SEED_POS, SEED_DATE
    for d, c, h in rows:
        if d <= SEED_DATE:
            continue
        x = c / h
        n = '创' if x < LOW else ('红' if x > HIGH else pos)
        if n != pos:
            pos, sd = n, d
    return sd, pos

def assemble_index_if_ci():
    """CI 下把 src_parts/part_*.txt 拼回完整 index.html 并 git add，由工作流原提交步骤一并提交部署。"""
    parts_dir = HERE / 'src_parts'
    if not parts_dir.is_dir() or not os.environ.get('GITHUB_ACTIONS'):
        return
    parts = sorted(parts_dir.glob('part_*.txt'))
    if not parts:
        return
    content = ''.join(p.read_text(encoding='utf-8') for p in parts)
    (HERE / 'index.html').write_text(content, encoding='utf-8')
    subprocess.run(['git', 'add', 'index.html'], cwd=str(HERE), check=False)
    print(f'CI 已组装 index.html（{len(parts)} 个分片，{len(content.encode("utf-8"))} 字节）并加入暂存区')

def main():
    prev_pos, prev_sd, prev = None, None, {}
    data_file = HERE / 'data.js'
    if data_file.exists():
        try:
            txt = data_file.read_text(encoding='utf-8')
            prev = json.loads(txt[len('window.DATA='):].rstrip(';'))
            prev_pos, prev_sd = prev.get('pos'), prev.get('signalDate')
        except Exception as e:
            print('读取旧 data.js 失败（忽略）：', e)

    c = fetch('创业板指', [('腾讯', tencent_cyb), ('东方财富', lambda: eastmoney_fallback('0.399006'))])
    try:
        h = fetch('红利低波', [('中证官网', lambda: csindex_years([dt.datetime.now(BJ).year, dt.datetime.now(BJ).year-1, dt.datetime.now(BJ).year-2], 'H30269')),
                               ('东方财富', lambda: eastmoney_fallback('2.H30269'))])
    except Exception as e:
        print('中证新数据失败，复用旧 data.js：', e)
        h = {r[0]: r[2] for r in prev.get('rows', [])}
        if not h:
            raise

    now = dt.datetime.now(dt.timezone(dt.timedelta(hours=8)))
    today = now.strftime('%Y-%m-%d')
    if now.hour < 16:
        c.pop(today, None); h.pop(today, None)
    rows = [[d, c[d], h[d]] for d in sorted(c.keys() & h.keys())]
    if not rows:
        raise RuntimeError('两个指数没有共同交易日')
    sd, pos = position(rows)
    is_new_signal = (prev_pos is not None and (pos != prev_pos or sd != prev_sd))

    try:
        overview, metal_cards, gsr_summary, assets, series, series_long, series10, pool_data = build_extra(rows, prev)
        print(f'扩展数据完成：概览 {len(overview)} 卡，贵金属 {len(metal_cards)} 卡，买点资产 {len(assets)} 个，池 {len((pool_data or {}).get("items") or [])} 个')
    except Exception as e:
        import traceback; traceback.print_exc()
        overview = prev.get('overview') or []
        metal_cards = prev.get('metalCards') or []
        gsr_summary = prev.get('gsr')
        assets = prev.get('assets') or []
        series = prev.get('series') or {}
        series_long = prev.get('seriesLong') or {}
        series10 = prev.get('series10') or {}
        pool_data = prev.get('pool')

    assemble_index_if_ci()

    data = {
        'updated': now.strftime('%Y-%m-%d %H:%M'), 'pos': pos, 'signalDate': sd, 'rows': rows,
        'overview': overview, 'metalCards': metal_cards, 'gsr': gsr_summary, 'assets': assets,
        'series': series, 'seriesLong': series_long, 'series10': series10, 'pool': pool_data,
    }
    payload = 'window.DATA=' + json.dumps(data, ensure_ascii=False, separators=(',', ':')) + ';'
    data_file.write_text(payload, encoding='utf-8')
    d, a, b = rows[-1]
    event = {'is_new_signal': is_new_signal, 'pos': pos, 'signalDate': sd, 'lastDate': d, 'x': round(a/b, 4), 'prevPos': prev_pos}
    (HERE / 'signal_event.json').write_text(json.dumps(event, ensure_ascii=False), encoding='utf-8')
    print(f'{d} 收盘比值 {a/b:.4f}，当前持有：{pos}，是否新信号：{is_new_signal}；data.js 大小 {len(payload)//1024}KB')

if __name__ == '__main__':
    try:
        main()
    except Exception as e:
        print(e)
        sys.exit(1)
