#!/usr/bin/env python3
"""Convert the coordinate-aware Apple Vision OCR JSON into review CSVs.

Input format: [{file: str, lines: [{text, x, y, confidence, ...}]}].
Dates have no year in the screenshots; supply the confirmed year explicitly.
No database is opened or modified. Incomplete rows are retained for review.
"""
import argparse
import csv
import json
import re
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path


def extract(images, year):
    observations = []
    for image in images:
        lines = image['lines']
        for weight in lines:
            match = re.fullmatch(r'Weight\s*(\d+(?:[.,]\d+)?)\s*kg', weight['text'], re.I)
            if not match:
                continue
            y = weight['y']
            dates = [v for v in lines if v['x'] < .2
                     and 0 < y - v['y'] < .035
                     and re.fullmatch(r'\d{2}/\d{2}', v['text'])]
            times = [v for v in lines if v['x'] < .2
                     and 0 < v['y'] - y < .035
                     and re.fullmatch(r'\d{2}:\d{2}', v['text'])]
            day = min(dates, key=lambda v: abs(v['y'] - y)) if dates else None
            time = min(times, key=lambda v: abs(v['y'] - y)) if times else None
            issues = []
            iso_date = ''
            if day:
                month, number = map(int, day['text'].split('/'))
                iso_date = date(year, month, number).isoformat()
            else:
                issues.append('date_not_visible_or_not_recognized')
            if not time:
                issues.append('time_not_visible_or_not_recognized')
            confidence = min(v['confidence'] for v in [weight, day, time] if v)
            if confidence < .9:
                issues.append('low_ocr_confidence')
            kg = float(match[1].replace(',', '.'))
            if not 20 < kg < 300:
                issues.append('weight_out_of_range')
            observations.append(dict(
                date=iso_date, local_time=time['text'] if time else '',
                weight_kg=kg, source_file=image['file'],
                screenshot_y=round(y, 5), ocr_confidence=confidence,
                review_flags=';'.join(issues),
            ))
    return observations


def save_csv(path, rows, fields):
    with path.open('w', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('ocr_json', type=Path)
    parser.add_argument('--year', type=int, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    images = json.loads(args.ocr_json.read_text())
    rows = extract(images, args.year)
    args.output.mkdir(parents=True, exist_ok=True)
    save_csv(args.output / 'observations.csv', rows, [
        'date', 'local_time', 'weight_kg', 'source_file', 'screenshot_y',
        'ocr_confidence', 'review_flags',
    ])
    grouped = defaultdict(list)
    for row in rows:
        if row['date'] and row['local_time']:
            grouped[(row['date'], row['local_time'], row['weight_kg'])].append(row)
    # Minute-resolution matches are candidates for duplicates, not proof that
    # two physical measurements were the same. Preserve every source above.
    readings = [dict(date=key[0], local_time=key[1], weight_kg=key[2],
                     occurrences=len(items),
                     source_files=';'.join(sorted({r['source_file'] for r in items})),
                     review_flags=';'.join(sorted({r['review_flags'] for r in items if r['review_flags']})))
                for key, items in sorted(grouped.items())]
    save_csv(args.output / 'readings-grouped.csv', readings, [
        'date', 'local_time', 'weight_kg', 'occurrences', 'source_files', 'review_flags',
    ])
    days = sorted({r['date'] for r in readings})
    missing = []
    if days:
        d, end = date.fromisoformat(days[0]), date.fromisoformat(days[-1])
        while d <= end:
            if d.isoformat() not in days:
                missing.append(d.isoformat())
            d += timedelta(days=1)
    summary = dict(screenshots=len(images), weight_observations=len(rows),
                   grouped_readings=len(readings), dates_with_readings=len(days),
                   first_date=days[0] if days else None, last_date=days[-1] if days else None,
                   incomplete_observations=sum(not r['date'] or not r['local_time'] for r in rows),
                   flagged_observations=sum(bool(r['review_flags']) for r in rows),
                   dates_not_in_screenshots=missing,
                   notes=['Year supplied explicitly; timestamps are app-displayed local times.',
                          'Grouped by date, minute and weight; all original observations retained.',
                          'OCR-derived and pending review, not a complete or verified history.',
                          'Missing dates are not evidence that no weigh-in happened.'])
    (args.output / 'summary.json').write_text(json.dumps(summary, indent=2) + '\n')
    print(json.dumps(summary, indent=2))


if __name__ == '__main__':
    main()
