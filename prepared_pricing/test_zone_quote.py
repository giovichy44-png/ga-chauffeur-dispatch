import io
import json
import unittest
import urllib.error
from unittest.mock import patch
from zone_quote import *
import zone_quote

class ZoneTests(unittest.TestCase):
    def setUp(self):
        zone_quote._GEO_FALLBACK_CACHE.clear()
        zone_quote._OSRM_CACHE.clear()
    def test_endpoint_combinations(self):
        inside={'lat':51.5103,'lng':-.1206};outside={'lat':51.8860,'lng':.2389}
        self.assertEqual([surcharge(outside,outside),surcharge(inside,outside),surcharge(outside,inside),surcharge(inside,inside)],[0,18,18,18])
        self.assertFalse(in_zone({'lat':51.4994,'lng':-.1635})) # Knightsbridge, not a postcode-prefix approximation
    def test_boundary_and_holes(self):
        ring=[[0,0],[2,0],[2,2],[0,2],[0,0]]
        self.assertIsNone(ring_contains((0,1),ring));self.assertTrue(ring_contains((1,1),ring));self.assertFalse(ring_contains((3,1),ring))
        for f in ZONE['features']:
            lng,lat=f['geometry']['coordinates'][0][0][:2]
            self.assertFalse(in_zone({'lat':lat,'lng':lng}))
    def test_unknown_not_zero(self):
        for value in [None,{}, {'lat':float('nan'),'lng':0}]:
            with self.assertRaises(QuoteUnavailable):surcharge({'lat':51.5,'lng':0},value)
    def test_signed_quote_and_total(self):
        expected={'pickup':'A','dropoff':'B','vehicle':'s','service':'transfer','hours':0}
        q=dict(expected,**totals(305,15,0,18));self.assertEqual(q['total_fare'],402)
        token=sign_quote(q,'test-only',1000)
        self.assertEqual(verify_quote(token,'test-only',expected,1001)['total_fare'],402)
        for bad,ex,t in [(token+'0',expected,1001),(token,dict(expected,dropoff='C'),1001),(token,expected,2000)]:
            with self.assertRaises(QuoteUnavailable):verify_quote(bad,'test-only',ex,t)
    def test_geocode_request_denied_falls_back_and_never_leaks_google_status(self):
        denied_body = json.dumps({'status': 'REQUEST_DENIED', 'error_message': 'Billing disabled'}).encode()
        class FakeResp(io.BytesIO):
            def __enter__(self): return self
            def __exit__(self, *a): pass
        with patch('urllib.request.urlopen', return_value=FakeResp(denied_body)):
            loc = geocode('Heathrow Airport Terminal 5, TW6 2GA', 'bad-key')
            self.assertAlmostEqual(loc['lat'], 51.4716, places=3)
        with patch('urllib.request.urlopen', return_value=FakeResp(denied_body)), \
             patch.object(zone_quote, '_fallback_geocode', return_value=None):
            with self.assertRaises(QuoteUnavailable) as ctx:
                geocode('123 Unknown Street, London', 'bad-key')
            msg = str(ctx.exception)
            self.assertNotIn('Google', msg)
            self.assertNotIn('REQUEST_DENIED', msg)
            self.assertNotIn('Geocoding', msg)
    def test_driving_route_falls_back_to_osrm_on_google_403(self):
        osrm_payload = {
            'code': 'Ok',
            'routes': [{
                'distance': 32186.88,
                'duration': 2700.0,
                'geometry': {'coordinates': [[-0.4879, 51.4716], [-0.30, 51.49], [-0.1276, 51.5035]]},
            }],
        }
        class FakeResp(io.BytesIO):
            def __enter__(self): return self
            def __exit__(self, *a): pass
        def fake_urlopen(req, *args, **kwargs):
            url = req.full_url if hasattr(req, 'full_url') else str(req)
            if 'routes.googleapis.com' in url:
                raise urllib.error.HTTPError(url, 403, 'Forbidden', {}, None)
            if 'valhalla1.openstreetmap.de' in url:
                raise urllib.error.HTTPError(url, 502, 'Bad Gateway', {}, None)
            if 'router.project-osrm.org' in url:
                return FakeResp(json.dumps(osrm_payload).encode())
            raise AssertionError('Unexpected URL: ' + url)
        with patch.object(zone_quote, 'geocode', side_effect=[{'lat': 51.4716, 'lng': -0.4879}, {'lat': 51.5035, 'lng': -0.1276}]), \
             patch('urllib.request.urlopen', side_effect=fake_urlopen):
            route = driving_route('Heathrow T5', '10 Downing Street, SW1A 2AA', 'denied-key')
            self.assertAlmostEqual(route['distance_miles'], 20.0, places=1)
            self.assertAlmostEqual(route['duration_minutes'], 45.0, places=1)
            self.assertEqual(route['congestion_charge'], 18)
            self.assertTrue(route['base_to_base_verified'])
if __name__=='__main__': unittest.main()
