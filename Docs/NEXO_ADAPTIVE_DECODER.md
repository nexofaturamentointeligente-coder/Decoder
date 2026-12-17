# NEXO Adaptive Decoder — registro técnico

Data: 07/12/2026. Ontologia `2026.12.07-6`, bases lexicais `2026.12.05-4` (`decoder 1.1`).

## O que é

O Adaptive Decoder lê os **títulos** de um relatório de vendas ou de compras de um PDV e diz ao motor ETL em qual coluna está cada campo: `{campo: índice}`. Ele também diz a linha e a altura do cabeçalho. É uma camada de reconhecimento de títulos mais completa que o dicionário de aliases do ETL. Ele entende abreviações, palavras grudadas, outros idiomas, erros de grafia e títulos compostos.

Ele **não**:
- calcula, soma ou faz quantidade × unitário;
- altera, preenche, inclui ou exclui valores e linhas;
- trata cancelamentos, devoluções ou rodapés;
- calcula indicadores ou a Curva ABC.

Também não usa IA, aprendizado de máquina, LLM, embeddings nem APIs externas. O léxico é local: a ontologia do NEXO e bases abertas (OpenWordnet-PT, WordNet, Onto.PT) convertidas em `lexico_bases.json`. Uma coincidência numérica nunca prova o significado de um título. Quando o título é ambíguo, o decoder recusa.

Todo o cálculo continua no ETL (`motor_etl/etl_processor.py`), com as regras comerciais da versão original. A validação comercial (`motor_etl/etl_validacao_comercial.py`) fica do lado do ETL e só recusa. Ela recusa um plano quando o ETL daria uma devolutiva errada com ele, por exemplo:
- o total da nota repetido nos itens da mesma nota;
- itens sem fornecedor;
- total que não fecha com quantidade × unitário;
- leitura fraca sem confirmação.

## Integração ao ETL

O decoder é parte permanente do motor. Em cada novo envio periódico, reconhece primeiro os títulos nativos. Quando necessário, investiga sinônimos e abreviações e revalida a memória da empresa. O motor confere o plano e os dados comerciais. O arquivo liberado e o plano são vinculados pelo SHA-256 e gravados na mesma transação. A revisão `a7c3e9f1b5d8` precisa estar aplicada. Se as quatro tabelas estiverem indisponíveis, o envio é recusado e o arquivo vigente é preservado.

Arquivos antigos sem plano, o Raio-X e a Avaliação de Cenário passam pelo mesmo reconhecimento local. Leituras sem empresa identificada não consultam memórias privadas. O Raio-X e a Avaliação preservam as regras de classificação de tabelas auxiliares e de cobertura do histórico.

Na análise de Vendas e Compras, períodos explícitos devem coincidir entre si e com o cadastro, incluindo os dias inicial e final. Se apenas um arquivo declarar datas, esse período é conferido com o cadastro. Na ausência de datas explícitas, vale o cadastro. Para uma publicação antiga, a interface e o PDF exibem o período da base e a política de cobertura continua abrangendo também o cadastro. Divergências impedem nova publicação.

A leitura do período termina no cabeçalho reconhecido e usa a matriz que o ETL já leu. São aceitos intervalos de datas, competências numéricas ou por extenso, trimestre e ano declarados. Em “jan a mar de 2025”, a base vai de 1 de janeiro a 31 de março. Para um intervalo de nomes de meses que atravessa a virada do ano, informe os dois anos. O período pode aparecer no próprio título ou em células e linhas sucessivas. Os dias são mantidos em intervalos parciais, como “3 de setembro a 16 de outubro de 2025”. Dois intervalos explícitos conflitantes no cabeçalho impedem o cálculo. A data de impressão e as datas em linhas de itens não definem a base da análise periódica.

Na coluna do fornecedor, um nome comercial com SUM ou TOTAL é conferido com o contexto da linha. O motor preserva documentos distintos de valor igual e verifica se uma linha de fechamento somaria novamente compras já contabilizadas.

O vínculo de cada envio novo inclui as datas identificadas na cópia liberada. Uma lista vazia indica que o arquivo não declarou período. A informação fica no uso da análise e não integra o leiaute aprendido. A publicação verifica as duas evidências. Em análises antigas com os arquivos disponíveis e sem essa informação, o processo isolado confere os arquivos em memória. Ele pode recusar uma combinação mesmo que o período salvo pelo motor anterior confira com o cadastro, pois antes o período de Vendas tinha prioridade. A recusa mantém os últimos indicadores e a Curva ABC e bloqueia a publicação.

