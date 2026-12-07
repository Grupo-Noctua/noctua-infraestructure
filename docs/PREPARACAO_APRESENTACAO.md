# Preparação da apresentação AWS

## Premissa: infraestrutura nova

A apresentação usará uma infraestrutura criada **do zero**. A preparação atual é
local; os comandos AWS deste documento são o roteiro para a criação futura.
A sequência principal não depende de stacks, banco, volumes, dados ou credenciais
de uma instalação anterior.

## Diagnóstico após receber o export atualizado

`Workflow - Textract.json` é o workflow usado pelo Compose e pelos dois caminhos
de deploy. O export recebido continha 17 nós MySQL e referências às 11 tabelas, mas precisava de reconciliação:
não tinha webhook, o parser consumia apenas o primeiro resultado de matching,
algumas consultas buscavam o último ID por nome de arquivo, havia ramificações de
gravação sem dependência explícita e o orçamento não era extraído.

O gerador `scripts/build_proposal_workflow.py` atualiza o próprio
`Workflow - Textract.json`, combinando seus nós com os scripts legíveis de
`files/proposal/`. Use `--check` para conferir sem modificar o arquivo.

O HTTP **202** confirma o recebimento e informa o `executionId` do n8n.
Ele não confirma OCR, matching ou gravação. O `executionId` também não é o
`id_processamento` do MySQL. A tela ainda não consulta status da execução.

O perfil local `noctua-lab` retornou `InvalidClientTokenId` nesta revisão.
É necessário renovar a sessão Academy para validar/implantar na AWS.

## Mapa do projeto

```text
Dashboard React/Vite -> ALB -> Nginx dos frontends A/B
  /api/dashboard/* -> Kotlin/Spring Boot
    projetos, competências e recomendações -> MySQL (11 tabelas)
    indicadores de funcionários -> Athena -> Glue Catalog -> S3 Silver
  POST /webhook/noctua/proposta -> n8n privado
    S3 bronze -> Lambda start-textract -> Textract -> Lambda get-text
    análise de vagas -> Bedrock + Pinecone catalogo
    matching por vaga -> Bedrock + Pinecone rag-noctua-funcionarios
    parser de todas as vagas -> nós MySQL originais (11 tabelas) -> relatório HTML

Pipeline de dados: CSV bronze -> Glue Silver -> Glue Gold
Infra: CloudFormation network/storage/compute + stack de aplicação
Deploy: application-n8n-noctua.json ou scripts/application.py -> SSM
```

- `noctua-backend`: API de leitura; `DashboardJdbcRepository.kt` define os joins
  utilizados pela tela; `DashboardService.kt` recusa mais de um documento por processamento.
- `noctua-frontend`: upload em `src/projectProposal.ts`; projetos e métricas pela API.
  Componentes de protótipo existem fora da navegação atual.
- `files/application.yaml`: ALB, ASG, backend, MySQL com EBS retido, backup e regras privadas.
- `files/compute.yaml`: n8n, Lambdas OCR, Glue/Athena e Grafana.
- `files/silver.py` e `files/gold.py`: transformação de dados. O fluxo de recomendação
  consulta Pinecone, não Athena; um dashboard de funcionários funcionando não prova
  que os índices vetoriais estejam populados.
- `files/database/script-noctua.sql`: baseline usado pela automação, **com dados de exemplo**.
  O DDL do backend não inclui esses inserts. Não trocar o baseline de um banco já
  inicializado: o bootstrap confere o checksum e exige migração explícita.
- DOCX/diagrama na pasta pai documentam arquitetura/contrato; os arquivos executáveis
  acima determinam o comportamento efetivo.

## O que já foi preparado

1. `DatabaseN8nIngress` permite MySQL somente a partir do security group do n8n.
2. Script prepara `noctua_n8n` com escrita, TLS e senha própria no SSM, cadastra
   automaticamente a credencial MySQL no n8n e testa a conexão.
   O usuário `noctua_api` continua exclusivo da API de leitura.
