"""Grafo de estados (LangGraph) que liga o Data Agent ao Judge.

O grafo tem cinco nós: ``recuperar`` (escolhe os exemplos), ``gerar`` (Data
Agent), ``verificar`` (camada 1), ``revisar`` (camada 2 ou revisão própria)
e ``entregar``. Uma rejeição em qualquer camada devolve a consulta ao
gerador com o motivo, até `Config.k` vezes, ou seja, no máximo k + 1
consultas por pergunta. Esgotadas as tentativas, a última consulta é
entregue com confiança baixa.
"""

from __future__ import annotations

import operator
import time
from dataclasses import dataclass
from typing import Annotated, Iterator, TypedDict

from langgraph.graph import END, START, StateGraph

from . import camada1 as c1
from .agentes import (
    ESQUEMA_VEREDITO, DataAgent, Juiz, interpretar_veredito, mensagem_retorno,
    pedido_revisao_propria,
)
from .banco import Banco
from .config import Config, garantir_conjuntos
from .exemplos import Recuperador, ler_perguntas
from .llm import CacheLLM, ClienteOllama


class Estado(TypedDict, total=False):
    """Estado que circula entre os nós do grafo.

    Os campos marcados com ``operator.add`` acumulam: cada nó devolve só a
    parte nova, e o LangGraph soma ao que já existe.

    Attributes:
        pergunta: Pergunta em português.
        configuracao: C1, C2, C3a ou C3b.
        exemplos: Exemplos escolhidos para o prompt.
        mensagens: Conversa com o gerador.
        sql: Última consulta gerada.
        camada1: Resultado da camada 1 para a última consulta (dicionário).
        tentativas: Registro de cada consulta: número, SQL, camada 1, veredito
            e se foi aceita.
        eventos: Eventos para a demonstração (exemplos, geração, camada 1,
            camada 2, final).
        chamadas: Número de chamadas ao modelo.
        segundos_llm: Tempo somado das chamadas ao modelo.
        final: Resposta entregue (veja `Sistema._entregar`).
    """
    pergunta: str
    configuracao: str
    exemplos: list
    mensagens: list
    sql: str
    camada1: dict
    tentativas: Annotated[list, operator.add]
    eventos: Annotated[list, operator.add]
    chamadas: Annotated[int, operator.add]
    segundos_llm: Annotated[float, operator.add]
    final: dict


def _bloco(sql: str) -> str:
    """Coloca uma consulta num bloco de código SQL.

    Args:
        sql: Consulta.

    Returns:
        O texto em formato de bloco Markdown, como o gerador escreveria.
    """
    return f"```sql\n{sql.strip()}\n```"


