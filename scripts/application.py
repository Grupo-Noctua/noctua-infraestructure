"""Local AWS Academy deployment driver (Python 3.10+ and AWS CLI v2).

Uses an AWS CLI profile with the lab's three temporary credential fields. Does not
copy these credentials into EC2s, images, SSM requests or generated n8n files.
"""

import argparse
import base64
import datetime
import hashlib
import io
import ipaddress
import json
from pathlib import Path
import re
import secrets
import subprocess
import tarfile
import tempfile
import time
import uuid


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SCHEMA = ROOT / 'files/database/script-noctua.sql'
PROPOSAL_WORKFLOW = ROOT / 'Workflow - Textract.json'
PROPOSAL_FIELDS = ('aws_credential_id', 'bedrock_credential_id', 'pinecone_credential_id',
                   'bucket', 'start_function', 'get_text_function')
IMAGE_PATTERN = r'docker\.io/[a-z0-9_-]+/[a-z0-9_.-]+@sha256:[0-9a-f]{64}'
FINAL_STACK_FAILURES = {'ROLLBACK_COMPLETE', 'ROLLBACK_FAILED', 'UPDATE_ROLLBACK_COMPLETE',
                        'UPDATE_ROLLBACK_FAILED', 'CREATE_FAILED', 'UPDATE_FAILED', 'DELETE_FAILED'}


class AwsError(RuntimeError):
    pass


def aws(config, service, operation, payload=None):
    args = ['aws', service, operation, '--region', config['region'], '--output', 'json', '--no-cli-pager']
    if config.get('profile'):
        args += ['--profile', config['profile']]
    with tempfile.TemporaryDirectory(prefix='noctua-aws-') as directory:
        if payload is not None:
            path = Path(directory) / 'request.json'
            path.write_text(json.dumps(payload), encoding='utf-8')
            args += ['--cli-input-json', 'file://' + str(path)]
        result = subprocess.run(args, text=True, capture_output=True, timeout=180)
    if result.returncode:
        raise AwsError(result.stderr.strip())
    return json.loads(result.stdout) if result.stdout.strip() else {}


def validate_config(config, images=False):
    if config.get('region') != 'us-east-1':
        raise ValueError('The current base network uses us-east-1a; use us-east-1')
    if not re.fullmatch(r'[a-zA-Z][a-zA-Z0-9-]{0,127}', config['stack_name']):
        raise ValueError('Invalid application stack name')
    network = ipaddress.ip_network(config['frontend_ingress_cidr'], strict=False)
    if network.version != 4:
        raise ValueError('Frontend ingress must be IPv4')
    if network.prefixlen == 0 and not config.get('tls_parameter'):
        raise ValueError('Use a restricted CIDR for HTTP validation, or configure TLS before public access')
    if type(config.get('athena_enabled')) is not bool:
        raise ValueError('athena_enabled must be a JSON boolean')
    for key in ['db_password_parameter', 'dockerhub_credentials_parameter', 'tls_parameter']:
        value = config.get(key, '')
        if (key == 'db_password_parameter' or value) and not re.fullmatch(r'/[a-zA-Z0-9_./-]+', value):
            raise ValueError(f'Invalid SSM parameter name: {key}')
    if not re.fullmatch(r'[a-zA-Z0-9_.-]+', config['server_name']):
        raise ValueError('Invalid server_name')
    if config.get('tls_parameter') and config['server_name'] == '_':
        raise ValueError('TLS requires server_name matching your certificate')
    proposal = config.get('n8n_proposal')
    if proposal is not None:
        if not isinstance(proposal, dict) or not re.fullmatch(
                r'/[a-zA-Z0-9_./-]+', str(proposal.get('api_key_parameter', ''))):
            raise ValueError('n8n_proposal.api_key_parameter must name a SecureString in SSM')
        for key in PROPOSAL_FIELDS:
            if not isinstance(proposal.get(key), str) or not re.fullmatch(r'[A-Za-z0-9_.:/-]+', proposal[key]):
                raise ValueError(f'Invalid or missing n8n_proposal.{key}')
        if 'mysql_credential_id' in proposal and (
                not isinstance(proposal['mysql_credential_id'], str)
                or not re.fullmatch(r'[A-Za-z0-9_.:/-]+', proposal['mysql_credential_id'])):
            raise ValueError('Invalid n8n_proposal.mysql_credential_id')
    if images:
        for key in ['backend_image', 'frontend_image']:
            if not re.fullmatch(IMAGE_PATTERN, config[key]):
                raise ValueError(f'{key} must be a docker.io image pinned by sha256 digest')
        alternate = config.get('frontend_image_b', '')
        if not isinstance(alternate, str) or (alternate and not re.fullmatch(IMAGE_PATTERN, alternate)):
            raise ValueError('frontend_image_b must be empty or a Docker Hub sha256 digest')
        if alternate == config['frontend_image']:
            raise ValueError('frontend_image_b must differ from frontend_image')


