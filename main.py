"""
Exportador MongoDB Atlas -> Oracle OLAP (DarkAumigos)

Lê as coleções do Atlas:
    05_Feira_Clientes
    06_Feira_Produtos
    07_Feira_Pedidos
    concorrentes (opcional, se existir)

e gera um arquivo .sql com INSERTs compatíveis com o DDL Oracle:
    DIM_Produto, DIM_Tempo, DIM_Cliente, DIM_Filial,
    FATO_Venda, FATO_Concorrente

Variáveis de ambiente (.env):
    MONGODB_URI   = connection string do MongoDB Atlas
    MONGODB_DB    = nome do banco no Atlas (ex.: DarkAumigos)
    OUTPUT_SQL    = arquivo de saída (opcional)

Uso:
    pip install -r requirements.txt
    python main.py

Teste sem MongoDB, usando JSONs locais:
    python main.py --json-dir ./dados

O modo JSON espera:
    05_Feira_Clientes.json
    06_Feira_Produtos.json
    07_Feira_Pedidos.json
"""

from __future__ import annotations

import argparse
import json
import os
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from pymongo import MongoClient

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")


# ---------------------------------------------------------------------------
# Configuração
# ---------------------------------------------------------------------------

# Nomes reais das coleções no Atlas (banco DarkAumigos).
DEFAULT_COLLECTIONS = {
    "clientes": "05_Feira_Clientes",
    "produtos": "06_Feira_Produtos",
    "pedidos": "07_Feira_Pedidos",
    "concorrentes": "concorrentes",
}

DEFAULT_FILIAL_ID = 1
DEFAULT_FILIAL_NOME = "Feira Online"
DEFAULT_FILIAL_CIDADE = "Não informado"


# ---------------------------------------------------------------------------
# Utilidades
# ---------------------------------------------------------------------------

def sql_string(value: Any) -> str:
    """Converte um valor Python em literal SQL Oracle."""
    if value is None:
        return "NULL"

    text = str(value).replace("'", "''")
    return f"'{text}'"


def sql_number(value: Any) -> str:
    """Converte número para formato Oracle usando ponto decimal."""
    if value is None:
        return "NULL"

    decimal_value = Decimal(str(value)).quantize(
        Decimal("0.01"),
        rounding=ROUND_HALF_UP
    )

    # Remove zeros desnecessários sem trocar o ponto por vírgula.
    result = format(decimal_value, "f").rstrip("0").rstrip(".")

    return result if result else "0"


def sql_date(value: str) -> str:
    """Gera literal DATE Oracle."""
    date_obj = datetime.strptime(value, "%Y-%m-%d")
    return f"DATE '{date_obj:%Y-%m-%d}'"


def data_id(data: str) -> int:
    """Transforma YYYY-MM-DD em ID YYYYMMDD."""
    return int(datetime.strptime(data, "%Y-%m-%d").strftime("%Y%m%d"))