No Raio-X, o portal rejeita arquivos idênticos. Ao receber reexportações do mesmo conjunto de operações, o motor também considera o período e a filial identificada. O motor compara as operações independentemente da ordem e considera os códigos dos produtos quando ambos os arquivos os trazem. Recusa duplicatas do mesmo período explícito. Se as duas cópias não declararem datas, contabiliza uma vez e informa o motivo. Se só uma declarar o período, a repetição integral de várias operações distintas exige identificar as datas ou retirar a cópia. Uma venda avulsa igual pode pertencer a outro mês e permanece na soma com um aviso. A venda item a item com data continua absorvendo o resumo do período coberto. Relatórios distintos com datas que se sobrepõem seguem a regra de aviso do Raio-X. A Avaliação de Cenário mantém a própria regra de recusa de sobreposição.

A nota identificada pela chave de acesso ou por emitente, série e número tem o valor contado uma vez.

O envio recusa colunas de significado incerto que afetariam o cálculo. As seguintes regras também se aplicam a leiautes nativos.
- uma coluna com dados e título que o léxico não conhece ("Subtotal", "Seq." sem ser a numeração 1, 2, 3...) ou um código do tipo da operação recusa o relatório;
- uma coluna de título conhecido sem papel no ETL fica de fora, como no ETL; se o título for de valor ou quantidade, os números dela passam pela mesma conferência das colunas de dinheiro do leiaute adaptado;
- a numeração das linhas (1, 2, 3...), a coluna de título de percentual e a coluna sem título sob um título de percentual mesclado ficam de fora;
- uma coluna "Estado" só com UFs (siglas ou nomes) é o endereço e fica de fora; com palavras de situação ("Cancelada"), vale como situação, e as canceladas saem da soma.

A recusa não troca o arquivo vigente.

O compilador legado foi removido. Seus registros continuam protegidos pelas regras de isolamento da empresa.

## Arquivos e fluxo

| Arquivo | Papel |
|---|---|
| `motor_etl/etl_decoder.py` | Escolha do cabeçalho, leitura das colunas, reconciliação com o mapa nativo do ETL e decisão (`NATIVO`, `APROVADO` ou `RECUSADO`). |
| `motor_etl/etl_decoder_contrato.py` | Contrato do plano: campos, versão, assinaturas e validação do plano. |
| `nexo_compiler/lexico.py` | Leitura de um título em conceitos (átomos) e campo. |
| `nexo_compiler/motor.py` | Reconhecimento por coluna: léxico, tipo do conteúdo e montagem do mapa. Não faz cálculo financeiro. |
| `nexo_compiler/memoria.py` | Memória de leiautes. |
| `nexo_compiler/conhecimento/ontologia.json` | Conceitos, campos, bloqueios e palavras. Toda mudança troca a versão. |
| `nexo_compiler/conhecimento/lexico_bases.json` | Formas das bases abertas. |
| `motor_etl/etl_validacao_comercial.py` | Vetos do lado do ETL. |
| `motor_etl/etl_processor.py` | ETL original. Pontos de integração: `_titulos_plano`, `_altura_do_plano_coerente`, `_deteccao_do_plano` e o parâmetro `plano=`. |

O fluxo do upload:
1. `etl_uploads.ler_upload_validado` recebe o arquivo.
2. O processo isolado (`etl_worker`, operação `validate`) chama `security_gatekeeper.triar`, que segue para `_triar_com_decoder`.
3. `etl_decoder.identificar` reconhece os títulos.
4. `etl_validacao_comercial.validar` aplica os vetos.
5. `etl_processor._deteccao_do_plano` e `exigir_linhas_de_dados` conferem o plano.
6. O ETL calcula com o plano.

Uma recusa do decoder bloqueia o upload e não substitui o arquivo vigente.

## Aprendizado (memória de leiautes)

Migração `a7c3e9f1b5d8`, com quatro tabelas:
- `compilador_layout`: os leiautes aprendidos de cada empresa. Guarda a assinatura normalizada dos títulos, o mapa título → campo, a versão e a origem do PDV como hash (`pdv:<16 hex>`).
- `compilador_uso`: a decisão e o SHA-256 dos bytes de cada upload.
- `compilador_conhecimento` e `compilador_conhecimento_empresa`: a biblioteca global. Ela só guarda títulos feitos de vocabulário do léxico, confirmados por duas ou mais empresas e sem contradição.

A chave de `compilador_conhecimento_empresa` (conhecimento + empresa) é natural, sem sequência própria, como as demais chaves naturais do NEXO (`autoincrement=False` no modelo; o esquema do banco não muda). Com isso, o ensaio de backup e restauração no PostgreSQL passa com as 42 tabelas.

