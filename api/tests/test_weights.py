import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from weight_coach.config import settings
from weight_coach.db import connect, migrate
from weight_coach.routes import daily, data, weight
from weight_coach.weights import TZ, local_today, morning_readings, record_weight, rolling_average
from weight_coach.providers import tuya


class WeightTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_path = settings.wc_db_path
        settings.wc_db_path = str(Path(self.tmp.name) / 'test.db')
        self.credentials = patch.multiple(settings, tuya_access_id='test', tuya_access_secret='test', tuya_device_id='test')
        self.credentials.start()
        migrate()
        app = FastAPI()
        for router in [daily.router, weight.router, data.router]:
            app.include_router(router)
        self.client = TestClient(app)

    def tearDown(self):
        settings.wc_db_path = self.old_path
        self.credentials.stop()
        self.tmp.cleanup()

    def add(self, clock, kg, key=None):
        dt = datetime.fromisoformat(clock)
        with connect() as c:
            record_weight(c, day=dt.astimezone(TZ).date().isoformat(), weight_kg=kg,
                          source='tuya', measured_at=dt, event_key=key or clock)

    def test_evening_does_not_replace_morning_and_out_of_order(self):
        self.add('2026-08-10T18:00:00+02:00', 79)
        self.add('2026-08-10T08:00:00+02:00', 81)
        self.add('2026-08-10T06:30:00+02:00', 80)
        self.add('2026-08-10T06:30:00+02:00', 80)
        with connect() as c:
            self.assertEqual(c.execute('SELECT count(*) FROM weigh_ins').fetchone()[0], 3)
            self.assertEqual(c.execute('SELECT weight_kg FROM daily').fetchone()[0], 80)
        detail = self.client.get('/daily/detail?date=2026-08-10').json()
        self.assertEqual(len(detail['weigh_ins']), 3)
        self.assertEqual(detail['morning_weight_kg'], 80)

    def test_equal_weight_at_different_times_is_preserved(self):
        self.add('2026-08-10T06:30:00+02:00', 80)
        self.add('2026-08-10T18:30:00+02:00', 80)
        with connect() as c:
            self.assertEqual(c.execute('SELECT count(*) FROM weigh_ins').fetchone()[0], 2)

    def test_local_date_and_dst(self):
        # UTC date differs from the Stockholm date (summer +2, winter +1)
        self.add('2026-08-09T23:30:00+00:00', 80)
        self.add('2026-12-01T23:30:00+00:00', 79)
        # 04:30 local in summer / winter -> morning readings on the local date
        self.add('2026-08-10T02:30:00+00:00', 80)
        self.add('2026-12-02T03:30:00+00:00', 79)
        with connect() as c:
            dates = {r[0] for r in c.execute('SELECT date FROM weigh_ins')}
            self.assertEqual(dates, {'2026-08-10', '2026-12-02'})
            readings = morning_readings(c)
            self.assertEqual(readings['2026-08-10']['measured_at'][:16], '2026-08-10T02:30')
            self.assertEqual(readings['2026-12-02']['measured_at'][:16], '2026-12-02T03:30')

    def test_evening_only_is_not_morning(self):
        self.add('2026-08-10T18:30:00+02:00', 80)
        with connect() as c:
            self.assertEqual(morning_readings(c), {})

    def test_date_only_and_legacy_migration_idempotent(self):
        with connect() as c:
            c.execute("INSERT INTO daily(date,weight_kg) VALUES ('2026-08-01',82)")
        migrate()
        migrate()
        with connect() as c:
            self.assertEqual(c.execute('SELECT count(*) FROM weigh_ins').fetchone()[0], 1)
            self.assertEqual(morning_readings(c), {})
        result = self.client.post('/weight', json={'date':'2026-08-01','weight_kg':81})
        self.assertEqual(result.status_code, 200)
        with connect() as c:
            self.assertEqual(morning_readings(c), {})

    def test_rolling_calendar_window_and_gap(self):
        for day, kg in [(1,83),(5,81),(6,80),(7,79)]:
            self.add(f'2026-08-{day:02d}T07:00:00+02:00', kg)
        with connect() as c:
            readings = morning_readings(c)
            self.assertEqual(rolling_average(readings, datetime(2026,8,7).date()), (80.75,4))
            self.assertEqual(rolling_average(readings, datetime(2026,8,8).date()), (None,3))
            self.assertEqual(rolling_average(readings, datetime(2026,8,12).date()), (None,2))

    def test_timestamp_validation(self):
        body = {'date':'2026-08-01','weight_kg':80,'measured_at':'2026-08-01T07:00:00'}
        self.assertEqual(self.client.post('/weight',json=body).status_code,422)
        body['measured_at']='2026-08-02T07:00:00+02:00'
        self.assertEqual(self.client.post('/weight',json=body).status_code,422)
        with connect() as c:
            self.assertEqual(c.execute('SELECT count(*) FROM weigh_ins').fetchone()[0],0)

    def test_empty_summary_and_real_today(self):
        result = self.client.get('/daily/summary').json()
        self.assertIsNone(result['today_weight_kg'])
        self.assertTrue(result['weight_stale'])
        yesterday = local_today()-timedelta(days=1)
        self.add(f'{yesterday}T07:00:00+01:00',80)
        result = self.client.get('/daily/summary').json()
        self.assertIsNone(result['today_weight_kg'])
        self.assertEqual(result['latest_weight_date'],str(yesterday))
        self.assertEqual(len(self.client.get('/daily/history?days=7').json()),7)

    def test_export_import_roundtrip(self):
        self.add('2026-08-10T06:30:00+02:00',80)
        self.add('2026-08-10T18:30:00+02:00',79)
        payload = self.client.get('/data/export.json').json()
        self.assertEqual(len(payload['tables']['weigh_ins']['rows']),2)
        response = self.client.post('/data/import?mode=replace',json=payload)
        self.assertEqual(response.status_code,200,response.text)
        with connect() as c:
            self.assertEqual(len(morning_readings(c)),1)
            self.assertEqual(c.execute('SELECT count(*) FROM weigh_ins').fetchone()[0],2)

    def test_tuya_preserves_same_value_distinct_events_and_repoll(self):
        dt = datetime.now(timezone.utc)
        for i, expected in [(0,1),(0,0),(1,1)]:
            stamp = int((dt-timedelta(seconds=10-i)).timestamp()*1000)
            api = unittest.mock.Mock()
            api.get.return_value={'success':True,'result':{'properties':[{'code':'weight','value':800,'time':stamp}]}}
            with patch.object(tuya,'_api',return_value=api):
                self.assertEqual(tuya.sync_recent(),expected)
        with connect() as c:
            self.assertEqual(c.execute('SELECT count(*) FROM weigh_ins').fetchone()[0],2)

    def test_tuya_failure_is_not_success(self):
        api = unittest.mock.Mock()
        api.get.return_value={'success':False,'code':28841002,'msg':'subscription expired'}
        with patch.object(tuya,'_api',return_value=api):
            with self.assertRaises(RuntimeError):
                tuya.sync_recent()
        summary = self.client.get('/daily/summary').json()
        self.assertIn('subscription expired', summary['scale_sync']['error'])
        self.assertTrue(summary['scale_sync_stale'])


if __name__ == '__main__':
    unittest.main()
