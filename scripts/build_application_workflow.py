"""Sync maintained deployment code into application-n8n-noctua.json."""

import argparse
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TARGET = ROOT / 'application-n8n-noctua.json'


def build():
    workflow = json.loads(TARGET.read_text(encoding='utf-8-sig'))
    nodes = {node['name']: node for node in workflow['nodes']}
    nodes['Build deployment request']['parameters']['jsCode'] = (
        ROOT / 'files/application/build-deployment.js').read_text(encoding='utf-8')
    nodes['Inputs and credentials']['parameters']['content'] = (
        '## 1. Inputs and AWS credential\n'
        'Configure files/application.local.json with published image digests. Compose mounts '
        'application.yaml, scripts/remote_application.py, database/script-noctua.sql and '
        'Workflow - Textract.json as proposal.json.\n\n'
        'Optional n8n_proposal prepares the database writer, creates/tests its n8n MySQL credential, '
        'then publishes Textract before backend/frontend deployment. Configure AWS/Bedrock/Pinecone '
        'credential IDs and the API-key SecureString on the private n8n first. '
        'mysql_credential_id defaults to noctua-mysql.\n\n'
        'Select the SAME AWS credential (us-east-1 + current session token) in all FOUR HTTP nodes. '
        'Create the database reader SecureString before running. The writer SecureString is '
        'created on the database instance and reused on redeploys. Run only one deployment at a time.')
    nodes['Deployment validation']['parameters']['content'] = (
        '## 3. Deploy and validate\n'
        'Database -> optional proposal-database -> n8n-mysql (connection test) -> n8n-proposal '
        '-> backend -> assets on ALL frontends -> each frontend. '
        'Optional frontend_image_b alternates A/B images across sorted instance IDs. '
        'Both asset sets are staged on every frontend before HTML changes. '
        'Each SSM command must return Success + exit 0 before the next step.\n\n'
        'Remote script waits for bootstrap-ready. Commands may continue if n8n stops: '
        'inspect CommandId before retrying. Final output includes results and logs '
        'for every instance and the load balancer URL.')
    return workflow


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    result = json.dumps(build(), ensure_ascii=False, indent=2) + '\n'
    if args.check:
        if TARGET.read_text(encoding='utf-8-sig') != result:
            raise SystemExit('Workflow out of date: run python scripts/build_application_workflow.py')
        print('Application workflow is up to date.')
    else:
        TARGET.write_text(result, encoding='utf-8')
        print('Generated ' + TARGET.name)


if __name__ == '__main__':
    main()
