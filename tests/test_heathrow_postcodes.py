import unittest
import heathrow_postcodes as rates
import server

class HeathrowRates(unittest.TestCase):
    def test_districts_and_overlap(self):
        for address, expected in [('W1K 4HR',1),('SW18 1AA',1),('HA9 0AA',1),('NW1 2AA',1),('EC1A 1BB',2),('NW11',2),('E9 5EN',3),('SE28',3),('E20',4),('Reading RG1 1AA',None)]:
            with self.subTest(address=address): self.assertEqual(rates.band(address),expected)

    def test_e9_price_ignores_traffic_detour_both_directions(self):
        for pickup, dropoff in [('White Post Lane E9 5EN','Heathrow Airport Terminal 5'),('Heathrow Airport Terminal 5','White Post Lane E9 5EN')]:
            for vehicle, base in [('mercedes_s_class',195),('mercedes_v_class',205),('range_rover_autobiography',255)]:
                with self.subTest(vehicle=vehicle,pickup=pickup):
                    fare=server.calculate_fare(vehicle,'Point-to-Point Transfer',pickup,dropoff,distance_mi=69.59,base_to_base_miles=87.92,base_to_base_minutes=185.6)
                    self.assertEqual(fare['net_fare'],base)
                    self.assertEqual(fare['parking_fee']+fare['dropoff_fee'],15)
                    self.assertEqual(fare['total_fare'],(base+15)*1.2)

    def test_hourly_stays_hourly(self):
        fare=server.calculate_fare('mercedes_s_class','Hourly service','E9 5EN','Heathrow',hours=4)
        self.assertEqual(fare['net_fare'],340)

if __name__=='__main__': unittest.main()