3. Deploy remapeia credenciais `mySql` usando `n8n_proposal.mysql_credential_id`;
   IDs exportados da máquina do colega não são reutilizados silenciosamente.
4. O workflow de automação da infraestrutura preserva esse ID ao montar o comando SSM.
5. Comparador offline e SQL de conferência, incluindo a chave da execução.
6. Workflow reconciliado: formulário e webhook compartilham `On form submission`;
   multipart validado, resposta 202, objeto S3 isolado por execução e OCR com
   encerramento em falha/timeout.
7. Matching agrega todas as vagas e valida IDs, senioridades e estrutura antes da
   gravação. Vagas sem candidatos também recebem status persistido.
8. Os 17 nós MySQL do original foram preservados. Processamento/documento/OCR são
   gravados antes da IA; vagas antes do matching; candidatos antes dos detalhes.
   Cada nó executa sua própria transação; HTML só é gerado após a última gravação.
   Falhas posteriores preservam as etapas já concluídas para diagnóstico.
9. O baseline para a infraestrutura nova inclui `Processamento.execution_id`
   único e anulável (compatível com os inserts de exemplo). A chave combina
   workflow e execução do n8n. Repetir a mesma chave devolve o processamento já
   gravado; uma nova execução/upload é uma nova proposta.

Essas mudanças estão nos arquivos locais. A aplicação na AWS depende dos passos abaixo.

## Criação do zero, inicialmente sem Bedrock

Comandos executados em `noctua-infraestructure`, salvo indicação contrária.

### 1. Deixar pronto localmente

- Ter as imagens backend/frontend publicadas e seus digests em
  `files/application.local.json`. A criação das EC2s não publica as imagens.
- Manter `n8n_proposal: null` até configurar as
  credenciais na **nova** instância n8n. Assim a primeira implantação não publica
  propostas antes das credenciais nem depende de Bedrock.
- Preparar os templates `network.yaml`, `storage.yaml`, `compute.yaml` e
  `application.yaml`, scripts Silver/Gold e CSV bronze, todos em `files/`.
- Conferir os mounts com `docker compose config` e importar a automação de base
  no n8n local. O n8n local provisiona a AWS; o n8n privado criado na AWS executará
  o workflow de propostas.
- Usar o baseline atual do MySQL na criação, já com `execution_id`.
  Não há stored procedures. A migração `files/database/migrations/001-proposal-execution.sql`
  destina-se somente a bancos existentes sem essa coluna; não executá-la sobre o
  baseline novo. Bancos existentes continuam sujeitos à conferência de checksum
  do bootstrap e ao procedimento de migração explícita.

### 2. Criar a base: rede → storage → compute

No dia da criação, iniciar o Academy e configurar os três valores da sessão no
perfil local e na credencial AWS do n8n local. Confirmar:

```powershell
aws sts get-caller-identity --profile noctua-lab --region us-east-1
```

Pré-requisitos que os templates não criam: `LabRole`, `LabInstanceProfile` e a key
pair `vockey` em `us-east-1` (valor padrão de `KeyPairName` na compute,
confirmado nesta conta Academy). Para outra conta/região, confira as chaves com
`aws ec2 describe-key-pairs --profile noctua-lab --region us-east-1`
e ajuste `KeyPairName` para uma chave existente.
Os três nomes de bucket em `storage.yaml` são fixos, incluem a conta
`259845991425` e a região `us-east-1`, e precisam estar disponíveis globalmente:
`noctua-bronze-259845991425-us-east-1`, `noctua-silver-259845991425-us-east-1`
e `noctua-gold-259845991425-us-east-1`. Para outra conta/região, atualizar também
os destinos S3 em `infra-n8n-noctua.json` e `n8n_proposal.bucket` quando configurado.
Os consumidores de `compute.yaml` usam os exports da storage automaticamente.
O gerador de propostas lê o nome Bronze de `files/storage.yaml`; após alterar esse
template, execute `python scripts/build_proposal_workflow.py` para atualizar
`Workflow - Textract.json`, que deve ser usado para importar/publicar.
O deploy aplica `n8n_proposal.bucket`
sobre o destino do JSON, portanto esse campo deve conter o mesmo nome Bronze.

