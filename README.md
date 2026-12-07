# noctua-infraestructure

Infraestrutura Noctua em CloudFormation e automação n8n.

## Preparação da apresentação

Veja o [roteiro de criação do zero, preparação sem Bedrock e integração do workflow recuperado](docs/PREPARACAO_APRESENTACAO.md).

O workflow de deploy é `Workflow - Textract.json`, usado pelo Compose e pelo CLI.
O comando `python scripts/build_proposal_workflow.py` atualiza esse próprio arquivo
a partir de seus nós e de `files/proposal/`. Ele inclui o webhook do dashboard e
os 17 nós MySQL do original, com persistência por etapas nas 11 tabelas.
`scripts/proposal_original_persistence.py` mantém as consultas parametrizadas e
as referências entre as etapas. O baseline novo já inclui a chave
`Processamento.execution_id`; veja o roteiro antes de usar um banco existente.
Inclui acesso privado n8n → MySQL, usuário de escrita, comparação dos exports e ensaio de aceite.

Com `n8n_proposal` configurado, os dois caminhos de deploy inicializam o banco,
criam o usuário de escrita, cadastram/testam a credencial **Noctua MySQL (SSM)**
e só então publicam o Textract. Configure o proprietário, a API key e as credenciais
AWS/Bedrock/Pinecone no n8n privado antes de iniciar.
`scripts/prepare_proposal_database.py` continua disponível para preparação isolada
após o bootstrap do banco.

O código do nó `Build deployment request` fica em `files/application/build-deployment.js`.
Após alterá-lo, execute `python scripts/build_application_workflow.py` e reimporte
`application-n8n-noctua.json`. Use `--check` para conferir o arquivo gerado.

## Aplicação: MySQL, backend e frontend

A camada de aplicação usa frontends em **ASG + ALB**, EC2s backend/MySQL, imagens no **Docker Hub**, deploy via **SSM** e
credenciais da **role das instâncias**. A sessão temporária do AWS Academy é
necessária para as operações de implantação no computador/n8n local.

Consulte o [passo a passo de implantação](docs/IMPLANTACAO_APLICACAO.md).
Para distinguir visualmente os nós, consulte [frontends A/B no load balancer](docs/FRONTENDS_LOAD_BALANCER.md).
Para instalar o workflow de PDFs na EC2 privada e atualizar as imagens A/B, consulte
[Envio de propostas na AWS](docs/IMPLANTACAO_APLICACAO.md#envio-de-propostas-na-aws).
O parâmetro opcional `frontend_image_b` permite distribuir uma segunda imagem entre os frontends.

- `files/application.yaml`: nova stack de aplicação.
- `files/application.example.json`: configuração de referência; copie para `files/application.local.json` e preencha os valores locais.
- `scripts/application.py`: provisionamento, deploy e retirada controlada do banco antigo.
- `scripts/publish_images.py`: build/testes e publicação no Docker Hub.
- `application-n8n-noctua.json`: provisiona/atualiza a stack de aplicação e depois faz o deploy via SSM.

O Compose monta `files` em `/files`, os scripts em `/files/scripts` e o schema do
backend em `/files/database`. O workflow lê os arquivos atuais diretamente; não
precisa executar `prepare`, `plan` ou `apply` antes dele.

Para executar:

1. Preencha `files/application.local.json`, incluindo os digests das imagens publicadas.
2. Garanta a rede-base, a saída NAT, o instance profile e os parâmetros SecureString.
3. Execute `docker compose up -d --build` para aplicar os volumes e as permissões do Code node.
4. Importe `application-n8n-noctua.json` e selecione a mesma credencial AWS temporária
   nos nós **CloudFormation and Auto Scaling API**, **SSM infrastructure API**, **Send SSM command** e **Get SSM status**.
5. Execute **Start application deploy**. O workflow aplica o change set automaticamente,
   aguarda CloudFormation, descobre os frontends do Auto Scaling Group, aguarda todas
     as instâncias no SSM e implanta o workflow de propostas (quando `n8n_proposal` está
     configurado) → banco → backend → assets em todos os frontends → cada frontend.

Com Athena habilitado, o processamento Silver e o crawler devem ter concluído antes
do deploy. A saída `DEPLOY_VALIDATED` inclui a URL e o resultado de cada componente.

O template `compute.yaml` passa a deixar o MySQL sob responsabilidade da stack de
aplicação. Em ambientes existentes, a remoção da EC2 antiga precisa do change set
descrito no guia; editar o arquivo local não altera a AWS.
