"""
MCP Server: Minha Receita

Consulta dados públicos de CNPJ da Receita Federal via API PÚBLICA do projeto
Minha Receita (open source, MIT, de cuducos — codeberg.org/cuducos/minha-receita):

    GET https://minhareceita.org/<CNPJ>          (consulta cadastral completa)
    GET https://minhareceita.org/?uf=GO&...      (busca paginada por filtros)
    GET https://minhareceita.org/updated         (mês de extração dos dados pela RF)
    GET https://grafo.minhareceita.org/relacoes/<id>      (grafo: relações societárias)
    GET https://grafo.minhareceita.org/conexao/<id1>/<id2> (grafo: caminho entre entidades)

Sem autenticação. Dados mensais da RF (Portal de Dados Abertos), consolidados
num JSON único por CNPJ: razão social, nome fantasia, natureza jurídica,
situação cadastral, endereço completo (com código IBGE), CNAE principal e
secundários, capital social, porte, Simples/MEI/regime tributário e QSA
(quadro de sócios e administradores, com qualificação e data de entrada).

PRIVACIDADE (da fonte): CPF de sócio vem MASCARADO (***NNNNNN** — 3 primeiros
e 2 últimos dígitos ocultos); e-mails removidos. No grafo, pessoa física é
identificada por hash MD5(CPF+nome) — estável, mas não reversível.

FILTROS DA BUSCA PAGINADA (validados empiricamente em 05/06/2026):
    ✓ uf                 (sigla; aceita lista separada por vírgula)
    ✓ municipio          (código IBGE ou SIAFI — número, não nome)
    ✓ cnae               (casa CNAE principal OU secundário)
    ✓ cnae_fiscal        (só CNAE principal)
    ✓ natureza_juridica  (código numérico)
    ✓ cnpf               (CNPJ ou CPF MASCARADO de sócio no QSA — aceita '*')
    ✓ limit (máx 1024) + cursor (paginação por cursor opaco)

NÃO SUPORTADO pelo servidor: busca por razão social/nome fantasia (texto),
município por nome, situação cadastral como filtro.

Tools:
- consultar_cnpj        : dossiê cadastral completo de um CNPJ (Markdown)
- buscar_empresas       : busca paginada por filtros estruturados (XML + cursor)
- relacoes_societarias  : grafo — sócios de uma empresa / vínculos de uma pessoa
- conexao_societaria    : grafo — caminho societário entre duas entidades
- info_minha_receita    : data dos dados, filtros suportados e limitações
"""

from mcp.server.fastmcp import FastMCP
import requests
import re
import time

mcp = FastMCP("minha-receita")

API_BASE = "https://minhareceita.org"
GRAFO_BASE = "https://grafo.minhareceita.org"

DEFAULT_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                  "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Accept": "application/json",
    "Accept-Language": "pt-BR,pt;q=0.9,en;q=0.8",
}

# Cap do servidor para `limit` na busca paginada (db/pagination.go: maxLimit).
MAX_LIMIT = 1024

IDENTIFICADOR_SOCIO = {1: "Pessoa Jurídica", 2: "Pessoa Física", 3: "Estrangeiro"}


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def _digits(s: str) -> str:
    """Mantém só dígitos (remove máscara de CNPJ)."""
    return re.sub(r"\D", "", s or "")


def _fmt_cnpj(c: str) -> str:
    """14 dígitos → 00.000.000/0000-00."""
    c = _digits(c)
    if len(c) != 14:
        return c
    return f"{c[:2]}.{c[2:5]}.{c[5:8]}/{c[8:12]}-{c[12:]}"


def _fmt_capital(v) -> str:
    """Capital social numérico → R$ 1.234.567,89 (separadores pt-BR)."""
    if v is None:
        return "—"
    try:
        s = f"{float(v):,.2f}".replace(",", "@").replace(".", ",").replace("@", ".")
        return f"R$ {s}"
    except (TypeError, ValueError):
        return str(v)


