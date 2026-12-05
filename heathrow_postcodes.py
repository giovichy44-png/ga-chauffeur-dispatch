"""Customer-approved four-band Heathrow tariff, December 2026."""
import re


def district(address):
    # Match full UK postcodes or a standalone outward code; W1K belongs to W1.
    matches = re.findall(r'\b([A-Z]{1,2})(\d{1,2})(?:[A-Z])?(?:\s*\d[A-Z]{2})?\b', str(address).upper())
    return [(area, int(number)) for area, number in matches]


def band(address):
    for area, n in district(address):
        if (area in ('TW', 'UB', 'HA') or area == 'W' and 1 <= n <= 14
            or area == 'SW' and (1 <= n <= 15 or n == 18)
            or area == 'WC' and 1 <= n <= 2 or area == 'NW' and 1 <= n <= 8):
            return 1
        if (area in ('KT', 'SM') or area == 'EC' and 1 <= n <= 4
            or area == 'SE' and n in (1, 11) or area == 'N' and (n == 1 or 5 <= n <= 8)
            or area == 'NW' and 9 <= n <= 11 or area == 'SW' and 16 <= n <= 20):
            return 2
        if (area in ('CR', 'EN') or area == 'E' and 1 <= n <= 17
            or area == 'N' and (2 <= n <= 4 or 9 <= n <= 22)
            or area == 'SE' and (2 <= n <= 10 or 12 <= n <= 28)):
            return 3
        if area in ('IG', 'RM', 'DA', 'BR') or area == 'E' and n in (18, 20):
            return 4
    return None


def transfer_band(pickup, dropoff):
    def heathrow(value):
        return bool(re.search(r'\b(?:heathrow|LHR)\b', str(value), re.I))
    if heathrow(pickup) == heathrow(dropoff):
        return None
    return band(dropoff if heathrow(pickup) else pickup)