def quadrimestre(data: str) -> int:
    """
    Calcula o quadrimestre:
        1 = janeiro a abril
        2 = maio a agosto
        3 = setembro a dezembro
    """
    month = datetime.strptime(data, "%Y-%m-%d").month
    return ((month - 1) // 4) + 1


def normalizar_documentos(documentos: list[dict]) -> list[dict]:
    """Remove _id do MongoDB para evitar dependência do ObjectId."""
    resultado = []

    for documento in documentos:
        documento = dict(documento)
        documento.pop("_id", None)
        resultado.append(documento)

    return resultado


# ---------------------------------------------------------------------------
# Leitura
# ---------------------------------------------------------------------------

def carregar_json(caminho: Path) -> list[dict]:
    with caminho.open("r", encoding="utf-8") as arquivo:
        dados = json.load(arquivo)

    if not isinstance(dados, list):
        raise ValueError(f"O arquivo {caminho} deve conter uma lista JSON.")

    return dados


def carregar_do_mongo(uri: str, database_name: str) -> dict[str, list[dict]]:
    """
    Carrega os documentos diretamente do MongoDB Atlas.

    Os nomes das coleções podem ser alterados no dicionário
    DEFAULT_COLLECTIONS.
    """
    client = MongoClient(uri, serverSelectionTimeoutMS=10000)

    try:
        client.admin.command("ping")

        db = client[database_name]
        colecoes = set(db.list_collection_names())

        if not colecoes:
            raise RuntimeError(
                f"O banco '{database_name}' não possui coleções. "
                "Verifique MONGODB_DB no .env."
            )

        dados = {}

        for chave, nome_colecao in DEFAULT_COLLECTIONS.items():
            if nome_colecao in colecoes:
                documentos = normalizar_documentos(
                    list(db[nome_colecao].find({}))
                )
                dados[chave] = documentos
                print(
                    f"Coleção '{nome_colecao}' -> {chave}: "
                    f"{len(documentos)} documentos"
                )
            else:
                dados[chave] = []
                print(f"Coleção '{nome_colecao}' não encontrada (ok se opcional).")

        return dados

    finally:
        client.close()


def carregar_dados(args: argparse.Namespace) -> dict[str, list[dict]]:
    if args.json_dir:
        pasta = Path(args.json_dir)

        return {
            "clientes": carregar_json(pasta / "05_Feira_Clientes.json"),
            "produtos": carregar_json(pasta / "06_Feira_Produtos.json"),
            "pedidos": carregar_json(pasta / "07_Feira_Pedidos.json"),
            "concorrentes": (
                carregar_json(pasta / "08_Feira_concorrentes.json")
                if (pasta / "08_Feira_concorrentes.json").exists()
                else []
            ),
        }

    uri = os.getenv("MONGODB_URI")
    database_name = os.getenv("MONGODB_DB")

    if not uri:
        raise RuntimeError(
            "Defina a variável de ambiente MONGODB_URI."
        )

    if not database_name:
        raise RuntimeError(
            "Defina a variável de ambiente MONGODB_DB."
        )

    return carregar_do_mongo(uri, database_name)


# ---------------------------------------------------------------------------
# Transformações
# ---------------------------------------------------------------------------

def criar_mapa_categorias(produtos: list[dict]) -> dict[str, int]:
    """
    DIM_Produto.Categoria é NUMBER no DDL, mas o JSON possui texto.
    Cria um código numérico determinístico para cada categoria.
    """
    categorias = sorted(
        {
            str(produto.get("categoria"))
            for produto in produtos
            if produto.get("categoria") is not None
        }
    )

    return {categoria: indice for indice, categoria in enumerate(categorias, 1)}


def criar_mapa_estado_civil(clientes: list[dict]) -> dict[str, int]:
    """
    DIM_Cliente.Estado_Civil é NUMBER no DDL, mas o JSON possui texto.
    Cria um código numérico determinístico para cada estado civil.
    """
    estados = sorted(
        {
            str(cliente.get("estado_civil"))
            for cliente in clientes
            if cliente.get("estado_civil") is not None
        }
    )

    return {estado: indice for indice, estado in enumerate(estados, 1)}


def criar_dim_produto(
    produtos: list[dict],
    mapa_categorias: dict[str, int]
) -> list[str]:
    inserts = [
        "-- DIM_Produto"
    ]

    for produto in sorted(produtos, key=lambda x: x["id_produto"]):
        categoria = produto.get("categoria")

        inserts.append(
            "INSERT INTO DIM_Produto "
            "(ID_Produto, Categoria, Valor) VALUES "
            f"({int(produto['id_produto'])}, "
            f"{mapa_categorias.get(str(categoria), 'NULL')}, "
            f"{sql_number(produto.get('preco'))});"
        )

    return inserts


def criar_dim_cliente(
    clientes: list[dict],
    mapa_estado_civil: dict[str, int]
) -> list[str]:
    inserts = [
        "-- DIM_Cliente"
    ]

    for cliente in sorted(clientes, key=lambda x: x["id_cliente"]):
        estado = cliente.get("estado_civil")

        codigo_estado = (
            mapa_estado_civil.get(str(estado))
            if estado is not None
            else None
        )

        inserts.append(
            "INSERT INTO DIM_Cliente "
            "(ID_Cliente, Estado_Civil) VALUES "
            f"({int(cliente['id_cliente'])}, "
            f"{sql_number(codigo_estado)});"
        )

    return inserts


def criar_dim_tempo(pedidos: list[dict]) -> list[str]:
    datas = sorted(
        {
            pedido["data_pedido"]
            for pedido in pedidos
            if pedido.get("data_pedido")
        }
    )

    inserts = [
        "-- DIM_Tempo"
    ]

    for data in datas:
        inserts.append(
            "INSERT INTO DIM_Tempo "
            "(ID_Data, Ano, Quadrimestre) VALUES "
            f"({data_id(data)}, "
            f"{datetime.strptime(data, '%Y-%m-%d').year}, "
            f"{quadrimestre(data)});"
        )

    return inserts


def criar_dim_filial() -> list[str]:
    """
    O JSON fornecido não possui dados de filial, mas FATO_Venda exige
    ID_Filial NOT NULL e possui FK para DIM_Filial.

    Por isso é criada uma filial padrão configurável.
    """
    return [
        "-- DIM_Filial",
        "INSERT INTO DIM_Filial "
        "(ID_Filial, Nome, Cidade) VALUES "
        f"({DEFAULT_FILIAL_ID}, "
        f"{sql_string(DEFAULT_FILIAL_NOME)}, "
        f"{sql_string(DEFAULT_FILIAL_CIDADE)});",
    ]


def criar_fato_venda(pedidos: list[dict]) -> list[str]:
    """
    Cada item de um pedido vira uma linha em FATO_Venda.

    Valor = preco_unitario * quantidade

    ID_Venda é gerado sequencialmente porque o JSON possui ID do pedido,
    mas o DDL exige uma chave própria para cada linha da fato.
    """
    inserts = [
        "-- FATO_Venda"
    ]

    id_venda = 1

    for pedido in sorted(pedidos, key=lambda x: x["id_pedido"]):
        id_pedido = pedido["id_pedido"]
        id_cliente = pedido["id_cliente"]
        data = pedido["data_pedido"]

        for item in pedido.get("itens", []):
            quantidade = item.get("quantidade", 0)
            preco = item.get("preco_unitario", 0)

            valor = Decimal(str(preco)) * Decimal(str(quantidade))

            inserts.append(
                "INSERT INTO FATO_Venda "
                "(ID_Venda, ID_Produto, ID_Data, ID_Cliente, "
                "ID_Filial, Quantidade, Valor) VALUES "
                f"({id_venda}, "
                f"{int(item['id_produto'])}, "
                f"{data_id(data)}, "
                f"{int(id_cliente)}, "
                f"{DEFAULT_FILIAL_ID}, "
                f"{sql_number(quantidade)}, "
                f"{sql_number(valor)});"
            )

            id_venda += 1

    return inserts


def criar_fato_concorrente(
    concorrentes: list[dict],
    pedidos: list[dict]
) -> list[str]:
    """
    Gera FATO_Concorrente somente se existir a coleção concorrentes.

    Como o JSON de exemplo fornecido não possui uma coleção de concorrentes,
    normalmente esta seção ficará apenas como comentário.
    """
    if not concorrentes:
        return [
            "-- FATO_Concorrente",
            "-- Nenhuma coleção/documento de concorrentes foi encontrado.",
            "-- Nenhum INSERT foi gerado para FATO_Concorrente.",
        ]

    inserts = ["-- FATO_Concorrente"]

    for indice, concorrente in enumerate(concorrentes, 1):
        data = concorrente.get("data") or concorrente.get("data_pedido")

        if not data:
            raise ValueError(
                "Documento de concorrente sem campo de data."
            )

        ano = datetime.strptime(data, "%Y-%m-%d").year
        mes = datetime.strptime(data, "%Y-%m-%d").month

        inserts.append(
            "INSERT INTO FATO_Concorrente "
            "(ID_Concorrente, ID_Data, Ano, Mes) VALUES "
            f"({indice}, {data_id(data)}, {ano}, {mes});"
        )

    return inserts


# ---------------------------------------------------------------------------
# Validação
# ---------------------------------------------------------------------------

def validar_chaves(
    clientes: list[dict],
    produtos: list[dict],
    pedidos: list[dict]
) -> None:
    ids_clientes = {int(x["id_cliente"]) for x in clientes}
    ids_produtos = {int(x["id_produto"]) for x in produtos}

    erros = []

    for pedido in pedidos:
        cliente = int(pedido["id_cliente"])

        if cliente not in ids_clientes:
            erros.append(
                f"Pedido {pedido['id_pedido']} referencia cliente inexistente "
                f"{cliente}."
            )

        for item in pedido.get("itens", []):
            produto = int(item["id_produto"])

            if produto not in ids_produtos:
                erros.append(
                    f"Pedido {pedido['id_pedido']} referencia produto "
                    f"inexistente {produto}."
                )

    if erros:
        raise ValueError(
            "Foram encontradas referências inválidas:\n"
            + "\n".join(erros[:20])
        )


# ---------------------------------------------------------------------------
# Geração do SQL
# ---------------------------------------------------------------------------

def gerar_sql(dados: dict[str, list[dict]]) -> str:
    clientes = dados["clientes"]
    produtos = dados["produtos"]
    pedidos = dados["pedidos"]
    concorrentes = dados.get("concorrentes", [])

    validar_chaves(clientes, produtos, pedidos)

    mapa_categorias = criar_mapa_categorias(produtos)
    mapa_estado_civil = criar_mapa_estado_civil(clientes)

    linhas = [
        "-- ============================================================",
        "-- CARGA DE DADOS - MONGODB ATLAS -> ORACLE OLAP",
        "-- Gerado automaticamente pelo script Python",
        "-- ============================================================",
        "",
        "-- A ordem abaixo respeita as chaves estrangeiras do DDL.",
        "",
    ]

    # Dimensões primeiro.
    linhas.extend(criar_dim_produto(produtos, mapa_categorias))
    linhas.append("")

    linhas.extend(criar_dim_tempo(pedidos))
    linhas.append("")

    linhas.extend(criar_dim_cliente(clientes, mapa_estado_civil))
    linhas.append("")

    linhas.extend(criar_dim_filial())
    linhas.append("")

    # Fatos depois.
    linhas.extend(criar_fato_venda(pedidos))
    linhas.append("")

    linhas.extend(criar_fato_concorrente(concorrentes, pedidos))
    linhas.append("")

    linhas.extend([
        "COMMIT;",
        "",
        "-- ============================================================",
        "-- FIM DA CARGA",
        "-- ============================================================",
    ])

    return "\n".join(linhas)


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(
        description="Converte dados MongoDB Atlas em INSERTs Oracle."
    )

    parser.add_argument(
        "--json-dir",
        help=(
            "Diretório contendo os 3 JSONs de exemplo. "
            "Se omitido, conecta ao MongoDB Atlas."
        ),
    )

    parser.add_argument(
        "--output",
        default=os.getenv("OUTPUT_SQL", "carga_oracle.sql"),
        help="Arquivo SQL de saída.",
    )

    args = parser.parse_args()

    dados = carregar_dados(args)

    sql = gerar_sql(dados)

    caminho_saida = Path(args.output)
    caminho_saida.parent.mkdir(parents=True, exist_ok=True)
    caminho_saida.write_text(sql, encoding="utf-8")

    quantidade_itens = sum(
        len(pedido.get("itens", []))
        for pedido in dados["pedidos"]
    )

    print("Conversão concluída!")
    print(f"Clientes:     {len(dados['clientes'])}")
    print(f"Produtos:     {len(dados['produtos'])}")
    print(f"Pedidos:      {len(dados['pedidos'])}")
    print(f"Itens/vendas: {quantidade_itens}")
    print(f"SQL gerado:   {caminho_saida.resolve()}")

    # Legenda dos códigos numéricos (Categoria / Estado_Civil no DDL são NUMBER).
    mapa_categorias = criar_mapa_categorias(dados["produtos"])
    mapa_estado_civil = criar_mapa_estado_civil(dados["clientes"])

    if mapa_categorias:
        print("\nMapa Categoria (texto -> número):")
        for texto, codigo in mapa_categorias.items():
            print(f"  {codigo}: {texto}")

    if mapa_estado_civil:
        print("\nMapa Estado_Civil (texto -> número):")
        for texto, codigo in mapa_estado_civil.items():
            print(f"  {codigo}: {texto}")


if __name__ == "__main__":
    main()
