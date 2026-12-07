"""Exercise the actual inline Lambda handlers with a stubbed Textract client."""

import copy
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import application
from cloudformation_yaml import load_template


def compute_template():
    return load_template((ROOT / 'files/compute.yaml').read_text(encoding='utf-8'))


class TextractTests(unittest.TestCase):
    def invoke(self, resource, event, responses):
        source = compute_template()['Resources'][resource]['Properties']['Code']['ZipFile']
        program = """
const fs = require('node:fs');
const vm = require('node:vm');
const input = JSON.parse(fs.readFileSync(0, 'utf8'));
const calls = [];
class Command { constructor(value) { this.input = value; } }
const sdk = {
  TextractClient: class {
    async send(command) {
      calls.push(command.input);
      if (!input.responses.length) throw new Error('Unexpected Textract request');
      return input.responses.shift();
    }
  },
  StartDocumentTextDetectionCommand: Command,
  GetDocumentTextDetectionCommand: Command,
};
const context = {
  exports: {},
  require(name) {
    if (name !== '@aws-sdk/client-textract') throw new Error(name);
    return sdk;
  },
  process: { env: { PROPOSALS_BUCKET: 'bronze-test' } },
};
vm.runInNewContext(input.source, context, { filename: 'index.js' });
context.exports.handler(input.event).then(result => {
  console.log(JSON.stringify({ result, calls }));
}).catch(error => { console.error(error); process.exit(1); });
"""
        result = subprocess.run(
            ['node', '-e', program],
            input=json.dumps(dict(source=source, event=event, responses=responses)),
            text=True, capture_output=True, check=True, timeout=15,
        )
        data = json.loads(result.stdout)
        data['body'] = json.loads(data['result']['body'])
        return data

    def test_start_uses_bronze_and_rejects_invalid_input_before_calling_aws(self):
        for event in ({}, {'bucket': 'other-bucket', 'key': 'proposal.pdf'}):
            result = self.invoke('StartTextractLambda', event, [])
            self.assertEqual(result['result']['statusCode'], 400)
            self.assertEqual(result['calls'], [])
        result = self.invoke('StartTextractLambda', {'key': 'proposal.pdf'}, [{'JobId': 'job-1'}])
        self.assertEqual(result['calls'], [{
            'DocumentLocation': {'S3Object': {'Bucket': 'bronze-test', 'Name': 'proposal.pdf'}},
        }])
        self.assertEqual(result['body'], {
            'jobId': 'job-1', 'status': 'IN_PROGRESS', 'bucket': 'bronze-test', 'key': 'proposal.pdf',
        })

    def test_pending_and_failed_jobs_stop_pagination_and_keep_job_id(self):
        for status in ('IN_PROGRESS', 'FAILED'):
            result = self.invoke('GetTextLambda', {'jobId': 'job-1'}, [{
                'JobStatus': status, 'NextToken': 'unused', 'StatusMessage': 'Unreadable document',
            }])
            self.assertEqual(len(result['calls']), 1)
            self.assertEqual(result['body']['jobId'], 'job-1')
            self.assertEqual(result['body']['status'], status)
            if status == 'FAILED':
                self.assertEqual(result['body']['message'], 'Unreadable document')
        invalid = self.invoke('GetTextLambda', {}, [])
        self.assertEqual(invalid['result']['statusCode'], 400)
        self.assertEqual(invalid['calls'], [])

    def test_paginated_results_group_lines_and_sort_pages_numerically(self):
        for status in ('SUCCEEDED', 'PARTIAL_SUCCESS'):
            result = self.invoke('GetTextLambda', {'jobId': 'job-1'}, [
                {'JobStatus': status, 'NextToken': 'page-2', 'Blocks': [
                    {'BlockType': 'LINE', 'Text': 'Page ten', 'Page': 10},
                    {'BlockType': 'WORD', 'Text': 'Ignored', 'Page': 1},
                    {'BlockType': 'LINE', 'Text': 'First line'},
                ]},
                {'JobStatus': status, 'Blocks': [
                    {'BlockType': 'LINE', 'Text': 'Second line', 'Page': 1},
                    {'BlockType': 'LINE', 'Text': 'Page two', 'Page': 2},
                ]},
            ])
            self.assertEqual(result['calls'], [
                {'JobId': 'job-1', 'MaxResults': 1000},
                {'JobId': 'job-1', 'NextToken': 'page-2', 'MaxResults': 1000},
            ])
            self.assertEqual(result['body']['text'], 'First line\nSecond line\n\nPage two\n\nPage ten')
            self.assertEqual([page['page'] for page in result['body']['pages']], [1, 2, 10])
            self.assertEqual(result['body']['blocksCount'], 5)
            self.assertEqual(result['body']['status'], status)

    def test_compute_update_adds_textract_without_removing_live_resources(self):
        live = {
            'Resources': {
                'LegacyDatabase': {'Type': 'AWS::EC2::Instance', 'Properties': {'InstanceType': 't3.small'}},
                'EC2N8N': {'Type': 'AWS::EC2::Instance', 'Properties': {
                    'InstanceType': 't2.micro', 'UserData': 'preserve-live-user-data',
                }},
            },
            'Outputs': {'ExistingOutput': {'Value': 'keep'}},
        }
        original = copy.deepcopy(live)
        with patch.object(application, 'stack', return_value={'Parameters': [
            {'ParameterKey': 'KeyPairName', 'ParameterValue': 'existing-key'},
        ]}), patch.object(application, 'aws', return_value={'TemplateBody': live}), \
                patch.object(application, 'create_plan') as plan:
            application.compute_n8n_plan({'compute_stack_name': 'compute-stack'})
        template = json.loads(plan.call_args.args[2])
        self.assertEqual(template['Resources']['LegacyDatabase'], original['Resources']['LegacyDatabase'])
        self.assertEqual(template['Resources']['EC2N8N']['Properties']['UserData'], 'preserve-live-user-data')
        self.assertEqual(template['Outputs']['ExistingOutput'], {'Value': 'keep'})
        for resource in ('StartTextractLambda', 'GetTextLambda'):
            self.assertEqual(template['Resources'][resource], compute_template()['Resources'][resource])
            self.assertIn(resource + 'Arn', template['Outputs'])
        self.assertEqual(template['Outputs']['ProposalsBucketName']['Value'],
                         {'Fn::ImportValue': 'BronzeBucketName'})
        self.assertEqual(plan.call_args.args[3], [{'ParameterKey': 'KeyPairName', 'UsePreviousValue': True}])


if __name__ == '__main__':
    unittest.main()
