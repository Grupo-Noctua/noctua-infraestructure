"""Repair the original individual MySQL stages without replacing the graph.

Each stage sends one JSON parameter, preserving quotes, backslashes and numeric
identifiers such as "00042". Queries never depend on a pooled connection's
LAST_INSERT_ID or on ambiguous n8n item linking.
"""


def configure_persistence(nodes, root):
    def code(name, source):
        nodes[name]['parameters'] = {'jsCode': source.strip()}

    def sql(name, query, expression):
        node = nodes[name]
        node['parameters'] = {
            # n8n removes newlines while splitting SQL statements; retain token spaces.
            'operation': 'executeQuery', 'query': ' '.join(query.split()),
            'options': {'queryReplacement': '={{ [JSON.stringify(' + expression + ')] }}',
                        'queryBatching': 'transaction'},
        }
        node['executeOnce'] = True
        node['alwaysOutputData'] = True
        node['credentials'] = {'mySql': {'id': 'noctua-mysql', 'name': 'Noctua MySQL (SSM)'}}

    def table(fields):
        columns = ', '.join(f"{name} {kind} PATH '$.{name}'" for name, kind in fields)
        return "JSON_TABLE(CAST($1 AS JSON), '$[*]' COLUMNS (" + columns + ')) j'

    def rows(name):
        return "$('" + name + "').all().map(i => i.json).filter(i => !i.skip)"

    process = "$('Execute a SQL query').first().json.id_processamento"
    form = "$('On form submission').first().json"
    sql('Criar Processamento', """
INSERT INTO Processamento (execution_id, quantidade_consultores, senioridades_selecionadas, nome_arquivo_pdf)
SELECT j.execution_id, j.quantidade, JSON_EXTRACT(CAST($1 AS JSON), '$.senioridades'), j.arquivo
FROM JSON_TABLE(CAST($1 AS JSON), '$' COLUMNS (
 execution_id VARCHAR(191) PATH '$.execution_id', quantidade INT PATH '$.quantidade',
 arquivo VARCHAR(255) PATH '$.arquivo')) j
ON DUPLICATE KEY UPDATE id_processamento = Processamento.id_processamento
""", '{execution_id: ' + form + '.executionKey, quantidade: ' + form +
        "['Quantidade de consultores'], senioridades: " + form +
        ".Senioridades, arquivo: " + form + "['PDF da proposta'][0].filename}")
    sql('Execute a SQL query',
        "SELECT id_processamento FROM Processamento WHERE execution_id = JSON_UNQUOTE(CAST($1 AS JSON))",
        form + '.executionKey')

    doc_fields = [('nome_projeto', 'VARCHAR(255)'), ('cliente', 'VARCHAR(255)'),
                  ('gestor_responsavel', 'VARCHAR(255)'), ('data_inicio_prevista', 'DATE'),
                  ('duracao_estimada', 'VARCHAR(100)'), ('orcamento', 'DECIMAL(15,2)'),
                  ('descricao', 'TEXT'), ('objetivo_geral', 'TEXT'), ('texto_documento', 'LONGTEXT')]
    cols = ', '.join(key for key, _ in doc_fields)
    sql('Inserir Documento Projeto',
        f"INSERT INTO Documento_Projeto (fk_processamento, {cols}) "
        f"SELECT j.fk_processamento, {', '.join('j.' + key for key, _ in doc_fields)} "
        f"FROM {table([('fk_processamento', 'INT'), *doc_fields])} "
        "WHERE NOT EXISTS (SELECT 1 FROM Documento_Projeto d WHERE d.fk_processamento=j.fk_processamento)",
        "[{...$('Extrair Documento Projeto').first().json, fk_processamento: " + process + '}]')

    for name, stage, value in [
        ('Insert rows in a table', 'documentacao_projeto', "$('Code in JavaScript').first().json.ocr"),
        ('Salvar JSON bruto', 'vagas_extraidas', "$('AI Agent1').first().json"),
        ('Salvar JSON Matching', 'resultado_matching', "$('Code in JavaScript2').first().json"),
    ]:
        sql(name, """
INSERT INTO Processamento_Log_JSON (fk_processamento, etapa, conteudo)
SELECT j.pid, j.etapa, JSON_EXTRACT(CAST($1 AS JSON), '$.conteudo')
FROM JSON_TABLE(CAST($1 AS JSON), '$' COLUMNS (pid INT PATH '$.pid', etapa VARCHAR(50) PATH '$.etapa')) j
WHERE NOT EXISTS (SELECT 1 FROM Processamento_Log_JSON l WHERE l.fk_processamento=j.pid
 AND l.etapa=CAST(j.etapa AS BINARY))
""", '{pid: ' + process + ", etapa: '" + stage + "', conteudo: " + value + '}')

    validated = (root / 'files/proposal/prepare-vacancies.js').read_text(encoding='utf-8')
    code('Code in JavaScript4', 'const validated = (() => {\n' + validated + """
})();
const pid = $('Execute a SQL query').first().json.id_processamento;
return validated.map(({json: {vaga}}) => ({json: {
  fk_processamento: pid, id_vaga_externa: vaga.id_vaga,
  titulo_vaga: vaga.titulo_vaga || `Consultor ${vaga.senioridade}`,
  senioridade: vaga.senioridade, competencias: vaga.competencias,
}}));
""")
    fields = [('fk_processamento', 'INT'), ('id_vaga_externa', 'INT'),
              ('titulo_vaga', 'VARCHAR(255)'), ('senioridade', 'VARCHAR(50)')]
    sql('Inserir Vagas', f"""
INSERT INTO Vaga_Processada (fk_processamento, id_vaga_externa, titulo_vaga, senioridade)
SELECT j.fk_processamento, j.id_vaga_externa, j.titulo_vaga, j.senioridade FROM {table(fields)}
ON DUPLICATE KEY UPDATE id_vaga_processada = Vaga_Processada.id_vaga_processada
""", rows('Code in JavaScript4'))
    code('Alterar', """
const out = $('Code in JavaScript4').all().flatMap(({json: vaga}) =>
  Object.entries(vaga.competencias).flatMap(([categoria, nomes]) => nomes.map(nome => ({json: {
    fk_processamento: vaga.fk_processamento, id_vaga_externa: vaga.id_vaga_externa,
    nome_competencia: nome, categoria,
  }}))));
return out.length ? out : [{json: {skip: true}}];
""")
    fields = [('fk_processamento', 'INT'), ('id_vaga_externa', 'INT'),
              ('nome_competencia', 'VARCHAR(255)'), ('categoria', 'VARCHAR(50)')]
    sql('Inserir as competencias', f"""
INSERT INTO Vaga_Competencia (fk_vaga_processada, nome_competencia, categoria)
SELECT v.id_vaga_processada, j.nome_competencia, j.categoria FROM {table(fields)}
JOIN Vaga_Processada v ON v.fk_processamento=j.fk_processamento AND v.id_vaga_externa=j.id_vaga_externa
WHERE NOT EXISTS (SELECT 1 FROM Vaga_Competencia c WHERE c.fk_vaga_processada=v.id_vaga_processada
 AND c.nome_competencia=CAST(j.nome_competencia AS BINARY) AND c.categoria=CAST(j.categoria AS BINARY))
""", rows('Alterar'))
    fields = [('pid', 'INT'), ('quantidade_vagas_solicitada', 'INT'), ('vagas_processadas', 'INT'),
              ('fonte_dados', 'VARCHAR(100)')]
    sql('Inserir Matching Execucao', f"""
INSERT INTO Matching_Execucao (fk_processamento, quantidade_vagas_solicitada, vagas_processadas, fonte_dados)
SELECT j.pid, j.quantidade_vagas_solicitada, j.vagas_processadas, j.fonte_dados FROM {table(fields)}
WHERE NOT EXISTS (SELECT 1 FROM Matching_Execucao m WHERE m.fk_processamento=j.pid)
""", "[{...$('Code in JavaScript2').first().json.resumo_execucao, pid: " + process + '}]')
    sql('Buscar Matching Execucao',
        "SELECT id_matching_execucao FROM Matching_Execucao WHERE fk_processamento=CAST($1 AS UNSIGNED)",
        process)
    code('Explodir Resultado por Vaga', """
const pid = $('Execute a SQL query').first().json.id_processamento;
const mid = $('Buscar Matching Execucao').first().json.id_matching_execucao;
if (!mid) throw new Error('Matching não foi persistido.');
return $('Code in JavaScript2').first().json.resultado_por_vaga.map(v => ({json: {
  ...v, id_matching_execucao: mid, fk_processamento: pid, id_vaga_externa: Number(v.id_vaga),
}}));
""")
    fields = [('id_matching_execucao', 'INT'), ('fk_processamento', 'INT'), ('id_vaga_externa', 'INT'),
              ('titulo_vaga', 'VARCHAR(255)'), ('senioridade_vaga', 'VARCHAR(50)'),
              ('status', 'VARCHAR(50)'), ('observacao_status', 'TEXT')]
    sql('Inserir Matching Execucao Vaga', f"""
INSERT INTO Matching_Execucao_Vaga
 (fk_matching_execucao, fk_vaga_processada, titulo_vaga, senioridade_vaga, status, observacao_status)
SELECT j.id_matching_execucao, v.id_vaga_processada, j.titulo_vaga, j.senioridade_vaga, j.status, j.observacao_status
FROM {table(fields)}
JOIN Vaga_Processada v ON v.fk_processamento=j.fk_processamento AND v.id_vaga_externa=j.id_vaga_externa
WHERE NOT EXISTS (SELECT 1 FROM Matching_Execucao_Vaga m
 WHERE m.fk_matching_execucao=j.id_matching_execucao AND m.fk_vaga_processada=v.id_vaga_processada)
""", rows('Explodir Resultado por Vaga'))
    sql('Buscar Matching Execucao Vaga', """
SELECT m.id_matching_execucao_vaga, v.id_vaga_externa FROM Matching_Execucao_Vaga m
JOIN Vaga_Processada v ON v.id_vaga_processada=m.fk_vaga_processada
WHERE m.fk_matching_execucao=CAST($1 AS UNSIGNED) ORDER BY v.id_vaga_externa
""", "$('Buscar Matching Execucao').first().json.id_matching_execucao")
    code('Explodir Candidatos', """
const ids = new Map($('Buscar Matching Execucao Vaga').all().map(i =>
  [Number(i.json.id_vaga_externa), i.json.id_matching_execucao_vaga]));
const out = $('Explodir Resultado por Vaga').all().flatMap(({json: vaga}) => {
  const mid = ids.get(vaga.id_vaga_externa);
  if (!mid) throw new Error('Vaga do matching não foi persistida.');
  return vaga.top_5_profissionais.map((p, index) => ({json: {
    ...p, id_matching_execucao_vaga: mid, posicao_ranking: index + 1,
    id_profissional_externo: p.id_profissional,
  }}));
});
return out.length ? out : [{json: {skip: true}}];
""")
    fields = [('id_matching_execucao_vaga', 'INT'), ('id_profissional_externo', 'VARCHAR(100)'),
              ('nome', 'VARCHAR(255)'), ('senioridade', 'VARCHAR(50)'), ('posicao_ranking', 'INT'),
              ('score_total', 'DECIMAL(10,2)'), ('justificativa_curta', 'TEXT')]
    sql('Inserir Candidato Ranqueado', f"""
INSERT INTO Candidato_Ranqueado
 (fk_matching_execucao_vaga, id_profissional_externo, nome, senioridade, posicao_ranking, score_total, justificativa_curta)
SELECT j.id_matching_execucao_vaga, j.id_profissional_externo, j.nome, j.senioridade,
 j.posicao_ranking, j.score_total, j.justificativa_curta FROM {table(fields)}
WHERE NOT EXISTS (SELECT 1 FROM Candidato_Ranqueado c WHERE c.fk_matching_execucao_vaga=j.id_matching_execucao_vaga
 AND c.id_profissional_externo=CAST(j.id_profissional_externo AS BINARY))
""", rows('Explodir Candidatos'))
    sql('Buscar Candidato Ranqueado', """
SELECT c.id_candidato_ranqueado, c.fk_matching_execucao_vaga, c.id_profissional_externo
FROM Candidato_Ranqueado c JOIN Matching_Execucao_Vaga m
 ON m.id_matching_execucao_vaga=c.fk_matching_execucao_vaga
WHERE m.fk_matching_execucao=CAST($1 AS UNSIGNED)
""", "$('Buscar Matching Execucao').first().json.id_matching_execucao")
    prepare = """
const ids = new Map($('Buscar Candidato Ranqueado').all().map(({json: c}) =>
  [JSON.stringify([c.fk_matching_execucao_vaga, c.id_profissional_externo]), c.id_candidato_ranqueado]));
const out = $('Explodir Candidatos').all().filter(i => !i.json.skip).map(({json: c}) => {
  const id = ids.get(JSON.stringify([c.id_matching_execucao_vaga, c.id_profissional_externo]));
  if (!id) throw new Error('Candidato não foi persistido.');
  return {json: {...c, fk_candidato_ranqueado: id}};
});
return out.length ? out : [{json: {skip: true}}];
"""
    for name in ['Preparar Score Detalhado', 'Preparar Competencias Match', 'Preparar Lacunas']:
        code(name, prepare)
    fields = [('fk_candidato_ranqueado', 'INT')] + [
        ('score_' + category, 'INT') for category in ['core', 'correlatas', 'suporte', 'complementares']]
    sql('Inserir Score Detalhado', f"""
INSERT INTO Candidato_Score_Detalhado
 (fk_candidato_ranqueado, score_core, score_correlatas, score_suporte, score_complementares)
SELECT j.fk_candidato_ranqueado, j.score_core, j.score_correlatas, j.score_suporte, j.score_complementares
FROM {table(fields)}
ON DUPLICATE KEY UPDATE id_score_detalhado = Candidato_Score_Detalhado.id_score_detalhado
""", rows('Preparar Score Detalhado') + """.map(c => ({
fk_candidato_ranqueado: c.fk_candidato_ranqueado,
score_core: c.score_detalhado.core, score_correlatas: c.score_detalhado.correlatas,
score_suporte: c.score_detalhado.suporte, score_complementares: c.score_detalhado.complementares
}))""")
    code('Explodir Competencias Match', """
const out = $('Preparar Competencias Match').all().filter(i => !i.json.skip).flatMap(({json: c}) =>
  Object.entries(c.competencias_match).flatMap(([categoria, nomes]) => nomes.map(nome => ({json: {
    fk_candidato_ranqueado: c.fk_candidato_ranqueado, nome_competencia: nome, categoria,
  }}))));
return out.length ? out : [{json: {skip: true}}];
""")
    code('Explodir Lacunas', """
const out = $('Preparar Lacunas').all().filter(i => !i.json.skip).flatMap(({json: c}) =>
  [...new Set(c.lacunas_relevantes)].map(nome => ({json: {
    fk_candidato_ranqueado: c.fk_candidato_ranqueado, nome_competencia: nome,
  }})));
return out.length ? out : [{json: {skip: true}}];
""")
    for name, source, target, categories in [
        ('Inserir Competencias Match', 'Explodir Competencias Match', 'Candidato_Competencia_Match', True),
        ('Inserir Lacunas', 'Explodir Lacunas', 'Candidato_Lacuna', False),
    ]:
        fields = [('fk_candidato_ranqueado', 'INT'), ('nome_competencia', 'VARCHAR(255)')]
        if categories:
            fields.append(('categoria', 'VARCHAR(50)'))
        sql(name, f"INSERT INTO {target} ({', '.join(k for k, _ in fields)}) "
            f"SELECT {', '.join('j.' + k for k, _ in fields)} FROM {table(fields)} "
            f"WHERE NOT EXISTS (SELECT 1 FROM {target} c WHERE " +
            ' AND '.join(f'c.{k}=j.{k}' if kind == 'INT' else f'c.{k}=CAST(j.{k} AS BINARY)'
                         for k, kind in fields) + ')', rows(source))
