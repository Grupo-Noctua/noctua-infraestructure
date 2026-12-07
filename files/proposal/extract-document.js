// Extract labelled metadata from OCR; absent fields remain null.
const text = $('Code in JavaScript').first().json.cleanText;
if (!text?.trim()) throw new Error('Textract não retornou texto.');
const labels = {
  nome_projeto: 'Nome do Projeto',
  cliente: 'Cliente',
  gestor_responsavel: 'Gestor Responsável',
  data_inicio_prevista: 'Data de Início Prevista',
  duracao_estimada: 'Duração Estimada',
  orcamento: 'Orçamento(?: Estimado| Total)?',
};
const boundary = Object.values(labels).join('|');
function field(label) {
  const pattern = new RegExp(`(?:^|\\n)\\s*${label}[ \\t]*:[ \\t]*([\\s\\S]*?)(?=\\n\\s*(?:${boundary})\\s*:|\\n\\s*\\d+\\.\\s|$)`, 'i');
  return text.match(pattern)?.[1]?.trim() || null;
}
const doc = Object.fromEntries(Object.entries(labels).map(([key, label]) => [key, field(label)]));
if (doc.data_inicio_prevista) {
  const value = doc.data_inicio_prevista;
  const br = value.match(/^(\d{2})\/(\d{2})\/(\d{4})$/);
  const iso = br ? `${br[3]}-${br[2]}-${br[1]}` : value;
  const parsed = new Date(`${iso}T00:00:00Z`);
  if (!/^\d{4}-\d{2}-\d{2}$/.test(iso) || !Number.isFinite(parsed.getTime()) ||
      parsed.toISOString().slice(0, 10) !== iso) throw new Error('Data de início inválida no documento.');
  doc.data_inicio_prevista = iso;
}
if (doc.orcamento) {
  let value = doc.orcamento.replace(/^R\$\s*/, '').trim();
  if (/^\d{1,3}(?:\.\d{3})+(?:,\d{2})?$/.test(value) || /^\d+,\d{2}$/.test(value)) {
    value = value.replaceAll('.', '').replace(',', '.');
  }
  if (!/^\d{1,13}(?:\.\d{1,2})?$/.test(value)) throw new Error('Orçamento inválido no documento.');
  doc.orcamento = value;
}
function section(start, end) {
  return text.match(new RegExp(`${start}\\s*([\\s\\S]*?)(?=${end}|$)`, 'i'))?.[1]?.trim() || null;
}
doc.descricao = section('2\\.\\s*Descrição do Projeto', '\\n\\s*\\d+\\.\\s');
doc.objetivo_geral = section('Objetivo geral:', 'Objetivos específicos:');
doc.texto_documento = text;
return [{json: doc}];
