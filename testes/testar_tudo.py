"""Testes de ponta a ponta com LLM simulado.

Rode depois de criar a base sintética::

    python -m simjudge preparar --sintetico
    python testes/testar_tudo.py

Os testes cobrem a comparação de resultados e a estatística, as checagens
da camada 1, o grafo nas quatro configurações, o cliente do Ollama contra um
servidor falso, o servidor da demonstração e uma avaliação completa. O
programa termina com código 0 quando tudo passa.

Attributes:
    RAIZ: Pasta do projeto.
    FALHAS: Mensagens dos testes que falharam.
"""

from __future__ import annotations

import json
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ))
sys.path.insert(0, str(RAIZ / "testes"))

from simjudge import camada1  # noqa: E402
from simjudge.avaliacao import (ARQUIVO_REVISAO, acuracia_prevista, aplicar_revisao, avaliar,  # noqa: E402
                                carregar_registros, diferencas_estruturais, escrever_relatorio, holm,
                                ic_diferenca_pareada, mcnemar_exato, resultados_iguais, wilson)
from simjudge.dados import _regioes_da_pasta  # noqa: E402
from simjudge.banco import Banco  # noqa: E402
from simjudge.config import carregar, garantir_conjuntos  # noqa: E402
from simjudge.exemplos import ler_perguntas  # noqa: E402
from simjudge.grafo import criar_sistema  # noqa: E402
from simjudge.llm import CacheLLM, ClienteOllama, ErroLLM  # noqa: E402
from simulado import LLMSimulado  # noqa: E402

FALHAS = []


def confere(cond, msg):
    """Registra o resultado de uma verificação.

    Args:
        cond: Condição que deve ser verdadeira.
        msg: Descrição da verificação.
    """
    print(("  ok   " if cond else "  FALHA ") + msg)
    if not cond:
        FALHAS.append(msg)


def teste_comparacao():
    """Testa a comparação de resultados e as funções estatísticas.

    Cobre a ordem das colunas e das linhas, colunas a mais, a tolerância de
    arredondamento, o McNemar exato, a correção de Holm e a fórmula da acurácia
    prevista com os exemplos do artigo.
    """
    print("\n[comparação de resultados e estatística]")
    confere(resultados_iguais([(1, "a")], ["x", "y"], [("a", 1)]), "ignora ordem das colunas")
    confere(resultados_iguais([("Joinville",)], ["nome", "n"], [("Joinville", 4000)]), "aceita coluna a mais (tolerante)")
    confere(not resultados_iguais([("Joinville",)], ["nome", "n"], [("Joinville", 4000)], tolerante=False), "estrito rejeita coluna a mais")
    confere(resultados_iguais([(53.13,)], ["p"], [(53.125,)]), "tolerância de arredondamento")
    confere(not resultados_iguais([(53.13,)], ["p"], [(53.2,)]), "diferença real de proporção")
    confere(resultados_iguais([(1,), (2,)], ["a"], [(2,), (1,)]), "ordem das linhas ignorada")
    confere(not resultados_iguais([(1,), (2,)], ["a"], [(2,), (1,)], ordenado=True), "ordem considerada quando pedida")
    confere(abs(mcnemar_exato(10, 2) - 0.0386) < 0.001, f"McNemar exato (10, 2) = {mcnemar_exato(10, 2):.4f}")
    confere(mcnemar_exato(0, 0) == 1.0, "McNemar sem discordâncias")
    confere([round(x, 3) for x in holm([0.01, 0.04, 0.03])] == [0.03, 0.06, 0.06], f"Holm {holm([0.01, 0.04, 0.03])}")
    confere(abs(acuracia_prevista(0.5, 0.2, 0.3, 0) - 0.5) < 1e-9, "Acc_0 = p")
    confere(abs(acuracia_prevista(0.5, 0.2, 0.3, 2) - 0.68125) < 1e-4, "Acc_2 do exemplo do artigo (0,68)")
    confere(abs(acuracia_prevista(0.5, 0.6, 0.6, 2) - 0.425) < 1e-4, "Acc_2 com juiz ruim (0,43)")
    lo, hi = wilson(81, 263)
    confere(abs(lo - 0.2553) < 1e-4 and abs(hi - 0.3662) < 1e-4, f"Wilson 81/263 = {lo:.4f}–{hi:.4f} (Newcombe 1998: 0,2553–0,3662)")
    confere(wilson(0, 0) is None and wilson(10, 10)[1] > 0.9999, "Wilson nos extremos")
    # Tabela III de Newcombe (1998, Stat. Med. 17:2635), método 10
    tabela = [((36, 12, 2, 0), (0.0569, 0.3404)), ((20, 12, 2, 16), (0.0562, 0.3292)),
              ((36, 14, 0, 0), (0.1528, 0.4167)), ((0, 30, 0, 0), (0.8395, 1.0)),
              ((54, 0, 0, 0), (-0.0664, 0.0664)), ((27, 0, 0, 27), (-0.0351, 0.0351))]
    certos = all(abs(ic_diferenca_pareada(*t)[1] - lo) < 1e-4 and abs(ic_diferenca_pareada(*t)[2] - hi) < 1e-4
                 for t, (lo, hi) in tabela)
    confere(certos, "IC da diferença pareada = método 10 de Newcombe (6 exemplos publicados)")