Nenhuma dessas tabelas guarda valores, quantidades, registros, nomes de produto, documentos ou dados pessoais. Um leiaute aprendido nunca dispensa as conferências no envio seguinte. O decoder recusa um cabeçalho que traga a primeira operação na segunda linha do título, e isso impede que essa operação seja gravada como título.

## Histórico de homologação anterior à integração permanente

Tudo com dados sintéticos, numa cópia descartável do projeto, com a rede de saída bloqueada (só 127.0.0.1), e-mail e WhatsApp desligados e sem credenciais. Resultados da última rodada completa (r11). A versão final (r12) repetiu a matriz, os 78 casos adversariais, o upload com o decoder e os 22 pares financeiros, com resultado igual ao da r11:

- **Matriz de 1.100 casos.** Vendas e compras de PDVs fictícios, com títulos em português, espanhol e inglês: abreviados, grudados, com erro de grafia, em uma ou duas linhas, com preâmbulo e rodapé.
  - 644 aprovados com o mesmo resultado financeiro do oráculo, 300 de 300 recusas corretas e nenhuma aprovação incorreta.
  - 111 falsos negativos: títulos legítimos recusados (recusa segura).
  - 45 casos diferem só na telemetria (ordem da lista de colunas e nome do total da compra), sem diferença de dinheiro.
  - Nos 800 controles que a versão original já lia, o resultado é igual ao dela. Indicadores, Curva ABC e saldo parado são iguais em todos os aprovados. Os bytes dos arquivos e as matrizes de origem ficaram intactos nos 1.100 casos.
- **22 pares financeiros** (`tests/test_etl_financial_equivalence`, contra o arquivo dourado): os 22 dão o resultado do arquivo dourado pelo ETL (15 testes) e pelo decoder (`tests/test_etl_decoder_nativos`: cada relatório sai NATIVO ou APROVADO, a validação comercial aprova e o ETL com o plano dá os mesmos indicadores, Curva ABC, período, telemetria e alertas).
- **78 casos adversariais**, pelo worker isolado e pela chamada direta: 72 recusas corretas, 5 limitações da versão original e 1 inconclusivo (o resultado esperado depende de uma interpretação não comprovada). Os mapas são iguais ao esperado nos 78.
- **Jornadas** (banco SQLite descartável):
  - 10 clientes × 12 competências e o uso por clientes e pela administração: 130 casos aprovados;
  - controle histórico dos dois fluxos anteriores à integração permanente: 24 aprovados e 12 recusas corretas;
  - piloto de publicação: 3 aprovados.
  A contraprova de publicação não encontra mais o erro de compras que ela foi feita para expor: o total comprado confere com o oráculo.
- **Persistência e aprendizado** (PostgreSQL 18 privado em 127.0.0.1, porta aleatória, sem acesso a produção): aprendizado por empresa com 10 clientes 60/60, biblioteca global 10/10, persistência entre processos 7/7, concorrência e múltiplos clientes 9/9.
- **Testes:** os 9 módulos do decoder passam na r12 (156 testes, na cópia de homologação). Na entrega, os módulos do decoder são 8 (`tests/test_etl_decoder_*.py` e `tests/test_nexo_compiler.py`, 97 testes); o de PostgreSQL exige `NEXO_TEST_POSTGRES_BIN`. Persistência, jornadas e a suíte completa não foram repetidas na r12; a última suíte completa foi a da r9. Suíte completa no Windows, com PostgreSQL local, na r9: 3.318 testes. Os 41 erros são os mesmos da versão original (ambiente Windows). Houve 3 falhas:
  - o isolamento de rotas lia o arnês de homologação, que não fica na entrega (sem ele, 12 de 12);
  - um teste de notificações exige Linux e falha igual na versão original;
  - o ensaio de backup e restauração no PostgreSQL expôs a chave da memória descrita acima. Ela foi corrigida e o ensaio passa (8 de 8, 17 verificações). Os módulos afetados foram executados de novo.
- **Revisões adversariais:** quatro rodadas de ataque com verificação independente (ETAPA 09, r4, r5 e r8) e três revisões finais (da r9, da r10 e da r11). Os relatórios das revisões são sintéticos: agentes os montaram para enganar o decoder, e nenhum veio de cliente. Na revisão da r11, 19 dos 23 achados se confirmaram: 15 foram corrigidos na r12 e 4 estão nas limitações abaixo. A r12 mudou a decisão de 323 relatórios sintéticos da revisão: 318 são correções, 3 são custos aceitos e 2 são recusas novas do lado seguro; nenhuma aprovação errada nova. Nos 2.938 relatórios das revisões anteriores, a r12 mudou 2 decisões: uma devolução que era somada passou a ser recusada, e três sabores do mesmo preço sem custo unitário passaram a ser recusados (custo aceito).

