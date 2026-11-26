"""Leitura dos conjuntos de perguntas e escolha dos exemplos para o prompt.

Os exemplos vêm do conjunto de desenvolvimento e são escolhidos pela
similaridade do cosseno entre embeddings do BGE-M3. Se o Ollama não estiver
disponível, a escolha usa a sobreposição de palavras.

Attributes:
    PARADAS: Palavras ignoradas na similaridade por palavras.
"""

from __future__ import annotations

import csv
import hashlib
import json
import math
import re
import unicodedata
from pathlib import Path

from .llm import ErroLLM


def ler_perguntas(caminho: Path) -> list[dict]:
    """Lê um conjunto de perguntas em CSV.

    O arquivo usa ``;`` como separador e tem as colunas
    ``id;nivel;pergunta;sql;ordenado``. Linhas sem pergunta são ignoradas.

    Args:
        caminho: Arquivo CSV, em UTF-8 (com ou sem BOM).

    Returns:
        Um dicionário por pergunta, com ``id``, ``nivel`` (int), ``pergunta``,
        ``sql`` e ``ordenado`` (bool, se a ordem das linhas importa).
    """
    with open(caminho, encoding="utf-8-sig", newline="") as f:
        leitor = csv.DictReader(f, delimiter=";")
        itens = []
        for linha in leitor:
            if not (linha.get("pergunta") or "").strip():
                continue
            itens.append({
                "id": (linha.get("id") or "").strip(),
                "nivel": int((linha.get("nivel") or "0").strip() or 0),
                "pergunta": linha["pergunta"].strip(),
                "sql": (linha.get("sql") or "").strip(),
                "ordenado": (linha.get("ordenado") or "0").strip() in ("1", "sim", "true"),
            })
    return itens


PARADAS = set("a o as os de da do das dos em no na nos nas e que qual quais quantos quantas por para com um uma houve foi foram cada entre".split())


def _tokens(texto: str) -> set[str]:
    """Separa as palavras de um texto para a similaridade por palavras.

    Args:
        texto: Texto original.

    Returns:
        Palavras sem acento, em minúsculas, sem as de `PARADAS` e sem as de uma
        letra.
    """
    t = "".join(c for c in unicodedata.normalize("NFD", texto.lower()) if unicodedata.category(c) != "Mn")
    return {p for p in re.findall(r"[a-z0-9]+", t) if p not in PARADAS and len(p) > 1}


def _cosseno(u: list[float], v: list[float]) -> float:
    """Calcula a similaridade do cosseno entre dois vetores.

    Args:
        u: Primeiro vetor.
        v: Segundo vetor.

    Returns:
        O cosseno do ângulo entre os vetores.
    """
    nu = math.sqrt(sum(x * x for x in u)) or 1.0
    nv = math.sqrt(sum(x * x for x in v)) or 1.0
    return sum(a * b for a, b in zip(u, v)) / (nu * nv)


class Recuperador:
    """Escolhe os exemplos de desenvolvimento mais parecidos com a pergunta.

    Os embeddings dos exemplos são calculados uma vez e guardados num arquivo,
    junto com uma assinatura do modelo e dos textos. Se o Ollama estiver fora do
    ar ao abrir, o recuperador usa palavras e volta a tentar os embeddings a cada
    busca.

    Attributes:
        exemplos: Perguntas de desenvolvimento, com a SQL.
        cliente: Cliente com o método ``embeddings``, ou None.
        modelo: Modelo de embeddings.
        cache: Arquivo JSON com os vetores dos exemplos, ou None.
        vetores: Vetores dos exemplos, ou None no modo por palavras.
        modo: ``"embeddings"`` ou ``"lexical"``.
        aviso: Explicação de por que os embeddings não estão em uso, ou None.
    """

    def __init__(self, exemplos: list[dict], cliente=None, modelo: str = "bge-m3", cache: Path | None = None):
        """Prepara o recuperador e tenta calcular os embeddings dos exemplos.

        Args:
            exemplos: Perguntas de desenvolvimento.
            cliente: Cliente do Ollama. None usa só a similaridade por palavras.
            modelo: Modelo de embeddings.
            cache: Arquivo onde guardar os vetores dos exemplos.
        """
        self.exemplos = exemplos
        self.cliente = cliente
        self.modelo = modelo
        self.cache = cache
        self.vetores: list[list[float]] | None = None
        self.modo = "lexical"
        self.aviso: str | None = None
        if cliente is not None and exemplos:
            try:
                self.vetores = self._vetores_dos_exemplos()
                self.modo = "embeddings"
            except ErroLLM as e:
                self.aviso = f"Embeddings indisponíveis ({e}); usando similaridade por palavras."

    def _vetores_dos_exemplos(self) -> list[list[float]]:
        """Obtém os embeddings dos exemplos, do cache ou do Ollama.

        O cache só vale se a assinatura (modelo e textos) for a mesma.

        Returns:
            Um vetor por exemplo.

        Raises:
            ErroLLM: Se for preciso calcular os vetores e o Ollama falhar.
        """
        textos = [e["pergunta"] for e in self.exemplos]
        assinatura = hashlib.sha256(json.dumps([self.modelo, textos], ensure_ascii=False).encode()).hexdigest()
        if self.cache and self.cache.exists():
            try:
                dados = json.loads(self.cache.read_text(encoding="utf-8"))
                if dados.get("assinatura") == assinatura:
                    return dados["vetores"]
            except (json.JSONDecodeError, KeyError):
                pass
        vetores = self.cliente.embeddings(self.modelo, textos)
        if self.cache:
            self.cache.parent.mkdir(parents=True, exist_ok=True)
            self.cache.write_text(json.dumps({"assinatura": assinatura, "vetores": vetores}), encoding="utf-8")
        return vetores

    def buscar(self, pergunta: str, n: int = 3) -> list[dict]:
        """Devolve os exemplos mais parecidos com a pergunta.

        Empates ficam na ordem do arquivo. Se os embeddings falharem na hora, a
        busca usa palavras.

        Args:
            pergunta: Pergunta em português.
            n: Quantos exemplos devolver.

        Returns:
            Cópias dos exemplos escolhidos, cada uma com a chave ``similaridade``.
        """
        if not self.exemplos or n <= 0:
            return []
        if self.vetores is None and self.cliente is not None:
            try:  # o Ollama pode ter sido aberto depois
                self.vetores = self._vetores_dos_exemplos()
                self.modo, self.aviso = "embeddings", None
            except ErroLLM:
                pass
        if self.vetores is not None:
            try:
                v = self.cliente.embeddings(self.modelo, [pergunta])[0]
                notas = [_cosseno(v, u) for u in self.vetores]
            except ErroLLM:
                notas = self._notas_lexicais(pergunta)
        else:
            notas = self._notas_lexicais(pergunta)
        ordem = sorted(range(len(self.exemplos)), key=lambda i: (-notas[i], i))
        escolhidos = []
        for i in ordem[:n]:
            ex = dict(self.exemplos[i])
            ex["similaridade"] = round(notas[i], 3)
            escolhidos.append(ex)
        return escolhidos

    def _notas_lexicais(self, pergunta: str) -> list[float]:
        """Calcula a similaridade por palavras (índice de Jaccard).

        Args:
            pergunta: Pergunta em português.

        Returns:
            Uma nota por exemplo, de 0 a 1.
        """
        q = _tokens(pergunta)
        notas = []
        for e in self.exemplos:
            t = _tokens(e["pergunta"])
            notas.append(len(q & t) / (len(q | t) or 1))
        return notas
