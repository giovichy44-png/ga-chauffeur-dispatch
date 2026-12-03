"""Server-only quotes. Enable only after live Google and checkout verification."""
import os, time, threading, collections, json, re
import journey_stops
from prepared_pricing import zone_quote as zone

_lock=threading.RLock()
_cache=collections.OrderedDict()
_limits={}

def ready(): return bool(os.environ.get('GOOGLE_MAPS_SERVER_KEY') and len(os.environ.get('QUOTE_SIGNING_SECRET',''))>=32)
def enabled():
    flag = os.environ.get('SERVER_QUOTES_ENABLED', '').strip().lower()
    if flag in ('off', 'false', 'disabled'):
        return False
    return flag == '1' or ready()

ONE_HYDE_PARK = "One Hyde Park, 100 Knightsbridge, London SW1X 7LJ, UK"


def normalize_address(address):
    # Places can label the same building twice and add a conflicting postcode.
    parts = re.sub(r"[,\s]+", " ", address.strip().casefold())
    name = r"(?:one|1) hyde park"
    street = r"100 knightsbridge"
    # Limit this to the known building, its street number and the two postcode variants.
    location = r"(?: knightsbridge| (?:greater )?london| sw1x ?7lj| sw7 ?1dn| uk| united kingdom)*"
    if re.fullmatch(rf"(?:{name}(?: {name})?(?: {street})?|{street}){location}", parts):
        return ONE_HYDE_PARK
    return address


def inputs(data,normalize):
    pickup=str(data.get('pickup') or data.get('pickup_address') or '').strip()
    dropoff=str(data.get('dropoff') or data.get('dropoff_address') or '').strip()
    pickup, dropoff = normalize_address(pickup), normalize_address(dropoff)
    vehicle=normalize(data.get('vehicle') or data.get('vehicle_class'))
    service=str(data.get('service') or data.get('service_type') or 'Point-to-point transfer').strip()
    try: hours=int(data.get('hours') or data.get('hours_booked') or 0)
    except (ValueError,TypeError): raise zone.QuoteUnavailable('Select a valid duration.')
    if not pickup or not dropoff or len(pickup)>500 or len(dropoff)>500 or not 0<=hours<=72:
        raise zone.QuoteUnavailable('Enter complete pickup and drop-off addresses and a valid duration.')
    if 'hourly' in service.lower() and hours<4: hours=4
    try:
        raw_stops = data.get('stops', [])
        stops = [normalize_address(stop) for stop in journey_stops.validate(json.loads(raw_stops) if isinstance(raw_stops, str) else raw_stops)]
    except ValueError as error:
        raise zone.QuoteUnavailable(str(error)) from error
    if dropoff.lower() == 'as directed' and service not in ('Hourly chauffeur service', 'Open hours chauffeur service'):
        raise zone.QuoteUnavailable('Choose hourly service to leave the final destination open.')
    return dict(pickup=pickup,dropoff=dropoff,vehicle=vehicle,service=service,hours=hours,stops=stops)

def requires_base_to_base_airport_pricing(pickup, dropoff):
    """Use verified round-trip pricing for Gatwick-area journeys to or from another airport."""
    def gatwick_area(address):
        return bool(re.search(r"\b(?:gatwick|lgw|rh(?:6|10|11)(?:\s*\d[a-z]{2})?)\b", address, re.I))

    def other_airport(address):
        return bool(re.search(r"\b(?:heathrow|lhr|london city airport|lcy|luton|ltn|stansted|stn|farnborough|fab|biggin hill|bqh|northolt)\b", address, re.I))

    return (gatwick_area(pickup) and other_airport(dropoff)) or (gatwick_area(dropoff) and other_airport(pickup))


