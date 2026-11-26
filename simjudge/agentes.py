"""Data Agent, Judge (camada 2) e revisão própria da configuração C2.

O Data Agent escreve a consulta a partir do esquema, do dicionário de
convenções e de exemplos parecidos. O Judge recebe a pergunta, a consulta e
as primeiras linhas do resultado, sem a conversa do gerador e sem a consulta
de referência, e devolve um veredito em JSON. Na C2, o próprio gerador faz a
revisão na mesma conversa, com as mesmas instruções e o mesmo formato de
veredito.

Attributes:
    SISTEMA_GERADOR: Mensagem de sistema do Data Agent.
    RE_BLOCO: Expressão que acha um bloco de código na resposta do modelo.
    RE_INICIO: Expressão que acha o início de uma consulta em texto livre.
    TIPOS_ERRO_SEMANTICO: Tipos de erro aceitos no veredito.
    ESQUEMA_VEREDITO: Esquema JSON do veredito, usado como saída estruturada
        no Ollama. A justificativa vem antes da decisão.
    LISTA_VERIFICACAO: As sete verificações, cláusula por cláusula.
    INSTRUCOES_VEREDITO: Regras para aprovar ou rejeitar.
    SISTEMA_JUIZ: Mensagem de sistema do Judge.
"""

from __future__ import annotations

import json
import re

from .llm import RespostaLLM

# --------------------------------------------------------------------------
# Data Agent
# --------------------------------------------------------------------------

SISTEMA_GERADOR = """Você é o Data Agent de um sistema que responde perguntas sobre óbitos do \
Sistema de Informações sobre Mortalidade (SIM): residentes em Santa Catarina, de 2018 a 2022.

Sua tarefa é escrever UMA consulta SQL que responda à pergunta.
- Use somente SELECT (pode usar WITH), no dialeto do DuckDB.
- Use apenas as tabelas e colunas do esquema.
- Siga as convenções do dicionário; elas decidem os casos ambíguos.
- Devolva apenas as colunas necessárias para responder.
- Responda somente com a consulta, dentro de um bloco ```sql ... ```, sem explicações."""


def montar_pedido(pergunta: str, esquema: str, dicionario: str, exemplos: list[dict]) -> str:
    """Monta a mensagem do usuário para o Data Agent.

    Args:
        pergunta: Pergunta em português.
        esquema: Esquema da base, de `Banco.esquema_texto`.
        dicionario: Texto do dicionário de convenções.
        exemplos: Exemplos escolhidos, cada um com ``pergunta`` e ``sql``.

    Returns:
        O pedido com esquema, dicionário, exemplos resolvidos e a pergunta.
    """
    partes = ["## Esquema da base", esquema, "", "## Dicionário de convenções", dicionario.strip(), ""]
    if exemplos:
        partes.append("## Exemplos resolvidos")
        for ex in exemplos:
            partes += [f"Pergunta: {ex['pergunta']}", "```sql", ex["sql"].strip(), "```", ""]
    partes += ["## Pergunta", pergunta.strip()]
    return "\n".join(partes)


RE_BLOCO = re.compile(r"```(?:sql|SQL|duckdb)?\s*(.*?)```", re.S)
RE_INICIO = re.compile(r"\b(WITH|SELECT|FROM)\b", re.I)


def extrair_sql(texto: str) -> str:
    """Tira a SQL da resposta do modelo.

    Usa o primeiro bloco de código. Sem bloco, pega o texto a partir da primeira
    palavra WITH, SELECT ou FROM. O ponto e vírgula final é removido.

    Args:
        texto: Resposta do modelo.

    Returns:
        A consulta, ou texto vazio se não houver resposta.
    """
    if not texto:
        return ""
    blocos = [b.strip() for b in RE_BLOCO.findall(texto) if b.strip()]
    sql = blocos[0] if blocos else texto.strip()
    if not blocos:
        m = RE_INICIO.search(sql)
        if m:
            sql = sql[m.start():]
    sql = sql.strip().rstrip(";").strip()
    return sql