def teste_revisao_manual(cfg):
    """Testa a revisão manual: diferenças de estrutura e decisões aplicadas.

    Args:
        cfg: Configuração usada na avaliação simulada.
    """
    print("\n[revisão manual de falsos positivos]")
    ref = "SELECT COUNT(*) AS obitos FROM obitos WHERE causa_basica_categoria BETWEEN 'I00' AND 'I99' AND ano_obito = 2020"
    confere(diferencas_estruturais(ref, ref.replace("SELECT COUNT(*) AS obitos FROM", "select  count(*) as n from") + ";") == [],
            "mesma estrutura (só apelido, caixa e ';') não vai para revisão")
    dif = diferencas_estruturais(ref, "SELECT COUNT(*) FROM obitos WHERE causa_basica LIKE 'I%' AND ano_obito = 2020")
    confere(any(d.startswith("colunas") for d in dif) and any(d.startswith("valores") for d in dif),
            f"aponta coluna e valores diferentes ({len(dif)} diferenças)")
    confere(diferencas_estruturais("SELECT 1", "SELECT (") == ["não consegui analisar uma das consultas"],
            "SQL que não analisa vai para revisão")
    pasta = cfg.pasta_resultados
    registros = carregar_registros(pasta / "respostas.jsonl")
    arquivo = pasta / ARQUIVO_REVISAO
    import csv
    with open(arquivo, encoding="utf-8-sig") as f:
        linhas = list(csv.DictReader(f, delimiter=";"))
    confere(len(linhas) > 0, f"{ARQUIVO_REVISAO} gerado com {len(linhas)} caso(s)")
    if not linhas:
        return
    antes = json.loads((pasta / "resumo.json").read_text(encoding="utf-8"))["metricas"]
    linhas[0]["decisao"] = "Errada"
    linhas[0]["observacao"] = "teste"
    with open(arquivo, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(linhas[0].keys()), delimiter=";")
        w.writeheader()
        w.writerows(linhas)
    escrever_relatorio(registros, pasta, cfg.k)
    depois_json = json.loads((pasta / "resumo.json").read_text(encoding="utf-8"))
    depois = depois_json["metricas"]
    with open(arquivo, encoding="utf-8-sig") as f:
        relidas = list(csv.DictReader(f, delimiter=";"))
    marcada = [l for l in relidas if l["id"] == linhas[0]["id"] and l["sql_gerada"] == linhas[0]["sql_gerada"]]
    confere(marcada and marcada[0]["decisao"] == "Errada" and marcada[0]["observacao"] == "teste",
            "decisão e observação preservadas ao refazer o relatório")
    confere(depois_json["revisao_manual"]["errada"] == 1, "decisão 'errada' contada")
    caiu = sum(antes[c]["acertos"] - depois[c]["acertos"] for c in antes)
    afetadas = sum(1 for r in registros if r["id"] == linhas[0]["id"]
                   and " ".join((r["sql_final"] or "").split()).rstrip(";").strip() == " ".join(linhas[0]["sql_gerada"].split()).rstrip(";").strip())
    confere(caiu == afetadas and all(depois[c]["acertos"] <= antes[c]["acertos"] for c in antes),
            f"acertos finais caem só nas respostas marcadas ({caiu} = {afetadas})")
    ajustados = aplicar_revisao(registros, {(linhas[0]["id"], " ".join(linhas[0]["sql_gerada"].split()).rstrip(";").strip()):
                                            {"decisao": "errada"}})
    confere(all(r["correta_final"] == r["tentativas"][-1]["correta"] for r in ajustados),
            "acerto final coerente com a última tentativa")
    arquivo.unlink()
    escrever_relatorio(registros, pasta, cfg.k)
    relatorio = (pasta / "relatorio.md").read_text(encoding="utf-8")
    confere("IC 95%" in relatorio and "Revisão manual" in relatorio and "IC 95% da diferença" in relatorio,
            "relatório traz ICs e a seção de revisão manual")


