#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
每日更新海外指数（标普500 / 纳斯达克100 / 道琼斯）的历史估值与价格数据 -> global-data.js

数据源：
  1) getstockcheck.com/zh/index/{slug}/  页面内联 window.__SSG_CHART__（10Y 周频 PE/PB 绝对值 + refs）
  2) 东方财富 push2his kline              日线收盘价 -> 对齐到 PE 周频日期，并追加最新交易日
  3) 蛋卷基金 danjuanfunds index_eva      当日 PE/PB/分位快照 -> 当 getstockcheck 尚未更新到最新交易日时，追加当日点

任一数据源失败都不会中断，保留旧值并在输出里标注 asof / src，页面会显示数据日期与滞后提示。
"""
import datetime
import json
import os
import re
import sys
import time
import urllib.request
import urllib.parse

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_PATH = os.path.join(BASE, 'global-data.js')
HTML_PATH = os.path.join(BASE, 'index.html')

UA = ('Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 '
      '(KHTML, like Gecko) Chrome/131.0 Safari/537.36')

# slug, 显示名, 东方财富 secid, 蛋卷代码(null 表示蛋卷无此指数)
INDEXES = [
    ('SPX.GI', '标普500', '100.SPX', 'SP500'),
    ('NDX.GI', '纳斯达克100', '100.NDX', 'NDX'),
    ('DJI.GI', '道琼斯工业', '100.DJIA', None),
]

TODAY = datetime.date.today().isoformat()


def fetch(url, timeout=25):
    req = urllib.request.Request(url, headers={
        'User-Agent': UA,
        'Accept': 'text/html,application/json,*/*',
        'Accept-Language': 'zh-CN,zh;q=0.9,en;q=0.8',
        'Referer': 'https://quote.eastmoney.com/',
    })
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode('utf-8', 'replace')


def load_existing():
    try:
        s = open(DATA_PATH, encoding='utf-8').read()
        m = re.search(r'var\s+GLOBAL_DATA\s*=\s*(\{.*\})\s*;?\s*$', s, re.S)
        if m:
            return json.loads(m.group(1))
    except Exception as e:  # noqa
        print('[warn] read existing global-data.js failed:', e)
    return {}


# ---------- 1) getstockcheck ----------
def fetch_gsc(slug):
    url = 'https://www.getstockcheck.com/zh/index/%s/' % slug
    try:
        html = fetch(url)
    except Exception as e:
        print('  [gsc] fail', slug, e)
        return None
    m = re.search(r'window\.__SSG_CHART__\s*=\s*(\{[\s\S]*?\});', html)
    if not m:
        print('  [gsc] no __SSG_CHART__ for', slug)
        return None
    try:
        d = json.loads(m.group(1))
        ten = d['10Y']
        dates, pe, pb = ten['dates'], ten['pe'], ten['pb']
        refs = ten.get('refs') or {}
        if not dates or len(dates) != len(pe):
            print('  [gsc] bad series for', slug)
            return None
        cur = re.search(r'PE\s*为\s*([\d.]+)\s*[x×]', html)
        curpe = float(cur.group(1)) if cur else pe[-1]
        return {'dates': dates, 'pe': pe, 'pb': pb, 'refs': refs,
                'peNow': curpe, 'pbNow': pb[-1]}
    except Exception as e:
        print('  [gsc] parse fail', slug, e)
        return None


# ---------- 2) 东方财富日线 ----------
def fetch_em(secid):
    beg = (datetime.date.today() - datetime.timedelta(days=365 * 11)).strftime('%Y%m%d')
    end = (datetime.date.today() + datetime.timedelta(days=1)).strftime('%Y%m%d')
    url = ('https://push2his.eastmoney.com/api/qt/stock/kline/get?secid=%s'
           '&fields1=f1,f2&fields2=f51,f53&klt=101&fqt=1&beg=%s&end=%s' % (secid, beg, end))
    try:
        j = json.loads(fetch(url, timeout=20))
        kl = (j.get('data') or {}).get('klines') or []
        out = {}
        for k in kl:
            p = k.split(',')
            if len(p) >= 2:
                try:
                    out[p[0]] = float(p[1])
                except ValueError:
                    pass
        return out
    except Exception as e:
        print('  [em] fail', secid, e)
        return {}


def fetch_em_retry(secid, tries=3):
    """东方财富偶发断连，重试几次"""
    for i in range(tries):
        r = fetch_em(secid)
        if r:
            return r
        if i < tries - 1:
            time.sleep(3 * (i + 1))
    return {}


# ---------- 3) 蛋卷当日快照 ----------
def fetch_danjuan():
    out = {}
    try:
        j = json.loads(fetch('https://danjuanfunds.com/djapi/index_eva/dj', timeout=20))
        for it in (j.get('data') or {}).get('items') or []:
            code = it.get('index_code')
            if code:
                out[code] = {
                    'name': it.get('name'), 'pe': it.get('pe'), 'pb': it.get('pb'),
                    'pe_pct': it.get('pe_percentile'), 'pb_pct': it.get('pb_percentile'),
                    'ts': it.get('ts'),
                }
    except Exception as e:
        print('  [danjuan] fail', e)
    return out


def align(prices, dates):
    """每个日期取 <= 该日期的最近收盘价"""
    keys = sorted(prices)
    res, i, last = [], 0, None
    for dt in dates:
        while i < len(keys) and keys[i] <= dt:
            last = prices[keys[i]]
            i += 1
        res.append(last)
    return res


def main():
    old = load_existing()
    dj = fetch_danjuan()
    print('danjuan snapshot:', ', '.join('%s pe=%s' % (k, v.get('pe')) for k, v in dj.items()
                                         if k in ('SP500', 'NDX', 'DJI')) or 'none')

    out = {}
    for slug, name, secid, djcode in INDEXES:
        print('==', slug, name)
        prev = old.get(slug) or {}
        g = fetch_gsc(slug)

        prices = fetch_em_retry(secid)
        last_trade = max(prices) if prices else None
        if last_trade:
            print('  eastmoney last close:', last_trade, prices[last_trade])
        else:
            print('  eastmoney: empty, 沿用旧价格')

        if g:
            dates, pe_s, pb_s = g['dates'], g['pe'], g['pb']
            refs = g['refs'] or prev.get('refs') or {}
            src = 'getstockcheck'
        elif prev.get('dates'):
            dates = prev.get('dates') or []
            pe_s = prev.get('peSeries') or []
            pb_s = prev.get('pbSeries') or []
            refs = prev.get('refs') or {}
            src = 'stale'
            print('  getstockcheck 不可用，沿用旧序列')
        else:
            print('  no data for', slug, 'skip')
            continue

        # 追加最新交易日点：用蛋卷当日 PE/PB（更及时）；没有则沿用最后一个值
        snap = dj.get(djcode) if djcode else None
        if last_trade and dates and last_trade > dates[-1]:
            npe = n_pb = None
            if snap and (snap.get('pe') or 0) > 0:
                npe = round(float(snap['pe']), 2)
                n_pb = round(float(snap['pb']), 2) if snap.get('pb') else None
                how = 'danjuan'
            else:
                npe = pe_s[-1]
                n_pb = pb_s[-1]
                how = 'repeat-last'
            dates = dates + [last_trade]
            pe_s = pe_s + [npe]
            pb_s = pb_s + [n_pb if n_pb is not None else pb_s[-1]]
            print('  append point', last_trade, 'pe=', npe, '(%s)' % how)
            src = src + '+append' if src != 'stale' else 'stale+append'

        # 价格序列：按最终 dates 对齐（含追加点），失败则用旧价格序列补齐
        price_series = align(prices, dates) if prices else []
        if not prices or all(p is None for p in price_series):
            oldp = prev.get('priceSeries') or []
            price_series = list(oldp[:len(dates)]) + [None] * max(0, len(dates) - len(oldp))
            print('  price: 沿用旧价格序列')
        else:
            # 极少数日期在最早价格之前 -> 用首个有效值回填
            firstv = next((p for p in price_series if p is not None), None)
            price_series = [p if p is not None else firstv for p in price_series]

        cand = {
            'name': name,
            'pe': pe_s[-1] if pe_s else None,
            'pb': pb_s[-1] if pb_s else None,
            'refs': refs,
            'dates': dates,
            'peSeries': pe_s,
            'pbSeries': pb_s,
            'priceSeries': price_series,
            'asof': dates[-1] if dates else None,
            'src': src,
        }
        # 不允许用更旧的数据覆盖已有数据（数据源偶发抽风/断连时保住已有成果）
        prev_asof = prev.get('asof') or (prev.get('dates') or [None])[-1] or ''
        if prev_asof and (cand['asof'] or '') < prev_asof:
            keep = dict(prev)
            keep['name'] = name
            keep['src'] = 'kept-' + prev.get('src', 'prev')
            out[slug] = keep
            print('  keep previous: cand asof %s < prev %s，保留旧数据' % (cand['asof'], prev_asof))
            continue

        out[slug] = cand
        print('  -> asof %s  pe %s  pb %s  points %d  src %s' %
              (out[slug]['asof'], out[slug]['pe'], out[slug]['pb'], len(dates), src))

    if not out:
        print('[error] no index updated, abort without writing')
        return 1

    fresh = [k for k, v in out.items()
             if v.get('src') != 'stale' and not str(v.get('src', '')).startswith('kept-')]
    if not fresh:
        print('[skip] 所有数据源都不可用，保留原文件不写入')
        return 0
    print('fresh sources:', ', '.join('%s(%s)' % (k, out[k]['src']) for k in fresh))

    for slug, rec in out.items():
        rec['updatedAt'] = datetime.datetime.now().isoformat(timespec='seconds')

    js = '/* 由 scripts/update_global_data.py 每日自动生成，勿手改 */\n'
    js += 'var GLOBAL_DATA=' + json.dumps(out, ensure_ascii=False, separators=(',', ':')) + ';\n'
    with open(DATA_PATH, 'w', encoding='utf-8') as f:
        f.write(js)
    print('written global-data.js', len(js), 'bytes')

    # 给 index.html 里的脚本引用加日期版本号，强制浏览器取新文件
    try:
        h = open(HTML_PATH, encoding='utf-8').read()
        h2 = re.sub(r'global-data\.js(\?v=\d+)?', 'global-data.js?v=' + TODAY.replace('-', ''), h)
        if h2 != h:
            open(HTML_PATH, 'w', encoding='utf-8').write(h2)
            print('bumped global-data.js version in index.html ->', TODAY)
    except Exception as e:
        print('[warn] bump version in index.html failed:', e)

    return 0


if __name__ == '__main__':
    sys.exit(main())
