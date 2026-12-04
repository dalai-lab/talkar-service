# Production Specification: Tax-Inclusive Wallet Top-Up & 18% GST Deduction

**Target Projects:**
- `/Users/arnav/Internship/talkar-service` (FastAPI backend, `services/invoice_service.py`, `routers/billing.py`, `services/billing_service.py`, `tests/`)
- `/Users/arnav/Internship/voice-agent` (Next.js dashboard: `ui/src/app/wallet/page.tsx`, `ui/src/app/invoice/[id]/page.tsx`)

**Status:** Proposed Spec (Replaces Tax-Exclusive Top-Up Calculation in `GST_TAX_EXCLUSIVE_BILLING_SPEC.md`)  
**Standard:** Tax-Inclusive Checkout (User pays entered amount; 18% GST is deducted before crediting wallet)

---

## 1. Executive Summary

### 1.1 Desired Behavior
When a user enters **₹10,000** to add to their Talkar wallet:
1. **Checkout Amount (Razorpay):** User pays **₹10,000.00** total (`gross_payable_paise = 1,000,000`).
2. **18% GST Deducted:** Standard GST-inclusive reverse extraction is applied:
   - **Base Credits (Net Wallet Credit):** $\text{round}(1{,}000{,}000 / 1.18) = 847{,}458\text{ paise}$ (**₹8,474.58**)
   - **GST (18% of Base Credits):** $1{,}000{,}000 - 847{,}458 = 152{,}542\text{ paise}$ (**₹1,525.42**)
3. **Dashboard Reflection:** Only after Razorpay payment verification succeeds (`POST /billing/confirm-topup` or Razorpay `payment.captured` webhook), **₹8,474.58** (`base_credits_paise`) is credited to `Wallet.balance_paise` and reflected on the Talkar dashboard.

### 1.2 Why `÷ 1.18` (and not flat `- 18%`)
- Under Indian GST law, if total invoice value is **₹10,000.00** inclusive of 18% GST, the taxable base is $\frac{10{,}000}{1.18} = ₹8{,}474.58$ and 18% GST on ₹8,474.58 is **₹1,525.42** ($8{,}474.58 + 1{,}525.42 = 10{,}000.00$).
- A flat `10,000 - 18% = ₹8,200` would leave ₹1,800 tax on an ₹8,200 base (21.95% effective tax rate), which fails GST reconciliation.

---

## 2. Mathematical Specification (Integer Paise)

All money math must execute in integer **paise** (`1 INR = 100 paise`) using `Decimal` with `ROUND_HALF_UP` (avoiding binary float `round(G / 1.18)` edge cases):

For any user-entered top-up amount $G$ (`gross_payable_paise = int((Decimal(str(amount_rupees)) * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))`):

- **Input Validation:** Reject `NaN`, `Infinity`, `<= 0`, or `< REGULAR_TOPUP_MIN_PAISE` (`50000` paise = ₹500).
- **If `is_sez == True` (Zero-Rated SEZ):**
  - `tax_paise = 0`
  - `base_credits_paise = G`
  - `cgst_paise = sgst_paise = igst_paise = 0`
  - `tax_type = "ZERO_RATED_SEZ"`
- **Otherwise (Standard 18% GST):**
  - `base_credits_paise = int((Decimal(G) / Decimal("1.18")).quantize(Decimal("1"), rounding=ROUND_HALF_UP))`
  - `tax_paise = G - base_credits_paise`
  - **Intra-State** (`buyer_state_code == supplier_state_code`, default `"20"` Jharkhand):
    - `cgst_paise = tax_paise // 2`
    - `sgst_paise = tax_paise - cgst_paise` *(absorbs odd-paisa remainder so `cgst + sgst == tax_paise`)*
    - `igst_paise = 0`
    - `tax_type = "CGST+SGST"`
  - **Inter-State:**
    - `cgst_paise = sgst_paise = 0`
    - `igst_paise = tax_paise`
    - `tax_type = "IGST"`

**Paisa Reconciliation Invariant:**
$$\text{gross\_payable\_paise} = \text{base\_credits\_paise} + \text{tax\_paise}$$