def stack(config, name):
    return aws(config, 'cloudformation', 'describe-stacks', {'StackName': name})['Stacks'][0]


def outputs(data):
    return {entry['OutputKey']: entry['OutputValue'] for entry in data.get('Outputs', [])}


def proposal_target(compute):
    target = outputs(compute)
    if (compute['StackStatus'] not in {'CREATE_COMPLETE', 'UPDATE_COMPLETE'}
            or not re.fullmatch(r'i-[0-9a-f]{8,17}', target.get('N8nInstanceId', ''))
            or not re.fullmatch(r'sg-[0-9a-f]{8,17}', target.get('N8nSecurityGroupId', ''))):
        raise ValueError('Compute stack must expose the private n8n instance and security group; run compute-n8n-plan')
    ipaddress.IPv4Address(target.get('N8nPrivateIp', ''))
    return target


def stack_exists(config, name):
    try:
        stack(config, name)
        return True
    except AwsError as error:
        if 'does not exist' in str(error):
            return False
        raise


def create_plan(config, name, template, parameters, description):
    aws(config, 'cloudformation', 'validate-template', {'TemplateBody': template})
    exists = stack_exists(config, name)
    if exists and stack(config, name)['StackStatus'] == 'REVIEW_IN_PROGRESS':
        exists = False
    change_name = 'noctua-' + uuid.uuid4().hex[:16]
    result = aws(config, 'cloudformation', 'create-change-set', {
        'StackName': name, 'ChangeSetName': change_name,
        'ChangeSetType': 'UPDATE' if exists else 'CREATE',
        'TemplateBody': template, 'Parameters': parameters,
        'Description': description,
    })
    deadline = time.monotonic() + 300
    while time.monotonic() < deadline:
        plan = aws(config, 'cloudformation', 'describe-change-set', {'ChangeSetName': result['Id']})
        if plan['Status'] == 'CREATE_COMPLETE':
            print('Change set:', result['Id'])
            for change in plan.get('Changes', []):
                resource = change['ResourceChange']
                print(resource['Action'], resource['LogicalResourceId'],
                      'Replacement=' + resource.get('Replacement', 'n/a'))
            print('Review the changes, then use apply --change-set with this ARN.')
            return plan
        if plan['Status'] == 'FAILED':
            reason = plan.get('StatusReason', '')
            if "didn't contain changes" in reason or 'No updates are to be performed' in reason:
                print('No infrastructure changes.')
                return None
            raise RuntimeError(reason)
        time.sleep(3)
    raise TimeoutError('CloudFormation change set did not finish')


def plan_application(config, proposal_network=False):
    exports = aws(config, 'cloudformation', 'list-exports')['Exports']
    available = {item['Name'] for item in exports}
    required = {'VPC-ID', 'PUBLIC-SUBNET', 'PRIVATE-BACKEND', 'PRIVATE-DB'}
    if not required.issubset(available):
        raise ValueError('Base network exports missing: ' + ', '.join(sorted(required - available)))
    mapping = {
        'InstanceProfileName': 'instance_profile', 'FrontendIngressCidr': 'frontend_ingress_cidr',
        'FrontendInstanceType': 'frontend_instance_type', 'BackendInstanceType': 'backend_instance_type',
        'DatabaseInstanceType': 'database_instance_type',
    }
    parameters = [{'ParameterKey': key, 'ParameterValue': config[value]} for key, value in mapping.items()]
    n8n_target = proposal_target(stack(config, config['compute_stack_name'])) if (
        config.get('n8n_proposal') or proposal_network) else {}
    parameters.append({'ParameterKey': 'N8nSecurityGroupId',
                       'ParameterValue': n8n_target.get('N8nSecurityGroupId', 'disabled')})
    # Preserve parameters not managed by the config during updates (e.g. enlarged data volume).
    if stack_exists(config, config['stack_name']):
        current = stack(config, config['stack_name'])
        if current['StackStatus'] != 'REVIEW_IN_PROGRESS':
            for parameter in current.get('Parameters', []):
                if parameter['ParameterKey'] not in mapping and parameter['ParameterKey'] != 'N8nSecurityGroupId':
                    parameters.append({'ParameterKey': parameter['ParameterKey'], 'UsePreviousValue': True})
    create_plan(config, config['stack_name'], (ROOT / 'files/application.yaml').read_text(), parameters,
                'Noctua application layer, Docker Hub and instance role credentials')


