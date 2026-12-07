// All items run in ONE MySQL node with queryBatching=transaction.
// Session variables and LAST_INSERT_ID are valid only inside that same connection.
const form = $('On form submission').first().json;
const doc = $('Extrair Documento Projeto').first().json;
const analysis = $('Code in JavaScript1').all().map(item => item.json.vaga);
const matching = $('Code in JavaScript2').first().json;
const queries = [];
function query(sql, values = []) {
  queries.push({json: {sql, values}});
}
function data(values) {
  // JSON wrapping also preserves numeric-looking text (e.g. professional "00042"):
  // n8n's MySQL node otherwise coerces individual string parameters to numbers.
  query('SET @noctua_values = CAST($1 AS JSON)', [JSON.stringify(values)]);
  return values.map((_, i) => `JSON_UNQUOTE(NULLIF(JSON_EXTRACT(@noctua_values, '$[${i}]'), CAST('null' AS JSON)))`);
}
function insert(table, columns, values, refs = {}) {
  const expressions = data(values);
  query(`INSERT INTO ${table} (${[...Object.keys(refs), ...columns].join(', ')}) SELECT ${[...Object.values(refs), ...expressions].join(', ')} WHERE @noctua_write = 1`);
}
const processValues = data([
  form.executionKey, form['Quantidade de consultores'], JSON.stringify(form.Senioridades),
  form['PDF da proposta'][0].filename,
]);
query(`INSERT INTO Processamento (execution_id, quantidade_consultores, senioridades_selecionadas, nome_arquivo_pdf)
VALUES (${processValues.join(', ')}) ON DUPLICATE KEY UPDATE id_processamento = LAST_INSERT_ID(id_processamento)`);
query('SET @noctua_processamento = LAST_INSERT_ID()');
// The unique execution key locks this row until commit, including concurrent replay.
query('SET @noctua_write = NOT EXISTS (SELECT 1 FROM Documento_Projeto WHERE fk_processamento = @noctua_processamento)');
const p = {fk_processamento: '@noctua_processamento'};
const fields = ['nome_projeto', 'cliente', 'gestor_responsavel', 'data_inicio_prevista',
  'duracao_estimada', 'orcamento', 'descricao', 'objetivo_geral', 'texto_documento'];
insert('Documento_Projeto', fields, fields.map(key => doc[key] ?? null), p);
insert('Matching_Execucao', ['quantidade_vagas_solicitada', 'vagas_processadas', 'fonte_dados'],
  [analysis.length, matching.resultado_por_vaga.length, 'Pinecone'], p);
query('SET @noctua_matching = LAST_INSERT_ID()');
for (const vaga of analysis) {
  const result = matching.resultado_por_vaga.find(v => v.id_vaga === vaga.id_vaga);
  insert('Vaga_Processada', ['id_vaga_externa', 'titulo_vaga', 'senioridade'],
    [vaga.id_vaga, result.titulo_vaga, vaga.senioridade], p);
  query('SET @noctua_vaga = LAST_INSERT_ID()');
  for (const [category, names] of Object.entries(vaga.competencias)) {
    for (const name of names) insert('Vaga_Competencia', ['nome_competencia', 'categoria'],
      [name, category], {fk_vaga_processada: '@noctua_vaga'});
  }
  insert('Matching_Execucao_Vaga', ['titulo_vaga', 'senioridade_vaga', 'status', 'observacao_status'],
    [result.titulo_vaga, result.senioridade_vaga, result.status, result.observacao_status ?? null],
    {fk_matching_execucao: '@noctua_matching', fk_vaga_processada: '@noctua_vaga'});
  query('SET @noctua_matching_vaga = LAST_INSERT_ID()');
  for (const [index, candidate] of result.top_5_profissionais.entries()) {
    insert('Candidato_Ranqueado',
      ['id_profissional_externo', 'nome', 'senioridade', 'posicao_ranking', 'score_total', 'justificativa_curta'],
      [candidate.id_profissional, candidate.nome ?? null, candidate.senioridade, index + 1,
        candidate.score_total, candidate.justificativa_curta ?? null],
      {fk_matching_execucao_vaga: '@noctua_matching_vaga'});
    query('SET @noctua_candidato = LAST_INSERT_ID()');
    const c = {fk_candidato_ranqueado: '@noctua_candidato'};
    const categories = ['core', 'correlatas', 'suporte', 'complementares'];
    insert('Candidato_Score_Detalhado', categories.map(key => `score_${key}`),
      categories.map(key => candidate.score_detalhado[key]), c);
    for (const category of categories) {
      for (const name of candidate.competencias_match[category]) {
        insert('Candidato_Competencia_Match', ['nome_competencia', 'categoria'], [name, category], c);
      }
    }
    for (const name of new Set(candidate.lacunas_relevantes)) {
      insert('Candidato_Lacuna', ['nome_competencia'], [name], c);
    }
  }
}
for (const [stage, content] of [
  ['documentacao_projeto', JSON.stringify($('Code in JavaScript').first().json.ocr)],
  ['vagas_extraidas', JSON.stringify({vagas: analysis})],
  ['resultado_matching', JSON.stringify(matching)],
  ['execucao_n8n', JSON.stringify({executionId: String($execution.id), executionKey: form.executionKey})],
]) insert('Processamento_Log_JSON', ['etapa', 'conteudo'], [stage, content], p);
query('SELECT @noctua_processamento AS id_processamento, @noctua_write AS inserted');
return queries;
