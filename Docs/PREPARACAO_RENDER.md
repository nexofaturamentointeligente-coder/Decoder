# PREPARAÇÃO PARA HOSPEDAGEM NO RENDER - NEXO FATURAMENTO INTELIGENTE

Este documento detalha a configuração técnica necessária para publicar a aplicação no GitHub e hospedá-la no Render.

A pasta distribuída contém os fontes e o workflow, sem histórico Git nem remoto configurado. Antes de publicar, confira o destino autorizado, a privacidade do repositório, os segredos no cofre e os [resultados da organização](ORGANIZACAO.md). Os registros de publicação anteriores são históricos.

## 1. Requisitos Técnicos

- **Linguagem:** Python 3.12.10
- **Banco de Dados:** PostgreSQL (Recomendado: Supabase)
- **Servidor WSGI:** Gunicorn com 1 worker e threads (o sininho usa polling leve; nenhuma conexão longa prende thread)
- **Infraestrutura:** Render Web Service (Plano Free)

## 2. Publicação no GitHub

1. Crie um repositório público ou privado no GitHub.
2. Certifique-se de que o `.gitignore` está configurado para NÃO enviar:
   - `.env`
   - `instance/`
   - `uploads/`
   - `__pycache__/`
   - `.audit_tmp/`
3. Publique em branch própria e abra uma PR para revisão. Merge e implantação exigem autorização separada.
4. **Repositório oficial e `README.md`:** o histórico do projeto identifica como repositório de referência `https://github.com/nexofaturamentointeligente-coder/Nexo-Faturamento-Inteligente.git`, e o envio é manual, feito pelo proprietário. O `README.md` deste projeto é o oficial e vai no envio como está: em 18/11/2026 o proprietário decidiu que ele substitui o `README.md` antigo do remoto. Se o Git recusar o envio por históricos diferentes, não use `--force`: isso apagaria o histórico do remoto.

5. **Trava do total do PDV:** aplique as migrações `c7d41e9a2b60` e `e2f7a94c1d35` antes de o código novo receber tráfego. Sem elas, nenhuma nova devolutiva é publicada. Ver `Docs/TRAVA_TOTAL_PDV.md`.
6. **Aceite dos Termos e da Política:** a migração `a8d3f6b91c24` vem depois delas (`flask db upgrade a8d3f6b91c24` aplica as três; `head` inclui também a `b3e9d6c1f7a2`, do item 7). Sem ela, nenhum aceite é exigido e os documentos ficam indisponíveis. Assim que um documento for publicado, todos os clientes veem o modal de aceite no acesso seguinte. Ver `Docs/CONFIGURACOES_DA_CONTA.md`.
7. **Planos por nível e Raio-X do PDV:** a migração `b3e9d6c1f7a2` vem depois da `a8d3f6b91c24`. Ela cria quatro tabelas, grava o catálogo de níveis e funcionalidades e, no Supabase, liga o RLS e as políticas `deny_api_access` e `acesso_servidor`. Sem ela, o portal segue igual, sem os itens novos do menu, e as rotas `/onboarding/*` respondem 503. O Raio-X roda no worker isolado do ETL, então só funciona no Linux do Render, como o processamento das análises. Ver `Docs/PLANOS_E_RAIO_X.md`.
8. **Avaliação de Cenário (leads):** as migrações `f4c2a8e1d9b6`, `5e1b9c3a7d20` e `6a8f2d4c0e13` vêm depois da `b3e9d6c1f7a2`, nessa ordem. A primeira cria `lead_avaliacao` e `brainstorming_dados_pdv`, com RLS e as mesmas políticas, e a função `expurgar_brainstorming_pdv` (TTL de 30 dias). A segunda amplia a staging (somas por produto e ano, marcas, bloco da triagem, unicidade e registro do consultor). A terceira agenda o expurgo diário no pg_cron do próprio banco, se a extensão estiver habilitada no Supabase (Database › Extensions); sem ela, não faz nada e o comando `flask leads expurgar-pdv --aplicar` segue valendo. O código pode ir antes delas: a tela `/admin/leads` (só consultores) mostra que faltam as migrações e não lê arquivo nenhum. A avaliação roda no worker isolado do ETL, então só funciona no Linux do Render. Ver `Docs/AVALIACAO_DE_CENARIO.md`.

   **Depois delas:** a `7c4e2a9b5d31`, a `9b3e5d7f1a28` e a `c5f8a1d3e7b9` (Avaliação de Cenário, Etapas 2 e 3, e os indicadores executivos do lead) e a `d9e4b7a2c6f1` (Evolução & Conquistas do Raio-X). A `d9e4b7a2c6f1` cria `diagnostico_fechamento`, os retratos mensais do Raio-X do painel Evolução & Conquistas, com RLS e as mesmas políticas. O código pode ir antes dela: sem a tabela, o Raio-X grava igual e o painel mostra o estado inicial. Aplicar pela revisão (`flask db upgrade d9e4b7a2c6f1`), depois de conferir `flask db current`. Ver `Docs/PLANOS_E_RAIO_X.md`, seções 4.3 e 7.

   **Depois da `d9e4b7a2c6f1`:** a `e7a1c3f5b9d2` e a `f2b6d8a4c1e9` (lead captado pelo site e pelo microsserviço do Raio-X), a `c8e2a4f6b0d1` (aceite dos termos pelo lead da landing), a `d3f5b7a9c1e2` (avaliações dos clientes) e a `a7c3e9f1b5d8` (memória do Adaptive Decoder, item 11). A V2 segue com `e70b4ac91d36`, `c48bd7f19e26` e `eb62c3f85014`. A última é o único `head` dos fontes auditados.