class DataAgent:
    """Agente que escreve a consulta SQL.

    Attributes:
        llm: Cliente com o método ``conversar`` (normalmente `ClienteOllama`).
        modelo: Modelo usado na geração.
        esquema: Esquema da base para o prompt.
        dicionario: Dicionário de convenções.
    """
    def __init__(self, llm, modelo: str, esquema: str, dicionario: str):
        """Prepara o agente.

        Args:
            llm: Cliente do modelo.
            modelo: Nome do modelo gerador.
            esquema: Esquema da base.
            dicionario: Dicionário de convenções.
        """
        self.llm, self.modelo, self.esquema, self.dicionario = llm, modelo, esquema, dicionario

    def mensagens_iniciais(self, pergunta: str, exemplos: list[dict]) -> list[dict]:
        """Monta a conversa inicial com o gerador.

        Args:
            pergunta: Pergunta em português.
            exemplos: Exemplos escolhidos pelo `Recuperador`.

        Returns:
            Mensagens de sistema e de usuário no formato do Ollama.
        """
        return [
            {"role": "system", "content": SISTEMA_GERADOR},
            {"role": "user", "content": montar_pedido(pergunta, self.esquema, self.dicionario, exemplos)},
        ]

    def gerar(self, mensagens: list[dict]) -> tuple[str, RespostaLLM]:
        """Pede uma consulta ao modelo.

        Args:
            mensagens: Conversa até aqui. Nas novas tentativas, inclui a consulta
                rejeitada e o motivo.

        Returns:
            Tupla (sql, resposta): a consulta extraída e a resposta bruta do modelo.
        """
        resposta = self.llm.conversar(self.modelo, mensagens)
        return extrair_sql(resposta.texto), resposta


def mensagem_retorno(sql: str, retorno: dict) -> str:
    """Monta a mensagem enviada ao gerador quando a consulta é rejeitada.

    Args:
        sql: Consulta rejeitada.
        retorno: Motivo da rejeição, vindo da camada 1 ou do veredito, com
            ``tipo_erro`` e, quando houver, ``clausula``, ``justificativa`` e
            ``sugestao``.

    Returns:
        O texto pedindo uma nova consulta corrigida.
    """
    linhas = ["A consulta anterior foi rejeitada na verificação.", "", "Consulta rejeitada:", "```sql", sql.strip() or "(vazia)", "```", ""]
    linhas.append(f"Tipo de erro: {retorno.get('tipo_erro') or 'não informado'}")
    if retorno.get("clausula"):
        linhas.append(f"Cláusula: {retorno['clausula']}")
    if retorno.get("justificativa"):
        linhas.append(f"Motivo: {retorno['justificativa']}")
    if retorno.get("sugestao"):
        linhas.append(f"Sugestão: {retorno['sugestao']}")
    linhas += ["", "Escreva uma nova consulta corrigida, somente dentro de um bloco ```sql ... ```."]
    return "\n".join(linhas)


# --------------------------------------------------------------------------
# Veredito (Judge e revisão própria usam o mesmo formato)
# --------------------------------------------------------------------------

TIPOS_ERRO_SEMANTICO = [
    "nenhum", "tabela_juncao", "filtro_tempo", "filtro_lugar", "filtro_causa",
    "filtro_idade_sexo_outros", "agregacao_calculo", "agrupamento_ordenacao", "outro",
]

ESQUEMA_VEREDITO = {
    "type": "object",
    "properties": {
        "justificativa": {"type": "string"},
        "decisao": {"type": "string", "enum": ["aprovar", "rejeitar"]},
        "tipo_erro": {"type": "string", "enum": TIPOS_ERRO_SEMANTICO},
        "clausula": {"type": "string"},
        "sugestao": {"type": "string"},
    },
    "required": ["justificativa", "decisao", "tipo_erro", "clausula", "sugestao"],
}

