# RIP — Insights, ML & Smart Offers Methodology (`AI-07`)

**Current `rule_version`:** `v1.0.0`

## 1. Data Sufficiency Gate (`AI-03`)
Before any forecasting or clustering runs:
- Minimum **30 distinct business days** (`business_day_cutoff_hour` applied)
- Minimum **200 order rows**
- If either threshold is not met, the API returns `status: "insufficient_data"` with exact `remaining_days` and `remaining_orders` and an Arabic/English explanation.

## 2. Daily Sales Forecasting (`AI-01`, `AI-04`, `AI-05`, `AI-06`)
- **Model:** Ordinary Least Squares Linear Regression (`numpy`) over daily `base_total_sales` ordered by `business_date`.
- **Hold-out Evaluation (`AI-04`):** The last 20% of days (minimum 5 days) are held out. We compute:
  - $\text{MAE} = \frac{1}{n}\sum |y_i - \hat{y}_i|$
  - $\text{nMAE} = \text{MAE} / \bar{y}_{\text{test}}$
- **Quality & Random-Noise Guard (`AI-04`, `AI-06`):**
  - If $\text{nMAE} > 0.35$ **or** both trend Pearson $|r| < 0.25$ and weekday seasonality ratio $< 0.35$, the forecast is suppressed (`status: "low_quality"`) so pure random noise produces **zero** false-positive forecasts or slump recommendations.
- **Range & Confidence (`AI-05`):** Predictions are emitted as `[min_sales, expected_sales, max_sales]` using $\pm 1.25 \times \text{MAE}$ with `confidence_score = clip(1 - nMAE, 0.50, 0.95)`.

## 3. Menu Item Clustering (`AI-02`)
- **Model:** Deterministic K-Means ($k=3$, `random_state=42`, K-Means++ initialization).
- **Features & Normalization:**
  - When all items have complete cost data: `[revenue, quantity, profit]` standardized via Z-score.
  - Fallback when cost is missing (`AI-02`): `[revenue, quantity]` standardized via Z-score.
- **Semantic Mapping:** Clusters are ranked by mean composite Z-score descending into `star`, `medium`, and `slow`.

## 4. Smart Offers Engine (`OFR-01`–`OFR-07`)
- **Combo / Slow-Stock Clearance (`OFR-01`):** Pairs `slow` items with high inventory (`current_qty > max(10, 2 * reorder_threshold)`) alongside the top `star` item. Disabled cleanly if inventory data is absent (`ETL-16`).
- **Happy Hour (`OFR-02`):** Targets the lowest-demand operating hour(s) when `forecast.status == "ok"`.
- **Market Basket (`OFR-04`):** Optional `X+Y` co-occurrence requiring `co_count >= 20`, `support >= 3%`, and `lift >= 1.2`.
- **Strict Margin Protection (`OFR-03`):**
  - Uses per-product `min_margin_pct` override if set, else `restaurants.min_margin_pct`. **No default margin exists.**
  - Minimum allowed price $P_{\min} = \text{unit\_cost} / (1 - \text{min\_margin\_pct}/100)$.
  - If cost or `min_margin_pct` is missing, `proposed_discount_pct` is `null` and the user is prompted to configure cost and minimum margin.
- **Lifecycle & Feedback (`OFR-06`, `OFR-07`):**
  - Suggestions are stored in `ai_offers` (`new -> viewed -> accepted | rejected | expired`); no discount is ever auto-applied.
  - `dedup_key` prevents duplicate suggestions per period.
  - `offer_feedback` (`helpful` / `not_helpful`) adjusts `feedback_score` ordering.
