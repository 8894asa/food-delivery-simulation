"""完了件数と外部入力の月間振込実人数に基づく収支。"""

from decimal import ROUND_CEILING, Decimal

from ..errand_config import FinanceConfig


def monthly_finance(
    config: FinanceConfig, *, projected_completed: Decimal, fee: int, reward: int,
    payees: int, maintenance: float, settlement: str,
) -> dict:
    # 商品代の一括決済では預かり金として同額を配達員に立替精算する。
    product = Decimal(str(config.product_yen)) if settlement == "including-product" else Decimal(0)
    card_rate = Decimal(str(config.card_rate))
    payout_rate = Decimal(str(config.payout_rate))
    payout_per_order = reward + product
    card_per_order = (fee + product) * card_rate
    payout_per_order_fee = payout_per_order * payout_rate
    unit_margin = fee - reward - card_per_order - payout_per_order_fee

    operating_fixed = Decimal(str(config.server_yen)) + Decimal(str(maintenance))
    fixed_per_payee = Decimal(str(config.monthly_yen_per_payee)) + Decimal(str(config.payout_fixed_yen))
    fixed_with_payees = operating_fixed + payees * fixed_per_payee
    break_even = None
    if unit_margin > 0:
        required = int((fixed_with_payees / unit_margin).to_integral_value(rounding=ROUND_CEILING))
        break_even = max(payees, required)
    elif unit_margin == 0 and fixed_with_payees == 0:
        break_even = payees

    active_payees = payees if projected_completed else 0
    service_revenue = projected_completed * fee
    card_fees = projected_completed * card_per_order
    payout_fees = active_payees * Decimal(str(config.payout_fixed_yen)) + projected_completed * payout_per_order_fee
    participant_fees = active_payees * Decimal(str(config.monthly_yen_per_payee))
    rewards = projected_completed * reward
    balance = service_revenue - rewards - card_fees - payout_fees - participant_fees - operating_fixed
    feasible = projected_completed == 0 or projected_completed >= payees
    return {
        "settlement": settlement,
        "maintenance_yen": maintenance,
        "assumed_monthly_payees": payees,
        "payees_charged_in_projection": active_payees,
        "payee_assumption_feasible_at_projected_volume": feasible,
        "monthly_completed_projection": float(projected_completed),
        "monthly_service_revenue_yen": float(service_revenue),
        "monthly_card_fees_yen": float(card_fees),
        "monthly_rewards_yen": float(rewards),
        "monthly_payout_fees_yen": float(payout_fees),
        "monthly_payee_account_fees_yen": float(participant_fees),
        "monthly_server_yen": config.server_yen,
        "margin_per_completed_yen": float(unit_margin),
        "break_even_monthly_completed": break_even,
        "monthly_balance_yen": float(balance),
        "nonnegative_with_feasible_payees": feasible and balance >= 0,
    }
