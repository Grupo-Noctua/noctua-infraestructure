function parse(value) {
  if (typeof value === 'object' && value !== null) return value;
  const raw = String(value).trim().replace(/^```(?:json)?\s*/i, '').replace(/\s*```$/, '');
  return JSON.parse(raw);
}
function normalizeSeniority(value) {
  if (typeof value !== 'string') return undefined;
  const key = value.trim().normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase();
  return {junior: 'Junior', pleno: 'Pleno', senior: 'Senior'}[key];
}
const expected = $('Code in JavaScript1').all().map(item => item.json.vaga);
const form = $('On form submission').first().json;
const results = $input.all().flatMap(item => {
  const value = parse(item.json.output ?? item.json);
  if (!Array.isArray(value.resultado_por_vaga)) throw new Error('Matching sem resultado_por_vaga.');
  return value.resultado_por_vaga;
});
const ids = new Set();
for (const result of results) {
  const id = Number(result.id_vaga);
  const vaga = expected.find(v => v.id_vaga === id);
  if (!vaga || ids.has(id)) throw new Error('Matching retornou vaga desconhecida ou duplicada.');
  ids.add(id);
  result.id_vaga = id;
  result.titulo_vaga = result.titulo_vaga || vaga.titulo_vaga || `Consultor ${vaga.senioridade}`;
  result.senioridade_vaga = vaga.senioridade;
  const returnedCandidates = result.top_5_profissionais;
  if (!Array.isArray(returnedCandidates) || returnedCandidates.length > 5 ||
      returnedCandidates.some(candidate => !candidate || typeof candidate !== 'object' || Array.isArray(candidate))) {
    throw new Error('Ranking inválido.');
  }
  // Enforce eligibility independently of the model; never infer a missing level.
  const candidates = returnedCandidates.filter(candidate => {
    const seniority = normalizeSeniority(candidate.senioridade);
    if (!seniority || !form.Senioridades.includes(seniority)) return false;
    candidate.senioridade = seniority;
    return true;
  });
  const excluded = returnedCandidates.length - candidates.length;
  result.top_5_profissionais = candidates;
  const professionals = new Set();
  for (const candidate of candidates) {
    const id = candidate.id_profissional;
    if (!['string', 'number'].includes(typeof id) || !String(id).trim() || String(id).length > 100 ||
        professionals.has(String(id))) throw new Error('ID de profissional ausente ou duplicado.');
    candidate.id_profissional = String(id);
    // Validate the returned age; this collector does not infer a seniority label.
    const age = candidate.idade;
    candidate.idade = Number.isInteger(age) && age >= 0 && age <= 120 ? age : null;
    professionals.add(String(id));
    let total = 0;
    for (const category of ['core', 'correlatas', 'suporte', 'complementares']) {
      const score = candidate.score_detalhado?.[category];
      const matches = candidate.competencias_match?.[category];
      if (!Number.isInteger(score) || score < 0 || !Array.isArray(matches) ||
          matches.some(v => typeof v !== 'string' || !v.trim() || v.length > 255)) {
        throw new Error('Detalhamento do candidato inválido.');
      }
      candidate.competencias_match[category] = [...new Set(matches)];
      total += score;
    }
    if (!Number.isFinite(candidate.score_total) || candidate.score_total !== total) {
      throw new Error('Score total diverge do detalhamento.');
    }
    if (!Array.isArray(candidate.lacunas_relevantes) ||
        candidate.lacunas_relevantes.some(v => typeof v !== 'string' || !v.trim() || v.length > 255)) {
      throw new Error('Lacunas inválidas.');
    }
  }
  result.status = candidates.length === 5 ? 'OK' : 'INSUFICIENTE_CANDIDATOS';
  if (excluded) {
    result.observacao_status = `Encontrados ${candidates.length} candidatos elegíveis; ${excluded} excluídos por senioridade ausente, desconhecida ou fora da seleção.`;
  } else if (candidates.length < 5 && !result.observacao_status) {
    result.observacao_status = `Encontrados ${candidates.length} candidatos elegíveis.`;
  }
}
if (ids.size !== expected.length) throw new Error('Matching incompleto: faltam vagas.');
return [{json: {
  resumo_execucao: {
    quantidade_vagas_solicitada: expected.length,
    vagas_processadas: results.length,
    senioridades_permitidas: form.Senioridades,
    fonte_dados: 'Pinecone',
  },
  resultado_por_vaga: results,
}}];
