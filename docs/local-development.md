# Desenvolvimento local

O ambiente Docker Compose executa `ngo-service`, `volunteer-service` e
`donation-service`, com PostgreSQL e DynamoDB Local. Ele não inicia serviços
de observabilidade nem acessa OCI, AWS ou um cluster Kubernetes remoto.

## Pré-requisitos

- Docker Engine com o plugin Docker Compose v2.
- Bash e `curl` instalados no host para executar os comandos e o smoke test.

Os serviços são construídos para a arquitetura nativa do host; não há
`platform` fixada no Compose.

## Iniciar e operar

Na raiz do repositório:

```bash
./scripts/dev-local.sh up
./scripts/dev-local.sh ps
./scripts/dev-local.sh logs
./scripts/dev-local.sh logs volunteer-service
./scripts/dev-local.sh logs --follow
./scripts/dev-local.sh smoke-test
./scripts/dev-local.sh down
```

`up` constrói as imagens uma vez com `--quiet-pull` e o cache local do Buildx/BuildKit.
`smoke-test` verifica serviços já iniciados e não dispara outro build; execute
`up` antes dele.

O script copia `.env.example` para `.env` na primeira execução, sem substituir
um `.env` existente. Os valores de exemplo são descartáveis e destinados
somente ao ambiente local. O `.env` é ignorado pelo Git.

O comando `down` preserva os volumes nomeados `postgres_data` e
`dynamodb_data`. `logs` mostra as últimas linhas e retorna; passe
`--follow` para acompanhar a saída continuamente. Para parar os serviços e
apagar os dados locais:

```bash
./scripts/dev-local.sh reset
```

`reset` remove os volumes do Compose e deixa os serviços parados. Essa remoção
é irreversível para os dados locais nesses volumes. Execute `up` para iniciar
novamente com bancos vazios.

## Endpoints e portas

| Serviço | Endereço local | Porta no container |
| --- | --- | --- |
| `ngo-service` | `http://localhost:8080` | 8081 |
| `volunteer-service` | `http://localhost:8081` | 8083 |
| `donation-service` | `http://localhost:8082` | 8082 |
| PostgreSQL | `localhost:5432` | 5432 |
| DynamoDB Local | `http://localhost:8000` | 8000 |

As portas do host podem ser alteradas no `.env`. As APIs expõem `GET /health`.
O smoke test verifica esses health checks, cria e lista uma ONG, um voluntário
e uma doação:

```bash
curl http://localhost:8080/health
curl http://localhost:8080/ngos
curl http://localhost:8081/health
curl http://localhost:8081/volunteers/1
curl http://localhost:8082/health
curl http://localhost:8082/donations
```

Os testes de criação usam dados únicos e não limpam os registros ao terminar.

## Bancos e configurações

O container PostgreSQL inicializa os bancos `ngos` e `donations` e executa os
scripts SQL existentes dos serviços somente quando o volume de dados é criado.
`ngo-service` e `donation-service` dependem do health check do PostgreSQL.
O `AWS_SQS_URL` fica vazio por padrão, mantendo a integração opcional de SQS
do serviço de doações desativada localmente.

DynamoDB Local é usado por `volunteer-service`, não por `donation-service`.
O inicializador cria idempotentemente a tabela `solidarytech-volunteers` com
chave de partição `id` do tipo string e capacidade sob demanda. Os itens também
mantêm `volunteer_id` como identificador de API compatível com clientes
existentes. O serviço consulta voluntários por `ngo_id` com `Scan`; não há GSI
definido no código nem no ConfigMap Kubernetes. O módulo Terraform AWS usa a
mesma chave `id`. A chave primária de uma tabela existente não pode ser alterada
no local: antes de aplicar Terraform a uma tabela antiga com `volunteer_id`, é
necessário planejar migração e preservação dos dados. O bootstrap OKE rejeita
um schema antigo sem apagar ou recriar a tabela automaticamente.

`AWS_ENDPOINT_URL` direciona somente o serviço local ao DynamoDB Local. O
código mantém o endpoint padrão do SDK quando essa variável não está definida,
como nos ambientes existentes. As credenciais `local` do `.env.example` são
valores fictícios exigidos pelo SDK/CLI e não são credenciais da AWS.

O Compose define `OTEL_EXPORTER_OTLP_ENDPOINT` vazio e `OTEL_SDK_DISABLED`
como `true`; nenhum collector ou backend de telemetria é iniciado.

## Testes automatizados e CI

Os testes de `ngo-service` usam um pool e cursores PostgreSQL simulados; os
testes de `volunteer-service` usam o `botocore.stub.Stubber`. Eles exercitam
`/health`, criação e consulta sem depender de serviços de banco externos.
`donation-service` usa um driver SQL em memória nos testes Go, também sem
conectar ao PostgreSQL. Os comandos locais são:

```bash
python -m pip install -r services/ngo-service/requirements.txt \
  -r services/volunteer-service/requirements.txt pytest
python -m pytest services/ngo-service/tests -v
python -m pytest services/volunteer-service/tests -v
cd services/donation-service && go test -race -v ./...
```

O workflow [`ci-apps.yml`](../.github/workflows/ci-apps.yml) executa os testes
unitários (`Unit Tests`), valida scripts shell, a sintaxe do `docker-compose.yml`
e os overlays Kustomize antes de permitir build, scan ou publicação. A execução
de containers via Docker Compose é destinada apenas à máquina do desenvolvedor
e não roda no runner do GitHub Actions. A descoberta de escopo (`Scope Discovery`)
seleciona quais serviços serão construídos; um `workflow_dispatch` valida e
constrói os três serviços. O workflow reutilizável mantém `Linter`, `SAST & SCA`
e `Build & Push`, e o resumo consolidado único é publicado ao final em `Resumo CI/CD`.

## Smoke remoto, APM e chaos

O workflow manual
[`smoke-and-chaos.yml`](../.github/workflows/smoke-and-chaos.yml) descobre o
LoadBalancer do Traefik, verifica os três `/health` por `kubectl port-forward`
e envia ciclos GET/POST pelos paths públicos do Ingress. A configuração atual
não encaminha `/health` pelo Ingress, por isso o health check não é feito
externamente. O endpoint Datadog é verificado sem ler ou imprimir a chave.

Cada ciclo cria uma ONG, um voluntário e uma doação de demonstração; os
endpoints atuais não oferecem limpeza, então esses registros permanecem nos
bancos. As doações também podem publicar no SQS se essa integração estiver
habilitada. O limite é 50 ciclos por execução; o default é 15. A confirmação de
ingestão no Datadog é assíncrona e não é consultada pelo workflow.

O modo `chaos-self-healing` exige `confirm_chaos=yes`. Ele registra a contagem
de réplicas em uma anotação, escala o Deployment para zero e aguarda até seis
minutos pelo evento de Alertmanager e pelo sucesso do workflow de self-healing.
Esse workflow restaura zero réplicas somente quando encontra a anotação de
chaos válida; execuções normais continuam usando rollout restart. Um passo
`always()` tenta restaurar a contagem original e remover a anotação mesmo se
o self-healing não concluir no prazo. O workflow remoto abre TCP/6443 somente
para o IPv4 do runner e tenta revogar/verificar a regra no encerramento.

Esses workflows remotos são acionados apenas por `workflow_dispatch`; não os
execute contra OCI/OKE sem autorização operacional e janela aprovada.