def _fmt_data(d) -> str:
    """YYYY-MM-DD → DD/MM/AAAA."""
    if not d:
        return "—"
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})$", str(d))
    return f"{m.group(3)}/{m.group(2)}/{m.group(1)}" if m else str(d)


def _escape_xml(s) -> str:
    if s is None:
        return ""
    return (
        str(s)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def _request(url: str, params: dict = None) -> requests.Response:
    """GET com retry + backoff. Devolve a Response (caller decide 404 etc.)."""
    last_exc = None
    for attempt in range(3):
        try:
            r = requests.get(url, params=params, headers=DEFAULT_HEADERS,
                             timeout=(15, 120))
            if r.status_code >= 500:
                raise RuntimeError(f"HTTP {r.status_code} do servidor")
            return r
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            if attempt < 2:
                time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"Falha ao consultar a API Minha Receita: {last_exc}")


def _sim_nao(v) -> str:
    if v is None:
        return "não informado"
    return "sim" if v else "não"


def _resumo_empresa_xml(e: dict, detalhado: bool = False) -> str:
    """Resumo compacto de uma empresa para a listagem da busca paginada."""
    lines = [
        "  <empresa>",
        f"    <cnpj>{_escape_xml(_fmt_cnpj(e.get('cnpj')))}</cnpj>",
        f"    <razao_social>{_escape_xml(e.get('razao_social'))}</razao_social>",
    ]
    if e.get("nome_fantasia"):
        lines.append(f"    <nome_fantasia>{_escape_xml(e.get('nome_fantasia'))}</nome_fantasia>")
    lines += [
        f"    <situacao>{_escape_xml(e.get('descricao_situacao_cadastral'))}"
        f" desde {_escape_xml(_fmt_data(e.get('data_situacao_cadastral')))}</situacao>",
        f"    <municipio_uf>{_escape_xml(e.get('municipio'))}/{_escape_xml(e.get('uf'))}</municipio_uf>",
        f"    <cnae_fiscal codigo=\"{_escape_xml(e.get('cnae_fiscal'))}\">"
        f"{_escape_xml(e.get('cnae_fiscal_descricao'))}</cnae_fiscal>",
        f"    <porte>{_escape_xml(e.get('porte'))}</porte>",
        f"    <inicio_atividade>{_escape_xml(_fmt_data(e.get('data_inicio_atividade')))}</inicio_atividade>",
    ]
    if detalhado:
        lines.append(f"    <natureza_juridica>{_escape_xml(e.get('natureza_juridica'))}</natureza_juridica>")
        lines.append(f"    <capital_social>{_escape_xml(_fmt_capital(e.get('capital_social')))}</capital_social>")
        end = ", ".join(filter(None, [
            e.get("logradouro"), e.get("numero"), e.get("complemento"),
            e.get("bairro"), f"CEP {e.get('cep')}" if e.get("cep") else "",
        ]))
        lines.append(f"    <endereco>{_escape_xml(end)}</endereco>")
        for s in e.get("qsa") or []:
            lines.append(
                f"    <socio cpf_cnpj=\"{_escape_xml(s.get('cnpj_cpf_do_socio'))}\""
                f" qualificacao=\"{_escape_xml(s.get('qualificacao_socio'))}\">"
                f"{_escape_xml(s.get('nome_socio'))}</socio>"
            )
    lines.append("  </empresa>")
    return "\n".join(lines)