def apply_plan(config, change_set):
    plan = aws(config, 'cloudformation', 'describe-change-set', {'ChangeSetName': change_set})
    if plan['StackName'] not in {config['stack_name'], config['compute_stack_name']}:
        raise ValueError('Change set does not belong to either configured Noctua stack')
    aws(config, 'cloudformation', 'execute-change-set', {'ChangeSetName': change_set})
    deadline = time.monotonic() + 2400
    while time.monotonic() < deadline:
        data = stack(config, plan['StackName'])
        status = data['StackStatus']
        execution = aws(config, 'cloudformation', 'describe-change-set', {'ChangeSetName': change_set})
        if execution['ExecutionStatus'] == 'EXECUTE_COMPLETE' and status in {'CREATE_COMPLETE', 'UPDATE_COMPLETE'}:
            print('Stack ready:', plan['StackName'])
            return
        if status in FINAL_STACK_FAILURES:
            raise RuntimeError(f'Stack failed: {status}; inspect CloudFormation events')
        time.sleep(10)
    raise TimeoutError('Stack did not finish within 40 minutes; inspect AWS before retrying')


def wait_ssm(config, instance_ids):
    deadline = time.monotonic() + 1200
    while time.monotonic() < deadline:
        response = aws(config, 'ssm', 'describe-instance-information', {
            'Filters': [{'Key': 'InstanceIds', 'Values': instance_ids}]})
        online = {item['InstanceId'] for item in response['InstanceInformationList'] if item['PingStatus'] == 'Online'}
        if set(instance_ids).issubset(online):
            return
        time.sleep(10)
    raise TimeoutError('Instances are not Online in SSM; inspect role, agent and NAT connectivity')


def frontend_instances(config, out):
    if 'FrontendInstanceIds' in out:
        ids = [value.strip() for value in out['FrontendInstanceIds'].split(',') if value.strip()]
    elif 'FrontendAutoScalingGroupName' in out:
        groups = aws(config, 'autoscaling', 'describe-auto-scaling-groups', {
            'AutoScalingGroupNames': [out['FrontendAutoScalingGroupName']]})['AutoScalingGroups']
        if len(groups) != 1:
            raise ValueError('Frontend Auto Scaling Group is missing')
        group = groups[0]
        instances = group.get('Instances', [])
        if len(instances) < int(group['DesiredCapacity']) or any(
                item['LifecycleState'] != 'InService' or item['HealthStatus'] != 'Healthy' for item in instances):
            raise ValueError('Wait for all frontend ASG instances to be InService and Healthy')
        ids = [item['InstanceId'] for item in instances]
    else:
        ids = [out['FrontendInstanceId']] if out.get('FrontendInstanceId') else []
    if not ids or len(set(ids)) != len(ids) or set(ids) & {out.get('DatabaseInstanceId'), out.get('BackendInstanceId')}:
        raise ValueError('Missing or duplicate frontend instance IDs')
    if config.get('frontend_image_b') and len(ids) < 2:
        raise ValueError('frontend_image_b requires at least two frontend instances')
    return sorted(ids)


def frontend_targets(config, remote, out):
    images = [config['frontend_image']]
    if config.get('frontend_image_b'):
        images.append(config['frontend_image_b'])
    return [(fid, {**remote, 'frontend_image': images[index % len(images)],
                   'frontend_asset_images': images})
            for index, fid in enumerate(frontend_instances(config, out))]


