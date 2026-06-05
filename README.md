# minha-receita (MCP)

MCP server para dados públicos de **CNPJ da Receita Federal** via API pública do
projeto [Minha Receita](https://codeberg.org/cuducos/minha-receita) (open source,
MIT, de cuducos) — instância hospedada em [minhareceita.org](https://minhareceita.org).
**Sem autenticação, sem scraping, sem cookie** — só HTTP GET + JSON.

## Tools

| Tool | O quê |
|---|---|
| `consultar_cnpj` | Dossiê cadastral completo (razão social, situação, endereço com IBGE, CNAE, capital, Simples/MEI, **QSA**) em Markdown |
| `buscar_empresas` | Busca paginada por UF, município (IBGE), CNAE, natureza jurídica e **sócio (CPF mascarado/CNPJ)** |
| `relacoes_societarias` | Grafo: sócios de uma empresa / empresas de uma pessoa (hash) |
| `conexao_societaria` | Grafo: caminho societário entre duas entidades (máx. 16 saltos) |
| `info_minha_receita` | Data dos dados, filtros, códigos úteis e limitações |

## Uso judicial típico

- Qualificação de parte PJ e endereço para citação (com código IBGE do município)
- Situação cadastral (baixada/inapta) como indício em execução
- QSA para IDPJ/desconsideração — `data_entrada_sociedade` afere se o sócio
  integrava a sociedade à época do fato
- Grupo econômico de fato — sócios em comum e conexões societárias via grafo

## Instalação

```bash
claude mcp add minha-receita -s user -- uvx --from ~/Documents/plugins/minha-receita minha-receita-mcp
```

## Privacidade / limitações

- CPF de sócio vem **mascarado pela fonte** (`***NNNNNN**`); e-mails removidos
- No grafo, pessoa física = hash MD5(CPF+nome) — estável, não-reversível, distingue homônimos
- Sem busca por razão social (texto livre); município só por código IBGE/SIAFI
- Dados refletem o último lote **mensal** da RF (`/updated` informa o mês)
- Instância pública mantida por doações ([Apoia.se](https://apoia.se/minhareceita)), sem SLA