9. **Teto de células do ETL:** o limite de 500.000 células por aba passou a ser rígido. Antes de publicar, confira no painel do Render que a variável `ETL_MAX_CELLS_PER_SHEET`, se existir, vale no máximo 500000. Um valor acima disso (o teto antigo era 1.000.000) faz a configuração ser recusada, e o app não sobe.
10. **Baia de Segurança:** não depende de migração. Todo relatório enviado passa pela triagem antes do banco, e a validação do upload no worker isolado passou a ter o dobro do prazo do ETL (até 120 s), como o Raio-X. Arquivos com fórmula, macro, objeto incorporado ou qualquer parte além das de dados (comentários, configurações de impressão, vínculos) são gravados como cópia só com valores; os números lidos pelo ETL não mudam. Ver `Docs/BAIA_DE_SEGURANCA_E_LEADS.md`.
11. **Memória do Adaptive Decoder.** Os novos envios de vendas e compras exigem as quatro tabelas da revisão `a7c3e9f1b5d8`, posterior à `d3f5b7a9c1e2`. Confira a revisão e as tabelas antes de liberar o código. Se a memória estiver ausente, o envio é recusado e o arquivo anterior fica preservado. As rotas `/healthz` e `/healthz/db` não verificam esse esquema. Consulte [o fluxo do decoder](NEXO_ADAPTIVE_DECODER.md).

## 3. Configuração no Render

### A. Criação do Serviço
- **Tipo:** Web Service
- **Runtime:** Python
- **Branch:** `main`
- **Região:** Oregon (us-west-2) - *Mesma região do Supabase para menor latência.*

### B. Comandos de Build e Inicialização
- **Build Command:** `python -I tools/install_dependencies.py --requirements requirements.txt`
- **Start Command:** `gunicorn -w 1 --threads 50 --timeout 180 -b 0.0.0.0:$PORT wsgi:app`
- **Health Check Path:** `/healthz`

O build versionado prepara pip 26.2.2 verificado por SHA256 antes da aplicação e confirma a versão. O comando efetivo no painel pode divergir deste arquivo: sua adoção deve ser verificada pelo operador em etapa autorizada. A SEC-006B não acessa o painel nem corrige automaticamente builds/produção já existentes. Não são executados seed ou migrações pelo instalador.