# --------------------------------------------------------------------------- #
# Tools
# --------------------------------------------------------------------------- #
@mcp.tool()
def consultar_cnpj(
    cnpj: str,
    incluir_qsa: bool = True,
    incluir_cnaes_secundarios: bool = True,
) -> str:
    """
    Dossiê cadastral COMPLETO de um CNPJ — dados públicos da Receita Federal
    via minhareceita.org (sem auth). Pronto para colar em relatório/Obsidian.

    Devolve: razão social, nome fantasia, natureza jurídica, situação cadastral
    (com data e alerta se não-ativa), endereço completo (com código IBGE do
    município — útil para citação/competência), CNAE principal e secundários,
    capital social, porte, Simples/MEI/regime tributário e QSA (sócios e
    administradores com qualificação, data de entrada e faixa etária).

    USO JUDICIAL TÍPICO: qualificação de parte PJ, endereço para citação,
    situação cadastral como indício em execução (baixada/inapta), QSA para
    IDPJ/desconsideração (conferir se o sócio integrava a sociedade à época
    do fato pela data_entrada_sociedade).

    PRIVACIDADE (da fonte): CPF de sócio vem mascarado (***NNNNNN**).

    Args:
        cnpj: CNPJ com ou sem máscara (14 dígitos).
        incluir_qsa: inclui o quadro societário (default True).
        incluir_cnaes_secundarios: inclui CNAEs secundários (default True).

    Returns:
        Markdown com o dossiê, ou mensagem de erro/não encontrado.
    """
    c = _digits(cnpj)
    if len(c) != 14:
        return f"**Erro:** CNPJ inválido ({cnpj!r}) — esperados 14 dígitos."
    try:
        r = _request(f"{API_BASE}/{c}")
    except Exception as exc:  # noqa: BLE001
        return f"**Erro ao consultar:** {exc}"
    if r.status_code == 404:
        return (f"_CNPJ {_fmt_cnpj(c)} não encontrado na base "
                f"(dados da RF via minhareceita.org)._")
    if r.status_code != 200:
        return f"**Erro:** HTTP {r.status_code} ao consultar {_fmt_cnpj(c)}."
    e = r.json()

    md = [f"# {e.get('razao_social', '(sem razão social)')}", ""]
    situacao = (e.get("descricao_situacao_cadastral") or "").upper()
    if situacao and situacao != "ATIVA":
        md.append(f"> ⚠️ **Situação cadastral: {situacao}** "
                  f"desde {_fmt_data(e.get('data_situacao_cadastral'))}"
                  + (f" — motivo: {e.get('descricao_motivo_situacao_cadastral')}"
                     if e.get("descricao_motivo_situacao_cadastral") else ""))
        md.append("")

    md += [
        "## Identificação",
        f"- **CNPJ:** {_fmt_cnpj(e.get('cnpj'))}"
        + (" (matriz)" if e.get("identificador_matriz_filial") == 1
           else " (filial)" if e.get("identificador_matriz_filial") == 2 else ""),
        f"- **Nome fantasia:** {e.get('nome_fantasia') or '—'}",
        f"- **Natureza jurídica:** {e.get('natureza_juridica') or '—'} "
        f"(código {e.get('codigo_natureza_juridica') or '—'})",
        f"- **Porte:** {e.get('porte') or '—'}",
        f"- **Capital social:** {_fmt_capital(e.get('capital_social'))}",
        f"- **Início de atividade:** {_fmt_data(e.get('data_inicio_atividade'))}",
        "",
        "## Situação cadastral",
        f"- **Situação:** {e.get('descricao_situacao_cadastral') or '—'} "
        f"(desde {_fmt_data(e.get('data_situacao_cadastral'))})",
    ]
    motivo = e.get("descricao_motivo_situacao_cadastral")
    if motivo and motivo.strip().upper() != "SEM MOTIVO":
        md.append(f"- **Motivo:** {motivo}")
    if e.get("situacao_especial"):
        md.append(f"- **Situação especial:** {e.get('situacao_especial')} "
                  f"({_fmt_data(e.get('data_situacao_especial'))})")
    md += [
        "",
        "## Endereço",
        f"- {', '.join(filter(None, [e.get('descricao_tipo_de_logradouro'), e.get('logradouro')]))}"
        f", nº {e.get('numero') or 'S/N'}"
        + (f", {e.get('complemento')}" if e.get("complemento") else ""),
        f"- **Bairro:** {e.get('bairro') or '—'} — **CEP:** {e.get('cep') or '—'}",
        f"- **Município:** {e.get('municipio') or '—'}/{e.get('uf') or '—'} "
        f"(IBGE {e.get('codigo_municipio_ibge') or '—'})",
    ]
    tels = ", ".join(filter(None, [
        f"({e.get('ddd_telefone_1')[:2]}) {e.get('ddd_telefone_1')[2:]}"
        if e.get("ddd_telefone_1") else "",
        f"({e.get('ddd_telefone_2')[:2]}) {e.get('ddd_telefone_2')[2:]}"
        if e.get("ddd_telefone_2") else "",
    ]))
    if tels:
        md.append(f"- **Telefone(s):** {tels}")
    md += [
        "",
        "## Atividade econômica",
        f"- **CNAE principal:** {e.get('cnae_fiscal') or '—'} — "
        f"{e.get('cnae_fiscal_descricao') or '—'}",
    ]
    sec = e.get("cnaes_secundarios") or []
    if incluir_cnaes_secundarios and sec and any(s.get("codigo") for s in sec):
        md.append("- **CNAEs secundários:**")
        for s in sec:
            if s.get("codigo"):
                md.append(f"  - {s.get('codigo')} — {s.get('descricao')}")
    md += [
        "",
        "## Regime tributário",
        f"- **Simples Nacional:** {_sim_nao(e.get('opcao_pelo_simples'))}"
        + (f" (desde {_fmt_data(e.get('data_opcao_pelo_simples'))})"
           if e.get("data_opcao_pelo_simples") else ""),
        f"- **MEI:** {_sim_nao(e.get('opcao_pelo_mei'))}"
        + (f" (desde {_fmt_data(e.get('data_opcao_pelo_mei'))})"
           if e.get("data_opcao_pelo_mei") else ""),
    ]
    regimes = e.get("regime_tributario") or []
    if regimes:
        for rt in regimes:
            md.append(f"- **Regime ({rt.get('ano')}):** {rt.get('forma_de_tributacao')}")

    qsa = e.get("qsa") or []
    if incluir_qsa and qsa:
        md += [
            "",
            f"## Quadro societário (QSA) — {len(qsa)} sócio(s)",
            "",
            "| Sócio | CPF/CNPJ | Tipo | Qualificação | Entrada | Faixa etária |",
            "|---|---|---|---|---|---|",
        ]
        for s in qsa:
            tipo = IDENTIFICADOR_SOCIO.get(s.get("identificador_de_socio"), "—")
            md.append(
                f"| {s.get('nome_socio') or '—'} "
                f"| `{s.get('cnpj_cpf_do_socio') or '—'}` "
                f"| {tipo} "
                f"| {s.get('qualificacao_socio') or '—'} "
                f"| {_fmt_data(s.get('data_entrada_sociedade'))} "
                f"| {s.get('faixa_etaria') or '—'} |"
            )
            rep = (s.get("nome_representante_legal") or "").strip()
            if rep:
                md.append(f"| ↳ rep. legal: {rep} | `{s.get('cpf_representante_legal')}` "
                          f"| — | {s.get('qualificacao_representante_legal') or '—'} | — | — |")
    md += [
        "",
        "---",
        f"_Fonte: Receita Federal (dados abertos) via minhareceita.org — "
        f"consulta em https://minhareceita.org/{c} — CPF de sócio mascarado pela fonte._",
    ]
    return "\n".join(md)