def teste_regioes(banco):
    """Testa a região de saúde: tabela, esquema, camada 1 e leitura do DATASUS.

    Args:
        banco: Base sintética.
    """
    print("\n[região de saúde]")
    cols = [c for c, _ in banco.colunas.get("municipios", [])]
    confere("regiao_saude" in cols and "cod_regiao_saude" in cols, "municipios tem cod_regiao_saude e regiao_saude")
    confere(len(banco.regioes_sc) >= 10, f"{len(banco.regioes_sc)} regiões de saúde em SC na base")
    confere("Grande Florianópolis" in banco.esquema_texto(), "valores das regiões aparecem no esquema do prompt")
    r = banco.executar("SELECT m.regiao_saude, COUNT(*) AS n FROM obitos o JOIN municipios m ON m.cod_mun = o.cod_mun_res "
                       "WHERE o.ano_obito = 2020 GROUP BY 1 ORDER BY 2 DESC")
    confere(r.ok and len(r.linhas) >= 10 and all(l[0] for l in r.linhas), "óbitos por região de saúde (nenhum sem região)")
    erro, _ = camada1.checar_valores(camada1.analisar(
        "SELECT COUNT(*) FROM obitos o JOIN municipios m ON m.cod_mun = o.cod_mun_res WHERE m.regiao_saude = 'Grande Florianopolis'")[2], banco)
    confere(erro == "valor_inexistente", "camada 1 aponta região com grafia errada")
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        pasta = Path(tmp)
        (pasta / "TB_REGSAUD.CSV").write_bytes("CO_REGSAUD;CO_UF;DS_NOME\n42001;42;Extremo Oeste\n42007;42;Grande Florianópolis\n".encode("latin-1"))
        (pasta / "rl_municip_regsaud.csv").write_text("CO_MUNICIP;CO_REGSAUD\n420540;42007\n421720;42001\n", encoding="latin-1")
        mapa = _regioes_da_pasta(pasta)
    confere(mapa == {"420540": ("42007", "Grande Florianópolis"), "421720": ("42001", "Extremo Oeste")},
            "lê tb_regsaud e rl_municip_regsaud no formato do DATASUS (latin-1, qualquer caixa)")


def teste_camada1(banco):
    """Testa as checagens da camada 1 com consultas certas e erradas.

    Inclui consultas que tentam escrever na base ou ler arquivos, uma consulta
    lenta para o tempo-limite e o modo da C1, que só executa.

    Args:
        banco: Base sintética.
    """
    print("\n[camada 1]")
    casos = [
        ("", "sem_sql"),
        ("SELECT COUNT(*) FROM obito", "tabela_ou_coluna"),
        ("SELECT COUNT(*) FROM obitos WHERE causa_morte = 'I21'", "tabela_ou_coluna"),
        ("SELECT COUNT(*) FROM obitos WHERE sexo = 'M'", "valor_inexistente"),
        ("SELECT COUNT(*) FROM obitos WHERE local_ocorrencia = 'Domicilio'", "valor_inexistente"),
        ("SELECT COUNT(*) FROM obitos WHERE causa_basica = 'I999'", "codigo_cid"),
        ("SELECT COUNT(*) FROM obitos WHERE causa_basica LIKE 'Ç%'", "resultado_vazio_ou_ok"),
        ("DELETE FROM obitos", "nao_select"),
        ("SELECT 1; SELECT 2", "nao_select"),
        ("COPY (SELECT 1) TO 'x.csv'", "nao_select"),
        ("SELECT * FROM read_csv('/etc/passwd')", "nao_permitido"),
        ("SELECT nome FROM municipios WHERE uf = 'SC' AND nome = 'Atlantida'", "valor_inexistente"),
        ("SELECT m.nome FROM obitos o JOIN municipios m ON m.cod_mun = o.cod_mun_res WHERE o.ano_obito = 2030", "resultado_vazio"),
        ("SELECT COUNT(*) AS n FROM obitos, municipios", "resultado_implausivel"),
        ("SELECT 150.0 AS proporcao", "resultado_implausivel"),
        ("SELECT COUNT(*) FROM obitos WHERE causa_basica_categoria BETWEEN 'I00' AND 'I99'", None),
        ("FROM obitos SELECT COUNT(*)", None),
    ]
    for sql, esperado in casos:
        r = camada1.verificar(sql, banco, 10)
        if esperado is None:
            confere(r.ok, f"aceita: {sql[:60]}")
        elif esperado == "nao_permitido":
            confere(not r.ok, f"bloqueia leitura de arquivo: {r.tipo_erro}")
        elif esperado == "resultado_vazio_ou_ok":
            confere(r.tipo_erro in (None, "resultado_vazio"), f"literal não-CID ignorado: {r.tipo_erro}")
        else:
            confere(r.tipo_erro == esperado, f"{esperado}: {sql[:60]}  ->  {r.tipo_erro}")
    lento = "SELECT COUNT(*) FROM obitos a, obitos b WHERE a.idade_anos + b.idade_anos = 77"
    r = camada1.verificar(lento, banco, tempo_limite=0.5)
    confere(r.tipo_erro == "tempo_limite", f"tempo-limite: {r.tipo_erro}")
    r = camada1.verificar("SELECT COUNT(*) FROM obitos WHERE sexo = 'M'", banco, completo=False)
    confere(r.ok, "C1 não faz checagens semânticas (só executa)")


