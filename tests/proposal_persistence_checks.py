"""Real n8n/MySQL proposal acceptance checks; only OCR/AI providers are stubbed."""

import json
from pathlib import Path
import time

ROOT = Path(__file__).resolve().parents[1]


def check_persistence(request, sql, api_key):
    auth = {'Content-Type': 'application/json', 'X-N8N-API-KEY': api_key}
    workflow = json.loads((ROOT / 'Workflow - Textract.json').read_text(encoding='utf-8'))
    text = (
        "Nome do Projeto: Projeto D'Ávila; nuvem\\dados\n"
        "Cliente: Cliente ação\nGestor Responsável: Ana\n"
        "Data de Início Prevista: 31/12/2026\nDuração Estimada: 6 meses\n"
        "Orçamento: R$ 150.123,45\n2. Descrição do Projeto\n"
        "Texto com 'aspas', barras\\ e ; ponto e vírgula.\n"
        "3. Objetivos do Projeto\nObjetivo geral: Entregar APIs\nObjetivos específicos: Testar"
    )
    analysis = {'vagas': [
        {'id_vaga': i, 'senioridade': 'Pleno', 'competencias': {
            'core': ['Java' if i == 1 else 'Python'], 'correlatas': [],
            'suporte': ['Git'], 'complementares': ['Scrum'],
        }} for i in (1, 2)
    ]}
    candidate = {
        'id_profissional': '00042', 'nome': "João D'Ávila; -- \\ \n ação", 'senioridade': 'Pleno',
        'score_total': 7, 'score_detalhado': {'core': 3, 'correlatas': 0, 'suporte': 2, 'complementares': 2},
        'competencias_match': {'core': ['Java'], 'correlatas': [], 'suporte': ['Git'], 'complementares': ['Scrum']},
        'lacunas_relevantes': ["Docker; 'K8s'\\teste"], 'justificativa_curta': "Ótima aderência; 'sim'",
    }
    mocks = {
        'Upload a file': 'return [{json: {Bucket: "offline", Key: "proposal.pdf"}}];',
        'START Textract': 'return [{json: {result: {body: JSON.stringify({jobId: "offline"})}}}];',
        'GET Text': 'return [{json: {result: {body: JSON.stringify({status: $runIndex === 0 ? "IN_PROGRESS" : "SUCCEEDED", text: '
                    + json.dumps(text) + '})}}}];',
        'AI Agent1': 'return [{json: {output: ' + json.dumps(analysis) + '}}];',
        'AI Agent': 'const candidate = ' + json.dumps(candidate) + """;
const vaga = $json.vaga;
const filename = $('On form submission').first().json['PDF da proposta'][0].filename;
const empty = filename.includes('empty');
return [{json: {output: JSON.stringify({
  resumo_execucao: {quantidade_vagas_solicitada: 1, vagas_processadas: 1, fonte_dados: 'Pinecone'},
  resultado_por_vaga: [{id_vaga: String(vaga.id_vaga), titulo_vaga: 'Consultor ' + vaga.id_vaga,
    senioridade_vaga: vaga.senioridade, top_5_profissionais: empty && (vaga.id_vaga === 2 || filename.includes('all-empty')) ? [] : [candidate],
    status: 'INSUFICIENTE_CANDIDATOS', observacao_status: null}]
})}}];
""",
    }
    workflow['nodes'] = [node for node in workflow['nodes'] if not (
        node['type'].startswith('@n8n/') and node['name'] not in mocks)]
    names = {node['name'] for node in workflow['nodes']}
    workflow['connections'] = {name: ports for name, ports in workflow['connections'].items() if name in names}
    for node in workflow['nodes']:
        if node['name'] in mocks:
            node.update(type='n8n-nodes-base.code', typeVersion=2, parameters={'jsCode': mocks[node['name']]})
            node.pop('credentials', None)
        if node['type'] == 'n8n-nodes-base.wait':
            node['parameters'] = {'amount': 0, 'unit': 'seconds'}
        if node['name'] == 'On form submission':
            # Deterministic key only in this fixture, to simulate replay/concurrency.
            node['parameters']['jsCode'] = """
const item = $input.first();
item.json.executionKey = 'offline:' + item.json['PDF da proposta'][0].filename;
return [item];
"""
        if node['name'] == 'AI Agent1':
            node['parameters']['jsCode'] = """
if ($('On form submission').first().json['PDF da proposta'][0].filename.includes('denied')) {
  throw new Error('AccessDeniedException: simulated Bedrock verification');
}
""" + node['parameters']['jsCode']
    payload = {key: workflow[key] for key in ('name', 'nodes', 'connections', 'settings')}
    response = request('POST', '/api/v1/workflows', payload, auth)
    assert response['status'] == 200, response
    workflow_id = json.loads(response['body'])['id']
    response = request('POST', f'/api/v1/workflows/{workflow_id}/activate', {}, auth)
    assert response['status'] == 200, response
    before = int(sql('SELECT COUNT(*) FROM NOCTUA.Processamento;'))

    def submit(filename):
        response = request('POST', '/webhook/noctua/proposta', {
            'filename': filename, 'quantidadeConsultores': '2', 'senioridades': '["Pleno"]',
        }, multipart=True)
        assert response['status'] == 202, response
        return json.loads(response['body'])['executionId']

    def finished(execution_id, expected='success'):
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            response = request('GET', f'/api/v1/executions/{execution_id}?includeData=true', headers=auth)
            assert response['status'] == 200, response
            result = json.loads(response['body'])
            if result['status'] in ('success', 'error', 'crashed', 'canceled'):
                assert result['status'] == expected, {
                    'id': execution_id, 'status': result['status'],
                    'node': result['data']['resultData'].get('lastNodeExecuted'),
                    'error': result['data']['resultData'].get('error', {}).get('message'),
                    'description': result['data']['resultData'].get('error', {}).get('description'),
                }
                return result
            time.sleep(0.3)
        raise AssertionError('Proposal execution timed out')

    first = finished(submit('two-vacancies.pdf'))
    run_data = first['data']['resultData']['runData']
    receipt = run_data['Proposta Persistida'][0]['data']['main'][0][0]['json']
    pid = receipt['id_processamento']
    assert sql(f'SELECT COUNT(*) FROM NOCTUA.Documento_Projeto WHERE fk_processamento={pid};') == '1'
    assert sql(f'SELECT COUNT(*) FROM NOCTUA.Vaga_Processada WHERE fk_processamento={pid};') == '2'
    assert sql(f'SELECT COUNT(*) FROM NOCTUA.Matching_Execucao WHERE fk_processamento={pid};') == '1'
    assert sql(f'SELECT orcamento, data_inicio_prevista FROM NOCTUA.Documento_Projeto WHERE fk_processamento={pid};') == '150123.45\t2026-12-31'
    report = json.loads(sql(f"""
SELECT JSON_ARRAYAGG(JSON_OBJECT(
  'id', c.id_profissional_externo, 'name', c.nome, 'rank', c.posicao_ranking,
  'core', s.score_core, 'support', s.score_suporte,
  'matches', (SELECT COUNT(*) FROM NOCTUA.Candidato_Competencia_Match cm WHERE cm.fk_candidato_ranqueado=c.id_candidato_ranqueado),
  'gaps', (SELECT COUNT(*) FROM NOCTUA.Candidato_Lacuna l WHERE l.fk_candidato_ranqueado=c.id_candidato_ranqueado)
))
FROM NOCTUA.Matching_Execucao me
JOIN NOCTUA.Matching_Execucao_Vaga mev ON mev.fk_matching_execucao=me.id_matching_execucao
JOIN NOCTUA.Candidato_Ranqueado c ON c.fk_matching_execucao_vaga=mev.id_matching_execucao_vaga
JOIN NOCTUA.Candidato_Score_Detalhado s ON s.fk_candidato_ranqueado=c.id_candidato_ranqueado
WHERE me.fk_processamento={pid};
"""))
    assert len(report) == 2, report
    for row in report:
        assert row == {'id': '00042', 'name': candidate['nome'], 'rank': 1, 'core': 3,
                       'support': 2, 'matches': 3, 'gaps': 1}, row
    counts = sql(f"""
SELECT (SELECT COUNT(*) FROM NOCTUA.Processamento_Log_JSON WHERE fk_processamento={pid}),
 (SELECT COUNT(*) FROM NOCTUA.Vaga_Competencia vc JOIN NOCTUA.Vaga_Processada v
 ON v.id_vaga_processada=vc.fk_vaga_processada WHERE v.fk_processamento={pid}),
 (SELECT COUNT(*) FROM NOCTUA.Candidato_Lacuna);
""")
    # Sequential replay must neither duplicate nor modify a completed proposal.
    replay = finished(submit('two-vacancies.pdf'))
    replay_receipt = replay['data']['resultData']['runData']['Proposta Persistida'][0]['data']['main'][0][0]['json']
    assert replay_receipt['id_processamento'] == pid, replay_receipt
    assert int(sql('SELECT COUNT(*) FROM NOCTUA.Processamento;')) == before + 1
    assert sql(f"""
SELECT (SELECT COUNT(*) FROM NOCTUA.Processamento_Log_JSON WHERE fk_processamento={pid}),
 (SELECT COUNT(*) FROM NOCTUA.Vaga_Competencia vc JOIN NOCTUA.Vaga_Processada v
 ON v.id_vaga_processada=vc.fk_vaga_processada WHERE v.fk_processamento={pid}),
 (SELECT COUNT(*) FROM NOCTUA.Candidato_Lacuna);
""") == counts
    # Empty candidate arrays still persist a per-vacancy status and both vacancies.
    finished(submit('empty.pdf'))
    assert sql("""
SELECT COUNT(*) FROM NOCTUA.Processamento p
JOIN NOCTUA.Matching_Execucao me ON me.fk_processamento=p.id_processamento
JOIN NOCTUA.Matching_Execucao_Vaga mev ON mev.fk_matching_execucao=me.id_matching_execucao
WHERE p.execution_id='offline:empty.pdf' AND mev.status='INSUFICIENTE_CANDIDATOS';
""") == '2'
    empty = finished(submit('all-empty.pdf'))
    assert 'HTML' in empty['data']['resultData']['runData']
    assert sql("""
SELECT COUNT(*) FROM NOCTUA.Processamento p JOIN NOCTUA.Matching_Execucao m ON m.fk_processamento=p.id_processamento
JOIN NOCTUA.Matching_Execucao_Vaga v ON v.fk_matching_execucao=m.id_matching_execucao
JOIN NOCTUA.Candidato_Ranqueado c ON c.fk_matching_execucao_vaga=v.id_matching_execucao_vaga
WHERE p.execution_id='offline:all-empty.pdf';
""") == '0'
    # The original staged flow keeps its OCR/document when a provider fails.
    failed = finished(submit('denied.pdf'), 'error')
    assert failed['data']['resultData']['lastNodeExecuted'] == 'AI Agent1'
    assert sql("""
SELECT COUNT(*) FROM NOCTUA.Processamento p JOIN NOCTUA.Documento_Projeto d ON d.fk_processamento=p.id_processamento
WHERE p.execution_id='offline:denied.pdf';
""") == '1'
    assert sql("""
SELECT COUNT(*) FROM NOCTUA.Processamento p JOIN NOCTUA.Matching_Execucao m ON m.fk_processamento=p.id_processamento
WHERE p.execution_id='offline:denied.pdf';
""") == '0'
    # Independent concurrent submissions do not mix candidate/vacancy IDs.
    ids = [submit('concurrent-a.pdf'), submit('concurrent-b.pdf')]
    for execution_id in ids:
        finished(execution_id)
    assert int(sql('SELECT COUNT(*) FROM NOCTUA.Processamento;')) == before + 6
    print('PASS: original staged n8n/MySQL flow, two vacancies, metadata, candidate details, special characters, '
          'empty rankings, sequential replay, concurrent independent uploads and provider failure visibility.')
