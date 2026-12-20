import React, { useEffect, useState } from "react";
import { UploadCloud, ArrowRight, LoaderCircle } from "lucide-react";
import { api, label, minor, useLoad, type Nav, type Claim } from "./data";

export function Submit({ session, open, refresh }: Nav) {
  const [preview, set] = useState(""),
    [error, fail] = useState(""),
    [busy, wait] = useState(false),
    [mode, choose] = useState("ocr");
  const [id] = useState(() => "EX-" + crypto.randomUUID().slice(0, 12));
  const [stage, update] = useState("Uploading receipt…");
  useEffect(() => {
    if (!busy) return;
    let active = true,
      timer: number;
    const poll = async () => {
      try {
        const { stage } = await api<{ stage: string }>(
          "/claims/" + id + "/progress",
        );
        const labels: Record<string, string> = {
          extract: "Extracting evidence…",
          checks: "Checking policy, risks and budget…",
          assess: "Reconciling claim…",
          review: "Preparing review…",
        };
        if (active) update(labels[stage] || "Finalizing…");
      } catch {
        /* The first checkpoint may not yet exist. */
      }
      if (active) timer = window.setTimeout(poll, 1000);
    };
    timer = window.setTimeout(poll, 500);
    return () => {
      active = false;
      clearTimeout(timer);
    };
  }, [busy, id]);
  function image(file?: File) {
    set("");
    fail("");
    if (
      !file ||
      !["image/png", "image/jpeg"].includes(file.type) ||
      file.size > 10000000
    ) {
      fail("Choose a PNG or JPEG up to 10 MB.");
      return;
    }
    const reader = new FileReader();
    reader.onload = () => set(String(reader.result));
    reader.onerror = () => fail("Unable to read the image.");
    reader.readAsDataURL(file);
  }
  async function submit(e: React.FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const form = new FormData(e.currentTarget);
    update("Uploading receipt…");
    wait(true);
    fail("");
    try {
      const result = await api<Claim>("/claims", {
        ...Object.fromEntries(form),
        amount_minor: minor(String(form.get("amount_minor"))),
        claim_id: id,
        mode,
        image_base64: preview.split(",")[1],
      });
      open(2, result.claim.claim_id);
      refresh();
    } catch (e) {
      fail((e as Error).message);
    } finally {
      wait(false);
    }
  }
  return (
    <form onSubmit={submit}>
      <fieldset disabled={busy} className="split">
        <section>
          <h3>Receipt image</h3>
          <p>Use synthetic examples only.</p>
          <label
            className="drop"
            onDragOver={(e) => e.preventDefault()}
            onDrop={(e) => {
              e.preventDefault();
              if (!busy) image(e.dataTransfer.files[0]);
            }}
          >
            {preview ? (
              <img src={preview} alt="Receipt preview" />
            ) : (
              <>
                <UploadCloud />
                <strong>Drop a receipt or browse files</strong>
                <p>PNG or JPEG · Up to 10 MB</p>
              </>
            )}
            <input
              type="file"
              aria-label="Receipt image"
              accept="image/png,image/jpeg"
              onChange={(e) => image(e.target.files?.[0])}
            />
          </label>
        </section>
        <section>
          <h3>Claim details</h3>
          <p>
            {session.user} · {id}
          </p>
          <label>
            Extraction mode
            <select value={mode} onChange={(e) => choose(e.target.value)}>
              <option value="ocr">Live OCR · Tesseract</option>
              <option value="selective">Selective OCR + local vision</option>
              <option value="replay">Replay · recorded OCR</option>
              <option disabled={!session.live} value="text">
                OCR + text model
              </option>
              <option disabled={!session.live} value="vision">
                Vision model
              </option>
            </select>
          </label>
          {mode === "selective" && (
            <p>
              {session.live
                ? "Vision can suggest missing identifiers only when a unique total is printed. Suggestions require review."
                : "Local vision is disabled. Missing identifiers go to review."}
            </p>
          )}
          {mode === "replay" && (
            <p>
              Use data/fixtures/ocr/R019-clean.png with airfare, USD 333.49 and
              April 8, 2026.
            </p>
          )}
          <div className="fields">
            <label>
              Amount
              <input
                name="amount_minor"
                type="number"
                step=".01"
                required
                min=".01"
                placeholder="0.00"
              />
            </label>
            <label>
              Currency
              <select name="currency">
                {["USD", "EUR", "GBP", "INR"].map((c) => (
                  <option key={c}>{c}</option>
                ))}
              </select>
            </label>
          </div>
          <label>
            Category
            <select name="category" required>
              {session.categories.map((c) => (
                <option key={c} value={c}>
                  {label(c)}
                </option>
              ))}
            </select>
          </label>
          <label>
            Expense date
            <input name="expense_date" type="date" required />
          </label>
          <label>
            Business purpose
            <textarea
              name="note"
              required
              maxLength={2000}
              placeholder="What was this expense for?"
            />
          </label>
          {error && <p role="alert">{error}</p>}
          <button disabled={!preview} className="primary">
            {busy ? (
              <>
                <LoaderCircle className="spin" />
                <span role="status">{stage}</span>
              </>
            ) : (
              <>
                Submit claim
                <ArrowRight />
              </>
            )}
          </button>
        </section>
      </fieldset>
    </form>
  );
}