Se a tentativa anterior falhou por nome ocupado e a `storage-stack` está em
`ROLLBACK_COMPLETE`, exclua somente essa stack e aguarde `DELETE_COMPLETE`.
Reimporte o workflow corrigido no n8n (o JSON local não atualiza o workflow salvo).
Com a `network-stack` já em `CREATE_COMPLETE`, conecte temporariamente o gatilho
manual diretamente a `read storage.yaml1` para retomar a partir da storage.
Após a recuperação, restaure a conexão original com `lendo network.yaml`.
Interrompa execuções antigas pendentes antes de iniciar essa retomada.

Se a `compute-stack` falhou por `KeyPairName` inexistente e está em
`ROLLBACK_COMPLETE`, exclua somente essa stack pelo console CloudFormation e
aguarde `DELETE_COMPLETE`. O ramo de exclusão do workflow também segue para
storage/rede, portanto não o use para excluir apenas a compute.
Com rede e storage prontas, conecte temporariamente o gatilho manual a
`read compute.yaml1` e inicie uma nova execução, lendo o template corrigido
de `/files/compute.yaml`. Remova dados fixados desse caminho, se houver.
Após a recuperação, restaure a conexão original com `lendo network.yaml`.

O caminho de criação conectado ao gatilho de `infra-n8n-noctua.json` executa:

1. `network-stack`: VPC, duas subnets públicas, subnets privadas, NAT e rotas.
2. `storage-stack`: buckets bronze, silver e gold.
3. Upload de `scripts/silver.py` e `scripts/gold.py` no bronze.
4. `compute-stack`: n8n privado, Lambdas OCR, Glue, Athena e Grafana.
5. Upload do CSV em `external/base_externa_bronze_pi.csv`, iniciando o pipeline.

A compute nova já inclui n8n privado e as Lambdas OCR; não há etapa de migração
`compute-n8n-plan` nesta sequência.

**Ponto identificado na automação de base:** ela usa esperas fixas (150 s entre
algumas etapas), não consulta `CREATE_COMPLETE`. Uma primeira criação pode levar
mais tempo, especialmente o NAT. Antes de prosseguir para uma etapa dependente,
confirme a conclusão da anterior no CloudFormation; sucesso do nó HTTP indica
aceite da criação, não que os recursos estejam prontos.

Para execução etapa a etapa com espera por conclusão, a mesma base pode ser criada
pelos comandos abaixo, em vez de executar o workflow de base:

```powershell
aws cloudformation create-stack --stack-name network-stack --template-body file://files/network.yaml --profile noctua-lab --region us-east-1
aws cloudformation wait stack-create-complete --stack-name network-stack --profile noctua-lab --region us-east-1
aws cloudformation create-stack --stack-name storage-stack --template-body file://files/storage.yaml --profile noctua-lab --region us-east-1
aws cloudformation wait stack-create-complete --stack-name storage-stack --profile noctua-lab --region us-east-1
aws s3 cp files/silver.py s3://noctua-bronze-259845991425-us-east-1/scripts/silver.py --profile noctua-lab --region us-east-1
aws s3 cp files/gold.py s3://noctua-bronze-259845991425-us-east-1/scripts/gold.py --profile noctua-lab --region us-east-1
aws cloudformation create-stack --stack-name compute-stack --template-body file://files/compute.yaml --profile noctua-lab --region us-east-1
aws cloudformation wait stack-create-complete --stack-name compute-stack --profile noctua-lab --region us-east-1
aws s3 cp files/base_externa_bronze_pi.csv s3://noctua-bronze-259845991425-us-east-1/external/base_externa_bronze_pi.csv --profile noctua-lab --region us-east-1
```