### C. Variáveis de Ambiente (Env Vars)
| Variável | Obrigatória | Descrição |
| :--- | :---: | :--- |
| `FLASK_ENV` | Sim | Definir como `production` |
| `NEXO_ADMIN_TOTP_OBRIGATORIO` | Sim | `1` exige um mapa válido já na inicialização do serviço |
| `NEXO_ADMIN_TOTP_CHAVES` | Sim | Segredo JSON gerido pelo cofre, uma entrada por ID administrativo ativo |
| `SECRET_KEY` | Sim | Chave aleatória segura (use `generateValue: true` no Render) |
| `DATABASE_URL` | Sim | URL de conexão do PostgreSQL (via Transaction Pooler - porta 6543) |
| `DIRECT_URL` | Sim | URL para migrações: conexão direta ou Session pooler (ambos na porta 5432), com SSL; nunca o Transaction pooler (6543). Segundo a documentação do Supabase, a conexão direta usa IPv6 (IPv4 só com add-on) e o Render só tem IPv4: a partir dele, use o Session pooler |
| `PROXY_FIX_HOPS` | Sim | Definir como `1` (Render usa 1 proxy reverso) |
| `BREVO_API_KEY` | Sim | Chave **de API** do Brevo (`xkeysib-…`, não a chave SMTP) para envio de e-mails via HTTPS (Render Free bloqueia SMTP). Sem valor no painel, o envio fica desativado |
| `MAIL_DEFAULT_SENDER` | Sim | E-mail remetente verificado no Brevo |
| `PYTHON_VERSION` | Sim | `3.12.10` |
| `NEXO_PUBLIC_URL` ou `RENDER_EXTERNAL_URL` | Sim | Origem HTTPS canônica para links sensíveis e validação do host em produção |
| `SUPABASE_KEY` | Para ler os anexos dos leads | Segredo fornecido pelo cofre do servidor. Sem ele, os botões de acesso às planilhas ficam desabilitados. |
| `SUPABASE_BUCKET` | Opcional | Bucket privado em uso no Raio-X. Padrão `leads-raio-x`. |
| `MICROSSERVICO_RAIOX_URL` | Conferir na implantação | Configure a origem HTTPS do serviço correspondente ao ambiente. Verifique a política de origem e o CORS antes de aceitar dados. |
| `EVOLUTION_API_URL` | Não | Evolution API, em `https`, para as mensagens automáticas por WhatsApp. Sem ela, a chave e a instância, os disparos ficam desligados (só aviso no log) |
| `EVOLUTION_API_KEY` | Não | Chave global da Evolution API (segredo) |
| `EVOLUTION_INSTANCE_NAME` | Não | Instância conectada ao WhatsApp da NEXO |
| `WHATSAPP_EMPRESA_NUMERO` | Não | Número comercial com DDI (ex.: `5562999999999`) dos botões `wa.me`; vazio os esconde |

Despertador do plano Free: um monitor externo chamando `GET /ping` a cada 10 a 14 minutos mantém o serviço acordado, sem login e sem consultar o banco. Antes, pese o limite de 750 horas por workspace e a pausa do Supabase Free, conforme a seção 4 de [WHATSAPP_EVOLUTION.md](WHATSAPP_EVOLUTION.md).

Antes de liberar o serviço, autorize no Brevo as faixas de IP de saída do Render
(*serviço → Connect → Outbound*) e confira *Admin → Diagnóstico de e-mail* e o
envio de teste. Procedimento completo e tabela de falhas em
[EMAILS_TRANSACIONAIS.md](EMAILS_TRANSACIONAIS.md).

---

## 4. Procedimento de Primeira Instalação (Manual)

O Render executa apenas o build e o start. A preparação do banco de dados e do administrador deve ser feita manualmente na primeira vez.

### Passo 1: Migrações do Banco
Para criar as tabelas no Supabase/PostgreSQL, execute localmente (conectado ao banco de produção via `DIRECT_URL`) ou via terminal do Render (se disponível).
Em produção a aplicação exige `DATABASE_URL` mesmo no modo direto (sem ela, `create_app` falha com `RuntimeError: DATABASE_URL PostgreSQL é obrigatória em produção.`); com `NEXO_DB_DIRECT=1`, a migração usa a `DIRECT_URL`:
```bash
export FLASK_ENV=production
export NEXO_DB_DIRECT=1
export DATABASE_URL="sua_url_pooled_do_supabase_porta_6543"
export DIRECT_URL="sua_url_direta_do_supabase_porta_5432"
export SECRET_KEY="sua_chave_secreta"
flask db upgrade
```

Antes de executar, faça a verificação da seção 5 (revisão atual × head, backup verificado). Não digite segredos reais em comandos que fiquem no histórico do shell; carregue-os de arquivo protegido fora do repositório ou de um gerenciador de segredos e limpe as variáveis ao final.

