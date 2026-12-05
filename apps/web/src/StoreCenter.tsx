import { useCallback, useEffect, useMemo, useState } from "react";
import "./StoreCenter.css";

const API = (import.meta.env.VITE_NEXORA_CLOUD_API_URL || "https://nexora-foundry-api.onrender.com").replace(/\/$/, "");

type Product = {
  id: string;
  name: string;
  description: string;
  credits?: number;
  billing_period?: string;
  features?: string[];
  price_kes: number | null;
  price_configured: boolean;
};
type Catalog = {
  export_bundles: Product[];
  advanced_services: Product[];
  export_credit_costs: Record<string, number>;
  export_credits: { available: number; purchased: number; consumed: number };
  active_services: Array<{ id?: string; service_id?: string; status: string; expires_at: string; payment_reference: string }>;
  projects_remain_owned: boolean;
  payment: { method: string; merchant_number: string | null; merchant_number_configured: boolean; verification: string };
};
type Payment = {
  payment_id: string;
  reference: string;
  product_type: "export_bundle" | "service_subscription";
  product_id: string;
  amount_kes: number;
  currency: string;
  credits: number;
  status: string;
  merchant_number: string;
  expires_at: string;
  instructions: string[];
};

function money(amount: number | null | undefined): string {
  return typeof amount === "number" ? new Intl.NumberFormat("en-KE", { maximumFractionDigits: 0 }).format(amount) : "Price not configured";
}
function date(value: string): string {
  const parsed = new Date(value);
  return Number.isNaN(parsed.getTime()) ? value : parsed.toLocaleDateString();
}

