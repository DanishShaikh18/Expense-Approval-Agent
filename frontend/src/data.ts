import { useEffect, useState } from "react";
export type Session = {
  user: string;
  manager: boolean;
  live: boolean;
  assistant: boolean;
  categories: string[];
};
export type Row = {
  id: string;
  employee_id: string;
  category: string;
  status: string;
  expense_date: string;
  currency: string;
  amount_minor: number;
  risks?: string[];
  reviewed: boolean;
  finished_at: string | null;
};
export type Nav = {
  rows: Row[];
  session: Session;
  open: (page: number, id?: string) => void;
  refresh: () => void;
};
export type Report = {
  rows: {
    period: string;
    currency: string;
    name: string;
    status: string;
    amount: number;
    held: number;
    count: number;
  }[];
  budgets: { period: string; currency: string; name: string; cap: number }[];
};
export type Evidence = {
  merchant: string | null;
  transaction_date: string | null;
  receipt_number: string | null;
  currency: string | null;
  subtotal_minor: number | null;
  tax_minor: number | null;
  tip_minor: number | null;
  total_minor: number | null;
  items: { description: string; amount_minor: number | null }[];
  quality_flags: string[];
  unreadable_fields: string[];
};
export type Claim = {
  claim: Row & { claim_id: string; note: string };
  revision: number;
  status: string;
  mode: string;
  enterprise?: {
    status: string;
    transaction: string | null;
    authorization: string | null;
    document: string | null;
  } | null;
  read_only?: boolean;
  route?: string;
  suggestions?: Record<string, string>;
  evidence: Evidence;
  facts: {
    checks: Record<string, boolean>;
    submitted: string;
    nights: number | null;
    attendees: number | null;
  };
  signals: {
    code: string;
    reason?: string;
    related?: string[];
    resolution?: string;
  }[];
  discussion: { actor: string; details: { justification: string } }[];
};
export type Context = {
  controls: {
    revision: number;
    history: {
      revision: number;
      actor: string;
      material: boolean;
      before_currency: string | null;
      after_currency: string | null;
      changes: {
        field: string;
        before: unknown;
        after: unknown;
        material: boolean;
      }[];
    }[];
    editors: string[];
    exceptions: string[];
    blockers: string[];
    reasons: string[];
    can_authorize: boolean;
    grant: {
      actor: string;
      reference: string;
      justification: string;
      codes: string[];
    } | null;
  };
  rules: { title: string; text: string; citation: string }[];
  checks: string[];
  reviews: { action: string; reviewer_id: string; justification: string }[];
};
export type Budget = {
  remaining_minor: number;
  approved_minor: number;
  reserved_minor: number;
  cap_minor: number;
};
export type Trace = {
  source: string;
  mode: string;
  status: string;
  revision: number;
  nodes: {
    node: string;
    started: string;
    ms?: number;
    attempts?: number;
    status?: string;
    action?: string;
    revision: number;
    flags?: string[];
  }[];
  preflight: { policy: string[]; risks: string[]; available_minor: number };
};
export type Audit = { actor: string; created_at: string; event_type: string }[];
export const money = (n: number, c = "USD") =>
  new Intl.NumberFormat("en-US", { style: "currency", currency: c }).format(
    n / 100,
  );
export const label = (s: string) => s.replaceAll("_", " ");
export const minor = (s: string) => {
  if (!/^\d+(\.\d{1,2})?$/.test(s))
    throw Error("Use a positive amount with up to two decimal places.");
  const n = Math.round(Number(s) * 100);
  if (!Number.isSafeInteger(n)) throw Error("Amount too large");
  return n;
};
let token = "";
export function authenticate(value: string) {
  token = value.trim();
}
export async function api<T>(path: string, body?: unknown): Promise<T> {
  const res = await fetch(path, {
    method: body ? "POST" : "GET",
    headers: {
      Authorization: "Bearer " + token,
      ...(body ? { "Content-Type": "application/json" } : {}),
    },
    body: body ? JSON.stringify(body) : undefined,
    cache: "no-store",
  });
  if (!res.ok)
    throw Error(
      (await res.json().catch(() => null))?.detail ?? "Service unavailable",
    );
  return path.endsWith("/receipt") ? (res.blob() as Promise<T>) : res.json();
}
export async function list() {
  const rows: Row[] = [];
  for (;;) {
    const batch = await api<Row[]>("/claims?offset=" + rows.length);
    rows.push(...batch);
    if (batch.length < 100) return rows;
  }
}
export function useLoad<T>(fn: () => Promise<T>, key: string) {
  const [state, set] = useState<{ data?: T; error?: string }>({});
  useEffect(() => {
    let current = true;
    set({});
    fn()
      .then((data) => {
        if (current) set({ data });
      })
      .catch((e) => {
        if (current) set({ error: e.message });
      });
    return () => {
      current = false;
    };
  }, [key]);
  return state;
}
