# NEXO Faturamento Inteligente · Organização da V2

**16 de dezembro de 2026** · Distribuição completa para desenvolvimento, manutenção e futura publicação.

**Parecer local favorável para preparar a próxima publicação.** A cópia preserva os fontes da V2, os dois serviços, os testes, a configuração de deploy e o histórico técnico necessário à manutenção.

| Medida | Antes | Depois |
|---|---:|---:|
| Arquivos da pasta de trabalho | 7.428 | 542 |
| Tamanho lógico | 1.165.426.109 bytes | 20.292.544 bytes |
| Tamanho em MiB | 1.111,44 | 19,35 |
| Caminhos presentes no pacote Limpo | 312 | 312 |

A distribuição reduz o volume da pasta de trabalho em **1.145.133.565 bytes (98,26%)**. Os tamanhos são de conteúdo, sem compressão. Mover os originais para a Lixeira preserva sua recuperação e mantém os bytes ocupados no disco.

O inventário inicial de Downloads tinha 14 itens na raiz, 41.919 arquivos e 4.988.312.845 bytes. Além da V2, a rodada visual anterior concentrava 2.302.133.104 bytes de QA. A homologação anterior continha 332.032.626 bytes de ambientes instalados e 43.894.744 bytes de caches. Nenhuma dessas dependências instaladas integra a versão oficial.

## Qual versão foi usada

O código vem do diretório `NEXO` do Refinamento V2. Conferimos os 541 arquivos contra o ZIP R02, o manifesto de homologação e a lista de hashes da suíte principal. O ZIP Limpo continha um subconjunto exato de 312 arquivos. A organização recuperou 227 dos 229 ausentes a partir da própria V2 e descartou apenas duas saídas de vídeo antigas. Nenhum fonte da Main substituiu código da V2.

| Referência | Arquivos | Bytes extraídos | Identificação por conteúdo |
|---|---:|---:|---|
| Main original | 578 | 32.844.157 | Estrutura anterior, 26 migrações e 142 arquivos em `tests/` |
| Homologação ETL 2b0f3585 | 531 | 27.269.896 | Versão modular com Compiler e Decoder |
| Front-end Iceberg | 538 | 24.302.447 | Atualiza a apresentação, substitui a mídia e mantém o motor |
| Refinamento V2 R02 | 541 | 24.331.796 | 19 alterações e três inclusões sobre Iceberg, em 13 arquivos da interface e nove de testes |
| Refinamento V2 Limpo | 312 | 13.955.977 | Entrega anterior reduzida, sem a infraestrutura completa |
| FrontEnd-main | 114 | 13.636.603 | Pacote de referência visual separado da Main da aplicação |

A [comparação por arquivo](COMPARACAO_VERSOES.csv) cobre os 578 arquivos da Main e os 541 da V2. Os hashes e as colunas de bytes se referem às fontes de entrada. As 640 linhas incluem 221 arquivos idênticos no mesmo caminho, 197 alterados no lugar, 61 módulos transferidos, 99 itens só da Main e 62 inclusões da V2 após conciliar os caminhos. Dos módulos transferidos, 13 conservaram o hash e 48 evoluíram. Todas as migrações e todos os testes da Main têm correspondente na V2.

A coluna **Classe** registra A para execução, B para instalação e deploy, C para desenvolvimento e segurança, D para documentação, E para saídas regeneráveis, F para itens históricos substituídos ou consolidados e G para mudanças de diretório. **Finalidade** indica a função de cada módulo transferido. O CSV registra os nomes de relatórios e evidências anteriores para rastreabilidade.

<details>
<summary>SHA-256 dos arquivos de entrada</summary>

| Pacote | SHA-256 |
|---|---|
| Main | `34d5990807194594cf80fbf0ea4899d9f26dc977a9515416e7fcd1a2750290cf` |
| ETL | `86db2d2e102271afe0b904bb88de7046affc63ea2580ef9f3aabae0a8edb6c31` |
| Iceberg | `cb841651ebd5e86405d6ac70fcaa70b9271913240b7a4682097214360f58fafb` |
| V2 | `c6c3cc92d4c217ded96e792bd48ceb0d86cf672000b7b133874f06f2978264b4` |
| Limpo | `05054ae29582a2328d4923b840b10791ae9c6c50c59547eb19e559b62f406665` |
| FrontEnd-main | `1d51204c998b4627fc2a1896c10d6ae1c4a1d11bfd9eef5ba86bc99a93a04ad2` |

</details>

## O que ocupava espaço

