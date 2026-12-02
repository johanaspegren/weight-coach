#!/usr/bin/env python3
"""Plot OCR-recovered weights without modifying databases.
Requires matplotlib and numpy. Run from the repository root.
"""
import csv
import json
import statistics as st
from collections import defaultdict
from datetime import datetime, date, timedelta
from pathlib import Path

import matplotlib
matplotlib.use('Agg')
import matplotlib.dates as mdates
import matplotlib.pyplot as plt
import numpy as np

SOURCE = Path('downloaded_data/smartlife-recovery/readings-grouped.csv')
OUT = Path('downloaded_data/analysis')
OUT.mkdir(parents=True, exist_ok=True)
rows = []
for r in csv.DictReader(SOURCE.open()):
    if r['review_flags']:
        continue
    dt = datetime.fromisoformat(r['date'] + 'T' + r['local_time'])
    rows.append((dt, float(r['weight_kg'])))
rows.sort()
by_day = defaultdict(list)
for dt, w in rows:
    by_day[dt.date()].append((dt, w))
# One earliest pre-noon reading per day; do not substitute evening readings.
morning = {d: next((w for t, w in items if t.hour < 12), None) for d, items in by_day.items()}
morning = {d: w for d, w in morning.items() if w is not None}
# A daily median gives every observed day equal weight for all-day summaries.
daily = {d: st.median(w for _, w in items) for d, items in by_day.items()}
start, end = min(daily), max(daily)
calendar = [start + timedelta(days=i) for i in range((end-start).days+1)]
trend = []
for d in calendar:
    values = [w for day, w in morning.items() if d-timedelta(days=6) <= day <= d]
    # No interpolated values across travel gaps, and require sufficient observations.
    trend.append(st.mean(values) if d in morning and len(values) >= 3 else float('nan'))


def slope(values):
    ds = sorted(values)
    if len(ds) < 2:
        return None
    return float(np.polyfit([(d-ds[0]).days for d in ds], [values[d] for d in ds], 1)[0]*7)


def period(lo, hi):
    vals = {d: w for d, w in morning.items() if lo <= d.isoformat() <= hi}
    return {'morning_days': len(vals), 'mean_kg': st.mean(vals.values()) if vals else None,
            'slope_kg_week': slope(vals)}

pairs = []
for d, items in sorted(by_day.items()):
    am = [(t,w) for t,w in items if t.hour < 12]
    pm = [(t,w) for t,w in items if t.hour >= 15]
    if am and pm:
        pairs.append((d, am[0][1], pm[-1][1]))
months = []
for month in sorted({d.strftime('%Y-%m') for d in daily}):
    a = [w for d,w in morning.items() if d.strftime('%Y-%m') == month]
    b = [w for d,w in daily.items() if d.strftime('%Y-%m') == month]
    months.append({'month': month, 'morning_days': len(a), 'morning_mean_kg': st.mean(a) if a else None,
                   'all_day_median_mean_kg': st.mean(b), 'observed_days': len(b)})
summary = {
    'source': str(SOURCE), 'distinct_readings':len(rows), 'observed_days':len(daily),
    'morning_days':len(morning), 'first_record': [rows[0][0].isoformat(),rows[0][1]],
    'last_record':[rows[-1][0].isoformat(),rows[-1][1]], 'months':months,
    'periods': {name: period(lo,hi) for name,lo,hi in [
        ('August','2026-08-01','2026-08-31'),('September','2026-09-01','2026-09-30'),
        ('October','2026-10-01','2026-10-31'),('November','2026-11-01','2026-11-30'),
        ('Aug4_to_Dec2','2026-08-04','2026-12-02'),
        ('first_7_calendar_days','2026-07-27','2026-08-02'),
        ('Aug4_to_Aug10','2026-08-04','2026-08-10'),
        ('last_7_calendar_days','2026-11-26','2026-12-02')]},
    'paired_am_pm': {'days':len(pairs),'mean_evening_minus_morning_kg':st.mean(pm-am for _,am,pm in pairs),
                     'median_evening_minus_morning_kg':st.median(pm-am for _,am,pm in pairs),
                     'evening_lighter_days':sum(pm < am for _,am,pm in pairs)},
    'caveats':['OCR-derived; year 2026 supplied based on context.',
               'Morning = earliest reading before noon; evening = latest at or after 15:00.',
               'Seven-calendar-day trend requires >=3 morning observations; gaps not interpolated.',
               'July and December are partial months. No causal attribution or body-fat inference.'],
}
(OUT/'weight-summary.json').write_text(json.dumps(summary,indent=2)+'\n')
with (OUT/'daily-weight.csv').open('w',newline='') as f:
    writer=csv.writer(f);writer.writerow(['date','morning_kg','daily_median_kg','reading_count'])
    for d in sorted(daily):writer.writerow([d,morning.get(d,''),daily[d],len(by_day[d])])