@mcp.tool()
def buscar_empresas(
    uf: str = "",
    municipio: str = "",
    cnae: str = "",
    cnae_fiscal: str = "",
    natureza_juridica: str = "",
    cnpf_socio: str = "",
    limit: int = 20,
    cursor: str = "",
    detalhado: bool = False,
) -> str:
    """
    Busca PAGINADA de empresas na base de CNPJ da RF (minhareceita.org).
    Filtros estruturados combináveis (E lógico entre filtros; vírgula = OU
    dentro do mesmo filtro).

    FILTROS (todos opcionais, mas informe ao menos um):
        uf                : sigla (ex. "GO"; aceita "GO,DF").
        municipio         : código IBGE ou SIAFI (NÚMERO — ex. 5300108 =
                            Brasília). Não aceita nome de município.
        cnae              : código CNAE — casa principal OU secundário.
        cnae_fiscal       : código CNAE — só o principal.
        natureza_juridica : código numérico (ex. 2062 = LTDA, 2135 = empresário
                            individual, 3999 = associação privada).
        cnpf_socio        : CNPJ ou CPF MASCARADO (***NNNNNN**) de sócio no QSA.
                            ATENÇÃO 1: o CPF mascarado oculta 5 dígitos — há
                            colisão de homônimos de máscara; confirme pelo NOME
                            do sócio no QSA dos resultados (use detalhado=True).
                            ATENÇÃO 2: é a busca mais PESADA do servidor — use
                            limit pequeno (≤10) ou ela estoura o timeout de 90s
                            (HTTP 408). Para mapear TODAS as empresas de um
                            sócio, PREFIRA relacoes_societarias (grafo): é
                            rápido e sem colisão (hash distingue homônimos).

    LIMITAÇÕES do servidor: sem busca por razão social/nome (texto livre);
    sem filtro por situação cadastral (filtre client-side se precisar).

    Args:
        limit: resultados por página (1 a 1024; default 20).
        cursor: cursor opaco devolvido na página anterior (paginação).
        detalhado: inclui natureza jurídica, capital, endereço e QSA de cada
                   resultado (XML maior).

    Returns:
        XML <resultado> com <empresa> resumidas e <cursor_proxima_pagina>
        (use-o para a próxima página; null = fim).
    """
    if not any([uf, municipio, cnae, cnae_fiscal, natureza_juridica, cnpf_socio]):
        return ("<erro>Informe ao menos um filtro (uf, municipio, cnae, "
                "cnae_fiscal, natureza_juridica ou cnpf_socio).</erro>")
    params = {"limit": max(1, min(MAX_LIMIT, limit))}
    if uf:
        params["uf"] = uf.strip().upper()
    if municipio:
        params["municipio"] = str(municipio).strip()
    if cnae:
        params["cnae"] = _digits(str(cnae)) or str(cnae).strip()
    if cnae_fiscal:
        params["cnae_fiscal"] = _digits(str(cnae_fiscal)) or str(cnae_fiscal).strip()
    if natureza_juridica:
        params["natureza_juridica"] = str(natureza_juridica).strip()
    if cnpf_socio:
        # CPF mascarado contém '*' — preserva; CNPJ limpa máscara de pontuação.
        v = cnpf_socio.strip()
        params["cnpf"] = v if "*" in v else _digits(v)
    if cursor:
        params["cursor"] = cursor.strip()

    if cnpf_socio and params["limit"] > 10:
        params["limit"] = 10  # busca por sócio é pesada; >10 estoura o timeout do servidor
    try:
        r = _request(f"{API_BASE}/", params=params)
    except Exception as exc:  # noqa: BLE001
        return f"<erro>{_escape_xml(str(exc))}</erro>"
    if r.status_code == 408:
        return ("<erro>Timeout do servidor (HTTP 408) — esta combinação de filtros é "
                "pesada. Reduza o limit (ex. 5) ou, para mapear as empresas de um "
                "sócio, use relacoes_societarias (grafo, mais rápido).</erro>")
    if r.status_code != 200:
        return f"<erro>HTTP {r.status_code}: {_escape_xml(r.text[:300])}</erro>"
    data = r.json()
    empresas = data.get("data") or []
    prox = data.get("cursor")

    head = [
        "<resultado>",
        f"  <retornados>{len(empresas)}</retornados>",
        f"  <cursor_proxima_pagina>{_escape_xml(prox) if prox else 'null'}</cursor_proxima_pagina>",
    ]
    body = [_resumo_empresa_xml(e, detalhado) for e in empresas]
    if not empresas:
        body = ["  <aviso>Nenhuma empresa encontrada para os filtros informados.</aviso>"]
    return "\n".join(head + body + ["</resultado>"])


