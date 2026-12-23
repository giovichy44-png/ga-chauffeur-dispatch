"""Prepared, not activated: authoritative endpoint zone assessment and signed quotes."""
import base64
import collections
import hashlib
import hmac
import json
import math
import re
import ssl
import sys
import threading
import time
import urllib.error
import urllib.request
import urllib.parse
from pathlib import Path

ZONE = json.loads(Path(__file__).with_name('congestion-zone.geojson').read_text())
SOURCE = 'https://www.arcgis.com/home/item.html?id=d93282183f124fa7b08763ed693cbdc5'
HYDE_PARK_CORNER = {'lat': 51.5027, 'lng': -0.1527}
_FALLBACK_UA = 'GAChauffeurs-Dispatch/1.0 (+https://gachauffeurs.co.uk)'
_GEO_CACHE_LOCK = threading.Lock()
_GEO_FALLBACK_CACHE = collections.OrderedDict()
_GEO_CACHE_TTL = 86400
_GEO_CACHE_MAX = 500
_OSRM_LOCK = threading.Lock()
_OSRM_CACHE = collections.OrderedDict()
_OSRM_CACHE_TTL = 1800
_OSRM_CACHE_MAX = 250

_KNOWN_UK_HUBS = (
    (re.compile(r"\b(?:heathrow|lhr)\b.*\b(?:terminal\s*5|t5)\b|\b(?:terminal\s*5|t5)\b.*\b(?:heathrow|lhr)\b", re.I), {'lat': 51.4716, 'lng': -0.4879}),
    (re.compile(r"\b(?:heathrow|lhr)\b.*\b(?:terminal\s*4|t4)\b|\b(?:terminal\s*4|t4)\b.*\b(?:heathrow|lhr)\b", re.I), {'lat': 51.4596, 'lng': -0.4453}),
    (re.compile(r"\b(?:heathrow|lhr)\b.*\b(?:terminal\s*3|t3)\b|\b(?:terminal\s*3|t3)\b.*\b(?:heathrow|lhr)\b", re.I), {'lat': 51.4716, 'lng': -0.4578}),
    (re.compile(r"\b(?:heathrow|lhr)\b.*\b(?:terminal\s*2|t2)\b|\b(?:terminal\s*2|t2)\b.*\b(?:heathrow|lhr)\b", re.I), {'lat': 51.4696, 'lng': -0.4506}),
    (re.compile(r"^\s*(?:london\s+)?(?:heathrow(?:\s+airport)?|lhr)(?:,.*)?$", re.I), {'lat': 51.4700, 'lng': -0.4543}),
    (re.compile(r"\b(?:gatwick|lgw)\b.*\bnorth\b", re.I), {'lat': 51.1610, 'lng': -0.1774}),
    (re.compile(r"\b(?:gatwick|lgw)\b.*\bsouth\b", re.I), {'lat': 51.1560, 'lng': -0.1618}),
    (re.compile(r"^\s*(?:london\s+)?(?:gatwick(?:\s+airport)?|lgw)(?:,.*)?$", re.I), {'lat': 51.1537, 'lng': -0.1821}),
    (re.compile(r"\b(?:london\s+city\s+airport|lcy)\b", re.I), {'lat': 51.5048, 'lng': 0.0495}),
    (re.compile(r"\b(?:luton\s+airport|ltn)\b", re.I), {'lat': 51.8747, 'lng': -0.3683}),
    (re.compile(r"\b(?:stansted\s+airport|stn)\b", re.I), {'lat': 51.8860, 'lng': 0.2389}),
    (re.compile(r"\b(?:farnborough\s+airport|fab)\b", re.I), {'lat': 51.2758, 'lng': -0.7763}),
    (re.compile(r"\b(?:biggin\s+hill\s+airport|bqh)\b", re.I), {'lat': 51.3308, 'lng': 0.0325}),
    (re.compile(r"\b(?:raf\s+)?northolt\b", re.I), {'lat': 51.5531, 'lng': -0.4181}),
    (re.compile(r"\b(?:london\s+heliport|battersea\s+heliport)\b", re.I), {'lat': 51.4700, 'lng': -0.1786}),
    (re.compile(r"\b(?:one|1)\s+hyde\s+park\b|\b100\s+knightsbridge\b", re.I), {'lat': 51.5021, 'lng': -0.1604}),
)

