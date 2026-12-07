const item = $input.first();
const form = item.json.body ?? item.json;
const isWebhook = item.json.body !== undefined;
const binary = item.binary ?? {};
const keys = Object.keys(binary);
const key = isWebhook ? 'pdf' : 'PDF_da_proposta';
function reject(message) {
  if (!isWebhook) throw new Error(message);
  return [{json: {valid: false, message}}];
}
if (keys.length !== 1 || !binary[key]) {
  return reject('Envie um único arquivo PDF no campo pdf.');
}
const file = binary[key];
if (!/\.pdf$/i.test(file.fileName ?? '') || file.mimeType !== 'application/pdf') {
  return reject('Envie um arquivo PDF válido.');
}
const buffer = await this.helpers.getBinaryDataBuffer(0, key);
if (buffer.length > 10 * 1024 * 1024 || buffer.subarray(0, 5).toString() !== '%PDF-') {
  return reject('Envie um PDF válido de até 10 MB.');
}
const quantity = Number(form.quantidadeConsultores ?? form['Quantidade de consultores']);
if (!Number.isInteger(quantity) || quantity < 1 || quantity > 100) {
  return reject('Informe uma quantidade de consultores entre 1 e 100.');
}
let seniorities = form.senioridades ?? form.Senioridades;
try {
  if (typeof seniorities === 'string') seniorities = JSON.parse(seniorities);
} catch {
  return reject('Informe as senioridades como um array JSON.');
}
if (!Array.isArray(seniorities) || !seniorities.length ||
    seniorities.some(value => !['Junior', 'Pleno', 'Senior'].includes(value))) {
  return reject('Selecione Junior, Pleno e/ou Senior.');
}
const filename = file.fileName.replace(/^.*[\\/]/, '');
if (!filename || filename.length > 255) return reject('Nome do PDF inválido.');
return [{
  json: {
    valid: true,
    'Quantidade de consultores': quantity,
    Senioridades: [...new Set(seniorities)],
    'PDF da proposta': [{filename}],
    executionKey: `${$workflow.id}:${$execution.id}`,
  },
  binary: {PDF_da_proposta: file},
}];