def deployment_context(config):
    validate_config(config, images=True)
    data = stack(config, config['stack_name'])
    if data['StackStatus'] not in {'CREATE_COMPLETE', 'UPDATE_COMPLETE'}:
        raise RuntimeError('Application stack must be healthy before deployment')
    out = outputs(data)
    compute = stack(config, config['compute_stack_name']) if config['athena_enabled'] or config.get('n8n_proposal') else {}
    analytics = outputs(compute)
    keys = ['region', 'backend_image', 'frontend_image', 'db_password_parameter',
            'dockerhub_credentials_parameter', 'tls_parameter', 'server_name', 'athena_enabled', 'backend_memory']
    remote = {key: config[key] for key in keys}
    remote.update({
        'backend_private_ip': out['BackendPrivateIp'], 'database_private_ip': out['DatabasePrivateIp'],
        'database_volume_id': out['DatabaseVolumeId'], 'backup_bucket': out['DatabaseBackupBucket'],
        'athena_database': analytics.get('GlueDatabaseName', ''),
        'athena_workgroup': analytics.get('AthenaWorkGroupName', 'primary'),
    })
    if config['athena_enabled'] and not remote['athena_database']:
        raise ValueError('Glue database output is missing from compute stack')
    frontend_ids = frontend_instances(config, out)
    # Freeze the discovered fleet for all steps of this deployment.
    out['FrontendInstanceIds'] = ','.join(frontend_ids)
    ids = [out[key] for key in ['DatabaseInstanceId', 'BackendInstanceId']] + frontend_ids
    if config.get('n8n_proposal'):
        target = proposal_target(compute)
        if out.get('N8nSecurityGroupId') != target['N8nSecurityGroupId']:
            raise ValueError('Apply the application change set to configure access to the n8n security group')
        if target['N8nInstanceId'] in ids:
            raise ValueError('n8n must use a dedicated instance')
        ids.append(target['N8nInstanceId'])
        out['N8nInstanceId'] = target['N8nInstanceId']
        remote['n8n_private_ip'] = target['N8nPrivateIp']
    wait_ssm(config, ids)
    return remote, out


def package_sources(schema_path, proposal_path=None):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode='w:gz') as archive:
        files = [(ROOT / 'scripts/remote_application.py', 'remote_application.py'),
                 (schema_path, 'schema.sql')]
        if proposal_path:
            files.append((proposal_path, 'proposal.json'))
        for path, name in files:
            archive.add(path, arcname=name, recursive=False)
    return buffer.getvalue()


def remote_commands(action, config, package):
    if action not in {'database', 'backend', 'frontend-assets', 'frontend', 'n8n-proposal', 'proposal-database', 'n8n-mysql',
                      'verify-backend', 'verify-frontend'}:
        raise ValueError('Invalid remote action')
    encoded = base64.b64encode(package).decode()
    context = base64.b64encode(json.dumps(config).encode()).decode()
    checksum = hashlib.sha256(package).hexdigest()
    return [
        'set -eu', 'umask 077', 'work=$(mktemp -d)', "trap 'rm -rf \"$work\"' EXIT",
        f"printf '%s' '{encoded}' | base64 -d > \"$work/package.tar.gz\"",
        f'echo "{checksum}  $work/package.tar.gz" | sha256sum -c -',
        'tar -xzf "$work/package.tar.gz" -C "$work"',
        f"printf '%s' '{context}' | base64 -d > \"$work/config.json\"",
        f'python3 "$work/remote_application.py" {action} "$work/config.json"',
    ]


