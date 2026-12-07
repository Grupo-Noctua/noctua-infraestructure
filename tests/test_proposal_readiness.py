"""Regression checks for deployment preparation and the private database writer."""

import copy
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

from test_application import configuration, proposal_configuration

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import application
import prepare_proposal_database as writer
import remote_application as remote
from cloudformation_yaml import load_template


class WriterTests(unittest.TestCase):
    def test_remote_aws_supports_cli_v1_and_disables_v2_pager(self):
        with patch.dict(remote.os.environ, {'AWS_PAGER': 'more'}), \
                patch.object(remote.subprocess, 'run', return_value=Mock(
                    returncode=0, stdout='{"Parameters": []}')) as process:
            self.assertEqual(remote.aws({'region': 'us-east-1'}, 'ssm', 'describe-parameters'),
                             {'Parameters': []})
        self.assertNotIn('--no-cli-pager', process.call_args.args[0])
        self.assertEqual(process.call_args.kwargs['env']['AWS_PAGER'], '')

    def test_mysql_ca_removes_only_trailing_nul_padding_before_cli_and_n8n(self):
        pem = '-----BEGIN CERTIFICATE-----\ncertificate\n-----END CERTIFICATE-----\n'
        with patch.object(remote.ssl, 'create_default_context') as tls:
            self.assertEqual(remote.mysql_ca_certificate(pem + '\x00 \r\n'), pem)
            tls.assert_called_once_with(cadata=pem)
            with self.assertRaisesRegex(ValueError, 'interior NUL'):
                remote.mysql_ca_certificate(pem.replace('certificate', 'cert\x00ificate'))
            self.assertEqual(tls.call_count, 1)
        with self.assertRaises(remote.ssl.SSLError):
            remote.mysql_ca_certificate('invalid certificate\x00')

    def test_writer_publishes_normalized_ca_without_modifying_mysql_files(self):
        config = {'region': 'us-east-1', 'n8n_private_ip': '10.0.2.50',
                  'writer_password_parameter': '/writer', 'db_password_parameter': '/reader',
                  'mysql_ca_parameter': '/ca'}
        pem = '-----BEGIN CERTIFICATE-----\ncertificate\n-----END CERTIFICATE-----\n'
        with patch.object(remote, 'db_password', return_value='a' * 64), \
                patch.object(remote, 'mysql', side_effect=['11', '', '10.0.2.50']), \
                patch.object(remote.Path, 'read_text', return_value=pem + '\x00'), \
                patch.object(remote.Path, 'write_text') as write, \
                patch.object(remote.ssl, 'create_default_context'), \
                patch.object(remote, 'aws') as aws:
            remote.prepare_proposal_database(config)
        aws.assert_called_once_with(config, 'ssm', 'put-parameter', '--name', '/ca',
                                    '--type', 'String', '--value=' + pem, '--overwrite')
        write.assert_not_called()

    def test_first_deploy_creates_writer_secret_on_instance_without_overwrite(self):
        config = {'region': 'us-east-1', 'writer_password_parameter': '/noctua/lab/mysql/n8n-password'}
        captured = {}
        def capture(*args, **kwargs):
            uri = args[args.index('--cli-input-json') + 1]
            self.assertTrue(uri.startswith('file://'))
            path = Path(uri.removeprefix('file://'))
            self.assertNotEqual(str(path), '/dev/stdin')
            captured.update(path=path, payload=json.loads(path.read_text()))
            self.assertNotIn('input', kwargs)
            if sys.platform != 'win32':
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        with patch.object(remote, 'aws', return_value={'Parameters': []}), \
                patch.object(remote, 'run', side_effect=capture) as run:
            remote.ensure_writer_secret(config)
        self.assertEqual(run.call_count, 1)
        payload = captured['payload']
        self.assertEqual(payload['Type'], 'SecureString')
        self.assertEqual(payload['Name'], config['writer_password_parameter'])
        self.assertFalse(payload['Overwrite'])
        self.assertRegex(payload['Value'], r'^[a-f0-9]{64}$')
        self.assertNotIn(payload['Value'], ' '.join(run.call_args.args))
        self.assertFalse(captured['path'].exists())
        self.assertFalse(captured['path'].parent.exists())

    def test_redeploy_reuses_writer_secret_and_rejects_wrong_parameter_type(self):
        config = {'region': 'us-east-1', 'writer_password_parameter': '/writer'}
        with patch.object(remote, 'aws', return_value={'Parameters': [{'Type': 'SecureString'}]}), \
                patch.object(remote, 'run') as run:
            remote.ensure_writer_secret(config)
            run.assert_not_called()
        with patch.object(remote, 'aws', return_value={'Parameters': [{'Type': 'String'}]}), \
                patch.object(remote, 'run') as run:
            with self.assertRaisesRegex(ValueError, 'SecureString'):
                remote.ensure_writer_secret(config)
            run.assert_not_called()

    def test_secret_creation_race_reuses_winner_but_real_failures_stop_deploy(self):
        config = {'region': 'us-east-1', 'writer_password_parameter': '/writer'}
        for after, fails in [([{'Type': 'SecureString'}], False), ([], True)]:
            paths = []
            def fail(*args, **kwargs):
                paths.append(Path(args[args.index('--cli-input-json') + 1].removeprefix('file://')))
                self.assertTrue(paths[-1].exists())
                raise RuntimeError('aws failed')
            with patch.object(remote, 'aws', side_effect=[{'Parameters': []}, {'Parameters': after}]), \
                    patch.object(remote, 'run', side_effect=fail) as run:
                if fails:
                    with self.assertRaisesRegex(RuntimeError, 'aws failed'):
                        remote.ensure_writer_secret(config)
                else:
                    remote.ensure_writer_secret(config)
                self.assertEqual(run.call_count, 1)
                self.assertFalse(paths[0].parent.exists())

    def test_writer_secret_failure_stops_before_user_changes(self):
        config = {'region': 'us-east-1', 'n8n_private_ip': '10.0.2.50',
                  'writer_password_parameter': '/writer', 'db_password_parameter': '/reader',
                  'mysql_ca_parameter': '/ca', 'n8n_api_key_parameter': '/api',
                  'initialize_writer_secret': True}
        with patch.object(remote, 'mysql', return_value='11') as mysql, \
                patch.object(remote, 'ensure_writer_secret', side_effect=RuntimeError('SSM unavailable')), \
                patch.object(remote, 'db_password') as password:
            with self.assertRaisesRegex(RuntimeError, 'SSM unavailable'):
                remote.prepare_proposal_database(config)
            self.assertEqual(mysql.call_count, 1)
            password.assert_not_called()

    def test_private_network_can_be_prepared_without_bedrock_credentials(self):
        config = configuration()
        self.assertIsNone(config['n8n_proposal'])
        exports = {'Exports': [{'Name': name} for name in (
            'VPC-ID', 'PUBLIC-SUBNET', 'PRIVATE-BACKEND', 'PRIVATE-DB')]}
        with patch.object(application, 'aws', return_value=exports), \
                patch.object(application, 'stack'), \
                patch.object(application, 'stack_exists', return_value=False), \
                patch.object(application, 'proposal_target', return_value={'N8nSecurityGroupId': 'sg-12345678'}), \
                patch.object(application, 'create_plan') as plan:
            application.plan_application(config, proposal_network=True)
        parameters = plan.call_args.args[3]
        self.assertIn({'ParameterKey': 'N8nSecurityGroupId', 'ParameterValue': 'sg-12345678'}, parameters)

    def test_deploy_maps_mysql_and_keeps_the_export_unchanged(self):
        workflow = json.loads(application.PROPOSAL_WORKFLOW.read_text(encoding='utf-8'))
        workflow['nodes'].append({'name': 'Save project', 'type': 'n8n-nodes-base.mySql',
                                  'credentials': {'mySql': {'id': 'friends-id', 'name': 'Friends DB'}}})
        original = copy.deepcopy(workflow)
        with self.assertRaisesRegex(ValueError, 'mysql_credential_id'):
            remote.proposal_workflow_body(workflow, proposal_configuration())
        config = {**proposal_configuration(), 'mysql_credential_id': 'local-mysql'}
        result = remote.proposal_workflow_body(workflow, config)
        self.assertEqual(result['nodes'][-1]['credentials'], {'mySql': {'id': 'local-mysql'}})
        self.assertEqual(workflow, original)
        application.validate_config({**configuration(), 'n8n_proposal': config})

    def test_unknown_credentials_stop_before_any_remote_mutation(self):
        workflow = {'nodes': [{'name': 'Other service', 'type': 'unknown',
                               'credentials': {'other': {'id': 'old'}}}], 'connections': {}}
        with self.assertRaisesRegex(ValueError, 'Other service'):
            remote.proposal_workflow_body(workflow, proposal_configuration())

    def test_writer_requires_tls_scopes_grants_and_removes_only_stale_writer_hosts(self):
        config = {'region': 'us-east-1', 'n8n_private_ip': '10.0.2.50',
                  'writer_password_parameter': '/noctua/mysql/writer',
                  'db_password_parameter': '/noctua/mysql/reader'}
        with patch.object(remote, 'db_password', return_value='x' * 64), \
                patch.object(remote, 'mysql', side_effect=['11', '', '10.0.2.50\n10.0.2.49', '']) as mysql:
            remote.prepare_proposal_database(config)
        sql = '\n'.join(call.args[0] for call in mysql.call_args_list)
        self.assertIn('REQUIRE SSL', sql)
        self.assertIn("GRANT SELECT, INSERT, UPDATE, DELETE ON NOCTUA.* TO 'noctua_n8n'@'10.0.2.50'", sql)
        self.assertIn("DROP USER 'noctua_n8n'@'10.0.2.49'", sql)
        self.assertNotIn("DROP USER 'noctua_n8n'@'10.0.2.50'", sql)
        self.assertNotIn('noctua_api', sql)
        self.assertNotIn('CREATE DATABASE', sql)
        self.assertNotIn('CREATE TABLE', sql)

    def test_writer_rejects_missing_schema_or_shared_secret_before_account_changes(self):
        config = {'n8n_private_ip': '10.0.2.50', 'writer_password_parameter': '/writer',
                  'db_password_parameter': '/reader'}
        with patch.object(remote, 'mysql', return_value='0') as mysql:
            with self.assertRaisesRegex(RuntimeError, 'bootstrap'):
                remote.prepare_proposal_database(config)
            self.assertEqual(mysql.call_count, 1)
        with patch.object(remote, 'mysql') as mysql:
            with self.assertRaisesRegex(ValueError, 'separate'):
                remote.prepare_proposal_database({**config, 'writer_password_parameter': '/reader'})
            mysql.assert_not_called()

    def test_private_network_rule_has_no_public_cidr(self):
        template = load_template((ROOT / 'files/application.yaml').read_text())
        rule = template['Resources']['DatabaseN8nIngress']
        self.assertEqual(rule['Condition'], 'HasN8n')
        self.assertEqual(rule['Properties']['SourceSecurityGroupId'], {'Ref': 'N8nSecurityGroupId'})
        self.assertEqual(rule['Properties']['GroupId'], {'Ref': 'DatabaseSecurityGroup'})
        self.assertEqual(rule['Properties']['FromPort'], 3306)
        self.assertNotIn('CidrIp', rule['Properties'])

    def test_preparation_reuses_secret_and_sends_no_password_in_ssm_commands(self):
        config = configuration()
        out = {'N8nSecurityGroupId': 'sg-' + 'a' * 17, 'DatabaseInstanceId': 'i-' + 'b' * 17,
               'DatabasePrivateIp': '10.0.3.10'}
        target = {'N8nSecurityGroupId': out['N8nSecurityGroupId'],
                  'N8nInstanceId': 'i-' + 'c' * 17, 'N8nPrivateIp': '10.0.2.50'}
        template = load_template((ROOT / 'files/application.yaml').read_text())
        with patch.object(application, 'stack', return_value={'StackStatus': 'CREATE_COMPLETE'}), \
                patch.object(application, 'outputs', return_value=out), \
                patch.object(application, 'proposal_target', return_value=target), \
                patch.object(application, 'wait_ssm'), \
                patch.object(application, 'aws', side_effect=[
                    {'TemplateBody': template},
                    {'Parameters': [{'Type': 'SecureString'}]},
                    {'Parameters': [{'Type': 'SecureString'}]},
                ]) as aws, patch.object(application, 'send_and_wait') as send:
            writer.prepare(config, '/noctua/mysql/writer')
        self.assertEqual(aws.call_count, 3)
        self.assertEqual(send.call_count, 2)
        self.assertEqual(send.call_args_list[0].args[1]['instanceId'], out['DatabaseInstanceId'])
        self.assertEqual(send.call_args_list[1].args[1]['instanceId'], target['N8nInstanceId'])
        for call in send.call_args_list:
            self.assertNotIn('--with-decryption', '\n'.join(call.args[1]['commands']))

    def test_preparation_requires_api_key_before_creating_database_secrets(self):
        config = configuration()
        out = {'N8nSecurityGroupId': 'sg-' + 'a' * 17, 'DatabaseInstanceId': 'i-' + 'b' * 17}
        target = {'N8nSecurityGroupId': out['N8nSecurityGroupId'], 'N8nInstanceId': 'i-' + 'c' * 17}
        with patch.object(application, 'stack', return_value={'StackStatus': 'CREATE_COMPLETE'}), \
                patch.object(application, 'outputs', return_value=out), \
                patch.object(application, 'proposal_target', return_value=target), \
                patch.object(application, 'wait_ssm'), \
                patch.object(application, 'aws', side_effect=[
                    {'TemplateBody': {'Resources': {'DatabaseN8nIngress': {}}}},
                    {'Parameters': []},
                ]) as aws, patch.object(application, 'send_and_wait') as send:
            with self.assertRaisesRegex(ValueError, 'owner/API key'):
                writer.prepare(config, '/noctua/mysql/writer')
        self.assertEqual(aws.call_count, 2)
        send.assert_not_called()

    def test_ca_cannot_overwrite_a_password_or_api_key_parameter(self):
        with patch.object(application, 'aws') as aws:
            with self.assertRaisesRegex(ValueError, 'separate'):
                writer.prepare(configuration(), '/writer', '/api-key', '/writer')
        aws.assert_not_called()

    def test_mysql_credential_is_updated_without_changing_its_id(self):
        config = {'database_private_ip': '10.0.3.10', 'writer_password_parameter': '/writer',
                  'mysql_ca_parameter': '/ca', 'n8n_api_key_parameter': '/api'}
        api = Mock(side_effect=[
            {'name': remote.MYSQL_CREDENTIAL_NAME, 'type': 'mySql'},
            {'id': remote.MYSQL_CREDENTIAL_ID}, {'status': 'OK'},
        ])
        with patch.object(remote, 'db_password', return_value='x' * 64), \
                patch.object(remote, 'aws', return_value={'Parameter': {'Value': 'PUBLIC-CA'}}), \
                patch.object(remote.ssl, 'create_default_context'), \
                patch.object(remote, 'n8n_api', return_value=api):
            remote.install_mysql_credential(config)
        update = api.call_args_list[1]
        self.assertEqual(update.args[:2], ('PATCH', '/credentials/noctua-mysql'))
        data = update.args[2]['data']
        self.assertEqual(data['host'], '10.0.3.10')
        self.assertTrue(data['ssl'])
        self.assertEqual(data['caCertificate'], 'PUBLIC-CA\n')
        self.assertEqual(api.call_args_list[2].args, ('POST', '/credentials/noctua-mysql/test'))

    def test_failed_connection_is_not_reported_as_success_or_leaked(self):
        config = {'database_private_ip': '10.0.3.10', 'writer_password_parameter': '/writer',
                  'mysql_ca_parameter': '/ca', 'n8n_api_key_parameter': '/api'}
        api = Mock(side_effect=[
            None, {'id': remote.MYSQL_CREDENTIAL_ID},
            {'status': 'Error', 'message': 'driver details with secret'},
        ])
        with patch.object(remote, 'db_password', return_value='x' * 64), \
                patch.object(remote, 'aws', return_value={'Parameter': {'Value': 'PUBLIC-CA'}}), \
                patch.object(remote.ssl, 'create_default_context'), \
                patch.object(remote, 'n8n_api', return_value=api):
            with self.assertRaisesRegex(RuntimeError, 'connection test failed') as error:
                remote.install_mysql_credential(config)
        self.assertNotIn('secret', str(error.exception))
        self.assertEqual(api.call_args_list[1].args[2]['id'], 'noctua-mysql')

    def test_mysql_credential_id_collision_does_not_overwrite_user_work(self):
        config = {'database_private_ip': '10.0.3.10', 'writer_password_parameter': '/writer',
                  'mysql_ca_parameter': '/ca', 'n8n_api_key_parameter': '/api'}
        api = Mock(return_value={'name': 'Existing user credential', 'type': 'mySql'})
        with patch.object(remote, 'db_password', return_value='x' * 64), \
                patch.object(remote, 'aws', return_value={'Parameter': {'Value': 'PUBLIC-CA'}}), \
                patch.object(remote.ssl, 'create_default_context'), \
                patch.object(remote, 'n8n_api', return_value=api):
            with self.assertRaisesRegex(RuntimeError, 'already used'):
                remote.install_mysql_credential(config)
        self.assertEqual(api.call_count, 1)


