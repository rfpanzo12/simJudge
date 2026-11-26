"""Servidor local da demonstração, aberto no navegador.

Serve a página ``web/index.html`` e dois endpoints:

- ``GET /api/estado``: situação da base e do Ollama, modelos e perguntas de
  exemplo;
- ``POST /api/perguntar``: recebe ``{"pergunta": ..., "configuracao": ...}``
  e devolve os eventos do grafo em NDJSON (um JSON por linha), à medida que
  acontecem.

O servidor só escuta em 127.0.0.1.
"""

from __future__ import annotations

import json
import random
import threading
import traceback
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .config import CONFIGURACOES, WEB, Config
from .exemplos import ler_perguntas
from .llm import ClienteOllama, ErroLLM


class Aplicacao:
    """Estado da demonstração, compartilhado entre as requisições.

    O sistema (base, modelo e grafo) só é montado na primeira vez que é pedido,
    para a página abrir mesmo sem a base pronta.
    """
    def __init__(self, cfg: Config, llm=None):
        """Prepara a aplicação, sem montar o sistema ainda.

        Args:
            cfg: Configuração.
            llm: Cliente do modelo. None usa o Ollama; os testes passam um simulado.
        """
        self.cfg = cfg
        self._llm = llm
        self._sistema = None
        self._erro_sistema: str | None = None
        self._lock = threading.Lock()

    def sistema(self):
        """Devolve o sistema, montando-o na primeira chamada.

        Returns:
            O sistema, ou None se a base ainda não existir (a mensagem fica guardada
            para a página mostrar).
        """
        with self._lock:
            if self._sistema is None:
                from .grafo import criar_sistema
                try:
                    self._sistema = criar_sistema(self.cfg, llm=self._llm)
                    self._erro_sistema = None
                except FileNotFoundError as e:
                    self._erro_sistema = str(e)
                    return None
            return self._sistema

    def estado(self) -> dict:
        """Reúne a situação mostrada no topo da página.

        Returns:
            Dicionário com a base (pronta, total de óbitos, se é sintética, anos,
            UF, data), o Ollama (no ar e modelos que faltam), duas perguntas de
            teste sorteadas por nível, as configurações, os modelos e o valor de k.
        """
        sistema = self.sistema()
        base = {"pronta": sistema is not None, "erro": self._erro_sistema}
        if sistema is not None:
            b = sistema.banco
            base.update({"total_obitos": b.total_obitos, "sintetica": b.sintetica,
                         "anos": b.metadados.get("anos", ""), "uf": b.metadados.get("uf", "SC"),
                         "criada_em": b.metadados.get("criada_em", "")})
        cliente = self._llm if self._llm is not None else ClienteOllama(self.cfg.endereco)
        ollama = {"online": False, "faltando": [], "endereco": self.cfg.endereco}
        try:
            instalados = set(cliente.modelos_instalados())
            ollama["online"] = True
            necessarios = {self.cfg.gerador, self.cfg.juiz_mesmo, self.cfg.juiz_outro, self.cfg.embeddings}
            ollama["faltando"] = sorted(
                m for m in necessarios
                if m not in instalados and not (":" not in m and f"{m}:latest" in instalados)
            )
        except ErroLLM:
            pass
        exemplos = []
        try:
            perguntas = ler_perguntas(self.cfg.pasta_conjuntos / "perguntas_teste.csv")
            rng = random.Random()
            for nivel in (1, 2, 3, 4):
                grupo = [q for q in perguntas if q["nivel"] == nivel]
                exemplos += [{"nivel": nivel, "pergunta": q["pergunta"]} for q in rng.sample(grupo, min(2, len(grupo)))]
        except FileNotFoundError:
            pass
        return {
            "base": base, "ollama": ollama, "exemplos": exemplos,
            "configuracoes": [{"id": k, "descricao": v} for k, v in CONFIGURACOES.items()],
            "modelos": {"gerador": self.cfg.gerador, "juiz_mesmo": self.cfg.juiz_mesmo,
                        "juiz_outro": self.cfg.juiz_outro, "embeddings": self.cfg.embeddings},
            "k": self.cfg.k,
        }


