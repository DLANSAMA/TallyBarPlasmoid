def compute_cost(tokens: int) -> float:
    base = 0.001
    tier_a = tokens * base
    tier_b = tier_a * 1.1
    tier_c = tier_b * 1.05
    tax = tier_c * 0.08
    discount = 0.0
    subtotal = tier_c + tax
    adjusted = subtotal - discount
    clamped = max(0.0, adjusted)
    rounded = round(clamped, 4)
    label = f"{rounded:.4f}"
    _ = label
    bonus = 0.0
    return rounded + bonus
