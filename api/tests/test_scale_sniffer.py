"""scale-sniffer (LAN reader on the Pi Zero) integration: POST /weight from an
automated source, heartbeat, migration of the first-version table, Discord DMs."""
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from weight_coach.config import settings
from weight_coach.db import connect, migrate
from weight_coach.routes import daily, scale, weight
from weight_coach.weights import TZ, local_today, morning_readings


class ScaleSnifferTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_path = settings.wc_db_path
        settings.wc_db_path = str(Path(self.tmp.name) / 'test.db')
        migrate()
        app = FastAPI()
        for router in [daily.router, weight.router, scale.router]:
            app.include_router(router)
        self.client = TestClient(app)

    def tearDown(self):
        settings.wc_db_path = self.old_path
        self.tmp.cleanup()

    def post(self, clock, kg, imp=719, **extra):
        body = {'date': clock[:10], 'weight_kg': kg, 'measured_at': clock,
                'impedance': imp, 'source': 'scale-sniffer', **extra}
        return self.client.post('/weight', json=body)

    def test_retry_is_idempotent_and_impedance_kept(self):
        r1 = self.post('2026-08-10T07:28:44+02:00', 76.8)
        r2 = self.post('2026-08-10T07:28:44+02:00', 76.8)
        self.assertEqual((r1.status_code, r2.status_code), (200, 200))
        self.assertFalse(r1.json()['duplicate'])
        self.assertTrue(r2.json()['duplicate'])
        with connect() as c:
            rows = c.execute('SELECT * FROM weigh_ins').fetchall()
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]['source'], 'scale-sniffer')
            self.assertEqual(json.loads(rows[0]['raw_json'])['impedance'], 719)
            blob = json.loads(c.execute('SELECT scale_json FROM daily').fetchone()[0])
            self.assertEqual(blob['read_at'], '2026-08-10T07:28:44+02:00')
        hist = self.client.get('/weight/history?days=3650').json()
        self.assertEqual(hist[0]['impedance'], 719)

    def test_just_after_midnight_is_not_morning(self):
        self.post('2026-12-07T00:18:19+01:00', 77.7)
        with connect() as c:
            self.assertEqual(morning_readings(c), {})
            self.assertEqual(c.execute('SELECT weight_kg FROM daily').fetchone()[0], 77.7)  # fallback
        self.post('2026-12-07T07:28:44+01:00', 76.8)
        self.post('2026-12-07T09:42:14+01:00', 77.2)
        with connect() as c:
            self.assertEqual(morning_readings(c)['2026-12-07']['weight_kg'], 76.8)
            self.assertEqual(c.execute('SELECT weight_kg FROM daily').fetchone()[0], 76.8)

    def test_reserved_source_rejected(self):
        self.assertEqual(self.post('2026-08-10T07:00:00+02:00', 80, source='tuya').status_code, 422)
        self.assertEqual(self.post('2026-08-10T07:00:00+02:00', 80, source='Bad Name').status_code, 422)

    def test_heartbeat_makes_scale_sync_fresh(self):
        self.assertTrue(self.client.get('/daily/summary').json()['scale_sync_stale'])
        self.assertEqual(self.client.post('/scale/heartbeat', json={}).status_code, 200)
        s = self.client.get('/daily/summary').json()
        self.assertFalse(s['scale_sync_stale'])
        self.assertEqual(s['scale_sync']['source'], 'scale-sniffer')
        self.client.post('/scale/heartbeat', json={'error': 'serial port missing'})
        s = self.client.get('/daily/summary').json()
        self.assertEqual(s['scale_sync']['error'], 'serial port missing')

    def test_first_version_table_is_imported_once(self):
        with connect() as c:
            c.executescript('''CREATE TABLE weighings (id INTEGER PRIMARY KEY, measured_at TEXT, date TEXT,
                weight_kg REAL, impedance INTEGER, source TEXT, created_at TEXT, discord_notified_at TEXT);
                INSERT INTO weighings VALUES (1,'2026-12-07T00:18:19+01:00','2026-12-07',77.7,721,'scale-sniffer','2026-12-07T09:33:00+01:00','x');
                INSERT INTO weighings VALUES (2,'2026-12-07T07:28:44+01:00','2026-12-07',76.8,719,'scale-sniffer','2026-12-07T09:33:00+01:00',NULL);
                INSERT INTO daily(date, weight_kg) VALUES ('2026-12-07', 76.8);''')
        migrate()
        migrate()
        with connect() as c:
            rows = c.execute('SELECT * FROM weigh_ins ORDER BY measured_at').fetchall()
            self.assertEqual([r['source'] for r in rows], ['scale-sniffer', 'scale-sniffer'])  # no legacy dup
            self.assertEqual(rows[0]['discord_notified_at'], 'x')
            self.assertEqual(morning_readings(c)['2026-12-07']['weight_kg'], 76.8)
        # a retry from the Zero of an imported reading is recognised as duplicate
        self.assertTrue(self.post('2026-12-07T07:28:44+01:00', 76.8).json()['duplicate'])

    def test_bot_dm_pending_and_message(self):
        from weight_coach import bot
        now = datetime.now(TZ).replace(hour=7, minute=30, second=0, microsecond=0)
        if now.date() != local_today():
            self.skipTest('clock edge')
        self.post(now.isoformat(), 76.8)
        self.client.post('/weight', json={'date': now.date().isoformat(), 'weight_kg': 76.5,
                                          'measured_at': (now + timedelta(minutes=1)).isoformat()})  # manual
        pending = bot._pending_scale_messages()
        self.assertEqual(len(pending), 1)
        self.assertIn('76.8 kg', pending[0][1])
        self.assertIn('impedance 719', pending[0][1])
        self.assertIn('morning weight', pending[0][1])
        bot._mark_scale_notified(pending[0][0])
        self.assertEqual(bot._pending_scale_messages(), [])


if __name__ == '__main__':
    unittest.main()