def criar_manipulador(app: Aplicacao):
    """Cria a classe que atende as requisições HTTP da demonstração.

    Args:
        app: Aplicação compartilhada entre as requisições.

    Returns:
        Uma subclasse de ``BaseHTTPRequestHandler`` ligada à aplicação.
    """
    class Manipulador(BaseHTTPRequestHandler):
        """Atende as requisições da página da demonstração."""
        server_version = "SimJudge"

        def log_message(self, formato, *args):  # silencia o log padrão
            """Silencia o log padrão de cada requisição.

            Args:
                formato: Formato da mensagem (ignorado).
                *args: Valores da mensagem (ignorados).
            """
            pass

        def _json(self, dados, status=HTTPStatus.OK):
            """Envia uma resposta JSON.

            Args:
                dados: Conteúdo a enviar.
                status: Código HTTP da resposta.
            """
            corpo = json.dumps(dados, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(corpo)))
            self.end_headers()
            self.wfile.write(corpo)

        def do_GET(self):
            """Atende ``GET /`` (a página) e ``GET /api/estado``.

            Qualquer outro caminho recebe 404.
            """
            if self.path in ("/", "/index.html"):
                corpo = (WEB / "index.html").read_bytes()
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(corpo)))
                self.end_headers()
                self.wfile.write(corpo)
            elif self.path == "/api/estado":
                self._json(app.estado())
            else:
                self._json({"erro": "não encontrado"}, HTTPStatus.NOT_FOUND)

        def do_POST(self):
            """Atende ``POST /api/perguntar`` e transmite os eventos em NDJSON.

            Pedidos sem pergunta ou com configuração inválida recebem 400. Erros do
            Ollama ou inesperados viram um evento ``erro`` no fluxo, e uma conexão
            fechada pelo navegador é ignorada.
            """
            if self.path != "/api/perguntar":
                self._json({"erro": "não encontrado"}, HTTPStatus.NOT_FOUND)
                return
            tamanho = int(self.headers.get("Content-Length") or 0)
            try:
                pedido = json.loads(self.rfile.read(tamanho) or b"{}")
            except json.JSONDecodeError:
                self._json({"erro": "pedido inválido"}, HTTPStatus.BAD_REQUEST)
                return
            pergunta = (pedido.get("pergunta") or "").strip()
            configuracao = pedido.get("configuracao") or "C3a"
            if not pergunta or configuracao not in CONFIGURACOES:
                self._json({"erro": "informe a pergunta e uma configuração válida"}, HTTPStatus.BAD_REQUEST)
                return
            sistema = app.sistema()
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()

            def enviar(ev):
                """Envia um evento como uma linha de JSON e esvazia o buffer.

                Args:
                    ev: Evento a enviar.
                """
                self.wfile.write((json.dumps(ev, ensure_ascii=False) + "\n").encode("utf-8"))
                self.wfile.flush()

            if sistema is None:
                enviar({"tipo": "erro", "mensagem": app._erro_sistema or "Base indisponível."})
                return
            try:
                for ev in sistema.eventos(pergunta, configuracao):
                    enviar(ev)
            except ErroLLM as e:
                enviar({"tipo": "erro", "mensagem": str(e)})
            except (BrokenPipeError, ConnectionResetError):
                pass
            except Exception as e:  # noqa: BLE001
                traceback.print_exc()
                try:
                    enviar({"tipo": "erro", "mensagem": f"Erro inesperado: {e}"})
                except Exception:
                    pass

    return Manipulador


def iniciar(cfg: Config, abrir_navegador: bool = True, llm=None, log=print) -> ThreadingHTTPServer:
    """Cria o servidor da demonstração e, se pedido, abre o navegador.

    Tenta a porta configurada e as nove seguintes, até achar uma livre. O
    servidor é devolvido sem estar rodando; quem chama decide quando chamar
    ``serve_forever``.

    Args:
        cfg: Configuração, com a porta preferida.
        abrir_navegador: Se abre a página no navegador depois de 1 s.
        llm: Cliente do modelo. None usa o Ollama.
        log: Função para as mensagens.

    Returns:
        O servidor HTTP.

    Raises:
        OSError: Se nenhuma das dez portas estiver livre.
    """
    app = Aplicacao(cfg, llm)
    porta = cfg.porta
    for tentativa in range(10):
        try:
            servidor = ThreadingHTTPServer(("127.0.0.1", porta + tentativa), criar_manipulador(app))
            break
        except OSError:
            continue
    else:
        raise OSError(f"Nenhuma porta livre entre {porta} e {porta + 9}.")
    endereco = f"http://127.0.0.1:{servidor.server_address[1]}/"
    log(f"Demonstração aberta em {endereco}")
    log("Deixe esta janela aberta enquanto usa. Para encerrar, feche-a ou aperte Ctrl+C.")
    if abrir_navegador:
        threading.Timer(1.0, lambda: webbrowser.open(endereco)).start()
    return servidor