| Origem na pasta de trabalho | Arquivos | Bytes | Destino |
|---|---:|---:|---|
| `QA` | 6.100 | 946.952.168 | Execuções e cópias temporárias fora da distribuição |
| `Entrega` | 248 | 169.837.592 | Resultados e pendências consolidados |
| `Base` | 538 | 24.302.447 | Versão anterior usada para comparação |
| `NEXO` | 541 | 24.331.796 | Fonte do projeto completo |
| `LEIA-ME.md` | 1 | 2.106 | Orientação incorporada ao README e ao relatório |

A conferência por SHA-256 achou 1.726 conteúdos distintos. Havia 5.702 cópias adicionais em 1.115 grupos, somando 773.089.570 bytes redundantes. Entre os 7.428 arquivos havia 2.005 imagens (713.426.935 bytes), oito ZIPs (214.305.233 bytes), oito MP4 (71.676.792 bytes) e 148 registros de execução (2.595.079 bytes). Essas classificações se sobrepõem às duplicatas. A pasta V2 não continha ambientes instalados, `node_modules`, caches usuais, bancos temporários ou backups identificados pelos padrões examinados.

<details>
<summary>Detalhamento de QA e Entrega</summary>

| Local | Arquivos | Bytes |
|---|---:|---:|
| QA/runs | 1.895 | 379.711.372 |
| QA/extraido | 3.848 | 349.982.764 |
| QA/pacotes | 8 | 123.779.249 |
| Entrega (arquivos diretos) | 8 | 104.510.795 |
| Entrega/Galeria | 180 | 62.380.977 |
| QA/previaGal2 | 180 | 62.380.977 |
| QA/previa | 3 | 13.775.778 |
| QA/pdf-teste | 21 | 10.433.381 |
| QA/cdn | 6 | 5.264.523 |
| Entrega/Evidencias | 60 | 2.945.820 |
| QA (arquivos diretos) | 107 | 1.195.541 |
| QA/tipografia | 16 | 330.529 |
| QA/primeira | 16 | 98.054 |

Os dois maiores arquivos avulsos eram cópias do ZIP da galeria (62.274.584 bytes cada). Os pacotes da aplicação e de relatórios também apareciam repetidos entre as áreas de entrega e de validação.

</details>

## O que foi mantido

- **Sistema completo.** Flask, modelos e 30 revisões Alembic, autenticação, isolamento entre empresas, contratos, portais, PDF, suporte, notificações, NexoBot, análises, Raio-X e seu microsserviço. Os arquivos de execução da V2 foram preservados byte a byte.
- **Dados e processamento.** O [Decoder](NEXO_ADAPTIVE_DECODER.md) mantém o motor ETL, o Compiler, as bases léxicas com [atribuições](../nexo_compiler/ATRIBUICOES.md) e a memória adaptativa. A revisão `a7c3e9f1b5d8` cria as tabelas da memória. A cadeia termina em `eb62c3f85014`. A distribuição traz esquema e migrações. Bancos, dados de clientes e credenciais ficam fora do repositório.
- **Interface.** Landing, Iceberg animado, oito ofertas, configurações, temas e layouts responsivos foram mantidos. O vídeo institucional aprovado tem 54 segundos, 1.620 quadros e SHA-256 `bd75a12864b73b2f83615b83fb7a7486f9a473b394653a09d9f85cfcdbd8210e`. Conservamos o MP4, a capa JPEG e o áudio de verificação. As [fontes históricas](../tools/nexo-motion/README.md) geram a demonstração anterior. O GIF e o pôster PNG antigos somavam 4.200.419 bytes.
- **Desenvolvimento.** Foram preservados `test_etl.py`, os 162 arquivos em `tests/`, os 11 em `microservico_raiox/tests/`, as fixtures, os dois instaladores, o verificador de segredos, os utilitários de diagnóstico, a verificação de backup, os requisitos e o [workflow](../.github/workflows/nexo-security-ci.yml). O CI inclui a suíte independente do Raio-X e concede 120 minutos à suíte principal. Todos os testes e controles originais permanecem ativos.
- **Manutenção.** Dos 539 arquivos da V2 incorporados, 531 mantiveram o conteúdo original. Foram revistos o workflow, o `.gitignore` e seis documentos. Acrescentamos este relatório, o CSV e a [nota dos planos](PLANOS_LANDING_V2.md). O Git ignora cópias de homologação, ambientes, materiais regeneráveis, arquivos locais e segredos.

## Validação local

Os testes foram executados em cópias temporárias no Ubuntu 24.04 via WSL, com dados sintéticos, Python 3.12.3, PostgreSQL 16.16, Playwright e Chrome 159. As dependências da CDN foram conferidas pelos hashes do registro da V2. Os dez grupos da aplicação reproduziram exatamente a lista de métodos e multiplicidades da descoberta integral e da homologação anterior. Uma execução repetida de um método não amplia a cobertura.