Pare a sequência se algum comando falhar. Depois, aguarde o job Silver concluir
e execute/aguarde o crawler `noctua-silver-crawler`. Os indicadores precisam da
tabela `noctua_analytics.silver`; buckets e Glue recém-criados ainda não contêm
essa base catalogada. O [guia de implantação](IMPLANTACAO_APLICACAO.md) detalha o pipeline.

### 3. Criar a aplicação com propostas habilitadas

Com a base Silver/crawler pronta:

1. Acesse o n8n privado por túnel SSM e crie o proprietário.
2. Cadastre AWS, Bedrock e Pinecone; gere a API key e salve-a como SecureString
   em `/noctua/lab/n8n/proposal-api-key`, conforme o guia de implantação.
3. Preencha `n8n_proposal` em `files/application.local.json` com os IDs e
   `mysql_credential_id: "noctua-mysql"`. A credencial MySQL ainda não precisa existir.
4. Se a senha de leitura da API ainda não existir, execute
   `python scripts/application.py init-db-secret`.
5. Reimporte `application-n8n-noctua.json` no n8n local e execute
   **Start application deploy**.

A automação cria/atualiza a stack, aguarda as instâncias e executa:

`database` → `proposal-database` → `n8n-mysql` → `n8n-proposal` → `backend` →
assets de todos os frontends → frontends.

O bootstrap inicializa as 11 tabelas. A etapa `proposal-database` gera/reutiliza a
senha de escrita no SSM, configura `noctua_n8n` e publica a CA. `n8n-mysql` cria/
atualiza e testa a credencial por conexão real. Só após o teste bem-sucedido o
Textract é publicado. Falhas interrompem a sequência antes das etapas seguintes.
O CLI segue a mesma ordem com `n8n_proposal` habilitado.

Os parâmetros de escrita ficam no mesmo prefixo de `db_password_parameter`:
`n8n-password` (SecureString) e `n8n-ca` (String). Na configuração do laboratório,
o prefixo é `/noctua/lab/mysql`. A senha é criada na EC2 banco sem aparecer nos
comandos SSM, e não é alterada em reexecuções.

#### Preparação apenas do banco, sem Bedrock/Pinecone

Para preparar a aplicação ainda com `n8n_proposal: null`, executar:

```powershell
python scripts/application.py init-db-secret
python scripts/application.py plan --proposal-network
python scripts/application.py apply --change-set ARN_RETORNADO
python scripts/application.py deploy
```

Em uma stack inexistente, `plan` gera um change set de **CREATE**. A opção
`--proposal-network` usa os outputs da compute para incluir as rotas privadas
**desde a primeira criação**, sem exigir Bedrock/Pinecone.

`deploy` faz o primeiro bootstrap das 11 tabelas, prepara o usuário de leitura,
implanta backend/frontends e verifica os serviços. Com `athena_enabled: true`,
a etapa Silver/crawler precisa ter concluído. O upload de propostas retorna 503
enquanto `n8n_proposal` estiver desabilitado.

A preparação isolada acima usa o CLI para preparar a rede antes das credenciais.
O workflow `application-n8n-noctua.json` habilita as rotas n8n quando
`n8n_proposal` está configurado.

### 4. Preparar usuário MySQL e credencial isoladamente (opcional)

No deploy completo da seção anterior, essas etapas já são automáticas.
O procedimento abaixo atende à preparação isolada após o bootstrap do banco.

Abra o n8n privado usando o túnel SSM descrito no guia de implantação.
Na primeira abertura, crie o usuário proprietário. Em **Settings → n8n API**, gere
uma API key e salve pelo console SSM como **SecureString** em
`/noctua/lab/n8n/proposal-api-key`. A chave precisa dos escopos `credential:read`,
`credential:create` e `credential:update`. Para usá-la também no deploy de workflows,
inclua os escopos de listar/criar/atualizar/publicar workflows descritos no guia.