## Limitações conhecidas

- **Compatibilidade.** O decoder reconhece os títulos que o léxico conhece. Não há compatibilidade universal com PDVs: um título fora do léxico, ambíguo ou sem confirmação é recusado, e o arquivo vigente fica. Na matriz de 1.100 casos, 111 títulos legítimos ainda são recusados (famílias em `fn_familias.txt`, no arquivo de desenvolvimento).
- **Palavras desconhecidas seguem o ETL.** "PDV", "ponto de venda", "matriz", "local", "unidade", "controle", "saída", "comanda", "DAV", "TEF", "cartão", "balcão", "O.S.", "NF eletrônica", "promoção", "comprobante", "folio" e "romaneio" não têm leitura. Num leiaute que o ETL já lê, vale a regra dele. Num leiaute adaptado, a coluna fica fora do mapa e passa pelas travas da validação.
- **Código e descrição do documento.** Num leiaute nativo, o ETL pode tomar "Código do romaneio" como código do produto, como na versão original. "Cód. Venda" também segue o ETL, por ser ambíguo. "Código da venda", "Código da nota", "Cód. transação" e "Cód. Lançamento" são tratados como documento. O código do tipo da operação ("Cód. Tipo", "Cód. Oper.", "Cód. Mov.", "Cód. Nat. Op.", "Cód. Histórico") não é documento: pode marcar uma devolução, então a coluna numérica sem papel recusa o relatório, mesmo quando só há vendas. Vale também abreviado, grudado ou com a situação ("CODTIPNF", "Cód. Mvto NF", "Cód. Sit. NF", "Nº Tipo Venda"), inclusive quando a coluna traz só números sequenciais (recusa segura). "Descrição do Documento", "Descrição Cupom" e "Descrição da Nota" ao lado de uma coluna que diz o produto ("Produto", "Produto NF", "Produto Vendido", "Produto/Serviço") são o documento: com uma devolução escrita nelas, o relatório é recusado. Sozinhas, são a descrição fiscal do produto e seguem o ETL. Ao lado de "Descrição NF", uma "Descrição" solta com "Devolução" ou "Cancelada" recusa o relatório.
- **Devolução que só o ETL veria.** Um CFOP de devolução (1202) sem texto de devolução não é lido: a linha é somada como venda (exige tabela de CFOP, fora do escopo). "Material", "Serviço" e "Insumo" ao lado da descrição do documento seguem o ETL, que soma a devolução escrita nessa descrição, como na versão original.
- **Total da nota repetido nos itens, leiaute nativo.** Quando o ETL já lê o leiaute (por exemplo "Fornecedor | Nº NF | Produto | Qtde | Total NF"), vale a regra original: o total é somado uma vez por item (2.242,20 em vez de 855,00 no caso de teste). É uma limitação da versão original. O decoder não muda esse cálculo, salvo pelo "Total Item" descrito abaixo. A exceção é do ETL desta versão: a nota identificada pela chave de acesso, ou por emitente + série + número, tem o valor contado uma vez.
- **Total repetido, leiaute adaptado.** Com só dois itens no grupo, sem quantidade × custo que prove a linha e com um título que não diz a nota ("Valor total", "Importe"), o valor repetido passa. É o limiar da regra, para não recusar dois itens de mesmo preço. Sem coluna de data ou de documento, várias notas de um item só do mesmo fornecedor não se distinguem de uma nota só. Notas intercaladas (relatório ordenado por produto), em que o valor repetido não aparece em sequência, também passam. No sentido contrário, há recusas seguras de compras legítimas, sem quantidade × custo que prove as linhas: três ou mais itens diferentes seguidos com o mesmo total de linha em "Valor total", mesmo com quantidades iguais (três sabores do mesmo preço); "Total NF" igual por item no mesmo fornecedor e dia; em "Total Produtos", duas sequências de produtos diferentes com o mesmo valor; e o número de controle que recomeça a cada dia, com totais iguais em dias diferentes. Enviar o custo unitário resolve.
- **"ID" e "Identificador"** são lidos como código do produto. São sinônimos de código na ontologia desde a versão original.
- **Lacunas do ETL que a validação não cobre.** A coluna opcional de documento ("Recibo", "Ticket") não passa pela varredura de cancelamento e devolução. Colunas de dinheiro com bloqueio de documento num leiaute nativo ("Valor do cupom", "Valor do documento") não são vetadas. Os casos adversariais 13 a 16, 35 e 49 expõem limitações financeiras da versão original, cujas regras foram preservadas.
- **"Produto/Marca"** é recusado: no título, é igual a uma coluna só de marcas.
- **Categorias que o ETL não conhece.** "Setor", "Classe", "Segmento", "Category" e os plurais ("Grupos", "Setores") tiram o leiaute do nativo. Uma linha que não fecha quantidade × unitário, como uma promoção, recusa o relatório (recusa segura). Como acontece com "Grupo" e "Seção" no ETL, o valor dessas colunas é o nome da categoria: "Devolução" ou "Cancelado" escrito nelas não é tratado como efeito, e a linha é somada como na versão original.
- **"Tipo de Produto" com efeito.** Brinde, bonificação, devolução ou cancelamento na coluna "Tipo de Produto" ou "Linha de Produto" recusam o relatório, como nas versões anteriores do decoder, inclusive o brinde a 0,00 (recusa segura).
- **Fechamentos de grupo.** O subtotal do grupo ("Total Frios") é reconhecido ao lado da categoria e do tipo do produto ("Categoria", "Tipo de Produto", "Linha de Produtos"). Fora disso, pode ser somado como item: títulos do tipo que o léxico não conhece ("Tipo Prod.", "Tipo Item", "Product Type", "Subcategoria", "Marca"), rótulos sem o nome do grupo na linha ("Tot.", "Subtotal (2 itens)", código na linha do subtotal) e o fechamento por grupo em relatórios de compras. É uma lacuna preexistente dos rótulos de fechamento. No sentido contrário, um produto chamado "<tipo> Total" sem código ("Lavagem Total") ao lado de "Tipo de Produto" recusa o relatório.
- **Finalizadora e erros de digitação.** "Finalizador(a)" e "Finalisador(a)" são a forma de pagamento. "Finalizado" e "Finalisado" (concluído) e outros erros de digitação ("Finalizdo", "Finalizadra") não são lidos: uma coluna numérica com esse título recusa o relatório.
- **Recusas seguras desta versão.** Num leiaute que o ETL já lê, uma coluna numérica de título desconhecido ("Subtotal", "Seq." que não é a numeração 1, 2, 3...) recusa o relatório. Nas compras, "Vlr. Compra" (ou outro valor que pode ser o custo da unidade ou o total) sem a coluna de custo unitário é recusado. Duas colunas que dizem com força a quantidade ou o produto, uma no mapa do ETL e outra fora dele, recusam o relatório. Num leiaute adaptado, "Valor Bruto" ao lado do valor líquido e do desconto continua recusado. Nas compras, "Custo Médio" em dinheiro ao lado do custo unitário recusa o relatório, e também um "Vlr. Compra" que não fecha com quantidade × unitário.
- **O título decide entre unitário e total.** Sem outra coluna que confira a conta, vale o título, como no léxico do ETL: "Vl. Venda" e "Valor de Venda" são o total da linha, e "Preço Item" é o preço da unidade. Um relatório que traga o contrário nessas colunas tem o faturamento calculado errado. Na versão original, "Vlr. Venda" com o preço da unidade ao lado de "Vlr. Custo" tem o mesmo efeito. Nas compras, "Total Item" é lido como o total dos produtos e, pela prioridade do ETL (o total dos produtos antes do total da nota), vira a base do valor comprado mesmo num leiaute que o ETL já lê pelo "Total". Se o desconto fica entre os dois, o valor comprado sai bruto: 2.425,20 em vez de 2.419,80 no caso de teste.
- **Título longo.** Um leiaute adaptado com título acima do teto da memória (120 caracteres na coluna lida, 200 no cabeçalho, já normalizados) é recusado com a orientação de encurtar os títulos.
- **Memória.** Trocar a versão da ontologia deixa sem uso os leiautes aprendidos na versão anterior. Eles são reaprendidos no envio seguinte. A origem do PDV fica guardada como hash sem sal, que é um pseudônimo, não uma anonimização.
- **Testes.** No Windows, 41 testes dão erro de ambiente, os mesmos da versão original. Os 6 módulos do job `security-postgresql` da CI e um teste de notificações exigem Linux. Eles não rodaram neste ambiente, nem na versão original.

## Reprodução

Os testes (`tests/`, `requirements-dev.txt` e `test_etl.py`) estão no projeto e rodam na CI do GitHub. O arnês de homologação, os achados das revisões e os registros das execuções estão fora da entrega, em `Downloads\Nexo-Faturamento-Inteligente-testes-dev.zip`.
