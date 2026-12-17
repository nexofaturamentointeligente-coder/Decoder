"""Adaptive Decoder: reconhecimento léxico-semântico dos títulos e memória de leiautes de relatórios de vendas e
compras. Entrega ao ETL (etl_decoder) só o plano posicional {campo: coluna}; não gera template, não altera o arquivo e
não confere valores (isso é da validação comercial do ETL, etl_validacao_comercial).

O reconhecimento (motor.py, lexico.py) roda no processo isolado da Baia de
Segurança e não importa Flask, banco nem configuração; a memória (memoria.py) roda no processo web.
"""
