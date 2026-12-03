import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from threading import Event
from roadcache import RoadCache, Unavailable
from providers.germany import validate_road

class CacheTests(unittest.TestCase):
    def setUp(self):
        self.t = 0
        self.calls = []
        self.now = datetime(2026,12,3,9,tzinfo=timezone.utc)
        def fetch(road, now):
            self.calls.append(road)
            return []
        self.cache = RoadCache(fetch, clock=lambda:self.t, wall=lambda:self.now)

    def test_cache_hit_and_expiry(self):
        self.cache.get('A7')
        self.t = 299
        self.cache.get('A7')
        self.assertEqual(self.calls,['A7'])
        self.t = 300
        self.cache.get('A7')
        self.assertEqual(self.calls,['A7','A7'])

    def test_separate_roads(self):
        self.cache.get('A7')
        self.cache.get('A1')
        self.assertEqual(self.calls,['A7','A1'])

    def test_concurrent_single_flight(self):
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(self.cache.get, ['A7']*8))
        self.assertEqual(self.calls,['A7'])
        self.assertTrue(all(x is results[0] for x in results))

    def test_failure_cooldown(self):
        def fail(road, now):
            self.calls.append(road)
            raise OSError()
        self.cache.fetch = fail
        for road in ('A7','A7','A1'):
            with self.assertRaises(Unavailable):
                self.cache.get(road)
        self.assertEqual(self.calls,['A7'])

    def test_road_validation(self):
        self.assertEqual(validate_road('a 7'),'A7')
        for bad in ('../A7','B7','A0','A1234','A7?x=y'):
            with self.assertRaises(ValueError):
                validate_road(bad)
