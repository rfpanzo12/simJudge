"""Interface de linha de comando do SimJudge.

Uso: ``python -m simjudge [comando]``. Sem comando, roda ``iniciar``.

Comandos:
    iniciar: prepara o que faltar (base, Ollama, modelos) e abre a
        demonstração.
    demo: só abre a demonstração no navegador.
    preparar: baixa e prepara os dados do SIM (``--sintetico`` gera dados
        de teste; ``--local`` não baixa nada).
    avaliar: roda o experimento (``--configs``, ``--limite``, ``--niveis``,
        ``--novo``).
    relatorio: refaz o relatório a partir das respostas salvas.
    revisar: roda as consultas de referência e gera uma planilha para
        conferência.
    perguntar: faz uma pergunta pelo terminal.
    verificar: confere instalação, base, modelos e consultas de referência.

Cada comando é uma função ``cmd_*`` que recebe os argumentos e a
configuração e devolve o código de saída (0 quando dá certo).
"""

from __future__ import annotations

import sys

if sys.version_info < (3, 11):
    print("O SimJudge precisa do Python 3.11 ou mais novo. Instale em https://www.python.org/downloads/")
    sys.exit(1)

import argparse
import json
from pathlib import Path

from . import __version__
from .config import CONFIGURACOES, carregar, garantir_conjuntos


def _lista(texto: str | None, tipo=str) -> list | None:
    """Separa uma lista escrita com vírgulas.

    Args:
        texto: Texto como ``"C1,C3a"``, ou None.
        tipo: Função aplicada a cada item (``str`` ou ``int``).

    Returns:
        A lista convertida, ou None se o texto estiver vazio.
    """
    if not texto:
        return None
    return [tipo(x.strip()) for x in texto.split(",") if x.strip()]


def cmd_demo(args, cfg) -> int:
    """Abre a demonstração no navegador.

    Se a base não existir e o terminal for interativo, oferece preparar os
    dados reais, gerar dados sintéticos ou abrir assim mesmo.

    Args:
        args: Argumentos (``sem_navegador``, ``sem_menu``).
        cfg: Configuração.

    Returns:
        0 quando o servidor é encerrado.
    """
    from .servidor import iniciar

    if not cfg.caminho_banco.exists() and not args.sem_menu and sys.stdin and sys.stdin.isatty():
        print("A base de dados ainda não existe.\n")
        print("  1  Baixar e preparar os dados reais do DATASUS (precisa de internet)")
        print("  2  Gerar dados sintéticos de exemplo (rápido, só para testar)")
        print("  3  Abrir a demonstração mesmo assim\n")
        escolha = input("Escolha 1, 2 ou 3 e aperte Enter: ").strip()
        if escolha in ("1", "2"):
            from .dados import ErroDados, preparar
            try:
                preparar(cfg, sintetico=escolha == "2")
            except ErroDados as e:
                print(f"\nNão deu certo: {e}")
    servidor = iniciar(cfg, abrir_navegador=not args.sem_navegador)
    try:
        servidor.serve_forever()
    except KeyboardInterrupt:
        print("\nEncerrado.")
    return 0


def _interativo() -> bool:
    """Diz se há alguém no terminal para responder perguntas.

    Returns:
        True se a entrada padrão for um terminal.
    """
    return bool(sys.stdin) and sys.stdin.isatty()


def _localizar_ollama() -> str | None:
    """Procura o executável do Ollama.

    Olha o PATH e, no Windows, as pastas de instalação padrão.

    Returns:
        Caminho do executável, ou None se não for encontrado.
    """
    import os
    import shutil

    caminho = shutil.which("ollama")
    if caminho:
        return caminho
    candidatos = []
    if os.environ.get("LOCALAPPDATA"):
        candidatos.append(Path(os.environ["LOCALAPPDATA"]) / "Programs" / "Ollama" / "ollama.exe")
    if os.environ.get("ProgramFiles"):
        candidatos.append(Path(os.environ["ProgramFiles"]) / "Ollama" / "ollama.exe")
    return next((str(c) for c in candidatos if c.exists()), None)