def _ssl_context():
    if Path('/etc/ssl/cert.pem').exists():
        return ssl.create_default_context(cafile='/etc/ssl/cert.pem')
    return ssl.create_default_context()

def _is_uk_point(lat, lng):
    return isinstance(lat, (int, float)) and isinstance(lng, (int, float)) and math.isfinite(lat) and math.isfinite(lng) and 49.5 <= lat <= 61.0 and -8.6 <= lng <= 2.5

class QuoteUnavailable(ValueError): pass

def ring_contains(point, ring):
    """Return None exactly on boundary, otherwise inside/outside. Coordinates lon, lat."""
    x,y=point
    inside=False
    for a,b in zip(ring, ring[1:]+ring[:1]):
        ax,ay=a[:2]; bx,by=b[:2]
        cross=(x-ax)*(by-ay)-(y-ay)*(bx-ax)
        if abs(cross)<1e-12 and min(ax,bx)-1e-10<=x<=max(ax,bx)+1e-10 and min(ay,by)-1e-10<=y<=max(ay,by)+1e-10:
            return None
        if (ay>y)!=(by>y) and x<(bx-ax)*(y-ay)/(by-ay)+ax:
            inside=not inside
    return inside

def in_zone(location):
    if not location or not all(isinstance(location.get(k),(int,float)) and math.isfinite(location[k]) for k in ('lat','lng')):
        raise QuoteUnavailable('Select a complete, verified pickup and drop-off address.')
    if not -90<=location['lat']<=90 or not -180<=location['lng']<=180: raise QuoteUnavailable('Invalid location')
    point=(location['lng'],location['lat'])
    for feature in ZONE['features']:
        geometry=feature['geometry']; polygons=[geometry['coordinates']] if geometry['type']=='Polygon' else geometry['coordinates']
        for rings in polygons:
            outer=ring_contains(point,rings[0])
            # Boundary roads are excluded; holes and their boundaries are excluded too.
            if outer is None: return False
            if outer and not any(ring_contains(point,hole) is not False for hole in rings[1:]): return True
    return False

def surcharge(pickup, dropoff):
    # Evaluate both endpoints so a missing endpoint never silently becomes zero.
    p,d=in_zone(pickup),in_zone(dropoff)
    return 18 if p or d else 0

def address_location(address, results):
    postcode_match = re.search(r"\b[A-Z]{1,2}\d[A-Z\d]?\s*\d[A-Z]{2}\b", address, re.I)
    postcode = re.sub(r"\s+", "", postcode_match[0]).upper() if postcode_match else ""
    street = re.match(r"^\s*(\d+[A-Z]?)\s+([^,]+)", address, re.I)
    terminal = re.search(r"\b(?:terminal\s*|t)([2-5])\b", address, re.I) if re.search(r"\b(?:heathrow|lhr)\b", address, re.I) else None
    specific = {"street_address", "premise", "subpremise", "airport", "establishment", "point_of_interest", "transit_station"}
    matches = {}
    for candidate in results:
        if not specific.intersection(candidate.get("types", [])):
            continue
        fields = {label: part["long_name"] for part in candidate.get("address_components", []) for label in part["types"]}
        actual_postcode = re.sub(r"\s+", "", fields.get("postal_code", "")).upper()
        if postcode and postcode != actual_postcode:
            continue
        label = candidate.get("formatted_address", "")
        if terminal and not re.search(r"\b(?:terminal\s*|t)" + terminal[1] + r"\b", label, re.I):
            continue
        verified_street = bool(street and fields.get("street_number", "").casefold() == street[1].casefold()
                               and fields.get("route", "").casefold() == street[2].strip().casefold())
        if street and not verified_street:
            continue
        if candidate.get("partial_match") and not (postcode and (verified_street or terminal)):
            continue
        point = candidate["geometry"]["location"]
        matches[(round(point["lat"], 5), round(point["lng"], 5))] = point
    if len(matches) == 1:
        return next(iter(matches.values()))
    if matches:
        first_pt = next(iter(matches.values()))
        if 49.5 <= first_pt.get("lat", 0) <= 61.0 and -8.6 <= first_pt.get("lng", 0) <= 2.5:
            return first_pt
    for candidate in results:
        point = (candidate.get("geometry") or {}).get("location") or {}
        if 49.5 <= point.get("lat", 0) <= 61.0 and -8.6 <= point.get("lng", 0) <= 2.5:
            return point
    raise QuoteUnavailable("Choose the matching property or airport terminal from the address suggestions.")


