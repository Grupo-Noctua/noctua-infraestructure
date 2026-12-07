"""Test automatic writer creation and n8n credential provisioning using real MySQL.

Creates disposable containers on an internal Docker network. SSM is stubbed;
database SQL, TLS, n8n credential create/update and connection tests are real.
"""

import argparse
import contextlib
import io
import json
from pathlib import Path
import secrets
import subprocess
import sys
import time
from urllib.error import HTTPError
from urllib.parse import urlsplit
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
if sys.platform == 'win32':
    sys.modules.setdefault('fcntl', Mock())
import remote_application as remote


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--n8n-image', default='noctua-infraestructure-n8n')
    parser.add_argument('--mysql-image', default='mysql:8.0')
    args = parser.parse_args()
    name = 'noctua-mysql-check-' + secrets.token_hex(4)
    mysql_name = name + '-db'
    password = secrets.token_hex(32)

    def docker(*args, input=None, check=True):
        return subprocess.run(['docker', *args], input=input, text=True, encoding='utf-8',
                              capture_output=True, check=check, timeout=180)

    def sql(query, check=True):
        result = docker('exec', '-i', mysql_name, 'mysql', '-uroot', '--batch', '--raw',
                        '--default-character-set=utf8mb4',
                        '--skip-column-names', input=query, check=check)
        return result.stdout.strip() if check else result

    def request(method, path, data=None, headers=None, multipart=False):
        program = """
const fs = require('fs');
const x = JSON.parse(fs.readFileSync(0, 'utf8'));
(async () => {
  let body = x.data == null ? undefined : JSON.stringify(x.data);
  if (x.multipart) {
    body = new FormData();
    body.set('quantidadeConsultores', x.data.quantidadeConsultores);
    body.set('senioridades', x.data.senioridades);
    body.set('pdf', new Blob(['%PDF-1.7\\n'], {type: 'application/pdf'}), x.data.filename);
  }
  const res = await fetch('http://127.0.0.1:5678' + x.path, {
    method: x.method, headers: x.headers,
    body,
  });
  console.log(JSON.stringify({status: res.status, body: await res.text(), cookie: res.headers.get('set-cookie')}));
})().catch(error => { console.error(error.message); process.exit(1); });
"""
        return json.loads(docker('exec', '-i', name, 'node', '-e', program,
                                input=json.dumps(dict(method=method, path=path, data=data,
                                                      headers=headers or {}, multipart=multipart))).stdout)

    class Transport:
        @contextlib.contextmanager
        def open(self, req, timeout=None):
            response = request(req.get_method(), urlsplit(req.full_url).path,
                               json.loads(req.data) if req.data else None, dict(req.header_items()))
            if response['status'] >= 400:
                raise HTTPError(req.full_url, response['status'], 'API error', {}, None)
            yield io.StringIO(response['body'])

    try:
        docker('network', 'create', '--internal', name)
        docker('run', '-d', '--name', mysql_name, '--network', name,
               '-e', 'MYSQL_ALLOW_EMPTY_PASSWORD=yes', args.mysql_image,
               '--require-secure-transport=ON', '--skip-name-resolve')
        docker('run', '-d', '--name', name, '--network', name,
               '-e', 'N8N_DIAGNOSTICS_ENABLED=false', '-e', 'N8N_VERSION_NOTIFICATIONS_ENABLED=false',
               '-e', 'N8N_TEMPLATES_ENABLED=false', '-e', 'N8N_SECURE_COOKIE=false', args.n8n_image)
        deadline = time.monotonic() + 180
        while True:
            try:
                ready = request('GET', '/healthz/readiness')
                db_ready = sql('SELECT 1;', check=False)
                if ready['status'] == 200 and db_ready.returncode == 0:
                    break
            except (subprocess.CalledProcessError, json.JSONDecodeError):
                pass
            if time.monotonic() >= deadline:
                raise RuntimeError('Disposable n8n/MySQL startup timed out')
            time.sleep(2)

        owner = request('POST', '/rest/owner/setup', {
            'email': 'offline@example.com', 'firstName': 'Offline', 'lastName': 'Test',
            'password': secrets.token_hex(16) + 'Aa9!', 'instanceType': 'personal',
        }, {'Content-Type': 'application/json'})
        assert owner['status'] == 200, owner['status']
        key = request('POST', '/rest/api-keys', {
            'label': 'Offline MySQL check', 'expiresAt': None,
            'scopes': ['credential:create', 'credential:read', 'credential:update', 'credential:list',
                       'workflow:create', 'workflow:activate', 'execution:read'],
        }, {'Content-Type': 'application/json', 'Cookie': owner['cookie'].split(';')[0]})
        assert key['status'] == 200, key['status']
        api_key = json.loads(key['body'])['data']['rawApiKey']
        sql((ROOT / 'files/database/script-noctua.sql').read_text(encoding='utf-8'))
        network_info = json.loads(docker('network', 'inspect', name).stdout)[0]
        ips = {entry['Name']: entry['IPv4Address'].split('/')[0]
               for entry in network_info['Containers'].values()}
        ca = docker('exec', mysql_name, 'cat', '/var/lib/mysql/ca.pem').stdout
        config = {
            'region': 'us-east-1', 'n8n_private_ip': ips[name], 'database_private_ip': ips[mysql_name],
            'db_password_parameter': '/offline/reader', 'writer_password_parameter': '/offline/writer',
            'mysql_ca_parameter': '/offline/ca', 'n8n_api_key_parameter': '/offline/api-key',
        }
        with patch.object(remote, 'mysql', side_effect=sql), \
                patch.object(remote, 'db_password', return_value=password), \
                patch.object(remote, 'Path') as path, patch.object(remote, 'aws') as aws:
            path.return_value.read_text.return_value = ca
            remote.prepare_proposal_database(config)
            assert aws.call_args.args[1:3] == ('ssm', 'put-parameter')
            assert '--value=' + remote.mysql_ca_certificate(ca) in aws.call_args.args

        grants = sql(f"SHOW GRANTS FOR 'noctua_n8n'@'{ips[name]}';")
        assert sql(f"SELECT ssl_type FROM mysql.user WHERE User='noctua_n8n' AND Host='{ips[name]}';") == 'ANY'
        assert 'SELECT, INSERT, UPDATE, DELETE' in grants

        def environment(*cmd, **kwargs):
            if cmd[:2] == ('aws', 'ssm'):
                return Mock(stdout=json.dumps({'Parameter': {'Type': 'SecureString', 'Value': api_key}}))
            if cmd[:2] in [('docker', 'update'), ('docker', 'start')]:
                return Mock(stdout='')
            raise AssertionError(cmd[:2])

        with patch.object(remote, 'run', side_effect=environment), \
                patch.object(remote.shutil, 'which', return_value='/usr/bin/aws'), \
                patch.object(remote, 'build_opener', return_value=Transport()), \
                patch.object(remote, 'aws', return_value={'Parameter': {'Value': ca}}), \
                patch.object(remote, 'db_password', return_value=password) as db_password:
            remote.install_mysql_credential(config)
            remote.install_mysql_credential(config)
            db_password.return_value = 'incorrect-password-' + 'x' * 32
            try:
                remote.install_mysql_credential(config)
            except RuntimeError as error:
                assert 'connection test failed' in str(error)
            else:
                raise AssertionError('Invalid MySQL password was accepted')
            db_password.return_value = password
            remote.install_mysql_credential(config)
        credentials = request('GET', '/api/v1/credentials', headers={'X-N8N-API-KEY': api_key})
        items = json.loads(credentials['body'])['data']
        assert len(items) == 1 and items[0]['id'] == remote.MYSQL_CREDENTIAL_ID
        print('PASS: real MySQL schema/writer/TLS, n8n credential create/update/test, '
              'stable ID, invalid password detection and successful retry.')
        from proposal_persistence_checks import check_persistence
        check_persistence(request, sql, api_key)
    finally:
        docker('rm', '-f', '-v', name, mysql_name, check=False)
        docker('network', 'rm', name, check=False)


if __name__ == '__main__':
    main()
