-- Read-only verification. Run after a REAL workflow execution, in database NOCTUA.
-- Replace this value with the id_processamento written by that execution.
SET @processamento = 0;

SELECT p.id_processamento, p.execution_id, p.quantidade_consultores, p.senioridades_selecionadas,
       p.nome_arquivo_pdf, p.dt_processamento,
       (SELECT COUNT(*) FROM Documento_Projeto d WHERE d.fk_processamento = p.id_processamento) AS documentos,
       (SELECT COUNT(*) FROM Vaga_Processada v WHERE v.fk_processamento = p.id_processamento) AS vagas,
       (SELECT COUNT(*) FROM Matching_Execucao m WHERE m.fk_processamento = p.id_processamento) AS matchings
FROM Processamento p WHERE p.id_processamento = @processamento;

SELECT d.* FROM Documento_Projeto d WHERE d.fk_processamento = @processamento;

SELECT v.id_vaga_externa, v.senioridade, m.status, m.observacao_status,
       COUNT(c.id_candidato_ranqueado) AS candidatos
FROM Vaga_Processada v
LEFT JOIN Matching_Execucao_Vaga m ON m.fk_vaga_processada = v.id_vaga_processada
LEFT JOIN Candidato_Ranqueado c ON c.fk_matching_execucao_vaga = m.id_matching_execucao_vaga
WHERE v.fk_processamento = @processamento
GROUP BY v.id_vaga_processada, v.id_vaga_externa, v.senioridade,
         m.id_matching_execucao_vaga, m.status, m.observacao_status;

SELECT v.id_vaga_externa, c.id_profissional_externo, c.nome, c.posicao_ranking,
       c.score_total, c.justificativa_curta,
       s.score_core, s.score_correlatas, s.score_suporte, s.score_complementares
FROM Vaga_Processada v
JOIN Matching_Execucao_Vaga m ON m.fk_vaga_processada = v.id_vaga_processada
JOIN Candidato_Ranqueado c ON c.fk_matching_execucao_vaga = m.id_matching_execucao_vaga
LEFT JOIN Candidato_Score_Detalhado s ON s.fk_candidato_ranqueado = c.id_candidato_ranqueado
WHERE v.fk_processamento = @processamento
ORDER BY v.id_vaga_externa, c.posicao_ranking;

SELECT l.etapa, l.dt_inclusao
FROM Processamento_Log_JSON l WHERE l.fk_processamento = @processamento
ORDER BY l.id_log;