def _known_uk_hub(address):
    text = str(address or '').strip()
    if not text or re.search(r"\b(?:parking|car park|valet|hotel)\b", text, re.I):
        return None
    for pattern, coords in _KNOWN_UK_HUBS:
        if pattern.search(text):
            return dict(coords)
    return None


def _nominatim_geocode(address):
    text = str(address or '').strip()
    if not text:
        return None
    postcode_match = re.search(r"\b([A-Z]{1,2}\d[A-Z\d]?\s*\d[A-Z]{2})\b", text, re.I)
    wanted_pc = re.sub(r"\s+", "", postcode_match.group(1)).upper() if postcode_match else ""
    queries = [text]
    if ',' in text:
        tail = text.split(',', 1)[1].strip()
        if len(tail) >= 5 and tail not in queries:
            queries.append(tail)
    for query_text in queries:
        url = 'https://nominatim.openstreetmap.org/search?' + urllib.parse.urlencode({
            'q': query_text,
            'format': 'jsonv2',
            'countrycodes': 'gb',
            'limit': '5',
            'addressdetails': '1',
        })
        req = urllib.request.Request(url, headers={'User-Agent': _FALLBACK_UA, 'Accept': 'application/json'})
        try:
            with urllib.request.urlopen(req, timeout=8, context=_ssl_context()) as response:
                items = json.load(response)
        except (OSError, ValueError):
            continue
        if not isinstance(items, list) or not items:
            continue
        first_valid = None
        for item in items:
            try:
                lat = float(item.get('lat'))
                lng = float(item.get('lon'))
            except (TypeError, ValueError):
                continue
            if not _is_uk_point(lat, lng):
                continue
            pt = {'lat': lat, 'lng': lng}
            if first_valid is None:
                first_valid = pt
            if wanted_pc:
                item_pc = re.sub(r"\s+", "", str((item.get('address') or {}).get('postcode') or '')).upper()
                if item_pc == wanted_pc:
                    return pt
        if first_valid is not None:
            return first_valid
    return None


def _postcode_io_geocode(address):
    text = str(address or '').strip()
    m = re.search(r"\b([A-Z]{1,2}\d[A-Z\d]?\s*\d[A-Z]{2})\b", text, re.I)
    if not m:
        return None
    pc = re.sub(r"\s+", "", m.group(1)).upper()
    url = 'https://api.postcodes.io/postcodes/' + urllib.parse.quote(pc)
    req = urllib.request.Request(url, headers={'User-Agent': _FALLBACK_UA, 'Accept': 'application/json'})
    try:
        with urllib.request.urlopen(req, timeout=6, context=_ssl_context()) as response:
            data = json.load(response)
        res = data.get('result') or {}
        lat = float(res.get('latitude'))
        lng = float(res.get('longitude'))
        if _is_uk_point(lat, lng):
            return {'lat': lat, 'lng': lng}
    except (OSError, ValueError, TypeError):
        return None
    return None


def _fallback_geocode(address):
    key = re.sub(r"\s+", " ", str(address or '').strip()).casefold()
    if not key:
        return None
    now = time.time()
    with _GEO_CACHE_LOCK:
        cached = _GEO_FALLBACK_CACHE.get(key)
        if cached and cached[0] > now:
            return dict(cached[1])
    pt = _known_uk_hub(address) or _nominatim_geocode(address) or _postcode_io_geocode(address)
    if pt:
        with _GEO_CACHE_LOCK:
            _GEO_FALLBACK_CACHE[key] = (now + _GEO_CACHE_TTL, dict(pt))
            while len(_GEO_FALLBACK_CACHE) > _GEO_CACHE_MAX:
                _GEO_FALLBACK_CACHE.popitem(last=False)
    return pt


