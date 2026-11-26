"""Regras das campanhas do Marpe Star (bases/<ano>/campanhas/campanhas.csv).

Cada CODPROMO pode ter várias linhas (uma por produto/família participante); os itens
de todas as linhas somam juntos. Sem produto e sem família, vale o total comprado (pedido).

Períodos (MENSAL < TRIMESTRE < PERIODO):
- A pontuação é contada no MAIOR período marcado com SIM.
- A exigência mínima (QTDE/VALOR) tem que ser cumprida em CADA um dos MENORES períodos
  marcados dentro dele. Ex.: TRIMESTRE + MENSAL = comprar o mínimo em cada mês do trimestre.
- Trimestres são contados de 3 em 3 meses a partir de INICIO.
- MULTIPLOS = SIM: soma QUANTO VALE a cada período cumprido; NÃO: pontua uma única vez.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

import pandas as pd

MENSAL, TRIMESTRE, PERIODO = 1, 2, 3


@dataclass
class Campanha:
    codigo: str
    nome: str
    inicio: date
    final: date
    produtos: set[str] = field(default_factory=set)
    familias: set[str] = field(default_factory=set)
    qtde_min: float = 0.0
    valor_min: float = 0.0
    niveis: tuple[int, ...] = (PERIODO,)
    multiplos: bool = False
    vale: int = 0
    mecanica: str = ""

    def status(self, hoje: date) -> str:
        if hoje < self.inicio:
            return "futura"
        return "encerrada" if hoje > self.final else "ativa"


def _txt(v) -> str:
    return "" if v is None or (isinstance(v, float) and pd.isna(v)) else str(v).strip()


def _num(v) -> float:
    s = _txt(v).replace(".", "").replace(",", ".") if "," in _txt(v) else _txt(v)
    try:
        return float(s) if s else 0.0
    except ValueError:
        return 0.0


def _sim(v) -> bool:
    return _txt(v).upper() == "SIM"


def _data(v) -> date:
    return pd.to_datetime(_txt(v), dayfirst=True).date()


def _codigo(v) -> str:
    s = _txt(v)
    return re.sub(r"\.0+$", "", s)


def ler_campanhas(caminho: Path) -> list[Campanha]:
    if not caminho.exists():
        return []
    df = pd.read_csv(caminho, sep=";", encoding="latin-1", dtype=str)
    df.columns = [c.strip().upper() for c in df.columns]
    df = df[df["CODPROMO"].map(_txt) != ""]
    campanhas = []
    for cod, g in df.groupby(df["CODPROMO"].map(_txt), sort=False):
        r = g.iloc[0]
        niveis = tuple(n for n, col in ((MENSAL, "MENSAL"), (TRIMESTRE, "TRIMESTRE"), (PERIODO, "PERIODO"))
                       if _sim(r.get(col)))
        campanhas.append(Campanha(
            codigo=cod,
            nome=_txt(r["NOME"]),
            inicio=_data(r["INICIO"]),
            final=_data(r["FINAL"]),
            produtos={_codigo(v) for v in g["CODPRODUTO"] if _codigo(v)},
            familias={_codigo(v) for v in g["CODFAMILIA"] if _codigo(v)},
            qtde_min=max((_num(v) for v in g["QTDE"]), default=0.0),
            valor_min=max((_num(v) for v in g["VALOR"]), default=0.0),
            niveis=niveis or (PERIODO,),
            multiplos=_sim(r.get("MULTIPLOS")),
            vale=int(_num(r.get("QUANTO VALE"))),
            mecanica=_txt(r.get("MECANICA")),
        ))
    return campanhas


# ---------------------------------------------------------------- janelas de tempo
def _somar_meses(d: date, meses: int) -> date:
    total = d.year * 12 + d.month - 1 + meses
    ano, mes = divmod(total, 12)
    ultimo_dia = (date(ano + (mes + 1) // 12, (mes + 1) % 12 + 1, 1) - timedelta(days=1)).day
    return date(ano, mes + 1, min(d.day, ultimo_dia))


def janelas(nivel: int, inicio: date, final: date) -> list[tuple[date, date]]:
    if nivel == PERIODO:
        return [(inicio, final)]
    saida = []
    if nivel == MENSAL:
        atual = inicio
        while atual <= final:
            prox = _somar_meses(date(atual.year, atual.month, 1), 1)
            saida.append((atual, min(prox - timedelta(days=1), final)))
            atual = prox
        return saida
    k = 0
    while (ini := _somar_meses(inicio, 3 * k)) <= final:
        saida.append((ini, min(_somar_meses(inicio, 3 * (k + 1)) - timedelta(days=1), final)))
        k += 1
    return saida


# ---------------------------------------------------------------- apuração
@dataclass
class Etapa:
    inicio: date
    final: date
    qtde: float
    valor: float
    cumprida: bool


@dataclass
class Unidade:
    inicio: date
    final: date
    etapas: list[Etapa]
    cumprida: bool
    situacao: str  # cumprida | andamento | perdida | futura


@dataclass
class Resultado:
    campanha: Campanha
    unidades: list[Unidade]
    estrelas: int
    estrelas_max: int


def itens_da_campanha(camp: Campanha, compras: pd.DataFrame, familia_produto: dict[str, str]) -> pd.DataFrame:
    """compras: colunas DATA (date), CODPRODUTO, QTDE, VALOR já do cliente."""
    if compras.empty or not (camp.produtos or camp.familias):
        filtro = pd.Series(True, index=compras.index)
    else:
        filtro = compras["CODPRODUTO"].isin(camp.produtos)
        if camp.familias:
            filtro |= compras["CODPRODUTO"].map(familia_produto).isin(camp.familias)
    datas = compras["DATA"]
    return compras[filtro & (datas >= camp.inicio) & (datas <= camp.final)]


def _cumpre(camp: Campanha, qtde: float, valor: float) -> bool:
    if camp.qtde_min <= 0 and camp.valor_min <= 0:
        return qtde > 0
    return qtde >= camp.qtde_min and valor >= camp.valor_min


def apurar(camp: Campanha, compras: pd.DataFrame, familia_produto: dict[str, str], hoje: date) -> Resultado:
    itens = itens_da_campanha(camp, compras, familia_produto)
    contagem, exigencia = max(camp.niveis), min(camp.niveis)
    unidades = []
    for u_ini, u_fim in janelas(contagem, camp.inicio, camp.final):
        etapas = []
        for e_ini, e_fim in janelas(exigencia, u_ini, u_fim):
            sel = itens[(itens["DATA"] >= e_ini) & (itens["DATA"] <= e_fim)]
            qtde, valor = float(sel["QTDE"].sum()), float(sel["VALOR"].sum())
            etapas.append(Etapa(e_ini, e_fim, qtde, valor, _cumpre(camp, qtde, valor)))
        cumprida = all(e.cumprida for e in etapas)
        if cumprida:
            situacao = "cumprida"
        elif hoje < u_ini:
            situacao = "futura"
        elif hoje > u_fim or any(not e.cumprida and hoje > e.final for e in etapas):
            situacao = "perdida"
        else:
            situacao = "andamento"
        unidades.append(Unidade(u_ini, u_fim, etapas, cumprida, situacao))

    feitas = sum(u.cumprida for u in unidades)
    if camp.multiplos:
        estrelas, estrelas_max = camp.vale * feitas, camp.vale * len(unidades)
    else:
        estrelas, estrelas_max = (camp.vale if feitas else 0), camp.vale
    return Resultado(camp, unidades, estrelas, estrelas_max)


# ---------------------------------------------------------------- compras
def ler_produtos(caminho: Path) -> dict[str, dict[str, str]]:
    """CODPRODUTO -> {"nome", "familia" (CODFAMILIA), "nome_familia"}."""
    df = pd.read_csv(caminho, sep=";", encoding="latin-1", dtype=str,
                     usecols=["CODPRODUTO", "PRODUTO", "CODFAMILIA", "FAMILIA"])
    return {
        _codigo(r["CODPRODUTO"]): {"nome": _txt(r["PRODUTO"]), "familia": _codigo(r["CODFAMILIA"]),
                                   "nome_familia": _txt(r["FAMILIA"])}
        for r in df.to_dict("records") if _codigo(r["CODPRODUTO"])
    }


@dataclass
class GrupoParticipante:
    titulo: str
    produtos: list[tuple[str, str]]  # (CODPRODUTO, nome)


def produtos_participantes(camp: Campanha, catalogo: dict[str, dict[str, str]]) -> list[GrupoParticipante]:
    """Produtos da campanha agrupados: um grupo por família e um com os produtos avulsos."""
    grupos = []
    for fam in sorted(camp.familias):
        itens = sorted(((cod, p["nome"]) for cod, p in catalogo.items() if p["familia"] == fam), key=lambda x: x[1])
        nome = next((catalogo[c]["nome_familia"] for c, _ in itens if catalogo[c]["nome_familia"]), "")
        grupos.append(GrupoParticipante(f"Família {nome or fam}", itens))
    avulsos = sorted(
        ((cod, catalogo.get(cod, {}).get("nome") or f"Produto {cod}") for cod in camp.produtos
         if catalogo.get(cod, {}).get("familia") not in camp.familias),
        key=lambda x: x[1],
    )
    if avulsos:
        grupos.append(GrupoParticipante("Produtos", avulsos))
    return grupos


def arquivos_pedidos(pasta_bases: Path, inicio: date, final: date) -> list[Path]:
    arquivos = []
    for ano, mes in {(d.year, d.month) for d, _ in janelas(MENSAL, inicio, final)}:
        arq = pasta_bases / str(ano) / f"{mes:02d}" / "pedido_produto.csv"
        if arq.exists():
            arquivos.append(arq)
    return sorted(arquivos)


def ler_pedidos(arquivo: Path) -> pd.DataFrame:
    df = pd.read_csv(arquivo, sep=";", encoding="latin-1", dtype=str,
                     usecols=["CODCLIENTE", "DATA", "CODPRODUTO", "QTDE", "VALORVENDA", "SITUACAO"])
    df = df[df["SITUACAO"].fillna("").str.strip().str.lower() != "cancelado"]
    num = lambda s: pd.to_numeric(s.fillna("0").str.replace(".", "", regex=False)
                                  .str.replace(",", ".", regex=False), errors="coerce").fillna(0.0)
    return pd.DataFrame({
        "CODCLIENTE": df["CODCLIENTE"].fillna("").str.strip(),
        "DATA": pd.to_datetime(df["DATA"], dayfirst=True, errors="coerce").dt.date,
        "CODPRODUTO": df["CODPRODUTO"].fillna("").str.strip(),
        "QTDE": num(df["QTDE"]),
        "VALOR": num(df["VALORVENDA"]),
    }).dropna(subset=["DATA"])
