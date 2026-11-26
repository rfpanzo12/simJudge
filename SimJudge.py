"""Ponto de entrada do executável (PyInstaller) e atalho para rodar sem ``-m``.

No executável, a janela espera um Enter antes de fechar quando houve erro ou
quando um comando foi passado, para que a mensagem possa ser lida.
"""

import multiprocessing
import sys
import traceback


def _executar() -> int:
    """Roda a interface de linha de comando do SimJudge.

    Returns:
        Código de saída devolvido por `simjudge.__main__.main`.
    """
    from simjudge.__main__ import main

    return main()


if __name__ == "__main__":
    multiprocessing.freeze_support()
    congelado = getattr(sys, "frozen", False)
    try:
        codigo = _executar()
    except KeyboardInterrupt:
        codigo = 0
    except Exception:  # noqa: BLE001 (mostra o erro antes de a janela fechar)
        traceback.print_exc()
        codigo = 1
    if congelado and (codigo != 0 or len(sys.argv) > 1):
        try:
            input("\nAperte Enter para fechar.")
        except EOFError:
            pass
    sys.exit(codigo)