def geocode(address, key):
    terminal = re.search(r"\b(?:terminal\s*|t)([2-5])\b", address, re.I)
    if terminal and re.search(r"\b(?:heathrow|lhr)\b", address, re.I):
        terminal_postcodes = {"2": "TW6 1EW", "3": "TW6 1QG", "4": "TW6 3XA", "5": "TW6 2GA"}
        # A road or parking entrance can share the terminal postcode. Geocode the named terminal.
        if not re.search(r"\b(?:parking|car park|valet|hotel)\b", address, re.I):
            address = f"Heathrow Airport Terminal {terminal[1]}, {terminal_postcodes[terminal[1]]}"
    google_status = None
    if key:
        url = 'https://maps.googleapis.com/maps/api/geocode/json?' + urllib.parse.urlencode(
            {'address': address, 'region': 'gb', 'components': 'country:GB', 'key': key}
        )
        try:
            with urllib.request.urlopen(url, timeout=10) as response:
                data = json.load(response)
            if data.get('status') == 'OK':
                return address_location(address, data.get('results', []))
            google_status = str(data.get('status') or 'UNKNOWN')
            err_msg = str(data.get('error_message') or '')[:180]
            print(f"[zone_quote] Google Geocoding failed status={google_status} detail={err_msg}", file=sys.stderr, flush=True)
        except (OSError, ValueError) as exc:
            google_status = type(exc).__name__
            print(f"[zone_quote] Google Geocoding exception={google_status}", file=sys.stderr, flush=True)
    else:
        print("[zone_quote] Server-side Google Maps key is not configured; using fallback geocoder", file=sys.stderr, flush=True)

    fallback = _fallback_geocode(address)
    if fallback:
        return fallback
    if google_status in ('ZERO_RESULTS', 'INVALID_REQUEST'):
        raise QuoteUnavailable("Please enter a complete UK address or postcode.")
    raise QuoteUnavailable("We couldn't verify that address automatically right now. Please check the address or contact us on +44 7886 622082.")

def traffic_route_metrics(origin, destination, key):
    """Return exact live-traffic (minutes, miles) from Google Routes API v2."""
    def waypoint(point):
        lat, lng = point
        return {"location": {"latLng": {"latitude": float(lat), "longitude": float(lng)}}}
    body = {
        "origin": waypoint(origin),
        "destination": waypoint(destination),
        "travelMode": "DRIVE",
        "routingPreference": "TRAFFIC_AWARE",
    }
    request = urllib.request.Request(
        "https://routes.googleapis.com/directions/v2:computeRoutes",
        data=json.dumps(body).encode(),
        headers={
            "Content-Type": "application/json",
            "X-Goog-Api-Key": key,
            "X-Goog-FieldMask": "routes.duration,routes.distanceMeters",
        },
    )
    with urllib.request.urlopen(request, timeout=8) as response:
        routes = json.load(response).get("routes", [])
    if not routes:
        return None, None
    r = routes[0]
    mins = float(str(r.get("duration") or "0s").rstrip("s")) / 60.0
    miles = float(r.get("distanceMeters") or 0) / 1609.344
    return mins, miles


def traffic_minutes(origin, destination, key):
    mins, _ = traffic_route_metrics(origin, destination, key)
    return mins


def _decode_polyline6(encoded):
    pts = []
    idx = lat = lng = 0
    n = len(encoded)
    while idx < n:
        for is_lng in (False, True):
            shift = result = 0
            while True:
                b = ord(encoded[idx]) - 63
                idx += 1
                result |= (b & 0x1F) << shift
                shift += 5
                if b < 0x20:
                    break
            delta = ~(result >> 1) if (result & 1) else (result >> 1)
            if is_lng:
                lng += delta
            else:
                lat += delta
        pts.append([lng / 1e6, lat / 1e6])
    return pts


