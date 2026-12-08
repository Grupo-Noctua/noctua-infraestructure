"""Offline validation of the reconciled proposal contract and failure cases."""

import json
from pathlib import Path
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
from build_proposal_workflow import build


def execute(filename, nodes=None, items=None, binary=None):
    source = (ROOT / 'files/proposal' / filename).read_text(encoding='utf-8')
    program = """
const fs = require('fs');
const input = JSON.parse(fs.readFileSync(0, 'utf8'));
const $ = name => ({
  first: () => ({json: input.nodes[name][0]}),
  all: () => input.nodes[name].map(json => ({json})),
});
const $input = {first: () => input.items[0], all: () => input.items};
const AsyncFunction = Object.getPrototypeOf(async function() {}).constructor;
const run = new AsyncFunction('$', '$input', '$workflow', '$execution', input.source);
run.call({helpers: {getBinaryDataBuffer: async () => Buffer.from(input.binary || '')}},
  $, $input, {id: 'workflow'}, {id: 'execution'})
  .then(result => console.log(JSON.stringify({result})))
  .catch(error => console.log(JSON.stringify({error: error.message})));
"""
    result = subprocess.run(['node', '-e', program], input=json.dumps({
        'source': source, 'nodes': nodes or {}, 'items': items or [], 'binary': binary,
    }), text=True, encoding='utf-8', capture_output=True, check=True)
    return json.loads(result.stdout)