plt.rcParams.update({'font.size':11,'axes.spines.top':False,'axes.spines.right':False,
                     'axes.grid':True,'grid.alpha':.18,'figure.facecolor':'#f8fafc','axes.facecolor':'#f8fafc'})
fig, axes = plt.subplots(3,1,figsize=(12,12),layout='constrained',gridspec_kw={'height_ratios':[2,1,1]})
ax=axes[0]
ax.scatter([t for t,w in rows],[w for t,w in rows],s=22,color='#94a3b8',alpha=.6,label='All recovered readings')
ax.scatter(list(morning),list(morning.values()),s=25,color='#2563eb',alpha=.8,label='First morning reading')
ax.plot(calendar,trend,color='#0f766e',linewidth=2.8,label='7-day morning average (≥3 days)')
# Shade substantial intervals without recovered readings, without assuming cause.
last=None
for d in sorted(daily):
    if last is not None and (d-last).days >= 4:
        ax.axvspan(last+timedelta(days=.5),d-timedelta(days=.5),color='#f59e0b',alpha=.12)
    last=d
ax.set(title='Recovered weight history · July–December 2026',ylabel='Weight (kg)',ylim=(75.5,84.7))
ax.legend(loc='upper right',fontsize=9)
ax.xaxis.set_major_locator(mdates.MonthLocator());ax.xaxis.set_major_formatter(mdates.DateFormatter('%b'))
ax.text(.01,.02,'Shading: gaps ≥3 full days. No interpolation. OCR-derived data.',transform=ax.transAxes,fontsize=9,color='#475569')

ax=axes[1]
ax.plot([d for d,_,_ in pairs],[pm-am for _,am,pm in pairs], 'o', color='#9333ea',markersize=4)
ax.axhline(0,color='#64748b',linewidth=1)
ax.axhline(summary['paired_am_pm']['median_evening_minus_morning_kg'],color='#9333ea',linestyle='--',label='Median difference')
ax.set(title='On days with both readings: evening minus morning',ylabel='Difference (kg)')
ax.xaxis.set_major_locator(mdates.MonthLocator());ax.xaxis.set_major_formatter(mdates.DateFormatter('%b'));ax.legend(fontsize=9)

ax=axes[2]
labels=[m['month'][5:] for m in months]
means=[m['morning_mean_kg'] or float('nan') for m in months]
ax.bar(range(len(months)),means,color=['#94a3b8' if m['month'] in ['2026-07','2026-12'] else '#2563eb' for m in months],width=.6)
ax.set_xticks(range(len(months)),['Jul*','Aug','Sep','Oct','Nov','Dec*'])
ax.set(ylim=(75,84),ylabel='Morning mean (kg)',title='Monthly morning averages · one reading per day')
for i,m in enumerate(months):
    ax.text(i,means[i]+.1,f"{means[i]:.2f}\nn={m['morning_days']}",ha='center',fontsize=9)
ax.text(.99,.02,'* Partial month; n = observed mornings',ha='right',transform=ax.transAxes,fontsize=9)
fig.savefig(OUT/'weight-analysis.png',dpi=170)
fig.savefig(OUT/'weight-analysis.svg')
plt.close(fig)
html='''<!doctype html><meta charset="utf-8"><title>Recovered weight analysis</title>
<style>body{max-width:1200px;margin:2rem auto;font:16px system-ui;padding:1rem}img{width:100%}</style>
<h1>Recovered weight history</h1><p>OCR-derived Smart Life measurements. Morning comparisons use the first pre-noon reading per day. Missing days are not interpolated. Databases unchanged.</p>
<img src="weight-analysis.svg" alt="Weight trend, paired morning/evening differences and monthly averages">
<p><a href="weight-summary.json">Statistics and caveats</a> · <a href="daily-weight.csv">Daily CSV</a></p>'''
(OUT/'index.html').write_text(html)
print(json.dumps(summary,indent=2))