### Example: User Adds ₹10,000
| Field | Paise | Rupees |
|---|---|---|
| `gross_payable_paise` (Charged at Razorpay) | `1,000,000` | **₹10,000.00** |
| `tax_paise` (18% GST deducted) | `152,542` | **₹1,525.42** |
| `base_credits_paise` (Credited to Wallet) | `847,458` | **₹8,474.58** |

---

## 3. Backend Changes (`talkar-service`)

### 3.1 `services/invoice_service.py`
Add `compute_tax_inclusive_breakdown(gross_payable_paise: int, buyer_state_code: Optional[str] = None, is_sez: bool = False) -> Dict[str, Any]` (or add `inclusive: bool = True` mode):
- Returns `{ "base_credits_paise", "tax_paise", "gross_payable_paise", "breakdown": { "cgst_paise", "sgst_paise", "igst_paise", "tax_type", "tax_rate_pct" } }`.
- Keep `compute_tax_breakdown(...)` intact if needed for plan-upgrade shortfall calculations where a fixed net base credit is required.

### 3.2 `routers/billing.py`
1. **`POST /billing/topup/create-order` (`create_topup_order`):**
   - Treat `data.amount_rupees` as **gross payable**:
     ```python
     gross_payable_paise = int(round(data.amount_rupees * 100))
     tax_calc = compute_tax_inclusive_breakdown(gross_payable_paise, buyer_state, is_sez)
     base_credits_paise = tax_calc["base_credits_paise"]
     tax_paise = tax_calc["tax_paise"]
     ```
   - **Plan Activation Minimum Check:** If the customer is on an inactive/trial plan requiring `activation_min_paise` net wallet balance, validate `base_credits_paise >= activation_min_paise` (or show the minimum gross required: `ceil(activation_min_paise * 1.18)`), so a user paying ₹10,000 for a ₹10,000-minimum plan isn't stuck at ₹8,474.58 unactivated.
   - Create Razorpay order with `amount_paise=gross_payable_paise` and store `base_credits_paise`, `tax_paise`, `buyer_gstin`, `buyer_state_code`, `is_sez` in `extra_notes`.
   - Return:
     ```json
     {
       "razorpay_order_id": "...",
       "amount_paise": 1000000,
       "base_credits_paise": 847458,
       "tax_paise": 152542,
       "gross_payable_paise": 1000000,
       "currency": "INR",
       "breakdown": { ... }
     }
     ```
2. **`POST /billing/confirm-topup` & Razorpay Webhook:**
   - Already verify Razorpay signature/payment status first, read `base_credits_paise` from `notes` (with fallback `int(round(verified_gross_paise / 1.18))`), and call `billing_service.credit_wallet(..., base_credits_paise, tax_paise=tax_paise, gross_paise=verified_gross_paise)`.
   - **No credit happens before payment confirmation** — dashboard balance updates only after `credit_wallet` commits.
3. **`POST /billing/upgrade/create-order` (`create_upgrade_order`):**
   - Keep shortfall calculation targeting `shortfall_base_paise` net credits (using `compute_tax_breakdown`) so plan upgrades always reach the exact required wallet threshold.

---

## 4. Frontend Changes (`voice-agent/ui`)

### 4.1 `ui/src/app/wallet/page.tsx`
- **Replace hardcoded tax-exclusive preview** (currently `parsedTaxAmount = Math.round(parsedTopupAmount * 0.18)` at line 229, description at line 334, and summary box at lines 991–1002):
  - When the user enters **₹10,000** (`parsedTopupAmount = 10000`, `grossPaise = 1000000`):
    - `netCreditsPaise = Math.round(grossPaise / 1.18)` (`847458` → **₹8,474.58**)
    - `gstPaise = grossPaise - netCreditsPaise` (`152542` → **₹1,525.42**)
    - *(If `is_sez` is enabled on the customer, `gstPaise = 0`, `netCreditsPaise = grossPaise`.)*
  - Display in the Top-Up modal:
    - **Amount Payable at Checkout (incl. 18% GST):** `₹10,000.00`
    - **Less 18% GST (ITC Claimable):** `-₹1,525.42`
    - **Net Wallet Credits Added:** **`₹8,474.58`**
  - Update Razorpay modal `description` from `"base + 18% GST"` to `"Wallet top-up (₹10,000.00 incl. 18% GST)"`.