def teste_grafo(cfg):
    """Testa o grafo nas quatro configurações com o LLM simulado.

    Confere o número de tentativas, a confiança final, a revisão própria da C2
    e a ordem dos eventos transmitidos.

    Args:
        cfg: Configuração.

    Returns:
        Tupla (perguntas, banco), reaproveitada pelos testes seguintes.
    """
    print("\n[grafo LangGraph com LLM simulado]")
    perguntas = ler_perguntas(cfg.pasta_conjuntos / "perguntas_teste.csv") + ler_perguntas(cfg.pasta_conjuntos / "perguntas_dev.csv")
    banco = Banco(cfg.caminho_banco)
    sim = LLMSimulado(perguntas, banco, p=0.0, q=0.0, s=0.0, conserto=1.0)
    sistema = criar_sistema(cfg, llm=sim)
    confere(sistema.recuperador.modo == "embeddings", f"recuperador por embeddings ({sistema.recuperador.modo})")
    q = perguntas[2]["pergunta"]
    est = sistema.perguntar(q, "C1")
    confere(len(est["tentativas"]) == 1 and est["final"]["confianca"] == "sem_verificacao", "C1: uma tentativa, sem verificação")
    est = sistema.perguntar(q, "C3a")
    confere(len(est["tentativas"]) == 2 and est["final"]["confianca"] == "confiavel", f"C3a: rejeita a errada e aprova a corrigida ({len(est['tentativas'])} tentativas)")
    confere(est["final"]["chamadas"] <= 4, f"C3a: chamadas = {est['final']['chamadas']}")
    sim.conserto = 0.0
    est = sistema.perguntar("Quantas mulheres residentes em Itajaí morreram em 2022?", "C3b")
    confere(len(est["tentativas"]) == cfg.k + 1 and est["final"]["confianca"] == "baixa", f"C3b: esgota k = {cfg.k} e marca baixa confiança")
    confere(est["final"]["chamadas"] <= 2 * (cfg.k + 1), f"C3b: no máximo {2 * (cfg.k + 1)} chamadas ({est['final']['chamadas']})")
    sim.conserto, sim.s = 1.0, 0.0
    est = sistema.perguntar(perguntas[10]["pergunta"], "C2")
    revisoes = [ev for ev in est["eventos"] if ev["tipo"] == "camada2"]
    confere(revisoes and revisoes[0]["revisor"] == "próprio gerador", "C2: revisão feita pelo próprio gerador")
    eventos = [ev["tipo"] for ev in sistema.eventos(perguntas[5]["pergunta"], "C3a")]
    confere(eventos[0] == "exemplos" and eventos[-1] == "final" and "camada2" in eventos, f"eventos em sequência: {eventos}")
    return perguntas, banco


