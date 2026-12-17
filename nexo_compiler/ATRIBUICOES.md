# Atribuições das bases léxicas do NEXO Universal Compiler

O arquivo `conhecimento/lexico_bases.json` contém um pequeno subconjunto de lemas extraídos das obras abaixo (só os
synsets fixados na curadoria de `conhecimento/ontologia.json`, com exclusões por synset). Ele é gerado por
`preparar_bases.py`, que confere o SHA-256 de cada arquivo de origem. As obras originais não são redistribuídas
neste projeto. Nenhuma base é consultada na rede durante a operação do compilador.

## OpenWordnet-PT (own-pt), versão 2026.04.07
- Origem: https://github.com/own-pt/openWordnet-PT (release v1.1.0, `own-pt-2026.04.07.tar.xz`)
- SHA-256: `e3ce20e76d1467fb3a430e6ca41521e041231d26639e30ffeba886caa2dfc5f1`
- Licença: Creative Commons Attribution 4.0 International (CC BY 4.0) — https://creativecommons.org/licenses/by/4.0/
- Citação (a do `citation.bib` da obra): Rademaker, A.; de Paiva, V.; Real, L.; Freitas, C.; Oliveira, H. G.;
  Simões, A.; Chalub, F. (2012). OpenWordnet-PT: An Open Brazilian Wordnet for Reasoning. Proceedings of COLING
  2012: The 2nd Workshop on Cognitive Aspects of the Lexicon (CogALex II).
- Alterações: seleção de lemas de synsets específicos, normalização (minúsculas, sem acento) e exclusão de
  sentidos não comerciais.

## OpenWordnet-EN (own-en), versão 2026.04.07
- Origem: https://github.com/own-pt/openWordnet-PT (release v1.1.0, `own-en-2026.04.07.tar.xz`)
- SHA-256: `cd87c2e76270bd1947d6d5c8e8eaf3259c052b1975fb86bc45b8b9a5834707e4`
- Licença declarada no arquivo: CC BY 4.0 — https://creativecommons.org/licenses/by/4.0/
- Derivada da Princeton WordNet 3.0. Aviso da obra original: "WordNet 3.0 Copyright 2006 by Princeton University.
  All rights reserved." Licença da WordNet: https://wordnet.princeton.edu/license-and-commercial-use
- Citação: a mesma do OpenWordnet-PT; Fellbaum, C. (ed.) (1998). WordNet: An Electronic Lexical Database. MIT Press.
- Alterações: as mesmas do OpenWordnet-PT. Os identificadores de synset são alinhados aos do OpenWordnet-PT.

## Onto.PT, versão 0.6
- Origem: https://ontopt.dei.uc.pt/ (`OntoPTv0.6_n3.zip`, notação N3)
- SHA-256: `f89e7486b883c1a95166bb24874b18a581efc1c0187e88619659f4ff6b61f5a3`
- Licença: Creative Commons Attribution 3.0 Unported (CC BY 3.0) — http://creativecommons.org/licenses/by/3.0/ —
  disponibilizado pela Universidade de Coimbra.
- Citação: Hugo Gonçalo Oliveira & Paulo Gomes. Integrating lexical-semantic knowledge to build a public lexical
  ontology for Portuguese. In Natural Language Processing and Information Systems, Proceedings of 17th NLDB, LNCS,
  Groningen, The Netherlands, June 2012. Springer.
- Alterações: seleção de lemas de nove synsets, com exclusões. Os synsets e o conceito de cada um: 21507-n (produto:
  artigo, mercadoria), 22291-n (compra: aquisição), 22621-n e 22842-n (total: importância, quantia, cifra, monta;
  sem "quantidade", "numerário", "verba", "dotação"), 25036-n e 26071-n (fornecedor: abastecedor, provedor),
  25193-n (desconto: abatimento), 26610-n (devolução: reembolso) e 28966-n (cancelamento: cancelação).

## Peso de cada base na leitura dos títulos
- Forma que já está na semente curada da ontologia: nível `EXATO` (as bases só acrescentam a fonte).
- Forma que só as bases trazem e que está num synset do OpenWordnet-PT/EN: nível `SINONIMO` (forte).
- Forma que só o Onto.PT traz: nível `RELACAO`, que é **fraco**. O Onto.PT é induzido automaticamente de relações
  entre palavras e mistura sentidos ("quantia", "cifra", "importância" junto de "quantidade"); por isso uma coluna
  lida só por ele nunca é aprovada só pelo título: em quantidade ou dinheiro, o decoder a propõe e a validação
  comercial do ETL exige a corroboração do papel (`etl_validacao_comercial._conferir_evidencia_do_papel`); sem ela,
  o relatório inteiro é recusado com a explicação.
- Lemas de várias palavras ("amount of money", "artigo de comércio") entram em `lexico_bases.json`, chave
  `expressoes`, e são lidos inteiros no título (`lexico._juntar_expressoes`), com o mesmo nível da base de origem.
- Forma fraca (`RELACAO`) não gera hipótese: não vira abreviação gerada, correção ortográfica nem pedaço de palavra
  grudada ("Quantida" não vira "quantia"; continua lida como quantidade).
- Expressão das bases que contém uma palavra de bloqueio de outro conceito não entra ("objecto posto a venda"
  apagaria o "venda" que bloqueia o título nas compras).
- "Montante" e "soma" já eram sementes e continuam `EXATO` (as bases só acrescentam a fonte); "importância",
  "quantia", "cifra" e "monta" são `RELACAO`.
- Ablação (teste `tests/test_nexo_compiler.py::F08LexicoTests`): sem `lexico_bases.json` o léxico perde,
  entre outras, as formas "importancia", "quantia", "cifra" e a expressão "amount of money".

## Lacunas registradas
O sentido comercial de "devolução" vem do Onto.PT (synset 26610-n, curado) e das sementes; o OpenWordNet-PT só tem
"devolução" como transferência de poder. "Código" (de produto) e "designação" (descrição do artigo) não estão nas
bases abertas com esse sentido e vêm das sementes curadas da ontologia (detalhes em `lexico_bases.json`, chave `lacunas`).
