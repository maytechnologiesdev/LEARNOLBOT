"""AI cost vs revenue per Pro learner (spec N0 item 3). Stdlib only. YOU supply the prices: they change, so none are built in.

    python tools/ai_cost_model.py --in-usd-per-m 0.30 --out-usd-per-m 2.50 --ngn-per-usd 1500

Find the current per-million-token prices for your chosen model at https://ai.google.dev/pricing and today's exchange rate.
Token counts are assumptions: replace them with the averages you measure from ai_usage logs after the pilot."""
from __future__ import annotations

import argparse

PRO_PRICE_NGN, PRO_MONTHS = 500.0, 3            # N500 for three calendar months (spec N5)


def cost_per_call_ngn(in_tokens: int, out_tokens: int, in_usd_per_m: float, out_usd_per_m: float, ngn_per_usd: float) -> float:
    return (in_tokens * in_usd_per_m + out_tokens * out_usd_per_m) / 1_000_000 * ngn_per_usd


def model(in_tokens, out_tokens, in_usd_per_m, out_usd_per_m, ngn_per_usd, daily_cap, usage_share=1.0, share_of_revenue=0.30):
    """Returns monthly revenue, worst-case and expected AI cost per Pro learner, and the highest daily cap that stays within budget."""
    revenue = PRO_PRICE_NGN / PRO_MONTHS
    per_call = cost_per_call_ngn(in_tokens, out_tokens, in_usd_per_m, out_usd_per_m, ngn_per_usd)
    worst = per_call * daily_cap * 30                       # every learner uses the full cap every day
    budget = revenue * share_of_revenue
    return {"revenue_per_month_ngn": revenue, "cost_per_call_ngn": per_call, "worst_case_per_month_ngn": worst,
            "expected_per_month_ngn": worst * usage_share, "budget_per_month_ngn": budget,
            "worst_case_share": worst / revenue if revenue else 0.0,
            "max_daily_cap_in_budget": int(budget / (per_call * 30)) if per_call > 0 else 10**9}


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--in-usd-per-m", type=float, required=True, help="USD per 1M INPUT tokens for your model")
    p.add_argument("--out-usd-per-m", type=float, required=True, help="USD per 1M OUTPUT tokens for your model")
    p.add_argument("--ngn-per-usd", type=float, required=True, help="today's exchange rate")
    p.add_argument("--in-tokens", type=int, default=900, help="average input tokens per AI call (assumption)")
    p.add_argument("--out-tokens", type=int, default=350, help="average output tokens per AI call (assumption)")
    p.add_argument("--daily-cap", type=int, default=20, help="ai_daily_call_cap_pro (default 20)")
    p.add_argument("--usage-share", type=float, default=0.25, help="average share of the cap a Pro learner really uses")
    p.add_argument("--budget-share", type=float, default=0.30, help="share of revenue you accept to spend on AI")
    a = p.parse_args()
    r = model(a.in_tokens, a.out_tokens, a.in_usd_per_m, a.out_usd_per_m, a.ngn_per_usd, a.daily_cap, a.usage_share, a.budget_share)
    print(f"Revenue per Pro learner per month : N{r['revenue_per_month_ngn']:.0f}")
    print(f"AI cost per call                  : N{r['cost_per_call_ngn']:.2f}")
    print(f"Worst case (full cap, every day)  : N{r['worst_case_per_month_ngn']:.0f}  ({r['worst_case_share']:.0%} of revenue)")
    print(f"Expected at {a.usage_share:.0%} of the cap       : N{r['expected_per_month_ngn']:.0f}")
    print(f"Budget at {a.budget_share:.0%} of revenue      : N{r['budget_per_month_ngn']:.0f}")
    print(f"Highest daily cap inside the budget (worst case): {r['max_daily_cap_in_budget']}  -> set ai_daily_call_cap_pro to this or lower")


if __name__ == "__main__":
    main()