| Conjunto | Execuções concluídas | Falhas, erros ou omissões |
|---|---:|---:|
| Aplicação, incluindo Flask, segurança, frontend, Decoder, ETL e restauração | 3.572 | 0 |
| Seis módulos de PostgreSQL em clusters privados | 170 | 0 |
| Microsserviço Raio-X | 171 | 0 |
| **Total** | **3.913** | **0** |

Os identificadores dos métodos das três suítes coincidiram com o registro da V2. A primeira linha contém 3.527 métodos distintos e 45 repetições da própria descoberta. Inclui os 636 testes do recorte ETL e os 212 casos do recorte de navegador registrados na V2. As contagens dos recortes não foram somadas de novo.

- **Código e dependências.** Compilamos 352 fontes Python e 92 templates Jinja2. O Node conferiu os 16 scripts da aplicação e os três scripts de mídia. O TypeScript passou em `tsc --noEmit` após instalação pelo lockfile em cópia isolada. Verificamos imports, recursos dinâmicos, referências em CSS e templates, links internos e as 32 respostas de arquivos estáticos.
- **Instalação e inicialização.** Os dois instaladores oficiais do projeto foram executados em ambientes virtuais novos. O `pip check` passou em ambos. Conferimos 23 versões da aplicação, quatro de desenvolvimento e quatro do serviço. A inicialização WSGI com 2FA sintético, 30 migrações, 122 rotas Flask, Gunicorn local, `/healthz` e `/healthz/db` foi exercitada com banco privado. Não houve envio de mensagens reais.
- **Integração contínua.** O actionlint 1.7.12 validou o workflow. Foram conferidos os três jobs, os 18 blocos de shell, o instalador, os caminhos de trabalho e a configuração do Render. Um índice Git temporário confirmou a inclusão dos arquivos do projeto e a exclusão de resíduos. O GitHub Actions remoto não foi acionado.
- **Segurança.** O pip-audit não apontou vulnerabilidades conhecidas nas 53 dependências resolvidas da aplicação. O Bandit registrou dois avisos B310 nas chamadas ao Brevo em `comunicacao/emails.py`. A revisão confirmou que ambas usam uma origem configurada no servidor e verificam HTTPS e host. A chave usa cabeçalho sem reenvio em redirecionamento. Mantenha a configuração do provedor sob controle do operador.
- **Privacidade.** O scanner versionado apontou a URL ilustrativa da mensagem de configuração em `microservico_raiox/configuracao.py`. Usuário, senha e host são nomes genéricos. A conferência complementar incluiu exemplos, fixtures, tokens sintéticos, extensões, mídias e arquivos ocultos. Não identificamos credenciais reais nem dados privados de clientes. As verificações automatizadas têm alcance limitado e não substituem a revisão do commit.

## Histórico técnico e pontos para publicação

- Os diagnósticos antigos do ETL documentavam variações de leiaute, títulos deslocados, rodapés, separadores monetários, cancelamentos e conciliação mensal. Os procedimentos atuais estão no [guia de segurança dos arquivos](BAIA_DE_SEGURANCA_E_LEADS.md), na [trava de total](TRAVA_TOTAL_PDV.md) e nos testes de cobertura, saneamento e equivalência financeira. As referências históricas, inclusive a limitação registrada para nomes de arquivo sem caracteres latinos, permanecem identificadas no CSV. Os levantamentos de relatórios reais não acompanham o código.
- A incompatibilidade histórica da coluna de autorização da revisão `e4c004a26b01` motivou a conferência da cadeia Alembic. As rotas de saúde verificam processo e conectividade. Confira a revisão do banco antes de liberar tráfego, conforme a [preparação do Render](PREPARACAO_RENDER.md). O [plano de recuperação](OPERACAO_BACKUP_RESTAURACAO.md) trata as planilhas do bucket privado separadamente do dump SQL.
- A landing anuncia DOMO, Fendas, Abismos e combinações Iceberg. Contratos e permissões internos seguem os níveis vigentes. A equivalência comercial depende de decisão posterior. Nenhum preço, regra, layout ou permissão foi alterado.
- A execução no GitHub, a configuração efetiva do Render e o estado do Supabase real permanecem fora desta validação. Antes de publicar, confira o destino e os acessos do repositório, forneça as variáveis pelo cofre, confirme a cobertura de 2FA e execute a [integração contínua](CI_SEGURANCA.md) no commit escolhido. Nenhum push, merge, deploy ou acesso a dados de produção foi feito.