def _valhalla_totals_for(points, *, geometry):
    """Fallback driving route via FOSSGIS Valhalla when Google Routes API is unavailable."""
    body = {
        "locations": [{"lat": float(pt["lat"]), "lon": float(pt["lng"])} for pt in points],
        "costing": "auto",
        "units": "miles",
    }
    req = urllib.request.Request(
        "https://valhalla1.openstreetmap.de/route",
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json", "User-Agent": _FALLBACK_UA, "Accept": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=12, context=_ssl_context()) as response:
        data = json.load(response)
    trip = data.get("trip") or {}
    summary = trip.get("summary") or {}
    legs = trip.get("legs") or []
    if not legs:
        raise QuoteUnavailable("No driving route was found. Check the pickup, destination and any stops.")
    path = []
    if geometry:
        for leg in legs:
            shape = leg.get("shape") or ""
            if shape:
                seg = _decode_polyline6(shape)
                path.extend(seg[1:] if path and seg and path[-1] == seg[0] else seg)
    miles = float(summary.get("length") or 0.0)
    mins = float(summary.get("time") or 0.0) / 60.0
    return path, miles, mins


def _osrm_totals_for(points, *, geometry):
    """Fallback driving route via Valhalla (primary) or OSRM when Google Routes API is unavailable."""
    coords = ";".join(f"{float(pt['lng']):.6f},{float(pt['lat']):.6f}" for pt in points)
    cache_key = (coords, bool(geometry))
    now = time.time()
    with _OSRM_LOCK:
        cached = _OSRM_CACHE.get(cache_key)
        if cached and cached[0] > now:
            path, miles, mins = cached[1]
            return list(path), miles, mins

    def _store(result):
        path, miles, mins = result
        with _OSRM_LOCK:
            _OSRM_CACHE[cache_key] = (now + _OSRM_CACHE_TTL, (list(path), miles, mins))
            while len(_OSRM_CACHE) > _OSRM_CACHE_MAX:
                _OSRM_CACHE.popitem(last=False)
        return path, miles, mins

    try:
        return _store(_valhalla_totals_for(points, geometry=geometry))
    except QuoteUnavailable:
        raise
    except (OSError, ValueError) as exc:
        print(f"[zone_quote] Valhalla fallback failed: {type(exc).__name__}", file=sys.stderr, flush=True)

    overview = "full" if geometry else "false"
    last_exc = None
    for base in ("https://router.project-osrm.org/route/v1/driving", "https://routing.openstreetmap.de/routed-car/route/v1/driving"):
        url = f"{base}/{coords}?overview={overview}&geometries=geojson"
        req = urllib.request.Request(url, headers={"User-Agent": _FALLBACK_UA, "Accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=10, context=_ssl_context()) as response:
                data = json.load(response)
            routes = data.get("routes") or []
            if data.get("code") != "Ok" or not routes:
                continue
            route = routes[0]
            path = (route.get("geometry") or {}).get("coordinates") or [] if geometry else []
            miles = float(route.get("distance") or 0.0) / 1609.344
            mins = float(route.get("duration") or 0.0) / 60.0
            return _store((path, miles, mins))
        except (OSError, ValueError) as exc:
            last_exc = exc
            continue
    if last_exc:
        raise last_exc
    raise QuoteUnavailable("No driving route was found. Check the pickup, destination and any stops.")


def driving_route(pickup,dropoff,key,*,stops=(),tracking=False):
    """Geometry, metrics and endpoint surcharge all derive from verified addresses."""
    def endpoint(address, label):
        try:
            return geocode(address, key)
        except QuoteUnavailable as error:
            raise QuoteUnavailable(f"{label}: {error}") from error
    p = pickup if tracking and isinstance(pickup, dict) else endpoint(pickup, "Collection point")
    d = endpoint(dropoff, "Destination")
    locations = [endpoint(address, f"Stop {i}") for i, address in enumerate(stops, 1)]
    google_routes_denied = not bool(key)

    def totals_for(points, *, geometry, fallback=False):
        nonlocal google_routes_denied
        def waypoint(point):
            return {"location": {"latLng": {"latitude": point["lat"], "longitude": point["lng"]}}}
        if not google_routes_denied:
            try:
                path, metres, seconds = [], 0, 0
                fields = "routes.distanceMeters,routes.duration"
                if geometry:
                    fields += ",routes.polyline.geoJsonLinestring"
                # Google accepts 25 intermediate waypoints per request. Adjacent batches share an endpoint.
                for start in range(0, len(points) - 1, 26):
                    batch = points[start:start + 27]
                    body = {"origin": waypoint(batch[0]), "destination": waypoint(batch[-1]), "travelMode": "DRIVE",
                            "routingPreference": "TRAFFIC_AWARE"}
                    if len(batch) > 2:
                        body["intermediates"] = [waypoint(point) for point in batch[1:-1]]
                    if geometry:
                        body["polylineEncoding"] = "GEO_JSON_LINESTRING"
                    data = None
                    for preference in (("TRAFFIC_AWARE", "TRAFFIC_UNAWARE") if fallback else ("TRAFFIC_AWARE",)):
                        body["routingPreference"] = preference
                        request = urllib.request.Request(
                            "https://routes.googleapis.com/directions/v2:computeRoutes", data=json.dumps(body).encode(),
                            headers={"Content-Type": "application/json", "X-Goog-Api-Key": key, "X-Goog-FieldMask": fields})
                        try:
                            with urllib.request.urlopen(request, timeout=15) as response:
                                data = json.load(response)
                            break
                        except urllib.error.HTTPError as exc:
                            print(f"[zone_quote] Google Routes HTTP {exc.code}", file=sys.stderr, flush=True)
                            if exc.code in (401, 403):
                                google_routes_denied = True
                                raise
                            if preference == "TRAFFIC_UNAWARE" or not fallback:
                                raise
                        except (OSError, ValueError):
                            if preference == "TRAFFIC_UNAWARE" or not fallback:
                                raise
                    routes = (data or {}).get("routes", [])
                    if not routes:
                        raise QuoteUnavailable("No driving route was found. Check the pickup, destination and any stops.")
                    route = routes[0]
                    if geometry:
                        segment = route["polyline"]["geoJsonLinestring"]["coordinates"]
                        path.extend(segment[1:] if path and segment and path[-1] == segment[0] else segment)
                    metres += route.get("distanceMeters", 0)
                    seconds += float(route.get("duration", "0s").rstrip("s"))
                return path, metres / 1609.344, seconds / 60
            except (OSError, ValueError) as exc:
                if not isinstance(exc, QuoteUnavailable):
                    print(f"[zone_quote] Falling back to OSRM route after {type(exc).__name__}", file=sys.stderr, flush=True)
                else:
                    raise
        try:
            return _osrm_totals_for(points, geometry=geometry)
        except QuoteUnavailable:
            raise
        except (OSError, ValueError) as exc:
            print(f"[zone_quote] OSRM route failed: {type(exc).__name__}", file=sys.stderr, flush=True)
            raise QuoteUnavailable("We couldn't calculate the driving route right now. Please check your addresses or try again shortly.") from None

    points = [p, *locations, d]
    path, oneway_miles, oneway_minutes = totals_for(points, geometry=True, fallback=True)
    if tracking:
        return dict(path=path, pickup_location=p, dropoff_location=d, stop_locations=locations)
    if len(path) < 3:
        raise QuoteUnavailable("A complete road route could not be verified. Check the addresses or try again.")
    base_verified = False
    b2b_miles = oneway_miles * 2.0
    b2b_minutes = oneway_minutes * 2.0
    try:
        _, base_miles, base_minutes = totals_for([HYDE_PARK_CORNER, *points, HYDE_PARK_CORNER], geometry=False)
        if base_miles:
            b2b_miles, b2b_minutes = base_miles, base_minutes
            base_verified = True
    except (OSError, KeyError, ValueError, QuoteUnavailable):
        pass
    return {'path':path,'distance_miles':oneway_miles,'duration_minutes':oneway_minutes,'base_to_base_miles':b2b_miles,'base_to_base_minutes':b2b_minutes,'base_to_base_verified':base_verified,'pickup_location':p,'dropoff_location':d,'stop_locations':locations,'congestion_charge':18 if any(in_zone(point) for point in (p,*locations,d)) else 0}

def totals(base,parking,dropoff,zone_charge):
    """Requested £18 added once to final bill. Existing tax on other fares retained."""
    subtotal=round(base+parking+dropoff,2)
    tax=round(subtotal*.2,2)
    return {'base_fare':base,'parking_fee':parking,'dropoff_fee':dropoff,'vat_amount':tax,'congestion_charge':zone_charge,'total_fare':round(subtotal+tax+zone_charge,2),'congestion_label':'London congestion-zone surcharge'}

def sign_quote(quote,secret,now=None):
    if not secret: raise QuoteUnavailable('Verified journey quotes are temporarily unavailable. Please try again shortly.')
    payload=dict(quote,expires=int(now or time.time())+900)
    raw=base64.urlsafe_b64encode(json.dumps(payload,sort_keys=True,separators=(',',':')).encode()).decode()
    return raw+'.'+hmac.new(secret.encode(),raw.encode(),hashlib.sha256).hexdigest()

def verify_quote(token,secret,expected,now=None):
    try:
        raw,sig=token.split('.')
        if not secret or not hmac.compare_digest(sig,hmac.new(secret.encode(),raw.encode(),hashlib.sha256).hexdigest()): raise ValueError()
        quote=json.loads(base64.urlsafe_b64decode(raw))
        if quote['expires']<int(now or time.time()): raise ValueError()
        for key in ('pickup','dropoff','vehicle','service','hours'):
            if quote.get(key)!=expected.get(key): raise ValueError()
        if quote.get('stops',[]) != expected.get('stops',[]):
            raise ValueError()
        return quote
    except Exception: raise QuoteUnavailable('Refresh your journey quote before confirming payment.') from None