@mcp.tool()
def relacoes_societarias(identificador: str) -> str:
    """
    GRAFO societário (experimental, grafo.minhareceita.org): lista as RELAÇÕES
    de uma entidade.

    - Se `identificador` é um CNPJ (14 dígitos): devolve os sócios da empresa,
      cada um com seu `id` (hash) — use esse id para pivotar.
    - Se é o `id` (hash de 32 hex) de uma PESSOA: devolve as empresas de que
      ela participa — é assim que se mapeiam TODAS as empresas de um sócio
      sem ambiguidade de homônimos.

    USO JUDICIAL TÍPICO: mapear grupo econômico de fato, sócios em comum,
    teia societária para IDPJ. A pessoa física é um hash MD5(CPF+nome) —
    estável e não-reversível (preserva privacidade), mas distingue homônimos.

    Args:
        identificador: CNPJ (com ou sem máscara) OU hash de pessoa (32 hex).

    Returns:
        Markdown com a lista de relações (e os ids para pivotar).
    """
    ident = identificador.strip()
    if re.fullmatch(r"[\d./-]+", ident):
        ident = _digits(ident)
        if len(ident) != 14:
            return f"**Erro:** CNPJ inválido ({identificador!r})."
    elif not re.fullmatch(r"[0-9a-fA-F]{32}", ident):
        return ("**Erro:** identificador deve ser um CNPJ (14 dígitos) ou um "
                "hash de pessoa (32 caracteres hex) devolvido por consulta anterior.")
    try:
        r = _request(f"{GRAFO_BASE}/relacoes/{ident}")
    except Exception as exc:  # noqa: BLE001
        return f"**Erro ao consultar o grafo:** {exc}"
    try:
        rels = r.json()
    except ValueError:
        return f"**Erro:** HTTP {r.status_code}: {r.text[:300]}"
    if isinstance(rels, dict):  # mensagem de erro/uso/não-encontrado da API
        return f"_{rels.get('message', rels)}_"
    if not rels:
        return f"_Nenhuma relação encontrada para {identificador}._"

    md = [f"# Relações societárias — {identificador}", "",
          f"Total: **{len(rels)}** relação(ões). "
          f"Fonte: grafo.minhareceita.org (experimental).", "",
          "| Empresa (CNPJ) | Razão social | Pessoa/Sócio | CPF/CNPJ | id (pivot) |",
          "|---|---|---|---|---|"]
    for rel in rels:
        md.append(
            f"| {_fmt_cnpj(rel.get('cnpj'))} "
            f"| {rel.get('razao_social') or '—'} "
            f"| {rel.get('nome') or '—'} "
            f"| `{rel.get('cpf') or rel.get('partner_cnpj') or '—'}` "
            f"| `{rel.get('id') or '—'}` |"
        )
    md += ["", "_Para mapear as demais empresas de um sócio, chame novamente "
           "com o `id` (hash) dele._"]
    return "\n".join(md)


