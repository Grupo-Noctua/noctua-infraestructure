"""Validate proposal installation and the production Nginx route in isolated Docker containers.

Uses the real n8n public API and deploy_proposal(), with dummy credentials and no
external network. Does not touch the local n8n volume or any AWS resource.
"""

import argparse
import contextlib
import io
import json
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import time
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
if sys.platform == 'win32':
    sys.modules.setdefault('fcntl', Mock())
import remote_application as remote

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--n8n-image', default='noctua-infraestructure-n8n')
    parser.add_argument('--frontend-image', default='elersonalves/noctua-frontend:release-20261204-propostas-01')
    args = parser.parse_args()
    name = 'noctua-proposal-check-' + secrets.token_hex(4)

    def docker(*args, input=None, check=True):
        return subprocess.run(['docker', *args], input=input, text=True, encoding='utf-8',
                              capture_output=True, check=check, timeout=90)

    def request(method, path, data=None, headers=None, port=5678, multipart=False, pdf=False):
        program = """
const fs = require('fs');
const x = JSON.parse(fs.readFileSync(0, 'utf8'));
(async () => {
  const body = x.multipart ? new FormData() : x.data == null ? undefined : JSON.stringify(x.data);
  if (x.multipart) body.set('quantidadeConsultores', '1');
  if (x.pdf) {
    body.set('senioridades', '["Junior"]');
    body.set('pdf', new Blob(['%PDF-1.7\\n'], {type: 'application/pdf'}), 'proposta.pdf');
  }
  const res = await fetch(`http://127.0.0.1:${x.port}${x.path}`, {
    method: x.method, headers: x.headers, body
  });
  console.log(JSON.stringify({status: res.status, body: await res.text(), cookie: res.headers.get('set-cookie')}));
})().catch(error => { console.error(error.message); process.exit(1); });
"""
        payload = dict(method=method, path=path, data=data, headers=headers or {},
                       port=port, multipart=multipart, pdf=pdf)
        return json.loads(docker('exec', '-i', name, 'node', '-e', program,
                                 input=json.dumps(payload)).stdout)

    class Transport:
        @contextlib.contextmanager
        def open(self, req, timeout=None):
            response = request(req.get_method(), req.full_url.split(':5678')[1],
                               json.loads(req.data) if req.data else None, dict(req.header_items()))
            assert 200 <= response['status'] < 300, (req.get_method(), req.full_url, response)
            yield io.StringIO(response['body'])

    try:
        docker('run', '-d', '--name', name, '--network', 'none',
               '-e', 'N8N_DIAGNOSTICS_ENABLED=false', '-e', 'N8N_VERSION_NOTIFICATIONS_ENABLED=false',
               '-e', 'N8N_TEMPLATES_ENABLED=false', '-e', 'N8N_SECURE_COOKIE=false', args.n8n_image)
        deadline = time.monotonic() + 150
        while True:
            try:
                health = request('GET', '/healthz/readiness')
                if health['status'] == 200 and json.loads(health['body']).get('status') == 'ok':
                    break
            except (subprocess.CalledProcessError, json.JSONDecodeError):
                pass
            if time.monotonic() >= deadline:
                logs = docker('logs', '--tail', '60', name, check=False)
                raise RuntimeError('Disposable n8n did not start:\n' + logs.stdout + logs.stderr)
            time.sleep(1)

        owner = request('POST', '/rest/owner/setup', {
            'email': 'offline@example.com', 'firstName': 'Offline', 'lastName': 'Test',
            'password': secrets.token_hex(16) + 'Aa9!', 'instanceType': 'personal',
        }, {'Content-Type': 'application/json'})
        assert owner['status'] == 200 and owner['cookie'], owner
        session = {'Content-Type': 'application/json', 'Cookie': owner['cookie'].split(';')[0]}
        key = request('POST', '/rest/api-keys', {
            'label': 'Disposable offline deployment', 'expiresAt': None,
            'scopes': ['workflow:list', 'workflow:create', 'workflow:update', 'workflow:activate',
                       'credential:create'],
        }, session)
        assert key['status'] == 200, key
        api_key = json.loads(key['body'])['data']['rawApiKey']
        auth = {'Content-Type': 'application/json', 'X-N8N-API-KEY': api_key}

        credential_ids = {}
        for kind, data in [
            ('aws', {'region': 'us-east-1', 'accessKeyId': 'DUMMY', 'secretAccessKey': 'DUMMY'}),
            ('pineconeApi', {'apiKey': 'DUMMY'}),
            ('mySql', {'host': '127.0.0.1', 'database': 'NOCTUA', 'user': 'dummy', 'password': 'DUMMY'}),
        ]:
            response = request('POST', '/api/v1/credentials', {
                'name': 'Offline ' + kind, 'type': kind, 'data': data,
            }, auth)
            assert response['status'] == 200, response
            credential_ids[kind] = json.loads(response['body'])['id']
        config = {'region': 'us-east-1', 'n8n_proposal': {
            'api_key_parameter': '/offline/api-key',
            'aws_credential_id': credential_ids['aws'],
            'bedrock_credential_id': credential_ids['aws'],
            'pinecone_credential_id': credential_ids['pineconeApi'],
            'mysql_credential_id': credential_ids['mySql'],
            'bucket': 'offline-bucket', 'start_function': 'offline-start', 'get_text_function': 'offline-get',
        }}
        source = ROOT / 'Workflow - Textract.json'

        def environment(*cmd, **kwargs):
            if cmd[:2] == ('aws', 'ssm'):
                return Mock(stdout=json.dumps({'Parameter': {'Type': 'SecureString', 'Value': api_key}}))
            if cmd[:2] in [('docker', 'update'), ('docker', 'start')]:
                return Mock(stdout='')
            if cmd[0] == 'curl':
                response = request('POST', remote.PROPOSAL_PATH, multipart=True)
                return Mock(stdout=response['body'] + '\n' + str(response['status']))
            raise AssertionError(cmd)

        with patch.object(remote, 'run', side_effect=environment), \
                patch.object(remote.shutil, 'which', return_value='/usr/bin/aws'), \
                patch.object(remote, 'build_opener', return_value=Transport()):
            remote.deploy_proposal(config, source)
            remote.deploy_proposal(config, source)
        workflows = request('GET', '/api/v1/workflows', headers=auth)
        installed = json.loads(workflows['body'])['data']
        assert len(installed) == 1 and installed[0]['active'], installed
        workflow = installed[0]
        assert workflow['activeVersionId'] == workflow['versionId'], workflow
        nodes = {node['name']: node for node in workflow['nodes']}
        assert nodes['Upload a file']['parameters']['bucketName'] == 'offline-bucket'
        assert nodes['START Textract']['parameters']['function'] == 'offline-start'
        assert nodes['GET Text']['parameters']['function'] == 'offline-get'
        assert nodes['AI Agent']['type'] == '@n8n/n8n-nodes-langchain.agent'

        with tempfile.TemporaryDirectory(prefix='noctua-proposal-') as directory:
            path = Path(directory) / 'frontend.conf'
            path.write_text(remote.nginx_configuration('127.0.0.1', n8n_ip='127.0.0.1'), encoding='utf-8')
            docker('run', '-d', '--name', name + '-frontend', '--network', 'container:' + name,
                   '-e', 'NGINX_ENVSUBST_TEMPLATE_DIR=/nonexistent',
                   '-v', f'{path}:/etc/nginx/conf.d/default.conf:ro', args.frontend_image)
            docker('exec', name + '-frontend', 'nginx', '-t')
            for proto, origin in [('http', 'http://127.0.0.1:8080'), ('https', 'https://127.0.0.1:8080')]:
                response = request('POST', remote.PROPOSAL_PATH, port=8080, multipart=True,
                                   headers={'Origin': origin, 'X-Forwarded-Proto': proto})
                assert response['status'] == 400 and 'PDF' in response['body'], response
            response = request('POST', remote.PROPOSAL_PATH, port=8080, multipart=True,
                               headers={'Origin': 'https://other.example.com'})
            assert response['status'] == 403, response
            assert request('GET', remote.PROPOSAL_PATH, port=8080)['status'] == 405
            assert request('POST', '/webhook-test/noctua/proposta', port=8080, multipart=True)['status'] == 404
            assert request('POST', '/webhook/other-workflow', port=8080, multipart=True)['status'] == 404
            # Network-none guarantees the asynchronous AWS portion cannot reach external services.
            accepted = request('POST', remote.PROPOSAL_PATH, port=8080, multipart=True, pdf=True,
                               headers={'Origin': 'http://127.0.0.1:8080'})
            assert accepted['status'] == 202, accepted
            receipt = json.loads(accepted['body'])
            assert receipt['status'] == 'accepted' and isinstance(receipt['executionId'], str), receipt
            print('PASS: real n8n API create/update/publish, credential mapping, isolated rejection, '
                  'multipart acceptance, Nginx same-origin upload and forwarded HTTPS, method/path/origin restrictions.')
    finally:
        docker('rm', '-f', name + '-frontend', name, check=False)


if __name__ == '__main__':
    main()