@dataclass
class Sistema:
    """Sistema completo: base, modelo, recuperador de exemplos, agentes e grafo.

    Use `criar_sistema` para montar um a partir da configuração.

    Attributes:
        cfg: Configuração.
        banco: Base do SIM.
        llm: Cliente com ``conversar`` (o Ollama ou um simulado nos testes).
        recuperador: Recuperador de exemplos.
        esquema: Esquema da base para os prompts.
        dicionario: Dicionário de convenções.
        data_agent: Agente gerador, criado em ``__post_init__``.
        juizes: Judge da C3a e da C3b, por configuração.
        grafo: Grafo compilado do LangGraph.
    """
    cfg: Config
    banco: Banco
    llm: object
    recuperador: Recuperador
    esquema: str
    dicionario: str

    def __post_init__(self):
        """Cria o Data Agent, os dois Judges e compila o grafo."""
        self.data_agent = DataAgent(self.llm, self.cfg.gerador, self.esquema, self.dicionario)
        self.juizes = {
            cfg: Juiz(self.llm, self.cfg.modelo_juiz(cfg), self.esquema, self.dicionario, self.cfg.linhas_para_juiz)
            for cfg in ("C3a", "C3b")
        }
        self.grafo = self._montar()

    # ------------------------------------------------------------------ nós
    def _recuperar(self, estado: Estado) -> dict:
        """Nó ``recuperar``: escolhe os exemplos e monta a conversa inicial.

        Também zera os acumuladores de tentativas, chamadas e tempo.

        Args:
            estado: Estado com a pergunta.

        Returns:
            Atualização com exemplos, mensagens e o evento ``exemplos``.
        """
        exemplos = self.recuperador.buscar(estado["pergunta"], self.cfg.n_exemplos)
        mensagens = self.data_agent.mensagens_iniciais(estado["pergunta"], exemplos)
        evento = {
            "tipo": "exemplos", "modo": self.recuperador.modo,
            "exemplos": [{"pergunta": e["pergunta"], "similaridade": e.get("similaridade")} for e in exemplos],
        }
        return {"exemplos": exemplos, "mensagens": mensagens, "eventos": [evento],
                "tentativas": [], "chamadas": 0, "segundos_llm": 0.0}

    def _gerar(self, estado: Estado) -> dict:
        """Nó ``gerar``: pede uma consulta ao Data Agent.

        Args:
            estado: Estado com a conversa atual.

        Returns:
            Atualização com a consulta, uma chamada a mais, o tempo da chamada e o
            evento ``geracao``.
        """
        numero = len(estado.get("tentativas", [])) + 1
        sql, resposta = self.data_agent.gerar(estado["mensagens"])
        evento = {"tipo": "geracao", "tentativa": numero, "sql": sql,
                  "segundos": round(resposta.segundos, 2), "cache": resposta.do_cache,
                  "modelo": self.data_agent.modelo}
        return {"sql": sql, "chamadas": 1, "segundos_llm": resposta.segundos, "eventos": [evento]}

    def _verificar(self, estado: Estado) -> dict:
        """Nó ``verificar``: roda a camada 1 sobre a consulta.

        Na C1 a camada 1 só executa a consulta e a tentativa é registrada sem
        decisão. Nas outras configurações, uma reprovação registra a tentativa como
        rejeitada e, se ainda houver tentativas, acrescenta à conversa a consulta e
        o motivo.

        Args:
            estado: Estado com a consulta e a configuração.

        Returns:
            Atualização com o resultado da camada 1, o evento ``camada1`` e, quando
            for o caso, a tentativa e as novas mensagens.
        """
        configuracao = estado["configuracao"]
        numero = len(estado.get("tentativas", [])) + 1
        sql = estado.get("sql", "")
        res = c1.verificar(sql, self.banco, self.cfg.tempo_limite_sql, completo=configuracao != "C1")
        dados = res.como_dict()
        evento = {"tipo": "camada1", "tentativa": numero, "completa": configuracao != "C1", **dados}
        atualizacao: dict = {"camada1": dados, "eventos": [evento]}
        if configuracao == "C1":
            atualizacao["tentativas"] = [{"numero": numero, "sql": sql, "camada1": dados, "veredito": None, "aceita": None}]
        elif not res.ok:
            atualizacao["tentativas"] = [{"numero": numero, "sql": sql, "camada1": dados, "veredito": None, "aceita": False}]
            if numero <= self.cfg.k:
                retorno = {"tipo_erro": res.tipo_erro, "justificativa": res.mensagem}
                atualizacao["mensagens"] = estado["mensagens"] + [
                    {"role": "assistant", "content": _bloco(sql)},
                    {"role": "user", "content": mensagem_retorno(sql, retorno)},
                ]
        return atualizacao

    def _revisar(self, estado: Estado) -> dict:
        """Nó ``revisar``: pede o veredito sobre uma consulta que passou na camada 1.

        Na C2 quem revisa é o próprio gerador, na mesma conversa. Na C3a e na C3b
        é o Judge correspondente, sem a conversa do gerador. Uma rejeição, com
        tentativas sobrando, acrescenta à conversa o pedido de correção.

        Args:
            estado: Estado com a pergunta, a consulta e o resultado da camada 1.

        Returns:
            Atualização com a tentativa (e o veredito), uma chamada a mais, o tempo
            da chamada, o evento ``camada2`` e, quando for o caso, as novas
            mensagens.
        """
        configuracao = estado["configuracao"]
        numero = len(estado.get("tentativas", [])) + 1
        sql, dados = estado["sql"], estado["camada1"]
        if configuracao == "C2":
            pedido = pedido_revisao_propria(sql, dados["colunas"], dados["linhas"], dados["total_linhas"], self.cfg.linhas_para_juiz)
            conversa = estado["mensagens"] + [
                {"role": "assistant", "content": _bloco(sql)},
                {"role": "user", "content": pedido},
            ]
            resposta = self.llm.conversar(self.cfg.gerador, conversa, formato=ESQUEMA_VEREDITO)
            veredito = interpretar_veredito(resposta.texto)
            modelo = self.cfg.gerador
            conversa_retry = conversa + [{"role": "assistant", "content": resposta.texto}]
        else:
            juiz = self.juizes[configuracao]
            veredito, resposta = juiz.julgar(estado["pergunta"], sql, dados["colunas"], dados["linhas"], dados["total_linhas"])
            modelo = juiz.modelo
            conversa_retry = estado["mensagens"] + [{"role": "assistant", "content": _bloco(sql)}]
        aceita = veredito["decisao"] == "aprovar"
        evento = {"tipo": "camada2", "tentativa": numero, "revisor": "próprio gerador" if configuracao == "C2" else "Judge",
                  "modelo": modelo, "segundos": round(resposta.segundos, 2), "cache": resposta.do_cache, **veredito}
        atualizacao = {
            "tentativas": [{"numero": numero, "sql": sql, "camada1": dados, "veredito": veredito, "aceita": aceita}],
            "eventos": [evento], "chamadas": 1, "segundos_llm": resposta.segundos,
        }
        if not aceita and numero <= self.cfg.k:
            atualizacao["mensagens"] = conversa_retry + [{"role": "user", "content": mensagem_retorno(sql, veredito)}]
        return atualizacao

    def _entregar(self, estado: Estado) -> dict:
        """Nó ``entregar``: monta a resposta final a partir da última tentativa.

        A confiança é ``sem_verificacao`` na C1, ``confiavel`` quando a última
        consulta foi aceita e ``baixa`` quando as tentativas acabaram sem aceite.

        Args:
            estado: Estado com as tentativas.

        Returns:
            Atualização com ``final`` (SQL, confiança, número de tentativas,
            resultado, erro, chamadas e tempo de modelo) e o evento ``final``.
        """
        ultima = estado["tentativas"][-1]
        configuracao = estado["configuracao"]
        if configuracao == "C1":
            confianca = "sem_verificacao"
        else:
            confianca = "confiavel" if ultima["aceita"] else "baixa"
        dados = ultima["camada1"]
        final = {
            "sql": ultima["sql"], "confianca": confianca, "tentativas": len(estado["tentativas"]),
            "colunas": dados.get("colunas", []), "linhas": dados.get("linhas", []),
            "total_linhas": dados.get("total_linhas", 0),
            "erro": None if dados.get("ok") else dados.get("mensagem"),
            "chamadas": estado.get("chamadas", 0), "segundos_llm": round(estado.get("segundos_llm", 0.0), 2),
        }
        return {"final": final, "eventos": [{"tipo": "final", **final}]}

    # --------------------------------------------------------------- rotas
    def _depois_verificar(self, estado: Estado) -> str:
        """Rota depois da camada 1.

        Args:
            estado: Estado atual.

        Returns:
            ``"entregar"`` na C1, ``"revisar"`` se a consulta passou, ``"gerar"`` se
            ainda há tentativas e ``"entregar"`` se não há.
        """
        if estado["configuracao"] == "C1":
            return "entregar"
        if estado["camada1"]["ok"]:
            return "revisar"
        return "gerar" if len(estado["tentativas"]) <= self.cfg.k else "entregar"

    def _depois_revisar(self, estado: Estado) -> str:
        """Rota depois da camada 2.

        Args:
            estado: Estado atual.

        Returns:
            ``"entregar"`` se a consulta foi aceita ou se as tentativas acabaram, e
            ``"gerar"`` caso contrário.
        """
        if estado["tentativas"][-1]["aceita"]:
            return "entregar"
        return "gerar" if len(estado["tentativas"]) <= self.cfg.k else "entregar"

    def _montar(self):
        """Monta e compila o grafo de estados.

        Returns:
            O grafo compilado do LangGraph.
        """
        g = StateGraph(Estado)
        g.add_node("recuperar", self._recuperar)
        g.add_node("gerar", self._gerar)
        g.add_node("verificar", self._verificar)
        g.add_node("revisar", self._revisar)
        g.add_node("entregar", self._entregar)
        g.add_edge(START, "recuperar")
        g.add_edge("recuperar", "gerar")
        g.add_edge("gerar", "verificar")
        g.add_conditional_edges("verificar", self._depois_verificar, ["revisar", "gerar", "entregar"])
        g.add_conditional_edges("revisar", self._depois_revisar, ["gerar", "entregar"])
        g.add_edge("entregar", END)
        return g.compile()

    # ------------------------------------------------------------- uso
    def _estado_inicial(self, pergunta: str, configuracao: str) -> Estado:
        """Cria o estado inicial de uma pergunta.

        Args:
            pergunta: Pergunta em português.
            configuracao: C1, C2, C3a ou C3b.

        Returns:
            O estado com a pergunta e a configuração.

        Raises:
            ValueError: Se a configuração não existir.
        """
        if configuracao not in ("C1", "C2", "C3a", "C3b"):
            raise ValueError(f"Configuração desconhecida: {configuracao}")
        return {"pergunta": pergunta, "configuracao": configuracao}

    def perguntar(self, pergunta: str, configuracao: str = "C3a") -> dict:
        """Responde a uma pergunta, rodando o grafo inteiro.

        Args:
            pergunta: Pergunta em português.
            configuracao: C1, C2, C3a ou C3b.

        Returns:
            O estado final, com ``final``, ``tentativas``, ``eventos`` e o tempo
            total em ``segundos_total``.

        Raises:
            ValueError: Se a configuração não existir.
        """
        inicio = time.perf_counter()
        estado = self.grafo.invoke(self._estado_inicial(pergunta, configuracao), {"recursion_limit": 50})
        estado["segundos_total"] = time.perf_counter() - inicio
        return estado

    def eventos(self, pergunta: str, configuracao: str = "C3a") -> Iterator[dict]:
        """Responde a uma pergunta, devolvendo os eventos à medida que acontecem.

        Usado pela demonstração para mostrar cada etapa na tela.

        Args:
            pergunta: Pergunta em português.
            configuracao: C1, C2, C3a ou C3b.

        Yields:
            Os eventos de cada nó, na ordem em que foram gerados.

        Raises:
            ValueError: Se a configuração não existir.
        """
        for atualizacao in self.grafo.stream(self._estado_inicial(pergunta, configuracao), {"recursion_limit": 50}, stream_mode="updates"):
            for no, dados in atualizacao.items():
                for ev in (dados or {}).get("eventos", []):
                    yield ev