export default function StoreCenter() {
  const [token] = useState(() => localStorage.getItem("nexora_access_token") ?? "");
  const [catalog, setCatalog] = useState<Catalog | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [payerPhone, setPayerPhone] = useState("");
  const [payment, setPayment] = useState<Payment | null>(null);
  const [receipt, setReceipt] = useState("");
  const [receiptPhone, setReceiptPhone] = useState("");

  const request = useCallback(async <T,>(path: string, init: RequestInit = {}): Promise<T> => {
    if (!token) throw new Error("Sign in to your NEXORA account to manage purchases.");
    const response = await fetch(API + path, {
      ...init,
      headers: {
        Authorization: "Bearer " + token,
        Accept: "application/json",
        ...(init.body ? { "Content-Type": "application/json" } : {}),
        ...init.headers,
      },
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
      const detail = data?.detail;
      throw new Error(typeof detail === "string" ? detail : detail?.message || "NEXORA commerce request failed (" + response.status + ").");
    }
    return data as T;
  }, [token]);

  const refresh = useCallback(async () => {
    setLoading(true);
    try {
      const data = await request<Catalog>("/api/v1/commerce/catalog");
      setCatalog(data);
      setMessage("");
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "Could not load the NEXORA store.");
    } finally {
      setLoading(false);
    }
  }, [request]);

  useEffect(() => { void refresh(); }, [refresh]);

  const activeServices = useMemo(() => new Set((catalog?.active_services ?? []).map((service) => service.id || service.service_id || "")), [catalog]);

  async function beginCheckout(productType: Payment["product_type"], product: Product) {
    setBusy(true);
    setMessage("");
    setPayment(null);
    setReceipt("");
    try {
      const data = await request<Payment>("/api/v1/commerce/checkout", {
        method: "POST",
        body: JSON.stringify({ product_type: productType, product_id: product.id, payer_phone: payerPhone.trim() }),
      });
      setPayment(data);
      setMessage("Invoice created. Pay the exact amount, then submit the M-PESA receipt below.");
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "Could not create checkout.");
    } finally {
      setBusy(false);
    }
  }

  async function submitReceipt() {
    if (!payment) return;
    setBusy(true);
    try {
      const result = await request<{ status: string; message?: string }>("/api/v1/commerce/payments/" + payment.payment_id + "/claim", {
        method: "POST",
        body: JSON.stringify({ mpesa_receipt: receipt.trim().toUpperCase(), paid_amount_kes: payment.amount_kes, payer_phone: receiptPhone.trim() || payerPhone.trim() }),
      });
      setMessage(result.message || "Receipt submitted. The merchant transaction must be reconciled before activation.");
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "Receipt submission failed.");
    } finally {
      setBusy(false);
    }
  }

  async function checkPayment() {
    if (!payment) return;
    setBusy(true);
    try {
      const status = await request<{ status: string }>("/api/v1/commerce/payments/" + payment.payment_id);
      if (status.status === "verified") {
        setPayment(null);
        setReceipt("");
        setMessage("Payment verified. Your balance or service access has been updated.");
        await refresh();
      } else {
        setMessage(status.status === "claimed" ? "Receipt received. Waiting for merchant-side verification." : "Payment is still pending. Submit the M-PESA receipt after paying.");
      }
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "Could not check payment status.");
    } finally {
      setBusy(false);
    }
  }

  if (loading && !catalog) return <section className="store-shell"><div className="store-empty">Loading your Nexora account and purchase options…</div></section>;

  return <section className="store-shell">
    <header className="store-hero">
      <div>
        <span className="store-eyebrow">NEXORA COMMERCE</span>
        <h2>Your games stay yours.</h2>
        <p>Buy export bundles when you need them. Add advanced services only when they create value for your games.</p>
      </div>
      <div className="store-balance">
        <small>AVAILABLE EXPORT CREDITS</small>
        <strong>{catalog?.export_credits.available ?? 0}</strong>
        <span>{catalog?.export_credits.consumed ?? 0} consumed · {catalog?.export_credits.purchased ?? 0} purchased</span>
      </div>
    </header>

    <div className="store-ownership-note">
      <b>Project ownership never expires.</b>
      <span>You can create, open, edit and keep your game projects even when your export balance is zero or an optional service subscription ends. Only a new platform export requires a credit.</span>
    </div>

    {message && <div className="store-message" role="status">{message}</div>}

    <section className="store-section">
      <div className="store-section-heading"><div><small>BUY WHEN YOU NEED THEM</small><h3>Export bundles</h3><p>Credits are shared across your projects. One platform export uses the displayed platform credit cost.</p></div></div>
      <div className="store-product-grid">
        {(catalog?.export_bundles ?? []).map((product) => <article className="store-product" key={product.id}>
          <div className="store-product-top"><span className="store-product-kind">EXPORT BUNDLE</span><strong>{product.credits} credits</strong></div>
          <h4>{product.name}</h4><p>{product.description}</p>
          <div className="store-price">{product.price_configured ? "KES " + money(product.price_kes) : "Price coming soon"}</div>
          <button className="store-primary" disabled={busy || !product.price_configured || !catalog?.payment.merchant_number_configured || !payerPhone.trim()} onClick={() => void beginCheckout("export_bundle", product)}>Purchase bundle</button>
        </article>)}
      </div>
      <div className="store-costs">
        <b>Current export costs</b>
        {Object.entries(catalog?.export_credit_costs ?? {}).map(([platform, credits]) => <span key={platform}>{platform.toUpperCase()} <strong>{credits} credit{credits === 1 ? "" : "s"}</strong></span>)}
      </div>
    </section>

    <section className="store-section">
      <div className="store-section-heading"><div><small>OPTIONAL · 30-DAY ACCESS</small><h3>Advanced services</h3><p>These subscriptions are separate from export credits and are manually renewed. They never lock your projects.</p></div></div>
      <div className="store-product-grid">
        {(catalog?.advanced_services ?? []).map((product) => {
          const active = activeServices.has(product.id);
          const subscription = catalog?.active_services.find((item) => (item.id || item.service_id) === product.id);
          return <article className="store-product" key={product.id}>
            <div className="store-product-top"><span className="store-product-kind">ADVANCED SERVICE</span><span className={active ? "store-active" : "store-optional"}>{active ? "Active until " + date(subscription?.expires_at || "") : "Optional"}</span></div>
            <h4>{product.name}</h4><p>{product.description}</p>
            <div className="store-price">{product.price_configured ? "KES " + money(product.price_kes) + " / 30 days" : "Price coming soon"}</div>
            <button className="store-secondary" disabled={busy || !product.price_configured || !catalog?.payment.merchant_number_configured || !payerPhone.trim()} onClick={() => void beginCheckout("service_subscription", product)}>{active ? "Extend service access" : "Subscribe for 30 days"}</button>
          </article>;
        })}
      </div>
    </section>

    <section className="store-section store-payment-section">
      <div className="store-section-heading"><div><small>PAYMENT</small><h3>M-PESA · Pochi la Biashara</h3><p>Payments remain locked until the merchant-side transaction record matches the receipt and invoice.</p></div></div>
      <label className="store-field">Your M-PESA phone number<input value={payerPhone} onChange={(event) => setPayerPhone(event.target.value)} placeholder="07XXXXXXXX" inputMode="tel" autoComplete="tel"/></label>
      {payment && <div className="store-invoice">
        <div className="store-invoice-heading"><div><small>INVOICE {payment.reference}</small><h4>Pay KES {money(payment.amount_kes)}</h4></div><span>{payment.status.toUpperCase()}</span></div>
        <p>Send the exact amount to the NEXORA Pochi la Biashara number:</p>
        <strong className="store-merchant-number">{payment.merchant_number}</strong>
        <ol>{payment.instructions.map((instruction) => <li key={instruction}>{instruction}</li>)}</ol>
        <label className="store-field">M-PESA transaction code<input value={receipt} onChange={(event) => setReceipt(event.target.value.toUpperCase().replace(/[^A-Z0-9]/g, "").slice(0, 24))} placeholder="e.g. QWE123456" autoCapitalize="characters"/></label>
        <label className="store-field">Phone used for payment<input value={receiptPhone} onChange={(event) => setReceiptPhone(event.target.value)} placeholder="07XXXXXXXX" inputMode="tel"/></label>
        <div className="store-invoice-actions">
          <button className="store-primary" disabled={busy || receipt.trim().length < 8 || !(receiptPhone.trim() || payerPhone.trim())} onClick={() => void submitReceipt()}>Submit receipt for verification</button>
          <button className="store-secondary" disabled={busy} onClick={() => void checkPayment()}>Check payment status</button>
        </div>
        <small>Submitting a receipt does not activate the purchase. NEXORA verifies it against the merchant's received-payment record.</small>
      </div>}
      {!payment && <p className="store-payment-hint">{catalog?.payment.merchant_number ? "Merchant receiving number: " + catalog.payment.merchant_number : "Checkout is unavailable until the merchant receiving number is configured."}</p>}
    </section>
    <footer className="store-footer">NEXORA does not take ownership of your games or automatically claim revenue generated by your games. Ad networks, app stores and payment providers pay according to the accounts and agreements you control.</footer>
  </section>;
}