def teste_avaliacao(cfg, perguntas, banco):
    """Roda uma avaliação completa com p, q e s conhecidos.

    Confere se as métricas estimadas ficam perto dos valores simulados e se os
    arquivos de resultado são gerados.

    Args:
        cfg: Configuração.
        perguntas: Perguntas de teste e de desenvolvimento.
        banco: Base sintética.
    """
    print("\n[avaliação completa com LLM simulado: p=0,6 q=0,15 s=0,30]")
    sim = LLMSimulado(perguntas, banco, p=0.6, q=0.15, s=0.30, conserto=0.6)
    sistema = criar_sistema(cfg, llm=sim, usar_cache=False)
    cfg.pasta_resultados.mkdir(parents=True, exist_ok=True)
    inicio = time.perf_counter()
    relatorio = avaliar(cfg, ["C1", "C2", "C3a", "C3b"], novo=True, sistema=sistema, log=lambda *a: None)
    print(f"  ({time.perf_counter() - inicio:.1f} s, {sim.chamadas} chamadas simuladas)")
    resumo = json.loads((cfg.pasta_resultados / "resumo.json").read_text(encoding="utf-8"))
    m = resumo["metricas"]
    confere(set(m) == {"C1", "C2", "C3a", "C3b"}, "todas as configurações avaliadas")
    confere(all(x["n"] == 100 for x in m.values()), "100 perguntas por configuração")
    confere(m["C3a"]["ex"] > m["C1"]["ex"], f"C3a ({m['C3a']['ex']:.2f}) > C1 ({m['C1']['ex']:.2f}) com juiz bom")
    confere(abs(m["C1"]["ex"] - 0.6) < 0.15, f"C1 perto de p = 0,6 ({m['C1']['ex']:.2f})")
    confere(abs(m["C3a"]["s_camada2"] - 0.30) < 0.15 and abs(m["C3a"]["q_camada2"] - 0.15) < 0.12,
            f"q2 e s2 da camada 2 ({m['C3a']['q_camada2']:.2f}, {m['C3a']['s_camada2']:.2f}) perto dos simulados (0,15; 0,30)")
    confere(m["C3a"]["s"] <= m["C3a"]["s_camada2"], f"camada 1 reduz o s do conjunto ({m['C3a']['s']:.2f} <= {m['C3a']['s_camada2']:.2f})")
    confere(abs(m["C3a"]["prevista"] - m["C3a"]["ex"]) < 0.15, f"prevista {m['C3a']['prevista']:.2f} x observada {m['C3a']['ex']:.2f}")
    confere(len(resumo["mcnemar"]) == 4, "comparações de McNemar calculadas")
    print("\n" + "\n".join("    " + l for l in relatorio.read_text(encoding="utf-8").splitlines()[:16]))


class FalsoOllama(BaseHTTPRequestHandler):
    """Servidor HTTP que imita a API do Ollama nos testes do cliente.

    Responde à lista de modelos, a embeddings, a chats com e sem formato e
    devolve 404 para o modelo ``inexistente``.

    Attributes:
        ultimo: Corpo da última chamada de chat recebida.
    """
    def log_message(self, *a):
        """Silencia o log de cada requisição.

        Args:
            *a: Argumentos da mensagem (ignorados).
        """
        pass

    def _resp(self, dados, status=200):
        """Envia uma resposta JSON.

        Args:
            dados: Conteúdo a enviar.
            status: Código HTTP.
        """
        corpo = json.dumps(dados).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(corpo)))
        self.end_headers()
        self.wfile.write(corpo)

    def do_GET(self):
        """Responde à lista de modelos instalados."""
        self._resp({"models": [{"name": "qwen2.5-coder:14b"}, {"name": "bge-m3:latest"}]})

    def do_POST(self):
        """Responde a embeddings e chats, ou 404 para o modelo ``inexistente``."""
        corpo = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if corpo.get("model") == "inexistente":
            self._resp({"error": f"model '{corpo['model']}' not found"}, 404)
        elif self.path == "/api/embed":
            self._resp({"embeddings": [[0.1, 0.2, 0.3] for _ in corpo["input"]]})
        else:
            FalsoOllama.ultimo = corpo
            texto = '{"decisao": "aprovar"}' if corpo.get("format") else "```sql\nSELECT 1\n```"
            self._resp({"message": {"role": "assistant", "content": texto}, "prompt_eval_count": 12, "eval_count": 5})