def deployment_request(config, schema_path):
    remote, out = deployment_context(config)
    package = package_sources(schema_path)
    steps = [{'component': 'database', 'instanceId': out['DatabaseInstanceId'],
              'commands': remote_commands('database', remote, package)}]
    if config.get('n8n_proposal'):
        proposal = {'mysql_credential_id': 'noctua-mysql', **config['n8n_proposal']}
        prefix = config['db_password_parameter'].rsplit('/', 1)[0]
        writer = {
            'region': config['region'], 'n8n_private_ip': remote['n8n_private_ip'],
            'db_password_parameter': config['db_password_parameter'],
            'writer_password_parameter': prefix + '/n8n-password',
            'mysql_ca_parameter': prefix + '/n8n-ca',
            'n8n_api_key_parameter': proposal['api_key_parameter'],
            'initialize_writer_secret': True,
        }
        if len({writer[key] for key in ('db_password_parameter', 'writer_password_parameter',
                                        'mysql_ca_parameter', 'n8n_api_key_parameter')}) != 4:
            raise ValueError('Password, API key, CA and reader password require separate SSM parameters')
        steps.append({'component': 'proposal-database', 'instanceId': out['DatabaseInstanceId'],
                      'commands': remote_commands('proposal-database', writer, package)})
        credential = {**writer, 'database_private_ip': remote['database_private_ip'],
                      'mysql_credential_id': proposal['mysql_credential_id']}
        steps.append({'component': 'n8n-mysql', 'instanceId': out['N8nInstanceId'],
                      'commands': remote_commands('n8n-mysql', credential, package)})
        n8n_config = {'region': config['region'], 'n8n_proposal': proposal}
        steps.append({'component': 'n8n-proposal', 'instanceId': out['N8nInstanceId'],
                      'commands': remote_commands('n8n-proposal', n8n_config,
                                                  package_sources(schema_path, PROPOSAL_WORKFLOW))})
    steps.append({'component': 'backend', 'instanceId': out['BackendInstanceId'],
                  'commands': remote_commands('backend', remote, package)})
    targets = frontend_targets(config, remote, out)
    # Every frontend must have the new assets before any node serves the new HTML.
    for fid, node_config in targets:
        steps.append({'component': 'frontend-assets', 'instanceId': fid,
                      'commands': remote_commands('frontend-assets', node_config, package)})
    for fid, node_config in targets:
        steps.append({'component': 'frontend', 'instanceId': fid, 'image': node_config['frontend_image'],
                      'commands': remote_commands('frontend', node_config, package)})
    return {'region': config['region'], 'stackName': config['stack_name'],
            'generatedAt': datetime.datetime.now(datetime.timezone.utc).isoformat(),
            'frontendIp': out.get('FrontendPublicIp', out.get('FrontendLoadBalancerDnsName', '')),
            'athenaEnabled': config['athena_enabled'], 'steps': steps}


def send_and_wait(config, step):
    result = aws(config, 'ssm', 'send-command', {
        'DocumentName': 'AWS-RunShellScript', 'InstanceIds': [step['instanceId']],
        'Comment': 'Noctua deploy ' + step['component'], 'TimeoutSeconds': 600,
        'Parameters': {'commands': step['commands'], 'executionTimeout': ['3600']},
    })
    command_id = result['Command']['CommandId']
    print(step['component'], 'SSM command:', command_id, flush=True)
    deadline = time.monotonic() + 4200
    while time.monotonic() < deadline:
        try:
            status = aws(config, 'ssm', 'get-command-invocation', {
                'CommandId': command_id, 'InstanceId': step['instanceId']})
        except AwsError as error:
            if 'InvocationDoesNotExist' in str(error):
                time.sleep(5)
                continue
            raise
        if status['Status'] == 'Success' and status['ResponseCode'] == 0:
            print(status.get('StandardOutputContent', '').strip())
            return
        if status['Status'] not in {'Pending', 'InProgress', 'Delayed', 'Cancelling'}:
            raise RuntimeError(f"{step['component']} failed: {status['Status']}; inspect SSM command {command_id}")
        time.sleep(10)
    raise TimeoutError(f'SSM command {command_id} did not finish; inspect it before another deployment')


def compute_n8n_plan(config):
    # Preserve the live stack, including any legacy database or out-of-band resources.
    from cloudformation_yaml import load_template
    name = config['compute_stack_name']
    current = stack(config, name)
    live = aws(config, 'cloudformation', 'get-template', {'StackName': name, 'TemplateStage': 'Original'})['TemplateBody']
    template = load_template(live) if isinstance(live, str) else live
    source = load_template((ROOT / 'files/compute.yaml').read_text(encoding='utf-8'))
    resources = template['Resources']
    resources['N8nSecurityGroup'] = source['Resources']['N8nSecurityGroup']
    if 'EC2N8N' in resources:
        resources['EC2N8N']['Properties']['SecurityGroupIds'] = [{'Ref': 'N8nSecurityGroup'}]
    else:
        resources['EC2N8N'] = source['Resources']['EC2N8N']
    for logical_id in ('StartTextractLambda', 'GetTextLambda'):
        resources[logical_id] = source['Resources'][logical_id]
    template.setdefault('Outputs', {}).update({key: value for key, value in source['Outputs'].items()
                                               if key.startswith(('N8n', 'StartTextract', 'GetText', 'Proposals'))})
    create_plan(config, name, json.dumps(template),
                [{'ParameterKey': item['ParameterKey'], 'UsePreviousValue': True}
                 for item in current.get('Parameters', [])], 'Configure private n8n and Textract for proposal uploads')