def issue(data,normalize,tariff,client, *, preview=False):
    if (not enabled() and not preview) or not ready(): raise zone.QuoteUnavailable('Verified journey quotes are not available yet.')
    spec=inputs(data,normalize);now=time.time()
    hourly = spec['service'] in ('Hourly chauffeur service', 'Open hours chauffeur service')
    priced_stops = [] if hourly else spec['stops']
    with _lock:
        cache_key=(spec['pickup'],spec['dropoff'],tuple(priced_stops))
        cached=_cache.get(cache_key)
        if cached and cached[0]>now:
            route=cached[1]
        else:
            route=None
            # Only rate-limit uncached Google Maps lookups; cached multi-vehicle quotes cost zero API calls.
            for key in list(_limits):
                if _limits[key][0]<now-60: del _limits[key]
            for key,cap in [(client,120),('__global__',600)]:
                start,count=_limits.get(key,(now,0))
                if count>=cap: raise zone.QuoteUnavailable('Too many quote requests. Please wait a moment.')
                _limits[key]=(start,count+1)
    if route is None:
        key=os.environ['GOOGLE_MAPS_SERVER_KEY']
        if spec['dropoff'].lower() == 'as directed':
            pickup = zone.geocode(spec['pickup'], key)
            route = dict(path=[], distance_miles=0, duration_minutes=0, pickup_location=pickup,
                         dropoff_location=pickup, stop_locations=[], congestion_charge=zone.surcharge(pickup, pickup), as_directed=True)
        elif priced_stops:
            route = zone.driving_route(spec['pickup'], spec['dropoff'], key, stops=priced_stops)
        else:
            route = zone.driving_route(spec['pickup'], spec['dropoff'], key)
        with _lock:
            _cache[cache_key]=(now+300,route)
            while len(_cache)>200: _cache.popitem(last=False)
    if route.get('base_to_base_verified') is False and requires_base_to_base_airport_pricing(spec['pickup'], spec['dropoff']):
        raise zone.QuoteUnavailable('Could not verify the drive from Central London and back. Refresh the route to quote this journey.')
    if spec['service'] == 'Point-to-point transfer' and spec['hours'] == 2 and route['duration_minutes'] > 120:
        raise zone.QuoteUnavailable('This route takes over two hours. Choose a longer service.')
    try:
        fare=tariff(spec['vehicle'],spec['service'],spec['pickup'],spec['dropoff'],spec['hours'],route['distance_miles'],duration_min=route.get('duration_minutes'),base_to_base_miles=route.get('base_to_base_miles'),base_to_base_minutes=route.get('base_to_base_minutes'))
    except TypeError:
        fare=tariff(spec['vehicle'],spec['service'],spec['pickup'],spec['dropoff'],spec['hours'],route['distance_miles'])
    amounts=zone.totals(fare['net_fare'],fare['parking_fee'],fare['dropoff_fee'],route['congestion_charge'])
    if spec['service'] == 'Open hours chauffeur service':
        amounts = zone.totals(0, 0, 0, 0)
    summary=dict(
        spec,
        **amounts,
        distance_miles=route['distance_miles'],
        duration_minutes=route['duration_minutes'],
        base_to_base_miles=fare.get('base_to_base_miles', route.get('base_to_base_miles', route['distance_miles']*2.0)),
        billable_hours=fare.get('billable_hours', 0),
        included_miles=fare.get('included_miles', 0),
        excess_miles=fare.get('excess_miles', 0),
        hourly_rate=fare.get('hourly_rate', 0),
        excess_mile_rate=fare.get('excess_mile_rate', 3.0),
        pricing_mode=fare.get('pricing_mode', ''),
        pickup_location=route['pickup_location'],
        dropoff_location=route['dropoff_location'],
        stop_locations=route.get('stop_locations', []),
        service_label=fare['service_label']
    )
    return dict(summary,path=route['path'],as_directed=route.get('as_directed',False),expires=int(now)+900,quote_token=zone.sign_quote(summary,os.environ['QUOTE_SIGNING_SECRET'],now))

def accept(payload,normalize):
    if not ready(): raise zone.QuoteUnavailable('Verified journey quotes are not available yet.')
    token=payload.get('quote_token','')
    if not isinstance(token,str) or len(token)>65536: raise zone.QuoteUnavailable('Refresh your journey quote.')
    return zone.verify_quote(token,os.environ['QUOTE_SIGNING_SECRET'],inputs(payload,normalize))