@mcp.tool()
def conexao_societaria(identificador_1: str, identificador_2: str) -> str:
    """
    GRAFO societário (experimental): encontra o CAMINHO societário mais curto
    entre DUAS entidades (empresa↔empresa, empresa↔pessoa, pessoa↔pessoa),
    em até 16 saltos.

    USO JUDICIAL TÍPICO: demonstrar vínculo indireto entre duas empresas
    (sócios em comum, cadeias de participação) — indício de grupo econômico
    ou confusão patrimonial para fins de IDPJ.

    Args:
        identificador_1: CNPJ (14 dígitos) ou hash de pessoa (32 hex).
        identificador_2: idem.

    Returns:
        Markdown com o caminho encontrado, ou aviso de que não há conexão.
    """
    def _norm_id(s: str) -> str:
        s = s.strip()
        if re.fullmatch(r"[\d./-]+", s):
            return _digits(s)
        return s

    id1, id2 = _norm_id(identificador_1), _norm_id(identificador_2)
    try:
        r = _request(f"{GRAFO_BASE}/conexao/{id1}/{id2}")
    except Exception as exc:  # noqa: BLE001
        return f"**Erro ao consultar o grafo:** {exc}"
    try:
        data = r.json()
    except ValueError:
        data = None
    # A API devolve 404 + message quando NÃO há conexão — não é erro.
    if isinstance(data, dict) and data.get("message"):
        return f"_{data['message']}_"
    if r.status_code != 200 or data is None:
        return f"**Erro:** HTTP {r.status_code}: {r.text[:300]}"

    md = [f"# Conexão societária — {identificador_1} ⇄ {identificador_2}", ""]
    passos = data if isinstance(data, list) else [data]
    md.append(f"Caminho encontrado com **{len(passos)}** elo(s):")
    md.append("")
    for n, p in enumerate(passos, 1):
        if isinstance(p, dict):
            empresa = p.get("razao_social") or _fmt_cnpj(p.get("cnpj") or "")
            pessoa = p.get("nome") or ""
            desc = " — ".join(filter(None, [empresa, pessoa]))
            md.append(f"{n}. {desc}  \n   "
                      f"`cnpj={p.get('cnpj') or '—'}` · `id={p.get('id') or '—'}`")
        else:
            md.append(f"{n}. {p}")
    md += ["", "_Fonte: grafo.minhareceita.org (experimental, máx. 16 saltos)._"]
    return "\n".join(md)


