"""Monthly fee-only or product-included accounting by paid trip and actual payee ID."""

from math import ceil


def month_finance(settings, condition, completed, paid_trips, payees, product=0, maintenance=None):
    costs = settings.finance
    if maintenance is None:
        maintenance = settings.maintenance
    fee_income = completed * condition.fee
    rewards = paid_trips * condition.reward
    card = (fee_income + completed * product) * costs.card_rate
    payout = payees * costs.payout_fixed_yen + (rewards + completed * product) * costs.payout_rate
    accounts = payees * costs.monthly_yen_per_payee
    fixed = costs.server_yen + maintenance
    total = rewards + card + payout + accounts + fixed
    # Local scenario: extrapolate orders at observed trip/order ratio and payee count.
    unit_margin = ((fee_income - rewards - card - (rewards + completed * product) * costs.payout_rate)
                   / completed if completed else None)
    break_even = ceil((fixed + accounts + payees * costs.payout_fixed_yen) / unit_margin) if unit_margin and unit_margin > 0 else None
    required_fee = None
    if completed:
        required_fee = ceil((total - card + completed * product * costs.card_rate)
                            / (completed * (1 - costs.card_rate)))
    return {
        "product_yen": product, "maintenance_yen": maintenance, "monthly_completed": completed,
        "monthly_paid_trips": paid_trips, "monthly_payees": payees,
        "monthly_fee_income_yen": fee_income, "monthly_rewards_yen": rewards,
        "monthly_card_yen": card, "monthly_payout_yen": payout, "monthly_accounts_yen": accounts,
        "monthly_payment_cost_yen": card + payout + accounts, "monthly_fixed_yen": fixed,
        "monthly_balance_yen": fee_income - total,
        "cost_per_completed_yen": total / completed if completed else None,
        "break_even_monthly_completed": break_even, "required_fee_yen": required_fee,
        "subsidy_yen": max(0, total - fee_income),
    }