Com o banco inicializado na etapa anterior, execute no computador:

```powershell
python scripts/prepare_proposal_database.py
```

Esse único comando:

1. Descobre as instâncias e seus IPs pela saída das stacks.
2. Cria a senha em `/noctua/lab/mysql/n8n-password` (SecureString), se não existir.
3. Cria o usuário `noctua_n8n` via SSM, com `SELECT, INSERT, UPDATE, DELETE` em
   `NOCTUA.*`, origem restrita ao IP do n8n e TLS obrigatório.
4. Copia a **CA pública** do MySQL para `/noctua/lab/mysql/n8n-ca` (String).
5. Na EC2 n8n, busca a senha/API key/CA no SSM e cria a credencial
   **Noctua MySQL (SSM)** pela API local do n8n, com host, porta, database e SSL.
6. Executa o teste real da credencial. Só termina com sucesso se a conexão funcionar.

Não é necessário copiar senha ou certificado manualmente para o editor.
A credencial tem ID estável **`noctua-mysql`**. Reexecutar atualiza host/senha/CA na
mesma credencial, sem duplicá-la. Uma falha no teste de conexão encerra o comando
com erro; corrigida a causa, execute novamente.

No workflow atualizado, selecione **Noctua MySQL (SSM)** nos nós MySQL.
Para a publicação automática, configure:

```json
"mysql_credential_id": "noctua-mysql"
```

Esse campo fica dentro de `n8n_proposal` quando habilitar a integração completa.
Pode manter `n8n_proposal: null` enquanto prepara somente o banco.
A integração usa a API pública do n8n **2.45.7**, versão fixada no template
`compute.yaml`. A credencial fica no projeto pessoal do usuário que gerou a API key,
o mesmo usado pela publicação automática do workflow.

Para caminhos SSM diferentes, há as opções `--api-key-parameter`,
`--password-parameter` e `--ca-parameter`. Os quatro parâmetros (incluindo a senha
do usuário da API) precisam ter nomes distintos.

Permissões: o computador precisa de `ssm:DescribeParameters`, `ssm:PutParameter` e
execução SSM. A role do banco precisa ler a senha e publicar a CA; a role do n8n
precisa ler a API key, a senha e a CA, incluindo decriptação dos SecureStrings.

Cadastre também AWS/S3/Lambda, Pinecone e, quando disponível, Bedrock nessa
instância nova. A automação acima cria especificamente a credencial MySQL.

### 5. Validar OCR e Pinecone independentemente do matching

- Verifique os outputs `ProposalsBucketName`, `StartTextractLambdaArn` e `GetTextLambdaArn`.
- Teste as Lambdas OCR com um PDF real e confira o texto retornado, independentemente
   do matching.
- No console Pinecone, confirme `catalogo` e `rag-noctua-funcionarios` e contagem de vetores.
- Os embeddings do workflow são `amazon.titan-embed-g1-text-02`.
  O índice precisa corresponder ao modelo/dimensão usados na ingestão.
- O chat usa `us.amazon.ergo-1.0` (Amazon Ergo 1.0), com limite de saída de
  10.000 tokens nos dois agentes para acomodar o raciocínio. Após a troca, testar
  **chat e embeddings**, na região configurada; ter uma chave AWS não garante
   permissão de invocação desses modelos.
- O prompt de busca de profissionais calcula a senioridade pela idade retornada
  no Pinecone: até 24 anos = Junior; 25–29 = Pleno; 30+ = Senior.
  Essa regra prevalece sobre o rótulo da base; idade ausente/inválida exclui o
  candidato. O filtro do formulário é aplicado após essa classificação.
- A validação do matching normaliza acentos, espaços externos e caixa das senioridades.
  Candidatos sem senioridade reconhecida ou fora da seleção do formulário são
  excluídos antes da persistência, sem atribuir a eles a senioridade da vaga.
  Menos de cinco elegíveis produz `INSUFICIENTE_CANDIDATOS`, inclusive ranking vazio.

