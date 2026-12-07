import base64
import hashlib
import hmac
import io
import json
import os
import struct
import tempfile
import time
import unittest
from email.message import Message
from pathlib import Path
from unittest.mock import Mock, patch

import db
import dispatch_security as security
import server

SECRET = base64.b32encode(b'12345678901234567890').decode()
USER = dict(id=0, username='test-admin', role='admin', display_name='Test Admin', version='version-1')


def code_at(now):
    raw = hmac.new(base64.b32decode(SECRET), struct.pack('>Q', int(now)//30), hashlib.sha1).digest()
    offset = raw[-1] & 15
    return str((struct.unpack('>I',raw[offset:offset+4])[0]&0x7fffffff)%1000000).zfill(6)


class SecurityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.dbpatch = patch.object(db, 'DB_FILE', str(Path(self.temp.name)/'test.db'))
        self.dbpatch.start(); self.addCleanup(self.dbpatch.stop)
        self.env = patch.dict(os.environ, {'DISPATCH_TOTP_SECRETS': json.dumps({'test-admin': SECRET}), 'DISPATCH_TRUSTED_PROXY_CIDRS': '', 'DISPATCH_TRUSTED_IP_HEADER':'', 'RESEND_WEBHOOK_SECRET':'whsec_'+base64.b64encode(b'test-secret').decode()}, clear=False)
        self.env.start(); self.addCleanup(self.env.stop)
        db.init_db()

    def handler(self, path, payload, headers=None):
        handler = server.DispatchRequestHandler.__new__(server.DispatchRequestHandler)
        raw = json.dumps(payload).encode()
        handler.headers = Message()
        for key,value in {'Content-Type':'application/json','Content-Length':str(len(raw)), **(headers or {})}.items():
            handler.headers[key]=value
        handler.path=path; handler.command='POST'; handler.client_address=('127.0.0.1',12345)
        handler.rfile=io.BytesIO(raw); handler.wfile=io.BytesIO()
        handler.send_json=Mock(); handler.send_response=Mock(); handler.send_header=Mock(); handler.end_headers=Mock()
        return handler

    def test_totp_rfc_vector_and_replay(self):
        self.assertEqual(code_at(59),'287082')
        self.assertTrue(security.verify_totp('test-admin','287082',now=59))
        self.assertFalse(security.verify_totp('test-admin','287082',now=59))
        self.assertFalse(security.verify_totp('test-admin','287082',now=200))
        self.assertFalse(security.verify_totp('unknown','287082',now=59))

    def test_password_and_totp_rotation_revoke_sessions(self):
        token,age=security.create_session(USER,'192.0.2.1','version-1',True)
        headers={'Cookie':security.cookie(token,age)}
        self.assertEqual(security.session(headers,lambda _:USER,'192.0.2.1')['username'],'test-admin')
        # Roaming mobile/Wi-Fi sessions remain signed in across IP changes by default
        self.assertEqual(security.session(headers,lambda _:USER,'192.0.2.2')['username'],'test-admin')
        # Strict IP pinning remains enforceable via DISPATCH_STRICT_SESSION_IP=1
        with patch.dict(os.environ, {'DISPATCH_STRICT_SESSION_IP': '1'}):
            self.assertIsNone(security.session(headers,lambda _:USER,'192.0.2.99'))
        self.assertIsNone(security.session(headers,lambda _:dict(USER,version='changed'),'192.0.2.1'))
        self.assertIsNone(security.session(headers,lambda _:None,'192.0.2.1'))
        with db.get_connection() as conn:
            row=conn.execute('SELECT * FROM secure_sessions').fetchone()
            self.assertNotIn(token,tuple(row)); self.assertNotIn('192.0.2.1',tuple(row))
            conn.execute('UPDATE secure_sessions SET expires=0')
        self.assertIsNone(security.session(headers,lambda _:USER,'192.0.2.1'))
        old=security.credential_version('pass','test-admin')
        with patch.dict(os.environ,{'DISPATCH_TOTP_SECRETS':'{}'}):
            self.assertNotEqual(old,security.credential_version('pass','test-admin'))

    def test_logout_revokes_server_session(self):
        token,age=security.create_session(USER,'192.0.2.1','version-1')
        headers={'Cookie':security.cookie(token,age)}
        security.logout(headers)
        self.assertIsNone(security.session(headers,lambda _:USER,'192.0.2.1'))
        self.assertIn('Secure; HttpOnly; SameSite=Lax',security.cookie(token,age))

    def test_account_and_ip_limits_survive_new_connections(self):
        for _ in range(10): self.assertTrue(security.reserve_attempt('192.0.2.1','admin'))
        self.assertFalse(security.reserve_attempt('192.0.2.2','ADMIN'))
        for n in range(20): self.assertTrue(security.reserve_attempt('192.0.2.3',str(n)))
        self.assertFalse(security.reserve_attempt('192.0.2.3','fresh'))
        with patch.object(security.time,'time',return_value=time.time()+901):
            self.assertTrue(security.reserve_attempt('192.0.2.1','admin'))

    def test_forwarded_ip_ignored_without_trusted_peer(self):
        headers={'X-Forwarded-For':'1.2.3.4, 198.51.100.8'}
        self.assertEqual(security.client_ip(headers,'192.0.2.1'),'192.0.2.1')
        with patch.dict(os.environ,{'DISPATCH_TRUSTED_PROXY_CIDRS':'10.0.0.0/8','DISPATCH_TRUSTED_IP_HEADER':'X-Forwarded-For'}):
            self.assertEqual(security.client_ip(headers,'10.0.0.1'),'198.51.100.8')
            self.assertEqual(security.client_ip(headers,'192.0.2.1'),'192.0.2.1')
            with self.assertRaises(ValueError):security.client_ip({},'10.0.0.1')

    def test_legacy_credentials_no_longer_authenticate_requests(self):
        for headers in ({'Authorization':'Bearer old'}, {'Cookie':'ga_dispatch_auth=old'}, {'Authorization':'Basic YWRtaW46cGFzcw=='}):
            self.assertIsNone(server.resolve_auth_user(headers,{'auth_token':['old']}))

    def test_login_needs_password_and_second_factor(self):
        payload=dict(username='test-admin',password='test-password',otp=code_at(time.time()),remember=True)
        with patch.object(server,'DISPATCH_ADMIN_USER','test-admin'),patch.object(server,'DISPATCH_ADMIN_PASS','test-password'):
            bad=self.handler('/api/login',dict(payload,otp='000000'),{'Origin':'https://dispatch.gachauffeurs.co.uk'})
            bad.do_POST(); self.assertEqual(bad.send_json.call_args.args[1],401)
            good=self.handler('/api/login',payload,{'Origin':'https://dispatch.gachauffeurs.co.uk'})
            good.do_POST(); good.send_response.assert_called_with(200)
            result=json.loads(good.wfile.getvalue()); self.assertTrue(result['success']); self.assertNotIn('token',result)
            cookies=[args[0][1] for args in good.send_header.call_args_list if args[0][0]=='Set-Cookie']
            self.assertTrue(any('HttpOnly' in cookie for cookie in cookies))

    def test_cross_origin_login_rejected_before_password_check(self):
        h=self.handler('/api/login',{'username':'test-admin','password':'x'},{'Origin':'https://evil.example'})
        with patch.object(server,'authenticate_user') as auth:
            h.do_POST(); auth.assert_not_called()
        self.assertEqual(h.send_json.call_args.args[1],403)

    def test_public_no_charge_rejected_without_db_or_payment(self):
        for payload in ({'test_no_charge':True},{'payment_mode':'TEST_PREAUTH'}):
            h=self.handler('/api/bookings',payload)
            with patch.object(server.db,'get_connection') as conn, patch.object(server,'stripe_create_preauth_hold') as stripe:
                h.handle_create_booking(payload); conn.assert_not_called();stripe.assert_not_called()
            self.assertEqual(h.send_json.call_args.args[1],403)

    def test_staff_only_no_charge_flag_proceeds_to_normal_validation(self):
        h=self.handler('/api/bookings',{'test_no_charge':True})
        with patch.object(server,'check_auth',return_value=True):h.handle_create_booking({'test_no_charge':True})
        self.assertEqual(h.send_json.call_args.args[1],400)
        self.assertIn('Missing required',h.send_json.call_args.args[0]['error'])

    def test_body_limit_rejected_before_reading(self):
        h=self.handler('/api/bookings',{})
        h.headers.replace_header('Content-Length',str(100*1024*1024));h.rfile=Mock()
        h.do_POST();h.rfile.read.assert_not_called()
        self.assertEqual(h.send_json.call_args.args[1],413)

    def test_resend_raw_signature_and_age(self):
        raw=b'{"type":"email.opened"}'
        headers={'svix-id':'evt-test','svix-timestamp':'1000'}
        sig=base64.b64encode(hmac.new(b'test-secret',b'evt-test.1000.'+raw,hashlib.sha256).digest()).decode()
        headers['svix-signature']='v1,'+sig
        self.assertTrue(security.verify_resend(raw,headers,now=1000))
        self.assertFalse(security.verify_resend(raw+b' ',headers,now=1000))
        self.assertFalse(security.verify_resend(raw,headers,now=1301))
        self.assertFalse(security.verify_resend(raw,{},now=1000))

    def test_unsigned_webhook_rejected_without_tracking_mutation(self):
        h=self.handler('/api/webhooks/resend',{'type':'email.opened','data':{'email_id':'test'}})
        with patch.object(server,'record_email_tracking_event') as tracking:
            h.do_POST();tracking.assert_not_called()
        self.assertEqual(h.send_json.call_args.args[1],401)

if __name__=='__main__':unittest.main()
