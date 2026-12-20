import React, { useEffect, useState } from "react";
import { Bot, ArrowRight, ShieldCheck } from "lucide-react";
import {
  api,
  label,
  money,
  minor,
  useLoad,
  type Claim,
  type Nav,
  type Context,
  type Trace,
  type Audit,
  type Budget,
} from "./data";
import { Badge } from "./main";
type Props = Nav & { id: string };
function Receipt({ blob }: { blob: Blob }) {
  const [url, set] = useState("");
  useEffect(() => {
    const src = URL.createObjectURL(blob);
    set(src);
    return () => URL.revokeObjectURL(src);
  }, [blob]);
  return (
    <a href={url} target="_blank" rel="noreferrer">
      <img className="receipt" src={url} alt="Original receipt" />
    </a>
  );
}
export function Investigation({ id, session, refresh, rows, open }: Props) {
  const path = "/claims/" + id;
  const { data, error } = useLoad(
    async () =>
      Promise.all([
        api<Claim>(path),
        api<Blob>(path + "/receipt"),
        session.manager ? api<Context>(path + "/context") : null,
        session.manager ? api<Budget>(path + "/budget") : null,
      ]),
    id,
  );
  if (!data) return <p>{error || "Loading evidence…"}</p>;
  const [item, image, context, budget] = data,
    c = item.claim,
    e = item.evidence;
  const own = c.employee_id === session.user;
  if (context && context.controls.revision !== item.revision)
    return (
      <p role="alert">
        This claim changed during loading. Refresh before reviewing.
      </p>
    );
  return (
    <>
      {item.read_only && (
        <p role="alert">
          Ledger snapshot only. Restore the matching workflow checkpoint before
          making changes.
        </p>
      )}
      <div className="split">
        <section>
          <div className="spread">
            <h3>Original receipt</h3>
            <Badge status={item.status} />
          </div>
          <p>
            {item.mode} · Revision {item.revision} · Click to enlarge
          </p>
          <Receipt blob={image} />
        </section>
        <div>
          <section>
            <div className="spread">
              <h3>{label(c.category)}</h3>
              <strong>{c.employee_id}</strong>
            </div>
            <h2>{money(c.amount_minor, c.currency)}</h2>
            <p>
              {c.expense_date} · {c.note || "No business purpose supplied"}
            </p>
            {item.enterprise && (
              <>
                <h4>Enterprise records</h4>
                <div className="pair">
                  <span>Transaction match</span>
                  <strong>{label(item.enterprise.status)}</strong>
                </div>
                {item.enterprise.transaction && (
                  <p>{item.enterprise.transaction}</p>
                )}
                {item.enterprise.document && (
                  <p>
                    {item.enterprise.authorization} · {item.enterprise.document}
                  </p>
                )}
              </>
            )}
            {item.mode === "selective" && (
              <p>Extraction route · {label(item.route || "unknown")}</p>
            )}
            {Object.entries(item.suggestions || {}).map(([k, v]) => (
              <p className="warn" key={k}>
                Unverified vision suggestion · {label(k)} · {v}
              </p>
            ))}
            <h4>Extracted evidence</h4>
            {Object.entries(e)
              .filter(([, v]) => !Array.isArray(v))
              .map(([k, v]) => (
                <div className="pair" key={k}>
                  <span>{label(k.replace("_minor", ""))}</span>
                  <strong>
                    {v === null
                      ? "Unknown"
                      : typeof v === "number"
                        ? money(v, e.currency || c.currency)
                        : String(v)}
                  </strong>
                </div>
              ))}
            {e.items.map((v, i) => (
              <p key={i}>
                {v.description} ·{" "}
                {v.amount_minor === null
                  ? "Unknown"
                  : money(v.amount_minor, e.currency || c.currency)}
              </p>
            ))}
            {e.total_minor !== null &&
              e.currency === c.currency &&
              c.amount_minor !== e.total_minor && (
                <p role="alert">
                  Claim minus receipt ·{" "}
                  {money(c.amount_minor - e.total_minor, c.currency)}
                </p>
              )}
            {[...e.quality_flags, ...e.unreadable_fields].map((f, i) => (
              <p className="warn" key={i}>
                {label(f)}
              </p>
            ))}
          </section>
          {budget && (
            <section id="budget">
              <h3>Monthly category budget</h3>
              <h2>{money(budget.remaining_minor, c.currency)} left</h2>
              <p>
                {money(budget.approved_minor, c.currency)} spent ·{" "}
                {money(budget.reserved_minor, c.currency)} held ·{" "}
                {money(budget.cap_minor, c.currency)} cap
              </p>
            </section>
          )}
        </div>
      </div>
      <section>
        <h3 id="signals">Findings · {item.signals.length}</h3>
        {item.signals.map((s, i) => (
          <div className="finding" key={i}>
            <strong>{s.code}</strong>{" "}
            {s.resolution && (
              <span className="warn">{label(s.resolution)}</span>
            )}{" "}
            {s.reason}
            {s.related?.map((v) =>
              rows.some((r) => r.id === v) ? (
                <button className="link" key={v} onClick={() => open(2, v)}>
                  {v}
                </button>
              ) : (
                <span key={v}> {v}</span>
              ),
            )}
          </div>
        ))}
        {!item.signals.length && <p>No active findings.</p>}
      </section>
      {context && <ReviewControls context={context} item={item} />}
      {context && (
        <section id="context">
          <h3>Applicable policies</h3>
          {context.rules.map((r) => (
            <details key={r.citation}>
              <summary>{r.title}</summary>
              <p>{r.text}</p>
              <small>{r.citation}</small>
            </details>
          ))}
        </section>
      )}
      {context && session.assistant && (
        <Assistant
          key={path + ":" + item.revision + ":" + item.status}
          path={path}
        />
      )}
      <section>
        <h3>Discussion & decisions</h3>
        {!item.discussion.length && !context?.reviews.length && (
          <p>No messages yet.</p>
        )}
        {item.discussion.map((m, i) => (
          <p key={i}>
            {m.actor} · {m.details.justification}
          </p>
        ))}
        {context?.reviews.map((r, i) => (
          <p key={i}>
            {r.reviewer_id} · {label(r.action)} · {r.justification}
          </p>
        ))}
      </section>
      {!item.read_only &&
        item.status === "review" &&
        ((context && !own) || item.discussion.length > 0) && (
          <Review
            item={item}
            context={own ? null : context}
            refresh={refresh}
          />
        )}
    </>
  );
}
function ReviewControls({ context, item }: { context: Context; item: Claim }) {
  const gate = context.controls;
  function display(field: string, v: unknown, currency: string | null) {
    if (v == null) return "Unknown";
    if (typeof v === "number" && field.endsWith("_minor"))
      return currency ? money(v, currency) : String(v) + " minor units";
    if (Array.isArray(v))
      return (
        v
          .map((x) =>
            typeof x === "string"
              ? x
              : x.description +
                " · " +
                (x.amount_minor == null
                  ? "Unknown"
                  : currency
                    ? money(x.amount_minor, currency)
                    : String(x.amount_minor) + " minor units"),
          )
          .join(", ") || "None"
      );
    return String(v);
  }
  return (
    <section>
      <h3>Approval controls · Revision {gate.revision}</h3>
      {gate.editors.length > 0 && (
        <p>
          Material edits by {gate.editors.join(", ")}. These reviewers cannot
          approve this claim or authorize exceptions.
        </p>
      )}
      {gate.exceptions.length > 0 && (
        <p>Finance exceptions · {gate.exceptions.join(", ")}</p>
      )}
      {gate.grant && (
        <p>
          Authorized by {gate.grant.actor} · {gate.grant.reference} ·{" "}
          {gate.grant.justification}
        </p>
      )}
      {!item.read_only &&
        item.status === "review" &&
        gate.reasons.map((reason) => (
          <p key={reason} className="warn">
            {reason}
          </p>
        ))}
      {!item.read_only && item.status === "review" && gate.can_authorize && (
        <p>
          Choose Authorize exceptions below. A different manager must make the
          final decision.
        </p>
      )}
      {gate.history.map((h) => (
        <details key={h.revision} open={h.material}>
          <summary>
            Revision {h.revision} · {h.actor} ·{" "}
            {h.material ? "Material changes" : "Verification"}
          </summary>
          {h.changes.map((change) => (
            <div key={change.field} className="pair">
              <span>{label(change.field.replace("_minor", ""))}</span>
              <strong>
                {display(change.field, change.before, h.before_currency)} →{" "}
                {display(change.field, change.after, h.after_currency)}
              </strong>
            </div>
          ))}
          {!h.changes.length && <p>No field changes.</p>}
        </details>
      ))}
    </section>
  );
}
function Review({
  item,
  context,
  refresh,
}: {
  item: Claim;
  context: Context | null;
  refresh: () => void;
}) {
  const [action, choose] = useState("clarifications"),
    [error, fail] = useState(""),
    [busy, wait] = useState(false);
  const { claim: c, evidence: e, facts: f } = item;
  const cash = [
    "subtotal_minor",
    "tax_minor",
    "tip_minor",
    "total_minor",
  ] as const;
  async function send(ev: React.FormEvent<HTMLFormElement>) {
    ev.preventDefault();
    wait(true);
    fail("");
    const data = new FormData(ev.currentTarget),
      get = (key: string) => String(data.get(key) || "").trim();
    const body = { justification: get("reason"), revision: item.revision };
    try {
      let extra = {};
      if (action === "corrections" && context) {
        const evidence = {
          ...e,
          items: e.items.map((_, i) => ({
            description: get("item" + i),
            amount_minor: get("cost" + i) ? minor(get("cost" + i)) : null,
          })),
          merchant: get("merchant") || null,
          transaction_date: get("transaction_date") || null,
          receipt_number: get("receipt_number") || null,
          currency: get("currency") || null,
        };
        for (const k of cash) evidence[k] = get(k) ? minor(get(k)) : null;
        if (data.has("verified")) {
          evidence.quality_flags = [];
          evidence.unreadable_fields = [];
        }
        const checks = { ...f.checks };
        for (const k of context.checks) {
          if (get(k)) checks[k] = get(k) === "yes";
          else delete checks[k];
        }
        extra = {
          evidence,
          facts: {
            ...f,
            checks,
            nights: Number(get("nights")) || null,
            attendees: Number(get("attendees")) || null,
          },
        };
      } else if (action === "exceptions" && context) {
        extra = {
          codes: context.controls.exceptions,
          reference: get("reference"),
        };
      } else if (action !== "clarifications") extra = { action };
      await api(
        "/claims/" +
          c.claim_id +
          "/" +
          (action === "approve" || action === "reject" ? "review" : action),
        { ...body, ...extra },
      );
      refresh();
    } catch (e) {
      fail((e as Error).message);
    } finally {
      wait(false);
    }
  }
  return (
    <section>
      <h3>{context ? "Independent review" : "Reply to reviewer"}</h3>
      <form onSubmit={send}>
        <fieldset disabled={busy}>
          {context && (
            <label>
              Review action
              <select value={action} onChange={(e) => choose(e.target.value)}>
                <option value="clarifications">Request clarification</option>
                <option value="corrections">Correct & verify evidence</option>
                {context.controls.can_authorize && (
                  <option value="exceptions">Authorize exceptions</option>
                )}
                <option
                  value="approve"
                  disabled={context.controls.reasons.length > 0}
                >
                  Approve
                </option>
                <option value="reject">Reject</option>
              </select>
            </label>
          )}
          {action === "exceptions" && context && (
            <>
              <p>
                Authorize {context.controls.exceptions.join(", ")} for this
                revision only. This will not release payment.
              </p>
              <label>
                Supporting reference
                <input
                  name="reference"
                  required
                  maxLength={250}
                  placeholder="Finance ticket or authorization ID"
                />
              </label>
              <label>
                <input type="checkbox" required /> I verified the supporting
                records for every listed exception.
              </label>
            </>
          )}
          {action === "corrections" && context && (
            <>
              <p>
                Verify each answer independently. Leave unknown facts unset.
                Editing evidence, counts or previous answers requires another
                approver. Saving a new revision invalidates prior Finance
                authorization.
              </p>
              <div className="fields">
                {(
                  [
                    "merchant",
                    "transaction_date",
                    "receipt_number",
                    "currency",
                  ] as const
                ).map((k) => (
                  <label key={k}>
                    {label(k)}
                    <input
                      type={k === "transaction_date" ? "date" : "text"}
                      name={k}
                      defaultValue={e[k] ?? ""}
                    />
                  </label>
                ))}
                {e.items.map((item, i) => (
                  <React.Fragment key={i}>
                    <label>
                      Item {i + 1}
                      <input
                        name={"item" + i}
                        required
                        maxLength={500}
                        defaultValue={item.description}
                      />
                    </label>
                    <label>
                      Item {i + 1} cost
                      <input
                        type="number"
                        min="0"
                        step=".01"
                        name={"cost" + i}
                        defaultValue={
                          item.amount_minor === null
                            ? ""
                            : item.amount_minor / 100
                        }
                      />
                    </label>
                  </React.Fragment>
                ))}
                {cash.map((k) => (
                  <label key={k}>
                    {label(k.replace("_minor", ""))}
                    <input
                      type="number"
                      min="0"
                      step=".01"
                      name={k}
                      defaultValue={e[k] === null ? "" : e[k] / 100}
                    />
                  </label>
                ))}
                {(["attendees", "nights"] as const).map((k) => (
                  <label key={k}>
                    {k}
                    <input
                      type="number"
                      min="1"
                      name={k}
                      defaultValue={f[k] ?? ""}
                    />
                  </label>
                ))}
                {context.checks.map((k) => (
                  <label key={k}>
                    {label(k)}
                    <select
                      name={k}
                      defaultValue={
                        f.checks[k] === undefined
                          ? ""
                          : f.checks[k]
                            ? "yes"
                            : "no"
                      }
                    >
                      <option value="">Unknown</option>
                      <option value="yes">Yes</option>
                      <option value="no">No</option>
                    </select>
                  </label>
                ))}
              </div>
              {!!(e.quality_flags.length + e.unreadable_fields.length) && (
                <label>
                  <input type="checkbox" name="verified" /> I resolved all
                  quality and readability flags
                </label>
              )}
            </>
          )}
          <label>
            {action === "clarifications" ? "Message" : "Decision justification"}
            <textarea name="reason" required maxLength={2000} />
          </label>
          {error && <p role="alert">{error}</p>}
          <button className="primary">
            {busy
              ? "Saving…"
              : action === "clarifications"
                ? "Send message"
                : action === "corrections"
                  ? "Save and rerun checks"
                  : action === "exceptions"
                    ? "Authorize exceptions"
                    : "Confirm " + action}
            <ArrowRight />
          </button>
        </fieldset>
      </form>
    </section>
  );
}
function Assistant({ path }: { path: string }) {
  const [topic, choose] = useState("flags"),
    [question, setQuestion] = useState(""),
    [extra, set] = useState("0"),
    [reply, show] = useState<{
      tools: string[];
      retrieval?: string;
      answer: string;
      source: string;
      revision: number;
    }>(),
    [busy, wait] = useState(false),
    [error, fail] = useState("");
  async function ask() {
    wait(true);
    fail("");
    show(undefined);
    try {
      show(
        await api(path + "/investigate", {
          topic,
          question: topic === "policy" ? question : "",
          extra_minor: topic === "budget" ? minor(extra) : 0,
        }),
      );
    } catch (e) {
      fail((e as Error).message);
    } finally {
      wait(false);
    }
  }
  return (
    <section>
      <h3 className="row">
        <Bot />
        Investigation assistant
      </h3>
      <p>Google ADK · Local, read-only tools</p>
      <div className="row">
        <select
          disabled={busy}
          aria-label="Question"
          value={topic}
          onChange={(e) => {
            choose(e.target.value);
            show(undefined);
          }}
        >
          <option value="brief">Investigate this claim</option>
          <option value="flags">Why was this flagged?</option>
          <option value="similar">Which claims are related?</option>
          <option value="policy">Which policy applies?</option>
          <option value="budget">What if we spend more?</option>
        </select>
        {topic === "policy" && (
          <input
            aria-label="Policy question"
            placeholder="Ask about this expense"
            maxLength={512}
            disabled={busy}
            value={question}
            onChange={(e) => {
              setQuestion(e.target.value);
              show(undefined);
            }}
          />
        )}
        {topic === "budget" && (
          <input
            type="number"
            aria-label="Additional spending"
            value={extra}
            onChange={(e) => {
              set(e.target.value);
              show(undefined);
            }}
          />
        )}
        <button disabled={busy} onClick={ask}>
          {busy ? "Checking…" : "Ask assistant"}
        </button>
      </div>
      {error && <p role="alert">{error}</p>}
      {reply && (
        <div className="finding">
          <small>
            {reply.tools.map(label).join(" · ")}{" "}
            {reply.retrieval && " · " + reply.retrieval}
          </small>
          <p className="answer">{reply.answer}</p>
          <a href={"#" + reply.source}>
            Source · {reply.source} · Revision {reply.revision}
          </a>
        </div>
      )}
    </section>
  );
}
export function Inspector({ id, rows }: Props) {
  const path = "/claims/" + id;
  const { data, error } = useLoad(
    () =>
      Promise.all([api<Trace>(path + "/trace"), api<Audit>(path + "/history")]),
    id,
  );
  if (!data) return <p>{error || "Loading trace…"}</p>;
  const [trace, events] = data;
  return (
    <>
      <section>
        <div className="spread">
          <h3>Execution path · {trace.source}</h3>
          <Badge status={trace.status} />
        </div>
        <p>
          Revision {trace.revision} · Policy, risk and budget checks run in
          parallel
        </p>
        <div className="row flow">
          {trace.nodes.map((n, i) => (
            <span key={i}>
              {n.node} {n.ms !== undefined ? n.ms + " ms" : n.action}
            </span>
          ))}
          {trace.status === "review" && (
            <span className="warn">Awaiting human review</span>
          )}
        </div>
        <div className="scroll">
          <table>
            <thead>
              <tr>
                <th>Node</th>
                <th>Start time</th>
                <th>Revision</th>
                <th>Attempts</th>
                <th>Outcome</th>
              </tr>
            </thead>
            <tbody>
              {trace.nodes.map((n, i) => (
                <tr key={i}>
                  <td>{n.node}</td>
                  <td>{new Date(n.started).toLocaleString()}</td>
                  <td>{n.revision}</td>
                  <td>{n.attempts ?? "—"}</td>
                  <td>
                    {n.action || n.status || n.flags?.join(", ") || "Completed"}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>
      <div className="split">
        <section>
          <h3>Latest preflight</h3>
          <p>
            Available ·{" "}
            {money(
              trace.preflight.available_minor,
              rows.find((r) => r.id === id)?.currency,
            )}
          </p>
          <p>Policy · {trace.preflight.policy.join(", ") || "Clear"}</p>
          <p>Risks · {trace.preflight.risks.join(", ") || "Clear"}</p>
        </section>
        <section>
          <h3 className="row">
            <ShieldCheck />
            Audit history
          </h3>
          {events.map((e, i) => (
            <div key={i} className="finding">
              <strong>{label(e.event_type)}</strong>
              <p>
                {e.actor} · {e.created_at}
              </p>
            </div>
          ))}
        </section>
      </div>
    </>
  );
}