def teste_cliente_ollama(cfg):
    """Testa o cliente do Ollama contra o servidor falso.

    Confere as opções enviadas, o cache, a saída estruturada e as mensagens de
    erro para modelo inexistente e para Ollama fora do ar.

    Args:
        cfg: Configuração.
    """
    print("\n[cliente do Ollama contra um servidor falso]")
    srv = ThreadingHTTPServer(("127.0.0.1", 0), FalsoOllama)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{srv.server_address[1]}"
    cache = CacheLLM(cfg.pasta_resultados / "cache_teste.sqlite")
    cli = ClienteOllama(url, contexto=4096, cache=cache)
    confere(cli.disponivel(), "disponível")
    confere(cli.modelos_instalados() == ["qwen2.5-coder:14b", "bge-m3:latest"], "lista modelos")
    r = cli.conversar("qwen2.5-coder:14b", [{"role": "user", "content": "oi"}])
    confere(r.texto.startswith("```sql") and r.tokens_entrada == 12, "chat sem formato")
    confere(FalsoOllama.ultimo["options"] == {"temperature": 0, "seed": 42, "num_ctx": 4096}, "temperatura 0 e contexto enviados")
    r2 = cli.conversar("qwen2.5-coder:14b", [{"role": "user", "content": "oi"}])
    confere(r2.do_cache, "segunda chamada vem do cache")
    r = cli.conversar("qwen2.5-coder:14b", [{"role": "user", "content": "julgue"}], formato={"type": "object"})
    confere(FalsoOllama.ultimo["format"] == {"type": "object"} and "aprovar" in r.texto, "saída estruturada (format)")
    confere(len(cli.embeddings("bge-m3", ["a", "b"])) == 2, "embeddings")
    try:
        cli.conversar("inexistente", [{"role": "user", "content": "x"}])
        confere(False, "erro de modelo ausente")
    except ErroLLM as e:
        confere("ollama pull inexistente" in str(e), "mensagem clara para modelo ausente")
    srv.shutdown()
    try:
        ClienteOllama("http://127.0.0.1:9", tempo_limite=2).modelos_instalados()
        confere(False, "erro com Ollama desligado")
    except ErroLLM as e:
        confere("Não consegui falar com o Ollama" in str(e), "mensagem clara com Ollama desligado")
    (cfg.pasta_resultados / "cache_teste.sqlite").unlink(missing_ok=True)


def teste_servidor(cfg, perguntas, banco):
    """Testa o servidor da demonstração: página, estado e eventos de uma pergunta.

    Args:
        cfg: Configuração.
        perguntas: Perguntas de teste.
        banco: Base sintética.

    Returns:
        Endereço em que o servidor rodou.
    """
    print("\n[servidor da demonstração]")
    from simjudge.servidor import iniciar

    sim = LLMSimulado(perguntas, banco, p=0.0, q=0.0, s=0.0, conserto=1.0)
    cfg.porta = 8790
    srv = iniciar(cfg, abrir_navegador=False, llm=sim, log=lambda *a: None)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    abridor = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    html = abridor.open(base + "/").read().decode()
    confere("Data Agent + Judge" in html, "página carrega")
    est = json.loads(abridor.open(base + "/api/estado").read())
    confere(est["base"]["pronta"] and est["base"]["sintetica"] and est["ollama"]["online"], "estado da base e do Ollama")
    confere(len(est["exemplos"]) == 8, "8 perguntas de exemplo")
    req = urllib.request.Request(base + "/api/perguntar", method="POST", headers={"Content-Type": "application/json"},
                                 data=json.dumps({"pergunta": perguntas[3]["pergunta"], "configuracao": "C3a"}).encode())
    linhas = [json.loads(l) for l in abridor.open(req).read().decode().splitlines() if l.strip()]
    confere([l["tipo"] for l in linhas][-1] == "final", f"fluxo de eventos: {[l['tipo'] for l in linhas]}")
    srv.shutdown()
    return base


def main():
    """Roda todos os testes e mostra o resumo.

    Returns:
        0 se todos passaram, 1 se algum falhou.
    """
    cfg = carregar()
    garantir_conjuntos(cfg)
    banco = Banco(cfg.caminho_banco)
    teste_comparacao()
    teste_camada1(banco)
    teste_regioes(banco)
    perguntas, banco = teste_grafo(cfg)
    teste_cliente_ollama(cfg)
    teste_servidor(cfg, perguntas, banco)
    teste_avaliacao(cfg, perguntas, banco)
    teste_revisao_manual(cfg)
    print("\n" + ("TODOS OS TESTES PASSARAM" if not FALHAS else f"{len(FALHAS)} FALHA(S):\n  " + "\n  ".join(FALHAS)))
    return 1 if FALHAS else 0


if __name__ == "__main__":
    sys.exit(main())