class ProposalRegistrationTests(unittest.TestCase):
    def test_activation_waits_for_webhook_registration_and_validates_response(self):
        accepted = json.dumps({'message': 'Envie um único arquivo PDF no campo pdf.'}) + '\n400'
        with patch.object(remote, 'run', side_effect=[
                Mock(stdout='{"message":"not registered"}\n404'), Mock(stdout=accepted)]) as run, \
                patch.object(remote.time, 'monotonic', side_effect=[0, 0]), \
                patch.object(remote.time, 'sleep') as sleep:
            remote.probe_proposal_route('http://localhost:5678', registration_timeout=60)
        self.assertEqual(run.call_count, 2)
        sleep.assert_called_once_with(2)

    def test_unregistered_webhook_times_out(self):
        with patch.object(remote, 'run', return_value=Mock(stdout='{}\n404')) as run, \
                patch.object(remote.time, 'monotonic', side_effect=[0, 0, 60]), \
                patch.object(remote.time, 'sleep'):
            with self.assertRaisesRegex(RuntimeError, 'HTTP 404'):
                remote.probe_proposal_route('http://localhost:5678', registration_timeout=60)
        self.assertEqual(run.call_count, 2)

    def test_smoke_checks_and_unexpected_responses_fail_immediately(self):
        for response, timeout in [('{}\n404', 0), ('{}\n500', 60), ('{}\n400', 60),
                                  ('invalid JSON\n400', 60), ('{}\n202', 60)]:
            with self.subTest(response=response, timeout=timeout), \
                    patch.object(remote, 'run', return_value=Mock(stdout=response)) as run, \
                    patch.object(remote.time, 'sleep') as sleep:
                with self.assertRaisesRegex(RuntimeError, 'expected validation response'):
                    remote.probe_proposal_route('http://localhost:5678', registration_timeout=timeout)
                run.assert_called_once()
                sleep.assert_not_called()


if __name__ == '__main__':
    unittest.main()