@mcp.tool()
def info_minha_receita() -> str:
    """
    Informações da base: MÊS de extração dos dados pela Receita Federal
    (atualização mensal), filtros suportados na busca paginada, códigos úteis
    e limitações conhecidas.
    """
    atualizado = "indisponível"
    try:
        r = _request(f"{API_BASE}/updated")
        if r.status_code == 200:
            atualizado = r.json().get("message", "indisponível")
    except Exception:  # noqa: BLE001
        pass
    lines = [
        "<info_minha_receita>",
        f"  <dados_extraidos_pela_rf_em>{_escape_xml(atualizado)}</dados_extraidos_pela_rf_em>",
        "  <fonte>https://minhareceita.org (API pública, sem auth; open source MIT "
        "de cuducos — codeberg.org/cuducos/minha-receita; instância mantida por doações, sem SLA)</fonte>",
        "  <filtros_busca_paginada>",
        '    <filtro nome="uf">sigla; vírgula = OU (ex. GO,DF)</filtro>',
        '    <filtro nome="municipio">código IBGE ou SIAFI (número, não nome)</filtro>',
        '    <filtro nome="cnae">CNAE principal OU secundário</filtro>',
        '    <filtro nome="cnae_fiscal">só CNAE principal</filtro>',
        '    <filtro nome="natureza_juridica">código (2062=LTDA, 2135=empresário individual, '
        "2046=S.A. fechada, 3999=associação privada)</filtro>",
        '    <filtro nome="cnpf_socio">CNPJ ou CPF mascarado (***NNNNNN**) de sócio no QSA</filtro>',
        '    <filtro nome="limit">1 a 1024</filtro>',
        '    <filtro nome="cursor">paginação (cursor opaco da página anterior)</filtro>',
        "  </filtros_busca_paginada>",
        "  <grafo>",
        "    <endpoint>/relacoes/&lt;id&gt; — sócios de empresa OU empresas de pessoa (hash)</endpoint>",
        "    <endpoint>/conexao/&lt;id1&gt;/&lt;id2&gt; — caminho societário (máx 16 saltos)</endpoint>",
        "    <nota>pessoa física = hash MD5(CPF+nome): estável, não-reversível, distingue homônimos</nota>",
        "  </grafo>",
        "  <limitacoes>",
        "    <item>Sem busca por razão social / nome fantasia (texto livre).</item>",
        "    <item>Sem filtro por situação cadastral no servidor.</item>",
        "    <item>município só por código IBGE/SIAFI, não por nome.</item>",
        "    <item>CPF de sócio mascarado pela fonte (***NNNNNN**) — máscara pode "
        "colidir entre homônimos; confirme pelo nome no QSA.</item>",
        "    <item>Dados refletem o último lote MENSAL da RF (não é tempo real).</item>",
        "  </limitacoes>",
        "</info_minha_receita>",
    ]
    return "\n".join(lines)


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