### Passo 2: Criação do Administrador Inicial
Após as migrações, no mesmo terminal (o `scripts/seed.py` precisa das mesmas variáveis do Passo 1), execute o script de seed para criar a conta master:
```bash
export ADMIN_EMAIL="seu-email@admin.com"
export ADMIN_NOME="Nome do Administrador"
export ADMIN_SENHA="senha_forte_escolhida"
python scripts/seed.py
```

### Passo 3 — Segundo fator e recuperação

Em produção, **a senha sozinha nunca libera o painel**. O serviço do Blueprint exige um mapa válido já na inicialização. Em uma instalação nova, mantenha o servidor fora de tráfego. Execute a migração e o cadastro em um processo de manutenção separado, sem as duas variáveis de TOTP enquanto os IDs ainda não existirem. Esse modo permite preparar o banco, mas continua bloqueando o acesso administrativo sem chave. Nunca rode o seed para atualizar uma base que já possua as contas.

1. No cadastro autorizado, confira os IDs de todos os administradores ativos sem empresa. Gere no cofre uma chave aleatória diferente de 32 bytes por ID, em Base32 maiúsculo (52 caracteres, com preenchimento opcional). O segredo é um objeto JSON com os IDs decimais como nomes das propriedades e as chaves como valores. Não o publique nem o informe em linha de comando.
2. Entregue a cada responsável apenas seu fator por canal protegido. Configure o aplicativo com SHA-256, seis dígitos e janela de 30 segundos. Confira a hora do dispositivo. O código só vale na janela atual e uma única vez. Veja a [RFC 6238](https://www.rfc-editor.org/rfc/rfc6238.html).
3. Configure as duas variáveis no serviço e no processo de conferência. Em serviço existente, cadastre o segredo manualmente **antes** da atualização. O [Blueprint do Render](https://render.com/docs/blueprint-spec#environment-variables) só solicita os valores de `sync: false` na criação. A opção [Save only](https://render.com/docs/configure-environment-variables) preserva o serviço em execução até a próxima implantação.
4. Após as migrações, use `flask --app app conferir-2fa-admin` no ambiente de destino autorizado. O comando consulta apenas IDs e falha se faltar conta ou chave, ou se sobrar uma chave. Código zero comprova correspondência cadastral. Valide em homologação, conta por conta, dispositivo válido, ausência de código, reutilização, troca de senha, reinício e novo login. Registre responsáveis, data e resultado sem registrar chaves, códigos ou capturas do cadastro.
5. Para perda de aparelho ou troca de responsável, use outro administrador provisionado ou o procedimento de emergência do cofre, com verificação independente da identidade e dupla aprovação. Revogue sessões, inative a conta de saída quando aplicável e substitua a chave comprometida. Provisionar outra pessoa exige um ID individual. Retire chaves antigas, confira a cobertura de novo, reinicie os processos autorizados e teste que o fator anterior falha e o novo funciona. Avise o titular. Nunca desligue o fator para recuperar acesso. Consulte as [orientações da OWASP](https://cheatsheetseries.owasp.org/cheatsheets/Multifactor_Authentication_Cheat_Sheet.html#changing-mfa-factors).

Bloqueie a liberação se faltar um teste de acesso ou recuperação. `NEXO_ADMIN_TOTP_OBRIGATORIO=0` reserva o modo opcional a desenvolvimento e não desliga a proteção em produção.

---

## 5. Atualizações e Deploys Posteriores

O YAML versionado declara `autoDeployTrigger: 'off'`, mas isso não comprova a configuração efetiva do painel. O proprietário informou Auto-Deploy **ativado** durante a SEC-006. Merge/push na `main` pode disparar implantação: verificar o painel e obter autorização antes de qualquer integração. Esta documentação não modifica a configuração real nem autoriza deploy.

Antes de alterar o schema, preparar backup autorizado, validar a restauração isolada e revisar o plano específico de recuperação conforme [Operação de backup, restauração e recuperação](OPERACAO_BACKUP_RESTAURACAO.md). Reverter o código não reverte o banco. Nenhum comando de migração ou publicação deste documento deve ser executado como teste de backup.

Para atualizar a aplicação (roteiro revisado na Etapa 0.2A; cada passo depende de autorização do responsável):
1. Trabalhe em branch própria e PR. Antes de qualquer merge ou push na `main`, confirme no painel o estado real do Auto-Deploy e desative-o, ou garanta outro bloqueio da publicação automática, até o banco estar na revisão exigida pelo código.
2. Compare sempre a revisão do banco com a do código, mesmo sem arquivos novos em `migrations/versions`: `flask db current` (somente leitura, com as variáveis do Passo 1) × `flask db heads` (local). A head é a impressa por `flask db heads` no checkout do SHA que será publicado (em 28/10/2026, na `main` `1018999`: `81287c74387a`, migração da gestão contratual; não use um valor fixo deste documento) e a revisão aplicada em produção não está confirmada; se forem diferentes, o código atual depende da migração.
3. Para migrar: backup autorizado e restauração isolada aprovados ([Operação de backup](OPERACAO_BACKUP_RESTAURACAO.md)); janela com tráfego e escritores antigos suspensos, como exige a `e4c004a26b01`, por mecanismo que o operador deve definir e conferir no Render; então `flask db upgrade REVISAO_APROVADA` (substituir pelo id da revisão aprovada).
4. Com o banco na revisão exigida, publique manualmente o SHA aprovado (**Manual Deploy**), sem usar "latest commit" sem conferir o SHA; valide `/healthz`, `/healthz/db` e os fluxos principais antes de reabrir o tráfego.

### Conferência de migrações

Compare o histórico local com a revisão efetiva do banco em manutenção. Se houver uma revisão desconhecida, mais de uma ponta, ou divergência entre a tabela de versão e os objetos reais, interrompa a atualização e investigue antes de liberar o tráfego. Não use `stamp` para simular uma atualização.

Nesta versão, depois de `e70b4ac91d36` vêm [`c48bd7f19e26`](../migrations/versions/c48bd7f19e26_conferencia_lote.py) e [`eb62c3f85014`](../migrations/versions/eb62c3f85014_privilegios_catalogo_e_sequencias.py), nessa ordem. A primeira registra a conferência por versão de lote e impede o descarte de registros preenchidos. A segunda protege as tabelas da aplicação e suas sequências no PostgreSQL, inclusive o catálogo e o controle de versão. O acesso do portal ao catálogo é pelo servidor.

Antes da segunda revisão, confira se o proprietário que migra é quem cria os objetos e se outras aplicações dependem dos privilégios padrão dele no mesmo esquema. A revisão interrompe a operação em caso de concessões globais incompatíveis. Um privilégio global não se revoga apenas no esquema, conforme a [documentação do PostgreSQL](https://www.postgresql.org/docs/16/sql-alterdefaultprivileges.html). Não amplie o escopo de revogação sem revisar os outros consumidores. Um downgrade não reabre o acesso público.

Após a atualização em ambiente autorizado, valide a leitura da aplicação, o bloqueio da leitura direta pelos papéis públicos, a [conferência de compras](TRAVA_TOTAL_PDV.md), a cobertura de segundo fator e a recuperação. Mantenha o backup anterior até a aprovação de restauração e dos fluxos de negócio.

O incidente de login de outubro de 2026 envolveu a coluna `usuario.geracao_autorizacao` da revisão `e4c004a26b01`. Se o ambiente ainda estiver em `b7c4e2a9f031`, confira essa etapa no histórico, suspenda os escritores e teste a cadeia completa em restauração isolada. O [roteiro de restauração](OPERACAO_BACKUP_RESTAURACAO.md) cobre a recuperação do banco caso a verificação falhe.

## 6. Diagnóstico de Erros Comuns

| Erro | Causa Provável | Solução |
| :--- | :--- | :--- |
| `RuntimeError: SECRET_KEY válida é obrigatória` | `SECRET_KEY` ausente ou igual ao padrão de dev. | Adicione a variável `SECRET_KEY` no painel do Render. |
| `RuntimeError: DATABASE_URL PostgreSQL é obrigatória` | `DATABASE_URL` não configurada. | Insira a URL de conexão do Supabase. |
| `503 Service Unavailable` em `/healthz/db` | App não consegue falar com o banco. | Verifique as credenciais e se o banco Supabase não está pausado. |
| `400 Bad Request` em formulários | Token CSRF expirado ou ausente. | Atualize a página e tente novamente. |
| Erro de upload de arquivo | Disco efêmero do Render. | Verifique se o código está usando `infraestrutura/storage.py` (que salva no banco). |