def retire_database_plan(config):
    # Require the new application infrastructure and a completed deployment before retiring the old EC2.
    remote, out = deployment_context(config)
    package = package_sources(DEFAULT_SCHEMA)
    targets = [('backend', out['BackendInstanceId'], remote)] + [
        ('frontend', fid, node_config) for fid, node_config in frontend_targets(config, remote, out)]
    for component, fid, node_config in targets:
        send_and_wait(config, {'component': 'verify-' + component, 'instanceId': fid,
                              'commands': remote_commands('verify-' + component, node_config, package)})
    print('New application validated before planning legacy removal. Frontend:',
          out.get('FrontendLoadBalancerDnsName', out.get('FrontendPublicIp', '')))
    name = config['compute_stack_name']
    current = stack(config, name)
    response = aws(config, 'cloudformation', 'get-template', {'StackName': name, 'TemplateStage': 'Original'})
    template = response['TemplateBody']
    if isinstance(template, str):
        # Convert short CloudFormation YAML tags without losing intrinsic functions.
        from cloudformation_yaml import load_template
        template = load_template(template)
    resource = template.get('Resources', {}).get('EC2Database')
    if not resource:
        print('Old EC2Database is already absent from the deployed compute template.')
        return
    if resource.get('Type') != 'AWS::EC2::Instance':
        raise ValueError('EC2Database is not the expected EC2 instance')
    del template['Resources']['EC2Database']
    plan = create_plan(config, name, json.dumps(template),
                       [{'ParameterKey': item['ParameterKey'], 'UsePreviousValue': True}
                        for item in current.get('Parameters', [])],
                       'Retire unused legacy MySQL EC2 after application migration')
    if plan:
        changes = [change['ResourceChange'] for change in plan.get('Changes', [])]
        if len(changes) != 1 or changes[0]['Action'] != 'Remove' or changes[0]['LogicalResourceId'] != 'EC2Database':
            aws(config, 'cloudformation', 'delete-change-set', {'ChangeSetName': plan['ChangeSetId']})
            raise RuntimeError('Unexpected changes in retirement plan; change set deleted')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, default=ROOT / 'files/application.local.json')
    sub = parser.add_subparsers(dest='action', required=True)
    plan = sub.add_parser('plan')
    plan.add_argument('--proposal-network', action='store_true',
                      help='Prepare private n8n routes before Bedrock/Pinecone credentials are available')
    for name in ['compute-n8n-plan', 'init-db-secret', 'retire-database-plan']:
        sub.add_parser(name)
    apply = sub.add_parser('apply')
    apply.add_argument('--change-set', required=True)
    for name in ['prepare', 'deploy']:
        command = sub.add_parser(name)
        command.add_argument('--schema', type=Path, default=DEFAULT_SCHEMA,
                             help='SQL bootstrap file (default: files/database/script-noctua.sql, includes sample data)')
    args = parser.parse_args()
    config = json.loads(args.config.read_text(encoding='utf-8-sig'))
    validate_config(config)
    identity = aws(config, 'sts', 'get-caller-identity')
    print('AWS account:', identity['Account'], '| region:', config['region'])
    if args.action == 'plan':
        plan_application(config, proposal_network=args.proposal_network)
    elif args.action == 'compute-n8n-plan':
        compute_n8n_plan(config)
    elif args.action == 'apply':
        apply_plan(config, args.change_set)
    elif args.action == 'init-db-secret':
        # Overwrite is deliberately false: re-running must not rotate an in-use password.
        aws(config, 'ssm', 'put-parameter', {
            'Name': config['db_password_parameter'], 'Type': 'SecureString',
            'Value': secrets.token_hex(32), 'Overwrite': False,
        })
        print('Database password created as SecureString. Its value was not printed.')
    elif args.action == 'retire-database-plan':
        retire_database_plan(config)
    else:
        request = deployment_request(config, args.schema)
        if args.action == 'prepare':
            path = ROOT / 'files/application-deployment.json'
            path.write_text(json.dumps(request, indent=2), encoding='utf-8')
            print('Fresh n8n deployment request:', path)
        else:
            for step in request['steps']:
                send_and_wait(config, step)
            print('Application deployed. Frontend IP:', request['frontendIp'])
            print('Athena validated:', request['athenaEnabled'])


if __name__ == '__main__':
    try:
        main()
    except (AwsError, ValueError, RuntimeError, TimeoutError) as error:
        raise SystemExit(str(error))