def _abrir_ollama(cfg) -> bool:
    """Garante que o Ollama esteja respondendo, abrindo-o se for preciso.

    Se ele não responder, inicia ``ollama serve`` em segundo plano (sem janela,
    no Windows) e espera até 30 s.

    Args:
        cfg: Configuração, com o endereço do Ollama.

    Returns:
        True se o Ollama estiver respondendo no fim.
    """
    import os
    import subprocess
    import time

    from .llm import ClienteOllama

    cliente = ClienteOllama(cfg.endereco)
    if cliente.disponivel():
        print("  Ollama: conectado")
        return True
    exe = _localizar_ollama()
    if not exe:
        print("  O Ollama não foi encontrado. Instale em https://ollama.com/download e abra este programa de novo.")
        return False
    print("  Abrindo o Ollama...")
    flags = 0
    if os.name == "nt":
        flags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
    subprocess.Popen([exe, "serve"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, creationflags=flags, close_fds=True)
    for _ in range(30):
        time.sleep(1)
        if cliente.disponivel():
            print("  Ollama: conectado")
            return True
    print("  O Ollama não respondeu. Abra o Ollama pelo menu Iniciar e recarregue a página da demonstração.")
    return False


def _garantir_modelos(cfg) -> None:
    """Baixa o gerador e o modelo de embeddings, se faltarem.

    O modelo do Judge da C3b não é baixado automaticamente; o programa só avisa
    o comando para instalá-lo.

    Args:
        cfg: Configuração, com os nomes dos modelos.

    Raises:
        ErroLLM: Se o Ollama falhar ou um download não terminar.
    """
    from .llm import ClienteOllama

    cliente = ClienteOllama(cfg.endereco, tempo_limite=600)
    instalados = cliente.modelos_instalados()

    def progresso(status, feito, total):
        """Mostra o progresso do download numa única linha do terminal.

        Args:
            status: Etapa informada pelo Ollama.
            feito: Bytes baixados, ou None.
            total: Total de bytes, ou None.
        """
        if feito and total:
            texto = f"{status[:28]:<28} {100 * feito / total:5.1f}%  ({feito / 1e9:.2f} de {total / 1e9:.2f} GB)"
        else:
            texto = status[:60]
        print(f"\r    {texto:<70}", end="", flush=True)

    for modelo in dict.fromkeys([cfg.gerador, cfg.embeddings]):
        if cliente.tem_modelo(modelo, instalados):
            print(f"  modelo {modelo}: ok")
            continue
        print(f"  baixando o modelo {modelo} (só na primeira vez; pode demorar)...")
        cliente.baixar_modelo(modelo, progresso)
        print(f"\r    {'concluído':<70}")
    if cfg.juiz_outro != cfg.gerador and not cliente.tem_modelo(cfg.juiz_outro, instalados):
        print(f"  (a configuração C3b usa o {cfg.juiz_outro}; para ativá-la: ollama pull {cfg.juiz_outro})")


def _garantir_base(cfg) -> None:
    """Garante que exista uma base para a demonstração.

    Se a base existir, mostra o tipo e o total de óbitos. Se não existir, tenta
    preparar os dados reais; se não der e o terminal for interativo, oferece uma
    base sintética.

    Args:
        cfg: Configuração.
    """
    from .dados import preparar

    if cfg.caminho_banco.exists():
        from .banco import Banco

        try:
            banco = Banco(cfg.caminho_banco)
            tipo = "SINTÉTICA (números inventados)" if banco.sintetica else "DATASUS"
            print(f"  base {tipo}: {banco.total_obitos} óbitos")
            banco.fechar()
        except Exception as e:  # noqa: BLE001
            print(f"  não consegui abrir a base: {e}")
        return
    print("  baixando os dados do SIM no DATASUS (só na primeira vez)...")
    try:
        preparar(cfg, log=lambda m: print("  " + m) if m else print())
        return
    except Exception as e:  # noqa: BLE001
        print(f"\n  Não consegui preparar os dados reais: {e}")
    if _interativo():
        resposta = input("\n  Usar uma base SINTÉTICA (números inventados) só para a demonstração? [s/n] ").strip().lower()
        if resposta.startswith("s"):
            preparar(cfg, sintetico=True, log=lambda m: print("  " + m) if m else print())


def cmd_iniciar(args, cfg) -> int:
    """Faz tudo o que a demonstração precisa e abre o navegador.

    Garante a base, abre o Ollama, baixa os modelos que faltarem e inicia o
    servidor. Falhas no Ollama não impedem a página de abrir.

    Args:
        args: Argumentos (``sem_navegador``).
        cfg: Configuração.

    Returns:
        0 quando o servidor é encerrado.
    """
    from .llm import ErroLLM
    from .servidor import iniciar

    print("=" * 56)
    print(" SimJudge: demonstração do Data Agent + Judge")
    print("=" * 56)
    print("\n[1/3] Base de dados")
    _garantir_base(cfg)
    print("\n[2/3] Ollama e modelos")
    if _abrir_ollama(cfg):
        try:
            _garantir_modelos(cfg)
        except ErroLLM as e:
            print(f"\n  {e}")
    print("\n[3/3] Demonstração")
    servidor = iniciar(cfg, abrir_navegador=not getattr(args, "sem_navegador", False))
    try:
        servidor.serve_forever()
    except KeyboardInterrupt:
        print("\nEncerrado.")
    return 0


def cmd_preparar(args, cfg) -> int:
    """Prepara a base do SIM.

    Args:
        args: Argumentos (``local``, ``sintetico``).
        cfg: Configuração.

    Returns:
        0 se a base foi criada, 1 se houve erro.
    """
    from .dados import ErroDados, preparar

    try:
        preparar(cfg, fonte="local" if args.local else "auto", sintetico=args.sintetico)
    except ErroDados as e:
        print(f"\nNão deu certo: {e}")
        return 1
    return 0


def cmd_avaliar(args, cfg) -> int:
    """Roda a avaliação.

    Args:
        args: Argumentos (``configs``, ``limite``, ``niveis``, ``novo``).
        cfg: Configuração.

    Returns:
        0 ao terminar, 1 se alguma configuração pedida não existir.
    """
    from .avaliacao import avaliar

    configs = _lista(args.configs) or list(CONFIGURACOES)
    invalidas = [c for c in configs if c not in CONFIGURACOES]
    if invalidas:
        print(f"Configurações desconhecidas: {', '.join(invalidas)}. Use {', '.join(CONFIGURACOES)}.")
        return 1
    avaliar(cfg, configs, limite=args.limite, niveis=_lista(args.niveis, int), novo=args.novo)
    return 0


def cmd_revisar(args, cfg) -> int:
    """Roda todas as consultas de referência na base e gera uma planilha para conferência.

    Antes, mostra alguns totais para comparar com o TabNet: óbitos por ano,
    COVID-19 como causa básica e como menção, causas mais frequentes em 2021,
    óbitos sem nome de município e óbitos com idade ignorada. A planilha
    ``resultados/revisao_referencias.csv`` traz, para cada pergunta, a situação
    na camada 1, o número de linhas, uma amostra do resultado e a SQL.

    Args:
        args: Argumentos (não usados).
        cfg: Configuração.

    Returns:
        0 se todas as referências passaram na camada 1, 1 caso contrário ou se
        a base não existir.
    """
    import csv

    from . import camada1
    from .banco import Banco
    from .exemplos import ler_perguntas

    garantir_conjuntos(cfg)
    if not cfg.caminho_banco.exists():
        print("A base ainda não existe: rode preparar_dados.bat primeiro.")
        return 1
    banco = Banco(cfg.caminho_banco)
    tipo = "SINTÉTICA (números inventados)" if banco.sintetica else "DATASUS"
    print(f"Base {tipo}: {banco.total_obitos} óbitos\n")
    conferencias = [
        ("Óbitos por ano", "SELECT ano_obito, COUNT(*) FROM obitos GROUP BY 1 ORDER BY 1"),
        ("COVID-19 como causa básica (B342) por ano",
         "SELECT ano_obito, COUNT(*) FROM obitos WHERE causa_basica = 'B342' GROUP BY 1 ORDER BY 1"),
        ("Óbitos com U071 mencionado em alguma linha, por ano",
         "SELECT o.ano_obito, COUNT(DISTINCT o.id_obito) FROM obitos o JOIN causas_mencionadas c "
         "ON c.id_obito = o.id_obito WHERE c.codigo = 'U071' GROUP BY 1 ORDER BY 1"),
        ("Causas básicas mais frequentes em 2021",
         "SELECT causa_basica, COUNT(*) FROM obitos WHERE ano_obito = 2021 GROUP BY 1 ORDER BY 2 DESC LIMIT 5"),
        ("Óbitos cujo município de residência não tem nome na tabela de municípios",
         "SELECT COUNT(*) FROM obitos o LEFT JOIN municipios m ON m.cod_mun = o.cod_mun_res WHERE m.nome IS NULL"),
        ("Óbitos sem idade (idade ignorada)", "SELECT COUNT(*) FROM obitos WHERE idade_anos IS NULL"),
    ]
    for titulo, sql in conferencias:
        r = banco.executar(sql, tempo_limite=60, max_linhas=50)
        valores = "; ".join(", ".join(str(v) for v in l) for l in r.linhas) if r.ok else f"erro: {r.erro}"
        print(f"- {titulo}: {valores}")
    destino = cfg.pasta_resultados / "revisao_referencias.csv"
    destino.parent.mkdir(parents=True, exist_ok=True)
    problemas = 0
    with open(destino, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(["conjunto", "id", "nivel", "pergunta", "situacao", "linhas", "resultado", "sql"])
        for nome in ("perguntas_dev.csv", "perguntas_teste.csv"):
            for q in ler_perguntas(cfg.pasta_conjuntos / nome):
                r = camada1.verificar(q["sql"], banco, tempo_limite=60)
                situacao = "ok" if r.ok else r.tipo_erro
                problemas += not r.ok
                ex = r.execucao
                amostra = " | ".join(", ".join("NULL" if v is None else str(v) for v in l) for l in ex.linhas[:6])
                if ex.total_linhas > 6:
                    amostra += " | ..."
                w.writerow([nome.split("_")[1].split(".")[0], q["id"], q["nivel"], q["pergunta"], situacao,
                            ex.total_linhas, amostra, q["sql"]])
                if not r.ok:
                    print(f"  [!] {q['id']}: {r.tipo_erro}: {r.mensagem}")
    print(f"\n{problemas} pergunta(s) com problema. Planilha para conferir os números: {destino}")
    print("Abra no Excel, confira se cada resultado responde à pergunta e compare alguns totais com o TabNet.")
    return 0 if problemas == 0 else 1


def cmd_relatorio(args, cfg) -> int:
    """Refaz o relatório a partir de ``resultados/respostas.jsonl``.

    Args:
        args: Argumentos (não usados).
        cfg: Configuração.

    Returns:
        0 se o relatório foi escrito, 1 se ainda não há respostas.
    """
    from .avaliacao import carregar_registros, escrever_relatorio

    registros = carregar_registros(cfg.pasta_resultados / "respostas.jsonl")
    if not registros:
        print("Ainda não há respostas em resultados/respostas.jsonl.")
        return 1
    print(f"Relatório: {escrever_relatorio(registros, cfg.pasta_resultados, cfg.k)}")
    return 0


def cmd_perguntar(args, cfg) -> int:
    """Faz uma pergunta pelo terminal e mostra cada tentativa e o resultado.

    Args:
        args: Argumentos (``pergunta``, ``config``).
        cfg: Configuração.

    Returns:
        0.
    """
    from .grafo import criar_sistema

    sistema = criar_sistema(cfg)
    estado = sistema.perguntar(args.pergunta, args.config)
    for t in estado["tentativas"]:
        print(f"\n--- tentativa {t['numero']} ---\n{t['sql']}")
        c1 = t["camada1"]
        print(f"camada 1: {'ok' if c1['ok'] else c1['tipo_erro'] + ': ' + (c1['mensagem'] or '')}")
        if t["veredito"]:
            v = t["veredito"]
            print(f"camada 2: {v['decisao']} ({v['tipo_erro']}) {v['justificativa']}")
    f = estado["final"]
    print(f"\nconfiança: {f['confianca']}  |  chamadas: {f['chamadas']}")
    print(" | ".join(f["colunas"]))
    for linha in f["linhas"][:30]:
        print(" | ".join("NULL" if v is None else str(v) for v in linha))
    return 0


def cmd_verificar(args, cfg) -> int:
    """Confere a instalação: base, consultas de referência, Ollama e modelos.

    Args:
        args: Argumentos (não usados).
        cfg: Configuração.

    Returns:
        0 se tudo estiver certo, 1 se houver algo a resolver.
    """
    from . import camada1
    from .banco import Banco
    from .exemplos import ler_perguntas
    from .llm import ClienteOllama, ErroLLM

    ok = True
    print(f"SimJudge {__version__} | Python {sys.version.split()[0]}")
    print(f"Pasta: {cfg.caminho_banco.parent.parent}")
    garantir_conjuntos(cfg)
    if cfg.caminho_banco.exists():
        banco = Banco(cfg.caminho_banco)
        tipo = "SINTÉTICA" if banco.sintetica else "DATASUS"
        print(f"[ok] base {tipo} com {banco.total_obitos} óbitos ({banco.metadados.get('anos', '')})")
        falhas = 0
        for nome in ("perguntas_dev.csv", "perguntas_teste.csv"):
            for q in ler_perguntas(cfg.pasta_conjuntos / nome):
                r = camada1.verificar(q["sql"], banco, cfg.tempo_limite_sql)
                if not r.ok:
                    falhas += 1
                    print(f"  [!] {q['id']}: {r.tipo_erro}: {r.mensagem}")
        print(f"[{'ok' if not falhas else '!!'}] SQLs de referência: {falhas} com problema")
        ok &= falhas == 0
    else:
        print("[!!] a base ainda não existe: rode preparar_dados.bat ou dados_exemplo.bat")
        ok = False
    cliente = ClienteOllama(cfg.endereco)
    try:
        instalados = set(cliente.modelos_instalados())
        print(f"[ok] Ollama respondendo em {cfg.endereco}")
        for m in sorted({cfg.gerador, cfg.juiz_mesmo, cfg.juiz_outro, cfg.embeddings}):
            tem = m in instalados or f"{m}:latest" in instalados
            print(f"[{'ok' if tem else '!!'}] modelo {m}" + ("" if tem else f"  (rode: ollama pull {m})"))
            ok &= tem
    except ErroLLM as e:
        print(f"[!!] {e}")
        ok = False
    print("\nTudo certo." if ok else "\nHá itens a resolver (marcados com !!).")
    return 0 if ok else 1


def main(argv=None) -> int:
    """Lê os argumentos e roda o comando pedido.

    Args:
        argv: Argumentos da linha de comando. None usa ``sys.argv``.

    Returns:
        O código de saída do comando.
    """
    parser = argparse.ArgumentParser(prog="simjudge", description="Data Agent + Judge sobre o SIM (residentes em SC).")
    parser.add_argument("--versao", action="version", version=f"SimJudge {__version__}")
    sub = parser.add_subparsers(dest="comando")

    p = sub.add_parser("iniciar", help="prepara o que faltar (dados, Ollama, modelos) e abre a demonstração (padrão)")
    p.add_argument("--sem-navegador", action="store_true")

    p = sub.add_parser("demo", help="só abre a demonstração no navegador")
    p.add_argument("--sem-navegador", action="store_true")
    p.add_argument("--sem-menu", action="store_true")

    p = sub.add_parser("preparar", help="baixa e prepara os dados do SIM")
    p.add_argument("--sintetico", action="store_true", help="gera dados sintéticos para teste")
    p.add_argument("--local", action="store_true", help="não baixa nada; usa os arquivos em dados/brutos")

    p = sub.add_parser("avaliar", help="roda o experimento com o conjunto de teste")
    p.add_argument("--configs", help="ex.: C1,C2,C3a,C3b (padrão: todas)")
    p.add_argument("--limite", type=int, help="usa só as N primeiras perguntas")
    p.add_argument("--niveis", help="ex.: 1,2")
    p.add_argument("--novo", action="store_true", help="começa do zero (guarda os resultados anteriores)")

    sub.add_parser("relatorio", help="refaz o relatório a partir das respostas salvas")

    sub.add_parser("revisar", help="roda as SQLs de referência na base e gera uma planilha para conferir")

    p = sub.add_parser("perguntar", help="faz uma pergunta pelo terminal")
    p.add_argument("pergunta")
    p.add_argument("--config", default="C3a", choices=list(CONFIGURACOES))

    sub.add_parser("verificar", help="confere instalação, base, modelos e SQLs de referência")

    args = parser.parse_args(argv)
    cfg = carregar()
    comando = args.comando or "iniciar"
    if not hasattr(args, "sem_navegador"):
        args.sem_navegador, args.sem_menu = False, False
    funcoes = {"iniciar": cmd_iniciar, "demo": cmd_demo, "preparar": cmd_preparar, "avaliar": cmd_avaliar, "relatorio": cmd_relatorio,
               "perguntar": cmd_perguntar, "verificar": cmd_verificar, "revisar": cmd_revisar}
    return funcoes[comando](args, cfg)


if __name__ == "__main__":
    sys.exit(main())