## Workflow recuperado e reconciliação

O workflow completo está em `Workflow - Textract.json`. Para inspecionar e
atualizar/conferir o arquivo de deploy:

```powershell
python scripts/inspect_proposal_workflow.py "Workflow - Textract.json"
python scripts/build_proposal_workflow.py
python scripts/build_proposal_workflow.py --check
```

O relatório lista nós MySQL, tipos de credencial, tabelas mencionadas, nós novos/
alterados, webhook e dados fixados. Isso é inventário, não comprovação de persistência.

Contrato implementado:

- POST `/webhook/noctua/proposta`, campos `pdf`, `quantidadeConsultores` e
  `senioridades` como array JSON. Um PDF de até 10 MB, com extensão, MIME e
  assinatura PDF válidos; quantidade inteira de 1 a 100 e senioridades válidas.
- `Proposal form` é o formulário; ambas as entradas passam pelo ponto compartilhado
  `On form submission`. Os agentes continuam referenciando esse nome.
- Metadados são extraídos de campos rotulados (`Nome do Projeto:`, `Cliente:`,
  `Gestor Responsável:`, `Data de Início Prevista:`, `Duração Estimada:`,
  `Orçamento:`/`Orçamento Estimado:`/`Orçamento Total:`). Campos ausentes ficam
  `NULL`; datas e valores monetários presentes, mas inválidos, interrompem o fluxo.
  O PDF de aceite deve usar esses rótulos; não há inferência livre de metadados.
- `GET Text` consulta sempre o job original, para em erro/status inesperado e
  limita a espera a 80 consultas de 15 segundos (aproximadamente 20 minutos).
- `pinData` está vazio. AWS/S3/Lambda, Bedrock, Pinecone e MySQL são remapeados pelo
  deploy; os nomes `Upload a file`, `START Textract` e `GET Text` foram mantidos.
- Adicionar `"mysql_credential_id": "noctua-mysql"` dentro de `n8n_proposal`,
  juntamente com os IDs reais das outras credenciais, quando habilitar a integração.
  Confirmar a publicação e que nenhum outro workflow ocupa a mesma rota.

### Contrato necessário para aparecer corretamente no dashboard

| Resultado | Tabela/campo esperado |
|---|---|
| Uma proposta processada | `Processamento` |
| Dados do projeto | Exatamente um `Documento_Projeto` por processamento; `orcamento` decimal e data ISO |
| Vagas | `Vaga_Processada`, IDs externos inteiros únicos dentro do processamento |
| Tecnologias dos gráficos | `Vaga_Competencia`, uma linha por competência/categoria da vaga |
| Execução do matching | `Matching_Execucao` |
| Status por vaga | `Matching_Execucao_Vaga` ligada à execução e à vaga |
| Profissionais na tela | `Candidato_Ranqueado`, ranking iniciado em 1, score e justificativa |
| Detalhes/auditoria | `Candidato_Score_Detalhado`, `Candidato_Competencia_Match`, `Candidato_Lacuna`, `Processamento_Log_JSON` |

A persistência usa parâmetros JSON para texto/JSON/números, preservando inclusive
IDs externos com zeros à esquerda. Os nós individuais consultam o processamento
pela chave `execution_id` e os filhos por suas chaves de relacionamento, sem
depender de `LAST_INSERT_ID()` entre conexões do pool nem de `.item` ambíguo.
O gerador preserva os nós originais e corrige as consultas em
`scripts/proposal_original_persistence.py`. Não habilitar `continueOnFail`.
Reexecuções sequenciais com a mesma chave reaproveitam as linhas existentes.
Uploads independentes usam chaves distintas; não executar simultaneamente duas
cópias da mesma execução/chave lógica. O fluxo original grava por etapas:
um processamento/documento pode aparecer antes de terminar o matching.
Confirmar **Success** no n8n e as 11 tabelas para atestar conclusão completa.
O retry que receber um novo ID de execução é uma nova chave; não há deduplicação
por conteúdo do PDF nem entre instalações diferentes do n8n.

