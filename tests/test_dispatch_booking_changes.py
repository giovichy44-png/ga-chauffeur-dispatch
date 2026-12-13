import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import db
import dispatch_invoices
import server


class DispatchBookingChanges(unittest.TestCase):
    def setUp(self):
        # Isolate geocoding from the real network; manual-booking tests need verified coordinates.
        lookup = patch.object(server.extra_stops_pricing, "_approx_coords", return_value=(51.51, -0.15))
        lookup.start()
        self.addCleanup(lookup.stop)

    def test_gatwick_area_to_heathrow_uses_return_route(self):
        fare = server.calculate_fare("mercedes_s_class", "Airport departure", "Crawley RH11", "Heathrow T2",
                                     base_to_base_miles=110, base_to_base_minutes=180)
        self.assertEqual((fare["billable_hours"], fare["included_miles"], fare["excess_miles"]), (3, 30, 80))
        vehicle = server.VEHICLE_CONFIGS["mercedes_s_class"]
        self.assertEqual(fare["net_fare"], 3 * vehicle["hourly_rate"] + 80 * vehicle["excess_mile_rate"])
        self.assertEqual(fare["parking_fee"], 0)
        fixed = server.calculate_fare("mercedes_s_class", None, "London NW11", "Heathrow T2")
        self.assertEqual(fixed["net_fare"], vehicle["heathrow_rate"] + 15)

    def test_dispatch_defaults_to_silent_and_both_jobs_share_invoice(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(db, "DB_FILE", str(Path(folder) / "test.db")), \
             patch.dict(os.environ, {"SERVER_QUOTES_ENABLED": "off"}), patch.object(server, "check_auth", return_value=True), \
             patch.object(server, "send_smtp_email") as send, patch.object(server, "broadcast_event"):
            db.init_db()
            handler = next(c for c in vars(server).values() if isinstance(c, type) and hasattr(c, "handle_create_booking"))
            handler = handler.__new__(handler)
            handler.headers = {}
            handler.send_customer_confirmation = Mock(return_value=(True, "Sent."))
            handler.send_json = Mock()
            payload = {
                "source": "DISPATCH_PORTAL", "customer_name": "Test Family", "customer_email": "test@example.invalid",
                "pickup_address": "London NW11", "dropoff_address": "Heathrow T2",
                "pickup_datetime": "2026-12-13 15:00", "vehicle_class": "mercedes_v_class",
                "corporate_invoice_name": "Test Account", "passenger_count": 0,
            }
            handler.handle_create_booking(dict(payload))
            first, code = handler.send_json.call_args.args
            self.assertEqual(code, 201)
            handler.handle_create_booking(dict(payload, pickup_datetime="2026-12-20 15:45"))
            second, code = handler.send_json.call_args.args
            self.assertEqual(code, 201)
            invoice_id = first["booking"]["invoice_id"]
            self.assertEqual(invoice_id, second["booking"]["invoice_id"])
            handler.send_customer_confirmation.assert_not_called()
            send.assert_not_called()
            with db.get_connection() as conn:
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM invoices").fetchone()[0], 1)
                invoice = conn.execute("SELECT total_pence,delivery FROM invoices WHERE id=?", (invoice_id,)).fetchone()
                self.assertEqual(invoice["delivery"], "draft")
                self.assertEqual(invoice["total_pence"], dispatch_invoices.pence(
                    first["booking"]["total_fare"] + second["booking"]["total_fare"]))
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM corporate_invoice_bookings").fetchone()[0], 2)
            handler.handle_create_booking(dict(payload, source="WEBSITE_GACHAUFFEURS", customer_phone="0123456789",
                                               send_confirmation=False, pickup_datetime="2026-12-21 09:00"))
            handler.send_customer_confirmation.assert_called_once()
            send.assert_called_once()

    def test_cancel_refunds_captured_intent_with_stable_idempotency(self):
        with patch.object(server, "stripe_api_request", side_effect=[
            {"id": "pi_test", "status": "succeeded"},
            {"id": "re_test", "status": "pending"},
        ]) as stripe:
            status, _ = server.cancel_stripe_booking_payment("pi_test")
        self.assertEqual(status, "REFUND_PENDING")
        self.assertEqual(stripe.call_args.args, ("refunds",))
        self.assertEqual(stripe.call_args.kwargs["data"], {"payment_intent": "pi_test"})
        self.assertEqual(stripe.call_args.kwargs["idempotency_key"], "ga-booking-refund-pi_test")

    def test_cancel_releases_uncaptured_hold_without_refund(self):
        with patch.object(server, "stripe_api_request", side_effect=[
            {"id": "pi_test", "status": "requires_capture"},
            {"id": "pi_test", "status": "canceled"},
        ]) as stripe:
            status, _ = server.cancel_stripe_booking_payment("pi_test")
        self.assertEqual(status, "HOLD_RELEASED")
        self.assertEqual(stripe.call_args.args, ("payment_intents/pi_test/cancel",))

    def test_dispatch_manual_price_before_vat_creates_editable_draft_invoice(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(db, "DB_FILE", str(Path(folder) / "test.db")), \
             patch.dict(os.environ, {"SERVER_QUOTES_ENABLED": "1", "GOOGLE_MAPS_SERVER_KEY": "test-only", "QUOTE_SIGNING_SECRET": "s" * 40}), \
             patch.object(server, "check_auth", return_value=True), \
             patch.object(server, "send_smtp_email") as send, patch.object(server, "broadcast_event"):
            db.init_db()
            handler_cls = next(c for c in vars(server).values() if isinstance(c, type) and hasattr(c, "handle_create_booking"))
            handler = handler_cls.__new__(handler_cls)
            handler.headers = {}
            handler.send_customer_confirmation = Mock(return_value=(True, "Sent."))
            handler.send_json = Mock()

            payload = {
                "source": "DISPATCH_PORTAL",
                "customer_name": "Manual Price Guest",
                "customer_email": "",
                "pickup_address": "10 Downing Street, London",
                "dropoff_address": "Heathrow Airport Terminal 5",
                "pickup_datetime": "2026-12-15 09:30",
                "vehicle_class": "mercedes_s_class",
                "manual_price_enabled": True,
                "manual_net_fare": "250.50",
            }
            handler.handle_create_booking(dict(payload))
            body, status = handler.send_json.call_args.args
            self.assertEqual(status, 201)
            booking = body["booking"]
            self.assertEqual(booking["net_fare"], 250.50)
            self.assertEqual(booking["vat_amount"], 50.10)
            self.assertEqual(booking["total_fare"], 300.60)
            self.assertTrue(booking["manual_price"])
            self.assertTrue(booking["invoice_id"])
            self.assertEqual(booking["invoice_number"], dispatch_invoices.number(booking["invoice_id"]))
            send.assert_not_called()

            with db.get_connection() as conn:
                inv = conn.execute("SELECT * FROM invoices WHERE id=?", (booking["invoice_id"],)).fetchone()
                self.assertEqual(inv["booking_id"], booking["id"])
                self.assertEqual(inv["delivery"], "draft")
                self.assertEqual(inv["subtotal_pence"], 25050)
                self.assertEqual(inv["vat_percent"], "20")
                self.assertEqual(inv["vat_pence"], 5010)
                self.assertEqual(inv["total_pence"], 30060)

                # Edit client and billing details on the auto-created invoice
                new_client_id = dispatch_invoices.save_client(conn, {
                    "name": "Acme Executive Travel Ltd",
                    "email": "accounts@acme.example",
                    "address": "1 Mayfair Place, London",
                })
                dispatch_invoices.manual_invoice(conn, {
                    "id": inv["id"],
                    "client_id": new_client_id,
                    "issued": inv["issued"],
                    "terms_days": "7",
                    "items": [{"description": "Custom chauffeur hire", "quantity": "1", "unit_price": "250.50"}],
                    "discount": "0",
                    "vat_percent": "20",
                    "comments": "PO #42",
                })
                edited = conn.execute("SELECT * FROM invoices WHERE id=?", (inv["id"],)).fetchone()
                self.assertEqual(edited["client_id"], new_client_id)
                self.assertEqual(edited["client_name"], "Acme Executive Travel Ltd")
                self.assertEqual(edited["client_email"], "accounts@acme.example")
                self.assertEqual(edited["manually_edited"], 1)

                # Completing the booking later must not overwrite the manually edited invoice
                saved_booking = dict(conn.execute("SELECT * FROM bookings WHERE id=?", (booking["id"],)).fetchone())
                dispatch_invoices.from_booking(conn, saved_booking, completed=True)
                after = conn.execute("SELECT * FROM invoices WHERE id=?", (inv["id"],)).fetchone()
                self.assertEqual(after["client_name"], "Acme Executive Travel Ltd")
                self.assertEqual(after["comments"], "PO #42")

            # Bootstrap exposes invoice_id for the booking
            handler.send_json.reset_mock()
            handler.handle_bootstrap()
            boot = handler.send_json.call_args.args[0]
            self.assertEqual(boot["bookings"][0]["invoice_id"], booking["invoice_id"])

    def test_manual_price_validation_and_public_website_rejection(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(db, "DB_FILE", str(Path(folder) / "test.db")), \
             patch.dict(os.environ, {"SERVER_QUOTES_ENABLED": "1", "GOOGLE_MAPS_SERVER_KEY": "test-only", "QUOTE_SIGNING_SECRET": "s" * 40}), \
             patch.object(server, "check_auth", return_value=True), \
             patch.object(server, "broadcast_event"):
            db.init_db()
            handler_cls = next(c for c in vars(server).values() if isinstance(c, type) and hasattr(c, "handle_create_booking"))
            handler = handler_cls.__new__(handler_cls)
            handler.headers = {}
            handler.send_json = Mock()

            base = {
                "source": "DISPATCH_PORTAL",
                "customer_name": "Guest",
                "customer_email": "guest@example.invalid",
                "pickup_address": "Mayfair, London",
                "dropoff_address": "Heathrow T5",
                "pickup_datetime": "2026-12-15 09:30",
                "vehicle_class": "mercedes_s_class",
                "manual_price_enabled": True,
                "manual_net_fare": "0",
            }
            handler.handle_create_booking(dict(base))
            _, status = handler.send_json.call_args.args
            self.assertEqual(status, 400)

            # Public website cannot bypass server quotes with manual_net_fare
            handler.send_json.reset_mock()
            handler.handle_create_booking({
                **base,
                "source": "WEBSITE_GACHAUFFEURS",
                "customer_phone": "+44 7700 900123",
                "manual_net_fare": "1.00",
            })
            _, status = handler.send_json.call_args.args
            self.assertEqual(status, 409)

    def test_corporate_accounts_crud_edit_booking_and_website_bypass(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(db, "DB_FILE", str(Path(folder) / "test.db")), \
             patch.dict(os.environ, {"SERVER_QUOTES_ENABLED": "off"}), \
             patch.object(server, "check_auth", return_value=True), \
             patch.object(server, "send_smtp_email"), patch.object(server, "broadcast_event"):
            db.init_db()
            handler_cls = next(c for c in vars(server).values() if isinstance(c, type) and hasattr(c, "handle_create_booking"))
            handler = handler_cls.__new__(handler_cls)
            handler.headers = {}
            handler.send_customer_confirmation = Mock(return_value=(True, "Sent."))
            handler.send_json = Mock()

            # 1. Create an existing booking (e.g. Sabri Jari without email initially)
            handler.handle_create_booking({
                "source": "DISPATCH_PORTAL",
                "customer_name": "Sabri Jari",
                "customer_email": "",
                "pickup_address": "Mayfair, London",
                "dropoff_address": "Heathrow T5",
                "pickup_datetime": "2026-12-18 10:00",
                "vehicle_class": "mercedes_s_class",
                "manual_price_enabled": True,
                "manual_net_fare": "180.00",
            })
            first_body, first_status = handler.send_json.call_args.args
            self.assertEqual(first_status, 201)
            booking_id = first_body["booking"]["id"]
            invoice_id = first_body["booking"]["invoice_id"]

            # 2. Edit the booking to add email + register as Corporate Account
            handler.send_json.reset_mock()
            handler.handle_edit_booking(booking_id, {
                "customer_name": "Sabri Jari",
                "customer_email": "sabri@jariholdings.co.uk",
                "add_corporate_account": True,
                "corporate_company_name": "Jari Holdings Ltd",
            })
            edit_body = handler.send_json.call_args.args[0]
            self.assertTrue(edit_body["success"])
            self.assertEqual(edit_body["corporate_account"]["company_name"], "Jari Holdings Ltd")
            self.assertEqual(edit_body["corporate_account"]["email"], "sabri@jariholdings.co.uk")

            # Verify booking & draft invoice moved to monthly Corporate Invoice for Jari Holdings Ltd
            with db.get_connection() as conn:
                b = conn.execute("SELECT payment_status, payment_method, card_brand FROM bookings WHERE id=?", (booking_id,)).fetchone()
                self.assertEqual(b["payment_status"], "CORPORATE_INVOICE")
                self.assertEqual(b["payment_method"], "CORPORATE_INVOICE")
                self.assertIn("Jari Holdings Ltd", b["card_brand"])
                grp = conn.execute("SELECT invoice_id FROM corporate_invoice_bookings WHERE booking_id=?", (booking_id,)).fetchone()
                self.assertIsNotNone(grp)
                dec_invoice_id = grp["invoice_id"]
                inv = conn.execute("SELECT client_name, client_email, delivery FROM invoices WHERE id=?", (dec_invoice_id,)).fetchone()
                self.assertEqual(inv["client_name"], "Jari Holdings Ltd")
                self.assertEqual(inv["client_email"], "sabri@jariholdings.co.uk")
                self.assertEqual(inv["delivery"], "draft")

            # 3. Corporate account check recognizes the new email immediately
            self.assertTrue(server.is_corporate_account_email("SABRI@JariHoldings.co.uk"))
            accounts = server.list_corporate_accounts()
            emails = {a["email"]: a for a in accounts}
            self.assertIn("sabri@jariholdings.co.uk", emails)
            self.assertEqual(emails["sabri@jariholdings.co.uk"]["total_bookings"], 1)

            # 4. 2nd & 3rd bookings in the SAME month (2026-12) combine onto the SAME monthly draft invoice
            handler.send_json.reset_mock()
            handler.handle_create_booking({
                "source": "WEBSITE_GACHAUFFEURS",
                "customer_name": "Sabri Jari",
                "customer_phone": "+44 7700 900111",
                "customer_email": "sabri@jariholdings.co.uk",
                "pickup_address": "Heathrow T5",
                "dropoff_address": "Claridges, Mayfair",
                "pickup_datetime": "2026-12-22 14:00",
                "vehicle_class": "mercedes_s_class",
                "special_requests": "Nameboard at arrivals + chilled water",
            })
            web_body, web_status = handler.send_json.call_args.args
            self.assertEqual(web_status, 201)
            self.assertEqual(web_body["booking"]["payment_status"], "CORPORATE_INVOICE")
            self.assertEqual(web_body["booking"]["payment_method"], "CORPORATE_INVOICE")
            self.assertEqual(web_body["booking"]["invoice_id"], dec_invoice_id)

            handler.send_json.reset_mock()
            handler.handle_create_booking({
                "source": "WEBSITE_GACHAUFFEURS",
                "customer_name": "Sabri Jari",
                "customer_phone": "+44 7700 900111",
                "customer_email": "sabri@jariholdings.co.uk",
                "pickup_address": "Claridges, Mayfair",
                "dropoff_address": "Heathrow T5",
                "pickup_datetime": "2026-12-28 08:30",
                "vehicle_class": "mercedes_s_class",
            })
            third_body, third_status = handler.send_json.call_args.args
            self.assertEqual(third_status, 201)
            self.assertEqual(third_body["booking"]["invoice_id"], dec_invoice_id)

            with db.get_connection() as conn:
                dec_inv = conn.execute("SELECT client_name, client_email, delivery, items, total_pence FROM invoices WHERE id=?", (dec_invoice_id,)).fetchone()
                self.assertEqual(dec_inv["client_name"], "Jari Holdings Ltd")
                self.assertEqual(dec_inv["delivery"], "draft")
                self.assertIn("Nameboard at arrivals + chilled water", dec_inv["items"])
                self.assertEqual(
                    conn.execute("SELECT COUNT(*) FROM corporate_invoice_bookings WHERE invoice_id=?", (dec_invoice_id,)).fetchone()[0],
                    3
                )
                expected_total = dispatch_invoices.pence(
                    first_body["booking"]["total_fare"] + web_body["booking"]["total_fare"] + third_body["booking"]["total_fare"]
                )
                self.assertEqual(dec_inv["total_pence"], expected_total)

            # 5. Manual edit (e.g. reorder/delete) keeps adding new jobs to the SAME open draft until sent!
            with db.get_connection() as conn:
                inv_row = conn.execute("SELECT * FROM invoices WHERE id=?", (dec_invoice_id,)).fetchone()
                items = dispatch_invoices.json.loads(inv_row["items"])
                before_count = len(items)
                self.assertGreaterEqual(before_count, 3)
                # Reorder: move last item to first, and save as manually edited
                reordered = [items[-1], *items[:-1]]
                dispatch_invoices.manual_invoice(conn, {
                    "id": dec_invoice_id,
                    "client_id": inv_row["client_id"],
                    "issued": inv_row["issued"],
                    "terms_days": "7",
                    "items": [{"description": i["description"], "quantity": i["quantity"], "unit_price": f"{i['unit_pence']/100:.2f}"} for i in reordered],
                    "discount": "0",
                    "vat_percent": "20",
                    "comments": "Custom order",
                })

            handler.send_json.reset_mock()
            handler.handle_create_booking({
                "source": "WEBSITE_GACHAUFFEURS",
                "customer_name": "Sabri Jari",
                "customer_phone": "+44 7700 900111",
                "customer_email": "sabri@jariholdings.co.uk",
                "pickup_address": "Mayfair, London",
                "dropoff_address": "Heathrow T5",
                "pickup_datetime": "2026-12-02 09:00",
                "vehicle_class": "mercedes_s_class",
            })
            fourth_body, fourth_status = handler.send_json.call_args.args
            self.assertEqual(fourth_status, 201)
            self.assertEqual(fourth_body["booking"]["invoice_id"], dec_invoice_id)
            with db.get_connection() as conn:
                after_append = conn.execute("SELECT items, comments FROM invoices WHERE id=?", (dec_invoice_id,)).fetchone()
                self.assertGreater(len(dispatch_invoices.json.loads(after_append["items"])), before_count)
                self.assertEqual(after_append["comments"], "Custom order")
                # Mark invoice as sent -> next booking starts a brand new draft invoice!
                conn.execute("UPDATE invoices SET delivery='sent' WHERE id=?", (dec_invoice_id,))

            handler.send_json.reset_mock()
            handler.handle_create_booking({
                "source": "WEBSITE_GACHAUFFEURS",
                "customer_name": "Sabri Jari",
                "customer_phone": "+44 7700 900111",
                "customer_email": "sabri@jariholdings.co.uk",
                "pickup_address": "Mayfair, London",
                "dropoff_address": "Heathrow T5",
                "pickup_datetime": "2027-01-05 09:00",
                "vehicle_class": "mercedes_s_class",
            })
            jan_body, jan_status = handler.send_json.call_args.args
            self.assertEqual(jan_status, 201)
            self.assertNotEqual(jan_body["booking"]["invoice_id"], dec_invoice_id)

            # 6. Dispatch include_vat=False creates booking & invoice with £0.00 VAT
            handler.send_json.reset_mock()
            handler.handle_create_booking({
                "source": "DISPATCH_PORTAL",
                "customer_name": "No VAT Client",
                "customer_email": "novat@example.invalid",
                "pickup_address": "Mayfair, London",
                "dropoff_address": "Heathrow T5",
                "pickup_datetime": "2026-12-19 11:00",
                "vehicle_class": "mercedes_s_class",
                "manual_price_enabled": True,
                "manual_net_fare": "200.00",
                "include_vat": False,
                "include_congestion": False,
            })
            nv_body, nv_status = handler.send_json.call_args.args
            self.assertEqual(nv_status, 201)
            self.assertEqual(nv_body["booking"]["vat_amount"], 0.0)
            self.assertEqual(nv_body["booking"]["total_fare"], 200.0)
            with db.get_connection() as conn:
                nv_inv = conn.execute("SELECT vat_pence, vat_percent, total_pence, delivery FROM invoices WHERE id=?", (nv_body["booking"]["invoice_id"],)).fetchone()
                self.assertEqual(nv_inv["vat_pence"], 0)
                self.assertEqual(nv_inv["vat_percent"], "")
                self.assertEqual(nv_inv["total_pence"], 20000)
                self.assertEqual(nv_inv["delivery"], "draft")

            # 7. Removing the corporate account disables future bypass
            with db.get_connection() as conn:
                server.delete_corporate_account(conn, email="sabri@jariholdings.co.uk")
            self.assertFalse(server.is_corporate_account_email("sabri@jariholdings.co.uk"))

    def test_direct_point_to_point_airport_and_hourly_pricing(self):
        # 1. Dylan's route: 1 Grosvenor Square W1K 4BN -> Four Seasons Hotel Hampshire (~48.8 mi, 85 min each way)
        # Option A: round-trip driving hours rounded up (3 hrs) x hourly rate + excess one-way miles (18.8 mi x £3)
        p2p_s = server.calculate_fare(
            "mercedes_s_class",
            service_type="Point-to-point transfer",
            pickup="1 Grosvenor Sq, London W1K 4BN, UK",
            dropoff="Four Seasons Hotel Hampshire, Dogmersfield Park, RG27 8TD",
            hours=0,
            distance_mi=48.8,
            duration_min=85.0,
            base_to_base_minutes=173.0,
        )
        self.assertEqual(p2p_s["billable_hours"], 3.0)
        self.assertEqual(p2p_s["included_miles"], 30.0)
        self.assertEqual(p2p_s["excess_miles"], 18.8)
        self.assertEqual(p2p_s["base_fare"], 311.40)
        self.assertEqual(p2p_s["congestion_charge"], 18.0)
        self.assertEqual(p2p_s["vat_amount"], 62.28)
        self.assertEqual(p2p_s["total_fare"], 391.68)

        p2p_v = server.calculate_fare(
            "mercedes_v_class",
            service_type="Point-to-point transfer",
            pickup="1 Grosvenor Sq, London W1K 4BN, UK",
            dropoff="Four Seasons Hotel Hampshire, Dogmersfield Park, RG27 8TD",
            hours=0,
            distance_mi=48.8,
            duration_min=85.0,
            base_to_base_minutes=173.0,
        )
        self.assertEqual(p2p_v["base_fare"], 341.40)
        self.assertEqual(p2p_v["total_fare"], 427.68)

        p2p_rr = server.calculate_fare(
            "range_rover_autobiography",
            service_type="Point-to-point transfer",
            pickup="1 Grosvenor Sq, London W1K 4BN, UK",
            dropoff="Four Seasons Hotel Hampshire, Dogmersfield Park, RG27 8TD",
            hours=0,
            distance_mi=48.8,
            duration_min=85.0,
            base_to_base_minutes=173.0,
        )
        self.assertEqual(p2p_rr["base_fare"], 401.40)
        self.assertEqual(p2p_rr["total_fare"], 499.68)

        # Return journey (same route reversed) gives identical price!
        p2p_return = server.calculate_fare(
            "mercedes_s_class",
            service_type="Point-to-point transfer",
            pickup="Four Seasons Hotel Hampshire, Dogmersfield Park, RG27 8TD",
            dropoff="1 Grosvenor Sq, London W1K 4BN, UK",
            hours=0,
            distance_mi=48.8,
            duration_min=85.0,
            base_to_base_minutes=173.0,
        )
        self.assertEqual(p2p_return["total_fare"], p2p_s["total_fare"])

        # 2. Regional UK Airport: W12 9SP -> Birmingham Airport (110 mi, 3h each way = 6 hrs, NOT Heathrow £165!)
        bhx_s = server.calculate_fare(
            "mercedes_s_class",
            service_type="Airport departure",
            pickup="London W12 9SP, UK",
            dropoff="Birmingham Airport (BHX), Solihull B26 3QJ, UK",
            hours=0,
            distance_mi=110.0,
            duration_min=175.0,
            base_to_base_minutes=360.0,
        )
        self.assertEqual(bhx_s["billable_hours"], 6.0)
        self.assertEqual(bhx_s["included_miles"], 60.0)
        self.assertEqual(bhx_s["excess_miles"], 50.0)
        self.assertEqual(bhx_s["base_fare"], 660.0)
        self.assertEqual(bhx_s["dropoff_fee"], 15.0)
        self.assertEqual(bhx_s["total_fare"], 810.0)

        # Regional airport with Terminal 2 (Manchester Airport Terminal 2) must NOT trigger Heathrow flat rate!
        man_s = server.calculate_fare(
            "mercedes_s_class",
            service_type="Airport departure",
            pickup="Mayfair, London W1K 4BN",
            dropoff="Manchester Airport Terminal 2, Manchester M90 1QX, UK",
            hours=0,
            distance_mi=200.0,
            duration_min=240.0,
            base_to_base_minutes=480.0,
        )
        self.assertEqual(man_s["billable_hours"], 8.0)
        self.assertEqual(man_s["base_fare"], 1040.0)

        # Out-of-London -> Heathrow (Brighton -> Heathrow: ~63 mi one-way, ~150 min base-to-base = 3 hrs)
        btn_lhr = server.calculate_fare(
            "mercedes_s_class",
            service_type="Airport departure",
            pickup="Brighton, East Sussex BN1 1AA, UK",
            dropoff="Heathrow Terminal 5, Hounslow TW6 2GA, UK",
            hours=0,
            distance_mi=63.0,
            duration_min=75.0,
            base_to_base_miles=130.0,
            base_to_base_minutes=150.0,
        )
        self.assertEqual(btn_lhr["billable_hours"], 3.0)
        self.assertEqual(btn_lhr["included_miles"], 30.0)
        self.assertEqual(btn_lhr["excess_miles"], 33.0)
        self.assertEqual(btn_lhr["base_fare"], 354.0)  # 3*85 (255) + 33*3 (99)
        self.assertEqual(btn_lhr["dropoff_fee"], 15.0)
        self.assertEqual(btn_lhr["total_fare"], 442.80)

        # Short Central London hop (5 mi, 25 min, CC): 2 hrs min = £170 net + £34 VAT + £18 CC = £222
        short_s = server.calculate_fare(
            "mercedes_s_class",
            service_type="Point-to-point transfer",
            pickup="Mayfair, London W1K 4BN",
            dropoff="Bank, City of London EC2R 8AH",
            hours=0,
            distance_mi=5.0,
            duration_min=25.0,
            base_to_base_minutes=55.0,
        )
        self.assertEqual(short_s["billable_hours"], 2.0)
        self.assertEqual(short_s["base_fare"], 170.0)
        self.assertEqual(short_s["total_fare"], 222.0)

        # 3. London Airport fixed tariffs stay intact (Heathrow £165, Gatwick £305)
        lhr = server.calculate_fare(
            "mercedes_s_class",
            service_type="Airport arrival",
            pickup="Heathrow Terminal 5, Hounslow TW6 2GA, UK",
            dropoff="Claridge's, Brook St, Mayfair, London W1K 4HR",
            hours=0,
            distance_mi=17.0,
        )
        self.assertEqual(lhr["base_fare"], 165.0)
        self.assertEqual(lhr["parking_fee"], 15.0)
        self.assertEqual(lhr["congestion_charge"], 18.0)

        lgw = server.calculate_fare(
            "mercedes_s_class",
            service_type="Airport arrival",
            pickup="London Gatwick Airport South Terminal, RH6 0NP",
            dropoff="Claridge's, Brook St, Mayfair, London W1K 4HR",
            hours=0,
            distance_mi=32.0,
        )
        self.assertEqual(lgw["base_fare"], 305.0)

        # 3. Hourly chauffeur hire keeps 4h minimum & 10 miles/hr included
        h4 = server.calculate_fare(
            "mercedes_s_class",
            service_type="Hourly chauffeur service",
            pickup="1 Grosvenor Sq, London W1K 4BN, UK",
            dropoff="As directed",
            hours=4,
            distance_mi=35.0,
        )
        self.assertEqual(h4["base_fare"], 340.0)
        self.assertEqual(h4["included_miles"], 40.0)
        self.assertEqual(h4["excess_miles"], 0.0)

        h4_excess = server.calculate_fare(
            "mercedes_s_class",
            service_type="Hourly chauffeur service",
            pickup="1 Grosvenor Sq, London W1K 4BN, UK",
            dropoff="Windsor Castle, Windsor SL4 1NJ",
            hours=4,
            distance_mi=25.0,
            base_to_base_miles=55.0,
        )
        self.assertEqual(h4_excess["base_fare"], 385.0)  # £340 + 15 * £3
        self.assertEqual(h4_excess["included_miles"], 40.0)
        self.assertEqual(h4_excess["excess_miles"], 15.0)

        h10 = server.calculate_fare(
            "mercedes_s_class",
            service_type="Hourly chauffeur service",
            pickup="Mayfair, London W1K",
            dropoff="As directed",
            hours=10,
            distance_mi=70.0,
        )
        self.assertEqual(h10["base_fare"], 850.0)
        self.assertEqual(h10["included_miles"], 80.0)

        h12 = server.calculate_fare(
            "mercedes_s_class",
            service_type="Hourly chauffeur service",
            pickup="Mayfair, London W1K",
            dropoff="As directed",
            hours=12,
            distance_mi=90.0,
        )
        self.assertEqual(h12["base_fare"], 960.0)
        self.assertEqual(h12["included_miles"], 100.0)

    def test_second_payment_profile_in_invoices_and_pdf(self):
        import invoice_pdf
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "dispatch.db"
            with patch.object(db, "DB_FILE", str(db_path)):
                db.init_db()
                with db.get_connection() as conn:
                    dispatch_invoices.save_preferences(conn, {
                        "account_name": "GA Primary Ltd",
                        "sort_code": "11-22-33",
                        "account_number": "12345678",
                        "secondary_label": "Alternative Account",
                        "secondary_account_name": "GA Secondary Account",
                        "secondary_sort_code": "44-55-66",
                        "secondary_account_number": "87654321",
                    })
                    cid = dispatch_invoices.save_client(conn, {"name": "Test Client", "email": "client@example.invalid"})
                    inv1_id = dispatch_invoices.manual_invoice(conn, {
                        "client_id": cid, "issued": "2026-12-02", "terms_days": "7",
                        "payment_profile": "primary",
                        "items": [{"description": "Transfer 1", "quantity": "1", "unit_price": "200.00"}],
                        "vat_percent": "20",
                    })
                    inv2_id = dispatch_invoices.manual_invoice(conn, {
                        "client_id": cid, "issued": "2026-12-02", "terms_days": "7",
                        "payment_profile": "secondary",
                        "items": [{"description": "Transfer 2", "quantity": "1", "unit_price": "200.00"}],
                        "vat_percent": "20",
                    })
                    settings = dispatch_invoices.preferences(conn)
                    inv1 = dispatch_invoices.annotate(conn, conn.execute("SELECT * FROM invoices WHERE id=?", (inv1_id,)).fetchone())
                    inv2 = dispatch_invoices.annotate(conn, conn.execute("SELECT * FROM invoices WHERE id=?", (inv2_id,)).fetchone())
                    html1 = dispatch_invoices.markup(inv1, payment_details=settings)
                    html2 = dispatch_invoices.markup(inv2, payment_details=settings)
                    self.assertIn("GA Primary Ltd", html1)
                    self.assertIn("11-22-33", html1)
                    self.assertNotIn("GA Secondary Account", html1)
                    self.assertIn("GA Secondary Account", html2)
                    self.assertIn("44-55-66", html2)
                    self.assertNotIn("GA Primary Ltd", html2)
                    # PDF builds cleanly for both profiles
                    self.assertTrue(invoice_pdf.build(inv1, settings).startswith(b"%PDF"))
                    self.assertTrue(invoice_pdf.build(inv2, settings).startswith(b"%PDF"))

    def test_chauffeur_reassignment_email_includes_apology_message(self):
        chauffeur = {"name": "George A", "phone": "+44 7886 622082", "vehicle_model": "Mercedes-Benz S-Class", "license_plate": "HN76GYG"}
        html_initial = server.build_luxury_email_html(
            "GA-TEST01", "Alex Client", "Mayfair", "Heathrow T5", "2026-12-05 10:00",
            "mercedes_s_class", net_fare=165, vat_amt=33, total_fare=198, chauffeur=chauffeur, chauffeur_changed=False
        )
        html_changed = server.build_luxury_email_html(
            "GA-TEST01", "Alex Client", "Mayfair", "Heathrow T5", "2026-12-05 10:00",
            "mercedes_s_class", net_fare=165, vat_amt=33, total_fare=198, chauffeur=chauffeur, chauffeur_changed=True
        )
        text_changed = server.build_luxury_email_text(
            "GA-TEST01", "Alex Client", "Mayfair", "Heathrow T5", "2026-12-05 10:00",
            "mercedes_s_class", 165, 33, 198, chauffeur=chauffeur, chauffeur_changed=True
        )
        self.assertNotIn("Apologies, we had to change the chauffeur", html_initial)
        self.assertIn("Apologies, we had to change the chauffeur for this journey. Your new chauffeur details are below.", html_changed)
        self.assertIn("Apologies, we had to change the chauffeur for this journey. Your new chauffeur details are below.", text_changed)

    def test_invoice_email_logging_and_same_email_multi_job_grouping(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "dispatch.db"
            with patch.object(db, "DB_FILE", str(db_path)), \
                 patch.dict(os.environ, {"SERVER_QUOTES_ENABLED": "off"}), \
                 patch.object(server, "check_auth", return_value=True), \
                 patch.object(server, "send_smtp_email", return_value=(True, "Delivered")), \
                 patch.object(server, "broadcast_event"):
                db.init_db()
                handler_cls = next(c for c in vars(server).values() if isinstance(c, type) and hasattr(c, "handle_create_booking"))
                handler = handler_cls.__new__(handler_cls)
                handler.headers = {}
                handler.send_customer_confirmation = Mock(return_value=(True, "Sent."))
                handler.send_json = Mock()

                # Two bookings with the same non-corporate email before invoice is sent -> grouped into ONE open draft invoice
                handler.handle_create_booking({
                    "source": "DISPATCH_PORTAL", "customer_name": "Repeat Client",
                    "customer_email": "repeat@example.invalid",
                    "pickup_address": "Mayfair, London W1K", "dropoff_address": "Heathrow T5",
                    "pickup_datetime": "2026-12-04 10:00", "vehicle_class": "mercedes_s_class",
                })
                first_body, first_code = handler.send_json.call_args.args
                self.assertEqual(first_code, 201)
                inv_id = first_body["booking"]["invoice_id"]

                handler.handle_create_booking({
                    "source": "DISPATCH_PORTAL", "customer_name": "Repeat Client",
                    "customer_email": "repeat@example.invalid",
                    "pickup_address": "Heathrow T5", "dropoff_address": "Mayfair, London W1K",
                    "pickup_datetime": "2026-12-06 14:00", "vehicle_class": "mercedes_s_class",
                })
                second_body, second_code = handler.send_json.call_args.args
                self.assertEqual(second_code, 201)
                self.assertEqual(second_body["booking"]["invoice_id"], inv_id)

                # Delivering the invoice logs it into sent_emails and surfaces in fetch_unified_email_log
                sent, err = dispatch_invoices.deliver(
                    db.get_connection, inv_id,
                    lambda to, subj, html, plain="", **kw: (True, "Delivered via Resend"),
                )
                self.assertTrue(sent, err)
                with db.get_connection() as conn:
                    log_rows = server.fetch_unified_email_log(conn)
                    inv_logs = [r for r in log_rows if r.get("category") == "INVOICE" and r.get("invoice_id") == inv_id]
                    self.assertEqual(len(inv_logs), 1)
                    self.assertEqual(inv_logs[0]["recipient"], "repeat@example.invalid")
                    self.assertEqual(inv_logs[0]["reference"], dispatch_invoices.number(inv_id))

    def test_admin_users_audit_reports_chauffeur_delete_and_delay_alerts(self):
        import dispatch_reports, time
        from datetime import datetime, timedelta
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "dispatch.db"
            with patch.object(db, "DB_FILE", str(db_path)), \
                 patch.dict(os.environ, {"SERVER_QUOTES_ENABLED": "off"}), \
                 patch.object(server, "broadcast_event"):
                db.init_db()
                with db.get_connection() as conn:
                    # 1. Multi-user auth, role check, and audit preservation after delete
                    pw_hash = server.hash_user_password("StaffPass123!")
                    conn.execute(
                        "INSERT INTO dispatch_users (username, display_name, password_hash, role, active, created_at) VALUES (?, ?, ?, ?, 1, ?)",
                        ("elena", "Elena Ops", pw_hash, "staff", "2026-12-01 09:00:00"),
                    )
                    conn.commit()
                    auth_ok = server.authenticate_user("elena", "StaffPass123!")
                    self.assertIsNotNone(auth_ok)
                    self.assertEqual(auth_ok["role"], "staff")
                    self.assertNotIn("token", auth_ok)
                    identity = server.security_identity("elena")
                    server._security_context.ip = "192.0.2.10"
                    token, age = server.dispatch_security.create_session(auth_ok, "192.0.2.10", identity["version"])
                    staff_headers = {"Cookie": server.dispatch_security.cookie(token, age)}
                    self.assertFalse(server.is_admin_request(staff_headers))
                    staff_user = server.resolve_auth_user(staff_headers)
                    self.assertEqual(staff_user["username"], "elena")
                    server.record_user_audit(conn, staff_user, "EDIT_BOOKING", target_type="booking", target_ref="GA-9001", details="Updated pickup notes")
                    conn.commit()
                    # Delete staff user -> cannot log in anymore, but audit log still holds Elena's actions
                    conn.execute("UPDATE dispatch_users SET active = 0, deleted_at = ?, session_token = NULL WHERE username = ?", ("2026-12-02 10:00:00", "elena"))
                    conn.commit()
                    self.assertIsNone(server.authenticate_user("elena", "StaffPass123!"))
                    self.assertIsNone(server.resolve_auth_user(staff_headers))
                    audit_rows = conn.execute("SELECT * FROM user_audit_logs WHERE username = ?", ("elena",)).fetchall()
                    self.assertEqual(len(audit_rows), 1)
                    self.assertEqual(audit_rows[0]["action"], "EDIT_BOOKING")

                    # 2. Financial report (VAT vs non-VAT, per-client, PDF generation)
                    conn.execute("INSERT INTO invoice_clients (name, email, address) VALUES (?, ?, ?)",
                                 ("Suntory Europe Limited", "makiko@example.invalid", "London"))
                    cid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
                    conn.execute(
                        "INSERT INTO invoices (client_id, client_name, client_email, client_address, issued, due, items, comments, subtotal_pence, discount_pence, vat_percent, vat_pence, total_pence, paid, delivery) "
                        "VALUES (?, ?, ?, 'London', ?, ?, ?, '', ?, 0, ?, ?, ?, ?, 'sent')",
                        (cid, "Suntory Europe Limited", "makiko@example.invalid", "2026-12-01", "2026-12-08", "[]", 50000, "20", 10000, 60000, 1),
                    )
                    conn.execute(
                        "INSERT INTO invoices (client_id, client_name, client_email, client_address, issued, due, items, comments, subtotal_pence, discount_pence, vat_percent, vat_pence, total_pence, paid, delivery) "
                        "VALUES (?, ?, ?, 'London', ?, ?, ?, '', ?, 0, '0', 0, ?, 0, 'draft')",
                        (cid, "Suntory Europe Limited", "makiko@example.invalid", "2026-12-02", "2026-12-09", "[]", 30000, 30000),
                    )
                    # Add a booking + GPS action log + live location showing >1 min pickup delay
                    conn.execute(
                        "INSERT INTO chauffeurs (id, name, call_sign, phone, vehicle_model, vehicle_class, license_plate, status, lat, lng, current_zone, driver_pin) "
                        "VALUES ('CH-DELAY', 'George Chauffeur', 'GA99', '+447000000000', 'Mercedes-Benz S-Class', 'mercedes_s_class', 'GA99 VIP', 'ACTIVE', 51.5074, -0.1278, 'Mayfair', 'SecretPass99')"
                    )
                    soon = (datetime.now() + timedelta(minutes=5)).strftime("%Y-%m-%d %H:%M")
                    conn.execute(
                        "INSERT INTO bookings (id, confirmation_code, customer_name, customer_email, customer_phone, pickup_address, dropoff_address, pickup_datetime, pickup_lat, pickup_lng, dropoff_lat, dropoff_lng, vehicle_class, fare_amount, total_fare, status, chauffeur_id, created_at, updated_at) "
                        "VALUES ('BK-GPS1', 'GA-GPS1', 'Jose Minaya', 'jose@example.invalid', '+447111111111', 'Mayfair, London', 'Heathrow T5', ?, 51.5095, -0.1476, 51.4700, -0.4543, 'mercedes_s_class', 200, 240, 'EN_ROUTE', 'CH-DELAY', '2026-12-02 09:00:00', '2026-12-02 09:30:00')",
                        (soon,),
                    )
                    conn.execute(
                        "INSERT INTO action_logs (booking_id, chauffeur_id, action, actor, details, lat, lng, pickup_dist_mi, dropoff_dist_mi, timestamp) "
                        "VALUES ('BK-GPS1', 'CH-DELAY', 'EN_ROUTE_PICKUP', 'George Chauffeur', 'En route to pickup', 51.5600, -0.2500, 5.6, 8.2, '2026-12-02 09:30:00')"
                    )
                    # Place driver ~12 miles away with pickup in 5 mins -> clearly > 1 min delayed
                    conn.execute(
                        "INSERT INTO chauffeur_live_locations (chauffeur_id, booking_id, latitude, longitude, accuracy, heading, updated_at) "
                        "VALUES ('CH-DELAY', 'BK-GPS1', 51.6200, -0.3500, 10, 140, ?)",
                        (time.time(),),
                    )
                    conn.commit()

                    rep = dispatch_reports.build_financial_report(conn, period="all")
                    self.assertEqual(rep["summary"]["total_invoices"], 2)
                    self.assertEqual(len(rep["vat_invoices"]), 1)
                    self.assertEqual(len(rep["non_vat_invoices"]), 1)
                    self.assertEqual(rep["summary"]["total_pence"], 90000)
                    pdf_bytes = dispatch_reports.build_report_pdf(rep)
                    self.assertTrue(pdf_bytes.startswith(b"%PDF"))

                    jobs = dispatch_reports.search_jobs_report(conn, query="jose@example.invalid")
                    self.assertEqual(len(jobs), 1)
                    self.assertEqual(jobs[0]["id"], "BK-GPS1")
                    self.assertEqual(jobs[0]["actions_count"], 1)

                    detail = dispatch_reports.job_audit_detail(conn, "BK-GPS1")
                    self.assertEqual(len(detail["actions"]), 1)
                    # Address correction recalculates the old stored distance using
                    # the geocoder fixture (51.51, -0.15): 5.62 miles.
                    self.assertAlmostEqual(detail["actions"][0]["pickup_dist_mi"], 5.62)

                    # Pickup delay alerts (> 1 min late) have been removed per user request
                    live = server.compute_live_locations(conn, now_london=datetime.now())
                    ch_live = next(r for r in live if r["id"] == "CH-DELAY")
                    self.assertEqual(ch_live["delay_minutes"], 0)
                    self.assertGreater(ch_live["distance_to_pickup_mi"], 5.0)

                    # Soft-delete idle chauffeur vs active chauffeur
                    conn.execute(
                        "INSERT INTO chauffeurs (id, name, call_sign, phone, vehicle_model, vehicle_class, license_plate, status, lat, lng, current_zone, driver_pin) "
                        "VALUES ('CH-IDLE', 'Idle Driver', 'GA98', '+447000000001', 'Mercedes-Benz V-Class', 'mercedes_v_class', 'GA98 VIP', 'AVAILABLE', 51.5074, -0.1278, 'Stanmore', 'SecretPass98')"
                    )
                    conn.commit()
                    conn.execute("UPDATE chauffeurs SET archived_at = '2026-12-02 12:00:00' WHERE id = 'CH-IDLE'")
                    conn.commit()
                    active_ids = [r["id"] for r in conn.execute("SELECT id FROM chauffeurs WHERE archived_at IS NULL").fetchall()]
                    self.assertNotIn("CH-IDLE", active_ids)
                    self.assertIn("CH-DELAY", active_ids)

    def test_extra_stop_detection_approval_email_tracking_and_gps_pdf(self):
        import json
        import dispatch_reports
        with tempfile.TemporaryDirectory() as tmp:
            db_file = os.path.join(tmp, "dispatch.db")
            with patch.object(db, "DB_FILE", db_file):
                db.init_db()
                db.seed_data()
                sent_calls = []

                def fake_send(to_email, subject, html_content, text_content="", reply_to=None, *, pdf_attachment=None, bcc=None):
                    sent_calls.append({"to": to_email, "subject": subject, "html": html_content})
                    server._EMAIL_TRACK_TLS.last_resend_id = f"re_test_{len(sent_calls)}"
                    return True, "Delivered via Resend API"

                handler_cls = next(c for c in vars(server).values() if isinstance(c, type) and hasattr(c, "handle_live_action"))

                def make_handler():
                    h = handler_cls.__new__(handler_cls)
                    h.headers = {}
                    h.client_address = ("127.0.0.1", 0)
                    h.send_json = Mock()
                    return h

                with patch.object(server, "send_smtp_email", side_effect=fake_send), \
                     patch.object(server, "check_auth", return_value=True), \
                     patch.object(server, "is_admin_request", return_value=True), \
                     patch.object(server, "broadcast_event"):

                    # 1. Create booking: London City Airport -> Bloomsbury Hotel + extra stop 28 Dunstan Road NW11
                    with db.get_connection() as conn:
                        conn.execute(
                            """INSERT INTO bookings (
                                id, confirmation_code, customer_name, customer_phone, customer_email,
                                service_type, pickup_address, pickup_lat, pickup_lng,
                                dropoff_address, dropoff_lat, dropoff_lng, pickup_datetime,
                                vehicle_class, fare_amount, parking_fee, congestion_charge, vat_amount, total_fare,
                                status, stops, send_booking_confirmation, send_arrival_notification, created_at, updated_at
                            ) VALUES (
                                'BK-EXTRA1', 'GA-EXT01', 'Test Client', '+447700900001', 'client@example.invalid',
                                'Airport arrival', 'London City Airport, London E16 2PX', 51.5048, 0.0495,
                                'The Bloomsbury Hotel, 16-22 Great Russell St, London WC1B 3NN', 51.5171, -0.1292, '2026-12-04 10:00',
                                'mercedes_s_class', 165.0, 15.0, 18.0, 36.0, 234.0,
                                'CONFIRMED', ?, 1, 1, '2026-12-03 10:00:00', '2026-12-03 10:00:00'
                            )""",
                            (json.dumps(["28 Dunstan Road, London NW11"]),),
                        )
                        conn.commit()

                    # 2. Allocating chauffeur sends Chauffeur Assigned driver details email when confirmations are enabled
                    h_alloc = make_handler()
                    h_alloc.handle_allocate_chauffeur("BK-EXTRA1", {"chauffeur_id": "GA-CHF-01"})
                    alloc_resp = h_alloc.send_json.call_args.args[0]
                    self.assertTrue(alloc_resp.get("success"))
                    self.assertTrue(alloc_resp.get("allocation_email_sent"))
                    self.assertEqual(len(sent_calls), 1, "Allocation should email chauffeur details to booker")
                    self.assertIn("chauffeur assigned", sent_calls[0]["subject"].lower())

                    # 3. ARRIVED should send arrival notification email when send_arrival_notification=1
                    h_arr = make_handler()
                    h_arr.handle_live_action("BK-EXTRA1", {"action": "ARRIVED"})
                    arr_body = h_arr.send_json.call_args.args[0]
                    self.assertTrue(arr_body.get("arrival_email_sent"))
                    self.assertEqual(len(sent_calls), 2)
                    self.assertIn("arrived", sent_calls[1]["subject"].lower())
                    self.assertIn("/api/email-track/", sent_calls[1]["html"])

                    # 4. Verify open tracking pixel & Resend delivery event
                    with db.get_connection() as conn:
                        tr = conn.execute("SELECT * FROM email_tracking ORDER BY id DESC LIMIT 1").fetchone()
                        self.assertIsNotNone(tr)
                        token = tr["tracking_token"]
                        rid = tr["resend_email_id"]

                    ev_del = server.record_email_tracking_event("email.delivered", resend_email_id=rid, notify=False)
                    self.assertEqual(ev_del["delivery_status"], "DELIVERED")
                    ev_open = server.record_email_tracking_event("opened", tracking_token=token, notify=False)
                    self.assertEqual(ev_open["delivery_status"], "OPENED")
                    self.assertEqual(ev_open["open_count"], 1)

                    # 5. Record GPS breadcrumbs and complete job -> extra stop detected awaiting approval
                    with db.get_connection() as conn:
                        for lat, lng, ts in (
                            (51.5048, 0.0495, "2026-12-04T10:05:00+00:00"),
                            (51.5400, -0.0800, "2026-12-04T10:30:00+00:00"),
                            (51.5724, -0.2007, "2026-12-04T10:55:00+00:00"),
                            (51.5171, -0.1292, "2026-12-04T11:25:00+00:00"),
                        ):
                            conn.execute(
                                "INSERT INTO job_gps_breadcrumbs (booking_id, chauffeur_id, latitude, longitude, status, recorded_at) VALUES ('BK-EXTRA1', 'GA-CHF-01', ?, ?, 'ON_BOARD', ?)",
                                (lat, lng, ts),
                            )
                        conn.commit()

                    h_done = make_handler()
                    h_done.handle_live_action("BK-EXTRA1", {"action": "COMPLETED"})
                    done_body = h_done.send_json.call_args.args[0]
                    pending_extra = done_body.get("pending_extra_charge")
                    self.assertIsNotNone(pending_extra)
                    self.assertGreater(pending_extra["extra_miles"], 5.0)
                    self.assertGreater(pending_extra["extra_minutes"], 15.0)
                    self.assertGreater(pending_extra["extra_charge_net"], 25.0)

                    # 6. Approve extra stop charge -> adds to booking & invoice
                    h_app = make_handler()
                    h_app.handle_approve_extra_charge("BK-EXTRA1", {"decision": "APPROVE"})
                    app_body = h_app.send_json.call_args.args[0]
                    self.assertTrue(app_body.get("success"))
                    self.assertAlmostEqual(app_body["extra_stops_fee"], pending_extra["extra_charge_net"], places=2)
                    self.assertGreater(app_body["total_fare"], 234.0)
                    with db.get_connection() as conn:
                        inv = conn.execute("SELECT * FROM invoices WHERE booking_id='BK-EXTRA1'").fetchone()
                        self.assertIsNotNone(inv)
                        self.assertIn("Extra stops", inv["items"])

                        # 7. Verify GPS track in job_audit_detail and PDF snapshot generation
                        detail = dispatch_reports.job_audit_detail(conn, "BK-EXTRA1")
                        self.assertEqual(len(detail["gps_track"]), 4)
                        snap_pdf = dispatch_reports.build_job_snapshot_pdf(detail)
                        self.assertTrue(snap_pdf.startswith(b"%PDF-"))

                    # 8. Verify arrival notification is skipped when unticked (send_arrival_notification=0)
                    with db.get_connection() as conn:
                        conn.execute(
                            """INSERT INTO bookings (
                                id, confirmation_code, customer_name, customer_phone, customer_email,
                                service_type, pickup_address, pickup_lat, pickup_lng,
                                dropoff_address, dropoff_lat, dropoff_lng, pickup_datetime,
                                vehicle_class, fare_amount, vat_amount, total_fare,
                                status, chauffeur_id, send_booking_confirmation, send_arrival_notification, created_at, updated_at
                            ) VALUES (
                                'BK-NOARR', 'GA-NOARR', 'Quiet Client', '+447700900002', 'quiet@example.invalid',
                                'Point-to-point transfer', 'Mayfair, London', 51.5095, -0.1476,
                                'Canary Wharf, London', 51.5054, -0.0235, '2026-12-04 14:00',
                                'mercedes_s_class', 170.0, 34.0, 204.0,
                                'EN_ROUTE', 'GA-CHF-02', 0, 0, '2026-12-03 10:00:00', '2026-12-03 10:00:00'
                            )"""
                        )
                        conn.commit()
                    sent_before = len(sent_calls)
                    h_quiet = make_handler()
                    h_quiet.handle_live_action("BK-NOARR", {"action": "ARRIVED"})
                    self.assertFalse(h_quiet.send_json.call_args.args[0].get("arrival_email_sent"))
                    self.assertEqual(len(sent_calls), sent_before)

                    # 9. Automatic detection of dropping off at a DIFFERENT location (no manual stop added!)
                    with db.get_connection() as conn:
                        conn.execute(
                            """INSERT INTO bookings (
                                id, confirmation_code, customer_name, customer_phone, customer_email,
                                service_type, pickup_address, pickup_lat, pickup_lng,
                                dropoff_address, dropoff_lat, dropoff_lng, pickup_datetime,
                                vehicle_class, fare_amount, parking_fee, congestion_charge, vat_amount, total_fare,
                                status, chauffeur_id, stops, send_booking_confirmation, send_arrival_notification, created_at, updated_at
                            ) VALUES (
                                'BK-DIFFDROP', 'GA-DIFF1', 'Redirect Client', '+447700900003', 'redirect@example.invalid',
                                'Airport arrival', 'London City Airport, London E16 2PX', 51.5048, 0.0495,
                                'The Bloomsbury Hotel, London WC1B 3NN', 51.5171, -0.1292, '2026-12-04 15:00',
                                'mercedes_s_class', 165.0, 15.0, 18.0, 36.0, 234.0,
                                'DROPPED_OFF', 'GA-CHF-03', '[]', 1, 1, '2026-12-03 10:00:00', '2026-12-03 10:00:00'
                            )"""
                        )
                        # Chauffeur drove from LCA -> Bloomsbury -> 28 Dunstan Road NW11 and dropped off there
                        for lat, lng, st, ts in (
                            (51.5048, 0.0495, "ON_BOARD", "2026-12-04T15:05:00+00:00"),
                            (51.5171, -0.1292, "ON_BOARD", "2026-12-04T15:40:00+00:00"),
                            (51.5724, -0.2007, "DROPPED_OFF", "2026-12-04T16:15:00+00:00"),
                        ):
                            conn.execute(
                                "INSERT INTO job_gps_breadcrumbs (booking_id, chauffeur_id, latitude, longitude, status, recorded_at) VALUES ('BK-DIFFDROP', 'GA-CHF-03', ?, ?, ?, ?)",
                                (lat, lng, st, ts),
                            )
                        conn.commit()
                    h_diff = make_handler()
                    h_diff.handle_live_action("BK-DIFFDROP", {"action": "COMPLETED"})
                    diff_pending = h_diff.send_json.call_args.args[0].get("pending_extra_charge")
                    self.assertIsNotNone(diff_pending, "Must auto-detect different drop-off without manual stop")
                    self.assertEqual(diff_pending["detection_mode"], "DIFFERENT_DROPOFF_GPS")
                    self.assertGreater(diff_pending["extra_charge_net"], 25.0)

                    # 10. Reinstate a completed booking (if completed by mistake) with zero customer emails
                    sent_before_reinstate = len(sent_calls)
                    h_rein = make_handler()
                    h_rein.handle_reinstate_booking("BK-DIFFDROP", {})
                    rein_body = h_rein.send_json.call_args.args[0]
                    self.assertTrue(rein_body.get("success"))
                    self.assertEqual(rein_body.get("status"), "ASSIGNED")
                    self.assertEqual(len(sent_calls), sent_before_reinstate)
                    with db.get_connection() as conn:
                        row = conn.execute("SELECT status, pending_extra_charge FROM bookings WHERE id='BK-DIFFDROP'").fetchone()
                        self.assertEqual(row["status"], "ASSIGNED")
                        self.assertIsNone(row["pending_extra_charge"])

                    # 11. 60-second Retrieve / Unsend Email queue cancels before transmission
                    sent_before_q = len(sent_calls)
                    qmeta = server.enqueue_undoable_email(
                        "client@example.invalid", "Test Queued", "<p>Hi</p>", "Hi",
                        category="CONFIRMATION", reference="GA-DIFF1", booking_id="BK-DIFFDROP", delay_seconds=60
                    )
                    self.assertEqual(len(sent_calls), sent_before_q)
                    ret_body, ret_status = server.retrieve_queued_email(qmeta["queue_id"])
                    self.assertEqual(ret_status, 200)
                    self.assertTrue(ret_body.get("retrieved"))
                    # Even after worker runs, retrieved email is NEVER sent
                    with db.get_connection() as conn:
                        conn.execute("UPDATE queued_emails SET send_after = 0 WHERE id = ?", (qmeta["queue_id"],))
                        conn.commit()
                    server.process_queued_emails_once()
                    self.assertEqual(len(sent_calls), sent_before_q)

                    # 12. Dispatch manual-price booking in Congestion Charge zone (Novotel London Bridge SE1) auto-adds £18.00 Congestion Charge
                    h_cc = make_handler()
                    h_cc.handle_create_booking({
                        "source": "DISPATCH_PORTAL",
                        "customer_name": "Mr Nexus",
                        "customer_email": "info@ernest-sons.com",
                        "pickup_address": "St Pancras International, London, UK",
                        "dropoff_address": "Novotel London Bridge, 53-61 Southwark Bridge Rd, London SE1 9HH, UK",
                        "pickup_datetime": "2026-12-07 10:51",
                        "vehicle_class": "mercedes_v_class",
                        "service_type": "Hourly chauffeur service",
                        "hours_booked": 6,
                        "manual_price_enabled": True,
                        "manual_net_fare": "650.00",
                        "include_vat": False,
                        "send_confirmation": False,
                    })
                    cc_body, cc_status = h_cc.send_json.call_args.args
                    self.assertEqual(cc_status, 201)
                    self.assertEqual(cc_body["booking"]["congestion_charge"], 18.0)
                    self.assertEqual(cc_body["booking"]["total_fare"], 668.0)

                    # 13. Unified Sent Emails folder classifies CONFIRMATION, ARRIVAL, ALLOCATION, DISREGARD and returns full content
                    with db.get_connection() as conn:
                        conn.execute(
                            "INSERT INTO confirmations (id, booking_id, channel, recipient, subject, content, status, sent_at) VALUES (?, ?, 'EMAIL', ?, ?, ?, 'DELIVERED', ?)",
                            ("CNF-ALLOC-TEST", cc_body["booking"]["id"], "info@ernest-sons.com", "Chauffeur Assigned: GA-TEST1", "Full allocation email copy body", "2026-12-03 19:55:00"),
                        )
                        conn.commit()
                        sent_log = server.fetch_unified_email_log(conn, limit=2000)
                    alloc_row = next((r for r in sent_log if r.get("id") == "CNF-ALLOC-TEST"), None)
                    self.assertIsNotNone(alloc_row)
                    self.assertEqual(alloc_row["category"], "ALLOCATION")
                    self.assertEqual(alloc_row["content"], "Full allocation email copy body")

                    # 14. Driver updates parking charge & uploads receipt photo; Dispatch emails receipt attachment to client
                    cc_bid = cc_body["booking"]["id"]
                    with db.get_connection() as conn:
                        conn.execute("UPDATE bookings SET chauffeur_id = 'GA-CHF-03' WHERE id = ?", (cc_bid,))
                        conn.execute("UPDATE chauffeurs SET driver_token = 'tok-drv-test-14' WHERE id = 'GA-CHF-03'")
                        conn.commit()
                    tiny_jpg = "data:image/jpeg;base64," + server.base64.b64encode(b"\xff\xd8\xff\xe0TESTRECEIPT").decode("ascii")
                    h_dp = make_handler()
                    h_dp.handle_driver_parking({
                        "token": "tok-drv-test-14",
                        "booking_id": cc_bid,
                        "parking_fee": 18.50,
                        "notes": "Heathrow T5 Short Stay",
                        "filename": "t5_parking.jpg",
                        "mime_type": "image/jpeg",
                        "file_data": tiny_jpg,
                    })
                    dp_body = h_dp.send_json.call_args.args[0]
                    self.assertTrue(dp_body.get("success"))
                    self.assertEqual(dp_body["parking_fee"], 18.50)
                    self.assertEqual(dp_body["total_fare"], 686.50)  # 650 + 18 congestion + 18.50 parking (VAT off)
                    att_id = dp_body["attachment"]["id"]

                    # Dispatch emails the receipt attachment to client (via 60s Retrieve queue)
                    h_em = make_handler()
                    h_em.handle_email_booking_attachments(cc_bid, {
                        "recipient": "info@ernest-sons.com",
                        "attachment_ids": [att_id],
                    })
                    em_body = h_em.send_json.call_args.args[0]
                    self.assertTrue(em_body.get("success"))
                    self.assertTrue(em_body.get("queued"))
                    self.assertEqual(em_body.get("attachments_sent"), ["t5_parking.jpg"])

                    # 15. Cancellation with discounted partial capture (pre-auth) and partial refund (already captured)
                    with patch.object(server, "stripe_api_request") as mock_stripe:
                        mock_stripe.side_effect = [
                            {"id": "pi_part_hold_1", "status": "requires_capture", "amount": 20000},
                            {"id": "pi_part_hold_1", "status": "succeeded", "amount_received": 10000},
                        ]
                        st_hold, note_hold = server.settle_stripe_cancellation_payment("pi_part_hold_1", mode="PARTIAL_CHARGE", charge_amount_gbp=100.0)
                        self.assertEqual(st_hold, "PARTIALLY_CHARGED")
                        self.assertIn("£100.00", note_hold)
                        self.assertEqual(mock_stripe.call_args_list[1].kwargs["data"]["amount_to_capture"], "10000")

                        mock_stripe.reset_mock()
                        mock_stripe.side_effect = [
                            {"id": "pi_part_paid_2", "status": "succeeded", "amount_received": 20000},
                            {"id": "re_part_120", "status": "succeeded"},
                        ]
                        st_paid, note_paid = server.settle_stripe_cancellation_payment("pi_part_paid_2", mode="PARTIAL_CHARGE", charge_amount_gbp=80.0)
                        self.assertEqual(st_paid, "PARTIALLY_REFUNDED")
                        self.assertIn("£120.00", note_paid)
                        self.assertEqual(mock_stripe.call_args_list[1].kwargs["data"]["amount"], "12000")

    def test_email_reliability_allocation_retries_and_queue_recovery(self):
        import io
        import json
        import urllib.error
        import urllib.request

        # 1. Invoice HTML email wraps cleanly in <!doctype html>...</body>
        html_inv, plain_inv = dispatch_invoices.format_email_message("Ernest & Sons")
        self.assertIn("<!doctype html>", html_inv.lower())
        self.assertIn("</body>", html_inv.lower())
        self.assertIn("Dear Ernest & Sons", plain_inv)

        # 2. Resend HTTP 429 retries automatically and captures JSON error body on fatal 422
        class _FakeResp:
            status = 200
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self): return json.dumps({"id": "re_retry_ok_1"}).encode("utf-8")

        rate_limit_err = urllib.error.HTTPError(
            "https://api.resend.com/emails", 429, "Too Many Requests",
            {"Retry-After": "0"}, io.BytesIO(b'{"message":"Too many requests"}')
        )
        with patch.object(server, "get_configured_resend_key", return_value="re_test_key"), \
             patch.object(server, "_wait_for_resend_slot"), \
             patch.object(server.time, "sleep"), \
             patch.object(urllib.request, "urlopen", side_effect=[rate_limit_err, _FakeResp()]) as mock_open:
            ok, note = server.send_smtp_email("info@ernest-sons.com", "Invoice", html_inv, plain_inv)
            self.assertTrue(ok, note)
            self.assertEqual(mock_open.call_count, 2)
            self.assertEqual(getattr(server._EMAIL_TRACK_TLS, "last_resend_id", None), "re_retry_ok_1")

        fatal_err = urllib.error.HTTPError(
            "https://api.resend.com/emails", 422, "Unprocessable Entity",
            {}, io.BytesIO(b'{"message":"Domain not verified for sender"}')
        )
        with patch.object(server, "get_configured_resend_key", return_value="re_test_key"), \
             patch.object(server, "_wait_for_resend_slot"), \
             patch.object(server, "SMTP_HOST", ""), \
             patch.dict(os.environ, {"SMTP_HOST": "", "SMTP_USER": "", "SMTP_PASS": ""}), \
             patch.object(db, "get_setting", return_value=""), \
             patch.object(urllib.request, "urlopen", side_effect=fatal_err):
            ok, note = server.send_smtp_email("info@ernest-sons.com", "Invoice", html_inv, plain_inv)
            self.assertFalse(ok)
            self.assertIn("Domain not verified for sender", note)

        # 3. Queue recovery resets stuck SENDING rows & processes them with accurate SENT status
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "dispatch.db"
            with patch.object(db, "DB_FILE", str(db_path)):
                db.init_db()
                db.seed_data()
                with db.get_connection() as conn:
                    se_id = conn.execute(
                        """INSERT INTO sent_emails(category, reference, invoice_id, booking_id, recipient, subject, status, detail, sent_at)
                           VALUES ('INVOICE', 'GA-INV-0099', NULL, NULL, 'info@ernest-sons.com', 'GA Chauffeurs invoice GA-INV-0099', 'QUEUED', 'Queued', '2026-12-13 10:00:00')"""
                    ).lastrowid
                    conn.execute(
                        """INSERT INTO queued_emails(id, category, reference, sent_email_id, recipient, subject, html_content, text_content, status, created_at, send_after)
                           VALUES ('QEM-STUCK1', 'INVOICE', 'GA-INV-0099', ?, 'info@ernest-sons.com', 'GA Chauffeurs invoice GA-INV-0099', '<p>Hi</p>', 'Hi', 'SENDING', '2026-12-13 10:00:00', 1.0)""",
                        (se_id,),
                    )
                    conn.commit()

                server.recover_stuck_queued_emails()
                with db.get_connection() as conn:
                    st = conn.execute("SELECT status FROM queued_emails WHERE id='QEM-STUCK1'").fetchone()["status"]
                    self.assertEqual(st, "QUEUED")

                def fake_resend(to_email, subject, html_content, text_content="", reply_to=None, *, pdf_attachment=None, extra_attachments=None, bcc=None):
                    server._EMAIL_TRACK_TLS.last_resend_id = "re_q_99"
                    return True, "Delivered via Resend API"

                with patch.object(server, "send_smtp_email", side_effect=fake_resend), \
                     patch.object(server, "broadcast_event"):
                    processed = server.process_queued_emails_once()
                    self.assertEqual(processed, 1)

                with db.get_connection() as conn:
                    se_row = conn.execute("SELECT status, tracking_token, resend_email_id FROM sent_emails WHERE id=?", (se_id,)).fetchone()
                    self.assertEqual(se_row["status"], "SENT")
                    self.assertEqual(se_row["resend_email_id"], "re_q_99")
                    tok = se_row["tracking_token"]

                # Delivery delayed & failed tracking events update DB cleanly
                ev_delay = server.record_email_tracking_event("delivery_delayed", tracking_token=tok, notify=False)
                self.assertEqual(ev_delay["delivery_status"], "DELAYED")
                ev_fail = server.record_email_tracking_event("email.failed", tracking_token=tok, notify=False)
                self.assertEqual(ev_fail["delivery_status"], "FAILED")
                with db.get_connection() as conn:
                    se_after = conn.execute("SELECT status, detail FROM sent_emails WHERE id=?", (se_id,)).fetchone()
                    self.assertEqual(se_after["status"], "FAILED")
                    self.assertIn("failed", se_after["detail"].lower())

                # 4. Chauffeur allocation skips email when send_allocation_email=False
                handler_cls = next(c for c in vars(server).values() if isinstance(c, type) and hasattr(c, "handle_allocate_chauffeur"))
                h = handler_cls.__new__(handler_cls)
                h.headers = {}
                h.client_address = ("127.0.0.1", 0)
                h.send_json = Mock()
                with db.get_connection() as conn:
                    conn.execute(
                        """INSERT INTO bookings (
                            id, confirmation_code, customer_name, customer_phone, customer_email,
                            service_type, pickup_address, pickup_lat, pickup_lng,
                            dropoff_address, dropoff_lat, dropoff_lng, pickup_datetime,
                            vehicle_class, fare_amount, vat_amount, total_fare,
                            status, send_booking_confirmation, created_at, updated_at
                        ) VALUES (
                            'BK-ALLOC-OPT', 'GA-OPT1', 'Client', '+447700900099', 'info@ernest-sons.com',
                            'Airport arrival', 'Heathrow T5', 51.47, -0.45,
                            'Mayfair, London', 51.51, -0.15, '2026-12-15 10:00',
                            'mercedes_s_class', 165.0, 33.0, 198.0,
                            'CONFIRMED', 1, '2026-12-13 10:00:00', '2026-12-13 10:00:00'
                        )"""
                    )
                    conn.commit()
                with patch.object(server, "send_smtp_email") as mock_send, \
                     patch.object(server, "broadcast_event"):
                    h.handle_allocate_chauffeur("BK-ALLOC-OPT", {"chauffeur_id": "GA-CHF-01", "send_allocation_email": False})
                    self.assertTrue(h.send_json.call_args.args[0]["success"])
                    self.assertFalse(h.send_json.call_args.args[0]["allocation_email_sent"])
                    mock_send.assert_not_called()

    def test_whatsapp_arrival_cloud_api_and_fallback(self):
        import io
        import json
        import urllib.error
        import urllib.request
        import whatsapp_notify

        # 1. Phone normalization & Meta template param sanitization
        self.assertEqual(whatsapp_notify.normalize_whatsapp_phone("07886 622 082"), "447886622082")
        self.assertEqual(whatsapp_notify.normalize_whatsapp_phone("+44 (0)7886-622082"), "447886622082")
        self.assertEqual(whatsapp_notify.normalize_whatsapp_phone("0041 22 555 1234"), "41225551234")
        self.assertEqual(whatsapp_notify.normalize_whatsapp_phone(""), "")
        self.assertEqual(whatsapp_notify.sanitize_template_param("Line 1\n\t   Line 2"), "Line 1 Line 2")
        sample_wa = whatsapp_notify.build_arrival_whatsapp(
            {"confirmation_code": "GA-WA01", "customer_name": "Alex Client", "customer_phone": "07700 900123", "pickup_address": "Heathrow T5"},
            {"name": "George", "vehicle_model": "Mercedes-Benz S-Class", "license_plate": "HN76 GYG", "phone": "+44 7886 622082"},
        )
        self.assertIn("Your GA Chauffeur has arrived for booking GA-WA01.", sample_wa["text"])
        self.assertNotIn("services driver", sample_wa["text"].lower())
        self.assertIn("Please contact us should you require any further assistance.", sample_wa["text"])

        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "dispatch.db"
            with patch.object(db, "DB_FILE", str(db_path)):
                db.init_db()
                db.seed_data()
                with db.get_connection() as conn:
                    conn.execute(
                        """INSERT INTO bookings (
                            id, confirmation_code, customer_name, customer_phone, customer_email,
                            service_type, pickup_address, pickup_lat, pickup_lng,
                            dropoff_address, dropoff_lat, dropoff_lng, pickup_datetime,
                            vehicle_class, fare_amount, vat_amount, total_fare,
                            status, chauffeur_id, send_booking_confirmation, send_arrival_notification, created_at, updated_at
                        ) VALUES (
                            'BK-WA1', 'GA-WA01', 'Alex Client', '07700 900123', 'alex@example.invalid',
                            'Airport arrival', 'Heathrow Terminal 5', 51.47, -0.45,
                            'Mayfair, London', 51.51, -0.15, '2026-12-15 10:00',
                            'mercedes_s_class', 165.0, 33.0, 198.0,
                            'EN_ROUTE', 'GA-CHF-01', 1, 1, '2026-12-13 10:00:00', '2026-12-13 10:00:00'
                        )"""
                    )
                    conn.commit()

                handler_cls = next(c for c in vars(server).values() if isinstance(c, type) and hasattr(c, "handle_live_action"))

                def make_handler():
                    h = handler_cls.__new__(handler_cls)
                    h.headers = {}
                    h.client_address = ("127.0.0.1", 0)
                    h.send_json = Mock()
                    return h

                # 2. Without Meta API credentials: sends arrival email + returns 1-tap wa.me fallback URL
                with patch.dict(os.environ, {"WHATSAPP_ACCESS_TOKEN": "", "WHATSAPP_PHONE_NUMBER_ID": ""}), \
                     patch.object(server, "send_smtp_email", return_value=(True, "Delivered via Resend API")), \
                     patch.object(server, "broadcast_event"):
                    h1 = make_handler()
                    h1.handle_live_action("BK-WA1", {"action": "ARRIVED"})
                    r1 = h1.send_json.call_args.args[0]
                    self.assertTrue(r1["success"])
                    self.assertTrue(r1["arrival_email_sent"])
                    self.assertFalse(r1["arrival_whatsapp_sent"])
                    self.assertEqual(r1["arrival_whatsapp_status"], "fallback")
                    self.assertTrue(r1["arrival_whatsapp_url"].startswith("https://wa.me/447700900123?text="))

                # 3. With Meta Cloud API configured: sends BOTH WhatsApp template & email automatically and logs it
                with db.get_connection() as conn:
                    conn.execute("UPDATE bookings SET status='EN_ROUTE' WHERE id='BK-WA1'")
                    conn.commit()

                captured = {}
                class _FakeWAResp:
                    status = 200
                    def __enter__(self): return self
                    def __exit__(self, *a): return False
                    def read(self): return json.dumps({"messages": [{"id": "wamid.HBgMNDQ3NzAwOTAwMTIz"}]}).encode("utf-8")

                def fake_wa_open(req, timeout=15, context=None):
                    captured["url"] = req.full_url
                    captured["auth"] = req.get_header("Authorization")
                    captured["body"] = json.loads(req.data.decode("utf-8"))
                    return _FakeWAResp()

                with patch.dict(os.environ, {
                    "WHATSAPP_ACCESS_TOKEN": "EAAG_TEST_TOKEN",
                    "WHATSAPP_PHONE_NUMBER_ID": "1234567890",
                    "WHATSAPP_ARRIVAL_TEMPLATE": "chauffeur_arrived",
                    "WHATSAPP_TEMPLATE_LANG": "en_GB",
                    "WHATSAPP_SEND_MODE": "template",
                }), \
                     patch.object(urllib.request, "urlopen", side_effect=fake_wa_open), \
                     patch.object(server, "send_smtp_email", return_value=(True, "Delivered via Resend API")), \
                     patch.object(server, "broadcast_event"):
                    h2 = make_handler()
                    h2.handle_live_action("BK-WA1", {"action": "ARRIVED"})
                    r2 = h2.send_json.call_args.args[0]
                    self.assertTrue(r2["arrival_email_sent"])
                    self.assertTrue(r2["arrival_whatsapp_sent"])
                    self.assertEqual(r2["arrival_whatsapp_status"], "sent")
                    self.assertEqual(r2["arrival_whatsapp_url"], "")
                    self.assertEqual(captured["url"], "https://graph.facebook.com/v21.0/1234567890/messages")
                    self.assertEqual(captured["auth"], "Bearer EAAG_TEST_TOKEN")
                    self.assertEqual(captured["body"]["to"], "447700900123")
                    self.assertEqual(captured["body"]["type"], "template")
                    self.assertEqual(captured["body"]["template"]["name"], "chauffeur_arrived")
                    self.assertEqual(len(captured["body"]["template"]["components"][0]["parameters"]), 6)

                with db.get_connection() as conn:
                    wa_log = conn.execute("SELECT * FROM sent_emails WHERE category='WHATSAPP' AND booking_id='BK-WA1'").fetchone()
                    self.assertIsNotNone(wa_log)
                    self.assertEqual(wa_log["status"], "DELIVERED")
                    self.assertIn("wamid.HBgMNDQ3NzAwOTAwMTIz", wa_log["detail"])

                # 4. When Meta API fails (HTTP 400): logs FAILED error detail AND returns 1-tap wa.me fallback URL
                with db.get_connection() as conn:
                    conn.execute("UPDATE bookings SET status='EN_ROUTE' WHERE id='BK-WA1'")
                    conn.commit()
                meta_err = urllib.error.HTTPError(
                    "https://graph.facebook.com/v21.0/1234567890/messages", 400, "Bad Request",
                    {}, io.BytesIO(b'{"error":{"message":"Template name does not exist","code":132001}}')
                )
                with patch.dict(os.environ, {
                    "WHATSAPP_ACCESS_TOKEN": "EAAG_TEST_TOKEN",
                    "WHATSAPP_PHONE_NUMBER_ID": "1234567890",
                }), \
                     patch.object(urllib.request, "urlopen", side_effect=meta_err), \
                     patch.object(server, "send_smtp_email", return_value=(True, "Delivered via Resend API")), \
                     patch.object(server, "broadcast_event"):
                    h3 = make_handler()
                    h3.handle_live_action("BK-WA1", {"action": "ARRIVED"})
                    r3 = h3.send_json.call_args.args[0]
                    self.assertFalse(r3["arrival_whatsapp_sent"])
                    self.assertEqual(r3["arrival_whatsapp_status"], "failed")
                    self.assertIn("Template name does not exist", r3["arrival_whatsapp_note"])
                    self.assertTrue(r3["arrival_whatsapp_url"].startswith("https://wa.me/447700900123?text="))
