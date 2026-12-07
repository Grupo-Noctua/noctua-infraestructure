"""Prepare the private MySQL writer after the regular infrastructure deployment.

No Bedrock/Pinecone credentials are needed. Prepares the MySQL user and creates/
updates/tests its n8n credential. Passwords stay in SSM SecureString and n8n.
"""

import argparse
import json
from pathlib import Path
import re
import secrets

import application


def prepare(config, parameter, api_key_parameter='/noctua/lab/n8n/proposal-api-key',
            ca_parameter='/noctua/lab/mysql/n8n-ca'):
    if not re.fullmatch(r'/[a-zA-Z0-9_./-]+', parameter) or parameter == config['db_password_parameter']:
        raise ValueError('Use a separate SSM parameter for the n8n writer')
    for name in (api_key_parameter, ca_parameter):
        if not re.fullmatch(r'/[a-zA-Z0-9_./-]+', name):
            raise ValueError('Invalid SSM parameter name')
    if len({parameter, api_key_parameter, ca_parameter, config['db_password_parameter']}) != 4:
        raise ValueError('Password, API key, CA and reader password require separate SSM parameters')
    database = application.stack(config, config['stack_name'])
    if database['StackStatus'] not in {'CREATE_COMPLETE', 'UPDATE_COMPLETE'}:
        raise ValueError('Complete the application stack first')
    out = application.outputs(database)
    target = application.proposal_target(application.stack(config, config['compute_stack_name']))
    if out.get('N8nSecurityGroupId') != target['N8nSecurityGroupId']:
        raise ValueError('Apply application.yaml with N8nSecurityGroupId before preparing the writer')
    # Check the live template, not just a historical output: older deployments only
    # opened frontend -> n8n and have no n8n -> MySQL rule.
    template = application.aws(config, 'cloudformation', 'get-template', {
        'StackName': config['stack_name'],
    })['TemplateBody']
    from cloudformation_yaml import load_template
    template = load_template(template) if isinstance(template, str) else template
    if 'DatabaseN8nIngress' not in template.get('Resources', {}):
        raise ValueError('Apply the updated application.yaml: DatabaseN8nIngress is missing')
    application.wait_ssm(config, [out['DatabaseInstanceId'], target['N8nInstanceId']])
    api_parameters = application.aws(config, 'ssm', 'describe-parameters', {
        'ParameterFilters': [{'Key': 'Name', 'Option': 'Equals', 'Values': [api_key_parameter]}],
    })['Parameters']
    if not api_parameters or api_parameters[0]['Type'] != 'SecureString':
        raise ValueError('Create the new n8n owner/API key and store it as SecureString at ' + api_key_parameter)
    # Inspect metadata only; never retrieve a password on the workstation.
    parameters = application.aws(config, 'ssm', 'describe-parameters', {
        'ParameterFilters': [{'Key': 'Name', 'Option': 'Equals', 'Values': [parameter]}],
    })['Parameters']
    if parameters:
        if parameters[0]['Type'] != 'SecureString':
            raise ValueError('Writer password must be a SecureString')
    else:
        application.aws(config, 'ssm', 'put-parameter', {
            'Name': parameter, 'Type': 'SecureString', 'Value': secrets.token_hex(32),
            'Overwrite': False,
        })
    remote = {
        'region': config['region'], 'n8n_private_ip': target['N8nPrivateIp'],
        'writer_password_parameter': parameter,
        'db_password_parameter': config['db_password_parameter'],
        'mysql_ca_parameter': ca_parameter,
    }
    application.send_and_wait(config, {
        'component': 'proposal-database', 'instanceId': out['DatabaseInstanceId'],
        'commands': application.remote_commands(
            'proposal-database', remote, application.package_sources(application.DEFAULT_SCHEMA)),
    })
    credential_config = {
        **remote, 'database_private_ip': out['DatabasePrivateIp'],
        'n8n_api_key_parameter': api_key_parameter,
    }
    application.send_and_wait(config, {
        'component': 'n8n-mysql', 'instanceId': target['N8nInstanceId'],
        'commands': application.remote_commands(
            'n8n-mysql', credential_config, application.package_sources(application.DEFAULT_SCHEMA)),
    })
    print(json.dumps({
        'host': out['DatabasePrivateIp'], 'port': 3306, 'database': 'NOCTUA',
        'user': 'noctua_n8n', 'ssl': True, 'password_parameter': parameter,
        'mysql_credential_id': 'noctua-mysql',
        'next': 'Select Noctua MySQL (SSM) in the updated workflow. For automated deploy set mysql_credential_id to noctua-mysql.',
    }, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, default=application.ROOT / 'files/application.local.json')
    parser.add_argument('--password-parameter', default='/noctua/lab/mysql/n8n-password')
    parser.add_argument('--api-key-parameter', default='/noctua/lab/n8n/proposal-api-key')
    parser.add_argument('--ca-parameter', default='/noctua/lab/mysql/n8n-ca')
    args = parser.parse_args()
    prepare(json.loads(args.config.read_text(encoding='utf-8-sig')), args.password_parameter,
            args.api_key_parameter, args.ca_parameter)


if __name__ == '__main__':
    main()
