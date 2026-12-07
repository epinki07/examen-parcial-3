from __future__ import annotations

from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

from .auth import require_permission
from .errors import ValidationError
from .models import (
    Account,
    FinancialPoint,
    FinancialSeries,
    Session,
    Transaction,
    TransactionType,
)
from .store import Store


def get_account_for_session(
    store: Store,
    session: Session,
    account_id: str,
) -> Account:
    require_permission(session, "accounts.read")
    account = store.get_account(account_id)
    # TODO EXAMEN 1: inexistente, inactiva o de otra empresa reciben el mismo
    # mensaje, así no se puede saber si la cuenta existe ni de quién es.
    if (
        account is None
        or not account.is_active
        or account.company_id != session.company_id
    ):
        raise ValidationError("Cuenta no disponible")
    return account


def build_financial_series(
    store: Store,
    session: Session,
    account_id: str,
    from_date: date,
    to_date: date,
) -> FinancialSeries:
    require_permission(session, "transactions.read")
    if from_date > to_date:
        raise ValidationError("El período no es válido")

    account = get_account_for_session(store, session, account_id)
    # TODO EXAMEN 2: solo cuentan los movimientos activos.
    transactions = [t for t in store.list_transactions(account.id) if t.is_active]

    opening_balance = account.opening_balance
    by_day: dict[date, dict[str, Decimal]] = defaultdict(
        lambda: {"income": Decimal("0.00"), "expense": Decimal("0.00")}
    )

    for transaction in transactions:
        if transaction.transaction_date < from_date:
            # Lo anterior al período ya forma parte del saldo inicial.
            if transaction.transaction_type == "INCOME":
                opening_balance += transaction.amount
            else:
                opening_balance -= transaction.amount
        elif transaction.transaction_date <= to_date:
            bucket = by_day[transaction.transaction_date]
            if transaction.transaction_type == "INCOME":
                bucket["income"] += transaction.amount
            else:
                bucket["expense"] += transaction.amount
        # Lo posterior a to_date no participa.

    balance = opening_balance
    points: list[FinancialPoint] = []
    # Cada día del período aparece una vez (ambos extremos), haya o no movimientos.
    for offset in range((to_date - from_date).days + 1):
        current_date = from_date + timedelta(days=offset)
        income = by_day[current_date]["income"]
        expense = by_day[current_date]["expense"]
        net = income - expense
        balance += net
        points.append(
            FinancialPoint(
                date=current_date,
                total_income=income,
                total_expense=expense,
                net=net,
                balance=balance,
            )
        )

    return FinancialSeries(
        account=account,
        from_date=from_date,
        to_date=to_date,
        opening_balance=opening_balance,
        closing_balance=balance,
        points=tuple(points),
    )


def create_transaction(
    store: Store,
    session: Session,
    *,
    account_id: str,
    transaction_date: date,
    transaction_type: str,
    amount_text: str,
    idempotency_key: str,
) -> Transaction:
    require_permission(session, "transactions.write")
    account = get_account_for_session(store, session, account_id)

    normalized_type = transaction_type.upper()
    if normalized_type not in {"INCOME", "EXPENSE"}:
        raise ValidationError("Tipo de movimiento inválido")

    try:
        amount = Decimal(amount_text)
    except InvalidOperation as error:
        raise ValidationError("Importe inválido") from error

    if amount <= 0 or amount.as_tuple().exponent < -2:
        raise ValidationError("El importe debe ser positivo y tener máximo dos decimales")
    if not idempotency_key.strip():
        raise ValidationError("La llave de idempotencia es obligatoria")

    return store.create_transaction(
        account_id=account.id,
        transaction_date=transaction_date,
        transaction_type=normalized_type,  # type: ignore[arg-type]
        amount=amount,
        idempotency_key=idempotency_key.strip(),
    )
