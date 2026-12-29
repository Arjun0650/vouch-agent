"""Deterministic Pandas-based financial, customer, and project intelligence."""

from __future__ import annotations

from typing import Any, Dict, List

import pandas as pd


def profit_and_loss_summary(frame: pd.DataFrame, type_col: str = "type", amount_col: str = "amount") -> Dict[str, Any]:
    """Compute revenue, expenses, and net profit from a DataFrame."""
    if frame.empty or type_col not in frame.columns or amount_col not in frame.columns:
        return {"revenue": 0.0, "expenses": 0.0, "net_profit": 0.0, "margin_pct": None}

    df = frame.copy()
    df[amount_col] = pd.to_numeric(df[amount_col], errors="coerce")
    df = df.dropna(subset=[amount_col])
    kinds = df[type_col].astype(str).str.lower().str.strip()

    revenue = float(df.loc[kinds.isin({"income", "revenue", "sales"}), amount_col].sum())
    expenses = float(df.loc[kinds.isin({"expense", "expenses", "cost", "purchase"}), amount_col].sum())
    net_profit = round(revenue - expenses, 2)
    margin_pct = round((net_profit / revenue) * 100.0, 2) if revenue > 0 else None
    return {
        "revenue": round(revenue, 2),
        "expenses": round(expenses, 2),
        "net_profit": net_profit,
        "margin_pct": margin_pct,
    }


def customer_concentration(
    frame: pd.DataFrame, customer_col: str = "customer", amount_col: str = "amount", top_n: int = 5
) -> List[Dict[str, Any]]:
    """Rank top customers/vendors and compute share of total spend/revenue."""
    if frame.empty or customer_col not in frame.columns or amount_col not in frame.columns:
        return []

    df = frame.copy()
    df[amount_col] = pd.to_numeric(df[amount_col], errors="coerce")
    df = df.dropna(subset=[amount_col, customer_col])
    total = float(df[amount_col].sum())
    if total == 0:
        return []

    grouped = (
        df.groupby(customer_col, as_index=False)[amount_col]
        .sum()
        .sort_values(by=amount_col, ascending=False)
        .head(top_n)
    )
    return [
        {
            "entity": str(row[customer_col]),
            "amount": round(float(row[amount_col]), 2),
            "share_pct": round((float(row[amount_col]) / total) * 100.0, 2),
        }
        for _, row in grouped.iterrows()
    ]


def quotation_variance(
    frame: pd.DataFrame, quoted_col: str = "quoted_amount", actual_col: str = "actual_amount"
) -> Dict[str, Any]:
    """Compare quoted vs actual amounts across projects/quotations."""
    if frame.empty or quoted_col not in frame.columns or actual_col not in frame.columns:
        return {"quoted_total": 0.0, "actual_total": 0.0, "variance": 0.0, "variance_pct": None}

    q = pd.to_numeric(frame[quoted_col], errors="coerce").dropna()
    a = pd.to_numeric(frame[actual_col], errors="coerce").dropna()
    quoted_total = float(q.sum())
    actual_total = float(a.sum())
    variance = round(actual_total - quoted_total, 2)
    variance_pct = round((variance / quoted_total) * 100.0, 2) if quoted_total > 0 else None
    return {
        "quoted_total": round(quoted_total, 2),
        "actual_total": round(actual_total, 2),
        "variance": variance,
        "variance_pct": variance_pct,
    }


def estimate_project_costs(
    labour: float = 0.0,
    materials: float = 0.0,
    transportation: float = 0.0,
    equipment: float = 0.0,
    overhead: float = 0.0,
    contingency_pct: float = 10.0,
) -> Dict[str, float]:
    """Deterministic project cost breakdown with contingency."""
    base_cost = float(labour) + float(materials) + float(transportation) + float(equipment) + float(overhead)
    contingency = round(base_cost * (float(contingency_pct) / 100.0), 2)
    total_estimated = round(base_cost + contingency, 2)
    return {
        "base_cost": round(base_cost, 2),
        "contingency": contingency,
        "total_estimated_cost": total_estimated,
    }


def project_feasibility(
    estimated_cost: float,
    quoted_price: float,
    working_capital_available: float,
    min_margin_pct: float = 15.0,
) -> Dict[str, Any]:
    """Evaluate project acceptance feasibility, margin, and working-capital coverage."""
    est = float(estimated_cost)
    quote = float(quoted_price)
    wc = float(working_capital_available)
    projected_profit = round(quote - est, 2)
    margin_pct = round((projected_profit / quote) * 100.0, 2) if quote > 0 else 0.0
    wc_sufficient = wc >= est
    recommended = margin_pct >= float(min_margin_pct) and wc_sufficient
    return {
        "projected_profit": projected_profit,
        "margin_pct": margin_pct,
        "working_capital_sufficient": wc_sufficient,
        "recommended": recommended,
    }


def customer_payment_reliability(
    frame: pd.DataFrame,
    customer_col: str = "customer",
    days_overdue_col: str = "days_overdue",
) -> List[Dict[str, Any]]:
    """Summarize customer payment reliability from overdue-days data."""
    if frame.empty or customer_col not in frame.columns or days_overdue_col not in frame.columns:
        return []
    df = frame.copy()
    df[days_overdue_col] = pd.to_numeric(df[days_overdue_col], errors="coerce").fillna(0.0)
    grouped = df.groupby(customer_col, as_index=False)[days_overdue_col].mean()
    return [
        {
            "customer": str(row[customer_col]),
            "avg_days_overdue": round(float(row[days_overdue_col]), 1),
            "tier": "reliable" if float(row[days_overdue_col]) <= 5 else "watch",
        }
        for _, row in grouped.iterrows()
    ]


def draft_customer_communication(
    customer_name: str,
    subject_type: str,
    amount: float,
    due_date: str,
) -> Dict[str, str]:
    """Generate a draft customer communication (never auto-sent)."""
    return {
        "status": "draft_only",
        "customer_name": customer_name,
        "subject": f"{subject_type.replace('_', ' ').title()} — ₹{amount:,.2f} (Due {due_date})",
        "body": (
            f"Dear {customer_name}, this is a polite reminder regarding ₹{amount:,.2f} "
            f"due on {due_date}. Please let us know if you need any details."
        ),
    }
