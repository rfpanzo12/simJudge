"""SimJudge: Data Agent e Judge para perguntas sobre o SIM (residentes em SC).

Protótipo de text-to-SQL com verificação crítica. O Data Agent escreve a
consulta e o Judge a confere em duas camadas antes da entrega.

Módulos:
    config: configuração e caminhos.
    dados, sintetico, cid10: preparação da base DuckDB.
    banco: acesso somente leitura e execução das consultas.
    exemplos: conjuntos de perguntas e escolha dos exemplos.
    agentes: Data Agent, Judge e revisão própria.
    camada1: checagens determinísticas do Judge.
    grafo: grafo de estados que liga os agentes.
    llm: cliente do Ollama com cache.
    avaliacao: experimento, métricas e relatórios.
    servidor: demonstração no navegador.
    __main__: linha de comando.

Attributes:
    __version__: Versão do protótipo.
"""

__version__ = "1.0.0"
