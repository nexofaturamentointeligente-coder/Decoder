# Integração contínua de segurança

O [workflow de segurança](../.github/workflows/nexo-security-ci.yml) responde a pull requests abertas, atualizadas, reabertas e prontas para revisão, a pushes para `main` e ao acionamento manual. Para comprovar a execução remota, registre o commit, a URL e o resultado dos três jobs no GitHub.

## Eventos e verificações

| Job | Cobertura |
| --- | --- |
| `security-sqlite-browser` | Suíte própria do [microsserviço](../microservico_raiox/README.md), seguida da aplicação com Flask, Decoder, ETL, segurança, PDFs, navegador e restauração em PostgreSQL descartável. A suíte completa da V2 levou 91 minutos no registro de referência, por isso o limite deste job é 120 minutos. |
| `security-postgresql` | Seis módulos cobrem autenticação, revogação, restauração e migração de empresas, concorrência no ETL, configurações de conta e RLS. |
| `security-sca-sast` | As etapas consultivas de pip-audit, Bandit e varredura de credenciais requerem leitura do resumo, mesmo quando o job termina com sucesso. |

Os dois jobs de testes usam Ubuntu 24.04, Python 3.12 e `requirements-dev.txt`. O [instalador](../tools/install_dependencies.py) verifica o SHA-256 do wheel de pip 26.2.2 e a versão efetiva antes dos requisitos. As quatro dependências do microsserviço estão fixadas nas mesmas versões na aplicação. O serviço preserva seu [instalador próprio](../microservico_raiox/instalar_dependencias.py) para implantação separada.

O runner usa o Chrome com suporte H.264/AAC, dependências do Playwright, Poppler e os binários locais do PostgreSQL. Para o layout, instale Inter e JetBrains Mono. A etapa de cópias da CDN verifica a integridade do Bootstrap, da folha de ícones e do Plotly e inclui as fontes de ícones.

## Banco e isolamento

Os testes usuais criam arquivos SQLite temporários com usuários e dados
sintéticos. A variável global de fallback é SQLite em memória, nunca uma conexão
externa. As fixtures substituem esse fallback pelos bancos isolados de cada caso.

O serviço PostgreSQL é criado pelo próprio teste usando `initdb` e `pg_ctl`:
cluster temporário exclusivo, socket Unix privado com permissões 0700, sem
interface TCP, usuário efêmero e remoção ao final. Os testes não reutilizam o
servidor PostgreSQL padrão do runner. Nenhum contêiner `services` adicional é
necessário para um servidor que já possui esse ciclo de vida isolado.

`NEXO_TEST_POSTGRES_BIN` aceita somente diretório absoluto de binários locais.
Não é uma URL nem aceita DSN. O helper não escolhe banco usando `DATABASE_URL`
ou `DIRECT_URL`; variáveis de conexão e credenciais do ambiente são excluídas dos
utilitários. Os módulos PostgreSQL são executados explicitamente e falham quando
os binários obrigatórios não estão disponíveis. O ensaio de backup possui seu
próprio cluster descartável.

A versão PostgreSQL é registrada na execução. Um ensaio anterior
usou 17.11; o APT do runner pode fornecer outra versão suportada, conforme sua
distribuição. Não confundir essa execução com acesso ao Supabase de produção.

## Permissões e integridade

- O token do workflow tem somente `contents: read`.
- O checkout usa `persist-credentials: false`; os testes não recebem token
  administrativo ou segredos de produção.
- Não há `pull_request_target`, acesso a segredos, comandos de merge, publicação,
  migração de produção ou alteração de configurações externas.
- Chaves e variáveis declaradas no workflow são exclusivamente sintéticas.
- As Actions oficiais estão fixadas a commits completos, conferidos no GitHub:
  checkout v7.0.1 em `3d3c42e5aac5ba805825da76410c181273ba90b1` e setup-python
  v7.0.0 em `5fda3b95a4ea91299a34e894583c3862153e4b97`, ambas com Node 24.
- Atualizar esses pins exige nova revisão das versões e da execução real.

Pull Requests externas podem exigir aprovação do proprietário para iniciar
Actions. Falta de permissão, aprovação ou disponibilidade da conta deve ser
registrada como bloqueio, sem converter uma execução ausente em aprovação.

## Reproduzir os testes

Use Linux e um ambiente virtual sem credenciais de produção. Prepare `RUNNER_TEMP` em diretório temporário. Antes da suíte copie para `$RUNNER_TEMP/nexo-cdn` os seis recursos da etapa de CDN do workflow e confira os hashes. Instale Chrome, PostgreSQL, Poppler e as fontes indicadas acima.

```bash
python -I tools/install_dependencies.py --requirements requirements-dev.txt
python -m pip check
python -m playwright install-deps chromium
export NEXO_TEST_CHROMIUM="$(command -v google-chrome)"
export NEXO_TEST_POSTGRES_BIN="$(pg_config --bindir)"
export NEXO_TEST_CDN_DIR="$RUNNER_TEMP/nexo-cdn"
(cd microservico_raiox && python -B -m unittest discover -v -s tests -t .)
NEXO_TEST_BROWSER=1 python -B -m unittest discover -s tests -t . -v
python -B -m unittest tests.postgresql_auth_tokens -v
python -B -m unittest tests.postgresql_configuracoes -v
python -B -m unittest tests.postgresql_session_revocation -v
python -B -m unittest tests.postgresql_company_restore_security -v
python -B -m unittest tests.postgresql_company_restore_migration -v
python -B -m unittest tests.postgresql_etl_resource_security -v
```

Registre falhas, erros, omissões e repetições separadamente. A falta de um recurso do navegador pode deixar casos sem execução. Investigue cada ocorrência antes de aceitar o resultado.

## Confirmar a primeira execução

Após abrir a PR, consultar sua aba Checks e a aba Actions do repositório. Conferir
que o SHA pertence à branch esperada, que os três jobs foram analisados e
que as suítes PostgreSQL e navegador foram realmente executadas. Investigar
falhas antes de repetir e registrar os links e as contagens no relatório final.

Validar os nomes de checks efetivamente registrados antes de preparar regras
obrigatórias da `main`. A existência deste workflow não configura proteção de
branch nem autoriza merge ou deploy.

### Registro histórico anterior à distribuição V2

Primeira execução remota registrada no histórico da aplicação:
[39705086856](https://github.com/Helio965/Nexo---Faturamento-Inteligente---Render/actions/runs/39705086856),
PR #12, head `bb8578818cedf7da5bfc48a8c4469fc7143e1e8b`: ambos os checks
concluíram com sucesso. PostgreSQL levou 76 s e SQLite/browser 135 s. O relatório
de conclusão registra os detalhes. Após a pausa, os merges externos das PRs
#12/#11/#10 incorporaram o workflow à main. A execução de push
[39705823783](https://github.com/Helio965/Nexo---Faturamento-Inteligente---Render/actions/runs/39705823783)
no SHA `d6f0a9e20ccf0879919a10e0e6223c8290f5a8c2` também terminou com sucesso:
ambos os jobs e todas as etapas de teste aprovados. Isso comprova a operação
na main integrada; não configura proteção de branch nem autoriza deploy.

Nesta sessão, a API confirmou jobs/etapas aprovados, mas baixar os logs retornou
403 Forbidden. A origem desse 403 não foi comprovada por cabeçalhos; nenhum
controle foi contornado. Contagens locais e PostgreSQL 17.11 local são evidências
separadas: a contagem/versão específica do runner não foi extraída dos logs.