def criar_sistema(cfg: Config, llm=None, usar_cache: bool = True) -> Sistema:
    """Monta o sistema a partir da configuração.

    Copia os conjuntos para a pasta editável (se faltarem), abre a base, cria o
    cliente do Ollama com cache (se nenhum cliente for passado), lê o
    dicionário e as perguntas de desenvolvimento e prepara o recuperador.

    Args:
        cfg: Configuração.
        llm: Cliente do modelo. None cria um `ClienteOllama`; os testes passam
            um modelo simulado.
        usar_cache: Se o cliente criado guarda as respostas em
            ``dados/cache_llm.sqlite``.

    Returns:
        O sistema pronto para responder.

    Raises:
        FileNotFoundError: Se a base ainda não foi preparada.
    """
    garantir_conjuntos(cfg)
    banco = Banco(cfg.caminho_banco)
    if llm is None:
        cache = CacheLLM(cfg.pasta_dados / "cache_llm.sqlite") if usar_cache else None
        llm = ClienteOllama(cfg.endereco, cfg.contexto, cfg.tempo_limite_llm, cfg.manter_carregado, cache)
    dicionario = (cfg.pasta_conjuntos / "dicionario.md").read_text(encoding="utf-8")
    exemplos = ler_perguntas(cfg.pasta_conjuntos / "perguntas_dev.csv")
    cliente_embed = llm if hasattr(llm, "embeddings") else None
    recuperador = Recuperador(exemplos, cliente_embed, cfg.embeddings, cfg.pasta_dados / "cache_embeddings.json")
    return Sistema(cfg, banco, llm, recuperador, banco.esquema_texto(), dicionario)
