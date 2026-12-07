"""Pruebas propias (TODO EXAMEN 5).

Cada una revisa algo que las pruebas visibles no cubren.
"""

from decimal import Decimal

from fastapi.testclient import TestClient

from app.store import store

from .conftest import graphql


SERIES = """
query Series($accountId: ID!, $fromDate: Date!, $toDate: Date!) {
  accountFinancialSeries(accountId: $accountId, fromDate: $fromDate, toDate: $toDate) {
    openingBalance
    closingBalance
    points { date totalIncome totalExpense net balance }
  }
}
"""

CREATE = """
mutation Create($input: CreateTransactionInput!) {
  createTransaction(input: $input) { id amount }
}
"""


def bank_input(key: str, amount: str) -> dict:
    return {
        "accountId": "account-a-bank",
        "transactionDate": "2026-11-05",
        "transactionType": "EXPENSE",
        "amount": amount,
        "idempotencyKey": key,
    }


def test_single_day_on_inactive_date_ignores_inactive_and_later_movements(
    client: TestClient,
) -> None:
    # Período de un solo día (el 3 de nov), que solo tiene el movimiento
    # inactivo de 9,999. El 4 de nov hay un ingreso que no debe entrar.
    payload = graphql(
        client,
        "admin-empresa-a",
        SERIES,
        {"accountId": "account-a-bank", "fromDate": "2026-11-03", "toDate": "2026-11-03"},
    )
    assert "errors" not in payload
    series = payload["data"]["accountFinancialSeries"]

    # 1000 base + 200 (31-oct) + 300 (1-nov) - 100 (2-nov)
    assert series["openingBalance"] == "1400.00"
    assert series["points"] == [
        {"date": "2026-11-03", "totalIncome": "0.00", "totalExpense": "0.00", "net": "0.00", "balance": "1400.00"},
    ]
    assert series["closingBalance"] == series["points"][-1]["balance"]

    # Invariante general: cierre = apertura + suma de net del período.
    total_net = sum(Decimal(p["net"]) for p in series["points"])
    assert Decimal(series["openingBalance"]) + total_net == Decimal(series["closingBalance"])


def test_company_a_cannot_write_into_company_b_account(client: TestClient) -> None:
    # Ana tiene transactions.write, pero solo en Empresa A. La mutación sobre
    # la cuenta de B debe fallar igual que la consulta y no crear nada.
    before = len(store.transactions)
    payload = graphql(
        client,
        "admin-empresa-a",
        CREATE,
        {
            "input": {
                "accountId": "account-b-private",
                "transactionDate": "2026-11-05",
                "transactionType": "EXPENSE",
                "amount": "1.00",
                "idempotencyKey": "intruso-001",
            }
        },
    )
    assert payload["data"] is None
    assert payload["errors"][0]["message"] == "Cuenta no disponible"
    assert "Cuenta privada" not in str(payload)
    assert len(store.transactions) == before

    # Un token sin permisos financieros recibe "Permiso insuficiente".
    denied = graphql(
        client,
        "sin-lectura-empresa-a",
        SERIES,
        {"accountId": "account-a-bank", "fromDate": "2026-11-01", "toDate": "2026-11-07"},
    )
    assert denied["errors"][0]["message"] == "Permiso insuficiente"


def test_same_key_with_equivalent_amount_is_same_operation_and_new_key_creates_row(
    client: TestClient,
) -> None:
    first = graphql(client, "admin-empresa-a", CREATE, {"input": bank_input("k-1", "40.00")})
    # "40" y "40.00" son el mismo importe como Decimal: es un reintento.
    retry = graphql(client, "admin-empresa-a", CREATE, {"input": bank_input("k-1", "40")})
    # Mismos datos con otra llave es un movimiento legítimo distinto.
    other = graphql(client, "admin-empresa-a", CREATE, {"input": bank_input("k-2", "40.00")})

    assert "errors" not in first and "errors" not in retry and "errors" not in other
    first_id = first["data"]["createTransaction"]["id"]
    assert retry["data"]["createTransaction"]["id"] == first_id
    assert other["data"]["createTransaction"]["id"] != first_id
    assert sum(t.idempotency_key in {"k-1", "k-2"} for t in store.transactions) == 2

    # El saldo refleja dos egresos de 40, no tres.
    series = graphql(
        client,
        "admin-empresa-a",
        SERIES,
        {"accountId": "account-a-bank", "fromDate": "2026-11-05", "toDate": "2026-11-05"},
    )["data"]["accountFinancialSeries"]
    assert series["points"][0]["totalExpense"] == "80.00"
    assert series["closingBalance"] == "1370.00"
