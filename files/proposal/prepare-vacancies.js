let analysis = $('AI Agent1').first().json.output;
if (typeof analysis === 'string') analysis = JSON.parse(analysis);
const vagas = analysis?.vagas;
const form = $('On form submission').first().json;
if (!Array.isArray(vagas) || vagas.length !== form['Quantidade de consultores']) {
  throw new Error('A análise deve retornar exatamente a quantidade de vagas solicitada.');
}
const ids = new Set();
for (const vaga of vagas) {
  if (!Number.isInteger(vaga.id_vaga) || vaga.id_vaga < 1 || vaga.id_vaga > 2147483647 || ids.has(vaga.id_vaga)) {
    throw new Error('IDs de vagas devem ser inteiros positivos únicos.');
  }
  ids.add(vaga.id_vaga);
  if (!form.Senioridades.includes(vaga.senioridade)) throw new Error('Senioridade da vaga não permitida.');
  for (const categoria of ['core', 'correlatas', 'suporte', 'complementares']) {
    const values = vaga.competencias?.[categoria];
    if (!Array.isArray(values) || values.some(v => typeof v !== 'string' || !v.trim() || v.length > 255)) {
      throw new Error('Competências da vaga inválidas.');
    }
    vaga.competencias[categoria] = [...new Set(values.map(v => v.trim()))];
  }
}
return vagas.map((vaga, index) => ({json: {index: index + 1, vaga}}));