O KPI conta linhas de `Processamento`, inclusive dados de exemplo. O teste de aceite
precisa rastrear uma proposta nova; um número já existente não comprova gravação.

## Ensaio de aceite na AWS

1. Confirmar ALB/targets e as oito rotas do dashboard. O health JDBC não testa Athena.
2. Registrar a contagem atual e enviar um PDF identificável com **duas vagas**.
3. Anotar o `executionId` recebido e acompanhar essa execução até o último nó de gravação.
4. Identificar o `id_processamento` criado; executar
    `files/database/verify-proposal.sql` no banco `NOCTUA`, preenchendo a variável inicial.
   O nó `Proposta Persistida` retorna esse ID. Também é possível localizar por
   `Processamento.execution_id = '<workflowId>:<executionId>'`.
5. Esperado: um processamento, um documento, duas vagas e resultado de matching para
   ambas. Candidatos insuficientes devem ter status/observação coerentes.
6. Consultar `/api/dashboard/projetos` e conferir nome, cliente, vagas e candidatos.
   Atualizar a página para carregar os dados novos; hoje não há atualização por status.
7. Testar um upload inválido e verificar que não iniciou análise.

## Validação local reproduzível

```powershell
python -m unittest discover -s tests -p "test_*.py"
python scripts/build_proposal_workflow.py --check
python tests/check_proposal_deploy.py
python tests/check_application_workflow.py --http --proposal
python tests/check_mysql_credential.py
```

Os testes Docker usam containers descartáveis, sem rede externa; mantêm o n8n local.
O teste de deploy verifica a infraestrutura de upload usando a API real do n8n e
Nginx. `check_mysql_credential.py` usa MySQL 8 e n8n reais em uma rede Docker interna,
verifica TLS, criação/atualização da credencial e rejeição de senha incorreta.
Também executa o workflow reconciliado com OCR/IA simulados e MySQL real: duas
vagas, todos os detalhes dos candidatos, orçamento/data, texto com caracteres
especiais, rankings vazios, replay sequencial, uploads concorrentes independentes
e preservação do documento/OCR quando a IA falha.
As imagens precisam estar disponíveis localmente (padrão `mysql:8.0` e
`noctua-infraestructure-n8n`). Eles não atestam inferência Bedrock nem gravação do
workflow no MySQL da AWS.

Também executar `mvn -B verify` no backend e `npx tsc --noEmit` + `npm run build`
no frontend. Os testes do backend usam H2 e Athena simulado.

### Resultado histórico da reconciliação — 05/12/2026

O resultado abaixo refere-se à versão anterior com uma transação única.
A revisão de 06/12/2026 voltou aos 17 nós MySQL do original, com os testes por
etapas descritos acima.

- 74 testes existentes da infraestrutura e 4 testes novos do contrato: aprovados.
- Gerador conferido e `docker compose config --quiet`: aprovados.
- `check_proposal_deploy.py`: publicação/atualização no n8n real, mapeamento de
  credenciais, upload 202 e rejeição de upload inválido via Nginx aprovados.
- `check_application_workflow.py --http --proposal`: deploy com serviços AWS
  simulados aprovado.
- `check_mysql_credential.py`: TLS/credencial e fluxo de persistência com duas vagas,
  caracteres especiais, candidato com ID `00042`, ranking vazio, replay concorrente
  e rollback completo aprovados em n8n/MySQL reais e descartáveis.
- Backend: `mvn -B verify`, 24 testes aprovados.
- Frontend: TypeScript e build Vite aprovados.

Nesta validação OCR, Bedrock e Pinecone foram simulados. A criação da infraestrutura
e o ensaio de aceite com os serviços reais da AWS continuam sendo as próximas etapas.