class ProposalTests(unittest.TestCase):
    def test_generated_workflow_preserves_original_mysql_stages(self):
        workflow = build()
        self.assertEqual(workflow, json.loads((ROOT / 'Workflow - Textract.json').read_text(encoding='utf-8')))
        mysql = [n for n in workflow['nodes'] if n['type'] == 'n8n-nodes-base.mySql']
        self.assertEqual(len(mysql), 17)
        for node in mysql:
            self.assertEqual(node['parameters']['options']['queryBatching'], 'transaction')
            self.assertNotIn('continueOnFail', node)
            self.assertNotIn('{{', node['parameters']['query'])
            self.assertIn('$1', node['parameters']['query'])
            self.assertTrue(node['executeOnce'])
        self.assertIn('Criar Processamento', {n['name'] for n in mysql})
        self.assertIn('Inserir Lacunas', {n['name'] for n in mysql})
        self.assertFalse(workflow['pinData'])
        names = {n['name'] for n in workflow['nodes']}
        for name, ports in workflow['connections'].items():
            self.assertIn(name, names)
            for branches in ports.values():
                for branch in branches:
                    for edge in branch:
                        self.assertIn(edge['node'], names)
        self.assertNotIn('Persistir Proposta', names)
        # Every original insert finishes before its lookup/next phase can run.
        def next_node(name):
            return workflow['connections'][name]['main'][0][0]['node']
        self.assertEqual(next_node('Inserir Vagas'), 'Alterar')
        self.assertEqual(next_node('Inserir as competencias'), 'Code in JavaScript1')
        self.assertEqual(next_node('Inserir Candidato Ranqueado'), 'Buscar Candidato Ranqueado')
        self.assertEqual(next_node('Inserir Lacunas'), 'Proposta Persistida')

    def test_document_handles_missing_values_and_rejects_impossible_dates(self):
        def document(text):
            return execute('extract-document.js', {'Code in JavaScript': [{'cleanText': text}]})
        result = document('Nome do Projeto: Teste\nCliente: ACME\n2. Descrição do Projeto\nAPI')
        doc = result['result'][0]['json']
        self.assertEqual(doc['cliente'], 'ACME')
        self.assertIsNone(doc['orcamento'])
        self.assertIsNone(doc['data_inicio_prevista'])
        doc = document('Nome do Projeto:\nCliente: ACME')['result'][0]['json']
        self.assertIsNone(doc['nome_projeto'])
        self.assertEqual(doc['cliente'], 'ACME')
        self.assertIn('error', document('Data de Início Prevista: 31/02/2026'))
        self.assertIn('error', document('Orçamento: valor a definir'))
        doc = document('Orçamento Total: R$ 1.234,56')['result'][0]['json']
        self.assertEqual(doc['orcamento'], '1234.56')

    def test_multipart_rejects_bad_pdf_or_fields_before_processing(self):
        item = {'json': {'body': {'quantidadeConsultores': '2', 'senioridades': '["Pleno"]'}},
                'binary': {'pdf': {'fileName': 'proposal.pdf', 'mimeType': 'application/pdf'}}}
        def validate():
            return execute('validate-upload.js', items=[item], binary='%PDF-1.7\n')['result'][0]['json']
        self.assertTrue(validate()['valid'])
        item['json']['body']['senioridades'] = 'Pleno'
        self.assertFalse(validate()['valid'])
        item['json']['body']['senioridades'] = '["Pleno"]'
        item['binary']['pdf2'] = item['binary']['pdf']
        self.assertFalse(validate()['valid'])
        del item['binary']['pdf2']
        result = execute('validate-upload.js', items=[item], binary='not a pdf')
        self.assertFalse(result['result'][0]['json']['valid'])

    def test_matching_requires_every_vacancy_exactly_once(self):
        nodes = {
            'On form submission': [{'Senioridades': ['Pleno']}],
            'Code in JavaScript1': [{'vaga': {'id_vaga': i, 'senioridade': 'Pleno'}} for i in (1, 2)],
        }
        def match(ids):
            items = [{'json': {'output': json.dumps({'resultado_por_vaga': [{
                'id_vaga': str(i), 'top_5_profissionais': [],
            }]})}} for i in ids]
            return execute('collect-matching.js', nodes, items)
        self.assertIn('error', match([1]))
        self.assertIn('error', match([1, 1]))
        self.assertIn('error', match([1, 3]))
        result = match([1, 2])['result'][0]['json']
        self.assertEqual(result['resumo_execucao']['vagas_processadas'], 2)
        self.assertEqual([v['status'] for v in result['resultado_por_vaga']],
                         ['INSUFICIENTE_CANDIDATOS'] * 2)

    def test_matching_normalizes_seniority_and_filters_ineligible_candidates(self):
        categories = ['core', 'correlatas', 'suporte', 'complementares']
        nodes = {
            'On form submission': [{'Senioridades': ['Junior', 'Senior']}],
            'Code in JavaScript1': [{'vaga': {'id_vaga': 1, 'senioridade': 'Senior'}}],
        }

        def match(levels, bad_score=False, ages=None):
            candidates = [{
                'id_profissional': str(i), 'senioridade': level,
                'idade': ages[i] if ages is not None else None,
                'score_total': 1 if bad_score else 0,
                'score_detalhado': dict.fromkeys(categories, 0),
                'competencias_match': {category: [] for category in categories},
                'lacunas_relevantes': [],
            } for i, level in enumerate(levels)]
            return execute('collect-matching.js', nodes, [{'json': {
                'resultado_por_vaga': [{
                    'id_vaga': 1, 'top_5_profissionais': candidates,
                    'observacao_status': 'Cinco candidatos elegíveis.',
                }],
            }}])

        result = match([' SÊNIOR ', 'júnior', 'Pleno', None, 'Especialista'])
        vacancy = result['result'][0]['json']['resultado_por_vaga'][0]
        self.assertEqual([c['senioridade'] for c in vacancy['top_5_profissionais']], ['Senior', 'Junior'])
        self.assertEqual([c['id_profissional'] for c in vacancy['top_5_profissionais']], ['0', '1'])
        self.assertEqual(vacancy['status'], 'INSUFICIENTE_CANDIDATOS')
        self.assertIn('3 excluídos', vacancy['observacao_status'])
        vacancy = match(['Pleno', None, 'Senior | Pleno'])['result'][0]['json']['resultado_por_vaga'][0]
        self.assertEqual(vacancy['top_5_profissionais'], [])
        self.assertEqual(vacancy['status'], 'INSUFICIENTE_CANDIDATOS')
        self.assertIn('error', match(['Senior'], bad_score=True))
        # Age is optional display data, independent of declared seniority and score.
        for ages in ([23, 60], [None, 30], [-1, 'inventada']):
            vacancy = match(['Senior', 'Junior'], ages=ages)['result'][0]['json']['resultado_por_vaga'][0]
            candidates = vacancy['top_5_profissionais']
            self.assertEqual([c['id_profissional'] for c in candidates], ['0', '1'])
            self.assertEqual([c['senioridade'] for c in candidates], ['Senior', 'Junior'])
            self.assertEqual([c['score_total'] for c in candidates], [0, 0])
            self.assertEqual([c['idade'] for c in candidates],
                             [age if isinstance(age, int) and 0 <= age <= 120 else None for age in ages])


if __name__ == '__main__':
    unittest.main()