LISTA_VERIFICACAO = """Confira a consulta cláusula por cláusula:
1. Tabelas e junções: as tabelas certas, com as chaves certas (municípios pelo código; causas_mencionadas por id_obito).
2. Tempo: anos e meses pedidos, com os extremos incluídos.
3. Lugar: município de residência ou de ocorrência, conforme o dicionário; UF quando o nome do município for usado.
4. Causa: causa básica ou menção em qualquer linha; faixa de códigos da CID-10 exatamente como no dicionário.
5. Idade, sexo e outros filtros: faixas etárias e valores de texto como no dicionário.
6. Agregação e cálculo: contagem, contagem distinta, proporção em porcentagem, variação, razão, média e arredondamento.
7. Agrupamento, ordenação e limite: agrupar pelo que a pergunta pede; ordenar e limitar quando ela pedir "os N maiores"."""

INSTRUCOES_VEREDITO = """Aprove se a consulta responder corretamente à pergunta, mesmo que esteja escrita \
de um jeito diferente do que você escreveria. Rejeite apenas quando houver um erro concreto que mude o resultado. \
Colunas a mais ou nomes de colunas diferentes não são erro. Escreva primeiro a justificativa e só depois a decisão. \
Ao rejeitar, diga qual cláusula está errada e sugira a correção. Ao aprovar, use tipo_erro "nenhum" e deixe \
cláusula e sugestão vazias. Responda somente com o JSON pedido."""

SISTEMA_JUIZ = f"""Você é o Judge de um sistema que responde perguntas sobre óbitos do SIM \
(residentes em Santa Catarina, 2018 a 2022). Outro agente escreveu uma consulta SQL para responder a uma \
pergunta. Sua tarefa não é reescrever a consulta, e sim verificar se ela responde corretamente à pergunta, \
seguindo o dicionário de convenções.

{LISTA_VERIFICACAO}

{INSTRUCOES_VEREDITO}"""


def formatar_resultado(colunas: list[str], linhas: list, total: int, max_linhas: int) -> str:
    """Formata as primeiras linhas de um resultado como texto.

    Args:
        colunas: Nomes das colunas.
        linhas: Linhas do resultado.
        total: Total de linhas da execução.
        max_linhas: Quantas linhas mostrar.

    Returns:
        Cabeçalho, linhas separadas por ``|`` e uma linha com o total. Sem
        colunas, devolve ``"(sem resultado)"``.
    """
    if not colunas:
        return "(sem resultado)"
    mostrar = linhas[:max_linhas]
    cab = " | ".join(colunas)
    corpo = "\n".join(" | ".join("NULL" if v is None else str(v) for v in l) for l in mostrar)
    extra = f"\n... ({total} linhas no total)" if total > len(mostrar) else f"\n({total} linha{'s' if total != 1 else ''})"
    return f"{cab}\n{corpo}{extra}"


def interpretar_veredito(texto: str) -> dict:
    """Lê o JSON do veredito.

    Campos que faltam ganham valores padrão, e qualquer decisão que comece com
    "rejeit" conta como rejeição. Se o JSON vier ilegível, a consulta é aprovada
    e o veredito é marcado como inválido, para não descartar uma resposta por
    falha de formato.

    Args:
        texto: Resposta do Judge ou do gerador na revisão própria.

    Returns:
        Dicionário com ``justificativa``, ``decisao`` (``aprovar`` ou
        ``rejeitar``), ``tipo_erro``, ``clausula``, ``sugestao`` e ``invalido``.
    """
    bruto = (texto or "").strip()
    m = re.search(r"\{.*\}", bruto, re.S)
    try:
        dados = json.loads(m.group(0) if m else bruto)
    except (json.JSONDecodeError, AttributeError):
        return {"justificativa": "Veredito ilegível; a consulta foi aceita sem revisão semântica.",
                "decisao": "aprovar", "tipo_erro": "nenhum", "clausula": "", "sugestao": "", "invalido": True}
    decisao = str(dados.get("decisao", "aprovar")).strip().lower()
    return {
        "justificativa": str(dados.get("justificativa", "")).strip(),
        "decisao": "rejeitar" if decisao.startswith("rejeit") else "aprovar",
        "tipo_erro": str(dados.get("tipo_erro", "nenhum")).strip() or "nenhum",
        "clausula": str(dados.get("clausula", "")).strip(),
        "sugestao": str(dados.get("sugestao", "")).strip(),
        "invalido": False,
    }