- Use `order.gross_payable_paise` (`1000000`) for Razorpay checkout and display `order.base_credits_paise` (`₹8,474.58`) as the amount that will reflect on the dashboard after payment.
- Refresh wallet balance from backend only after `POST /billing/confirm-topup` returns `200 OK` (including in mock/test-deposit mode if enabled).

### 4.2 `ui/src/app/invoice/[id]/page.tsx`
- Already reads `fin.subtotal_paise ?? invoice.subtotal_paise`, `fin.tax_paise ?? invoice.tax_paise`, and `totalPaise` (lines 73–77), so it is **already compatible** with both historical tax-exclusive invoices and new tax-inclusive invoices without client-side recalculation.

---

## 5. Backwards Compatibility & Rollout Safety

1. **In-Flight Razorpay Orders Created Before Deployment:**
   - Existing orders created under the old tax-exclusive flow already stamp `notes["base_credits_paise"]` and `notes["tax_paise"]` on the Razorpay order (e.g., `gross = 1,180,000`, `base_credits_paise = 1,000,000`, `tax_paise = 180,000`).
   - `confirm_topup` and the Razorpay `payment.captured` webhook read `notes["base_credits_paise"]` **first** before any `/ 1.18` fallback — so in-flight orders settle at their exact original quoted amounts with zero breakage.
   - Add `"tax_mode": "inclusive"` to Razorpay `extra_notes` and the `/topup/create-order` JSON response so new vs. legacy orders are explicitly distinguishable in logs and UI.
2. **Historical Invoices & Wallet Ledger:**
   - `Invoice` and `WalletTransaction` rows store immutable `subtotal_paise`, `tax_paise`, `total_paise`, and `amount_paise` at creation time.
   - Historical invoices (tax-exclusive `₹10,000 + ₹1,800 = ₹11,800`, or pre-GST `tax_paise = 0`) must **never** be recalculated on read.
3. **Existing `credit_wallet()` & `compute_tax_breakdown()` Callers:**
   - Keep `compute_tax_breakdown(...)` unchanged for callers that start from a known net base (e.g., `create_upgrade_order` shortfall).
   - Keep `credit_wallet(...)` signature backward compatible: admin manual credits (`routers/admin.py`), card verification refunds (`₹2`), and promo credits continue to pass `tax_paise=0, gross_paise=amount_paise` without GST deduction.
4. **API Response Compatibility (`/billing/topup/create-order`):**
   - Preserve all existing response keys (`razorpay_order_id`, `amount_paise`, `base_credits_paise`, `tax_paise`, `gross_payable_paise`, `currency`, `breakdown`) and add `tax_mode: "inclusive"`.
   - Frontend must read `order.gross_payable_paise` and `order.base_credits_paise` from the API response rather than hardcoding `* 1.18` or `/ 1.18`.

---

## 6. Production Edge Cases & Mitigations