type Summary = {
  exact: number[];
  n: number;
  p50_ms: number;
  p95_ms: number;
  failures: number;
  retries: number;
  currency: number[];
  first_ms: number;
  merchant: number[];
  transaction_date: number[];
  receipt_number: number[];
  total_minor: number[];
  abstain: number[];
};
type Metrics = {
  items: { precision: number; recall: number; f1: number };
  decisions: Record<
    string,
    {
      n: number;
      automatic: number;
      reviews: number;
      unsafe: number;
      false_approvals: number;
      p95_ms: number;
    }
  >;
  models: {
    mode: string;
    model: string | null;
    version: string;
    summary: Summary;
    errors: { file: string; fields: string[] }[];
  }[];
  retrieval: Record<
    string,
    { recall3: number; mrr: number; median_ms: number }
  >;
  duplicates: { tp: number; fp: number; tn: number; fn: number };
};
export function Evaluation({ rows }: Pick<Nav, "rows">) {
  const { data, error } = useLoad(() => api<Metrics>("/evaluations"), "");
  if (!data) return <p>{error || "Loading evaluation reports…"}</p>;
  const { models, retrieval, duplicates: d } = data;
  const closed = rows.filter(
    (r) => r.status === "approved" || r.status === "rejected",
  );
  const automatic = closed.filter((r) => !r.reviewed).length;
  const metrics = [
    "exact",
    "merchant",
    "transaction_date",
    "receipt_number",
    "currency",
    "total_minor",
    "abstain",
    "failures",
    "retries",
    "first_ms",
    "p50_ms",
    "p95_ms",
  ] as const;
  return (
    <>
      <section>
        <h3>Receipt extraction</h3>
        <p>
          Recorded benchmark · {models[0].version} · {models[0].summary.n}{" "}
          synthetic receipts per method
        </p>
        <div className="scroll">
          <table>
            <thead>
              <tr>
                <th>Metric</th>
                {models.map((m) => (
                  <th key={m.mode}>{m.model || "Tesseract OCR"}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {metrics.map((k, i) => (
                <tr key={k}>
                  <td>
                    {
                      [
                        "All five fields",
                        "Merchant",
                        "Date",
                        "Receipt number",
                        "Currency",
                        "Visible total",
                        "Cropped total withheld",
                        "Failures",
                        "Retries",
                        "First call",
                        "Median latency",
                        "P95 latency",
                      ][i]
                    }
                  </td>
                  {models.map((m) => {
                    const v = m.summary[k];
                    return (
                      <td key={m.mode}>
                        {Array.isArray(v) ? (
                          <>
                            <progress max={v[1]} value={v[0]} /> {v.join(" / ")}
                          </>
                        ) : (
                          v + (k.endsWith("ms") ? " ms" : "")
                        )}
                      </td>
                    );
                  })}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        {models.map((m) => (
          <details key={m.mode}>
            <summary>
              {m.mode} · {m.errors.length} examples with errors
            </summary>
            {m.errors.map((r) => (
              <p key={r.file}>
                {r.file} ·{" "}
                {r.fields.map(label).join(", ") || "Extraction failed"}
              </p>
            ))}
          </details>
        ))}
      </section>
      <div className="split">
        <section>
          <h3>Policy retrieval</h3>
          <p>Recorded results across all query groups</p>
          {["keyword", "semantic"].map((t) => {
            const v = retrieval["all_" + t];
            return (
              <div className="dept" key={t}>
                <strong>
                  {t} · {(v.recall3 * 100).toFixed(1)}% Recall@3
                </strong>
                <progress value={v.recall3} />
                <p>
                  MRR {v.mrr} · Median {v.median_ms.toFixed(3)} ms
                </p>
              </div>
            );
          })}
        </section>
        <section>
          <h3>Duplicate detection</h3>
          <p>Held-out synthetic pairs</p>
          <h2>{d.tp} true positives</h2>
          <p>
            {d.fp} false positives · {d.fn} missed · {d.tn} true negatives
          </p>
        </section>
      </div>
      <section>
        <h3>OCR line items</h3>
        <p>
          Exact description and amount ·{" "}
          {(data.items.precision * 100).toFixed(1)}% precision ·{" "}
          {(data.items.recall * 100).toFixed(1)}% recall ·{" "}
          {data.items.f1.toFixed(3)} F1
        </p>
      </section>
      <section>
        <h3>Decision benchmark</h3>
        <p>Recorded synthetic cases · same inputs on each path</p>
        {Object.entries(data.decisions).map(([name, d]) => (
          <div key={name} className="finding">
            <strong>
              {name === "employee"
                ? "Employee API"
                : "Simulated trusted checks"}
            </strong>
            <p>
              {d.reviews}/{d.n} sent to review · {d.automatic} automatic ·{" "}
              {d.false_approvals}/{d.unsafe} unsafe cases approved · P95{" "}
              {d.p95_ms} ms
            </p>
          </div>
        ))}
      </section>
      <section>
        <h3>Current workflow outcomes</h3>
        <p>
          {rows.length} visible claims ·{" "}
          {rows.filter((r) => r.status === "review").length} awaiting review ·{" "}
          {rows.filter((r) => r.status === "approved").length} approved ·{" "}
          {rows.filter((r) => r.status === "rejected").length} rejected
        </p>
        {!!closed.length && (
          <p>
            {automatic} of {closed.length} closed without a recorded reviewer
            decision ({((100 * automatic) / closed.length).toFixed(1)}%
            automated)
          </p>
        )}
      </section>
    </>
  );
}