class Juiz:
    """Camada 2 do Judge: um LLM separado, sem acesso à conversa do gerador.

    Attributes:
        llm: Cliente do modelo.
        modelo: Modelo do Judge (o mesmo do gerador na C3a, outro na C3b).
        esquema: Esquema da base.
        dicionario: Dicionário de convenções, usado como critério de correção.
        linhas_resultado: Quantas linhas do resultado o Judge vê.
    """

    def __init__(self, llm, modelo: str, esquema: str, dicionario: str, linhas_resultado: int = 10):
        """Prepara o Judge.

        Args:
            llm: Cliente do modelo.
            modelo: Nome do modelo do Judge.
            esquema: Esquema da base.
            dicionario: Dicionário de convenções.
            linhas_resultado: Quantas linhas do resultado entram no pedido.
        """
        self.llm, self.modelo = llm, modelo
        self.esquema, self.dicionario = esquema, dicionario
        self.linhas_resultado = linhas_resultado

    def julgar(self, pergunta: str, sql: str, colunas: list[str], linhas: list, total: int) -> tuple[dict, RespostaLLM]:
        """Pede o veredito sobre uma consulta.

        O pedido leva a pergunta, a consulta, as primeiras linhas do resultado, o
        esquema e o dicionário. A consulta de referência nunca é enviada.

        Args:
            pergunta: Pergunta em português.
            sql: Consulta a verificar.
            colunas: Colunas do resultado.
            linhas: Linhas do resultado.
            total: Total de linhas da execução.

        Returns:
            Tupla (veredito, resposta): o veredito interpretado e a resposta bruta.
        """
        pedido = "\n".join([
            "## Pergunta", pergunta.strip(), "",
            "## Consulta a verificar", "```sql", sql.strip(), "```", "",
            "## Resultado da execução (primeiras linhas)", formatar_resultado(colunas, linhas, total, self.linhas_resultado), "",
            "## Esquema da base", self.esquema, "",
            "## Dicionário de convenções", self.dicionario.strip(),
        ])
        mensagens = [{"role": "system", "content": SISTEMA_JUIZ}, {"role": "user", "content": pedido}]
        resposta = self.llm.conversar(self.modelo, mensagens, formato=ESQUEMA_VEREDITO)
        return interpretar_veredito(resposta.texto), resposta


def pedido_revisao_propria(sql: str, colunas: list[str], linhas: list, total: int, max_linhas: int) -> str:
    """Monta o pedido de revisão da configuração C2.

    O próprio gerador revisa a consulta, na mesma conversa, com o resultado da
    execução, a mesma lista de verificação e as mesmas regras dadas ao Judge.

    Args:
        sql: Consulta a revisar (já está na conversa; mantida por simetria com o
            Judge).
        colunas: Colunas do resultado.
        linhas: Linhas do resultado.
        total: Total de linhas da execução.
        max_linhas: Quantas linhas mostrar.

    Returns:
        O texto do pedido de revisão.
    """
    return "\n".join([
        "Antes da entrega, revise a sua consulta. Ela foi executada e devolveu:",
        formatar_resultado(colunas, linhas, total, max_linhas), "",
        LISTA_VERIFICACAO, "",
        INSTRUCOES_VEREDITO,
    ])