| Edge Case | Risk | Mitigation |
|---|---|---|
| **Plan Activation Deposit (`pending_deposit`)** | `config.py` sets `activation_deposit_paise` to `600000` (₹6k Starter), `800000` (₹8k Growth), `2500000` (₹25k Scale). `billing.py:145` checks `data.amount_rupees < plan_min_rupees`, so paying ₹6,000 gross credits **₹5,084.75** (`508,475` paise). Then `billing.py:649` (`wallet.balance_paise >= activation_threshold`) and `customers.py:1699` (`select-tier`) both **fail** — leaving the customer stuck in `pending_deposit` after paying! | In `create_topup_order`, validate `base_credits_paise >= activation_min_paise` (or if `is_sez` is false, compute minimum gross `ceil(activation_min_paise * 1.18)` = ₹7,080 for ₹6k / ₹9,440 for ₹8k / ₹29,500 for ₹25k) and return that minimum in the error message + UI activation prompt. |
| **Auto-Recharge (`billing_service.py:297`)** | Currently charges `auto_recharge_amount_paise + 18%` on saved card. Under RBI e-mandates, charging `+18%` above a user's authorized cap (e.g., ₹5,900 on a ₹5,000 mandate) can fail bank limits. | Align `trigger_auto_recharge` to charge `auto_recharge_amount_paise` as **gross** (or explicitly label "amount charged" vs "credits added" in Auto-Recharge settings) so saved-card mandate caps are never exceeded. |
| **Refunds & Credit Notes (`billing.py:1217`)** | If user pays ₹10,000 gross (gets ₹8,474.58 credit), spends ₹5,000, and requests a full ₹10,000 Razorpay refund, `Wallet.balance_paise - base_refund_paise` goes negative (`-₹5,000`). | Already uses `orig_invoice.subtotal_paise` ratio (`base_refund_paise = 847,458`); ensure `sync_wallet_block_policy` runs immediately after refund debit to block outbound/inbound calls if balance <= `CALL_BLOCK_THRESHOLD_PAISE`. |
| **Sub-Org / Master Billing (`billing_org_id`)** | `create_topup_order` reads `customer.onboarding_form` while `credit_wallet` credits `master_id`. A sub-org without its own GSTIN/state could generate an invoice with wrong state/GSTIN. | Resolve `buyer_gstin`, `buyer_state_code`, and `is_sez` from the billing entity (`master_cust or customer`) consistently across `create_topup_order`, `confirm_topup`, and the Razorpay webhook (`billing.py:910`). |
| **Mid-Payment `is_sez` Mutation (`billing.py:915`)** | In the webhook handler, `is_sez = notes.get("is_sez") == "true" or bool(onb.get("is_sez", False))` still falls back to `True` if `notes["is_sez"] == "false"` and `onb["is_sez"]` flips to `True` mid-payment. | If `"is_sez"` is present in `notes`, strictly use `notes["is_sez"] == "true"` (only fall back to `onb` when `"is_sez"` is absent from `notes`). |
| **Duplicate Confirm + Webhook Race** | Frontend `POST /confirm-topup` and Razorpay `payment.captured` webhook arrive simultaneously. | Serialized by unique index `idx_wallet_transactions_razorpay` + row lock / idempotent duplicate-key handling (already in `billing.py:536`). |
| **Invalid / Float Input (`NaN`, `<= 0`, `< ₹500`)** | Precision drift or invalid Razorpay order amounts. | Validate `math.isfinite(amount_rupees)` and `gross_payable_paise >= REGULAR_TOPUP_MIN_PAISE` (`50000`) using `Decimal(..., ROUND_HALF_UP)`. |

---

## 7. Acceptance Criteria & Verification

1. **Top-Up Order Creation:** `POST /billing/topup/create-order` with `amount_rupees=10000` (non-SEZ) returns `gross_payable_paise=1000000`, `base_credits_paise=847458`, `tax_paise=152542`, `tax_mode="inclusive"`.
2. **Pre-Payment State:** Before Razorpay payment is confirmed, `Wallet.balance_paise` on the dashboard remains unchanged.
3. **Post-Payment State:** After `POST /billing/confirm-topup` (or webhook), `Wallet.balance_paise` increases by exactly **847,458 paise (₹8,474.58)**, and the tax invoice shows Base `₹8,474.58` + GST `₹1,525.42` = Total `₹10,000.00`.
4. **SEZ Customer:** With `is_sez=True` and `amount_rupees=10000`, `tax_paise=0` and `base_credits_paise=1000000` (₹10,000.00 credited).
5. **Backwards Compatibility:** Confirming an old Razorpay order whose `notes` contain `base_credits_paise=1000000, tax_paise=180000` (with `gross=1180000`) still credits **1,000,000 paise (₹10,000.00)**.
6. **Existing Test Suite Compatibility:**
   - `tests/test_issue_13_14_cron_and_topup_guards.py` (lines 122 & 156) already asserts `resp["amount_paise"] == 100000` for `amount_rupees=1000` and `200000` for `amount_rupees=2000` — tax-inclusive `create_topup_order` satisfies these assertions natively.
   - `tests/test_gst_tax_exclusive_billing.py` tests `compute_tax_breakdown(...)` directly — keeping `compute_tax_breakdown` intact preserves 100% pass compatibility.
7. **Automated Tests:** Add `tests/test_gst_tax_inclusive_billing.py` covering intra-state (`CGST+SGST`), inter-state (`IGST`), SEZ (`0%`), odd-paisa rounding (`base + tax == gross`, `cgst + sgst == tax`), legacy order confirmation, and `confirm_topup` crediting net `847,458` paise.
